"""Fuente DF Entertainment (promotora): sitio Webflow de dfentertainment.com.

Flujo (tres tipos de página, todas HTML):

1. `GET https://www.dfentertainment.com/shows` → los shows próximos son los enlaces
   `/shows/<slug>` dentro de `div.upcomingshows-collection` y `div.featuredshow-collection`.
2. `GET https://www.dfentertainment.com/venues/{params.venue_slug}` → enlaces `/shows/<slug>`
   del estadio. Esta página también lista shows pasados (Coldplay, Taylor Swift…), por eso
   se cruza con la lista de próximos: la intersección son los shows próximos del estadio.
3. Por cada show de la intersección, `GET .../shows/{slug}`: título en `h1.show-hero_title`,
   fecha en texto libre en `div.show-hero_meta__txt` ("23, 25, 27 y 29 de Marzo"), estadio
   en `a.show-hero_meta__txt[href^="/venues/"]` (se confirma que sea el del venue) y
   entradas en `a.show-purchase_card[href]`. El hero está duplicado (versión mobile y
   desktop): se toma la primera aparición.

DF no publica la hora: cada fecha es un ítem con `hora_confirmada=False`.
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urlparse

from selectolax.lexbor import LexborHTMLParser

from notificador import fechas
from notificador.models import RawItem, SourceResult, Venue
from notificador.sources.base import Http, Source, armar_resultado, registrar

BASE = "https://www.dfentertainment.com"

# Contenedores de la página /shows que listan los shows próximos.
_SELECTORES_PROXIMOS = ("div.upcomingshows-collection", "div.featuredshow-collection")

# Coletillas que no forman parte del nombre del artista.
_COLETILLAS = re.compile(r"\s+en\s+(argentina|river|buenos aires)\s*$", re.IGNORECASE)


# ------------------------------------------------------------------ parseo puro


def _ruta(href: str | None) -> str:
    """Ruta de un href (relativo o absoluto), sin query, fragmento ni barra final."""
    if not href:
        return ""
    return urlparse(href.strip()).path.rstrip("/")


def _slug_de_show(href: str | None) -> str | None:
    """`/shows/u2` (o la URL absoluta) → `u2`. Cualquier otra ruta → None."""
    m = re.fullmatch(r"/shows/([^/]+)", _ruta(href))
    return m.group(1) if m else None


def _slugs_en(nodos) -> list[str]:
    """Slugs únicos de los enlaces `/shows/<slug>` dentro de los nodos, en orden de aparición."""
    slugs: list[str] = []
    for nodo in nodos:
        for a in nodo.css("a[href]"):
            slug = _slug_de_show(a.attributes.get("href"))
            if slug and slug not in slugs:
                slugs.append(slug)
    return slugs


def parsear_proximos(html: str) -> list[str]:
    """Slugs de los shows próximos de la página `/shows`. HTML roto o sin listados → []."""
    if not html:
        return []
    arbol = LexborHTMLParser(html)
    nodos = [n for sel in _SELECTORES_PROXIMOS for n in arbol.css(sel)]
    return _slugs_en(nodos)


def parsear_venue(html: str) -> list[str]:
    """Slugs de todos los shows enlazados desde la página del estadio (próximos y pasados)."""
    if not html:
        return []
    arbol = LexborHTMLParser(html)
    return _slugs_en([arbol.root] if arbol.root is not None else [])


def limpiar_artista(titulo: str) -> str:
    """Nombre del artista sin nombre de gira (corte en ":" / " - " / " – ") ni "en Argentina"."""
    artista = re.split(r":| - | – ", titulo, maxsplit=1)[0]
    return _COLETILLAS.sub("", artista).strip()


def _texto(nodo) -> str | None:
    """Texto visible del nodo con espacios colapsados; vacío o nodo ausente → None."""
    if nodo is None:
        return None
    return " ".join(nodo.text(separator=" ").split()) or None


def _href(nodo) -> str | None:
    if nodo is None:
        return None
    return (nodo.attributes.get("href") or "").strip() or None


def parsear_show(html: str) -> dict[str, str | None]:
    """Datos crudos del hero de una página de show (primera aparición de cada campo).

    Devuelve {"titulo", "fecha_texto", "venue_href", "venue_texto", "url_entradas"}; los que
    falten quedan en None. `venue_href` va normalizado ("/venues/<slug>", sin barra final).
    """
    arbol = LexborHTMLParser(html or "")
    venue_a = arbol.css_first('a.show-hero_meta__txt[href^="/venues/"]')
    venue_href = _href(venue_a)
    return {
        "titulo": _texto(arbol.css_first("h1.show-hero_title")),
        "fecha_texto": _texto(arbol.css_first("div.show-hero_meta__txt")),
        "venue_href": _ruta(venue_href) if venue_href else None,
        "venue_texto": _texto(venue_a),
        "url_entradas": _href(arbol.css_first("a.show-purchase_card[href]")),
    }


def items_de_show(
    slug: str,
    html: str,
    venue: Venue,
    venue_slug: str,
    ahora: datetime,
    fuente: str = "df_entertainment",
) -> list[RawItem]:
    """Un `RawItem` por fecha del show, solo si su página confirma que es en `venue_slug`.

    Sin título, sin fechas reconocibles o con otro estadio → [].
    """
    datos = parsear_show(html)
    if datos["venue_href"] != f"/venues/{venue_slug}":
        return []
    titulo = datos["titulo"]
    if not titulo:
        return []
    artista = limpiar_artista(titulo) or titulo
    url = f"{BASE}/shows/{slug}"
    items: list[RawItem] = []
    for dia in fechas.parsear_fechas_es(datos["fecha_texto"] or "", ahora):
        items.append(
            RawItem(
                fuente=fuente,
                id_externo=f"{slug}:{dia.isoformat()}",
                venue_id=venue.id,
                tipo="recital",
                titulo=titulo,
                participantes=[artista],
                inicio=fechas.solo_fecha(dia),
                hora_confirmada=False,
                url=url,
                url_entradas=datos["url_entradas"],
                venue_texto=datos["venue_texto"],
                extra={"fecha_texto": datos["fecha_texto"]},
            )
        )
    return items


# ------------------------------------------------------------------------ fuente


@registrar
class DFEntertainment(Source):
    nombre = "df_entertainment"
    tipo_fuente = "promotora"

    def fetch(self, venue: Venue, http: Http, ahora: datetime) -> SourceResult:
        venue_slug = self.cfg.params["venue_slug"]
        requests = 0

        proximos = parsear_proximos(
            http.get_text(f"{BASE}/shows", respetar_robots=self.respetar_robots)
        )
        requests += 1
        if not proximos:
            # Parser roto o página vacía: no tiene sentido seguir (estado `vacia`).
            return armar_resultado(self.nombre, [], 0, requests)

        del_venue = set(
            parsear_venue(
                http.get_text(f"{BASE}/venues/{venue_slug}", respetar_robots=self.respetar_robots)
            )
        )
        requests += 1

        items: list[RawItem] = []
        for slug in proximos:
            if slug not in del_venue:
                continue
            html = http.get_text(f"{BASE}/shows/{slug}", respetar_robots=self.respetar_robots)
            requests += 1
            items.extend(items_de_show(slug, html, venue, venue_slug, ahora, self.nombre))

        return armar_resultado(self.nombre, items, len(proximos), requests)
