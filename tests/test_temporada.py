"""La temporada 2027 entera, semana por semana, con cada partido una sola vez.

Cada lunes corre primero GitHub (sin ESPN) y después la Mac (con las dos fuentes), con las
respuestas que darían River y ESPN ese día, armadas acá. River publica el mes en curso y
los cinco siguientes, en sábado; ESPN publica todo lo que falta, en domingo. Ninguna pone
hora hasta unos 12 días antes del partido, y no la confirman a la vez.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from itertools import combinations
from typing import NamedTuple

from conftest import TZ, FakeHttp
from notificador import db, pipeline
from notificador.config import Settings


class Partido(NamedTuple):
    rival: str  # según River
    rival_espn: str
    domingo: datetime  # el día que pone ESPN sin hora
    real: datetime  # cuándo se juega
    primero: str  # qué fuente confirma la hora primero
    sabado: datetime  # el día que pone River sin hora


def _partido(
    rival: str,
    dia: tuple[int, int],
    corrimiento: int,
    hora: tuple[int, int],
    primero: str,
    rival_espn: str | None = None,
    anticipo_river: int = 1,
) -> Partido:
    """`corrimiento`: días entre el domingo de ESPN y el día en que se juega."""
    domingo = datetime(2027, *dia, tzinfo=TZ)
    real = (domingo + timedelta(days=corrimiento)).replace(hour=hora[0], minute=hora[1])
    sabado = domingo - timedelta(days=anticipo_river)
    return Partido(rival, rival_espn or rival, domingo, real, primero, sabado)


SABADO, DOMINGO, VIERNES, LUNES = -1, 0, -2, 1

PARTIDOS = [
    # amistoso de un martes: las dos fuentes lo ponen el mismo día
    _partido("Inter Miami", (1, 19), DOMINGO, (17, 0), "espn", "Inter Miami CF", 0),
    _partido("Gimnasia La Plata", (1, 24), SABADO, (21, 0), "river_oficial"),
    _partido("Deportivo Riestra", (2, 14), DOMINGO, (17, 0), "espn"),
    _partido("Defensa y Justicia", (2, 21), SABADO, (19, 30), "espn"),
    # ESPN confirma el domingo a la noche y River sigue en el sábado
    _partido("Banfield", (3, 14), DOMINGO, (21, 30), "espn"),
    _partido("Unión", (3, 21), VIERNES, (21, 0), "espn", "Unión (Santa Fe)"),
    _partido("Argentinos Juniors", (4, 18), LUNES, (19, 0), "river_oficial"),
    _partido("Gimnasia Mendoza", (5, 2), DOMINGO, (17, 0), "river_oficial", "Gimnasia (Mendoza)"),
    _partido("Talleres", (7, 11), SABADO, (21, 0), "espn", "Talleres (Córdoba)"),
    _partido("San Lorenzo", (7, 18), DOMINGO, (15, 0), "river_oficial"),
    _partido("Atlético Tucumán", (8, 15), VIERNES, (20, 0), "river_oficial"),
    _partido("Newell's Old Boys", (8, 22), LUNES, (21, 15), "espn"),
    _partido("Instituto", (9, 5), SABADO, (18, 0), "river_oficial", "Instituto (Córdoba)"),
    _partido("Boca Juniors", (9, 12), DOMINGO, (17, 0), "espn"),
    _partido("Platense", (10, 10), DOMINGO, (21, 30), "espn"),
    _partido("Independiente Rivadavia", (10, 31), SABADO, (17, 0), "river_oficial"),
]


def hora_publicada(p: Partido, fuente: str, ahora: datetime) -> bool:
    """La primera en confirmar lo hace 12 días antes; la otra, 5 días antes."""
    anticipo = 12 if p.primero == fuente else 5
    return ahora.date() >= p.real.date() - timedelta(days=anticipo)


def jugado(p: Partido, ahora: datetime) -> bool:
    return ahora > p.real + timedelta(hours=2)


# ------------------------------------------------------------------ las respuestas


def respuesta_river(url: str, ahora: datetime) -> str:
    mes, anio = (int(re.search(rf"{campo}=(\d+)", url).group(1)) for campo in ("month", "year"))
    datos = []
    for n, p in enumerate(PARTIDOS):
        confirmado = hora_publicada(p, "river_oficial", ahora)
        inicio = p.real if confirmado else p.sabado
        if (inicio.month, inicio.year) != (mes, anio):
            continue
        datos.append(
            {
                "opta_match_id": f"r{n}",
                "match_date": f"{inicio:%Y-%m-%d %H:%M:%S}",
                "home_team_name": "River Plate",
                "away_team_name": p.rival,
                "match_status": "finished" if jugado(p, ahora) else "scheduled",
                "venue_name": "Estadio Más Monumental",
                "venue_city": "Buenos Aires",
                "schedule_unassigned": not confirmado,
            }
        )
    return json.dumps({"success": True, "data": datos})


def respuesta_espn(url: str, ahora: datetime) -> str:
    eventos = []
    # el calendario de la Selección (id 202) no tiene partidos
    for n, p in enumerate(PARTIDOS if "/id/16/" in url else []):
        if jugado(p, ahora):
            continue  # el calendario solo lista lo que falta
        confirmado = hora_publicada(p, "espn", ahora)
        # sin hora, ESPN publica una ficticia (20:00Z) con `tbd`
        inicio = p.real if confirmado else p.domingo.replace(hour=17)
        eventos.append(
            {
                "id": f"e{n}",
                "date": f"{inicio.astimezone(timezone.utc):%Y-%m-%dT%H:%MZ}",
                "tbd": not confirmado,
                "teams": [
                    {"displayName": "River Plate", "isHome": True},
                    {"displayName": p.rival_espn, "isHome": False},
                ],
                "venue": {"fullName": "Estadio Más Monumental", "address": {"city": "Buenos Aires"}},
            }
        )
    datos = {"page": {"content": {"fixtures": {"events": eventos}}}}
    return f"<script>window['__espnfitt__'] = {json.dumps(datos)};</script>"


# ------------------------------------------------------------------ la simulación


def test_de_enero_a_octubre_cada_partido_una_vez(conn, venue, monkeypatch, tmp_path):
    ids = ("river_oficial", "espn")
    venue = venue.model_copy(update={"fuentes": [f for f in venue.fuentes if f.id in ids]})
    monkeypatch.setattr(pipeline.weather, "pronostico_evento", lambda *a, **k: None)

    def correr(ahora: datetime, omitidas: str) -> None:
        settings = Settings(
            _env_file=None,
            db_path=tmp_path / "no-se-usa.db",
            news_enabled=False,
            fuentes_omitidas=omitidas,
            telegram_diferir=True,
        )
        http = FakeHttp(
            {
                r"https://www\.riverplate\.com/.*": lambda url: respuesta_river(url, ahora),
                r"https://www\.espn\.com\.ar/.*": lambda url: respuesta_espn(url, ahora),
            }
        )
        resumen = pipeline.actualizar(
            settings=settings, venue=venue, http=http, ahora=ahora, force=True, conn=conn
        )
        assert not resumen.hay_fallas, resumen.fuentes

    def comprobar(ahora: datetime) -> list:
        eventos = db.listar_eventos(conn, tipo="partido")
        dias = [(e.fecha_hora_inicio.date(), e.titulo) for e in eventos]
        repetidos = [(a, b) for a, b in combinations(dias, 2) if abs((a[0] - b[0]).days) <= 3]
        assert repetidos == [], f"repetidos el {ahora:%d/%m %H:%M}"
        reprogramados = [e.titulo for e in eventos if e.estado == "reprogramado"]
        assert reprogramados == [], f"reprogramados el {ahora:%d/%m %H:%M}"
        return eventos

    lunes = datetime(2027, 1, 4, tzinfo=TZ)
    while lunes.month <= 10:
        github = lunes.replace(hour=6, minute=23)
        correr(github, "espn")
        comprobar(github)
        mac = lunes.replace(hour=8, minute=30)
        correr(mac, "")
        por_titulo = {e.titulo: e for e in comprobar(mac)}
        # desde que una de las dos confirma, y hasta que se juega, vale la fecha real
        for p in PARTIDOS:
            if hora_publicada(p, p.primero, mac) and not jugado(p, mac):
                e = por_titulo[f"River Plate vs {p.rival}"]
                assert (e.fecha_hora_inicio, e.hora_confirmada) == (p.real, True), (
                    f"{p.rival} el {mac:%d/%m}"
                )
        lunes += timedelta(days=7)

    eventos = db.listar_eventos(conn, tipo="partido")
    assert len(eventos) == len(PARTIDOS) == 16
    assert {e.titulo: (e.fecha_hora_inicio, e.hora_confirmada) for e in eventos} == {
        f"River Plate vs {p.rival}": (p.real, True) for p in PARTIDOS
    }
    # ningún ajuste de la fecha tentativa quedó como cambio de fecha
    cambios = conn.execute("SELECT * FROM event_changes WHERE campo = 'fecha_hora_inicio'")
    assert cambios.fetchall() == []
