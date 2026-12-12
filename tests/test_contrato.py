"""Gate de contrato (archivo reservado al orquestador).

Comprueba que cada módulo expone los símbolos públicos acordados en
`.workforce/PLAN.md` con los parámetros acordados. Cada caso lleva el id de la
unidad dueña, así el done-test de una unidad corre solo los suyos:

    uv run pytest tests/test_contrato.py -k A1
"""

from __future__ import annotations

import importlib
import inspect

import pytest

# (unidad, módulo, símbolo "a.b", parámetros que deben existir; None = solo debe existir)
CONTRATO: list[tuple[str, str, str, list[str] | None]] = [
    # A1 — config y http
    ("A1", "notificador.config", "Settings", None),
    ("A1", "notificador.config", "get_settings", []),
    ("A1", "notificador.config", "cargar_venues", ["path"]),
    ("A1", "notificador.config", "get_venue", ["venue_id"]),
    ("A1", "notificador.http", "HttpError", None),
    ("A1", "notificador.http", "RobotsDisallowed", None),
    ("A1", "notificador.http", "HttpClient", ["settings", "usar_cache", "transport"]),
    ("A1", "notificador.http", "HttpClient.get_text", ["url", "ttl_min", "respetar_robots", "headers"]),
    ("A1", "notificador.http", "HttpClient.get_json", ["url", "ttl_min", "respetar_robots", "headers"]),
    ("A1", "notificador.http", "HttpClient.post_json", ["url", "payload"]),
    ("A1", "notificador.http", "HttpClient.close", []),
    # A2 — venue_match y fechas
    ("A2", "notificador.venue_match", "normalizar", ["texto"]),
    ("A2", "notificador.venue_match", "coincide_exacto", ["nombre", "venue", "ciudad"]),
    ("A2", "notificador.venue_match", "coincide_texto", ["texto", "venue", "contexto_local"]),
    ("A2", "notificador.fechas", "TZ", None),
    ("A2", "notificador.fechas", "ahora_local", []),
    ("A2", "notificador.fechas", "a_local", ["dt"]),
    ("A2", "notificador.fechas", "desde_utc_iso", ["s"]),
    ("A2", "notificador.fechas", "local_naive", ["s", "fmt"]),
    ("A2", "notificador.fechas", "solo_fecha", ["d"]),
    ("A2", "notificador.fechas", "parsear_fechas_es", ["texto", "ahora"]),
    ("A2", "notificador.fechas", "iso", ["dt"]),
    ("A2", "notificador.fechas", "desde_iso", ["s"]),
    ("A2", "notificador.fechas", "parsear_duracion", ["s"]),
    # A3 — db
    ("A3", "notificador.db", "conectar", ["path"]),
    ("A3", "notificador.db", "upsert_venue", ["conn", "venue"]),
    ("A3", "notificador.db", "insertar_evento", ["conn", "venue_id", "tipo", "titulo", "artistas_o_equipos", "fecha_hora_inicio", "hora_confirmada", "estado", "confianza", "url_entradas", "ahora"]),
    ("A3", "notificador.db", "actualizar_evento", ["conn", "event_id", "ahora"]),
    ("A3", "notificador.db", "obtener_evento", ["conn", "event_id"]),
    ("A3", "notificador.db", "listar_eventos", ["conn", "venue_id", "desde", "hasta", "tipo", "estados"]),
    ("A3", "notificador.db", "eventos_en_dia", ["conn", "venue_id", "dia", "tolerancia_dias"]),
    ("A3", "notificador.db", "buscar_fuente", ["conn", "fuente", "id_externo"]),
    ("A3", "notificador.db", "upsert_fuente", ["conn", "event_id", "item", "hash_contenido", "ahora"]),
    ("A3", "notificador.db", "fuentes_de", ["conn", "event_id"]),
    ("A3", "notificador.db", "ultima_vista_por_fuente", ["conn"]),
    ("A3", "notificador.db", "registrar_cambio", ["conn", "event_id", "campo", "valor_anterior", "valor_nuevo", "fuente", "ahora"]),
    ("A3", "notificador.db", "cambios_de", ["conn", "event_id"]),
    ("A3", "notificador.db", "cambios_desde", ["conn", "desde"]),
    ("A3", "notificador.db", "obtener_cambio", ["conn", "change_id"]),
    ("A3", "notificador.db", "insertar_noticia", ["conn", "noticia"]),
    ("A3", "notificador.db", "noticias_de", ["conn", "event_id"]),
    ("A3", "notificador.db", "crear_notificacion", ["conn", "event_id", "tipo", "clave", "mensaje", "ahora"]),
    ("A3", "notificador.db", "notificaciones_pendientes", ["conn"]),
    ("A3", "notificador.db", "marcar_notificacion", ["conn", "notif_id", "estado"]),
    ("A3", "notificador.db", "iniciar_run", ["conn", "tipo", "ahora"]),
    ("A3", "notificador.db", "cerrar_run", ["conn", "run_id", "ahora", "resultado"]),
    ("A3", "notificador.db", "ultimo_run", ["conn", "tipo"]),
    ("A3", "notificador.db", "contar", ["conn"]),
    # B — fuentes (cada módulo registra su clase con @registrar)
    ("B1", "notificador.sources.ticketing_allaccess", "AllAccess.fetch", ["venue", "http", "ahora"]),
    ("B2", "notificador.sources.promoter_livenation", "LiveNation.fetch", ["venue", "http", "ahora"]),
    ("B3", "notificador.sources.promoter_df", "DFEntertainment.fetch", ["venue", "http", "ahora"]),
    ("B4", "notificador.sources.promoter_daleplay", "DalePlay.fetch", ["venue", "http", "ahora"]),
    ("B5", "notificador.sources.media_indiehoy", "IndieHoy.fetch", ["venue", "http", "ahora"]),
    ("B6", "notificador.sources.football_base", "FootballSource", None),
    ("B6", "notificador.sources.football_base", "item_partido", ["fuente", "id_externo", "venue", "local", "visitante", "inicio", "hora_confirmada"]),
    ("B6", "notificador.sources.football_river", "RiverOficial.fetch", ["venue", "http", "ahora"]),
    ("B7", "notificador.sources.football_espn", "Espn.fetch", ["venue", "http", "ahora"]),
    ("B8", "notificador.sources.football_thesportsdb", "TheSportsDB.fetch", ["venue", "http", "ahora"]),
    ("B8", "notificador.sources.football_api_football", "ApiFootball.fetch", ["venue", "http", "ahora"]),
    # B9 / B10 — vigilancia
    ("B9", "notificador.watch.news", "NewsClassifier", None),
    ("B9", "notificador.watch.news", "KeywordClassifier", ["keywords"]),
    ("B9", "notificador.watch.news", "KeywordClassifier.clasificar", ["titulo", "descripcion", "evento"]),
    ("B9", "notificador.watch.news", "construir_consulta", ["evento", "venue", "dias"]),
    ("B9", "notificador.watch.news", "url_busqueda", ["consulta"]),
    ("B9", "notificador.watch.news", "parsear_rss", ["xml"]),
    ("B9", "notificador.watch.news", "buscar_noticias", ["evento", "venue", "http", "ahora", "dias", "clasificador"]),
    ("B10", "notificador.watch.weather", "url_pronostico", ["venue", "dia"]),
    ("B10", "notificador.watch.weather", "evaluar", ["payload", "inicio", "hora_confirmada", "tipo", "venue"]),
    ("B10", "notificador.watch.weather", "pronostico_evento", ["evento", "venue", "http", "ahora"]),
    # B11 — salidas
    ("B11", "notificador.outputs.ics", "generar_ics", ["eventos", "venue", "fuentes_por_evento", "ahora"]),
    ("B11", "notificador.outputs.ics", "exportar_ics", ["conn", "venue", "out", "ahora"]),
    ("B11", "notificador.outputs.telegram", "TelegramError", None),
    ("B11", "notificador.outputs.telegram", "TelegramClient", ["token", "chat_id", "http"]),
    ("B11", "notificador.outputs.telegram", "TelegramClient.enviar", ["texto"]),
    ("B11", "notificador.outputs.telegram", "desde_settings", ["settings", "http"]),
    ("B11", "notificador.outputs.telegram", "armar_mensajes", ["notificaciones"]),
    ("B11", "notificador.outputs.telegram", "despachar", ["conn", "notificaciones", "telegram"]),
    # C1 — consolidación, cambios y notificaciones
    ("C1", "notificador.dedup", "clave_titulo", ["titulo", "participantes", "tipo"]),
    ("C1", "notificador.dedup", "similitud", ["clave_a", "clave_b"]),
    ("C1", "notificador.dedup", "hash_item", ["item"]),
    ("C1", "notificador.dedup", "buscar_evento", ["conn", "item", "venue"]),
    ("C1", "notificador.dedup", "consolidar", ["conn", "items", "venue", "ahora"]),
    ("C1", "notificador.changes", "aplicar_canonico", ["conn", "event_id", "venue", "ahora"]),
    ("C1", "notificador.changes", "marcar_finalizados", ["conn", "venue", "ahora"]),
    ("C1", "notificador.changes", "marcar_posible_cambio", ["conn", "event_id", "noticia", "ahora"]),
    ("C1", "notificador.changes", "registrar_riesgo", ["conn", "event_id", "riesgo", "ahora"]),
    ("C1", "notificador.changes", "eventos_no_listados", ["conn", "venue", "ahora"]),
    ("C1", "notificador.notificaciones", "notificar_alta", ["conn", "evento", "ahora"]),
    ("C1", "notificador.notificaciones", "notificar_cambio", ["conn", "evento", "cambio", "ahora"]),
    ("C1", "notificador.notificaciones", "notificar_noticia", ["conn", "evento", "noticia", "ahora"]),
    ("C1", "notificador.notificaciones", "notificar_clima", ["conn", "evento", "riesgo", "ahora"]),
    # C2 — scheduler y pipeline
    ("C2", "notificador.scheduler", "que_corre", ["conn", "settings", "ahora", "force", "only"]),
    ("C2", "notificador.pipeline", "correr_full", ["conn", "venue", "http", "ahora"]),
    ("C2", "notificador.pipeline", "correr_watch", ["conn", "venue", "http", "ahora", "news_days"]),
    ("C2", "notificador.pipeline", "actualizar", ["settings", "venue", "http", "ahora", "force", "only", "dry_run", "news_days", "conn", "telegram"]),
    # C3 — consola y CLI
    ("C3", "notificador.outputs.console", "mostrar_resumen", ["resumen"]),
    ("C3", "notificador.outputs.console", "mostrar_eventos", ["eventos"]),
    ("C3", "notificador.outputs.console", "mostrar_evento", ["evento", "fuentes", "cambios", "noticias"]),
    ("C3", "notificador.outputs.console", "mostrar_cambios", ["cambios"]),
    ("C3", "notificador.outputs.console", "mostrar_fuentes", ["venue", "run_full", "run_watch"]),
    ("C3", "notificador.cli", "app", None),
    # F1 — vigencia de fuentes omitidas, reintento de Telegram y `sources --strict`
    ("F1", "notificador.db", "notificaciones_pendientes", ["conn", "reintentar_errores_desde"]),
    ("F1", "notificador.db", "texto_de_fecha", ["dt"]),
    ("F1", "notificador.db", "referencias_por_fuente", ["conn", "estados"]),
    ("F1", "notificador.db", "ultimo_resultado_por_fuente", ["conn", "tipo"]),
    ("F1", "notificador.pipeline", "correr_full", ["conn", "venue", "http", "ahora", "omitidas"]),
    ("F1", "notificador.outputs.console", "mostrar_fuentes", ["venue", "run_full", "run_watch", "console", "ejecutados_full", "ejecutados_watch", "omitidas"]),
    ("F1", "notificador.cli", "sources", ["strict", "max_horas"]),
    ("F1", "notificador.cli", "update", ["strict"]),
]


def _resolver(modulo: str, simbolo: str):
    obj = importlib.import_module(modulo)
    for parte in simbolo.split("."):
        obj = getattr(obj, parte)
    return obj


@pytest.mark.parametrize(
    "unidad,modulo,simbolo,params",
    CONTRATO,
    ids=[f"{u}-{m.removeprefix('notificador.')}.{s}" for u, m, s, _ in CONTRATO],
)
def test_contrato(unidad: str, modulo: str, simbolo: str, params: list[str] | None) -> None:
    obj = _resolver(modulo, simbolo)
    if params is None:
        return
    firma = inspect.signature(obj)
    faltan = [p for p in params if p not in firma.parameters]
    assert not faltan, f"{modulo}.{simbolo} no tiene los parámetros {faltan}; firma real: {firma}"


FUENTES_REGISTRADAS = [
    ("B1", "allaccess"), ("B2", "livenation"), ("B3", "df_entertainment"), ("B4", "daleplay"),
    ("B5", "indiehoy"), ("B6", "river_oficial"), ("B7", "espn"), ("B8", "thesportsdb"),
    ("B8", "api_football"),
]


@pytest.mark.parametrize("unidad,nombre", FUENTES_REGISTRADAS, ids=[f"{u}-registro-{n}" for u, n in FUENTES_REGISTRADAS])
def test_fuente_registrada(unidad: str, nombre: str) -> None:
    from notificador.sources.base import cargar_fuentes

    assert nombre in cargar_fuentes(), f"la fuente {nombre!r} no está en el registro"
