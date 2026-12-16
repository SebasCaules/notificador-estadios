"""Fuente TheSportsDB (fútbol, secundaria).

Por cada equipo de `params.equipos` se consulta
`https://www.thesportsdb.com/api/v1/json/{api_key}/eventsnext.php?id={idTeam}`.
La respuesta trae `events` (puede ser `null`). Con la key gratuita ("123") solo
devuelve el próximo partido de cada equipo, así que sirve como verificación
cruzada, no como calendario completo. Entre temporadas `events` viene en `null`
para todos los equipos: es una respuesta válida sin partidos, no una falla.

El filtro por estadio es por identificador: `idVenue == params.venue_id`.

No depende de `football_base` (se escribía en paralelo): arma el `RawItem`
directamente con la misma convención de título (`"{local} vs {visitante}"`).
"""

from __future__ import annotations

from datetime import datetime, time, timezone
from typing import Any
from zoneinfo import ZoneInfo

from notificador.models import RawItem, SourceResult, Venue
from notificador.sources.base import Http, Source, armar_resultado, registrar

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
URL_EVENTSNEXT = "https://www.thesportsdb.com/api/v1/json/{api_key}/eventsnext.php?id={id_equipo}"

# Valores de `strStatus` que indican partido terminado.
ESTADOS_FINALIZADO = {"FT", "AET", "PEN"}


# ------------------------------------------------------------------ parseo puro


def leer_eventos(datos: Any) -> list[dict[str, Any]]:
    """Extrae la lista de eventos de una respuesta de TheSportsDB.

    `eventsnext.php` usa la clave `events` y `eventslast.php` la clave `results`;
    cualquiera de las dos puede venir en `null`. Una estructura inesperada
    devuelve `[]` (así el resultado queda `vacia` y se nota que algo cambió).
    """
    if not isinstance(datos, dict):
        return []
    for clave in ("events", "results"):
        lista = datos.get(clave)
        if isinstance(lista, list):
            return [ev for ev in lista if isinstance(ev, dict)]
    return []


def sin_partidos(datos: Any) -> bool:
    """True si la respuesta es válida y dice que no hay partidos (`null` o lista vacía).

    Distingue «el equipo no tiene próximos partidos» de una estructura inesperada.
    """
    if not isinstance(datos, dict):
        return False
    claves = [clave for clave in ("events", "results") if clave in datos]
    return bool(claves) and all(datos[clave] is None or datos[clave] == [] for clave in claves)


def es_del_estadio(evento: dict[str, Any], venue_id_tsdb: str) -> bool:
    """True si el `idVenue` del evento es el del estadio (comparado como texto)."""
    id_venue = evento.get("idVenue")
    return id_venue not in (None, "") and str(id_venue) == str(venue_id_tsdb)


def inicio_evento(evento: dict[str, Any]) -> tuple[datetime, bool] | None:
    """Devuelve (inicio en hora de Buenos Aires, hora_confirmada).

    `strTimestamp` viene en UTC sin zona ("2026-12-12T22:00:00"). Si falta, se
    usa `dateEvent` + `strTime` (también UTC); si solo hay `dateEvent`, el
    partido queda a las 00:00 locales sin hora confirmada.
    """
    marca = (evento.get("strTimestamp") or "").strip()
    if not marca:
        fecha = (evento.get("dateEvent") or "").strip()
        hora = (evento.get("strTime") or "").strip()
        if fecha and hora:
            marca = f"{fecha}T{hora}"
        elif fecha:
            try:
                dia = datetime.strptime(fecha, "%Y-%m-%d").date()
            except ValueError:
                return None
            return datetime.combine(dia, time(0, 0), tzinfo=TZ), False
        else:
            return None
    try:
        dt = datetime.fromisoformat(marca)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(TZ), True


def estado_reportado(evento: dict[str, Any]) -> str:
    """`strPostponed == "yes"` → reprogramado; FT/AET/PEN → finalizado."""
    if str(evento.get("strPostponed") or "").strip().lower() == "yes":
        return "reprogramado"
    if str(evento.get("strStatus") or "").strip().upper() in ESTADOS_FINALIZADO:
        return "finalizado"
    return "programado"


def evento_a_item(evento: dict[str, Any], venue: Venue, fuente: str) -> RawItem | None:
    """Convierte un evento de TheSportsDB en `RawItem`. None si faltan datos clave."""
    id_evento = str(evento.get("idEvent") or "").strip()
    local = (evento.get("strHomeTeam") or "").strip()
    visitante = (evento.get("strAwayTeam") or "").strip()
    inicio = inicio_evento(evento)
    if not id_evento or not local or not visitante or inicio is None:
        return None
    dt, hora_confirmada = inicio
    return RawItem(
        fuente=fuente,
        id_externo=id_evento,
        venue_id=venue.id,
        tipo="partido",
        titulo=f"{local} vs {visitante}",
        participantes=[local, visitante],
        inicio=dt,
        hora_confirmada=hora_confirmada,
        estado_reportado=estado_reportado(evento),
        url=None,  # el plan no fija una URL de página de evento para esta fuente
        venue_texto=evento.get("strVenue") or None,
        extra={"competicion": evento.get("strLeague") or None},
    )


def parsear_respuesta(
    datos: Any, venue: Venue, venue_id_tsdb: str, fuente: str = "thesportsdb"
) -> tuple[list[RawItem], int]:
    """Parsea una respuesta (JSON ya decodificado).

    Devuelve (ítems del estadio, cantidad de eventos leídos antes de filtrar).
    """
    eventos = leer_eventos(datos)
    items: list[RawItem] = []
    for ev in eventos:
        if not es_del_estadio(ev, venue_id_tsdb):
            continue
        item = evento_a_item(ev, venue, fuente)
        if item is not None:
            items.append(item)
    return items, len(eventos)


# ----------------------------------------------------------------------- fuente


@registrar
class TheSportsDB(Source):
    nombre = "thesportsdb"
    tipo_fuente = "futbol"

    def fetch(self, venue: Venue, http: Http, ahora: datetime) -> SourceResult:
        params = self.cfg.params
        api_key = str(params.get("api_key") or "123")
        venue_id_tsdb = str(params.get("venue_id") or "")
        equipos = params.get("equipos") or []

        items: list[RawItem] = []
        vistos: set[str] = set()
        total = 0
        requests = 0
        sin_proximos = 0
        for id_equipo in equipos:
            url = URL_EVENTSNEXT.format(api_key=api_key, id_equipo=id_equipo)
            datos = http.get_json(url, respetar_robots=self.respetar_robots)
            requests += 1
            nuevos, leidos = parsear_respuesta(datos, venue, venue_id_tsdb, self.nombre)
            total += leidos
            sin_proximos += sin_partidos(datos)
            # Un mismo partido puede aparecer en el calendario de dos equipos.
            for item in nuevos:
                if item.id_externo not in vistos:
                    vistos.add(item.id_externo)
                    items.append(item)
        res = armar_resultado(self.nombre, items, total, requests)
        if requests and sin_proximos == requests:
            # Todas las respuestas son válidas y ninguna trae partidos (receso).
            res.estado = "sin_eventos_venue"
            res.detalle = "ningún equipo tiene próximos partidos publicados"
        return res
