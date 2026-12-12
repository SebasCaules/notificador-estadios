"""Envío de notificaciones por Telegram (Bot API, texto plano).

`POST https://api.telegram.org/bot{token}/sendMessage` con
`{chat_id, text, disable_web_page_preview: true}`. El token forma parte de la URL y el
`chat_id` identifica a quien recibe: ninguno de los dos se incluye en mensajes de error.
Todo error se re-lanza como `TelegramError` con el token reemplazado por `<token>` y el
`chat_id` por `<chat_id>`, y sin encadenar la excepción original.
"""

from __future__ import annotations

import re
from typing import Any

from notificador.models import Notification

API_URL = "https://api.telegram.org/bot{token}/sendMessage"
LIMITE_TELEGRAM = 4096  # caracteres por mensaje (Telegram los cuenta en unidades UTF-16)

# Orden y encabezado de cada grupo de notificaciones.
TITULOS = {
    "alta": "Eventos nuevos",
    "cambio": "Cambios en eventos",
    "noticia": "Noticias que pueden afectar eventos",
    "clima": "Riesgo climático",
    "prueba": "Mensaje de prueba",
}


class TelegramError(Exception):
    """Falla al enviar un mensaje. Su texto nunca contiene el token ni el `chat_id`."""


def _patron_valor_completo(valor: str) -> re.Pattern[str]:
    """Coincide con `valor` solo como valor completo, no dentro de otro número o palabra.

    Con `chat_id="123"` se oculta "chat 123:" pero no "41234", "-123", "123.5" ni "1.123".
    """
    antes = r"(?<![\w])" if valor[:1] in "-@" else r"(?<![\w.\-])"
    return re.compile(antes + re.escape(valor) + r"(?![\w]|\.\d)")


def ocultar_secretos(texto: str, token: str | None, chat_id: str | None) -> str:
    """Reemplaza el token por `<token>` y el `chat_id` (valor completo) por `<chat_id>`."""
    if token:
        texto = texto.replace(token, "<token>")
    if chat_id:
        texto = _patron_valor_completo(chat_id).sub("<chat_id>", texto)
    return texto


def _largo(texto: str) -> int:
    """Largo tal como lo cuenta Telegram (unidades UTF-16)."""
    return len(texto.encode("utf-16-le")) // 2


def partir(texto: str, limite: int = LIMITE_TELEGRAM) -> list[str]:
    """Parte `texto` en trozos de a lo sumo `limite` (en unidades UTF-16).

    Corta preferentemente en saltos de línea; una línea más larga que el límite se
    corta por caracteres. Descarta trozos vacíos.
    """
    trozos: list[str] = []
    actual = ""
    for linea in texto.splitlines(keepends=True):
        if _largo(actual) + _largo(linea) <= limite:
            actual += linea
            continue
        if actual:
            trozos.append(actual)
            actual = ""
        # La línea sola no entra: se corta por caracteres.
        while _largo(linea) > limite:
            corte = ""
            for caracter in linea:
                if _largo(corte) + _largo(caracter) > limite:
                    break
                corte += caracter
            trozos.append(corte)
            linea = linea[len(corte):]
        actual = linea
    if actual:
        trozos.append(actual)
    trozos = [t.strip("\n") for t in trozos]
    return [t for t in trozos if t.strip()]


class TelegramClient:
    def __init__(self, token: str, chat_id: str, http: Any) -> None:
        self.token = token
        self.chat_id = chat_id
        self.http = http  # cualquier objeto con post_json(url, payload) -> dict

    def _limpiar(self, texto: str) -> str:
        return ocultar_secretos(texto, self.token, self.chat_id)

    def enviar(self, texto: str) -> None:
        """Envía `texto` (partido en trozos ≤ 4096). Lanza `TelegramError` si falla."""
        url = API_URL.format(token=self.token)
        for trozo in partir(texto):
            payload = {
                "chat_id": self.chat_id,
                "text": trozo,
                "disable_web_page_preview": True,
            }
            try:
                respuesta = self.http.post_json(url, payload)
            except Exception as exc:  # noqa: BLE001 - se re-lanza sin el token ni el chat_id
                detalle = self._limpiar(f"{type(exc).__name__}: {exc}")
                raise TelegramError(f"no se pudo enviar el mensaje a Telegram ({detalle})") from None
            if not isinstance(respuesta, dict) or not respuesta.get("ok"):
                descripcion = respuesta.get("description") if isinstance(respuesta, dict) else respuesta
                raise TelegramError(
                    self._limpiar(f"Telegram rechazó el mensaje: {descripcion or 'respuesta inválida'}")
                )


def desde_settings(settings: Any, http: Any) -> TelegramClient | None:
    """Arma el cliente con `telegram_bot_token` y `telegram_chat_id`; None si falta alguno."""

    def valor(nombre: str) -> str | None:
        v = getattr(settings, nombre, None)
        if v is not None and hasattr(v, "get_secret_value"):  # por si llega un SecretStr
            v = v.get_secret_value()
        v = str(v).strip() if v is not None else ""
        return v or None

    token = valor("telegram_bot_token")
    chat_id = valor("telegram_chat_id")
    if not token or not chat_id:
        return None
    return TelegramClient(token, chat_id, http)


# ------------------------------------------------------------------ armado y despacho


def _agrupar(notificaciones: list[Notification]) -> list[tuple[str, list[Notification]]]:
    """Agrupa por tipo, en el orden de TITULOS; dentro de cada grupo, por creación."""
    grupos: list[tuple[str, list[Notification]]] = []
    tipos = list(TITULOS) + sorted({n.tipo for n in notificaciones} - set(TITULOS))
    for tipo in tipos:
        grupo = sorted((n for n in notificaciones if n.tipo == tipo), key=lambda n: (n.creado_en, n.id))
        if grupo:
            grupos.append((tipo, grupo))
    return grupos


def _mensaje(tipo: str, grupo: list[Notification]) -> str:
    titulo = TITULOS.get(tipo, tipo.capitalize())
    partes = [f"{titulo} ({len(grupo)})"]
    for n in grupo:
        partes.append("• " + n.mensaje.strip())
    return "\n\n".join(partes)


def armar_mensajes(notificaciones: list[Notification]) -> list[str]:
    """Un mensaje de texto plano por tipo (alta, cambio, noticia, clima)."""
    return [_mensaje(tipo, grupo) for tipo, grupo in _agrupar(notificaciones)]


def despachar(conn, notificaciones: list[Notification], telegram: TelegramClient | None) -> str:
    """Envía las notificaciones agrupadas y marca su `telegram_estado`. No hace commit.

    - Sin cliente: marca `omitido` las `pendiente` y devuelve "no configurado". Las que
      ya estaban en `error` no se tocan: se pueden reintentar cuando haya cliente.
    - Con cliente: un mensaje por tipo; las de cada mensaje enviado quedan `enviado` y las
      de uno que falló quedan `error` (también las que se estaban reintentando). Nunca
      lanza: devuelve "enviado: N notificaciones en M mensajes" o "error: …".
    """
    from notificador import db

    if telegram is None:
        for n in notificaciones:
            if n.telegram_estado == "pendiente":
                db.marcar_notificacion(conn, n.id, "omitido")
        return "no configurado"

    enviadas = 0
    mensajes = 0
    errores: list[str] = []
    for tipo, grupo in _agrupar(notificaciones):
        try:
            telegram.enviar(_mensaje(tipo, grupo))
        except Exception as exc:  # noqa: BLE001 - el despacho nunca corta la corrida
            texto = str(exc) if isinstance(exc, TelegramError) else f"{type(exc).__name__}: {exc}"
            texto = ocultar_secretos(
                texto, getattr(telegram, "token", None), getattr(telegram, "chat_id", None)
            )
            errores.append(texto)
            for n in grupo:
                db.marcar_notificacion(conn, n.id, "error")
            continue
        mensajes += 1
        enviadas += len(grupo)
        for n in grupo:
            db.marcar_notificacion(conn, n.id, "enviado")

    if errores:
        return (
            f"error: {errores[0]} (enviadas {enviadas} de {len(notificaciones)} notificaciones)"
        )
    return f"enviado: {enviadas} notificaciones en {mensajes} mensajes"
