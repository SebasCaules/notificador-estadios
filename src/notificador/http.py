"""Cliente HTTP respetuoso: implementa el protocolo `sources.base.Http`.

- User-Agent de `Settings` en todos los pedidos y redirecciones seguidas.
- Pausa mínima entre pedidos al mismo host: `http_delay_s`, o el `Crawl-delay`
  del robots.txt del host si es mayor.
- Reintentos con espera exponencial ante timeout, error de red, 429 y 5xx.
- robots.txt: se baja una vez por host y se evalúa con `urllib.robotparser`.
- Caché en disco por URL (sha256) con TTL en minutos.

Nada de `urllib.request`: el TLS de este Python falla; todo pasa por httpx.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from notificador.config import Settings, get_settings

ESPERA_BASE_S = 1.0  # primer reintento: 1 s, luego 2 s, 4 s...
RETRY_AFTER_MAX_S = 120.0  # tope para el encabezado Retry-After de un 429/503


class HttpError(Exception):
    """Fallo definitivo de un pedido (tras los reintentos que correspondan)."""

    def __init__(self, mensaje: str, *, url: str, status: int | None = None) -> None:
        super().__init__(mensaje)
        self.url = url
        self.status = status


class RobotsDisallowed(HttpError):
    """El robots.txt del host no permite la URL a nuestro agente."""


def _url_segura(url: str) -> str:
    """Oculta el token de Telegram (`/bot<token>/`) para mensajes de error."""
    return re.sub(r"/bot[^/]+/", "/bot***/", url)


def _host(url: str) -> str:
    return urlsplit(url).netloc.lower()


class _Robots:
    """Reglas de robots.txt de un host. `parser=None` = todo permitido."""

    def __init__(self, parser: RobotFileParser | None, agente: str) -> None:
        self.parser = parser
        self.agente = agente

    def permite(self, url: str) -> bool:
        return self.parser is None or self.parser.can_fetch(self.agente, url)

    def crawl_delay(self) -> float | None:
        if self.parser is None:
            return None
        valor = self.parser.crawl_delay(self.agente)
        return float(valor) if valor is not None else None


class HttpClient:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        usar_cache: bool = True,
        transport: httpx.BaseTransport | None = None,
        dormir: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings or get_settings()
        self.usar_cache = usar_cache
        self.dormir = dormir
        self.requests = 0  # pedidos reales a la red (cada intento cuenta; la caché no)
        self.user_agent = self.settings.http_user_agent
        # Agente para robots.txt: primer token del User-Agent sin versión.
        self.agente_robots = self.user_agent.split()[0].split("/")[0] if self.user_agent else "*"
        self._robots: dict[str, _Robots] = {}
        self._ultimo_pedido: dict[str, float] = {}  # host → time.monotonic() del último
        self._client = httpx.Client(
            headers={"User-Agent": self.user_agent},
            follow_redirects=True,
            timeout=self.settings.http_timeout_s,
            transport=transport,
        )

    # ------------------------------------------------------------- API pública

    def get_text(
        self,
        url: str,
        *,
        ttl_min: int | None = None,
        respetar_robots: bool = True,
        headers: dict[str, str] | None = None,
    ) -> str:
        ttl = self.settings.http_cache_ttl_min if ttl_min is None else ttl_min
        if self.usar_cache:
            texto = self._leer_cache(url, ttl)
            if texto is not None:
                return texto
        if respetar_robots and not self._robots_de(url).permite(url):
            raise RobotsDisallowed(
                f"robots.txt de {_host(url)} no permite {url} al agente {self.agente_robots!r}",
                url=url,
            )
        resp = self._pedir("GET", url, headers=headers)
        texto = resp.text
        self._escribir_cache(url, texto)  # se escribe aunque usar_cache=False
        return texto

    def get_json(
        self,
        url: str,
        *,
        ttl_min: int | None = None,
        respetar_robots: bool = True,
        headers: dict[str, str] | None = None,
    ) -> Any:
        texto = self.get_text(url, ttl_min=ttl_min, respetar_robots=respetar_robots, headers=headers)
        try:
            return json.loads(texto)
        except ValueError as exc:
            self._ruta_cache(url).unlink(missing_ok=True)  # no reusar una respuesta inválida
            raise HttpError(f"JSON inválido en {url}: {exc}", url=url) from exc

    def post_json(self, url: str, payload: dict, *, timeout: float | None = None) -> dict:
        """POST con cuerpo JSON (Telegram): sin caché ni robots.

        Un timeout de lectura no se reintenta (el mensaje pudo haber llegado y se
        duplicaría); sí los errores de conexión, 429 y 5xx.
        """
        resp = self._pedir("POST", url, cuerpo_json=payload, timeout=timeout, reintentar_timeout=False)
        try:
            return resp.json()
        except ValueError as exc:
            raise HttpError(
                f"respuesta no JSON en {_url_segura(url)}", url=_url_segura(url), status=resp.status_code
            ) from exc

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> HttpClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---------------------------------------------------------------- internos

    def _pedir(
        self,
        metodo: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        cuerpo_json: dict | None = None,
        timeout: float | None = None,
        reintentar_timeout: bool = True,
    ) -> httpx.Response:
        """Hace el pedido con pausa por host y reintentos; lanza `HttpError` al fallar."""
        host = _host(url)
        url_msg = _url_segura(url)
        cabeceras = dict(headers or {})
        cabeceras["User-Agent"] = self.user_agent  # siempre el de settings
        intentos = 1 + max(0, self.settings.http_reintentos)
        kwargs: dict[str, Any] = {"headers": cabeceras}
        if cuerpo_json is not None:
            kwargs["json"] = cuerpo_json
        if timeout is not None:
            kwargs["timeout"] = timeout

        for intento in range(intentos):
            ultimo = intento == intentos - 1
            self._esperar_turno(host)
            self.requests += 1
            try:
                resp = self._client.request(metodo, url, **kwargs)
            except httpx.TransportError as exc:
                es_timeout_lectura = isinstance(exc, httpx.TimeoutException) and not isinstance(
                    exc, httpx.ConnectTimeout
                )
                if ultimo or (es_timeout_lectura and not reintentar_timeout):
                    raise HttpError(
                        f"error de red ({type(exc).__name__}) en {url_msg} tras {intento + 1} intento(s)",
                        url=url_msg,
                    ) from exc
                self.dormir(self._espera_reintento(intento, None))
                continue
            finally:
                self._ultimo_pedido[host] = time.monotonic()

            status = resp.status_code
            if status < 400:
                return resp
            if status == 429 or status >= 500:
                if ultimo:
                    raise HttpError(
                        f"HTTP {status} en {url_msg} tras {intento + 1} intento(s)",
                        url=url_msg,
                        status=status,
                    )
                self.dormir(self._espera_reintento(intento, resp))
                continue
            # 4xx distinto de 429: no tiene sentido reintentar.
            if resp.headers.get("cf-mitigated", "").lower() == "challenge":
                # Cloudflare pide un desafío anti-bot a este cliente. No se intenta eludir.
                raise HttpError(
                    f"HTTP {status} en {url_msg}: el sitio exige un desafío anti-bot "
                    "(Cloudflare) y este cliente no lo elude",
                    url=url_msg,
                    status=status,
                )
            raise HttpError(f"HTTP {status} en {url_msg}", url=url_msg, status=status)
        raise AssertionError("inalcanzable")  # pragma: no cover

    def _espera_reintento(self, intento: int, resp: httpx.Response | None) -> float:
        espera = ESPERA_BASE_S * (2**intento)
        if resp is not None:
            retry_after = resp.headers.get("Retry-After", "").strip()
            if retry_after.isdigit():
                espera = max(espera, min(float(retry_after), RETRY_AFTER_MAX_S))
        return espera

    def _pausa_host(self, host: str) -> float:
        pausa = self.settings.http_delay_s
        robots = self._robots.get(host)
        if robots is not None:
            pausa = max(pausa, robots.crawl_delay() or 0.0)
        return pausa

    def _esperar_turno(self, host: str) -> None:
        ultimo = self._ultimo_pedido.get(host)
        if ultimo is None:
            return
        restante = self._pausa_host(host) - (time.monotonic() - ultimo)
        if restante > 0:
            self.dormir(restante)

    def _robots_de(self, url: str) -> _Robots:
        """Baja y parsea el robots.txt del host una sola vez por cliente.

        Inexistente o 4xx → todo permitido. Si no se puede leer (5xx o red, tras
        los reintentos) se lanza `HttpError` y no se guarda: se reintenta luego.
        """
        host = _host(url)
        if host in self._robots:
            return self._robots[host]
        partes = urlsplit(url)
        url_robots = f"{partes.scheme}://{partes.netloc}/robots.txt"
        try:
            resp = self._pedir("GET", url_robots)
            parser = RobotFileParser(url_robots)
            parser.parse(resp.text.splitlines())
            robots = _Robots(parser, self.agente_robots)
        except HttpError as exc:
            if exc.status is not None and 400 <= exc.status < 500:
                robots = _Robots(None, self.agente_robots)
            else:
                raise HttpError(
                    f"no se pudo leer {url_robots} para decidir si se permite {url}: {exc}",
                    url=url,
                    status=exc.status,
                ) from exc
        self._robots[host] = robots
        return robots

    # ------------------------------------------------------------------ caché

    def _ruta_cache(self, url: str) -> Path:
        clave = hashlib.sha256(url.encode("utf-8")).hexdigest()
        return Path(self.settings.http_cache_dir) / f"{clave}.json"

    def _leer_cache(self, url: str, ttl_min: int) -> str | None:
        if ttl_min <= 0:
            return None
        ruta = self._ruta_cache(url)
        try:
            datos = json.loads(ruta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if datos.get("url") != url or not isinstance(datos.get("texto"), str):
            return None
        if time.time() - float(datos.get("guardado", 0)) >= ttl_min * 60:
            return None
        return datos["texto"]

    def _escribir_cache(self, url: str, texto: str) -> None:
        ruta = self._ruta_cache(url)
        ruta.parent.mkdir(parents=True, exist_ok=True)
        tmp = ruta.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"url": url, "guardado": time.time(), "texto": texto}, ensure_ascii=False),
            encoding="utf-8",
        )
        tmp.replace(ruta)
