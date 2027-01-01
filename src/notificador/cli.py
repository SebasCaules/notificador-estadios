"""Interfaz de línea de comandos: `uv run notificador <comando>`.

Comandos: update, list, show, changes, sources, duplicates, export-ics, export-json,
notify-test.
La configuración sale de `.env` / variables de entorno (`config.Settings`) y de
`venues.yaml`. Todas las fechas se muestran en hora de Buenos Aires.
"""

from __future__ import annotations

import importlib
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path

import typer
from rich.console import Console
from rich.text import Text

from notificador import db, dedup, fechas
from notificador.config import ConfigError, Settings, get_settings, get_venue
from notificador.http import HttpClient
from notificador.models import Event, Venue
from notificador.outputs import console as salida
from notificador.outputs import telegram

app = typer.Typer(
    name="notificador",
    help="Notificador de partidos y recitales del Estadio Monumental.",
    no_args_is_help=True,
    add_completion=False,
)


# Códigos de salida (los de update y sources, solo con --strict).
SALIDA_FUENTES_CON_FALLA = 3  # update/sources: alguna fuente `vacia` o `error`
SALIDA_TELEGRAM_CON_ERROR = 4  # update: falló el envío a Telegram (sin fuentes con falla)
SALIDA_FUENTES_SIN_DATOS = 5  # sources --max-horas N: fuente sin resultado reciente
SALIDA_PARTIDOS_REPETIDOS = 6  # duplicates: hay partidos que saldrían dos veces

ESTADOS_CON_FALLA = ("vacia", "error")


class Corrida(str, Enum):
    full = "full"
    watch = "watch"


class TipoEvento(str, Enum):
    partido = "partido"
    recital = "recital"


# ------------------------------------------------------------------ auxiliares


def _consola() -> Console:
    return Console()


def _error(console: Console, mensaje: str, codigo: int = 1) -> typer.Exit:
    console.print(Text(mensaje, style="bold red"))
    return typer.Exit(codigo)


def _settings(console: Console) -> Settings:
    try:
        return get_settings()
    except Exception as exc:  # noqa: BLE001 - configuración inválida: mensaje claro
        raise _error(console, f"Configuración inválida (.env o variables de entorno): {exc}", 2)


def _venue(console: Console) -> Venue:
    try:
        return get_venue()
    except (FileNotFoundError, ConfigError) as exc:
        raise _error(console, str(exc), 2)


def _proximas(settings: Settings) -> dict[str, datetime | None]:
    """Cuándo vuelve a tocar cada corrida según la última cerrada y los intervalos."""
    conn = db.conectar(settings.db_path)
    try:
        proximas: dict[str, datetime | None] = {}
        for tipo, horas in (
            ("full", settings.full_interval_hours),
            ("watch", settings.watch_interval_hours),
        ):
            run = db.ultimo_run(conn, tipo)
            proximas[tipo] = run["inicio"] + timedelta(hours=horas) if run else None
        return proximas
    finally:
        conn.close()


# ------------------------------------------------------------------ comandos


@app.command()
def update(
    force: bool = typer.Option(False, "--force", help="Corre aunque no haya pasado el intervalo."),
    only: Corrida | None = typer.Option(None, "--only", help="Corre solo esta etapa (full o watch)."),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Simula: no guarda nada en la base ni envía notificaciones."
    ),
    strict: bool = typer.Option(
        False,
        "--strict",
        help="Sale con código 3 si alguna fuente quedó vacía o con error; si no, con 4 si "
        "falló el envío a Telegram.",
    ),
    no_cache: bool = typer.Option(False, "--no-cache", help="Ignora la caché HTTP al leer."),
    news_days: int | None = typer.Option(
        None, "--news-days", min=1, help="Vigila noticias de los eventos de los próximos N días."
    ),
) -> None:
    """Consulta las fuentes, consolida eventos, vigila noticias y clima, y notifica."""
    console = _consola()
    settings = _settings(console)
    venue = _venue(console)

    # El pipeline se importa acá: así los tests pueden inyectar uno falso.
    pipeline = importlib.import_module("notificador.pipeline")

    http = HttpClient(settings, usar_cache=not no_cache)
    try:
        cliente_telegram = telegram.desde_settings(settings, http)
        resumen = pipeline.actualizar(
            settings=settings,
            venue=venue,
            http=http,
            force=force,
            only=only.value if only else None,
            dry_run=dry_run,
            news_days=news_days,
            telegram=cliente_telegram,
        )
    finally:
        http.close()

    proximas = _proximas(settings) if not resumen.corridas else None
    salida.mostrar_resumen(resumen, console, proximas=proximas)

    if strict:
        if resumen.hay_fallas:
            raise typer.Exit(SALIDA_FUENTES_CON_FALLA)
        if resumen.telegram_error:
            raise typer.Exit(SALIDA_TELEGRAM_CON_ERROR)


@app.command("list")
def listar(
    days: int = typer.Option(90, "--days", min=0, help="Cuántos días hacia adelante mostrar."),
    tipo: TipoEvento | None = typer.Option(None, "--tipo", help="Solo partidos o solo recitales."),
) -> None:
    """Lista los eventos desde hoy hasta dentro de N días."""
    console = _consola()
    settings = _settings(console)
    venue = _venue(console)
    ahora = fechas.ahora_local()
    # Desde el comienzo del día: así se ven los eventos de hoy, incluso los que no
    # tienen hora confirmada (que se guardan a las 00:00).
    desde = ahora.replace(hour=0, minute=0, second=0, microsecond=0)
    hasta = ahora + timedelta(days=days)
    conn = db.conectar(settings.db_path)
    try:
        eventos = db.listar_eventos(
            conn,
            venue_id=venue.id,
            desde=desde,
            hasta=hasta,
            tipo=tipo.value if tipo else None,
        )
    finally:
        conn.close()
    console.print(
        Text(
            f"{venue.nombre} — del {desde:%d/%m/%Y} al {hasta:%d/%m/%Y}"
            + (f" — solo {tipo.value}s" if tipo else ""),
            style="bold",
        )
    )
    salida.mostrar_eventos(eventos, console)
    if not eventos:
        console.print(
            Text("Si la base está vacía, corre primero: uv run notificador update", style="dim")
        )


@app.command()
def show(event_id: int = typer.Argument(..., help="Id del evento (columna id de `list`).")) -> None:
    """Muestra un evento con sus fuentes, su historial y sus noticias."""
    console = _consola()
    settings = _settings(console)
    conn = db.conectar(settings.db_path)
    try:
        evento = db.obtener_evento(conn, event_id)
        if evento is None:
            raise _error(console, f"No existe el evento {event_id}. Usa `list` para ver los ids.")
        fuentes = db.fuentes_de(conn, event_id)
        cambios = db.cambios_de(conn, event_id)
        noticias = db.noticias_de(conn, event_id)
    finally:
        conn.close()
    salida.mostrar_evento(evento, fuentes, cambios, noticias, console)


@app.command()
def changes(
    since: str = typer.Option("7d", "--since", help="Período hacia atrás: 36h, 7d, 2w..."),
) -> None:
    """Muestra el historial de cambios del período."""
    console = _consola()
    try:
        periodo = fechas.parsear_duracion(since)
    except ValueError as exc:
        raise _error(console, f"--since inválido: {exc}", 2)
    settings = _settings(console)
    desde = fechas.ahora_local() - periodo
    conn = db.conectar(settings.db_path)
    try:
        cambios = db.cambios_desde(conn, desde)
        eventos = {}
        for c in cambios:
            if c.event_id not in eventos:
                evento = db.obtener_evento(conn, c.event_id)
                if evento is not None:
                    eventos[c.event_id] = evento
    finally:
        conn.close()
    console.print(Text(f"Cambios desde el {desde:%d/%m/%Y %H:%M}", style="bold"))
    salida.mostrar_cambios(cambios, eventos, console)


def _horas_desde(momento: datetime | None, ahora: datetime) -> float | None:
    if momento is None:
        return None
    return (ahora - momento).total_seconds() / 3600


def _hace(horas: float | None) -> str:
    if horas is None:
        return "momento desconocido"
    if horas < 0:
        return "en el futuro (revisa el reloj)"
    return f"hace {horas:.1f} h"


def _motivos_sources(
    venue: Venue,
    ejecutados_full: dict[str, dict],
    ejecutados_watch: dict[str, dict],
    ahora: datetime,
    max_horas: int | None,
) -> list[tuple[int, str]]:
    """Motivos de `sources --strict`: `(código de salida, línea)`.

    - 3: el resultado ejecutado de una fuente habilitada (de eventos o de vigilancia) es
      `vacia` o `error`.
    - 5 (solo con `max_horas`): una fuente de eventos habilitada no tiene resultado
      ejecutado, o el suyo es de una corrida que terminó hace más de `max_horas` horas.
    La antigüedad se mide contra el `fin` de la corrida de ese resultado.
    """
    motivos: list[tuple[int, str]] = []
    habilitadas = [f.id for f in venue.fuentes if f.habilitada]
    candidatas = [(n, ejecutados_full.get(n)) for n in habilitadas]
    candidatas += [(n, e) for n, e in ejecutados_watch.items()]
    for nombre, ejecutado in candidatas:
        if ejecutado is None:
            continue
        estado = (ejecutado.get("resultado") or {}).get("estado")
        if estado in ESTADOS_CON_FALLA:
            horas = _horas_desde(ejecutado.get("fin"), ahora)
            motivos.append(
                (SALIDA_FUENTES_CON_FALLA, f"{nombre}: {estado}, {_hace(horas)} (código 3)")
            )
    if max_horas is not None:
        for nombre in habilitadas:
            ejecutado = ejecutados_full.get(nombre)
            if ejecutado is None:
                motivos.append(
                    (SALIDA_FUENTES_SIN_DATOS, f"{nombre}: sin corridas, nunca se ejecutó (código 5)")
                )
                continue
            horas = _horas_desde(ejecutado.get("fin"), ahora)
            if horas is None or horas > max_horas:
                estado = (ejecutado.get("resultado") or {}).get("estado")
                motivos.append(
                    (
                        SALIDA_FUENTES_SIN_DATOS,
                        f"{nombre}: {estado}, {_hace(horas)}; sin resultado en las últimas "
                        f"{max_horas} h (código 5)",
                    )
                )
    return motivos


@app.command()
def sources(
    strict: bool = typer.Option(
        False,
        "--strict",
        help="Sale con código 3 si el último resultado ejecutado de alguna fuente es vacía "
        "o error, o con 5 si (con --max-horas) alguna fuente de eventos no tiene resultado "
        "reciente. Si aplican los dos, sale con 3.",
    ),
    max_horas: int | None = typer.Option(
        None,
        "--max-horas",
        min=1,
        help="Con --strict: horas máximas sin un resultado ejecutado de cada fuente de eventos.",
    ),
) -> None:
    """Estado de cada fuente: su último resultado ejecutado y cuándo fue."""
    console = _consola()
    settings = _settings(console)
    venue = _venue(console)
    conn = db.conectar(settings.db_path)
    try:
        run_full = db.ultimo_run(conn, "full")
        run_watch = db.ultimo_run(conn, "watch")
        ejecutados_full = db.ultimo_resultado_por_fuente(conn, "full")
        ejecutados_watch = db.ultimo_resultado_por_fuente(conn, "watch")
    finally:
        conn.close()
    salida.mostrar_fuentes(
        venue,
        run_full,
        run_watch,
        console,
        ejecutados_full=ejecutados_full,
        ejecutados_watch=ejecutados_watch,
        omitidas=settings.lista_fuentes_omitidas(),
    )
    if not strict:
        return

    # Reloj real (no el de las corridas): cuánto hace que terminó cada resultado.
    motivos = _motivos_sources(
        venue, ejecutados_full, ejecutados_watch, fechas.ahora_local(), max_horas
    )
    console.print()
    if not motivos:
        console.print(Text("sources --strict: ninguna fuente con problemas.", style="bold green"))
        return
    console.print(Text(f"sources --strict: {len(motivos)} motivo(s)", style="bold red"))
    for _, linea in motivos:
        console.print(Text(f"• {linea}", style="red"))
    codigos = {codigo for codigo, _ in motivos}
    if SALIDA_FUENTES_CON_FALLA in codigos:
        raise typer.Exit(SALIDA_FUENTES_CON_FALLA)
    raise typer.Exit(SALIDA_FUENTES_SIN_DATOS)


def _partido_txt(evento: Event) -> str:
    fecha = salida.fecha_hora_txt(evento.fecha_hora_inicio, evento.hora_confirmada)
    return f"«{evento.titulo}», {fecha}, evento {evento.id}"


@app.command()
def duplicates() -> None:
    """Partidos que saldrían dos veces (código 6) y pares dudosos que conviene mirar."""
    console = _consola()
    settings = _settings(console)
    venue = _venue(console)
    conn = db.conectar(settings.db_path)
    try:
        repetidos, dudosos = dedup.partidos_repetidos(conn, venue, fechas.ahora_local())
    finally:
        conn.close()
    if not (repetidos or dudosos):
        console.print(Text("No hay partidos repetidos ni dudosos.", style="bold green"))
        return
    # Un par por renglón, sin cortes: el workflow convierte en advertencia cada «Dudoso: ».
    for rotulo, estilo, pares in (("Repetido", "bold red", repetidos), ("Dudoso", "yellow", dudosos)):
        for a, b in pares:
            linea = f"{rotulo}: {_partido_txt(a)} / {_partido_txt(b)}"
            console.print(Text(linea, style=estilo), soft_wrap=True)
    if repetidos:
        raise typer.Exit(SALIDA_PARTIDOS_REPETIDOS)


@app.command("export-ics")
def export_ics(
    out: Path = typer.Option(
        Path("public/monumental.ics"), "--out", help="Archivo .ics de salida (se crea la carpeta)."
    ),
) -> None:
    """Exporta los eventos a un calendario .ics."""
    from notificador.outputs.ics import exportar_ics

    console = _consola()
    settings = _settings(console)
    venue = _venue(console)
    conn = db.conectar(settings.db_path)
    try:
        cantidad = exportar_ics(conn, venue, out, fechas.ahora_local())
    finally:
        conn.close()
    console.print(
        Text.assemble(
            "Se exportaron ",
            (str(cantidad), "bold"),
            " eventos a ",
            (str(out), "bold green"),
        )
    )


@app.command("export-json")
def export_json(
    out: Path = typer.Option(
        Path("public/eventos.json"), "--out", help="Archivo JSON de salida (se crea la carpeta)."
    ),
) -> None:
    """Exporta los eventos al JSON que muestra la página publicada."""
    from notificador.outputs.web import exportar_json

    console = _consola()
    settings = _settings(console)
    venue = _venue(console)
    conn = db.conectar(settings.db_path)
    try:
        cantidad = exportar_json(conn, venue, out, fechas.ahora_local())
    finally:
        conn.close()
    console.print(
        Text.assemble(
            "Se exportaron ",
            (str(cantidad), "bold"),
            " eventos a ",
            (str(out), "bold green"),
        )
    )


@app.command("notify-test")
def notify_test() -> None:
    """Envía un mensaje de prueba por Telegram (o explica cómo configurarlo)."""
    console = _consola()
    settings = _settings(console)
    http = HttpClient(settings)
    try:
        cliente = telegram.desde_settings(settings, http)
        if cliente is None:
            console.print(Text("Telegram no está configurado.", style="bold yellow"))
            console.print(
                "Para recibir notificaciones, crea un bot con @BotFather y agrega en el "
                "archivo .env (en la raíz del proyecto):\n"
                "  TELEGRAM_BOT_TOKEN=<token que te da @BotFather>\n"
                "  TELEGRAM_CHAT_ID=<id del chat; se obtiene con getUpdates>\n"
                "Luego vuelve a correr: uv run notificador notify-test\n"
                "Paso a paso en docs/ACCOUNTS.md.",
                markup=False,
            )
            return
        try:
            nombre = get_venue().nombre
        except (FileNotFoundError, ConfigError):
            nombre = "estadios"
        ahora = fechas.ahora_local()
        texto = (
            f"Mensaje de prueba del notificador de eventos ({nombre}).\n"
            f"Enviado el {ahora:%d/%m/%Y %H:%M} (hora de Buenos Aires). Si lo ves, Telegram "
            "está bien configurado."
        )
        try:
            cliente.enviar(texto)
        except telegram.TelegramError as exc:
            raise _error(console, f"No se pudo enviar el mensaje de prueba: {exc}")
    finally:
        http.close()
    console.print(Text("Mensaje de prueba enviado a Telegram.", style="bold green"))


if __name__ == "__main__":  # pragma: no cover
    app()
