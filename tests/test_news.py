"""Tests de `notificador.watch.news` sobre los RSS reales de Google News (capturados el 2026-12-12)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import AHORA, TZ, FakeHttp, leer_fixture

from notificador.models import Event, NewsItem
from notificador.watch import news

URL_GN = r"https://news\.google\.com/rss/search\?.+"


def _evento(tipo: str, titulo: str, participantes: list[str], event_id: int = 7) -> Event:
    return Event(
        id=event_id,
        venue_id="monumental",
        tipo=tipo,
        titulo=titulo,
        artistas_o_equipos=participantes,
        fecha_hora_inicio=datetime(2027, 2, 25, 20, 0, tzinfo=TZ),
        hora_confirmada=True,
        estado="confirmado",
        confianza="oficial",
        creado_en=AHORA,
        actualizado_en=AHORA,
    )


FOO = _evento("recital", "Foo Fighters: TAKE COVER TOUR 2027", ["Foo Fighters"])
MIAMI = _evento("partido", "River Plate vs Inter Miami CF", ["River Plate", "Inter Miami CF"])
LANUS = _evento("partido", "River Plate vs Lanús", ["River Plate", "Lanús"])

# El RSS sintético de tests/test_e2e_control.py (mismo formato que el real).
RSS_SINTETICO = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>prueba</title>
<item><title>Foo Fighters en River: el show fue suspendido por tormenta y habrá nueva fecha - Medio de Prueba</title>
<link>https://news.google.com/rss/articles/SINTETICO-1?oc=5</link>
<guid isPermaLink="false">SINTETICO-1</guid>
<pubDate>Sat, 20 Feb 2027 12:00:00 GMT</pubDate>
<description>&lt;a href="https://news.google.com/rss/articles/SINTETICO-1"&gt;nota&lt;/a&gt;</description>
<source url="https://medio.example">Medio de Prueba</source></item>
<item><title>Foo Fighters repasó sus clásicos en una entrevista - Otro Medio</title>
<link>https://news.google.com/rss/articles/SINTETICO-2?oc=5</link>
<guid isPermaLink="false">SINTETICO-2</guid>
<pubDate>Sat, 20 Feb 2027 09:00:00 GMT</pubDate>
<description>nota</description>
<source url="https://otro.example">Otro Medio</source></item>
</channel></rss>"""


def _parsear(nombre: str) -> list[dict]:
    return news.parsear_rss(leer_fixture(f"google_news/{nombre}"))


def _por_titulo(items: list[dict], inicio: str) -> dict:
    return next(i for i in items if i["titulo"].startswith(inicio))


# ------------------------------------------------------------------ consulta y URL


def test_consulta_recital_igual_a_la_capturada(venue):
    # El canal del fixture real dice qué consulta se usó para capturarlo.
    assert news.construir_consulta(FOO, venue, 14) == '"Foo Fighters" (River OR Monumental) when:14d'


def test_consulta_partido_usa_el_rival_sin_siglas(venue):
    # El fixture real se capturó con '"Inter Miami" River when:30d': ESPN lo llama "Inter Miami CF".
    assert news.construir_consulta(MIAMI, venue, 30) == '"Inter Miami" River when:30d'
    visitante_local = _evento("partido", "Lanús vs River Plate", ["Lanús", "River Plate"])
    assert news.construir_consulta(visitante_local, venue, 7) == '"Lanús" River when:7d'


def test_consulta_seleccion_usa_el_rival(venue):
    ev = _evento("partido", "Argentina vs Brasil", ["Argentina", "Brasil"])
    assert news.construir_consulta(ev, venue, 14) == '"Brasil" River when:14d'


def test_consulta_sin_participantes_sale_del_titulo(venue):
    recital = _evento("recital", "Karol G - Viajando Por El Mundo Tropitour", [])
    assert news.construir_consulta(recital, venue, 14).startswith('"Karol G" (River OR Monumental)')
    recital2 = _evento("recital", "Milo J en Argentina", [])
    assert news.construir_consulta(recital2, venue, 14).startswith('"Milo J" ')
    partido = _evento("partido", "River Plate vs Inter Miami CF", [])
    assert news.construir_consulta(partido, venue, 14) == '"Inter Miami" River when:14d'


def test_url_busqueda():
    url = news.url_busqueda('"Foo Fighters" (River OR Monumental) when:14d')
    assert url.startswith("https://news.google.com/rss/search?q=")
    assert url.endswith("&hl=es-419&gl=AR&ceid=AR:es-419")
    assert " " not in url
    q = parse_qs(urlsplit(url).query)
    assert q["q"] == ['"Foo Fighters" (River OR Monumental) when:14d']
    assert q["hl"] == ["es-419"] and q["gl"] == ["AR"] and q["ceid"] == ["AR:es-419"]


# ------------------------------------------------------------------ parseo del RSS


def test_parsear_rss_foo_fighters_real():
    items = _parsear("rss_foo_fighters.xml")
    assert len(items) == 10
    it = _por_titulo(items, "Foo Fighters anuncia pausa")
    assert it["titulo"] == "Foo Fighters anuncia pausa tras gira y confirma show en Buenos Aires"
    assert it["medio"] == "Novedades del Sur"
    assert it["url"].startswith("https://news.google.com/rss/articles/")
    assert it["guid"] and it["guid"] in it["url"]
    assert isinstance(it["publicado_en"], datetime) and it["publicado_en"].utcoffset() == timedelta(hours=-3)
    assert "<" not in it["descripcion"]
    # Los guid son únicos.
    assert len({i["guid"] for i in items}) == len(items)


def test_parsear_rss_formato_pubdate():
    # pubDate "Thu, 19 Nov 2026 08:00:00 GMT" → 05:00 en Buenos Aires.
    it = _por_titulo(_parsear("rss_suspendido.xml"), "Gonzalo Montiel seguirá suspendido")
    assert it["publicado_en"] == datetime(2026, 11, 19, 5, 0, tzinfo=TZ)
    assert str(it["publicado_en"].tzinfo) == "America/Argentina/Buenos_Aires"
    sintetico = news.parsear_rss(RSS_SINTETICO)[0]
    assert sintetico["publicado_en"] == datetime(2027, 2, 20, 12, 0, tzinfo=timezone.utc)
    assert sintetico["publicado_en"].hour == 9


def test_parsear_rss_separa_medio_real():
    items = _parsear("rss_suspendido.xml")
    it = _por_titulo(items, "Gonzalo Montiel")
    assert it["titulo"] == "Gonzalo Montiel seguirá suspendido pero le bajaron la sanción: se pierde River vs. Lanús"
    assert it["medio"] == "Bolavip Argentina"
    # Título real con guion colgando: "... del Torneo Clausura - - Sin Filtro".
    it = _por_titulo(items, "River recibe a Lanús en el arranque")
    assert it["titulo"] == "River recibe a Lanús en el arranque de los playoffs del Torneo Clausura"
    assert it["medio"] == "Sin Filtro"
    # Medio con nombre raro (una URL) en <source>.
    it = next(i for i in _parsear("rss_inter_miami.xml") if i["medio"] == "https://www.noticiero9.com.ar/")
    assert it["titulo"] == "Messi le tiró un pelotazo en la cara a un ex River y fue amonestado"


def test_parsear_rss_sin_source_ni_fecha_y_guid_repetido():
    xml = """<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>
    <item><title>Algo pasó - Medio Suelto</title><link>https://ejemplo.test/a</link><guid>G1</guid></item>
    <item><title>Algo pasó otra vez - Medio Suelto</title><link>https://ejemplo.test/b</link><guid>G1</guid></item>
    <item><title>Sin guid</title><link>https://ejemplo.test/c</link></item>
    </channel></rss>"""
    items = news.parsear_rss(xml)
    assert [i["guid"] for i in items] == ["G1", "https://ejemplo.test/c"]
    assert items[0]["titulo"] == "Algo pasó" and items[0]["medio"] == "Medio Suelto"
    assert items[0]["publicado_en"] is None
    assert items[1]["titulo"] == "Sin guid" and items[1]["medio"] is None


@pytest.mark.parametrize("roto", ["", "<html><body>no es un feed</body></html>", "<rss><channel>"])
def test_parsear_rss_roto_devuelve_vacio(roto):
    assert news.parsear_rss(roto) == []


# ------------------------------------------------------------------ clasificador


def test_keywords_limite_de_palabra_y_acentos(venue):
    kws = venue.noticias.keywords
    assert news.detectar_keywords("Show SUSPENDIDO por la Tormenta", kws) == ["suspendido", "tormenta"]
    # Sin acentos en el texto, devuelve la forma de venues.yaml.
    assert news.detectar_keywords("Rige una alerta meteorologica", kws) == ["alerta meteorológica"]
    assert news.detectar_keywords("Habrá NUEVA FECHA", kws) == ["nueva fecha"]
    # Límite de palabra: "cancelación" no es "cancela", "suspendidos" no es "suspendido".
    assert news.detectar_keywords("Hubo cancelación y jugadores suspendidos", kws) == []
    assert news.detectar_keywords("", kws) == []


def test_clasificador_exige_mencion_del_artista(venue):
    c = news.KeywordClassifier(venue.noticias.keywords)
    assert c.clasificar("Foo Fighters suspende su show en River por lluvia", "", FOO) == ["suspende", "lluvia"]
    assert c.clasificar("foo fighters: show suspendido", "", FOO) == ["suspendido"]
    # Keywords pero sin el artista: no es relevante.
    assert c.clasificar("Recital suspendido en River por tormenta", "", FOO) == []
    # Artista pero sin keywords: no es relevante.
    assert c.clasificar("Foo Fighters anuncia pausa tras gira", "", FOO) == []
    # Solo mira el título, no la descripción.
    assert c.clasificar("Foo Fighters en Buenos Aires", "el show fue suspendido", FOO) == []


def test_clasificador_partido_mira_al_rival(venue):
    c = news.KeywordClassifier(venue.noticias.keywords)
    assert c.clasificar("River vs Inter Miami: partido postergado por tormenta", "", MIAMI) == ["postergado", "tormenta"]
    # Nombrar solo a River no alcanza: River juega muchos partidos.
    assert c.clasificar("River: partido postergado por tormenta", "", MIAMI) == []


def test_respeta_el_protocolo():
    def _usa(c: news.NewsClassifier) -> list[str]:
        return c.clasificar("t", "d", FOO)

    assert _usa(news.KeywordClassifier(["x"])) == []


# ------------------------------------------------------------------ casos reales


def test_fixture_foo_fighters_real_sin_noticias_relevantes(venue):
    # Ningún título real del 12/12 trae keywords: "anuncia pausa", "se tomará un descanso" no lo son.
    c = news.KeywordClassifier(venue.noticias.keywords)
    assert [i["titulo"] for i in _parsear("rss_foo_fighters.xml") if c.clasificar(i["titulo"], "", FOO)] == []


def test_fixture_inter_miami_real_sin_noticias_relevantes(venue):
    c = news.KeywordClassifier(venue.noticias.keywords)
    items = _parsear("rss_inter_miami.xml")
    assert len(items) == 100
    assert sum(news.menciona_evento(i["titulo"], MIAMI) for i in items) > 50  # casi todos nombran al rival
    assert [i["titulo"] for i in items if c.clasificar(i["titulo"], "", MIAMI)] == []


def test_fixture_suspendido_falsos_positivos_conocidos(venue):
    """Falsos positivos conocidos de las reglas por palabra clave cuando el rival es Lanús.

    "Gonzalo Montiel seguirá suspendido…" habla de un jugador sancionado, no del partido, y
    "Torneo Clausura" es el nombre del campeonato, no una clausura del estadio. Las reglas no
    distinguen esos casos: por eso una noticia solo marca `posible_cambio` y nunca cambia la
    fecha. Un clasificador mejor (LLM) se enchufa por `NewsClassifier`.
    """
    c = news.KeywordClassifier(venue.noticias.keywords)
    items = _parsear("rss_suspendido.xml")
    relevantes = {i["titulo"]: c.clasificar(i["titulo"], "", LANUS) for i in items}
    relevantes = {t: k for t, k in relevantes.items() if k}
    assert relevantes[
        "Gonzalo Montiel seguirá suspendido pero le bajaron la sanción: se pierde River vs. Lanús"
    ] == ["suspendido"]
    assert relevantes["River recibe a Lanús en el arranque de los playoffs del Torneo Clausura"] == ["clausura"]
    # Con "Clausura" pero sin Lanús: no entra.
    assert not any("Atlético Tucumán" in t or "Instituto vs. River" in t for t in relevantes)
    # Sin keywords: no entra aunque nombre a Lanús.
    assert "River hoy: el XI vs. Lanús y cambio importante en el Monumental" not in relevantes
    assert len(relevantes) == 10


# ------------------------------------------------------------------ buscar_noticias


def test_buscar_noticias_sintetico_devuelve_solo_la_relevante(venue):
    http = FakeHttp({URL_GN: RSS_SINTETICO})
    ahora = datetime(2027, 2, 20, 10, 0, tzinfo=TZ)
    noticias = news.buscar_noticias(FOO, venue, http, ahora)
    assert [n.guid for n in noticias] == ["SINTETICO-1"]
    n = noticias[0]
    assert isinstance(n, NewsItem)
    assert n.id is None and n.event_id == FOO.id and n.visto_en == ahora
    assert {"suspendido", "tormenta", "nueva fecha"} <= set(n.keywords_detectadas)
    assert n.titulo == "Foo Fighters en River: el show fue suspendido por tormenta y habrá nueva fecha"
    assert n.medio == "Medio de Prueba"
    assert n.url == "https://news.google.com/rss/articles/SINTETICO-1?oc=5"
    assert n.publicado_en == datetime(2027, 2, 20, 9, 0, tzinfo=TZ)
    # Un solo pedido, con la consulta del evento y los días por defecto del venue.
    assert len(http.pedidos) == 1
    q = parse_qs(urlsplit(http.pedidos[0]).query)["q"][0]
    assert q == f'"Foo Fighters" (River OR Monumental) when:{venue.noticias.dias}d'


def test_buscar_noticias_fixture_real_por_defecto(venue, fake_http, ahora):
    # La ruta por defecto de FakeHttp sirve el RSS real de Foo Fighters: nada relevante.
    assert news.buscar_noticias(FOO, venue, fake_http, ahora) == []
    assert len(fake_http.pedidos) == 1


def test_buscar_noticias_dias_y_respetar_robots(venue):
    pedidos: list[tuple[str, bool]] = []

    class HttpEspia:
        def get_text(self, url, *, ttl_min=None, respetar_robots=True, headers=None):
            pedidos.append((url, respetar_robots))
            return RSS_SINTETICO

        def get_json(self, url, **kw):  # pragma: no cover - no se usa
            raise AssertionError

    news.buscar_noticias(FOO, venue, HttpEspia(), AHORA, dias=3)
    assert venue.noticias.robots == "exento"
    url, respetar = pedidos[0]
    assert respetar is False
    assert parse_qs(urlsplit(url).query)["q"][0].endswith("when:3d")

    venue_respeta = venue.model_copy(update={"noticias": venue.noticias.model_copy(update={"robots": "respetar"})})
    news.buscar_noticias(FOO, venue_respeta, HttpEspia(), AHORA)
    assert pedidos[1][1] is True


def test_buscar_noticias_con_clasificador_propio(venue):
    class TodoRelevante:
        def clasificar(self, titulo, descripcion, evento):
            return ["llm"]

    http = FakeHttp({URL_GN: RSS_SINTETICO})
    noticias = news.buscar_noticias(FOO, venue, http, AHORA, clasificador=TodoRelevante())
    assert [n.guid for n in noticias] == ["SINTETICO-1", "SINTETICO-2"]
    assert all(n.keywords_detectadas == ["llm"] for n in noticias)


def test_buscar_noticias_feed_roto_o_error_de_red(venue):
    assert news.buscar_noticias(FOO, venue, FakeHttp({URL_GN: "<html>error</html>"}), AHORA) == []

    def _falla(url: str) -> str:
        raise ConnectionError("sin red")

    # El error se propaga: el pipeline lo refleja en el estado de google_news.
    with pytest.raises(ConnectionError):
        news.buscar_noticias(FOO, venue, FakeHttp({URL_GN: _falla}), AHORA)
