"""Fuente River Plate oficial (fútbol): API de partidos del sitio riverplate.com.

`GET https://www.riverplate.com/api/v1/sports/opta/matches?sport_id=1&month={m}&year={y}&limit=31`
devuelve `{"success": true, "data": [...]}` con los partidos de River de ese mes (de local y
de visitante). Se piden el mes de `ahora` y los `params.meses_adelante` siguientes.

Campos usados de cada partido: `match_date` ("YYYY-MM-DD HH:MM:SS", hora local sin zona),
`home_team_name`, `away_team_name`, `match_status` (scheduled | finished | live),
`venue_name`, `venue_city`, `tournament_name`, `slug`, `opta_match_id`, `date_unassigned`
y `schedule_unassigned`.

El filtro por estadio es `coincide_exacto(venue_name, venue, venue_city)`: nunca por
localía ni por "contiene", porque la API llama "Estadio Monumental Presidente Perón" al
estadio de Instituto en Córdoba.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from notificador.fechas import a_local, local_naive, solo_fecha
from notificador.models import EstadoReportado, RawItem, SourceResult, Venue
from notificador.sources.base import Http, armar_resultado, registrar
from notificador.sources.football_base import FootballSource, item_partido
from notificador.venue_match import coincide_exacto

BASE = "https://www.riverplate.com"
MESES_ADELANTE_POR_DEFECTO = 5

# `match_status` de la API → `estado_reportado`. Solo se conocen scheduled, live y
# finished; cualquier otro valor se trata como programado.
_ESTADOS: dict[str, EstadoReportado] = {"finished": "finalizado"}


# ------------------------------------------------------------------ parseo puro


def url_mes(mes: int, anio: int) -> str:
    """URL de los partidos de un mes (el mes va sin cero a la izquierda)."""
    return f"{BASE}/api/v1/sports/opta/matches?sport_id=1&month={mes}&year={anio}&limit=31"


def meses_a_pedir(ahora: datetime, meses_adelante: int) -> list[tuple[int, int]]:
    """(mes, año) del mes de `ahora` y de los `meses_adelante` siguientes."""
    local = a_local(ahora)
    mes, anio = local.month, local.year
    meses: list[tuple[int, int]] = []
    for _ in range(max(0, meses_adelante) + 1):
        meses.append((mes, anio))
        mes += 1
        if mes > 12:
            mes, anio = 1, anio + 1
    return meses


def parsear_mes(texto: str) -> list[dict[str, Any]]:
    """Partidos de una respuesta. JSON roto o sin lista `data` → []."""
    try:
        datos = json.loads(texto)
    except ValueError:
        return []
    if not isinstance(datos, dict):
        return []
    partidos = datos.get("data")
    if not isinstance(partidos, list):
        return []
    return [p for p in partidos if isinstance(p, dict)]


def _texto(valor: Any) -> str:
    return valor.strip() if isinstance(valor, str) else ""


def parsear_partido(partido: dict[str, Any], venue: Venue, fuente: str = "river_oficial") -> RawItem | None:
    """Convierte un partido en `RawItem` (sin filtrar por estadio). None si faltan datos."""
    local = _texto(partido.get("home_team_name"))
    visitante = _texto(partido.get("away_team_name"))
    id_externo = _texto(str(partido.get("opta_match_id") or "")) or _texto(partido.get("slug"))
    fecha_texto = _texto(partido.get("match_date"))
    if not (local and visitante and id_externo and fecha_texto):
        return None

    # Con fecha u horario sin asignar, la hora publicada es provisoria: se descarta y
    # el partido queda a las 00:00 del día informado.
    hora_confirmada = not (partido.get("date_unassigned") or partido.get("schedule_unassigned"))
    try:
        inicio = local_naive(fecha_texto) if hora_confirmada else solo_fecha(fecha_texto)
    except ValueError:
        return None

    estado = _ESTADOS.get(_texto(partido.get("match_status")).lower(), "programado")
    return item_partido(
        fuente=fuente,
        id_externo=id_externo,
        venue=venue,
        local=local,
        visitante=visitante,
        inicio=inicio,
        hora_confirmada=hora_confirmada,
        competicion=_texto(partido.get("tournament_name")) or None,
        # La API no trae la URL pública del partido y no se deduce una: queda sin URL.
        url=None,
        venue_texto=_texto(partido.get("venue_name")) or None,
        estado_reportado=estado,
    )


def filtrar_venue(
    partidos: list[dict[str, Any]], venue: Venue, fuente: str = "river_oficial"
) -> list[RawItem]:
    """Ítems jugados en el estadio (nombre y ciudad exactos), sin repetir partidos."""
    items: list[RawItem] = []
    vistos: set[str] = set()
    for partido in partidos:
        if not coincide_exacto(partido.get("venue_name"), venue, partido.get("venue_city")):
            continue
        item = parsear_partido(partido, venue, fuente)
        if item is None or item.id_externo in vistos:
            continue
        vistos.add(item.id_externo)
        items.append(item)
    return items


# ------------------------------------------------------------------------ fuente


@registrar
class RiverOficial(FootballSource):
    nombre = "river_oficial"

    def fetch(self, venue: Venue, http: Http, ahora: datetime) -> SourceResult:
        meses_adelante = int(self.cfg.params.get("meses_adelante", MESES_ADELANTE_POR_DEFECTO))
        partidos: list[dict[str, Any]] = []
        requests = 0
        for mes, anio in meses_a_pedir(ahora, meses_adelante):
            texto = http.get_text(url_mes(mes, anio), respetar_robots=self.respetar_robots)
            requests += 1
            partidos.extend(parsear_mes(texto))

        items = filtrar_venue(partidos, venue, self.nombre)
        return armar_resultado(self.nombre, items, len(partidos), requests)
