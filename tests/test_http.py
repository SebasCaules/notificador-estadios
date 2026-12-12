"""Tests de `notificador.http.HttpClient` con `httpx.MockTransport` (sin red).

Los robots.txt son los reales capturados el 2026-12-12 en `tests/fixtures/`.
`dormir` es falso: se registran las pausas en vez de esperar.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

import httpx
import pytest
from conftest import leer_fixture

from notificador.config import Settings
from notificador.http import HttpClient, HttpError, RobotsDisallowed

UA = "notificador-estadios/0.1 (prototipo personal; scraping respetuoso)"

Respuesta = httpx.Response | Callable[[httpx.Request], httpx.Response]


class Servidor:
    """Responde según la URL completa; registra cada pedido recibido."""

    def __init__(self, rutas: dict[str, Respuesta | list[Respuesta]]) -> None:
        self.rutas = {k: (v if isinstance(v, list) else [v]) for k, v in rutas.items()}
        self.pedidos: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.pedidos.append(request)
        url = str(request.url)
        if url not in self.rutas:
            return httpx.Response(404, text="no existe")
        cola = self.rutas[url]
        resp = cola.pop(0) if len(cola) > 1 else cola[0]  # la última se repite
        return resp(request) if callable(resp) else resp

    def urls(self) -> list[str]:
        return [str(r.url) for r in self.pedidos]


def _settings(tmp_path: Path, **kw) -> Settings:
    base = {"http_cache_dir": tmp_path / "cache", "http_delay_s": 0.0, "http_reintentos": 3}
    base.update(kw)
    return Settings(_env_file=None, **base)


def _cliente(tmp_path: Path, servidor: Servidor, *, usar_cache: bool = True, **kw):
    pausas: list[float] = []
    cliente = HttpClient(
        _settings(tmp_path, **kw),
        usar_cache=usar_cache,
        transport=httpx.MockTransport(servidor),
        dormir=pausas.append,
    )
    return cliente, pausas


def _ok(texto: str = "hola") -> httpx.Response:
    return httpx.Response(200, text=texto)


def _lanzar(exc_cls: type[Exception]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc_cls("simulado", request=request)

    return handler


# ----------------------------------------------------------------- User-Agent


def test_user_agent_en_todos_los_pedidos_incluido_robots(tmp_path: Path) -> None:
    srv = Servidor({
        "https://ej.com/robots.txt": _ok("User-agent: *\nDisallow:\n"),
        "https://ej.com/a": _ok("A"),
    })
    cliente, _ = _cliente(tmp_path, srv)
    assert cliente.get_text("https://ej.com/a", headers={"User-Agent": "otro", "X-Extra": "1"}) == "A"
    assert srv.urls() == ["https://ej.com/robots.txt", "https://ej.com/a"]
    assert all(r.headers["User-Agent"] == UA for r in srv.pedidos)
    assert srv.pedidos[1].headers["X-Extra"] == "1"  # los headers propios sí pasan


def test_sigue_redirecciones_con_el_mismo_user_agent(tmp_path: Path) -> None:
    srv = Servidor({
        "https://ej.com/viejo": httpx.Response(301, headers={"Location": "https://ej.com/nuevo"}),
        "https://ej.com/nuevo": _ok("destino"),
    })
    cliente, _ = _cliente(tmp_path, srv)
    assert cliente.get_text("https://ej.com/viejo", respetar_robots=False) == "destino"
    assert srv.urls() == ["https://ej.com/viejo", "https://ej.com/nuevo"]
    assert srv.pedidos[1].headers["User-Agent"] == UA


# ------------------------------------------------------------------ reintentos


def test_reintenta_5xx_con_backoff_exponencial(tmp_path: Path) -> None:
    srv = Servidor({"https://ej.com/x": [httpx.Response(503), httpx.Response(502), _ok("al fin")]})
    cliente, pausas = _cliente(tmp_path, srv)
    assert cliente.get_text("https://ej.com/x", respetar_robots=False) == "al fin"
    assert pausas == [1.0, 2.0]
    assert cliente.requests == 3


def test_agota_reintentos_y_lanza_http_error_con_url_y_codigo(tmp_path: Path) -> None:
    srv = Servidor({"https://ej.com/x": httpx.Response(500)})
    cliente, pausas = _cliente(tmp_path, srv, http_reintentos=3)
    with pytest.raises(HttpError) as exc:
        cliente.get_text("https://ej.com/x", respetar_robots=False)
    assert exc.value.status == 500
    assert exc.value.url == "https://ej.com/x"
    assert "500" in str(exc.value) and "https://ej.com/x" in str(exc.value)
    assert len(srv.pedidos) == 4  # 1 intento + 3 reintentos
    assert pausas == [1.0, 2.0, 4.0]


def test_429_se_reintenta_y_respeta_retry_after(tmp_path: Path) -> None:
    srv = Servidor({
        "https://ej.com/x": [httpx.Response(429, headers={"Retry-After": "7"}), _ok("ok")]
    })
    cliente, pausas = _cliente(tmp_path, srv)
    assert cliente.get_text("https://ej.com/x", respetar_robots=False) == "ok"
    assert pausas == [7.0]


@pytest.mark.parametrize("status", [400, 403, 404, 410])
def test_4xx_no_se_reintenta(tmp_path: Path, status: int) -> None:
    srv = Servidor({"https://ej.com/x": httpx.Response(status)})
    cliente, pausas = _cliente(tmp_path, srv)
    with pytest.raises(HttpError) as exc:
        cliente.get_text("https://ej.com/x", respetar_robots=False)
    assert exc.value.status == status
    assert len(srv.pedidos) == 1
    assert pausas == []


@pytest.mark.parametrize("exc_cls", [httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError])
def test_timeout_y_error_de_red_se_reintentan(tmp_path: Path, exc_cls) -> None:
    srv = Servidor({"https://ej.com/x": [_lanzar(exc_cls), _ok("ok")]})
    cliente, pausas = _cliente(tmp_path, srv)
    assert cliente.get_text("https://ej.com/x", respetar_robots=False) == "ok"
    assert pausas == [1.0]
    assert cliente.requests == 2


def test_error_de_red_persistente_lanza_http_error_sin_codigo(tmp_path: Path) -> None:
    srv = Servidor({"https://ej.com/x": _lanzar(httpx.ConnectError)})
    cliente, _ = _cliente(tmp_path, srv, http_reintentos=2)
    with pytest.raises(HttpError, match="error de red") as exc:
        cliente.get_text("https://ej.com/x", respetar_robots=False)
    assert exc.value.status is None
    assert len(srv.pedidos) == 3


def test_sin_reintentos_configurados(tmp_path: Path) -> None:
    srv = Servidor({"https://ej.com/x": httpx.Response(503)})
    cliente, pausas = _cliente(tmp_path, srv, http_reintentos=0)
    with pytest.raises(HttpError):
        cliente.get_text("https://ej.com/x", respetar_robots=False)
    assert len(srv.pedidos) == 1 and pausas == []


# --------------------------------------------------------------------- robots


def test_robots_google_news_real_prohibe_el_rss(tmp_path: Path) -> None:
    url = "https://news.google.com/rss/search?q=%22Foo%20Fighters%22&hl=es-419&gl=AR&ceid=AR:es-419"
    srv = Servidor({
        "https://news.google.com/robots.txt": _ok(leer_fixture("google_news/robots.txt")),
        url: _ok("<rss/>"),
    })
    cliente, _ = _cliente(tmp_path, srv)
    with pytest.raises(RobotsDisallowed) as exc:
        cliente.get_text(url)
    assert isinstance(exc.value, HttpError)
    assert "notificador-estadios" in str(exc.value)
    assert srv.urls() == ["https://news.google.com/robots.txt"]  # la URL no se pidió
    # Exento (noticias.robots = "exento"): no se consulta robots y se pide la URL.
    assert cliente.get_text(url, respetar_robots=False) == "<rss/>"
    assert srv.urls()[-1] == url


def test_robots_daleplay_real_permite_la_agenda_y_prohibe_wp_admin(tmp_path: Path) -> None:
    srv = Servidor({
        "https://daleplay.la/robots.txt": _ok(leer_fixture("daleplay/robots.txt")),
        "https://daleplay.la/live-shows/live/": _ok("agenda"),
        "https://daleplay.la/wp-admin/admin-ajax.php": _ok("ajax"),
    })
    cliente, _ = _cliente(tmp_path, srv)
    assert cliente.get_text("https://daleplay.la/live-shows/live/") == "agenda"
    with pytest.raises(RobotsDisallowed):
        cliente.get_text("https://daleplay.la/wp-admin/options.php")
    # Límite conocido de `urllib.robotparser`: aplica la PRIMERA regla que coincide
    # (no la más larga, como pide RFC 9309). Como `Disallow: /wp-admin/` va antes que
    # `Allow: /wp-admin/admin-ajax.php`, esa URL queda prohibida. Es el lado prudente
    # y ninguna fuente la usa.
    with pytest.raises(RobotsDisallowed):
        cliente.get_text("https://daleplay.la/wp-admin/admin-ajax.php")
    assert "https://daleplay.la/wp-admin/admin-ajax.php" not in srv.urls()
    # robots.txt se bajó una sola vez para el host.
    assert srv.urls().count("https://daleplay.la/robots.txt") == 1


def test_robots_allaccess_real_sin_reglas_para_nosotros(tmp_path: Path) -> None:
    # Solo tiene bloques para bots de Google: nuestro agente queda sin reglas = permitido.
    srv = Servidor({
        "https://www.allaccess.com.ar/robots.txt": _ok(leer_fixture("allaccess/robots.txt")),
        "https://www.allaccess.com.ar/venue/estadio-river": _ok("venue"),
    })
    cliente, pausas = _cliente(tmp_path, srv, http_delay_s=1.5)
    assert cliente.get_text("https://www.allaccess.com.ar/venue/estadio-river") == "venue"
    assert pausas == [pytest.approx(1.5, abs=0.2)]  # sin Crawl-delay: la pausa de settings


def test_robots_regla_para_nuestro_agente(tmp_path: Path) -> None:
    robots = "User-agent: notificador-estadios\nDisallow: /privado/\n\nUser-agent: *\nDisallow: /\n"
    srv = Servidor({
        "https://ej.com/robots.txt": _ok(robots),
        "https://ej.com/publico": _ok("p"),
    })
    cliente, _ = _cliente(tmp_path, srv)
    assert cliente.get_text("https://ej.com/publico") == "p"
    with pytest.raises(RobotsDisallowed):
        cliente.get_text("https://ej.com/privado/x")


@pytest.mark.parametrize("status", [404, 403, 410])
def test_robots_inexistente_o_4xx_permite_todo(tmp_path: Path, status: int) -> None:
    srv = Servidor({
        "https://ej.com/robots.txt": httpx.Response(status),
        "https://ej.com/a": _ok("A"),
        "https://ej.com/b": _ok("B"),
    })
    cliente, _ = _cliente(tmp_path, srv)
    assert cliente.get_text("https://ej.com/a") == "A"
    assert cliente.get_text("https://ej.com/b") == "B"
    assert srv.urls() == ["https://ej.com/robots.txt", "https://ej.com/a", "https://ej.com/b"]


def test_robots_ilegible_por_5xx_lanza_http_error_y_se_reintenta_luego(tmp_path: Path) -> None:
    srv = Servidor({
        "https://ej.com/robots.txt": [httpx.Response(503), httpx.Response(503), _ok("")],
        "https://ej.com/a": _ok("A"),
    })
    cliente, _ = _cliente(tmp_path, srv, http_reintentos=1)
    with pytest.raises(HttpError, match="robots.txt") as exc:
        cliente.get_text("https://ej.com/a")
    assert not isinstance(exc.value, RobotsDisallowed)
    assert "https://ej.com/a" not in srv.urls()
    # No quedó guardado como "permitido" ni "prohibido": la próxima vez se vuelve a leer.
    assert cliente.get_text("https://ej.com/a") == "A"


def test_robots_por_host_independiente(tmp_path: Path) -> None:
    srv = Servidor({
        "https://news.google.com/robots.txt": _ok(leer_fixture("google_news/robots.txt")),
        "https://daleplay.la/robots.txt": _ok(leer_fixture("daleplay/robots.txt")),
        "https://daleplay.la/live-shows/live/": _ok("agenda"),
    })
    cliente, _ = _cliente(tmp_path, srv)
    with pytest.raises(RobotsDisallowed):
        cliente.get_text("https://news.google.com/rss/search?q=x")
    assert cliente.get_text("https://daleplay.la/live-shows/live/") == "agenda"


# ---------------------------------------------------------- pausas por host


def test_crawl_delay_de_daleplay_manda_sobre_el_delay_de_settings(tmp_path: Path) -> None:
    srv = Servidor({
        "https://daleplay.la/robots.txt": _ok(leer_fixture("daleplay/robots.txt")),
        "https://daleplay.la/live-shows/live/": _ok("agenda"),
    })
    cliente, pausas = _cliente(tmp_path, srv, http_delay_s=1.5)
    cliente.get_text("https://daleplay.la/live-shows/live/")
    # El robots.txt cuenta como pedido al host: antes de la agenda se esperan 10 s.
    assert pausas == [pytest.approx(10.0, abs=0.2)]
    cliente.get_text("https://daleplay.la/live-shows/live/", ttl_min=0)
    assert len(pausas) == 2 and pausas[1] == pytest.approx(10.0, abs=0.2)


def test_delay_de_settings_si_es_mayor_que_crawl_delay(tmp_path: Path) -> None:
    srv = Servidor({
        "https://ej.com/robots.txt": _ok("User-agent: *\nCrawl-delay: 2\n"),
        "https://ej.com/a": _ok("A"),
    })
    cliente, pausas = _cliente(tmp_path, srv, http_delay_s=5.0)
    cliente.get_text("https://ej.com/a")
    assert pausas == [pytest.approx(5.0, abs=0.2)]


def test_sin_pausa_entre_hosts_distintos_ni_en_el_primer_pedido(tmp_path: Path) -> None:
    srv = Servidor({"https://a.com/x": _ok("a"), "https://b.com/x": _ok("b")})
    cliente, pausas = _cliente(tmp_path, srv, http_delay_s=1.5)
    cliente.get_text("https://a.com/x", respetar_robots=False)
    cliente.get_text("https://b.com/x", respetar_robots=False)
    assert pausas == []
    cliente.get_text("https://a.com/x", respetar_robots=False, ttl_min=0)
    assert pausas == [pytest.approx(1.5, abs=0.2)]


def test_pausa_descuenta_el_tiempo_ya_transcurrido(tmp_path: Path) -> None:
    srv = Servidor({"https://a.com/x": _ok("a")})
    cliente, pausas = _cliente(tmp_path, srv, http_delay_s=0.05)
    cliente.get_text("https://a.com/x", respetar_robots=False)
    time.sleep(0.1)
    cliente.get_text("https://a.com/x", respetar_robots=False, ttl_min=0)
    assert pausas == []


# ---------------------------------------------------------------------- caché


def test_cache_evita_el_segundo_pedido_y_no_cuenta_requests(tmp_path: Path) -> None:
    srv = Servidor({"https://ej.com/x": [_ok("v1"), _ok("v2")]})
    cliente, _ = _cliente(tmp_path, srv)
    assert cliente.get_text("https://ej.com/x", respetar_robots=False) == "v1"
    assert cliente.get_text("https://ej.com/x", respetar_robots=False) == "v1"
    assert cliente.requests == 1
    # Persiste en disco: otro cliente con la misma carpeta también la usa.
    otro, _ = _cliente(tmp_path, srv)
    assert otro.get_text("https://ej.com/x", respetar_robots=False) == "v1"
    assert otro.requests == 0


def test_cache_clave_es_sha256_de_la_url(tmp_path: Path) -> None:
    import hashlib

    srv = Servidor({"https://ej.com/x?a=1": _ok("q1"), "https://ej.com/x?a=2": _ok("q2")})
    cliente, _ = _cliente(tmp_path, srv)
    cliente.get_text("https://ej.com/x?a=1", respetar_robots=False)
    cliente.get_text("https://ej.com/x?a=2", respetar_robots=False)
    archivos = sorted(p.stem for p in (tmp_path / "cache").iterdir())
    esperados = sorted(
        hashlib.sha256(u.encode()).hexdigest() for u in ["https://ej.com/x?a=1", "https://ej.com/x?a=2"]
    )
    assert archivos == esperados


def test_cache_vencida_se_vuelve_a_pedir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    srv = Servidor({"https://ej.com/x": [_ok("v1"), _ok("v2")]})
    cliente, _ = _cliente(tmp_path, srv, http_cache_ttl_min=10)
    reloj = [1_000_000.0]
    monkeypatch.setattr("notificador.http.time.time", lambda: reloj[0])
    assert cliente.get_text("https://ej.com/x", respetar_robots=False) == "v1"
    reloj[0] += 9 * 60
    assert cliente.get_text("https://ej.com/x", respetar_robots=False) == "v1"
    reloj[0] += 2 * 60  # 11 min > TTL de settings
    assert cliente.get_text("https://ej.com/x", respetar_robots=False) == "v2"
    assert cliente.requests == 2


def test_ttl_min_por_llamada_pisa_el_de_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    srv = Servidor({"https://ej.com/x": [_ok("v1"), _ok("v2")]})
    cliente, _ = _cliente(tmp_path, srv, http_cache_ttl_min=180)
    reloj = [1_000_000.0]
    monkeypatch.setattr("notificador.http.time.time", lambda: reloj[0])
    cliente.get_text("https://ej.com/x", respetar_robots=False)
    reloj[0] += 6 * 60
    assert cliente.get_text("https://ej.com/x", respetar_robots=False, ttl_min=5) == "v2"
    assert cliente.get_text("https://ej.com/x", respetar_robots=False, ttl_min=0) == "v2"
    assert cliente.requests == 3  # ttl_min=0 nunca lee la caché


def test_usar_cache_false_ignora_al_leer_pero_escribe(tmp_path: Path) -> None:
    srv = Servidor({"https://ej.com/x": [_ok("v1"), _ok("v2"), _ok("v3")]})
    sin_cache, _ = _cliente(tmp_path, srv, usar_cache=False)
    assert sin_cache.get_text("https://ej.com/x", respetar_robots=False) == "v1"
    assert sin_cache.get_text("https://ej.com/x", respetar_robots=False) == "v2"
    con_cache, _ = _cliente(tmp_path, srv)
    assert con_cache.get_text("https://ej.com/x", respetar_robots=False) == "v2"
    assert con_cache.requests == 0


def test_errores_no_se_guardan_en_cache(tmp_path: Path) -> None:
    srv = Servidor({"https://ej.com/x": [httpx.Response(404), _ok("ahora sí")]})
    cliente, _ = _cliente(tmp_path, srv)
    with pytest.raises(HttpError):
        cliente.get_text("https://ej.com/x", respetar_robots=False)
    assert cliente.get_text("https://ej.com/x", respetar_robots=False) == "ahora sí"


def test_cache_corrupta_se_ignora(tmp_path: Path) -> None:
    srv = Servidor({"https://ej.com/x": [_ok("v1"), _ok("v2")]})
    cliente, _ = _cliente(tmp_path, srv)
    cliente.get_text("https://ej.com/x", respetar_robots=False)
    (archivo,) = (tmp_path / "cache").iterdir()
    archivo.write_text("{no es json", encoding="utf-8")
    assert cliente.get_text("https://ej.com/x", respetar_robots=False) == "v2"


def test_cache_no_consulta_robots(tmp_path: Path) -> None:
    srv = Servidor({
        "https://ej.com/robots.txt": _ok("User-agent: *\nDisallow:\n"),
        "https://ej.com/a": _ok("A"),
    })
    cliente, _ = _cliente(tmp_path, srv)
    cliente.get_text("https://ej.com/a")
    otro, _ = _cliente(tmp_path, srv)
    assert otro.get_text("https://ej.com/a") == "A"
    assert srv.urls().count("https://ej.com/robots.txt") == 1


# ------------------------------------------------------------------ get_json


def test_get_json(tmp_path: Path) -> None:
    srv = Servidor({"https://api.ej.com/d": httpx.Response(200, json={"a": [1, 2], "ñ": "sí"})})
    cliente, _ = _cliente(tmp_path, srv)
    assert cliente.get_json("https://api.ej.com/d", respetar_robots=False) == {"a": [1, 2], "ñ": "sí"}
    assert cliente.get_json("https://api.ej.com/d", respetar_robots=False)["ñ"] == "sí"  # desde caché
    assert cliente.requests == 1


def test_get_json_invalido_lanza_http_error_y_no_queda_en_cache(tmp_path: Path) -> None:
    srv = Servidor({"https://api.ej.com/d": [_ok("<html>"), httpx.Response(200, json=[1])]})
    cliente, _ = _cliente(tmp_path, srv)
    with pytest.raises(HttpError, match="JSON inválido"):
        cliente.get_json("https://api.ej.com/d", respetar_robots=False)
    assert cliente.get_json("https://api.ej.com/d", respetar_robots=False) == [1]


def test_get_json_respeta_robots(tmp_path: Path) -> None:
    srv = Servidor({"https://news.google.com/robots.txt": _ok(leer_fixture("google_news/robots.txt"))})
    cliente, _ = _cliente(tmp_path, srv)
    with pytest.raises(RobotsDisallowed):
        cliente.get_json("https://news.google.com/rss/search?q=x")


# ----------------------------------------------------------------- post_json


TG = "https://api.telegram.org/bot123:SECRETO/sendMessage"


def test_post_json_sin_cache_ni_robots(tmp_path: Path) -> None:
    srv = Servidor({TG: httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})})
    cliente, _ = _cliente(tmp_path, srv)
    payload = {"chat_id": "42", "text": "hola", "disable_web_page_preview": True}
    assert cliente.post_json(TG, payload)["ok"] is True
    assert cliente.post_json(TG, payload)["ok"] is True
    assert srv.urls() == [TG, TG]  # sin robots.txt y sin caché
    pedido = srv.pedidos[0]
    assert pedido.method == "POST"
    assert pedido.headers["User-Agent"] == UA
    assert json.loads(pedido.content) == payload
    assert not (tmp_path / "cache").exists()


def test_post_json_error_no_expone_el_token(tmp_path: Path) -> None:
    srv = Servidor({TG: httpx.Response(401, json={"ok": False, "description": "Unauthorized"})})
    cliente, _ = _cliente(tmp_path, srv)
    with pytest.raises(HttpError) as exc:
        cliente.post_json(TG, {"chat_id": "1", "text": "x"})
    assert exc.value.status == 401
    assert "SECRETO" not in str(exc.value) and "SECRETO" not in exc.value.url
    assert "bot***" in str(exc.value)
    assert len(srv.pedidos) == 1


def test_post_json_reintenta_429_y_5xx(tmp_path: Path) -> None:
    srv = Servidor({TG: [httpx.Response(429), httpx.Response(502), httpx.Response(200, json={"ok": True})]})
    cliente, pausas = _cliente(tmp_path, srv)
    assert cliente.post_json(TG, {"chat_id": "1", "text": "x"}) == {"ok": True}
    assert pausas == [1.0, 2.0]


def test_post_json_no_reintenta_timeout_de_lectura(tmp_path: Path) -> None:
    # El mensaje pudo haber llegado: reintentar lo duplicaría.
    srv = Servidor({TG: [_lanzar(httpx.ReadTimeout), httpx.Response(200, json={"ok": True})]})
    cliente, _ = _cliente(tmp_path, srv)
    with pytest.raises(HttpError) as exc:
        cliente.post_json(TG, {"chat_id": "1", "text": "x"}, timeout=5)
    assert "SECRETO" not in str(exc.value)
    assert len(srv.pedidos) == 1


# ------------------------------------------------------------ ciclo de vida


def test_context_manager_cierra_el_cliente(tmp_path: Path) -> None:
    srv = Servidor({"https://ej.com/x": _ok("x")})
    with HttpClient(_settings(tmp_path), transport=httpx.MockTransport(srv), dormir=lambda s: None) as c:
        assert c.get_text("https://ej.com/x", respetar_robots=False) == "x"
    assert c._client.is_closed


def test_settings_por_defecto_si_no_se_pasan(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)  # sin .env del usuario
    monkeypatch.setenv("HTTP_USER_AGENT", "otro-agente/2.0 (x)")
    monkeypatch.setenv("HTTP_CACHE_DIR", str(tmp_path / "c"))
    c = HttpClient(transport=httpx.MockTransport(Servidor({})))
    assert c.user_agent == "otro-agente/2.0 (x)"
    assert c.agente_robots == "otro-agente"
    c.close()


def test_agente_robots_es_el_primer_token_del_user_agent(tmp_path: Path) -> None:
    c = HttpClient(_settings(tmp_path), transport=httpx.MockTransport(Servidor({})))
    assert c.agente_robots == "notificador-estadios"
    c.close()
