"""Un partido sale una sola vez aunque cada fuente le ponga su día.

River informa cada fecha del torneo el sábado y ESPN el domingo, las dos sin hora
confirmada. Los datos están escritos acá (son los que publicaban las dos fuentes a fines
de diciembre de 2026) para no depender de los fixtures, que no se publican.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from rich.console import Console

from conftest import AHORA, TZ
from notificador import changes, db, dedup, notificaciones, pipeline
from notificador.config import Settings
from notificador.models import NewsItem, RawItem, RunResumen, SourceResult
from notificador.outputs.console import mostrar_resumen

# ------------------------------------------------------------------ datos

# (rival según River, id y día en River, rival según ESPN, id y día en ESPN)
DOBLES = [
    ("Gimnasia La Plata", "2706548", (1, 23), "Gimnasia La Plata", "401949769", (1, 24)),
    ("Deportivo Riestra", "2706600", (2, 13), "Deportivo Riestra", "401949814", (2, 14)),
    ("Defensa y Justicia", "2706610", (2, 20), "Defensa y Justicia", "401950079", (2, 21)),
    ("Banfield", "2706658", (3, 13), "Banfield", "401950070", (3, 14)),
    ("Unión", "2706672", (3, 20), "Unión (Santa Fe)", "401949853", (3, 21)),
    ("Argentinos Juniors", "2706711", (4, 17), "Argentinos Juniors", "401949859", (4, 18)),
    ("Gimnasia Mendoza", "2706742", (5, 1), "Gimnasia (Mendoza)", "401950033", (5, 2)),
]

SOLO_ESPN = [
    ("Talleres (Córdoba)", "401951173", (7, 11)),
    ("San Lorenzo", "401951151", (7, 18)),
    ("Atlético Tucumán", "401951115", (8, 15)),
    ("Newell's Old Boys", "401951089", (8, 22)),
    ("Instituto (Córdoba)", "401951065", (9, 5)),
    ("Boca Juniors", "401951042", (9, 12)),
    ("Platense", "401951019", (10, 10)),
    ("Independiente Rivadavia", "401950988", (10, 31)),
]

RECITALES = [
    ("Karol G", (2, 5)),
    ("Foo Fighters", (2, 25)),
    ("U2", (3, 23)),
    ("U2", (3, 25)),
    ("U2", (3, 27)),
    ("U2", (3, 29)),
    ("Milo J", (6, 5)),
]


def dia(mes: int, d: int, hh: int = 0, mm: int = 0) -> datetime:
    return datetime(2027, mes, d, hh, mm, tzinfo=TZ)


def partido(
    fuente: str,
    id_externo: str,
    rival: str,
    inicio: datetime,
    *,
    hora: bool = False,
    estado: str = "programado",
    local: str = "River Plate",
) -> RawItem:
    return RawItem(
        fuente=fuente,
        id_externo=id_externo,
        venue_id="monumental",
        tipo="partido",
        titulo=f"{local} vs {rival}",
        participantes=[local, rival],
        inicio=inicio,
        hora_confirmada=hora,
        estado_reportado=estado,
    )


def river(inicio: datetime, rival: str = "Banfield", id_externo: str = "r1", **kw) -> RawItem:
    return partido("river_oficial", id_externo, rival, inicio, **kw)


def espn(inicio: datetime, rival: str = "Banfield", id_externo: str = "e1", **kw) -> RawItem:
    return partido("espn", id_externo, rival, inicio, **kw)


def recitales() -> list[RawItem]:
    return [
        RawItem(
            fuente="livenation",
            id_externo=f"{artista}:{mes}-{d}",
            venue_id="monumental",
            tipo="recital",
            titulo=artista,
            participantes=[artista],
            inicio=dia(mes, d),
            hora_confirmada=False,
        )
        for artista, (mes, d) in RECITALES
    ]


def temporada() -> list[RawItem]:
    """Lo que informan River, ESPN y TheSportsDB, más los siete recitales."""
    items = [
        river(dia(1, 19), "Inter Miami", "2700657"),
        espn(dia(1, 19), "Inter Miami CF", "401934377"),
        partido("thesportsdb", "2653227", "Inter Miami", dia(1, 19)),
    ]
    for rival_r, id_r, dia_r, rival_e, id_e, dia_e in DOBLES:
        items.append(river(dia(*dia_r), rival_r, id_r))
        items.append(espn(dia(*dia_e), rival_e, id_e))
    items += [espn(dia(*d), rival, id_e) for rival, id_e, d in SOLO_ESPN]
    return items + recitales()


# ------------------------------------------------------------------ utilidades


def consolidar(conn, venue, ahora: datetime, *items: RawItem, caidas: tuple[str, ...] = ()):
    """Una corrida en que River y ESPN respondieron, salvo las `caidas`."""
    ultimo_ok = db.ultima_vista_por_fuente(conn)
    ultimo_ok |= {f: ahora for f in ("river_oficial", "espn") if f not in caidas}
    return dedup.consolidar(conn, list(items), venue, ahora, ultimo_ok)


def guardar(conn, venue, item: RawItem, ahora: datetime = AHORA) -> int:
    """Guarda el ítem como un evento propio, sin buscar si ya estaba."""
    db.upsert_venue(conn, venue)
    event_id = db.insertar_evento(
        conn,
        venue_id=venue.id,
        tipo=item.tipo,
        titulo=item.titulo,
        artistas_o_equipos=item.participantes,
        fecha_hora_inicio=item.inicio,
        hora_confirmada=item.hora_confirmada,
        estado="confirmado",
        confianza="oficial",
        url_entradas=item.url_entradas,
        ahora=ahora,
    )
    db.upsert_fuente(conn, event_id, item, dedup.hash_item(item), ahora)
    db.registrar_cambio(conn, event_id, "alta", None, item.titulo, item.fuente, ahora)
    notificaciones.notificar_alta(conn, db.obtener_evento(conn, event_id), ahora)
    return event_id


def partidos(conn):
    return db.listar_eventos(conn, tipo="partido")


def unico(conn):
    (evento,) = partidos(conn)
    return evento


def cuando(evento) -> str:
    """"24/01 17:00" o "24/01" si la hora no está confirmada."""
    return evento.fecha_hora_inicio.strftime("%d/%m %H:%M" if evento.hora_confirmada else "%d/%m")


def claves(conn) -> set[str]:
    return {n["clave"] for n in conn.execute("SELECT clave FROM notifications")}


def campos(conn, event_id: int) -> list[str]:
    """Campos del historial del evento, sin el alta."""
    return [c.campo for c in db.cambios_de(conn, event_id) if c.campo != "alta"]


# ------------------------------------------------------------------ nombres


@pytest.mark.parametrize(
    "a,b,esperado",
    [
        # el mismo club en River y en ESPN
        ("Belgrano", "Belgrano (Córdoba)", "igual"),
        ("Central Córdoba SdE", "Central Córdoba (Santiago del Estero)", "igual"),
        ("Godoy Cruz", "Godoy Cruz Antonio Tomba", "igual"),
        ("Instituto", "Instituto (Córdoba)", "igual"),
        ("Inter Miami", "Inter Miami CF", "igual"),
        ("Racing Club", "Racing Club", "igual"),
        ("Unión", "Unión (Santa Fe)", "igual"),
        ("Gimnasia Mendoza", "Gimnasia (Mendoza)", "igual"),
        ("Talleres", "Talleres (Córdoba)", "igual"),
        ("Talleres CBA", "Talleres (Córdoba)", "igual"),
        ("Newells Old Boys", "Newell's Old Boys", "igual"),
        ("Vélez", "Vélez Sarsfield", "igual"),
        ("Central Córdoba", "Central Córdoba (Santiago del Estero)", "igual"),
        # clubes distintos
        ("Boca Juniors", "Argentinos Juniors", "distinto"),
        ("Gimnasia La Plata", "Gimnasia (Mendoza)", "distinto"),
        ("Gimnasia LP", "Gimnasia Mza", "distinto"),
        ("Independiente", "Independiente Rivadavia", "distinto"),
        ("Independiente", "Independiente del Valle", "distinto"),
        ("Independiente Rivadavia", "Independiente del Valle", "distinto"),
        ("Unión", "Unión Española", "distinto"),
        ("Unión (Santa Fe)", "Unión Española", "distinto"),
        ("San Martín de San Juan", "San Martín de Tucumán", "distinto"),
        ("Central Córdoba", "Central Córdoba de Rosario", "distinto"),
        ("Gimnasia La Plata", "Rosario Central", "distinto"),
        ("Burkina Faso", "Benin", "distinto"),
        # el nombre solo no alcanza
        ("Gimnasia", "Gimnasia La Plata", "duda"),
        ("San Martín", "San Martín de San Juan", "duda"),
        ("Atl. Tucumán", "Atlético Tucumán", "duda"),
        ("Ind. Rivadavia", "Independiente Rivadavia", "duda"),
    ],
)
def test_comparar_equipos(a, b, esperado):
    from notificador.dedup import comparar_equipos

    assert comparar_equipos(a, b) == comparar_equipos(b, a) == esperado


@pytest.mark.parametrize(
    "a,b,esperado",
    [
        (["River Plate", "Unión"], ["River Plate", "Unión (Santa Fe)"], "igual"),
        (["River Plate", "Unión"], ["Unión (Santa Fe)", "River Plate"], "igual"),
        (["River Plate", "Boca Juniors"], ["River Plate", "Racing Club"], "distinto"),
        (["River Plate", "Gimnasia"], ["River Plate", "Gimnasia La Plata"], "duda"),
        (["River Plate vs Unión"], ["River Plate vs. Union"], "duda"),
        (["River Plate vs Unión"], ["River Plate", "Unión"], "distinto"),
    ],
)
def test_comparar_partidos(a, b, esperado):
    from notificador.dedup import comparar_partidos

    assert comparar_partidos(a, b) == comparar_partidos(b, a) == esperado


@pytest.mark.parametrize(
    "uno,otro",
    [
        (
            partido("espn", "1", "Burkina Faso", dia(10, 3, 21), hora=True, local="Argentina"),
            partido("espn", "2", "Benin", dia(10, 6, 20), hora=True, local="Argentina"),
        ),
        (
            river(dia(5, 13, 21, 45), "Gimnasia La Plata", "1", hora=True),
            espn(dia(5, 16, 19, 30), "Rosario Central", "2", hora=True),
        ),
    ],
)
def test_partidos_distintos_a_tres_dias_no_se_unen(conn, venue, uno, otro):
    from notificador.dedup import fusionar_repetidos, partidos_repetidos

    dedup.consolidar(conn, [uno, otro], venue, AHORA)
    assert len(partidos(conn)) == 2
    assert fusionar_repetidos(conn, venue, AHORA) == []
    assert partidos_repetidos(conn, venue, AHORA) == ([], [])


# ------------------------------------------------------------------ cuándo es el mismo


@pytest.mark.parametrize("dias,quedan", [(0, 1), (1, 1), (3, 1), (4, 2)])
def test_mismo_rival_hasta_tres_dias(conn, venue, dias, quedan):
    from notificador.dedup import fusionar_repetidos

    items = [river(dia(3, 10)), espn(dia(3, 10 + dias))]
    dedup.consolidar(conn, items, venue, AHORA)
    assert len(partidos(conn)) == quedan
    # la fusión usa la misma regla
    conn.execute("DELETE FROM events")
    for i in items:
        guardar(conn, venue, i)
    fusionar_repetidos(conn, venue, AHORA)
    assert len(partidos(conn)) == quedan


@pytest.mark.parametrize("dias,repetidos,dudosos", [(1, 1, 0), (2, 0, 1), (3, 0, 1), (4, 0, 0)])
def test_nombre_dudoso_solo_se_une_a_un_dia(conn, venue, dias, repetidos, dudosos):
    from notificador.dedup import partidos_repetidos

    items = [river(dia(8, 10), "Atl. Tucumán"), espn(dia(8, 10 + dias), "Atlético Tucumán")]
    dedup.consolidar(conn, items, venue, AHORA)
    assert len(partidos(conn)) == 2 - repetidos
    conn.execute("DELETE FROM events")
    for i in items:
        guardar(conn, venue, i)
    listas = partidos_repetidos(conn, venue, AHORA)
    assert [len(lista) for lista in listas] == [repetidos, dudosos]


def test_gana_el_mas_cercano_en_dias(conn, venue):
    lejos = guardar(conn, venue, espn(dia(3, 10), id_externo="e1"))
    cerca = guardar(conn, venue, espn(dia(3, 14), id_externo="e2"))
    assert dedup.buscar_evento(conn, river(dia(3, 13)), venue) == cerca
    assert dedup.buscar_evento(conn, river(dia(3, 11)), venue) == lejos


def test_una_fuente_que_lista_los_dos_los_separa(conn, venue):
    from notificador.dedup import fusionar_repetidos, partidos_repetidos

    dos = [espn(dia(3, 10), id_externo="e1"), espn(dia(3, 12), id_externo="e2")]
    consolidar(conn, venue, AHORA, *dos)
    assert len(partidos(conn)) == 2
    assert fusionar_repetidos(conn, venue, AHORA) == []
    assert partidos_repetidos(conn, venue, AHORA) == ([], [])
    # cuando deja de listar el primero, el segundo era el mismo con otro id
    despues = AHORA + timedelta(days=1)
    consolidar(conn, venue, despues, dos[1])
    assert len(fusionar_repetidos(conn, venue, despues)) == 1


def test_el_mismo_dia_se_une_aunque_una_fuente_liste_los_dos(conn, venue):
    from notificador.dedup import fusionar_repetidos

    guardar(conn, venue, espn(dia(3, 10), id_externo="e1"))
    guardar(conn, venue, espn(dia(3, 10, 17), id_externo="e2", hora=True))
    assert len(fusionar_repetidos(conn, venue, AHORA)) == 1
    assert cuando(unico(conn)) == "10/03 17:00"


@pytest.mark.parametrize("estado", ["suspendido", "cancelado", "finalizado"])
def test_la_continuacion_de_un_suspendido_es_otro_evento(conn, venue, estado):
    from notificador.dedup import fusionar_repetidos, partidos_repetidos

    jugado = guardar(conn, venue, river(dia(3, 10, 21), hora=True))
    db.actualizar_evento(conn, jugado, AHORA, estado=estado)
    consolidar(conn, venue, AHORA, espn(dia(3, 12, 19), id_externo="e2", hora=True))
    assert [cuando(e) for e in partidos(conn)] == ["10/03 21:00", "12/03 19:00"]
    assert fusionar_repetidos(conn, venue, AHORA) == []
    assert partidos_repetidos(conn, venue, AHORA) == ([], [])


def test_dudosos_mismo_local_a_un_dia_con_otro_rival(conn, venue):
    from notificador.dedup import partidos_repetidos

    a = guardar(conn, venue, river(dia(3, 10), "Banfield"))
    b = guardar(conn, venue, espn(dia(3, 11), "Platense"))
    guardar(conn, venue, espn(dia(3, 13), "Tigre", "e2"))
    repetidos, dudosos = partidos_repetidos(conn, venue, AHORA)
    assert repetidos == [] and [(x.id, y.id) for x, y in dudosos] == [(a, b)]


def test_si_la_duda_es_el_local_no_se_une(conn, venue):
    guardar(conn, venue, river(dia(3, 10), local="Gimnasia"))
    guardar(conn, venue, espn(dia(3, 11), local="Gimnasia La Plata"))
    assert dedup.fusionar_repetidos(conn, venue, AHORA) == []


def test_dos_partidos_seguidos_de_una_misma_fuente_no_son_dudosos(conn, venue):
    guardar(conn, venue, espn(dia(3, 10), rival="Banfield", id_externo="e1"))
    guardar(conn, venue, espn(dia(3, 11), rival="Huracán", id_externo="e2"))
    assert dedup.partidos_repetidos(conn, venue, AHORA) == ([], [])


def test_partidos_repetidos_mira_lo_que_se_exporta(conn, venue):
    from notificador.dedup import partidos_repetidos

    guardar(conn, venue, river(dia(3, 10)))
    guardar(conn, venue, espn(dia(3, 11)))
    assert len(partidos_repetidos(conn, venue, dia(4, 1))[0]) == 1
    assert partidos_repetidos(conn, venue, dia(4, 30)) == ([], [])


# ------------------------------------------------------------------ fusión


def test_fusion_conserva_historial_noticias_y_avisos(conn, venue):
    from notificador.dedup import fusionar_repetidos

    queda = guardar(conn, venue, river(dia(3, 13)))
    sobra = guardar(conn, venue, espn(dia(3, 14, 17), hora=True))
    cambio = db.registrar_cambio(conn, sobra, "hora", None, "17:00", "espn", AHORA)
    evento = db.obtener_evento(conn, sobra)
    notificaciones.notificar_cambio(conn, evento, db.obtener_cambio(conn, cambio), AHORA)

    def noticia(event_id: int, guid: str) -> None:
        nueva = NewsItem(
            event_id=event_id, guid=guid, titulo=guid, url="https://ejemplo.invalid", visto_en=AHORA
        )
        db.insertar_noticia(conn, nueva)

    noticia(queda, "en-los-dos")
    noticia(sobra, "en-los-dos")
    noticia(sobra, "solo-en-el-repetido")
    db.actualizar_evento(
        conn, sobra, AHORA, url_entradas="https://entradas.invalid", riesgo_climatico="tormenta"
    )
    antes = claves(conn)

    assert fusionar_repetidos(conn, venue, AHORA) == [(queda, sobra)]
    e = unico(conn)
    # la hora ya se había avisado: se toma sin avisar de nuevo ni marcar reprogramado
    assert cuando(e) == "14/03 17:00" and e.estado == "confirmado"
    assert e.url_entradas == "https://entradas.invalid" and e.riesgo_climatico == "tormenta"
    assert campos(conn, queda) == ["hora"]
    assert [n.guid for n in db.noticias_de(conn, queda)] == ["en-los-dos", "solo-en-el-repetido"]
    assert claves(conn) == antes - {f"alta:{sobra}"}
    assert {n.event_id for n in db.notificaciones_pendientes(conn)} == {queda}
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_fusion_borra_el_aviso_de_la_noticia_repetida(conn, venue):
    """El id de la noticia borrada se puede reusar: su aviso callaría uno futuro."""
    from notificador.dedup import fusionar_repetidos

    queda = guardar(conn, venue, river(dia(3, 13)))
    sobra = guardar(conn, venue, espn(dia(3, 14)))

    def noticia(event_id: int, guid: str) -> int:
        nueva = NewsItem(
            event_id=event_id, guid=guid, titulo=guid, url="https://ejemplo.invalid", visto_en=AHORA
        )
        nueva = nueva.model_copy(update={"id": db.insertar_noticia(conn, nueva)})
        evento = db.obtener_evento(conn, event_id)
        assert notificaciones.notificar_noticia(conn, evento, nueva, AHORA) is not None
        return nueva.id

    se_queda = noticia(queda, "en-los-dos")
    repetida = noticia(sobra, "en-los-dos")
    fusionar_repetidos(conn, venue, AHORA)

    assert {f"noticia:{se_queda}", f"noticia:{repetida}"} & claves(conn) == {f"noticia:{se_queda}"}
    # la noticia siguiente reusa el id y se avisa igual
    assert noticia(queda, "otra") == repetida


def test_fusion_toma_los_participantes_de_la_fila_que_manda(conn, venue):
    from notificador.dedup import fusionar_repetidos

    guardar(conn, venue, espn(dia(3, 21), "Unión (Santa Fe)"))
    guardar(conn, venue, river(dia(3, 20), "Unión"))
    fusionar_repetidos(conn, venue, AHORA)
    e = unico(conn)
    assert e.titulo == "River Plate vs Unión" and cuando(e) == "20/03"
    assert e.artistas_o_equipos == ["River Plate", "Unión"]


@pytest.mark.parametrize("finalizado", [0, 1])
def test_fusion_con_uno_finalizado_sin_hora_queda_el_estado_del_otro(conn, venue, finalizado):
    from notificador.dedup import fusionar_repetidos

    ids = [guardar(conn, venue, river(dia(3, 13))), guardar(conn, venue, espn(dia(3, 14)))]
    db.actualizar_evento(conn, ids[finalizado], AHORA, estado="finalizado")
    fusionar_repetidos(conn, venue, dia(3, 14, 8))
    assert unico(conn).estado == "confirmado"


def test_fusion_ignora_las_filas_de_una_corrida_anterior(conn, venue):
    """Sin `ultimo_ok`, una fuente que respondió sin listar el partido deja de contar."""
    from notificador.dedup import fusionar_repetidos

    guardar(conn, venue, river(dia(3, 13)))
    guardar(conn, venue, espn(dia(3, 14)))
    despues = AHORA + timedelta(days=7)
    run = db.iniciar_run(conn, "full", despues)
    resultado = {
        "referencia": db.texto_de_fecha(despues),
        "fuentes": {"river_oficial": {"estado": "sin_eventos_venue"}},
    }
    db.cerrar_run(conn, run, despues, resultado)
    fusionar_repetidos(conn, venue, despues)
    assert cuando(unico(conn)) == "14/03"


# ------------------------------------------------------------------ la fecha de un partido

T1 = AHORA + timedelta(days=7)
T2 = AHORA + timedelta(days=14)


@pytest.mark.parametrize("dias,esperado", [(1, "11/03 17:00"), (3, "13/03 17:00")])
def test_la_hora_confirmada_trae_su_dia(conn, venue, dias, esperado):
    """River sigue sin hora; ESPN la confirma para otro día cercano."""
    consolidar(conn, venue, AHORA, river(dia(3, 10)), espn(dia(3, 11)))
    assert cuando(unico(conn)) == "10/03"
    con_hora = espn(dia(3, 10 + dias, 17), hora=True)
    r = consolidar(conn, venue, T1, river(dia(3, 10)), con_hora)
    e = unico(conn)
    assert cuando(e) == esperado and e.estado == "confirmado"
    assert [db.obtener_cambio(conn, c).campo for c in r.cambios] == ["hora"]
    assert "Hora confirmada" in db.notificaciones_pendientes(conn)[-1].mensaje
    # una corrida sin ESPN no la vuelve atrás
    r = consolidar(conn, venue, T2, river(dia(3, 10)), caidas=("espn",))
    assert r.cambios == [] and cuando(unico(conn)) == esperado


def test_una_hora_a_cuatro_dias_no_cuenta(conn, venue):
    consolidar(conn, venue, AHORA, river(dia(3, 10)), espn(dia(3, 11)))
    r = consolidar(conn, venue, T1, river(dia(3, 10)), espn(dia(3, 14, 17), hora=True))
    assert r.cambios == [] and cuando(unico(conn)) == "10/03"


@pytest.mark.parametrize("dias,estado", [(1, "confirmado"), (3, "confirmado"), (4, "reprogramado")])
def test_sin_hora_a_sin_hora(conn, venue, dias, estado):
    consolidar(conn, venue, AHORA, river(dia(3, 10)))
    antes = claves(conn)
    r = consolidar(conn, venue, T1, river(dia(3, 10 + dias)))
    e = unico(conn)
    assert cuando(e) == f"{10 + dias}/03" and e.estado == estado
    silencioso = estado == "confirmado"
    assert (r.cambios == []) == silencioso and (claves(conn) == antes) == silencioso


@pytest.mark.parametrize("dias,estado", [(3, "confirmado"), (4, "reprogramado")])
def test_sin_hora_a_con_hora(conn, venue, dias, estado):
    consolidar(conn, venue, AHORA, river(dia(3, 10)))
    consolidar(conn, venue, T1, river(dia(3, 10 + dias, 21), hora=True))
    e = unico(conn)
    assert cuando(e) == f"{10 + dias}/03 21:00" and e.estado == estado
    assert campos(conn, e.id) == ["hora" if estado == "confirmado" else "fecha_hora_inicio"]


def test_con_hora_a_sin_hora_se_conserva_si_alguna_fila_la_respalda(conn, venue):
    """ESPN confirmó el domingo y después dejó de listar; River sigue en el sábado."""
    consolidar(conn, venue, AHORA, river(dia(3, 13)), espn(dia(3, 14, 17), hora=True))
    r = consolidar(conn, venue, T1, river(dia(3, 13)))
    e = unico(conn)
    assert r.cambios == [] and cuando(e) == "14/03 17:00" and e.estado == "confirmado"


def test_con_hora_a_sin_hora_sin_respaldo_es_reprogramado(conn, venue):
    sabado = (river(dia(3, 13, 21), hora=True), espn(dia(3, 13, 21), hora=True))
    consolidar(conn, venue, AHORA, *sabado)
    consolidar(conn, venue, T1, river(dia(3, 14)), espn(dia(3, 14)))
    e = unico(conn)
    assert cuando(e) == "14/03" and e.estado == "reprogramado"


def test_una_postergacion_larga_no_la_tapa_la_hora_vieja(conn, venue):
    """River lo pasa a otro mes sin hora mientras ESPN, caída, conserva la fecha vieja."""
    consolidar(conn, venue, AHORA, river(dia(1, 23)), espn(dia(1, 24, 17), hora=True))
    consolidar(conn, venue, T1, river(dia(3, 10)), caidas=("espn",))
    e = unico(conn)
    assert cuando(e) == "10/03" and e.estado == "reprogramado"


def test_una_postergacion_corta_no_la_tapa_la_hora_vieja(conn, venue):
    """River lo pasa dos días sin hora; ESPN, caída, conserva la fecha vieja."""
    sabado = dia(3, 13, 21)
    consolidar(conn, venue, AHORA, river(sabado, hora=True), espn(sabado, hora=True))
    for ahora in (T1, T2):  # tampoco vuelve en la corrida siguiente
        consolidar(conn, venue, ahora, river(dia(3, 15)), caidas=("espn",))
        e = unico(conn)
        assert cuando(e) == "15/03" and e.estado == "reprogramado"


def test_la_fecha_que_se_dejo_no_vuelve(conn, venue):
    sabado = dia(3, 13, 21)
    consolidar(conn, venue, AHORA, river(sabado, hora=True), espn(sabado, hora=True))
    consolidar(conn, venue, T1, river(dia(3, 20)), espn(sabado, hora=True))
    consolidar(conn, venue, T2, river(dia(3, 16)), espn(sabado, hora=True))
    assert cuando(unico(conn)) == "16/03"


def test_un_dia_que_se_dejo_vuelve_si_la_fuente_lo_informa_de_nuevo(conn, venue):
    """ESPN lo pasa del domingo al lunes y otra vez al domingo; River sigue sin hora."""
    sabado = river(dia(3, 13))
    consolidar(conn, venue, AHORA, sabado, espn(dia(3, 14, 21), hora=True))
    consolidar(conn, venue, T1, sabado, espn(dia(3, 15, 21), hora=True))
    for ahora in (T2, T2 + timedelta(days=7)):  # y se queda en la corrida siguiente
        consolidar(conn, venue, ahora, sabado, espn(dia(3, 14, 19), hora=True))
        assert cuando(unico(conn)) == "14/03 19:00"
    consolidar(conn, venue, T2 + timedelta(days=14), sabado, caidas=("espn",))
    assert cuando(unico(conn)) == "14/03 19:00"


def test_un_dia_que_se_dejo_vuelve_cuando_la_fuente_le_pone_hora(conn, venue):
    sabado = river(dia(3, 13))
    consolidar(conn, venue, AHORA, sabado, espn(dia(3, 14, 21), hora=True))
    consolidar(conn, venue, T1, sabado, espn(dia(3, 15, 21), hora=True))
    consolidar(conn, venue, T2, sabado, espn(dia(3, 14)))
    consolidar(conn, venue, T2 + timedelta(days=7), sabado, espn(dia(3, 14, 21), hora=True))
    assert cuando(unico(conn)) == "14/03 21:00"


def test_la_otra_fuente_llega_tarde_con_la_fecha_que_se_dejo(conn, venue):
    """River confirma el sábado y lo posterga; recién después ESPN confirma ese sábado."""
    sabado = dia(3, 13, 21)
    consolidar(conn, venue, AHORA, river(sabado, hora=True), espn(dia(3, 14)))
    for ahora in (T1, T2):
        consolidar(conn, venue, ahora, river(dia(3, 15)), espn(sabado, hora=True))
        assert cuando(unico(conn)) == "15/03"


def test_dos_cambios_de_la_que_manda_con_la_otra_desactualizada(conn, venue):
    sabado = dia(3, 13, 21)
    consolidar(conn, venue, AHORA, river(sabado, hora=True), espn(sabado, hora=True))
    consolidar(conn, venue, T1, river(dia(3, 15, 21), hora=True), caidas=("espn",))
    consolidar(conn, venue, T2, river(dia(3, 16)), caidas=("espn",))
    assert cuando(unico(conn)) == "16/03"


def test_las_dos_cambian_y_la_otra_vuelve_al_dia_que_solo_ella_informo(conn, venue):
    viernes = dia(3, 12, 20)
    consolidar(conn, venue, AHORA, river(dia(3, 13)), espn(dia(3, 14, 21), hora=True))
    consolidar(conn, venue, T1, river(viernes, hora=True), espn(viernes, hora=True))
    consolidar(conn, venue, T2, river(dia(3, 13)), espn(dia(3, 14, 21), hora=True))
    assert cuando(unico(conn)) == "14/03 21:00"


def test_la_que_manda_vuelve_al_dia_que_dejo(conn, venue):
    sabado = dia(3, 13, 21)
    consolidar(conn, venue, AHORA, river(sabado, hora=True), espn(sabado, hora=True))
    consolidar(conn, venue, T1, river(dia(3, 15)), espn(dia(3, 15)))
    consolidar(conn, venue, T2, river(dia(3, 13)), espn(sabado, hora=True))
    assert cuando(unico(conn)) == "13/03 21:00"


def test_la_fusion_conserva_los_dias_dejados(conn, venue):
    """River, en el evento que se borra, dejó el 18; ESPN llega después con el 18."""
    consolidar(conn, venue, AHORA, espn(dia(3, 13, 21), hora=True))
    consolidar(conn, venue, AHORA, river(dia(3, 18, 21), hora=True), espn(dia(3, 13, 21), hora=True))
    consolidar(conn, venue, T1, river(dia(3, 20)), espn(dia(3, 13, 21), hora=True))
    consolidar(conn, venue, T2, river(dia(3, 20)), espn(dia(3, 18, 21), hora=True))
    dedup.fusionar_repetidos(conn, venue, T2)
    assert cuando(unico(conn)) == "20/03"


def test_la_fecha_nueva_de_un_suspendido_no_la_tapa_la_otra_fuente(conn, venue):
    viejo = espn(dia(3, 14, 21), hora=True, estado="suspendido")
    consolidar(conn, venue, AHORA, river(dia(3, 13)), espn(dia(3, 14, 21), hora=True))
    consolidar(conn, venue, T1, river(dia(3, 13)), viejo)
    consolidar(conn, venue, T2, river(dia(3, 16)), viejo)
    e = unico(conn)
    assert cuando(e) == "16/03" and "fecha_hora_inicio" in campos(conn, e.id)


def test_con_hora_a_con_hora_es_reprogramado(conn, venue):
    consolidar(conn, venue, AHORA, river(dia(3, 13, 21), hora=True))
    consolidar(conn, venue, T1, river(dia(3, 14, 17), hora=True))
    e = unico(conn)
    assert cuando(e) == "14/03 17:00" and e.estado == "reprogramado"


@pytest.mark.parametrize("estado", ["suspendido", "cancelado"])
@pytest.mark.parametrize("hora", [False, True])
def test_la_fecha_nueva_de_un_suspendido_es_reprogramado(conn, venue, estado, hora):
    consolidar(conn, venue, AHORA, river(dia(3, 13)))
    consolidar(conn, venue, T1, river(dia(3, 13), estado=estado))
    assert unico(conn).estado == estado
    consolidar(conn, venue, T2, river(dia(3, 15, 21 if hora else 0), hora=hora))
    e = unico(conn)
    assert e.estado == "reprogramado" and e.hora_confirmada == hora
    assert campos(conn, e.id) == ["estado", "dia_dejado", "fecha_hora_inicio"]


def test_un_recital_que_cambia_de_dia_sigue_siendo_reprogramado(conn, venue):
    (show, *_) = recitales()
    dedup.consolidar(conn, [show], venue, AHORA)
    movido = show.model_copy(update={"inicio": show.inicio + timedelta(days=1)})
    dedup.consolidar(conn, [movido], venue, T1)
    (e,) = db.listar_eventos(conn)
    assert e.estado == "reprogramado"


def test_la_hora_de_un_recital_no_trae_otro_dia(conn, venue):
    (show, *_) = recitales()
    otra = show.model_copy(
        update={"fuente": "df_entertainment", "inicio": show.inicio.replace(hour=21), "hora_confirmada": True}
    )
    dedup.consolidar(conn, [show, otra], venue, AHORA)
    movido = show.model_copy(update={"inicio": show.inicio + timedelta(days=2)})
    dedup.consolidar(conn, [movido, otra], venue, T1)
    (e,) = db.listar_eventos(conn)
    assert e.fecha_hora_inicio == movido.inicio and e.estado == "reprogramado"


# ------------------------------------------------------------------ finalizados


def test_sin_hora_termina_despues_del_dia_mas_tardio(conn, venue):
    """El domingo a la mañana no se da por jugado: ESPN lo informa para ese día."""
    consolidar(conn, venue, AHORA, river(dia(3, 13)), espn(dia(3, 14)))
    assert changes.marcar_finalizados(conn, venue, dia(3, 14, 8)) == []
    assert changes.marcar_finalizados(conn, venue, dia(3, 15, 3)) == [unico(conn).id]


@pytest.mark.parametrize("dias,termino", [(3, False), (4, True)])
def test_el_dia_mas_tardio_cuenta_hasta_tres_dias(conn, venue, dias, termino):
    consolidar(conn, venue, AHORA, river(dia(3, 10)), espn(dia(3, 11)))
    consolidar(conn, venue, T1, river(dia(3, 10)), espn(dia(3, 10 + dias)))
    assert bool(changes.marcar_finalizados(conn, venue, dia(3, 12, 8))) == termino


@pytest.mark.parametrize(
    "nuevo,estado",
    [
        (river(dia(3, 15)), "confirmado"),
        (river(dia(3, 15, 21), hora=True), "confirmado"),
        (river(dia(3, 14, 2), hora=True), "finalizado"),  # también terminó
        (river(dia(3, 25)), "reprogramado"),
    ],
)
def test_un_finalizado_que_se_mueve_a_una_fecha_que_no_paso(conn, venue, nuevo, estado):
    consolidar(conn, venue, AHORA, river(dia(3, 13)))
    ahora = dia(3, 14, 8)
    assert len(changes.marcar_finalizados(conn, venue, ahora)) == 1
    consolidar(conn, venue, ahora, nuevo)
    assert unico(conn).estado == estado


# ------------------------------------------------------------------ pipeline


@pytest.fixture
def actualizar(conn, venue, monkeypatch, tmp_path):
    """Corre `pipeline.actualizar` con lo que informe cada fuente, sin red ni noticias."""
    ids = ("river_oficial", "espn")
    venue = venue.model_copy(update={"fuentes": [f for f in venue.fuentes if f.id in ids]})
    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "no-se-usa.db",
        full_interval_hours=72,
        watch_interval_hours=24,
        news_enabled=False,
        fuentes_omitidas="",
        telegram_diferir=True,
    )
    monkeypatch.setattr(pipeline.weather, "pronostico_evento", lambda *a, **k: None)

    def correr(ahora: datetime, *items: RawItem, force: bool = True):
        def ejecutar(cfg, *_):
            suyos = [i for i in items if i.fuente == cfg.id]
            estado = "ok" if suyos else "sin_eventos_venue"
            return SourceResult(fuente=cfg.id, estado=estado, items=suyos)

        monkeypatch.setattr(pipeline, "_ejecutar", ejecutar)
        return pipeline.actualizar(
            settings=settings, venue=venue, http=None, ahora=ahora, force=force, conn=conn
        )

    return correr


def test_actualizar_une_aunque_no_toque_ninguna_corrida(conn, venue, actualizar):
    actualizar(AHORA)
    queda = guardar(conn, venue, river(dia(3, 20), "Unión"))
    sobra = guardar(conn, venue, espn(dia(3, 21), "Unión (Santa Fe)"))
    r = actualizar(AHORA + timedelta(hours=1), force=False)
    assert r.corridas == [] and r.notificaciones_creadas == 0
    assert unico(conn).id == queda
    # no es un problema de configuración: va en su propio campo, no en `avisos`
    assert r.avisos == []
    assert r.unidos == [
        f"«River Plate vs Unión (Santa Fe)» (evento {sobra}) con "
        f"«River Plate vs Unión» (evento {queda})"
    ]
    assert actualizar(AHORA + timedelta(hours=2), force=False).unidos == []


def test_actualizar_une_los_que_se_acercan_en_la_corrida(conn, actualizar):
    """Dos fechas lejanas que recién coinciden cuando River corrige la suya."""
    actualizar(AHORA, river(dia(3, 1)), espn(dia(3, 14)))
    assert len(partidos(conn)) == 2
    r = actualizar(T1, river(dia(3, 13)), espn(dia(3, 14)))
    e = unico(conn)
    assert cuando(e) == "13/03" and len(r.unidos) == 1
    # el aviso de la reprogramación cuenta aunque se haya borrado el alta del repetido
    assert r.notificaciones_creadas == 1 and [c.cambio.campo for c in r.cambios] == [
        "fecha_hora_inicio"
    ]


def test_la_consola_muestra_los_unidos_aparte_de_los_problemas():
    par = "«River Plate vs Unión (Santa Fe)» (evento 2) con «River Plate vs Unión» (evento 1)"
    consola = Console(record=True, width=200)
    mostrar_resumen(RunResumen(inicio=AHORA, fin=AHORA, unidos=[par]), consola)
    texto = consola.export_text()
    assert "Partidos repetidos que se unieron: 1" in texto and par in texto
    assert "problema" not in texto


# ------------------------------------------------------------------ la temporada


def test_la_temporada_queda_con_cada_partido_una_vez(conn, venue):
    dedup.consolidar(conn, temporada(), venue, AHORA)
    lista = partidos(conn)
    assert len(lista) == 16
    assert len(db.listar_eventos(conn, tipo="recital")) == 7
    # los que informan las dos llevan el día de River, que manda
    assert [cuando(e) for e in lista[:8]] == [
        "19/01", "23/01", "13/02", "20/02", "13/03", "20/03", "17/04", "01/05",
    ]
    assert {e.estado for e in lista} == {"confirmado"}
    # la corrida siguiente, igual, no agrega ni avisa nada
    antes = claves(conn)
    r = dedup.consolidar(conn, temporada(), venue, AHORA + timedelta(days=7))
    assert r.nuevos == [] and r.cambios == [] and claves(conn) == antes


def test_una_base_con_los_siete_pares_guardados_se_une(conn, venue):
    from notificador.dedup import fusionar_repetidos, partidos_repetidos

    dedup.consolidar(conn, recitales(), venue, AHORA)
    de_river = [guardar(conn, venue, river(dia(*d), rival, i)) for rival, i, d, *_ in DOBLES]
    de_espn = [guardar(conn, venue, espn(dia(*d), rival, i)) for *_, rival, i, d in DOBLES]
    for rival, i, d in SOLO_ESPN:
        guardar(conn, venue, espn(dia(*d), rival, i))
    conn.commit()
    antes = claves(conn)
    repetidos, dudosos = partidos_repetidos(conn, venue, AHORA)
    assert [(a.id, b.id) for a, b in repetidos] == list(zip(de_river, de_espn))
    assert dudosos == []

    ahora = AHORA + timedelta(days=7)
    assert fusionar_repetidos(conn, venue, ahora) == list(zip(de_river, de_espn))

    lista = partidos(conn)
    assert len(lista) == 15 and len(db.listar_eventos(conn, tipo="recital")) == 7
    assert {e.estado for e in lista} == {"confirmado"}
    assert antes - claves(conn) == {f"alta:{i}" for i in de_espn} and claves(conn) <= antes
    for e in lista:
        if e.id in de_river:
            assert {f.fuente for f in db.fuentes_de(conn, e.id)} == {"river_oficial", "espn"}
            assert [c.campo for c in db.cambios_de(conn, e.id)] == ["alta"]
            assert e.actualizado_en == ahora
    conn.commit()

    # la segunda vez no encuentra nada y no escribe
    assert fusionar_repetidos(conn, venue, ahora + timedelta(days=7)) == []
    assert not conn.in_transaction
    assert partidos_repetidos(conn, venue, AHORA) == ([], [])


def test_las_cuatro_noches_de_u2_no_se_unen(conn, venue):
    dedup.consolidar(conn, recitales(), venue, AHORA)
    noches = [e for e in db.listar_eventos(conn) if e.titulo == "U2"]
    assert [cuando(e) for e in noches] == ["23/03", "25/03", "27/03", "29/03"]
