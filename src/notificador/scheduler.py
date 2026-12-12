"""Decide qué corridas tocan en una ejecución de `update`.

Hay dos corridas:
- `full`: consulta todas las fuentes de eventos y consolida (cada `full_interval_hours`).
- `watch`: vigila noticias y clima de los eventos próximos (cada `watch_interval_hours`).

El intervalo se mide desde el `inicio` de la última corrida **cerrada** de ese tipo
(`db.ultimo_run`): una corrida que se cortó a mitad de camino no cuenta. Es la misma
referencia que usa la CLI para decir cuándo vuelve a tocar.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from notificador import db
from notificador.config import Settings

CORRIDAS = ("full", "watch")


def _toca(conn: sqlite3.Connection, tipo: str, horas: float, ahora: datetime) -> bool:
    """True si no hay corrida cerrada de `tipo` o ya pasaron `horas` desde su inicio."""
    ultimo = db.ultimo_run(conn, tipo)
    if ultimo is None or ultimo.get("inicio") is None:
        return True
    return ahora - ultimo["inicio"] >= timedelta(hours=horas)


def que_corre(
    conn: sqlite3.Connection,
    settings: Settings,
    ahora: datetime,
    *,
    force: bool = False,
    only: str | None = None,
) -> list[str]:
    """Subconjunto ordenado de `["full", "watch"]` que corresponde correr ahora.

    - `full` toca si nunca corrió o pasaron `full_interval_hours`.
    - `watch` toca si nunca corrió o pasaron `watch_interval_hours`, y siempre que
      corra `full` (después de consolidar conviene vigilar lo recién leído).
    - `force` ignora los intervalos.
    - `only` restringe a ese tipo: con `only="full"` no se agrega `watch`.
    """
    if only is not None and only not in CORRIDAS:
        raise ValueError(f"Corrida desconocida {only!r}: debe ser 'full' o 'watch'")

    toca_full = force or _toca(conn, "full", settings.full_interval_hours, ahora)
    if only == "full":
        return ["full"] if toca_full else []

    toca_watch = force or _toca(conn, "watch", settings.watch_interval_hours, ahora)
    if only == "watch":
        return ["watch"] if toca_watch else []

    corridas = []
    if toca_full:
        corridas.append("full")
    if toca_full or toca_watch:
        corridas.append("watch")
    return corridas
