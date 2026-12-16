"""Tests de la fuente TheSportsDB y del stub de API-Football (sobre fixtures reales)."""

from __future__ import annotations

import json
import re
from datetime import datetime

import pytest

from conftest import TZ, FakeHttp, leer_fixture
from notificador.sources.base import REGISTRO, ejecutar_fuente
from notificador.sources.football_api_football import ApiFootball
from notificador.sources.football_thesportsdb import (
    TheSportsDB,
    estado_reportado,
    evento_a_item,
    inicio_evento,
    leer_eventos,
    parsear_respuesta,
    sin_partidos,
)

URL_RIVER = "https://www.thesportsdb.com/api/v1/json/123/eventsnext.php?id=135171"
URL_ARGENTINA = "https://www.thesportsdb.com/api/v1/json/123/eventsnext.php?id=134509"
# Los overrides de FakeHttp son regex: se escapan las URLs literales.
RE_RIVER = re.escape(URL_RIVER)
RE_ARGENTINA = re.escape(URL_ARGENTINA)
VENUE_TSDB = "28463"  # idVenue del Estadio Mâs Monumental en TheSportsDB


def _fuente(venue) -> TheSportsDB:
    return TheSportsDB(venue.fuente("thesportsdb"))


def _evento_ultimo() -> dict:
    return json.loads(leer_fixture("thesportsdb/eventslast_135171.json"))["results"][0]


# ------------------------------------------------------------------- fetch


def test_fetch_fixture_real(venue, fake_http, ahora):
    res = _fuente(venue).fetch(venue, fake_http, ahora)
    # El próximo partido de River es en La Plata (idVenue 20272) y la Selección no
    # tiene eventos (`events: null`): se leyó 1 evento y ninguno es del estadio.
    assert res.fuente == "thesportsdb"
    assert res.estado == "sin_eventos_venue"
    assert res.total_parseados == 1
    assert res.items == []
    assert res.requests == 2
    assert fake_http.pedidos == [URL_RIVER, URL_ARGENTINA]


def test_fetch_con_partido_en_el_estadio(venue, ahora):
    # Se simula que el próximo partido de River se juega en el Monumental.
    ev = json.loads(leer_fixture("thesportsdb/eventsnext_135171.json"))
    ev["events"][0]["idVenue"] = VENUE_TSDB
    ev["events"][0]["strVenue"] = "Estadio Mâs Monumental"
    http = FakeHttp({RE_RIVER: json.dumps(ev)})
    res = _fuente(venue).fetch(venue, http, ahora)
    assert res.estado == "ok"
    assert res.total_parseados == 1
    (item,) = res.items
    assert item.id_externo == "2646774"
    assert item.titulo == "River Plate vs Rosario Central"
    assert item.participantes == ["River Plate", "Rosario Central"]
    # strTimestamp 22:00 UTC → 19:00 en Buenos Aires.
    assert item.inicio == datetime(2026, 12, 12, 19, 0, tzinfo=TZ)
    assert item.inicio.utcoffset().total_seconds() == -3 * 3600
    assert item.hora_confirmada is True
    assert item.estado_reportado == "programado"
    assert item.venue_id == venue.id
    assert item.tipo == "partido"
    assert item.venue_texto == "Estadio Mâs Monumental"
    assert item.extra == {"competicion": "Argentinian Primera Division"}


def test_fetch_no_duplica_partido_entre_equipos(venue, ahora):
    # El mismo partido en el calendario de los dos equipos sale una sola vez.
    datos = {"events": [dict(_evento_ultimo(), strStatus="NS")]}
    texto = json.dumps(datos)
    http = FakeHttp({RE_RIVER: texto, RE_ARGENTINA: texto})
    res = _fuente(venue).fetch(venue, http, ahora)
    assert res.total_parseados == 2
    assert [i.id_externo for i in res.items] == ["2635157"]


def test_fetch_respeta_robots_segun_config(venue, ahora):
    recibidos = []

    class HttpEspia(FakeHttp):
        def get_json(self, url, **kw):
            recibidos.append(kw.get("respetar_robots"))
            return super().get_json(url, **kw)

    fuente = _fuente(venue)
    fuente.fetch(venue, HttpEspia(), ahora)
    assert recibidos == [fuente.respetar_robots] * 2


@pytest.mark.parametrize("roto", ['{"error": "x"}', "[]", '{"events": "nada"}', '"texto"'])
def test_json_con_estructura_inesperada_queda_vacia(venue, ahora, roto):
    http = FakeHttp({RE_RIVER: roto, RE_ARGENTINA: roto})
    res = _fuente(venue).fetch(venue, http, ahora)
    assert res.total_parseados == 0
    assert res.estado == "vacia"


def test_respuesta_no_json_es_error(venue, ahora):
    http = FakeHttp({RE_RIVER: "<html>Cloudflare</html>"})
    res = ejecutar_fuente(_fuente(venue), venue, http, ahora)
    assert res.estado == "error"
    assert res.total_parseados == 0


def test_registrada():
    # Se consulta REGISTRO directo: `cargar_fuentes` importaría módulos de otras unidades.
    assert REGISTRO["thesportsdb"] is TheSportsDB


# ------------------------------------------------------------- parseo puro


def test_parser_filtro_positivo_eventslast(venue):
    datos = json.loads(leer_fixture("thesportsdb/eventslast_135171.json"))
    items, total = parsear_respuesta(datos, venue, VENUE_TSDB)
    assert total == 1
    (item,) = items
    assert item.fuente == "thesportsdb"
    assert item.id_externo == "2635157"
    assert item.titulo == "River Plate vs Independiente"
    assert item.inicio == datetime(2026, 12, 6, 19, 0, tzinfo=TZ)
    assert item.hora_confirmada is True
    assert item.venue_texto == "Estadio Mâs Monumental"
    assert item.estado_reportado == "finalizado"  # strStatus "FT"


def test_parser_filtro_negativo_la_plata(venue):
    datos = json.loads(leer_fixture("thesportsdb/eventsnext_135171.json"))
    items, total = parsear_respuesta(datos, venue, VENUE_TSDB)
    assert total == 1
    assert items == []  # Estadio Único Diego Armando Maradona, idVenue 20272


def test_parser_events_null():
    datos = json.loads(leer_fixture("thesportsdb/eventsnext_134509.json"))
    assert datos == {"events": None}
    assert leer_eventos(datos) == []


def test_parser_venue_id_numerico_o_texto(venue):
    ev = dict(_evento_ultimo(), idVenue=28463)
    items, _ = parsear_respuesta({"events": [ev]}, venue, "28463")
    assert len(items) == 1
    items, _ = parsear_respuesta({"events": [ev]}, venue, 28463)
    assert len(items) == 1


def test_parser_sin_idvenue_no_entra(venue):
    ev = dict(_evento_ultimo(), idVenue=None)
    items, total = parsear_respuesta({"events": [ev]}, venue, VENUE_TSDB)
    assert (items, total) == ([], 1)


def test_postergado_es_reprogramado(venue):
    ev = dict(_evento_ultimo(), strPostponed="yes", strStatus="Match Postponed")
    assert estado_reportado(ev) == "reprogramado"
    assert evento_a_item(ev, venue, "thesportsdb").estado_reportado == "reprogramado"
    assert estado_reportado(dict(ev, strPostponed="no", strStatus="NS")) == "programado"


def test_inicio_sin_timestamp_usa_fecha_y_hora_utc():
    ev = {"strTimestamp": "", "dateEvent": "2027-01-19", "strTime": "23:30:00"}
    assert inicio_evento(ev) == (datetime(2027, 1, 19, 20, 30, tzinfo=TZ), True)


def test_inicio_solo_fecha_sin_hora_confirmada():
    ev = {"strTimestamp": None, "dateEvent": "2027-01-19", "strTime": None}
    assert inicio_evento(ev) == (datetime(2027, 1, 19, 0, 0, tzinfo=TZ), False)


def test_inicio_con_zona_explicita():
    ev = {"strTimestamp": "2026-12-12T22:00:00+00:00"}
    assert inicio_evento(ev) == (datetime(2026, 12, 12, 19, 0, tzinfo=TZ), True)


def test_evento_incompleto_se_cuenta_pero_no_genera_item(venue):
    ev = dict(_evento_ultimo(), strTimestamp="", dateEvent="", strTime="")
    items, total = parsear_respuesta({"events": [ev]}, venue, VENUE_TSDB)
    assert (items, total) == ([], 1)
    ev = dict(_evento_ultimo(), strAwayTeam="")
    assert evento_a_item(ev, venue, "thesportsdb") is None


class _HttpFijo:
    """Devuelve respuestas fijas, en orden (no necesita fixtures)."""

    def __init__(self, *respuestas):
        self._respuestas = list(respuestas)

    def get_json(self, url, **kwargs):
        return self._respuestas.pop(0)


@pytest.mark.parametrize("datos,esperado", [
    ({"events": None}, True),
    ({"events": []}, True),
    ({"results": None}, True),
    ({"events": [{"idEvent": "1"}]}, False),
    ({"events": "x"}, False),
    ({}, False),
    ({"error": "límite"}, False),
    (None, False),
    ([], False),
])
def test_sin_partidos(datos, esperado):
    assert sin_partidos(datos) is esperado


def test_receso_sin_partidos_no_es_falla(venue, ahora):
    # Entre temporadas la API responde {"events": null} para todos los equipos.
    res = _fuente(venue).fetch(venue, _HttpFijo({"events": None}, {"events": None}), ahora)
    assert res.estado == "sin_eventos_venue"
    assert (res.items, res.total_parseados, res.requests) == ([], 0, 2)
    assert "próximos partidos" in res.detalle


@pytest.mark.parametrize("rara", [{}, {"events": "x"}, None, {"error": "límite"}])
def test_estructura_inesperada_sigue_siendo_vacia(venue, ahora, rara):
    res = _fuente(venue).fetch(venue, _HttpFijo({"events": None}, rara), ahora)
    assert res.estado == "vacia"


# ------------------------------------------------------------- API-Football


def test_api_football_es_stub(venue, fake_http, ahora):
    cfg = venue.fuente("api_football")
    assert cfg is not None and cfg.habilitada is False
    assert REGISTRO["api_football"] is ApiFootball
    fuente = ApiFootball(cfg)
    with pytest.raises(NotImplementedError, match="requiere cuenta"):
        fuente.fetch(venue, fake_http, ahora)
    assert fake_http.pedidos == []
    res = ejecutar_fuente(fuente, venue, fake_http, ahora)
    assert res.estado == "error"
    assert "docs/ACCOUNTS.md" in res.error
