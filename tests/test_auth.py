from __future__ import annotations

import hashlib
import hmac

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from docker_admin import config
from docker_admin.auth import (
    AuthConfig,
    auth_from_env,
    get_cookie,
    parse_auth_spec,
    render_login_page,
)
from docker_admin.main import create_app

AUTH_ENV_KEYS = ("DOCKPILOT_AUTH", "DOCKPILOT_AUTH_USER", "DOCKPILOT_AUTH_PASSWORD")


@pytest.fixture
def clean_auth_env(monkeypatch):
    for key in AUTH_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


def test_parse_auth_spec():
    assert parse_auth_spec("ana:senha") == ("ana", "senha")
    assert parse_auth_spec("  ana  :se:nha  ") == ("ana", "se:nha")
    for invalid in ("ana", "", ":", ":senha", "ana:", "   :   "):
        with pytest.raises(ValueError):
            parse_auth_spec(invalid)


def test_auth_from_env(clean_auth_env):
    assert auth_from_env({}) is None
    assert auth_from_env({"DOCKPILOT_AUTH": "  "}) is None

    cfg = auth_from_env({"DOCKPILOT_AUTH": "ana:senha"})
    assert cfg is not None and (cfg.user, cfg.password) == ("ana", "senha")

    cfg = auth_from_env({"DOCKPILOT_AUTH_USER": "bia", "DOCKPILOT_AUTH_PASSWORD": "x:y"})
    assert cfg is not None and (cfg.user, cfg.password) == ("bia", "x:y")

    cfg = auth_from_env(
        {
            "DOCKPILOT_AUTH": "ana:senha",
            "DOCKPILOT_AUTH_USER": "bia",
            "DOCKPILOT_AUTH_PASSWORD": "outra",
        }
    )
    assert cfg is not None and cfg.user == "ana"

    with pytest.raises(ValueError):
        auth_from_env({"DOCKPILOT_AUTH_USER": "bia"})
    with pytest.raises(ValueError):
        auth_from_env({"DOCKPILOT_AUTH_PASSWORD": "x"})
    with pytest.raises(ValueError):
        auth_from_env({"DOCKPILOT_AUTH": "sem-dois-pontos"})


def test_token_signature_and_expiry():
    cfg = AuthConfig("ana", "senha", secret=b"k" * 32, ttl=100)
    token = cfg.make_token(now=1000)
    sid, expiry_text, signature = token.split(".")
    assert expiry_text == "1100"
    assert 16 <= len(sid) <= 128
    assert len(signature) == 64
    assert cfg.verify_token(token, now=1000) is True
    assert cfg.verify_token(token, now=1099) is True
    assert cfg.verify_token(token, now=1100) is True
    assert cfg.verify_token(token, now=1101) is False
    assert cfg.verify_token(token, now=1099) is False
    assert sid not in cfg.sessions

    fresh = cfg.make_token(now=1000)
    fsid, fexp, fsig = fresh.split(".")
    assert cfg.verify_token(None) is False
    assert cfg.verify_token("") is False
    assert cfg.verify_token("abc.def") is False
    assert cfg.verify_token("1100.") is False
    assert cfg.verify_token(f"{fsid}.1101.{fsig}", now=1000) is False
    bad_sig = fsig[:-1] + ("0" if fsig[-1] != "0" else "1")
    assert cfg.verify_token(f"{fsid}.{fexp}.{bad_sig}", now=1000) is False
    assert cfg.verify_token(fresh + "x", now=1000) is False
    assert cfg.verify_token(fresh + ".x", now=1000) is False
    assert cfg.verify_token(f"x{fsid}.{fexp}.{fsig}", now=1000) is False
    assert cfg.verify_token(f"a b.{fexp}.{fsig}", now=1000) is False
    assert cfg.verify_token("a" * 24 + ".9999999999999." + fsig, now=1000) is False
    assert cfg.verify_token("x" * 600, now=1000) is False
    assert cfg.verify_token(fresh, now=1000) is True

    unknown = "A" * 32
    payload = f"{unknown}.{fexp}"
    sig = hmac.new(cfg.secret, payload.encode("ascii"), hashlib.sha256).hexdigest()
    assert cfg.verify_token(f"{payload}.{sig}", now=1000) is False

    other = AuthConfig("ana", "senha", secret=b"z" * 32, ttl=100)
    assert other.verify_token(fresh, now=1000) is False
    same_secret = AuthConfig("ana", "senha", secret=cfg.secret, ttl=100)
    assert same_secret.verify_token(fresh, now=1000) is False

    events = []
    cfg2 = AuthConfig("ana", "senha", secret=b"m" * 32, ttl=100)
    cfg2.add_listener(events.append)
    tok2 = cfg2.make_token(now=1000)
    sid2 = cfg2.session_id_from_token(tok2, now=1000)
    assert sid2 is not None
    assert cfg2.revoke_token(tok2) == sid2
    assert events == [sid2]
    assert cfg2.verify_token(tok2, now=1000) is False
    assert cfg2.revoke_session(sid2) is False
    assert events == [sid2]

    assert cfg.check_credentials("ana", "senha") is True
    assert cfg.check_credentials("ana", "errada") is False
    assert cfg.check_credentials("bia", "senha") is False
    assert cfg.check_credentials("", "") is False


def test_get_cookie():
    assert get_cookie(None) is None
    assert get_cookie("") is None
    assert get_cookie("outro=1; dockpilot_session=abc.def; tema=escuro") == "abc.def"
    assert get_cookie("dockpilot_session=com%20espaco") == "com%20espaco"
    assert get_cookie("sem_igual") is None
    assert get_cookie("x=" + "a" * 9000 + "; dockpilot_session=abc.def") is None
    assert get_cookie("dockpilot_session=" + "a" * 600) is None
    assert get_cookie("dockpilot_session=\"abc.def\"") == "abc.def"


def test_login_page_render():
    html = render_login_page()
    assert 'lang="pt-BR"' in html
    assert 'action="/api/auth/login"' in html
    assert 'name="usuario"' in html and 'name="senha"' in html
    assert "<script" not in html.lower()
    assert "<style" not in html.lower() and 'style="' not in html.lower()
    assert '<link rel="stylesheet" href="/static/css/login.css">' in html
    assert "incorretos" not in html
    css = (config.STATIC_DIR / "css" / "login.css").read_text(encoding="utf-8")
    assert "--accent: #e0a458" in css

    error_html = render_login_page(error=True)
    assert "Usuário ou senha incorretos" in error_html
    assert 'role="alert"' in error_html


def _ws_headers(cookie_pair: str | None = None, **extra: str) -> dict[str, str]:
    headers = {"host": "localhost", "origin": "http://localhost"}
    if cookie_pair:
        headers["cookie"] = cookie_pair
    headers.update(extra)
    return headers


def test_routes_require_login_and_redirect(clean_auth_env):
    clean_auth_env.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    assert app.state.auth is not None
    with TestClient(app, base_url="http://localhost") as client:
        resp = client.get("/api/containers", follow_redirects=False)
        assert resp.status_code == 401
        assert resp.json() == {"detail": "Faça login para continuar.", "auth_required": True}
        assert resp.headers["cache-control"] == "no-store"

        for path in ("/api", "/api/auth/status", "/api/docs", "/api/openapi.json"):
            assert client.get(path, follow_redirects=False).status_code == 401, path

        page = client.get("/", follow_redirects=False)
        assert page.status_code == 303
        assert page.headers["location"] == "/login"

        static = client.get("/static/js/app.js", follow_redirects=False)
        assert static.status_code in (303, 401)
        if static.status_code == 303:
            assert static.headers["location"] == "/login"

        css = client.get("/static/css/login.css", follow_redirects=False)
        assert css.status_code == 200
        assert "--accent: #e0a458" in css.text

        favicon = client.get("/favicon.ico", follow_redirects=False)
        assert favicon.status_code == 200

        login = client.get("/login")
        assert login.status_code == 200
        assert "Entrar" in login.text
        csp = login.headers["content-security-policy"]
        assert "script-src 'self'" in csp
        assert "style-src 'self'" in csp
        assert "unsafe-inline" not in csp
        assert "form-action 'self'" in csp
        assert login.headers["cache-control"] == "no-store"
        assert login.headers["x-frame-options"] == "DENY"
        assert login.headers["x-content-type-options"] == "nosniff"

        logout = client.post("/api/auth/logout", follow_redirects=False)
        assert logout.status_code == 401

        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            message = ws.receive()
        assert message == {"type": "websocket.close", "code": 4401}

        for headers in (
            {"host": "localhost"},
            {"host": "localhost", "origin": "https://evil.example"},
            {"host": "evil.example", "origin": "http://evil.example"},
        ):
            with pytest.raises(WebSocketDisconnect) as excinfo:
                with client.websocket_connect(
                    "/api/containers/web/terminal/ws", headers=headers
                ):
                    pass
            assert excinfo.value.code == 1008, headers


def test_login_logout_flow_and_websocket(clean_auth_env):
    clean_auth_env.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        bad = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "errada"},
            follow_redirects=False,
        )
        assert bad.status_code == 303
        assert bad.headers["location"] == "/login?erro=1"
        assert "set-cookie" not in bad.headers
        assert "Usuário ou senha incorretos" in client.get("/login?erro=1").text

        huge = client.post(
            "/api/auth/login",
            content=b"a" * 9000,
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
        assert huge.status_code == 400

        good = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            follow_redirects=False,
        )
        assert good.status_code == 303
        assert good.headers["location"] == "/"
        cookie = good.headers["set-cookie"]
        assert cookie.startswith("dockpilot_session=")
        assert "HttpOnly" in cookie
        assert "Max-Age=43200" in cookie
        assert "Path=/" in cookie
        assert "SameSite=lax" in cookie
        assert "Secure" not in cookie

        again = client.get("/login", follow_redirects=False)
        assert again.status_code == 303
        assert again.headers["location"] == "/"

        status = client.get("/api/auth/status")
        assert status.status_code == 200
        assert status.json() == {"auth_enabled": True, "authenticated": True}

        index = client.get("/")
        assert index.status_code == 200
        assert "DockPilot" in index.text
        assert 'action="/api/auth/logout"' in index.text
        index_csp = index.headers["content-security-policy"]
        assert "script-src 'self'" in index_csp
        assert "style-src 'self'" in index_csp
        assert "style-src-attr 'unsafe-inline'" in index_csp
        assert "connect-src 'self' ws://localhost wss://localhost" in index_csp

        health = client.get("/api/system/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        cookie_pair = cookie.split(";", 1)[0]
        assert app.state.auth.verify_token(cookie_pair.split("=", 1)[1]) is True

        with client.websocket_connect(
            "/api/containers/nome%20invalido/terminal/ws",
            headers=_ws_headers(cookie_pair),
        ) as ws:
            message = ws.receive()
        assert message["type"] == "websocket.send"
        assert b"Nome de container inv" in message["bytes"]

        csrf = client.post(
            "/api/auth/logout",
            headers={"origin": "https://evil.example"},
            follow_redirects=False,
        )
        assert csrf.status_code == 403
        assert client.get("/api/auth/status").json()["authenticated"] is True

        logout = client.post("/api/auth/logout", follow_redirects=False)
        assert logout.status_code == 303
        assert logout.headers["location"] == "/login"
        assert "dockpilot_session=" in logout.headers.get("set-cookie", "")
        assert "Max-Age=0" in logout.headers.get("set-cookie", "")

        after = client.get("/api/auth/status", follow_redirects=False)
        assert after.status_code == 401
        assert app.state.auth.verify_token(cookie_pair.split("=", 1)[1]) is False
        replay = client.get(
            "/api/system/health",
            headers={"cookie": cookie_pair, "host": "localhost"},
            follow_redirects=False,
        )
        assert replay.status_code == 401


def test_secure_cookie_behind_https_proxy(clean_auth_env):
    clean_auth_env.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    with TestClient(app, base_url="http://testserver") as client:
        resp = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            headers={"X-Forwarded-Proto": "https"},
            follow_redirects=False,
        )
    assert resp.status_code == 303
    assert "Secure" in resp.headers["set-cookie"]

    with TestClient(app, base_url="https://testserver") as client:
        resp = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            follow_redirects=False,
        )
    assert resp.status_code == 303
    assert "Secure" in resp.headers["set-cookie"]


def test_auth_disabled_by_default(clean_auth_env):
    app = create_app()
    assert app.state.auth is None
    with TestClient(app) as client:
        assert client.get("/api/system/health").status_code == 200
        assert client.get("/login", follow_redirects=False).status_code == 303
        status = client.get("/api/auth/status")
        assert status.status_code == 200
        assert status.json() == {"auth_enabled": False, "authenticated": False}
        login = client.post(
            "/api/auth/login",
            data={"usuario": "x", "senha": "y"},
            follow_redirects=False,
        )
        assert login.status_code == 303
        assert login.headers["location"] == "/"
