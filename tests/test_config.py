"""Tests de `notificador.config`: Settings, venues.yaml y get_venue."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import RAIZ

from notificador.config import ConfigError, Settings, cargar_venues, get_settings, get_venue

VARIABLES = [
    "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "API_FOOTBALL_KEY", "DB_PATH", "VENUES_PATH",
    "FULL_INTERVAL_HOURS", "WATCH_INTERVAL_HOURS", "HTTP_USER_AGENT", "HTTP_CACHE_TTL_MIN",
    "HTTP_CACHE_DIR", "HTTP_DELAY_S", "HTTP_TIMEOUT_S", "HTTP_REINTENTOS", "NEWS_ENABLED",
    "FUENTES_OMITIDAS", "TELEGRAM_DIFERIR",
]


@pytest.fixture(autouse=True)
def entorno_limpio(monkeypatch: pytest.MonkeyPatch) -> None:
    """Que ni el entorno del usuario ni un .env real afecten estos tests."""
    for var in VARIABLES:
        monkeypatch.delenv(var, raising=False)


# ------------------------------------------------------------------- Settings


def test_valores_por_defecto() -> None:
    s = Settings(_env_file=None)
    assert s.telegram_bot_token is None
    assert s.telegram_chat_id is None
    assert s.api_football_key is None
    assert s.db_path == Path("data/notificador.db")
    assert s.venues_path == Path("venues.yaml")
    assert s.full_interval_hours == 72
    assert s.watch_interval_hours == 24
    assert s.http_user_agent.startswith("notificador-estadios/0.1 ")
    assert s.http_cache_ttl_min == 180
    assert s.http_cache_dir == Path("data/http_cache")
    assert s.http_delay_s == 1.5
    assert s.http_timeout_s == 30.0
    assert s.http_reintentos == 3
    assert s.news_enabled is True
    assert s.fuentes_omitidas == ""
    assert s.lista_fuentes_omitidas() == set()
    assert s.telegram_diferir is False


@pytest.mark.parametrize(
    "valor,esperado",
    [("false", False), ("False", False), ("0", False), ("no", False),
     ("true", True), ("1", True), ("yes", True)],
)
def test_news_enabled_desde_entorno(
    monkeypatch: pytest.MonkeyPatch, valor: str, esperado: bool
) -> None:
    monkeypatch.setenv("NEWS_ENABLED", valor)
    assert Settings(_env_file=None).news_enabled is esperado


def test_news_enabled_desde_env_file_y_vacio(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("NEWS_ENABLED=false\n", encoding="utf-8")
    assert Settings(_env_file=env).news_enabled is False
    env.write_text("NEWS_ENABLED=\n", encoding="utf-8")
    assert Settings(_env_file=env).news_enabled is True  # vacío → valor por defecto


def test_news_enabled_documentada_en_env_example() -> None:
    texto = (RAIZ / ".env.example").read_text(encoding="utf-8")
    assert "\nNEWS_ENABLED=true\n" in texto


@pytest.mark.parametrize(
    "valor,esperado",
    [
        ("allaccess,espn", {"allaccess", "espn"}),
        (" allaccess , espn ,", {"allaccess", "espn"}),
        (",,espn,,", {"espn"}),
        ("allaccess", {"allaccess"}),
        (" , ", set()),
        # minúsculas y punto y coma
        (" AllAccess , ,ESPN ", {"allaccess", "espn"}),
        ("allaccess;espn", {"allaccess", "espn"}),
        ("allaccess; Espn ,river_oficial;;", {"allaccess", "espn", "river_oficial"}),
        (" ; ,", set()),
    ],
)
def test_fuentes_omitidas_desde_entorno(
    monkeypatch: pytest.MonkeyPatch, valor: str, esperado: set[str]
) -> None:
    monkeypatch.setenv("FUENTES_OMITIDAS", valor)
    assert Settings(_env_file=None).lista_fuentes_omitidas() == esperado


def test_fuentes_omitidas_a_mano_y_desde_env_file(tmp_path: Path) -> None:
    assert Settings(_env_file=None, fuentes_omitidas="a, b").lista_fuentes_omitidas() == {"a", "b"}
    env = tmp_path / ".env"
    env.write_text("FUENTES_OMITIDAS=allaccess,espn\n", encoding="utf-8")
    assert Settings(_env_file=env).lista_fuentes_omitidas() == {"allaccess", "espn"}
    env.write_text("FUENTES_OMITIDAS=\n", encoding="utf-8")
    assert Settings(_env_file=env).lista_fuentes_omitidas() == set()
    env.write_text("FUENTES_OMITIDAS=AllAccess;ESPN\n", encoding="utf-8")
    assert Settings(_env_file=env).lista_fuentes_omitidas() == {"allaccess", "espn"}


@pytest.mark.parametrize(
    "valor,esperado",
    [("true", True), ("1", True), ("yes", True), ("false", False), ("0", False)],
)
def test_telegram_diferir_desde_entorno(
    monkeypatch: pytest.MonkeyPatch, valor: str, esperado: bool
) -> None:
    monkeypatch.setenv("TELEGRAM_DIFERIR", valor)
    assert Settings(_env_file=None).telegram_diferir is esperado


def test_telegram_diferir_vacio_es_falso(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("TELEGRAM_DIFERIR=\n", encoding="utf-8")
    assert Settings(_env_file=env).telegram_diferir is False


def test_fuentes_omitidas_y_telegram_diferir_documentadas_en_env_example() -> None:
    texto = (RAIZ / ".env.example").read_text(encoding="utf-8")
    assert "\nFUENTES_OMITIDAS=\n" in texto
    assert "\nTELEGRAM_DIFERIR=false\n" in texto


def test_variables_de_entorno_en_mayusculas(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")
    monkeypatch.setenv("DB_PATH", "/tmp/otra.db")
    monkeypatch.setenv("HTTP_DELAY_S", "0.25")
    monkeypatch.setenv("HTTP_REINTENTOS", "5")
    s = Settings(_env_file=None)
    assert s.telegram_bot_token == "123:abc"
    assert s.telegram_chat_id == "-100"
    assert s.db_path == Path("/tmp/otra.db")
    assert s.http_delay_s == 0.25
    assert s.http_reintentos == 5


def test_env_file_y_cadenas_vacias(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(
        "TELEGRAM_BOT_TOKEN=\n"
        "TELEGRAM_CHAT_ID=\n"
        "API_FOOTBALL_KEY=   \n"
        "WATCH_INTERVAL_HOURS=12\n"
        "HTTP_CACHE_DIR=cache/x\n",
        encoding="utf-8",
    )
    s = Settings(_env_file=env)
    assert s.telegram_bot_token is None
    assert s.telegram_chat_id is None
    assert s.api_football_key is None
    assert s.watch_interval_hours == 12
    assert s.http_cache_dir == Path("cache/x")


def test_cadena_vacia_pasada_a_mano_es_none() -> None:
    s = Settings(_env_file=None, telegram_bot_token="", telegram_chat_id="  ")
    assert s.telegram_bot_token is None
    assert s.telegram_chat_id is None


@pytest.mark.parametrize(
    "valor,esperado", [(1, 24), (23, 24), (24, 24), (48, 48), (72, 72), (73, 72), (500, 72)]
)
def test_full_interval_se_acota(valor: int, esperado: int) -> None:
    assert Settings(_env_file=None, full_interval_hours=valor).full_interval_hours == esperado


def test_full_interval_se_acota_desde_entorno(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FULL_INTERVAL_HOURS", "6")
    assert Settings(_env_file=None).full_interval_hours == 24


def test_get_settings_lee_el_env_del_directorio_actual(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("TELEGRAM_CHAT_ID=42\nDB_PATH=\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    s = get_settings()
    assert s.telegram_chat_id == "42"
    assert s.db_path == Path("data/notificador.db")  # vacío → valor por defecto
    # Sin caché: un cambio en el entorno se ve en la siguiente llamada.
    monkeypatch.setenv("DB_PATH", str(tmp_path / "x.db"))
    assert get_settings().db_path == tmp_path / "x.db"


# ------------------------------------------------------------------ venues.yaml


def test_cargar_venues_real() -> None:
    venues = cargar_venues(RAIZ / "venues.yaml")
    assert [v.id for v in venues] == ["monumental"]
    v = venues[0]
    assert v.ciudad == "Buenos Aires"
    assert "Estadio Mâs Monumental" in v.alias_fuertes
    assert "Estadio Monumental" in v.alias_ambiguos
    assert v.fuente("allaccess").params["venue_slug"] == "estadio-river"
    assert v.fuente("api_football").habilitada is False
    assert v.noticias.robots == "exento"
    assert v.clima.codigos_tormenta == [95, 96, 97, 99]


def test_cargar_venues_usa_venues_path_de_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VENUES_PATH", str(RAIZ / "venues.yaml"))
    assert cargar_venues()[0].id == "monumental"


def test_cargar_venues_archivo_inexistente(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="No se encontró el archivo de estadios"):
        cargar_venues(tmp_path / "no-existe.yaml")


def test_cargar_venues_yaml_roto(tmp_path: Path) -> None:
    ruta = tmp_path / "v.yaml"
    ruta.write_text("venues: [\n  - id: x\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="YAML inválido"):
        cargar_venues(ruta)


@pytest.mark.parametrize("contenido", ["", "otra_cosa: 1\n", "venues: {}\n"])
def test_cargar_venues_sin_lista(tmp_path: Path, contenido: str) -> None:
    ruta = tmp_path / "v.yaml"
    ruta.write_text(contenido, encoding="utf-8")
    with pytest.raises(ConfigError, match="venues"):
        cargar_venues(ruta)


def test_cargar_venues_lista_vacia(tmp_path: Path) -> None:
    ruta = tmp_path / "v.yaml"
    ruta.write_text("venues: []\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="vacía"):
        cargar_venues(ruta)


def test_cargar_venues_estadio_invalido_nombra_el_estadio(tmp_path: Path) -> None:
    ruta = tmp_path / "v.yaml"
    ruta.write_text(
        "venues:\n  - id: roto\n    nombre: X\n    ciudad: Y\n    lat: no-es-numero\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="'roto'") as exc:
        cargar_venues(ruta)
    assert "lat" in str(exc.value)  # el campo con problemas
    assert "alias_fuertes" in str(exc.value)  # y el que falta


def _venue_minimo(id_: str, fuentes: str = "") -> str:
    return (
        f"  - id: {id_}\n    nombre: N\n    ciudad: C\n    lat: 0\n    lon: 0\n"
        f"    alias_fuertes: [N]\n{fuentes}"
    )


def test_cargar_venues_ids_repetidos(tmp_path: Path) -> None:
    ruta = tmp_path / "v.yaml"
    ruta.write_text("venues:\n" + _venue_minimo("a") + _venue_minimo("a"), encoding="utf-8")
    with pytest.raises(ConfigError, match="repetidos: a"):
        cargar_venues(ruta)


def test_cargar_venues_fuente_repetida(tmp_path: Path) -> None:
    ruta = tmp_path / "v.yaml"
    fuentes = "    fuentes:\n      - id: espn\n      - id: espn\n"
    ruta.write_text("venues:\n" + _venue_minimo("a", fuentes), encoding="utf-8")
    with pytest.raises(ConfigError, match="repite fuentes: espn"):
        cargar_venues(ruta)


# -------------------------------------------------------------------- get_venue


def test_get_venue_primero_y_por_id(tmp_path: Path) -> None:
    ruta = tmp_path / "v.yaml"
    ruta.write_text("venues:\n" + _venue_minimo("uno") + _venue_minimo("dos"), encoding="utf-8")
    assert get_venue(path=ruta).id == "uno"
    assert get_venue("dos", path=ruta).id == "dos"
    with pytest.raises(ConfigError, match="Disponibles: uno, dos"):
        get_venue("tres", path=ruta)


def test_get_venue_real_desde_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VENUES_PATH", str(RAIZ / "venues.yaml"))
    assert get_venue().id == "monumental"
    assert get_venue("monumental").nombre.startswith("Estadio Monumental")
