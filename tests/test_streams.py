from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from docker_admin import config
from docker_admin.api import streams
from docker_admin.auth import AuthConfig
from docker_admin.main import create_app


AUTH_ENV_KEYS = ("DOCKPILOT_AUTH", "DOCKPILOT_AUTH_USER", "DOCKPILOT_AUTH_PASSWORD")


@pytest.fixture
def clean_auth_env(monkeypatch):
    for key in AUTH_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


def _script(tmp_path, name, body):
    path = tmp_path / name
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _events(body: bytes):
    items = []
    event = None
    data_lines = []
    for raw in body.decode("utf-8").splitlines():
        if not raw:
            if event is not None:
                items.append((event, json.loads("\n".join(data_lines))))
            event = None
            data_lines = []
            continue
        if raw.startswith(":"):
            continue
        if raw.startswith("event:"):
            event = raw.split(":", 1)[1].strip()
        elif raw.startswith("data:"):
            data_lines.append(raw.split(":", 1)[1].strip())
    if event is not None:
        items.append((event, json.loads("\n".join(data_lines))))
    return items


def test_logs_stream_sse_and_args(tmp_path, monkeypatch):
    args_file = tmp_path / "args.txt"
    script = _script(
        tmp_path,
        "docker-logs.sh",
        f"printf '%s\\n' \"$@\" > '{args_file}'\n"
        "printf 'primeira linha\\n'\n"
        "printf 'segunda linha\\n'\n"
        "printf 'aviso\\n' >&2\n"
        "exit 0\n",
    )
    monkeypatch.setattr(config, "DOCKER_BIN", str(script))
    app = create_app()
    with TestClient(app) as client:
        with client.stream(
            "GET",
            "/api/containers/web/logs/stream?tail=42&timestamps=true",
            headers={"host": "localhost"},
        ) as resp:
            assert resp.status_code == 200
            assert resp.headers["content-type"].startswith("text/event-stream")
            assert resp.headers["cache-control"] == "no-cache"
            assert resp.headers["x-accel-buffering"] == "no"
            body = resp.read()
    events = _events(body)
    kinds = [name for name, _ in events]
    assert kinds.count("log") >= 1
    text = "".join(data["text"] for name, data in events if name == "log")
    assert "primeira linha\n" in text
    assert "segunda linha\n" in text
    assert "aviso\n" in text
    end = [data for name, data in events if name == "end"]
    assert end and end[0]["reason"] == "exit" and end[0]["code"] == 0
    assert args_file.read_text(encoding="utf-8").splitlines() == [
        "logs",
        "--follow",
        "--tail",
        "42",
        "--timestamps",
        "web",
    ]


def test_logs_stream_rejects_bad_params_and_missing_binary(tmp_path, monkeypatch):
    app = create_app()
    monkeypatch.setattr(config, "DOCKER_BIN", str(tmp_path / "nao-existe"))
    with TestClient(app) as client:
        bad_tail = client.get("/api/containers/web/logs/stream?tail=0")
        assert bad_tail.status_code == 422
        bad_name = client.get("/api/containers/-ruim/logs/stream")
        assert bad_name.status_code == 400
        with client.stream("GET", "/api/containers/web/logs/stream") as resp:
            body = resp.read()
    events = _events(body)
    assert events[0][0] == "error"
    assert "Docker" in events[0][1]["message"]
    assert events[-1] == ("end", {"reason": "error"})


def test_events_stream_normalizes_json_lines(tmp_path, monkeypatch, caplog):
    script = _script(
        tmp_path,
        "docker-events.sh",
        "printf '%s\\n' '{\"Action\":\"die\",\"id\":\"abc123\",\"from\":\"nginx:latest\","
        "\"Actor\":{\"ID\":\"abc123\",\"Attributes\":{\"name\":\"web\",\"image\":\"nginx:latest\"}},"
        "\"time\":1700000000}'\n"
        "printf 'linha invalida\\n'\n"
        "printf '%s\\n' '{\"Action\":\"health_status: unhealthy\",\"id\":\"abc123\","
        "\"Actor\":{\"ID\":\"abc123\",\"Attributes\":{\"name\":\"web\"}},\"time\":1700000005}'\n"
        "exit 0\n",
    )
    monkeypatch.setattr(config, "DOCKER_BIN", str(script))
    app = create_app()
    with TestClient(app) as client:
        with client.stream("GET", "/api/system/events/stream") as resp:
            assert resp.status_code == 200
            body = resp.read()
    events = _events(body)
    docker_events = [data for name, data in events if name == "docker"]
    assert len(docker_events) == 2
    assert docker_events[0] == {
        "action": "die",
        "kind": "container",
        "name": "web",
        "id": "abc123",
        "image": "nginx:latest",
        "time": 1700000000,
    }
    assert docker_events[1]["kind"] == "health"
    assert docker_events[1]["action"] == "health_status: unhealthy"
    assert events[-1] == ("end", {"reason": "exit", "code": 0})


def test_events_stream_reports_docker_failure(tmp_path, monkeypatch):
    script = _script(
        tmp_path,
        "docker-events-fail.sh",
        "printf 'Cannot connect to the Docker daemon\\n' >&2\nexit 1\n",
    )
    monkeypatch.setattr(config, "DOCKER_BIN", str(script))
    app = create_app()
    with TestClient(app) as client:
        with client.stream("GET", "/api/system/events/stream") as resp:
            body = resp.read()
    events = _events(body)
    assert any(name == "error" for name, _ in events)
    end = [data for name, data in events if name == "end"][-1]
    assert end["reason"] == "exit" and end["code"] == 1
    assert "Cannot connect" in end["message"]


def test_normalize_docker_event_edge_cases():
    assert streams.normalize_docker_event(None) is None
    assert streams.normalize_docker_event({}) is None
    item = streams.normalize_docker_event(
        {"status": "start", "Actor": {"ID": "x", "Attributes": {"name": "app"}}}
    )
    assert item == {
        "action": "start",
        "kind": "container",
        "name": "app",
        "id": "x",
        "image": "",
        "time": 0,
    }


def test_stream_requires_authentication(clean_auth_env):
    clean_auth_env.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        for path in (
            "/api/containers/web/logs/stream",
            "/api/system/events/stream",
        ):
            resp = client.get(path, follow_redirects=False)
            assert resp.status_code == 401, path
            assert resp.json()["auth_required"] is True


def test_frontend_streaming_markers():
    root = Path(__file__).resolve().parent.parent
    api_js = (root / "static/js/api.js").read_text(encoding="utf-8")
    dialogs = (root / "static/js/components/container-dialogs.js").read_text(encoding="utf-8")
    app_js = (root / "static/js/app.js").read_text(encoding="utf-8")

    assert "async function streamSse" in api_js
    assert 'Accept: "text/event-stream"' in api_js
    assert "response.body.getReader()" in api_js
    assert "logsStreamUrl" in api_js
    assert "/logs/stream" in api_js
    assert "eventsStreamUrl" in api_js
    assert "/api/system/events/stream" in api_js
    assert "/files/content" in api_js

    assert "logsStreamUrl" in dialogs
    assert "api.streamSse(url" in dialogs
    assert "MAX_LOG_CHARS = 500_000" in dialogs
    assert "scheduleLogsReconnect" in dialogs
    assert "setInterval" not in dialogs
    assert "a cada 2s" not in dialogs

    assert "connectDockerEvents" in app_js
    assert "api.system.eventsStreamUrl()" in app_js
    assert "api.streamSse" in app_js
    assert 'event === "docker"' in app_js
    assert "scheduleDockerRefresh" in app_js
    assert "}, 400);" in app_js
    assert "visibilitychange" in app_js
    assert "silentRefresh" in app_js


def test_stream_revocation_ends_authenticated_stream(tmp_path, monkeypatch):
    script = _script(
        tmp_path,
        "docker-slow-logs.sh",
        "printf 'inicio\\n'\n"
        "sleep 30\n",
    )
    monkeypatch.setattr(config, "DOCKER_BIN", str(script))
    cfg = AuthConfig("ana", "senha")
    token = cfg.make_token()
    sid = cfg.session_id_from_token(token)
    assert sid is not None
    fake_app = types.SimpleNamespace(state=types.SimpleNamespace(auth=cfg))
    request = types.SimpleNamespace(
        app=fake_app,
        scope={"state": {"auth_sid": sid, "auth_token": token}},
    )

    async def scenario():
        gen = streams._stream_process_events(
            request, ["logs", "--follow", "web"], merge_stderr=True
        )
        first = await asyncio.wait_for(gen.__anext__(), timeout=3.0)
        assert b"event: log" in first
        assert cfg.revoke_session(sid) is True
        remaining = []
        while True:
            try:
                chunk = await asyncio.wait_for(gen.__anext__(), timeout=4.0)
            except StopAsyncIteration:
                break
            remaining.append(chunk)
        return remaining

    remaining = asyncio.run(scenario())
    assert any(b"event: end" in chunk and b'"reason":"auth"' in chunk for chunk in remaining)
