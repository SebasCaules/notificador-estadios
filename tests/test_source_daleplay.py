"""Tests de la fuente Dale Play Live sobre el fixture real del 2026-12-12."""

from __future__ import annotations

from datetime import datetime

import pytest

from conftest import TZ, FakeHttp, leer_fixture
from notificador.models import FuenteConfig
from notificador.sources.base import REGISTRO, ejecutar_fuente
from notificador.sources.promoter_daleplay import (
    URL_AGENDA,
    DalePlay,
    filtrar_venue,
    limpiar_artista,
    parsear_agenda,
    quitar_svg,
)

PATRON = r"https://daleplay\.la/live-shows/live/"


def _fuente(venue) -> DalePlay:
    return DalePlay(venue.fuente("daleplay"))


def _agenda() -> str:
    return leer_fixture("daleplay/agenda.html")


def _bloque(slug: str, titulo: str, filas: list[tuple[str, str, str, str]]) -> str:
    """Arma un artista con la misma estructura de la página real.

    filas: (fecha, ubicación, href, clase del enlace).
    """
    eventos = "".join(
        f"""<div class="events__grid__item__bottom__event">
<div class="events__grid__item__bottom__event__date">

{fecha}    </div>
<div class="events__grid__item__bottom__event__location">
<div class="flag"><svg viewBox="0 0 10 10"><path d="M0 0h10v10H0z"/></svg>
</div>{ubicacion}    </div>
<a href="{href}" target="_blank" class="events__grid__item__bottom__event__link {clase}">
Comprar    </a>
</div>"""
        for fecha, ubicacion, href, clase in filas
    )
    return f"""<div class="events__grid__item" id="{slug}">
<div class="events__grid__item__top">
<p class="events__grid__item__top__title">
{titulo}        </p>
</div>
<div class="events__grid__item__bottom events-{len(filas)}">{eventos}</div>
</div>"""


def _pagina(*bloques: str) -> str:
    return f'<html><body><div class="events__grid">{"".join(bloques)}</div></body></html>'


# --------------------------------------------------------------- fixture real


def test_fetch_fixture_real(venue, fake_http, ahora):
    res = _fuente(venue).fetch(venue, fake_http, ahora)

    assert fake_http.pedidos == [URL_AGENDA]
    assert res.fuente == "daleplay"
    assert res.estado == "ok"
    assert res.requests == 1
    # 38 filas de fecha en 21 artistas (el plan decía 34: el fixture real trae 38).
    assert res.total_parseados == 38
    # Solo los del Monumental, también los pasados (el pipeline descarta los viejos).
    assert sorted(i.id_externo for i in res.items) == [
        "airbag-4:2026-12-11",
        "karol-g-2:2027-02-05",
        "mana-2:2026-12-10",
    ]


def test_karol_g(venue, fake_http, ahora):
    res = _fuente(venue).fetch(venue, fake_http, ahora)
    karol = next(i for i in res.items if i.id_externo == "karol-g-2:2027-02-05")

    assert karol.fuente == "daleplay"
    assert karol.venue_id == "monumental"
    assert karol.tipo == "recital"
    assert karol.titulo == "Karol G"
    assert karol.participantes == ["Karol G"]
    assert karol.inicio == datetime(2027, 2, 5, 0, 0, tzinfo=TZ)
    assert karol.inicio.utcoffset().total_seconds() == -3 * 3600
    assert karol.hora_confirmada is False
    assert karol.estado_reportado == "programado"
    assert karol.venue_texto == "Estadio River Plate - CABA"
    assert karol.url == "https://daleplay.la/live-shows/live/#karol-g-2"
    assert karol.url_entradas == "https://www.allaccess.com.ar/event/karol-g"
    assert karol.extra == {"disponibilidad": "available"}


def test_otros_del_estadio(venue, fake_http, ahora):
    items = {i.id_externo: i for i in _fuente(venue).fetch(venue, fake_http, ahora).items}

    mana = items["mana-2:2026-12-10"]
    assert mana.titulo == "Maná"
    assert mana.inicio == datetime(2026, 12, 10, tzinfo=TZ)

    # Airbag: agotado y con href="#" → sin URL de entradas.
    airbag = items["airbag-4:2026-12-11"]
    assert airbag.inicio == datetime(2026, 12, 11, tzinfo=TZ)
    assert airbag.url_entradas is None
    assert airbag.extra == {"disponibilidad": "soldout"}


def test_parsear_agenda_filas_reales():
    filas = parsear_agenda(_agenda())
    assert len(filas) == 38
    assert len({f["slug"] for f in filas}) == 21

    tan = [f for f in filas if f["slug"] == "tan-bionica-2"]
    assert [f["fecha"].date().isoformat() for f in tan] == [
        "2027-02-11", "2027-02-12", "2027-04-24", "2027-04-25",
    ]
    assert tan[0]["titulo"] == "Tan Biónica"
    # Espacios dobles de la fuente colapsados.
    assert tan[0]["ubicacion"] == "Movistar Arena - CABA"
    assert tan[0]["disponibilidad"] == "soldout"
    assert tan[1]["disponibilidad"] == "available"

    margarita = [f["disponibilidad"] for f in filas if f["slug"] == "margarita-2"]
    assert margarita == ["soldout", "last", "available"]

    # Ubicaciones con raya (–) y en el exterior también se leen.
    assert any(f["ubicacion"] == "Bilbao Arena – Bilbao" for f in filas)


def test_no_entran_otros_estadios(venue):
    filas = parsear_agenda(_agenda())
    items = filtrar_venue(filas, venue)
    textos = {i.venue_texto for i in items}
    assert textos == {"Estadio River Plate - CABA"}
    ubicaciones = {f["ubicacion"] for f in filas}
    # Casos reales que no son el Monumental.
    for otro in (
        "Movistar Arena - CABA",
        "Estadio Vélez Sarsfield - CABA",
        "Campo de Polo - CABA",
        "Quality Espacio - CÓRDOBA",
        "Movistar Arena – Madrid",
    ):
        assert otro in ubicaciones
        assert not any(i.venue_texto == otro for i in items)


def test_quitar_svg():
    html = '<p>a</p><svg xmlns="x"><g><path d="M0"/></g></svg><p>b</p><SVG>\n</SVG >'
    assert quitar_svg(html) == "<p>a</p><p>b</p>"
    assert "<svg" not in quitar_svg(_agenda()).lower()


@pytest.mark.parametrize(
    "titulo,esperado",
    [
        ("Karol G", "Karol G"),
        ("Ha*Ash", "Ha*Ash"),
        ("Pablo Chill-E", "Pablo Chill-E"),
        ("Karol G: Viajando Por El Mundo Tropitour", "Karol G"),
        ("Karol G - Tropitour", "Karol G"),
        ("Maná en Argentina", "Maná"),
    ],
)
def test_limpiar_artista(titulo, esperado):
    assert limpiar_artista(titulo) == esperado


# ----------------------------------------------------------------- casos límite


def test_html_roto_da_vacia(venue, ahora):
    http = FakeHttp({PATRON: "<html><body>rediseño</body></html>"})
    res = _fuente(venue).fetch(venue, http, ahora)
    assert res.total_parseados == 0
    assert res.items == []
    assert res.estado == "vacia"


def test_html_vacio_o_basura():
    assert parsear_agenda("") == []
    assert parsear_agenda("no es html <<<") == []


def test_fila_sin_fecha_valida_no_cuenta(venue, ahora):
    html = _pagina(
        _bloque(
            "artista-x",
            "Artista X",
            [
                ("Próximamente", "Estadio River Plate - CABA", "https://x.test/a", "available"),
                ("31/02/2027", "Estadio River Plate - CABA", "https://x.test/a", "available"),
                ("05/03/2027", "Estadio River Plate - CABA", "https://x.test/a", "available"),
            ],
        )
    )
    res = _fuente(venue).fetch(venue, FakeHttp({PATRON: html}), ahora)
    assert res.total_parseados == 1
    assert [i.id_externo for i in res.items] == ["artista-x:2027-03-05"]


def test_sin_eventos_del_estadio(venue, ahora):
    html = _pagina(
        _bloque("otro", "Otro", [("01/03/2027", "Movistar Arena - CABA", "#", "available")])
    )
    res = _fuente(venue).fetch(venue, FakeHttp({PATRON: html}), ahora)
    assert res.total_parseados == 1
    assert res.estado == "sin_eventos_venue"


def test_monumental_ambiguo_necesita_ciudad(venue, ahora):
    html = _pagina(
        _bloque(
            "artista-y",
            "Artista Y",
            [
                ("01/03/2027", "Estadio Monumental - CABA", "#", "available"),
                ("02/03/2027", "Estadio Monumental", "#", "available"),
                ("03/03/2027", "Estadio Monumental - Lima", "#", "available"),
                ("04/03/2027", "Estadio Mâs Monumental", "#", "last"),
            ],
        )
    )
    res = _fuente(venue).fetch(venue, FakeHttp({PATRON: html}), ahora)
    assert res.total_parseados == 4
    assert [i.id_externo for i in res.items] == ["artista-y:2027-03-01", "artista-y:2027-03-04"]


def test_dos_funciones_mismo_dia_un_solo_item(venue, ahora):
    # Patrón real (Alejo Igoa en Movistar Arena): "- 16hs" y "- 21hs" el mismo día.
    html = _pagina(
        _bloque(
            "artista-z",
            "Artista Z",
            [
                ("12/03/2027", "Estadio River Plate - CABA - 16hs", "https://x.test/1", "soldout"),
                ("12/03/2027", "Estadio River Plate - CABA - 21hs", "https://x.test/2", "available"),
            ],
        )
    )
    res = _fuente(venue).fetch(venue, FakeHttp({PATRON: html}), ahora)
    assert res.total_parseados == 2
    assert len(res.items) == 1
    item = res.items[0]
    assert item.id_externo == "artista-z:2027-03-12"
    assert item.hora_confirmada is False
    assert item.inicio == datetime(2027, 3, 12, tzinfo=TZ)


def test_respetar_robots_se_pasa_al_http(venue, ahora):
    class Registro(FakeHttp):
        def __init__(self):
            super().__init__()
            self.kwargs: list[dict] = []

        def get_text(self, url, **kw):
            self.kwargs.append(kw)
            return super().get_text(url, **kw)

    http = Registro()
    _fuente(venue).fetch(venue, http, ahora)
    assert http.kwargs == [{"respetar_robots": True}]

    exenta = DalePlay(FuenteConfig(id="daleplay", robots="exento"))
    http2 = Registro()
    exenta.fetch(venue, http2, ahora)
    assert http2.kwargs == [{"respetar_robots": False}]


def test_registro_y_ejecutar_fuente(venue, ahora):
    # Se mira el registro directo (sin `cargar_fuentes`) para no depender de otros módulos.
    assert REGISTRO["daleplay"] is DalePlay
    assert REGISTRO["daleplay"].tipo_fuente == "promotora"
    res = ejecutar_fuente(_fuente(venue), venue, FakeHttp(), ahora)
    assert res.estado == "ok"
    assert res.error is None
