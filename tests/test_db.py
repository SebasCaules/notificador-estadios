"""Tests de `notificador.db` (SQLite, sin red)."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest
from conftest import AHORA, TZ

from notificador import db
from notificador.models import Event, EventChange, EventSource, NewsItem, Notification, RawItem

# Fechas reales de la lista de control (fixtures del 2026-12-12).
FOO_FIGHTERS = datetime(2027, 2, 25, 20, 0, tzinfo=TZ)
KAROL_G = datetime(2027, 2, 5, 21, 0, tzinfo=TZ)
U2_NOCHES = [datetime(2027, 3, d, 0, 0, tzinfo=TZ) for d in (23, 25, 27, 29)]
MILO_J = datetime(2027, 6, 5, 0, 0, tzinfo=TZ)
RIVER_INTER = datetime(2027, 1, 19, 0, 0, tzinfo=TZ)


@pytest.fixture
def base(conn, venue):
    """Base con el venue cargado (las FK lo exigen)."""
    db.upsert_venue(conn, venue)
    return conn


def _evento(conn, venue_id="monumental", **kw) -> int:
    datos = dict(
        venue_id=venue_id,
        tipo="recital",
        titulo="Foo Fighters: TAKE COVER TOUR 2027",
        artistas_o_equipos=["Foo Fighters"],
        fecha_hora_inicio=FOO_FIGHTERS,
        hora_confirmada=True,
        estado="confirmado",
        confianza="oficial",
        url_entradas="https://www.allaccess.com.ar/event/foo-fighters",
        ahora=AHORA,
    )
    datos.update(kw)
    return db.insertar_evento(conn, **datos)


def _item(**kw) -> RawItem:
    datos = dict(
        fuente="allaccess",
        id_externo="123:456",
        venue_id="monumental",
        tipo="recital",
        titulo="Foo Fighters: TAKE COVER TOUR 2027",
        participantes=["Foo Fighters"],
        inicio=FOO_FIGHTERS,
        hora_confirmada=True,
        url="https://www.allaccess.com.ar/event/foo-fighters",
        venue_texto="Estadio Mâs Monumental",
    )
    datos.update(kw)
    return RawItem(**datos)


# ------------------------------------------------------------------ conexión y esquema


def test_conectar_crea_carpetas_y_esquema(tmp_path):
    ruta = tmp_path / "a" / "b" / "notificador.db"
    conn = db.conectar(ruta)
    try:
        assert ruta.exists()
        assert conn.row_factory is sqlite3.Row
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        tablas = {
            f["name"]
            for f in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert set(db.TABLAS) <= tablas
    finally:
        conn.close()


def test_conectar_acepta_str_y_memoria(tmp_path):
    c1 = db.conectar(str(tmp_path / "x.db"))
    c2 = db.conectar(":memory:")
    assert db.contar(c1) == db.contar(c2) == {t: 0 for t in db.TABLAS}
    c1.close()
    c2.close()


def test_esquema_confirmado_y_reapertura_conserva_datos(tmp_path, venue):
    ruta = tmp_path / "n.db"
    conn = db.conectar(ruta)
    db.upsert_venue(conn, venue)
    _evento(conn)
    conn.commit()
    conn.close()

    # Otra conexión ve el esquema y los datos; reabrir no borra nada.
    conn = db.conectar(ruta)
    assert db.contar(conn)["events"] == 1
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    conn.close()


def test_conectar_rechaza_esquema_mas_nuevo(tmp_path):
    ruta = tmp_path / "futuro.db"
    c = sqlite3.connect(ruta)
    c.execute("PRAGMA user_version = 99")
    c.commit()
    c.close()
    with pytest.raises(RuntimeError, match="v99"):
        db.conectar(ruta)


def test_contar_las_siete_tablas(conn):
    assert db.contar(conn) == {
        "venues": 0,
        "events": 0,
        "event_sources": 0,
        "event_changes": 0,
        "news_items": 0,
        "notifications": 0,
        "runs": 0,
    }


def test_ninguna_funcion_confirma_rollback_deshace_todo(tmp_path, venue):
    """Base del --dry-run: tras un rollback no queda nada escrito, tampoco `runs`."""
    ruta = tmp_path / "dry.db"
    conn = db.conectar(ruta)
    db.upsert_venue(conn, venue)
    run = db.iniciar_run(conn, "full", AHORA)
    eid = _evento(conn)
    db.upsert_fuente(conn, eid, _item(), "h1", AHORA)
    db.registrar_cambio(conn, eid, "alta", None, "Foo Fighters — 2027-02-25", "allaccess", AHORA)
    db.insertar_noticia(
        conn,
        NewsItem(event_id=eid, guid="g1", titulo="t", url="https://x", visto_en=AHORA),
    )
    nid = db.crear_notificacion(conn, event_id=eid, tipo="alta", clave=f"alta:{eid}", mensaje="m", ahora=AHORA)
    db.marcar_notificacion(conn, nid, "enviado")
    db.actualizar_evento(conn, eid, AHORA, estado="posible_cambio")
    db.cerrar_run(conn, run, AHORA, {"fuentes": {}})

    # Otra conexión no ve nada sin confirmar.
    otra = sqlite3.connect(ruta)
    assert otra.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    otra.close()

    conn.rollback()
    assert all(v == 0 for v in db.contar(conn).values())
    conn.close()


def test_foreign_keys_activas(conn):
    # Sin venue cargado no se puede crear el evento.
    with pytest.raises(sqlite3.IntegrityError):
        _evento(conn, venue_id="no_existe")
    with pytest.raises(sqlite3.IntegrityError):
        db.registrar_cambio(conn, 999, "alta", None, "x", "allaccess", AHORA)


# ------------------------------------------------------------------ venues


def test_upsert_venue_inserta_y_actualiza(conn, venue):
    db.upsert_venue(conn, venue)
    db.upsert_venue(conn, venue.model_copy(update={"nombre": "Otro nombre"}))
    filas = conn.execute("SELECT * FROM venues").fetchall()
    assert len(filas) == 1
    assert filas[0]["nombre"] == "Otro nombre"
    assert filas[0]["lat"] == pytest.approx(-34.5453)
    assert "Estadio Mâs Monumental" in filas[0]["alias"]  # JSON sin escapar acentos


# ------------------------------------------------------------------ eventos


def test_insertar_y_obtener_evento(base):
    eid = _evento(base)
    ev = db.obtener_evento(base, eid)
    assert isinstance(ev, Event)
    assert ev.id == eid
    assert ev.venue_id == "monumental"
    assert ev.titulo == "Foo Fighters: TAKE COVER TOUR 2027"
    assert ev.artistas_o_equipos == ["Foo Fighters"]
    assert ev.fecha_hora_inicio == FOO_FIGHTERS
    assert ev.fecha_hora_inicio.utcoffset() == timedelta(hours=-3)
    assert ev.fecha_hora_inicio.tzinfo == TZ
    assert ev.hora_confirmada is True
    assert ev.estado == "confirmado" and ev.confianza == "oficial"
    assert ev.url_entradas == "https://www.allaccess.com.ar/event/foo-fighters"
    assert ev.riesgo_climatico is None
    assert ev.creado_en == ev.actualizado_en == AHORA
    assert db.obtener_evento(base, eid + 100) is None


def test_fecha_guardada_como_iso_con_offset(base):
    eid = _evento(base, fecha_hora_inicio=datetime(2027, 2, 25, 23, 0, tzinfo=timezone.utc))
    texto = base.execute("SELECT fecha_hora_inicio FROM events WHERE id = ?", (eid,)).fetchone()[0]
    assert texto == "2027-02-25T20:00:00-03:00"  # convertido a hora de Buenos Aires
    assert db.obtener_evento(base, eid).fecha_hora_inicio == FOO_FIGHTERS


def test_microsegundos_se_conservan(base):
    """`visto_por_ultima_vez >= ultimo_ok` debe valer cuando ambos son el mismo `ahora`."""
    ahora = AHORA.replace(microsecond=123456)
    eid = _evento(base, ahora=ahora)
    db.upsert_fuente(base, eid, _item(), "h", ahora)
    assert db.ultima_vista_por_fuente(base)["allaccess"] == ahora
    assert db.obtener_evento(base, eid).creado_en == ahora


def test_fecha_sin_zona_falla(base):
    with pytest.raises(ValueError):
        _evento(base, fecha_hora_inicio=datetime(2027, 2, 25, 20, 0))
    with pytest.raises(ValueError):
        db.listar_eventos(base, desde=datetime(2027, 1, 1))


def test_evento_sin_hora_y_sin_participantes(base):
    eid = _evento(
        base,
        titulo="Milo J",
        artistas_o_equipos=[],
        fecha_hora_inicio=MILO_J,
        hora_confirmada=False,
        confianza="secundaria",
        url_entradas=None,
    )
    ev = db.obtener_evento(base, eid)
    assert ev.hora_confirmada is False
    assert ev.artistas_o_equipos == []
    assert ev.url_entradas is None
    assert (ev.fecha_hora_inicio.hour, ev.fecha_hora_inicio.minute) == (0, 0)


def test_actualizar_evento(base):
    eid = _evento(base, hora_confirmada=False, fecha_hora_inicio=datetime(2027, 2, 25, tzinfo=TZ))
    despues = AHORA + timedelta(hours=1)
    db.actualizar_evento(
        base,
        eid,
        despues,
        fecha_hora_inicio=datetime(2027, 2, 26, 21, 30, tzinfo=TZ),
        hora_confirmada=True,
        estado="reprogramado",
        artistas_o_equipos=["Foo Fighters", "Invitado"],
        riesgo_climatico="prob. lluvia 90 %, tormenta",
        url_entradas=None,
    )
    ev = db.obtener_evento(base, eid)
    assert ev.fecha_hora_inicio == datetime(2027, 2, 26, 21, 30, tzinfo=TZ)
    assert ev.hora_confirmada is True
    assert ev.estado == "reprogramado"
    assert ev.artistas_o_equipos == ["Foo Fighters", "Invitado"]
    assert ev.riesgo_climatico == "prob. lluvia 90 %, tormenta"
    assert ev.url_entradas is None
    assert ev.actualizado_en == despues
    assert ev.creado_en == AHORA


def test_actualizar_evento_solo_actualizado_en_y_errores(base):
    eid = _evento(base)
    db.actualizar_evento(base, eid, AHORA + timedelta(minutes=5))
    assert db.obtener_evento(base, eid).actualizado_en == AHORA + timedelta(minutes=5)
    with pytest.raises(ValueError, match="desconocidos"):
        db.actualizar_evento(base, eid, AHORA, creado_en=AHORA)
    with pytest.raises(ValueError):
        db.actualizar_evento(base, eid, AHORA, id=5)
    with pytest.raises(KeyError):
        db.actualizar_evento(base, 9999, AHORA, estado="cancelado")


def _cargar_lista_de_control(conn) -> dict[str, int]:
    ids = {
        "ff": _evento(conn),
        "kg": _evento(conn, titulo="Karol G", artistas_o_equipos=["Karol G"], fecha_hora_inicio=KAROL_G),
        "mj": _evento(conn, titulo="Milo J", artistas_o_equipos=["Milo J"], fecha_hora_inicio=MILO_J,
                      hora_confirmada=False, estado="posible_cambio"),
        "ri": _evento(conn, tipo="partido", titulo="River Plate vs Inter Miami CF",
                      artistas_o_equipos=["River Plate", "Inter Miami CF"],
                      fecha_hora_inicio=RIVER_INTER, hora_confirmada=False),
    }
    for i, noche in enumerate(U2_NOCHES):
        ids[f"u2_{i}"] = _evento(conn, titulo="U2", artistas_o_equipos=["U2"],
                                 fecha_hora_inicio=noche, hora_confirmada=False)
    # Un evento pasado.
    ids["pasado"] = _evento(conn, titulo="Viejo", fecha_hora_inicio=datetime(2026, 11, 1, 21, 0, tzinfo=TZ),
                            estado="finalizado")
    return ids


def test_listar_eventos_ordenado_y_filtros(base, venue):
    ids = _cargar_lista_de_control(base)

    todos = db.listar_eventos(base)
    assert len(todos) == 9
    assert [e.fecha_hora_inicio for e in todos] == sorted(e.fecha_hora_inicio for e in todos)
    assert todos[0].id == ids["pasado"]

    futuros = db.listar_eventos(base, venue_id=venue.id, desde=AHORA)
    assert len(futuros) == 8
    assert [e.titulo for e in futuros][:3] == [
        "River Plate vs Inter Miami CF",
        "Karol G",
        "Foo Fighters: TAKE COVER TOUR 2027",
    ]

    assert [e.id for e in db.listar_eventos(base, tipo="partido")] == [ids["ri"]]
    assert {e.id for e in db.listar_eventos(base, estados=["posible_cambio", "finalizado"])} == {
        ids["mj"], ids["pasado"]
    }
    assert db.listar_eventos(base, estados=[]) == []
    assert db.listar_eventos(base, venue_id="otro") == []

    # `desde` y `hasta` inclusivos.
    marzo = db.listar_eventos(base, desde=U2_NOCHES[0], hasta=U2_NOCHES[-1])
    assert [e.fecha_hora_inicio for e in marzo] == U2_NOCHES


def test_listar_eventos_compara_instantes_no_texto(base):
    """Un `desde` en UTC tiene que compararse como instante, no como texto."""
    _evento(base, fecha_hora_inicio=FOO_FIGHTERS)  # 20:00 −03 = 23:00 UTC
    justo = datetime(2027, 2, 25, 23, 0, tzinfo=timezone.utc)
    un_minuto_despues = justo + timedelta(minutes=1)
    assert len(db.listar_eventos(base, desde=justo)) == 1
    assert db.listar_eventos(base, desde=un_minuto_despues) == []
    assert len(db.listar_eventos(base, hasta=justo)) == 1
    assert db.listar_eventos(base, hasta=justo - timedelta(minutes=1)) == []


def test_eventos_en_dia_local(base):
    ids = _cargar_lista_de_control(base)
    # U2: cuatro noches distintas, cada día devuelve solo la suya.
    assert [e.id for e in db.eventos_en_dia(base, "monumental", date(2027, 3, 25))] == [ids["u2_1"]]
    assert db.eventos_en_dia(base, "monumental", date(2027, 3, 24)) == []
    # Con tolerancia de 1 día, el 24 toca las noches del 23 y del 25.
    assert {e.id for e in db.eventos_en_dia(base, "monumental", date(2027, 3, 24), 1)} == {
        ids["u2_0"], ids["u2_1"]
    }
    assert db.eventos_en_dia(base, "otro", date(2027, 3, 25)) == []


def test_eventos_en_dia_usa_el_dia_local_no_el_utc(base):
    # 23:30 en Buenos Aires = 02:30 UTC del día siguiente.
    eid = _evento(base, fecha_hora_inicio=datetime(2027, 2, 26, 2, 30, tzinfo=timezone.utc))
    assert [e.id for e in db.eventos_en_dia(base, "monumental", date(2027, 2, 25))] == [eid]
    assert db.eventos_en_dia(base, "monumental", date(2027, 2, 26)) == []


# ------------------------------------------------------------------ fuentes por evento


def test_upsert_fuente_inserta_y_buscar(base):
    eid = _evento(base)
    db.upsert_fuente(base, eid, _item(), "hash1", AHORA)
    fila = db.buscar_fuente(base, "allaccess", "123:456")
    assert isinstance(fila, EventSource)
    assert fila.event_id == eid
    assert fila.url == "https://www.allaccess.com.ar/event/foo-fighters"
    assert fila.hash_contenido == "hash1"
    assert fila.fecha_hora_reportada == FOO_FIGHTERS
    assert fila.hora_confirmada is True
    assert fila.titulo_reportado == "Foo Fighters: TAKE COVER TOUR 2027"
    assert fila.estado_reportado == "programado"
    assert fila.visto_por_ultima_vez == AHORA
    assert db.buscar_fuente(base, "allaccess", "otro") is None
    assert db.buscar_fuente(base, "livenation", "123:456") is None


def test_upsert_fuente_actualiza_sin_duplicar(base):
    eid = _evento(base)
    db.upsert_fuente(base, eid, _item(), "hash1", AHORA)
    luego = AHORA + timedelta(hours=1)
    reprogramado = _item(
        inicio=datetime(2027, 2, 26, 21, 0, tzinfo=TZ),
        estado_reportado="reprogramado",
        titulo="Foo Fighters",
        url=None,
    )
    db.upsert_fuente(base, eid, reprogramado, "hash2", luego)
    assert db.contar(base)["event_sources"] == 1
    fila = db.buscar_fuente(base, "allaccess", "123:456")
    assert fila.fecha_hora_reportada == datetime(2027, 2, 26, 21, 0, tzinfo=TZ)
    assert fila.estado_reportado == "reprogramado"
    assert fila.titulo_reportado == "Foo Fighters"
    assert fila.url is None
    assert fila.hash_contenido == "hash2"
    assert fila.visto_por_ultima_vez == luego


def test_upsert_fuente_reasigna_evento(base):
    e1 = _evento(base)
    e2 = _evento(base, titulo="Otro")
    db.upsert_fuente(base, e1, _item(), "h", AHORA)
    db.upsert_fuente(base, e2, _item(), "h", AHORA)
    assert db.fuentes_de(base, e1) == []
    assert [f.event_id for f in db.fuentes_de(base, e2)] == [e2]


def test_fuentes_de_varias_fuentes(base):
    eid = _evento(base)
    db.upsert_fuente(base, eid, _item(), "a", AHORA)
    db.upsert_fuente(
        base, eid,
        _item(fuente="livenation", id_externo="9001", hora_confirmada=False,
              inicio=datetime(2027, 2, 25, tzinfo=TZ), titulo="Foo Fighters"),
        "b", AHORA,
    )
    db.upsert_fuente(
        base, eid,
        _item(fuente="indiehoy", id_externo="uid-ff@indiehoy", hora_confirmada=False,
              inicio=datetime(2027, 2, 25, tzinfo=TZ), titulo="Foo Fighters en Argentina"),
        "c", AHORA,
    )
    filas = db.fuentes_de(base, eid)
    assert {f.fuente for f in filas} == {"allaccess", "livenation", "indiehoy"}
    ln = next(f for f in filas if f.fuente == "livenation")
    assert ln.hora_confirmada is False
    assert ln.fecha_hora_reportada == datetime(2027, 2, 25, tzinfo=TZ)


def test_ultima_vista_por_fuente(base):
    assert db.ultima_vista_por_fuente(base) == {}
    e1 = _evento(base)
    e2 = _evento(base, titulo="Karol G", fecha_hora_inicio=KAROL_G)
    db.upsert_fuente(base, e1, _item(id_externo="a"), "h", AHORA)
    db.upsert_fuente(base, e2, _item(id_externo="b"), "h", AHORA + timedelta(hours=2))
    db.upsert_fuente(base, e1, _item(fuente="livenation", id_externo="1"), "h", AHORA + timedelta(hours=1))
    vistas = db.ultima_vista_por_fuente(base)
    assert vistas == {
        "allaccess": AHORA + timedelta(hours=2),
        "livenation": AHORA + timedelta(hours=1),
    }
    assert all(v.tzinfo is not None for v in vistas.values())


# ------------------------------------------------------------------ historial de cambios


def test_registrar_y_leer_cambios(base):
    eid = _evento(base)
    c1 = db.registrar_cambio(base, eid, "alta", None, "Foo Fighters — 2027-02-25T20:00:00-03:00", "allaccess", AHORA)
    luego = AHORA + timedelta(days=1)
    c2 = db.registrar_cambio(
        base, eid, "fecha_hora_inicio", FOO_FIGHTERS, datetime(2027, 2, 26, 20, 0, tzinfo=TZ), "allaccess", luego
    )
    cambios = db.cambios_de(base, eid)
    assert [c.id for c in cambios] == [c1, c2]
    assert all(isinstance(c, EventChange) for c in cambios)
    assert cambios[0].valor_anterior is None
    assert cambios[1].valor_anterior == "2027-02-25T20:00:00-03:00"
    assert cambios[1].valor_nuevo == "2027-02-26T20:00:00-03:00"
    assert cambios[1].detectado_en == luego

    assert db.obtener_cambio(base, c2).campo == "fecha_hora_inicio"
    assert db.obtener_cambio(base, 9999) is None
    assert db.cambios_de(base, eid + 1) == []


def test_cambios_desde(base):
    e1 = _evento(base)
    e2 = _evento(base, titulo="U2", fecha_hora_inicio=U2_NOCHES[0])
    viejo = db.registrar_cambio(base, e1, "alta", None, "x", "allaccess", AHORA - timedelta(days=10))
    nuevo2 = db.registrar_cambio(base, e2, "estado", "confirmado", "posible_cambio", "google_news", AHORA + timedelta(hours=1))
    nuevo1 = db.registrar_cambio(base, e1, "hora", None, "20:00", "allaccess", AHORA)
    ids = [c.id for c in db.cambios_desde(base, AHORA - timedelta(days=7))]
    assert ids == [nuevo1, nuevo2]  # ordenados por detección
    assert viejo not in ids
    # Inclusivo y comparando instantes aunque `desde` venga en UTC.
    assert [c.id for c in db.cambios_desde(base, AHORA.astimezone(timezone.utc))] == [nuevo1, nuevo2]


# ------------------------------------------------------------------ noticias


def _noticia(eid, guid="CBMiYWh0dHBzOi8v", **kw) -> NewsItem:
    datos = dict(
        event_id=eid,
        guid=guid,
        titulo="Foo Fighters en River: cambian el horario del show",
        url="https://news.google.com/rss/articles/CBMiYWh0dHBzOi8v",
        medio="Clarín",
        publicado_en=datetime(2027, 2, 20, 10, 30, tzinfo=TZ),
        keywords_detectadas=["horario"],
        visto_en=AHORA,
    )
    datos.update(kw)
    return NewsItem(**datos)


def test_insertar_noticia_y_duplicado(base):
    eid = _evento(base)
    nid = db.insertar_noticia(base, _noticia(eid))
    assert isinstance(nid, int)
    assert db.insertar_noticia(base, _noticia(eid, titulo="otro título")) is None
    # El mismo guid en otro evento sí entra.
    e2 = _evento(base, titulo="U2", fecha_hora_inicio=U2_NOCHES[0])
    assert db.insertar_noticia(base, _noticia(e2)) is not None

    noticias = db.noticias_de(base, eid)
    assert len(noticias) == 1
    n = noticias[0]
    assert isinstance(n, NewsItem)
    assert n.id == nid
    assert n.titulo == "Foo Fighters en River: cambian el horario del show"
    assert n.medio == "Clarín"
    assert n.keywords_detectadas == ["horario"]
    assert n.publicado_en == datetime(2027, 2, 20, 10, 30, tzinfo=TZ)
    assert n.visto_en == AHORA


def test_noticia_sin_fecha_ni_medio(base):
    eid = _evento(base)
    db.insertar_noticia(base, _noticia(eid, guid="g2", medio=None, publicado_en=None, keywords_detectadas=[]))
    n = db.noticias_de(base, eid)[0]
    assert n.medio is None and n.publicado_en is None and n.keywords_detectadas == []


# ------------------------------------------------------------------ notificaciones


def test_notificaciones_clave_unica_y_estados(base):
    eid = _evento(base)
    n1 = db.crear_notificacion(base, event_id=eid, tipo="alta", clave=f"alta:{eid}", mensaje="Nuevo: Foo Fighters", ahora=AHORA)
    assert isinstance(n1, int)
    assert db.crear_notificacion(base, event_id=eid, tipo="alta", clave=f"alta:{eid}", mensaje="otra", ahora=AHORA) is None
    n2 = db.crear_notificacion(base, event_id=None, tipo="prueba", clave="prueba:1", mensaje="hola", ahora=AHORA)

    pendientes = db.notificaciones_pendientes(base)
    assert [n.id for n in pendientes] == [n1, n2]
    assert all(isinstance(n, Notification) for n in pendientes)
    assert pendientes[0].telegram_estado == "pendiente"
    assert pendientes[0].mensaje == "Nuevo: Foo Fighters"
    assert pendientes[1].event_id is None

    db.marcar_notificacion(base, n1, "enviado")
    assert [n.id for n in db.notificaciones_pendientes(base)] == [n2]
    db.marcar_notificacion(base, n2, "omitido")
    assert db.notificaciones_pendientes(base) == []
    assert db.contar(base)["notifications"] == 2
    with pytest.raises(ValueError):
        db.marcar_notificacion(base, n1, "leido")


# ------------------------------------------------------------------ corridas


def test_runs_ultimo_cerrado(conn):
    assert db.ultimo_run(conn, "full") is None
    r1 = db.iniciar_run(conn, "full", AHORA)
    assert db.ultimo_run(conn, "full") is None  # abierto: no cuenta
    db.cerrar_run(conn, r1, AHORA + timedelta(minutes=2), {"fuentes": {"allaccess": {"estado": "ok", "items": 4}}})
    r2 = db.iniciar_run(conn, "full", AHORA + timedelta(hours=1))  # queda abierto
    w = db.iniciar_run(conn, "watch", AHORA)
    db.cerrar_run(conn, w, AHORA + timedelta(minutes=1), {"fuentes": {}, "vigilados": 3})

    ultimo = db.ultimo_run(conn, "full")
    assert ultimo == {
        "id": r1,
        "tipo": "full",
        "inicio": AHORA,
        "fin": AHORA + timedelta(minutes=2),
        "resultado": {"fuentes": {"allaccess": {"estado": "ok", "items": 4}}},
    }
    assert ultimo["id"] != r2
    assert db.ultimo_run(conn, "watch")["resultado"]["vigilados"] == 3
    assert db.contar(conn)["runs"] == 3

    db.cerrar_run(conn, r2, AHORA + timedelta(hours=1, minutes=3), {"ok": True})
    assert db.ultimo_run(conn, "full")["id"] == r2


def test_cerrar_run_tolera_valores_no_json(conn):
    r = db.iniciar_run(conn, "full", AHORA)
    db.cerrar_run(conn, r, AHORA, {"cuando": AHORA, "error": None, "duracion_s": 1.5})
    res = db.ultimo_run(conn, "full")["resultado"]
    assert res["cuando"] == str(AHORA)
    assert res["error"] is None and res["duracion_s"] == 1.5


# ------------------------------------------------------------------ reintento de errores


def test_notificaciones_pendientes_reintenta_errores_recientes(base):
    hace_4_dias = db.crear_notificacion(base, event_id=None, tipo="alta", clave="a:viejo",
                                        mensaje="viejo", ahora=AHORA - timedelta(days=4))
    justo_3_dias = db.crear_notificacion(base, event_id=None, tipo="alta", clave="a:limite",
                                         mensaje="límite", ahora=AHORA - timedelta(days=3))
    ayer = db.crear_notificacion(base, event_id=None, tipo="cambio", clave="c:ayer",
                                 mensaje="ayer", ahora=AHORA - timedelta(days=1))
    pendiente = db.crear_notificacion(base, event_id=None, tipo="alta", clave="a:pend",
                                      mensaje="pendiente", ahora=AHORA - timedelta(days=10))
    enviada = db.crear_notificacion(base, event_id=None, tipo="alta", clave="a:env",
                                    mensaje="enviada", ahora=AHORA)
    for n in (hace_4_dias, justo_3_dias, ayer):
        db.marcar_notificacion(base, n, "error")
    db.marcar_notificacion(base, enviada, "enviado")

    # sin el parámetro: solo las pendientes, como siempre
    assert [n.id for n in db.notificaciones_pendientes(base)] == [pendiente]
    assert [n.id for n in db.notificaciones_pendientes(base, reintentar_errores_desde=None)] == [pendiente]
    # con el parámetro: también las `error` creadas desde ese momento (inclusive), en orden de id
    desde = AHORA - timedelta(days=3)
    reintento = db.notificaciones_pendientes(base, reintentar_errores_desde=desde)
    assert [n.id for n in reintento] == [justo_3_dias, ayer, pendiente]
    assert {n.id: n.telegram_estado for n in reintento}[ayer] == "error"
    # se compara como instante: el mismo momento en UTC da lo mismo
    en_utc = desde.astimezone(timezone.utc)
    assert [n.id for n in db.notificaciones_pendientes(base, reintentar_errores_desde=en_utc)] == [
        justo_3_dias, ayer, pendiente
    ]
    with pytest.raises(ValueError):
        db.notificaciones_pendientes(base, reintentar_errores_desde=datetime(2026, 12, 1))


# ------------------------------------------------------------------ referencias y resultados ejecutados


def _run(conn, tipo, inicio, resultado, *, cerrar=True, dur=timedelta(seconds=30)):
    rid = db.iniciar_run(conn, tipo, inicio)
    if cerrar:
        db.cerrar_run(conn, rid, inicio + dur, resultado)
    return rid


def _f(estado, **kw):
    return {"estado": estado, "items": kw.pop("items", 0), "total_parseados": 0, "error": None,
            "detalle": None, "duracion_s": 0.0, "requests": 0, **kw}


def test_texto_de_fecha_ida_y_vuelta_exacta(conn):
    ahora = datetime(2026, 12, 12, 5, 0, 0, 654321, tzinfo=timezone.utc)
    texto = db.texto_de_fecha(ahora)
    assert texto == "2026-12-12T02:00:00.654321-03:00"
    _run(conn, "full", AHORA, {"referencia": texto, "fuentes": {"allaccess": _f("ok")}})
    leida = db.referencias_por_fuente(conn, ("ok",))["allaccess"]
    assert leida == ahora and leida.microsecond == 654321


def test_referencias_por_fuente(conn):
    t1, t2, t3 = AHORA, AHORA + timedelta(days=1), AHORA + timedelta(days=2)
    _run(conn, "full", t1, {"referencia": db.texto_de_fecha(t1),
                            "fuentes": {"a": _f("ok"), "b": _f("ok"), "c": _f("ok")}})
    _run(conn, "full", t2, {"referencia": db.texto_de_fecha(t2),
                            "fuentes": {"a": _f("sin_eventos_venue"), "b": _f("error"),
                                        "c": _f("deshabilitada", detalle="omitida")}})
    # corrida vieja sin referencia: se ignora aunque la fuente haya respondido
    _run(conn, "full", t3, {"fuentes": {"a": _f("ok"), "b": _f("ok")}})
    # abierta (sin cerrar) y de otro tipo: no cuentan
    _run(conn, "full", t3 + timedelta(hours=1),
         {"referencia": db.texto_de_fecha(t3), "fuentes": {"b": _f("ok")}}, cerrar=False)
    _run(conn, "watch", t3, {"referencia": db.texto_de_fecha(t3), "fuentes": {"c": _f("ok")}})
    refs = db.referencias_por_fuente(conn, ("ok", "sin_eventos_venue"))
    assert refs == {"a": t2, "b": t1, "c": t1}
    assert db.referencias_por_fuente(conn, ("error",)) == {"b": t2}


def test_referencias_por_fuente_tolera_resultados_raros(conn):
    rid = db.iniciar_run(conn, "full", AHORA)
    conn.execute("UPDATE runs SET fin = ?, resultado = ? WHERE id = ?",
                 (db.texto_de_fecha(AHORA), "no es json", rid))
    _run(conn, "full", AHORA, {"referencia": "fecha rota", "fuentes": {"a": _f("ok")}})
    _run(conn, "full", AHORA, {"referencia": db.texto_de_fecha(AHORA), "fuentes": ["a"]})
    assert db.referencias_por_fuente(conn, ("ok",)) == {}
    # la corrida con referencia ilegible igual tiene un resultado ejecutado válido
    assert set(db.ultimo_resultado_por_fuente(conn, "full")) == {"a"}


def test_ultimo_resultado_por_fuente(conn):
    t1, t2 = AHORA, AHORA + timedelta(days=1)
    r1 = _run(conn, "full", t1, {"fuentes": {"allaccess": _f("ok", items=4), "espn": _f("ok"),
                                             "api_football": _f("deshabilitada")}})
    r2 = _run(conn, "full", t2, {"fuentes": {"allaccess": _f("deshabilitada", detalle="omitida"),
                                             "espn": _f("error", error="HttpError: 503"),
                                             "api_football": _f("deshabilitada")}})
    _run(conn, "full", t2 + timedelta(hours=1), {"fuentes": {"allaccess": _f("vacia")}}, cerrar=False)
    w = _run(conn, "watch", t2, {"fuentes": {"google_news": _f("ok")}})

    ej = db.ultimo_resultado_por_fuente(conn, "full")
    assert set(ej) == {"allaccess", "espn"}  # api_football nunca se ejecutó
    assert ej["allaccess"]["run_id"] == r1 and ej["allaccess"]["resultado"]["items"] == 4
    assert ej["allaccess"]["inicio"] == t1 and ej["allaccess"]["fin"] == t1 + timedelta(seconds=30)
    assert ej["espn"]["run_id"] == r2 and ej["espn"]["resultado"]["estado"] == "error"
    assert ej["espn"]["fin"] == t2 + timedelta(seconds=30)
    watch = db.ultimo_resultado_por_fuente(conn, "watch")
    assert set(watch) == {"google_news"} and watch["google_news"]["run_id"] == w
    assert db.ultimo_resultado_por_fuente(conn, "otro") == {}
