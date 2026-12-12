"""Interfaz común de las fuentes de eventos (contrato).

Cada fuente vive en su módulo, hereda de `Source`, se decora con `@registrar`
y expone `fetch(venue, http, ahora) -> SourceResult`. Dentro del módulo, la
lectura de red (`fetch`) va separada del parseo puro, que es lo que se prueba
contra los fixtures de `tests/fixtures/`.
"""

from __future__ import annotations

import importlib
import pkgutil
import time
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any, ClassVar, Literal, Protocol

from notificador.models import FuenteConfig, RawItem, SourceResult, Venue

TipoFuente = Literal["futbol", "promotora", "ticketera", "medio"]


class Http(Protocol):
    """Lo único que una fuente puede usar para salir a la red."""

    def get_text(
        self,
        url: str,
        *,
        ttl_min: int | None = None,
        respetar_robots: bool = True,
        headers: dict[str, str] | None = None,
    ) -> str: ...

    def get_json(
        self,
        url: str,
        *,
        ttl_min: int | None = None,
        respetar_robots: bool = True,
        headers: dict[str, str] | None = None,
    ) -> Any: ...


class Source(ABC):
    nombre: ClassVar[str]  # igual al `id` de la fuente en venues.yaml
    tipo_fuente: ClassVar[TipoFuente]

    def __init__(self, cfg: FuenteConfig) -> None:
        self.cfg = cfg

    @property
    def respetar_robots(self) -> bool:
        return self.cfg.robots == "respetar"

    @abstractmethod
    def fetch(self, venue: Venue, http: Http, ahora: datetime) -> SourceResult:
        """Lee la fuente y devuelve SOLO los ítems de `venue`.

        Puede lanzar excepciones: `ejecutar_fuente` las convierte en estado `error`.
        """


REGISTRO: dict[str, type[Source]] = {}


def registrar(cls: type[Source]) -> type[Source]:
    REGISTRO[cls.nombre] = cls
    return cls


def cargar_fuentes() -> dict[str, type[Source]]:
    """Importa todos los módulos de `notificador.sources` para poblar el registro."""
    import notificador.sources as paquete

    for mod in pkgutil.iter_modules(paquete.__path__):
        if mod.name != "base":
            importlib.import_module(f"notificador.sources.{mod.name}")
    return REGISTRO


def crear_fuente(cfg: FuenteConfig) -> Source:
    cargar_fuentes()
    if cfg.id not in REGISTRO:
        raise KeyError(f"Fuente desconocida en venues.yaml: {cfg.id!r}")
    return REGISTRO[cfg.id](cfg)


def armar_resultado(
    fuente: str, items: list[RawItem], total_parseados: int, requests: int = 0
) -> SourceResult:
    """Decide el estado: `vacia` si no se parseó nada (parser probablemente roto),
    `sin_eventos_venue` si hubo ítems pero ninguno del estadio, `ok` si hay del estadio."""
    if total_parseados == 0:
        estado = "vacia"
    elif not items:
        estado = "sin_eventos_venue"
    else:
        estado = "ok"
    return SourceResult(
        fuente=fuente,
        estado=estado,
        items=items,
        total_parseados=total_parseados,
        requests=requests,
    )


def ejecutar_fuente(source: Source, venue: Venue, http: Http, ahora: datetime) -> SourceResult:
    """Corre una fuente sin dejar que su fallo corte a las demás."""
    t0 = time.monotonic()
    try:
        res = source.fetch(venue, http, ahora)
    except Exception as exc:  # noqa: BLE001 - se reporta, no se silencia
        res = SourceResult(
            fuente=source.nombre, estado="error", error=f"{type(exc).__name__}: {exc}"
        )
    res.duracion_s = round(time.monotonic() - t0, 2)
    return res
