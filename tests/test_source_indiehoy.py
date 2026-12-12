"""Tests de la fuente Indie Hoy (iCal del lugar) sobre el fixture real del 2026-12-12."""

from __future__ import annotations

from datetime import datetime

from conftest import FIXTURES, TZ, FakeHttp

from notificador.sources.base import ejecutar_fuente
from notificador.sources.media_indiehoy import (
    IndieHoy,
    desescapar,
    desplegar_lineas,
    fecha_dtstart,
    limpiar_artista,
    parsear_ical,
)

URL = "https://indiehoy.com/lugares/estadio-river-plate/ical/"
RUTA_ICS = FIXTURES / "indiehoy" / "estadio-river-plate.ics"


def _por_uid(items):
    return {i.id_externo: i for i in items}


def _fetch(venue, http, ahora):
    return IndieHoy(venue.fuente("indiehoy")).fetch(venue, http, ahora)


# ------------------------------------------------------------ fetch sobre el fixture


def test_fetch_fixture_real(venue, fake_http, ahora):
    res = _fetch(venue, fake_http, ahora)

    assert fake_http.pedidos == [URL]
    assert res.fuente == "indiehoy"
    assert res.estado == "ok"
    assert res.total_parseados == 49
    assert len(res.items) == 49  # el feed ya es del estadio: todos son ítems
    assert res.requests == 1
    # UID estables y únicos
    assert len({i.id_externo for i in res.items}) == 49


def test_eventos_futuros_esperados(venue, fake_http, ahora):
    res = _fetch(venue, fake_http, ahora)
    futuros = sorted(
        ((i.inicio.date().isoformat(), i.participantes[0], i.id_externo) for i in res.items if i.inicio > ahora)
    )
    assert futuros == [
        ("2027-02-05", "Karol G", "13646@indiehoy.com"),
        ("2027-02-25", "Foo Fighters", "14061@indiehoy.com"),
        ("2027-03-23", "U2", "14434@indiehoy.com"),
        ("2027-03-25", "U2", "14461@indiehoy.com"),
        ("2027-03-27", "U2", "14544@indiehoy.com"),
        ("2027-03-29", "U2", "14614@indiehoy.com"),
        ("2027-06-05", "Milo J", "14703@indiehoy.com"),
    ]


def test_item_karol_g_completo(venue, fake_http, ahora):
    item = _por_uid(_fetch(venue, fake_http, ahora).items)["13646@indiehoy.com"]

    assert item.fuente == "indiehoy"
    assert item.venue_id == venue.id
    assert item.tipo == "recital"
    assert item.titulo == "Karol G en Argentina"
    assert item.participantes == ["Karol G"]
    assert item.inicio == datetime(2027, 2, 5, 0, 0, tzinfo=TZ)
    assert item.inicio.utcoffset().total_seconds() == -3 * 3600
    assert item.hora_confirmada is False
    assert item.estado_reportado == "programado"
    assert item.url == "https://indiehoy.com/agenda/karol-g-en-argentina/"
    assert item.url_entradas is None
    # LOCATION desplegado (venía partido en dos líneas) y sin escapes "\,"
    assert item.venue_texto == (
        "Estadio River Plate, Figueroa Alcorta 7597, Nuñez, 1428, Buenos Aires, Argentina"
    )


def test_milo_j_en_river(venue, fake_http, ahora):
    item = _por_uid(_fetch(venue, fake_http, ahora).items)["14703@indiehoy.com"]
    assert item.titulo == "Milo J en River"
    assert item.participantes == ["Milo J"]
    assert item.inicio == datetime(2027, 6, 5, tzinfo=TZ)
    assert item.url == "https://indiehoy.com/agenda/milo-j-en-river/"


def test_dtstart_con_hora_se_queda_con_la_fecha(venue, fake_http, ahora):
    """Duki trae DTSTART 20231202T200000 (fecha-hora): igual se toma solo el día."""
    item = _por_uid(_fetch(venue, fake_http, ahora).items)["9406@indiehoy.com"]
    assert item.inicio == datetime(2023, 12, 2, 0, 0, tzinfo=TZ)
    assert item.hora_confirmada is False
    assert item.titulo == "Duki en el Estadio Monumental de River Plate"
    assert item.participantes == ["Duki"]


def test_url_desplegada(venue, fake_http, ahora):
    """La URL de Guns N' Roses 2016 viene partida en dos líneas en el fixture."""
    item = _por_uid(_fetch(venue, fake_http, ahora).items)["1457@indiehoy.com"]
    assert item.url == "https://indiehoy.com/agenda/guns-n-roses-en-buenos-aires-argentina-2016/"
    assert item.participantes == ["Guns N’ Roses"]


def test_todos_sin_hora_y_a_medianoche(venue, fake_http, ahora):
    for item in _fetch(venue, fake_http, ahora).items:
        assert item.hora_confirmada is False
        assert (item.inicio.hour, item.inicio.minute) == (0, 0)
        assert item.inicio.tzinfo is not None
        assert item.tipo == "recital"


def test_duplicado_real_airbag_dos_uid_mismo_dia(venue, fake_http, ahora):
    """Indie Hoy publica Airbag dos veces el 2026-12-11 con distinto UID: ambos se
    entregan (la unión la hace dedup) y cada uno conserva su id_externo."""
    airbag = [
        i for i in _fetch(venue, fake_http, ahora).items
        if i.participantes == ["Airbag"] and i.inicio.date().isoformat() == "2026-12-11"
    ]
    assert sorted(i.id_externo for i in airbag) == ["14518@indiehoy.com", "14698@indiehoy.com"]


def test_participantes_limpios_en_todo_el_fixture(venue, fake_http, ahora):
    for item in _fetch(venue, fake_http, ahora).items:
        artista = item.participantes[0]
        assert " en " not in f" {artista} ", artista
        assert "\\" not in artista


def test_ejecutar_fuente_marca_ok(venue, fake_http, ahora):
    res = ejecutar_fuente(IndieHoy(venue.fuente("indiehoy")), venue, fake_http, ahora)
    assert res.estado == "ok"
    assert res.error is None


def test_pasa_respetar_robots(venue, ahora):
    vistos: list[dict] = []

    class Espia(FakeHttp):
        def get_text(self, url, **kw):
            vistos.append(kw)
            return super().get_text(url, **kw)

    fuente = IndieHoy(venue.fuente("indiehoy"))
    _ = fuente.fetch(venue, Espia(), ahora)
    assert vistos == [{"respetar_robots": fuente.respetar_robots}]


# --------------------------------------------------------------- finales de línea


def test_parser_acepta_crlf_y_lf():
    # Lectura sin traducir finales de línea: el fixture real viene en CRLF.
    crudo = RUTA_ICS.read_bytes().decode("utf-8")
    assert "\r\n" in crudo
    items_crlf, total_crlf = parsear_ical(crudo, "indiehoy", "monumental")
    items_lf, total_lf = parsear_ical(crudo.replace("\r\n", "\n"), "indiehoy", "monumental")
    assert total_crlf == total_lf == 49
    assert [i.model_dump() for i in items_crlf] == [i.model_dump() for i in items_lf]


# ----------------------------------------------------------------- casos límite


def test_entrada_rota_da_cero(venue, ahora):
    http = FakeHttp({URL: "<html><body><h1>503 Service Unavailable</h1></body></html>"})
    res = _fetch(venue, http, ahora)
    assert res.total_parseados == 0
    assert res.items == []
    assert res.estado == "vacia"


def test_calendario_sin_eventos_da_cero(venue, ahora):
    vacio = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"
    res = _fetch(venue, FakeHttp({URL: vacio}), ahora)
    assert res.total_parseados == 0
    assert res.estado == "vacia"


def test_texto_vacio_da_cero():
    assert parsear_ical("", "indiehoy", "monumental") == ([], 0)


ICS_SINTETICO = (
    "BEGIN:VCALENDAR\n"
    "VERSION:2.0\n"
    "BEGIN:VTIMEZONE\n"
    "TZID:America/Argentina/Buenos_Aires\n"
    "BEGIN:STANDARD\n"
    "DTSTART:20140416T000000\n"
    "END:STANDARD\n"
    "END:VTIMEZONE\n"
    "BEGIN:VEVENT\n"
    "UID:1@indiehoy.com\n"
    "DTSTART:20270301T013000Z\n"
    "SUMMARY:Los Fabulosos Cadillacs\\, Bersuit y Divididos\n"
    "  en Buenos Aires\n"
    "URL:https://indiehoy.com/agenda/x/\n"
    "LOCATION:Estadio River Plate\\; CABA\n"
    "BEGIN:VALARM\n"
    "ACTION:DISPLAY\n"
    "SUMMARY:Alarma que no debe pisar el título\n"
    "END:VALARM\n"
    "END:VEVENT\n"
    "BEGIN:VEVENT\n"
    "DTSTART;VALUE=DATE:20270310\n"
    "SUMMARY:Sin UID en River\n"
    "END:VEVENT\n"
    "BEGIN:VEVENT\n"
    "UID:3@indiehoy.com\n"
    "DTSTART;VALUE=DATE:fecha-rota\n"
    "SUMMARY:DTSTART ilegible en Argentina\n"
    "END:VEVENT\n"
    "BEGIN:VEVENT\n"
    "UID:4@indiehoy.com\n"
    "DTSTART;TZID=America/Argentina/Buenos_Aires:20270402T213000\n"
    "SUMMARY:Ciro y los Persas en el Estadio Más Monumental\n"
    "END:VEVENT\n"
    "END:VCALENDAR\n"
)


def test_casos_limite_sinteticos():
    items, total = parsear_ical(ICS_SINTETICO, "indiehoy", "monumental")
    # Se descartan el VEVENT sin UID y el de DTSTART ilegible; el DTSTART de
    # VTIMEZONE no genera ítems.
    assert total == 2
    a, b = items

    assert a.id_externo == "1@indiehoy.com"
    # Línea continuada con espacio inicial (se quita solo el primero) y escape "\,"
    assert a.titulo == "Los Fabulosos Cadillacs, Bersuit y Divididos en Buenos Aires"
    assert a.participantes == ["Los Fabulosos Cadillacs, Bersuit y Divididos"]
    # UTC 2027-03-01 01:30 = 2027-02-28 22:30 en Buenos Aires: cuenta el día local
    assert a.inicio == datetime(2027, 2, 28, tzinfo=TZ)
    assert a.hora_confirmada is False
    assert a.venue_texto == "Estadio River Plate; CABA"

    assert b.id_externo == "4@indiehoy.com"
    assert b.inicio == datetime(2027, 4, 2, tzinfo=TZ)
    assert b.participantes == ["Ciro y los Persas"]
    assert b.url is None and b.venue_texto is None


# ------------------------------------------------------------- funciones puras


def test_desplegar_lineas():
    assert desplegar_lineas("A:uno\r\n dos\r\n\ttres\r\nB:x\n") == ["A:unodostres", "B:x"]
    assert desplegar_lineas("A:1\rB:2") == ["A:1", "B:2"]


def test_desescapar():
    assert desescapar(r"a\, b\; c\\d\ne\Nf") == "a, b; c\\d\ne\nf"
    assert desescapar("AC/DC") == "AC/DC"


def test_fecha_dtstart():
    assert fecha_dtstart({"VALUE": "DATE"}, "20270205").isoformat() == "2027-02-05"
    assert fecha_dtstart({"TZID": "America/Argentina/Buenos_Aires"}, "20231202T200000").isoformat() == "2023-12-02"
    assert fecha_dtstart({}, "20270206T020000Z").isoformat() == "2027-02-05"


def test_limpiar_artista():
    casos = {
        "Karol G en Argentina": "Karol G",
        "Milo J en River": "Milo J",
        "Paul McCartney en River Plate": "Paul McCartney",
        "Los Piojos en Estadio River Plate": "Los Piojos",
        "Duki en el Estadio Monumental de River Plate": "Duki",
        "Banda X en Buenos Aires": "Banda X",
        "AC/DC en Argentina": "AC/DC",
        "U2": "U2",
        # "en" dentro del nombre no se toca
        "Riverside en vivo": "Riverside en vivo",
        "Divididos en Rosario": "Divididos en Rosario",
    }
    for entrada, esperado in casos.items():
        assert limpiar_artista(entrada) == esperado, entrada
