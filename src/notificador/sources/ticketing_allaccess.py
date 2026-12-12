"""Fuente AllAccess (ticketera oficial): fecha y hora exactas de cada función.

1. `GET https://www.allaccess.com.ar/venue/{venue_slug}`: la página trae un JSON
   embebido en `App.bootstrapData({...}); App.start`. En
   `model.data.events.eventList[]` están los eventos del estadio
   (`id, link, name, description, status, venue`).
2. Se descartan los eventos con `link` o `name` que contengan algún término de
   `params.excluir_links` / `params.excluir_nombres` (paquetes VIP,
   estacionamiento) y se deduplica por `id` (el mismo evento aparece una vez por
   cada `link`, p. ej. el de los paquetes VIP).
3. Por cada evento: `GET https://www.allaccess.com.ar/event/{link}` →
   `model.data.shows[]` (`id`, `startDate` en ISO UTC). Un ítem por función, con
   hora confirmada.
4. Sin funciones publicadas (estado COMING_SOON, p. ej. Milo J), la fecha sale del
   texto de `description` ("5 de Junio") o, si no, del `link`
   ("milo-j-5-de-junio"), sin hora.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from notificador import fechas
from notificador.models import RawItem, SourceResult, Venue
from notificador.sources.base import Http, Source, armar_resultado, registrar

BASE = "https://www.allaccess.com.ar"
_BOOTSTRAP = re.compile(r"App\.bootstrapData\((\{.*\})\);\s*App\.start", re.DOTALL)
# Separadores entre el artista y el nombre de la gira: "U2: The Greatest…", "Karol G - Viajando…".
_SEPARADOR_GIRA = re.compile(r":| - | – ")


# ------------------------------------------------------------------ parseo puro


def url_venue(venue_slug: str) -> str:
    return f"{BASE}/venue/{venue_slug}"


def url_evento(link: str) -> str:
    return f"{BASE}/event/{link}"


def extraer_datos(html: str) -> dict[str, Any] | None:
    """Devuelve `model.data` del JSON embebido, o None si no está o está roto."""
    m = _BOOTSTRAP.search(html or "")
    if not m:
        return None
    try:
        datos = json.loads(m.group(1))
    except ValueError:
        return None
    if not isinstance(datos, dict):
        return None
    modelo = datos.get("model")
    data = modelo.get("data") if isinstance(modelo, dict) else None
    return data if isinstance(data, dict) else None


def parsear_venue(html: str) -> list[dict[str, Any]]:
    """Eventos crudos de `model.data.events.eventList` (sin filtrar). Roto → []."""
    data = extraer_datos(html)
    if data is None:
        return []
    eventos = data.get("events")
    lista = eventos.get("eventList") if isinstance(eventos, dict) else None
    if not isinstance(lista, list):
        return []
    return [e for e in lista if isinstance(e, dict)]


def _contiene_alguno(texto: str | None, terminos: list[str]) -> bool:
    texto = (texto or "").lower()
    return any(str(t).lower() in texto for t in terminos if str(t).strip())


def filtrar_eventos(eventos: list[dict[str, Any]], params: dict[str, Any]) -> list[dict[str, Any]]:
    """Aplica exclusiones, el filtro por estadio y la deduplicación por `id`.

    Las exclusiones van antes de deduplicar: así, si la entrada VIP de un evento
    apareciera antes que la principal, no se pierde la principal.
    """
    excluir_links = list(params.get("excluir_links") or [])
    excluir_nombres = list(params.get("excluir_nombres") or [])
    venue_id = params.get("venue_id")
    vistos: set[str] = set()
    salida: list[dict[str, Any]] = []
    for ev in eventos:
        if ev.get("id") is None or not ev.get("link"):
            continue
        if _contiene_alguno(ev.get("link"), excluir_links):
            continue
        if _contiene_alguno(ev.get("name"), excluir_nombres):
            continue
        # La página ya es la del estadio; si el evento trae el id de su venue y no
        # coincide con el configurado, se descarta por las dudas.
        ev_venue = ev.get("venue") if isinstance(ev.get("venue"), dict) else {}
        if venue_id is not None and ev_venue.get("id") is not None:
            if str(ev_venue["id"]) != str(venue_id):
                continue
        clave = str(ev["id"])
        if clave in vistos:
            continue
        vistos.add(clave)
        salida.append(ev)
    return salida


def parsear_shows(html: str) -> list[dict[str, Any]] | None:
    """Funciones de `model.data.shows`. None si la página no se pudo parsear."""
    data = extraer_datos(html)
    if data is None:
        return None
    shows = data.get("shows")
    if not isinstance(shows, list):
        return []
    return [s for s in shows if isinstance(s, dict)]


def artista(nombre: str) -> str:
    """Nombre del artista sin la gira: lo que va antes de ":" o " - "."""
    return _SEPARADOR_GIRA.split(nombre, maxsplit=1)[0].strip() or nombre.strip()


def items_de_evento(
    evento: dict[str, Any],
    shows: list[dict[str, Any]] | None,
    venue: Venue,
    ahora: datetime,
    fuente: str = "allaccess",
) -> list[RawItem]:
    """Arma los `RawItem` de un evento a partir de sus funciones.

    Con funciones: una por función, hora confirmada, `id_externo = "<evento>:<show>"`.
    Sin funciones (o con la página del evento ilegible): las fechas del texto de
    `description` o del `link`, sin hora, `id_externo = "<evento>:<YYYY-MM-DD>"`.
    """
    event_id = str(evento["id"])
    link = str(evento["link"])
    titulo = str(evento.get("name") or link).strip()
    url = url_evento(link)
    ev_venue = evento.get("venue") if isinstance(evento.get("venue"), dict) else {}
    comunes: dict[str, Any] = dict(
        fuente=fuente,
        venue_id=venue.id,
        tipo="recital",
        titulo=titulo,
        participantes=[artista(titulo)],
        url=url,
        url_entradas=url,
        venue_texto=ev_venue.get("name"),
        extra={"estado_allaccess": evento.get("status")},
    )

    items: list[RawItem] = []
    for show in shows or []:
        inicio_txt = show.get("startDate")
        if show.get("id") is None or not inicio_txt:
            continue
        try:
            inicio = fechas.desde_utc_iso(str(inicio_txt))
        except ValueError:
            continue
        items.append(
            RawItem(
                id_externo=f"{event_id}:{show['id']}",
                inicio=inicio,
                hora_confirmada=True,
                **comunes,
            )
        )
    if items:
        return items

    # Sin funciones: fecha anunciada en el texto ("5 de Junio") o en el link.
    dias = fechas.parsear_fechas_es(str(evento.get("description") or ""), ahora)
    if not dias:
        dias = fechas.parsear_fechas_es(link.replace("-", " "), ahora)
    for dia in dias:
        items.append(
            RawItem(
                id_externo=f"{event_id}:{dia.isoformat()}",
                inicio=fechas.solo_fecha(dia),
                hora_confirmada=False,
                **comunes,
            )
        )
    return items


# ------------------------------------------------------------------ fuente


@registrar
class AllAccess(Source):
    nombre = "allaccess"
    tipo_fuente = "ticketera"

    def fetch(self, venue: Venue, http: Http, ahora: datetime) -> SourceResult:
        params = self.cfg.params
        requests = 1
        crudos = parsear_venue(
            http.get_text(url_venue(params["venue_slug"]), respetar_robots=self.respetar_robots)
        )
        items: list[RawItem] = []
        for evento in filtrar_eventos(crudos, params):
            html = http.get_text(url_evento(str(evento["link"])), respetar_robots=self.respetar_robots)
            requests += 1
            items.extend(items_de_evento(evento, parsear_shows(html), venue, ahora, self.nombre))
        # total_parseados = eventos de eventList, antes de excluir y deduplicar.
        return armar_resultado(self.nombre, items, len(crudos), requests)
