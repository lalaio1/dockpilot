from __future__ import annotations

import json
import logging
import re

import pytest
from fastapi.testclient import TestClient

from docker_admin import config
from docker_admin.api import system
from docker_admin.auth import (
    LoginRateLimiter,
    client_key,
    is_allowed_websocket_host,
    is_allowed_websocket_origin,
    parse_host_header,
    request_origin_allowed,
)
from docker_admin.docker_client import DockerError
from docker_admin.main import MAX_REQUEST_BODY, create_app
from docker_admin.store import SettingsStore

AUTH_ENV_KEYS = ("DOCKPILOT_AUTH", "DOCKPILOT_AUTH_USER", "DOCKPILOT_AUTH_PASSWORD")


@pytest.fixture
def clean_auth_env(monkeypatch):
    for key in AUTH_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    store = SettingsStore(tmp_path / "settings.json")
    monkeypatch.setattr(system, "settings_store", store)
    return store


@pytest.fixture
def isolated_audit(tmp_path, monkeypatch):
    audit_path = tmp_path / "audit.jsonl"
    store = SettingsStore(tmp_path / "settings.json")
    monkeypatch.setattr(system, "settings_store", store)
    monkeypatch.setattr(config, "AUDIT_FILE", audit_path)
    return audit_path


def test_security_headers_and_hsts_only_under_https(clean_auth_env):
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        resp = client.get("/")
        assert resp.status_code == 200
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["referrer-policy"] == "same-origin"
        assert resp.headers["x-frame-options"] == "DENY"
        policy = resp.headers["permissions-policy"]
        for feature in (
            "camera=()",
            "microphone=()",
            "geolocation=()",
            "payment=()",
            "usb=()",
            "browsing-topics=()",
        ):
            assert feature in policy
        assert "strict-transport-security" not in resp.headers
        csp = resp.headers["content-security-policy"]
        assert "default-src 'self'" in csp
        assert "script-src 'self'" in csp
        assert "style-src 'self'" in csp
        assert "style-src-attr 'unsafe-inline'" in csp
        assert "connect-src 'self' ws://localhost wss://localhost" in csp
        nonce_match = re.search(r"style-src 'self' 'nonce-([A-Za-z0-9_-]+)'", csp)
        assert nonce_match, csp
        assert f'<meta name="csp-nonce" content="{nonce_match.group(1)}">' in resp.text
        assert "object-src 'none'" in csp
        assert "frame-src 'none'" in csp
        assert "worker-src 'none'" in csp
        assert "frame-ancestors 'none'" in csp
        assert "base-uri 'self'" in csp
        assert "form-action 'self'" in csp

        proxied = client.get("/", headers={"x-forwarded-proto": "https"})
        assert proxied.headers["strict-transport-security"] == (
            "max-age=31536000; includeSubDomains"
        )
        api = client.get("/api/system/health")
        assert api.status_code == 200
        assert api.headers["cache-control"] == "no-store"
        assert api.headers["x-content-type-options"] == "nosniff"
        assert "camera=()" in api.headers["permissions-policy"]

    with TestClient(app, base_url="https://localhost") as https_client:
        secure = https_client.get("/")
        assert secure.status_code == 200
        assert secure.headers["strict-transport-security"] == (
            "max-age=31536000; includeSubDomains"
        )


def test_login_csp_and_public_stylesheet(clean_auth_env):
    clean_auth_env.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        login = client.get("/login")
        assert login.status_code == 200
        assert '<link rel="stylesheet" href="/static/css/login.css">' in login.text
        assert "<style" not in login.text.lower()
        assert 'style="' not in login.text.lower()
        csp = login.headers["content-security-policy"]
        assert "style-src 'self'" in csp
        assert "unsafe-inline" not in csp
        assert "script-src 'self'" in csp
        assert "form-action 'self'" in csp
        assert login.headers["cache-control"] == "no-store"

        css = client.get("/static/css/login.css")
        assert css.status_code == 200
        assert "--accent: #e0a458" in css.text

        assert client.get("/api/docs", follow_redirects=False).status_code == 401

        good = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            headers={"x-forwarded-proto": "https"},
            follow_redirects=False,
        )
        assert good.status_code == 303
        set_cookie = good.headers["set-cookie"]
        assert "Secure" in set_cookie
        assert "Max-Age=43200" in set_cookie
        assert good.headers["strict-transport-security"].startswith("max-age=")


def test_docs_csp_and_self_hosted_assets(clean_auth_env):
    app = create_app()
    with TestClient(app) as client:
        docs = client.get("/api/docs")
        assert docs.status_code == 200
        html = docs.text
        assert "/static/vendor/swagger/swagger-ui.css" in html
        assert "/static/vendor/swagger/swagger-ui-bundle.js" in html
        assert "/static/vendor/swagger/swagger-ui-standalone-preset.js" in html
        assert "/static/js/docs.js" in html
        low = html.lower()
        for external in ("cdn.", "unpkg.com", "jsdelivr", "cdnjs", "http://", "https://"):
            assert external not in low, external
        csp = docs.headers["content-security-policy"]
        assert "script-src 'self'" in csp
        assert "style-src 'self' 'unsafe-inline'" in csp
        assert "object-src 'none'" in csp
        assert docs.headers["cache-control"] == "no-store"

        for path in (
            "/static/vendor/swagger/swagger-ui.css",
            "/static/vendor/swagger/swagger-ui-bundle.js",
            "/static/vendor/swagger/swagger-ui-standalone-preset.js",
            "/static/js/docs.js",
        ):
            asset = client.get(path)
            assert asset.status_code == 200, path
            assert len(asset.content) > 100, path


def test_csrf_blocks_cross_origin_mutations(clean_auth_env, isolated_settings):
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        payload = client.get("/api/system/settings").json()
        ok = client.put(
            "/api/system/settings",
            json=payload,
            headers={"host": "localhost", "origin": "http://localhost"},
        )
        assert ok.status_code == 200

        blocked_headers = (
            {"host": "localhost", "origin": "https://evil.example"},
            {"host": "localhost", "origin": "null"},
            {"host": "localhost", "origin": "http://localhost.evil.example"},
            {"host": "localhost", "origin": "http://localhost:9999"},
            {"host": "localhost", "referer": "https://evil.example/pagina"},
            {"host": "localhost:8765", "origin": "http://localhost:9999"},
        )
        for headers in blocked_headers:
            resp = client.put("/api/system/settings", json=payload, headers=headers)
            assert resp.status_code == 403, headers
            assert "Origem" in resp.json()["detail"]

        ref_ok = client.put(
            "/api/system/settings",
            json=payload,
            headers={"host": "localhost", "referer": "http://localhost/index.html"},
        )
        assert ref_ok.status_code == 200
        port_ok = client.put(
            "/api/system/settings",
            json=payload,
            headers={"host": "localhost:8765", "origin": "http://localhost:8765"},
        )
        assert port_ok.status_code == 200
        no_origin = client.put("/api/system/settings", json=payload)
        assert no_origin.status_code == 200

        get_cross = client.get(
            "/api/system/health", headers={"host": "localhost", "origin": "https://evil.example"}
        )
        assert get_cross.status_code == 200

        del_cross = client.delete(
            "/api/containers/app", headers={"host": "localhost", "origin": "https://evil.example"}
        )
        assert del_cross.status_code == 403


def test_unhandled_error_returns_generic_message_with_error_id(clean_auth_env, caplog):
    app = create_app()

    @app.get("/api/_boom")
    def _boom():
        raise RuntimeError("segredo-interno-123")

    caplog.set_level(logging.ERROR, logger="dockpilot")
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.get("/api/_boom")

    assert resp.status_code == 500
    body = resp.json()
    assert body["detail"] == "Erro interno inesperado."
    assert re.fullmatch(r"[0-9a-f]{16}", body["error_id"])
    assert "segredo-interno-123" not in resp.text
    assert "Traceback" not in resp.text
    assert "Consulte os logs" in body["hint"]
    assert body["error_id"] in caplog.text
    assert "segredo-interno-123" in caplog.text


def test_docker_error_hides_details_unless_debug(clean_auth_env, monkeypatch, caplog):
    monkeypatch.delenv("DOCKPILOT_DEBUG_ERRORS", raising=False)
    app = create_app()

    @app.get("/api/_docker_fail")
    def _fail():
        raise DockerError(
            "Falha pública",
            status_code=409,
            hint="Dica pública",
            details="detalhe-interno-xyz",
        )

    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.get("/api/_docker_fail")
        assert resp.status_code == 409
        assert resp.json() == {"detail": "Falha pública", "hint": "Dica pública"}
        assert "detalhe-interno-xyz" not in resp.text
        assert "detalhe-interno-xyz" in caplog.text

        monkeypatch.setenv("DOCKPILOT_DEBUG_ERRORS", "1")
        debug_resp = client.get("/api/_docker_fail")
        assert debug_resp.status_code == 409
        body = debug_resp.json()
        assert body["docker_error"] == "detalhe-interno-xyz"


def test_body_limit_declared_and_chunked(clean_auth_env, isolated_settings):
    app = create_app()
    with TestClient(app) as client:
        too_big = b"a" * (MAX_REQUEST_BODY + 1)
        declared = client.put(
            "/api/system/settings",
            content=too_big,
            headers={"content-type": "application/json"},
        )
        assert declared.status_code == 413
        assert "muito grande" in declared.json()["detail"]

        def chunks():
            for _ in range(18):
                yield b"a" * 65536

        chunked = client.put(
            "/api/system/settings",
            content=chunks(),
            headers={"content-type": "application/json"},
        )
        assert chunked.status_code == 413
        assert chunked.request.headers.get("transfer-encoding") == "chunked"

        assert client.get("/api/system/health").status_code == 200


def test_login_body_limit_enforced_even_chunked(clean_auth_env, caplog):
    clean_auth_env.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        def chunks():
            yield b"a" * 5000
            yield b"b" * 5000

        chunked = client.post(
            "/api/auth/login",
            content=chunks(),
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
        assert chunked.status_code == 400
        assert chunked.json()["detail"] == "Requisição inválida."

        for _ in range(2):
            huge = client.post(
                "/api/auth/login",
                content=b"a" * 9000,
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
            assert huge.status_code == 400
        assert "Tentativa de login falhou" not in caplog.text
        good = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            follow_redirects=False,
        )
        assert good.status_code == 303
        assert good.headers["location"] == "/"
        assert "dockpilot_session=" in good.headers["set-cookie"]


def test_login_invalid_body_requests_are_rate_limited_and_audit_deduplicated(
    clean_auth_env, isolated_audit
):
    clean_auth_env.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        for _ in range(5):
            invalid = client.post(
                "/api/auth/login",
                content=b"a" * 9000,
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
            assert invalid.status_code == 400
            assert invalid.json()["detail"] == "Requisição inválida."

        blocked = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            follow_redirects=False,
        )
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) >= 1
        assert "set-cookie" not in blocked.headers

    entries = [
        json.loads(line)
        for line in isolated_audit.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [(entry["action"], entry["reason"]) for entry in entries] == [
        ("auth.login.failed", "invalid_request"),
        ("auth.login.blocked", "rate_limited"),
    ]
    assert entries[0]["status"] == 400
    assert entries[1]["status"] == 429


def test_login_invalid_chunked_body_counts_toward_rate_limit(clean_auth_env, isolated_audit):
    clean_auth_env.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        def chunks():
            yield b"a" * 5000
            yield b"b" * 5000

        for _ in range(5):
            invalid = client.post(
                "/api/auth/login",
                content=chunks(),
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
            assert invalid.status_code == 400
        blocked = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            follow_redirects=False,
        )
        assert blocked.status_code == 429
    assert len(app.state.login_limiter._global) >= 5


def test_login_rate_limit_is_reset_after_success_with_single_invalid_body(clean_auth_env, isolated_audit):
    clean_auth_env.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        invalid = client.post(
            "/api/auth/login",
            content=b"a" * 9000,
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
        assert invalid.status_code == 400
        good = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            follow_redirects=False,
        )
        assert good.status_code == 303
        assert "dockpilot_session=" in good.headers["set-cookie"]
    assert app.state.login_limiter._failures == {}


def test_login_rate_limit_returns_429_with_retry_after(clean_auth_env, caplog):
    clean_auth_env.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    caplog.set_level(logging.WARNING, logger="dockpilot")
    with TestClient(app, base_url="http://localhost") as client:
        for index in range(5):
            failed = client.post(
                "/api/auth/login",
                data={"usuario": "ana", "senha": f"errada-{index}"},
                follow_redirects=False,
            )
            assert failed.status_code == 303
            assert failed.headers["location"] == "/login?erro=1"
            assert "set-cookie" not in failed.headers

        blocked = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            follow_redirects=False,
        )
        assert blocked.status_code == 429
        retry_after = int(blocked.headers["retry-after"])
        assert 1 <= retry_after <= 300
        assert "Muitas tentativas" in blocked.json()["detail"]
        assert "set-cookie" not in blocked.headers
        assert "Tentativa de login falhou" in caplog.text
        assert "Login bloqueado" in caplog.text

        assert client.get("/login").status_code == 200


def test_login_rate_limiter_window_and_global_limit():
    limiter = LoginRateLimiter(max_attempts=2, window=300, global_max_attempts=100)
    assert limiter.is_blocked("a", now=0) == (False, 0)
    limiter.record_failure("a", now=0)
    limiter.record_failure("a", now=10)
    blocked, wait = limiter.is_blocked("a", now=20)
    assert blocked is True and wait == 280
    assert limiter.is_blocked("a", now=305) == (False, 0)
    assert limiter.is_blocked("a", now=311) == (False, 0)
    assert limiter.is_blocked("b", now=20) == (False, 0)

    limiter.record_failure("a", now=400)
    limiter.record_failure("a", now=401)
    assert limiter.is_blocked("a", now=402)[0] is True
    limiter.reset("a")
    assert limiter.is_blocked("a", now=402)[0] is False

    global_limiter = LoginRateLimiter(max_attempts=5, window=300, global_max_attempts=3)
    for key in ("a", "b", "c"):
        global_limiter.record_failure(key, now=0)
    blocked, wait = global_limiter.is_blocked("nova-chave", now=10)
    assert blocked is True and wait == 290
    assert global_limiter.is_blocked("nova-chave", now=301) == (False, 0)


def test_login_rate_limiter_bounds_distinct_keys_and_prunes_expired():
    limiter = LoginRateLimiter(
        max_attempts=2,
        window=300,
        global_max_attempts=100,
        max_keys=16,
        sweep_interval=4,
    )
    for index in range(1000):
        limiter.record_failure(f"k{index}", now=0)
    assert len(limiter._failures) <= 16

    for index in range(4):
        limiter.record_failure(f"novo{index}", now=1000)
    assert len(limiter._failures) == 4
    assert all(key.startswith("novo") for key in limiter._failures)


def test_login_rate_limiter_keeps_active_key_block_semantics_after_eviction():
    limiter = LoginRateLimiter(
        max_attempts=2,
        window=300,
        global_max_attempts=100,
        max_keys=2,
        sweep_interval=256,
    )
    limiter.record_failure("a", now=0)
    limiter.record_failure("a", now=1)
    limiter.record_failure("b", now=2)
    limiter.record_failure("b", now=3)
    assert limiter.is_blocked("b", now=4)[0] is True

    limiter.record_failure("c", now=5)
    assert set(limiter._failures) == {"b", "c"}
    assert limiter.is_blocked("a", now=6) == (False, 0)
    blocked, wait = limiter.is_blocked("b", now=6)
    assert blocked is True
    assert wait > 0


def test_login_rate_limiter_expired_entries_are_swept_periodically():
    limiter = LoginRateLimiter(
        max_attempts=1,
        window=10,
        global_max_attempts=100,
        max_keys=64,
        sweep_interval=2,
    )
    limiter.record_failure("old-a", now=0)
    limiter.record_failure("old-b", now=0)
    assert set(limiter._failures) == {"old-a", "old-b"}

    limiter.record_failure("new-a", now=100)
    assert "new-a" in limiter._failures
    limiter.retry_after("sonda", now=100)
    assert set(limiter._failures) == {"new-a"}


def test_client_key_only_trusts_cf_header_from_loopback(clean_auth_env):
    assert client_key("127.0.0.1", "203.0.113.7") == "203.0.113.7"
    assert client_key("::1", "2001:db8::1") == "2001:db8::1"
    assert client_key("localhost", "203.0.113.7") == "203.0.113.7"
    assert client_key("::ffff:127.0.0.1", "203.0.113.7") == "203.0.113.7"
    assert client_key("10.0.0.5", "203.0.113.7") == "10.0.0.5"
    assert client_key("203.0.113.9", "203.0.113.7") == "203.0.113.9"
    assert client_key("127.0.0.1", "nao-e-ip") == "127.0.0.1"
    assert client_key("127.0.0.1", "") == "127.0.0.1"
    assert client_key(None, "1.2.3.4") == "desconhecido"
    assert len(client_key("x" * 500, None)) == 128


def test_host_header_and_websocket_allowlist_helpers(clean_auth_env):
    assert parse_host_header("LocalHost:8765") == ("localhost", 8765)
    assert parse_host_header("[::1]:8765") == ("::1", 8765)
    assert parse_host_header("[::1]") == ("::1", None)
    assert parse_host_header("::1") == ("::1", None)
    for bad in (
        None,
        "",
        "bad host",
        "host:0",
        "host:99999",
        "host:abc",
        "http://localhost",
        "a..b",
        "a" * 256,
    ):
        assert parse_host_header(bad) is None, bad

    clean_auth_env.delenv("DOCKPILOT_ALLOWED_HOSTS", raising=False)
    for host in (
        "localhost",
        "localhost:8765",
        "127.0.0.1:8765",
        "[::1]:8765",
        "192.168.0.10",
        "abc-def.trycloudflare.com",
        "trycloudflare.com",
    ):
        assert is_allowed_websocket_host(host) is True, host
    for host in (
        None,
        "",
        "evil.example",
        "localhost.evil.com",
        "trycloudflare.com.evil.com",
        "ack.trycloudflare.com.evil.com",
        "testserver",
        "a b",
    ):
        assert is_allowed_websocket_host(host) is False, host

    clean_auth_env.setenv(
        "DOCKPILOT_ALLOWED_HOSTS", "painel.minha-casa.local, *.meudominio.com"
    )
    assert is_allowed_websocket_host("painel.minha-casa.local:8765") is True
    assert is_allowed_websocket_host("app.meudominio.com") is True
    assert is_allowed_websocket_host("meudominio.com") is False
    assert is_allowed_websocket_host("evilmeudominio.com") is False
    assert is_allowed_websocket_host("app.meudominio.com.evil.com") is False


def test_origin_helpers(clean_auth_env):
    assert is_allowed_websocket_origin("http://localhost", "localhost") is True
    assert is_allowed_websocket_origin("https://localhost", "localhost") is True
    assert is_allowed_websocket_origin("http://localhost:8765", "localhost:8765") is True
    assert is_allowed_websocket_origin("http://localhost:80", "localhost") is True
    assert (
        is_allowed_websocket_origin(
            "https://abc.trycloudflare.com", "abc.trycloudflare.com"
        )
        is True
    )
    for origin, host in (
        ("http://localhost:8765", "localhost"),
        ("http://localhost", "localhost:8765"),
        ("https://evil.example", "localhost"),
        ("null", "localhost"),
        ("http://localhost/path", "localhost"),
        ("http://localhost?x=1", "localhost"),
        ("http://user:pass@localhost", "localhost"),
        ("ws://localhost", "localhost"),
        (None, "localhost"),
        ("http://localhost", None),
    ):
        assert is_allowed_websocket_origin(origin, host) is False, (origin, host)

    assert request_origin_allowed(None, None, "localhost") is True
    assert request_origin_allowed("http://localhost", None, "localhost") is True
    assert request_origin_allowed(None, "http://localhost/app?x=1", "localhost") is True
    assert request_origin_allowed("https://evil.example", None, "localhost") is False
    assert request_origin_allowed("http://localhost/path", None, "localhost") is False
    assert request_origin_allowed("", None, "localhost") is False
    assert request_origin_allowed("null", None, "localhost") is False
    assert request_origin_allowed(None, "", "localhost") is False
    assert request_origin_allowed(None, "https://evil.example/x", "localhost") is False
    assert (
        request_origin_allowed("https://abc.trycloudflare.com", None, "abc.trycloudflare.com")
        is True
    )
