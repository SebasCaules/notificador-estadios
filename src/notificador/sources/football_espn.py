"""Fuente ESPN (fútbol): calendario de cada equipo en espn.com.ar.

Por cada equipo de `params.equipos` (`{id, slug}`) se pide
`GET https://www.espn.com.ar/futbol/equipo/calendario/_/id/{id}/{slug}`. La página trae
los datos embebidos en un `<script>` como `window['__espnfitt__'] = {...};`. Los partidos
próximos están en `page.content.fixtures.events[]`; la página de resultados del mismo
equipo tiene la misma estructura bajo `page.content.results.events[]`.

Campos usados de cada evento (estructura confirmada con los fixtures del 2026-12-12):
`id`, `date` (ISO UTC, "2027-01-19T20:00Z"), `tbd` (True = la hora publicada es ficticia),
`completed`, `teams[]` (`displayName`, `isHome`), `league`, `venue.fullName`,
`venue.address.city`, `link` (relativo) y `status.detail`.

El filtro por estadio es `coincide_exacto(venue.fullName, venue, venue.address.city)`:
nunca por localía, porque River juega de local en otros estadios y otros equipos llaman
"Monumental" a los suyos ("Monumental Presidente Perón", de Córdoba).
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from notificador.fechas import desde_utc_iso, solo_fecha
from notificador.models import EstadoReportado, RawItem, SourceResult, Venue
from notificador.sources.base import Http, armar_resultado, registrar
from notificador.sources.football_base import FootballSource, item_partido
from notificador.venue_match import coincide_exacto, normalizar

BASE = "https://www.espn.com.ar"

_RE_DATOS = re.compile(r"window\['__espnfitt__'\]\s*=\s*(\{.*?\});\s*</script>", re.DOTALL)

# `status.detail` (normalizado) de un partido no jugado → `estado_reportado`. Un partido
# con `completed` es siempre "finalizado"; cualquier otro detalle se trata como programado.
_ESTADOS_DETALLE: list[tuple[str, EstadoReportado]] = [
    ("aplazado", "reprogramado"),
    ("postergado", "reprogramado"),
    ("postponed", "reprogramado"),
    ("suspendido", "suspendido"),
    ("suspended", "suspendido"),
    ("cancelado", "cancelado"),
    ("canceled", "cancelado"),
    ("cancelled", "cancelado"),
]


# ------------------------------------------------------------------ parseo puro


def url_calendario(equipo_id: int | str, slug: str) -> str:
    """URL del calendario (partidos próximos) de un equipo."""
    return f"{BASE}/futbol/equipo/calendario/_/id/{equipo_id}/{slug}"


def extraer_eventos(html: str, clave: str = "fixtures") -> list[dict[str, Any]] | None:
    """Eventos de `page.content.<clave>.events` de una página de ESPN.

    Devuelve None si la página no se pudo interpretar (sin el JSON embebido, JSON roto o
    sin la clave esperada) y `[]` si se interpretó bien pero el equipo no tiene partidos.
    `clave` es "fixtures" en el calendario y "results" en la página de resultados.
    """
    m = _RE_DATOS.search(html or "")
    if not m:
        return None
    try:
        datos = json.loads(m.group(1))
    except ValueError:
        return None
    try:
        bloque = datos["page"]["content"][clave]
    except (KeyError, TypeError):
        return None
    if not isinstance(bloque, dict):
        return None
    eventos = bloque.get("events")
    if not isinstance(eventos, list):
        return None
    return [e for e in eventos if isinstance(e, dict)]


def _texto(valor: Any) -> str:
    return valor.strip() if isinstance(valor, str) else ""


def _venue_de(evento: dict[str, Any]) -> tuple[str, str]:
    """(nombre del estadio, ciudad) tal como los escribe ESPN; cadenas vacías si faltan."""
    datos = evento.get("venue")
    if not isinstance(datos, dict):
        return "", ""
    direccion = datos.get("address")
    ciudad = _texto(direccion.get("city")) if isinstance(direccion, dict) else ""
    return _texto(datos.get("fullName")), ciudad


def _equipos(evento: dict[str, Any]) -> tuple[str, str] | None:
    """(local, visitante) según `isHome`. None si no hay exactamente un local y un visitante."""
    equipos = [t for t in evento.get("teams") or [] if isinstance(t, dict)]
    if len(equipos) != 2:
        return None
    locales = [t for t in equipos if t.get("isHome") is True]
    visitantes = [t for t in equipos if t.get("isHome") is not True]
    if len(locales) != 1 or len(visitantes) != 1:
        return None
    local = _texto(locales[0].get("displayName"))
    visitante = _texto(visitantes[0].get("displayName"))
    if not (local and visitante):
        return None
    return local, visitante


def _estado(evento: dict[str, Any]) -> EstadoReportado:
    if evento.get("completed") is True:
        return "finalizado"
    estado = evento.get("status")
    detalle = normalizar(_texto(estado.get("detail"))) if isinstance(estado, dict) else ""
    for palabra, valor in _ESTADOS_DETALLE:
        if f" {palabra} " in f" {detalle} ":
            return valor
    return "programado"


def parsear_evento(evento: dict[str, Any], venue: Venue, fuente: str = "espn") -> RawItem | None:
    """Convierte un evento de ESPN en `RawItem` (sin filtrar por estadio). None si faltan datos."""
    id_externo = _texto(str(evento.get("id") or ""))
    fecha_texto = _texto(evento.get("date"))
    equipos = _equipos(evento)
    if not (id_externo and fecha_texto and equipos):
        return None
    try:
        inicio = desde_utc_iso(fecha_texto)
    except ValueError:
        return None

    # Con `tbd`, ESPN publica una hora ficticia: se descarta y el partido queda a las 00:00
    # del día local que resulta de convertir `date` (20:00Z → 17:00 locales del mismo día).
    hora_confirmada = evento.get("tbd") is not True
    if not hora_confirmada:
        inicio = solo_fecha(inicio)

    link = _texto(evento.get("link"))
    url = (BASE + link if link.startswith("/") else link) or None
    nombre_venue, _ = _venue_de(evento)
    local, visitante = equipos
    return item_partido(
        fuente=fuente,
        id_externo=id_externo,
        venue=venue,
        local=local,
        visitante=visitante,
        inicio=inicio,
        hora_confirmada=hora_confirmada,
        competicion=_texto(evento.get("league")) or None,
        url=url,
        venue_texto=nombre_venue or None,
        estado_reportado=_estado(evento),
    )


def filtrar_venue(
    eventos: list[dict[str, Any]], venue: Venue, fuente: str = "espn"
) -> list[RawItem]:
    """Ítems jugados en el estadio (nombre y ciudad exactos), sin repetir partidos.

    Un mismo partido puede aparecer en el calendario de los dos equipos: se deduplica por `id`.
    """
    items: list[RawItem] = []
    vistos: set[str] = set()
    for evento in eventos:
        nombre, ciudad = _venue_de(evento)
        if not coincide_exacto(nombre, venue, ciudad or None):
            continue
        item = parsear_evento(evento, venue, fuente)
        if item is None or item.id_externo in vistos:
            continue
        vistos.add(item.id_externo)
        items.append(item)
    return items


# ------------------------------------------------------------------------ fuente


@registrar
class Espn(FootballSource):
    nombre = "espn"

    def fetch(self, venue: Venue, http: Http, ahora: datetime) -> SourceResult:
        eventos: list[dict[str, Any]] = []
        total_parseados = 0
        requests = 0
        for equipo in self.cfg.params.get("equipos") or []:
            url = url_calendario(equipo["id"], equipo["slug"])
            html = http.get_text(url, respetar_robots=self.respetar_robots)
            requests += 1
            leidos = extraer_eventos(html, "fixtures")
            if leidos is None:
                continue  # página no interpretable: no suma a total_parseados
            eventos.extend(leidos)
            # Decisión: un equipo sin partidos próximos (la Selección fuera de temporada)
            # con la clave `fixtures` presente cuenta como 1 leído, porque el parser
            # funcionó. Así la fuente no queda en `vacia` (que significa "parser roto")
            # cuando simplemente no hay partidos programados.
            total_parseados += len(leidos) or 1

        items = filtrar_venue(eventos, venue, self.nombre)
        return armar_resultado(self.nombre, items, total_parseados, requests)
