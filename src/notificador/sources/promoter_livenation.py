"""Fuente Live Nation (promotora): buscador JSON de livenation.lat.

`GET https://www.livenation.lat/__api/search/events?location=<ciudad>` devuelve
`{"total": N, "documents": [...]}`; las páginas siguientes se piden con
`&page=2`, `&page=3`… mientras lo acumulado sea menor que `total` y la página
traiga documentos. Se filtra por `venue.id == params.venue_id`.

`eventDate` termina en `Z` pero es la fecha LOCAL del show a las 00:00 (la hora
real, si se conoce, viene aparte en `showTime` como "HH:MM"); por eso se toma
solo la parte `YYYY-MM-DD` y no se convierte desde UTC.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from notificador.models import RawItem, SourceResult, Venue
from notificador.sources.base import Http, Source, armar_resultado, registrar

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
BASE = "https://www.livenation.lat"
MAX_PAGINAS = 50  # tope de seguridad por si `total` viniera inflado

# Nombres de lineup que no son un artista real.
_LINEUP_DE_RELLENO = {"tbc", "tba", "por confirmar", "a confirmar"}


# ------------------------------------------------------------------ parseo puro


def url_busqueda(location: str, pagina: int = 1) -> str:
    """URL del buscador; la primera página va sin `&page`."""
    url = f"{BASE}/__api/search/events?location={quote(location)}"
    return url if pagina == 1 else f"{url}&page={pagina}"


def parsear_pagina(texto: str) -> tuple[list[dict[str, Any]], int]:
    """Devuelve (documentos, total) de una página. JSON roto o sin `documents` → ([], 0)."""
    try:
        datos = json.loads(texto)
    except ValueError:
        return [], 0
    if not isinstance(datos, dict):
        return [], 0
    documentos = datos.get("documents")
    if not isinstance(documentos, list):
        return [], 0
    documentos = [d for d in documentos if isinstance(d, dict)]
    total = datos.get("total")
    return documentos, total if isinstance(total, int) else len(documentos)


def _url_absoluta(url: str | None) -> str | None:
    if not url:
        return None
    return url if url.startswith("http") else BASE + url


def _participantes(doc: dict[str, Any], titulo: str) -> list[str]:
    """Artista principal: del lineup (los marcados como principales); si no, del título."""
    lineup = [
        a
        for a in (doc.get("lineup") or [])
        if isinstance(a, dict)
        and (a.get("name") or "").strip()
        and a["name"].strip().lower() not in _LINEUP_DE_RELLENO
    ]
    principales = [a for a in lineup if a.get("isPrimary")] or lineup[:1]
    if principales:
        return [a["name"].strip() for a in principales]
    # Sin lineup útil: el nombre antes del nombre de la gira ("U2: The Greatest…").
    artista = re.split(r":| - | – ", titulo, maxsplit=1)[0].strip()
    return [artista] if artista else []


def _url_entradas(doc: dict[str, Any]) -> str | None:
    for t in doc.get("tickets") or []:
        if isinstance(t, dict) and t.get("ticketUrl"):
            return t["ticketUrl"]
    return None


def parsear_documento(doc: dict[str, Any], venue: Venue, fuente: str = "livenation") -> RawItem | None:
    """Convierte un documento en `RawItem`. None si le faltan datos básicos."""
    loc = (doc.get("localizations") or [{}])[0] or {}
    titulo = (loc.get("name") or doc.get("name") or "").strip()
    fecha = (doc.get("eventDate") or "")[:10]
    if not titulo or doc.get("id") in (None, "") or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", fecha):
        return None

    hora = (doc.get("showTime") or "").strip()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", hora)
    hh, mm = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    inicio = datetime.fromisoformat(fecha).replace(hour=hh, minute=mm, tzinfo=TZ)

    return RawItem(
        fuente=fuente,
        id_externo=str(doc["id"]),
        venue_id=venue.id,
        tipo="recital",
        titulo=titulo,
        participantes=_participantes(doc, titulo),
        inicio=inicio,
        hora_confirmada=bool(m),
        url=_url_absoluta(loc.get("url") or doc.get("url")),
        url_entradas=_url_entradas(doc),
        venue_texto=(doc.get("venue") or {}).get("name"),
    )


def filtrar_venue(
    documentos: list[dict[str, Any]], venue: Venue, venue_id_fuente: Any, fuente: str = "livenation"
) -> list[RawItem]:
    """Ítems del estadio: `venue.id` igual al configurado y no borrados (`isDeleted`)."""
    items: list[RawItem] = []
    for doc in documentos:
        if str((doc.get("venue") or {}).get("id")) != str(venue_id_fuente):
            continue
        # Un documento marcado como borrado no se reporta: si el evento existía, el
        # pipeline lo detecta como "no listado" en lugar de suponer una cancelación.
        if doc.get("isDeleted"):
            continue
        item = parsear_documento(doc, venue, fuente)
        if item is not None:
            items.append(item)
    return items


# ------------------------------------------------------------------------ fuente


@registrar
class LiveNation(Source):
    nombre = "livenation"
    tipo_fuente = "promotora"

    def fetch(self, venue: Venue, http: Http, ahora: datetime) -> SourceResult:
        location = self.cfg.params.get("location", "Buenos Aires")
        venue_id_fuente = self.cfg.params["venue_id"]

        documentos: list[dict[str, Any]] = []
        requests = 0
        pagina = 1
        while pagina <= MAX_PAGINAS:
            texto = http.get_text(
                url_busqueda(location, pagina), respetar_robots=self.respetar_robots
            )
            requests += 1
            docs, total = parsear_pagina(texto)
            documentos.extend(docs)
            if not docs or len(documentos) >= total:
                break
            pagina += 1

        items = filtrar_venue(documentos, venue, venue_id_fuente, self.nombre)
        return armar_resultado(self.nombre, items, len(documentos), requests)
