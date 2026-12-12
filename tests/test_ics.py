"""Tests de la exportación iCalendar (outputs/ics.py).

Los eventos imitan los de la lista de control del 2026-12-12 (títulos, fechas, horas y
URLs reales de los fixtures), armados a mano o insertados en una base temporal.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import ics as libics
import pytest

from conftest import AHORA, TZ
from notificador.models import Event, EventSource, RawItem
from notificador.outputs.ics import escapar, exportar_ics, generar_ics, plegar

URL_FF = "https://www.allaccess.com.ar/event/foo-fighters"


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


def _fuente(event_id: int, fuente: str, id_externo: str, url: str | None, inicio: datetime) -> EventSource:
    return EventSource(
        event_id=event_id,
        fuente=fuente,
        id_externo=id_externo,
        url=url,
        visto_por_ultima_vez=AHORA,
        hash_contenido="x",
        fecha_hora_reportada=inicio,
        hora_confirmada=False,
        titulo_reportado="Foo Fighters",
    )


FF_INICIO = datetime(2027, 2, 25, 20, 0, tzinfo=TZ)
MILO_INICIO = datetime(2027, 6, 5, 0, 0, tzinfo=TZ)


@pytest.fixture
def eventos() -> list[Event]:
    return [
        _evento(2, "Foo Fighters: TAKE COVER TOUR 2027", FF_INICIO, True, url_entradas=URL_FF),
        _evento(1, "Karol G - Viajando Por El Mundo Tropitour", datetime(2027, 2, 5, 21, 0, tzinfo=TZ), True),
        _evento(3, "Milo J", MILO_INICIO, False),
        _evento(
            4,
            "River Plate vs Inter Miami CF",
            datetime(2027, 1, 19, 0, 0, tzinfo=TZ),
            False,
            tipo="partido",
            artistas_o_equipos=["River Plate", "Inter Miami CF"],
        ),
        _evento(5, "U2", datetime(2027, 3, 29, 19, 30, tzinfo=TZ), True, estado="reprogramado"),
        _evento(6, "U2", datetime(2027, 3, 23, 0, 0, tzinfo=TZ), False, estado="posible_cambio"),
        _evento(7, "U2", datetime(2027, 3, 25, 0, 0, tzinfo=TZ), False, estado="cancelado"),
        _evento(8, "U2", datetime(2027, 3, 27, 0, 0, tzinfo=TZ), False, estado="suspendido"),
    ]


@pytest.fixture
def fuentes_ff() -> dict[int, list[EventSource]]:
    return {
        2: [
            _fuente(2, "indiehoy", "uid-ff", "https://indiehoy.com/eventos/foo-fighters", FF_INICIO),
            _fuente(2, "allaccess", "123:456", URL_FF, FF_INICIO),
            _fuente(2, "livenation", "999", None, FF_INICIO),
        ]
    }


def _leer(texto: str) -> dict[str, libics.Event]:
    cal = libics.Calendar(texto)
    return {e.uid: e for e in cal.events}


def _bloque(texto: str, uid: str) -> str:
    """El VEVENT con ese UID, con las líneas desplegadas."""
    desplegado = texto.replace("\r\n ", "")
    for bloque in desplegado.split("BEGIN:VEVENT")[1:]:
        if f"UID:{uid}\r\n" in bloque:
            return bloque.split("END:VEVENT")[0]
    raise AssertionError(f"no hay VEVENT {uid}")


# ------------------------------------------------------------------------ generar_ics


def test_se_lee_de_vuelta_con_la_libreria_ics(eventos, venue, fuentes_ff):
    texto = generar_ics(eventos, venue, fuentes_ff, AHORA)
    leidos = _leer(texto)
    assert set(leidos) == {f"evento-{i}@notificador-estadios" for i in range(1, 9)}
    assert all(e.location == venue.nombre for e in leidos.values())


def test_formato_rfc5545_crlf_y_pliegue(eventos, venue, fuentes_ff):
    texto = generar_ics(eventos, venue, fuentes_ff, AHORA)
    assert texto.startswith("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:")
    assert texto.endswith("END:VCALENDAR\r\n")
    # ningún \n suelto: todas las líneas terminan en CRLF
    assert texto.count("\n") == texto.count("\r\n")
    for linea in texto.split("\r\n"):
        assert len(linea.encode("utf-8")) <= 75, linea
    assert texto.count("BEGIN:VEVENT") == texto.count("END:VEVENT") == 8
    for obligatoria in ("UID:", "DTSTAMP:", "DTSTART"):
        assert texto.count("\r\n" + obligatoria) == 8


def test_evento_con_hora_va_en_utc_con_duracion_del_venue(eventos, venue):
    leidos = _leer(generar_ics(eventos, venue))
    ff = leidos["evento-2@notificador-estadios"]
    assert not ff.all_day
    assert ff.begin.datetime == datetime(2027, 2, 25, 23, 0, tzinfo=timezone.utc)  # 20:00 −03
    assert ff.end.datetime - ff.begin.datetime == timedelta(hours=venue.duracion_horas["recital"])
    bloque = _bloque(generar_ics(eventos, venue), "evento-2@notificador-estadios")
    assert "DTSTART:20270225T230000Z\r\n" in bloque
    assert "DTEND:20270226T020000Z\r\n" in bloque


def test_partido_usa_la_duracion_de_partido(eventos, venue):
    eventos[3] = eventos[3].model_copy(
        update={"hora_confirmada": True, "fecha_hora_inicio": datetime(2027, 1, 19, 21, 30, tzinfo=TZ)}
    )
    bloque = _bloque(generar_ics(eventos, venue), "evento-4@notificador-estadios")
    assert "DTSTART:20270120T003000Z\r\n" in bloque  # 21:30 −03 cruza el día en UTC
    assert "DTEND:20270120T023000Z\r\n" in bloque  # 2 h de partido


def test_sin_hora_es_de_dia_completo_en_fecha_local(eventos, venue):
    texto = generar_ics(eventos, venue)
    bloque = _bloque(texto, "evento-3@notificador-estadios")
    assert "DTSTART;VALUE=DATE:20270605\r\n" in bloque
    assert "DTEND;VALUE=DATE:20270606\r\n" in bloque
    assert "Hora: a confirmar" in bloque
    milo = _leer(texto)["evento-3@notificador-estadios"]
    assert milo.all_day
    # el partido sin hora (00:00 local = 03:00 UTC) sigue en su día local, no se corre
    assert "DTSTART;VALUE=DATE:20270119\r\n" in _bloque(texto, "evento-4@notificador-estadios")


def test_dia_local_aunque_la_fecha_venga_en_otra_zona(venue):
    # 00:00 local del 5/6 expresado en UTC (03:00Z): el día completo sigue siendo el 5/6
    e = _evento(3, "Milo J", MILO_INICIO.astimezone(timezone.utc), False)
    assert "DTSTART;VALUE=DATE:20270605\r\n" in generar_ics([e], venue)


@pytest.mark.parametrize(
    "estado,status,prefijo",
    [
        ("confirmado", "CONFIRMED", ""),
        ("reprogramado", "CONFIRMED", "[Reprogramado] "),
        ("posible_cambio", "TENTATIVE", "[Posible cambio] "),
        ("cancelado", "CANCELLED", "[Cancelado] "),
        ("suspendido", "CANCELLED", "[Suspendido] "),
        ("finalizado", "CONFIRMED", ""),
    ],
)
def test_status_y_prefijo_segun_estado(venue, estado, status, prefijo):
    e = _evento(9, "U2", datetime(2027, 3, 23, 0, 0, tzinfo=TZ), False, estado=estado)
    leido = _leer(generar_ics([e], venue))["evento-9@notificador-estadios"]
    assert leido.status == status
    assert leido.name == f"{prefijo}U2"


def test_descripcion_con_estado_confianza_entradas_riesgo_y_fuentes(eventos, venue, fuentes_ff):
    eventos[0] = eventos[0].model_copy(
        update={"riesgo_climatico": "prob. lluvia 90 %, 12 mm, ráfagas 72 km/h, tormenta", "confianza": "oficial"}
    )
    leido = _leer(generar_ics(eventos, venue, fuentes_ff))["evento-2@notificador-estadios"]
    d = leido.description
    assert "Estado: confirmado" in d
    assert "Confianza: oficial" in d
    assert "Hora: 20:00" in d
    assert f"Entradas: {URL_FF}" in d
    assert "Riesgo climático: prob. lluvia 90 %, 12 mm, ráfagas 72 km/h, tormenta" in d
    # fuentes ordenadas por prioridad del venue (allaccess antes que livenation e indiehoy)
    lineas = d.split("\n")
    i = lineas.index("Fuentes:")
    nombres = [l.split(":")[0].removeprefix("- ") for l in lineas[i + 1:]]
    prioridad = venue.fuentes_por_id()
    assert nombres == sorted(nombres, key=lambda n: prioridad[n].prioridad)
    assert f"- allaccess: {URL_FF}" in lineas and "- livenation" in lineas
    assert leido.url == URL_FF


def test_evento_sin_fuentes_ni_entradas(eventos, venue):
    leido = _leer(generar_ics(eventos, venue))["evento-3@notificador-estadios"]
    assert "Fuentes" not in leido.description
    assert "Entradas" not in leido.description
    assert leido.url is None


def test_escapado_de_texto(venue):
    titulo = "Rock, Pop; y \\barras\\ — ñandú"
    e = _evento(10, titulo, FF_INICIO, True, riesgo_climatico="línea 1\nlínea 2")
    texto = generar_ics([e], venue)
    bloque = _bloque(texto, "evento-10@notificador-estadios")
    assert "SUMMARY:Rock\\, Pop\\; y \\\\barras\\\\ — ñandú\r\n" in bloque
    leido = _leer(texto)["evento-10@notificador-estadios"]
    assert leido.name == titulo
    assert "Riesgo climático: línea 1\nlínea 2" in leido.description


def test_escapar_y_plegar_unitarios():
    assert escapar("a,b;c\\d\ne\r\nf") == "a\\,b\\;c\\\\d\\ne\\nf"
    corta = "SUMMARY:U2"
    assert plegar(corta) == corta
    larga = "DESCRIPTION:" + "á" * 100  # 2 octetos por carácter
    plegada = plegar(larga)
    lineas = plegada.split("\r\n")
    assert all(len(l.encode("utf-8")) <= 75 for l in lineas)
    assert all(l.startswith(" ") for l in lineas[1:])
    assert "".join([lineas[0]] + [l[1:] for l in lineas[1:]]) == larga  # no se pierde nada
    exacta = "X" * 75
    assert plegar(exacta) == exacta
    assert plegar("X" * 76) == "X" * 75 + "\r\n X"


def test_titulo_largo_se_pliega_y_se_reconstruye(venue):
    titulo = "Concierto con un título larguísimo, lleno de acentos áéíóú y comas; " * 3
    e = _evento(11, titulo.strip(), FF_INICIO, True)
    texto = generar_ics([e], venue)
    assert all(len(l.encode("utf-8")) <= 75 for l in texto.split("\r\n"))
    assert _leer(texto)["evento-11@notificador-estadios"].name == titulo.strip()


def test_uid_estable_y_salida_estable(eventos, venue, fuentes_ff):
    a = generar_ics(eventos, venue, fuentes_ff, AHORA)
    b = generar_ics(list(reversed(eventos)), venue, fuentes_ff, AHORA + timedelta(days=3))
    assert a == b  # mismo contenido: no depende del orden de entrada ni de `ahora`
    # orden por fecha de inicio
    uids = [l for l in a.split("\r\n") if l.startswith("UID:")]
    assert uids[0] == "UID:evento-4@notificador-estadios"  # el partido del 19/01 primero


def test_sequence_y_last_modified_desde_actualizado_en(venue):
    viejo = _evento(2, "Foo Fighters", FF_INICIO, True, actualizado_en=AHORA)
    nuevo = viejo.model_copy(update={"actualizado_en": AHORA + timedelta(hours=1), "estado": "reprogramado"})
    b1 = _bloque(generar_ics([viejo], venue), "evento-2@notificador-estadios")
    b2 = _bloque(generar_ics([nuevo], venue), "evento-2@notificador-estadios")

    def campo(bloque: str, nombre: str) -> str:
        return next(l for l in bloque.split("\r\n") if l.startswith(nombre + ":")).split(":", 1)[1]

    assert campo(b1, "LAST-MODIFIED") == "20261212T050000Z"
    assert campo(b2, "LAST-MODIFIED") == "20261212T060000Z"
    assert int(campo(b2, "SEQUENCE")) > int(campo(b1, "SEQUENCE")) >= 0
    assert int(campo(b2, "SEQUENCE")) < 2**31  # entra en un entero de 32 bits


def test_calendario_vacio_es_valido(venue):
    texto = generar_ics([], venue)
    assert "BEGIN:VEVENT" not in texto
    assert len(libics.Calendar(texto).events) == 0


# ------------------------------------------------------------------------ exportar_ics


def _insertar(conn, venue, titulo, inicio, hora, ahora=AHORA, **kw):
    from notificador import db

    datos = dict(
        venue_id=venue.id,
        tipo="recital",
        titulo=titulo,
        artistas_o_equipos=[titulo],
        fecha_hora_inicio=inicio,
        hora_confirmada=hora,
        estado="confirmado",
        confianza="oficial",
        url_entradas=None,
        ahora=ahora,
    )
    datos.update(kw)
    return db.insertar_evento(conn, **datos)


def test_exportar_ics_desde_la_base(conn, venue, tmp_path):
    from notificador import db

    db.upsert_venue(conn, venue)
    ff = _insertar(conn, venue, "Foo Fighters", FF_INICIO, True, url_entradas=URL_FF)
    milo = _insertar(conn, venue, "Milo J", MILO_INICIO, False)
    hace_20 = _insertar(conn, venue, "Show reciente", AHORA - timedelta(days=20), False, estado="finalizado")
    hace_40 = _insertar(conn, venue, "Show viejo", AHORA - timedelta(days=40), False, estado="finalizado")
    cancelado = _insertar(conn, venue, "U2", datetime(2027, 3, 25, tzinfo=TZ), False, estado="cancelado")
    item = RawItem(
        fuente="allaccess",
        id_externo="123:456",
        venue_id=venue.id,
        tipo="recital",
        titulo="Foo Fighters: TAKE COVER TOUR 2027",
        inicio=FF_INICIO,
        hora_confirmada=True,
        url=URL_FF,
    )
    db.upsert_fuente(conn, ff, item, "hash", AHORA)

    out = tmp_path / "public" / "monumental.ics"  # la carpeta no existe todavía
    n = exportar_ics(conn, venue, out, AHORA)
    assert n == 4
    crudo = out.read_bytes()
    assert b"\r\n" in crudo and crudo.count(b"\n") == crudo.count(b"\r\n")
    texto = crudo.decode("utf-8")
    leidos = _leer(texto)
    uid = "evento-{}@notificador-estadios".format
    assert set(leidos) == {uid(ff), uid(milo), uid(hace_20), uid(cancelado)}
    assert uid(hace_40) not in leidos  # más de 30 días atrás
    assert leidos[uid(cancelado)].status == "CANCELLED"
    assert leidos[uid(milo)].all_day
    assert f"- allaccess: {URL_FF}" in leidos[uid(ff)].description


def test_exportar_ics_base_vacia(conn, venue, tmp_path):
    out = tmp_path / "vacio.ics"
    assert exportar_ics(conn, venue, out, AHORA) == 0
    assert len(libics.Calendar(out.read_text(encoding="utf-8")).events) == 0
