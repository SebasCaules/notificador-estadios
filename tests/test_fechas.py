"""Tests de `fechas`: conversiones de zona, formatos reales de las fuentes y fechas en español."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from conftest import AHORA
from notificador.fechas import (
    TZ,
    a_local,
    ahora_local,
    desde_iso,
    desde_utc_iso,
    iso,
    local_naive,
    parsear_duracion,
    parsear_fechas_es,
    solo_fecha,
)

MENOS3 = timedelta(hours=-3)


def test_tz_es_buenos_aires() -> None:
    assert str(TZ) == "America/Argentina/Buenos_Aires"


def test_ahora_local_con_zona() -> None:
    ahora = ahora_local()
    assert ahora.tzinfo is not None
    assert ahora.utcoffset() == MENOS3


def test_a_local() -> None:
    utc = datetime(2027, 2, 25, 23, 0, tzinfo=UTC)
    local = a_local(utc)
    assert local == datetime(2027, 2, 25, 20, 0, tzinfo=TZ)
    assert local.utcoffset() == MENOS3
    with pytest.raises(ValueError):
        a_local(datetime(2027, 2, 25, 20, 0))


@pytest.mark.parametrize(
    "texto,esperado",
    [
        ("2027-02-25T23:00:00Z", datetime(2027, 2, 25, 20, 0, tzinfo=TZ)),  # AllAccess startDate
        ("2027-01-19T20:00Z", datetime(2027, 1, 19, 17, 0, tzinfo=TZ)),  # ESPN date
        ("2027-03-30T00:30:00.000Z", datetime(2027, 3, 29, 21, 30, tzinfo=TZ)),  # cruza de día
        ("2027-01-19 23:00:00", datetime(2027, 1, 19, 20, 0, tzinfo=TZ)),  # TheSportsDB sin zona = UTC
        ("2027-01-19T20:00:00-03:00", datetime(2027, 1, 19, 20, 0, tzinfo=TZ)),  # offset explícito
    ],
)
def test_desde_utc_iso(texto: str, esperado: datetime) -> None:
    dt = desde_utc_iso(texto)
    assert dt == esperado
    assert dt.utcoffset() == MENOS3
    assert (dt.hour, dt.minute) == (esperado.hour, esperado.minute)


def test_desde_utc_iso_invalido() -> None:
    with pytest.raises(ValueError):
        desde_utc_iso("mañana")


def test_local_naive() -> None:
    dt = local_naive("2026-12-06 19:00:00")  # match_date de riverplate.com
    assert dt == datetime(2026, 12, 6, 19, 0, tzinfo=TZ)
    assert dt.hour == 19 and dt.utcoffset() == MENOS3
    assert local_naive("06/12/2026 21:30", "%d/%m/%Y %H:%M") == datetime(2026, 12, 6, 21, 30, tzinfo=TZ)
    with pytest.raises(ValueError):
        local_naive("06/12/2026", "%Y-%m-%d")


@pytest.mark.parametrize(
    "entrada",
    ["2027-02-05", "05/02/2027", "5/2/2027", "20270205", " 2027-02-05 ", "2027-02-05T00:00:00Z", date(2027, 2, 5)],
)
def test_solo_fecha(entrada) -> None:
    dt = solo_fecha(entrada)
    assert dt == datetime(2027, 2, 5, 0, 0, tzinfo=TZ)
    assert (dt.hour, dt.minute) == (0, 0)
    assert dt.utcoffset() == MENOS3


def test_solo_fecha_datetime_con_zona_toma_el_dia_local() -> None:
    # 02:00 UTC del 6 es el 5 a las 23:00 en Buenos Aires
    assert solo_fecha(datetime(2027, 2, 6, 2, 0, tzinfo=UTC)) == datetime(2027, 2, 5, tzinfo=TZ)


@pytest.mark.parametrize("entrada", ["", "febrero", "31/02/2027", "2027-13-01", "2027/02/05"])
def test_solo_fecha_invalida(entrada) -> None:
    with pytest.raises(ValueError):
        solo_fecha(entrada)


# --------------------------------------------------------------- parsear_fechas_es


@pytest.mark.parametrize(
    "texto,esperado",
    [
        # Textos reales de DF Entertainment y AllAccess
        ("25 de Febrero", [date(2027, 2, 25)]),
        ("23, 25, 27 y 29 de Marzo", [date(2027, 3, 23), date(2027, 3, 25), date(2027, 3, 27), date(2027, 3, 29)]),
        ("5 de Junio", [date(2027, 6, 5)]),
        ("5 de Febrero", [date(2027, 2, 5)]),
        ("15 de Enero", [date(2027, 1, 15)]),
        ("15 de Enero de 2027", [date(2027, 1, 15)]),
        ("5 y 6 de junio", [date(2027, 6, 5), date(2027, 6, 6)]),
        # Link de AllAccess con guiones (Milo J, sin funciones cargadas)
        ("milo-j-5-de-junio", [date(2027, 6, 5)]),
        # Variantes
        ("Sábado 13 de diciembre", [date(2026, 12, 13)]),
        ("1° de setiembre", [date(2027, 9, 1)]),
        ("del 5 al 7 de junio", [date(2027, 6, 5), date(2027, 6, 6), date(2027, 6, 7)]),
        ("5 de junio y 3 de julio de 2028", [date(2027, 6, 5), date(2028, 7, 3)]),
        ("10 de diciembre de 2025", [date(2025, 12, 10)]),
    ],
)
def test_parsear_fechas_es(texto: str, esperado: list[date]) -> None:
    assert parsear_fechas_es(texto, AHORA) == esperado


def test_parsear_fechas_es_ventana_de_30_dias() -> None:
    # AHORA = 2026-12-12; límite = 2026-11-12. Sin año explícito:
    assert parsear_fechas_es("20 de noviembre", AHORA) == [date(2026, 11, 20)]  # dentro de los 30 días
    assert parsear_fechas_es("12 de noviembre", AHORA) == [date(2026, 11, 12)]  # justo en el límite
    assert parsear_fechas_es("11 de noviembre", AHORA) == [date(2027, 11, 11)]  # más viejo → próximo año
    assert parsear_fechas_es("1 de octubre", AHORA) == [date(2027, 10, 1)]


def test_parsear_fechas_es_29_de_febrero() -> None:
    assert parsear_fechas_es("29 de febrero", AHORA) == [date(2028, 2, 29)]


@pytest.mark.parametrize(
    "texto",
    ["", "River", "En River", "Estadio River Plate", "Próximamente", "31 de febrero de 2027", "Tour 2027"],
)
def test_parsear_fechas_es_sin_fecha(texto: str) -> None:
    assert parsear_fechas_es(texto, AHORA) == []


def test_parsear_fechas_es_sin_duplicados_y_ordenadas() -> None:
    assert parsear_fechas_es("29 de marzo · 23 de marzo · 29 de Marzo", AHORA) == [
        date(2027, 3, 23),
        date(2027, 3, 29),
    ]


# ------------------------------------------------------------------- serialización


def test_iso_y_desde_iso_ida_y_vuelta() -> None:
    dt = datetime(2027, 2, 5, 21, 0, 0, 123456, tzinfo=TZ)
    texto = iso(dt)
    assert texto == "2027-02-05T21:00:00-03:00"
    assert desde_iso(texto) == dt.replace(microsecond=0)
    assert desde_iso(texto).utcoffset() == MENOS3


def test_iso_convierte_a_local() -> None:
    assert iso(datetime(2027, 2, 6, 0, 0, tzinfo=UTC)) == "2027-02-05T21:00:00-03:00"
    assert iso(datetime(2027, 2, 6, 0, 0, tzinfo=timezone(timedelta(hours=1)))) == "2027-02-05T20:00:00-03:00"
    with pytest.raises(ValueError):
        iso(datetime(2027, 2, 5, 21, 0))


def test_desde_iso_variantes() -> None:
    assert desde_iso("2027-02-06T00:00:00Z") == datetime(2027, 2, 5, 21, 0, tzinfo=TZ)
    assert desde_iso("2027-02-06T00:00:00Z").utcoffset() == MENOS3
    assert desde_iso("2027-02-05T21:00:00") == datetime(2027, 2, 5, 21, 0, tzinfo=TZ)  # sin zona = local
    with pytest.raises(ValueError):
        desde_iso("no es una fecha")


@pytest.mark.parametrize(
    "texto,esperado",
    [
        ("7d", timedelta(days=7)),
        ("36h", timedelta(hours=36)),
        ("2w", timedelta(weeks=2)),
        (" 14D ", timedelta(days=14)),
    ],
)
def test_parsear_duracion(texto: str, esperado: timedelta) -> None:
    assert parsear_duracion(texto) == esperado


@pytest.mark.parametrize("texto", ["", "7", "d7", "7 dias", "1.5h", "-3d", "3m", "7d2h"])
def test_parsear_duracion_invalida(texto: str) -> None:
    with pytest.raises(ValueError):
        parsear_duracion(texto)
