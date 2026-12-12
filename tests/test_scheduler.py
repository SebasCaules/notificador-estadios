"""Tests de `scheduler.que_corre`: intervalos, `force` y `only`."""

from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import AHORA
from notificador import db
from notificador.config import Settings
from notificador.scheduler import que_corre


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None,
        db_path=tmp_path / "s.db",
        full_interval_hours=72,
        watch_interval_hours=24,
    )


def _run_cerrado(conn, tipo, inicio, duracion=timedelta(minutes=2)):
    run_id = db.iniciar_run(conn, tipo, inicio)
    db.cerrar_run(conn, run_id, inicio + duracion, {"fuentes": {}})
    return run_id


def test_base_vacia_corre_todo(conn, settings):
    assert que_corre(conn, settings, AHORA) == ["full", "watch"]


def test_recien_corrido_no_corre_nada(conn, settings):
    _run_cerrado(conn, "full", AHORA)
    _run_cerrado(conn, "watch", AHORA)
    assert que_corre(conn, settings, AHORA + timedelta(hours=1)) == []
    # justo antes del intervalo de watch tampoco
    assert que_corre(conn, settings, AHORA + timedelta(hours=23, minutes=59)) == []


def test_watch_toca_cada_24_horas(conn, settings):
    _run_cerrado(conn, "full", AHORA)
    _run_cerrado(conn, "watch", AHORA)
    assert que_corre(conn, settings, AHORA + timedelta(hours=24)) == ["watch"]
    assert que_corre(conn, settings, AHORA + timedelta(hours=50)) == ["watch"]


def test_full_toca_cada_72_horas_y_arrastra_watch(conn, settings):
    _run_cerrado(conn, "full", AHORA)
    _run_cerrado(conn, "watch", AHORA + timedelta(hours=48))
    # watch corrió hace 24 h justas, full hace 72: corren los dos, full primero
    assert que_corre(conn, settings, AHORA + timedelta(hours=72)) == ["full", "watch"]


def test_full_pendiente_agrega_watch_aunque_watch_este_al_dia(conn, settings):
    _run_cerrado(conn, "full", AHORA)
    _run_cerrado(conn, "watch", AHORA + timedelta(hours=71))
    assert que_corre(conn, settings, AHORA + timedelta(hours=72)) == ["full", "watch"]


def test_el_intervalo_se_mide_desde_el_inicio_del_ultimo_run(conn, settings):
    _run_cerrado(conn, "watch", AHORA, duracion=timedelta(hours=2))
    _run_cerrado(conn, "full", AHORA)
    assert que_corre(conn, settings, AHORA + timedelta(hours=24)) == ["watch"]


def test_usa_el_ultimo_run_cerrado(conn, settings):
    _run_cerrado(conn, "full", AHORA - timedelta(days=10))
    _run_cerrado(conn, "full", AHORA)
    _run_cerrado(conn, "watch", AHORA)
    assert que_corre(conn, settings, AHORA + timedelta(hours=2)) == []


def test_un_run_sin_cerrar_no_cuenta(conn, settings):
    _run_cerrado(conn, "watch", AHORA)
    db.iniciar_run(conn, "full", AHORA)  # se cortó a mitad de camino
    assert que_corre(conn, settings, AHORA + timedelta(hours=1)) == ["full", "watch"]


def test_force_ignora_intervalos(conn, settings):
    _run_cerrado(conn, "full", AHORA)
    _run_cerrado(conn, "watch", AHORA)
    assert que_corre(conn, settings, AHORA, force=True) == ["full", "watch"]


def test_only_full_no_agrega_watch(conn, settings):
    assert que_corre(conn, settings, AHORA, only="full") == ["full"]
    assert que_corre(conn, settings, AHORA, force=True, only="full") == ["full"]


def test_only_full_respeta_el_intervalo(conn, settings):
    _run_cerrado(conn, "full", AHORA)
    assert que_corre(conn, settings, AHORA + timedelta(hours=1), only="full") == []
    assert que_corre(conn, settings, AHORA + timedelta(hours=1), only="full", force=True) == ["full"]


def test_only_watch(conn, settings):
    assert que_corre(conn, settings, AHORA, only="watch") == ["watch"]
    _run_cerrado(conn, "watch", AHORA)
    # full nunca corrió, pero only="watch" lo excluye
    assert que_corre(conn, settings, AHORA + timedelta(hours=1), only="watch") == []
    assert que_corre(conn, settings, AHORA + timedelta(hours=1), only="watch", force=True) == ["watch"]


def test_only_invalido(conn, settings):
    with pytest.raises(ValueError, match="full"):
        que_corre(conn, settings, AHORA, only="todo")


def test_intervalos_configurables(conn, tmp_path):
    s = Settings(_env_file=None, db_path=tmp_path / "x.db", full_interval_hours=24, watch_interval_hours=6)
    _run_cerrado(conn, "full", AHORA)
    _run_cerrado(conn, "watch", AHORA)
    assert que_corre(conn, s, AHORA + timedelta(hours=6)) == ["watch"]
    assert que_corre(conn, s, AHORA + timedelta(hours=24)) == ["full", "watch"]


def test_intervalo_full_acotado_a_24_horas_como_minimo(conn, tmp_path):
    s = Settings(_env_file=None, db_path=tmp_path / "x.db", full_interval_hours=1)
    assert s.full_interval_hours == 24
    _run_cerrado(conn, "full", AHORA)
    _run_cerrado(conn, "watch", AHORA)
    assert que_corre(conn, s, AHORA + timedelta(hours=2), only="full") == []
