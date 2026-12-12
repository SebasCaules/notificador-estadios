"""Fixtures compartidas de los tests (archivo reservado al orquestador).

`FakeHttp` reemplaza a la red: cada URL que una fuente pide se resuelve contra un
archivo real guardado en `tests/fixtures/`. Una URL no prevista hace fallar el test,
así que las URLs exactas de cada fuente forman parte del contrato.

Los fixtures son copias de páginas de terceros y no se publican con el repositorio. La
carpeta se puede cambiar con `NOTIFICADOR_FIXTURES_DIR`; si un fixture no existe, el test
que lo necesita se salta (no falla). Para volver a descargarlos:
`scripts/capturar_fixtures.sh`.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import pytest
import yaml

from notificador.models import Venue

RAIZ = Path(__file__).resolve().parent.parent
FIXTURES = Path(os.environ.get("NOTIFICADOR_FIXTURES_DIR") or RAIZ / "tests" / "fixtures")
SIN_FIXTURES = "fixtures no disponibles: ver scripts/capturar_fixtures.sh"
TZ = ZoneInfo("America/Argentina/Buenos_Aires")

# Momento en que se capturaron los fixtures: todos los tests corren "a esta hora".
AHORA = datetime(2026, 12, 12, 2, 0, tzinfo=TZ)


def _river(m: re.Match[str]) -> str:
    ruta = f"river/matches_{m.group(2)}-{m.group(1)}.json"
    return ruta if (FIXTURES / ruta).exists() else "river/matches_2027-1.json"  # mes vacío


def _livenation_pagina(m: re.Match[str]) -> str:
    return "livenation/events_p1.json" if m.group(1) == "1" else "livenation/events_p2.json"


# (regex de URL completa, ruta del fixture o función match -> ruta)
RUTAS: list[tuple[str, str | Callable[[re.Match[str]], str]]] = [
    (r"https://www\.allaccess\.com\.ar/venue/estadio-river", "allaccess/venue_estadio-river.html"),
    (
        r"https://www\.allaccess\.com\.ar/event/(karol-g|foo-fighters|u2|milo-j-5-de-junio)",
        lambda m: f"allaccess/event_{m.group(1)}.html",
    ),
    (
        r"https://www\.livenation\.lat/__api/search/events\?location=Buenos%20Aires",
        "livenation/events_p1.json",
    ),
    (
        r"https://www\.livenation\.lat/__api/search/events\?location=Buenos%20Aires&page=(\d+)",
        _livenation_pagina,
    ),
    (r"https://www\.dfentertainment\.com/shows", "df/shows.html"),
    (
        r"https://www\.dfentertainment\.com/venues/estadio-river-plate",
        "df/venue_estadio-river-plate.html",
    ),
    (
        r"https://www\.dfentertainment\.com/shows/(u2|foo-fighters|rush)",
        lambda m: f"df/show_{m.group(1)}.html",
    ),
    (r"https://daleplay\.la/live-shows/live/", "daleplay/agenda.html"),
    (
        r"https://indiehoy\.com/lugares/estadio-river-plate/ical/",
        "indiehoy/estadio-river-plate.ics",
    ),
    (
        r"https://www\.riverplate\.com/api/v1/sports/opta/matches"
        r"\?sport_id=1&month=(\d+)&year=(\d+)&limit=31",
        _river,
    ),
    (
        r"https://www\.espn\.com\.ar/futbol/equipo/calendario/_/id/16/river-plate",
        "espn/calendario_river.html",
    ),
    (
        r"https://www\.espn\.com\.ar/futbol/equipo/calendario/_/id/202/argentina",
        "espn/calendario_argentina.html",
    ),
    (
        r"https://www\.thesportsdb\.com/api/v1/json/123/eventsnext\.php\?id=(\d+)",
        lambda m: f"thesportsdb/eventsnext_{m.group(1)}.json",
    ),
    (r"https://news\.google\.com/rss/search\?.+", "google_news/rss_foo_fighters.xml"),
    (r"https://api\.open-meteo\.com/v1/forecast\?.+", "open_meteo/forecast_2d.json"),
]


class FakeHttp:
    """Implementa el protocolo `Http` de `notificador.sources.base` sobre los fixtures.

    `overrides`: {regex de URL: texto, o función url -> texto}. Se consultan antes que RUTAS.
    """

    def __init__(self, overrides: dict[str, str | Callable[[str], str]] | None = None) -> None:
        self.overrides = overrides or {}
        self.pedidos: list[str] = []
        self.requests = 0

    def get_text(self, url: str, **_: Any) -> str:
        self.pedidos.append(url)
        self.requests += 1
        for patron, valor in self.overrides.items():
            if re.fullmatch(patron, url):
                return valor(url) if callable(valor) else valor
        for patron, destino in RUTAS:
            m = re.fullmatch(patron, url)
            if m:
                ruta = destino(m) if callable(destino) else destino
                return leer_fixture(ruta)
        raise AssertionError(f"URL no prevista en el contrato: {url}")

    def get_json(self, url: str, **kw: Any) -> Any:
        return json.loads(self.get_text(url, **kw))

    def post_json(self, url: str, payload: dict, **_: Any) -> dict:
        raise AssertionError(f"POST no previsto en los tests: {url}")


def leer_fixture(ruta: str) -> str:
    archivo = FIXTURES / ruta
    if not archivo.is_file():
        pytest.skip(SIN_FIXTURES)
    return archivo.read_text(encoding="utf-8")


def _bajo_fixtures(nombre: object) -> bool:
    """¿El archivo que no se encontró está dentro de la carpeta de fixtures?"""
    if not nombre:
        return False
    try:
        return Path(os.fsdecode(nombre)).resolve().is_relative_to(FIXTURES.resolve())
    except (TypeError, ValueError, OSError):
        return False


def _saltar_si_falta_fixture():
    """Envoltorio de hook: un `FileNotFoundError` de un fixture ausente se vuelve salto."""
    try:
        return (yield)
    except FileNotFoundError as e:
        if _bajo_fixtures(e.filename):
            pytest.skip(SIN_FIXTURES)
        raise


# Cubre la lectura directa de archivos (`FIXTURES / ...`) tanto en las fixtures de pytest
# (preparación) como en el cuerpo del test.
pytest_runtest_setup = pytest.hookimpl(wrapper=True)(_saltar_si_falta_fixture)
pytest_runtest_call = pytest.hookimpl(wrapper=True)(_saltar_si_falta_fixture)


@pytest.fixture
def fake_http() -> FakeHttp:
    return FakeHttp()


@pytest.fixture
def ahora() -> datetime:
    return AHORA


@pytest.fixture
def venue() -> Venue:
    datos = yaml.safe_load((RAIZ / "venues.yaml").read_text(encoding="utf-8"))
    v = Venue.model_validate(datos["venues"][0])
    # Dale Play está deshabilitada en producción (desafío anti-bot en vivo), pero su parser
    # se sigue probando contra el fixture real, así que en los tests corre habilitada.
    for f in v.fuentes:
        if f.id == "daleplay":
            f.habilitada = True
    return v


@pytest.fixture
def conn(tmp_path: Path):
    """Base SQLite vacía con el esquema aplicado."""
    from notificador import db

    c = db.conectar(tmp_path / "test.db")
    yield c
    c.close()
