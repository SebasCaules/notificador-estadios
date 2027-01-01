"""Orquestación de una actualización: corridas `full` y `watch`, registro y despacho.

- `correr_full`: ejecuta las fuentes de eventos del estadio, consolida y marca los
  eventos terminados.
- `correr_watch`: vigila noticias (Google News) y clima (Open-Meteo) de los eventos
  próximos.
- `actualizar`: decide qué corre (`scheduler.que_corre`), registra cada corrida en
  `runs`, arma el `RunResumen` leyendo de la base, despacha las notificaciones por
  Telegram y confirma la transacción (o la revierte en `dry_run`).

Solo `actualizar` hace `commit`/`rollback`; las demás funciones dejan la transacción
abierta para quien llama.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Any

from notificador import changes, db, dedup, notificaciones, scheduler
from notificador.config import Settings
from notificador.fechas import ahora_local
from notificador.models import (
    CambioDetalle,
    Event,
    NoticiaDetalle,
    RawItem,
    ResultadoConsolidacion,
    ResultadoWatch,
    RiesgoDetalle,
    RunResumen,
    SourceResult,
    Venue,
)
from notificador.outputs import telegram as salida_telegram
from notificador.sources.base import Http, crear_fuente, ejecutar_fuente
from notificador.watch import news, weather

# Ítems que empezaron hace más de esto se descartan antes de consolidar (las fuentes
# devuelven también eventos pasados; con 24 h se conserva el evento de anoche).
ANTIGUEDAD_MAXIMA = timedelta(hours=24)

# Estados que pueden cambiar por noticias o clima. Los cancelados, suspendidos y
# finalizados no se vigilan.
ESTADOS_VIGILADOS = ["confirmado", "posible_cambio", "reprogramado"]

# Fuentes de la corrida watch, tal como aparecen en el resumen y en `runs`.
FUENTE_NOTICIAS = "google_news"
FUENTE_CLIMA = "open_meteo"

ESTADOS_RESPONDIO = changes.ESTADOS_RESPONDIO

# Detalle de una fuente habilitada que no se ejecutó por la variable FUENTES_OMITIDAS.
DETALLE_OMITIDA = "omitida por configuración (FUENTES_OMITIDAS)"

# `resumen.telegram` cuando la corrida no envía nada porque lo hará otra (TELEGRAM_DIFERIR).
TELEGRAM_DIFERIDO = "diferido: lo envía la corrida de GitHub"

# `resumen.telegram` cuando no tocaba ninguna corrida y no había nada pendiente de enviar.
TELEGRAM_SIN_PENDIENTES = "sin notificaciones pendientes"

# Con cliente de Telegram, las notificaciones en `error` creadas en este lapso se
# vuelven a intentar en cada `update` (además de las pendientes). La corrida publicada es
# semanal: 15 días dan dos reintentos.
REINTENTAR_ERRORES = timedelta(days=15)


# ------------------------------------------------------------------ utilidades


def _requests_de(http: Http) -> int | None:
    """Contador de requests del cliente, si lo expone (HttpClient y FakeHttp lo hacen)."""
    valor = getattr(http, "requests", None)
    return valor if isinstance(valor, int) else None


def _delta_requests(http: Http, antes: int | None) -> int:
    despues = _requests_de(http)
    if antes is None or despues is None:
        return 0
    return max(0, despues - antes)


def _error_texto(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


def _resultado_fuente(res: SourceResult) -> dict[str, Any]:
    """Lo que se guarda de cada fuente en `runs.resultado`."""
    return {
        "estado": res.estado,
        "items": len(res.items),
        "total_parseados": res.total_parseados,
        "error": res.error,
        "detalle": res.detalle,
        "duracion_s": res.duracion_s,
        "requests": res.requests,
    }


# ------------------------------------------------------------------ corrida full


def _ejecutar(cfg, venue: Venue, http: Http, ahora: datetime) -> SourceResult:
    """Corre una fuente habilitada; un error (también al crearla) queda en su resultado."""
    t0 = time.monotonic()
    antes = _requests_de(http)
    try:
        fuente = crear_fuente(cfg)
    except Exception as exc:  # noqa: BLE001 - fuente desconocida o rota: se reporta
        return SourceResult(
            fuente=cfg.id,
            estado="error",
            error=_error_texto(exc),
            duracion_s=round(time.monotonic() - t0, 2),
        )
    res = ejecutar_fuente(fuente, venue, http, ahora)
    if not res.requests:
        # Las fuentes no siempre cuentan sus requests: se toman del cliente.
        res.requests = _delta_requests(http, antes)
    return res


def _correr_full(
    conn: sqlite3.Connection,
    venue: Venue,
    http: Http,
    ahora: datetime,
    omitidas: Collection[str] = frozenset(),
) -> tuple[list[SourceResult], ResultadoConsolidacion, dict[str, datetime]]:
    """Implementación de `correr_full`; además devuelve el `ultimo_ok` usado."""
    resultados: list[SourceResult] = []
    items: list[RawItem] = []
    limite = ahora - ANTIGUEDAD_MAXIMA
    omitidas = {o.strip().lower() for o in omitidas}
    for cfg in venue.fuentes:
        if not cfg.habilitada:
            resultados.append(SourceResult(fuente=cfg.id, estado="deshabilitada"))
            continue
        if cfg.id.lower() in omitidas:
            # No corre aquí, pero no es una caída: lo último que informó sigue vigente.
            resultados.append(
                SourceResult(fuente=cfg.id, estado="deshabilitada", detalle=DETALLE_OMITIDA)
            )
            continue
        res = _ejecutar(cfg, venue, http, ahora)
        resultados.append(res)
        items.extend(i for i in res.items if i.inicio >= limite)

    # Filas vigentes: las fuentes que respondieron bien hoy solo cuentan con lo que
    # listaron hoy; las caídas y las omitidas conservan lo que informaron la última vez
    # que respondieron bien.
    ultimo_ok = changes.ultimo_ok_guardado(conn)
    for res in resultados:
        if res.estado in ESTADOS_RESPONDIO:
            ultimo_ok[res.fuente] = ahora

    consolidacion = dedup.consolidar(conn, items, venue, ahora, ultimo_ok)
    changes.marcar_finalizados(conn, venue, ahora)
    return resultados, consolidacion, ultimo_ok


def correr_full(
    conn: sqlite3.Connection,
    venue: Venue,
    http: Http,
    ahora: datetime,
    *,
    omitidas: Collection[str] = frozenset(),
) -> tuple[list[SourceResult], ResultadoConsolidacion]:
    """Ejecuta las fuentes de `venue.fuentes`, consolida y marca los eventos terminados.

    Una fuente deshabilitada no se ejecuta (`estado="deshabilitada"`); el error de una
    fuente no corta a las demás. Se descartan los ítems que empezaron hace más de 24 h.
    Una fuente habilitada cuyo id está en `omitidas` (variable `FUENTES_OMITIDAS`)
    tampoco se ejecuta: sale `deshabilitada` con `detalle`, y como no cuenta como
    respuesta, sus filas anteriores siguen vigentes (los eventos que aportó conservan
    fecha, hora y confianza, y no pasan a «no listados»).
    No hace `commit`.
    """
    resultados, consolidacion, _ = _correr_full(conn, venue, http, ahora, omitidas)
    return resultados, consolidacion


# ------------------------------------------------------------------ corrida watch


def _empieza_dentro_de(evento: Event, ahora: datetime, dias: int) -> bool:
    return evento.fecha_hora_inicio <= ahora + timedelta(days=dias)


def _resultado_watch(
    fuente: str, consultas: int, errores: list[str], requests: int, t0: float
) -> SourceResult:
    """Estado de una fuente de vigilancia: `error` si falló alguna consulta."""
    error = None
    if errores:
        error = f"{len(errores)} de {consultas} consultas fallaron: " + "; ".join(errores)
    return SourceResult(
        fuente=fuente,
        estado="error" if errores else "ok",
        total_parseados=consultas,
        error=error,
        duracion_s=round(time.monotonic() - t0, 2),
        requests=requests,
    )


def correr_watch(
    conn: sqlite3.Connection,
    venue: Venue,
    http: Http,
    ahora: datetime,
    *,
    news_days: int | None = None,
    noticias: bool = True,
) -> ResultadoWatch:
    """Vigila noticias y clima de los eventos próximos. No hace `commit`.

    - Noticias: eventos que empiezan dentro de `news_days` días (por defecto
      `venue.noticias.dias`; el mismo número va en el `when:` de la búsqueda). Cada
      noticia nueva marca el evento como `posible_cambio` (si estaba confirmado) y
      crea su notificación.
    - Clima: eventos que empiezan dentro de `venue.clima_dias` días. Un riesgo nuevo o
      distinto crea su notificación.
    Un error en una consulta no corta el resto: queda en el `SourceResult` de
    `google_news` u `open_meteo`. Sin eventos en ventana no se pide nada.
    Con `noticias=False` (variable `NEWS_ENABLED=false`) no se consulta Google News:
    `vigilados_noticias` queda en 0 y `google_news` sale con `estado="deshabilitada"`.
    El clima se vigila igual.
    """
    changes.marcar_finalizados(conn, venue, ahora)
    dias_noticias = venue.noticias.dias if news_days is None else news_days
    # Tras `marcar_finalizados`, los que quedan en estos estados no terminaron todavía.
    vigilables = db.listar_eventos(conn, venue_id=venue.id, estados=ESTADOS_VIGILADOS)
    para_noticias = (
        [e for e in vigilables if _empieza_dentro_de(e, ahora, dias_noticias)] if noticias else []
    )
    para_clima = [e for e in vigilables if _empieza_dentro_de(e, ahora, venue.clima_dias)]
    resultado = ResultadoWatch(
        vigilados_noticias=len(para_noticias), vigilados_clima=len(para_clima)
    )

    # Noticias (apagadas por configuración: ni una consulta a Google News)
    t0, antes = time.monotonic(), _requests_de(http)
    consultas, errores = 0, []
    for evento in para_noticias:
        consultas += 1
        try:
            encontradas = news.buscar_noticias(evento, venue, http, ahora, dias=dias_noticias)
        except Exception as exc:  # noqa: BLE001 - se refleja en el estado de google_news
            errores.append(f"{evento.titulo}: {_error_texto(exc)}")
            continue
        for noticia in encontradas:
            news_id = db.insertar_noticia(conn, noticia)
            if news_id is None:
                continue  # ya vista en una corrida anterior
            guardada = noticia.model_copy(update={"id": news_id})
            changes.marcar_posible_cambio(conn, evento.id, guardada, ahora)
            actual = db.obtener_evento(conn, evento.id)
            notificaciones.notificar_noticia(conn, actual, guardada, ahora)
            resultado.posibles_cambios.append(NoticiaDetalle(evento=actual, noticia=guardada))
    if noticias:
        resultado.fuentes.append(
            _resultado_watch(FUENTE_NOTICIAS, consultas, errores, _delta_requests(http, antes), t0)
        )
    else:
        resultado.fuentes.append(SourceResult(fuente=FUENTE_NOTICIAS, estado="deshabilitada"))

    # Clima
    t0, antes = time.monotonic(), _requests_de(http)
    consultas, errores = 0, []
    for evento in para_clima:
        actual = db.obtener_evento(conn, evento.id)  # el estado pudo cambiar por noticias
        try:
            riesgo = weather.pronostico_evento(actual, venue, http, ahora)
        except Exception as exc:  # noqa: BLE001 - se refleja en el estado de open_meteo
            consultas += 1
            errores.append(f"{actual.titulo}: {_error_texto(exc)}")
            continue
        if riesgo is None:
            continue  # ya pasó o fuera del horizonte del pronóstico: no hubo pedido
        consultas += 1
        if changes.registrar_riesgo(conn, actual.id, riesgo, ahora):
            actual = db.obtener_evento(conn, actual.id)
            notificaciones.notificar_clima(conn, actual, riesgo, ahora)
            resultado.riesgos.append(RiesgoDetalle(evento=actual, riesgo=riesgo))
    resultado.fuentes.append(
        _resultado_watch(FUENTE_CLIMA, consultas, errores, _delta_requests(http, antes), t0)
    )
    return resultado


# ------------------------------------------------------------------ actualizar


def _claves_notificaciones(conn: sqlite3.Connection) -> set[str]:
    return {fila["clave"] for fila in conn.execute("SELECT clave FROM notifications")}


def _unir_repetidos(
    conn: sqlite3.Connection,
    venue: Venue,
    ahora: datetime,
    resumen: RunResumen,
    ultimo_ok: dict[str, datetime] | None = None,
) -> None:
    """Une los partidos repetidos y deja en `resumen.unidos` cuáles fueron."""
    titulos = {e.id: e.titulo for e in db.listar_eventos(conn, venue_id=venue.id)}
    resumen.unidos.extend(
        f"«{titulos[borrado]}» (evento {borrado}) con «{titulos[queda]}» (evento {queda})"
        for queda, borrado in dedup.fusionar_repetidos(conn, venue, ahora, ultimo_ok)
    )


def _detalle_cambios(conn: sqlite3.Connection, ids: list[int]) -> list[CambioDetalle]:
    """Cambios de la corrida con su evento (ya actualizado), leídos de la base."""
    detalles = []
    for change_id in ids:
        cambio = db.obtener_cambio(conn, change_id)
        evento = db.obtener_evento(conn, cambio.event_id) if cambio else None
        if cambio is not None and evento is not None:
            detalles.append(CambioDetalle(evento=evento, cambio=cambio))
    return detalles


def _eventos(conn: sqlite3.Connection, ids: list[int]) -> list[Event]:
    eventos = [db.obtener_evento(conn, i) for i in ids]
    return [e for e in eventos if e is not None]


def _aviso_omitidas_desconocidas(omitidas: Collection[str], venue: Venue) -> str | None:
    """Aviso si FUENTES_OMITIDAS nombra ids que no están en las fuentes de venues.yaml."""
    conocidas = {f.id.lower() for f in venue.fuentes}
    desconocidas = sorted({o.strip().lower() for o in omitidas} - conocidas)
    if not desconocidas:
        return None
    return (
        "FUENTES_OMITIDAS nombra fuentes que no existen en venues.yaml (se ignoran): "
        + ", ".join(desconocidas)
    )


def actualizar(
    *,
    settings: Settings,
    venue: Venue,
    http: Http,
    ahora: datetime | None = None,
    force: bool = False,
    only: str | None = None,
    dry_run: bool = False,
    news_days: int | None = None,
    conn: sqlite3.Connection | None = None,
    telegram=None,
) -> RunResumen:
    """Corre lo que toque (o todo con `force`), registra las corridas y notifica.

    Abre la base de `settings.db_path` si no recibe `conn` (y entonces la cierra al
    final). Confirma todo al terminar; con `dry_run` no envía nada a Telegram y revierte
    la transacción (no queda nada escrito, tampoco en `runs`). `telegram` es un
    `TelegramClient` o None (las notificaciones quedan como `omitido`).

    La corrida full no ejecuta las fuentes de `settings.lista_fuentes_omitidas()`; los
    ids que no existen en venues.yaml se informan en `resumen.avisos`.
    Al empezar (aunque no toque ninguna corrida) y después de consolidar se unen los
    partidos que quedaron repetidos en la base; los que se unieron van a `resumen.unidos`.
    Con `settings.telegram_diferir` no se despacha nada: las notificaciones quedan
    `pendiente` para otra corrida. Aunque no toque ninguna corrida, se despachan las
    notificaciones pendientes (las que dejó una corrida con Telegram diferido). Con
    cliente de Telegram se reintentan también las que quedaron en `error` en los últimos
    15 días; si el despacho falla, `resumen.telegram_error` queda en True.
    """
    ahora = ahora if ahora is not None else ahora_local()
    t0 = time.monotonic()

    def momento() -> datetime:
        # Reloj de la corrida: `ahora` más lo que va tardando (para inicio/fin de runs).
        return ahora + timedelta(seconds=round(time.monotonic() - t0, 3))

    omitidas = settings.lista_fuentes_omitidas()
    propia = conn is None
    if propia:
        conn = db.conectar(settings.db_path)
    try:
        db.upsert_venue(conn, venue)
        corridas = scheduler.que_corre(conn, settings, ahora, force=force, only=only)
        resumen = RunResumen(corridas=corridas, dry_run=dry_run, inicio=ahora, fin=ahora)
        aviso = _aviso_omitidas_desconocidas(omitidas, venue)
        if aviso:
            resumen.avisos.append(aviso)
        _unir_repetidos(conn, venue, ahora, resumen)
        notifs_antes = _claves_notificaciones(conn)

        if "full" in corridas:
            run_id = db.iniciar_run(conn, "full", momento())
            fuentes, consolidacion, ultimo_ok = _correr_full(conn, venue, http, ahora, omitidas)
            _unir_repetidos(conn, venue, ahora, resumen, ultimo_ok)
            no_listados = changes.eventos_no_listados(conn, venue, ahora, ultimo_ok)
            resumen.fuentes.extend(fuentes)
            resumen.nuevos = _eventos(conn, consolidacion.nuevos)
            resumen.cambios = _detalle_cambios(conn, consolidacion.cambios)
            resumen.no_listados = _eventos(conn, no_listados)
            resumen.posibles_duplicados = list(consolidacion.posibles_duplicados)
            db.cerrar_run(
                conn,
                run_id,
                momento(),
                {
                    # `ahora` exacto con que se sellaron las filas (texto de la base).
                    "referencia": db.texto_de_fecha(ahora),
                    "fuentes": {f.fuente: _resultado_fuente(f) for f in fuentes},
                    "nuevos": len(resumen.nuevos),
                    "cambios": len(consolidacion.cambios),
                    "tocados": len(consolidacion.tocados),
                    "no_listados": len(no_listados),
                    "posibles_duplicados": len(consolidacion.posibles_duplicados),
                },
            )

        if "watch" in corridas:
            run_id = db.iniciar_run(conn, "watch", momento())
            vigilancia = correr_watch(
                conn, venue, http, ahora, news_days=news_days, noticias=settings.news_enabled
            )
            resumen.fuentes.extend(vigilancia.fuentes)
            resumen.posibles_cambios = vigilancia.posibles_cambios
            resumen.riesgos = vigilancia.riesgos
            resumen.vigilados_noticias = vigilancia.vigilados_noticias
            resumen.vigilados_clima = vigilancia.vigilados_clima
            db.cerrar_run(
                conn,
                run_id,
                momento(),
                {
                    "fuentes": {f.fuente: _resultado_fuente(f) for f in vigilancia.fuentes},
                    "vigilados_noticias": vigilancia.vigilados_noticias,
                    "vigilados_clima": vigilancia.vigilados_clima,
                    "posibles_cambios": len(vigilancia.posibles_cambios),
                    "riesgos": len(vigilancia.riesgos),
                },
            )

        # La vigilancia pudo dar por terminados otros partidos: se mira lo mismo que mirará
        # `duplicates`.
        _unir_repetidos(conn, venue, ahora, resumen)
        # Por clave y no por cantidad: unir repetidos también borra notificaciones.
        resumen.notificaciones_creadas = len(_claves_notificaciones(conn) - notifs_antes)
        if dry_run:
            resumen.telegram = "no enviado (dry-run)"
        elif settings.telegram_diferir:
            # Modo combinado: la corrida local deja todo pendiente y lo envía GitHub.
            resumen.telegram = TELEGRAM_DIFERIDO
        else:
            # También sin corridas: así se envía lo que otra corrida dejó pendiente.
            # Con cliente se reintentan además los envíos fallidos recientes; sin cliente
            # las que quedaron en `error` no se tocan (se reintentan cuando haya cliente).
            desde = ahora - REINTENTAR_ERRORES if telegram is not None else None
            pendientes = db.notificaciones_pendientes(conn, reintentar_errores_desde=desde)
            if not corridas and not pendientes:
                resumen.telegram = TELEGRAM_SIN_PENDIENTES
            else:
                resumen.telegram = salida_telegram.despachar(conn, pendientes, telegram)
                resumen.telegram_error = resumen.telegram.startswith("error")
        resumen.fin = momento()

        if dry_run:
            conn.rollback()
        else:
            conn.commit()
        return resumen
    except BaseException:
        conn.rollback()
        raise
    finally:
        if propia:
            conn.close()
