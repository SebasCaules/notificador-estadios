"""Tests de la fuente AllAccess sobre los fixtures reales del 2026-12-12."""

from __future__ import annotations

import copy
import json
import re
from datetime import datetime
from typing import Any

import pytest

from conftest import TZ, FakeHttp, leer_fixture
from notificador.sources.base import REGISTRO, ejecutar_fuente
from notificador.sources.ticketing_allaccess import (
    AllAccess,
    artista,
    extraer_datos,
    filtrar_eventos,
    items_de_evento,
    parsear_shows,
    parsear_venue,
)

URL_VENUE = "https://www.allaccess.com.ar/venue/estadio-river"
RE_VENUE = r"https://www\.allaccess\.com\.ar/venue/estadio-river"
_BOOTSTRAP = re.compile(r"(App\.bootstrapData\()(\{.*\})(\);\s*App\.start)", re.DOTALL)


def _fuente(venue) -> AllAccess:
    return AllAccess(venue.fuente("allaccess"))


def _bootstrap(ruta: str) -> dict[str, Any]:
    """JSON embebido completo de un fixture (para armar variantes realistas)."""
    return json.loads(_BOOTSTRAP.search(leer_fixture(ruta)).group(2))


def _html_con(ruta: str, datos: dict[str, Any]) -> str:
    """El HTML real del fixture con el JSON embebido reemplazado por `datos`."""
    return _BOOTSTRAP.sub(
        lambda m: m.group(1) + json.dumps(datos) + m.group(3), leer_fixture(ruta), count=1
    )


def _evento_lista(link: str) -> dict[str, Any]:
    lista = _bootstrap("allaccess/venue_estadio-river.html")["model"]["data"]["events"]["eventList"]
    return copy.deepcopy(next(e for e in lista if e["link"] == link))


def _venue_con_eventos(eventos: list[dict[str, Any]]) -> str:
    datos = _bootstrap("allaccess/venue_estadio-river.html")
    datos["model"]["data"]["events"]["eventList"] = eventos
    return _html_con("allaccess/venue_estadio-river.html", datos)


def _por_id(res) -> dict[str, Any]:
    return {i.id_externo: i for i in res.items}


# ------------------------------------------------------------- fixture real completo


def test_registrada():
    # Basta con haber importado el módulo; no se usa cargar_fuentes() para no depender
    # de los demás adaptadores.
    assert REGISTRO["allaccess"] is AllAccess
    assert REGISTRO["allaccess"].tipo_fuente == "ticketera"


def test_fetch_fixture_real(venue, fake_http, ahora):
    res = _fuente(venue).fetch(venue, fake_http, ahora)

    assert res.fuente == "allaccess"
    assert res.estado == "ok"
    # eventList trae 6 entradas: Karol G dos veces (normal y VIP), Foo Fighters, U2,
    # Estacionamiento U2 y Milo J.
    assert res.total_parseados == 6
    assert len(res.items) == 4
    # Ni la página VIP ni la del estacionamiento se piden.
    assert fake_http.pedidos == [
        URL_VENUE,
        "https://www.allaccess.com.ar/event/karol-g",
        "https://www.allaccess.com.ar/event/foo-fighters",
        "https://www.allaccess.com.ar/event/u2",
        "https://www.allaccess.com.ar/event/milo-j-5-de-junio",
    ]
    assert res.requests == 5

    items = _por_id(res)
    assert set(items) == {"16786:208434", "18337:239575", "19518:266130", "20499:2027-06-05"}

    karol = items["16786:208434"]
    # startDate "2027-02-06T00:00:00Z" → 5/2 21:00 en Buenos Aires.
    assert karol.inicio == datetime(2027, 2, 5, 21, 0, tzinfo=TZ)
    assert karol.inicio.utcoffset().total_seconds() == -3 * 3600
    assert karol.hora_confirmada is True
    assert karol.titulo == "Karol G - Viajando Por El Mundo Tropitour"
    assert karol.participantes == ["Karol G"]
    assert karol.url == karol.url_entradas == "https://www.allaccess.com.ar/event/karol-g"

    foo = items["18337:239575"]
    assert foo.inicio == datetime(2027, 2, 25, 20, 0, tzinfo=TZ)
    assert foo.hora_confirmada is True
    assert foo.titulo == "Foo Fighters"
    assert foo.participantes == ["Foo Fighters"]

    u2 = items["19518:266130"]
    assert u2.inicio == datetime(2027, 3, 29, 19, 30, tzinfo=TZ)
    assert u2.hora_confirmada is True
    assert u2.titulo == "U2: The Greatest Show On Earth World Tour"
    assert u2.participantes == ["U2"]
    assert u2.url_entradas == "https://www.allaccess.com.ar/event/u2"

    # Milo J está en COMING_SOON sin funciones: la fecha sale de "5 de Junio", sin hora.
    milo = items["20499:2027-06-05"]
    assert milo.inicio == datetime(2027, 6, 5, 0, 0, tzinfo=TZ)
    assert milo.hora_confirmada is False
    assert milo.participantes == ["Milo J"]
    assert milo.url == "https://www.allaccess.com.ar/event/milo-j-5-de-junio"
    assert milo.extra["estado_allaccess"] == "COMING_SOON"

    for item in res.items:
        assert item.fuente == "allaccess"
        assert item.venue_id == "monumental"
        assert item.tipo == "recital"
        assert item.estado_reportado == "programado"
        assert item.venue_texto == "Estadio River Plate"
        assert item.inicio.tzinfo is not None


def test_id_externo_estable_entre_corridas(venue, ahora):
    a = _fuente(venue).fetch(venue, FakeHttp(), ahora)
    b = _fuente(venue).fetch(venue, FakeHttp(), ahora)
    assert [i.id_externo for i in a.items] == [i.id_externo for i in b.items]


def test_pasa_respetar_robots(venue, ahora):
    class HttpQueAnota(FakeHttp):
        def __init__(self) -> None:
            super().__init__()
            self.robots: list[bool] = []

        def get_text(self, url: str, **kw: Any) -> str:
            self.robots.append(kw.get("respetar_robots"))
            return super().get_text(url, **kw)

    http = HttpQueAnota()
    _fuente(venue).fetch(venue, http, ahora)
    assert http.robots and all(r is True for r in http.robots)

    cfg = venue.fuente("allaccess").model_copy(update={"robots": "exento"})
    http = HttpQueAnota()
    AllAccess(cfg).fetch(venue, http, ahora)
    assert http.robots and all(r is False for r in http.robots)


# ----------------------------------------------------------------- parseo puro


def test_parsear_venue_y_shows_fixture():
    eventos = parsear_venue(leer_fixture("allaccess/venue_estadio-river.html"))
    assert [e["link"] for e in eventos] == [
        "karol-g",
        "karol-g-viajando-por-el-mundo-tropitour-vip-packages",
        "foo-fighters",
        "u2",
        "estacionamiento-u2",
        "milo-j-5-de-junio",
    ]
    shows = parsear_shows(leer_fixture("allaccess/event_u2.html"))
    assert [(s["id"], s["startDate"]) for s in shows] == [(266130, "2027-03-29T22:30:00Z")]
    assert parsear_shows(leer_fixture("allaccess/event_milo-j-5-de-junio.html")) == []


def test_filtrar_eventos_fixture(venue):
    eventos = parsear_venue(leer_fixture("allaccess/venue_estadio-river.html"))
    filtrados = filtrar_eventos(eventos, venue.fuente("allaccess").params)
    assert [(e["id"], e["link"]) for e in filtrados] == [
        (16786, "karol-g"),
        (18337, "foo-fighters"),
        (19518, "u2"),
        (20499, "milo-j-5-de-junio"),
    ]


def test_excluir_antes_de_deduplicar(venue):
    """Si la entrada VIP (mismo id) viniera primero, igual queda la principal."""
    vip = _evento_lista("karol-g-viajando-por-el-mundo-tropitour-vip-packages")
    normal = _evento_lista("karol-g")
    filtrados = filtrar_eventos([vip, normal], venue.fuente("allaccess").params)
    assert [e["link"] for e in filtrados] == ["karol-g"]


def test_deduplicar_por_id_sin_exclusiones():
    a = _evento_lista("karol-g")
    b = _evento_lista("karol-g-viajando-por-el-mundo-tropitour-vip-packages")
    filtrados = filtrar_eventos([a, b], {})
    assert [e["link"] for e in filtrados] == ["karol-g"]


def test_exclusiones_sin_distinguir_mayusculas():
    estac = _evento_lista("estacionamiento-u2")
    assert estac["name"] == "Estacionamiento U2"
    assert filtrar_eventos([estac], {"excluir_nombres": ["ESTACIONAMIENTO"]}) == []
    assert filtrar_eventos([estac], {"excluir_links": ["Estacionamiento"]}) == []
    assert len(filtrar_eventos([estac], {})) == 1


def test_descarta_otro_venue_id(venue):
    otro = _evento_lista("u2")
    otro["venue"]["id"] = 999
    assert filtrar_eventos([otro], venue.fuente("allaccess").params) == []
    # Sin venue en el evento se acepta: la página ya es la del estadio.
    sin_venue = _evento_lista("u2")
    del sin_venue["venue"]
    assert len(filtrar_eventos([sin_venue], venue.fuente("allaccess").params)) == 1


@pytest.mark.parametrize(
    "nombre,esperado",
    [
        ("Karol G - Viajando Por El Mundo Tropitour", "Karol G"),
        ("U2: The Greatest Show On Earth World Tour", "U2"),
        ("Foo Fighters", "Foo Fighters"),
        ("Milo J", "Milo J"),
        ("  Milo J  ", "Milo J"),
    ],
)
def test_artista(nombre, esperado):
    assert artista(nombre) == esperado


def test_varias_funciones_un_item_por_funcion(venue, ahora):
    shows = parsear_shows(leer_fixture("allaccess/event_u2.html"))
    segunda = copy.deepcopy(shows[0]) | {"id": 266131, "startDate": "2027-03-27T22:30:00Z"}
    items = items_de_evento(_evento_lista("u2"), shows + [segunda], venue, ahora)
    assert [(i.id_externo, i.inicio) for i in items] == [
        ("19518:266130", datetime(2027, 3, 29, 19, 30, tzinfo=TZ)),
        ("19518:266131", datetime(2027, 3, 27, 19, 30, tzinfo=TZ)),
    ]
    assert all(i.hora_confirmada for i in items)


def test_show_sin_fecha_se_ignora_y_cae_al_texto(venue, ahora):
    """Funciones sin `startDate` válido no generan ítems; queda la fecha del texto."""
    shows = [{"id": 1, "startDate": None}, {"id": 2, "startDate": "no-es-fecha"}]
    items = items_de_evento(_evento_lista("karol-g"), shows, venue, ahora)
    assert [(i.id_externo, i.inicio, i.hora_confirmada) for i in items] == [
        ("16786:2027-02-05", datetime(2027, 2, 5, 0, 0, tzinfo=TZ), False)
    ]


def test_sin_funciones_fecha_desde_link(venue, ahora):
    """Si `description` no trae fecha, se usa el link ("milo-j-5-de-junio")."""
    milo = _evento_lista("milo-j-5-de-junio")
    milo["description"] = "Próximamente"
    items = items_de_evento(milo, [], venue, ahora)
    assert [(i.id_externo, i.inicio, i.hora_confirmada) for i in items] == [
        ("20499:2027-06-05", datetime(2027, 6, 5, 0, 0, tzinfo=TZ), False)
    ]


def test_sin_funciones_ni_fecha_no_hay_items(venue, ahora):
    foo = _evento_lista("foo-fighters")  # description "En River", link sin fecha
    assert items_de_evento(foo, [], venue, ahora) == []


# --------------------------------------------------------------- casos rotos


@pytest.mark.parametrize(
    "html",
    [
        "<html><body>Mantenimiento</body></html>",
        "<script>App.bootstrapData({\"model\": {roto}});\nApp.start();</script>",
        "<script>App.bootstrapData({\"model\": {\"data\": {}}});\nApp.start();</script>",
        "",
    ],
)
def test_html_roto_queda_vacia(venue, ahora, html):
    http = FakeHttp({RE_VENUE: html})
    res = _fuente(venue).fetch(venue, http, ahora)
    assert res.total_parseados == 0
    assert res.estado == "vacia"
    assert res.items == []
    assert http.pedidos == [URL_VENUE]  # no se piden páginas de eventos


def test_extraer_datos_roto():
    assert extraer_datos("sin json") is None
    assert extraer_datos("App.bootstrapData([1, 2]);\nApp.start()") is None
    assert parsear_shows("<html></html>") is None


def test_pagina_de_evento_rota_cae_a_la_descripcion(venue, ahora):
    """Si la página de un evento no se puede leer, la fecha sale de `description`."""
    http = FakeHttp({r"https://www\.allaccess\.com\.ar/event/karol-g": "<html>error</html>"})
    res = _fuente(venue).fetch(venue, http, ahora)
    items = _por_id(res)
    assert "16786:208434" not in items
    karol = items["16786:2027-02-05"]
    assert karol.inicio == datetime(2027, 2, 5, 0, 0, tzinfo=TZ)
    assert karol.hora_confirmada is False
    # Las demás no se ven afectadas.
    assert items["19518:266130"].hora_confirmada is True
    assert res.total_parseados == 6


def test_solo_excluidos_queda_sin_eventos_venue(venue, ahora):
    html = _venue_con_eventos([_evento_lista("estacionamiento-u2")])
    http = FakeHttp({RE_VENUE: html})
    res = _fuente(venue).fetch(venue, http, ahora)
    assert res.total_parseados == 1
    assert res.items == []
    assert res.estado == "sin_eventos_venue"
    assert http.pedidos == [URL_VENUE]


def test_error_de_red_se_reporta(venue, ahora):
    def caer(url: str) -> str:
        raise RuntimeError("timeout")

    res = ejecutar_fuente(_fuente(venue), venue, FakeHttp({RE_VENUE: caer}), ahora)
    assert res.estado == "error"
    assert "timeout" in res.error
