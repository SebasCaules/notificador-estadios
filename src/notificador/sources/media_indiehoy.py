"""Fuente Indie Hoy: agenda iCal del lugar (medio, confianza secundaria).

`GET https://indiehoy.com/lugares/{lugar_slug}/ical/` devuelve un calendario cuyo
contenido ya es del estadio, así que todos los VEVENT son ítems. El iCal se parsea
a mano (no hace falta la librería `ics`): se despliegan las líneas continuadas y se
leen `UID`, `SUMMARY`, `DTSTART`, `URL` y `LOCATION`.

Indie Hoy no publica una hora fiable (muchos eventos traen 00:00 o `VALUE=DATE`),
por eso de `DTSTART` se toma solo la fecha y `hora_confirmada` es siempre False.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from notificador.models import RawItem, SourceResult, Venue
from notificador.sources.base import Http, Source, armar_resultado, registrar

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
URL_ICAL = "https://indiehoy.com/lugares/{slug}/ical/"

# Coletillas de lugar que Indie Hoy agrega al nombre del artista en SUMMARY:
# "en Argentina", "en River", "en River Plate", "en Estadio River Plate",
# "en el Estadio Monumental de River Plate", "en Buenos Aires".
_COLETILLA = re.compile(
    r"\s+en\s+(?:el\s+)?"
    r"(?:argentina"
    r"|buenos\s+aires"
    r"|(?:estadio\s+)?(?:m[aáâ]s\s+)?monumental(?:\s+de\s+river(?:\s+plate)?)?"
    r"|(?:estadio\s+)?river(?:\s+plate)?)"
    r"\s*$",
    re.IGNORECASE,
)


# ------------------------------------------------------------------ parseo puro


def desplegar_lineas(texto: str) -> list[str]:
    """Separa en líneas (CRLF, LF o CR) y une las continuadas (RFC 5545 §3.1):
    una línea que empieza con espacio o tabulador continúa la anterior."""
    lineas: list[str] = []
    for linea in re.split(r"\r\n|\n|\r", texto):
        if linea[:1] in (" ", "\t") and lineas:
            lineas[-1] += linea[1:]
        elif linea:
            lineas.append(linea)
    return lineas


def desescapar(valor: str) -> str:
    """Quita los escapes de texto iCal: `\\,` `\\;` `\\\\` y `\\n` / `\\N`."""
    return re.sub(
        r"\\([\\,;nN])",
        lambda m: "\n" if m.group(1) in "nN" else m.group(1),
        valor,
    )


def partir_propiedad(linea: str) -> tuple[str, dict[str, str], str]:
    """`NOMBRE;PARAM=VAL;...:valor` → (NOMBRE en mayúsculas, {PARAM: VAL}, valor).

    El separador es el primer `:` fuera de comillas dobles (los parámetros
    pueden llevar valores entre comillas que contienen `:`)."""
    en_comillas = False
    corte = -1
    for i, c in enumerate(linea):
        if c == '"':
            en_comillas = not en_comillas
        elif c == ":" and not en_comillas:
            corte = i
            break
    if corte < 0:
        return linea.upper(), {}, ""
    cabeza, valor = linea[:corte], linea[corte + 1 :]
    partes = cabeza.split(";")
    params: dict[str, str] = {}
    for p in partes[1:]:
        clave, _, val = p.partition("=")
        params[clave.upper()] = val.strip('"')
    return partes[0].upper(), params, valor


def parsear_vevents(texto: str) -> list[dict[str, tuple[dict[str, str], str]]]:
    """Devuelve un dict por VEVENT: {PROPIEDAD: (params, valor crudo)}.

    Solo se leen las propiedades directas del VEVENT; las de componentes
    anidados (VALARM) y las de VTIMEZONE se ignoran. Si una propiedad se
    repite, gana la primera."""
    eventos: list[dict[str, tuple[dict[str, str], str]]] = []
    pila: list[str] = []
    actual: dict[str, tuple[dict[str, str], str]] | None = None
    for linea in desplegar_lineas(texto):
        nombre, params, valor = partir_propiedad(linea)
        if nombre == "BEGIN":
            pila.append(valor.strip().upper())
            if pila[-1] == "VEVENT":
                actual = {}
            continue
        if nombre == "END":
            componente = valor.strip().upper()
            if pila and pila[-1] == componente:
                pila.pop()
            if componente == "VEVENT" and actual is not None:
                eventos.append(actual)
                actual = None
            continue
        if actual is not None and pila and pila[-1] == "VEVENT":
            actual.setdefault(nombre, (params, valor))
    return eventos


def fecha_dtstart(params: dict[str, str], valor: str) -> date:
    """Fecha local de un DTSTART: `VALUE=DATE` (`20270205`), fecha-hora local
    (`20231202T200000`, con o sin TZID) o UTC (`20231202T230000Z`, se pasa a
    Buenos Aires antes de quedarse con el día)."""
    valor = valor.strip()
    if valor.upper().endswith("Z"):
        dt = datetime.strptime(valor[:-1], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
        return dt.astimezone(TZ).date()
    return datetime.strptime(valor[:8], "%Y%m%d").date()


def limpiar_artista(summary: str) -> str:
    """SUMMARY ya desescapado → nombre del artista sin la coletilla de lugar."""
    artista = summary.strip()
    while True:
        limpio = _COLETILLA.sub("", artista).strip()
        if limpio == artista or not limpio:
            return artista
        artista = limpio


def parsear_ical(texto: str, fuente: str, venue_id: str) -> tuple[list[RawItem], int]:
    """Convierte el iCal de Indie Hoy en ítems. Devuelve (ítems, total_parseados).

    Todos los VEVENT válidos son ítems (el feed ya es del estadio), así que
    `total_parseados == len(items)`. Un VEVENT sin UID, SUMMARY o con DTSTART
    ilegible se descarta sin cortar el resto."""
    items: list[RawItem] = []
    for ev in parsear_vevents(texto):
        uid = ev.get("UID", ({}, ""))[1].strip()
        summary = desescapar(ev.get("SUMMARY", ({}, ""))[1]).strip()
        if not uid or not summary or "DTSTART" not in ev:
            continue
        try:
            dia = fecha_dtstart(*ev["DTSTART"])
        except ValueError:
            continue
        url = desescapar(ev.get("URL", ({}, ""))[1]).strip() or None
        lugar = desescapar(ev.get("LOCATION", ({}, ""))[1]).strip() or None
        items.append(
            RawItem(
                fuente=fuente,
                id_externo=uid,
                venue_id=venue_id,
                tipo="recital",
                titulo=summary,
                participantes=[limpiar_artista(summary)],
                inicio=datetime(dia.year, dia.month, dia.day, tzinfo=TZ),
                hora_confirmada=False,
                url=url,
                venue_texto=lugar,
            )
        )
    return items, len(items)


# ------------------------------------------------------------------------ fuente


@registrar
class IndieHoy(Source):
    nombre = "indiehoy"
    tipo_fuente = "medio"

    def fetch(self, venue: Venue, http: Http, ahora: datetime) -> SourceResult:
        slug = self.cfg.params.get("lugar_slug")
        if not slug:
            raise ValueError("indiehoy: falta params.lugar_slug en venues.yaml")
        texto = http.get_text(URL_ICAL.format(slug=slug), respetar_robots=self.respetar_robots)
        items, total = parsear_ical(texto, self.nombre, venue.id)
        return armar_resultado(self.nombre, items, total, requests=1)
