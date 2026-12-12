"""Tests de la fuente ESPN (calendario de equipos en espn.com.ar).

Todo corre sobre las páginas reales capturadas el 2026-12-12 (`tests/fixtures/espn/`):
- `calendario_river.html`: 2 partidos próximos; solo el amistoso con Inter Miami CF
  (2027-01-19, hora a definir) es en el Monumental. El otro es en La Plata.
- `calendario_argentina.html`: la Selección sin partidos próximos (`events == []`).
- `resultados_*.html`: misma estructura bajo `results`, con estadios reales para probar
  el filtro ("Estadio Más Monumental", "Mâs Monumental", "Monumental Presidente Perón"…).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from conftest import AHORA, TZ, FakeHttp, leer_fixture
from notificador.sources.base import cargar_fuentes
from notificador.sources.football_base import FootballSource
from notificador.sources.football_espn import (
    Espn,
    extraer_eventos,
    filtrar_venue,
    parsear_evento,
    url_calendario,
)

URL_RIVER = "https://www.espn.com.ar/futbol/equipo/calendario/_/id/16/river-plate"
URL_ARG = "https://www.espn.com.ar/futbol/equipo/calendario/_/id/202/argentina"
RE_RIVER = r"https://www\.espn\.com\.ar/futbol/equipo/calendario/_/id/16/river-plate"
RE_ARG = r"https://www\.espn\.com\.ar/futbol/equipo/calendario/_/id/202/argentina"


def _fuente(venue) -> Espn:
    return Espn(venue.fuente("espn"))


def _eventos(ruta: str, clave: str) -> list[dict[str, Any]]:
    eventos = extraer_eventos(leer_fixture(ruta), clave)
    assert eventos is not None, f"no se pudo interpretar {ruta}"
    return eventos


def _evento(**cambios: Any) -> dict[str, Any]:
    """Evento con la forma real de ESPN (copiado del amistoso con Inter Miami)."""
    base = {
        "id": "401934377",
        "date": "2027-01-19T20:00Z",
        "tbd": True,
        "completed": False,
        "link": "/futbol/partido/_/juegoId/401934377/inter-miami-cf-river-plate",
        "teams": [
            {"displayName": "River Plate", "isHome": True},
            {"displayName": "Inter Miami CF", "isHome": False},
        ],
        "league": "Amistoso de Clubes",
        "venue": {"fullName": "Estadio Más Monumental", "address": {"city": "Buenos Aires"}},
        "status": {"state": "pre", "detail": "1/19 - P.A."},
    }
    base.update(cambios)
    return base


# ------------------------------------------------------------------ registro y URL


def test_registrada_y_hereda_de_football_source():
    assert cargar_fuentes()["espn"] is Espn
    assert issubclass(Espn, FootballSource)
    assert Espn.tipo_fuente == "futbol"


def test_url_calendario():
    assert url_calendario(16, "river-plate") == URL_RIVER
    assert url_calendario("202", "argentina") == URL_ARG


# --------------------------------------------------------------- fetch sobre fixtures


def test_fetch_fixture_real(venue, fake_http, ahora):
    res = _fuente(venue).fetch(venue, fake_http, ahora)

    assert fake_http.pedidos == [URL_RIVER, URL_ARG]
    assert res.fuente == "espn"
    assert res.estado == "ok"
    assert res.requests == 2
    # River: 2 eventos leídos; Argentina: 0 eventos pero la página se interpretó → cuenta 1.
    assert res.total_parseados == 3
    assert len(res.items) == 1

    item = res.items[0]
    assert item.fuente == "espn"
    assert item.id_externo == "401934377"
    assert item.venue_id == "monumental"
    assert item.tipo == "partido"
    assert item.titulo == "River Plate vs Inter Miami CF"
    assert item.participantes == ["River Plate", "Inter Miami CF"]
    # `tbd`: la hora publicada (20:00Z) es ficticia → 00:00 locales del día, sin hora.
    assert item.inicio == datetime(2027, 1, 19, 0, 0, tzinfo=TZ)
    assert item.inicio.utcoffset() == TZ.utcoffset(item.inicio)
    assert item.hora_confirmada is False
    assert item.estado_reportado == "programado"
    assert item.url == "https://www.espn.com.ar/futbol/partido/_/juegoId/401934377/inter-miami-cf-river-plate"
    assert item.venue_texto == "Estadio Más Monumental"
    assert item.extra["competicion"]


def test_fetch_excluye_partido_en_otro_estadio(venue, fake_http, ahora):
    """El 12/12 River juega con Rosario Central en La Plata: no entra."""
    eventos = _eventos("espn/calendario_river.html", "fixtures")
    assert {e["id"] for e in eventos} == {"401938808", "401934377"}
    res = _fuente(venue).fetch(venue, fake_http, ahora)
    assert "401938808" not in {i.id_externo for i in res.items}


def test_fetch_respeta_robots_segun_config(venue, ahora):
    llamadas: list[dict[str, Any]] = []

    class HttpQueAnota(FakeHttp):
        def get_text(self, url: str, **kw: Any) -> str:
            llamadas.append(kw)
            return super().get_text(url, **kw)

    fuente = _fuente(venue)
    fuente.fetch(venue, HttpQueAnota(), ahora)
    assert llamadas and all(kw.get("respetar_robots") is True for kw in llamadas)

    exenta = Espn(venue.fuente("espn").model_copy(update={"robots": "exento"}))
    llamadas.clear()
    exenta.fetch(venue, HttpQueAnota(), ahora)
    assert llamadas and all(kw.get("respetar_robots") is False for kw in llamadas)


def test_fetch_sin_equipos_configurados(venue, fake_http, ahora):
    cfg = venue.fuente("espn").model_copy(update={"params": {"equipos": []}})
    res = Espn(cfg).fetch(venue, fake_http, ahora)
    assert fake_http.pedidos == []
    assert res.total_parseados == 0 and res.estado == "vacia"


# ------------------------------------------------------------- HTML roto y casos límite


@pytest.mark.parametrize(
    "html",
    [
        "<html><body>rediseño</body></html>",
        "<script>window['__espnfitt__'] = {roto: ;</script>",
        "<script>window['__espnfitt__'] = {\"page\": {\"content\": {}}};</script>",
        "",
    ],
    ids=["sin-json", "json-roto", "sin-clave-fixtures", "vacio"],
)
def test_html_roto_da_total_cero(venue, ahora, html):
    http = FakeHttp({RE_RIVER: html, RE_ARG: html})
    res = _fuente(venue).fetch(venue, http, ahora)
    assert res.total_parseados == 0
    assert res.items == []
    assert res.estado == "vacia"
    assert res.requests == 2


def test_un_equipo_roto_no_suma_y_el_otro_si(venue, ahora):
    """River roto: solo cuenta Argentina (página válida sin partidos = 1)."""
    http = FakeHttp({RE_RIVER: "<html>rediseño</html>"})
    res = _fuente(venue).fetch(venue, http, ahora)
    assert res.total_parseados == 1
    assert res.items == []
    assert res.estado == "sin_eventos_venue"


def test_seleccion_sin_partidos_no_marca_vacia(venue, ahora):
    """Los dos equipos sin partidos próximos: no es parser roto, es fuera de temporada."""
    sin_partidos = leer_fixture("espn/calendario_argentina.html")
    assert extraer_eventos(sin_partidos, "fixtures") == []
    http = FakeHttp({RE_RIVER: sin_partidos})
    res = _fuente(venue).fetch(venue, http, ahora)
    assert res.total_parseados == 2
    assert res.estado == "sin_eventos_venue"


def test_pagina_de_resultados_no_sirve_como_calendario():
    """La página de resultados no trae `fixtures`: se reporta como no interpretable."""
    html = leer_fixture("espn/resultados_river.html")
    assert extraer_eventos(html, "fixtures") is None
    assert len(extraer_eventos(html, "results")) == 52


def test_tbd_toma_el_dia_local_convertido(venue):
    """02:00Z del 20/01 son las 23:00 del 19/01 en Buenos Aires: el día es el 19."""
    item = parsear_evento(_evento(date="2027-01-20T02:00Z"), venue)
    assert item.inicio == datetime(2027, 1, 19, 0, 0, tzinfo=TZ)
    assert item.hora_confirmada is False


def test_hora_confirmada_se_convierte_a_local(venue):
    item = parsear_evento(_evento(tbd=False, date="2027-01-20T02:00Z"), venue)
    assert item.inicio == datetime(2027, 1, 19, 23, 0, tzinfo=TZ)
    assert item.hora_confirmada is True


@pytest.mark.parametrize(
    "detalle,completed,esperado",
    [
        ("1/19 - P.A.", False, "programado"),
        ("Finalizado", True, "finalizado"),
        ("Aplazado", False, "reprogramado"),
        ("Postponed", False, "reprogramado"),
        ("Suspendido", False, "suspendido"),
        ("Cancelado", False, "cancelado"),
    ],
)
def test_estado_reportado(venue, detalle, completed, esperado):
    evento = _evento(completed=completed, status={"state": "post", "detail": detalle})
    assert parsear_evento(evento, venue).estado_reportado == esperado


@pytest.mark.parametrize(
    "cambios",
    [
        {"id": None},
        {"date": ""},
        {"date": "no-es-fecha"},
        {"teams": []},
        {"teams": [{"displayName": "River Plate", "isHome": True}]},
        {"teams": [{"displayName": "A", "isHome": True}, {"displayName": "B", "isHome": True}]},
        {"teams": [{"displayName": "", "isHome": True}, {"displayName": "B", "isHome": False}]},
    ],
    ids=["sin-id", "sin-fecha", "fecha-invalida", "sin-equipos", "un-equipo", "dos-locales", "nombre-vacio"],
)
def test_evento_incompleto_se_descarta(venue, cambios):
    assert parsear_evento(_evento(**cambios), venue) is None
    assert filtrar_venue([_evento(**cambios)], venue) == []


def test_link_absoluto_y_ausente(venue):
    assert parsear_evento(_evento(link="https://otro.example/x"), venue).url == "https://otro.example/x"
    assert parsear_evento(_evento(link=None), venue).url is None


def test_deduplica_por_id_entre_equipos(venue):
    """Un partido en el calendario de los dos equipos se informa una sola vez."""
    assert len(filtrar_venue([_evento(), _evento()], venue)) == 1


# --------------------------------------------------------------- filtro por estadio


@pytest.mark.parametrize(
    "nombre,ciudad,entra",
    [
        ("Estadio Más Monumental", "Buenos Aires", True),
        ("Mâs Monumental", "Buenos Aires", True),
        ("Estadio Monumental", "Buenos Aires", True),
        ("Estadio Monumental", None, False),  # alias ambiguo sin ciudad
        ("Estadio Más Monumental", "Córdoba", False),  # alias fuerte con ciudad inválida
        ("Monumental Presidente Perón", "Córdoba", False),
        ("Monumental de Victoria (José Dellagiovanna)", "Buenos Aires", False),
        ("Monumental Presidente José Fierro", "Tucuman", False),
        ("Estadio Único Diego Armando Maradona", "La Plata", False),
    ],
)
def test_filtro_por_nombre_y_ciudad(venue, nombre, ciudad, entra):
    direccion = {"city": ciudad} if ciudad is not None else {}
    evento = _evento(venue={"fullName": nombre, "address": direccion})
    assert bool(filtrar_venue([evento], venue)) is entra


def test_filtro_resultados_river(venue):
    eventos = _eventos("espn/resultados_river.html", "results")
    items = filtrar_venue(eventos, venue)
    ids = {i.id_externo for i in items}

    assert len(items) == 26  # todos los "Estadio Más Monumental" / "Buenos Aires"
    assert all(i.venue_texto == "Estadio Más Monumental" for i in items)
    assert all(i.estado_reportado == "finalizado" and i.hora_confirmada for i in items)
    # Otros "Monumental" que NO son el estadio de River:
    assert "401936413" not in ids  # Monumental Presidente Perón (Córdoba)
    assert "401841488" not in ids  # Monumental de Victoria (José Dellagiovanna)
    assert "401841559" not in ids  # Monumental Presidente José Fierro (Tucumán)
    # Nunca por localía: River local en Salta no entra.
    assert "401861869" not in ids

    ultimo = next(i for i in items if i.id_externo == "401937453")
    assert ultimo.titulo == "River Plate vs Independiente"
    assert ultimo.inicio == datetime(2026, 12, 6, 19, 0, tzinfo=TZ)
    assert ultimo.url == "https://www.espn.com.ar/futbol/partido/_/juegoId/401937453/independiente-river-plate"


def test_filtro_resultados_argentina(venue):
    eventos = _eventos("espn/resultados_argentina.html", "results")
    items = filtrar_venue(eventos, venue)
    ids = {i.id_externo for i in items}

    # "Estadio Más Monumental" (Benín, Burkina Faso) y "Mâs Monumental" (2025) entran.
    assert ids == {"401921408", "401921544", "684658", "684653", "684643"}
    mas = next(i for i in items if i.id_externo == "684658")
    assert mas.venue_texto == "Mâs Monumental"
    assert mas.titulo == "Argentina vs Venezuela"
    assert mas.inicio == datetime(2025, 9, 4, 20, 30, tzinfo=TZ)
    assert mas.hora_confirmada is True
    # Córdoba (Mario Alberto Kempes) y La Bombonera no entran.
    assert "401930895" not in ids and "401930876" not in ids


def test_ahora_no_filtra_pasados(venue, ahora):
    """La fuente entrega también partidos pasados: los descarta el pipeline."""
    eventos = _eventos("espn/resultados_river.html", "results")
    items = filtrar_venue(eventos, venue)
    assert any(i.inicio < AHORA for i in items)
