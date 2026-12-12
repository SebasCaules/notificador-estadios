"""Tests de `venue_match` con los nombres de estadio reales que publican las fuentes."""

from __future__ import annotations

import json

import pytest

from conftest import FIXTURES
from notificador.venue_match import coincide_exacto, coincide_texto, normalizar


# ------------------------------------------------------------------- normalizar


@pytest.mark.parametrize(
    "entrada,esperado",
    [
        ("Estadio Más Monumental", "estadio mas monumental"),
        ("Mâs Monumental", "mas monumental"),
        ("Monumental de Núñez", "monumental de nunez"),
        ("  Estadio River Plate -  CABA  ", "estadio river plate caba"),
        ("Monumental de Victoria (José Dellagiovanna)", "monumental de victoria jose dellagiovanna"),
        ("Estadio River Plate\\, Figueroa Alcorta 7597\\, Nuñez", "estadio river plate figueroa alcorta 7597 nunez"),
        ("Bilbao Arena – Bilbao", "bilbao arena bilbao"),
        ("ESTADIO_RIVER", "estadio river"),
        ("", ""),
    ],
)
def test_normalizar(entrada: str, esperado: str) -> None:
    assert normalizar(entrada) == esperado


# --------------------------------------------------------- coincide_exacto (casos del plan)


@pytest.mark.parametrize(
    "nombre,ciudad,esperado",
    [
        # Positivos reales (ESPN, TheSportsDB, River oficial)
        ("Estadio Más Monumental", "Buenos Aires", True),
        ("Mâs Monumental", "Buenos Aires", True),
        ("Estadio Mâs Monumental", None, True),
        ("Estadio Monumental", "Buenos Aires", True),
        # Alias ambiguo sin ciudad: no alcanza
        ("Estadio Monumental", None, False),
        ("Estadio Monumental", "", False),
        # Otros "Monumental" reales del fútbol argentino y sudamericano
        ("Estadio Monumental Presidente Perón", "Córdoba", False),
        ("Monumental Presidente Perón", "Córdoba", False),
        ("Monumental de Victoria (José Dellagiovanna)", "Buenos Aires", False),
        ("Monumental Presidente José Fierro", "Tucuman", False),
        ("Monumental Presidente José Fierro", None, False),
        ("Estadio Único Diego Armando Maradona", "La Plata", False),
        ("Estadio Alberto José Armando", "Buenos Aires", False),
        ("Presidente Perón (Cilindro de Avellaneda)", "Buenos Aires", False),
    ],
)
def test_coincide_exacto_casos_reales(venue, nombre, ciudad, esperado) -> None:
    assert coincide_exacto(nombre, venue, ciudad) is esperado


def test_coincide_exacto_alias_fuerte_con_ciudad_ajena(venue) -> None:
    # Un alias fuerte con una ciudad informada que no es válida no entra.
    assert coincide_exacto("Estadio River Plate", venue, "Córdoba") is False
    assert coincide_exacto("Estadio River Plate", venue, "Lima") is False
    assert coincide_exacto("Estadio River Plate", venue) is True


def test_coincide_exacto_ciudades_validas_normalizadas(venue) -> None:
    for ciudad in ["CABA", "caba", "Nuñez", "Núñez", "Capital Federal", "Ciudad Autónoma de Buenos Aires"]:
        assert coincide_exacto("Estadio Monumental", venue, ciudad) is True, ciudad
    # "Ciudad, País": se compara la parte antes de la coma
    assert coincide_exacto("Estadio Monumental", venue, "Buenos Aires, Argentina") is True
    assert coincide_exacto("Estadio Monumental", venue, "Lima, Perú") is False


def test_coincide_exacto_nunca_contiene(venue) -> None:
    # "contiene" un alias fuerte, pero no es igual: no coincide
    assert coincide_exacto("Estadio River Plate Anexo", venue) is False
    assert coincide_exacto("Monumental", venue, "Córdoba") is False
    assert coincide_exacto("Monumental", venue, "Buenos Aires") is True  # alias ambiguo exacto


def test_coincide_exacto_vacios(venue) -> None:
    assert coincide_exacto(None, venue, "Buenos Aires") is False
    assert coincide_exacto("", venue, "Buenos Aires") is False
    assert coincide_exacto("  ", venue) is False


# Pares (nombre, ciudad) tal como aparecen en los fixtures de ESPN (resultados y calendario).
PARES_ESPN = [
    ("Estadio Más Monumental", "Buenos Aires", True),
    ("Mâs Monumental", "Buenos Aires", True),
    ("Mario Alberto Kempes", "Córdoba", False),
    ("Monumental Presidente Perón", "Córdoba", False),
    ("José María Minella", "Buenos Aires", False),
    ("Alberto José Armando (La Bombonera)", "Buenos Aires", False),
    ("Monumental Presidente José Fierro", "Tucuman", False),
    ("Monumental de Victoria (José Dellagiovanna)", "Buenos Aires", False),
    ("Estadio Único Diego Armando Maradona", "La Plata", False),
    ("Diego Armando Maradona", "Buenos Aires", False),
    ("Estadio Nacional Julio Martínez Prádanos", "Santiago", False),
    ("Hard Rock Stadium", "Miami Gardens, Florida", False),
]


@pytest.mark.parametrize("nombre,ciudad,esperado", PARES_ESPN)
def test_coincide_exacto_pares_espn(venue, nombre, ciudad, esperado) -> None:
    assert coincide_exacto(nombre, venue, ciudad) is esperado


def test_coincide_exacto_sobre_fixtures_river(venue) -> None:
    """Sobre los JSON reales del sitio de River solo entra "Estadio Monumental"/"Buenos Aires"."""
    aceptados, rechazados = set(), set()
    for nombre in ["matches_2026-11.json", "matches_2026-12.json"]:
        datos = json.loads((FIXTURES / "river" / nombre).read_text(encoding="utf-8"))
        for partido in datos["data"]:
            par = (partido["venue_name"], partido["venue_city"])
            (aceptados if coincide_exacto(par[0], venue, par[1]) else rechazados).add(par)
    assert aceptados == {("Estadio Monumental", "Buenos Aires")}
    assert ("Estadio Monumental Presidente Perón", "Córdoba") in rechazados
    assert ("Estadio Único", "La Plata") in rechazados


def test_coincide_exacto_thesportsdb(venue) -> None:
    datos = json.loads((FIXTURES / "thesportsdb" / "eventslast_135171.json").read_text(encoding="utf-8"))
    venues = {e["strVenue"]: coincide_exacto(e["strVenue"], venue) for e in datos["results"]}
    assert venues.get("Estadio Mâs Monumental") is True
    assert venues.get("Estadio Único Diego Armando Maradona", False) is False


# ------------------------------------------------------------------ coincide_texto


@pytest.mark.parametrize(
    "texto,esperado",
    [
        # Casos del plan
        ("Estadio River Plate - CABA", True),
        ("Movistar Arena - CABA", False),
        ("Estadio Monumental de Ate, Lima", False),
        ("Estadio River Plate", True),
        # Ubicaciones reales de daleplay.la
        ("Estadio River Plate -  CABA    ", True),
        ("Campo de Polo - CABA", False),
        ("Estadio Vélez Sarsfield - CABA", False),
        ("Quality Espacio - CÓRDOBA", False),
        ("Movistar Arena – Madrid", False),
        ("L2 Arena - Rosario", False),
        # LOCATION real del iCal de Indie Hoy (con escapes)
        ("Estadio River Plate\\, Figueroa Alcorta 7597\\, Nuñez\\, 1428\\, Buenos Aires", True),
        # Variantes de los alias fuertes
        ("Más Monumental", True),
        ("Estadio Mâs Monumental", True),
        ("Monumental de Núñez", True),
        # Exclusiones
        ("Monumental de Victoria (José Dellagiovanna)", False),
        ("Estadio Monumental Presidente Perón, Córdoba", False),
        ("Monumental Presidente José Fierro", False),
        ("Estadio Monumental, Santiago de Chile", False),
        # Ambiguos sin contexto
        ("Estadio Monumental", False),
        ("El Monumental", False),
        # Ambiguos con ciudad válida en el texto
        ("Estadio Monumental - CABA", True),
        ("El Monumental, Buenos Aires", True),
        # Sin alias
        ("", False),
        ("Estadio Único Diego Armando Maradona, La Plata", False),
    ],
)
def test_coincide_texto(venue, texto, esperado) -> None:
    assert coincide_texto(texto, venue) is esperado


def test_coincide_texto_contexto_local(venue) -> None:
    # Fuente solo-Argentina: un alias ambiguo alcanza
    assert coincide_texto("Estadio Monumental", venue, contexto_local=True) is True
    assert coincide_texto("En River", venue, contexto_local=True) is False  # "River" solo no es alias
    # Las exclusiones mandan aunque el contexto sea local
    assert coincide_texto("Estadio Monumental de Victoria", venue, contexto_local=True) is False
    assert coincide_texto("Monumental Presidente Perón", venue, contexto_local=True) is False


def test_coincide_texto_limite_de_palabra(venue) -> None:
    # "Ate" no debe excluir palabras que lo contienen ("Atlético", "Teatro")
    assert coincide_texto("Estadio River Plate - Atlético", venue) is True
    assert coincide_texto("Teatro Estadio River Plate", venue) is True
    # "Monumental" dentro de otra palabra no es alias
    assert coincide_texto("Monumentales - CABA", venue) is False
    assert coincide_texto(None, venue) is False
