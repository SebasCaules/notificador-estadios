"""Tests de `notificador.changes` y `notificador.notificaciones` (reglas 4 a 9 del plan).

Se arman los eventos con `dedup.consolidar` sobre ítems con los datos reales de
Foo Fighters (AllAccess 25/02 20:00, Live Nation y DF sin hora, Indie Hoy secundaria)
y se simula lo que cambia en las corridas siguientes.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from conftest import AHORA, TZ
from notificador import changes, db, dedup, notificaciones
from notificador.models import NewsItem, RiesgoClima
from test_dedup import AA, dia, item

H1 = AHORA + timedelta(hours=1)
H2 = AHORA + timedelta(hours=2)


def ff_items(**cambios_allaccess) -> list:
    aa = dict(inicio=dia(2027, 2, 25, 20), hora=True, estado="programado")
    aa.update(cambios_allaccess)
    return [
        item("allaccess", "18337:239575", "Foo Fighters", aa["inicio"], aa["hora"],
             participantes=["Foo Fighters"], estado=aa["estado"], url_entradas=AA + "foo-fighters"),
        item("livenation", "1690280", "Foo Fighters: TAKE COVER TOUR 2027", dia(2027, 2, 25), False,
             participantes=["Foo Fighters"], url_entradas=AA + "foo-fighters"),
        item("df_entertainment", "foo-fighters:2027-02-25", "Foo Fighters", dia(2027, 2, 25), False,
             participantes=["Foo Fighters"]),
        item("indiehoy", "14061@indiehoy.com", "Foo Fighters en Argentina", dia(2027, 2, 25), False,
             participantes=["Foo Fighters"]),
    ]


def todas_ok(items, ahora) -> dict[str, datetime]:
    """`ultimo_ok` como lo arma el pipeline cuando todas las fuentes de `items` respondieron."""
    return {i.fuente: ahora for i in items}


def un_evento(conn, venue):
    (ev,) = db.listar_eventos(conn, venue_id=venue.id)
    return ev


def local(dt: datetime) -> str:
    return dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M")


@pytest.fixture
def ff(conn, venue):
    """Foo Fighters consolidado en la primera corrida; devuelve su id."""
    xs = ff_items()
    r = dedup.consolidar(conn, xs, venue, AHORA, ultimo_ok=todas_ok(xs, AHORA))
    assert len(r.nuevos) == 1
    return r.nuevos[0]


# ------------------------------------------------------------------ regla 5: canónico


def test_reprogramacion_un_solo_registro(conn, venue, ff):
    notifs = db.contar(conn)["notifications"]
    xs = ff_items(inicio=dia(2027, 2, 26, 20))
    r = dedup.consolidar(conn, xs, venue, H1, ultimo_ok=todas_ok(xs, H1))
    assert r.nuevos == [] and r.tocados == [ff]
    ev = db.obtener_evento(conn, ff)
    assert local(ev.fecha_hora_inicio) == "2027-02-26 20:00" and ev.hora_confirmada
    assert ev.estado == "reprogramado"
    (cid,) = r.cambios
    cambio = db.obtener_cambio(conn, cid)
    assert cambio.campo == "fecha_hora_inicio" and cambio.fuente == "allaccess"
    assert cambio.valor_anterior == "2027-02-25T20:00:00-03:00"
    assert cambio.valor_nuevo == "2027-02-26T20:00:00-03:00"
    assert [c.campo for c in db.cambios_de(conn, ff)] == ["alta", "fecha_hora_inicio"]
    assert db.contar(conn)["notifications"] == notifs + 1
    n = db.notificaciones_pendientes(conn)[-1]
    assert n.clave == f"cambio:{cid}" and n.tipo == "cambio"
    assert "Reprogramado" in n.mensaje and "25/02/2027 20:00" in n.mensaje and "26/02/2027 20:00" in n.mensaje
    # tercera corrida igual: nada nuevo
    r3 = dedup.consolidar(conn, xs, venue, H2, ultimo_ok=todas_ok(xs, H2))
    assert r3.cambios == [] and db.contar(conn)["notifications"] == notifs + 1


def test_cambio_de_hora_confirmada_es_reprogramacion(conn, venue, ff):
    xs = ff_items(inicio=dia(2027, 2, 25, 21, 30))
    r = dedup.consolidar(conn, xs, venue, H1, ultimo_ok=todas_ok(xs, H1))
    (cid,) = r.cambios
    assert db.obtener_cambio(conn, cid).campo == "fecha_hora_inicio"
    ev = db.obtener_evento(conn, ff)
    assert local(ev.fecha_hora_inicio) == "2027-02-25 21:30" and ev.estado == "reprogramado"


def test_hora_a_confirmar_pasa_a_confirmada(conn, venue):
    sin_hora = ff_items(inicio=dia(2027, 2, 25), hora=False)
    r = dedup.consolidar(conn, sin_hora, venue, AHORA, ultimo_ok=todas_ok(sin_hora, AHORA))
    (ev_id,) = r.nuevos
    assert not db.obtener_evento(conn, ev_id).hora_confirmada
    xs = ff_items()
    r2 = dedup.consolidar(conn, xs, venue, H1, ultimo_ok=todas_ok(xs, H1))
    (cid,) = r2.cambios
    cambio = db.obtener_cambio(conn, cid)
    assert cambio.campo == "hora" and cambio.fuente == "allaccess"
    ev = db.obtener_evento(conn, ev_id)
    assert ev.estado == "confirmado", "confirmar la hora no cambia el estado"
    assert local(ev.fecha_hora_inicio) == "2027-02-25 20:00" and ev.hora_confirmada
    assert "Hora confirmada" in db.notificaciones_pendientes(conn)[-1].mensaje


def test_hora_de_fuente_menor_si_la_principal_no_la_tiene(conn, venue):
    """Día de la fila que manda; hora de la siguiente oficial con hora ese mismo día."""
    xs = [
        item("allaccess", "a", "Foo Fighters", dia(2027, 2, 25), False),
        item("livenation", "b", "Foo Fighters", dia(2027, 2, 25, 20), True),
        item("df_entertainment", "c", "Foo Fighters", dia(2027, 2, 24, 18), True),  # otro día: no cuenta
    ]
    dedup.consolidar(conn, xs, venue, AHORA, ultimo_ok=todas_ok(xs, AHORA))
    eventos = db.listar_eventos(conn, venue_id=venue.id)
    ev = next(e for e in eventos if local(e.fecha_hora_inicio).startswith("2027-02-25"))
    assert local(ev.fecha_hora_inicio) == "2027-02-25 20:00" and ev.hora_confirmada


def test_no_se_pierde_la_hora_si_el_dia_no_cambia(conn, venue, ff):
    """AllAccess sigue listando el show pero ya sin hora: se conserva las 20:00."""
    xs = ff_items(inicio=dia(2027, 2, 25), hora=False)
    r = dedup.consolidar(conn, xs, venue, H1, ultimo_ok=todas_ok(xs, H1))
    assert r.cambios == []
    ev = db.obtener_evento(conn, ff)
    assert local(ev.fecha_hora_inicio) == "2027-02-25 20:00" and ev.hora_confirmada
    assert ev.estado == "confirmado"


def test_fuente_caida_no_borra_lo_que_informo(conn, venue, ff):
    """AllAccess da error (no entrega ítems y su ultimo_ok no avanza): su fila sigue vigente."""
    xs = [i for i in ff_items() if i.fuente != "allaccess"]
    ok = todas_ok(xs, H1) | {"allaccess": AHORA}
    r = dedup.consolidar(conn, xs, venue, H1, ultimo_ok=ok)
    assert r.cambios == []
    ev = db.obtener_evento(conn, ff)
    assert local(ev.fecha_hora_inicio) == "2027-02-25 20:00"
    assert changes.eventos_no_listados(conn, venue, H1, ok) == []


def test_fuente_ok_que_deja_de_listar_no_cuenta(conn, venue, ff):
    """AllAccess respondió bien pero ya no lista el show: manda Live Nation, la hora se
    conserva (mismo día) y no hay cambios."""
    xs = [i for i in ff_items() if i.fuente != "allaccess"]
    ok = todas_ok(xs, H1) | {"allaccess": H1}
    r = dedup.consolidar(conn, xs, venue, H1, ultimo_ok=ok)
    assert r.cambios == []
    ev = db.obtener_evento(conn, ff)
    assert local(ev.fecha_hora_inicio) == "2027-02-25 20:00" and ev.titulo == "Foo Fighters: TAKE COVER TOUR 2027"
    vigentes = changes.filas_vigentes(conn, ff, venue, ok)
    assert "allaccess" not in {f.fuente for f in vigentes}


def test_titulo_y_participantes_de_la_fila_que_manda(conn, venue):
    xs = [item("livenation", "b", "Foo Fighters: TAKE COVER TOUR 2027", dia(2027, 2, 25), False,
               participantes=["Foo Fighters"])]
    r = dedup.consolidar(conn, xs, venue, AHORA, ultimo_ok=todas_ok(xs, AHORA))
    (ev_id,) = r.nuevos
    xs2 = xs + [item("allaccess", "a", "Foo Fighters", dia(2027, 2, 25, 20), True,
                     participantes=["Foo Fighters", "Invitado"])]
    r2 = dedup.consolidar(conn, xs2, venue, H1, ultimo_ok=todas_ok(xs2, H1))
    ev = db.obtener_evento(conn, ev_id)
    assert ev.titulo == "Foo Fighters" and ev.artistas_o_equipos == ["Foo Fighters", "Invitado"]
    # solo la hora deja registro; título y participantes cambian en silencio
    assert [db.obtener_cambio(conn, c).campo for c in r2.cambios] == ["hora"]


def test_estado_oficial_cancelado(conn, venue, ff):
    xs = ff_items(estado="cancelado")
    r = dedup.consolidar(conn, xs, venue, H1, ultimo_ok=todas_ok(xs, H1))
    (cid,) = r.cambios
    cambio = db.obtener_cambio(conn, cid)
    assert (cambio.campo, cambio.valor_anterior, cambio.valor_nuevo, cambio.fuente) == (
        "estado", "confirmado", "cancelado", "allaccess"
    )
    assert db.obtener_evento(conn, ff).estado == "cancelado"
    assert "cancelado" in db.notificaciones_pendientes(conn)[-1].mensaje
    r2 = dedup.consolidar(conn, xs, venue, H2, ultimo_ok=todas_ok(xs, H2))
    assert r2.cambios == []


def test_estado_reportado_por_secundaria_no_cuenta(conn, venue, ff):
    xs = ff_items()
    xs[-1] = xs[-1].model_copy(update={"estado_reportado": "suspendido"})  # Indie Hoy
    r = dedup.consolidar(conn, xs, venue, H1, ultimo_ok=todas_ok(xs, H1))
    assert r.cambios == [] and db.obtener_evento(conn, ff).estado == "confirmado"


def test_reprogramado_con_estado_reprogramado_un_solo_registro(conn, venue, ff):
    xs = ff_items(inicio=dia(2027, 2, 26, 20), estado="reprogramado")
    r = dedup.consolidar(conn, xs, venue, H1, ultimo_ok=todas_ok(xs, H1))
    assert [db.obtener_cambio(conn, c).campo for c in r.cambios] == ["fecha_hora_inicio"]


def test_secundaria_que_luego_asciende(conn, venue):
    """Milo J aparece primero solo en Indie Hoy; después lo publica AllAccess con hora."""
    ih = [item("indiehoy", "14703@indiehoy.com", "Milo J en River", dia(2027, 6, 5), False,
               participantes=["Milo J"])]
    r = dedup.consolidar(conn, ih, venue, AHORA, ultimo_ok=todas_ok(ih, AHORA))
    (ev_id,) = r.nuevos
    ev = db.obtener_evento(conn, ev_id)
    assert ev.confianza == "secundaria" and ev.titulo == "Milo J en River"
    xs = ih + [item("allaccess", "20499:1", "Milo J", dia(2027, 6, 5, 21), True,
                    participantes=["Milo J"], url_entradas=AA + "milo-j-5-de-junio")]
    r2 = dedup.consolidar(conn, xs, venue, H1, ultimo_ok=todas_ok(xs, H1))
    assert r2.nuevos == []
    campos = [db.obtener_cambio(conn, c).campo for c in r2.cambios]
    assert sorted(campos) == ["confianza", "hora"]
    ev = db.obtener_evento(conn, ev_id)
    assert ev.confianza == "oficial" and ev.titulo == "Milo J" and ev.hora_confirmada
    assert ev.url_entradas == AA + "milo-j-5-de-junio"
    assert ev.estado == "confirmado"
    assert db.contar(conn)["notifications"] == 1 + 2


def test_oficial_nunca_baja_a_secundaria(conn, venue, ff):
    """Ninguna oficial lo lista: el evento no cambia y queda en `eventos_no_listados`."""
    xs = [i for i in ff_items() if i.fuente == "indiehoy"]
    xs[0] = xs[0].model_copy(update={"inicio": dia(2027, 2, 27)})
    ok = {"allaccess": H1, "livenation": H1, "df_entertainment": H1, "indiehoy": H1}
    r = dedup.consolidar(conn, xs, venue, H1, ultimo_ok=ok)
    assert r.cambios == []
    ev = db.obtener_evento(conn, ff)
    assert ev.confianza == "oficial" and local(ev.fecha_hora_inicio) == "2027-02-25 20:00"
    assert changes.eventos_no_listados(conn, venue, H1, ok) == [ff]


def test_sin_filas_vigentes_no_se_toca(conn, venue, ff):
    ok = {f: H1 for f in ("allaccess", "livenation", "df_entertainment", "indiehoy")}
    antes = db.obtener_evento(conn, ff)
    assert changes.aplicar_canonico(conn, ff, venue, H1, ultimo_ok=ok) == []
    assert db.obtener_evento(conn, ff) == antes


def test_aplicar_canonico_es_nuevo_no_registra(conn, venue, ff):
    # se fuerza una diferencia y se recalcula como si fuera nuevo
    db.actualizar_evento(conn, ff, H1, fecha_hora_inicio=dia(2027, 2, 24), hora_confirmada=False)
    assert changes.aplicar_canonico(conn, ff, venue, H1, es_nuevo=True) == []
    ev = db.obtener_evento(conn, ff)
    assert local(ev.fecha_hora_inicio) == "2027-02-25 20:00" and ev.estado == "confirmado"
    assert [c.campo for c in db.cambios_de(conn, ff)] == ["alta"]


def test_aplicar_canonico_ultimo_ok_por_defecto(conn, venue, ff):
    """Sin `ultimo_ok` usa la última vista de cada fuente: todas vigentes, sin cambios."""
    assert changes.aplicar_canonico(conn, ff, venue, H1) == []


def test_fuente_deshabilitada_no_cuenta(conn, venue, ff):
    fuentes = [f.model_copy(update={"habilitada": False}) if f.id == "allaccess" else f
               for f in venue.fuentes]
    v2 = venue.model_copy(update={"fuentes": fuentes})
    assert "allaccess" not in {f.fuente for f in changes.filas_vigentes(conn, ff, v2, None)}


# ------------------------------------------------------------------ regla 6: finalizados


def test_marcar_finalizados(conn, venue):
    xs = [
        item("allaccess", "con-hora", "Airbag", dia(2026, 12, 11, 20), True),       # terminó 23:00 del 11
        item("allaccess", "sin-hora", "Ciro y los Persas", dia(2026, 12, 11), False),          # sin hora: termina el 12 a las 03:00
        item("allaccess", "hoy", "Divididos", dia(2026, 12, 12), False),               # hoy: todavía no
        item("allaccess", "futuro", "Babasónicos", dia(2026, 12, 20, 21), True),
        item("espn", "partido", "River Plate vs Independiente", dia(2026, 12, 11, 23, 30), True,
             tipo="partido"),                                                       # 23:30 + 2 h = 01:30 del 12
    ]
    dedup.consolidar(conn, xs, venue, AHORA - timedelta(days=5))
    ids = {f.id_externo: f.event_id for e in db.listar_eventos(conn) for f in db.fuentes_de(conn, e.id)}
    notifs = db.contar(conn)["notifications"]
    marcados = changes.marcar_finalizados(conn, venue, AHORA)  # 12/12 02:00
    assert sorted(marcados) == sorted([ids["con-hora"], ids["partido"]])
    ev = db.obtener_evento(conn, ids["con-hora"])
    assert ev.estado == "finalizado"
    ultimo = db.cambios_de(conn, ev.id)[-1]
    assert (ultimo.campo, ultimo.valor_anterior, ultimo.valor_nuevo, ultimo.fuente) == (
        "estado", "confirmado", "finalizado", "sistema"
    )
    assert db.contar(conn)["notifications"] == notifs, "finalizar no notifica"
    # más tarde cae el de sin hora; los ya finalizados no se repiten
    assert changes.marcar_finalizados(conn, venue, AHORA + timedelta(hours=2)) == [ids["sin-hora"]]
    assert changes.marcar_finalizados(conn, venue, AHORA + timedelta(hours=3)) == []


def test_marcar_finalizados_respeta_cancelados(conn, venue):
    xs = [item("allaccess", "x", "Show", dia(2026, 12, 1, 20), True, estado="cancelado")]
    dedup.consolidar(conn, xs, venue, AHORA - timedelta(days=30))
    (ev,) = db.listar_eventos(conn)
    assert ev.estado == "cancelado"
    assert changes.marcar_finalizados(conn, venue, AHORA) == []


# ------------------------------------------------------------------ regla 7: posible cambio


def noticia(ev_id: int, guid: str = "SINTETICO-1") -> NewsItem:
    return NewsItem(
        event_id=ev_id,
        guid=guid,
        titulo="Foo Fighters en River: el show fue suspendido por tormenta y habrá nueva fecha",
        url=f"https://news.google.com/rss/articles/{guid}?oc=5",
        medio="Medio de Prueba",
        keywords_detectadas=["suspendido", "tormenta", "nueva fecha"],
        visto_en=H1,
    )


def test_marcar_posible_cambio(conn, venue, ff):
    antes = db.obtener_evento(conn, ff)
    notifs = db.contar(conn)["notifications"]
    cid = changes.marcar_posible_cambio(conn, ff, noticia(ff), H1)
    assert cid is not None
    cambio = db.obtener_cambio(conn, cid)
    assert (cambio.campo, cambio.valor_anterior, cambio.valor_nuevo, cambio.fuente) == (
        "estado", "confirmado", "posible_cambio", "google_news"
    )
    ev = db.obtener_evento(conn, ff)
    assert ev.estado == "posible_cambio"
    assert ev.fecha_hora_inicio == antes.fecha_hora_inicio, "una noticia nunca cambia la fecha"
    assert db.contar(conn)["notifications"] == notifs, "la notificación la crea notificar_noticia"
    assert changes.marcar_posible_cambio(conn, ff, noticia(ff, "OTRA"), H2) is None


# ------------------------------------------------------------------ regla 8: riesgo


def test_registrar_riesgo(conn, venue, ff):
    tormenta = RiesgoClima(hay_riesgo=True, resumen="prob. lluvia 90 %, 96 mm, ráfagas 72 km/h, tormenta",
                           tormenta=True, horas_evaluadas=10)
    assert changes.registrar_riesgo(conn, ff, tormenta, H1) is True
    assert db.obtener_evento(conn, ff).riesgo_climatico == tormenta.resumen
    assert changes.registrar_riesgo(conn, ff, tormenta, H2) is False  # mismo texto
    otro = tormenta.model_copy(update={"resumen": "prob. lluvia 70 %"})
    assert changes.registrar_riesgo(conn, ff, otro, H2) is True
    sin = RiesgoClima(hay_riesgo=False, horas_evaluadas=10)
    assert changes.registrar_riesgo(conn, ff, sin, H2) is False
    assert db.obtener_evento(conn, ff).riesgo_climatico is None
    assert changes.registrar_riesgo(conn, ff, sin, H2) is False


# ------------------------------------------------------------------ regla 9: no listados


def test_eventos_no_listados_solo_futuros_y_oficiales(conn, venue):
    xs = [
        item("allaccess", "pasado", "Show viejo", dia(2026, 12, 1, 20), True),
        item("allaccess", "futuro", "Show nuevo", dia(2027, 1, 10, 20), True),
        item("indiehoy", "sec", "Show secundario", dia(2027, 1, 11), False),
    ]
    dedup.consolidar(conn, xs, venue, AHORA - timedelta(days=20))
    ok = {"allaccess": AHORA, "indiehoy": AHORA}  # respondieron hoy y no listaron nada
    ids = {f.id_externo: f.event_id for e in db.listar_eventos(conn) for f in db.fuentes_de(conn, e.id)}
    assert changes.eventos_no_listados(conn, venue, AHORA, ok) == [ids["futuro"]]
    # sin ultimo_ok: la última vista de cada fuente → todas vigentes
    assert changes.eventos_no_listados(conn, venue, AHORA) == []


# ------------------------------------------------------------------ notificaciones


def test_notificaciones_claves_y_dedup(conn, venue, ff):
    ev = db.obtener_evento(conn, ff)
    assert notificaciones.notificar_alta(conn, ev, H1) is None  # ya la creó consolidar
    alta = next(n for n in db.notificaciones_pendientes(conn) if n.clave == f"alta:{ff}")
    assert "Foo Fighters" in alta.mensaje and "jue 25/02/2027 20:00" in alta.mensaje
    assert AA + "foo-fighters" in alta.mensaje

    cid = changes.marcar_posible_cambio(conn, ff, noticia(ff), H1)
    cambio = db.obtener_cambio(conn, cid)
    nid = notificaciones.notificar_cambio(conn, ev, cambio, H1)
    assert nid is not None and notificaciones.notificar_cambio(conn, ev, cambio, H1) is None

    news_id = db.insertar_noticia(conn, noticia(ff))
    # el pipeline puede pasar la noticia sin id: se resuelve por (event_id, guid)
    n_id = notificaciones.notificar_noticia(conn, ev, noticia(ff), H1)
    assert n_id is not None
    n = next(x for x in db.notificaciones_pendientes(conn) if x.id == n_id)
    assert n.clave == f"noticia:{news_id}" and n.tipo == "noticia"
    assert "suspendido por tormenta" in n.mensaje and "https://news.google.com/rss/articles/SINTETICO-1" in n.mensaje
    con_id = noticia(ff).model_copy(update={"id": news_id})
    assert notificaciones.notificar_noticia(conn, ev, con_id, H2) is None
    with pytest.raises(ValueError):
        notificaciones.notificar_noticia(conn, ev, noticia(ff, "NO-GUARDADA"), H2)

    riesgo = RiesgoClima(hay_riesgo=True, resumen="prob. lluvia 90 %, tormenta", tormenta=True)
    c_id = notificaciones.notificar_clima(conn, ev, riesgo, H1)
    n = next(x for x in db.notificaciones_pendientes(conn) if x.id == c_id)
    assert n.clave == f"clima:{ff}:2027-02-25" and "tormenta" in n.mensaje
    otro = riesgo.model_copy(update={"resumen": "prob. lluvia 70 %"})
    assert notificaciones.notificar_clima(conn, ev, otro, H2) is None  # un aviso por evento y fecha


def test_fecha_legible():
    assert notificaciones.fecha_legible(dia(2027, 2, 5, 21), True) == "vie 05/02/2027 21:00"
    assert notificaciones.fecha_legible(dia(2027, 6, 5), False) == "sáb 05/06/2027 (hora a confirmar)"
