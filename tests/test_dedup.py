"""Tests de `notificador.dedup`: claves de título, similitud y consolidación.

Los ítems reproducen lo que entregan las fuentes sobre los fixtures reales del
2026-12-12 (títulos, fechas e ids tal como los publican AllAccess, Live Nation, DF,
DalePlay, ESPN e Indie Hoy). Se arman a mano para no depender de los adaptadores,
que se escriben en paralelo; al final hay un test que usa los adaptadores reales
disponibles si ya existen.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import AHORA, TZ, FakeHttp
from notificador import db, dedup
from notificador.models import RawItem


def item(
    fuente: str,
    id_externo: str,
    titulo: str,
    inicio: datetime,
    hora: bool,
    *,
    tipo: str = "recital",
    participantes: list[str] | None = None,
    estado: str = "programado",
    url_entradas: str | None = None,
    venue_id: str = "monumental",
) -> RawItem:
    return RawItem(
        fuente=fuente,
        id_externo=id_externo,
        venue_id=venue_id,
        tipo=tipo,
        titulo=titulo,
        participantes=participantes if participantes is not None else [],
        inicio=inicio,
        hora_confirmada=hora,
        estado_reportado=estado,
        url=f"https://ejemplo.invalid/{fuente}/{id_externo}",
        url_entradas=url_entradas,
    )


def dia(y: int, m: int, d: int, hh: int = 0, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=TZ)


AA = "https://www.allaccess.com.ar/event/"


def items_control() -> list[RawItem]:
    """Lo que reportan hoy las fuentes para los 8 eventos de la lista de control."""
    u2_ln = {23: "1705440", 25: "1705442", 27: "1714054", 29: "1714056"}
    u2_ih = {23: "14434", 25: "14461", 27: "14544", 29: "14614"}
    xs = [
        # AllAccess (oficial, prioridad 10): con hora salvo Milo J (COMING_SOON).
        item("allaccess", "16786:208434", "Karol G - Viajando Por El Mundo Tropitour",
             dia(2027, 2, 5, 21), True, participantes=["Karol G"], url_entradas=AA + "karol-g"),
        item("allaccess", "18337:239575", "Foo Fighters", dia(2027, 2, 25, 20), True,
             participantes=["Foo Fighters"], url_entradas=AA + "foo-fighters"),
        item("allaccess", "19518:266130", "U2: The Greatest Show On Earth World Tour",
             dia(2027, 3, 29, 19, 30), True, participantes=["U2"], url_entradas=AA + "u2"),
        item("allaccess", "20499:2027-06-05", "Milo J", dia(2027, 6, 5), False,
             participantes=["Milo J"], url_entradas=AA + "milo-j-5-de-junio"),
        # ESPN (oficial, 20): partido con hora ficticia (tbd).
        item("espn", "401", "River Plate vs Inter Miami CF", dia(2027, 1, 19), False,
             tipo="partido", participantes=["River Plate", "Inter Miami CF"]),
        # Live Nation (oficial, 20): sin hora; su URL de entradas apunta a AllAccess.
        item("livenation", "1690280", "Foo Fighters: TAKE COVER TOUR 2027", dia(2027, 2, 25), False,
             participantes=["Foo Fighters"], url_entradas=AA + "foo-fighters"),
        # DF (oficial, 30) y DalePlay (oficial, 40): sin hora.
        item("df_entertainment", "foo-fighters:2027-02-25", "Foo Fighters", dia(2027, 2, 25), False,
             participantes=["Foo Fighters"]),
        item("daleplay", "karol-g:2027-02-05", "Karol G", dia(2027, 2, 5), False,
             participantes=["Karol G"]),
        # Indie Hoy (secundaria, 90).
        item("indiehoy", "13646@indiehoy.com", "Karol G en Argentina", dia(2027, 2, 5), False,
             participantes=["Karol G"]),
        item("indiehoy", "14061@indiehoy.com", "Foo Fighters en Argentina", dia(2027, 2, 25), False,
             participantes=["Foo Fighters"]),
        item("indiehoy", "14703@indiehoy.com", "Milo J en River", dia(2027, 6, 5), False,
             participantes=["Milo J"]),
    ]
    for d in (23, 25, 27, 29):
        xs.append(item("livenation", u2_ln[d], "U2: The Greatest Show On Earth World Tour",
                       dia(2027, 3, d), False, participantes=["U2"], url_entradas=AA + "u2"))
        xs.append(item("df_entertainment", f"u2:2027-03-{d}", "U2", dia(2027, 3, d), False,
                       participantes=["U2"]))
        xs.append(item("indiehoy", f"{u2_ih[d]}@indiehoy.com", "U2 en Argentina", dia(2027, 3, d), False,
                       participantes=["U2"]))
    return xs


def resumen(conn, venue):
    return sorted(
        (
            e.tipo,
            e.fecha_hora_inicio.astimezone(TZ).strftime("%Y-%m-%d"),
            e.fecha_hora_inicio.astimezone(TZ).strftime("%H:%M") if e.hora_confirmada else None,
            e.titulo,
        )
        for e in db.listar_eventos(conn, venue_id=venue.id)
    )


# ------------------------------------------------------------------ regla 1: claves


@pytest.mark.parametrize(
    "a,b",
    [
        (("U2: The Greatest Show On Earth World Tour", []), ("U2", [])),
        (("U2: The Greatest Show On Earth World Tour", []), ("U2 en Argentina", [])),
        (("U2", []), ("U2 en Argentina", [])),
        (("Karol G - Viajando Por El Mundo Tropitour", []), ("Karol G", [])),
        (("Karol G - Viajando Por El Mundo Tropitour", []), ("Karol G en Argentina", [])),
        (("Karol G", []), ("Karol G en Argentina", [])),
        (("Foo Fighters: TAKE COVER TOUR 2027", []), ("Foo Fighters en Argentina", [])),
        (("Milo J", []), ("Milo J en River", [])),
        (("Foo Fighters: TAKE COVER TOUR 2027", ["Foo Fighters"]), ("Foo Fighters en Argentina", [])),
    ],
)
def test_variantes_reales_de_recital_coinciden(a, b, venue):
    ca = dedup.clave_titulo(a[0], a[1], "recital")
    cb = dedup.clave_titulo(b[0], b[1], "recital")
    assert dedup.similitud(ca, cb) >= venue.dedup.umbral_similitud, (ca, cb)


def test_claves_concretas():
    assert dedup.clave_titulo("U2: The Greatest Show On Earth World Tour", [], "recital") == "u2"
    assert dedup.clave_titulo("Karol G - Viajando Por El Mundo Tropitour", [], "recital") == "karol g"
    assert dedup.clave_titulo("Karol G – Tropitour", [], "recital") == "karol g"
    assert dedup.clave_titulo("Foo Fighters en Argentina", [], "recital") == "foo fighters"
    assert dedup.clave_titulo("Milo J en River", [], "recital") == "milo j"
    assert dedup.clave_titulo("Airbag en vivo en Buenos Aires", [], "recital") == "airbag"
    # el guion sin espacios es parte del nombre, no un corte de gira
    assert dedup.clave_titulo("Jean-Michel Jarre", [], "recital") == "jean michel jarre"
    # con participantes manda la lista (en recitales, en su orden)
    assert dedup.clave_titulo("Lo que sea: gira", ["Mâs Artista"], "recital") == "mas artista"


def test_partidos_equipos_ordenados(venue):
    a = dedup.clave_titulo("River Plate vs Inter Miami CF", ["River Plate", "Inter Miami CF"], "partido")
    b = dedup.clave_titulo("Inter Miami vs River Plate", ["Inter Miami", "River Plate"], "partido")
    assert a == "inter miami cf river plate"
    assert dedup.similitud(a, b) >= venue.dedup.umbral_similitud
    # sin participantes se separa el título por "vs" y se descarta el prefijo de competición
    c = dedup.clave_titulo("Amistoso: River Plate vs Inter Miami", [], "partido")
    assert c == "inter miami river plate"
    assert dedup.similitud(a, c) >= venue.dedup.umbral_similitud


def test_no_coinciden_artistas_distintos(venue):
    u2 = dedup.clave_titulo("U2 en Argentina", [], "recital")
    milo = dedup.clave_titulo("Milo J en River", [], "recital")
    assert dedup.similitud(u2, milo) < venue.dedup.umbral_similitud
    karol = dedup.clave_titulo("Karol G", ["Karol G"], "recital")
    ff = dedup.clave_titulo("Foo Fighters", ["Foo Fighters"], "recital")
    assert dedup.similitud(karol, ff) < venue.dedup.umbral_similitud
    # partidos distintos de River no se confunden aunque compartan "River Plate"
    boca = dedup.clave_titulo("", ["River Plate", "Boca Juniors"], "partido")
    racing = dedup.clave_titulo("", ["River Plate", "Racing Club"], "partido")
    assert dedup.similitud(boca, racing) < venue.dedup.umbral_similitud


def test_similitud_rango():
    assert dedup.similitud("u2", "u2") == 100
    assert dedup.similitud("", "u2") == 0
    assert isinstance(dedup.similitud("karol g", "karol"), int)
    assert 0 <= dedup.similitud("karol g", "foo") <= 100


def test_hash_item_estable_y_sensible():
    a = item("livenation", "1", "U2", dia(2027, 3, 23), False, participantes=["U2"])
    b = item("livenation", "1", "U2", dia(2027, 3, 23), False, participantes=["U2"])
    # mismo instante expresado en UTC → mismo hash
    c = a.model_copy(update={"inicio": dia(2027, 3, 23).astimezone(timezone.utc)})
    assert dedup.hash_item(a) == dedup.hash_item(b) == dedup.hash_item(c)
    assert len(dedup.hash_item(a)) == 64
    d = a.model_copy(update={"inicio": dia(2027, 3, 24)})
    assert dedup.hash_item(a) != dedup.hash_item(d)


# ------------------------------------------------------------------ regla 2: búsqueda


def test_buscar_evento_por_fuente_y_por_dia(conn, venue):
    r = dedup.consolidar(conn, [item("allaccess", "18337:239575", "Foo Fighters",
                                     dia(2027, 2, 25, 20), True, participantes=["Foo Fighters"])],
                         venue, AHORA)
    (ff,) = r.nuevos
    # (a) mismo (fuente, id_externo) aunque la fecha reportada sea otra
    movido = item("allaccess", "18337:239575", "Foo Fighters", dia(2027, 3, 1, 20), True)
    assert dedup.buscar_evento(conn, movido, venue) == ff
    # (b) otra fuente, mismo día y tipo, título parecido
    ln = item("livenation", "1690280", "Foo Fighters: TAKE COVER TOUR 2027", dia(2027, 2, 25), False)
    assert dedup.buscar_evento(conn, ln, venue) == ff
    # mismo día pero otro tipo → no
    partido = item("espn", "1", "Foo Fighters", dia(2027, 2, 25), False, tipo="partido")
    assert dedup.buscar_evento(conn, partido, venue) is None
    # día siguiente (tolerancia 0) → no
    otro_dia = item("livenation", "x", "Foo Fighters", dia(2027, 2, 26), False)
    assert dedup.buscar_evento(conn, otro_dia, venue) is None
    # mismo día y tipo, similitud baja → no
    otro = item("livenation", "y", "Milo J", dia(2027, 2, 25), False)
    assert dedup.buscar_evento(conn, otro, venue) is None


def test_tolerancia_de_dias(conn, venue):
    venue = venue.model_copy(update={"dedup": venue.dedup.model_copy(update={"tolerancia_dias": 1})})
    r = dedup.consolidar(conn, [item("allaccess", "a", "Foo Fighters", dia(2027, 2, 25, 20), True)], venue, AHORA)
    cerca = item("indiehoy", "b", "Foo Fighters en Argentina", dia(2027, 2, 26), False)
    assert dedup.buscar_evento(conn, cerca, venue) == r.nuevos[0]


def test_similitud_baja_mismo_dia_deja_aviso(conn, venue):
    r = dedup.consolidar(
        conn,
        [
            item("allaccess", "a", "Foo Fighters", dia(2027, 2, 25, 20), True),
            item("livenation", "b", "Milo J", dia(2027, 2, 25), False),
        ],
        venue,
        AHORA,
    )
    assert len(r.nuevos) == 2
    assert len(r.posibles_duplicados) == 1
    aviso = r.posibles_duplicados[0]
    assert "Milo J" in aviso and "Foo Fighters" in aviso and "25/02/2027" in aviso
    # la segunda corrida ya los encuentra por (fuente, id_externo): sin aviso repetido
    r2 = dedup.consolidar(
        conn,
        [
            item("allaccess", "a", "Foo Fighters", dia(2027, 2, 25, 20), True),
            item("livenation", "b", "Milo J", dia(2027, 2, 25), False),
        ],
        venue,
        AHORA + timedelta(hours=1),
    )
    assert r2.nuevos == [] and r2.posibles_duplicados == []


# ------------------------------------------------------------------ regla 3: consolidar


def test_consolidar_lista_de_control(conn, venue):
    r = dedup.consolidar(conn, items_control(), venue, AHORA)
    assert resumen(conn, venue) == [
        ("partido", "2027-01-19", None, "River Plate vs Inter Miami CF"),
        ("recital", "2027-02-05", "21:00", "Karol G - Viajando Por El Mundo Tropitour"),
        ("recital", "2027-02-25", "20:00", "Foo Fighters"),
        ("recital", "2027-03-23", None, "U2: The Greatest Show On Earth World Tour"),
        ("recital", "2027-03-25", None, "U2: The Greatest Show On Earth World Tour"),
        ("recital", "2027-03-27", None, "U2: The Greatest Show On Earth World Tour"),
        ("recital", "2027-03-29", "19:30", "U2: The Greatest Show On Earth World Tour"),
        ("recital", "2027-06-05", None, "Milo J"),
    ]
    eventos = db.listar_eventos(conn, venue_id=venue.id)
    assert all(e.confianza == "oficial" and e.estado == "confirmado" for e in eventos)
    assert len(r.nuevos) == 8 and r.cambios == [] and r.posibles_duplicados == []
    assert sorted(r.tocados) == sorted(r.nuevos)
    conteo = db.contar(conn)
    assert conteo["events"] == 8
    assert conteo["event_sources"] == len(items_control())
    assert conteo["notifications"] == 8
    assert conteo["event_changes"] == 8
    for e in eventos:
        (alta,) = db.cambios_de(conn, e.id)
        assert alta.campo == "alta" and alta.valor_anterior is None
        assert e.titulo in alta.valor_nuevo
    ff = next(e for e in eventos if e.titulo == "Foo Fighters")
    assert {f.fuente for f in db.fuentes_de(conn, ff.id)} == {
        "allaccess", "livenation", "df_entertainment", "indiehoy"
    }
    assert ff.url_entradas == AA + "foo-fighters"
    assert ff.artistas_o_equipos == ["Foo Fighters"]
    pendientes = db.notificaciones_pendientes(conn)
    assert sorted(n.clave for n in pendientes) == sorted(f"alta:{e.id}" for e in eventos)
    # el alta se avisa con la fecha y hora ya consolidadas
    karol = next(n for n in pendientes if "Karol G" in n.mensaje)
    assert "05/02/2027 21:00" in karol.mensaje


def test_consolidar_orden_de_entrada_no_importa(conn, venue):
    """Aunque Indie Hoy (secundaria) llegue primero, crea el evento la oficial."""
    r = dedup.consolidar(conn, list(reversed(items_control())), venue, AHORA)
    assert len(r.nuevos) == 8
    eventos = db.listar_eventos(conn, venue_id=venue.id)
    assert all(e.confianza == "oficial" for e in eventos)
    altas = [c for e in eventos for c in db.cambios_de(conn, e.id)]
    assert "indiehoy" not in {c.fuente for c in altas}


def test_segunda_corrida_identica_no_duplica(conn, venue):
    dedup.consolidar(conn, items_control(), venue, AHORA)
    conn.commit()
    antes = db.contar(conn)
    eventos_antes = db.listar_eventos(conn, venue_id=venue.id)
    r2 = dedup.consolidar(conn, items_control(), venue, AHORA + timedelta(hours=72))
    assert r2.nuevos == [] and r2.cambios == [] and r2.posibles_duplicados == []
    assert len(r2.tocados) == 8
    assert db.contar(conn) == antes
    despues = db.listar_eventos(conn, venue_id=venue.id)
    for a, b in zip(eventos_antes, despues):
        assert a.model_dump(exclude={"actualizado_en"}) == b.model_dump(exclude={"actualizado_en"})
        assert a.actualizado_en == b.actualizado_en, "una corrida sin cambios no toca el evento"


def test_u2_cuatro_noches_no_se_fusionan(conn, venue):
    xs = [i for i in items_control() if "U2" in i.titulo]
    r = dedup.consolidar(conn, xs, venue, AHORA)
    assert len(r.nuevos) == 4
    noches = db.listar_eventos(conn, venue_id=venue.id)
    assert [e.fecha_hora_inicio.astimezone(TZ).day for e in noches] == [23, 25, 27, 29]
    for e in noches:
        fuentes = {f.fuente for f in db.fuentes_de(conn, e.id)}
        assert {"livenation", "df_entertainment", "indiehoy"} <= fuentes
    assert [e.hora_confirmada for e in noches] == [False, False, False, True]


def test_duplicado_indiehoy_airbag_se_une(conn, venue):
    """Indie Hoy publica Airbag dos veces el 11/12 con UID distintos: un solo evento."""
    xs = [
        item("indiehoy", "14698@indiehoy.com", "Airbag en River", dia(2026, 12, 11), False,
             participantes=["Airbag"]),
        item("indiehoy", "14518@indiehoy.com", "Airbag en River", dia(2026, 12, 11), False,
             participantes=["Airbag"]),
    ]
    r = dedup.consolidar(conn, xs, venue, AHORA)
    assert len(r.nuevos) == 1 and r.posibles_duplicados == []
    (ev,) = db.listar_eventos(conn, venue_id=venue.id)
    assert ev.confianza == "secundaria"
    assert {f.id_externo for f in db.fuentes_de(conn, ev.id)} == {"14698@indiehoy.com", "14518@indiehoy.com"}
    assert db.contar(conn)["notifications"] == 1


def test_partido_variantes_de_nombre_se_unen(conn, venue):
    xs = [
        item("espn", "401", "River Plate vs Inter Miami CF", dia(2027, 1, 19), False,
             tipo="partido", participantes=["River Plate", "Inter Miami CF"]),
        item("thesportsdb", "999", "River Plate vs Inter Miami", dia(2027, 1, 19, 21, 30), True,
             tipo="partido", participantes=["River Plate", "Inter Miami"]),
    ]
    r = dedup.consolidar(conn, xs, venue, AHORA)
    assert len(r.nuevos) == 1
    (ev,) = db.listar_eventos(conn, venue_id=venue.id)
    # la hora de una secundaria no se usa mientras haya filas oficiales
    assert ev.confianza == "oficial" and not ev.hora_confirmada


def test_items_de_otro_venue_se_ignoran(conn, venue):
    r = dedup.consolidar(conn, [item("allaccess", "z", "U2", dia(2027, 3, 1), False, venue_id="otro")], venue, AHORA)
    assert r.nuevos == [] and r.tocados == []
    assert db.contar(conn)["events"] == 0


def test_url_entradas_de_mayor_prioridad(conn, venue):
    """La URL la trae primero una fuente de menos prioridad; luego llega la que manda."""
    dedup.consolidar(conn, [item("livenation", "1", "Foo Fighters", dia(2027, 2, 25), False,
                                 url_entradas="https://ln.invalid/ff")], venue, AHORA)
    (ev,) = db.listar_eventos(conn, venue_id=venue.id)
    assert ev.url_entradas == "https://ln.invalid/ff"
    dedup.consolidar(conn, [
        item("livenation", "1", "Foo Fighters", dia(2027, 2, 25), False, url_entradas="https://ln.invalid/ff"),
        item("allaccess", "2", "Foo Fighters", dia(2027, 2, 25, 20), True, url_entradas=AA + "foo-fighters"),
    ], venue, AHORA + timedelta(hours=1))
    ev = db.obtener_evento(conn, ev.id)
    assert ev.url_entradas == AA + "foo-fighters"
    # si AllAccess falla un día, la URL no vuelve a la de Live Nation
    dedup.consolidar(conn, [
        item("livenation", "1", "Foo Fighters", dia(2027, 2, 25), False, url_entradas="https://ln.invalid/ff"),
    ], venue, AHORA + timedelta(hours=2), ultimo_ok={"livenation": AHORA + timedelta(hours=2),
                                                     "allaccess": AHORA + timedelta(hours=1)})
    assert db.obtener_evento(conn, ev.id).url_entradas == AA + "foo-fighters"


def test_con_adaptadores_reales_disponibles(conn, venue):
    """Live Nation + Indie Hoy reales (si ya están escritos): las 4 noches de U2 y Foo
    Fighters quedan como eventos oficiales únicos; los de Indie Hoy solos, secundarios."""
    ln = pytest.importorskip("notificador.sources.promoter_livenation")
    ih = pytest.importorskip("notificador.sources.media_indiehoy")
    http = FakeHttp()
    items = []
    for clase, nombre in ((ln.LiveNation, "livenation"), (ih.IndieHoy, "indiehoy")):
        res = clase(venue.fuente(nombre)).fetch(venue, http, AHORA)
        items += [i for i in res.items if i.inicio >= AHORA - timedelta(hours=24)]
    dedup.consolidar(conn, items, venue, AHORA)
    eventos = db.listar_eventos(conn, venue_id=venue.id, desde=AHORA)
    u2 = [e for e in eventos if "u2" in e.titulo.lower()]
    assert len(u2) == 4 and all(e.confianza == "oficial" for e in u2)
    ff = [e for e in eventos if "foo fighters" in e.titulo.lower()]
    assert len(ff) == 1 and ff[0].confianza == "oficial"
    assert {f.fuente for f in db.fuentes_de(conn, ff[0].id)} == {"livenation", "indiehoy"}
    milo = [e for e in eventos if "milo j" in e.titulo.lower()]
    assert len(milo) == 1 and milo[0].confianza == "secundaria"
