"""Persistencia en SQLite (stdlib `sqlite3`, sin ORM).

Reglas:
- Ninguna función de este módulo hace `commit`: confirma o revierte quien llama
  (así funciona `--dry-run`). La única excepción es `conectar`, que confirma la
  creación del esquema.
- Las fechas se guardan como texto ISO-8601 con offset, convertidas a la hora de
  Buenos Aires y con microsegundos (para que una fecha guardada y la misma fecha en
  memoria comparen igual). Al leer se devuelven `datetime` con zona de Buenos Aires.
- Las comparaciones de fechas se hacen en Python sobre instantes, no sobre el texto,
  para no depender de que todos los offsets sean iguales.
- Las lecturas devuelven modelos de `notificador.models`.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from notificador.models import (
    TZ_NAME,
    Event,
    EventChange,
    EventSource,
    NewsItem,
    Notification,
    RawItem,
    Venue,
)

TZ = ZoneInfo(TZ_NAME)
VERSION_ESQUEMA = 1

TABLAS = [
    "venues",
    "events",
    "event_sources",
    "event_changes",
    "news_items",
    "notifications",
    "runs",
]

# Columnas de `events` que se pueden modificar con `actualizar_evento`.
CAMPOS_EVENTO = {
    "venue_id",
    "tipo",
    "titulo",
    "artistas_o_equipos",
    "fecha_hora_inicio",
    "hora_confirmada",
    "estado",
    "confianza",
    "url_entradas",
    "riesgo_climatico",
}

ESTADOS_TELEGRAM = {"pendiente", "enviado", "omitido", "error"}

ESQUEMA = """
CREATE TABLE IF NOT EXISTS venues (
    id      TEXT PRIMARY KEY,
    nombre  TEXT NOT NULL,
    alias   TEXT NOT NULL,          -- JSON {"fuertes": [...], "ambiguos": [...]}
    lat     REAL NOT NULL,
    lon     REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    venue_id            TEXT NOT NULL REFERENCES venues(id),
    tipo                TEXT NOT NULL,
    titulo              TEXT NOT NULL,
    artistas_o_equipos  TEXT NOT NULL,   -- JSON lista
    fecha_hora_inicio   TEXT NOT NULL,   -- ISO con offset
    hora_confirmada     INTEGER NOT NULL,
    estado              TEXT NOT NULL,
    confianza           TEXT NOT NULL,
    url_entradas        TEXT,
    riesgo_climatico    TEXT,
    creado_en           TEXT NOT NULL,
    actualizado_en      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_events_venue ON events(venue_id);

CREATE TABLE IF NOT EXISTS event_sources (
    event_id              INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    fuente                TEXT NOT NULL,
    id_externo            TEXT NOT NULL,
    url                   TEXT,
    visto_por_ultima_vez  TEXT NOT NULL,
    hash_contenido        TEXT NOT NULL,
    fecha_hora_reportada  TEXT NOT NULL,
    hora_confirmada       INTEGER NOT NULL,
    titulo_reportado      TEXT NOT NULL,
    estado_reportado      TEXT NOT NULL DEFAULT 'programado',
    UNIQUE (fuente, id_externo)
);
CREATE INDEX IF NOT EXISTS ix_event_sources_event ON event_sources(event_id);

CREATE TABLE IF NOT EXISTS event_changes (
    id              INTEGER PRIMARY KEY,
    event_id        INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    campo           TEXT NOT NULL,
    valor_anterior  TEXT,
    valor_nuevo     TEXT,
    fuente          TEXT NOT NULL,
    detectado_en    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_event_changes_event ON event_changes(event_id);

CREATE TABLE IF NOT EXISTS news_items (
    id                   INTEGER PRIMARY KEY,
    event_id             INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    guid                 TEXT NOT NULL,
    titulo               TEXT NOT NULL,
    url                  TEXT NOT NULL,
    medio                TEXT,
    publicado_en         TEXT,
    keywords_detectadas  TEXT NOT NULL,   -- JSON lista
    visto_en             TEXT NOT NULL,
    UNIQUE (event_id, guid)
);

CREATE TABLE IF NOT EXISTS notifications (
    id               INTEGER PRIMARY KEY,
    event_id         INTEGER,             -- sin FK: las de tipo "prueba" no tienen evento
    tipo             TEXT NOT NULL,
    clave            TEXT NOT NULL UNIQUE,
    mensaje          TEXT NOT NULL,
    creado_en        TEXT NOT NULL,
    telegram_estado  TEXT NOT NULL DEFAULT 'pendiente'
);

CREATE TABLE IF NOT EXISTS runs (
    id         INTEGER PRIMARY KEY,
    tipo       TEXT NOT NULL,
    inicio     TEXT NOT NULL,
    fin        TEXT,
    resultado  TEXT                       -- JSON
);
"""


# ------------------------------------------------------------------ utilidades


def _a_texto(dt: datetime) -> str:
    """`datetime` aware → ISO con offset en hora de Buenos Aires. Naive → ValueError."""
    if not isinstance(dt, datetime):
        raise TypeError(f"Se esperaba datetime, llegó {type(dt).__name__}: {dt!r}")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"Fecha sin zona horaria: {dt!r}")
    return dt.astimezone(TZ).isoformat()


def _a_fecha(s: str | None) -> datetime | None:
    """Texto ISO con offset → `datetime` con zona de Buenos Aires."""
    if s is None:
        return None
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:  # no debería pasar: todo se guarda con offset
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ)


def _json(valor: Any) -> str:
    return json.dumps(valor, ensure_ascii=False)


def _valor_cambio(valor: Any) -> str | None:
    """Normaliza `valor_anterior` / `valor_nuevo` de un cambio a texto."""
    if valor is None:
        return None
    if isinstance(valor, datetime):
        return _a_texto(valor)
    return str(valor)


def _valor_evento(campo: str, valor: Any) -> Any:
    """Convierte el valor de un campo de `events` a su representación en la base."""
    if campo == "fecha_hora_inicio":
        return _a_texto(valor)
    if campo == "hora_confirmada":
        return int(bool(valor))
    if campo == "artistas_o_equipos":
        return _json(list(valor or []))
    return valor


def _evento(fila: sqlite3.Row) -> Event:
    return Event(
        id=fila["id"],
        venue_id=fila["venue_id"],
        tipo=fila["tipo"],
        titulo=fila["titulo"],
        artistas_o_equipos=json.loads(fila["artistas_o_equipos"]),
        fecha_hora_inicio=_a_fecha(fila["fecha_hora_inicio"]),
        hora_confirmada=bool(fila["hora_confirmada"]),
        estado=fila["estado"],
        confianza=fila["confianza"],
        url_entradas=fila["url_entradas"],
        riesgo_climatico=fila["riesgo_climatico"],
        creado_en=_a_fecha(fila["creado_en"]),
        actualizado_en=_a_fecha(fila["actualizado_en"]),
    )


def _fuente(fila: sqlite3.Row) -> EventSource:
    return EventSource(
        event_id=fila["event_id"],
        fuente=fila["fuente"],
        id_externo=fila["id_externo"],
        url=fila["url"],
        visto_por_ultima_vez=_a_fecha(fila["visto_por_ultima_vez"]),
        hash_contenido=fila["hash_contenido"],
        fecha_hora_reportada=_a_fecha(fila["fecha_hora_reportada"]),
        hora_confirmada=bool(fila["hora_confirmada"]),
        titulo_reportado=fila["titulo_reportado"],
        estado_reportado=fila["estado_reportado"],
    )


def _cambio(fila: sqlite3.Row) -> EventChange:
    return EventChange(
        id=fila["id"],
        event_id=fila["event_id"],
        campo=fila["campo"],
        valor_anterior=fila["valor_anterior"],
        valor_nuevo=fila["valor_nuevo"],
        fuente=fila["fuente"],
        detectado_en=_a_fecha(fila["detectado_en"]),
    )


def _noticia(fila: sqlite3.Row) -> NewsItem:
    return NewsItem(
        id=fila["id"],
        event_id=fila["event_id"],
        guid=fila["guid"],
        titulo=fila["titulo"],
        url=fila["url"],
        medio=fila["medio"],
        publicado_en=_a_fecha(fila["publicado_en"]),
        keywords_detectadas=json.loads(fila["keywords_detectadas"]),
        visto_en=_a_fecha(fila["visto_en"]),
    )


def _notificacion(fila: sqlite3.Row) -> Notification:
    return Notification(
        id=fila["id"],
        event_id=fila["event_id"],
        tipo=fila["tipo"],
        clave=fila["clave"],
        mensaje=fila["mensaje"],
        creado_en=_a_fecha(fila["creado_en"]),
        telegram_estado=fila["telegram_estado"],
    )


def _ordenar_eventos(eventos: list[Event]) -> list[Event]:
    return sorted(eventos, key=lambda e: (e.fecha_hora_inicio, e.id))


# ------------------------------------------------------------------ conexión


def conectar(path: Path | str) -> sqlite3.Connection:
    """Abre (o crea) la base en `path`, crea las carpetas y el esquema.

    Acepta ":memory:" para una base en memoria. Confirma la creación del esquema.
    """
    destino = str(path)
    if destino != ":memory:":
        Path(destino).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(destino)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > VERSION_ESQUEMA:
        conn.close()
        raise RuntimeError(
            f"La base {destino} tiene el esquema v{version}, más nuevo que el que "
            f"conoce este programa (v{VERSION_ESQUEMA})."
        )
    conn.executescript(ESQUEMA)
    conn.execute(f"PRAGMA user_version = {VERSION_ESQUEMA}")
    conn.commit()
    return conn


# ------------------------------------------------------------------ venues


def upsert_venue(conn: sqlite3.Connection, venue: Venue) -> None:
    alias = _json({"fuertes": venue.alias_fuertes, "ambiguos": venue.alias_ambiguos})
    conn.execute(
        """
        INSERT INTO venues (id, nombre, alias, lat, lon) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            nombre = excluded.nombre, alias = excluded.alias,
            lat = excluded.lat, lon = excluded.lon
        """,
        (venue.id, venue.nombre, alias, venue.lat, venue.lon),
    )


# ------------------------------------------------------------------ eventos


def insertar_evento(
    conn: sqlite3.Connection,
    *,
    venue_id: str,
    tipo: str,
    titulo: str,
    artistas_o_equipos: list[str],
    fecha_hora_inicio: datetime,
    hora_confirmada: bool,
    estado: str,
    confianza: str,
    url_entradas: str | None,
    ahora: datetime,
) -> int:
    """Inserta un evento y devuelve su id. El venue debe existir (`upsert_venue`)."""
    cur = conn.execute(
        """
        INSERT INTO events (venue_id, tipo, titulo, artistas_o_equipos, fecha_hora_inicio,
                            hora_confirmada, estado, confianza, url_entradas,
                            riesgo_climatico, creado_en, actualizado_en)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
        """,
        (
            venue_id,
            tipo,
            titulo,
            _json(list(artistas_o_equipos or [])),
            _a_texto(fecha_hora_inicio),
            int(bool(hora_confirmada)),
            estado,
            confianza,
            url_entradas,
            _a_texto(ahora),
            _a_texto(ahora),
        ),
    )
    return int(cur.lastrowid)


def actualizar_evento(conn: sqlite3.Connection, event_id: int, ahora: datetime, **campos: Any) -> None:
    """Actualiza columnas de `events` y pone `actualizado_en = ahora`.

    Un campo desconocido → ValueError. Un `event_id` inexistente → KeyError.
    """
    desconocidos = sorted(set(campos) - CAMPOS_EVENTO)
    if desconocidos:
        raise ValueError(f"Campos de evento desconocidos: {desconocidos}")
    columnas = [f"{c} = ?" for c in campos] + ["actualizado_en = ?"]
    valores = [_valor_evento(c, v) for c, v in campos.items()] + [_a_texto(ahora), event_id]
    cur = conn.execute(f"UPDATE events SET {', '.join(columnas)} WHERE id = ?", valores)
    if cur.rowcount == 0:
        raise KeyError(f"No existe el evento {event_id}")


def obtener_evento(conn: sqlite3.Connection, event_id: int) -> Event | None:
    fila = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    return _evento(fila) if fila else None


def listar_eventos(
    conn: sqlite3.Connection,
    *,
    venue_id: str | None = None,
    desde: datetime | None = None,
    hasta: datetime | None = None,
    tipo: str | None = None,
    estados: list[str] | None = None,
) -> list[Event]:
    """Eventos ordenados por fecha de inicio. `desde` y `hasta` son inclusivos
    y se comparan como instantes (en Python)."""
    condiciones: list[str] = []
    params: list[Any] = []
    if venue_id is not None:
        condiciones.append("venue_id = ?")
        params.append(venue_id)
    if tipo is not None:
        condiciones.append("tipo = ?")
        params.append(tipo)
    if estados is not None:
        if not estados:
            return []
        condiciones.append(f"estado IN ({', '.join('?' for _ in estados)})")
        params.extend(estados)
    sql = "SELECT * FROM events"
    if condiciones:
        sql += " WHERE " + " AND ".join(condiciones)
    eventos = [_evento(f) for f in conn.execute(sql, params)]
    if desde is not None:
        _a_texto(desde)  # valida que tenga zona
        eventos = [e for e in eventos if e.fecha_hora_inicio >= desde]
    if hasta is not None:
        _a_texto(hasta)
        eventos = [e for e in eventos if e.fecha_hora_inicio <= hasta]
    return _ordenar_eventos(eventos)


def eventos_en_dia(
    conn: sqlite3.Connection, venue_id: str, dia: date, tolerancia_dias: int = 0
) -> list[Event]:
    """Eventos del venue cuyo día LOCAL (Buenos Aires) está a ≤ `tolerancia_dias` de `dia`."""
    if isinstance(dia, datetime):  # por las dudas: tomar su día local
        dia = dia.astimezone(TZ).date() if dia.tzinfo else dia.date()
    filas = conn.execute("SELECT * FROM events WHERE venue_id = ?", (venue_id,))
    eventos = [_evento(f) for f in filas]
    elegidos = [
        e
        for e in eventos
        if abs((e.fecha_hora_inicio.astimezone(TZ).date() - dia).days) <= tolerancia_dias
    ]
    return _ordenar_eventos(elegidos)


# ------------------------------------------------------------------ fuentes por evento


def buscar_fuente(conn: sqlite3.Connection, fuente: str, id_externo: str) -> EventSource | None:
    fila = conn.execute(
        "SELECT * FROM event_sources WHERE fuente = ? AND id_externo = ?", (fuente, id_externo)
    ).fetchone()
    return _fuente(fila) if fila else None


def upsert_fuente(
    conn: sqlite3.Connection, event_id: int, item: RawItem, hash_contenido: str, ahora: datetime
) -> None:
    """Inserta o actualiza la fila `(item.fuente, item.id_externo)` con lo que reporta hoy
    la fuente y `visto_por_ultima_vez = ahora`. Si ya existía, la reasigna a `event_id`."""
    conn.execute(
        """
        INSERT INTO event_sources (event_id, fuente, id_externo, url, visto_por_ultima_vez,
                                   hash_contenido, fecha_hora_reportada, hora_confirmada,
                                   titulo_reportado, estado_reportado)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(fuente, id_externo) DO UPDATE SET
            event_id = excluded.event_id,
            url = excluded.url,
            visto_por_ultima_vez = excluded.visto_por_ultima_vez,
            hash_contenido = excluded.hash_contenido,
            fecha_hora_reportada = excluded.fecha_hora_reportada,
            hora_confirmada = excluded.hora_confirmada,
            titulo_reportado = excluded.titulo_reportado,
            estado_reportado = excluded.estado_reportado
        """,
        (
            event_id,
            item.fuente,
            item.id_externo,
            item.url,
            _a_texto(ahora),
            hash_contenido,
            _a_texto(item.inicio),
            int(bool(item.hora_confirmada)),
            item.titulo,
            item.estado_reportado,
        ),
    )


def fuentes_de(conn: sqlite3.Connection, event_id: int) -> list[EventSource]:
    filas = conn.execute(
        "SELECT * FROM event_sources WHERE event_id = ? ORDER BY fuente, id_externo", (event_id,)
    )
    return [_fuente(f) for f in filas]


def ultima_vista_por_fuente(conn: sqlite3.Connection) -> dict[str, datetime]:
    """Máximo `visto_por_ultima_vez` de cada fuente (comparado como instante)."""
    resultado: dict[str, datetime] = {}
    for fila in conn.execute("SELECT fuente, visto_por_ultima_vez FROM event_sources"):
        visto = _a_fecha(fila["visto_por_ultima_vez"])
        previo = resultado.get(fila["fuente"])
        if previo is None or visto > previo:
            resultado[fila["fuente"]] = visto
    return resultado


# ------------------------------------------------------------------ historial de cambios


def registrar_cambio(
    conn: sqlite3.Connection,
    event_id: int,
    campo: str,
    valor_anterior: Any,
    valor_nuevo: Any,
    fuente: str,
    ahora: datetime,
) -> int:
    """Agrega un registro al historial y devuelve su id. Los valores se guardan como texto
    (un `datetime` se guarda en ISO con offset)."""
    cur = conn.execute(
        """
        INSERT INTO event_changes (event_id, campo, valor_anterior, valor_nuevo, fuente, detectado_en)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            event_id,
            campo,
            _valor_cambio(valor_anterior),
            _valor_cambio(valor_nuevo),
            fuente,
            _a_texto(ahora),
        ),
    )
    return int(cur.lastrowid)


def cambios_de(conn: sqlite3.Connection, event_id: int) -> list[EventChange]:
    """Historial de un evento, en orden de registro."""
    filas = conn.execute("SELECT * FROM event_changes WHERE event_id = ? ORDER BY id", (event_id,))
    return [_cambio(f) for f in filas]


def cambios_desde(conn: sqlite3.Connection, desde: datetime) -> list[EventChange]:
    """Cambios con `detectado_en >= desde`, ordenados por detección (y por id)."""
    _a_texto(desde)  # valida que tenga zona
    cambios = [_cambio(f) for f in conn.execute("SELECT * FROM event_changes")]
    elegidos = [c for c in cambios if c.detectado_en >= desde]
    return sorted(elegidos, key=lambda c: (c.detectado_en, c.id))


def obtener_cambio(conn: sqlite3.Connection, change_id: int) -> EventChange | None:
    fila = conn.execute("SELECT * FROM event_changes WHERE id = ?", (change_id,)).fetchone()
    return _cambio(fila) if fila else None


# ------------------------------------------------------------------ noticias


def insertar_noticia(conn: sqlite3.Connection, noticia: NewsItem) -> int | None:
    """Inserta la noticia (se ignora `noticia.id`). Devuelve el id nuevo, o None si el par
    `(event_id, guid)` ya existía."""
    cur = conn.execute(
        """
        INSERT INTO news_items (event_id, guid, titulo, url, medio, publicado_en,
                                keywords_detectadas, visto_en)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(event_id, guid) DO NOTHING
        """,
        (
            noticia.event_id,
            noticia.guid,
            noticia.titulo,
            noticia.url,
            noticia.medio,
            _a_texto(noticia.publicado_en) if noticia.publicado_en else None,
            _json(list(noticia.keywords_detectadas)),
            _a_texto(noticia.visto_en),
        ),
    )
    return int(cur.lastrowid) if cur.rowcount == 1 else None


def noticias_de(conn: sqlite3.Connection, event_id: int) -> list[NewsItem]:
    filas = conn.execute("SELECT * FROM news_items WHERE event_id = ? ORDER BY id", (event_id,))
    return [_noticia(f) for f in filas]


# ------------------------------------------------------------------ notificaciones


def crear_notificacion(
    conn: sqlite3.Connection,
    *,
    event_id: int | None,
    tipo: str,
    clave: str,
    mensaje: str,
    ahora: datetime,
) -> int | None:
    """Crea una notificación pendiente. Devuelve su id, o None si la `clave` ya existía."""
    cur = conn.execute(
        """
        INSERT INTO notifications (event_id, tipo, clave, mensaje, creado_en, telegram_estado)
        VALUES (?, ?, ?, ?, ?, 'pendiente')
        ON CONFLICT(clave) DO NOTHING
        """,
        (event_id, tipo, clave, mensaje, _a_texto(ahora)),
    )
    return int(cur.lastrowid) if cur.rowcount == 1 else None


def notificaciones_pendientes(
    conn: sqlite3.Connection, reintentar_errores_desde: datetime | None = None
) -> list[Notification]:
    """Notificaciones `pendiente`, ordenadas por id.

    Con `reintentar_errores_desde`, también las que quedaron en `error` y se crearon en
    ese momento o después (comparado como instante): así se reintenta un envío fallido.
    """
    if reintentar_errores_desde is None:
        filas = conn.execute(
            "SELECT * FROM notifications WHERE telegram_estado = 'pendiente' ORDER BY id"
        )
        return [_notificacion(f) for f in filas]
    _a_texto(reintentar_errores_desde)  # valida que tenga zona
    filas = conn.execute(
        "SELECT * FROM notifications WHERE telegram_estado IN ('pendiente', 'error') ORDER BY id"
    )
    notificaciones = [_notificacion(f) for f in filas]
    return [
        n
        for n in notificaciones
        if n.telegram_estado == "pendiente" or n.creado_en >= reintentar_errores_desde
    ]


def marcar_notificacion(conn: sqlite3.Connection, notif_id: int, estado: str) -> None:
    """Cambia `telegram_estado` (pendiente | enviado | omitido | error)."""
    if estado not in ESTADOS_TELEGRAM:
        raise ValueError(f"Estado de Telegram inválido: {estado!r}")
    conn.execute("UPDATE notifications SET telegram_estado = ? WHERE id = ?", (estado, notif_id))


# ------------------------------------------------------------------ corridas


def iniciar_run(conn: sqlite3.Connection, tipo: str, ahora: datetime) -> int:
    cur = conn.execute("INSERT INTO runs (tipo, inicio) VALUES (?, ?)", (tipo, _a_texto(ahora)))
    return int(cur.lastrowid)


def cerrar_run(conn: sqlite3.Connection, run_id: int, ahora: datetime, resultado: dict) -> None:
    # `default=str` para que un datetime u otro objeto suelto no rompa el cierre.
    conn.execute(
        "UPDATE runs SET fin = ?, resultado = ? WHERE id = ?",
        (_a_texto(ahora), json.dumps(resultado, ensure_ascii=False, default=str), run_id),
    )


def ultimo_run(conn: sqlite3.Connection, tipo: str) -> dict | None:
    """Última corrida CERRADA de ese tipo: `{id, tipo, inicio, fin, resultado}` con
    `inicio`/`fin` como `datetime` de Buenos Aires y `resultado` como dict."""
    fila = conn.execute(
        "SELECT * FROM runs WHERE tipo = ? AND fin IS NOT NULL ORDER BY id DESC LIMIT 1", (tipo,)
    ).fetchone()
    if fila is None:
        return None
    return {
        "id": fila["id"],
        "tipo": fila["tipo"],
        "inicio": _a_fecha(fila["inicio"]),
        "fin": _a_fecha(fila["fin"]),
        "resultado": json.loads(fila["resultado"]) if fila["resultado"] else {},
    }


def _resultado_run(texto: str | None) -> dict:
    """`runs.resultado` como dict; un JSON roto o que no es objeto cuenta como vacío."""
    if not texto:
        return {}
    try:
        datos = json.loads(texto)
    except ValueError:
        return {}
    return datos if isinstance(datos, dict) else {}


def _fuentes_de_resultado(resultado: dict) -> dict[str, dict]:
    fuentes = resultado.get("fuentes")
    if not isinstance(fuentes, dict):
        return {}
    return {nombre: datos for nombre, datos in fuentes.items() if isinstance(datos, dict)}


def texto_de_fecha(dt: datetime) -> str:
    """La fecha en el mismo texto con que la base guarda las fechas (ISO con offset de
    Buenos Aires y microsegundos). Leída de vuelta compara igual al original."""
    return _a_texto(dt)


def referencias_por_fuente(conn: sqlite3.Connection, estados: Collection[str]) -> dict[str, datetime]:
    """Por fuente, la `referencia` de la corrida `full` cerrada más reciente en que su
    estado estuvo en `estados`.

    `referencia` (en `runs.resultado`) es el `ahora` con que esa corrida selló las filas
    de `event_sources`. Las corridas sin `referencia` (o con una ilegible) se ignoran.
    """
    resultado: dict[str, datetime] = {}
    filas = conn.execute(
        "SELECT resultado FROM runs WHERE tipo = 'full' AND fin IS NOT NULL ORDER BY id DESC"
    )
    for fila in filas:
        datos = _resultado_run(fila["resultado"])
        texto = datos.get("referencia")
        if not isinstance(texto, str):
            continue
        try:
            referencia = _a_fecha(texto)
        except ValueError:
            continue
        for fuente, info in _fuentes_de_resultado(datos).items():
            if fuente not in resultado and info.get("estado") in estados:
                resultado[fuente] = referencia
    return resultado


def ultimo_resultado_por_fuente(conn: sqlite3.Connection, tipo: str) -> dict[str, dict]:
    """«Resultado ejecutado» de cada fuente en las corridas cerradas de `tipo`.

    Para cada fuente, su entrada en `runs.resultado.fuentes` de la corrida cerrada más
    reciente de ese tipo en que su `estado` no fue `deshabilitada`:
    `{fuente: {"run_id", "inicio", "fin", "resultado"}}` (`inicio`/`fin` como `datetime`
    de Buenos Aires y `resultado` como el dict guardado de esa fuente). Una fuente que
    nunca se ejecutó no aparece.
    """
    resultado: dict[str, dict] = {}
    filas = conn.execute(
        "SELECT * FROM runs WHERE tipo = ? AND fin IS NOT NULL ORDER BY id DESC", (tipo,)
    )
    for fila in filas:
        for fuente, info in _fuentes_de_resultado(_resultado_run(fila["resultado"])).items():
            if fuente in resultado or info.get("estado") in (None, "deshabilitada"):
                continue
            resultado[fuente] = {
                "run_id": fila["id"],
                "inicio": _a_fecha(fila["inicio"]),
                "fin": _a_fecha(fila["fin"]),
                "resultado": info,
            }
    return resultado


# ------------------------------------------------------------------ conteos


def contar(conn: sqlite3.Connection) -> dict[str, int]:
    """Cantidad de filas de cada una de las 7 tablas."""
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLAS}
