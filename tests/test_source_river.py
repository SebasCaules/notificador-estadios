"""Tests de la fuente River Plate oficial y de la base común de fútbol.

Todo corre sobre las respuestas reales de la API capturadas el 2026-12-12
(`tests/fixtures/river/`). Los meses sin fixture los responde `FakeHttp` con el mes vacío.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

import pytest

from conftest import AHORA, TZ, FakeHttp, leer_fixture
from notificador.sources.base import REGISTRO, cargar_fuentes
from notificador.sources.football_base import FootballSource, item_partido
from notificador.sources.football_river import (
    RiverOficial,
    filtrar_venue,
    meses_a_pedir,
    parsear_mes,
    parsear_partido,
    url_mes,
)

URL_DIC = "https://www.riverplate.com/api/v1/sports/opta/matches?sport_id=1&month=12&year=2026&limit=31"
URL_NOV = "https://www.riverplate.com/api/v1/sports/opta/matches?sport_id=1&month=11&year=2026&limit=31"
RE_RIVER = r"https://www\.riverplate\.com/api/v1/sports/opta/matches\?.+"


def _fuente(venue, **params: Any) -> RiverOficial:
    cfg = venue.fuente("river_oficial")
    if params:
        cfg = cfg.model_copy(update={"params": {**cfg.params, **params}})
    return RiverOficial(cfg)


def _partidos(ruta: str) -> list[dict[str, Any]]:
    return json.loads(leer_fixture(ruta))["data"]


def _respuesta(partidos: list[dict[str, Any]]) -> str:
    return json.dumps({"success": True, "data": partidos}, ensure_ascii=False)


def _solo_diciembre(partidos: list[dict[str, Any]]) -> FakeHttp:
    """Diciembre devuelve `partidos`; el resto de los meses, vacío."""
    vacio = leer_fixture("river/matches_2027-1.json")
    return FakeHttp({re.escape(URL_DIC): _respuesta(partidos), RE_RIVER: vacio})


# --------------------------------------------------------------------- base común


def test_football_source_es_base_de_futbol():
    assert FootballSource.tipo_fuente == "futbol"
    assert issubclass(RiverOficial, FootballSource)
    assert RiverOficial.tipo_fuente == "futbol"
    assert RiverOficial.nombre == "river_oficial"
    assert cargar_fuentes()["river_oficial"] is RiverOficial
    # la base no se registra: solo los adaptadores concretos
    assert FootballSource not in REGISTRO.values()


def test_item_partido_convencion(venue):
    inicio = datetime(2027, 1, 19, 21, 0, tzinfo=TZ)
    item = item_partido(
        fuente="espn",
        id_externo=123,
        venue=venue,
        local=" River Plate ",
        visitante="Inter Miami CF",
        inicio=inicio,
        hora_confirmada=True,
        competicion="Amistoso",
        url="https://ejemplo.invalid/partido",
        venue_texto="Estadio Mâs Monumental",
    )
    assert item.tipo == "partido"
    assert item.titulo == "River Plate vs Inter Miami CF"
    assert item.participantes == ["River Plate", "Inter Miami CF"]
    assert item.extra == {"competicion": "Amistoso"}
    assert item.id_externo == "123"
    assert item.venue_id == venue.id
    assert item.estado_reportado == "programado"
    assert item.inicio == inicio and item.inicio.utcoffset() == inicio.utcoffset()
    assert item.url == "https://ejemplo.invalid/partido"
    assert item.venue_texto == "Estadio Mâs Monumental"


def test_item_partido_pasa_a_hora_local_y_rechaza_sin_zona(venue):
    from datetime import timezone

    utc = datetime(2027, 1, 20, 0, 0, tzinfo=timezone.utc)
    item = item_partido(
        fuente="x", id_externo="1", venue=venue, local="A", visitante="B",
        inicio=utc, hora_confirmada=True,
    )
    assert item.inicio == utc
    assert item.inicio.tzinfo is not None and str(item.inicio.tzinfo) == "America/Argentina/Buenos_Aires"
    assert (item.inicio.date().isoformat(), item.inicio.hour) == ("2027-01-19", 21)
    assert item.extra == {"competicion": None}

    with pytest.raises(ValueError):
        item_partido(
            fuente="x", id_externo="1", venue=venue, local="A", visitante="B",
            inicio=datetime(2027, 1, 19, 21, 0), hora_confirmada=True,
        )


# -------------------------------------------------------------------- fetch real


def test_fetch_diciembre_fixture_real(venue, fake_http, ahora):
    res = _fuente(venue).fetch(venue, fake_http, ahora)

    # mes de `ahora` + 5 siguientes (meses_adelante de venues.yaml), mes sin cero a la izquierda
    esperadas = [url_mes(12, 2026)] + [url_mes(m, 2027) for m in range(1, 6)]
    assert fake_http.pedidos == esperadas
    assert fake_http.pedidos[0] == URL_DIC
    assert res.requests == 6

    # diciembre trae 2 partidos; enero a mayo, vacíos
    assert res.total_parseados == 2
    assert res.estado == "ok"
    assert len(res.items) == 1

    it = res.items[0]
    assert it.fuente == "river_oficial"
    assert it.id_externo == "2701791"
    assert it.titulo == "River Plate vs Independiente"
    assert it.participantes == ["River Plate", "Independiente"]
    assert it.inicio == datetime(2026, 12, 6, 19, 0, tzinfo=TZ)
    assert it.hora_confirmada is True
    assert it.estado_reportado == "finalizado"  # match_status = finished
    assert it.venue_texto == "Estadio Monumental"
    assert it.extra["competicion"] == "Liga Profesional Argentina 2026"
    assert it.tipo == "partido" and it.venue_id == "monumental"
    # Rosario Central vs River en el Estadio Único de La Plata no es del estadio
    assert all("Rosario Central" not in i.titulo for i in res.items)


def test_fetch_noviembre_excluye_monumental_de_cordoba(venue, fake_http):
    ahora_nov = datetime(2026, 11, 15, 12, 0, tzinfo=TZ)
    res = _fuente(venue, meses_adelante=1).fetch(venue, fake_http, ahora_nov)

    assert fake_http.pedidos == [URL_NOV, URL_DIC]
    assert res.total_parseados == 6  # 4 de noviembre + 2 de diciembre
    assert res.estado == "ok"

    por_id = {i.id_externo: i for i in res.items}
    assert set(por_id) == {"2700353", "2701791"}

    lanus = por_id["2700353"]
    assert lanus.titulo == "River Plate vs Lanús"
    assert lanus.inicio == datetime(2026, 11, 22, 19, 0, tzinfo=TZ)
    assert lanus.hora_confirmada is True
    assert lanus.estado_reportado == "finalizado"

    # Falso positivo real: Instituto vs River en el "Estadio Monumental Presidente Perón"
    # (Córdoba). Contiene "Estadio Monumental" pero es otro estadio: no debe entrar.
    assert "2701379" not in por_id
    assert all("Instituto" not in i.titulo for i in res.items)
    # Boca vs River (Armando) y Aldosivi vs River (Mar del Plata) tampoco
    assert all(i.participantes[0] == "River Plate" for i in res.items)


def test_meses_a_pedir_cruza_el_anio():
    assert meses_a_pedir(AHORA, 2) == [(12, 2026), (1, 2027), (2, 2027)]
    assert meses_a_pedir(AHORA, 0) == [(12, 2026)]
    assert meses_a_pedir(datetime(2027, 3, 1, 0, 30, tzinfo=TZ), 1) == [(3, 2027), (4, 2027)]


def test_pasa_respetar_robots_en_cada_pedido(venue, ahora):
    class Espia(FakeHttp):
        def __init__(self) -> None:
            super().__init__()
            self.kwargs: list[dict[str, Any]] = []

        def get_text(self, url: str, **kw: Any) -> str:
            self.kwargs.append(kw)
            return super().get_text(url, **kw)

        def get_json(self, url: str, **kw: Any) -> Any:
            self.kwargs.append(kw)
            return super().get_json(url, **kw)

    http = Espia()
    fuente = _fuente(venue)
    fuente.fetch(venue, http, ahora)
    assert http.kwargs and all(kw.get("respetar_robots") is fuente.respetar_robots for kw in http.kwargs)


# ------------------------------------------------------------ roto, vacío, límites


def test_json_roto_da_total_cero(venue, ahora):
    http = FakeHttp({RE_RIVER: "<html>Service Unavailable</html>"})
    res = _fuente(venue).fetch(venue, http, ahora)
    assert res.total_parseados == 0
    assert res.items == []
    assert res.estado == "vacia"
    assert res.requests == 6


def test_respuesta_sin_data_da_total_cero(venue, ahora):
    http = FakeHttp({RE_RIVER: json.dumps({"success": False, "message": "error"})})
    res = _fuente(venue).fetch(venue, http, ahora)
    assert res.total_parseados == 0
    assert res.estado == "vacia"


def test_todos_los_meses_vacios_da_vacia(venue, ahora):
    http = FakeHttp({RE_RIVER: leer_fixture("river/matches_2027-1.json")})
    res = _fuente(venue).fetch(venue, http, ahora)
    assert res.total_parseados == 0
    assert res.estado == "vacia"


def test_partidos_pero_ninguno_del_estadio(venue, ahora):
    fuera = [p for p in _partidos("river/matches_2026-12.json") if p["venue_name"] != "Estadio Monumental"]
    res = _fuente(venue).fetch(venue, _solo_diciembre(fuera), ahora)
    assert res.total_parseados == 1
    assert res.items == []
    assert res.estado == "sin_eventos_venue"


@pytest.mark.parametrize("campo", ["date_unassigned", "schedule_unassigned"])
def test_fecha_u_horario_sin_asignar_no_confirma_hora(venue, ahora, campo):
    partido = dict(_partidos("river/matches_2026-12.json")[0])
    partido.update(match_status="scheduled", match_date="2027-01-24 21:30:00", **{campo: True})
    res = _fuente(venue).fetch(venue, _solo_diciembre([partido]), ahora)

    assert len(res.items) == 1
    it = res.items[0]
    assert it.hora_confirmada is False
    assert it.inicio == datetime(2027, 1, 24, 0, 0, tzinfo=TZ)  # 00:00 local del día informado
    assert it.estado_reportado == "programado"


@pytest.mark.parametrize("estado", ["scheduled", "live", "algo_desconocido"])
def test_estados_no_finalizados_son_programado(venue, estado):
    partido = dict(_partidos("river/matches_2026-12.json")[0], match_status=estado)
    it = parsear_partido(partido, venue)
    assert it is not None and it.estado_reportado == "programado"


def test_sin_opta_match_id_usa_slug(venue):
    partido = dict(_partidos("river/matches_2026-12.json")[0], opta_match_id=None)
    it = parsear_partido(partido, venue)
    assert it is not None
    assert it.id_externo == "2026-12-06-liga-profesional-argentina-river-plate-independiente"


def test_partido_incompleto_se_descarta_pero_cuenta_como_leido(venue, ahora):
    base = _partidos("river/matches_2026-12.json")[0]
    sin_fecha = dict(base, opta_match_id="1", match_date="")
    fecha_mala = dict(base, opta_match_id="2", match_date="a confirmar")
    sin_rival = dict(base, opta_match_id="3", away_team_name=None)
    res = _fuente(venue).fetch(venue, _solo_diciembre([sin_fecha, fecha_mala, sin_rival, base]), ahora)
    assert res.total_parseados == 4
    assert [i.id_externo for i in res.items] == ["2701791"]


@pytest.mark.parametrize(
    "nombre,ciudad,entra",
    [
        ("Estadio Monumental", "Buenos Aires", True),
        ("Estadio Mâs Monumental", "Buenos Aires", True),
        ("Estadio Más Monumental", None, True),
        ("Estadio Monumental", "", False),  # alias ambiguo sin ciudad
        ("Estadio Monumental", None, False),
        ("Estadio Monumental Presidente Perón", "Córdoba", False),
        ("Estadio Monumental", "Córdoba", False),
        ("Estadio Único", "La Plata", False),
        ("Estadio Alberto José Armando", "Buenos Aires", False),
    ],
)
def test_filtro_por_nombre_y_ciudad_exactos(venue, nombre, ciudad, entra):
    partido = dict(_partidos("river/matches_2026-12.json")[0], venue_name=nombre, venue_city=ciudad)
    assert bool(filtrar_venue([partido], venue)) is entra


def test_no_repite_un_partido_listado_dos_veces(venue):
    partido = _partidos("river/matches_2026-12.json")[0]
    assert len(filtrar_venue([partido, dict(partido)], venue)) == 1


def test_parsear_mes_tolera_basura():
    assert parsear_mes("") == []
    assert parsear_mes("[1, 2]") == []
    assert parsear_mes('{"data": null}') == []
    assert parsear_mes('{"data": [1, "x", {"slug": "a"}]}') == [{"slug": "a"}]
    assert len(parsear_mes(leer_fixture("river/matches_2026-11.json"))) == 4
