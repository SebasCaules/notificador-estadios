"""Salida legible en la terminal (rich).

Todas las fechas se muestran en hora de Buenos Aires. Cada función recibe una
`Console` opcional: sin ella crea una nueva que escribe en la salida estándar.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from datetime import datetime

from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from notificador.models import (
    Event,
    EventChange,
    EventSource,
    NewsItem,
    RunResumen,
    SourceResult,
    Venue,
)

try:  # `fechas` es de otra unidad; se usa si está, con un respaldo mínimo si no.
    from notificador.fechas import TZ
except ImportError:  # pragma: no cover
    from zoneinfo import ZoneInfo

    TZ = ZoneInfo("America/Argentina/Buenos_Aires")

DIAS_SEMANA = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]

ESTILO_ESTADO_EVENTO = {
    "confirmado": "green",
    "posible_cambio": "bold yellow",
    "reprogramado": "bold magenta",
    "suspendido": "bold red",
    "cancelado": "bold red",
    "finalizado": "dim",
}

ESTILO_ESTADO_FUENTE = {
    "ok": "bold green",
    "sin_eventos_venue": "yellow",
    "vacia": "bold white on red",
    "error": "bold white on red",
    "deshabilitada": "dim",
}

# Qué significa cada estado de fuente, para el usuario.
EXPLICACION_ESTADO_FUENTE = {
    "ok": "trajo eventos del estadio",
    "sin_eventos_venue": "se leyó bien, pero sin eventos de este estadio",
    "vacia": "no se pudo leer ningún ítem: probablemente cambió el sitio",
    "error": "falló la lectura",
    "deshabilitada": "deshabilitada en venues.yaml",
}

ETIQUETA_CAMPO = {
    "alta": "alta",
    "fecha_hora_inicio": "fecha y hora",
    "hora": "hora",
    "estado": "estado",
    "confianza": "confianza",
    "dia_dejado": "día dejado",
}

LEYENDA_ITEMS = (
    "ítems = del estadio / leídos en total · req. = páginas pedidas (la caché evita "
    "repetir descargas) · dur. = segundos"
)

# Fuentes de la vigilancia (corrida `watch`), que no están en venues.yaml.
FUENTES_WATCH = ["google_news", "open_meteo"]

# Una fuente de vigilancia deshabilitada no lo está en venues.yaml sino por una variable.
DETALLE_WATCH_DESHABILITADA = {
    "google_news": "deshabilitada por configuración (NEWS_ENABLED=false)",
}

# `sources`: aclaración de una fuente que esta instalación no ejecuta (FUENTES_OMITIDAS)
# y de una fuente habilitada que nunca se ejecutó.
DETALLE_SE_LEE_EN_OTRA_MAQUINA = "se lee desde otra máquina (FUENTES_OMITIDAS)"
SIN_CORRIDAS = "sin corridas"

_ISO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?")


# ------------------------------------------------------------------ formato básico


def _consola(console: Console | None) -> Console:
    return console if console is not None else Console()


def _local(dt: datetime) -> datetime:
    return dt.astimezone(TZ) if dt.tzinfo else dt.replace(tzinfo=TZ)


def fecha_txt(dt: datetime) -> str:
    """'vie 05/02/2027' (día de semana y fecha local)."""
    d = _local(dt)
    return f"{DIAS_SEMANA[d.weekday()]} {d:%d/%m/%Y}"


def hora_txt(dt: datetime, hora_confirmada: bool) -> str:
    return f"{_local(dt):%H:%M}" if hora_confirmada else "a confirmar"


def fecha_hora_txt(dt: datetime, hora_confirmada: bool = True) -> str:
    """'vie 05/02/2027 21:00' o 'vie 05/02/2027 (hora a confirmar)'."""
    if hora_confirmada:
        return f"{fecha_txt(dt)} {_local(dt):%H:%M}"
    return f"{fecha_txt(dt)} (hora a confirmar)"


def momento_txt(dt: datetime | None) -> str:
    """Momento de registro: '12/12/2026 02:00'."""
    if dt is None:
        return "—"
    return f"{_local(dt):%d/%m/%Y %H:%M}"


def _iso_legible(m: re.Match[str]) -> str:
    try:
        dt = datetime.fromisoformat(m.group(0).replace("Z", "+00:00"))
    except ValueError:
        return m.group(0)
    d = _local(dt)
    # Convención del proyecto: 00:00 = hora no informada.
    if d.hour == 0 and d.minute == 0:
        return fecha_txt(d)
    return f"{fecha_txt(d)} {d:%H:%M}"


def valor_legible(valor: str | None) -> str:
    """Reemplaza las fechas ISO de un valor del historial por fechas legibles."""
    if valor is None or valor == "":
        return "—"
    return _ISO.sub(_iso_legible, valor)


def _estado_evento(estado: str) -> Text:
    return Text(estado.replace("_", " "), style=ESTILO_ESTADO_EVENTO.get(estado, ""))


def _estado_fuente(estado: str) -> Text:
    return Text(f" {estado} ", style=ESTILO_ESTADO_FUENTE.get(estado, ""))


def _confianza(confianza: str) -> Text:
    return Text(confianza, style="cyan" if confianza == "oficial" else "dim cyan")


def _evento_corto(evento: Event | None, event_id: int | None = None) -> str:
    if evento is None:
        return f"#{event_id} (evento borrado)" if event_id is not None else "—"
    return f"#{evento.id} {evento.titulo} · {fecha_hora_txt(evento.fecha_hora_inicio, evento.hora_confirmada)}"


def _link(url: str | None) -> Text:
    """URL completa y clicable (en las terminales que lo permiten)."""
    if not url:
        return Text("—", style="dim")
    return Text(url, style=f"link {url} blue")


def _seccion(console: Console, titulo: str, cantidad: int | None = None, estilo: str = "bold") -> None:
    sufijo = f" ({cantidad})" if cantidad is not None else ""
    console.print()
    console.rule(Text(f"{titulo}{sufijo}", style=estilo), align="left")


# ------------------------------------------------------------------ tablas reutilizables


def _tabla_eventos(eventos: list[Event], titulo: str | None = None) -> Table:
    tabla = Table(title=titulo, title_justify="left", header_style="bold", expand=False)
    tabla.add_column("id", justify="right", style="bold")
    tabla.add_column("fecha", no_wrap=True)
    tabla.add_column("hora", no_wrap=True)
    tabla.add_column("tipo")
    tabla.add_column("título", overflow="fold", ratio=1, min_width=24)
    tabla.add_column("estado")
    tabla.add_column("confianza")
    tabla.add_column("riesgo", overflow="fold")
    for e in eventos:
        hora = hora_txt(e.fecha_hora_inicio, e.hora_confirmada)
        tabla.add_row(
            str(e.id),
            fecha_txt(e.fecha_hora_inicio),
            Text(hora, style="dim italic" if not e.hora_confirmada else ""),
            e.tipo,
            e.titulo,
            _estado_evento(e.estado),
            _confianza(e.confianza),
            Text(e.riesgo_climatico, style="bold red") if e.riesgo_climatico else Text("—", style="dim"),
        )
    return tabla


def _tabla_cambios(cambios: list[EventChange], eventos: dict[int, Event]) -> Table:
    tabla = Table(header_style="bold")
    tabla.add_column("detectado", no_wrap=True)
    tabla.add_column("evento", overflow="fold", ratio=2)
    tabla.add_column("campo")
    tabla.add_column("antes", overflow="fold", ratio=1)
    tabla.add_column("ahora", overflow="fold", ratio=1)
    tabla.add_column("fuente")
    for c in cambios:
        tabla.add_row(
            momento_txt(c.detectado_en),
            _evento_corto(eventos.get(c.event_id), c.event_id),
            Text(ETIQUETA_CAMPO.get(c.campo, c.campo), style="bold"),
            Text(valor_legible(c.valor_anterior), style="red" if c.valor_anterior else "dim"),
            Text(valor_legible(c.valor_nuevo), style="green"),
            c.fuente,
        )
    return tabla


def _detalle_deshabilitada(fuente: str) -> str:
    """Por qué no corrió una fuente deshabilitada: venues.yaml o, en la vigilancia, una variable."""
    if fuente in FUENTES_WATCH:
        return DETALLE_WATCH_DESHABILITADA.get(fuente, "deshabilitada por configuración")
    return EXPLICACION_ESTADO_FUENTE["deshabilitada"]


def _detalle_vigilancia(consultas: int | None) -> str:
    """Texto para Google News y Open-Meteo, que se consultan una vez por evento próximo."""
    if consultas:
        return f"{consultas} consulta(s) sin errores"
    return "sin eventos en ventana: no se consultó"


def _tabla_fuentes_resultado(fuentes: list[SourceResult]) -> Table:
    tabla = Table(header_style="bold", caption=LEYENDA_ITEMS, caption_justify="left")
    tabla.add_column("fuente", style="bold", no_wrap=True)
    tabla.add_column("estado", no_wrap=True)
    tabla.add_column("ítems", justify="right", no_wrap=True)
    tabla.add_column("req.", justify="right", no_wrap=True)
    tabla.add_column("dur.", justify="right", no_wrap=True)
    tabla.add_column("detalle", overflow="fold", ratio=1)
    for f in fuentes:
        if f.error:
            detalle = Text(f.error, style="bold red")
        elif f.detalle:
            # Aclaración propia del resultado (p. ej. fuente omitida por FUENTES_OMITIDAS).
            detalle = Text(f.detalle, style="dim")
        elif f.fuente in FUENTES_WATCH and f.estado == "ok":
            # Noticias y clima no traen eventos: se consultan por cada evento próximo.
            detalle = Text(_detalle_vigilancia(f.total_parseados), style="dim")
        elif f.estado == "deshabilitada":
            detalle = Text(_detalle_deshabilitada(f.fuente), style="dim")
        else:
            detalle = Text(
                EXPLICACION_ESTADO_FUENTE.get(f.estado, ""),
                style="red" if f.estado in ("vacia", "error") else "dim",
            )
        deshabilitada = f.estado == "deshabilitada"
        tabla.add_row(
            f.fuente,
            _estado_fuente(f.estado),
            "—" if deshabilitada else f"{len(f.items)}/{f.total_parseados}",
            "—" if deshabilitada else str(f.requests),
            "—" if deshabilitada else f"{f.duracion_s:.1f} s",
            detalle,
        )
    return tabla


# ------------------------------------------------------------------ resumen de `update`


def _estilo_telegram(telegram: str) -> str:
    if telegram.startswith("error"):
        return "bold red"
    if telegram.startswith("enviado"):
        return "green"
    return "yellow"


def mostrar_resumen(
    resumen: RunResumen,
    console: Console | None = None,
    *,
    proximas: dict[str, datetime | None] | None = None,
) -> None:
    """Resumen de una corrida de `update`.

    `proximas` (opcional): {"full": momento, "watch": momento} en que vuelve a tocar cada
    corrida (None = toca ya); se usa para explicar el caso sin corridas pendientes.
    """
    console = _consola(console)

    if resumen.dry_run:
        console.print(
            Panel(
                Text(
                    "SIMULACIÓN (--dry-run): no se guardó nada en la base ni se enviaron "
                    "notificaciones.",
                    style="bold black on yellow",
                ),
                border_style="yellow",
            )
        )

    if resumen.avisos:
        console.print(
            Panel(
                Text("\n".join(f"• {aviso}" for aviso in resumen.avisos), style="bold yellow"),
                title=f"AVISO: {len(resumen.avisos)} problema(s) de configuración",
                border_style="bold yellow",
            )
        )

    if resumen.unidos:
        console.print(
            Panel(
                Text("\n".join(f"• {par}" for par in resumen.unidos)),
                title=f"Partidos repetidos que se unieron: {len(resumen.unidos)}",
                border_style="blue",
            )
        )

    if not resumen.corridas:
        lineas = [Text("Nada que correr todavía.", style="bold")]
        for tipo in ("full", "watch"):
            if proximas is None or tipo not in proximas:
                continue
            cuando = proximas[tipo]
            texto = f"próxima corrida {tipo}: " + (momento_txt(cuando) if cuando else "ya")
            lineas.append(Text(f"  • {texto}"))
        lineas.append(
            Text("Usa --force para correr igual, o --only full|watch para una sola.", style="dim")
        )
        # Aunque no corra nada, se despachan las notificaciones pendientes.
        if resumen.telegram:
            lineas.append(
                Text.assemble(
                    "Telegram: ",
                    (resumen.telegram, _estilo_telegram(resumen.telegram)),
                )
            )
        console.print(Panel(Group(*lineas), title="notificador update", border_style="blue"))
        return

    duracion = (resumen.fin - resumen.inicio).total_seconds()
    console.print(
        Panel(
            Text.assemble(
                ("Corridas: ", "bold"),
                " + ".join(resumen.corridas),
                ("   Inicio: ", "bold"),
                momento_txt(resumen.inicio),
                ("   Duración: ", "bold"),
                f"{duracion:.1f} s",
            ),
            title="Resumen de la actualización",
            border_style="blue",
        )
    )

    # Fuentes
    _seccion(console, "Fuentes", len(resumen.fuentes))
    if resumen.fuentes:
        console.print(_tabla_fuentes_resultado(resumen.fuentes))
    else:
        console.print(Text("No se consultó ninguna fuente.", style="dim"))
    fallas = [f for f in resumen.fuentes if f.estado in ("vacia", "error")]
    if fallas:
        detalle = "\n".join(
            f"• {f.fuente}: {f.estado} — {f.error or EXPLICACION_ESTADO_FUENTE[f.estado]}" for f in fallas
        )
        console.print(
            Panel(
                Text(detalle, style="bold red"),
                title=f"ATENCIÓN: {len(fallas)} fuente(s) con falla",
                border_style="bold red",
            )
        )

    # Eventos nuevos
    _seccion(console, "Eventos nuevos", len(resumen.nuevos), "bold green")
    if resumen.nuevos:
        console.print(_tabla_eventos(resumen.nuevos))
    else:
        console.print(Text("Sin eventos nuevos.", style="dim"))

    # Cambios
    _seccion(console, "Cambios detectados", len(resumen.cambios), "bold magenta")
    if resumen.cambios:
        eventos = {d.evento.id: d.evento for d in resumen.cambios}
        console.print(_tabla_cambios([d.cambio for d in resumen.cambios], eventos))
    else:
        console.print(Text("Sin cambios.", style="dim"))

    # Noticias
    _seccion(console, "Posibles cambios por noticias", len(resumen.posibles_cambios), "bold yellow")
    if resumen.posibles_cambios:
        for d in resumen.posibles_cambios:
            n = d.noticia
            cuerpo = Group(
                Text(n.titulo, style="bold"),
                Text.assemble(
                    ("medio: ", "dim"),
                    n.medio or "—",
                    ("   publicada: ", "dim"),
                    momento_txt(n.publicado_en),
                    ("   palabras clave: ", "dim"),
                    (", ".join(n.keywords_detectadas) or "—", "yellow"),
                ),
                _link(n.url),
            )
            console.print(
                Panel(cuerpo, title=_evento_corto(d.evento), title_align="left", border_style="yellow")
            )
        console.print(
            Text(
                "La fecha no se cambia por una noticia: el evento queda en «posible cambio» "
                "hasta que una fuente oficial lo confirme.",
                style="dim",
            )
        )
    else:
        console.print(Text("Ninguna noticia relevante nueva.", style="dim"))

    # Clima
    _seccion(console, "Riesgo climático", len(resumen.riesgos), "bold red")
    if resumen.riesgos:
        tabla = Table(header_style="bold")
        tabla.add_column("evento", overflow="fold", ratio=1)
        tabla.add_column("pronóstico", overflow="fold", ratio=1, style="bold red")
        for d in resumen.riesgos:
            tabla.add_row(_evento_corto(d.evento), d.riesgo.resumen or "riesgo sin detalle")
        console.print(tabla)
    else:
        console.print(Text("Sin riesgos climáticos nuevos.", style="dim"))

    # No listados
    if resumen.no_listados:
        _seccion(
            console, "Eventos que ninguna fuente oficial volvió a listar", len(resumen.no_listados), "bold red"
        )
        console.print(_tabla_eventos(resumen.no_listados))
        console.print(
            Text(
                "Pueden haberse cancelado o movido: revisa las fuentes o la ticketera.",
                style="red",
            )
        )

    # Duplicados
    if resumen.posibles_duplicados:
        _seccion(console, "Posibles duplicados", len(resumen.posibles_duplicados), "bold yellow")
        for aviso in resumen.posibles_duplicados:
            console.print(Text(f"• {aviso}", style="yellow"))

    # Vigilancia y notificaciones
    _seccion(console, "Vigilancia y notificaciones")
    console.print(
        f"Eventos vigilados: {resumen.vigilados_noticias} por noticias, "
        f"{resumen.vigilados_clima} por clima."
    )
    telegram = resumen.telegram or "—"
    console.print(
        Text.assemble(
            "Notificaciones creadas: ",
            (str(resumen.notificaciones_creadas), "bold"),
            "   Telegram: ",
            (telegram, _estilo_telegram(telegram)),
        )
    )
    if resumen.telegram_error:
        console.print(
            Text(
                "Las notificaciones que no se pudieron enviar quedan en «error» y se "
                "reintentan en cada update con Telegram configurado, hasta 3 días "
                "después de creadas.",
                style="red",
            )
        )
    if resumen.dry_run:
        console.print(Text("(simulación: nada quedó guardado)", style="yellow"))


# ------------------------------------------------------------------ `list`, `show`, `changes`


def mostrar_eventos(eventos: list[Event], console: Console | None = None) -> None:
    console = _consola(console)
    if not eventos:
        console.print(Text("No hay eventos en ese período.", style="yellow"))
        return
    console.print(_tabla_eventos(eventos, titulo=f"Eventos ({len(eventos)})"))


def mostrar_evento(
    evento: Event,
    fuentes: list[EventSource],
    cambios: list[EventChange],
    noticias: list[NewsItem],
    console: Console | None = None,
) -> None:
    console = _consola(console)

    ficha = Table.grid(padding=(0, 2))
    ficha.add_column(style="bold")
    ficha.add_column(overflow="fold")
    ficha.add_row("Tipo", evento.tipo)
    ficha.add_row("Fecha", fecha_txt(evento.fecha_hora_inicio))
    ficha.add_row(
        "Hora",
        Text(
            hora_txt(evento.fecha_hora_inicio, evento.hora_confirmada),
            style="" if evento.hora_confirmada else "italic",
        ),
    )
    ficha.add_row("Estado", _estado_evento(evento.estado))
    ficha.add_row("Confianza", _confianza(evento.confianza))
    if evento.artistas_o_equipos:
        ficha.add_row("Participantes", ", ".join(evento.artistas_o_equipos))
    ficha.add_row("Entradas", _link(evento.url_entradas))
    ficha.add_row(
        "Riesgo climático",
        Text(evento.riesgo_climatico, style="bold red") if evento.riesgo_climatico else Text("—", style="dim"),
    )
    ficha.add_row("Creado", momento_txt(evento.creado_en))
    ficha.add_row("Actualizado", momento_txt(evento.actualizado_en))
    console.print(Panel(ficha, title=f"#{evento.id} {evento.titulo}", title_align="left", border_style="blue"))

    # Fuentes
    _seccion(console, "Fuentes", len(fuentes))
    if fuentes:
        tabla = Table(header_style="bold")
        tabla.add_column("fuente", style="bold")
        tabla.add_column("fecha reportada", no_wrap=True)
        tabla.add_column("título reportado", overflow="fold", ratio=1)
        tabla.add_column("estado")
        tabla.add_column("visto por última vez", no_wrap=True)
        tabla.add_column("url", overflow="fold", ratio=1)
        for f in fuentes:
            tabla.add_row(
                f.fuente,
                fecha_hora_txt(f.fecha_hora_reportada, f.hora_confirmada),
                f.titulo_reportado,
                f.estado_reportado,
                momento_txt(f.visto_por_ultima_vez),
                _link(f.url),
            )
        console.print(tabla)
    else:
        console.print(Text("Ninguna fuente registrada.", style="dim"))

    # Historial
    _seccion(console, "Historial", len(cambios))
    if cambios:
        console.print(_tabla_cambios(cambios, {evento.id: evento}))
    else:
        console.print(Text("Sin cambios registrados.", style="dim"))

    # Noticias
    _seccion(console, "Noticias", len(noticias))
    if noticias:
        tabla = Table(header_style="bold")
        tabla.add_column("publicada", no_wrap=True)
        tabla.add_column("medio")
        tabla.add_column("título", overflow="fold", ratio=2)
        tabla.add_column("palabras clave", style="yellow")
        tabla.add_column("link", overflow="fold", ratio=1)
        for n in noticias:
            tabla.add_row(
                momento_txt(n.publicado_en),
                n.medio or "—",
                n.titulo,
                ", ".join(n.keywords_detectadas) or "—",
                _link(n.url),
            )
        console.print(tabla)
    else:
        console.print(Text("Sin noticias relevantes.", style="dim"))


def mostrar_cambios(
    cambios: list[EventChange],
    eventos: dict[int, Event] | None = None,
    console: Console | None = None,
) -> None:
    console = _consola(console)
    if not cambios:
        console.print(Text("No hay cambios en ese período.", style="yellow"))
        return
    console.print(Text(f"Cambios ({len(cambios)})", style="bold"))
    console.print(_tabla_cambios(cambios, eventos or {}))


# ------------------------------------------------------------------ `sources`


def _cuando_corrio(run: dict | None) -> Text:
    if not run:
        return Text("nunca", style="yellow")
    return Text(momento_txt(run.get("fin") or run.get("inicio")))


def _cantidad(valor) -> str:
    if valor is None:
        return "—"
    if isinstance(valor, (list, tuple)):
        return str(len(valor))
    return str(valor)


def _duracion(valor) -> str:
    try:
        return f"{float(valor):.1f} s"
    except (TypeError, ValueError):
        return "—"


def _a_entero(valor) -> int:
    """`total_parseados` puede venir como número o como lista en el JSON de `runs`."""
    if isinstance(valor, (list, tuple)):
        return len(valor)
    try:
        return int(valor or 0)
    except (TypeError, ValueError):
        return 0


def _tabla_estado_fuentes(titulo: Text, con_confianza: bool) -> Table:
    tabla = Table(
        title=titulo, title_justify="left", header_style="bold",
        caption=LEYENDA_ITEMS + " · corrida = cuándo terminó la corrida de ese resultado",
        caption_justify="left",
    )
    tabla.add_column("fuente", style="bold", overflow="fold")
    if con_confianza:
        tabla.add_column("confianza", overflow="fold")
    tabla.add_column("estado", no_wrap=True)
    tabla.add_column("ítems", justify="right", no_wrap=True)
    tabla.add_column("req.", justify="right", no_wrap=True)
    tabla.add_column("dur.", justify="right", no_wrap=True)
    tabla.add_column("corrida", no_wrap=True)
    tabla.add_column("detalle", overflow="fold", ratio=1)
    return tabla


def ejecutados_de_run(run: dict | None) -> dict[str, dict]:
    """Los resultados ejecutados (estado distinto de `deshabilitada`) de una sola corrida,
    con la forma de `db.ultimo_resultado_por_fuente`."""
    if not run:
        return {}
    fuentes = (run.get("resultado") or {}).get("fuentes") or {}
    return {
        nombre: {
            "run_id": run.get("id"),
            "inicio": run.get("inicio"),
            "fin": run.get("fin"),
            "resultado": datos,
        }
        for nombre, datos in fuentes.items()
        if isinstance(datos, dict) and datos.get("estado") not in (None, "deshabilitada")
    }


def _detalle_resultado(nombre: str, datos: dict) -> tuple[str, str]:
    """(texto, estilo) del detalle de un resultado ejecutado guardado en `runs`."""
    estado = datos.get("estado")
    if datos.get("error"):
        return str(datos["error"]), "bold red"
    if datos.get("detalle"):
        return str(datos["detalle"]), "dim"
    if nombre in FUENTES_WATCH and estado == "ok":
        return _detalle_vigilancia(_a_entero(datos.get("total_parseados"))), "dim"
    if estado == "deshabilitada":
        return _detalle_deshabilitada(nombre), "dim"
    return (
        EXPLICACION_ESTADO_FUENTE.get(estado, ""),
        "red" if estado in ("vacia", "error") else "dim",
    )


def _unir(partes: list[tuple[str, str]]) -> Text:
    texto = Text()
    for i, (parte, estilo) in enumerate(p for p in partes if p[0]):
        if i:
            texto.append(" · ", style="dim")
        texto.append(parte, style=estilo)
    return texto


def _fila_estado_fuente(
    tabla: Table,
    nombre: str,
    ejecutado: dict | None,
    ultima: dict | None,
    habilitada: bool,
    confianza: str | None,
    omitida: bool = False,
) -> None:
    """Una fila de `sources`.

    `ejecutado`: el «resultado ejecutado» de la fuente (`db.ultimo_resultado_por_fuente`).
    `ultima`: su entrada en la última corrida de ese tipo (para explicar por qué no corrió
    allí). `omitida`: la fuente está hoy en FUENTES_OMITIDAS.
    """
    datos: dict = {}
    corrida = "—"
    if not habilitada:
        # Deshabilitada en venues.yaml: eso manda sobre lo guardado en las corridas.
        estado_txt = _estado_fuente("deshabilitada")
        detalle = Text(_detalle_deshabilitada(nombre), style="dim")
    else:
        partes: list[tuple[str, str]] = []
        if omitida:
            partes.append((DETALLE_SE_LEE_EN_OTRA_MAQUINA, "bold cyan"))
        if ejecutado is not None:
            datos = ejecutado.get("resultado") or {}
            estado_txt = _estado_fuente(str(datos.get("estado")))
            corrida = momento_txt(ejecutado.get("fin") or ejecutado.get("inicio"))
            partes.append(_detalle_resultado(nombre, datos))
        elif ultima is not None and ultima.get("estado") == "deshabilitada":
            estado_txt = _estado_fuente("deshabilitada")
            partes.append((SIN_CORRIDAS, "yellow"))
        else:
            estado_txt = Text("sin datos", style="dim")
            partes.append((SIN_CORRIDAS, "yellow"))
        if not omitida and ultima is not None and ultima.get("estado") == "deshabilitada":
            razon = ultima.get("detalle") or _detalle_deshabilitada(nombre)
            partes.append((f"en la última corrida: {razon}", "dim"))
        detalle = _unir(partes)

    items = "—"
    if datos.get("items") is not None or datos.get("total_parseados") is not None:
        items = f"{_cantidad(datos.get('items'))}/{_cantidad(datos.get('total_parseados'))}"
    celdas = [nombre]
    if confianza is not None:
        celdas.append(confianza)
    celdas += [
        estado_txt,
        items,
        _cantidad(datos.get("requests")),
        _duracion(datos.get("duracion_s")),
        corrida,
        detalle,
    ]
    tabla.add_row(*celdas)


def _entradas_de_run(run: dict | None) -> dict[str, dict]:
    fuentes = ((run or {}).get("resultado") or {}).get("fuentes") or {}
    return {n: d for n, d in fuentes.items() if isinstance(d, dict)}


def mostrar_fuentes(
    venue: Venue,
    run_full: dict | None,
    run_watch: dict | None,
    console: Console | None = None,
    *,
    ejecutados_full: dict[str, dict] | None = None,
    ejecutados_watch: dict[str, dict] | None = None,
    omitidas: Collection[str] = frozenset(),
) -> None:
    """Estado de cada fuente: su «resultado ejecutado» y el momento de esa corrida.

    `run_full` / `run_watch`: última corrida cerrada de cada tipo (`db.ultimo_run`), para
    el título y para explicar por qué una fuente no corrió en ella.
    `ejecutados_full` / `ejecutados_watch`: `db.ultimo_resultado_por_fuente` de cada tipo
    (por fuente, la corrida más reciente en que no estuvo `deshabilitada`). Sin ellos se
    usan solo los resultados de `run_full` / `run_watch`.
    `omitidas`: ids de FUENTES_OMITIDAS de esta instalación; su detalle lo aclara.

    Lista todas las fuentes de `venues.yaml`, también las deshabilitadas o las que nunca
    corrieron, y después las de vigilancia (Google News y Open-Meteo).
    """
    console = _consola(console)
    if ejecutados_full is None:
        ejecutados_full = ejecutados_de_run(run_full)
    if ejecutados_watch is None:
        ejecutados_watch = ejecutados_de_run(run_watch)
    omitidas = {o.lower() for o in omitidas}
    console.print(Text(venue.nombre, style="bold"))
    console.print(
        Text(
            "Cada fuente muestra su último resultado ejecutado (la corrida más reciente en "
            "que no estuvo deshabilitada) y cuándo terminó esa corrida.",
            style="dim",
        )
    )

    ultima_full = _entradas_de_run(run_full)
    titulo_full = Text.assemble(("Última corrida full: ", "bold"), _cuando_corrio(run_full))
    tabla = _tabla_estado_fuentes(titulo_full, con_confianza=True)
    for f in venue.fuentes:
        _fila_estado_fuente(
            tabla, f.id, ejecutados_full.get(f.id), ultima_full.get(f.id), f.habilitada,
            f"{f.confianza} ({f.prioridad})", omitida=f.id.lower() in omitidas,
        )
    console.print(tabla)

    # Vigilancia: no está en venues.yaml; se agregan también las fuentes que
    # aparezcan en las corridas watch.
    ultima_watch = _entradas_de_run(run_watch)
    nombres_watch = list(FUENTES_WATCH)
    for nombre in [*ultima_watch, *ejecutados_watch]:
        if nombre not in nombres_watch:
            nombres_watch.append(nombre)
    console.print()
    titulo_watch = Text.assemble(("Última corrida watch: ", "bold"), _cuando_corrio(run_watch))
    tabla = _tabla_estado_fuentes(titulo_watch, con_confianza=False)
    for nombre in nombres_watch:
        _fila_estado_fuente(
            tabla, nombre, ejecutados_watch.get(nombre), ultima_watch.get(nombre), True, None
        )
    console.print(tabla)
