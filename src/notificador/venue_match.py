"""Reconocimiento del estadio en los textos que publican las fuentes.

Dos modos, según qué tan confiable sea el dato de origen:

- `coincide_exacto`: para campos estructurados (nombre del estadio y ciudad de una API).
  El nombre normalizado tiene que ser IGUAL a un alias; nunca se acepta "contiene", porque
  "Estadio Monumental Presidente Perón" contiene "Estadio Monumental" y es otro estadio.
- `coincide_texto`: para texto libre ("Estadio River Plate - CABA"). Busca alias con límite
  de palabra y descarta el texto si aparece algún término de exclusión.

Los alias, ciudades válidas y exclusiones salen de `venues.yaml` (modelo `Venue`).
"""

from __future__ import annotations

import re
import unicodedata

from notificador.models import Venue

_NO_ALFANUMERICO = re.compile(r"[\W_]+")


def normalizar(texto: str) -> str:
    """Minúsculas, sin diacríticos (á, â, ñ → a, a, n), puntuación → espacio, espacios colapsados."""
    if not texto:
        return ""
    descompuesto = unicodedata.normalize("NFKD", texto)
    sin_marcas = "".join(c for c in descompuesto if not unicodedata.combining(c))
    return _NO_ALFANUMERICO.sub(" ", sin_marcas.casefold()).strip()


def _contiene_palabras(texto_norm: str, frase_norm: str) -> bool:
    """True si `frase_norm` aparece en `texto_norm` respetando límites de palabra.

    Ambos deben venir normalizados (palabras separadas por un solo espacio).
    """
    if not frase_norm:
        return False
    return f" {frase_norm} " in f" {texto_norm} "


def _ciudad_valida(ciudad: str | None, venue: Venue) -> bool:
    """La ciudad (campo estructurado) es igual a alguna de `ciudades_validas`.

    También se acepta si la parte anterior a la primera coma coincide, para valores del
    tipo "Buenos Aires, Argentina".
    """
    if not ciudad or not ciudad.strip():
        return False
    validas = {normalizar(c) for c in venue.ciudades_validas}
    candidatas = {normalizar(ciudad), normalizar(ciudad.split(",")[0])}
    return bool(candidatas & validas)


def coincide_exacto(nombre: str | None, venue: Venue, ciudad: str | None = None) -> bool:
    """Campo estructurado: el nombre normalizado debe ser igual a un alias del estadio.

    - Alias fuerte: True, salvo que se informe una `ciudad` que no esté entre las válidas.
    - Alias ambiguo: True solo si la `ciudad` está entre las válidas.
    - Una ciudad vacía o en blanco cuenta como no informada.
    """
    if not nombre:
        return False
    nombre_norm = normalizar(nombre)
    if not nombre_norm:
        return False
    hay_ciudad = bool(ciudad and ciudad.strip())

    if nombre_norm in {normalizar(a) for a in venue.alias_fuertes}:
        return not hay_ciudad or _ciudad_valida(ciudad, venue)
    if nombre_norm in {normalizar(a) for a in venue.alias_ambiguos}:
        return _ciudad_valida(ciudad, venue)
    return False


def coincide_texto(texto: str | None, venue: Venue, *, contexto_local: bool = False) -> bool:
    """Texto libre: busca alias con límite de palabra.

    - False si aparece cualquier término de `venue.excluir` (manda sobre todo lo demás).
    - True si contiene un alias fuerte.
    - True si contiene un alias ambiguo y además `contexto_local` (fuente solo-Argentina)
      o una ciudad válida dentro del mismo texto.
    """
    if not texto:
        return False
    texto_norm = normalizar(texto)
    if not texto_norm:
        return False

    if any(_contiene_palabras(texto_norm, normalizar(t)) for t in venue.excluir):
        return False
    if any(_contiene_palabras(texto_norm, normalizar(a)) for a in venue.alias_fuertes):
        return True
    if any(_contiene_palabras(texto_norm, normalizar(a)) for a in venue.alias_ambiguos):
        if contexto_local:
            return True
        return any(_contiene_palabras(texto_norm, normalizar(c)) for c in venue.ciudades_validas)
    return False
