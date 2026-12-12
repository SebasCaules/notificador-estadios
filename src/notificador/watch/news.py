"""Vigilancia de noticias de un evento en Google News (RSS).

Flujo: `construir_consulta` arma la búsqueda, `url_busqueda` la URL del feed,
`parsear_rss` lee el XML (función pura) y un `NewsClassifier` decide qué notas
son relevantes. `buscar_noticias` junta todo y devuelve `NewsItem` sin `id`,
listos para `db.insertar_noticia`.

El clasificador por defecto (`KeywordClassifier`) usa reglas simples: una nota es
relevante si su título trae alguna palabra clave de `venues.yaml` **y** menciona al
artista o al rival. Tiene falsos positivos conocidos (p. ej. "Montiel seguirá
suspendido" en la semana de un River-Lanús): por eso la noticia solo marca el evento
como `posible_cambio` y nunca toca la fecha.
"""

from __future__ import annotations

import html
import re
import unicodedata
from datetime import datetime, timezone
from typing import Protocol
from urllib.parse import quote
from zoneinfo import ZoneInfo

import feedparser

from notificador.models import TZ_NAME, Event, NewsItem, Venue
from notificador.sources.base import Http

TZ = ZoneInfo(TZ_NAME)

# Participantes que no son "el rival" en un partido del Monumental: el local y la Selección.
_LOCALES = ("river plate", "river", "argentina", "seleccion argentina")
# Siglas de club que los medios casi nunca escriben ("Inter Miami CF" → "Inter Miami").
_SIGLAS_CLUB = {"cf", "fc", "sc", "ac", "afc", "cd", "ca", "club"}


# ------------------------------------------------------------------ utilidades


def _normalizar(texto: str) -> str:
    """Minúsculas, sin diacríticos, puntuación → espacio, espacios colapsados.

    Copia local de la regla de `venue_match.normalizar` para no depender de ese módulo.
    """
    sin_acentos = "".join(
        c for c in unicodedata.normalize("NFKD", texto or "") if not unicodedata.combining(c)
    )
    return " ".join(re.sub(r"[^\w]+", " ", sin_acentos.lower()).split())


def _contiene_frase(texto_norm: str, frase: str) -> bool:
    """True si `frase` (se normaliza) aparece en `texto_norm` con límite de palabra."""
    frase_norm = _normalizar(frase)
    if not frase_norm:
        return False
    return re.search(rf"(?<!\w){re.escape(frase_norm)}(?!\w)", texto_norm) is not None


def detectar_keywords(texto: str, keywords: list[str]) -> list[str]:
    """Keywords presentes en `texto` (límite de palabra, sin acentos ni mayúsculas).

    Devuelve las keywords tal como están escritas en la lista, en su orden y sin repetir.
    """
    texto_norm = _normalizar(texto)
    encontradas: list[str] = []
    for kw in keywords:
        if kw not in encontradas and _contiene_frase(texto_norm, kw):
            encontradas.append(kw)
    return encontradas


def _limpiar_rival(nombre: str) -> str:
    """Quita siglas de club al principio o al final: "Inter Miami CF" → "Inter Miami"."""
    palabras = nombre.split()
    while len(palabras) > 1 and palabras[-1].lower().strip(".") in _SIGLAS_CLUB:
        palabras.pop()
    while len(palabras) > 1 and palabras[0].lower().strip(".") in _SIGLAS_CLUB:
        palabras.pop(0)
    return " ".join(palabras)


def _artista_de_titulo(titulo: str) -> str:
    """Artista a partir del título cuando el evento no trae participantes."""
    artista = re.split(r":| - | – ", titulo, maxsplit=1)[0]
    artista = re.sub(r"\s+en\s+(Argentina|River|Buenos Aires)\s*$", "", artista, flags=re.I)
    return artista.strip()


def terminos_evento(evento: Event) -> list[str]:
    """Nombres que una nota debe mencionar para referirse al evento.

    Recital: los artistas. Partido: el rival (el participante que no es River Plate ni la
    Selección; si ambos lo son, el último), sin siglas de club.
    """
    participantes = [p for p in evento.artistas_o_equipos if p and p.strip()]
    if evento.tipo == "partido":
        if not participantes:
            # Sin participantes: se intenta separar "Local vs Visitante" del título.
            participantes = [p.strip() for p in re.split(r"\s+vs\.?\s+", evento.titulo, flags=re.I)]
        rivales = [p for p in participantes if _normalizar(p) not in _LOCALES]
        if not rivales:
            rivales = participantes[-1:]
        return [_limpiar_rival(r) for r in rivales]
    if participantes:
        return [p.strip() for p in participantes]
    return [_artista_de_titulo(evento.titulo)]


def menciona_evento(titulo: str, evento: Event) -> bool:
    """True si el título nombra al artista o al rival del evento (texto normalizado)."""
    titulo_norm = _normalizar(titulo)
    return any(_contiene_frase(titulo_norm, t) for t in terminos_evento(evento))


# ---------------------------------------------------------------- clasificadores


class NewsClassifier(Protocol):
    """Punto de extensión: mañana un LLM. Devuelve las keywords detectadas; [] = no relevante."""

    def clasificar(self, titulo: str, descripcion: str, evento: Event) -> list[str]: ...


class KeywordClassifier:
    """Clasificador por reglas: keywords en el título y mención del artista o del rival.

    Solo mira el título (la descripción de Google News repite el título y el medio).
    """

    def __init__(self, keywords: list[str]) -> None:
        self.keywords = list(keywords)

    def clasificar(self, titulo: str, descripcion: str, evento: Event) -> list[str]:
        encontradas = detectar_keywords(titulo, self.keywords)
        if not encontradas or not menciona_evento(titulo, evento):
            return []
        return encontradas


# ---------------------------------------------------------------- consulta y RSS


def construir_consulta(evento: Event, venue: Venue, dias: int) -> str:
    """Consulta de Google News.

    Recital: `"<artista>" (River OR Monumental) when:<dias>d` (términos de
    `venue.noticias.terminos_venue`). Partido: `"<rival>" River when:<dias>d`.
    """
    terminos = venue.noticias.terminos_venue or ["River", "Monumental"]
    nombre = terminos_evento(evento)[0]
    if evento.tipo == "partido":
        # En un partido el primer término ("River") es el equipo local.
        return f'"{nombre}" {terminos[0]} when:{dias}d'
    lugar = terminos[0] if len(terminos) == 1 else "(" + " OR ".join(terminos) + ")"
    return f'"{nombre}" {lugar} when:{dias}d'


def url_busqueda(consulta: str) -> str:
    """URL del feed RSS de búsqueda de Google News en español de Argentina."""
    return (
        "https://news.google.com/rss/search?q="
        + quote(consulta, safe="")
        + "&hl=es-419&gl=AR&ceid=AR:es-419"
    )


def _texto_plano(fragmento_html: str) -> str:
    sin_tags = re.sub(r"<[^>]+>", " ", fragmento_html or "")
    return " ".join(html.unescape(sin_tags).replace("\xa0", " ").split())


def _separar_medio(titulo: str, medio: str | None) -> tuple[str, str | None]:
    """Google News agrega " - Medio" al final del título: lo separa."""
    titulo = (titulo or "").strip()
    if medio and titulo.endswith(f" - {medio}"):
        limpio = titulo[: -len(f" - {medio}")]
    elif " - " in titulo:
        limpio, sufijo = titulo.rsplit(" - ", 1)
        medio = medio or sufijo.strip()
    else:
        limpio = titulo
    # Algunos títulos llegan con un guion colgando ("... Clausura - - Sin Filtro").
    limpio = re.sub(r"\s+[-–]\s*$", "", limpio).strip()
    return limpio or titulo, medio


def parsear_rss(xml: str) -> list[dict]:
    """Lee un RSS de Google News (texto, nunca la URL).

    Devuelve dicts con `guid`, `titulo` (sin el medio), `medio`, `url`, `publicado_en`
    (aware, hora de Buenos Aires, o None) y `descripcion` (texto plano). Sin repetir guid.
    """
    feed = feedparser.parse(xml)
    items: list[dict] = []
    vistos: set[str] = set()
    for e in feed.entries:
        url = e.get("link")
        guid = e.get("id") or url
        if not guid or not url or guid in vistos:
            continue
        vistos.add(guid)
        fuente = e.get("source") or {}
        medio = (fuente.get("title") or "").strip() or None
        titulo, medio = _separar_medio(e.get("title", ""), medio)
        publicado = e.get("published_parsed")
        publicado_en = (
            datetime(*publicado[:6], tzinfo=timezone.utc).astimezone(TZ) if publicado else None
        )
        items.append(
            {
                "guid": guid,
                "titulo": titulo,
                "medio": medio,
                "url": url,
                "publicado_en": publicado_en,
                "descripcion": _texto_plano(e.get("summary", "")),
            }
        )
    return items


def buscar_noticias(
    evento: Event,
    venue: Venue,
    http: Http,
    ahora: datetime,
    *,
    dias: int | None = None,
    clasificador: NewsClassifier | None = None,
) -> list[NewsItem]:
    """Busca noticias del evento y devuelve solo las relevantes (sin `id`, `visto_en=ahora`).

    Los errores de red se propagan: el pipeline los refleja en el estado de `google_news`.
    """
    dias = venue.noticias.dias if dias is None else dias
    clasificador = clasificador or KeywordClassifier(venue.noticias.keywords)
    url = url_busqueda(construir_consulta(evento, venue, dias))
    xml = http.get_text(url, respetar_robots=(venue.noticias.robots == "respetar"))
    noticias: list[NewsItem] = []
    for item in parsear_rss(xml):
        keywords = clasificador.clasificar(item["titulo"], item["descripcion"], evento)
        if not keywords:
            continue
        noticias.append(
            NewsItem(
                event_id=evento.id,
                guid=item["guid"],
                titulo=item["titulo"],
                url=item["url"],
                medio=item["medio"],
                publicado_en=item["publicado_en"],
                keywords_detectadas=keywords,
                visto_en=ahora,
            )
        )
    return noticias
