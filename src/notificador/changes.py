"""Versión canónica de cada evento y registro de sus cambios.

Un evento reúne varias filas de `event_sources` (una por fuente e id externo). Este
módulo decide, con las filas **vigentes** y la configuración de `venue.fuentes`, qué
fecha, hora, estado y confianza tiene el evento, y deja en `event_changes` (más una
notificación) cada cambio relevante. Ninguna función hace `commit`.

Fila vigente: `visto_por_ultima_vez >= ultimo_ok[fuente]`. `ultimo_ok` es el último
momento en que cada fuente respondió bien (por defecto, `db.ultima_vista_por_fuente`).
Así una fuente caída no "borra" lo que informó antes, y una fuente que respondió bien
pero dejó de listar un evento deja de contar para ese evento.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta

from notificador import db, notificaciones
from notificador.fechas import TZ, desde_iso, iso
from notificador.models import Event, EventSource, NewsItem, RawItem, RiesgoClima, Venue

# Prioridad de una fuente que no figura en venues.yaml: la última de todas.
PRIORIDAD_DESCONOCIDA = 1000

ESTADOS_OFICIALES = ("cancelado", "suspendido", "reprogramado")

# Estados de fuente que significan "respondió bien": sus filas no refrescadas hoy
# dejan de ser vigentes.
ESTADOS_RESPONDIO = ("ok", "sin_eventos_venue")


# ------------------------------------------------------------------ utilidades


def config_fuente(venue: Venue, fuente: str) -> tuple[str, int, bool]:
    """(confianza, prioridad, habilitada) de una fuente según `venue.fuentes`.

    Una fuente que no está en la configuración cuenta como secundaria, de prioridad
    mínima y habilitada.
    """
    cfg = venue.fuente(fuente)
    if cfg is None:
        return "secundaria", PRIORIDAD_DESCONOCIDA, True
    return cfg.confianza, cfg.prioridad, cfg.habilitada


def rango(venue: Venue, fuente: str) -> tuple[int, int, str]:
    """Clave de orden de una fuente: oficiales antes que secundarias, después por
    prioridad ascendente y, para desempatar de forma estable, por nombre."""
    confianza, prioridad, _ = config_fuente(venue, fuente)
    return (0 if confianza == "oficial" else 1, prioridad, fuente)


def dia_local(dt: datetime) -> date:
    return dt.astimezone(TZ).date()


def _dias_entre(dt: datetime, dia: date) -> int:
    return abs((dia_local(dt) - dia).days)


def _medianoche(dia: date) -> datetime:
    return datetime(dia.year, dia.month, dia.day, tzinfo=TZ)


def ultimo_ok_guardado(conn: sqlite3.Connection) -> dict[str, datetime]:
    """Última vez que respondió bien cada fuente, según la base.

    Es el máximo entre lo último visto en sus filas y la `referencia` de la última
    corrida full en que respondió: si en esa corrida ya no listó un evento, sus filas
    viejas de ese evento no vuelven a contar.
    """
    ultimo_ok = db.ultima_vista_por_fuente(conn)
    for fuente, referencia in db.referencias_por_fuente(conn, ESTADOS_RESPONDIO).items():
        ultimo_ok[fuente] = max(referencia, ultimo_ok.get(fuente, referencia))
    return ultimo_ok


def filas_vigentes(
    conn: sqlite3.Connection,
    event_id: int,
    venue: Venue,
    ultimo_ok: dict[str, datetime] | None,
) -> list[EventSource]:
    """Filas vigentes del evento, de fuentes habilitadas, ordenadas por prioridad.

    Una fuente ausente de `ultimo_ok` no tiene referencia para descartarla: sus filas
    cuentan como vigentes. Las de fuentes deshabilitadas en venues.yaml no cuentan.
    """
    if ultimo_ok is None:
        ultimo_ok = db.ultima_vista_por_fuente(conn)
    vigentes = []
    for fila in db.fuentes_de(conn, event_id):
        _, _, habilitada = config_fuente(venue, fila.fuente)
        if not habilitada:
            continue
        referencia = ultimo_ok.get(fila.fuente)
        if referencia is None or fila.visto_por_ultima_vez >= referencia:
            vigentes.append(fila)
    return sorted(vigentes, key=lambda f: (rango(venue, f.fuente), f.id_externo))


def _registrar(
    conn: sqlite3.Connection,
    event_id: int,
    campo: str,
    anterior: object,
    nuevo: object,
    fuente: str,
    ahora: datetime,
) -> int:
    return db.registrar_cambio(conn, event_id, campo, anterior, nuevo, fuente, ahora)


def _notificar_cambios(
    conn: sqlite3.Connection, event_id: int, ids_cambio: list[int], ahora: datetime
) -> None:
    """Una notificación por registro, con el evento ya actualizado."""
    if not ids_cambio:
        return
    evento = db.obtener_evento(conn, event_id)
    for cambio_id in ids_cambio:
        cambio = db.obtener_cambio(conn, cambio_id)
        if evento is not None and cambio is not None:
            notificaciones.notificar_cambio(conn, evento, cambio, ahora)


# ------------------------------------------------------------------ canónico


def aplicar_canonico(
    conn: sqlite3.Connection,
    event_id: int,
    venue: Venue,
    ahora: datetime,
    *,
    ultimo_ok: dict[str, datetime] | None = None,
    es_nuevo: bool = False,
) -> list[int]:
    """Recalcula la versión canónica del evento y devuelve los ids de `event_changes`
    creados. Con `es_nuevo=True` ajusta los campos sin registrar cambios ni notificar."""
    return _aplicar(conn, event_id, venue, ahora, ultimo_ok=ultimo_ok, es_nuevo=es_nuevo)


def _aplicar(
    conn: sqlite3.Connection,
    event_id: int,
    venue: Venue,
    ahora: datetime,
    *,
    ultimo_ok: dict[str, datetime] | None,
    es_nuevo: bool,
    items: list[RawItem] | None = None,
) -> list[int]:
    """Implementación de `aplicar_canonico`.

    `items` (opcional, lo pasa `dedup.consolidar`): los ítems de esta corrida que
    cayeron en el evento. Sirven para lo que `event_sources` no guarda: los
    participantes de la fila que manda y la URL de entradas.
    """
    evento = db.obtener_evento(conn, event_id)
    if evento is None:
        return []
    filas = filas_vigentes(conn, event_id, venue, ultimo_ok)
    if not filas:
        return []  # regla: sin filas vigentes, el evento no se toca

    oficiales = [f for f in filas if config_fuente(venue, f.fuente)[0] == "oficial"]
    if evento.confianza == "oficial" and not oficiales:
        # Nunca se baja de oficial a secundaria: si ninguna fuente oficial lo sigue
        # listando, el evento queda como está y aparece en `eventos_no_listados`.
        return []
    confianza = "oficial" if oficiales else "secundaria"
    nivel = oficiales or filas  # ya ordenadas por prioridad
    lider = nivel[0]

    # Día: el de la fila que manda. Hora: la de la fila de menor prioridad con hora
    # confirmada para ese mismo día; si ninguna la tiene, 00:00 sin hora. En un partido
    # el día sin hora es tentativo (cada fuente pone el suyo), así que una hora confirmada
    # a pocos días trae también su día.
    tolerancia = venue.dedup.tolerancia_dias_partido if evento.tipo == "partido" else 0
    dia = dia_local(lider.fecha_hora_reportada)
    dejados = _dias_dejados(conn, event_id, lider.fuente) - {dia}
    con_hora = next(
        (
            f
            for f in nivel
            if f.hora_confirmada
            and _dias_entre(f.fecha_hora_reportada, dia) <= tolerancia
            and dia_local(f.fecha_hora_reportada) not in dejados
        ),
        None,
    )
    if con_hora is not None:
        inicio, hora_confirmada = con_hora.fecha_hora_reportada.astimezone(TZ), True
        dia = dia_local(inicio)
    else:
        inicio, hora_confirmada = _medianoche(dia), False

    dia_anterior = dia_local(evento.fecha_hora_inicio)
    # Un cambio corto de un partido puede ser solo la fecha tentativa que se afina. Si
    # estaba suspendido o cancelado, es siempre una fecha nueva.
    ajuste = (
        evento.tipo == "partido"
        and evento.estado not in ("suspendido", "cancelado")
        and _dias_entre(evento.fecha_hora_inicio, dia) <= tolerancia
    )
    if not hora_confirmada and evento.hora_confirmada:
        # Nunca se pierde una hora conocida si el día no cambió, o si el cambio es un
        # ajuste y alguna fila (aunque hoy no sea vigente) sigue informando ese día, salvo
        # que lo haya dejado la fuente que manda.
        if dia == dia_anterior or (
            ajuste
            and dia_anterior not in dejados
            and any(
                dia_local(f.fecha_hora_reportada) == dia_anterior
                for f in db.fuentes_de(conn, event_id)
            )
        ):
            inicio, hora_confirmada, dia = evento.fecha_hora_inicio, True, dia_anterior

    estado = evento.estado
    ids_cambio: list[int] = []
    pendientes: list[tuple[str, object, object, str]] = []  # (campo, anterior, nuevo, fuente)

    cambia_dia = dia != dia_anterior
    cambia_hora = (
        evento.hora_confirmada and hora_confirmada and inicio != evento.fecha_hora_inicio
    )
    if (cambia_dia or cambia_hora) and not (ajuste and not evento.hora_confirmada):
        fuente = con_hora.fuente if con_hora is not None else lider.fuente
        pendientes.append(
            ("fecha_hora_inicio", iso(evento.fecha_hora_inicio), iso(inicio), fuente)
        )
        if not es_nuevo:
            estado = "reprogramado"  # sin registro aparte: lo explica el de la fecha
    elif not evento.hora_confirmada and hora_confirmada:
        fuente = con_hora.fuente if con_hora is not None else lider.fuente
        pendientes.append(("hora", iso(evento.fecha_hora_inicio), iso(inicio), fuente))

    if ajuste and estado == "finalizado" and inicio != evento.fecha_hora_inicio:
        # Se dio por jugado en una fecha tentativa y la nueva todavía no pasó.
        movido = evento.model_copy(
            update={"fecha_hora_inicio": inicio, "hora_confirmada": hora_confirmada}
        )
        if _fin_segun_filas(conn, movido, venue) >= ahora:
            estado = "confirmado"

    # Estado informado por una fuente oficial vigente (la de menor prioridad que lo informe).
    reporte = next((f for f in oficiales if f.estado_reportado in ESTADOS_OFICIALES), None)
    if reporte is not None and reporte.estado_reportado != estado:
        pendientes.append(("estado", evento.estado, reporte.estado_reportado, reporte.fuente))
        estado = reporte.estado_reportado

    if evento.confianza == "secundaria" and confianza == "oficial":
        pendientes.append(("confianza", "secundaria", "oficial", lider.fuente))

    # Campos a actualizar (título y participantes cambian en silencio).
    campos: dict[str, object] = {}
    if inicio != evento.fecha_hora_inicio:
        campos["fecha_hora_inicio"] = inicio
    if hora_confirmada != evento.hora_confirmada:
        campos["hora_confirmada"] = hora_confirmada
    if estado != evento.estado:
        campos["estado"] = estado
    if confianza != evento.confianza:
        campos["confianza"] = confianza
    if lider.titulo_reportado and lider.titulo_reportado != evento.titulo:
        campos["titulo"] = lider.titulo_reportado
    if items:
        campos.update(_campos_de_items(evento, lider, items, venue))
    if campos:
        db.actualizar_evento(conn, event_id, ahora, **campos)

    if es_nuevo:
        return []
    for campo, anterior, nuevo, fuente in pendientes:
        ids_cambio.append(_registrar(conn, event_id, campo, anterior, nuevo, fuente, ahora))
    _notificar_cambios(conn, event_id, ids_cambio, ahora)
    return ids_cambio


def anotar_dia_dejado(
    conn: sqlite3.Connection, event_id: int, item: RawItem, ahora: datetime
) -> None:
    """Deja en el historial (sin avisar) que una fuente dejó un día que había dado por firme.

    Se llama antes de guardar el ítem. Un día es firme si la fuente le había puesto hora o si
    el partido está suspendido o cancelado. Otra fuente desactualizada puede seguir informando
    ese día durante semanas: la anotación evita que la fecha vuelva atrás.
    """
    previa = db.buscar_fuente(conn, item.fuente, item.id_externo)
    if previa is None or dia_local(previa.fecha_hora_reportada) == dia_local(item.inicio):
        return
    evento = db.obtener_evento(conn, event_id)
    estados = {evento.estado} | {f.estado_reportado for f in db.fuentes_de(conn, event_id)}
    if previa.hora_confirmada:
        dejado = previa.fecha_hora_reportada
    elif estados & {"suspendido", "cancelado"}:
        dejado = evento.fecha_hora_inicio
    else:
        return
    _registrar(conn, event_id, "dia_dejado", iso(dejado), iso(item.inicio), item.fuente, ahora)


def _dias_dejados(conn: sqlite3.Connection, event_id: int, fuente: str) -> set[date]:
    return {
        dia_local(desde_iso(c.valor_anterior))
        for c in db.cambios_de(conn, event_id)
        if c.campo == "dia_dejado" and c.fuente == fuente
    }


def _campos_de_items(
    evento: Event, lider: EventSource, items: list[RawItem], venue: Venue
) -> dict[str, object]:
    """Participantes de la fila que manda y URL de entradas por prioridad."""
    campos: dict[str, object] = {}
    del_lider = next(
        (i for i in items if (i.fuente, i.id_externo) == (lider.fuente, lider.id_externo)),
        None,
    )
    if del_lider is not None and del_lider.participantes:
        if list(del_lider.participantes) != list(evento.artistas_o_equipos):
            campos["artistas_o_equipos"] = list(del_lider.participantes)

    # URL de entradas: la primera disponible por prioridad entre los ítems de esta
    # corrida. Pisa la guardada solo si no había o si la trae la fuente que manda (o
    # una de prioridad igual o mejor), para no oscilar cuando una fuente falla un día.
    con_url = sorted((i for i in items if i.url_entradas), key=lambda i: rango(venue, i.fuente))
    if con_url:
        mejor = con_url[0]
        if mejor.url_entradas != evento.url_entradas and (
            not evento.url_entradas or rango(venue, mejor.fuente) <= rango(venue, lider.fuente)
        ):
            campos["url_entradas"] = mejor.url_entradas
    return campos


# ------------------------------------------------------------------ estados


def _fin_estimado(evento: Event, venue: Venue) -> datetime:
    """Momento en que el evento seguro terminó.

    Con hora: inicio + duración del tipo. Sin hora confirmada (00:00 por convención)
    se toma el fin del día local + duración, para no darlo por terminado la misma
    madrugada del día del evento.
    """
    duracion = timedelta(hours=venue.duracion_horas.get(evento.tipo, 3.0))
    if evento.hora_confirmada:
        return evento.fecha_hora_inicio + duracion
    return _medianoche(dia_local(evento.fecha_hora_inicio) + timedelta(days=1)) + duracion


def _fin_segun_filas(conn: sqlite3.Connection, evento: Event, venue: Venue) -> datetime:
    """`_fin_estimado`, salvo en un partido sin hora confirmada: cada fuente informa su día
    tentativo, así que termina después del más tardío (dentro de la tolerancia)."""
    fin = _fin_estimado(evento, venue)
    if evento.tipo != "partido" or evento.hora_confirmada:
        return fin
    dia = dia_local(evento.fecha_hora_inicio)
    demoras = [
        dia_local(f.fecha_hora_reportada) - dia for f in db.fuentes_de(conn, evento.id)
    ]
    tolerancia = timedelta(days=venue.dedup.tolerancia_dias_partido)
    return fin + max((d for d in demoras if timedelta(0) <= d <= tolerancia), default=timedelta(0))


def marcar_finalizados(conn: sqlite3.Connection, venue: Venue, ahora: datetime) -> list[int]:
    """Pasa a `finalizado` los eventos ya terminados (no finalizados ni cancelados).

    Registra `campo="estado"` con fuente "sistema", sin notificación. Devuelve los ids
    de los eventos marcados.
    """
    marcados = []
    for evento in db.listar_eventos(conn, venue_id=venue.id):
        if evento.estado in ("finalizado", "cancelado"):
            continue
        if _fin_segun_filas(conn, evento, venue) < ahora:
            db.actualizar_evento(conn, evento.id, ahora, estado="finalizado")
            _registrar(conn, evento.id, "estado", evento.estado, "finalizado", "sistema", ahora)
            marcados.append(evento.id)
    return marcados


def marcar_posible_cambio(
    conn: sqlite3.Connection, event_id: int, noticia: NewsItem, ahora: datetime
) -> int | None:
    """Una noticia relevante pasa un evento `confirmado` a `posible_cambio`.

    Nunca toca la fecha. Devuelve el id del registro, o None si el estado no era
    `confirmado`. No crea notificación (la crea `notificar_noticia`).
    """
    evento = db.obtener_evento(conn, event_id)
    if evento is None or evento.estado != "confirmado":
        return None
    db.actualizar_evento(conn, event_id, ahora, estado="posible_cambio")
    return _registrar(conn, event_id, "estado", "confirmado", "posible_cambio", "google_news", ahora)


def registrar_riesgo(
    conn: sqlite3.Connection, event_id: int, riesgo: RiesgoClima, ahora: datetime
) -> bool:
    """Guarda el resumen del riesgo climático (o NULL si no hay riesgo).

    Devuelve True solo si el texto cambió y ahora hay riesgo (hay que avisar).
    """
    evento = db.obtener_evento(conn, event_id)
    if evento is None:
        return False
    nuevo = (riesgo.resumen or "riesgo climático") if riesgo.hay_riesgo else None
    if nuevo == evento.riesgo_climatico:
        return False
    db.actualizar_evento(conn, event_id, ahora, riesgo_climatico=nuevo)
    return nuevo is not None


def _es_futuro(evento: Event, ahora: datetime) -> bool:
    """Sin hora confirmada, el evento de hoy cuenta como futuro todo el día."""
    if evento.hora_confirmada:
        return evento.fecha_hora_inicio >= ahora
    return dia_local(evento.fecha_hora_inicio) >= dia_local(ahora)


def eventos_no_listados(
    conn: sqlite3.Connection,
    venue: Venue,
    ahora: datetime,
    ultimo_ok: dict[str, datetime] | None = None,
) -> list[int]:
    """Eventos futuros de confianza oficial que ya ninguna fuente oficial lista
    (sin filas oficiales vigentes). Se omiten los cancelados: es normal que salgan
    de las agendas."""
    if ultimo_ok is None:
        ultimo_ok = db.ultima_vista_por_fuente(conn)
    resultado = []
    for evento in db.listar_eventos(conn, venue_id=venue.id):
        if evento.confianza != "oficial" or evento.estado in ("cancelado", "finalizado"):
            continue
        if not _es_futuro(evento, ahora):
            continue
        filas = filas_vigentes(conn, evento.id, venue, ultimo_ok)
        if not any(config_fuente(venue, f.fuente)[0] == "oficial" for f in filas):
            resultado.append(evento.id)
    return resultado
