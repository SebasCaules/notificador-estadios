"""Tests de la exportación de `eventos.json` para la página (outputs/web.py).

Los eventos imitan los de la lista de control del 2026-12-12, armados a mano o insertados
en una base temporal. Las claves se comparan como conjuntos exactos: si alguien agrega un
campo al JSON publicado, el test falla y obliga a revisar que no se filtren datos de más.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from conftest import AHORA, TZ
from notificador import db
from notificador.models import Event, EventSource, NewsItem, RawItem
from notificador.outputs.web import NOMBRES_FUENTES, exportar_json, generar_datos_web

CLAVES_RAIZ = {"version", "generado_en", "estadio", "calendario", "eventos"}
CLAVES_ESTADIO = {"id", "nombre", "ciudad", "tz"}
CLAVES_EVENTO = {
    "id", "tipo", "titulo", "participantes", "fecha", "hora", "inicio", "fin", "estado",
    "confianza", "url_entradas", "riesgo_climatico", "fuentes", "creado_en", "actualizado_en",
}
CLAVES_FUENTE = {"id", "nombre", "url"}

URL_FF = "https://www.allaccess.com.ar/event/foo-fighters"
URL_FF_LN = "https://www.livenation.lat/event/foo-fighters"
FF_INICIO = datetime(2027, 2, 25, 20, 0, tzinfo=TZ)


def _evento(id: int, titulo: str, inicio: datetime, hora: bool, **kw) -> Event:
    datos = dict(
        id=id,
        venue_id="monumental",
        tipo="recital",
        titulo=titulo,
        artistas_o_equipos=[titulo],
        fecha_hora_inicio=inicio,
        hora_confirmada=hora,
        estado="confirmado",
        confianza="oficial",
        url_entradas=None,
        riesgo_climatico=None,
        creado_en=AHORA,
        actualizado_en=AHORA,
    )
    datos.update(kw)
    return Event(**datos)


def _fuente(event_id: int, fuente: str, id_externo: str, url: str | None) -> EventSource:
    return EventSource(
        event_id=event_id,
        fuente=fuente,
        id_externo=id_externo,
        url=url,
        visto_por_ultima_vez=AHORA,
        hash_contenido="x",
        fecha_hora_reportada=FF_INICIO,
        hora_confirmada=True,
        titulo_reportado="Foo Fighters",
    )


def _uno(venue, evento: Event, fuentes: list[EventSource] | None = None) -> dict:
    datos = generar_datos_web([evento], venue, {evento.id: fuentes or []}, AHORA)
    return datos["eventos"][0]


# ------------------------------------------------------------------ forma del JSON


def test_claves_exactas_en_todos_los_niveles(venue):
    ff = _evento(1, "Foo Fighters", FF_INICIO, True, url_entradas=URL_FF)
    datos = generar_datos_web([ff], venue, {1: [_fuente(1, "allaccess", "1", URL_FF)]}, AHORA)
    assert set(datos) == CLAVES_RAIZ
    assert set(datos["estadio"]) == CLAVES_ESTADIO
    assert datos["calendario"] == {"ics": "monumental.ics"}
    assert datos["version"] == 1
    assert len(datos["eventos"]) == 1
    evento = datos["eventos"][0]
    assert set(evento) == CLAVES_EVENTO
    assert all(set(f) == CLAVES_FUENTE for f in evento["fuentes"])


def test_estadio_sale_de_venues_sin_coordenadas_ni_alias(venue):
    datos = generar_datos_web([], venue, {}, AHORA)
    assert datos["estadio"] == {
        "id": "monumental",
        "nombre": venue.nombre,
        "ciudad": venue.ciudad,
        "tz": "America/Argentina/Buenos_Aires",
    }
    texto = json.dumps(datos, ensure_ascii=False)
    assert str(venue.lat) not in texto and str(venue.lon) not in texto
    assert datos["eventos"] == []


def test_generado_en_con_offset_de_buenos_aires_y_sin_microsegundos(venue):
    ahora = datetime(2026, 12, 12, 11, 31, 5, 987654, tzinfo=timezone.utc)
    datos = generar_datos_web([], venue, {}, ahora)
    assert datos["generado_en"] == "2026-12-12T08:31:05-03:00"


# ------------------------------------------------------------------ fechas y horas


def test_con_hora_fin_segun_duracion_del_recital(venue):
    e = _uno(venue, _evento(6, "Karol G - Viajando Por El Mundo Tropitour",
                            datetime(2027, 2, 5, 21, 0, tzinfo=TZ), True))
    assert e["fecha"] == "2027-02-05"
    assert e["hora"] == "21:00"
    assert e["inicio"] == "2027-02-05T21:00:00-03:00"
    # Recital: 3 h por defecto → cruza la medianoche.
    assert e["fin"] == "2027-02-06T00:00:00-03:00"


def test_partido_usa_la_duracion_de_partido(venue):
    inicio = datetime(2026, 12, 14, 21, 30, tzinfo=TZ)
    e = _uno(venue, _evento(2, "River Plate vs Racing Club", inicio, True, tipo="partido"))
    horas = venue.duracion_horas["partido"]
    assert e["fin"] == (inicio + timedelta(hours=horas)).isoformat()
    assert e["fin"] == "2026-12-14T23:30:00-03:00"


def test_sin_hora_confirmada_hora_y_fin_nulos(venue):
    e = _uno(venue, _evento(8, "River Plate vs Inter Miami CF",
                            datetime(2027, 1, 19, 0, 0, tzinfo=TZ), False, tipo="partido"))
    assert e["hora"] is None
    assert e["fin"] is None
    assert e["fecha"] == "2027-01-19"
    assert e["inicio"] == "2027-01-19T00:00:00-03:00"


def test_sin_hora_inicio_a_las_cero_aunque_la_base_traiga_otra_hora(venue):
    e = _uno(venue, _evento(3, "U2", datetime(2027, 3, 23, 15, 45, tzinfo=TZ), False))
    assert e["inicio"] == "2027-03-23T00:00:00-03:00"
    assert e["hora"] is None and e["fin"] is None


def test_fecha_local_de_buenos_aires_aunque_el_dia_utc_sea_otro(venue):
    # 01:30 UTC del 1 de enero = 22:30 del 31 de diciembre en Buenos Aires.
    inicio = datetime(2027, 1, 1, 1, 30, tzinfo=timezone.utc)
    e = _uno(venue, _evento(4, "Fin de año", inicio, True))
    assert e["fecha"] == "2026-12-31"
    assert e["hora"] == "22:30"
    assert e["inicio"] == "2026-12-31T22:30:00-03:00"
    sin_hora = _uno(venue, _evento(5, "Fin de año", inicio, False))
    assert sin_hora["fecha"] == "2026-12-31"
    assert sin_hora["inicio"] == "2026-12-31T00:00:00-03:00"


def test_fechas_sin_microsegundos(venue):
    raro = datetime(2027, 2, 25, 20, 0, 0, 123456, tzinfo=TZ)
    e = _uno(venue, _evento(1, "Foo Fighters", raro, True,
                            creado_en=AHORA.replace(microsecond=999999),
                            actualizado_en=datetime(2026, 12, 12, 5, 0, 0, 1, tzinfo=timezone.utc)))
    for campo in ("inicio", "fin", "creado_en", "actualizado_en"):
        assert "." not in e[campo], (campo, e[campo])
        assert e[campo].endswith("-03:00"), (campo, e[campo])
    assert e["inicio"] == "2027-02-25T20:00:00-03:00"
    assert e["fin"] == "2027-02-25T23:00:00-03:00"
    assert e["creado_en"] == "2026-12-12T02:00:00-03:00"
    assert e["actualizado_en"] == "2026-12-12T02:00:00-03:00"


# ------------------------------------------------------------------ contenido


@pytest.mark.parametrize(
    "estado", ["confirmado", "posible_cambio", "reprogramado", "suspendido", "cancelado", "finalizado"]
)
def test_titulo_sin_prefijo_de_estado(venue, estado):
    e = _uno(venue, _evento(1, "Foo Fighters: TAKE COVER TOUR 2027", FF_INICIO, True, estado=estado))
    assert e["titulo"] == "Foo Fighters: TAKE COVER TOUR 2027"
    assert e["estado"] == estado


def test_campos_tal_cual(venue):
    e = _uno(venue, _evento(
        1, "River Plate vs Boca Juniors", FF_INICIO, True, tipo="partido",
        artistas_o_equipos=["River Plate", "Boca Juniors"], confianza="secundaria",
        url_entradas=URL_FF, riesgo_climatico="prob. lluvia 80 %, ráfagas 65 km/h, tormenta",
    ))
    assert e["id"] == 1
    assert e["tipo"] == "partido"
    assert e["participantes"] == ["River Plate", "Boca Juniors"]
    assert e["confianza"] == "secundaria"
    assert e["url_entradas"] == URL_FF
    assert e["riesgo_climatico"] == "prob. lluvia 80 %, ráfagas 65 km/h, tormenta"
    vacio = _uno(venue, _evento(2, "Milo J", FF_INICIO, False))
    assert vacio["url_entradas"] is None and vacio["riesgo_climatico"] is None
    assert vacio["fuentes"] == []


def test_fuentes_deduplicadas_y_ordenadas_por_prioridad(venue):
    fuentes = [
        _fuente(1, "indiehoy", "ih-1", "https://indiehoy.com/eventos/foo-fighters"),
        _fuente(1, "livenation", "a", None),
        _fuente(1, "livenation", "b", URL_FF_LN),
        _fuente(1, "allaccess", "1234:5678", URL_FF),
        _fuente(1, "allaccess", "1234:9999", "https://www.allaccess.com.ar/event/otra"),
        _fuente(1, "df_entertainment", "foo-fighters", "https://www.dfentertainment.com/shows/foo-fighters"),
    ]
    e = _uno(venue, _evento(1, "Foo Fighters", FF_INICIO, True), fuentes)
    assert e["fuentes"] == [
        {"id": "allaccess", "nombre": "AllAccess", "url": URL_FF},
        {"id": "livenation", "nombre": "Live Nation", "url": URL_FF_LN},
        {"id": "df_entertainment", "nombre": "DF Entertainment",
         "url": "https://www.dfentertainment.com/shows/foo-fighters"},
        {"id": "indiehoy", "nombre": "Indie Hoy", "url": "https://indiehoy.com/eventos/foo-fighters"},
    ]


def test_misma_prioridad_desempata_por_id(venue):
    # river_oficial y allaccess tienen prioridad 10; espn y livenation, 20.
    fuentes = [_fuente(1, f, "x", None) for f in ("river_oficial", "espn", "allaccess", "livenation")]
    e = _uno(venue, _evento(1, "Partido", FF_INICIO, True), fuentes)
    assert [f["id"] for f in e["fuentes"]] == ["allaccess", "river_oficial", "espn", "livenation"]
    assert all(f["url"] is None for f in e["fuentes"])


def test_fuente_desconocida_va_al_final_con_su_id(venue):
    fuentes = [
        _fuente(1, "fuente_nueva", "z", "https://ejemplo.org/evento"),
        _fuente(1, "thesportsdb", "123", None),
        _fuente(1, "espn", "401", "https://www.espn.com.ar/futbol/partido/_/juegoId/401"),
    ]
    e = _uno(venue, _evento(1, "Partido", FF_INICIO, True), fuentes)
    nombres = {f["id"]: f["nombre"] for f in e["fuentes"]}
    assert nombres["fuente_nueva"] == "fuente_nueva"
    assert nombres["espn"] == "ESPN"
    assert nombres["thesportsdb"] == "TheSportsDB"
    assert e["fuentes"][0]["id"] == "espn"
    assert e["fuentes"][-1] == {"id": "fuente_nueva", "nombre": "fuente_nueva", "url": "https://ejemplo.org/evento"}


def test_mapa_de_nombres_del_contrato():
    assert NOMBRES_FUENTES == {
        "allaccess": "AllAccess",
        "livenation": "Live Nation",
        "df_entertainment": "DF Entertainment",
        "indiehoy": "Indie Hoy",
        "espn": "ESPN",
        "thesportsdb": "TheSportsDB",
        "daleplay": "Dale Play",
        "river_oficial": "River Plate (sitio oficial)",
        "api_football": "API-Football",
    }


def test_orden_por_inicio_y_luego_id(venue):
    dia = datetime(2027, 1, 19, 0, 0, tzinfo=TZ)
    eventos = [
        _evento(107, "River Plate vs Talleres", dia.replace(hour=22), True, tipo="partido"),
        _evento(9, "B", dia, False),
        _evento(8, "River Plate vs Inter Miami CF", dia, False, tipo="partido"),
        _evento(1, "Foo Fighters", FF_INICIO, True),
    ]
    datos = generar_datos_web(eventos, venue, None, AHORA)
    assert [e["id"] for e in datos["eventos"]] == [8, 9, 107, 1]


def test_orden_usa_el_inicio_publicado_sin_hora_a_las_cero(venue):
    # La base trae 15:45 para un evento sin hora confirmada: se publica a las 00:00 y por
    # eso va antes que otro del mismo día con hora confirmada a las 10:00.
    dia = datetime(2027, 3, 23, 0, 0, tzinfo=TZ)
    eventos = [
        _evento(1, "Con hora", dia.replace(hour=10), True),
        _evento(2, "Sin hora", dia.replace(hour=15, minute=45), False),
    ]
    datos = generar_datos_web(eventos, venue, None, AHORA)
    assert [(e["id"], e["inicio"]) for e in datos["eventos"]] == [
        (2, "2027-03-23T00:00:00-03:00"),
        (1, "2027-03-23T10:00:00-03:00"),
    ]


def test_fin_suma_la_duracion_sobre_el_instante_con_horario_de_verano(venue):
    # Santiago de Chile atrasa el reloj la madrugada del 2027-04-04: un recital de 3 h que
    # cruza el cambio debe durar 3 h reales, igual que el DTEND del .ics.
    chile = venue.model_copy(update={"tz": "America/Santiago"})
    inicio = datetime(2027, 4, 4, 1, 30, tzinfo=timezone.utc)
    e = generar_datos_web([_evento(1, "Recital", inicio, True)], chile, None, AHORA)["eventos"][0]
    duracion = datetime.fromisoformat(e["fin"]) - datetime.fromisoformat(e["inicio"])
    assert duracion == timedelta(hours=chile.duracion_horas["recital"])
    assert datetime.fromisoformat(e["fin"]) == inicio + duracion


# ------------------------------------------------------------------ exportar_json


def _insertar(conn, venue, titulo, inicio, hora, **kw) -> int:
    datos = dict(
        venue_id=venue.id, tipo="recital", titulo=titulo, artistas_o_equipos=[titulo],
        fecha_hora_inicio=inicio, hora_confirmada=hora, estado="confirmado",
        confianza="oficial", url_entradas=None, ahora=AHORA,
    )
    datos.update(kw)
    return db.insertar_evento(conn, **datos)


TITULAR = "Foo Fighters anuncia pausa tras gira y confirma show en Buenos Aires"


def test_exportar_json_desde_la_base(conn, venue, tmp_path):
    db.upsert_venue(conn, venue)
    viejo = _insertar(conn, venue, "Show viejo", AHORA - timedelta(days=31), True)
    reciente = _insertar(conn, venue, "River Plate vs Boca Juniors", AHORA - timedelta(days=12),
                         True, tipo="partido", estado="finalizado")
    ff = _insertar(conn, venue, "Foo Fighters: TAKE COVER TOUR 2027", FF_INICIO, True,
                   url_entradas=URL_FF)
    cancelado = _insertar(conn, venue, "Evento cancelado", datetime(2027, 1, 10, tzinfo=TZ),
                          False, tipo="otro", estado="cancelado")
    item = RawItem(fuente="allaccess", id_externo="1234:5678", venue_id=venue.id, tipo="recital",
                   titulo="Foo Fighters", inicio=FF_INICIO, hora_confirmada=True, url=URL_FF)
    db.upsert_fuente(conn, ff, item, "hash", AHORA)
    db.insertar_noticia(
        conn,
        NewsItem(event_id=ff, guid="CBMitgFBVV95", titulo=TITULAR,
                 url="https://news.google.com/rss/articles/CBMitgFBVV95", medio="Novedades del Sur",
                 publicado_en=AHORA - timedelta(hours=5), keywords_detectadas=["confirma"],
                 visto_en=AHORA),
    )
    conn.commit()

    out = tmp_path / "publico" / "anidado" / "eventos.json"
    n = exportar_json(conn, venue, out, AHORA)
    assert n == 3
    crudo = out.read_bytes()
    texto = crudo.decode("utf-8")
    datos = json.loads(texto)
    ids = [e["id"] for e in datos["eventos"]]
    assert viejo not in ids  # más de 30 días atrás
    assert ids == [reciente, cancelado, ff]
    assert datos["eventos"][1]["estado"] == "cancelado"
    assert datos["eventos"][2]["fuentes"] == [{"id": "allaccess", "nombre": "AllAccess", "url": URL_FF}]
    # Las noticias de la base no se publican.
    assert TITULAR not in texto and "news.google.com" not in texto and "Novedades del Sur" not in texto
    assert "noticia" not in texto
    # Formato: indent 2, UTF-8 sin escapar, "\n" final y nada más.
    assert texto == json.dumps(datos, ensure_ascii=False, indent=2) + "\n"
    assert texto.endswith("}\n") and not texto.endswith("\n\n")
    assert b"\r" not in crudo
    assert "\n  \"version\": 1," in texto


def test_exportar_json_utf8_sin_escapar(conn, venue, tmp_path):
    db.upsert_venue(conn, venue)
    _insertar(conn, venue, "Canción de año nuevo", FF_INICIO, True)
    conn.commit()
    out = tmp_path / "eventos.json"
    exportar_json(conn, venue, out, AHORA)
    texto = out.read_bytes().decode("utf-8")
    assert "Canción de año nuevo" in texto
    assert "\\u00f3" not in texto


def test_exportar_json_base_vacia(conn, venue, tmp_path):
    out = tmp_path / "eventos.json"
    assert exportar_json(conn, venue, out, AHORA) == 0
    datos = json.loads(out.read_text(encoding="utf-8"))
    assert datos["eventos"] == []
    assert set(datos) == CLAVES_RAIZ
