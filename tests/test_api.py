from fastapi.testclient import TestClient

from docker_admin.api import system
from docker_admin.docker_client import _translate_error
from docker_admin.main import create_app
from docker_admin.store import SettingsStore


def test_health_and_settings_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(system, "settings_store", SettingsStore(tmp_path / "settings.json"))
    app = create_app()
    with TestClient(app) as client:
        health = client.get("/api/system/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        current = client.get("/api/system/settings").json()
        assert current["terminal_font_size"] == 14

        payload = {**current, "terminal_font_size": 18, "default_terminal_commands": ["export X=1"]}
        saved = client.put("/api/system/settings", json=payload)
        assert saved.status_code == 200
        assert saved.json()["terminal_font_size"] == 18

        reloaded = client.get("/api/system/settings").json()
        assert reloaded["terminal_font_size"] == 18
        assert reloaded["default_terminal_commands"] == ["export X=1"]


def test_settings_validation_returns_422(tmp_path, monkeypatch):
    monkeypatch.setattr(system, "settings_store", SettingsStore(tmp_path / "settings.json"))
    app = create_app()
    with TestClient(app) as client:
        resp = client.put("/api/system/settings", json={"terminal_font_size": 999})
        assert resp.status_code == 422
        body = resp.json()
        assert "detail" in body and "errors" in body


def test_index_serves_spa_with_security_headers():
    app = create_app()
    with TestClient(app) as client:
        resp = client.get("/")
        assert resp.status_code == 200
        assert "DockPilot" in resp.text
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert "script-src 'self'" in resp.headers["content-security-policy"]


def test_docker_error_translation():
    assert _translate_error("error: no such object: app", 1).status_code == 404
    assert _translate_error("Error: No such container: app", 1).status_code == 404
    assert _translate_error("Cannot connect to the Docker daemon", 1).status_code == 503
    assert _translate_error("permission denied while trying to connect", 1).status_code == 403
    assert _translate_error("Bind for 0.0.0.0:80 failed: port is already allocated", 1).status_code == 409
