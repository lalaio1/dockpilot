from __future__ import annotations

import asyncio
import json
import re
import stat
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from docker_admin import config
from docker_admin.api import streams
from docker_admin.auth import AuthConfig
from docker_admin.docker_client import (
    DockerClient,
    DockerError,
    RunResult,
    _build_args,
    _pull_args,
)
from docker_admin.main import create_app


PROJECT_ROOT = Path(__file__).resolve().parents[1]
AUTH_ENV_KEYS = ("DOCKPILOT_AUTH", "DOCKPILOT_AUTH_USER", "DOCKPILOT_AUTH_PASSWORD")


@pytest.fixture(autouse=True)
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


def test_pull_args_validation_and_shape():
    assert _pull_args("alpine:3.20") == ["pull", "alpine:3.20"]
    assert _pull_args("  alpine:3.20  ", "linux/amd64") == [
        "pull",
        "--platform",
        "linux/amd64",
        "alpine:3.20",
    ]

    for bad in ("", "   ", "-alpine", "nginx alpine", "x" * 513, "x\x00y"):
        with pytest.raises(DockerError) as excinfo:
            _pull_args(bad)
        assert excinfo.value.status_code == 400

    with pytest.raises(DockerError) as excinfo:
        _pull_args("alpine:3.20", "linux amd64")
    assert excinfo.value.status_code == 400


def test_build_args_validation_and_shape(tmp_path, monkeypatch):
    context = tmp_path / "ctx"
    context.mkdir()
    dockerfile = context / "Dockerfile"
    dockerfile.write_text("FROM alpine\n", encoding="utf-8")

    args = _build_args(
        "  app:latest  ",
        str(context),
        dockerfile="Dockerfile",
        build_args={"A": "1", "B": None},
        no_cache=True,
        platform="linux/arm64",
    )
    assert args == [
        "build",
        "-t",
        "app:latest",
        "--progress",
        "plain",
        "-f",
        str(dockerfile.resolve()),
        "--no-cache",
        "--platform",
        "linux/arm64",
        "--build-arg",
        "A=1",
        "--build-arg",
        "B=",
        str(context.resolve()),
    ]

    with pytest.raises(DockerError) as excinfo:
        _build_args("-app", str(context))
    assert excinfo.value.status_code == 400
    with pytest.raises(DockerError) as excinfo:
        _build_args("app:1", str(context), platform="linux amd64")
    assert excinfo.value.status_code == 400
    with pytest.raises(DockerError) as excinfo:
        _build_args("app:1", "")
    assert excinfo.value.status_code == 400
    with pytest.raises(DockerError) as excinfo:
        _build_args("app:1", str(tmp_path / "nao-existe"))
    assert excinfo.value.status_code == 400
    file_context = tmp_path / "arquivo"
    file_context.write_text("x", encoding="utf-8")
    with pytest.raises(DockerError) as excinfo:
        _build_args("app:1", str(file_context))
    assert excinfo.value.status_code == 400
    with pytest.raises(DockerError) as excinfo:
        _build_args("app:1", str(context), dockerfile="nao-existe")
    assert excinfo.value.status_code == 400
    outside = tmp_path / "Dockerfile.fora"
    outside.write_text("FROM alpine\n", encoding="utf-8")
    with pytest.raises(DockerError) as excinfo:
        _build_args("app:1", str(context), dockerfile=str(outside))
    assert excinfo.value.status_code == 400
    with pytest.raises(DockerError) as excinfo:
        _build_args("app:1", str(context), build_args={"BAD\n": "x"})
    assert excinfo.value.status_code == 400

    allowed_root = tmp_path / "allowed"
    allowed_root.mkdir()
    monkeypatch.setenv("DOCKPILOT_BUILD_ROOT", str(allowed_root))
    with pytest.raises(DockerError) as excinfo:
        _build_args("app:1", str(context))
    assert excinfo.value.status_code == 400
    monkeypatch.setenv("DOCKPILOT_BUILD_ROOT", str(tmp_path / "raiz-inexistente"))
    with pytest.raises(DockerError) as excinfo:
        _build_args("app:1", str(context))
    assert excinfo.value.status_code == 500


def test_blocking_pull_and_build_use_shared_args(tmp_path, monkeypatch):
    client = DockerClient(binary="docker")
    calls = []

    def fake_run(args, **kwargs):
        calls.append(list(args))
        return RunResult(0, "ok\n", "")

    monkeypatch.setattr(client, "_run", fake_run)

    pull_result = client.pull_image("  alpine:3.20  ", platform="linux/amd64")
    assert calls[-1] == _pull_args("alpine:3.20", "linux/amd64")
    assert pull_result == {
        "ok": True,
        "message": "Imagem 'alpine:3.20' baixada com sucesso.",
        "output": "ok",
        "truncated": False,
    }

    context = tmp_path / "ctx"
    context.mkdir()
    (context / "Dockerfile").write_text("FROM alpine\n", encoding="utf-8")
    build_result = client.build_image(
        "app:1",
        str(context),
        dockerfile="Dockerfile",
        build_args={"K": "V"},
        no_cache=True,
        platform="linux/amd64",
    )
    assert calls[-1] == _build_args(
        "app:1",
        str(context),
        dockerfile="Dockerfile",
        build_args={"K": "V"},
        no_cache=True,
        platform="linux/amd64",
    )
    assert build_result["message"] == "Imagem 'app:1' construída com sucesso."


def test_stream_routes_validate_before_streaming(tmp_path, monkeypatch):
    marker = tmp_path / "ran.txt"
    script = _script(tmp_path, "docker-mark.sh", f"echo ran > '{marker}'\nexit 0\n")
    monkeypatch.setattr(config, "DOCKER_BIN", str(script))

    with TestClient(create_app()) as client:
        for payload in (
            {"reference": "", "platform": ""},
            {"reference": "-alpine", "platform": ""},
            {"reference": "alpine:3.20", "platform": "linux amd64"},
        ):
            resp = client.post("/api/images/pull/stream", json=payload)
            assert resp.status_code == 422, payload
            assert resp.headers["content-type"].startswith("application/json")

        missing = client.post(
            "/api/images/build/stream",
            json={"tag": "app:1", "context": str(tmp_path / "nao-existe")},
        )
        assert missing.status_code == 400
        assert missing.json()["detail"] == "Diretório de contexto não encontrado."
        assert missing.headers["content-type"].startswith("application/json")

        bad_tag = client.post(
            "/api/images/build/stream",
            json={"tag": "-app", "context": str(tmp_path)},
        )
        assert bad_tag.status_code == 422

    assert not marker.exists()


def test_pull_stream_sse_progress_done_and_args(tmp_path, monkeypatch):
    args_file = tmp_path / "args.txt"
    script = _script(
        tmp_path,
        "docker-pull.sh",
        f"printf '%s\\n' \"$@\" > '{args_file}'\n"
        "printf 'Pulling from library/alpine\\n'\n"
        "printf 'Download complete\\n' >&2\n"
        "exit 0\n",
    )
    monkeypatch.setattr(config, "DOCKER_BIN", str(script))

    with TestClient(create_app()) as client:
        with client.stream(
            "POST",
            "/api/images/pull/stream",
            json={"reference": "alpine:3.20", "platform": "linux/amd64"},
        ) as resp:
            assert resp.status_code == 200
            assert resp.headers["content-type"].startswith("text/event-stream")
            assert resp.headers["cache-control"] == "no-cache"
            assert resp.headers["x-accel-buffering"] == "no"
            body = resp.read()

    events = _events(body)
    progress = [data for name, data in events if name == "progress"]
    assert {"line": "Pulling from library/alpine", "stream": "stdout"} in progress
    assert {"line": "Download complete", "stream": "stderr"} in progress
    assert events[-1][0] == "done"
    done = events[-1][1]
    assert done["ok"] is True
    assert "alpine:3.20" in done["message"]
    assert "Pulling from library/alpine" in done["output"]
    assert "Download complete" in done["output"]
    assert done["truncated"] is False
    assert args_file.read_text(encoding="utf-8").splitlines() == _pull_args(
        "alpine:3.20", "linux/amd64"
    )


def test_build_stream_sse_progress_done_and_args(tmp_path, monkeypatch):
    context = tmp_path / "ctx"
    context.mkdir()
    (context / "Dockerfile").write_text("FROM alpine\n", encoding="utf-8")
    args_file = tmp_path / "build-args.txt"
    script = _script(
        tmp_path,
        "docker-build.sh",
        f"printf '%s\\n' \"$@\" > '{args_file}'\n"
        "printf '#1 [1/2] FROM alpine\\n'\n"
        "printf '#1 DONE 0.1s\\n'\n"
        "exit 0\n",
    )
    monkeypatch.setattr(config, "DOCKER_BIN", str(script))

    payload = {
        "tag": "app:test",
        "context": str(context),
        "dockerfile": "Dockerfile",
        "build_args": {"NODE_ENV": "production"},
        "no_cache": True,
        "platform": "linux/amd64",
    }
    with TestClient(create_app()) as client:
        with client.stream(
            "POST", "/api/images/build/stream", json=payload
        ) as resp:
            assert resp.status_code == 200
            assert resp.headers["content-type"].startswith("text/event-stream")
            body = resp.read()

    events = _events(body)
    progress = [data for name, data in events if name == "progress"]
    assert {"line": "#1 [1/2] FROM alpine", "stream": "stdout"} in progress
    assert {"line": "#1 DONE 0.1s", "stream": "stdout"} in progress
    assert events[-1][0] == "done"
    done = events[-1][1]
    assert done["ok"] is True
    assert "app:test" in done["message"]
    assert "#1 DONE 0.1s" in done["output"]
    assert args_file.read_text(encoding="utf-8").splitlines() == _build_args(
        "app:test",
        str(context),
        dockerfile="Dockerfile",
        build_args={"NODE_ENV": "production"},
        no_cache=True,
        platform="linux/amd64",
    )


def test_pull_stream_reports_docker_failure(tmp_path, monkeypatch):
    script = _script(
        tmp_path,
        "docker-pull-fail.sh",
        "printf 'Cannot connect to the Docker daemon\\n' >&2\nexit 1\n",
    )
    monkeypatch.setattr(config, "DOCKER_BIN", str(script))

    with TestClient(create_app()) as client:
        with client.stream(
            "POST",
            "/api/images/pull/stream",
            json={"reference": "alpine:3.20", "platform": ""},
        ) as resp:
            assert resp.status_code == 200
            body = resp.read()

    events = _events(body)
    assert any(
        name == "progress" and "Cannot connect" in data["line"]
        for name, data in events
    )
    assert not any(name == "done" for name, _ in events)
    assert events[-1][0] == "error"
    assert "daemon" in events[-1][1]["message"].lower()


def test_build_stream_reports_exit_error(tmp_path, monkeypatch):
    context = tmp_path / "ctx"
    context.mkdir()
    script = _script(
        tmp_path,
        "docker-build-fail.sh",
        "printf 'ERROR: failed to solve: boom\\n'\nexit 1\n",
    )
    monkeypatch.setattr(config, "DOCKER_BIN", str(script))

    with TestClient(create_app()) as client:
        with client.stream(
            "POST",
            "/api/images/build/stream",
            json={"tag": "app:1", "context": str(context)},
        ) as resp:
            assert resp.status_code == 200
            body = resp.read()

    events = _events(body)
    assert any(name == "progress" for name, _ in events)
    assert not any(name == "done" for name, _ in events)
    assert events[-1][0] == "error"
    assert "boom" in events[-1][1]["message"]


def test_stream_reports_missing_docker_binary(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DOCKER_BIN", str(tmp_path / "nao-existe"))

    with TestClient(create_app()) as client:
        with client.stream(
            "POST",
            "/api/images/build/stream",
            json={"tag": "app:1", "context": str(tmp_path)},
        ) as resp:
            assert resp.status_code == 200
            body = resp.read()

    events = _events(body)
    assert events[-1][0] == "error"
    assert "Docker" in events[-1][1]["message"]
    assert not any(name == "done" for name, _ in events)


def test_image_stream_routes_require_authentication(clean_auth_env):
    clean_auth_env.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        for path, payload in (
            ("/api/images/pull/stream", {"reference": "alpine:3.20", "platform": ""}),
            ("/api/images/build/stream", {"tag": "app:1", "context": "/tmp"}),
        ):
            resp = client.post(path, json=payload, follow_redirects=False)
            assert resp.status_code == 401, path
            assert resp.json()["auth_required"] is True


def test_image_stream_authenticated_request_streams(tmp_path, monkeypatch, clean_auth_env):
    clean_auth_env.setenv("DOCKPILOT_AUTH", "ana:senha")
    script = _script(tmp_path, "docker-pull-auth.sh", "printf 'ok\\n'\nexit 0\n")
    monkeypatch.setattr(config, "DOCKER_BIN", str(script))
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        login = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            follow_redirects=False,
        )
        assert login.status_code == 303
        with client.stream(
            "POST",
            "/api/images/pull/stream",
            json={"reference": "alpine:3.20", "platform": ""},
        ) as resp:
            assert resp.status_code == 200
            body = resp.read()

    events = _events(body)
    assert events[-1][0] == "done"


def test_stream_command_progress_ends_on_auth_revocation(tmp_path, monkeypatch):
    script = _script(
        tmp_path,
        "docker-slow.sh",
        "printf 'inicio\\n'\nsleep 30\n",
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
        gen = streams._stream_command_progress(
            request,
            _pull_args("alpine:3.20"),
            success_message="ok",
            timeout=30,
        )
        first = await asyncio.wait_for(gen.__anext__(), timeout=3.0)
        assert b"event: progress" in first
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
    assert any(
        b"event: error" in chunk and b'"reason":"auth"' in chunk
        for chunk in remaining
    )


def test_command_pump_backpressure_does_not_drop_lines_and_respects_queue():
    async def scenario():
        reader = asyncio.StreamReader()
        queue: asyncio.Queue[tuple[str, str | None]] = asyncio.Queue(maxsize=2)
        task = asyncio.create_task(
            streams._pump_command_stream(reader, "stdout", queue)
        )
        reader.feed_data(b"um\ndois\ntres\n")
        reader.feed_eof()
        await asyncio.sleep(0.05)
        # Com a fila cheia, o produtor aguarda o consumidor sem descartar nada.
        assert not task.done()
        items: list[tuple[str, str | None]] = []
        while True:
            try:
                items.append(await asyncio.wait_for(queue.get(), timeout=0.05))
            except asyncio.TimeoutError:
                if task.done():
                    break
        await task
        lines = [line for _, line in items if line is not None]
        assert lines == ["um", "dois", "tres"]
        assert all(name == "stdout" for name, _ in items)

    asyncio.run(scenario())


def test_enqueue_end_never_discards_queued_lines():
    queue: asyncio.Queue[tuple[str, str | None]] = asyncio.Queue(maxsize=1)
    queue.put_nowait(("stdout", "linha pendente"))
    streams._enqueue_end(queue, "stdout")
    assert queue.qsize() == 1
    assert queue.get_nowait() == ("stdout", "linha pendente")


def test_command_pump_splits_long_lines_at_limit():
    limit = streams.MAX_COMMAND_LINE_CHARS
    long_line = "x" * (limit + 17)

    async def scenario():
        reader = asyncio.StreamReader()
        queue: asyncio.Queue[tuple[str, str | None]] = asyncio.Queue(maxsize=256)
        task = asyncio.create_task(
            streams._pump_command_stream(reader, "stdout", queue)
        )
        reader.feed_data((long_line + "\n").encode("utf-8"))
        reader.feed_eof()
        items: list[tuple[str, str | None]] = []
        while True:
            item = await asyncio.wait_for(queue.get(), timeout=2.0)
            items.append(item)
            if item[1] is None:
                break
        await task
        return items

    items = asyncio.run(scenario())
    lines = [line for _, line in items if line is not None]
    assert len(lines) >= 2
    assert all(len(line) <= limit for line in lines)
    assert "".join(lines) == long_line
    assert items[-1] == ("stdout", None)


def test_command_stream_enforces_total_output_limit(tmp_path, monkeypatch):
    script = _script(
        tmp_path,
        "docker-flood.sh",
        "i=0\n"
        "while [ \"$i\" -lt 80 ]; do\n"
        "  printf 'linha-%03d-abcdefghij\\n' \"$i\"\n"
        "  i=$((i + 1))\n"
        "done\n",
    )
    monkeypatch.setattr(config, "DOCKER_BIN", str(script))
    monkeypatch.setattr(streams, "MAX_COMMAND_STREAM_CHARS", 160)
    fake_app = types.SimpleNamespace(state=types.SimpleNamespace(auth=None))
    request = types.SimpleNamespace(app=fake_app, scope={"state": {}})

    async def collect():
        gen = streams._stream_command_progress(
            request,
            _pull_args("alpine:3.20"),
            success_message="ok",
            timeout=10,
        )
        return [chunk async for chunk in gen]

    body = b"".join(asyncio.run(collect()))
    events = _events(body)
    assert events
    assert events[-1][0] == "error"
    assert "limite" in events[-1][1]["message"]
    assert all(name != "done" for name, _ in events)


def test_frontend_streaming_markers_and_css():
    api_js = (PROJECT_ROOT / "static/js/api.js").read_text(encoding="utf-8")
    images_js = (PROJECT_ROOT / "static/js/pages/images.js").read_text(encoding="utf-8")
    css = (PROJECT_ROOT / "static/css/image-store.css").read_text(encoding="utf-8")

    assert "async function streamSse" in api_js
    assert 'Accept: "text/event-stream"' in api_js
    assert "response.body.getReader()" in api_js
    assert 'method = "GET"' in api_js
    assert "JSON.stringify(body)" in api_js
    assert "onProgress" in api_js
    assert "onError" in api_js
    assert "streamImageOperation" in api_js
    assert "function withAbortSignal(" in api_js
    assert "let activeAbortSignal = null;" in api_js
    assert "const effectiveSignal = signal ?? activeAbortSignal;" in api_js
    assert 'pull: (payload) => request("/api/images/pull", { method: "POST", body: payload })' in api_js
    assert 'build: (payload) => request("/api/images/build", { method: "POST", body: payload })' in api_js
    assert '"/api/images/pull/stream"' in api_js
    assert '"/api/images/build/stream"' in api_js

    for marker in (
        "function openPullModal()",
        "function openBuildModal()",
        "pullingRefs = new Set()",
        'await api.images.pull({ reference: ref, platform: "" })',
        "await api.images.pull({ reference, platform: platform.value.trim() })",
        "api.images.pullStream",
        "api.images.buildStream",
        "new AbortController()",
        "controller.abort()",
        "onProgress",
        "Cancelar",
        "function createAbortError()",
        "api.withAbortSignal(controller.signal",
        "if (controller.signal.aborted) throw createAbortError();",
    ):
        assert marker in images_js, marker

    assert images_js.count("pullingRefs.has(key)") >= 2
    assert images_js.count("pullingRefs.add(key)") >= 2
    assert images_js.count("pullingRefs.delete(key)") >= 2
    assert not re.search(r"\son(?:click|error|load|mouseover|focus)\s*=", images_js)
    for match in re.finditer(r"rawHtml\(`([^`]*)`\)", images_js):
        fragment = match.group(1)
        assert "item." not in fragment
        assert "img." not in fragment
        assert "${ref}" not in fragment

    assert css.count("{") == css.count("}")
    assert "@import" not in css
    assert "http://" not in css and "https://" not in css
    assert "url(" not in css
    for selector in (
        ".image-stream-panel",
        ".image-stream-head",
        ".image-stream-log",
        ".image-stream-cancel",
        ".image-stream-stack",
    ):
        assert selector in css, selector
