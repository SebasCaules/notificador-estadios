"""Gate de punta a punta (archivo reservado al orquestador).

Corre el pipeline completo sobre los fixtures reales capturados el 2026-12-12 y lo
compara con la lista de control de eventos anunciados en el estadio a esa fecha.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from conftest import AHORA, TZ, FakeHttp, leer_fixture
from notificador import db

# (tipo, fecha local, hora "HH:MM" o None si está a confirmar, texto que debe aparecer en el título)
LISTA_DE_CONTROL = [
    ("partido", date(2027, 1, 19), None, "inter miami"),
    ("recital", date(2027, 2, 5), "21:00", "karol g"),
    ("recital", date(2027, 2, 25), "20:00", "foo fighters"),
    ("recital", date(2027, 3, 23), None, "u2"),
    ("recital", date(2027, 3, 25), None, "u2"),
    ("recital", date(2027, 3, 27), None, "u2"),
    ("recital", date(2027, 3, 29), "19:30", "u2"),
    ("recital", date(2027, 6, 5), None, "milo j"),
]


def _settings(tmp_path: Path):
    from notificador.config import Settings

    return Settings(
        _env_file=None,
        db_path=tmp_path / "e2e.db",
        http_cache_dir=tmp_path / "cache",
        telegram_bot_token=None,
        telegram_chat_id=None,
        news_enabled=True,  # el gate prueba la vigilancia de noticias aunque el entorno la apague
        fuentes_omitidas="",  # ídem: el gate corre todas las fuentes
        telegram_diferir=False,
    )


def _correr(conn, venue, tmp_path, http=None, ahora=AHORA, **kw):
    from notificador import pipeline

    return pipeline.actualizar(
        settings=_settings(tmp_path),
        venue=venue,
        http=http or FakeHttp(),
        ahora=ahora,
        force=True,
        conn=conn,
        **kw,
    )


def _futuros(conn, venue, desde=AHORA):
    return db.listar_eventos(conn, venue_id=venue.id, desde=desde)


def _resumen(eventos):
    return sorted(
        (
            e.tipo,
            e.fecha_hora_inicio.astimezone(TZ).date(),
            e.fecha_hora_inicio.astimezone(TZ).strftime("%H:%M") if e.hora_confirmada else None,
            e.titulo.lower(),
        )
        for e in eventos
    )


def test_lista_de_control(conn, venue, tmp_path):
    r = _correr(conn, venue, tmp_path, only="full")
    eventos = _futuros(conn, venue)
    obtenido = _resumen(eventos)
    assert len(obtenido) == len(LISTA_DE_CONTROL), "\n".join(map(str, obtenido))
    for (tipo, dia, hora, texto), (t2, d2, h2, titulo) in zip(sorted(LISTA_DE_CONTROL), obtenido):
        assert (tipo, dia, hora) == (t2, d2, h2), f"esperado {(tipo, dia, hora, texto)}; obtenido {(t2, d2, h2, titulo)}"
        assert texto in titulo, f"el título {titulo!r} no contiene {texto!r}"
    assert all(e.confianza == "oficial" for e in eventos)
    assert all(e.estado == "confirmado" for e in eventos)
    assert len(r.nuevos) == 8 and r.cambios == []
    assert r.corridas == ["full"]
    # una notificación de alta por evento y un registro de alta en el historial
    assert db.contar(conn)["notifications"] == 8
    assert all(any(c.campo == "alta" for c in db.cambios_de(conn, e.id)) for e in eventos)
    # el evento de Foo Fighters reúne a las cuatro fuentes que lo listan
    ff = next(e for e in eventos if "foo fighters" in e.titulo.lower())
    assert {f.fuente for f in db.fuentes_de(conn, ff.id)} >= {"allaccess", "livenation", "df_entertainment", "indiehoy"}
    assert ff.url_entradas and "allaccess" in ff.url_entradas


def test_estado_de_cada_fuente(conn, venue, tmp_path):
    r = _correr(conn, venue, tmp_path, only="full")
    estados = {f.fuente: f.estado for f in r.fuentes}
    for nombre in ("allaccess", "livenation", "df_entertainment", "daleplay", "indiehoy", "espn"):
        assert estados[nombre] == "ok", estados
    assert estados["thesportsdb"] == "sin_eventos_venue", estados
    assert estados["api_football"] == "deshabilitada", estados
    assert not r.hay_fallas


def test_segunda_corrida_no_duplica(conn, venue, tmp_path):
    _correr(conn, venue, tmp_path, only="full")
    antes = db.contar(conn)
    r2 = _correr(conn, venue, tmp_path, only="full")
    despues = db.contar(conn)
    for tabla in ("events", "event_sources", "event_changes", "news_items", "notifications"):
        assert antes[tabla] == despues[tabla], f"{tabla}: {antes[tabla]} -> {despues[tabla]}"
    assert r2.nuevos == [] and r2.cambios == []


def test_dry_run_no_escribe(conn, venue, tmp_path):
    r = _correr(conn, venue, tmp_path, only="full", dry_run=True)
    assert len(r.nuevos) == 8 and r.dry_run
    assert db.contar(conn)["events"] == 0
    assert db.contar(conn)["runs"] == 0


def test_reprogramacion_por_fuente_oficial(conn, venue, tmp_path):
    _correr(conn, venue, tmp_path, only="full")
    notifs_antes = db.contar(conn)["notifications"]
    # AllAccess (la fuente oficial de mayor prioridad) mueve Foo Fighters del 25/02 al 26/02.
    html = leer_fixture("allaccess/event_foo-fighters.html")
    assert "2027-02-25T23:00:00Z" in html
    html = html.replace("2027-02-25T23:00:00Z", "2027-02-26T23:00:00Z").replace(
        "25/02/2027 20:00", "26/02/2027 20:00"
    )
    http = FakeHttp({r"https://www\.allaccess\.com\.ar/event/foo-fighters": html})
    r = _correr(conn, venue, tmp_path, http=http, only="full", ahora=AHORA + timedelta(hours=1))
    ff = [e for e in _futuros(conn, venue) if "foo fighters" in e.titulo.lower()]
    assert len(ff) == 1, "la reprogramación no debe crear un evento nuevo"
    assert ff[0].estado == "reprogramado"
    assert ff[0].fecha_hora_inicio.astimezone(TZ).strftime("%Y-%m-%d %H:%M") == "2027-02-26 20:00"
    assert len(_futuros(conn, venue)) == 8
    assert [c.cambio.campo for c in r.cambios] == ["fecha_hora_inicio"]
    assert r.cambios[0].cambio.fuente == "allaccess"
    assert db.contar(conn)["notifications"] == notifs_antes + 1


def test_fuente_rota_se_reporta_y_no_corta(conn, venue, tmp_path):
    http = FakeHttp({r"https://daleplay\.la/live-shows/live/": "<html><body>rediseño</body></html>"})
    r = _correr(conn, venue, tmp_path, http=http, only="full")
    estados = {f.fuente: f.estado for f in r.fuentes}
    assert estados["daleplay"] in ("vacia", "error")
    assert estados["allaccess"] == "ok"
    assert r.hay_fallas
    assert len(_futuros(conn, venue)) == 8  # Karol G sigue llegando por AllAccess


# --------------------------------------------------------------------- vigilancia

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


def _pronostico_tormenta(url: str) -> str:
    """Pronóstico sintético con tormenta para las fechas que pide la URL (formato real de Open-Meteo)."""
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


def test_watch_marca_posible_cambio_y_riesgo(conn, venue, tmp_path):
    _correr(conn, venue, tmp_path, only="full")
    cinco_dias_antes = datetime(2027, 2, 20, 10, 0, tzinfo=TZ)  # Foo Fighters es el 25/02
    http = FakeHttp(
        {
            r"https://news\.google\.com/rss/search\?.+": RSS_SINTETICO,
            r"https://api\.open-meteo\.com/v1/forecast\?.+": _pronostico_tormenta,
        }
    )
    r = _correr(conn, venue, tmp_path, http=http, only="watch", ahora=cinco_dias_antes)
    assert r.corridas == ["watch"]
    assert r.vigilados_noticias == 1 and r.vigilados_clima == 1  # solo Foo Fighters entra en ventana
    ff = next(e for e in db.listar_eventos(conn, venue_id=venue.id, desde=cinco_dias_antes) if "foo fighters" in e.titulo.lower())
    assert ff.estado == "posible_cambio"
    assert ff.fecha_hora_inicio.astimezone(TZ).strftime("%Y-%m-%d %H:%M") == "2027-02-25 20:00", "una noticia nunca cambia la fecha"
    assert ff.riesgo_climatico and "tormenta" in ff.riesgo_climatico.lower()
    noticias = db.noticias_de(conn, ff.id)
    assert [n.guid for n in noticias] == ["SINTETICO-1"]
    assert {"suspendido", "tormenta", "nueva fecha"} <= set(noticias[0].keywords_detectadas)
    assert len(r.posibles_cambios) == 1 and len(r.riesgos) == 1

    # segunda vigilancia: ni noticias ni notificaciones repetidas
    antes = db.contar(conn)
    r2 = _correr(conn, venue, tmp_path, http=http, only="watch", ahora=cinco_dias_antes + timedelta(hours=1))
    despues = db.contar(conn)
    assert antes["news_items"] == despues["news_items"]
    assert antes["notifications"] == despues["notifications"]
    assert r2.posibles_cambios == [] and r2.riesgos == []


def test_watch_sin_eventos_proximos_no_pide_nada(conn, venue, tmp_path):
    _correr(conn, venue, tmp_path, only="full")
    http = FakeHttp()
    r = _correr(conn, venue, tmp_path, http=http, only="watch")
    assert r.vigilados_noticias == 0 and r.vigilados_clima == 0
    assert http.pedidos == []
