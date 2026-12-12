"""Tests de la fuente Live Nation sobre los fixtures reales del 2026-12-12."""

from __future__ import annotations

import copy
import json
from datetime import datetime

import pytest

from conftest import TZ, FakeHttp, leer_fixture
from notificador.sources.base import REGISTRO, ejecutar_fuente
from notificador.sources.promoter_livenation import (
    LiveNation,
    filtrar_venue,
    parsear_documento,
    parsear_pagina,
    url_busqueda,
)

P1 = r"https://www\.livenation\.lat/__api/search/events\?location=Buenos%20Aires"
P2 = P1 + r"&page=2"
P3 = P1 + r"&page=3"
URL_P1 = "https://www.livenation.lat/__api/search/events?location=Buenos%20Aires"


def _p1() -> dict:
    return json.loads(leer_fixture("livenation/events_p1.json"))


def _doc(id_: str) -> dict:
    return copy.deepcopy(next(d for d in _p1()["documents"] if d["id"] == id_))


def _fuente(venue) -> LiveNation:
    return LiveNation(venue.fuente("livenation"))


def _pagina(docs: list[dict], total: int) -> str:
    return json.dumps({"total": total, "hasError": False, "documents": docs})


# ------------------------------------------------------------- fixture real


def test_registrada():
    assert REGISTRO["livenation"] is LiveNation
    assert LiveNation.tipo_fuente == "promotora"


def test_url_busqueda():
    assert url_busqueda("Buenos Aires") == URL_P1
    assert url_busqueda("Buenos Aires", 3) == URL_P1 + "&page=3"


def test_fixture_real(venue, fake_http, ahora):
    res = _fuente(venue).fetch(venue, fake_http, ahora)

    assert res.fuente == "livenation"
    assert res.estado == "ok"
    assert res.total_parseados == 13  # todos los documentos, antes de filtrar
    # total = 13 y la primera página trae 13: no se pide la página 2
    assert fake_http.pedidos == [URL_P1]
    assert res.requests == 1

    resumen = [(i.id_externo, i.inicio, i.hora_confirmada) for i in res.items]
    assert resumen == [
        ("1690280", datetime(2027, 2, 25, 0, 0, tzinfo=TZ), False),
        ("1705440", datetime(2027, 3, 23, 0, 0, tzinfo=TZ), False),
        ("1705442", datetime(2027, 3, 25, 0, 0, tzinfo=TZ), False),
        ("1714054", datetime(2027, 3, 27, 0, 0, tzinfo=TZ), False),
        ("1714056", datetime(2027, 3, 29, 0, 0, tzinfo=TZ), False),
    ]
    # Ningún evento de Movistar Arena, Huracán, Obras ni Parque de la Ciudad
    assert all(i.venue_texto == "Estadio River Plate" for i in res.items)


def test_foo_fighters_campos(venue, fake_http, ahora):
    res = _fuente(venue).fetch(venue, fake_http, ahora)
    ff = next(i for i in res.items if i.id_externo == "1690280")

    assert ff.fuente == "livenation"
    assert ff.venue_id == venue.id
    assert ff.tipo == "recital"
    assert ff.titulo == "Foo Fighters: TAKE COVER TOUR 2027"
    assert ff.participantes == ["Foo Fighters"]
    assert ff.estado_reportado == "programado"
    assert ff.url == (
        "https://www.livenation.lat/event/foo-fighters-take-cover-tour-2027-buenos-aires-tickets-edp1690280"
    )
    assert ff.url_entradas == "https://www.allaccess.com.ar/event/foo-fighters"
    # eventDate "2027-02-25T00:00:00Z" es fecha local: no debe correrse al 24 a las 21:00
    assert ff.inicio.astimezone(TZ).date().isoformat() == "2027-02-25"
    assert ff.inicio.utcoffset().total_seconds() == -3 * 3600


def test_u2_cuatro_noches(venue, fake_http, ahora):
    res = _fuente(venue).fetch(venue, fake_http, ahora)
    u2 = [i for i in res.items if i.participantes == ["U2"]]
    assert [i.inicio.day for i in u2] == [23, 25, 27, 29]
    assert len({i.id_externo for i in u2}) == 4  # una función por documento
    assert all(i.titulo == "U2: The Greatest Show On Earth World Tour" for i in u2)
    assert all(i.url_entradas == "https://www.allaccess.com.ar/event/u2" for i in u2)


def test_respeta_robots_segun_config(venue, ahora):
    class Espia(FakeHttp):
        def __init__(self):
            super().__init__()
            self.robots: list[bool] = []

        def get_text(self, url, **kw):
            self.robots.append(kw.get("respetar_robots"))
            return super().get_text(url, **kw)

        def get_json(self, url, **kw):
            self.robots.append(kw.get("respetar_robots"))
            return super().get_json(url, **kw)

    cfg = venue.fuente("livenation")
    http = Espia()
    LiveNation(cfg).fetch(venue, http, ahora)
    assert http.robots and all(r is True for r in http.robots)

    http = Espia()
    LiveNation(cfg.model_copy(update={"robots": "exento"})).fetch(venue, http, ahora)
    assert http.robots and all(r is False for r in http.robots)


# --------------------------------------------------------------- paginación


def test_pagina_hasta_completar_total(venue, ahora):
    docs = _p1()["documents"]
    http = FakeHttp({P1: _pagina(docs[:7], 13), P2: _pagina(docs[7:], 13)})
    res = _fuente(venue).fetch(venue, http, ahora)

    assert http.pedidos == [URL_P1, URL_P1 + "&page=2"]
    assert res.requests == 2
    assert res.total_parseados == 13
    assert [i.id_externo for i in res.items] == ["1690280", "1705440", "1705442", "1714054", "1714056"]


def test_corta_con_pagina_vacia(venue, ahora):
    # `total` dice 40 pero la página 2 (fixture real) viene sin documentos: se corta ahí.
    http = FakeHttp({P1: _pagina(_p1()["documents"], 40)})
    res = _fuente(venue).fetch(venue, http, ahora)

    assert http.pedidos == [URL_P1, URL_P1 + "&page=2"]
    assert res.total_parseados == 13
    assert len(res.items) == 5


def test_tres_paginas(venue, ahora):
    docs = _p1()["documents"]
    http = FakeHttp(
        {P1: _pagina(docs[:5], 13), P2: _pagina(docs[5:10], 13), P3: _pagina(docs[10:], 13)}
    )
    res = _fuente(venue).fetch(venue, http, ahora)
    assert len(http.pedidos) == 3
    assert res.total_parseados == 13 and len(res.items) == 5


def test_pagina_vacia_fixture():
    docs, total = parsear_pagina(leer_fixture("livenation/events_p2.json"))
    assert docs == [] and total == 13


# ---------------------------------------------------------------- casos límite


def test_show_time_confirma_hora(venue):
    doc = _doc("1690280")
    doc["showTime"] = "20:00"
    item = parsear_documento(doc, venue)
    assert item.hora_confirmada is True
    assert item.inicio == datetime(2027, 2, 25, 20, 0, tzinfo=TZ)


def test_show_time_vacio_sin_hora(venue):
    item = parsear_documento(_doc("1705440"), venue)
    assert item.hora_confirmada is False
    assert (item.inicio.hour, item.inicio.minute) == (0, 0)


def test_documento_borrado_no_se_reporta(venue, ahora):
    datos = _p1()
    for d in datos["documents"]:
        if d["id"] == "1714054":
            d["isDeleted"] = True
    http = FakeHttp({P1: json.dumps(datos)})
    res = _fuente(venue).fetch(venue, http, ahora)
    assert res.total_parseados == 13  # se leyó igual
    assert "1714054" not in {i.id_externo for i in res.items}
    assert len(res.items) == 4


def test_venue_id_como_texto(venue):
    # El id del venue puede llegar como número o como texto: se compara como texto.
    doc = _doc("1690280")
    doc["venue"]["id"] = "1357897"
    assert len(filtrar_venue([doc], venue, 1357897)) == 1
    assert len(filtrar_venue([doc], venue, "1357897")) == 1
    assert filtrar_venue([doc], venue, 1358277) == []


def test_lineup_tbc_usa_titulo(venue):
    doc = _doc("1690280")
    doc["lineup"] = [{"name": "TBC"}]
    assert parsear_documento(doc, venue).participantes == ["Foo Fighters"]
    doc["lineup"] = []
    assert parsear_documento(doc, venue).participantes == ["Foo Fighters"]


def test_lineup_prefiere_principal(venue):
    doc = _doc("1705440")
    doc["lineup"] = [
        {"name": "Banda Soporte", "isPrimary": False},
        {"name": "U2", "isPrimary": True},
    ]
    assert parsear_documento(doc, venue).participantes == ["U2"]


def test_sin_entradas_ni_url_absoluta(venue):
    doc = _doc("1690280")
    doc["tickets"] = []
    doc["localizations"][0]["url"] = "https://www.livenation.lat/event/x"
    item = parsear_documento(doc, venue)
    assert item.url_entradas is None
    assert item.url == "https://www.livenation.lat/event/x"


def test_documento_incompleto_se_descarta(venue):
    doc = _doc("1690280")
    doc["eventDate"] = ""
    assert parsear_documento(doc, venue) is None


def test_sin_eventos_del_estadio(venue, ahora):
    otros = [d for d in _p1()["documents"] if d["venue"]["id"] != 1357897]
    http = FakeHttp({P1: _pagina(otros, len(otros))})
    res = _fuente(venue).fetch(venue, http, ahora)
    assert res.estado == "sin_eventos_venue"
    assert res.total_parseados == 8 and res.items == []


@pytest.mark.parametrize(
    "texto",
    [
        "<html><body>Access denied</body></html>",  # HTML en lugar de JSON
        '{"total": 13, "hasError": true}',  # sin documents
        '{"total": 13, "documents": null}',
        "[]",
    ],
)
def test_json_roto_queda_vacia(venue, ahora, texto):
    http = FakeHttp({P1: texto})
    res = _fuente(venue).fetch(venue, http, ahora)
    assert res.total_parseados == 0
    assert res.estado == "vacia"
    assert res.items == []
    assert http.pedidos == [URL_P1]


def test_ejecutar_fuente_ok(venue, fake_http, ahora):
    res = ejecutar_fuente(_fuente(venue), venue, fake_http, ahora)
    assert res.estado == "ok" and res.error is None and len(res.items) == 5
