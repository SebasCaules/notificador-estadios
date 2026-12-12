"""Exportación del calendario en formato iCalendar (RFC 5545), escrito a mano.

Reglas principales:
- UID estable por evento: `evento-<id>@notificador-estadios`.
- Con hora confirmada: DTSTART/DTEND en UTC; la duración sale de `venue.duracion_horas`.
- Sin hora confirmada: evento de día completo (`VALUE=DATE`, día local de Buenos Aires).
- STATUS según el estado del evento y un prefijo en SUMMARY ("[Reprogramado] …").
- SEQUENCE y LAST-MODIFIED salen de `actualizado_en`, así un calendario suscripto se
  entera de los cambios.
- Texto escapado y líneas plegadas a 75 octetos, con fin de línea CRLF.

La salida es estable: los mismos eventos producen exactamente el mismo texto (sirve
para publicar el archivo y versionarlo sin diferencias espurias).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from notificador.models import Event, EventSource, Venue

PRODID = "-//notificador-estadios//Notificador de eventos 0.1//ES"
DOMINIO_UID = "notificador-estadios"
DIAS_PASADOS_EXPORTADOS = 30

# Origen del contador de SEQUENCE: minutos desde esta fecha (entra holgado en 32 bits).
_ORIGEN_SEQUENCE = datetime(2026, 1, 1, tzinfo=timezone.utc)

_STATUS = {
    "confirmado": "CONFIRMED",
    "reprogramado": "CONFIRMED",
    "finalizado": "CONFIRMED",
    "posible_cambio": "TENTATIVE",
    "cancelado": "CANCELLED",
    "suspendido": "CANCELLED",
}

_PREFIJO = {
    "reprogramado": "[Reprogramado] ",
    "posible_cambio": "[Posible cambio] ",
    "cancelado": "[Cancelado] ",
    "suspendido": "[Suspendido] ",
}

_CATEGORIA = {"partido": "Partido", "recital": "Recital", "otro": "Otro"}


# ------------------------------------------------------------------ utilidades RFC 5545


def escapar(texto: str) -> str:
    """Escapa un valor de tipo TEXT (RFC 5545 §3.3.11)."""
    return (
        texto.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "\\n")
    )


def plegar(linea: str) -> str:
    """Pliega una línea de contenido a 75 octetos como máximo (RFC 5545 §3.1).

    Las líneas de continuación empiezan con un espacio, que cuenta dentro de los 75
    octetos. Nunca corta un carácter UTF-8 multibyte por la mitad.
    """
    partes: list[str] = []
    actual = ""
    octetos = 0
    limite = 75
    for caracter in linea:
        largo = len(caracter.encode("utf-8"))
        if octetos + largo > limite:
            partes.append(actual)
            actual = " "
            octetos = 1
        actual += caracter
        octetos += largo
    partes.append(actual)
    return "\r\n".join(partes)


def _utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _sequence(actualizado_en: datetime) -> int:
    """Número creciente derivado de `actualizado_en` (minutos desde 2026-01-01 UTC)."""
    minutos = (actualizado_en.astimezone(timezone.utc) - _ORIGEN_SEQUENCE).total_seconds() // 60
    return max(0, int(minutos))


# ------------------------------------------------------------------------ armado


def _descripcion(evento: Event, venue: Venue, fuentes: list[EventSource], tz: ZoneInfo) -> str:
    inicio = evento.fecha_hora_inicio.astimezone(tz)
    lineas = [
        f"Estado: {evento.estado.replace('_', ' ')}",
        f"Confianza: {evento.confianza}",
    ]
    if evento.hora_confirmada:
        lineas.append(f"Hora: {inicio:%H:%M} (hora de Buenos Aires)")
    else:
        lineas.append("Hora: a confirmar")
    if evento.url_entradas:
        lineas.append(f"Entradas: {evento.url_entradas}")
    if evento.riesgo_climatico:
        lineas.append(f"Riesgo climático: {evento.riesgo_climatico}")
    if fuentes:
        # Orden estable: primero las de mayor prioridad según la configuración del estadio.
        config = venue.fuentes_por_id()
        orden = sorted(
            fuentes,
            key=lambda f: (config[f.fuente].prioridad if f.fuente in config else 10_000, f.fuente, f.id_externo),
        )
        lineas.append("Fuentes:")
        for f in orden:
            lineas.append(f"- {f.fuente}: {f.url}" if f.url else f"- {f.fuente}")
    return "\n".join(lineas)


def _vevent(evento: Event, venue: Venue, fuentes: list[EventSource], tz: ZoneInfo) -> list[str]:
    inicio = evento.fecha_hora_inicio
    props = [
        "BEGIN:VEVENT",
        f"UID:evento-{evento.id}@{DOMINIO_UID}",
        # Sin METHOD, DTSTAMP indica la última revisión de la información (RFC 5545 §3.8.7.2).
        f"DTSTAMP:{_utc(evento.actualizado_en)}",
    ]
    if evento.hora_confirmada:
        horas = venue.duracion_horas.get(evento.tipo, 3.0)
        props.append(f"DTSTART:{_utc(inicio)}")
        props.append(f"DTEND:{_utc(inicio + timedelta(hours=horas))}")
    else:
        dia = inicio.astimezone(tz).date()
        props.append(f"DTSTART;VALUE=DATE:{dia:%Y%m%d}")
        props.append(f"DTEND;VALUE=DATE:{dia + timedelta(days=1):%Y%m%d}")
    props += [
        f"SUMMARY:{escapar(_PREFIJO.get(evento.estado, '') + evento.titulo)}",
        f"LOCATION:{escapar(venue.nombre)}",
        f"GEO:{venue.lat};{venue.lon}",
        f"DESCRIPTION:{escapar(_descripcion(evento, venue, fuentes, tz))}",
        f"STATUS:{_STATUS.get(evento.estado, 'CONFIRMED')}",
        f"CATEGORIES:{escapar(_CATEGORIA.get(evento.tipo, 'Otro'))}",
    ]
    if evento.url_entradas:
        props.append(f"URL:{evento.url_entradas}")  # tipo URI: no se escapa
    props += [
        f"CREATED:{_utc(evento.creado_en)}",
        f"LAST-MODIFIED:{_utc(evento.actualizado_en)}",
        f"SEQUENCE:{_sequence(evento.actualizado_en)}",
        "TRANSP:OPAQUE",
        "END:VEVENT",
    ]
    return props


def generar_ics(
    eventos: list[Event],
    venue: Venue,
    fuentes_por_evento: dict[int, list[EventSource]] | None = None,
    ahora: datetime | None = None,
) -> str:
    """Devuelve el texto iCalendar (CRLF, líneas plegadas) con los eventos dados.

    `ahora` se acepta por contrato pero no entra en el texto: DTSTAMP sale de
    `actualizado_en` para que la salida sea estable entre exportaciones.
    """
    fuentes_por_evento = fuentes_por_evento or {}
    tz = ZoneInfo(venue.tz)
    lineas = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{PRODID}",
        "CALSCALE:GREGORIAN",
        f"X-WR-CALNAME:{escapar(venue.nombre)}",
        f"X-WR-CALDESC:{escapar(f'Partidos y recitales en {venue.nombre}')}",
        f"X-WR-TIMEZONE:{venue.tz}",
    ]
    for evento in sorted(eventos, key=lambda e: (e.fecha_hora_inicio, e.id)):
        lineas += _vevent(evento, venue, fuentes_por_evento.get(evento.id, []), tz)
    lineas.append("END:VCALENDAR")
    return "".join(plegar(linea) + "\r\n" for linea in lineas)


def exportar_ics(conn, venue: Venue, out: Path, ahora: datetime) -> int:
    """Escribe en `out` el calendario del estadio con los eventos desde 30 días antes de
    `ahora` (incluye cancelados, para que los calendarios suscriptos los marquen).
    Devuelve la cantidad de eventos exportados."""
    from notificador import db

    desde = ahora - timedelta(days=DIAS_PASADOS_EXPORTADOS)
    eventos = db.listar_eventos(conn, venue_id=venue.id, desde=desde)
    fuentes = {e.id: db.fuentes_de(conn, e.id) for e in eventos}
    texto = generar_ics(eventos, venue, fuentes, ahora)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(texto.encode("utf-8"))  # bytes: conserva los CRLF tal cual
    return len(eventos)
