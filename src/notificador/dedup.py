"""Consolidación: une los ítems de todas las fuentes en eventos únicos.

Un ítem cae en un evento existente si (a) ya se vio antes con el mismo
`(fuente, id_externo)`, o (b) hay un evento del mismo estadio y tipo el mismo día
local (± `venue.dedup.tolerancia_dias`) cuyo título "se parece" lo suficiente
(`similitud >= venue.dedup.umbral_similitud`), o (c) es un partido y hay otro entre los
mismos equipos a pocos días (`_es_mismo_partido`): sin hora confirmada, cada fuente pone
un día tentativo distinto. Si no, se crea un evento nuevo. Los partidos que ya quedaron
repetidos en la base los une `fusionar_repetidos`.
La fecha, hora, estado y confianza finales los decide `changes.aplicar_canonico`.
Ninguna función hace `commit`.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import date, datetime, timedelta
from itertools import combinations
from typing import Literal, NamedTuple

from rapidfuzz import fuzz

from notificador import changes, db, notificaciones
from notificador.fechas import TZ, iso
from notificador.models import Event, RawItem, ResultadoConsolidacion, Venue
from notificador.outputs.ics import DIAS_PASADOS_EXPORTADOS
from notificador.venue_match import normalizar

# Separadores entre el nombre del artista y el de la gira: "U2: The Greatest Show…",
# "Karol G - Viajando Por El Mundo…". El guion debe ir entre espacios ("Jean-Michel").
_CORTE_GIRA = re.compile(r":|\s[-–—]\s")

# Coletillas que agregan los medios al nombre ("U2 en Argentina", "Milo J en River").
_COLETILLAS = ("en argentina", "en river", "en buenos aires", "en vivo")

# Separador entre equipos en un título de partido sin participantes.
_VERSUS = re.compile(r"\s(?:vs|v|versus|contra|x)\s|\s[-–—]\s", re.IGNORECASE)

# Abreviaturas de provincia o ciudad en los nombres de equipos.
_ABREVIATURAS = {
    "sde": "santiago del estero",
    "lp": "la plata",
    "cba": "cordoba",
    "mza": "mendoza",
}

# Palabras de un nombre de equipo que no lo distinguen de otro.
_SIN_INFORMACION = {"cf", "fc", "sc", "ca", "club", "de", "del", "y", "e"}

# Nombres que llevan varios equipos, con la ciudad del que se nombra a secas ("Talleres"
# es el de Córdoba). None: a secas no se sabe cuál es.
_HOMONIMOS = {
    "independiente": "avellaneda",
    "union": "santa fe",
    "talleres": "cordoba",
    "estudiantes": "la plata",
    "racing": "avellaneda",
    "central cordoba": "santiago del estero",
    "gimnasia": None,
    "san martin": None,
    "atletico": None,
    "deportivo": None,
    "central": None,
    "nacional": None,
    "universidad": None,
    "river plate": None,
    "santa fe": None,
    "guinea": None,
    "congo": None,
    "irlanda": None,
}

Veredicto = Literal["igual", "duda", "distinto"]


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


# ------------------------------------------------------------------ partidos


def _palabras(nombre: str) -> frozenset[str]:
    """Palabras que identifican a un equipo: "Newell's" → newells, "SdE" → santiago estero."""
    texto = normalizar(re.sub(r"['’‘`´]", "", nombre))
    expandido = " ".join(_ABREVIATURAS.get(p, p) for p in texto.split())
    return frozenset(expandido.split()) - _SIN_INFORMACION


def comparar_equipos(a: str, b: str) -> Veredicto:
    """¿Dos nombres son el mismo equipo? `duda` cuando el nombre solo no alcanza."""
    pa, pb = _palabras(a), _palabras(b)
    if pa == pb:
        return "igual"
    homonimos = {_palabras(h): ciudad for h, ciudad in _HOMONIMOS.items()}
    corto, largo = sorted((pa, pb), key=len)
    if corto and corto < largo:
        if corto not in homonimos:
            return "igual"  # Vélez / Vélez Sarsfield
        ciudad = homonimos[corto]
        if ciudad is None:
            return "duda"
        return "igual" if largo - corto == _palabras(ciudad) else "distinto"
    if any(h < pa and h < pb for h in homonimos):
        return "distinto"  # Gimnasia La Plata / Gimnasia Mendoza
    parecido = fuzz.token_set_ratio(" ".join(sorted(pa)), " ".join(sorted(pb)))
    return "duda" if parecido >= 80 else "distinto"


def comparar_partidos(a: list[str], b: list[str]) -> Veredicto:
    """¿Dos partidos son entre los mismos equipos? Recibe `[local, visitante]` de cada uno
    (o `[título]` si no hay participantes); el orden de los equipos no importa."""
    if len(a) < 2 or len(b) < 2:
        return "duda" if normalizar(" ".join(a)) == normalizar(" ".join(b)) else "distinto"
    ordenes = [
        {comparar_equipos(a[0], b[0]), comparar_equipos(a[1], b[1])},
        {comparar_equipos(a[0], b[1]), comparar_equipos(a[1], b[0])},
    ]
    if {"igual"} in ordenes:
        return "igual"
    return "distinto" if all("distinto" in orden for orden in ordenes) else "duda"


class _Partido(NamedTuple):
    """Lo que se compara de un partido, venga de un ítem o de un evento guardado."""

    equipos: list[str]
    dia: date
    estado: str
    hora_confirmada: bool
    fuentes: set[str]  # las que lo listan en su última respuesta


def _partido_de_item(item: RawItem) -> _Partido:
    return _Partido(
        item.participantes or [item.titulo],
        changes.dia_local(item.inicio),
        item.estado_reportado,
        item.hora_confirmada,
        {item.fuente},
    )


def _partido_de_evento(evento: Event, fuentes: set[str]) -> _Partido:
    return _Partido(
        evento.artistas_o_equipos or [evento.titulo],
        changes.dia_local(evento.fecha_hora_inicio),
        evento.estado,
        evento.hora_confirmada,
        fuentes,
    )


def _distancia(a: _Partido, b: _Partido) -> int:
    return abs((a.dia - b.dia).days)


def _mismo_local(a: _Partido, b: _Partido) -> bool:
    return comparar_equipos(a.equipos[0], b.equipos[0]) == "igual"


def _tiene_fecha_propia(p: _Partido) -> bool:
    """Su fecha ya no es tentativa: lo que siga otro día (p. ej. la continuación de un
    suspendido) es otro evento."""
    return p.estado in ("cancelado", "suspendido") or (
        p.estado == "finalizado" and p.hora_confirmada
    )


def _es_mismo_partido(a: _Partido, b: _Partido, venue: Venue) -> bool:
    """La regla para unir partidos: la usan la búsqueda, la fusión y `partidos_repetidos`.

    Mismos equipos a ≤ `tolerancia_dias_partido` días o, si los nombres dejan dudas, mismo
    local a 1 día o menos. Entre días distintos no se une un partido con fecha propia, ni
    dos que una misma fuente lista a la vez (para ella son dos partidos).
    """
    dias = _distancia(a, b)
    if dias > venue.dedup.tolerancia_dias_partido:
        return False
    if dias and (_tiene_fecha_propia(a) or _tiene_fecha_propia(b) or a.fuentes & b.fuentes):
        return False
    veredicto = comparar_partidos(a.equipos, b.equipos)
    return veredicto == "igual" or (veredicto == "duda" and dias <= 1 and _mismo_local(a, b))


# ------------------------------------------------------------------ búsqueda


def _clave_evento(evento: Event) -> str:
    return clave_titulo(evento.titulo, evento.artistas_o_equipos, evento.tipo)


def _buscar(
    conn: sqlite3.Connection,
    item: RawItem,
    venue: Venue,
    presentes: frozenset[tuple[str, str]] = frozenset(),
) -> tuple[int | None, list[tuple[Event, int]]]:
    """Devuelve (event_id o None, eventos del mismo día y tipo que no alcanzaron el umbral).

    `presentes`: los `(fuente, id_externo)` de todos los ítems de esta corrida.
    """
    fila = db.buscar_fuente(conn, item.fuente, item.id_externo)
    if fila is not None:
        return fila.event_id, []

    dia = item.inicio.astimezone(TZ).date()
    clave = clave_titulo(item.titulo, item.participantes, item.tipo)
    candidatos: list[tuple[int, int, int, Event]] = []  # (distancia en días, -similitud, id, evento)
    debajo: list[tuple[Event, int]] = []
    tolerancia = venue.dedup.tolerancia_dias
    alcance = tolerancia
    if item.tipo == "partido":
        alcance = max(tolerancia, venue.dedup.tolerancia_dias_partido)
    for evento in db.eventos_en_dia(conn, venue.id, dia, alcance):
        if evento.tipo != item.tipo:
            continue
        s = similitud(clave, _clave_evento(evento))
        distancia = abs((evento.fecha_hora_inicio.astimezone(TZ).date() - dia).days)
        if distancia <= tolerancia and s >= venue.dedup.umbral_similitud:
            candidatos.append((distancia, -s, evento.id, evento))
            continue
        if distancia and item.tipo == "partido":
            filas = db.fuentes_de(conn, evento.id)
            listado_por = {f.fuente for f in filas if (f.fuente, f.id_externo) in presentes}
            guardado = _partido_de_evento(evento, listado_por)
            if _es_mismo_partido(_partido_de_item(item), guardado, venue):
                candidatos.append((distancia, -s, evento.id, evento))
                continue
        if distancia <= tolerancia:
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
    presentes = frozenset((i.fuente, i.id_externo) for i in ordenados)
    items_por_evento: dict[int, list[RawItem]] = {}
    creadores: dict[int, RawItem] = {}

    for item in ordenados:
        event_id, debajo = _buscar(conn, item, venue, presentes)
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
        if item.tipo == "partido":
            changes.anotar_dia_dejado(conn, event_id, item, ahora)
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


# ------------------------------------------------------------------ partidos repetidos


class _Par(NamedTuple):
    a: Event  # el de id más bajo
    b: Event
    pa: _Partido
    pb: _Partido


def _pares_cercanos(
    conn: sqlite3.Connection,
    venue: Venue,
    ultimo_ok: dict[str, datetime],
    desde: datetime | None = None,
) -> list[_Par]:
    """Pares de partidos guardados a ≤ `tolerancia_dias_partido` días, por cercanía e id."""
    partidos = []
    for evento in db.listar_eventos(conn, venue_id=venue.id, tipo="partido", desde=desde):
        vigentes = changes.filas_vigentes(conn, evento.id, venue, ultimo_ok)
        partidos.append((evento, _partido_de_evento(evento, {f.fuente for f in vigentes})))
    partidos.sort(key=lambda p: p[0].id)
    pares = [_Par(a, b, pa, pb) for (a, pa), (b, pb) in combinations(partidos, 2)]
    cercanos = [p for p in pares if _distancia(p.pa, p.pb) <= venue.dedup.tolerancia_dias_partido]
    return sorted(cercanos, key=lambda p: _distancia(p.pa, p.pb))


def _fusionar(
    conn: sqlite3.Connection,
    queda: Event,
    borrado: Event,
    venue: Venue,
    ahora: datetime,
    ultimo_ok: dict[str, datetime],
) -> None:
    """Pasa a `queda` lo que tenía `borrado`, lo borra y recalcula la versión canónica."""
    filas_borrado = {(f.fuente, f.id_externo) for f in db.fuentes_de(conn, borrado.id)}
    ids = (queda.id, borrado.id)
    # Antes de borrar el evento: estas tablas se borran en cascada con él. Lo que no se
    # pasa (su alta y las noticias que el otro ya tiene) se va con el evento.
    conn.execute("UPDATE event_sources SET event_id = ? WHERE event_id = ?", ids)
    conn.execute(
        "UPDATE event_changes SET event_id = ? WHERE event_id = ? AND campo != 'alta'", ids
    )
    conn.execute("UPDATE OR IGNORE news_items SET event_id = ? WHERE event_id = ?", ids)
    conn.execute("DELETE FROM notifications WHERE clave = ?", (f"alta:{borrado.id}",))
    # Las noticias que no se pasaron se van con el evento y SQLite puede reusar su id: su
    # aviso callaría el de una noticia futura.
    for noticia in db.noticias_de(conn, borrado.id):
        conn.execute("DELETE FROM notifications WHERE clave = ?", (f"noticia:{noticia.id}",))
    conn.execute("UPDATE notifications SET event_id = ? WHERE event_id = ?", ids)
    conn.execute("DELETE FROM events WHERE id = ?", (borrado.id,))

    campos: dict[str, object] = {}
    if queda.estado == "finalizado":
        campos["estado"] = borrado.estado
    for campo in ("url_entradas", "riesgo_climatico"):
        if not getattr(queda, campo):
            campos[campo] = getattr(borrado, campo)
    vigentes = changes.filas_vigentes(conn, queda.id, venue, ultimo_ok)
    if vigentes and (vigentes[0].fuente, vigentes[0].id_externo) in filas_borrado:
        campos["artistas_o_equipos"] = borrado.artistas_o_equipos
    # También si nada cambió: `actualizado_en` nuevo hace que los calendarios suscriptos
    # tomen el evento unido.
    db.actualizar_evento(conn, queda.id, ahora, **campos)
    changes.aplicar_canonico(conn, queda.id, venue, ahora, ultimo_ok=ultimo_ok, es_nuevo=True)


def fusionar_repetidos(
    conn: sqlite3.Connection,
    venue: Venue,
    ahora: datetime,
    ultimo_ok: dict[str, datetime] | None = None,
) -> list[tuple[int, int]]:
    """Une los partidos guardados que son el mismo, sin registrar cambios ni avisar.

    Devuelve `(id que queda, id borrado)` de cada par; queda el id más bajo. Si no hay
    repetidos no escribe nada. Sin `ultimo_ok` usa `changes.ultimo_ok_guardado`.
    """
    if ultimo_ok is None:
        ultimo_ok = changes.ultimo_ok_guardado(conn)
    unidos: list[tuple[int, int]] = []
    while True:
        # Se vuelve a mirar después de cada unión, porque cambia la fecha del que queda.
        par = next(
            (
                p
                for p in _pares_cercanos(conn, venue, ultimo_ok)
                if _es_mismo_partido(p.pa, p.pb, venue)
            ),
            None,
        )
        if par is None:
            return unidos
        _fusionar(conn, par.a, par.b, venue, ahora, ultimo_ok)
        unidos.append((par.a.id, par.b.id))


def partidos_repetidos(
    conn: sqlite3.Connection, venue: Venue, ahora: datetime
) -> tuple[list[tuple[Event, Event]], list[tuple[Event, Event]]]:
    """(repetidos, dudosos) entre los partidos que se exportan. No escribe nada.

    - Repetidos: son el mismo partido y no deberían publicarse así.
    - Dudosos: conviene mirarlos. Nombres que dejan dudas, o el mismo local a 1 día o
      menos aunque el rival sea otro, salvo que una misma fuente liste los dos.
    """
    desde = ahora - timedelta(days=DIAS_PASADOS_EXPORTADOS)
    repetidos, dudosos = [], []
    for a, b, pa, pb in _pares_cercanos(conn, venue, changes.ultimo_ok_guardado(conn), desde):
        if _es_mismo_partido(pa, pb, venue):
            repetidos.append((a, b))
        elif not pa.fuentes & pb.fuentes and (
            comparar_partidos(pa.equipos, pb.equipos) == "duda"
            or (_distancia(pa, pb) <= 1 and _mismo_local(pa, pb))
        ):
            dudosos.append((a, b))
    return repetidos, dudosos
