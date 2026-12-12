"""Fuente API-Football (stub documentado).

API-Football (api-sports.io) requiere una cuenta y una key propia, y no se pudo
verificar su cobertura del estadio. Queda registrada para que `venues.yaml` la
pueda nombrar, pero está deshabilitada allí y el pipeline no la ejecuta.

Para activarla habría que: abrir la cuenta, comprobar que los partidos del
estadio traen el `venue` correcto y escribir el parseo aquí. Ver
`docs/ACCOUNTS.md`.
"""

from __future__ import annotations

from datetime import datetime

from notificador.models import SourceResult, Venue
from notificador.sources.base import Http, Source, registrar


@registrar
class ApiFootball(Source):
    nombre = "api_football"
    tipo_fuente = "futbol"

    def fetch(self, venue: Venue, http: Http, ahora: datetime) -> SourceResult:
        raise NotImplementedError(
            "API-Football no está verificada: requiere cuenta. Ver docs/ACCOUNTS.md"
        )
