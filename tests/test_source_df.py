"""Tests de la fuente DF Entertainment sobre las páginas reales capturadas el 2026-12-12."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from conftest import TZ, FakeHttp, leer_fixture

from notificador.sources.promoter_df import (
    DFEntertainment,
    _slug_de_show,
    items_de_show,
    limpiar_artista,
    parsear_proximos,
    parsear_show,
    parsear_venue,
)

URL_SHOWS = "https://www.dfentertainment.com/shows"
URL_VENUE = "https://www.dfentertainment.com/venues/estadio-river-plate"


def _fuente(venue) -> DFEntertainment:
    return DFEntertainment(venue.fuente("df_entertainment"))


def _por_id(items) -> dict[str, Any]:
    return {i.id_externo: i for i in items}


# --------------------------------------------------------------- fetch completo


def test_fetch_real_u2_cuatro_noches_y_foo_fighters(venue, fake_http, ahora):
    res = _fuente(venue).fetch(venue, fake_http, ahora)

    assert res.fuente == "df_entertainment"
    assert res.estado == "ok"
    # 15 en "próximos" + 1 destacado (regala-musica) en la página /shows.
    assert res.total_parseados == 16
    items = _por_id(res.items)
    assert sorted(items) == [
        "foo-fighters:2027-02-25",
        "u2:2027-03-23",
        "u2:2027-03-25",
        "u2:2027-03-27",
        "u2:2027-03-29",
    ]

    foo = items["foo-fighters:2027-02-25"]
    assert foo.inicio == datetime(2027, 2, 25, 0, 0, tzinfo=TZ)
    assert foo.hora_confirmada is False
    assert foo.titulo == "Foo Fighters"
    assert foo.participantes == ["Foo Fighters"]
    assert foo.tipo == "recital"
    assert foo.venue_id == venue.id
    assert foo.venue_texto == "Estadio River Plate"
    assert foo.url == "https://www.dfentertainment.com/shows/foo-fighters"
    assert foo.url_entradas == "https://www.allaccess.com.ar/event/foo-fighters"
    assert foo.estado_reportado == "programado"

    for dia in (23, 25, 27, 29):
        u2 = items[f"u2:2027-03-{dia}"]
        assert u2.inicio == datetime(2027, 3, dia, 0, 0, tzinfo=TZ)
        assert u2.hora_confirmada is False
        assert u2.titulo == "U2"
        assert u2.participantes == ["U2"]
        assert u2.url == "https://www.dfentertainment.com/shows/u2"
        assert u2.url_entradas == "https://www.allaccess.com.ar/event/u2"


def test_fetch_pide_solo_la_interseccion(venue, fake_http, ahora):
    res = _fuente(venue).fetch(venue, fake_http, ahora)
    # Rush (Movistar Arena) es próximo pero no está en la página del estadio: no se pide.
    assert fake_http.pedidos == [
        URL_SHOWS,
        URL_VENUE,
        "https://www.dfentertainment.com/shows/foo-fighters",
        "https://www.dfentertainment.com/shows/u2",
    ]
    assert res.requests == 4


def test_fetch_es_estable_entre_corridas(venue, ahora):
    a = _fuente(venue).fetch(venue, FakeHttp(), ahora)
    b = _fuente(venue).fetch(venue, FakeHttp(), ahora)
    assert [i.id_externo for i in a.items] == [i.id_externo for i in b.items]


def test_fetch_pasa_respetar_robots(venue, ahora):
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

    cfg = venue.fuente("df_entertainment").model_copy(update={"robots": "exento"})
    http = HttpQueAnota()
    DFEntertainment(cfg).fetch(venue, http, ahora)
    assert http.robots and all(r is False for r in http.robots)


# ------------------------------------------------------------ casos de control


def test_rush_otro_estadio_no_entra_aunque_aparezca_en_la_pagina_del_venue(venue, ahora):
    # Si la página del estadio enlazara por error a Rush, la página del show lo desmiente.
    venue_con_rush = leer_fixture("df/venue_estadio-river-plate.html").replace(
        "</body>", '<a href="/shows/rush">Más Info</a></body>'
    )
    http = FakeHttp({URL_VENUE: venue_con_rush})
    res = _fuente(venue).fetch(venue, http, ahora)

    assert "https://www.dfentertainment.com/shows/rush" in http.pedidos
    assert not any(i.id_externo.startswith("rush:") for i in res.items)
    assert len(res.items) == 5


def test_show_de_otro_estadio_da_cero_items(venue, ahora):
    html = leer_fixture("df/show_rush.html")
    datos = parsear_show(html)
    assert datos["titulo"] == "RUSH"
    assert datos["fecha_texto"] == "15 de Enero"
    assert datos["venue_href"] == "/venues/movistar-arena"
    assert datos["venue_texto"] == "Movistar Arena"
    assert items_de_show("rush", html, venue, "estadio-river-plate", ahora) == []


def test_html_roto_en_shows_da_vacia(venue, ahora):
    http = FakeHttp({URL_SHOWS: "<html><body><p>Mantenimiento</p></body></html>"})
    res = _fuente(venue).fetch(venue, http, ahora)
    assert res.total_parseados == 0
    assert res.estado == "vacia"
    assert res.items == []
    assert http.pedidos == [URL_SHOWS]  # no sigue pidiendo páginas


def test_html_vacio_en_shows_da_vacia(venue, ahora):
    res = _fuente(venue).fetch(venue, FakeHttp({URL_SHOWS: ""}), ahora)
    assert res.total_parseados == 0
    assert res.estado == "vacia"


def test_venue_sin_shows_da_sin_eventos_venue(venue, ahora):
    http = FakeHttp({URL_VENUE: "<html><body><h1>Estadio River Plate</h1></body></html>"})
    res = _fuente(venue).fetch(venue, http, ahora)
    assert res.total_parseados == 16
    assert res.estado == "sin_eventos_venue"
    assert http.pedidos == [URL_SHOWS, URL_VENUE]


def test_show_sin_fecha_reconocible_no_genera_items(venue, ahora):
    html = leer_fixture("df/show_foo-fighters.html").replace("25 de Febrero", "Próximamente")
    assert items_de_show("foo-fighters", html, venue, "estadio-river-plate", ahora) == []


# --------------------------------------------------------------- parseo puro


def test_parsear_proximos_lee_los_dos_listados():
    slugs = parsear_proximos(leer_fixture("df/shows.html"))
    assert len(slugs) == 16
    assert len(set(slugs)) == 16
    assert {"u2", "foo-fighters", "rush", "regala-musica"} <= set(slugs)
    assert "coldplay" not in slugs  # show pasado: solo figura en la página del estadio


def test_parsear_venue_incluye_pasados_y_la_interseccion_son_los_proximos():
    del_venue = parsear_venue(leer_fixture("df/venue_estadio-river-plate.html"))
    assert {"u2", "foo-fighters", "coldplay", "taylor-swift"} <= set(del_venue)
    proximos = parsear_proximos(leer_fixture("df/shows.html"))
    assert [s for s in proximos if s in del_venue] == ["foo-fighters", "u2"]


def test_parsear_show_real_u2():
    datos = parsear_show(leer_fixture("df/show_u2.html"))
    assert datos == {
        "titulo": "U2",
        "fecha_texto": "23, 25, 27 y 29 de Marzo",
        "venue_href": "/venues/estadio-river-plate",
        "venue_texto": "Estadio River Plate",
        "url_entradas": "https://www.allaccess.com.ar/event/u2",
    }


def test_hero_duplicado_usa_la_primera_aparicion(venue, ahora):
    html = """
    <div class="show-hero">
      <h1 class="show-hero_title">Artista Uno</h1>
      <div class="show-hero_meta">
        <div class="show-hero_meta__txt">5 de Junio</div>
        <a class="show-hero_meta__txt" href="/venues/estadio-river-plate/">Estadio River Plate</a>
      </div>
    </div>
    <div class="show-hero">
      <h1 class="show-hero_title">Artista Dos</h1>
      <div class="show-hero_meta">
        <div class="show-hero_meta__txt">6 de Junio</div>
        <a class="show-hero_meta__txt" href="/venues/movistar-arena">Movistar Arena</a>
      </div>
    </div>
    """
    items = items_de_show("artista-uno", html, venue, "estadio-river-plate", ahora)
    assert [i.id_externo for i in items] == ["artista-uno:2027-06-05"]
    assert items[0].titulo == "Artista Uno"
    assert items[0].venue_texto == "Estadio River Plate"
    assert items[0].url_entradas is None  # sin tarjeta de compra


def test_fecha_sin_anio_toma_la_proxima_ocurrencia(venue):
    html = leer_fixture("df/show_foo-fighters.html")
    # Un show de hace dos semanas sigue en su año (tolerancia de 30 días de fechas.py).
    despues = datetime(2027, 3, 10, 12, 0, tzinfo=TZ)
    items = items_de_show("foo-fighters", html, venue, "estadio-river-plate", despues)
    assert [i.inicio.date() for i in items] == [date(2027, 2, 25)]


def test_slug_de_show_normaliza_hrefs():
    assert _slug_de_show("/shows/u2") == "u2"
    assert _slug_de_show("/shows/u2/") == "u2"
    assert _slug_de_show("https://www.dfentertainment.com/shows/u2?ref=home#top") == "u2"
    assert _slug_de_show("/venues/estadio-river-plate") is None
    assert _slug_de_show("/shows") is None
    assert _slug_de_show(None) is None


def test_limpiar_artista():
    assert limpiar_artista("U2: The Greatest Show On Earth World Tour") == "U2"
    assert limpiar_artista("Karol G - Viajando Por El Mundo Tropitour") == "Karol G"
    assert limpiar_artista("Foo Fighters en Argentina") == "Foo Fighters"
    assert limpiar_artista("Foo Fighters") == "Foo Fighters"
