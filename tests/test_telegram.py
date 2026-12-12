"""Tests del envío por Telegram (outputs/telegram.py), con un http falso que registra
cada `post_json` (nunca sale a la red)."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from conftest import AHORA
from notificador.models import Notification
from notificador.outputs.telegram import (
    LIMITE_TELEGRAM,
    TelegramClient,
    TelegramError,
    armar_mensajes,
    desde_settings,
    despachar,
    ocultar_secretos,
    partir,
)

TOKEN = "123456:ABC-token-secreto"
CHAT = "987654"
URL = f"https://api.telegram.org/bot{TOKEN}/sendMessage"


class HttpPost:
    """Registra los POST. `respuestas`: lista de dict o excepción a devolver en orden
    (cuando se agota, responde ok)."""

    def __init__(self, respuestas: list | None = None) -> None:
        self.posts: list[tuple[str, dict]] = []
        self.respuestas = list(respuestas or [])

    def post_json(self, url: str, payload: dict, **_) -> dict:
        self.posts.append((url, payload))
        r = self.respuestas.pop(0) if self.respuestas else {"ok": True, "result": {"message_id": len(self.posts)}}
        if isinstance(r, Exception):
            raise r
        return r

    def get_text(self, url: str, **_):  # Telegram nunca hace GET
        raise AssertionError(f"GET no previsto: {url}")

    get_json = get_text


def _notif(id: int, tipo: str, mensaje: str, minutos: int = 0) -> Notification:
    return Notification(
        id=id, event_id=1, tipo=tipo, clave=f"{tipo}:{id}", mensaje=mensaje,
        creado_en=AHORA + timedelta(minutes=minutos),
    )


# ------------------------------------------------------------------------ cliente


def test_enviar_hace_post_con_el_payload_de_la_api():
    http = HttpPost()
    TelegramClient(TOKEN, CHAT, http).enviar("Hola")
    assert http.posts == [(URL, {"chat_id": CHAT, "text": "Hola", "disable_web_page_preview": True})]


def test_enviar_parte_textos_largos_en_trozos_de_4096():
    http = HttpPost()
    lineas = [f"Línea {i}: " + "x" * 90 for i in range(100)]  # ~10 000 caracteres
    texto = "\n".join(lineas)
    TelegramClient(TOKEN, CHAT, http).enviar(texto)
    trozos = [p["text"] for _, p in http.posts]
    assert len(trozos) == 3
    assert all(len(t) <= LIMITE_TELEGRAM for t in trozos)
    # corta en saltos de línea: no se pierde ni se parte ninguna línea
    assert "\n".join(trozos).split("\n") == lineas


def test_partir_linea_sin_saltos_y_emojis():
    texto = "a" * 5000
    trozos = partir(texto)
    assert [len(t) for t in trozos] == [4096, 904]
    assert "".join(trozos) == texto
    # los emoji cuentan 2 unidades UTF-16 para Telegram
    emojis = "⚽" * 10 + "🎸" * 3000
    trozos = partir(emojis)
    assert all(len(t.encode("utf-16-le")) // 2 <= 4096 for t in trozos)
    assert "".join(trozos) == emojis
    assert partir("") == [] and partir("\n\n") == []
    assert partir("corto") == ["corto"]


def test_enviar_texto_vacio_no_hace_post():
    http = HttpPost()
    TelegramClient(TOKEN, CHAT, http).enviar("   ")
    assert http.posts == []


def test_error_de_red_lanza_telegram_error_sin_token():
    http = HttpPost([RuntimeError(f"Error HTTP 401 en {URL}")])
    with pytest.raises(TelegramError) as exc:
        TelegramClient(TOKEN, CHAT, http).enviar("Hola")
    assert TOKEN not in str(exc.value)
    assert "<token>" in str(exc.value)
    assert exc.value.__cause__ is None and exc.value.__suppress_context__  # no arrastra la URL


def test_respuesta_ok_false_lanza_telegram_error():
    http = HttpPost([{"ok": False, "error_code": 400, "description": "Bad Request: chat not found"}])
    with pytest.raises(TelegramError, match="chat not found"):
        TelegramClient(TOKEN, CHAT, http).enviar("Hola")


# ------------------------------------------------------------------------ desde_settings


def test_desde_settings_con_y_sin_credenciales():
    http = HttpPost()
    cli = desde_settings(SimpleNamespace(telegram_bot_token=TOKEN, telegram_chat_id=CHAT), http)
    assert isinstance(cli, TelegramClient) and cli.chat_id == CHAT and cli.http is http
    assert desde_settings(SimpleNamespace(telegram_bot_token=None, telegram_chat_id=CHAT), http) is None
    assert desde_settings(SimpleNamespace(telegram_bot_token=TOKEN, telegram_chat_id=None), http) is None
    assert desde_settings(SimpleNamespace(telegram_bot_token="", telegram_chat_id="  "), http) is None


def test_desde_settings_con_settings_reales():
    from notificador.config import Settings

    http = HttpPost()
    assert desde_settings(Settings(_env_file=None, telegram_bot_token=None, telegram_chat_id=None), http) is None
    cli = desde_settings(Settings(_env_file=None, telegram_bot_token=TOKEN, telegram_chat_id=CHAT), http)
    assert cli is not None and cli.token == TOKEN


# ------------------------------------------------------------------------ armar_mensajes


def test_armar_mensajes_un_mensaje_por_tipo_en_orden():
    notifs = [
        _notif(5, "clima", "Foo Fighters (25/02): prob. lluvia 90 %, tormenta"),
        _notif(3, "cambio", "Foo Fighters: fecha 25/02 20:00 → 26/02 20:00"),
        _notif(1, "alta", "Karol G — 05/02/2027 21:00", minutos=1),
        _notif(2, "alta", "Foo Fighters — 25/02/2027 20:00", minutos=0),
        _notif(4, "noticia", "Foo Fighters: show suspendido por tormenta\nhttps://news.google.com/x"),
    ]
    mensajes = armar_mensajes(notifs)
    assert len(mensajes) == 4
    assert mensajes[0].startswith("Eventos nuevos (2)")
    assert mensajes[0].index("Foo Fighters") < mensajes[0].index("Karol G")  # por creación
    assert mensajes[1].startswith("Cambios en eventos (1)")
    assert mensajes[2].startswith("Noticias")
    assert "https://news.google.com/x" in mensajes[2]
    assert mensajes[3].startswith("Riesgo climático (1)") and "tormenta" in mensajes[3]
    assert armar_mensajes([]) == []


# ------------------------------------------------------------------------ despachar


def _crear(conn, n: int = 3) -> list[Notification]:
    from notificador import db

    tipos = ["alta", "alta", "cambio", "noticia", "clima"]
    for i in range(n):
        db.crear_notificacion(
            conn, event_id=None, tipo=tipos[i % len(tipos)], clave=f"prueba:{i}",
            mensaje=f"Mensaje {i}", ahora=AHORA,
        )
    conn.commit()
    return db.notificaciones_pendientes(conn)


def _estados(conn) -> dict[int, str]:
    return {f[0]: f[1] for f in conn.execute("SELECT id, telegram_estado FROM notifications")}


def test_despachar_sin_cliente_marca_omitido(conn):
    notifs = _crear(conn)
    assert despachar(conn, notifs, None) == "no configurado"
    assert set(_estados(conn).values()) == {"omitido"}


def test_despachar_envia_agrupado_y_marca_enviado(conn):
    notifs = _crear(conn, 5)
    http = HttpPost()
    r = despachar(conn, notifs, TelegramClient(TOKEN, CHAT, http))
    assert r == "enviado: 5 notificaciones en 4 mensajes"
    assert len(http.posts) == 4
    assert all(url == URL for url, _ in http.posts)
    assert set(_estados(conn).values()) == {"enviado"}


def test_despachar_no_hace_commit(conn):
    notifs = _crear(conn)
    despachar(conn, notifs, TelegramClient(TOKEN, CHAT, HttpPost()))
    assert conn.in_transaction
    conn.rollback()  # lo decide quien llama (dry-run)
    assert set(_estados(conn).values()) == {"pendiente"}


def test_despachar_con_falla_marca_error_y_no_lanza(conn):
    notifs = _crear(conn, 3)  # alta, alta, cambio
    http = HttpPost([{"ok": True}, RuntimeError(f"timeout en {URL}")])
    r = despachar(conn, notifs, TelegramClient(TOKEN, CHAT, http))
    assert r.startswith("error: ")
    assert TOKEN not in r
    assert "enviadas 2 de 3" in r
    por_tipo = {n.tipo: _estados(conn)[n.id] for n in notifs}
    assert por_tipo == {"alta": "enviado", "cambio": "error"}


def test_despachar_todo_falla(conn):
    notifs = _crear(conn, 2)
    http = HttpPost([{"ok": False, "description": "Unauthorized"}])
    r = despachar(conn, notifs, TelegramClient(TOKEN, CHAT, http))
    assert r.startswith("error: ") and "Unauthorized" in r and TOKEN not in r
    assert set(_estados(conn).values()) == {"error"}


def test_despachar_lista_vacia(conn):
    http = HttpPost()
    assert despachar(conn, [], TelegramClient(TOKEN, CHAT, http)) == "enviado: 0 notificaciones en 0 mensajes"
    assert http.posts == []
    assert despachar(conn, [], None) == "no configurado"


# ------------------------------------------------------------------------ chat_id oculto


def test_error_de_red_oculta_el_chat_id():
    http = HttpPost([RuntimeError(f"400 en {URL}: chat_id={CHAT} rechazado")])
    with pytest.raises(TelegramError) as exc:
        TelegramClient(TOKEN, CHAT, http).enviar("Hola")
    texto = str(exc.value)
    assert CHAT not in texto and TOKEN not in texto
    assert "chat_id=<chat_id>" in texto and "<token>" in texto


def test_respuesta_ok_false_oculta_el_chat_id():
    http = HttpPost([{"ok": False, "description": f"Bad Request: chat {CHAT} not found"}])
    with pytest.raises(TelegramError) as exc:
        TelegramClient(TOKEN, CHAT, http).enviar("Hola")
    assert str(exc.value) == "Telegram rechazó el mensaje: Bad Request: chat <chat_id> not found"


def test_despachar_oculta_el_chat_id(conn):
    notifs = _crear(conn, 2)
    http = HttpPost([RuntimeError(f"timeout en {URL} para el chat {CHAT}")])
    r = despachar(conn, notifs, TelegramClient(TOKEN, CHAT, http))
    assert r.startswith("error: ") and CHAT not in r and TOKEN not in r
    assert "<chat_id>" in r


class ClienteQueFalla:
    """Cliente con token y chat_id que lanza una excepción cualquiera (no TelegramError)."""

    def __init__(self, token: str, chat_id: str, mensaje: str) -> None:
        self.token, self.chat_id, self.mensaje = token, chat_id, mensaje

    def enviar(self, texto: str) -> None:
        raise RuntimeError(self.mensaje)


def test_despachar_oculta_el_chat_id_de_cualquier_excepcion(conn):
    notifs = _crear(conn, 1)
    cliente = ClienteQueFalla(TOKEN, "-1001234", "falló el envío a -1001234 con /bot" + TOKEN)
    r = despachar(conn, notifs, cliente)
    assert "-1001234" not in r and TOKEN not in r
    assert "falló el envío a <chat_id> con /bot<token>" in r


@pytest.mark.parametrize(
    "chat_id,texto,esperado",
    [
        # coincidencia exacta del valor: se oculta
        ("42", "chat 42 no encontrado", "chat <chat_id> no encontrado"),
        ("42", "chat_id=42", "chat_id=<chat_id>"),
        ("42", "'chat_id': '42'", "'chat_id': '<chat_id>'"),
        ("42", "42", "<chat_id>"),
        ("42", "error 42.", "error <chat_id>."),
        ("-100987", "chat=-100987: sin permiso", "chat=<chat_id>: sin permiso"),
        ("@mi_canal", "canal @mi_canal privado", "canal <chat_id> privado"),
        # dentro de otros números o palabras: no se toca
        ("42", "Error HTTP 420 tras 1428 ms", "Error HTTP 420 tras 1428 ms"),
        ("42", "id 142 y 4242", "id 142 y 4242"),
        ("42", "-42 y 3.42 y 42.5", "-42 y 3.42 y 42.5"),
        ("42", "abc42 y 42abc", "abc42 y 42abc"),
        ("-100987", "-1009876 y 5-100987", "-1009876 y 5-100987"),
        ("@mi_canal", "@mi_canal_2", "@mi_canal_2"),
    ],
)
def test_ocultar_secretos_solo_el_valor_completo(chat_id, texto, esperado):
    assert ocultar_secretos(texto, None, chat_id) == esperado


def test_ocultar_secretos_token_y_chat_id():
    texto = f"https://api.telegram.org/bot{TOKEN}/sendMessage chat {CHAT}"
    assert ocultar_secretos(texto, TOKEN, CHAT) == (
        "https://api.telegram.org/bot<token>/sendMessage chat <chat_id>"
    )
    assert ocultar_secretos("sin secretos", None, None) == "sin secretos"
    assert ocultar_secretos("sin secretos", "", "") == "sin secretos"


# ------------------------------------------------------------------------ reintento de errores


def test_despachar_sin_cliente_no_toca_las_que_estan_en_error(conn):
    from notificador import db

    notifs = _crear(conn, 2)
    db.marcar_notificacion(conn, notifs[0].id, "error")
    reintento = db.notificaciones_pendientes(conn, reintentar_errores_desde=AHORA)
    assert [n.telegram_estado for n in reintento] == ["error", "pendiente"]
    assert despachar(conn, reintento, None) == "no configurado"
    assert _estados(conn) == {notifs[0].id: "error", notifs[1].id: "omitido"}


def test_despachar_reintenta_las_que_estan_en_error(conn):
    from notificador import db

    notifs = _crear(conn, 2)  # dos altas: un solo mensaje
    db.marcar_notificacion(conn, notifs[0].id, "error")
    reintento = db.notificaciones_pendientes(conn, reintentar_errores_desde=AHORA)
    http = HttpPost()
    assert despachar(conn, reintento, TelegramClient(TOKEN, CHAT, http)) == (
        "enviado: 2 notificaciones en 1 mensajes"
    )
    assert set(_estados(conn).values()) == {"enviado"}
