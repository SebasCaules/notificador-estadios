"""Exportación de los eventos a `eventos.json`, el archivo que lee la página publicada.

Contrato (versión 1): el mismo filtro que el `.ics` (eventos desde 30 días antes de
`ahora`, cancelados incluidos), ordenados por (`inicio`, `id`). Cada evento lleva solo
datos que ya son públicos en el calendario: nada de noticias, notificaciones, corridas,
mensajes de error ni datos del entorno local.

Reglas principales:
- Fechas en ISO 8601 con el offset de Buenos Aires y sin microsegundos.
- Con hora confirmada: `hora` "HH:MM" y `fin` = `inicio` + `venue.duracion_horas[tipo]`.
- Sin hora confirmada: `hora` y `fin` en `null`, e `inicio` a las 00:00 locales de `fecha`.
- `titulo` tal cual (sin el prefijo de estado que agrega el `.ics`).
- `fuentes`: una por fuente distinta, por prioridad del estadio y luego por id, con un
  nombre legible.
"""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from notificador.models import Event, EventSource, Venue
from notificador.outputs.ics import DIAS_PASADOS_EXPORTADOS

VERSION = 1

# Nombre legible de cada fuente; un id que no figura aquí se muestra tal cual.
NOMBRES_FUENTES = {
    "allaccess": "AllAccess",
    "livenation": "Live Nation",
    "df_entertainment": "DF Entertainment",
    "indiehoy": "Indie Hoy",
    "espn": "ESPN",
    "thesportsdb": "TheSportsDB",
    "daleplay": "Dale Play",
    "river_oficial": "River Plate (sitio oficial)",
    "api_football": "API-Football",
}

# Prioridad de una fuente que el estadio no tiene configurada: va al final.
_PRIORIDAD_DESCONOCIDA = 10_000


def _iso(dt: datetime, tz: ZoneInfo) -> str:
    """ISO 8601 en la zona del estadio, sin microsegundos."""
    return dt.astimezone(tz).replace(microsecond=0).isoformat()


def _inicio_efectivo(evento: Event, tz: ZoneInfo) -> datetime:
    """Inicio publicado: la hora local si está confirmada; si no, las 00:00 locales del día."""
    local = evento.fecha_hora_inicio.astimezone(tz)
    if evento.hora_confirmada:
        return local.replace(microsecond=0)
    return datetime.combine(local.date(), time(0, 0), tzinfo=tz)


def _fuentes(fuentes: list[EventSource], venue: Venue) -> list[dict[str, Any]]:
    """Una entrada por fuente distinta (la primera URL no nula), por prioridad y luego id."""
    config = venue.fuentes_por_id()

    def prioridad(fuente: str) -> int:
        return config[fuente].prioridad if fuente in config else _PRIORIDAD_DESCONOCIDA

    urls: dict[str, str | None] = {}
    for f in sorted(fuentes, key=lambda f: (f.fuente, f.id_externo)):
        if urls.get(f.fuente) is None:
            urls[f.fuente] = f.url
    return [
        {"id": fuente, "nombre": NOMBRES_FUENTES.get(fuente, fuente), "url": urls[fuente]}
        for fuente in sorted(urls, key=lambda fuente: (prioridad(fuente), fuente))
    ]


def _evento(evento: Event, venue: Venue, fuentes: list[EventSource], tz: ZoneInfo) -> dict[str, Any]:
    inicio = _inicio_efectivo(evento, tz)
    if evento.hora_confirmada:
        horas = venue.duracion_horas.get(evento.tipo, 3.0)
        hora: str | None = f"{inicio:%H:%M}"
        # Se suma sobre el instante (en UTC), igual que el DTEND del .ics: así la duración
        # no cambia si el evento cruza un cambio de horario de verano.
        fin: str | None = _iso(inicio.astimezone(timezone.utc) + timedelta(hours=horas), tz)
    else:
        hora = None
        fin = None
    return {
        "id": evento.id,
        "tipo": evento.tipo,
        "titulo": evento.titulo,
        "participantes": list(evento.artistas_o_equipos),
        "fecha": f"{inicio:%Y-%m-%d}",
        "hora": hora,
        "inicio": _iso(inicio, tz),
        "fin": fin,
        "estado": evento.estado,
        "confianza": evento.confianza,
        "url_entradas": evento.url_entradas,
        "riesgo_climatico": evento.riesgo_climatico,
        "fuentes": _fuentes(fuentes, venue),
        "creado_en": _iso(evento.creado_en, tz),
        "actualizado_en": _iso(evento.actualizado_en, tz),
    }


def generar_datos_web(
    eventos: list[Event],
    venue: Venue,
    fuentes_por_evento: dict[int, list[EventSource]] | None,
    ahora: datetime,
) -> dict[str, Any]:
    """Devuelve el contenido de `eventos.json` (contrato versión 1) para los eventos dados.

    Es una función pura: no filtra por fecha (eso lo hace `exportar_json`) y solo ordena
    los eventos por (`inicio`, `id`).
    """
    fuentes_por_evento = fuentes_por_evento or {}
    tz = ZoneInfo(venue.tz)
    return {
        "version": VERSION,
        "generado_en": _iso(ahora, tz),
        "estadio": {
            "id": venue.id,
            "nombre": venue.nombre,
            "ciudad": venue.ciudad,
            "tz": venue.tz,
        },
        "calendario": {"ics": f"{venue.id}.ics"},
        "eventos": [
            _evento(e, venue, fuentes_por_evento.get(e.id, []), tz)
            for e in sorted(eventos, key=lambda e: (_inicio_efectivo(e, tz), e.id))
        ],
    }


def exportar_json(conn, venue: Venue, out: Path, ahora: datetime) -> int:
    """Escribe en `out` el `eventos.json` del estadio con los eventos desde 30 días antes de
    `ahora` (incluye cancelados, igual que el `.ics`). Crea la carpeta si hace falta.
    Devuelve la cantidad de eventos exportados."""
    from notificador import db

    desde = ahora - timedelta(days=DIAS_PASADOS_EXPORTADOS)
    eventos = db.listar_eventos(conn, venue_id=venue.id, desde=desde)
    fuentes = {e.id: db.fuentes_de(conn, e.id) for e in eventos}
    datos = generar_datos_web(eventos, venue, fuentes, ahora)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    texto = json.dumps(datos, ensure_ascii=False, indent=2) + "\n"
    out.write_bytes(texto.encode("utf-8"))
    return len(eventos)
