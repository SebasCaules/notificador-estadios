"""Consolidación: une los ítems de todas las fuentes en eventos únicos.

Un ítem cae en un evento existente si (a) ya se vio antes con el mismo
`(fuente, id_externo)`, o (b) hay un evento del mismo estadio y tipo el mismo día
local (± `venue.dedup.tolerancia_dias`) cuyo título "se parece" lo suficiente
(`similitud >= venue.dedup.umbral_similitud`). Si no, se crea un evento nuevo.
La fecha, hora, estado y confianza finales los decide `changes.aplicar_canonico`.
Ninguna función hace `commit`.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime

from rapidfuzz import fuzz

from notificador import changes, db, notificaciones
from notificador.fechas import TZ, iso
from notificador.models import Event, RawItem, ResultadoConsolidacion, Venue
from notificador.venue_match import normalizar

# Separadores entre el nombre del artista y el de la gira: "U2: The Greatest Show…",
# "Karol G - Viajando Por El Mundo…". El guion debe ir entre espacios ("Jean-Michel").
_CORTE_GIRA = re.compile(r":|\s[-–—]\s")

# Coletillas que agregan los medios al nombre ("U2 en Argentina", "Milo J en River").
_COLETILLAS = ("en argentina", "en river", "en buenos aires", "en vivo")

# Separador entre equipos en un título de partido sin participantes.
_VERSUS = re.compile(r"\s(?:vs|v|versus|contra|x)\s|\s[-–—]\s", re.IGNORECASE)


# ------------------------------------------------------------------ claves y similitud


def _quitar_coletillas(texto_norm: str) -> str:
    resultado = f" {texto_norm} "
    for coletilla in _COLETILLAS:
        resultado = resultado.replace(f" {coletilla} ", " ")
    return " ".join(resultado.split())


def _clave_partido_desde_titulo(titulo: str) -> str:
    """"Liga Profesional: River Plate vs Boca Juniors" → "boca juniors river plate"."""
    texto = titulo
    if ":" in texto:  # prefijo de competición
        resto = texto.split(":", 1)[1]
        if _VERSUS.search(resto):
            texto = resto
    equipos = [normalizar(p) for p in _VERSUS.split(texto) if normalizar(p)]
    if len(equipos) >= 2:
        return " ".join(sorted(equipos))
    return normalizar(titulo)


def clave_titulo(titulo: str, participantes: list[str], tipo: str) -> str:
    """Clave normalizada para comparar eventos de distintas fuentes.

    - Con participantes: se arma con ellos (en partidos, equipos ordenados).
    - Sin participantes: el título sin el nombre de la gira (corte en ":" / " - " /
      " – ") y sin coletillas ("en Argentina", "en River", "en Buenos Aires", "en vivo").
    """
    nombres = [normalizar(p) for p in participantes or [] if normalizar(p)]
    if nombres:
        if tipo == "partido":
            nombres = sorted(nombres)
        return " ".join(nombres)
    if tipo == "partido":
        return _clave_partido_desde_titulo(titulo or "")
    base = _CORTE_GIRA.split(titulo or "", maxsplit=1)[0]
    clave = _quitar_coletillas(normalizar(base))
    return clave or _quitar_coletillas(normalizar(titulo or ""))


def similitud(clave_a: str, clave_b: str) -> int:
    """0..100 con `rapidfuzz.fuzz.token_set_ratio` (orden de palabras indistinto; si una
    clave está contenida en la otra, da 100)."""
    if not clave_a or not clave_b:
        return 0
    return int(round(fuzz.token_set_ratio(clave_a, clave_b)))


def hash_item(item: RawItem) -> str:
    """sha256 estable de todo lo que reporta la fuente sobre el ítem."""
    datos = item.model_dump(mode="json")
    datos["inicio"] = iso(item.inicio)  # mismo instante → mismo texto
    texto = json.dumps(datos, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ búsqueda


def _clave_evento(evento: Event) -> str:
    return clave_titulo(evento.titulo, evento.artistas_o_equipos, evento.tipo)


def _buscar(
    conn: sqlite3.Connection, item: RawItem, venue: Venue
) -> tuple[int | None, list[tuple[Event, int]]]:
    """Devuelve (event_id o None, eventos del mismo día y tipo que no alcanzaron el umbral)."""
    fila = db.buscar_fuente(conn, item.fuente, item.id_externo)
    if fila is not None:
        return fila.event_id, []

    dia = item.inicio.astimezone(TZ).date()
    clave = clave_titulo(item.titulo, item.participantes, item.tipo)
    candidatos: list[tuple[int, int, int, Event]] = []  # (distancia en días, -similitud, id, evento)
    debajo: list[tuple[Event, int]] = []
    for evento in db.eventos_en_dia(conn, venue.id, dia, venue.dedup.tolerancia_dias):
        if evento.tipo != item.tipo:
            continue
        s = similitud(clave, _clave_evento(evento))
        if s >= venue.dedup.umbral_similitud:
            distancia = abs((evento.fecha_hora_inicio.astimezone(TZ).date() - dia).days)
            candidatos.append((distancia, -s, evento.id, evento))
        else:
            debajo.append((evento, s))
    if candidatos:
        return min(candidatos, key=lambda c: c[:3])[3].id, []
    return None, debajo


def buscar_evento(conn: sqlite3.Connection, item: RawItem, venue: Venue) -> int | None:
    """Id del evento al que corresponde el ítem, o None si es un evento nuevo."""
    return _buscar(conn, item, venue)[0]


# ------------------------------------------------------------------ consolidación


def _aviso_duplicado(item: RawItem, evento: Event, s: int, nuevo_id: int) -> str:
    dia = item.inicio.astimezone(TZ).strftime("%d/%m/%Y")
    return (
        f"Posible duplicado el {dia}: «{item.titulo}» ({item.fuente}, evento {nuevo_id}) "
        f"no se unió con «{evento.titulo}» (evento {evento.id}), similitud {s}"
    )


def consolidar(
    conn: sqlite3.Connection,
    items: list[RawItem],
    venue: Venue,
    ahora: datetime,
    ultimo_ok: dict[str, datetime] | None = None,
) -> ResultadoConsolidacion:
    """Une los ítems en eventos, registra altas y cambios, y crea sus notificaciones.

    `ultimo_ok`: último momento en que cada fuente respondió bien (define las filas
    vigentes). Por defecto, `db.ultima_vista_por_fuente(conn)` después de guardar los
    ítems de esta llamada.
    """
    db.upsert_venue(conn, venue)  # idempotente: los eventos necesitan su venue
    resultado = ResultadoConsolidacion()
    # Oficiales primero y por prioridad: así crea el evento la fuente que más manda.
    ordenados = sorted(
        (i for i in items if i.venue_id == venue.id),
        key=lambda i: (changes.rango(venue, i.fuente), iso(i.inicio), i.id_externo),
    )
    items_por_evento: dict[int, list[RawItem]] = {}
    creadores: dict[int, RawItem] = {}

    for item in ordenados:
        event_id, debajo = _buscar(conn, item, venue)
        if event_id is None:
            confianza, _, _ = changes.config_fuente(venue, item.fuente)
            event_id = db.insertar_evento(
                conn,
                venue_id=venue.id,
                tipo=item.tipo,
                titulo=item.titulo,
                artistas_o_equipos=list(item.participantes),
                fecha_hora_inicio=item.inicio,
                hora_confirmada=item.hora_confirmada,
                estado="confirmado",
                confianza=confianza,
                url_entradas=item.url_entradas,
                ahora=ahora,
            )
            resultado.nuevos.append(event_id)
            creadores[event_id] = item
            for evento, s in debajo:
                resultado.posibles_duplicados.append(_aviso_duplicado(item, evento, s, event_id))
        db.upsert_fuente(conn, event_id, item, hash_item(item), ahora)
        if event_id not in items_por_evento:
            items_por_evento[event_id] = []
            resultado.tocados.append(event_id)
        items_por_evento[event_id].append(item)

    if ultimo_ok is None:
        ultimo_ok = db.ultima_vista_por_fuente(conn)

    for event_id in resultado.tocados:
        es_nuevo = event_id in creadores
        resultado.cambios.extend(
            changes._aplicar(
                conn,
                event_id,
                venue,
                ahora,
                ultimo_ok=ultimo_ok,
                es_nuevo=es_nuevo,
                items=items_por_evento[event_id],
            )
        )
        if es_nuevo:
            # El alta se registra y se avisa con el evento ya consolidado (fecha y hora
            # finales), atribuida a la fuente que lo creó.
            creador = creadores[event_id]
            evento = db.obtener_evento(conn, event_id)
            db.registrar_cambio(
                conn,
                event_id,
                "alta",
                None,
                f"{evento.titulo} — {iso(evento.fecha_hora_inicio)}",
                creador.fuente,
                ahora,
            )
            notificaciones.notificar_alta(conn, evento, ahora)
    return resultado
