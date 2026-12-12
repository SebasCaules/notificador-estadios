"""Base común de los adaptadores de fútbol.

Todas las fuentes de partidos (River oficial, ESPN, …) heredan de `FootballSource` y arman
sus ítems con `item_partido`, así el título y los participantes siguen la misma convención
en todas: `"<local> vs <visitante>"` y `[local, visitante]`. Eso es lo que permite que la
consolidación reconozca el mismo partido informado por fuentes distintas.
"""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar

from notificador.fechas import a_local
from notificador.models import EstadoReportado, RawItem, Venue
from notificador.sources.base import Source, TipoFuente


class FootballSource(Source):
    """Base de las fuentes de fútbol. No se registra: cada adaptador concreto sí."""

    tipo_fuente: ClassVar[TipoFuente] = "futbol"


def item_partido(
    *,
    fuente: str,
    id_externo: str,
    venue: Venue,
    local: str,
    visitante: str,
    inicio: datetime,
    hora_confirmada: bool,
    competicion: str | None = None,
    url: str | None = None,
    venue_texto: str | None = None,
    estado_reportado: EstadoReportado = "programado",
) -> RawItem:
    """Arma el `RawItem` de un partido con la convención común de título y participantes.

    `inicio` debe tener zona horaria (se pasa a hora de Buenos Aires); uno sin zona es un
    error. Si la hora no está confirmada, quien llama ya debe haberlo puesto a las 00:00
    locales del día del partido.
    """
    local = local.strip()
    visitante = visitante.strip()
    return RawItem(
        fuente=fuente,
        id_externo=str(id_externo),
        venue_id=venue.id,
        tipo="partido",
        titulo=f"{local} vs {visitante}",
        participantes=[local, visitante],
        inicio=a_local(inicio),
        hora_confirmada=hora_confirmada,
        estado_reportado=estado_reportado,
        url=url,
        venue_texto=venue_texto,
        extra={"competicion": competicion},
    )
