"""Fuente Dale Play Live (promotora): agenda HTML de daleplay.la.

`GET https://daleplay.la/live-shows/live/` devuelve una sola página con todos los
shows. Cada artista es un `div.events__grid__item` (su atributo `id` es el slug) con
el título en `p.events__grid__item__top__title`; cada fecha es un
`div.events__grid__item__bottom__event` con:

- `…__event__date`: "DD/MM/YYYY", sin hora;
- `…__event__location`: texto libre, p. ej. "Estadio River Plate - CABA";
- `a…__event__link[href]`: entradas, con clase `available`, `soldout` o `last`.

La página trae ~1,4 MB de `<svg>` inline (banderas e íconos): se quitan antes de
parsear. El estadio se reconoce con `venue_match.coincide_texto` sobre la ubicación.
La agenda no publica la hora: todos los ítems van con `hora_confirmada=False`.
"""

from __future__ import annotations

import re
from datetime import datetime

from selectolax.lexbor import LexborHTMLParser

from notificador import fechas
from notificador.models import RawItem, SourceResult, Venue
from notificador.sources.base import Http, Source, armar_resultado, registrar
from notificador.venue_match import coincide_texto, normalizar

URL_AGENDA = "https://daleplay.la/live-shows/live/"

_SVG = re.compile(r"<svg\b.*?</svg\s*>", re.DOTALL | re.IGNORECASE)
_ESPACIOS = re.compile(r"\s+")
_FECHA = re.compile(r"\d{1,2}/\d{1,2}/\d{4}")
# Clases del botón de entradas que indican disponibilidad.
_DISPONIBILIDAD = ("available", "soldout", "last")
# Coletillas que no forman parte del nombre del artista.
_COLETILLA = re.compile(r"\s+en\s+(argentina|river|buenos aires)\s*$", re.IGNORECASE)


# ------------------------------------------------------------------ parseo puro


def quitar_svg(html: str) -> str:
    """Elimina todos los bloques `<svg>…</svg>` (son la mayor parte del peso de la página)."""
    return _SVG.sub("", html)


def _texto(nodo) -> str:
    """Texto del nodo con los espacios colapsados ("" si no hay nodo)."""
    if nodo is None:
        return ""
    return _ESPACIOS.sub(" ", nodo.text(deep=True)).strip()


def limpiar_artista(titulo: str) -> str:
    """Nombre del artista sin nombre de gira ni coletillas ("Karol G: Tropitour" → "Karol G")."""
    artista = re.split(r":| - | – ", titulo, maxsplit=1)[0]
    return _COLETILLA.sub("", artista).strip()


def parsear_agenda(html: str) -> list[dict]:
    """Devuelve una fila por fecha de la agenda, sin filtrar por estadio.

    Cada fila: `slug`, `titulo`, `fecha` (datetime 00:00 local), `ubicacion`,
    `url_entradas` (None si el enlace es "#" o falta) y `disponibilidad`
    (`available` | `soldout` | `last` | None). Las filas sin fecha válida o sin título
    no se cuentan. HTML sin la estructura esperada → `[]` (nunca lanza por eso).
    """
    arbol = LexborHTMLParser(quitar_svg(html))
    filas: list[dict] = []
    for artista in arbol.css("div.events__grid__item"):
        titulo = _texto(artista.css_first("p.events__grid__item__top__title"))
        if not titulo:
            img = artista.css_first("img.events__grid__item__top__bg")
            titulo = ((img.attributes.get("alt") if img else None) or "").strip()
        if not titulo:
            continue
        slug = (artista.attributes.get("id") or "").strip() or normalizar(titulo).replace(" ", "-")

        for evento in artista.css("div.events__grid__item__bottom__event"):
            texto_fecha = _texto(evento.css_first("div.events__grid__item__bottom__event__date"))
            m = _FECHA.search(texto_fecha)
            if not m:
                continue
            try:
                fecha = fechas.solo_fecha(m.group(0))
            except ValueError:
                continue

            enlace = evento.css_first("a.events__grid__item__bottom__event__link")
            href = ((enlace.attributes.get("href") if enlace else None) or "").strip()
            clases = ((enlace.attributes.get("class") if enlace else None) or "").split()
            filas.append(
                {
                    "slug": slug,
                    "titulo": titulo,
                    "fecha": fecha,
                    "ubicacion": _texto(
                        evento.css_first("div.events__grid__item__bottom__event__location")
                    ),
                    "url_entradas": href if href.startswith("http") else None,
                    "disponibilidad": next((c for c in _DISPONIBILIDAD if c in clases), None),
                }
            )
    return filas


def fila_a_item(fila: dict, venue: Venue, fuente: str = "daleplay") -> RawItem:
    """Convierte una fila de la agenda en `RawItem` (sin hora: 00:00 local)."""
    slug = fila["slug"]
    return RawItem(
        fuente=fuente,
        id_externo=f"{slug}:{fila['fecha'].date().isoformat()}",
        venue_id=venue.id,
        tipo="recital",
        titulo=fila["titulo"],
        participantes=[limpiar_artista(fila["titulo"]) or fila["titulo"]],
        inicio=fila["fecha"],
        hora_confirmada=False,
        # No hay página por evento: se apunta al bloque del artista dentro de la agenda.
        url=f"{URL_AGENDA}#{slug}",
        url_entradas=fila["url_entradas"],
        venue_texto=fila["ubicacion"] or None,
        extra={"disponibilidad": fila["disponibilidad"]} if fila["disponibilidad"] else {},
    )


def filtrar_venue(filas: list[dict], venue: Venue, fuente: str = "daleplay") -> list[RawItem]:
    """Ítems del estadio según la ubicación en texto libre.

    Si un mismo artista tiene dos funciones el mismo día (p. ej. "- 16hs" y "- 21hs"),
    ambas comparten `id_externo` porque la agenda no da la hora: se deja la primera.
    """
    items: list[RawItem] = []
    vistos: set[str] = set()
    for fila in filas:
        if not coincide_texto(fila["ubicacion"], venue):
            continue
        item = fila_a_item(fila, venue, fuente)
        if item.id_externo in vistos:
            continue
        vistos.add(item.id_externo)
        items.append(item)
    return items


# ------------------------------------------------------------------------ fuente


@registrar
class DalePlay(Source):
    nombre = "daleplay"
    tipo_fuente = "promotora"

    def fetch(self, venue: Venue, http: Http, ahora: datetime) -> SourceResult:
        html = http.get_text(URL_AGENDA, respetar_robots=self.respetar_robots)
        filas = parsear_agenda(html)
        items = filtrar_venue(filas, venue, self.nombre)
        return armar_resultado(self.nombre, items, len(filas), requests=1)
