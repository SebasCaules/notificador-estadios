"""Armado de notificaciones (filas de `notifications`) a partir de altas, cambios,
noticias y riesgos climáticos.

Cada función crea a lo sumo una notificación por clave única y devuelve su id, o
None si esa clave ya existía (así una segunda corrida no repite avisos). No hace
`commit`: confirma o revierte quien llama. El envío por Telegram es otro módulo.

Claves:
- alta:<event_id>
- cambio:<change_id>
- noticia:<news_id>
- clima:<event_id>:<YYYY-MM-DD del evento en hora local>
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from notificador import db
from notificador.fechas import TZ, desde_iso
from notificador.models import Event, EventChange, NewsItem, RiesgoClima

_DIAS_SEMANA = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]

_TIPOS = {"partido": "partido", "recital": "recital", "otro": "evento"}


# ------------------------------------------------------------------ formato


def fecha_legible(dt: datetime, hora_confirmada: bool) -> str:
    """"vie 05/02/2027 21:00" o "jue 25/03/2027 (hora a confirmar)", en hora de Buenos Aires."""
    local = dt.astimezone(TZ)
    dia = f"{_DIAS_SEMANA[local.weekday()]} {local:%d/%m/%Y}"
    return f"{dia} {local:%H:%M}" if hora_confirmada else f"{dia} (hora a confirmar)"


def _valor_fecha(valor: str | None, con_hora: bool = True) -> str:
    """Convierte un valor ISO guardado en el historial a texto legible (si se puede)."""
    if not valor:
        return "sin dato"
    try:
        dt = desde_iso(valor)
    except ValueError:
        return valor
    # Un valor a las 00:00 en punto es, por convención, "sin hora conocida".
    hora = con_hora and (dt.astimezone(TZ).hour, dt.astimezone(TZ).minute) != (0, 0)
    return fecha_legible(dt, hora)


def _encabezado(evento: Event) -> str:
    return f"{evento.titulo} — {fecha_legible(evento.fecha_hora_inicio, evento.hora_confirmada)}"


# ------------------------------------------------------------------ notificaciones


def notificar_alta(conn: sqlite3.Connection, evento: Event, ahora: datetime) -> int | None:
    """Aviso de evento nuevo. Clave `alta:<event_id>`."""
    lineas = [
        f"Nuevo {_TIPOS.get(evento.tipo, 'evento')}: {_encabezado(evento)}",
        f"Estado: {evento.estado} · confianza {evento.confianza}",
    ]
    if evento.url_entradas:
        lineas.append(f"Entradas: {evento.url_entradas}")
    return db.crear_notificacion(
        conn,
        event_id=evento.id,
        tipo="alta",
        clave=f"alta:{evento.id}",
        mensaje="\n".join(lineas),
        ahora=ahora,
    )


def _texto_cambio(evento: Event, cambio: EventChange) -> str:
    anterior, nuevo = cambio.valor_anterior, cambio.valor_nuevo
    if cambio.campo == "fecha_hora_inicio":
        return (
            f"Reprogramado: {evento.titulo}\n"
            f"Antes: {_valor_fecha(anterior)}\n"
            f"Ahora: {fecha_legible(evento.fecha_hora_inicio, evento.hora_confirmada)}\n"
            f"Fuente: {cambio.fuente}"
        )
    if cambio.campo == "hora":
        return (
            f"Hora confirmada: {_encabezado(evento)}\n"
            f"Fuente: {cambio.fuente}"
        )
    if cambio.campo == "estado":
        return (
            f"Cambio de estado: {_encabezado(evento)}\n"
            f"{anterior or 'sin dato'} → {nuevo or 'sin dato'} (fuente: {cambio.fuente})"
        )
    if cambio.campo == "confianza":
        return (
            f"Confirmado por fuente oficial: {_encabezado(evento)}\n"
            f"Confianza: {anterior or 'sin dato'} → {nuevo or 'sin dato'} (fuente: {cambio.fuente})"
        )
    return (
        f"Cambio en {_encabezado(evento)}\n"
        f"{cambio.campo}: {anterior or 'sin dato'} → {nuevo or 'sin dato'} (fuente: {cambio.fuente})"
    )


def notificar_cambio(
    conn: sqlite3.Connection, evento: Event, cambio: EventChange, ahora: datetime
) -> int | None:
    """Aviso de un registro del historial. Clave `cambio:<change_id>`."""
    return db.crear_notificacion(
        conn,
        event_id=evento.id,
        tipo="cambio",
        clave=f"cambio:{cambio.id}",
        mensaje=_texto_cambio(evento, cambio),
        ahora=ahora,
    )


def _id_noticia(conn: sqlite3.Connection, noticia: NewsItem) -> int:
    """Id de la noticia en la base: el del modelo o, si no viene, el de (event_id, guid)."""
    if noticia.id is not None:
        return noticia.id
    for guardada in db.noticias_de(conn, noticia.event_id):
        if guardada.guid == noticia.guid and guardada.id is not None:
            return guardada.id
    raise ValueError(
        f"La noticia {noticia.guid!r} del evento {noticia.event_id} no está en la base: "
        "guardarla con db.insertar_noticia antes de notificar."
    )


def notificar_noticia(
    conn: sqlite3.Connection, evento: Event, noticia: NewsItem, ahora: datetime
) -> int | None:
    """Aviso de noticia relevante, con título y link. Clave `noticia:<news_id>`."""
    news_id = _id_noticia(conn, noticia)
    lineas = [f"Posible cambio: {_encabezado(evento)}", f"Noticia: {noticia.titulo}"]
    if noticia.medio:
        lineas[-1] += f" ({noticia.medio})"
    if noticia.keywords_detectadas:
        lineas.append("Palabras clave: " + ", ".join(noticia.keywords_detectadas))
    lineas.append(noticia.url)
    return db.crear_notificacion(
        conn,
        event_id=evento.id,
        tipo="noticia",
        clave=f"noticia:{news_id}",
        mensaje="\n".join(lineas),
        ahora=ahora,
    )


def notificar_clima(
    conn: sqlite3.Connection, evento: Event, riesgo: RiesgoClima, ahora: datetime
) -> int | None:
    """Aviso de riesgo climático. Clave `clima:<event_id>:<YYYY-MM-DD>` (día local del
    evento): un aviso por evento y fecha, aunque el pronóstico cambie de texto."""
    dia = evento.fecha_hora_inicio.astimezone(TZ).date().isoformat()
    resumen = riesgo.resumen or "riesgo climático"
    return db.crear_notificacion(
        conn,
        event_id=evento.id,
        tipo="clima",
        clave=f"clima:{evento.id}:{dia}",
        mensaje=f"Riesgo climático: {_encabezado(evento)}\nPronóstico: {resumen}",
        ahora=ahora,
    )
