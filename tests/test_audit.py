from __future__ import annotations

import json
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from docker_admin import config
from docker_admin.api import system
from docker_admin.audit import (
    AuditLog,
    build_auth_entry,
    build_entry,
    describe_action,
    record_auth_event,
    record_request,
)
from docker_admin.main import create_app
from docker_admin.models import AppSettings
from docker_admin.store import SettingsStore

AUTH_ENV_KEYS = ("DOCKPILOT_AUTH", "DOCKPILOT_AUTH_USER", "DOCKPILOT_AUTH_PASSWORD")
PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    for key in AUTH_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    store = SettingsStore(tmp_path / "settings.json")
    audit_path = tmp_path / "audit.jsonl"
    monkeypatch.setattr(system, "settings_store", store)
    monkeypatch.setattr(config, "AUDIT_FILE", audit_path)
    return store, audit_path


def test_describe_action_and_entry_sanitization():
    assert describe_action("POST", "/api/containers/app/action/restart") == (
        "container.restart",
        "app",
    )
    assert describe_action("DELETE", "/api/containers/nome%20com%20espaco") == (
        "container.remove",
        "nome com espaco",
    )
    assert describe_action("PUT", "/api/containers/app/files/content") == (
        "container.file.write",
        "app",
    )
    assert describe_action("PUT", "/api/system/settings") == ("settings.update", "settings")
    assert describe_action("POST", "/api/system/restore") == ("system.restore", "backup")
    assert describe_action("POST", "/api/volumes/prune") == ("volume.prune", "volume")
    assert describe_action("DELETE", "/api/system/audit") == ("audit.clear", "audit")
    assert describe_action("GET", "/api/containers") == ("container.request", "")

    entry = build_entry(
        "POST",
        "/api/containers/app\nignorado",
        500,
        actor="ana\r\nadmin",
        remote="127.0.0.1\nforjado",
    )
    assert "\n" not in entry["path"] and "\r" not in entry["path"]
    assert entry["actor"] == "anaadmin"
    assert entry["remote"] == "127.0.0.1forjado"
    assert entry["outcome"] == "error"
    assert entry["status"] == 500
    assert "query" not in entry and "body" not in entry


def test_audit_log_retention_clear_and_corrupt_lines(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    for index in range(5):
        assert log.append({"action": f"a{index}"}, max_entries=3)
    entries, total = log.list(limit=10)
    assert total == 3
    assert [item["action"] for item in entries] == ["a4", "a3", "a2"]
    limited, limited_total = log.list(limit=2)
    assert limited_total == 3
    assert [item["action"] for item in limited] == ["a4", "a3"]

    with path.open("a", encoding="utf-8") as handle:
        handle.write("linha inválida\n")
        handle.write("123\n")
        handle.write("[]\n")
    entries, total = log.list(limit=10)
    assert total == 3
    assert len(entries) == 3

    assert log.append({"action": "nova"}, max_entries=10)
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [item["action"] for item in lines] == ["a2", "a3", "a4", "nova"]

    assert log.clear() == 4
    assert log.list(limit=10) == ([], 0)
    assert path.read_text(encoding="utf-8") == ""


def test_audit_log_failures_are_non_fatal(tmp_path):
    directory = tmp_path / "audit-dir"
    directory.mkdir()
    log = AuditLog(directory)
    assert log.append({"action": "x"}) is False
    assert log.list() == ([], 0)
    assert log.clear() == 0


def test_record_request_filters_paths(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")

    class _Url:
        def __init__(self, path):
            self.path = path

    class _Request:
        def __init__(self, method, path):
            self.method = method
            self.url = _Url(path)

    class _Response:
        def __init__(self, status_code):
            self.status_code = status_code

    assert record_request(_Request("GET", "/api/containers"), _Response(200), log=log) is None
    assert record_request(_Request("POST", "/api/auth/login"), _Response(303), log=log) is None
    assert (
        record_request(_Request("DELETE", "/api/system/audit"), _Response(200), log=log)
        is None
    )
    assert log.list() == ([], 0)

    entry = record_request(
        _Request("PUT", "/api/system/settings"),
        _Response(200),
        actor="ana",
        remote="127.0.0.1",
        log=log,
    )
    assert entry["action"] == "settings.update"
    entries, total = log.list()
    assert total == 1
    assert entries[0]["actor"] == "ana"


def test_settings_mutation_is_audited_without_query_or_body(isolated):
    store, audit_path = isolated
    app = create_app()
    with TestClient(app) as client:
        payload = {
            "refresh_interval": 15,
            "default_terminal_commands": ["export API_TOKEN=segredo-do-corpo"],
        }
        saved = client.put(
            "/api/system/settings?token=segredo-da-query",
            json=payload,
        )
        assert saved.status_code == 200

        audit_resp = client.get("/api/system/audit")
        assert audit_resp.status_code == 200
        body = audit_resp.json()
        assert body["total"] == 1
        assert body["enabled"] is True
        assert body["max_entries"] == 1000
        entry = body["entries"][0]
        assert entry["action"] == "settings.update"
        assert entry["target"] == "settings"
        assert entry["method"] == "PUT"
        assert entry["path"] == "/api/system/settings"
        assert entry["status"] == 200
        assert entry["outcome"] == "success"
        assert entry["actor"] == "local"
        assert entry["remote"] == "testclient"

        # GETs não geram novas entradas.
        assert client.get("/api/system/settings").status_code == 200
        assert client.get("/api/system/audit").json()["total"] == 1

        raw = audit_path.read_text(encoding="utf-8")
        assert "segredo-do-corpo" not in raw
        assert "segredo-da-query" not in raw
        assert "token" not in raw

        limited = client.get("/api/system/audit?limit=1")
        assert limited.status_code == 200
        assert len(limited.json()["entries"]) == 1
        assert client.get("/api/system/audit?limit=0").status_code == 422
        assert client.get("/api/system/audit?limit=1001").status_code == 422


def test_audit_can_be_disabled_and_retention_is_enforced(isolated):
    store, audit_path = isolated
    store.save(AppSettings(audit_enabled=False))
    app = create_app()
    with TestClient(app) as client:
        disabled_payload = store.load().model_dump(mode="json")
        disabled_payload["refresh_interval"] = 12
        assert client.put("/api/system/settings", json=disabled_payload).status_code == 200
        assert not audit_path.exists()
        body = client.get("/api/system/audit").json()
        assert body["entries"] == []
        assert body["enabled"] is False

    store.save(AppSettings(audit_enabled=True, audit_max_entries=3))
    second_app = create_app()
    with TestClient(second_app) as client:
        for interval in range(5):
            payload = {
                "refresh_interval": interval,
                "audit_enabled": True,
                "audit_max_entries": 3,
            }
            assert client.put("/api/system/settings", json=payload).status_code == 200
        body = client.get("/api/system/audit").json()
        assert body["total"] == 3
        assert len(body["entries"]) == 3
        assert body["enabled"] is True
        assert body["max_entries"] == 3


def test_audit_clear_endpoint_does_not_audit_itself(isolated):
    store, audit_path = isolated
    app = create_app()
    with TestClient(app) as client:
        assert client.put("/api/system/settings", json={"refresh_interval": 9}).status_code == 200
        assert client.get("/api/system/audit").json()["total"] == 1

        cleared = client.delete("/api/system/audit")
        assert cleared.status_code == 200
        assert cleared.json() == {
            "ok": True,
            "removed": 1,
            "message": "Registro de auditoria limpo.",
        }
        assert audit_path.read_text(encoding="utf-8") == ""
        assert client.get("/api/system/audit").json()["total"] == 0

        assert client.put("/api/system/settings", json={"refresh_interval": 10}).status_code == 200
        assert client.get("/api/system/audit").json()["total"] == 1


def test_audit_failure_does_not_break_settings_request(isolated, tmp_path, monkeypatch):
    store, _ = isolated
    broken = tmp_path / "audit-como-diretorio"
    broken.mkdir()
    monkeypatch.setattr(config, "AUDIT_FILE", broken)
    app = create_app()
    with TestClient(app) as client:
        response = client.put("/api/system/settings", json={"refresh_interval": 11})
        assert response.status_code == 200
        assert response.json()["refresh_interval"] == 11
        listed = client.get("/api/system/audit")
        assert listed.status_code == 200
        assert listed.json()["entries"] == []
        assert listed.json()["total"] == 0


def test_audit_records_actor_when_authentication_enabled(isolated, monkeypatch):
    store, audit_path = isolated
    monkeypatch.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        login = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            follow_redirects=False,
        )
        assert login.status_code == 303
        assert client.put("/api/system/settings", json={"refresh_interval": 14}).status_code == 200

        audit_resp = client.get("/api/system/audit")
        assert audit_resp.status_code == 200
        body = audit_resp.json()
        assert body["total"] == 2
        assert body["entries"][0]["action"] == "settings.update"
        assert body["entries"][0]["actor"] == "ana"
        assert body["entries"][1]["action"] == "auth.login"
        assert body["entries"][1]["actor"] == "ana"
        assert body["entries"][1]["status"] == 303
        assert body["entries"][1]["outcome"] == "success"
        raw = audit_path.read_text(encoding="utf-8")
        assert "senha" not in raw
        assert "ana:senha" not in raw

        assert client.post("/api/auth/logout", follow_redirects=False).status_code == 303

    unauthenticated = TestClient(app, base_url="http://localhost")
    with unauthenticated as client:
        denied = client.put("/api/system/settings", json={"refresh_interval": 13})
        assert denied.status_code == 401
        entries = [
            json.loads(line)
            for line in audit_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert len(entries) == 4
        assert [entry["action"] for entry in entries] == [
            "auth.login",
            "settings.update",
            "auth.logout",
            "settings.update",
        ]
        assert entries[2]["actor"] == "ana"
        assert entries[2]["status"] == 303
        assert entries[-1]["status"] == 401
        assert entries[-1]["actor"] == ""


def test_auth_events_success_failure_logout_without_leaking_secrets(isolated, monkeypatch):
    store, audit_path = isolated
    monkeypatch.setenv("DOCKPILOT_AUTH", "ana:SenhaSuperSecreta42")
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        failed = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "SenhaErrada99"},
            headers={"user-agent": "DockPilot-Test/1.0"},
            follow_redirects=False,
        )
        assert failed.status_code == 303
        assert failed.headers["location"] == "/login?erro=1"

        login = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "SenhaSuperSecreta42"},
            headers={
                "user-agent": "DockPilot-Test/1.0",
                "authorization": "Bearer segredo-authorization-123",
            },
            follow_redirects=False,
        )
        assert login.status_code == 303
        cookie_header = login.headers["set-cookie"]
        assert "dockpilot_session=" in cookie_header
        token = cookie_header.split(";", 1)[0].split("=", 1)[1]
        sid = token.split(".", 1)[0]

        logout = client.post("/api/auth/logout", follow_redirects=False)
        assert logout.status_code == 303

    entries = [
        json.loads(line)
        for line in audit_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [entry["action"] for entry in entries] == [
        "auth.login.failed",
        "auth.login",
        "auth.logout",
    ]
    failed_entry, login_entry, logout_entry = entries
    assert failed_entry["actor"] == "ana"
    assert failed_entry["target"] == "ana"
    assert failed_entry["status"] == 303
    assert failed_entry["outcome"] == "error"
    assert failed_entry["reason"] == "invalid_credentials"
    assert failed_entry["path"] == "/api/auth/login"
    assert failed_entry["user_agent"] == "DockPilot-Test/1.0"
    assert login_entry["actor"] == "ana"
    assert login_entry["status"] == 303
    assert login_entry["outcome"] == "success"
    assert login_entry["path"] == "/api/auth/login"
    assert logout_entry["actor"] == "ana"
    assert logout_entry["status"] == 303
    assert logout_entry["outcome"] == "success"
    assert logout_entry["path"] == "/api/auth/logout"
    assert logout_entry["reason"] == "revoked"

    raw = audit_path.read_text(encoding="utf-8")
    for secret in (
        "SenhaSuperSecreta42",
        "SenhaErrada99",
        token,
        sid,
        "dockpilot_session",
        "segredo-authorization-123",
    ):
        assert secret not in raw
    assert "authorization" not in raw.lower()
    assert "cookie" not in raw.lower()
    assert "password" not in raw.lower()


def test_auth_events_blocked_by_origin_policy_and_rate_limit(isolated, monkeypatch):
    store, audit_path = isolated
    monkeypatch.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        cross_origin = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            headers={"origin": "https://evil.example"},
            follow_redirects=False,
        )
        assert cross_origin.status_code == 403
        assert "set-cookie" not in cross_origin.headers

        for index in range(5):
            failed = client.post(
                "/api/auth/login",
                data={"usuario": "ana", "senha": f"errada-{index}"},
                follow_redirects=False,
            )
            assert failed.status_code == 303

        blocked = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            follow_redirects=False,
        )
        assert blocked.status_code == 429

    entries = [
        json.loads(line)
        for line in audit_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    actions = [entry["action"] for entry in entries]
    assert actions == [
        "auth.login.blocked",
        "auth.login.failed",
        "auth.login.failed",
        "auth.login.failed",
        "auth.login.failed",
        "auth.login.failed",
        "auth.login.blocked",
    ]
    assert entries[0]["status"] == 403
    assert entries[0]["outcome"] == "error"
    assert entries[0]["reason"] == "origin_not_allowed"
    assert entries[0]["path"] == "/api/auth/login"
    assert all(entry["status"] == 303 for entry in entries[1:6])
    assert all(entry["outcome"] == "error" for entry in entries[1:6])
    assert all(entry["reason"] == "invalid_credentials" for entry in entries[1:6])
    assert entries[-1]["status"] == 429
    assert entries[-1]["outcome"] == "error"
    assert entries[-1]["reason"] == "rate_limited"
    assert entries[-1]["path"] == "/api/auth/login"

    raw = audit_path.read_text(encoding="utf-8")
    assert "senha" not in raw
    assert "errada-" not in raw


def test_auth_audit_respects_disabled_and_retention(isolated, monkeypatch):
    store, audit_path = isolated
    monkeypatch.setenv("DOCKPILOT_AUTH", "ana:senha")
    store.save(AppSettings(audit_enabled=False))
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        login = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            follow_redirects=False,
        )
        assert login.status_code == 303
        logout = client.post("/api/auth/logout", follow_redirects=False)
        assert logout.status_code == 303
    assert not audit_path.exists()

    store.save(AppSettings(audit_enabled=True, audit_max_entries=2))
    retained_app = create_app()
    with TestClient(retained_app, base_url="http://localhost") as client:
        for _ in range(2):
            failed = client.post(
                "/api/auth/login",
                data={"usuario": "ana", "senha": "errada"},
                follow_redirects=False,
            )
            assert failed.status_code == 303
        login = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            follow_redirects=False,
        )
        assert login.status_code == 303
        logout = client.post("/api/auth/logout", follow_redirects=False)
        assert logout.status_code == 303

    entries = [
        json.loads(line)
        for line in audit_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [entry["action"] for entry in entries] == ["auth.login", "auth.logout"]


def test_record_auth_event_sanitizes_and_write_failure_is_non_fatal(tmp_path):
    log = AuditLog(tmp_path / "auth-audit.jsonl")
    assert (
        record_auth_event(
            "auth.login.failed",
            actor="ana",
            status=303,
            outcome="error",
            reason="invalid_credentials",
            log=log,
            enabled=False,
        )
        is None
    )
    assert log.list() == ([], 0)

    entry = record_auth_event(
        "auth.login.failed",
        actor="ana\r\nadmin",
        remote="127.0.0.1\nforjado",
        target="ana\nadmin",
        reason="invalid_credentials\r\n",
        path="/api/auth/login\nignorado",
        status=303,
        outcome="error",
        log=log,
        enabled=True,
        max_entries=10,
    )
    assert entry is not None
    assert "\n" not in entry["path"] and "\r" not in entry["path"]
    assert entry["actor"] == "anaadmin"
    assert entry["target"] == "anaadmin"
    assert entry["remote"] == "127.0.0.1forjado"
    assert entry["reason"] == "invalid_credentials"
    assert entry["action"] == "auth.login.failed"
    assert entry["outcome"] == "error"
    assert entry["status"] == 303
    assert "body" not in entry and "password" not in entry
    entries, total = log.list()
    assert total == 1 and entries[0]["action"] == "auth.login.failed"

    directory = tmp_path / "auth-audit-dir"
    directory.mkdir()
    broken = AuditLog(directory)
    failed_entry = record_auth_event(
        "auth.login",
        actor="ana",
        status=303,
        outcome="success",
        log=broken,
        enabled=True,
    )
    assert failed_entry is not None
    assert failed_entry["action"] == "auth.login"

    built = build_auth_entry(
        "auth.logout",
        status=303,
        outcome="success",
        actor="ana\nadmin",
        reason="revoked\n",
    )
    assert built["actor"] == "anaadmin"
    assert built["reason"] == "revoked"
    assert built["path"] == "/api/auth/logout"


def test_describe_action_file_mutations_and_image_streams():
    assert describe_action("DELETE", "/api/containers/app/files") == (
        "container.file.delete",
        "app",
    )
    assert describe_action("POST", "/api/containers/app/files/create") == (
        "container.file.create",
        "app",
    )
    assert describe_action("POST", "/api/containers/app/files/rename") == (
        "container.file.rename",
        "app",
    )
    assert describe_action("POST", "/api/containers/app/files/move") == (
        "container.file.move",
        "app",
    )
    assert describe_action("POST", "/api/containers/app/files/delete") == (
        "container.file.delete",
        "app",
    )
    assert describe_action("POST", "/api/images/pull/stream") == ("image.pull", "images")
    assert describe_action("POST", "/api/images/build/stream") == ("image.build", "images")
    assert describe_action("POST", "/api/images/pull") == ("image.pull", "images")
    assert describe_action("POST", "/api/images/build") == ("image.build", "images")


def test_audit_blocked_cache_has_hard_bound_with_recent_keys(isolated, monkeypatch):
    from docker_admin import main as main_module

    app = create_app()
    for index in range(2000):
        assert main_module._should_audit_blocked(app, f"k{index}", "rate_limited") is True
    cache = app.state.audit_blocked_cache
    assert len(cache) == main_module._AUDIT_BLOCKED_CACHE_MAX == 512
    assert ("k1999", "rate_limited") in cache
    assert main_module._should_audit_blocked(app, "k1999", "rate_limited") is False
    assert main_module._should_audit_blocked(app, "k0", "rate_limited") is True
    assert len(cache) == 512


def test_audit_blocked_cache_prunes_expired_before_cap(isolated, monkeypatch):
    from docker_admin import main as main_module

    app = create_app()
    now = {"value": 1000.0}
    monkeypatch.setattr(main_module.time, "monotonic", lambda: now["value"])
    for index in range(400):
        assert main_module._should_audit_blocked(app, f"old{index}", "rate_limited") is True
    assert len(app.state.audit_blocked_cache) == 400

    now["value"] += 61
    assert main_module._should_audit_blocked(app, "novo", "rate_limited") is True
    cache = app.state.audit_blocked_cache
    assert set(cache) == {("novo", "rate_limited")}
    assert main_module._should_audit_blocked(app, "old0", "rate_limited") is True
    assert set(cache) == {("novo", "rate_limited"), ("old0", "rate_limited")}


def test_blocked_origin_audit_remains_throttled_after_cache_rework(isolated, monkeypatch):
    store, audit_path = isolated
    monkeypatch.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        for _ in range(2):
            cross = client.post(
                "/api/auth/login",
                data={"usuario": "ana", "senha": "senha"},
                headers={"origin": "https://evil.example"},
                follow_redirects=False,
            )
            assert cross.status_code == 403

    entries = [
        json.loads(line)
        for line in audit_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [entry["action"] for entry in entries] == ["auth.login.blocked"]
    assert entries[0]["reason"] == "origin_not_allowed"


def test_blocked_auth_audit_is_throttled_per_key_and_reason(isolated, monkeypatch):
    from docker_admin import main as main_module

    store, audit_path = isolated
    monkeypatch.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    assert main_module._should_audit_blocked(app, "203.0.113.5", "rate_limited") is True
    assert main_module._should_audit_blocked(app, "203.0.113.5", "rate_limited") is False
    assert (
        main_module._should_audit_blocked(app, "203.0.113.5", "origin_not_allowed")
        is True
    )
    assert main_module._should_audit_blocked(app, "203.0.113.6", "rate_limited") is True

    with TestClient(app, base_url="http://localhost") as client:
        for _ in range(2):
            cross = client.post(
                "/api/auth/login",
                data={"usuario": "ana", "senha": "senha"},
                headers={"origin": "https://evil.example"},
                follow_redirects=False,
            )
            assert cross.status_code == 403

        for index in range(5):
            failed = client.post(
                "/api/auth/login",
                data={"usuario": "ana", "senha": f"errada-{index}"},
                follow_redirects=False,
            )
            assert failed.status_code == 303

        for _ in range(2):
            blocked = client.post(
                "/api/auth/login",
                data={"usuario": "ana", "senha": "senha"},
                follow_redirects=False,
            )
            assert blocked.status_code == 429

    entries = [
        json.loads(line)
        for line in audit_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [entry["action"] for entry in entries] == [
        "auth.login.blocked",
        *(["auth.login.failed"] * 5),
        "auth.login.blocked",
    ]
    assert entries[0]["reason"] == "origin_not_allowed"
    assert entries[-1]["reason"] == "rate_limited"


def test_request_remote_trusts_forwarded_header_only_from_loopback():
    from docker_admin import main as main_module

    def request(peer: str, cf: str | None = None):
        headers = {"cf-connecting-ip": cf} if cf else {}
        return types.SimpleNamespace(
            client=types.SimpleNamespace(host=peer), headers=headers
        )

    assert main_module._request_remote(request("127.0.0.1", "203.0.113.9")) == "203.0.113.9"
    assert main_module._request_remote(request("198.51.100.4", "203.0.113.9")) == "198.51.100.4"
    assert main_module._request_remote(request("127.0.0.1", "não-é-ip")) == "127.0.0.1"
    assert main_module._request_remote(request("127.0.0.1")) == "127.0.0.1"


def test_audit_ui_and_api_markers():
    state_js = (PROJECT_ROOT / "static/js/state.js").read_text(encoding="utf-8")
    api_js = (PROJECT_ROOT / "static/js/api.js").read_text(encoding="utf-8")
    settings_js = (PROJECT_ROOT / "static/js/pages/settings.js").read_text(encoding="utf-8")
    css = (PROJECT_ROOT / "static/css/app.css").read_text(encoding="utf-8")

    assert "audit_enabled: true" in state_js
    assert "audit_max_entries: 1000" in state_js
    assert "audit: (limit = 200) => request(`/api/system/audit${qs({ limit })}`)" in api_js
    assert 'clearAudit: () => request("/api/system/audit", { method: "DELETE" })' in api_js
    assert 'data-action="audit-refresh"' in settings_js
    assert 'data-action="audit-clear"' in settings_js
    assert "api.system.audit(200)" in settings_js
    assert "api.system.clearAudit()" in settings_js
    assert "audit_max_entries: { label:" in settings_js
    assert "confirmDialog" in settings_js
    assert "audit-table-wrap" in settings_js
    assert ".audit-table-wrap" in css
