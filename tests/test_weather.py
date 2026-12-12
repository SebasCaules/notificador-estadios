"""Tests de la vigilancia de clima (Open-Meteo) sobre los pronósticos reales capturados."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest
from conftest import AHORA, TZ, FakeHttp, leer_fixture

from notificador.models import Event, Venue
from notificador.watch import weather

URL_13_DIC = (
    "https://api.open-meteo.com/v1/forecast?latitude=-34.5453&longitude=-58.4498"
    "&hourly=precipitation_probability,precipitation,wind_gusts_10m,weather_code"
    "&timezone=America%2FArgentina%2FBuenos_Aires&start_date=2026-12-13&end_date=2026-12-14"
)


@pytest.fixture
def p2d() -> dict:
    return json.loads(leer_fixture("open_meteo/forecast_2d.json"))


@pytest.fixture
def p16d() -> dict:
    return json.loads(leer_fixture("open_meteo/forecast_16d.json"))


def _local(*args: int) -> datetime:
    return datetime(*args, tzinfo=TZ)


def _con_clima(venue: Venue, **cambios: Any) -> Venue:
    return venue.model_copy(update={"clima": venue.clima.model_copy(update=cambios)})


def _evento(inicio: datetime, hora_confirmada: bool = True, tipo: str = "recital") -> Event:
    return Event(
        id=1,
        venue_id="monumental",
        tipo=tipo,
        titulo="Foo Fighters",
        artistas_o_equipos=["Foo Fighters"],
        fecha_hora_inicio=inicio,
        hora_confirmada=hora_confirmada,
        estado="confirmado",
        confianza="oficial",
        creado_en=AHORA,
        actualizado_en=AHORA,
    )


def _payload(horas: dict[str, tuple]) -> dict:
    """Payload sintético con el formato de Open-Meteo: {hora: (prob, mm, ráfaga, código)}."""
    tiempos = sorted(horas)
    return {
        "hourly": {
            "time": tiempos,
            "precipitation_probability": [horas[t][0] for t in tiempos],
            "precipitation": [horas[t][1] for t in tiempos],
            "wind_gusts_10m": [horas[t][2] for t in tiempos],
            "weather_code": [horas[t][3] for t in tiempos],
        }
    }


def _pronostico_tormenta(url: str) -> str:
    """Copia del payload sintético de tests/test_e2e_control.py (todas las horas con tormenta)."""
    import re

    inicio = date.fromisoformat(re.search(r"start_date=(\d{4}-\d{2}-\d{2})", url).group(1))
    fin = date.fromisoformat(re.search(r"end_date=(\d{4}-\d{2}-\d{2})", url).group(1))
    horas = []
    d = inicio
    while d <= fin:
        horas += [f"{d.isoformat()}T{h:02d}:00" for h in range(24)]
        d += timedelta(days=1)
    base = json.loads(leer_fixture("open_meteo/forecast_2d.json"))
    n = len(horas)
    base["hourly"] = {
        "time": horas,
        "precipitation_probability": [90] * n,
        "precipitation": [4.0] * n,
        "wind_gusts_10m": [72.0] * n,
        "weather_code": [95] * n,
    }
    return json.dumps(base)


class HttpEspia(FakeHttp):
    """FakeHttp que además guarda los argumentos con nombre de cada pedido."""

    def __init__(self, overrides=None) -> None:
        super().__init__(overrides)
        self.kwargs: list[dict] = []

    def get_json(self, url: str, **kw: Any) -> Any:
        self.kwargs.append(kw)
        return super().get_json(url, **kw)


# ------------------------------------------------------------------ url_pronostico


def test_url_exacta(venue):
    assert weather.url_pronostico(venue, date(2026, 12, 13)) == URL_13_DIC


def test_url_cruza_fin_de_mes(venue):
    url = weather.url_pronostico(venue, date(2027, 2, 28))
    assert url.endswith("&start_date=2027-02-28&end_date=2027-03-01")


# ------------------------------------------------------- evaluar: fixture de 2 días


def test_recital_nocturno_sin_riesgo(p2d, venue):
    # Recital 13/12 20:00 (3 h): ventana 18:00 a 03:00 del 14 (sin incluir las 03:00).
    r = weather.evaluar(p2d, _local(2026, 12, 13, 20, 0), True, "recital", venue)
    assert r.hay_riesgo is False
    assert r.horas_evaluadas == 9
    assert (r.prob_max, r.precipitacion_mm, r.rafaga_max, r.tormenta) == (26, 0.3, 43.6, False)
    assert r.resumen == "prob. lluvia 26 %, 0,3 mm, ráfagas 43,6 km/h"


def test_inicio_en_utc_equivale_a_local(p2d, venue):
    utc = datetime(2026, 12, 13, 23, 0, tzinfo=timezone.utc)  # = 20:00 en Buenos Aires
    local = _local(2026, 12, 13, 20, 0)
    assert weather.evaluar(p2d, utc, True, "recital", venue) == weather.evaluar(
        p2d, local, True, "recital", venue
    )


def test_sin_hora_evalua_de_12_a_24_y_detecta_probabilidad(p2d, venue):
    # Sin hora confirmada: 12:00 a 23:00 del 14/12; la probabilidad llega a 73 % (umbral 60).
    r = weather.evaluar(p2d, _local(2026, 12, 14, 0, 0), False, "recital", venue)
    assert r.horas_evaluadas == 12
    assert r.hay_riesgo is True
    assert (r.prob_max, r.precipitacion_mm, r.rafaga_max, r.tormenta) == (73, 5.2, 42.1, False)
    assert r.resumen == "prob. lluvia 73 %, 5,2 mm, ráfagas 42,1 km/h"
    assert "tormenta" not in r.resumen


def test_sin_hora_ignora_la_hora_del_inicio(p2d, venue):
    # Con hora_confirmada=False la ventana es la del día, aunque `inicio` traiga otra hora.
    a = weather.evaluar(p2d, _local(2026, 12, 14, 0, 0), False, "partido", venue)
    b = weather.evaluar(p2d, _local(2026, 12, 14, 21, 30), False, "partido", venue)
    assert a == b


def test_tormenta_por_codigo_95(p2d, venue):
    # Partido 14/12 05:00 (2 h): ventana 03:00 a 11:00; a las 03:00 hay código 95.
    sin_otros_umbrales = _con_clima(venue, precipitacion_mm=1000, prob_precipitacion=100, rafagas_kmh=1000)
    r = weather.evaluar(p2d, _local(2026, 12, 14, 5, 0), True, "partido", sin_otros_umbrales)
    assert r.horas_evaluadas == 8
    assert r.tormenta is True and r.hay_riesgo is True
    assert r.resumen == "prob. lluvia 56 %, 13,1 mm, ráfagas 37,1 km/h, tormenta"


def test_ventana_incluye_el_borde_inicial_y_no_el_final(p2d, venue):
    # Partido 14/12 06:00: la ventana arranca a las 04:00 y deja afuera el 95 de las 03:00.
    r = weather.evaluar(p2d, _local(2026, 12, 14, 6, 0), True, "partido", venue)
    assert r.tormenta is False and r.hay_riesgo is False
    assert r.precipitacion_mm == 7.9
    # Partido 13/12 21:00 (2 h + 4 h después): la ventana termina a las 03:00 del 14 sin
    # incluirla → sin tormenta.
    r = weather.evaluar(p2d, _local(2026, 12, 13, 21, 0), True, "partido", venue)
    assert r.tormenta is False and r.horas_evaluadas == 8
    # Un minuto más tarde la hora 03:00 ya entra (y sale la de las 19:00).
    r = weather.evaluar(p2d, _local(2026, 12, 13, 21, 1), True, "partido", venue)
    assert r.tormenta is True and r.horas_evaluadas == 8


def test_umbral_de_precipitacion_acumulada(p2d, venue):
    solo_mm = _con_clima(venue, prob_precipitacion=100, rafagas_kmh=1000, precipitacion_mm=5.2)
    r = weather.evaluar(p2d, _local(2026, 12, 14, 0, 0), False, "recital", solo_mm)
    assert r.precipitacion_mm == 5.2 and r.hay_riesgo is True  # igual al umbral cuenta
    r = weather.evaluar(
        p2d, _local(2026, 12, 14, 0, 0), False, "recital", _con_clima(solo_mm, precipitacion_mm=5.3)
    )
    assert r.hay_riesgo is False


def test_umbral_de_rafagas(p2d, venue):
    # Recital 13/12 03:00: ventana 01:00 a 10:00, ráfaga máxima 55,4 km/h.
    inicio = _local(2026, 12, 13, 3, 0)
    r = weather.evaluar(p2d, inicio, True, "recital", venue)
    assert r.rafaga_max == 55.4 and r.hay_riesgo is False  # umbral por defecto 60
    r = weather.evaluar(p2d, inicio, True, "recital", _con_clima(venue, rafagas_kmh=55))
    assert r.hay_riesgo is True


def test_duracion_segun_tipo(p2d, venue):
    # 13/12 20:00: recital (3 h) llega hasta las 03:00 del 14; partido (2 h), hasta las 02:00.
    assert weather.evaluar(p2d, _local(2026, 12, 13, 20, 0), True, "recital", venue).horas_evaluadas == 9
    assert weather.evaluar(p2d, _local(2026, 12, 13, 20, 0), True, "partido", venue).horas_evaluadas == 8


def test_fuera_del_pronostico_no_hay_horas(p2d, venue):
    r = weather.evaluar(p2d, _local(2027, 1, 10, 20, 0), True, "recital", venue)
    assert r.hay_riesgo is False and r.horas_evaluadas == 0 and r.resumen is None


@pytest.mark.parametrize("payload", [{}, {"hourly": {}}, {"hourly": {"time": []}}, {"error": True}])
def test_payload_sin_horas(payload, venue):
    r = weather.evaluar(payload, _local(2026, 12, 13, 20, 0), True, "recital", venue)
    assert r.hay_riesgo is False and r.horas_evaluadas == 0


def test_resumen_estable(p2d, venue):
    inicio = _local(2026, 12, 14, 0, 0)
    textos = {weather.evaluar(p2d, inicio, False, "recital", venue).resumen for _ in range(3)}
    assert len(textos) == 1


# ------------------------------------------------------ evaluar: fixture de 16 días


def test_16d_tormenta_y_probabilidad(p16d, venue):
    # El de 16 días tiene la hora de código 95 (14/12 03:00) y probabilidades ≥ 60 esa tarde.
    r = weather.evaluar(p16d, _local(2026, 12, 14, 3, 0), True, "recital", venue)
    assert r.tormenta is True and r.hay_riesgo is True
    assert r.resumen == "prob. lluvia 55 %, 13,4 mm, ráfagas 37,1 km/h, tormenta"
    r = weather.evaluar(p16d, _local(2026, 12, 14, 0, 0), False, "recital", venue)
    assert r.prob_max == 73 and r.hay_riesgo is True


def test_16d_valores_null_se_ignoran(p16d, venue):
    # 27/12 de 16:00 en adelante solo trae probabilidad: el resto es null.
    r = weather.evaluar(p16d, _local(2026, 12, 27, 0, 0), False, "recital", venue)
    assert r.horas_evaluadas == 12
    assert (r.prob_max, r.precipitacion_mm, r.rafaga_max, r.tormenta) == (21, 0.0, 31.3, False)
    assert r.hay_riesgo is False
    assert r.resumen == "prob. lluvia 21 %, 0 mm, ráfagas 31,3 km/h"


def test_todo_null_cuenta_horas_sin_riesgo(venue):
    horas = {f"2026-12-20T{h:02d}:00": (None, None, None, None) for h in range(24)}
    r = weather.evaluar(_payload(horas), _local(2026, 12, 20, 0, 0), False, "recital", venue)
    assert r.horas_evaluadas == 12 and r.hay_riesgo is False
    assert r.prob_max is None and r.precipitacion_mm is None and r.resumen is None


def test_otros_codigos_de_tormenta(venue):
    for codigo in (96, 97, 99):
        horas = {f"2026-12-20T{h:02d}:00": (0, 0.0, 10.0, 3) for h in range(24)}
        horas["2026-12-20T15:00"] = (0, 0.0, 10.0, codigo)
        r = weather.evaluar(_payload(horas), _local(2026, 12, 20, 0, 0), False, "recital", venue)
        assert r.tormenta is True and r.hay_riesgo is True and r.resumen.endswith("tormenta")


def test_payload_del_e2e_contiene_tormenta(venue):
    # El mismo payload que usa tests/test_e2e_control.py para Foo Fighters (25/02 20:00).
    inicio = _local(2027, 2, 25, 20, 0)
    payload = json.loads(_pronostico_tormenta(weather.url_pronostico(venue, inicio.date())))
    r = weather.evaluar(payload, inicio, True, "recital", venue)
    assert r.hay_riesgo is True and r.tormenta is True
    assert r.resumen == "prob. lluvia 90 %, 36 mm, ráfagas 72 km/h, tormenta"
    assert "tormenta" in r.resumen.lower()


# ------------------------------------------------------------- pronostico_evento


def test_pronostico_evento_pide_la_url_exacta(venue):
    http = HttpEspia()
    r = weather.pronostico_evento(_evento(_local(2026, 12, 13, 20, 0)), venue, http, AHORA)
    assert http.pedidos == [URL_13_DIC]
    assert http.kwargs == [{"respetar_robots": False}]  # Open-Meteo exento en venues.yaml
    assert r is not None and r.horas_evaluadas == 9 and r.hay_riesgo is False


def test_pronostico_evento_respeta_robots_si_se_configura(venue):
    http = HttpEspia()
    weather.pronostico_evento(
        _evento(_local(2026, 12, 13, 20, 0)), _con_clima(venue, robots="respetar"), http, AHORA
    )
    assert http.kwargs == [{"respetar_robots": True}]


def test_pronostico_evento_con_tormenta_como_en_el_e2e(venue):
    http = FakeHttp({r"https://api\.open-meteo\.com/v1/forecast\?.+": _pronostico_tormenta})
    ahora = _local(2027, 2, 20, 10, 0)
    r = weather.pronostico_evento(_evento(_local(2027, 2, 25, 20, 0)), venue, http, ahora)
    assert http.pedidos == [weather.url_pronostico(venue, date(2027, 2, 25))]
    assert r.hay_riesgo is True and "tormenta" in r.resumen


def test_pronostico_evento_ya_pasado_no_pide(venue):
    http = FakeHttp()
    assert weather.pronostico_evento(_evento(_local(2026, 12, 11, 20, 0)), venue, http, AHORA) is None
    # Sin hora confirmada, el día anterior completo ya pasó.
    assert weather.pronostico_evento(_evento(_local(2026, 12, 11, 0, 0), False), venue, http, AHORA) is None
    assert http.pedidos == []


def test_pronostico_evento_del_dia_sin_hora_se_consulta(venue):
    # Sin hora, hoy (00:00 local) todavía no pasó aunque ya sean las 02:00.
    http = FakeHttp()
    r = weather.pronostico_evento(_evento(_local(2026, 12, 12, 0, 0), False), venue, http, AHORA)
    assert r is not None and len(http.pedidos) == 1


def test_pronostico_evento_en_curso_se_consulta(venue):
    # Recital que empezó a la 01:00 y termina a las 04:00: con ahora = 02:00 no pasó.
    http = FakeHttp()
    r = weather.pronostico_evento(_evento(_local(2026, 12, 12, 1, 0)), venue, http, AHORA)
    assert r is not None and len(http.pedidos) == 1


def test_pronostico_evento_a_mas_de_15_dias_no_pide(venue):
    http = FakeHttp()
    assert weather.pronostico_evento(_evento(_local(2026, 12, 27, 20, 0)), venue, http, AHORA) is None
    assert weather.pronostico_evento(_evento(_local(2027, 2, 25, 20, 0)), venue, http, AHORA) is None
    assert http.pedidos == []
    # Exactamente 15 días todavía se consulta.
    r = weather.pronostico_evento(_evento(AHORA + timedelta(days=15)), venue, http, AHORA)
    assert r is not None and len(http.pedidos) == 1
