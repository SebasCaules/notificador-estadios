"""Configuración: variables de entorno (`.env`) y estadios (`venues.yaml`).

Las variables se escriben en MAYÚSCULAS (`TELEGRAM_BOT_TOKEN`, `DB_PATH`, ...).
Una variable vacía en `.env` cuenta como no configurada.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from notificador.models import Venue

INTERVALO_FULL_MIN = 24
INTERVALO_FULL_MAX = 72


class ConfigError(ValueError):
    """`venues.yaml` (u otra configuración) existe pero su contenido no es válido."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,  # VARIABLE= en .env → se usa el valor por defecto
        extra="ignore",
    )

    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    api_football_key: str | None = None
    db_path: Path = Path("data/notificador.db")
    venues_path: Path = Path("venues.yaml")
    full_interval_hours: int = 72  # se acota a 24..72
    watch_interval_hours: int = 24
    http_user_agent: str = "notificador-estadios/0.1 (prototipo personal; scraping respetuoso)"
    http_cache_ttl_min: int = 180
    http_cache_dir: Path = Path("data/http_cache")
    http_delay_s: float = 1.5
    http_timeout_s: float = 30.0
    http_reintentos: int = 3
    # Vigilancia de noticias (Google News). En GitHub Actions va apagada (NEWS_ENABLED=false).
    news_enabled: bool = True
    # Ids de fuentes de venues.yaml que esta instalación no ejecuta, separados por comas
    # o punto y coma (en GitHub Actions: las que rechazan sus IP). Sus datos anteriores
    # siguen vigentes.
    fuentes_omitidas: str = ""
    # Con True, `update` no envía nada a Telegram: las notificaciones quedan pendientes
    # y las envía otra corrida (la de GitHub) en el modo combinado.
    telegram_diferir: bool = False

    @field_validator("telegram_bot_token", "telegram_chat_id", "api_football_key", mode="before")
    @classmethod
    def _vacio_es_none(cls, valor: Any) -> Any:
        # También cubre valores pasados a mano o con solo espacios.
        if isinstance(valor, str) and not valor.strip():
            return None
        return valor

    @field_validator("full_interval_hours")
    @classmethod
    def _acotar_full(cls, valor: int) -> int:
        return max(INTERVALO_FULL_MIN, min(INTERVALO_FULL_MAX, valor))

    def lista_fuentes_omitidas(self) -> set[str]:
        """Ids de `fuentes_omitidas` en minúsculas, separados por `,` o `;`, sin espacios
        ni elementos vacíos. No valida contra venues.yaml (eso lo avisa `update`)."""
        partes = re.split(r"[,;]", self.fuentes_omitidas or "")
        return {parte.strip().lower() for parte in partes if parte.strip()}


def get_settings() -> Settings:
    """Lee la configuración en cada llamada (sin caché: los tests cambian el entorno)."""
    return Settings()


def cargar_venues(path: Path | None = None) -> list[Venue]:
    """Lee y valida `venues.yaml`. Sin `path` usa `Settings.venues_path`.

    Lanza `FileNotFoundError` si el archivo no existe y `ConfigError` si su
    contenido no es válido, con un mensaje que dice qué corregir.
    """
    ruta = Path(path) if path is not None else get_settings().venues_path
    if not ruta.is_file():
        raise FileNotFoundError(
            f"No se encontró el archivo de estadios {str(ruta)!r} "
            f"(directorio actual: {Path.cwd()}). Corre el comando desde la raíz del "
            "proyecto o indica otra ruta con la variable VENUES_PATH."
        )
    try:
        datos = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{ruta}: YAML inválido: {exc}") from exc

    if not isinstance(datos, dict) or not isinstance(datos.get("venues"), list):
        raise ConfigError(f"{ruta}: falta la lista 'venues:' en la raíz del archivo")
    if not datos["venues"]:
        raise ConfigError(f"{ruta}: la lista 'venues:' está vacía")

    venues: list[Venue] = []
    for i, bloque in enumerate(datos["venues"]):
        nombre = bloque.get("id", f"#{i + 1}") if isinstance(bloque, dict) else f"#{i + 1}"
        try:
            venues.append(Venue.model_validate(bloque))
        except ValidationError as exc:
            raise ConfigError(f"{ruta}: el estadio {nombre!r} no es válido:\n{exc}") from exc

    ids = [v.id for v in venues]
    repetidos = sorted({i for i in ids if ids.count(i) > 1})
    if repetidos:
        raise ConfigError(f"{ruta}: ids de estadio repetidos: {', '.join(repetidos)}")
    for v in venues:
        fuentes = [f.id for f in v.fuentes]
        dup = sorted({f for f in fuentes if fuentes.count(f) > 1})
        if dup:
            raise ConfigError(f"{ruta}: el estadio {v.id!r} repite fuentes: {', '.join(dup)}")
    return venues


def get_venue(venue_id: str | None = None, *, path: Path | None = None) -> Venue:
    """Devuelve el estadio pedido; con `venue_id=None`, el primero del archivo."""
    venues = cargar_venues(path)
    if venue_id is None:
        return venues[0]
    for v in venues:
        if v.id == venue_id:
            return v
    disponibles = ", ".join(v.id for v in venues)
    raise ConfigError(f"Estadio desconocido {venue_id!r}. Disponibles: {disponibles}")
