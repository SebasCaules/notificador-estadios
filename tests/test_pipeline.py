"""Tests del pipeline con fuentes falsas registradas en el test.

No dependen de los adaptadores reales: cada fuente falsa devuelve lo que el test
pone en `DATOS[nombre]` (una tupla `(items, total_parseados)` o una excepción).
La vigilancia usa `FakeHttp` con RSS y pronósticos sintéticos en el formato real.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta

import pytest

from conftest import AHORA, TZ, FakeHttp, leer_fixture
from notificador import db, pipeline
from notificador.config import Settings
from notificador.models import FuenteConfig, NoticiasConfig, RawItem, Venue
from notificador.sources import base

# ------------------------------------------------------------------ fuentes falsas

DATOS: dict[str, object] = {}

NOMBRES = ["falsa_oficial", "falsa_oficial_b", "falsa_secundaria", "falsa_rota", "falsa_apagada"]


def _clase(nombre: str) -> type[base.Source]:
    class Falsa(base.Source):
        tipo_fuente = "promotora"

        def fetch(self, venue, http, ahora):
            dato = DATOS.get(self.nombre, ([], 0))
            if isinstance(dato, Exception):
                raise dato
            items, total = dato
            return base.armar_resultado(self.nombre, list(items), total)

    Falsa.nombre = nombre
    Falsa.__name__ = f"Falsa_{nombre}"
    return Falsa


@pytest.fixture(autouse=True)
def fuentes_falsas(monkeypatch):
    base.cargar_fuentes()  # que el registro real ya esté cargado antes de agregar las falsas
    for nombre in NOMBRES:
        monkeypatch.setitem(base.REGISTRO, nombre, _clase(nombre))
    DATOS.clear()
    yield
    DATOS.clear()


@pytest.fixture
def venue_falso() -> Venue:
    return Venue(
        id="falso",
        nombre="Estadio Falso",
        ciudad="Buenos Aires",
        lat=-34.5453,
        lon=-58.4498,
        alias_fuertes=["Estadio Falso"],
        noticias=NoticiasConfig(dias=14, keywords=["suspendido", "tormenta", "nueva fecha"]),
        clima_dias=7,
        fuentes=[
            FuenteConfig(id="falsa_oficial", confianza="oficial", prioridad=10),
            FuenteConfig(id="falsa_oficial_b", confianza="oficial", prioridad=20),
            FuenteConfig(id="falsa_secundaria", confianza="secundaria", prioridad=90),
            FuenteConfig(id="falsa_rota", confianza="oficial", prioridad=30),
            FuenteConfig(id="falsa_apagada", habilitada=False, prioridad=50),
        ],
    )


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        db_path=tmp_path / "pipeline.db",
        http_cache_dir=tmp_path / "cache",
        telegram_bot_token=None,
        telegram_chat_id=None,
        full_interval_hours=72,
        watch_interval_hours=24,
        news_enabled=True,  # explícito: que un NEWS_ENABLED del entorno no cambie los tests
        fuentes_omitidas="",  # ídem FUENTES_OMITIDAS
        telegram_diferir=False,  # ídem TELEGRAM_DIFERIR
    )


def _item(fuente, id_externo, titulo, inicio, *, hora=True, url_entradas=None, venue_id="falso"):
    return RawItem(
        fuente=fuente,
        id_externo=id_externo,
        venue_id=venue_id,
        tipo="recital",
        titulo=titulo,
        participantes=[titulo.split(":")[0].strip()],
        inicio=inicio,
        hora_confirmada=hora,
        url=f"https://ejemplo.test/{fuente}/{id_externo}",
        url_entradas=url_entradas,
        venue_texto="Estadio Falso",
    )


def _dt(y, m, d, h=0, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=TZ)


ENERO = _dt(2027, 1, 10, 21, 0)
MARZO = _dt(2027, 3, 3)


def _cargar_basico():
    """Dos eventos futuros: uno lo listan dos oficiales y la secundaria; otro solo la secundaria."""
    DATOS["falsa_oficial"] = ([_item("falsa_oficial", "a1", "Banda Uno: Gira 2027", ENERO, url_entradas="https://entradas.test/a1")], 5)
    DATOS["falsa_oficial_b"] = ([_item("falsa_oficial_b", "b1", "Banda Uno", ENERO.replace(hour=0), hora=False)], 3)
    DATOS["falsa_secundaria"] = (
        [
            _item("falsa_secundaria", "s1", "Banda Uno en Argentina", ENERO.replace(hour=0), hora=False),
            _item("falsa_secundaria", "s2", "Solista Dos", MARZO, hora=False),
        ],
        40,
    )
    DATOS["falsa_rota"] = RuntimeError("HTML irreconocible")


def _actualizar(conn, venue, settings, http=None, ahora=AHORA, **kw):
    kw.setdefault("force", True)
    return pipeline.actualizar(
        settings=settings, venue=venue, http=http or FakeHttp(), ahora=ahora, conn=conn, **kw
    )


# ------------------------------------------------------------------ correr_full


def test_correr_full_estados_y_consolidacion(conn, venue_falso):
    _cargar_basico()
    db.upsert_venue(conn, venue_falso)
    resultados, cons = pipeline.correr_full(conn, venue_falso, FakeHttp(), AHORA)

    estados = {r.fuente: r.estado for r in resultados}
    assert estados == {
        "falsa_oficial": "ok",
        "falsa_oficial_b": "ok",
        "falsa_secundaria": "ok",
        "falsa_rota": "error",
        "falsa_apagada": "deshabilitada",
    }
    # el orden es el de venue.fuentes
    assert [r.fuente for r in resultados] == [f.id for f in venue_falso.fuentes]
    rota = next(r for r in resultados if r.fuente == "falsa_rota")
    assert "RuntimeError" in rota.error and "HTML irreconocible" in rota.error

    assert len(cons.nuevos) == 2 and cons.cambios == []
    eventos = db.listar_eventos(conn, venue_id="falso")
    uno = next(e for e in eventos if "Banda Uno" in e.titulo)
    assert uno.confianza == "oficial" and uno.hora_confirmada
    assert uno.fecha_hora_inicio == ENERO
    assert {f.fuente for f in db.fuentes_de(conn, uno.id)} == {"falsa_oficial", "falsa_oficial_b", "falsa_secundaria"}
    dos = next(e for e in eventos if "Solista" in e.titulo)
    assert dos.confianza == "secundaria"


def test_correr_full_no_ejecuta_la_deshabilitada(conn, venue_falso):
    DATOS["falsa_apagada"] = AssertionError("no debía ejecutarse")
    resultados, _ = pipeline.correr_full(conn, venue_falso, FakeHttp(), AHORA)
    apagada = next(r for r in resultados if r.fuente == "falsa_apagada")
    assert apagada.estado == "deshabilitada" and apagada.error is None


def test_correr_full_fuente_desconocida_es_error_y_no_corta(conn, venue_falso):
    venue_falso.fuentes.insert(0, FuenteConfig(id="no_existe", prioridad=1))
    DATOS["falsa_oficial"] = ([_item("falsa_oficial", "a1", "Banda Uno", ENERO)], 1)
    resultados, cons = pipeline.correr_full(conn, venue_falso, FakeHttp(), AHORA)
    desconocida = next(r for r in resultados if r.fuente == "no_existe")
    assert desconocida.estado == "error" and "no_existe" in desconocida.error
    assert len(cons.nuevos) == 1


def test_correr_full_estados_vacia_y_sin_eventos_venue(conn, venue_falso):
    DATOS["falsa_oficial"] = ([], 0)  # parser roto: no leyó nada
    DATOS["falsa_oficial_b"] = ([], 12)  # leyó 12, ninguno del estadio
    resultados, cons = pipeline.correr_full(conn, venue_falso, FakeHttp(), AHORA)
    estados = {r.fuente: r.estado for r in resultados}
    assert estados["falsa_oficial"] == "vacia"
    assert estados["falsa_oficial_b"] == "sin_eventos_venue"
    assert cons.nuevos == []


def test_correr_full_descarta_items_de_hace_mas_de_24_horas(conn, venue_falso):
    viejo = _item("falsa_secundaria", "viejo", "Show Viejo", AHORA - timedelta(hours=25))
    anoche = _item("falsa_secundaria", "anoche", "Show De Anoche", AHORA - timedelta(hours=5))
    futuro = _item("falsa_secundaria", "futuro", "Show Futuro", MARZO, hora=False)
    DATOS["falsa_secundaria"] = ([viejo, anoche, futuro], 3)
    resultados, cons = pipeline.correr_full(conn, venue_falso, FakeHttp(), AHORA)
    # el SourceResult conserva lo que reportó la fuente
    assert len(next(r for r in resultados if r.fuente == "falsa_secundaria").items) == 3
    titulos = {e.titulo for e in db.listar_eventos(conn, venue_id="falso")}
    assert titulos == {"Show De Anoche", "Show Futuro"}
    assert db.buscar_fuente(conn, "falsa_secundaria", "viejo") is None
    # el de anoche ya terminó (inicio + 3 h < ahora): queda finalizado
    anoche_ev = next(e for e in db.listar_eventos(conn, venue_id="falso") if e.titulo == "Show De Anoche")
    assert anoche_ev.estado == "finalizado"
    assert len(cons.nuevos) == 2


def test_correr_full_ignora_items_de_otro_estadio(conn, venue_falso):
    DATOS["falsa_oficial"] = (
        [
            _item("falsa_oficial", "a1", "Banda Uno", ENERO),
            _item("falsa_oficial", "x1", "Otro Lado", ENERO, venue_id="otro"),
        ],
        2,
    )
    pipeline.correr_full(conn, venue_falso, FakeHttp(), AHORA)
    assert [e.titulo for e in db.listar_eventos(conn)] == ["Banda Uno"]


def test_correr_full_cuenta_requests_del_cliente(conn, venue_falso):
    class ConPedidos(base.Source):
        nombre = "falsa_oficial"
        tipo_fuente = "ticketera"

        def fetch(self, venue, http, ahora):
            http.get_text("https://news.google.com/rss/search?q=x")
            http.get_text("https://news.google.com/rss/search?q=y")
            return base.armar_resultado(self.nombre, [_item(self.nombre, "a1", "Banda Uno", ENERO)], 1)

    base.REGISTRO["falsa_oficial"] = ConPedidos
    http = FakeHttp()
    resultados, _ = pipeline.correr_full(conn, venue_falso, http, AHORA)
    assert next(r for r in resultados if r.fuente == "falsa_oficial").requests == 2
    assert next(r for r in resultados if r.fuente == "falsa_secundaria").requests == 0
    assert all(r.duracion_s >= 0 for r in resultados)


# ------------------------------------------------------------------ actualizar: full


def test_actualizar_primera_corrida(conn, venue_falso, settings):
    _cargar_basico()
    r = _actualizar(conn, venue_falso, settings, only="full")
    assert r.corridas == ["full"] and not r.dry_run
    assert sorted(e.titulo for e in r.nuevos) == ["Banda Uno: Gira 2027", "Solista Dos"]
    assert r.cambios == []
    assert r.notificaciones_creadas == 2
    assert r.telegram == "no configurado"
    assert r.hay_fallas  # falsa_rota quedó en error
    assert r.inicio == AHORA and r.fin >= r.inicio
    # sin Telegram las notificaciones quedan omitidas, no pendientes
    assert db.notificaciones_pendientes(conn) == []
    estados = {row["telegram_estado"] for row in conn.execute("SELECT telegram_estado FROM notifications")}
    assert estados == {"omitido"}
    # quedó confirmado: no hay transacción abierta
    assert not conn.in_transaction


def test_actualizar_registra_el_run_full(conn, venue_falso, settings):
    _cargar_basico()
    _actualizar(conn, venue_falso, settings, only="full")
    run = db.ultimo_run(conn, "full")
    assert run is not None and run["inicio"] >= AHORA and run["fin"] >= run["inicio"]
    res = run["resultado"]
    assert set(res["fuentes"]) == {f.id for f in venue_falso.fuentes}
    oficial = res["fuentes"]["falsa_oficial"]
    assert set(oficial) == {
        "estado", "items", "total_parseados", "error", "detalle", "duracion_s", "requests"
    }
    assert oficial["detalle"] is None
    assert oficial["estado"] == "ok" and oficial["items"] == 1 and oficial["total_parseados"] == 5
    assert res["fuentes"]["falsa_rota"]["estado"] == "error"
    assert "HTML irreconocible" in res["fuentes"]["falsa_rota"]["error"]
    assert res["fuentes"]["falsa_apagada"]["estado"] == "deshabilitada"
    assert res["nuevos"] == 2 and res["cambios"] == 0
    assert db.ultimo_run(conn, "watch") is None  # only="full"


def test_actualizar_segunda_corrida_no_duplica(conn, venue_falso, settings):
    _cargar_basico()
    _actualizar(conn, venue_falso, settings, only="full")
    antes = db.contar(conn)
    r2 = _actualizar(conn, venue_falso, settings, only="full", ahora=AHORA + timedelta(hours=1))
    despues = db.contar(conn)
    for tabla in ("events", "event_sources", "event_changes", "news_items", "notifications"):
        assert antes[tabla] == despues[tabla], tabla
    assert despues["runs"] == antes["runs"] + 1
    assert r2.nuevos == [] and r2.cambios == [] and r2.notificaciones_creadas == 0


def test_actualizar_reprogramacion(conn, venue_falso, settings):
    _cargar_basico()
    _actualizar(conn, venue_falso, settings, only="full")
    nuevo_dia = ENERO + timedelta(days=1)
    DATOS["falsa_oficial"] = ([_item("falsa_oficial", "a1", "Banda Uno: Gira 2027", nuevo_dia)], 5)
    r = _actualizar(conn, venue_falso, settings, only="full", ahora=AHORA + timedelta(hours=1))
    assert [c.cambio.campo for c in r.cambios] == ["fecha_hora_inicio"]
    detalle = r.cambios[0]
    assert detalle.cambio.fuente == "falsa_oficial"
    # el evento del detalle es el ya actualizado (leído de la base)
    assert detalle.evento.estado == "reprogramado"
    assert detalle.evento.fecha_hora_inicio == nuevo_dia
    assert r.notificaciones_creadas == 1
    assert db.ultimo_run(conn, "full")["resultado"]["cambios"] == 1


def test_actualizar_no_listados_solo_si_la_fuente_respondio(conn, venue_falso, settings):
    _cargar_basico()
    _actualizar(conn, venue_falso, settings, only="full")
    # las dos oficiales responden bien pero ya no listan a Banda Uno
    DATOS["falsa_oficial"] = ([], 5)
    DATOS["falsa_oficial_b"] = ([], 3)
    r = _actualizar(conn, venue_falso, settings, only="full", ahora=AHORA + timedelta(hours=1))
    assert [e.titulo for e in r.no_listados] == ["Banda Uno: Gira 2027"]
    assert db.ultimo_run(conn, "full")["resultado"]["no_listados"] == 1


def test_actualizar_fuente_caida_no_cuenta_como_no_listado(conn, venue_falso, settings):
    _cargar_basico()
    _actualizar(conn, venue_falso, settings, only="full")
    DATOS["falsa_oficial"] = RuntimeError("timeout")
    DATOS["falsa_oficial_b"] = ([], 0)  # vacía: probablemente rota
    r = _actualizar(conn, venue_falso, settings, only="full", ahora=AHORA + timedelta(hours=1))
    assert r.no_listados == []
    assert {f.fuente: f.estado for f in r.fuentes}["falsa_oficial"] == "error"
    assert r.hay_fallas


def test_actualizar_posibles_duplicados(conn, venue_falso, settings):
    DATOS["falsa_oficial"] = ([_item("falsa_oficial", "a1", "Banda Uno", ENERO)], 1)
    DATOS["falsa_oficial_b"] = ([_item("falsa_oficial_b", "b9", "Otra Cosa Totalmente", ENERO)], 1)
    r = _actualizar(conn, venue_falso, settings, only="full")
    assert len(r.nuevos) == 2
    assert len(r.posibles_duplicados) == 1 and "Otra Cosa Totalmente" in r.posibles_duplicados[0]


# ------------------------------------------------------------------ dry-run y transacción


def test_dry_run_no_deja_nada(conn, venue_falso, settings):
    _cargar_basico()
    r = _actualizar(conn, venue_falso, settings, dry_run=True)
    assert r.dry_run and r.corridas == ["full", "watch"]
    assert len(r.nuevos) == 2 and r.notificaciones_creadas == 2
    assert "dry-run" in r.telegram
    conteos = db.contar(conn)
    assert all(v == 0 for v in conteos.values()), conteos
    assert not conn.in_transaction


def test_dry_run_no_despacha(conn, venue_falso, settings):
    _cargar_basico()

    class Espia:
        token = "TOKEN"
        def enviar(self, texto):
            raise AssertionError("en dry-run no se envía nada")

    r = _actualizar(conn, venue_falso, settings, only="full", dry_run=True, telegram=Espia())
    assert len(r.nuevos) == 2


def test_dry_run_sin_conn_abre_y_cierra_la_base(venue_falso, settings):
    _cargar_basico()
    r = pipeline.actualizar(
        settings=settings, venue=venue_falso, http=FakeHttp(), ahora=AHORA, force=True, dry_run=True
    )
    assert len(r.nuevos) == 2
    c = db.conectar(settings.db_path)
    try:
        assert all(v == 0 for v in db.contar(c).values())
    finally:
        c.close()


def test_sin_conn_abre_la_base_de_settings_y_confirma(venue_falso, settings):
    _cargar_basico()
    r = pipeline.actualizar(settings=settings, venue=venue_falso, http=FakeHttp(), ahora=AHORA, only="full")
    assert len(r.nuevos) == 2
    c = db.conectar(settings.db_path)
    try:
        conteos = db.contar(c)
        assert conteos["events"] == 2 and conteos["runs"] == 1 and conteos["venues"] == 1
    finally:
        c.close()


def test_un_error_inesperado_revierte_y_se_propaga(conn, venue_falso, settings, monkeypatch):
    _cargar_basico()

    def explota(*a, **k):
        raise RuntimeError("falla interna")

    monkeypatch.setattr(pipeline.changes, "eventos_no_listados", explota)
    with pytest.raises(RuntimeError, match="falla interna"):
        _actualizar(conn, venue_falso, settings, only="full")
    assert all(v == 0 for v in db.contar(conn).values())


# ------------------------------------------------------------------ scheduler dentro de actualizar


def test_sin_corridas_pendientes(conn, venue_falso, settings):
    _cargar_basico()
    r1 = pipeline.actualizar(settings=settings, venue=venue_falso, http=FakeHttp(), ahora=AHORA, conn=conn)
    assert r1.corridas == ["full", "watch"]
    http = FakeHttp()
    r2 = pipeline.actualizar(
        settings=settings, venue=venue_falso, http=http, ahora=AHORA + timedelta(hours=2), conn=conn
    )
    assert r2.corridas == [] and r2.fuentes == [] and r2.nuevos == []
    assert http.pedidos == []
    assert db.contar(conn)["runs"] == 2
    r3 = pipeline.actualizar(
        settings=settings, venue=venue_falso, http=FakeHttp(), ahora=AHORA + timedelta(hours=25), conn=conn
    )
    assert r3.corridas == ["watch"]


def test_ahora_por_defecto(conn, venue_falso, settings, monkeypatch):
    monkeypatch.setattr(pipeline, "ahora_local", lambda: AHORA)
    r = pipeline.actualizar(settings=settings, venue=venue_falso, http=FakeHttp(), conn=conn, only="full")
    assert r.inicio == AHORA


# ------------------------------------------------------------------ telegram


class TelegramFalso:
    def __init__(self, falla: bool = False):
        self.token = "123:SECRETO"
        self.enviados: list[str] = []
        self.falla = falla

    def enviar(self, texto: str) -> None:
        if self.falla:
            raise RuntimeError("sin conexión")
        self.enviados.append(texto)


def test_despacha_por_telegram(conn, venue_falso, settings):
    _cargar_basico()
    tg = TelegramFalso()
    r = _actualizar(conn, venue_falso, settings, only="full", telegram=tg)
    assert r.telegram == "enviado: 2 notificaciones en 1 mensajes"
    assert len(tg.enviados) == 1 and "Banda Uno" in tg.enviados[0]
    estados = {row[0] for row in conn.execute("SELECT telegram_estado FROM notifications")}
    assert estados == {"enviado"}
    # la segunda corrida no reenvía nada
    tg2 = TelegramFalso()
    _actualizar(conn, venue_falso, settings, only="full", telegram=tg2, ahora=AHORA + timedelta(hours=1))
    assert tg2.enviados == []


def test_falla_de_telegram_no_corta_y_se_confirma(conn, venue_falso, settings):
    _cargar_basico()
    r = _actualizar(conn, venue_falso, settings, only="full", telegram=TelegramFalso(falla=True))
    assert r.telegram.startswith("error:")
    assert "SECRETO" not in r.telegram
    assert db.contar(conn)["events"] == 2  # la corrida quedó guardada igual
    estados = {row[0] for row in conn.execute("SELECT telegram_estado FROM notifications")}
    assert estados == {"error"}


# ------------------------------------------------------------------ correr_watch

PROXIMO = _dt(2026, 12, 15, 21, 0)  # a 3 días de AHORA: entra en noticias y en clima
LEJANO = _dt(2027, 1, 1, 21, 0)  # a 20 días: fuera de ambas ventanas por defecto

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>prueba</title>
<item><title>Banda Uno en River: el show fue suspendido por tormenta y habrá nueva fecha - Medio Uno</title>
<link>https://news.google.com/rss/articles/PRUEBA-1?oc=5</link>
<guid isPermaLink="false">PRUEBA-1</guid>
<pubDate>Sun, 13 Dec 2026 12:00:00 GMT</pubDate>
<description>nota</description>
<source url="https://uno.example">Medio Uno</source></item>
<item><title>Banda Uno presentó su disco nuevo - Medio Dos</title>
<link>https://news.google.com/rss/articles/PRUEBA-2?oc=5</link>
<guid isPermaLink="false">PRUEBA-2</guid>
<pubDate>Sun, 13 Dec 2026 09:00:00 GMT</pubDate>
<description>nota</description>
<source url="https://dos.example">Medio Dos</source></item>
</channel></rss>"""

RSS_VACIO = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>x</title></channel></rss>"""


def _pronostico(prob: int, codigo: int, rafaga: float = 20.0, mm: float = 0.0):
    """Pronóstico sintético (formato real de Open-Meteo) para las fechas que pide la URL."""

    def responder(url: str) -> str:
        inicio = date.fromisoformat(re.search(r"start_date=(\d{4}-\d{2}-\d{2})", url).group(1))
        fin = date.fromisoformat(re.search(r"end_date=(\d{4}-\d{2}-\d{2})", url).group(1))
        horas, d = [], inicio
        while d <= fin:
            horas += [f"{d.isoformat()}T{h:02d}:00" for h in range(24)]
            d += timedelta(days=1)
        datos = json.loads(leer_fixture("open_meteo/forecast_2d.json"))
        n = len(horas)
        datos["hourly"] = {
            "time": horas,
            "precipitation_probability": [prob] * n,
            "precipitation": [mm] * n,
            "wind_gusts_10m": [rafaga] * n,
            "weather_code": [codigo] * n,
        }
        return json.dumps(datos)

    return responder


NEWS = r"https://news\.google\.com/rss/search\?.+"
METEO = r"https://api\.open-meteo\.com/v1/forecast\?.+"


def _con_eventos(conn, venue, settings, *inicios):
    items = [_item("falsa_oficial", f"e{i}", f"Banda {n}", ini) for i, (n, ini) in enumerate(inicios)]
    DATOS["falsa_oficial"] = (items, len(items))
    _actualizar(conn, venue, settings, only="full")


def test_watch_sin_eventos_en_ventana_no_pide_nada(conn, venue_falso, settings):
    _con_eventos(conn, venue_falso, settings, ("Lejana", LEJANO))
    http = FakeHttp()
    w = pipeline.correr_watch(conn, venue_falso, http, AHORA)
    assert http.pedidos == []
    assert w.vigilados_noticias == 0 and w.vigilados_clima == 0
    assert {f.fuente: (f.estado, f.total_parseados) for f in w.fuentes} == {
        "google_news": ("ok", 0),
        "open_meteo": ("ok", 0),
    }


def test_watch_noticia_y_riesgo(conn, venue_falso, settings):
    _con_eventos(conn, venue_falso, settings, ("Uno", PROXIMO), ("Lejana", LEJANO))
    http = FakeHttp({NEWS: RSS, METEO: _pronostico(90, 95, rafaga=72.0)})
    r = _actualizar(conn, venue_falso, settings, http=http, only="watch", ahora=AHORA + timedelta(hours=1))
    assert r.corridas == ["watch"]
    assert r.vigilados_noticias == 1 and r.vigilados_clima == 1
    assert len(http.pedidos) == 2

    uno = next(e for e in db.listar_eventos(conn, venue_id="falso") if e.titulo == "Banda Uno")
    assert uno.estado == "posible_cambio"
    assert uno.fecha_hora_inicio == PROXIMO  # una noticia nunca cambia la fecha
    assert uno.riesgo_climatico and "tormenta" in uno.riesgo_climatico

    assert [n.guid for n in db.noticias_de(conn, uno.id)] == ["PRUEBA-1"]
    assert len(r.posibles_cambios) == 1
    pc = r.posibles_cambios[0]
    assert pc.noticia.id is not None and pc.noticia.guid == "PRUEBA-1"
    assert pc.evento.estado == "posible_cambio"
    assert len(r.riesgos) == 1 and r.riesgos[0].riesgo.tormenta
    assert r.notificaciones_creadas == 2
    tipos = [row[0] for row in conn.execute("SELECT tipo FROM notifications WHERE event_id = ? ORDER BY id", (uno.id,))]
    assert tipos == ["alta", "noticia", "clima"]
    cambios = [c.campo for c in db.cambios_de(conn, uno.id)]
    assert cambios == ["alta", "estado"]

    fuentes = {f.fuente: f for f in r.fuentes}
    assert set(fuentes) == {"google_news", "open_meteo"}
    assert fuentes["google_news"].estado == "ok" and fuentes["google_news"].total_parseados == 1
    assert fuentes["google_news"].requests == 1
    assert fuentes["open_meteo"].estado == "ok" and fuentes["open_meteo"].total_parseados == 1

    run = db.ultimo_run(conn, "watch")
    assert set(run["resultado"]["fuentes"]) == {"google_news", "open_meteo"}
    assert run["resultado"]["vigilados_noticias"] == 1
    assert run["resultado"]["posibles_cambios"] == 1 and run["resultado"]["riesgos"] == 1

    # segunda vigilancia: ni noticias ni notificaciones repetidas
    antes = db.contar(conn)
    r2 = _actualizar(conn, venue_falso, settings, http=http, only="watch", ahora=AHORA + timedelta(hours=2))
    despues = db.contar(conn)
    assert antes["news_items"] == despues["news_items"]
    assert antes["notifications"] == despues["notifications"]
    assert r2.posibles_cambios == [] and r2.riesgos == [] and r2.notificaciones_creadas == 0


def test_watch_sin_riesgo_no_notifica(conn, venue_falso, settings):
    _con_eventos(conn, venue_falso, settings, ("Uno", PROXIMO))
    http = FakeHttp({NEWS: RSS_VACIO, METEO: _pronostico(5, 1)})
    w = pipeline.correr_watch(conn, venue_falso, http, AHORA)
    assert w.riesgos == [] and w.posibles_cambios == []
    uno = db.listar_eventos(conn, venue_id="falso")[0]
    assert uno.riesgo_climatico is None and uno.estado == "confirmado"


def test_watch_error_de_noticias_no_corta_el_clima(conn, venue_falso, settings):
    _con_eventos(conn, venue_falso, settings, ("Uno", PROXIMO), ("Dos", PROXIMO + timedelta(days=1)))

    def caida(url):
        raise ConnectionError("red caída")

    http = FakeHttp({NEWS: caida, METEO: _pronostico(90, 95)})
    w = pipeline.correr_watch(conn, venue_falso, http, AHORA)
    noticias = next(f for f in w.fuentes if f.fuente == "google_news")
    clima = next(f for f in w.fuentes if f.fuente == "open_meteo")
    assert noticias.estado == "error" and noticias.total_parseados == 2
    assert "2 de 2" in noticias.error and "red caída" in noticias.error
    assert clima.estado == "ok" and clima.total_parseados == 2
    assert len(w.riesgos) == 2


def test_watch_error_en_una_consulta_de_clima(conn, venue_falso, settings):
    _con_eventos(conn, venue_falso, settings, ("Uno", PROXIMO), ("Dos", PROXIMO + timedelta(days=1)))
    tormenta = _pronostico(90, 95)

    def a_medias(url):
        if "start_date=2026-12-15" in url:
            raise TimeoutError("open-meteo no responde")
        return tormenta(url)

    http = FakeHttp({NEWS: RSS_VACIO, METEO: a_medias})
    r = _actualizar(conn, venue_falso, settings, http=http, only="watch")
    clima = next(f for f in r.fuentes if f.fuente == "open_meteo")
    assert clima.estado == "error" and "1 de 2" in clima.error
    assert [d.evento.titulo for d in r.riesgos] == ["Banda Dos"]
    assert r.hay_fallas


def test_watch_news_days_amplia_la_ventana_de_noticias(conn, venue_falso, settings):
    _con_eventos(conn, venue_falso, settings, ("Lejana", LEJANO))
    http = FakeHttp({NEWS: RSS_VACIO})
    w = pipeline.correr_watch(conn, venue_falso, http, AHORA, news_days=30)
    assert w.vigilados_noticias == 1 and w.vigilados_clima == 0
    assert len(http.pedidos) == 1 and "when%3A30d" in http.pedidos[0]


def test_watch_marca_finalizados_y_no_los_vigila(conn, venue_falso, settings):
    _con_eventos(conn, venue_falso, settings, ("Uno", PROXIMO))
    despues = PROXIMO + timedelta(hours=6)
    http = FakeHttp()
    w = pipeline.correr_watch(conn, venue_falso, http, despues)
    assert http.pedidos == [] and w.vigilados_noticias == 0
    assert db.listar_eventos(conn, venue_id="falso")[0].estado == "finalizado"


def test_watch_no_vigila_cancelados(conn, venue_falso, settings):
    _con_eventos(conn, venue_falso, settings, ("Uno", PROXIMO))
    ev = db.listar_eventos(conn, venue_id="falso")[0]
    db.actualizar_evento(conn, ev.id, AHORA, estado="cancelado")
    http = FakeHttp()
    w = pipeline.correr_watch(conn, venue_falso, http, AHORA)
    assert http.pedidos == [] and w.vigilados_clima == 0


def test_full_y_watch_en_la_misma_corrida(conn, venue_falso, settings):
    DATOS["falsa_oficial"] = ([_item("falsa_oficial", "e0", "Banda Uno", PROXIMO)], 1)
    http = FakeHttp({NEWS: RSS, METEO: _pronostico(90, 95)})
    r = _actualizar(conn, venue_falso, settings, http=http)
    assert r.corridas == ["full", "watch"]
    assert [f.fuente for f in r.fuentes][-2:] == ["google_news", "open_meteo"]
    assert len(r.nuevos) == 1 and len(r.posibles_cambios) == 1 and len(r.riesgos) == 1
    assert r.notificaciones_creadas == 3
    assert db.contar(conn)["runs"] == 2


# ------------------------------------------------------------------ noticias apagadas


def test_watch_sin_noticias_no_consulta_google_news(conn, venue_falso, settings):
    _con_eventos(conn, venue_falso, settings, ("Uno", PROXIMO))
    http = FakeHttp({METEO: _pronostico(90, 95, rafaga=72.0)})  # sin respuesta para Google News
    w = pipeline.correr_watch(conn, venue_falso, http, AHORA, noticias=False)
    assert http.pedidos and not any("news.google.com" in url for url in http.pedidos)
    assert w.vigilados_noticias == 0 and w.posibles_cambios == []
    fuentes = {f.fuente: f for f in w.fuentes}
    assert [f.fuente for f in w.fuentes] == ["google_news", "open_meteo"]
    noticias = fuentes["google_news"]
    assert noticias.estado == "deshabilitada"
    assert (noticias.total_parseados, noticias.requests, noticias.error) == (0, 0, None)
    # el clima no cambia
    assert w.vigilados_clima == 1
    assert fuentes["open_meteo"].estado == "ok" and fuentes["open_meteo"].total_parseados == 1
    assert len(w.riesgos) == 1
    assert db.listar_eventos(conn, venue_id="falso")[0].estado == "confirmado"


def test_watch_sin_noticias_con_news_days_tampoco_consulta(conn, venue_falso, settings):
    _con_eventos(conn, venue_falso, settings, ("Lejana", LEJANO))
    http = FakeHttp()  # cualquier pedido fallaría
    w = pipeline.correr_watch(conn, venue_falso, http, AHORA, news_days=30, noticias=False)
    assert http.pedidos == []  # el evento lejano no entra en el clima y las noticias van apagadas
    assert w.vigilados_noticias == 0 and w.vigilados_clima == 0
    assert {f.fuente: f.estado for f in w.fuentes} == {
        "google_news": "deshabilitada",
        "open_meteo": "ok",
    }


def test_watch_sin_noticias_error_de_clima_se_reporta_igual(conn, venue_falso, settings):
    _con_eventos(conn, venue_falso, settings, ("Uno", PROXIMO))

    def clima_caido(url):
        raise TimeoutError("open-meteo no responde")

    http = FakeHttp({METEO: clima_caido})
    w = pipeline.correr_watch(conn, venue_falso, http, AHORA, noticias=False)
    assert len(http.pedidos) == 1 and "api.open-meteo.com" in http.pedidos[0]
    clima = next(f for f in w.fuentes if f.fuente == "open_meteo")
    assert clima.estado == "error" and "1 de 1" in clima.error


def test_actualizar_con_news_enabled_false(conn, venue_falso, settings):
    _con_eventos(conn, venue_falso, settings, ("Uno", PROXIMO))
    apagadas = settings.model_copy(update={"news_enabled": False})
    http = FakeHttp({METEO: _pronostico(5, 1)})
    r = _actualizar(conn, venue_falso, apagadas, http=http, only="watch", ahora=AHORA + timedelta(hours=1))
    assert not any("news.google.com" in url for url in http.pedidos)
    assert r.vigilados_noticias == 0 and r.vigilados_clima == 1
    assert {f.fuente: f.estado for f in r.fuentes} == {"google_news": "deshabilitada", "open_meteo": "ok"}
    assert not r.hay_fallas
    run = db.ultimo_run(conn, "watch")
    assert run["resultado"]["fuentes"]["google_news"]["estado"] == "deshabilitada"
    assert run["resultado"]["fuentes"]["google_news"]["requests"] == 0
    assert run["resultado"]["vigilados_noticias"] == 0


def test_actualizar_con_news_enabled_true_consulta_noticias(conn, venue_falso, settings):
    _con_eventos(conn, venue_falso, settings, ("Uno", PROXIMO))
    http = FakeHttp({NEWS: RSS_VACIO, METEO: _pronostico(5, 1)})
    r = _actualizar(conn, venue_falso, settings, http=http, only="watch", ahora=AHORA + timedelta(hours=1))
    assert sum("news.google.com" in url for url in http.pedidos) == 1
    assert next(f for f in r.fuentes if f.fuente == "google_news").estado == "ok"


# ------------------------------------------------------------------ fuentes omitidas (FUENTES_OMITIDAS)


def _con(settings, **cambios):
    return settings.model_copy(update=cambios)


def test_correr_full_no_ejecuta_la_omitida(conn, venue_falso):
    DATOS["falsa_oficial"] = AssertionError("no debía ejecutarse")
    DATOS["falsa_secundaria"] = ([_item("falsa_secundaria", "s2", "Solista Dos", MARZO, hora=False)], 4)
    resultados, cons = pipeline.correr_full(
        conn, venue_falso, FakeHttp(), AHORA, omitidas={"falsa_oficial", "falsa_apagada"}
    )
    por_fuente = {r.fuente: r for r in resultados}
    omitida = por_fuente["falsa_oficial"]
    assert omitida.estado == "deshabilitada" and omitida.error is None
    assert omitida.detalle == "omitida por configuración (FUENTES_OMITIDAS)"
    assert omitida.items == [] and omitida.requests == 0
    # la deshabilitada en venues.yaml sigue siendo eso, sin detalle de omitida
    assert por_fuente["falsa_apagada"].estado == "deshabilitada"
    assert por_fuente["falsa_apagada"].detalle is None
    # el resto corre normalmente y en el orden de venue.fuentes
    assert [r.fuente for r in resultados] == [f.id for f in venue_falso.fuentes]
    assert por_fuente["falsa_secundaria"].estado == "ok" and len(cons.nuevos) == 1


def test_correr_full_omitidas_por_defecto_vacio(conn, venue_falso):
    DATOS["falsa_oficial"] = ([_item("falsa_oficial", "a1", "Banda Uno", ENERO)], 1)
    resultados, _ = pipeline.correr_full(conn, venue_falso, FakeHttp(), AHORA)
    assert next(r for r in resultados if r.fuente == "falsa_oficial").estado == "ok"


def _todas_responden_sin_eventos():
    """Las fuentes falsas responden bien (ni vacías ni con error) y no listan nada."""
    for nombre in ("falsa_oficial", "falsa_oficial_b", "falsa_secundaria", "falsa_rota"):
        DATOS[nombre] = ([], 7)


def test_fuente_omitida_conserva_el_evento_que_aporto(conn, venue_falso, settings):
    _todas_responden_sin_eventos()
    DATOS["falsa_oficial"] = (
        [_item("falsa_oficial", "a1", "Banda Uno: Gira 2027", ENERO, url_entradas="https://entradas.test/a1")],
        5,
    )
    r1 = _actualizar(conn, venue_falso, settings, only="full")
    assert [e.titulo for e in r1.nuevos] == ["Banda Uno: Gira 2027"]
    assert not r1.hay_fallas
    antes = r1.nuevos[0]
    assert antes.hora_confirmada and antes.fecha_hora_inicio == ENERO and antes.confianza == "oficial"
    conteos_antes = db.contar(conn)

    # corrida 2: la fuente que aportó el evento queda omitida (si corriera, explotaría)
    DATOS["falsa_oficial"] = AssertionError("no debía ejecutarse")
    omitiendo = _con(settings, fuentes_omitidas="falsa_oficial")
    r2 = _actualizar(conn, venue_falso, omitiendo, only="full", ahora=AHORA + timedelta(hours=1))

    assert r2.nuevos == [] and r2.cambios == [] and r2.no_listados == []
    assert r2.notificaciones_creadas == 0
    assert not r2.hay_fallas
    omitida = next(f for f in r2.fuentes if f.fuente == "falsa_oficial")
    assert omitida.estado == "deshabilitada"
    assert omitida.detalle == "omitida por configuración (FUENTES_OMITIDAS)"

    despues = db.obtener_evento(conn, antes.id)
    assert despues.fecha_hora_inicio == ENERO and despues.hora_confirmada
    assert despues.confianza == "oficial" and despues.estado == "confirmado"
    assert despues.url_entradas == "https://entradas.test/a1"
    conteos = db.contar(conn)
    for tabla in ("events", "event_sources", "event_changes", "notifications"):
        assert conteos[tabla] == conteos_antes[tabla], tabla

    # runs.resultado guarda el estado y el detalle de la omitida
    res = db.ultimo_run(conn, "full")["resultado"]
    assert res["fuentes"]["falsa_oficial"]["estado"] == "deshabilitada"
    assert res["fuentes"]["falsa_oficial"]["detalle"] == "omitida por configuración (FUENTES_OMITIDAS)"
    assert res["fuentes"]["falsa_oficial_b"]["detalle"] is None
    assert res["no_listados"] == 0 and res["cambios"] == 0


def test_fuente_omitida_sigue_mandando_sobre_una_de_menor_prioridad(conn, venue_falso, settings):
    _todas_responden_sin_eventos()
    DATOS["falsa_oficial"] = ([_item("falsa_oficial", "a1", "Banda Uno: Gira 2027", ENERO)], 5)
    _actualizar(conn, venue_falso, settings, only="full")
    # corrida 2: falsa_oficial omitida; la secundaria lista el mismo show sin hora
    DATOS["falsa_oficial"] = AssertionError("no debía ejecutarse")
    DATOS["falsa_secundaria"] = (
        [_item("falsa_secundaria", "s1", "Banda Uno: Gira 2027", ENERO.replace(hour=0), hora=False)],
        9,
    )
    r2 = _actualizar(
        conn, venue_falso, _con(settings, fuentes_omitidas="falsa_oficial"), only="full",
        ahora=AHORA + timedelta(hours=1),
    )
    assert r2.nuevos == [] and r2.cambios == [] and r2.no_listados == []
    (evento,) = db.listar_eventos(conn, venue_id="falso")
    assert evento.fecha_hora_inicio == ENERO and evento.hora_confirmada
    assert evento.confianza == "oficial"


def test_sin_omitir_la_misma_fuente_vacia_lo_deja_no_listado(conn, venue_falso, settings):
    """Contraste: si la fuente corre y ya no lo lista, sí aparece en `no_listados`."""
    _todas_responden_sin_eventos()
    DATOS["falsa_oficial"] = ([_item("falsa_oficial", "a1", "Banda Uno: Gira 2027", ENERO)], 5)
    _actualizar(conn, venue_falso, settings, only="full")
    DATOS["falsa_oficial"] = ([], 5)
    r2 = _actualizar(conn, venue_falso, settings, only="full", ahora=AHORA + timedelta(hours=1))
    assert [e.titulo for e in r2.no_listados] == ["Banda Uno: Gira 2027"]


def test_actualizar_toma_las_omitidas_de_settings(conn, venue_falso, settings, monkeypatch):
    recibidas = []
    original = pipeline._correr_full

    def espia(conn, venue, http, ahora, omitidas=frozenset()):
        recibidas.append(set(omitidas))
        return original(conn, venue, http, ahora, omitidas)

    monkeypatch.setattr(pipeline, "_correr_full", espia)
    _actualizar(conn, venue_falso, _con(settings, fuentes_omitidas=" falsa_oficial, falsa_rota ,"), only="full")
    assert recibidas == [{"falsa_oficial", "falsa_rota"}]


# ------------------------------------------------------------------ Telegram diferido y pendientes


def _estados_notificaciones(conn) -> set[str]:
    return {row[0] for row in conn.execute("SELECT telegram_estado FROM notifications")}


def test_telegram_diferido_deja_pendientes(conn, venue_falso, settings):
    _cargar_basico()
    tg = TelegramFalso()
    diferido = _con(settings, telegram_diferir=True)
    r = _actualizar(conn, venue_falso, diferido, only="full", telegram=tg)
    assert r.telegram == "diferido: lo envía la corrida de GitHub"
    assert r.notificaciones_creadas == 2
    assert tg.enviados == []
    assert _estados_notificaciones(conn) == {"pendiente"}
    assert len(db.notificaciones_pendientes(conn)) == 2
    assert not conn.in_transaction  # se confirmó igual


def test_telegram_diferido_sin_cliente_no_las_marca_omitidas(conn, venue_falso, settings):
    _cargar_basico()
    r = _actualizar(conn, venue_falso, _con(settings, telegram_diferir=True), only="full", telegram=None)
    assert r.telegram == "diferido: lo envía la corrida de GitHub"
    assert _estados_notificaciones(conn) == {"pendiente"}


def test_dry_run_manda_sobre_diferir(conn, venue_falso, settings):
    _cargar_basico()
    r = _actualizar(conn, venue_falso, _con(settings, telegram_diferir=True), dry_run=True)
    assert "dry-run" in r.telegram


def _dejar_pendientes(conn, venue, settings):
    """Corrida full + watch con Telegram diferido: deja 2 notificaciones pendientes."""
    _cargar_basico()
    r = pipeline.actualizar(
        settings=_con(settings, telegram_diferir=True), venue=venue, http=FakeHttp(),
        ahora=AHORA, conn=conn, telegram=TelegramFalso(),
    )
    assert r.corridas == ["full", "watch"]
    assert len(db.notificaciones_pendientes(conn)) == 2


def _sin_corridas(conn, venue, settings, **kw):
    """`update` sin --force dos horas después: no toca ninguna corrida."""
    http = FakeHttp()
    r = pipeline.actualizar(
        settings=settings, venue=venue, http=http, ahora=AHORA + timedelta(hours=2), conn=conn, **kw
    )
    assert r.corridas == [] and r.fuentes == []
    assert http.pedidos == []
    return r


def test_sin_corridas_despacha_las_pendientes(conn, venue_falso, settings):
    _dejar_pendientes(conn, venue_falso, settings)
    runs_antes = db.contar(conn)["runs"]
    tg = TelegramFalso()
    r = _sin_corridas(conn, venue_falso, settings, telegram=tg)
    assert r.telegram == "enviado: 2 notificaciones en 1 mensajes"
    assert r.notificaciones_creadas == 0
    assert len(tg.enviados) == 1 and "Banda Uno" in tg.enviados[0]
    assert _estados_notificaciones(conn) == {"enviado"}
    assert db.contar(conn)["runs"] == runs_antes  # no registra corridas
    assert not conn.in_transaction  # confirmado
    # la siguiente no reenvía nada
    tg2 = TelegramFalso()
    r2 = _sin_corridas(conn, venue_falso, settings, telegram=tg2)
    assert tg2.enviados == [] and r2.telegram == "sin notificaciones pendientes"


def test_sin_corridas_despacho_confirmado_en_la_base(venue_falso, settings):
    c = db.conectar(settings.db_path)
    try:
        _dejar_pendientes(c, venue_falso, settings)
    finally:
        c.close()
    r = pipeline.actualizar(
        settings=settings, venue=venue_falso, http=FakeHttp(), ahora=AHORA + timedelta(hours=2),
        telegram=TelegramFalso(),
    )
    assert r.corridas == [] and r.telegram.startswith("enviado: 2 ")
    c = db.conectar(settings.db_path)
    try:
        assert _estados_notificaciones(c) == {"enviado"}
    finally:
        c.close()


def test_sin_corridas_sin_cliente_marca_omitidas(conn, venue_falso, settings):
    _dejar_pendientes(conn, venue_falso, settings)
    r = _sin_corridas(conn, venue_falso, settings, telegram=None)
    assert r.telegram == "no configurado"
    assert _estados_notificaciones(conn) == {"omitido"}


def test_sin_corridas_error_de_telegram_se_informa(conn, venue_falso, settings):
    _dejar_pendientes(conn, venue_falso, settings)
    r = _sin_corridas(conn, venue_falso, settings, telegram=TelegramFalso(falla=True))
    assert r.telegram.startswith("error:") and "SECRETO" not in r.telegram
    assert _estados_notificaciones(conn) == {"error"}


def test_sin_corridas_y_sin_pendientes_no_llama_a_telegram(conn, venue_falso, settings):
    _cargar_basico()
    _actualizar(conn, venue_falso, settings, telegram=TelegramFalso())  # envía y no deja pendientes

    class Espia:
        token = "TOKEN"

        def enviar(self, texto):
            raise AssertionError("no hay nada que enviar")

    r = _sin_corridas(conn, venue_falso, settings, telegram=Espia())
    assert r.telegram == "sin notificaciones pendientes"


def test_sin_corridas_en_dry_run_no_despacha(conn, venue_falso, settings):
    _dejar_pendientes(conn, venue_falso, settings)

    class Espia:
        token = "TOKEN"

        def enviar(self, texto):
            raise AssertionError("en dry-run no se envía nada")

    r = _sin_corridas(conn, venue_falso, settings, dry_run=True, telegram=Espia())
    assert "dry-run" in r.telegram
    assert _estados_notificaciones(conn) == {"pendiente"}


def test_sin_corridas_con_diferir_no_despacha(conn, venue_falso, settings):
    _dejar_pendientes(conn, venue_falso, settings)
    tg = TelegramFalso()
    r = _sin_corridas(conn, venue_falso, _con(settings, telegram_diferir=True), telegram=tg)
    assert r.telegram == "diferido: lo envía la corrida de GitHub"
    assert tg.enviados == []
    assert _estados_notificaciones(conn) == {"pendiente"}


# ------------------------------------------------------------------ vigencia de fuentes que no respondieron


def _hora(conn, event_id):
    e = db.obtener_evento(conn, event_id)
    return e.fecha_hora_inicio, e.hora_confirmada


def _tres_corridas(conn, venue, settings):
    """Mac día 1: A y B listan el evento a las 21:00. Día 2: A responde sin el evento y B
    lo pasa a las 22:00. Día 3 (GitHub): A omitida. Devuelve (id, r2, r3)."""
    _todas_responden_sin_eventos()
    DATOS["falsa_oficial"] = ([_item("falsa_oficial", "a1", "Banda Uno: Gira 2027", ENERO)], 5)
    DATOS["falsa_oficial_b"] = ([_item("falsa_oficial_b", "b1", "Banda Uno: Gira 2027", ENERO)], 3)
    r1 = _actualizar(conn, venue, settings, only="full")
    (evento,) = r1.nuevos
    assert _hora(conn, evento.id) == (ENERO, True)

    DATOS["falsa_oficial"] = ([], 5)  # respondió bien, pero ya no lo lista
    DATOS["falsa_oficial_b"] = (
        [_item("falsa_oficial_b", "b1", "Banda Uno: Gira 2027", ENERO.replace(hour=22))], 3
    )
    r2 = _actualizar(conn, venue, settings, only="full", ahora=AHORA + timedelta(days=1))
    assert {f.fuente: f.estado for f in r2.fuentes}["falsa_oficial"] == "sin_eventos_venue"
    assert _hora(conn, evento.id) == (ENERO.replace(hour=22), True)
    assert [c.cambio.campo for c in r2.cambios] == ["fecha_hora_inicio"]  # a las 22:00

    DATOS["falsa_oficial"] = AssertionError("omitida: no debía ejecutarse")
    notifs_antes = db.contar(conn)["notifications"]
    r3 = _actualizar(
        conn, venue, _con(settings, fuentes_omitidas="falsa_oficial"), only="full",
        ahora=AHORA + timedelta(days=2),
    )
    return evento.id, r3, notifs_antes


def test_omitida_que_ya_no_listaba_el_evento_no_revive_su_fila_vieja(conn, venue_falso, settings):
    eid, r3, notifs_antes = _tres_corridas(conn, venue_falso, settings)
    assert _hora(conn, eid) == (ENERO.replace(hour=22), True)  # sigue a las 22:00
    assert r3.cambios == [] and r3.nuevos == [] and r3.no_listados == []
    assert r3.notificaciones_creadas == 0
    assert db.contar(conn)["notifications"] == notifs_antes
    assert not r3.hay_fallas
    # y una cuarta corrida con A omitida tampoco alterna
    r4 = _actualizar(
        conn, venue_falso, _con(settings, fuentes_omitidas="falsa_oficial"), only="full",
        ahora=AHORA + timedelta(days=3),
    )
    assert r4.cambios == [] and _hora(conn, eid) == (ENERO.replace(hour=22), True)


def test_sin_referencia_la_fila_vieja_reviviria(conn, venue_falso, settings, monkeypatch):
    """Contraste: sin usar `referencia` (comportamiento anterior) el evento vuelve a las 21:00."""
    monkeypatch.setattr(pipeline.db, "referencias_por_fuente", lambda conn, estados: {})
    eid, r3, _ = _tres_corridas(conn, venue_falso, settings)
    assert _hora(conn, eid) == (ENERO, True)
    assert r3.cambios


def test_caida_que_ya_no_listaba_el_evento_tampoco_revive(conn, venue_falso, settings):
    """Lo mismo vale para una fuente que en la tercera corrida da error en vez de omitirse."""
    _todas_responden_sin_eventos()
    DATOS["falsa_oficial"] = ([_item("falsa_oficial", "a1", "Banda Uno: Gira 2027", ENERO)], 5)
    DATOS["falsa_oficial_b"] = ([_item("falsa_oficial_b", "b1", "Banda Uno: Gira 2027", ENERO)], 3)
    (evento,) = _actualizar(conn, venue_falso, settings, only="full").nuevos
    DATOS["falsa_oficial"] = ([], 5)
    DATOS["falsa_oficial_b"] = (
        [_item("falsa_oficial_b", "b1", "Banda Uno: Gira 2027", ENERO.replace(hour=22))], 3
    )
    _actualizar(conn, venue_falso, settings, only="full", ahora=AHORA + timedelta(days=1))
    DATOS["falsa_oficial"] = RuntimeError("timeout")
    r3 = _actualizar(conn, venue_falso, settings, only="full", ahora=AHORA + timedelta(days=2))
    assert r3.hay_fallas and r3.cambios == []
    assert _hora(conn, evento.id) == (ENERO.replace(hour=22), True)


def test_referencia_guardada_es_el_ahora_exacto(conn, venue_falso, settings):
    """Corrida 1 lista el evento; corrida 2 con la fuente omitida: la fila sigue vigente
    (igualdad exacta entre la referencia guardada y leída y el sello de la fila)."""
    from datetime import timezone

    from notificador import changes

    _todas_responden_sin_eventos()
    DATOS["falsa_oficial"] = ([_item("falsa_oficial", "a1", "Banda Uno: Gira 2027", ENERO)], 5)
    # un `ahora` con microsegundos y en otra zona horaria: el ida y vuelta debe ser exacto
    ahora1 = datetime(2026, 12, 12, 5, 0, 0, 987654, tzinfo=timezone.utc)
    (evento,) = _actualizar(conn, venue_falso, settings, only="full", ahora=ahora1).nuevos

    res = db.ultimo_run(conn, "full")["resultado"]
    assert res["referencia"] == db.texto_de_fecha(ahora1)
    (fila,) = db.fuentes_de(conn, evento.id)
    refs = db.referencias_por_fuente(conn, pipeline.ESTADOS_RESPONDIO)
    assert refs["falsa_oficial"] == fila.visto_por_ultima_vez == ahora1

    DATOS["falsa_oficial"] = AssertionError("omitida: no debía ejecutarse")
    _, _, ultimo_ok = pipeline._correr_full(
        conn, venue_falso, FakeHttp(), ahora1 + timedelta(hours=5), {"falsa_oficial"}
    )
    assert ultimo_ok["falsa_oficial"] == ahora1
    vigentes = changes.filas_vigentes(conn, evento.id, venue_falso, ultimo_ok)
    assert [(f.fuente, f.id_externo) for f in vigentes] == [("falsa_oficial", "a1")]
    conn.rollback()

    r2 = _actualizar(
        conn, venue_falso, _con(settings, fuentes_omitidas="falsa_oficial"), only="full",
        ahora=ahora1 + timedelta(hours=5),
    )
    assert r2.cambios == [] and r2.no_listados == []
    assert _hora(conn, evento.id) == (ENERO, True)
    # la corrida con la fuente omitida no cambia su referencia (no respondió)
    refs = db.referencias_por_fuente(conn, pipeline.ESTADOS_RESPONDIO)
    assert refs["falsa_oficial"] == ahora1
    assert refs["falsa_oficial_b"] == ahora1 + timedelta(hours=5)


def test_corridas_viejas_sin_referencia_se_ignoran(conn, venue_falso, settings):
    _todas_responden_sin_eventos()
    DATOS["falsa_oficial"] = ([_item("falsa_oficial", "a1", "Banda Uno: Gira 2027", ENERO)], 5)
    (evento,) = _actualizar(conn, venue_falso, settings, only="full").nuevos
    # simula una base de antes del arreglo: la corrida no guardó `referencia`
    rid = db.ultimo_run(conn, "full")["id"]
    res = db.ultimo_run(conn, "full")["resultado"]
    del res["referencia"]
    conn.execute("UPDATE runs SET resultado = ? WHERE id = ?", (json.dumps(res), rid))
    conn.commit()
    DATOS["falsa_oficial"] = AssertionError("omitida: no debía ejecutarse")
    r2 = _actualizar(
        conn, venue_falso, _con(settings, fuentes_omitidas="falsa_oficial"), only="full",
        ahora=AHORA + timedelta(hours=1),
    )
    # queda el comportamiento anterior: la fila sigue vigente por su último visto
    assert r2.cambios == [] and r2.no_listados == []
    assert _hora(conn, evento.id) == (ENERO, True)


# ------------------------------------------------------------------ FUENTES_OMITIDAS: normalización y aviso


def test_omitidas_en_mayusculas_y_con_punto_y_coma(conn, venue_falso, settings):
    DATOS["falsa_oficial"] = AssertionError("no debía ejecutarse")
    DATOS["falsa_rota"] = AssertionError("no debía ejecutarse")
    r = _actualizar(conn, venue_falso, _con(settings, fuentes_omitidas=" Falsa_Oficial;FALSA_ROTA "),
                    only="full")
    estados = {f.fuente: (f.estado, f.detalle) for f in r.fuentes}
    assert estados["falsa_oficial"] == ("deshabilitada", pipeline.DETALLE_OMITIDA)
    assert estados["falsa_rota"] == ("deshabilitada", pipeline.DETALLE_OMITIDA)
    assert r.avisos == []


def test_omitidas_desconocidas_generan_aviso(conn, venue_falso, settings):
    r = _actualizar(
        conn, venue_falso, _con(settings, fuentes_omitidas="falsa_oficial,all_access;Espn"),
        only="full",
    )
    assert len(r.avisos) == 1
    aviso = r.avisos[0]
    assert "FUENTES_OMITIDAS" in aviso and "venues.yaml" in aviso
    assert "all_access" in aviso and "espn" in aviso and "falsa_oficial" not in aviso
    # la conocida igual se omitió
    assert {f.fuente: f.detalle for f in r.fuentes}["falsa_oficial"] == pipeline.DETALLE_OMITIDA


def test_omitidas_desconocidas_avisan_aunque_no_toque_ninguna_corrida(conn, venue_falso, settings):
    _actualizar(conn, venue_falso, settings)
    r = _sin_corridas(conn, venue_falso, _con(settings, fuentes_omitidas="no_existe"))
    assert r.avisos and "no_existe" in r.avisos[0]


# ------------------------------------------------------------------ Telegram: error visible y reintento


def test_telegram_error_en_el_resumen(conn, venue_falso, settings):
    _cargar_basico()
    r = _actualizar(conn, venue_falso, settings, only="full", telegram=TelegramFalso(falla=True))
    assert r.telegram.startswith("error") and r.telegram_error


def test_telegram_sin_error_en_el_resumen(conn, venue_falso, settings):
    _cargar_basico()
    r = _actualizar(conn, venue_falso, settings, only="full", telegram=TelegramFalso())
    assert r.telegram.startswith("enviado") and not r.telegram_error
    r = _actualizar(conn, venue_falso, settings, only="full", telegram=None,
                    ahora=AHORA + timedelta(hours=1))
    assert not r.telegram_error


def test_diferido_y_dry_run_no_marcan_telegram_error(conn, venue_falso, settings):
    _cargar_basico()
    tg = TelegramFalso(falla=True)
    assert not _actualizar(conn, venue_falso, settings, dry_run=True, telegram=tg).telegram_error
    r = _actualizar(conn, venue_falso, _con(settings, telegram_diferir=True), telegram=tg)
    assert not r.telegram_error


def _corridas_hechas(conn, venue, cuando=AHORA):
    """Registra corridas full y watch cerradas para que `update` sin --force no corra nada."""
    db.upsert_venue(conn, venue)
    for tipo in ("full", "watch"):
        rid = db.iniciar_run(conn, tipo, cuando)
        db.cerrar_run(conn, rid, cuando, {"fuentes": {}})
    conn.commit()


def _notif(conn, clave, creada, estado):
    nid = db.crear_notificacion(conn, event_id=None, tipo="alta", clave=clave,
                                mensaje=f"Mensaje {clave}", ahora=creada)
    db.marcar_notificacion(conn, nid, estado)
    conn.commit()
    return nid


def _estado(conn, nid):
    return conn.execute("SELECT telegram_estado FROM notifications WHERE id = ?", (nid,)).fetchone()[0]


def test_reintenta_errores_de_los_ultimos_15_dias(conn, venue_falso, settings):
    _corridas_hechas(conn, venue_falso)
    ahora = AHORA + timedelta(hours=2)
    viejo = _notif(conn, "viejo", ahora - timedelta(days=15, minutes=1), "error")
    limite = _notif(conn, "limite", ahora - timedelta(days=15), "error")
    reciente = _notif(conn, "reciente", ahora - timedelta(hours=20), "error")
    pendiente = _notif(conn, "pendiente", ahora - timedelta(days=9), "pendiente")
    enviada = _notif(conn, "enviada", ahora - timedelta(hours=1), "enviado")
    tg = TelegramFalso()
    r = _sin_corridas(conn, venue_falso, settings, telegram=tg)
    assert r.telegram == "enviado: 3 notificaciones en 1 mensajes" and not r.telegram_error
    (texto,) = tg.enviados
    assert "Mensaje limite" in texto and "Mensaje reciente" in texto and "Mensaje pendiente" in texto
    assert "Mensaje viejo" not in texto and "Mensaje enviada" not in texto
    assert [_estado(conn, n) for n in (viejo, limite, reciente, pendiente, enviada)] == [
        "error", "enviado", "enviado", "enviado", "enviado"
    ]


def test_reintento_que_vuelve_a_fallar_queda_en_error_y_se_informa(conn, venue_falso, settings):
    _corridas_hechas(conn, venue_falso)
    nid = _notif(conn, "x", AHORA, "error")
    r = _sin_corridas(conn, venue_falso, settings, telegram=TelegramFalso(falla=True))
    assert r.telegram.startswith("error:") and r.telegram_error
    assert "SECRETO" not in r.telegram
    assert _estado(conn, nid) == "error"


def test_sin_cliente_los_errores_no_se_tocan(conn, venue_falso, settings):
    _corridas_hechas(conn, venue_falso)
    error = _notif(conn, "error", AHORA, "error")
    pendiente = _notif(conn, "pendiente", AHORA, "pendiente")
    r = _sin_corridas(conn, venue_falso, settings, telegram=None)
    assert r.telegram == "no configurado" and not r.telegram_error
    assert _estado(conn, error) == "error"
    assert _estado(conn, pendiente) == "omitido"
    # cuando vuelve a haber cliente, el error se reintenta
    tg = TelegramFalso()
    r2 = _sin_corridas(conn, venue_falso, settings, telegram=tg)
    assert r2.telegram.startswith("enviado: 1 ") and _estado(conn, error) == "enviado"


def test_sin_cliente_y_solo_errores_no_hay_nada_que_despachar(conn, venue_falso, settings):
    _corridas_hechas(conn, venue_falso)
    nid = _notif(conn, "error", AHORA, "error")
    r = _sin_corridas(conn, venue_falso, settings, telegram=None)
    assert r.telegram == "sin notificaciones pendientes"
    assert _estado(conn, nid) == "error"


def test_corrida_full_tambien_reintenta_errores(conn, venue_falso, settings):
    _cargar_basico()
    _actualizar(conn, venue_falso, settings, only="full", telegram=TelegramFalso(falla=True))
    assert _estados_notificaciones(conn) == {"error"}
    tg = TelegramFalso()
    r = _actualizar(conn, venue_falso, settings, only="full", telegram=tg,
                    ahora=AHORA + timedelta(days=1))
    assert r.telegram == "enviado: 2 notificaciones en 1 mensajes" and not r.telegram_error
    assert _estados_notificaciones(conn) == {"enviado"}
