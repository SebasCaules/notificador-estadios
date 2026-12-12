"""Tests de la CLI (`cli.py`) y de la salida en consola (`outputs/console.py`).

- La base es temporal (variable de entorno `DB_PATH`) y se llena con los eventos reales
  de la lista de control (fixtures del 2026-12-12).
- `update` se prueba con un módulo `notificador.pipeline` falso inyectado en
  `sys.modules` (el real lo escribe otra unidad) y un `HttpClient` falso.
- Nada sale a la red.
"""

from __future__ import annotations

import sys
import types
from datetime import datetime, timedelta

import pytest
from rich.console import Console
from typer.testing import CliRunner

from conftest import AHORA, RAIZ, TZ
from notificador import cli, db, fechas
from notificador.models import (
    CambioDetalle,
    Event,
    EventChange,
    NewsItem,
    NoticiaDetalle,
    RawItem,
    RiesgoClima,
    RiesgoDetalle,
    RunResumen,
    SourceResult,
)
from notificador.outputs import console as salida

runner = CliRunner()
ENV = {"COLUMNS": "220", "TERM": "dumb", "NO_COLOR": "1"}

# Titular y link reales de tests/fixtures/google_news/rss_foo_fighters.xml
TITULAR_REAL = (
    "Foo Fighters anuncia pausa tras gira y confirma show en Buenos Aires"
)
LINK_REAL = (
    "https://news.google.com/rss/articles/CBMitgFBVV95cUxNUEkxcU1qOWw4NTRFcEZCZTFuZEQ0c3hpWl8wZ05PZVBFTWJnS0ZabEtJWmFwZlBxLXpKbGc2bG1ER2R5M3Q0WENkWWlZbTJxZ25CYS1pSU9USEwzek04eGVzcWZJS282S1V6ZkFRSjBDXzQyejUxUEZjbnIta0Y4OVNyUnNmbVdzMXUwaW9kRTVoM0FHSjlpam1tUFV2dWdGaUE3bUhRUFJSaW9mamtjcEtQT0pYd9IBrgFBVV95cUxPSnFhcTJyM21FSzZpQ2xzVWNPMzJVQlI2T2gyN2VhNTBwS3ZFd1IxVXUzTWlVZnRqOHVPYlZIN1pubTZIQ3Jyc29tZ3N3WllwYXQwazNSemJKWDlIemVRbjVUNzZCUmdVcTcyX25QR1RKdzdzdlU2UGJ1QTdTZV8xLWYxZ3lGMXN1U2dGVmZSVjgwdWhRZGdJc054bGgzX0dremxNYnR0RGJ0YTJ0Rnc?oc=5"
)

# (tipo, título, participantes, inicio local, hora_confirmada, url_entradas)
EVENTOS_CONTROL = [
    ("partido", "River Plate vs Inter Miami CF", ["River Plate", "Inter Miami CF"],
     datetime(2027, 1, 19, 0, 0, tzinfo=TZ), False, None),
    ("recital", "Karol G - Viajando Por El Mundo Tropitour", ["Karol G"],
     datetime(2027, 2, 5, 21, 0, tzinfo=TZ), True, "https://www.allaccess.com.ar/event/karol-g"),
    ("recital", "Foo Fighters: TAKE COVER TOUR 2027", ["Foo Fighters"],
     datetime(2027, 2, 25, 20, 0, tzinfo=TZ), True, "https://www.allaccess.com.ar/event/foo-fighters"),
    ("recital", "U2: The Greatest Show On Earth World Tour", ["U2"],
     datetime(2027, 3, 23, 0, 0, tzinfo=TZ), False, None),
    ("recital", "U2: The Greatest Show On Earth World Tour", ["U2"],
     datetime(2027, 3, 25, 0, 0, tzinfo=TZ), False, None),
    ("recital", "U2: The Greatest Show On Earth World Tour", ["U2"],
     datetime(2027, 3, 27, 0, 0, tzinfo=TZ), False, None),
    ("recital", "U2: The Greatest Show On Earth World Tour", ["U2"],
     datetime(2027, 3, 29, 19, 30, tzinfo=TZ), True, "https://www.allaccess.com.ar/event/u2"),
    ("recital", "Milo J", ["Milo J"],
     datetime(2027, 6, 5, 0, 0, tzinfo=TZ), False, "https://www.allaccess.com.ar/event/milo-j-5-de-junio"),
]


# ------------------------------------------------------------------ fixtures


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    """Base temporal por DB_PATH, venues.yaml real, sin Telegram y "ahora" fijo."""
    monkeypatch.chdir(tmp_path)  # para que no se lea un .env del proyecto
    ruta_db = tmp_path / "datos" / "cli.db"
    monkeypatch.setenv("DB_PATH", str(ruta_db))
    monkeypatch.setenv("VENUES_PATH", str(RAIZ / "venues.yaml"))
    monkeypatch.setenv("HTTP_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    # Que las variables del modo combinado exportadas en la terminal no cambien los tests.
    for variable in ("FUENTES_OMITIDAS", "TELEGRAM_DIFERIR", "NEWS_ENABLED"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(fechas, "ahora_local", lambda: AHORA)
    return ruta_db


def _conectar(ruta_db):
    return db.conectar(ruta_db)


def _poblar(ruta_db, venue) -> dict[str, int]:
    """Carga los 8 eventos de la lista de control, con fuentes, historial y una noticia."""
    conn = _conectar(ruta_db)
    db.upsert_venue(conn, venue)
    ids: dict[str, int] = {}
    creado = AHORA - timedelta(days=10)
    for tipo, titulo, participantes, inicio, hora_ok, entradas in EVENTOS_CONTROL:
        eid = db.insertar_evento(
            conn,
            venue_id=venue.id,
            tipo=tipo,
            titulo=titulo,
            artistas_o_equipos=participantes,
            fecha_hora_inicio=inicio,
            hora_confirmada=hora_ok,
            estado="confirmado",
            confianza="oficial",
            url_entradas=entradas,
            ahora=creado,
        )
        ids[f"{titulo}|{inicio.date()}"] = eid
        db.registrar_cambio(conn, eid, "alta", None, f"{titulo} — {fechas.iso(inicio)}", "allaccess", creado)

    ff = ids["Foo Fighters: TAKE COVER TOUR 2027|2027-02-25"]
    # Dos fuentes reales de Foo Fighters: AllAccess (con hora) y Live Nation (sin hora).
    db.upsert_fuente(
        conn, ff,
        RawItem(fuente="allaccess", id_externo="1234:5678", venue_id=venue.id, tipo="recital",
                titulo="Foo Fighters: TAKE COVER TOUR 2027", participantes=["Foo Fighters"],
                inicio=datetime(2027, 2, 25, 20, 0, tzinfo=TZ), hora_confirmada=True,
                url="https://www.allaccess.com.ar/event/foo-fighters"),
        "hash-aa", AHORA,
    )
    db.upsert_fuente(
        conn, ff,
        RawItem(fuente="livenation", id_externo="9999", venue_id=venue.id, tipo="recital",
                titulo="Foo Fighters", participantes=["Foo Fighters"],
                inicio=datetime(2027, 2, 25, 0, 0, tzinfo=TZ), hora_confirmada=False,
                url="https://www.livenation.lat/event/foo-fighters"),
        "hash-ln", AHORA,
    )
    # Un cambio reciente (hace 1 día) y uno viejo (hace 10 días, el alta).
    db.registrar_cambio(
        conn, ff, "hora", "2027-02-25T00:00:00-03:00", "2027-02-25T20:00:00-03:00",
        "allaccess", AHORA - timedelta(days=1),
    )
    db.insertar_noticia(
        conn,
        NewsItem(event_id=ff, guid="CBMitgFBVV95", titulo=TITULAR_REAL, url=LINK_REAL,
                 medio="Novedades del Sur", publicado_en=AHORA - timedelta(hours=5),
                 keywords_detectadas=["confirma"], visto_en=AHORA),
    )
    conn.commit()
    conn.close()
    return ids


def _evento(id_=1, titulo="Foo Fighters: TAKE COVER TOUR 2027", inicio=None, hora_ok=True, **kw) -> Event:
    inicio = inicio or datetime(2027, 2, 25, 20, 0, tzinfo=TZ)
    datos = dict(
        id=id_, venue_id="monumental", tipo="recital", titulo=titulo,
        artistas_o_equipos=["Foo Fighters"], fecha_hora_inicio=inicio, hora_confirmada=hora_ok,
        estado="confirmado", confianza="oficial", creado_en=AHORA, actualizado_en=AHORA,
    )
    datos.update(kw)
    return Event(**datos)


def _consola_grabada() -> Console:
    return Console(record=True, width=220, color_system=None, force_terminal=False)


# ------------------------------------------------------------------ ayuda y contrato


def test_ayuda_lista_los_comandos():
    r = runner.invoke(cli.app, ["--help"], env=ENV)
    assert r.exit_code == 0, r.output
    for comando in ("update", "list", "show", "changes", "sources", "export-ics", "notify-test"):
        assert comando in r.output


def test_ayuda_de_update_tiene_las_opciones():
    r = runner.invoke(cli.app, ["update", "--help"], env=ENV)
    assert r.exit_code == 0, r.output
    for opcion in ("--force", "--only", "--dry-run", "--strict", "--no-cache", "--news-days"):
        assert opcion in r.output


# ------------------------------------------------------------------ list


def test_list_por_defecto_90_dias(entorno, venue):
    _poblar(entorno, venue)
    r = runner.invoke(cli.app, ["list"], env=ENV)
    assert r.exit_code == 0, r.output
    # 12/12/2026 + 90 días = 12/03/2027: entran Inter Miami, Karol G y Foo Fighters.
    assert "River Plate vs Inter Miami CF" in r.output
    assert "Karol G" in r.output
    assert "Foo Fighters" in r.output
    assert "U2" not in r.output and "Milo J" not in r.output
    assert "vie 05/02/2027" in r.output and "21:00" in r.output
    assert "mar 19/01/2027" in r.output and "a confirmar" in r.output
    assert "Eventos (3)" in r.output


def test_list_un_anio_muestra_la_lista_de_control(entorno, venue):
    _poblar(entorno, venue)
    r = runner.invoke(cli.app, ["list", "--days", "365"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "Eventos (8)" in r.output
    for dia in ("mar 23/03/2027", "jue 25/03/2027", "sáb 27/03/2027", "lun 29/03/2027", "sáb 05/06/2027"):
        assert dia in r.output
    assert "19:30" in r.output
    assert "oficial" in r.output and "confirmado" in r.output


def test_list_filtra_por_tipo(entorno, venue):
    _poblar(entorno, venue)
    r = runner.invoke(cli.app, ["list", "--days", "365", "--tipo", "partido"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "Inter Miami" in r.output and "Eventos (1)" in r.output
    assert "Karol G" not in r.output
    r = runner.invoke(cli.app, ["list", "--days", "365", "--tipo", "recital"], env=ENV)
    assert "Eventos (7)" in r.output and "Inter Miami" not in r.output


def test_list_tipo_invalido(entorno):
    r = runner.invoke(cli.app, ["list", "--tipo", "teatro"], env=ENV)
    assert r.exit_code == 2


def test_list_incluye_evento_de_hoy_sin_hora(entorno, venue):
    """Un evento de hoy sin hora se guarda a las 00:00 (antes de "ahora"): igual se lista."""
    conn = _conectar(entorno)
    db.upsert_venue(conn, venue)
    db.insertar_evento(
        conn, venue_id=venue.id, tipo="partido", titulo="River Plate vs Boca Juniors",
        artistas_o_equipos=["River Plate", "Boca Juniors"],
        fecha_hora_inicio=datetime(2026, 12, 12, 0, 0, tzinfo=TZ), hora_confirmada=False,
        estado="confirmado", confianza="oficial", url_entradas=None, ahora=AHORA,
    )
    db.insertar_evento(
        conn, venue_id=venue.id, tipo="recital", titulo="Evento de ayer",
        artistas_o_equipos=[], fecha_hora_inicio=datetime(2026, 12, 11, 21, 0, tzinfo=TZ),
        hora_confirmada=True, estado="finalizado", confianza="oficial", url_entradas=None, ahora=AHORA,
    )
    conn.commit()
    conn.close()
    r = runner.invoke(cli.app, ["list"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "River Plate vs Boca Juniors" in r.output and "sáb 12/12/2026" in r.output
    assert "Evento de ayer" not in r.output


def test_list_base_vacia(entorno):
    r = runner.invoke(cli.app, ["list"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "No hay eventos" in r.output
    assert "notificador update" in r.output


def test_list_muestra_estado_y_riesgo(entorno, venue):
    ids = _poblar(entorno, venue)
    conn = _conectar(entorno)
    ff = ids["Foo Fighters: TAKE COVER TOUR 2027|2027-02-25"]
    db.actualizar_evento(conn, ff, AHORA, estado="posible_cambio",
                         riesgo_climatico="prob. lluvia 90 %, 12 mm, ráfagas 72 km/h, tormenta")
    conn.commit()
    conn.close()
    r = runner.invoke(cli.app, ["list"], env=ENV)
    assert "posible cambio" in r.output
    assert "tormenta" in r.output


# ------------------------------------------------------------------ show


def test_show_detalle_completo(entorno, venue):
    ids = _poblar(entorno, venue)
    ff = ids["Foo Fighters: TAKE COVER TOUR 2027|2027-02-25"]
    r = runner.invoke(cli.app, ["show", str(ff)], env=ENV)
    assert r.exit_code == 0, r.output
    out = r.output
    assert f"#{ff} Foo Fighters: TAKE COVER TOUR 2027" in out
    assert "jue 25/02/2027" in out and "20:00" in out
    assert "https://www.allaccess.com.ar/event/foo-fighters" in out
    # fuentes, con la fecha que reportó cada una
    assert "allaccess" in out and "livenation" in out
    assert "jue 25/02/2027 20:00" in out
    assert "jue 25/02/2027 (hora a confirmar)" in out
    # historial: alta y cambio de hora con fechas legibles
    assert "alta" in out and "hora" in out
    assert "2027-02-25T" not in out  # las fechas ISO se muestran legibles
    # noticia con su link completo
    assert TITULAR_REAL in out
    assert "Novedades del Sur" in out
    assert LINK_REAL in out.replace("\n", "").replace(" ", "").replace("│", "")


def test_show_evento_sin_fuentes_ni_noticias(entorno, venue):
    ids = _poblar(entorno, venue)
    milo = ids["Milo J|2027-06-05"]
    r = runner.invoke(cli.app, ["show", str(milo)], env=ENV)
    assert r.exit_code == 0, r.output
    assert "a confirmar" in r.output
    assert "Ninguna fuente registrada" in r.output
    assert "Sin noticias relevantes" in r.output


def test_show_inexistente(entorno, venue):
    _poblar(entorno, venue)
    r = runner.invoke(cli.app, ["show", "999"], env=ENV)
    assert r.exit_code == 1
    assert "No existe el evento 999" in r.output


# ------------------------------------------------------------------ changes


def test_changes_ultimos_7_dias(entorno, venue):
    _poblar(entorno, venue)
    r = runner.invoke(cli.app, ["changes"], env=ENV)
    assert r.exit_code == 0, r.output
    # solo el cambio de hora (hace 1 día); las altas son de hace 10 días
    assert "Cambios (1)" in r.output
    assert "Foo Fighters" in r.output and "hora" in r.output
    assert "jue 25/02/2027 20:00" in r.output
    assert "Karol G" not in r.output


def test_changes_since_mas_largo(entorno, venue):
    _poblar(entorno, venue)
    r = runner.invoke(cli.app, ["changes", "--since", "2w"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "Cambios (9)" in r.output  # 8 altas + 1 cambio de hora
    assert "Milo J" in r.output


def test_changes_sin_cambios(entorno):
    r = runner.invoke(cli.app, ["changes", "--since", "36h"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "No hay cambios" in r.output


def test_changes_since_invalido(entorno):
    r = runner.invoke(cli.app, ["changes", "--since", "una semana"], env=ENV)
    assert r.exit_code == 2
    assert "--since inválido" in r.output


# ------------------------------------------------------------------ sources


def test_sources_sin_corridas(entorno):
    r = runner.invoke(cli.app, ["sources"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "Última corrida full: nunca" in r.output
    for nombre in ("allaccess", "livenation", "df_entertainment", "daleplay", "indiehoy",
                   "river_oficial", "espn", "thesportsdb", "api_football", "google_news", "open_meteo"):
        assert nombre in r.output
    linea_api = next(linea for linea in r.output.splitlines() if "api_football" in linea)
    assert "deshabilitada" in linea_api


def test_sources_con_ultima_corrida(entorno, venue):
    conn = _conectar(entorno)
    rid = db.iniciar_run(conn, "full", AHORA)
    db.cerrar_run(conn, rid, AHORA + timedelta(seconds=40), {
        "fuentes": {
            "allaccess": {"estado": "ok", "items": 5, "total_parseados": 6, "error": None,
                          "duracion_s": 12.3, "requests": 5},
            "df_entertainment": {"estado": "vacia", "items": 0, "total_parseados": 0, "error": None,
                         "duracion_s": 1.0, "requests": 1},
            "espn": {"estado": "error", "items": 0, "total_parseados": 0,
                     "error": "HttpError: 503 en https://www.espn.com.ar/", "duracion_s": 3.0, "requests": 4},
            "thesportsdb": {"estado": "sin_eventos_venue", "items": 0, "total_parseados": 1,
                            "error": None, "duracion_s": 0.4, "requests": 2},
            "api_football": {"estado": "deshabilitada", "items": 0, "total_parseados": 0,
                             "error": None, "duracion_s": 0.0, "requests": 0},
        },
        "nuevos": 8,
    })
    rid = db.iniciar_run(conn, "watch", AHORA)
    db.cerrar_run(conn, rid, AHORA + timedelta(seconds=5), {
        "fuentes": {"google_news": {"estado": "ok", "items": 0, "total_parseados": 2, "error": None,
                                    "duracion_s": 2.0, "requests": 2}},
    })
    conn.commit()
    conn.close()

    r = runner.invoke(cli.app, ["sources"], env=ENV)
    assert r.exit_code == 0, r.output
    out = r.output
    assert "Última corrida full: 12/12/2026 02:00" in out
    lineas = {n: next(linea for linea in out.splitlines() if linea.strip("│ ").startswith(n))
              for n in ("allaccess", "df_entertainment", "espn", "thesportsdb", "river_oficial", "google_news", "open_meteo")}
    assert " ok " in lineas["allaccess"] and "12.3 s" in lineas["allaccess"]
    assert "vacia" in lineas["df_entertainment"] and "cambió el sitio" in lineas["df_entertainment"]
    assert "error" in lineas["espn"] and "HttpError: 503" in lineas["espn"]
    assert "sin_eventos_venue" in lineas["thesportsdb"]
    assert "sin datos" in lineas["river_oficial"] and "sin corridas" in lineas["river_oficial"]
    assert " ok " in lineas["google_news"]
    assert "sin datos" in lineas["open_meteo"] and "sin corridas" in lineas["open_meteo"]
    # columna «corrida»: cuándo terminó la corrida de cada resultado
    assert "12/12/2026 02:00" in lineas["allaccess"]
    assert "—" in lineas["river_oficial"]


def test_sources_google_news_deshabilitada_por_configuracion(entorno, venue):
    conn = _conectar(entorno)
    rid = db.iniciar_run(conn, "watch", AHORA)
    db.cerrar_run(conn, rid, AHORA + timedelta(seconds=5), {
        "fuentes": {
            "google_news": {"estado": "deshabilitada", "items": 0, "total_parseados": 0,
                            "error": None, "duracion_s": 0.0, "requests": 0},
            "open_meteo": {"estado": "ok", "items": 0, "total_parseados": 3, "error": None,
                           "duracion_s": 1.5, "requests": 3},
        },
        "vigilados_noticias": 0,
    })
    conn.commit()
    conn.close()

    r = runner.invoke(cli.app, ["sources"], env=ENV)
    assert r.exit_code == 0, r.output
    lineas = {n: next(linea for linea in r.output.splitlines() if linea.strip("│ ").startswith(n))
              for n in ("google_news", "open_meteo", "api_football")}
    noticias = lineas["google_news"]
    assert "deshabilitada" in noticias
    assert "deshabilitada por configuración (NEWS_ENABLED=false)" in noticias
    assert "venues.yaml" not in noticias
    celdas = [c.strip() for c in noticias.split("│") if c.strip()]
    assert celdas[2:5] == ["—", "—", "—"]  # ítems, req. y dur.
    assert "3 consulta(s) sin errores" in lineas["open_meteo"]
    assert "deshabilitada en venues.yaml" in lineas["api_football"]  # las de venues.yaml no cambian


def test_sources_fuente_omitida_muestra_su_detalle(entorno, venue):
    conn = _conectar(entorno)
    rid = db.iniciar_run(conn, "full", AHORA)
    db.cerrar_run(conn, rid, AHORA + timedelta(seconds=40), {
        "fuentes": {
            "allaccess": {"estado": "deshabilitada", "items": 0, "total_parseados": 0, "error": None,
                          "detalle": "omitida por configuración (FUENTES_OMITIDAS)",
                          "duracion_s": 0.0, "requests": 0},
            "espn": {"estado": "ok", "items": 3, "total_parseados": 9, "error": None, "detalle": None,
                     "duracion_s": 2.0, "requests": 2},
            # deshabilitada en venues.yaml: manda eso aunque la corrida traiga otro detalle
            "api_football": {"estado": "deshabilitada", "items": 0, "total_parseados": 0, "error": None,
                             "detalle": "omitida por configuración (FUENTES_OMITIDAS)",
                             "duracion_s": 0.0, "requests": 0},
        },
    })
    conn.commit()
    conn.close()

    r = runner.invoke(cli.app, ["sources"], env=ENV)
    assert r.exit_code == 0, r.output
    lineas = {n: next(linea for linea in r.output.splitlines() if linea.strip("│ ").startswith(n))
              for n in ("allaccess", "espn", "api_football")}
    omitida = lineas["allaccess"]
    assert "deshabilitada" in omitida
    assert "omitida por configuración (FUENTES_OMITIDAS)" in omitida
    assert "venues.yaml" not in omitida
    celdas = [c.strip() for c in omitida.split("│") if c.strip()]
    assert celdas[3:6] == ["—", "—", "—"]  # ítems, req. y dur. (tras fuente, confianza, estado)
    assert "trajo eventos del estadio" in lineas["espn"]  # detalle None: texto de siempre
    assert "deshabilitada en venues.yaml" in lineas["api_football"]
    assert "FUENTES_OMITIDAS" not in lineas["api_football"]


def _fuente(estado, **kw):
    return {"estado": estado, "items": kw.pop("items", 0), "total_parseados": kw.pop("total", 0),
            "error": None, "detalle": None, "duracion_s": 1.0, "requests": 1, **kw}


def _corrida(ruta_db, tipo, fin, fuentes):
    conn = _conectar(ruta_db)
    rid = db.iniciar_run(conn, tipo, fin - timedelta(seconds=30))
    db.cerrar_run(conn, rid, fin, {"fuentes": fuentes})
    conn.commit()
    conn.close()


def _habilitadas_en_produccion() -> list[str]:
    from notificador.config import get_venue

    return [f.id for f in get_venue(path=RAIZ / "venues.yaml").fuentes if f.habilitada]


def _lineas(salida_texto, *nombres):
    return {n: next(linea for linea in salida_texto.splitlines() if linea.strip("│ ").startswith(n + " "))
            for n in nombres}


def test_sources_muestra_el_ultimo_resultado_ejecutado_de_cada_fuente(entorno, venue):
    # Mac (día 1): todas responden. GitHub (día 2): allaccess omitida, espn con error.
    dia1, dia2 = AHORA - timedelta(days=1), AHORA - timedelta(hours=2)
    _corrida(entorno, "full", dia1, {
        "allaccess": _fuente("ok", items=5, total=6, duracion_s=12.3),
        "espn": _fuente("ok", items=3, total=9),
    })
    _corrida(entorno, "full", dia2, {
        "allaccess": _fuente("deshabilitada", detalle="omitida por configuración (FUENTES_OMITIDAS)"),
        "espn": _fuente("error", error="HttpError: 403"),
    })
    r = runner.invoke(cli.app, ["sources"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "Última corrida full: 12/12/2026 00:00" in r.output
    lineas = _lineas(r.output, "allaccess", "espn")
    # allaccess: su último resultado ejecutado es el del día 1, con el momento de esa corrida
    assert " ok " in lineas["allaccess"] and "5/6" in lineas["allaccess"] and "12.3 s" in lineas["allaccess"]
    assert "11/12/2026 02:00" in lineas["allaccess"]
    assert "trajo eventos del estadio" in lineas["allaccess"]
    # no está omitida en esta instalación: se aclara qué pasó en la última corrida
    assert "en la última corrida: omitida por configuración (FUENTES_OMITIDAS)" in lineas["allaccess"]
    assert "se lee desde otra máquina" not in lineas["allaccess"]
    assert "error" in lineas["espn"] and "HttpError: 403" in lineas["espn"]
    assert "12/12/2026 00:00" in lineas["espn"]


def test_sources_con_fuentes_omitidas_aclara_que_se_lee_en_otra_maquina(entorno, venue, monkeypatch):
    monkeypatch.setenv("FUENTES_OMITIDAS", "AllAccess;river_oficial")
    _corrida(entorno, "full", AHORA - timedelta(days=1), {"allaccess": _fuente("ok", items=5, total=6)})
    _corrida(entorno, "full", AHORA - timedelta(hours=2), {
        "allaccess": _fuente("deshabilitada", detalle="omitida por configuración (FUENTES_OMITIDAS)"),
        "river_oficial": _fuente("deshabilitada", detalle="omitida por configuración (FUENTES_OMITIDAS)"),
        "espn": _fuente("ok", items=1, total=1),
    })
    r = runner.invoke(cli.app, ["sources"], env=ENV)
    assert r.exit_code == 0, r.output
    lineas = _lineas(r.output, "allaccess", "river_oficial", "espn")
    aa = lineas["allaccess"]
    assert "se lee desde otra máquina (FUENTES_OMITIDAS)" in aa
    assert "trajo eventos del estadio" in aa and " ok " in aa and "11/12/2026 02:00" in aa
    assert "se lee desde otra máquina (FUENTES_OMITIDAS)" in lineas["river_oficial"]
    assert "sin corridas" in lineas["river_oficial"]
    assert "otra máquina" not in lineas["espn"]


def test_sources_sin_corridas_lo_dice(entorno):
    r = runner.invoke(cli.app, ["sources"], env=ENV)
    assert r.exit_code == 0, r.output
    lineas = _lineas(r.output, "allaccess", "open_meteo")
    assert "sin corridas" in lineas["allaccess"] and "sin corridas" in lineas["open_meteo"]


def test_ayuda_de_sources_tiene_strict_y_max_horas():
    r = runner.invoke(cli.app, ["sources", "--help"], env=ENV)
    assert r.exit_code == 0
    assert "--strict" in r.output and "--max-horas" in r.output


def _todas_ok(ruta_db, fin):
    _corrida(ruta_db, "full", fin, {n: _fuente("ok", items=1, total=1) for n in _habilitadas_en_produccion()})


def test_sources_strict_sin_problemas_sale_0(entorno):
    _todas_ok(entorno, AHORA - timedelta(hours=10))
    r = runner.invoke(cli.app, ["sources", "--strict", "--max-horas", "96"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "ninguna fuente con problemas" in r.output


def test_sources_strict_fuente_con_error_sale_3(entorno):
    _todas_ok(entorno, AHORA - timedelta(hours=30))
    _corrida(entorno, "full", AHORA - timedelta(hours=5), {
        "espn": _fuente("error", error="HttpError: 403"),
        "livenation": _fuente("vacia"),
        "allaccess": _fuente("deshabilitada", detalle="omitida por configuración (FUENTES_OMITIDAS)"),
    })
    r = runner.invoke(cli.app, ["sources", "--strict"], env=ENV)
    assert r.exit_code == 3, r.output
    assert "2 motivo(s)" in r.output
    assert "espn: error, hace 5.0 h" in r.output
    assert "livenation: vacia, hace 5.0 h" in r.output
    assert "allaccess" not in r.output.split("motivo(s)")[1]  # su último resultado ejecutado es ok


def test_sources_strict_resultado_viejo_sale_5_solo_con_max_horas(entorno):
    _todas_ok(entorno, AHORA - timedelta(hours=100))
    r = runner.invoke(cli.app, ["sources", "--strict"], env=ENV)
    assert r.exit_code == 0, r.output  # sin --max-horas no se mira la antigüedad
    # GitHub sigue corriendo con allaccess omitida: las demás tienen resultado reciente
    recientes = {n: _fuente("ok", items=1, total=1) for n in _habilitadas_en_produccion() if n != "allaccess"}
    recientes["allaccess"] = _fuente("deshabilitada", detalle="omitida por configuración (FUENTES_OMITIDAS)")
    _corrida(entorno, "full", AHORA - timedelta(hours=1), recientes)
    r = runner.invoke(cli.app, ["sources", "--strict", "--max-horas", "96"], env=ENV)
    assert r.exit_code == 5, r.output
    assert "1 motivo(s)" in r.output
    assert "allaccess: ok, hace 100.0 h; sin resultado en las últimas 96 h" in r.output
    r = runner.invoke(cli.app, ["sources", "--strict", "--max-horas", "120"], env=ENV)
    assert r.exit_code == 0, r.output


def test_sources_strict_fuente_que_nunca_corrio_cuenta_con_max_horas(entorno):
    habilitadas = _habilitadas_en_produccion()
    _corrida(entorno, "full", AHORA - timedelta(hours=1),
             {n: _fuente("ok", items=1, total=1) for n in habilitadas if n != "espn"})
    assert runner.invoke(cli.app, ["sources", "--strict"], env=ENV).exit_code == 0
    r = runner.invoke(cli.app, ["sources", "--strict", "--max-horas", "96"], env=ENV)
    assert r.exit_code == 5, r.output
    assert "espn: sin corridas" in r.output


def test_sources_strict_error_y_antiguedad_sale_3(entorno):
    _todas_ok(entorno, AHORA - timedelta(hours=200))
    _corrida(entorno, "full", AHORA - timedelta(hours=150), {"espn": _fuente("error", error="x")})
    r = runner.invoke(cli.app, ["sources", "--strict", "--max-horas", "96"], env=ENV)
    assert r.exit_code == 3, r.output
    assert "espn: error, hace 150.0 h (código 3)" in r.output
    assert "espn: error, hace 150.0 h; sin resultado en las últimas 96 h (código 5)" in r.output


def test_sources_strict_vigilancia_con_error_sale_3(entorno):
    _todas_ok(entorno, AHORA - timedelta(hours=1))
    _corrida(entorno, "watch", AHORA - timedelta(hours=3), {
        "google_news": _fuente("error", error="1 de 2 consultas fallaron"),
        "open_meteo": _fuente("ok"),
    })
    # una watch posterior con las noticias apagadas no tapa ese error
    _corrida(entorno, "watch", AHORA - timedelta(hours=1), {
        "google_news": _fuente("deshabilitada"), "open_meteo": _fuente("ok"),
    })
    r = runner.invoke(cli.app, ["sources", "--strict", "--max-horas", "96"], env=ENV)
    assert r.exit_code == 3, r.output
    assert "google_news: error, hace 3.0 h" in r.output


def test_sources_sin_strict_nunca_cambia_el_codigo(entorno):
    _corrida(entorno, "full", AHORA - timedelta(hours=300), {"espn": _fuente("error", error="x")})
    r = runner.invoke(cli.app, ["sources", "--max-horas", "1"], env=ENV)
    assert r.exit_code == 0, r.output


# ------------------------------------------------------------------ export-ics


def test_export_ics_crea_carpeta_y_archivo(entorno, venue, tmp_path):
    _poblar(entorno, venue)
    destino = tmp_path / "publico" / "anidado" / "monumental.ics"
    r = runner.invoke(cli.app, ["export-ics", "--out", str(destino)], env=ENV)
    assert r.exit_code == 0, r.output
    assert destino.exists()
    texto = destino.read_text(encoding="utf-8")
    assert texto.startswith("BEGIN:VCALENDAR")
    assert texto.count("BEGIN:VEVENT") == 8
    assert "Se exportaron 8 eventos" in r.output


def test_export_ics_ruta_por_defecto(entorno, venue, tmp_path):
    _poblar(entorno, venue)
    r = runner.invoke(cli.app, ["export-ics"], env=ENV)
    assert r.exit_code == 0, r.output
    assert (tmp_path / "public" / "monumental.ics").exists()  # relativo al directorio actual


# ------------------------------------------------------------------ export-json


def test_export_json_crea_carpeta_y_archivo(entorno, venue, tmp_path):
    import json

    _poblar(entorno, venue)
    destino = tmp_path / "publico" / "anidado" / "eventos.json"
    r = runner.invoke(cli.app, ["export-json", "--out", str(destino)], env=ENV)
    assert r.exit_code == 0, r.output
    assert "Se exportaron 8 eventos" in r.output
    texto = destino.read_text(encoding="utf-8")
    assert texto.endswith("}\n")
    datos = json.loads(texto)
    assert datos["version"] == 1
    assert datos["generado_en"] == "2026-12-12T02:00:00-03:00"
    assert datos["calendario"] == {"ics": "monumental.ics"}
    assert len(datos["eventos"]) == 8
    assert datos["eventos"][0]["titulo"] == "River Plate vs Inter Miami CF"
    ff = next(e for e in datos["eventos"] if e["titulo"].startswith("Foo Fighters"))
    assert [f["id"] for f in ff["fuentes"]] == ["allaccess", "livenation"]
    # La noticia cargada por _poblar no se publica.
    assert TITULAR_REAL not in texto and LINK_REAL not in texto


def test_export_json_ruta_por_defecto(entorno, venue, tmp_path):
    _poblar(entorno, venue)
    r = runner.invoke(cli.app, ["export-json"], env=ENV)
    assert r.exit_code == 0, r.output
    assert (tmp_path / "public" / "eventos.json").exists()  # relativo al directorio actual


def test_export_json_aparece_en_la_ayuda():
    r = runner.invoke(cli.app, ["--help"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "export-json" in r.output


# ------------------------------------------------------------------ notify-test


class HttpFalso:
    """Reemplaza a `HttpClient` en la CLI: registra lo que se pide, sin red."""

    instancias: list["HttpFalso"] = []
    respuesta: dict = {"ok": True}

    def __init__(self, settings=None, *, usar_cache=True, **_):
        self.settings = settings
        self.usar_cache = usar_cache
        self.posts: list[tuple[str, dict]] = []
        self.cerrado = False
        HttpFalso.instancias.append(self)

    def post_json(self, url, payload, **_):
        self.posts.append((url, payload))
        return type(self).respuesta

    def get_text(self, url, **_):  # pragma: no cover - la CLI no lee nada por su cuenta
        raise AssertionError(f"pedido no previsto: {url}")

    def get_json(self, url, **_):  # pragma: no cover
        raise AssertionError(f"pedido no previsto: {url}")

    def close(self):
        self.cerrado = True


@pytest.fixture
def http_falso(monkeypatch):
    HttpFalso.instancias = []
    HttpFalso.respuesta = {"ok": True}
    monkeypatch.setattr(cli, "HttpClient", HttpFalso)
    return HttpFalso


def test_notify_test_sin_credenciales(entorno, http_falso):
    r = runner.invoke(cli.app, ["notify-test"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "no está configurado" in r.output
    assert "TELEGRAM_BOT_TOKEN" in r.output and "TELEGRAM_CHAT_ID" in r.output
    assert "docs/ACCOUNTS.md" in r.output
    assert all(not h.posts for h in http_falso.instancias)


def test_notify_test_con_credenciales(entorno, http_falso, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:TOKEN-SECRETO")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "4242")
    r = runner.invoke(cli.app, ["notify-test"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "Mensaje de prueba enviado" in r.output
    (http,) = http_falso.instancias
    ((url, payload),) = http.posts
    assert url == "https://api.telegram.org/bot123:TOKEN-SECRETO/sendMessage"
    assert payload["chat_id"] == "4242"
    assert "prueba" in payload["text"].lower() and "Estadio Monumental" in payload["text"]
    assert http.cerrado
    assert "TOKEN-SECRETO" not in r.output


def test_notify_test_falla_sin_mostrar_token(entorno, http_falso, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:TOKEN-SECRETO")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "4242")
    http_falso.respuesta = {"ok": False, "description": "Unauthorized"}
    r = runner.invoke(cli.app, ["notify-test"], env=ENV)
    assert r.exit_code == 1
    assert "No se pudo enviar" in r.output and "Unauthorized" in r.output
    assert "TOKEN-SECRETO" not in r.output


# ------------------------------------------------------------------ update (pipeline falso)


def _resumen_completo(**kw) -> RunResumen:
    """Resumen con lo que produciría una corrida full + watch real sobre los fixtures."""
    karol = _evento(2, "Karol G - Viajando Por El Mundo Tropitour",
                    datetime(2027, 2, 5, 21, 0, tzinfo=TZ), True, artistas_o_equipos=["Karol G"])
    milo = _evento(8, "Milo J", datetime(2027, 6, 5, 0, 0, tzinfo=TZ), False, artistas_o_equipos=["Milo J"])
    ff = _evento(3, estado="reprogramado", fecha_hora_inicio=datetime(2027, 2, 26, 20, 0, tzinfo=TZ))
    cambio = EventChange(id=11, event_id=3, campo="fecha_hora_inicio",
                         valor_anterior="2027-02-25T20:00:00-03:00",
                         valor_nuevo="2027-02-26T20:00:00-03:00", fuente="allaccess", detectado_en=AHORA)
    noticia = NewsItem(id=5, event_id=3, guid="g1", titulo=TITULAR_REAL, url=LINK_REAL,
                       medio="Novedades del Sur", publicado_en=AHORA, keywords_detectadas=["suspendido", "nueva fecha"],
                       visto_en=AHORA)
    riesgo = RiesgoClima(hay_riesgo=True, resumen="prob. lluvia 90 %, 12 mm, ráfagas 72 km/h, tormenta",
                         prob_max=90, tormenta=True, horas_evaluadas=9)
    datos = dict(
        corridas=["full", "watch"],
        inicio=AHORA,
        fin=AHORA + timedelta(seconds=42),
        fuentes=[
            SourceResult(fuente="allaccess", estado="ok", total_parseados=6, requests=5, duracion_s=12.3),
            SourceResult(fuente="daleplay", estado="vacia", total_parseados=0, requests=1),
            SourceResult(fuente="espn", estado="error", error="HttpError: 503 en https://www.espn.com.ar/"),
            SourceResult(fuente="thesportsdb", estado="sin_eventos_venue", total_parseados=1),
            SourceResult(fuente="api_football", estado="deshabilitada"),
        ],
        nuevos=[karol, milo],
        cambios=[CambioDetalle(evento=ff, cambio=cambio)],
        posibles_cambios=[NoticiaDetalle(evento=ff, noticia=noticia)],
        riesgos=[RiesgoDetalle(evento=ff, riesgo=riesgo)],
        no_listados=[_evento(9, "Rush", datetime(2027, 4, 10, 21, 0, tzinfo=TZ), True, artistas_o_equipos=["Rush"])],
        posibles_duplicados=["Indie Hoy «Foo Fighters en River» (25/02) se parece a #3 pero no superó el umbral"],
        vigilados_noticias=1,
        vigilados_clima=1,
        notificaciones_creadas=5,
        telegram="no configurado",
    )
    datos.update(kw)
    return RunResumen(**datos)


@pytest.fixture
def pipeline_falso(monkeypatch):
    """Inyecta un `notificador.pipeline` falso; `respuesta` se puede cambiar por test."""
    import notificador

    modulo = types.ModuleType("notificador.pipeline")
    modulo.llamadas = []
    modulo.respuesta = _resumen_completo()

    def actualizar(**kw):
        modulo.llamadas.append(kw)
        return modulo.respuesta

    modulo.actualizar = actualizar
    monkeypatch.setitem(sys.modules, "notificador.pipeline", modulo)
    monkeypatch.setattr(notificador, "pipeline", modulo, raising=False)
    return modulo


def test_update_pasa_las_opciones_al_pipeline(entorno, http_falso, pipeline_falso):
    r = runner.invoke(
        cli.app,
        ["update", "--force", "--only", "full", "--dry-run", "--no-cache", "--news-days", "5"],
        env=ENV,
    )
    assert r.exit_code == 0, r.output
    (kw,) = pipeline_falso.llamadas
    assert kw["force"] is True and kw["only"] == "full" and kw["dry_run"] is True
    assert kw["news_days"] == 5
    assert kw["telegram"] is None  # sin credenciales
    assert kw["venue"].id == "monumental"
    assert str(kw["settings"].db_path) == str(entorno)
    (http,) = http_falso.instancias
    assert kw["http"] is http and http.usar_cache is False and http.cerrado


def test_update_valores_por_defecto(entorno, http_falso, pipeline_falso, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:TOKEN")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "4242")
    r = runner.invoke(cli.app, ["update"], env=ENV)
    assert r.exit_code == 0, r.output  # hay fallas, pero sin --strict sale 0
    (kw,) = pipeline_falso.llamadas
    assert kw["force"] is False and kw["only"] is None and kw["dry_run"] is False
    assert kw["news_days"] is None
    assert kw["telegram"] is not None and kw["telegram"].chat_id == "4242"
    assert http_falso.instancias[0].usar_cache is True


def test_update_muestra_el_resumen(entorno, http_falso, pipeline_falso):
    r = runner.invoke(cli.app, ["update"], env=ENV)
    out = r.output
    assert "Resumen de la actualización" in out and "full + watch" in out
    assert "ATENCIÓN: 2 fuente(s) con falla" in out
    assert "daleplay: vacia" in out and "espn: error — HttpError: 503" in out
    assert "Karol G" in out and "vie 05/02/2027" in out and "Milo J" in out
    assert "fecha y hora" in out and "jue 25/02/2027 20:00" in out and "vie 26/02/2027 20:00" in out
    assert TITULAR_REAL in out and "suspendido, nueva fecha" in out
    assert "tormenta" in out
    assert "Rush" in out and "ninguna fuente oficial volvió a listar" in out
    assert "Posibles duplicados" in out
    assert "1 por noticias, 1 por clima" in out
    assert "Notificaciones creadas: 5" in out and "Telegram: no configurado" in out
    assert "SIMULACIÓN" not in out


def test_update_strict_con_fallas_sale_3(entorno, http_falso, pipeline_falso):
    r = runner.invoke(cli.app, ["update", "--strict"], env=ENV)
    assert r.exit_code == 3, r.output


def test_update_strict_error_de_telegram_sale_4(entorno, http_falso, pipeline_falso):
    pipeline_falso.respuesta = _resumen_completo(
        fuentes=[SourceResult(fuente="allaccess", estado="ok", total_parseados=6)],
        telegram="error: no se pudo enviar el mensaje a Telegram (timeout)",
        telegram_error=True,
    )
    r = runner.invoke(cli.app, ["update", "--strict"], env=ENV)
    assert r.exit_code == 4, r.output
    assert "reintentan" in r.output
    # sin --strict sale 0 igual
    assert runner.invoke(cli.app, ["update"], env=ENV).exit_code == 0


def test_update_strict_fuentes_con_falla_mandan_sobre_telegram(entorno, http_falso, pipeline_falso):
    pipeline_falso.respuesta = _resumen_completo(telegram="error: x", telegram_error=True)
    r = runner.invoke(cli.app, ["update", "--strict"], env=ENV)
    assert r.exit_code == 3, r.output


def test_update_muestra_los_avisos(entorno, http_falso, pipeline_falso):
    aviso = "FUENTES_OMITIDAS nombra fuentes que no existen en venues.yaml (se ignoran): all_access"
    pipeline_falso.respuesta = _resumen_completo(avisos=[aviso])
    r = runner.invoke(cli.app, ["update"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "AVISO" in r.output and "all_access" in r.output
    pipeline_falso.respuesta = RunResumen(corridas=[], inicio=AHORA, fin=AHORA, avisos=[aviso])
    r = runner.invoke(cli.app, ["update"], env=ENV)
    assert "AVISO" in r.output and "all_access" in r.output and "Nada que correr" in r.output


def test_update_strict_sin_fallas_sale_0(entorno, http_falso, pipeline_falso):
    pipeline_falso.respuesta = _resumen_completo(fuentes=[
        SourceResult(fuente="allaccess", estado="ok", total_parseados=6),
        SourceResult(fuente="thesportsdb", estado="sin_eventos_venue", total_parseados=1),
        SourceResult(fuente="api_football", estado="deshabilitada"),
    ])
    r = runner.invoke(cli.app, ["update", "--strict"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "ATENCIÓN" not in r.output


def test_update_dry_run_lo_dice_arriba(entorno, http_falso, pipeline_falso):
    pipeline_falso.respuesta = _resumen_completo(dry_run=True)
    r = runner.invoke(cli.app, ["update", "--dry-run"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "SIMULACIÓN (--dry-run)" in r.output
    assert r.output.index("SIMULACIÓN") < r.output.index("Resumen de la actualización")


def test_update_nada_que_correr_dice_cuando_toca(entorno, http_falso, pipeline_falso):
    conn = _conectar(entorno)
    for tipo in ("full", "watch"):
        rid = db.iniciar_run(conn, tipo, AHORA - timedelta(hours=2))
        db.cerrar_run(conn, rid, AHORA - timedelta(hours=2) + timedelta(minutes=1), {"fuentes": {}})
    conn.commit()
    conn.close()
    pipeline_falso.respuesta = RunResumen(corridas=[], inicio=AHORA, fin=AHORA)
    r = runner.invoke(cli.app, ["update"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "Nada que correr todavía" in r.output
    # última corrida 12/12 00:00; intervalos por defecto 72 h y 24 h
    assert "próxima corrida full: 15/12/2026 00:00" in r.output
    assert "próxima corrida watch: 13/12/2026 00:00" in r.output
    assert "--force" in r.output


def test_update_nada_que_correr_muestra_el_despacho_de_pendientes(entorno, http_falso, pipeline_falso):
    pipeline_falso.respuesta = RunResumen(
        corridas=[], inicio=AHORA, fin=AHORA, telegram="enviado: 3 notificaciones en 2 mensajes"
    )
    r = runner.invoke(cli.app, ["update"], env=ENV)
    assert r.exit_code == 0, r.output
    assert "Nada que correr todavía" in r.output
    assert "Telegram: enviado: 3 notificaciones en 2 mensajes" in r.output


def test_update_only_invalido(entorno, http_falso, pipeline_falso):
    r = runner.invoke(cli.app, ["update", "--only", "todo"], env=ENV)
    assert r.exit_code == 2
    assert pipeline_falso.llamadas == []


def test_update_sin_venues_yaml_da_error_claro(entorno, http_falso, pipeline_falso, monkeypatch, tmp_path):
    monkeypatch.setenv("VENUES_PATH", str(tmp_path / "no_existe.yaml"))
    r = runner.invoke(cli.app, ["update"], env=ENV)
    assert r.exit_code == 2
    assert "No se encontró el archivo de estadios" in r.output
    assert pipeline_falso.llamadas == []


# ------------------------------------------------------------------ consola directa


def test_mostrar_resumen_telegram_con_error_y_enviado():
    c = _consola_grabada()
    salida.mostrar_resumen(_resumen_completo(telegram="error: Telegram rechazó el mensaje"), c)
    assert "Telegram: error: Telegram rechazó el mensaje" in c.export_text()
    c = _consola_grabada()
    salida.mostrar_resumen(_resumen_completo(telegram="enviado: 5 notificaciones en 3 mensajes"), c)
    assert "enviado: 5 notificaciones en 3 mensajes" in c.export_text()


def test_mostrar_resumen_fuente_omitida_muestra_su_detalle():
    resumen = _resumen_completo(
        corridas=["full"],
        fuentes=[
            SourceResult(fuente="allaccess", estado="deshabilitada",
                         detalle="omitida por configuración (FUENTES_OMITIDAS)"),
            SourceResult(fuente="api_football", estado="deshabilitada"),
            # con error, manda el error aunque haya detalle
            SourceResult(fuente="espn", estado="error", error="HttpError: 403", detalle="no se muestra"),
        ],
    )
    c = _consola_grabada()
    salida.mostrar_resumen(resumen, c)
    texto = c.export_text()
    linea = next(linea for linea in texto.splitlines() if linea.strip("│ ").startswith("allaccess"))
    assert "omitida por configuración (FUENTES_OMITIDAS)" in linea
    assert "venues.yaml" not in linea
    assert [x.strip() for x in linea.split("│") if x.strip()][2:5] == ["—", "—", "—"]
    linea_api = next(linea for linea in texto.splitlines() if linea.strip("│ ").startswith("api_football"))
    assert "deshabilitada en venues.yaml" in linea_api
    assert "no se muestra" not in texto and "HttpError: 403" in texto
    assert "ATENCIÓN: 1 fuente(s) con falla" in texto  # la omitida no cuenta como falla


def test_mostrar_resumen_telegram_diferido():
    c = _consola_grabada()
    salida.mostrar_resumen(_resumen_completo(telegram="diferido: lo envía la corrida de GitHub"), c)
    assert "Telegram: diferido: lo envía la corrida de GitHub" in c.export_text()


def test_mostrar_resumen_google_news_deshabilitada():
    resumen = _resumen_completo(
        corridas=["watch"],
        fuentes=[
            SourceResult(fuente="google_news", estado="deshabilitada"),
            SourceResult(fuente="open_meteo", estado="ok", total_parseados=1, requests=1, duracion_s=0.8),
        ],
        vigilados_noticias=0,
    )
    c = _consola_grabada()
    salida.mostrar_resumen(resumen, c)
    texto = c.export_text()
    linea = next(lin for lin in texto.splitlines() if lin.strip("│ ").startswith("google_news"))
    assert "deshabilitada por configuración (NEWS_ENABLED=false)" in linea
    celdas = [x.strip() for x in linea.split("│") if x.strip()]
    assert celdas[1:5] == ["deshabilitada", "—", "—", "—"]
    assert "ATENCIÓN" not in texto  # apagar las noticias no es una falla
    # una fuente de venues.yaml deshabilitada conserva su explicación
    c = _consola_grabada()
    salida.mostrar_resumen(_resumen_completo(), c)
    linea = next(lin for lin in c.export_text().splitlines() if lin.strip("│ ").startswith("api_football"))
    assert "deshabilitada en venues.yaml" in linea


def test_mostrar_resumen_vacio():
    c = _consola_grabada()
    salida.mostrar_resumen(RunResumen(corridas=["watch"], inicio=AHORA, fin=AHORA), c)
    texto = c.export_text()
    assert "No se consultó ninguna fuente" in texto
    assert "Sin eventos nuevos" in texto and "Sin cambios" in texto
    assert "Ninguna noticia relevante nueva" in texto and "Sin riesgos climáticos nuevos" in texto
    assert "Posibles duplicados" not in texto


def test_mostrar_resumen_vacia_y_error_en_rojo():
    c = Console(record=True, width=220, force_terminal=True, color_system="truecolor")
    salida.mostrar_resumen(_resumen_completo(), c)
    html = c.export_html(inline_styles=True)
    # el estado vacia/error va en blanco sobre rojo
    assert "background-color: #800000" in html or "background-color: #ff0000" in html


def test_mostrar_resumen_noticia_con_link_clicable():
    c = Console(record=True, width=400, force_terminal=True, color_system="truecolor")
    salida.mostrar_resumen(_resumen_completo(), c)
    assert f'href="{LINK_REAL}"' in c.export_html()


def test_mostrar_eventos_vacio_y_con_eventos():
    c = _consola_grabada()
    salida.mostrar_eventos([], c)
    assert "No hay eventos" in c.export_text()
    c = _consola_grabada()
    salida.mostrar_eventos([_evento(), _evento(2, "Milo J", datetime(2027, 6, 5, tzinfo=TZ), False)], c)
    texto = c.export_text()
    assert "jue 25/02/2027" in texto and "20:00" in texto
    assert "sáb 05/06/2027" in texto and "a confirmar" in texto


def test_mostrar_cambios_evento_borrado():
    c = _consola_grabada()
    cambio = EventChange(id=1, event_id=77, campo="estado", valor_anterior="confirmado",
                         valor_nuevo="cancelado", fuente="allaccess", detectado_en=AHORA)
    salida.mostrar_cambios([cambio], None, c)
    texto = c.export_text()
    assert "#77" in texto and "confirmado" in texto and "cancelado" in texto


def test_valor_legible_formatea_fechas_iso():
    assert salida.valor_legible("2027-02-26T20:00:00-03:00") == "vie 26/02/2027 20:00"
    assert salida.valor_legible("2027-02-26T23:00:00Z") == "vie 26/02/2027 20:00"
    assert salida.valor_legible("2027-03-23T00:00:00-03:00") == "mar 23/03/2027"
    assert salida.valor_legible("U2 — 2027-03-29T19:30:00-03:00") == "U2 — lun 29/03/2027 19:30"
    assert salida.valor_legible(None) == "—"
    assert salida.valor_legible("oficial") == "oficial"
