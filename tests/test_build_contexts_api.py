from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import stat
import sys
import tarfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from docker_admin import build_contexts, config
from docker_admin import main as main_module
from docker_admin.api import images as images_api
from docker_admin.docker_client import DockerError, _build_args
from docker_admin.main import create_app
from docker_admin.models import ImageBuildPayload

PROJECT_ROOT = Path(__file__).resolve().parents[1]
AUTH_ENV_KEYS = ("DOCKPILOT_AUTH", "DOCKPILOT_AUTH_USER", "DOCKPILOT_AUTH_PASSWORD")


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    for key in (
        *AUTH_ENV_KEYS,
        "DOCKPILOT_BUILD_ROOT",
        "DOCKPILOT_BUILD_CONTEXTS_DIR",
        "DOCKPILOT_DOCKER_BIN",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "PROFILES_FILE", tmp_path / "data/profiles.json")
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "data/settings.json")
    monkeypatch.setattr(config, "AUDIT_FILE", tmp_path / "data/audit.jsonl")
    monkeypatch.setattr(config, "BUILD_CONTEXTS_DIR", tmp_path / "build-contexts")
    return monkeypatch


def _read(relative: str) -> str:
    return (PROJECT_ROOT / relative).read_text(encoding="utf-8")


def _tar_bytes(entries: list[dict]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for entry in entries:
            info = tarfile.TarInfo(entry.get("name", ""))
            info.mode = entry.get("mode", 0o644)
            data = entry.get("data", b"")
            if entry.get("dir"):
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            else:
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _upload_context(entries: list[dict], filename: str = "ctx.tar.gz") -> dict:
    session = build_contexts.start_upload()
    build_contexts.write_upload_chunk(session, _tar_bytes(entries))
    return build_contexts.finish_upload(session, filename)


def _no_staging() -> bool:
    root = build_contexts.contexts_root()
    if not root.exists():
        return True
    return not [p for p in root.iterdir() if p.name.startswith((".upload-", ".tmp-"))]


def _size(headers: dict[str, str]) -> int:
    raw_headers = [
        (key.lower().encode("latin-1"), str(value).encode("latin-1"))
        for key, value in headers.items()
    ]
    request = Request({"type": "http", "headers": raw_headers})
    return images_api._context_upload_size(request)


def _upload_request(chunks, *, headers: dict[str, str], filename: str = ""):
    raw_headers = [
        (key.lower().encode("latin-1"), str(value).encode("latin-1"))
        for key, value in headers.items()
    ]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/images/contexts/upload",
        "raw_path": b"",
        "query_string": b"",
        "headers": raw_headers,
        "client": ("127.0.0.1", 12345),
        "server": ("localhost", 80),
        "root_path": "",
    }
    items = iter(chunks)

    async def receive():
        try:
            item = next(items)
        except StopIteration:
            return {"type": "http.request", "body": b"", "more_body": False}
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, tuple):
            body, more = item
        else:
            body, more = item, False
        return {"type": "http.request", "body": body, "more_body": more}

    request = Request(scope, receive)
    return images_api.upload_build_context(request, filename)


def _run_upload(chunks, *, headers: dict[str, str], filename: str = ""):
    return asyncio.run(_upload_request(chunks, headers=headers, filename=filename))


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


def _script(tmp_path, name, body):
    path = tmp_path / name
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class _FakeBuildDocker:
    def __init__(self):
        self.calls = []

    def build_image(self, tag, context, **kwargs):
        self.calls.append((tag, context, kwargs))
        return {
            "ok": True,
            "message": f"Imagem '{tag}' construída com sucesso.",
            "output": "",
            "truncated": False,
        }


# ---------------------------------------------------------------------------
# Content-Length e endpoint de upload (raw ASGI)
# ---------------------------------------------------------------------------
def test_context_upload_size_header_validation(monkeypatch):
    with pytest.raises(DockerError) as excinfo:
        _size({})
    assert excinfo.value.status_code == 411
    assert "Content-Length" in (excinfo.value.hint or "")

    for empty in ("", "   "):
        with pytest.raises(DockerError) as excinfo:
            _size({"content-length": empty})
        assert excinfo.value.status_code == 411

    for bad in (
        "abc",
        "-1",
        "+3",
        "3 4",
        "²",
        "³",
        "1.5",
        "1e3",
        "0x10",
        "1_0",
        "3,4",
    ):
        with pytest.raises(DockerError) as excinfo:
            _size({"content-length": bad})
        assert excinfo.value.status_code == 400, bad

    assert _size({"content-length": "12"}) == 12
    assert _size({"content-length": " 12 "}) == 12
    assert _size({"content-length": "000"}) == 0
    assert _size({"content-length": "00012"}) == 12
    assert _size({"content-length": "0" * 5000 + "7"}) == 7

    with monkeypatch.context() as mp:
        mp.setattr(build_contexts, "MAX_UPLOAD_BYTES", 100)
        assert _size({"content-length": "100"}) == 100
        assert _size({"content-length": "000100"}) == 100
        for huge in ("101", "0" * 20 + "101", "9" * 5000):
            with pytest.raises(DockerError) as excinfo:
                _size({"content-length": huge})
            assert excinfo.value.status_code == 413
            assert "MiB" in excinfo.value.message
            assert "menor" in (excinfo.value.hint or "")


def test_upload_raw_success_chunked_and_filename():
    payload = _tar_bytes(
        [
            {"name": "Dockerfile", "data": b"FROM alpine\n"},
            {"name": "src/app.py", "data": b"print(1)\n"},
        ]
    )
    chunks = [
        (b"", True),
        (payload[:7], True),
        (b"", True),
        (payload[7:31], True),
        (payload[31:], False),
    ]
    result = _run_upload(
        chunks,
        headers={"content-length": f"  {len(payload)}  "},
        filename="C:\\projetos\\meu app.tar.gz",
    )
    assert result["source"] == "upload"
    assert result["label"] == "meu app.tar.gz"
    assert result["files"] == 2
    assert result["bytes"] == len(b"FROM alpine\n") + len(b"print(1)\n")
    assert result["has_dockerfile"] is True
    assert result["dockerfile_content"] == "FROM alpine\n"
    package = build_contexts.contexts_root() / result["context_id"]
    assert (package / "context/src/app.py").read_bytes() == b"print(1)\n"
    assert _no_staging()

    other = _run_upload([payload], headers={"content-length": str(len(payload))})
    assert other["label"] == "upload"
    assert other["context_id"] != result["context_id"]


def test_upload_raw_errors_and_cleanup():
    root = build_contexts.contexts_root()

    with pytest.raises(DockerError) as excinfo:
        _run_upload([b"abc"], headers={})
    assert excinfo.value.status_code == 411
    assert not root.exists()

    bad_headers = {"content-length": "abc"}
    with pytest.raises(DockerError) as excinfo:
        _run_upload([b"abc"], headers=bad_headers)
    assert excinfo.value.status_code == 400
    assert not root.exists()

    with pytest.raises(DockerError) as excinfo:
        _run_upload([b"abc"], headers={"content-length": "10"})
    assert excinfo.value.status_code == 400
    assert "incompleto" in excinfo.value.message
    assert _no_staging()

    with pytest.raises(DockerError) as excinfo:
        _run_upload(
            [(b"abc", True), (b"de", False)],
            headers={"content-length": "4"},
        )
    assert excinfo.value.status_code == 400
    assert "excede o tamanho declarado" in excinfo.value.message
    assert _no_staging()

    with pytest.raises(DockerError) as excinfo:
        _run_upload([], headers={"content-length": "0"})
    assert excinfo.value.status_code == 400
    assert "inválido" in excinfo.value.message
    assert _no_staging()

    with pytest.raises(DockerError) as excinfo:
        _run_upload([b"nao e tar"], headers={"content-length": "9"})
    assert excinfo.value.status_code == 400
    assert "inválido" in excinfo.value.message
    assert _no_staging()

    class StreamAbort(BaseException):
        pass

    with pytest.raises(StreamAbort):
        _run_upload(
            [(b"ab", True), StreamAbort()],
            headers={"content-length": "4"},
        )
    assert _no_staging()

    with pytest.raises(RuntimeError, match="falha de rede"):
        _run_upload(
            [(b"ab", True), RuntimeError("falha de rede")],
            headers={"content-length": "4"},
        )
    assert _no_staging()

    with pytest.MonkeyPatch.context() as mp:
        def broken_write(_session, _chunk):
            raise DockerError("falha ao gravar", status_code=500)

        mp.setattr(build_contexts, "write_upload_chunk", broken_write)
        with pytest.raises(DockerError) as excinfo:
            _run_upload([b"abc"], headers={"content-length": "3"})
        assert excinfo.value.status_code == 500
    assert _no_staging()


def test_upload_route_through_app_bypasses_body_limit(monkeypatch):
    big = _tar_bytes([{"name": "big.bin", "data": os.urandom(1_100_000)}])
    assert len(big) > 1024 * 1024

    with TestClient(create_app()) as client:
        response = client.post(
            "/api/images/contexts/upload",
            params={"filename": "C:\\temp\\grande arquivo.tar.gz"},
            content=big,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["label"] == "grande arquivo.tar.gz"
        assert data["files"] == 1
        assert data["bytes"] == 1_100_000
        assert data["has_dockerfile"] is False

        invalid = client.post(
            "/api/images/contexts/upload",
            params={"filename": "invalido.tar.gz"},
            content=b"isto nao e um tar.gz",
            headers={"Content-Type": "application/octet-stream"},
        )
        assert invalid.status_code == 400
        assert "inválido" in invalid.json()["detail"]
        assert _no_staging()

        with monkeypatch.context() as mp:
            mp.setattr(build_contexts, "MAX_UPLOAD_BYTES", 10)
            too_big = client.post(
                "/api/images/contexts/upload",
                content=b"x" * 20,
                headers={"Content-Type": "application/octet-stream"},
            )
            assert too_big.status_code == 413
            body = too_big.json()
            assert "grande demais" in body["detail"]
            assert "menor" in body["hint"]
            assert _no_staging()

        root = build_contexts.contexts_root()
        assert len([p for p in root.iterdir() if p.name.startswith("ctx-")]) == 1


# ---------------------------------------------------------------------------
# Rotas Git, descarte e lifespan
# ---------------------------------------------------------------------------
def test_git_context_route_success_and_validation(monkeypatch):
    calls = []
    fake_result = {
        "context_id": "ctx-" + "a" * 32,
        "source": "git",
        "label": "repo.git",
        "files": 2,
        "bytes": 10,
        "created_at": "2026-05-01T12:00:00+00:00",
        "expires_at": "2026-05-01T18:00:00+00:00",
        "has_dockerfile": True,
        "dockerfile_content": "FROM alpine\n",
    }

    def fake_clone(url, ref=""):
        calls.append((url, ref))
        return dict(fake_result)

    monkeypatch.setattr(build_contexts, "clone_git_context", fake_clone)

    with TestClient(create_app()) as client:
        response = client.post(
            "/api/images/contexts/git",
            json={"url": "  https://github.com/user/repo.git  ", "ref": " feature/x "},
        )
        assert response.status_code == 200
        assert response.json() == fake_result
        assert calls[-1] == ("https://github.com/user/repo.git", "feature/x")

        without_ref = client.post(
            "/api/images/contexts/git",
            json={"url": "https://github.com/user/repo.git"},
        )
        assert without_ref.status_code == 200
        assert calls[-1] == ("https://github.com/user/repo.git", "")

        invalid_cases = [
            ({"url": "ftp://example.com/repo"}, "http:// ou https://"),
            ({"url": "https://user:pass@example.com/repo"}, "credenciais"),
            ({"url": "https://example.com/repo?x=1"}, "query string"),
            ({"url": "https://example.com/repo", "ref": "-main"}, "Referência Git inválida"),
            ({"url": "https://example.com/repo", "ref": "a..b"}, "Referência Git inválida"),
            ({"url": ""}, "Informe a URL"),
            ({}, "Field required"),
            ({"url": "https://example.com/repo", "extra": 1}, "Extra inputs"),
        ]
        for body, message in invalid_cases:
            resp = client.post("/api/images/contexts/git", json=body)
            assert resp.status_code == 422, body
            assert message in resp.json()["detail"], body
        assert len(calls) == 2


def test_git_context_route_propagates_docker_errors(monkeypatch):
    for status, detail, hint in (
        (400, "Não foi possível clonar o repositório Git.", "Verifique a URL."),
        (500, "Git não encontrado no servidor.", "Instale o git."),
        (504, "Tempo limite excedido ao clonar o repositório Git.", "Tente novamente."),
    ):
        def failing_clone(url, ref="", _status=status, _detail=detail, _hint=hint):
            raise DockerError(_detail, status_code=_status, hint=_hint)

        monkeypatch.setattr(build_contexts, "clone_git_context", failing_clone)
        with TestClient(create_app()) as client:
            response = client.post(
                "/api/images/contexts/git",
                json={"url": "https://github.com/user/repo.git"},
            )
        assert response.status_code == status
        payload = response.json()
        assert payload["detail"] == detail
        assert payload["hint"] == hint


def test_delete_context_route_and_errors():
    context_id = _upload_context([{"name": "a.txt", "data": b"x"}])["context_id"]
    package = build_contexts.contexts_root() / context_id

    with TestClient(create_app()) as client:
        response = client.delete(f"/api/images/contexts/{context_id}")
        assert response.status_code == 200
        assert response.json() == {
            "ok": True,
            "context_id": context_id,
            "message": "Contexto de build descartado.",
        }
        assert not package.exists()

        missing = client.delete(f"/api/images/contexts/{context_id}")
        assert missing.status_code == 404
        assert missing.json()["detail"] == "Contexto de build não encontrado."

        invalid = client.delete("/api/images/contexts/invalido")
        assert invalid.status_code == 400
        assert invalid.json()["detail"] == "Identificador de contexto inválido."


def test_lifespan_runs_real_cleanup():
    root = build_contexts.contexts_root()
    now = datetime.now(timezone.utc)
    expired = root / ("ctx-" + "a" * 32)
    (expired / "context").mkdir(parents=True)
    (expired / "meta.json").write_text(
        json.dumps({"context_id": expired.name, "expires_at": "2020-01-01T00:00:00+00:00"}),
        encoding="utf-8",
    )
    valid = root / ("ctx-" + "b" * 32)
    (valid / "context").mkdir(parents=True)
    (valid / "meta.json").write_text(
        json.dumps(
            {
                "context_id": valid.name,
                "expires_at": (now + timedelta(hours=1)).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    old_staging = root / ".upload-old"
    old_staging.mkdir()
    old_time = (now - timedelta(hours=2)).timestamp()
    os.utime(old_staging, (old_time, old_time))
    recent_staging = root / ".tmp-new"
    recent_staging.mkdir()

    with TestClient(create_app()):
        pass

    assert not expired.exists()
    assert not old_staging.exists()
    assert valid.is_dir()
    assert recent_staging.is_dir()
    assert (config.DATA_DIR).is_dir()


def test_lifespan_cleanup_uses_threadpool_and_failure_is_nonfatal(monkeypatch, caplog):
    seen = {}

    def fake_cleanup():
        seen["thread"] = threading.get_ident()
        seen["calls"] = seen.get("calls", 0) + 1
        return 0

    monkeypatch.setattr(build_contexts, "cleanup_expired", fake_cleanup)

    async def runner():
        loop_thread = threading.get_ident()
        async with main_module.lifespan(create_app()):
            seen["inside"] = True
        return loop_thread

    loop_thread = asyncio.run(runner())
    assert seen["calls"] == 1
    assert seen["inside"] is True
    assert seen["thread"] != loop_thread

    def failing_cleanup():
        raise RuntimeError("falha simulada")

    monkeypatch.setattr(build_contexts, "cleanup_expired", failing_cleanup)
    with caplog.at_level(logging.WARNING, logger="dockpilot"):

        async def failing_runner():
            async with main_module.lifespan(create_app()):
                return "ok"

        assert asyncio.run(failing_runner()) == "ok"
    assert any(
        record.getMessage()
        == "Falha ao limpar contextos de build expirados (RuntimeError)."
        for record in caplog.records
    )


# ---------------------------------------------------------------------------
# Build gerenciado (bloqueante e SSE)
# ---------------------------------------------------------------------------
def test_prepare_build_target_unit(monkeypatch):
    calls = []

    def fake_prepare(context_id, *, dockerfile="", dockerfile_content=None):
        calls.append((context_id, dockerfile, dockerfile_content))
        return "/resolvido", "docker/App.Dockerfile"

    monkeypatch.setattr(build_contexts, "prepare_managed_build", fake_prepare)

    managed = ImageBuildPayload(
        tag="app:1",
        context_id="ctx-" + "a" * 32,
        dockerfile="docker/App.Dockerfile",
        dockerfile_content="FROM alpine\n",
    )
    assert images_api._prepare_build_target(managed) == (
        "/resolvido",
        "docker/App.Dockerfile",
    )
    assert calls == [
        ("ctx-" + "a" * 32, "docker/App.Dockerfile", "FROM alpine\n")
    ]

    legacy = ImageBuildPayload(tag="app:1", context="/tmp/legado", dockerfile="Dockerfile")
    assert images_api._prepare_build_target(legacy) == ("/tmp/legado", "Dockerfile")
    assert len(calls) == 1

    source = _read("docker_admin/api/images.py")
    assert "context, dockerfile = await run_in_threadpool(_prepare_build_target, payload)" in source


def test_blocking_build_route_managed_and_legacy(monkeypatch, tmp_path):
    fake = _FakeBuildDocker()
    monkeypatch.setattr(images_api, "docker", fake)
    root = build_contexts.contexts_root()

    first = _upload_context(
        [
            {"name": "Dockerfile", "data": b"FROM old\n"},
            {"name": "app.txt", "data": b"oi"},
        ]
    )
    context_id = first["context_id"]
    context_dir = (root / context_id / "context").resolve()
    second = _upload_context([{"name": "app.txt", "data": b"x"}])
    second_id = second["context_id"]

    with TestClient(create_app()) as client:
        response = client.post(
            "/api/images/build",
            json={"tag": "app:1", "context_id": context_id},
        )
        assert response.status_code == 200, response.text
        assert response.json()["ok"] is True
        tag, context_arg, kwargs = fake.calls[-1]
        assert tag == "app:1"
        assert context_arg == str(context_dir)
        assert kwargs["dockerfile"] == ""
        assert kwargs["build_args"] == {}
        assert kwargs["no_cache"] is False and kwargs["pull"] is False
        assert kwargs["target"] == "" and kwargs["network"] == ""
        assert kwargs["labels"] == {} and kwargs["extra_hosts"] == []
        assert kwargs["cache_from"] == [] and kwargs["cache_to"] == ""
        assert kwargs["no_cache_filter"] == ""

        inline_nested = client.post(
            "/api/images/build",
            json={
                "tag": "app:2",
                "context_id": context_id,
                "dockerfile": "docker/App.Dockerfile",
                "dockerfile_content": "FROM inline\n",
            },
        )
        assert inline_nested.status_code == 200
        tag, context_arg, kwargs = fake.calls[-1]
        assert tag == "app:2"
        assert context_arg == str(context_dir)
        assert kwargs["dockerfile"] == "docker/App.Dockerfile"
        nested_file = context_dir / "docker/App.Dockerfile"
        assert nested_file.read_text(encoding="utf-8") == "FROM inline\n"
        assert not [p for p in nested_file.parent.iterdir() if p.name.startswith(".dockerfile-")]

        inline_default = client.post(
            "/api/images/build",
            json={
                "tag": "app:3",
                "context_id": second_id,
                "dockerfile_content": "FROM default\n",
            },
        )
        assert inline_default.status_code == 200
        tag, context_arg, kwargs = fake.calls[-1]
        assert tag == "app:3"
        assert kwargs["dockerfile"] == "Dockerfile"
        assert (root / second_id / "context/Dockerfile").read_text(encoding="utf-8") == "FROM default\n"
        stored = build_contexts.get_context(second_id)
        assert stored["has_dockerfile"] is True
        assert stored["dockerfile_content"] == "FROM default\n"

        legacy = client.post(
            "/api/images/build",
            json={"tag": "app:4", "context": "/caminho/legado", "dockerfile": "Dockerfile"},
        )
        assert legacy.status_code == 200
        tag, context_arg, kwargs = fake.calls[-1]
        assert (tag, context_arg, kwargs["dockerfile"]) == (
            "app:4",
            "/caminho/legado",
            "Dockerfile",
        )

        legacy_default = client.post(
            "/api/images/build",
            json={"tag": "app:5", "context": "/caminho/legado"},
        )
        assert legacy_default.status_code == 200
        tag, context_arg, kwargs = fake.calls[-1]
        assert (tag, context_arg, kwargs["dockerfile"]) == ("app:5", "/caminho/legado", "")

        baseline = len(fake.calls)
        missing_id = "ctx-" + "0" * 32
        error_cases = [
            (
                {"tag": "app:x", "context_id": missing_id},
                404,
                "não encontrado ou expirado",
            ),
            (
                {"tag": "app:x", "context_id": "invalido"},
                400,
                "Identificador de contexto inválido.",
            ),
            (
                {"tag": "app:x", "context_id": context_id, "dockerfile": "../fora"},
                400,
                "Caminho do Dockerfile inválido.",
            ),
            (
                {"tag": "app:x", "context": "/tmp", "dockerfile_content": "FROM x\n"},
                422,
                "contexto gerenciado",
            ),
            (
                {"tag": "app:x", "context": "/tmp", "context_id": context_id},
                422,
                "não ambos",
            ),
            (
                {"tag": "app:x"},
                422,
                "Informe o diretório de contexto do build.",
            ),
            (
                {"tag": "app:x", "context_id": context_id, "dockerfile_content": "   \n"},
                422,
                "não pode ficar vazio",
            ),
            (
                {"tag": "app:x", "context_id": context_id, "dockerfile_content": "FROM\x00x"},
                422,
                "controle",
            ),
            (
                {
                    "tag": "app:x",
                    "context_id": context_id,
                    "dockerfile_content": "a" * (256 * 1024 + 1),
                },
                422,
                "256 KiB",
            ),
        ]
        for body, status, message in error_cases:
            resp = client.post("/api/images/build", json=body)
            assert resp.status_code == status, (body, resp.text)
            assert message in resp.json()["detail"], (body, resp.json())
            assert len(fake.calls) == baseline, body

        expired = _upload_context([{"name": "Dockerfile", "data": b"FROM x\n"}])
        expired_id = expired["context_id"]
        package = root / expired_id
        meta_path = package / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["expires_at"] = "2020-01-01T00:00:00+00:00"
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        expired_resp = client.post(
            "/api/images/build",
            json={"tag": "app:x", "context_id": expired_id},
        )
        assert expired_resp.status_code == 404
        assert "não encontrado ou expirado" in expired_resp.json()["detail"]
        assert not package.exists()
        assert len(fake.calls) == baseline

        outside_builds = tmp_path / "outro-build"
        outside_builds.mkdir()
        with monkeypatch.context() as mp:
            mp.setenv("DOCKPILOT_BUILD_ROOT", str(outside_builds))
            blocked = client.post(
                "/api/images/build",
                json={"tag": "app:x", "context_id": context_id},
            )
        assert blocked.status_code == 500
        assert "DOCKPILOT_BUILD_CONTEXTS_DIR" in (blocked.json().get("hint") or "")
        assert len(fake.calls) == baseline


def test_build_stream_managed_context_and_pre_validation(monkeypatch, tmp_path):
    args_file = tmp_path / "stream-args.txt"
    script = _script(
        tmp_path,
        "docker-build.sh",
        f"printf '%s\\n' \"$@\" > '{args_file}'\n"
        "printf '#1 [1/2] FROM alpine\\n'\n"
        "printf '#1 DONE 0.1s\\n'\n"
        "exit 0\n",
    )
    monkeypatch.setattr(config, "DOCKER_BIN", str(script))
    root = build_contexts.contexts_root()

    uploaded = _upload_context(
        [
            {"name": "Dockerfile", "data": b"FROM old\n"},
            {"name": "app.txt", "data": b"oi"},
        ]
    )
    context_id = uploaded["context_id"]
    context_dir = (root / context_id / "context").resolve()

    with TestClient(create_app()) as client:
        with client.stream(
            "POST",
            "/api/images/build/stream",
            json={
                "tag": "app:stream",
                "context_id": context_id,
                "dockerfile": "sub/App.Dockerfile",
                "dockerfile_content": "FROM stream\n",
            },
        ) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            body = response.read()
        events = _events(body)
        assert events[-1][0] == "done"
        assert events[-1][1]["ok"] is True
        assert (context_dir / "sub/App.Dockerfile").read_text(encoding="utf-8") == "FROM stream\n"

        expected_args = _build_args(
            "app:stream",
            str(context_dir),
            dockerfile="sub/App.Dockerfile",
        )
        assert args_file.read_text(encoding="utf-8").splitlines() == expected_args
        recorded = args_file.read_text(encoding="utf-8").splitlines()
        assert "-f" in recorded
        assert recorded[recorded.index("-f") + 1] == str((context_dir / "sub/App.Dockerfile").resolve())

        args_file.unlink()
        with client.stream(
            "POST",
            "/api/images/build/stream",
            json={"tag": "app:default", "context_id": context_id},
        ) as response:
            assert response.status_code == 200
            body = response.read()
        assert _events(body)[-1][0] == "done"
        assert args_file.read_text(encoding="utf-8").splitlines() == _build_args(
            "app:default",
            str(context_dir),
        )
        assert "-f" not in args_file.read_text(encoding="utf-8").splitlines()

        # Erros de preparo acontecem antes de abrir o stream e não executam o Docker.
        args_file.unlink(missing_ok=True)
        pre_errors = [
            (
                {"tag": "app:x", "context_id": "ctx-" + "0" * 32},
                404,
                "não encontrado ou expirado",
            ),
            (
                {"tag": "app:x", "context_id": context_id, "dockerfile": "../fora"},
                400,
                "Caminho do Dockerfile inválido.",
            ),
            (
                {"tag": "app:x", "context_id": context_id, "dockerfile_content": "  \n"},
                422,
                "não pode ficar vazio",
            ),
            (
                {"tag": "app:x", "context": "/tmp", "context_id": context_id},
                422,
                "não ambos",
            ),
            (
                {"tag": "app:x"},
                422,
                "Informe o diretório de contexto do build.",
            ),
        ]
        for payload, status, message in pre_errors:
            response = client.post("/api/images/build/stream", json=payload)
            assert response.status_code == status, (payload, response.text)
            assert response.headers["content-type"].startswith("application/json")
            assert message in response.json()["detail"], payload
            assert not args_file.exists(), payload

        outside_builds = tmp_path / "outro-build-stream"
        outside_builds.mkdir()
        with monkeypatch.context() as mp:
            mp.setenv("DOCKPILOT_BUILD_ROOT", str(outside_builds))
            blocked = client.post(
                "/api/images/build/stream",
                json={"tag": "app:x", "context_id": context_id},
            )
        assert blocked.status_code == 500
        assert blocked.headers["content-type"].startswith("application/json")
        assert "DOCKPILOT_BUILD_CONTEXTS_DIR" in (blocked.json().get("hint") or "")
        assert not args_file.exists()


# ---------------------------------------------------------------------------
# Contratos estáticos do frontend e CSS
# ---------------------------------------------------------------------------
def test_build_context_frontend_api_contract():
    api_js = _read("static/js/api.js")
    assert "uploadFileWithProgress:" in api_js
    assert "uploadFileWithProgress:" in api_js[api_js.index("files:"):api_js.index("images:")]

    start = api_js.index("uploadBuildContext:")
    end = api_js.index("createGitContext:", start)
    block = api_js[start:end]
    for marker in (
        "uploadBuildContext: (file, { filename = \"\", onProgress, signal } = {}) =>",
        "new XMLHttpRequest()",
        "signal?.aborted",
        "abortUploadError()",
        "/api/images/contexts/upload${qs({ filename: uploadName })}",
        "xhr.setRequestHeader(\"Accept\", \"application/json\")",
        "xhr.setRequestHeader(\"Content-Type\", \"application/octet-stream\")",
        "xhr.responseType = \"text\"",
        "xhr.upload.onprogress = (event) => {",
        "onProgress?.({ loaded, total, percent })",
        "xhr.onload = () => {",
        "xhr.onerror = () => {",
        "xhr.onabort = () => {",
        "xhr.abort()",
        "addEventListener(\"abort\", onAbortSignal, { once: true })",
        "removeEventListener?.(\"abort\", onAbortSignal)",
        "xhr.status === 401",
        "redirectingToLogin",
        "window.location.assign(\"/login\")",
        "new ApiError(message, {",
        "status: xhr.status",
        "hint: data?.hint || \"\"",
        "xhr.send(file)",
    ):
        assert marker in block, marker

    tail = api_js[end:]
    for marker in (
        "createGitContext: (payload) =>",
        "request(\"/api/images/contexts/git\", { method: \"POST\", body: payload })",
        "deleteContext: (contextId) =>",
        "request(`/api/images/contexts/${enc(contextId)}`, { method: \"DELETE\" })",
    ):
        assert marker in tail, marker


def test_build_context_frontend_modal_contract():
    images_js = _read("static/js/pages/images.js")
    for marker in (
        "const BUILD_CONTEXT_MAX_UPLOAD_BYTES = 64 * 1024 * 1024;",
        "const BUILD_DOCKERFILE_MAX_BYTES = 256 * 1024;",
        "function hasInvalidDockerfileControl(value) {",
        "onClose: () => {\n        cleanupBuildContext();\n      },",
        "function deleteContextBestEffort(contextId) {",
        "api.images.deleteContext(contextId)",
        "function cleanupBuildContext() {",
        "controller.abort()",
        "function renderUploadProgress(progress, file, complete = false) {",
        "function renderManagedContext() {",
        "function setContextSource(source) {",
        "async function discardManagedContext() {",
        "await api.images.deleteContext(current.context_id)",
        "error?.status !== 404",
        "async function startUpload() {",
        "const controller = new AbortController();",
        "api.images.uploadBuildContext(file, {",
        "filename: file.name,",
        "signal: controller.signal,",
        "onProgress: (progress) => {",
        "O arquivo excede o limite de 64 MiB.",
        "if (modal.closed) {\n          deleteContextBestEffort(res?.context_id);\n          return;\n        }",
        "async function cloneContext() {",
        "/^https?:\\/\\//i.test(url)",
        "A URL do repositório deve usar http:// ou https://.",
        "api.images.createGitContext({ url, ref })",
        "if (contextSource !== \"server\") setContextSource(\"server\");",
        "updatePreview();",
        "context: managed ? contextId : contextInput.value.trim(),",
        "contextId,",
        "managed,",
        "source: contextSource,",
        "dockerfileContent: managed ? String(dockerfileEditor?.value || \"\") : \"\",",
        "if (form.managed) {\n        payload.context = \"\";\n        payload.context_id = form.contextId;",
        "if (form.dockerfileContent && form.dockerfileContent.trim()) {\n          payload.dockerfile_content = form.dockerfileContent;\n        }",
        "No contexto gerenciado, use um Dockerfile com caminho relativo dentro do contexto.",
        "O conteúdo do Dockerfile excede o limite de 256 KiB.",
        "O conteúdo do Dockerfile contém caracteres de controle inválidos.",
        "recordBuildHistory({ ...payload, createdAt: new Date().toISOString() });",
        "const contextLabel = entry.context || \"(contexto gerenciado)\";",
        "if (!tag || !context) return null;",
        "renderManagedContext();",
        "setContextSource(\"server\");",
    ):
        assert marker in images_js, marker

    assert images_js.count("if (modal.closed)") >= 2

    modal = images_js[images_js.index("function openBuildModal() {"):]
    for marker in (
        'class="build-source-selector" role="radiogroup" aria-label="Origem do contexto do build"',
        'name="build-context-source" value="server" checked',
        'name="build-context-source" value="upload"',
        'name="build-context-source" value="git"',
        'class="field full build-source-pane js-build-server-context" data-build-pane="server"',
        'data-build-pane="upload" hidden',
        'data-build-pane="git" hidden',
        'id="build-context-file" class="input build-file-input" type="file" accept=".tar.gz,.tgz,application/gzip,application/x-gzip"',
        'data-build-action="upload-context"',
        'data-build-action="cancel-upload" hidden',
        'data-build-action="clone-context"',
        'class="build-upload-progress" hidden',
        'js-build-upload-bar',
        'js-build-upload-progress-text',
        'js-build-upload-alert',
        'id="build-context-git-url"',
        'id="build-context-git-ref"',
        'js-build-git-alert',
        'class="field full build-managed js-build-managed" hidden',
        'js-build-managed-summary',
        'js-build-managed-alert',
        'id="build-dockerfile-editor"',
        'class="textarea mono build-dockerfile-editor"',
        'data-build-action="discard-context"',
        'class="build-context-card" role="status"',
        'sourceLabel = managedContext.source === "git" ? "Git" : "Upload .tar.gz"',
        'Dockerfile incluído',
        'Sem Dockerfile',
        'Nenhum contexto gerenciado ativo. Envie um arquivo .tar.gz ou clone um repositório Git.',
        'uploadController?.abort()',
    ):
        assert marker in modal, marker

    # Histórico não persiste contexto vazio (builds gerenciados).
    start = images_js.index("function sanitizeBuildHistoryEntry(raw) {")
    end = images_js.index("function loadBuildHistory() {", start)
    sanitize = images_js[start:end]
    assert "const context = buildClean(raw.context, 4096);" in sanitize
    assert "if (!tag || !context) return null;" in sanitize


def test_build_context_css_contract():
    css = _read("static/css/image-store.css")
    for marker in (
        ".build-modal [hidden] {\n  display: none !important;\n}",
        ".build-source-selector {",
        ".build-source-option {",
        ".build-source-option input:checked + span {",
        ".build-source-pane {",
        ".build-upload-row {",
        ".build-upload-progress {",
        ".build-upload-track {",
        ".build-upload-bar {",
        ".build-managed {",
        ".build-managed-head {",
        ".build-context-card {",
        ".build-context-card-main {",
        ".build-context-meta {",
        ".build-context-meta code {",
        ".build-context-expiry {",
        ".build-context-empty {",
        ".build-dockerfile-editor {",
        ".build-file-input {",
        "@media (max-width: 820px)",
        "@media (max-width: 640px)",
        ".build-source-selector {\n    grid-template-columns: minmax(0, 1fr);\n  }",
        ".build-context-card {\n    align-items: flex-start;\n    flex-direction: column;\n  }",
        ".build-file-input {\n    flex-basis: 100%;\n  }",
    ):
        assert marker in css, marker
    assert "url(" not in css
    assert "@import" not in css
    assert css.count("{") == css.count("}")


# === APPEND_MARKER ===
