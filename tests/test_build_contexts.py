from __future__ import annotations

import io
import json
import os
import secrets
import shutil
import stat
import sys
import tarfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from docker_admin import build_contexts, config
from docker_admin.audit import describe_action
from docker_admin.docker_client import DockerError
from docker_admin.models import (
    BuildContextGitPayload,
    ImageBuildPayload,
    MAX_CONTEXT_ID,
    MAX_DOCKERFILE_CONTENT_BYTES,
    validate_build_context_git_ref,
    validate_build_context_git_url,
)

AUTH_ENV_KEYS = ("DOCKPILOT_AUTH", "DOCKPILOT_AUTH_USER", "DOCKPILOT_AUTH_PASSWORD")
MAX_CONTEXT = 64 * 1024 * 1024


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    for key in (*AUTH_ENV_KEYS, "DOCKPILOT_BUILD_ROOT", "DOCKPILOT_BUILD_CONTEXTS_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(config, "BUILD_CONTEXTS_DIR", tmp_path / "build-contexts")
    return monkeypatch


def _tar_bytes(entries: list[dict]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for entry in entries:
            kind = entry.get("type", "file")
            info = tarfile.TarInfo(entry.get("name", ""))
            info.mode = entry.get("mode", 0o644)
            data = entry.get("data", b"")
            if kind == "file":
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            elif kind == "dir":
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            elif kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = entry.get("linkname", "/etc/passwd")
                archive.addfile(info)
            elif kind == "hardlink":
                info.type = tarfile.LNKTYPE
                info.linkname = entry.get("linkname", "a.txt")
                archive.addfile(info)
            elif kind == "fifo":
                info.type = tarfile.FIFOTYPE
                archive.addfile(info)
            elif kind == "char":
                info.type = tarfile.CHRTYPE
                info.devmajor = 1
                info.devminor = 3
                archive.addfile(info)
            elif kind == "block":
                info.type = tarfile.BLKTYPE
                info.devmajor = 8
                info.devminor = 0
                archive.addfile(info)
            elif kind == "unknown":
                info.type = b"Z"
                archive.addfile(info)
            else:
                raise AssertionError(f"tipo desconhecido: {kind}")
    return buffer.getvalue()


def _upload(payload: bytes, *, filename: str = "projeto.tar.gz") -> dict:
    session = build_contexts.start_upload()
    build_contexts.write_upload_chunk(session, payload)
    return build_contexts.finish_upload(session, filename)


def _root() -> Path:
    return build_contexts.contexts_root()


# ---------------------------------------------------------------------------
# Modelos, validadores e auditoria
# ---------------------------------------------------------------------------
def test_git_url_validator_accepts_http_https_and_normalizes():
    for value, expected in (
        ("https://github.com/user/repo.git", "https://github.com/user/repo.git"),
        ("  http://git.example/repo  ", "http://git.example/repo"),
        ("https://git.example:8443/grupo/sub/repo.git", "https://git.example:8443/grupo/sub/repo.git"),
        ("HTTPS://GitHub.com/User/Repo", "HTTPS://GitHub.com/User/Repo"),
    ):
        assert validate_build_context_git_url(value) == expected

    payload = BuildContextGitPayload(url=" https://github.com/u/r.git ", ref=" main ")
    assert payload.url == "https://github.com/u/r.git"
    assert payload.ref == "main"
    assert BuildContextGitPayload(url="https://github.com/u/r").ref == ""


def test_git_url_validator_rejects_invalid_values():
    cases = {
        "": "Informe a URL do repositório Git.",
        "   ": "Informe a URL do repositório Git.",
        None: "Informe a URL do repositório Git.",
        "ftp://example.com/repo": "http:// ou https://",
        "ssh://git@example.com/repo": "http:// ou https://",
        "file:///tmp/repo": "http:// ou https://",
        "git@github.com:u/r.git": "http:// ou https://",
        "https://user:pass@example.com/repo": "credenciais",
        "https://user@example.com/repo": "credenciais",
        "https://example.com/repo?x=1": "query string ou fragmento",
        "https://example.com/repo#main": "query string ou fragmento",
        "https://example.com/repo?": "query string ou fragmento",
        "https://example.com/repo#": "query string ou fragmento",
        "https://example.com": "URL do repositório Git inválida.",
        "https://example.com/": "URL do repositório Git inválida.",
        "https:///repo": "URL do repositório Git inválida.",
        "https://example.com:notaport/repo": "URL do repositório Git inválida.",
        "https://example.com/a b": "URL do repositório Git inválida.",
        "https://example.com/a\\b": "URL do repositório Git inválida.",
        "https://example.com/re\npo": "URL do repositório Git inválida.",
        "https://example.com/re\x7fpo": "URL do repositório Git inválida.",
        "https://example.com/" + "a" * 2050: "URL do repositório Git inválida.",
    }
    for value, message in cases.items():
        with pytest.raises(ValueError) as excinfo:
            validate_build_context_git_url(value)
        assert message in str(excinfo.value), value


def test_git_ref_validator_accepts_and_rejects():
    for value, expected in (
        ("", ""),
        ("   ", ""),
        (None, ""),
        ("main", "main"),
        ("  v1.2.3  ", "v1.2.3"),
        ("feature/minha-branch", "feature/minha-branch"),
        ("release/2026.01", "release/2026.01"),
        ("_under_score", "_under_score"),
        ("a" * 256, "a" * 256),
    ):
        assert validate_build_context_git_ref(value) == expected

    bad = [
        "-main",
        "main branch",
        "a..b",
        "@{0}",
        "a//b",
        "release/.hidden",
        ".hidden",
        "main.",
        ".",
        "..",
        "@",
        "main.lock",
        "dir/name.lock",
        "a~1",
        "a^1",
        "a:b",
        "a?b",
        "a*b",
        "a[b",
        "a\\b",
        "/main",
        "main/",
        "ma\x00in",
        "ma\tin",
        "ma\x7fin",
        "a" * 257,
    ]
    for value in bad:
        with pytest.raises(ValueError, match="Referência Git inválida"):
            validate_build_context_git_ref(value)

    for ref in ("-main", "a b", "a" * 257):
        with pytest.raises(ValidationError):
            BuildContextGitPayload(url="https://example.com/repo", ref=ref)


def test_git_payload_is_strict():
    with pytest.raises(ValidationError):
        BuildContextGitPayload(url="https://example.com/repo", extra="x")
    with pytest.raises(ValidationError):
        BuildContextGitPayload()
    # O validador normaliza valores escalares antes de validar o texto.
    assert BuildContextGitPayload(url="https://example.com/repo", ref=123).ref == "123"


def test_build_payload_managed_and_legacy_contract():
    legacy = ImageBuildPayload(tag="app:1", context=" /tmp/ctx ", dockerfile=" Dockerfile ")
    assert legacy.context == "/tmp/ctx"
    assert legacy.context_id == ""
    assert legacy.dockerfile == "Dockerfile"
    assert legacy.dockerfile_content is None

    managed = ImageBuildPayload(
        tag="app:1",
        context_id="ctx-" + "a" * 32,
        dockerfile=" docker/Dockerfile ",
        dockerfile_content="FROM alpine\n",
    )
    assert managed.context == ""
    assert managed.dockerfile == "docker/Dockerfile"
    assert managed.dockerfile_content == "FROM alpine\n"

    minimal = ImageBuildPayload(tag="app:1", context_id="ctx-" + "b" * 32)
    assert minimal.dockerfile == "" and minimal.dockerfile_content is None

    with pytest.raises(ValidationError, match="Informe o diretório de contexto do build."):
        ImageBuildPayload(tag="app:1")
    with pytest.raises(ValidationError, match="não ambos"):
        ImageBuildPayload(tag="app:1", context="/tmp", context_id="ctx-" + "a" * 32)
    with pytest.raises(ValidationError, match="contexto gerenciado"):
        ImageBuildPayload(tag="app:1", context="/tmp", dockerfile_content="FROM alpine\n")
    with pytest.raises(ValidationError, match="contexto gerenciado"):
        ImageBuildPayload(tag="app:1", context="/tmp", dockerfile="Dockerfile", dockerfile_content="FROM alpine")


def test_build_payload_context_id_validation():
    valid = ImageBuildPayload(tag="app:1", context_id=" qualquer-valor ")
    assert valid.context_id == "qualquer-valor"
    for bad in ("a" * (MAX_CONTEXT_ID + 1), "a\x00b", "a\nb", "a\x7fb"):
        with pytest.raises(ValidationError):
            ImageBuildPayload(tag="app:1", context_id=bad)
    # Qualquer string curta passa no Pydantic; a validação do ID fica no backend.
    assert ImageBuildPayload(tag="app:1", context_id="invalido").context_id == "invalido"
    assert ImageBuildPayload(tag="app:1", context_id=123).context_id == "123"


def test_build_payload_dockerfile_content_validation():
    content = "FROM alpine\nRUN echo ok\r\n\t# tab\n"
    payload = ImageBuildPayload(tag="app:1", context_id="ctx-" + "a" * 32, dockerfile_content=content)
    assert payload.dockerfile_content == content

    trailing = "  FROM alpine  \n"
    assert ImageBuildPayload(
        tag="app:1", context_id="ctx-" + "a" * 32, dockerfile_content=trailing
    ).dockerfile_content == trailing

    for bad in ("", "   \n\t "):
        with pytest.raises(ValidationError, match="não pode ficar vazio"):
            ImageBuildPayload(tag="app:1", context_id="ctx-" + "a" * 32, dockerfile_content=bad)
    for bad in ("FROM alpine\x00", "FROM\x01 alpine", "FROM\x7f alpine", "FROM\x0b"):
        with pytest.raises(ValidationError, match="controle"):
            ImageBuildPayload(tag="app:1", context_id="ctx-" + "a" * 32, dockerfile_content=bad)
    with pytest.raises(ValidationError, match="texto"):
        ImageBuildPayload(tag="app:1", context_id="ctx-" + "a" * 32, dockerfile_content=123)
    with pytest.raises(ValidationError, match="texto"):
        ImageBuildPayload(tag="app:1", context_id="ctx-" + "a" * 32, dockerfile_content=["FROM alpine"])
    with pytest.raises(ValidationError, match="256 KiB"):
        ImageBuildPayload(
            tag="app:1", context_id="ctx-" + "a" * 32, dockerfile_content="a" * (MAX_DOCKERFILE_CONTENT_BYTES + 1)
        )
    with pytest.raises(ValidationError, match="inválidos"):
        ImageBuildPayload(tag="app:1", context_id="ctx-" + "a" * 32, dockerfile_content="\ud800")


def test_audit_describe_action_for_build_contexts():
    assert describe_action("POST", "/api/images/contexts/upload") == (
        "image.context.upload",
        "images",
    )
    assert describe_action("POST", "/api/images/contexts/git") == (
        "image.context.git",
        "images",
    )
    assert describe_action("DELETE", "/api/images/contexts/ctx-" + "a" * 32) == (
        "image.context.delete",
        "images",
    )
    assert describe_action("GET", "/api/images/contexts/git") != ("image.context.git", "images")


def test_sanitize_label_and_validate_context_id():
    assert build_contexts.sanitize_label("C:\\Users\\ana\\projeto.tar.gz") == "projeto.tar.gz"
    assert build_contexts.sanitize_label("/tmp/a/b.tar.gz") == "b.tar.gz"
    assert build_contexts.sanitize_label("  meu\n\x00\x7f  arquivo  ") == "meu arquivo"
    assert build_contexts.sanitize_label("") == "upload"
    assert build_contexts.sanitize_label(None, "git") == "git"
    long_label = "x" * 200
    assert build_contexts.sanitize_label(long_label) == "x" * 120
    assert build_contexts.sanitize_label("x" * 119 + "  y") == ("x" * 119 + "  y")[:120].rstrip()

    valid_id = "ctx-" + "0123456789abcdef" * 2
    assert build_contexts.validate_context_id(f" {valid_id} ") == valid_id
    for bad in ("", None, "ctx-abc", "ctx-" + "G" * 32, "../ctx-" + "a" * 32, "ctx-" + "a" * 31):
        with pytest.raises(DockerError) as excinfo:
            build_contexts.validate_context_id(bad)
        assert excinfo.value.status_code == 400


def test_validate_relative_dockerfile():
    assert build_contexts.validate_relative_dockerfile(" ./Dockerfile ") == "Dockerfile"
    assert build_contexts.validate_relative_dockerfile("docker/prod.Dockerfile") == "docker/prod.Dockerfile"
    assert build_contexts.validate_relative_dockerfile("././a/b") == "a/b"
    assert build_contexts.validate_relative_dockerfile("a" * 4096) == "a" * 4096

    for bad in (
        "",
        "   ",
        None,
        "/etc/Dockerfile",
        "C:/Dockerfile",
        "C:\\Dockerfile",
        "a\\b",
        "a//b",
        "a/./b",
        "a/../b",
        "..",
        "a\x00b",
        "a\nb",
        "a\tb",
        "a\x7fb",
        "a" * 4097,
        "/".join(["d"] * 33),
    ):
        with pytest.raises(DockerError) as excinfo:
            build_contexts.validate_relative_dockerfile(bad)
        assert excinfo.value.status_code == 400


# ---------------------------------------------------------------------------
# Extração de tar e upload
# ---------------------------------------------------------------------------
def test_parse_member_parts_valid_and_invalid():
    assert build_contexts._parse_member_parts("a/b.txt", is_dir=False) == ["a", "b.txt"]
    assert build_contexts._parse_member_parts("./a/b.txt", is_dir=False) == ["a", "b.txt"]
    assert build_contexts._parse_member_parts("././a", is_dir=False) == ["a"]
    assert build_contexts._parse_member_parts("a/b/", is_dir=True) == ["a", "b"]
    for empty in ("", ".", "./", "./."):
        assert build_contexts._parse_member_parts(empty, is_dir=True) == []

    for name in ("../x", "a/../x", "/abs", "C:/x", "c:x", "a\\b", "a//b", "a/./b", "a\x00b", "a/b/"):
        with pytest.raises(DockerError) as excinfo:
            build_contexts._parse_member_parts(name, is_dir=False)
        assert excinfo.value.status_code == 400, name

    depth32 = "/".join(["d"] * 32)
    assert len(build_contexts._parse_member_parts(depth32, is_dir=False)) == 32
    with pytest.raises(DockerError) as excinfo:
        build_contexts._parse_member_parts(depth32 + "/x", is_dir=False)
    assert excinfo.value.status_code == 413
    with pytest.raises(DockerError) as excinfo:
        build_contexts._parse_member_parts("/".join(["d"] * 33) + "/", is_dir=True)
    assert excinfo.value.status_code == 413


def test_extract_tar_extracts_files_dirs_and_permissions(tmp_path):
    padding = b"x" * 12345
    archive = _tar_bytes(
        [
            {"name": "./", "type": "dir"},
            {"name": ".", "type": "dir"},
            {"name": "app/", "type": "dir", "mode": 0o700},
            {"name": "app/run.sh", "data": b"#!/bin/sh\n", "mode": 0o700},
            {"name": "./app/index.html", "data": b"<h1>ok</h1>", "mode": 0o600},
            {"name": "deep/sub/file.bin", "data": padding, "mode": 0o640},
            {"name": "empty.txt", "data": b"", "mode": 0o666},
        ]
    )
    tar_path = tmp_path / "ctx.tar.gz"
    tar_path.write_bytes(archive)
    context_dir = tmp_path / "context"
    context_dir.mkdir()

    files, total = build_contexts._extract_tar(tar_path, context_dir)

    assert files == 4
    assert total == len(b"#!/bin/sh\n") + len(b"<h1>ok</h1>") + len(padding)
    assert (context_dir / "app/run.sh").read_bytes() == b"#!/bin/sh\n"
    assert (context_dir / "app/index.html").read_bytes() == b"<h1>ok</h1>"
    assert (context_dir / "deep/sub/file.bin").read_bytes() == padding
    assert (context_dir / "empty.txt").read_bytes() == b""
    assert stat.S_IMODE((context_dir / "app/run.sh").stat().st_mode) == 0o755
    assert stat.S_IMODE((context_dir / "app/index.html").stat().st_mode) == 0o644
    assert stat.S_IMODE((context_dir / "deep/sub/file.bin").stat().st_mode) == 0o644
    assert stat.S_IMODE((context_dir / "empty.txt").stat().st_mode) == 0o644
    assert stat.S_IMODE((context_dir / "app").stat().st_mode) == 0o755
    assert stat.S_IMODE((context_dir / "deep").stat().st_mode) == 0o755
    assert stat.S_IMODE((context_dir / "deep/sub").stat().st_mode) == 0o755


def test_extract_tar_rejects_links_specials_and_unknown_types(tmp_path):
    context_dir = tmp_path / "context"
    context_dir.mkdir()
    for kind in ("symlink", "hardlink", "fifo", "char", "block", "unknown"):
        tar_path = tmp_path / f"{kind}.tar.gz"
        tar_path.write_bytes(_tar_bytes([{"name": "item", "type": kind}]))
        with pytest.raises(DockerError) as excinfo:
            build_contexts._extract_tar(tar_path, context_dir)
        assert excinfo.value.status_code == 400, kind


def test_extract_tar_rejects_malicious_paths(tmp_path):
    context_dir = tmp_path / "context"
    context_dir.mkdir()
    for index, name in enumerate(("../evil", "a/../../evil", "/etc/evil", "C:/evil", "a\\b")):
        tar_path = tmp_path / f"bad{index}.tar.gz"
        tar_path.write_bytes(_tar_bytes([{"name": name, "data": b"x"}]))
        with pytest.raises(DockerError) as excinfo:
            build_contexts._extract_tar(tar_path, context_dir)
        assert excinfo.value.status_code == 400, name
    assert not (tmp_path / "evil").exists()
    assert not (tmp_path.parent / "evil").exists()


def test_extract_tar_rejects_duplicates_and_collisions(tmp_path):
    cases = [
        [
            {"name": "a.txt", "data": b"1"},
            {"name": "./a.txt", "data": b"2"},
        ],
        [
            {"name": "a", "data": b"1"},
            {"name": "a/c.txt", "data": b"2"},
        ],
        [
            {"name": "dir/c.txt", "data": b"2"},
            {"name": "dir", "data": b"1"},
        ],
        [
            {"name": "dir", "type": "dir"},
            {"name": "dir", "data": b"1"},
        ],
        [
            {"name": "dir", "type": "dir"},
            {"name": "dir", "type": "dir"},
        ],
        [
            {"name": "dir/a.txt", "data": b"1"},
            {"name": "dir/", "type": "dir"},
        ],
    ]
    for index, entries in enumerate(cases):
        tar_path = tmp_path / f"dup{index}.tar.gz"
        tar_path.write_bytes(_tar_bytes(entries))
        context_dir = tmp_path / f"ctx{index}"
        context_dir.mkdir()
        with pytest.raises(DockerError) as excinfo:
            build_contexts._extract_tar(tar_path, context_dir)
        assert excinfo.value.status_code == 400, entries


def test_extract_tar_implicit_parents_and_limits(tmp_path, monkeypatch):
    context_dir = tmp_path / "context"
    context_dir.mkdir()
    tar_path = tmp_path / "ok.tar.gz"
    tar_path.write_bytes(_tar_bytes([{"name": "a/b/c.txt", "data": b"hello"}]))
    assert build_contexts._extract_tar(tar_path, context_dir) == (1, 5)
    assert (context_dir / "a/b/c.txt").read_bytes() == b"hello"

    monkeypatch.setattr(build_contexts, "MAX_ENTRIES", 2)
    tar_path.write_bytes(
        _tar_bytes(
            [
                {"name": "a", "data": b"1"},
                {"name": "b", "data": b"2"},
                {"name": "c", "data": b"3"},
            ]
        )
    )
    c1 = tmp_path / "c1"
    c1.mkdir()
    with pytest.raises(DockerError) as excinfo:
        build_contexts._extract_tar(tar_path, c1)
    assert excinfo.value.status_code == 413
    monkeypatch.setattr(build_contexts, "MAX_ENTRIES", 5000)

    monkeypatch.setattr(build_contexts, "MAX_DEPTH", 2)
    tar_path.write_bytes(_tar_bytes([{"name": "a/b/c", "data": b"1"}]))
    c2 = tmp_path / "c2"
    c2.mkdir()
    with pytest.raises(DockerError) as excinfo:
        build_contexts._extract_tar(tar_path, c2)
    assert excinfo.value.status_code == 413
    monkeypatch.setattr(build_contexts, "MAX_DEPTH", 32)

    monkeypatch.setattr(build_contexts, "MAX_FILE_BYTES", 4)
    tar_path.write_bytes(_tar_bytes([{"name": "a", "data": b"12345"}]))
    c3 = tmp_path / "c3"
    c3.mkdir()
    with pytest.raises(DockerError) as excinfo:
        build_contexts._extract_tar(tar_path, c3)
    assert excinfo.value.status_code == 413
    monkeypatch.setattr(build_contexts, "MAX_FILE_BYTES", MAX_CONTEXT)

    monkeypatch.setattr(build_contexts, "MAX_TOTAL_BYTES", 5)
    tar_path.write_bytes(
        _tar_bytes(
            [
                {"name": "a", "data": b"123"},
                {"name": "b", "data": b"456"},
            ]
        )
    )
    total_ctx = tmp_path / "c4"
    total_ctx.mkdir()
    with pytest.raises(DockerError) as excinfo:
        build_contexts._extract_tar(tar_path, total_ctx)
    assert excinfo.value.status_code == 413


def test_extract_tar_invalid_archives(tmp_path):
    context_dir = tmp_path / "context"
    context_dir.mkdir()
    bad_files = {
        "text.tar.gz": b"isto nao e gzip",
        "empty.tar.gz": b"",
    }
    valid = _tar_bytes([{"name": "a", "data": b"x" * 4096}])
    bad_files["truncated.tar.gz"] = valid[: len(valid) // 2]
    for name, content in bad_files.items():
        tar_path = tmp_path / name
        tar_path.write_bytes(content)
        with pytest.raises(DockerError) as excinfo:
            build_contexts._extract_tar(tar_path, context_dir)
        assert excinfo.value.status_code == 400, name
    with pytest.raises(DockerError) as excinfo:
        build_contexts._extract_tar(tmp_path / "missing.tar.gz", context_dir)
    assert excinfo.value.status_code == 400


def test_write_member_file_direct_guards(tmp_path, monkeypatch):
    dest = tmp_path / "file.txt"
    written = build_contexts._write_member_file(
        dest, io.BytesIO(b"abc"), 0o644, remaining_total=10
    )
    assert written == 3
    assert dest.read_bytes() == b"abc"
    assert stat.S_IMODE(dest.stat().st_mode) == 0o644

    with pytest.raises(DockerError) as excinfo:
        build_contexts._write_member_file(dest, io.BytesIO(b"x"), 0o644, remaining_total=10)
    assert excinfo.value.status_code == 400

    monkeypatch.setattr(build_contexts, "MAX_FILE_BYTES", 4)
    too_big = tmp_path / "big.txt"
    with pytest.raises(DockerError) as excinfo:
        build_contexts._write_member_file(too_big, io.BytesIO(b"12345"), 0o644, remaining_total=100)
    assert excinfo.value.status_code == 413
    monkeypatch.setattr(build_contexts, "MAX_FILE_BYTES", MAX_CONTEXT)

    over_total = tmp_path / "total.txt"
    with pytest.raises(DockerError) as excinfo:
        build_contexts._write_member_file(over_total, io.BytesIO(b"12345"), 0o644, remaining_total=3)
    assert excinfo.value.status_code == 413

    class BrokenSource:
        def read(self, _size):
            raise OSError("disco cheio")

    with pytest.raises(DockerError) as excinfo:
        build_contexts._write_member_file(tmp_path / "broken.txt", BrokenSource(), 0o644, remaining_total=100)
    assert excinfo.value.status_code == 400

    with pytest.raises(DockerError) as excinfo:
        build_contexts._write_member_file(tmp_path / "missing" / "x.txt", io.BytesIO(b"a"), 0o644, remaining_total=100)
    assert excinfo.value.status_code == 400


def test_start_writing_aborting_upload(tmp_path):
    session = build_contexts.start_upload()
    staging = session["staging"]
    assert staging.name.startswith(".upload-")
    assert stat.S_IMODE(staging.stat().st_mode) == 0o700
    assert stat.S_IMODE((staging / "context").stat().st_mode) == 0o755
    assert stat.S_IMODE(Path(session["path"]).stat().st_mode) == 0o600
    assert session["closed"] is False

    build_contexts.write_upload_chunk(session, b"")
    build_contexts.write_upload_chunk(session, b"abc")
    session["handle"].flush()
    assert Path(session["path"]).read_bytes() == b"abc"

    build_contexts.abort_upload(session)
    assert session["closed"] is True
    assert not staging.exists()
    build_contexts.abort_upload(session)  # idempotente

    with pytest.raises(DockerError) as excinfo:
        build_contexts.write_upload_chunk(session, b"x")
    assert excinfo.value.status_code == 400
    with pytest.raises(DockerError) as excinfo:
        build_contexts.write_upload_chunk({"handle": None, "closed": False}, b"x")
    assert excinfo.value.status_code == 400


def test_write_chunk_handles_write_errors():
    class BrokenHandle:
        def write(self, _chunk):
            raise OSError("sem espacio")

    with pytest.raises(DockerError) as excinfo:
        build_contexts.write_upload_chunk(
            {"handle": BrokenHandle(), "closed": False, "staging": None}, b"x"
        )
    assert excinfo.value.status_code == 500


def test_start_upload_failures_cleanup_staging(tmp_path, monkeypatch):
    real_mkdtemp = build_contexts.tempfile.mkdtemp

    def fail_mkdtemp(*args, **kwargs):
        raise OSError("sem permissão")

    monkeypatch.setattr(build_contexts.tempfile, "mkdtemp", fail_mkdtemp)
    with pytest.raises(DockerError) as excinfo:
        build_contexts.start_upload()
    assert excinfo.value.status_code == 500
    monkeypatch.setattr(build_contexts.tempfile, "mkdtemp", real_mkdtemp)

    with monkeypatch.context() as mp:
        mp.setattr(build_contexts.os, "open", lambda *a, **k: (_ for _ in ()).throw(OSError("boom")))
        with pytest.raises(DockerError) as excinfo:
            build_contexts.start_upload()
        assert excinfo.value.status_code == 500
    root = _root()
    assert root.is_dir()
    assert not [p for p in root.iterdir() if p.name.startswith(".upload-")]


def test_finish_upload_success_and_dockerfile_info():
    payload = _tar_bytes(
        [
            {"name": "Dockerfile", "data": "FROM alpine\n".encode()},
            {"name": "src/app.py", "data": b"print('ok')\n", "mode": 0o755},
        ]
    )
    result = _upload(payload, filename="  C:\\projetos\\meu app.tar.gz ")

    assert result["context_id"].startswith("ctx-")
    assert len(result["context_id"]) == 36
    assert result["source"] == "upload"
    assert result["label"] == "meu app.tar.gz"
    assert result["files"] == 2
    assert result["bytes"] == len(b"FROM alpine\n") + len(b"print('ok')\n")
    assert result["has_dockerfile"] is True
    assert result["dockerfile_content"] == "FROM alpine\n"

    created = build_contexts._parse_iso(result["created_at"])
    expires = build_contexts._parse_iso(result["expires_at"])
    assert created is not None and expires is not None
    assert expires - created == timedelta(hours=6)
    assert result["created_at"].endswith("+00:00")
    assert result["expires_at"].endswith("+00:00")

    package = _root() / result["context_id"]
    assert stat.S_IMODE(package.stat().st_mode) == 0o700
    assert (package / "context/src/app.py").read_text(encoding="utf-8") == "print('ok')\n"
    assert stat.S_IMODE((package / "context/src/app.py").stat().st_mode) == 0o755
    assert stat.S_IMODE((package / "meta.json").stat().st_mode) == 0o600
    meta = json.loads((package / "meta.json").read_text(encoding="utf-8"))
    assert meta["context_id"] == result["context_id"]
    assert meta["source"] == "upload"
    assert meta["label"] == "meu app.tar.gz"
    assert meta["files"] == 2
    assert meta["bytes"] == result["bytes"]
    assert meta["has_dockerfile"] is True
    assert meta["created_at"] == result["created_at"]
    assert not (package / "context/.upload.tar.gz").exists()
    assert not [p for p in _root().iterdir() if p.name.startswith(".upload-")]

    # Sem Dockerfile ou com diretório apenas o upload é aceito.
    empty = _upload(_tar_bytes([{"name": "vazio/", "type": "dir"}]), filename="")
    assert empty["label"] == "upload"
    assert empty["files"] == 0
    assert empty["bytes"] == 0
    assert empty["has_dockerfile"] is False
    assert empty["dockerfile_content"] is None

    empty_tar = _upload(_tar_bytes([]))
    assert empty_tar["files"] == 0 and empty_tar["bytes"] == 0

    root_df = _upload(_tar_bytes([{"name": "Dockerfile", "data": b"FROM scratch\n"}]))
    sub_df = _upload(_tar_bytes([{"name": "docker/Dockerfile", "data": b"FROM scratch\n"}]))
    assert root_df["has_dockerfile"] is True
    assert root_df["dockerfile_content"] == "FROM scratch\n"
    assert sub_df["has_dockerfile"] is False
    assert sub_df["dockerfile_content"] is None


def test_finish_upload_failure_cleanup(tmp_path, monkeypatch):
    session = build_contexts.start_upload()
    staging = session["staging"]
    build_contexts.write_upload_chunk(session, b"nao e tar.gz")
    with pytest.raises(DockerError) as excinfo:
        build_contexts.finish_upload(session, "x.tar.gz")
    assert excinfo.value.status_code == 400
    assert not staging.exists()
    assert session["closed"] is True

    session = build_contexts.start_upload()
    staging = session["staging"]

    def interrupt(*_args, **_kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(build_contexts, "_extract_tar", interrupt)
    with pytest.raises(KeyboardInterrupt):
        build_contexts.finish_upload(session, "x.tar.gz")
    assert not staging.exists()
    assert session["closed"] is True


def test_dockerfile_info_edge_cases(tmp_path):
    context_dir = tmp_path / "ctx"
    context_dir.mkdir()
    assert build_contexts._dockerfile_info(context_dir) == (False, None)

    df = context_dir / "Dockerfile"
    df.write_text("FROM alpine\n", encoding="utf-8")
    assert build_contexts._dockerfile_info(context_dir) == (True, "FROM alpine\n")

    df.write_bytes(b"FROM alpine\xff\n")
    assert build_contexts._dockerfile_info(context_dir) == (True, None)

    df.write_bytes(b"x" * (1024 * 1024))
    assert build_contexts._dockerfile_info(context_dir) == (True, None)

    df.unlink()
    df.mkdir()
    assert build_contexts._dockerfile_info(context_dir) == (False, None)
    df.rmdir()

    target = tmp_path / "real.txt"
    target.write_text("FROM alpine\n", encoding="utf-8")
    df.symlink_to(target)
    assert build_contexts._dockerfile_info(context_dir) == (False, None)


# ---------------------------------------------------------------------------
# Datas, metadados, finalização e ciclo de vida
# ---------------------------------------------------------------------------
FIXED_NOW = datetime(2026, 5, 1, 12, 0, 0, tzinfo=timezone.utc)


def _make_package(
    context_id: str = "ctx-" + "a" * 32,
    *,
    meta=None,
    raw_meta: str | None = None,
    dockerfile: bytes | str | None = None,
):
    root = _root()
    package = root / context_id
    context_dir = package / "context"
    context_dir.mkdir(parents=True, exist_ok=True)
    if raw_meta is not None:
        (package / "meta.json").write_text(raw_meta, encoding="utf-8")
    elif meta is not None:
        (package / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    if dockerfile is not None:
        data = dockerfile.encode("utf-8") if isinstance(dockerfile, str) else dockerfile
        (context_dir / "Dockerfile").write_bytes(data)
    return package


def test_datetime_and_iso_helpers():
    naive = datetime(2026, 5, 1, 12, 0, 0)
    assert build_contexts._normalize_dt(naive) == FIXED_NOW
    assert build_contexts._iso(FIXED_NOW) == "2026-05-01T12:00:00+00:00"
    assert build_contexts._parse_iso("2026-05-01T12:00:00Z") == FIXED_NOW
    assert build_contexts._parse_iso(" 2026-05-01T12:00:00+00:00 ") == FIXED_NOW
    assert build_contexts._parse_iso("2026-05-01T12:00:00") == FIXED_NOW
    assert build_contexts._parse_iso("2026-05-01T12:00:00-03:00") == datetime(
        2026, 5, 1, 15, 0, 0, tzinfo=timezone.utc
    )
    for bad in (None, "", "   ", 123, "invalido"):
        assert build_contexts._parse_iso(bad) is None


def test_finalize_staging_fixed_time_and_cleanup_errors(tmp_path, monkeypatch):
    staging = build_contexts._create_staging(".tmp-")
    (staging / "context" / "Dockerfile").write_text("FROM alpine\n", encoding="utf-8")
    result = build_contexts._finalize_staging(
        staging, source="git", label="repo", files=1, bytes_total=13, now=FIXED_NOW
    )
    assert result["context_id"].startswith("ctx-")
    assert result["source"] == "git"
    assert result["label"] == "repo"
    assert result["files"] == 1
    assert result["bytes"] == 13
    assert result["created_at"] == "2026-05-01T12:00:00+00:00"
    assert result["expires_at"] == "2026-05-01T18:00:00+00:00"
    assert result["has_dockerfile"] is True
    assert result["dockerfile_content"] == "FROM alpine\n"
    assert not staging.exists()

    staging = build_contexts._create_staging(".tmp-")

    def fail_write(*_args, **_kwargs):
        raise DockerError("falha de escrita", status_code=500)

    with monkeypatch.context() as mp:
        mp.setattr(build_contexts, "_write_json_atomic", fail_write)
        with pytest.raises(DockerError, match="falha de escrita"):
            build_contexts._finalize_staging(staging, source="upload", label="x", files=0, bytes_total=0)
    assert not staging.exists()

    staging = build_contexts._create_staging(".tmp-")
    with monkeypatch.context() as mp:
        mp.setattr(build_contexts.os, "replace", lambda *a, **k: (_ for _ in ()).throw(OSError("boom")))
        with pytest.raises(DockerError) as excinfo:
            build_contexts._finalize_staging(staging, source="upload", label="x", files=0, bytes_total=0)
        assert excinfo.value.status_code == 500
    assert not staging.exists()

    # Colisão de ID repetida esgota as tentativas e limpa o staging.
    existing = _make_package()
    staging = build_contexts._create_staging(".tmp-")
    calls = []
    with monkeypatch.context() as mp:
        def token_hex(n):
            calls.append(n)
            return "a" * 32

        mp.setattr(build_contexts.secrets, "token_hex", token_hex)
        with pytest.raises(DockerError) as excinfo:
            build_contexts._finalize_staging(staging, source="upload", label="x", files=0, bytes_total=0)
        assert excinfo.value.status_code == 500
        assert len(calls) == 17
    assert existing.is_dir()
    assert not staging.exists()


def test_write_json_atomic_and_meta_reader(tmp_path, monkeypatch):
    target = tmp_path / "meta.json"
    build_contexts._write_json_atomic(target, {"b": 1, "a": "á"})
    assert json.loads(target.read_text(encoding="utf-8")) == {"a": "á", "b": 1}
    assert target.read_text(encoding="utf-8").endswith("\n")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".meta-")]

    with monkeypatch.context() as mp:
        mp.setattr(build_contexts.os, "replace", lambda *a, **k: (_ for _ in ()).throw(OSError("boom")))
        with pytest.raises(DockerError) as excinfo:
            build_contexts._write_json_atomic(tmp_path / "outro.json", {"x": 1})
        assert excinfo.value.status_code == 500
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".meta-")]

    package = tmp_path / "pkg"
    package.mkdir()
    assert build_contexts._read_meta_file(package) is None

    meta = package / "meta.json"
    meta.write_text('{"x": 1}', encoding="utf-8")
    assert build_contexts._read_meta_file(package) == {"x": 1}

    meta.write_text("[]", encoding="utf-8")
    assert build_contexts._read_meta_file(package) is None
    meta.write_text("{invalido", encoding="utf-8")
    assert build_contexts._read_meta_file(package) is None
    meta.write_text("x" * (64 * 1024 + 1), encoding="utf-8")
    assert build_contexts._read_meta_file(package) is None
    meta.unlink()
    meta.mkdir()
    assert build_contexts._read_meta_file(package) is None
    meta.rmdir()

    outside = tmp_path / "outside.json"
    outside.write_text('{"x": 2}', encoding="utf-8")
    meta.symlink_to(outside)
    assert build_contexts._read_meta_file(package) is None


def test_expiry_and_payload_from_meta(tmp_path):
    package = tmp_path / "ctx"
    package.mkdir()
    os.utime(package, (1_000_000, 1_000_000))
    fallback = build_contexts._expiry_of(package, None)
    assert fallback == datetime.fromtimestamp(1_000_000, tz=timezone.utc) + timedelta(hours=6)
    assert build_contexts._expiry_of(package, {}) == fallback
    assert build_contexts._expiry_of(
        package, {"expires_at": "2026-06-01T00:00:00Z"}
    ) == datetime(2026, 6, 1, tzinfo=timezone.utc)
    assert build_contexts._expiry_of(
        package, {"expires_at": "invalido", "created_at": "2026-05-01T12:00:00+00:00"}
    ) == FIXED_NOW + timedelta(hours=6)
    os.utime(package, (2_000_000, 2_000_000))
    assert build_contexts._expiry_of(package, {"expires_at": "invalido"}) == (
        datetime.fromtimestamp(2_000_000, tz=timezone.utc) + timedelta(hours=6)
    )

    assert build_contexts._safe_int("12") == 12
    assert build_contexts._safe_int(" 3 ") == 3
    assert build_contexts._safe_int("-3") == 0
    assert build_contexts._safe_int("abc", 7) == 7
    assert build_contexts._safe_int(None, 9) == 9

    context_dir = tmp_path / "context"
    context_dir.mkdir()
    (context_dir / "Dockerfile").write_text("FROM busybox\n", encoding="utf-8")
    payload = build_contexts._payload_from_meta(
        {
            "context_id": "ctx-x",
            "files": "-3",
            "bytes": "abc",
            "created_at": "2026-05-01T12:00:00Z",
        },
        context_dir,
    )
    assert payload == {
        "context_id": "ctx-x",
        "source": "",
        "label": "",
        "files": 0,
        "bytes": 0,
        "created_at": "2026-05-01T12:00:00Z",
        "expires_at": "",
        "has_dockerfile": True,
        "dockerfile_content": "FROM busybox\n",
    }


def test_read_limited_output(tmp_path):
    path = tmp_path / "out.txt"
    assert build_contexts._read_limited_output(path) == ""
    path.write_bytes(b"  ola\xff  ")
    assert build_contexts._read_limited_output(path) == "ola\ufffd"
    with open(path, "wb") as handle:
        handle.write(b"a" * (build_contexts.GIT_OUTPUT_LIMIT + 100))
    assert len(build_contexts._read_limited_output(path)) == build_contexts.GIT_OUTPUT_LIMIT


def test_get_context_missing_and_invalid_metadata():
    context_id = "ctx-" + "a" * 32
    assert not _root().exists()
    with pytest.raises(DockerError) as excinfo:
        build_contexts.get_context(context_id)
    assert excinfo.value.status_code == 404
    assert not _root().exists()

    with pytest.raises(DockerError) as excinfo:
        build_contexts.get_context("invalido")
    assert excinfo.value.status_code == 400

    package = _make_package(context_id)
    with pytest.raises(DockerError) as excinfo:
        build_contexts.get_context(context_id)
    assert excinfo.value.status_code == 404

    cases = [
        ("{invalido", None),
        ("[]", None),
        (json.dumps({"context_id": "ctx-" + "b" * 32}), None),
        (json.dumps({"context_id": context_id, "expires_at": "2020-01-01T00:00:00Z"}), None),
    ]
    for raw_meta, _ in cases:
        package = _make_package(context_id, raw_meta=raw_meta)
        with pytest.raises(DockerError) as excinfo:
            build_contexts.get_context(context_id)
        assert excinfo.value.status_code == 404
        if '"expires_at": "2020-01-01T00:00:00Z"' in raw_meta:
            assert not package.exists()

    # Sem context_id no meta ainda é aceito; ID do payload fica vazio.
    package = _make_package(
        context_id,
        meta={
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            "source": "upload",
            "label": "x",
        },
    )
    payload = build_contexts.get_context(context_id)
    assert payload["context_id"] == ""
    assert payload["label"] == "x"
    assert payload["has_dockerfile"] is False

    # O conteúdo do Dockerfile é recalculado na leitura.
    (package / "context" / "Dockerfile").write_text("FROM alpine\n", encoding="utf-8")
    assert build_contexts.get_context(context_id)["dockerfile_content"] == "FROM alpine\n"
    (package / "context" / "Dockerfile").unlink()
    assert build_contexts.get_context(context_id)["has_dockerfile"] is False

    meta_file = package / "meta.json"
    meta_file.unlink()
    meta_file.symlink_to("/etc/hostname")
    with pytest.raises(DockerError) as excinfo:
        build_contexts.get_context(context_id)
    assert excinfo.value.status_code == 404


def test_get_context_expiry_fallbacks_and_removal():
    context_id = "ctx-" + "c" * 32
    now = FIXED_NOW
    old_created = (now - timedelta(hours=7)).isoformat()
    package = _make_package(
        context_id,
        meta={"context_id": context_id, "created_at": old_created},
    )
    with pytest.raises(DockerError) as excinfo:
        build_contexts.get_context(context_id, now=now)
    assert excinfo.value.status_code == 404
    assert not package.exists()

    package = _make_package(context_id, meta={"context_id": context_id})
    os.utime(package, (int((now - timedelta(hours=7)).timestamp()),) * 2)
    with pytest.raises(DockerError) as excinfo:
        build_contexts.get_context(context_id, now=now)
    assert excinfo.value.status_code == 404
    assert not package.exists()

    package = _make_package(
        context_id,
        meta={"context_id": context_id, "expires_at": (now + timedelta(hours=1)).isoformat()},
    )
    os.utime(package, (int((now - timedelta(hours=7)).timestamp()),) * 2)
    assert build_contexts.get_context(context_id, now=now)["context_id"] == context_id
    assert package.exists()


def test_get_context_rejects_symlinks_and_bad_roots(tmp_path):
    context_id = "ctx-" + "d" * 32
    package = _make_package(
        context_id,
        meta={"context_id": context_id, "expires_at": "2999-01-01T00:00:00Z"},
    )
    target = tmp_path / "target"
    shutil.move(str(package), str(target))
    package.symlink_to(target)
    with pytest.raises(DockerError) as excinfo:
        build_contexts.get_context(context_id)
    assert excinfo.value.status_code == 404
    assert target.is_dir()

    # Raiz como symlink -> 500.
    root = _root()
    real_root = tmp_path / "real-root"
    real_root.mkdir()
    shutil.move(str(target), str(real_root / context_id))
    build_contexts._remove_path(root)
    root.symlink_to(real_root)
    with pytest.raises(DockerError) as excinfo:
        build_contexts.get_context(context_id)
    assert excinfo.value.status_code == 500

    # Raiz como arquivo -> 500.
    root.unlink()
    root.write_text("x", encoding="utf-8")
    with pytest.raises(DockerError) as excinfo:
        build_contexts.get_context(context_id)
    assert excinfo.value.status_code == 500

    # Pacote sem diretório context ou context como link -> 404.
    root.unlink()
    root.mkdir()
    package = _make_package(
        context_id,
        meta={"context_id": context_id, "expires_at": "2999-01-01T00:00:00Z"},
    )
    context_dir = package / "context"
    context_dir.rmdir()
    with pytest.raises(DockerError) as excinfo:
        build_contexts.get_context(context_id)
    assert excinfo.value.status_code == 404

    outside = tmp_path / "outside-dir"
    outside.mkdir()
    context_dir.symlink_to(outside)
    with pytest.raises(DockerError) as excinfo:
        build_contexts.get_context(context_id)
    assert excinfo.value.status_code == 404


def test_delete_context_flow_and_errors(tmp_path, monkeypatch):
    context_id = "ctx-" + "e" * 32
    with pytest.raises(DockerError) as excinfo:
        build_contexts.delete_context("invalido")
    assert excinfo.value.status_code == 400
    with pytest.raises(DockerError) as excinfo:
        build_contexts.delete_context(context_id)
    assert excinfo.value.status_code == 404
    assert not _root().exists()

    package = _make_package(context_id)
    result = build_contexts.delete_context(context_id)
    assert result == {
        "ok": True,
        "context_id": context_id,
        "message": "Contexto de build descartado.",
    }
    assert not package.exists()

    with pytest.raises(DockerError) as excinfo:
        build_contexts.delete_context(context_id)
    assert excinfo.value.status_code == 404

    package = _make_package(context_id)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("x", encoding="utf-8")
    link_package = package.parent / ("ctx-" + "f" * 32)
    link_package.symlink_to(outside)
    with pytest.raises(DockerError) as excinfo:
        build_contexts.delete_context("ctx-" + "f" * 32)
    assert excinfo.value.status_code == 404
    assert (outside / "keep.txt").exists()

    with monkeypatch.context() as mp:
        mp.setattr(build_contexts, "_remove_path", lambda _path: None)
        with pytest.raises(DockerError) as excinfo:
            build_contexts.delete_context(context_id)
        assert excinfo.value.status_code == 500

    root = _root()
    build_contexts._remove_path(root)
    target = tmp_path / "root-target"
    target.mkdir()
    root.symlink_to(target)
    with pytest.raises(DockerError) as excinfo:
        build_contexts.delete_context(context_id)
    assert excinfo.value.status_code == 500
    root.unlink()
    root.write_text("arquivo", encoding="utf-8")
    with pytest.raises(DockerError) as excinfo:
        build_contexts.delete_context(context_id)
    assert excinfo.value.status_code == 500


def test_cleanup_expired_rules(tmp_path, monkeypatch):
    assert build_contexts.cleanup_expired() == 0
    assert not _root().exists()

    now = datetime.now(timezone.utc).replace(microsecond=0)
    old_ts = (now - timedelta(hours=2)).timestamp()
    recent_ts = (now - timedelta(seconds=30)).timestamp()

    _root().mkdir(parents=True)
    valid_id = "ctx-" + "1" * 32
    expired_id = "ctx-" + "2" * 32
    created_expired_id = "ctx-" + "3" * 32
    no_meta_old_id = "ctx-" + "4" * 32
    no_meta_new_id = "ctx-" + "5" * 32

    valid_pkg = _make_package(
        valid_id, meta={"context_id": valid_id, "expires_at": (now + timedelta(hours=1)).isoformat()}
    )
    expired_pkg = _make_package(
        expired_id, meta={"context_id": expired_id, "expires_at": (now - timedelta(hours=1)).isoformat()}
    )
    created_pkg = _make_package(
        created_expired_id,
        meta={"context_id": created_expired_id, "created_at": (now - timedelta(hours=7)).isoformat()},
    )
    old_pkg = _make_package(no_meta_old_id)
    new_pkg = _make_package(no_meta_new_id)
    expired_ts = (now - timedelta(hours=7)).timestamp()
    os.utime(old_pkg, (expired_ts, expired_ts))
    os.utime(new_pkg, (recent_ts, recent_ts))

    old_upload = _root() / ".upload-antigo"
    old_upload.mkdir()
    old_tmp = _root() / ".tmp-antigo"
    old_tmp.mkdir()
    new_upload = _root() / ".upload-novo"
    new_upload.mkdir()
    os.utime(old_upload, (old_ts, old_ts))
    os.utime(old_tmp, (old_ts, old_ts))
    os.utime(new_upload, (recent_ts, recent_ts))

    unrelated = _root() / "notas.txt"
    unrelated.write_text("x", encoding="utf-8")
    os.utime(unrelated, (old_ts, old_ts))

    outside = tmp_path / "outside-cleanup"
    outside.mkdir()
    keep = outside / "keep.txt"
    keep.write_text("x", encoding="utf-8")
    link_pkg = _root() / ("ctx-" + "6" * 32)
    link_pkg.symlink_to(outside)
    os.utime(link_pkg, (old_ts, old_ts), follow_symlinks=False)
    link_stage = _root() / ".upload-link"
    link_stage.symlink_to(outside)
    os.utime(link_stage, (old_ts, old_ts), follow_symlinks=False)

    removed = build_contexts.cleanup_expired(now=now)

    assert removed == 6
    assert valid_pkg.is_dir()
    assert new_pkg.is_dir()
    assert new_upload.is_dir()
    assert unrelated.is_file()
    assert link_pkg.is_symlink()
    for gone in (expired_pkg, created_pkg, old_pkg, old_upload, old_tmp, link_stage):
        assert not os.path.lexists(gone), gone
    assert keep.exists()

    # Raiz symlink/arquivo: não limpa nem segue link.
    root = _root()
    real_root = tmp_path / "real-cleanup-root"
    real_root.mkdir()
    target_pkg = real_root / ("ctx-" + "7" * 32)
    (target_pkg / "context").mkdir(parents=True)
    (target_pkg / "meta.json").write_text(
        json.dumps({"context_id": target_pkg.name, "expires_at": "2020-01-01T00:00:00Z"}),
        encoding="utf-8",
    )
    build_contexts._remove_path(root)
    root.symlink_to(real_root)
    assert build_contexts.cleanup_expired(now=now) == 0
    assert target_pkg.is_dir()
    root.unlink()
    root.write_text("arquivo", encoding="utf-8")
    assert build_contexts.cleanup_expired(now=now) == 0

    # cleanup_expired não valida DOCKPILOT_BUILD_ROOT.
    root.unlink()
    build_root = tmp_path / "builds"
    build_root.mkdir()
    monkeypatch.setenv("DOCKPILOT_BUILD_ROOT", str(build_root))
    expired_again = _make_package(
        "ctx-" + "8" * 32, meta={"context_id": "ctx-" + "8" * 32, "expires_at": "2020-01-01T00:00:00Z"}
    )
    assert build_contexts.cleanup_expired(now=now) == 1
    assert not expired_again.exists()


def test_contexts_root_and_build_root_checks(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCKPILOT_BUILD_CONTEXTS_DIR", str(tmp_path / "custom"))
    assert build_contexts.contexts_root() == tmp_path / "custom"
    monkeypatch.setenv("DOCKPILOT_BUILD_CONTEXTS_DIR", "")
    assert build_contexts.contexts_root() == tmp_path / "build-contexts"

    root = build_contexts.ensure_root()
    assert root == tmp_path / "build-contexts"
    assert stat.S_IMODE(root.stat().st_mode) == 0o700

    nested = tmp_path / "a/b/contexts"
    monkeypatch.setenv("DOCKPILOT_BUILD_CONTEXTS_DIR", str(nested))
    assert build_contexts.ensure_root() == nested
    assert nested.is_dir()

    bad_file = tmp_path / "arquivo-raiz"
    bad_file.write_text("x", encoding="utf-8")
    monkeypatch.setenv("DOCKPILOT_BUILD_CONTEXTS_DIR", str(bad_file))
    with pytest.raises(DockerError) as excinfo:
        build_contexts.ensure_root()
    assert excinfo.value.status_code == 500

    real_dir = tmp_path / "real-dir"
    real_dir.mkdir()
    link_root = tmp_path / "link-root"
    link_root.symlink_to(real_dir)
    monkeypatch.setenv("DOCKPILOT_BUILD_CONTEXTS_DIR", str(link_root))
    with pytest.raises(DockerError) as excinfo:
        build_contexts.ensure_root()
    assert excinfo.value.status_code == 500
    assert "inválido" in excinfo.value.message

    monkeypatch.delenv("DOCKPILOT_BUILD_CONTEXTS_DIR", raising=False)
    build_fail = tmp_path / "build-inexistente"
    monkeypatch.setenv("DOCKPILOT_BUILD_ROOT", str(build_fail))
    with pytest.raises(DockerError) as excinfo:
        build_contexts.ensure_root()
    assert excinfo.value.status_code == 500
    assert "não existe" in excinfo.value.message

    build_file = tmp_path / "build-file"
    build_file.write_text("x", encoding="utf-8")
    monkeypatch.setenv("DOCKPILOT_BUILD_ROOT", str(build_file))
    with pytest.raises(DockerError) as excinfo:
        build_contexts.ensure_root()
    assert excinfo.value.status_code == 500
    assert "não é um diretório" in excinfo.value.message

    builds = tmp_path / "builds"
    builds.mkdir()
    monkeypatch.setenv("DOCKPILOT_BUILD_ROOT", str(builds))
    inside = builds / "contexts"
    monkeypatch.setenv("DOCKPILOT_BUILD_CONTEXTS_DIR", str(inside))
    assert build_contexts.ensure_root() == inside
    assert inside.is_dir()

    outside = tmp_path / "fora"
    monkeypatch.setenv("DOCKPILOT_BUILD_CONTEXTS_DIR", str(outside))
    with pytest.raises(DockerError) as excinfo:
        build_contexts.ensure_root()
    assert excinfo.value.status_code == 500
    assert "DOCKPILOT_BUILD_CONTEXTS_DIR" in (excinfo.value.hint or "")
    assert not outside.exists()

    # Leitura e descarte de contexto também respeitam a raiz de builds.
    monkeypatch.delenv("DOCKPILOT_BUILD_CONTEXTS_DIR", raising=False)
    monkeypatch.delenv("DOCKPILOT_BUILD_ROOT", raising=False)
    package = _make_package(
        "ctx-" + "9" * 32,
        meta={"context_id": "ctx-" + "9" * 32, "expires_at": "2999-01-01T00:00:00Z"},
    )
    monkeypatch.setenv("DOCKPILOT_BUILD_ROOT", str(builds))
    with pytest.raises(DockerError) as excinfo:
        build_contexts.get_context(package.name)
    assert excinfo.value.status_code == 500
    assert "DOCKPILOT_BUILD_CONTEXTS_DIR" in (excinfo.value.hint or "")
    with pytest.raises(DockerError) as excinfo:
        build_contexts.delete_context(package.name)
    assert excinfo.value.status_code == 500


# ---------------------------------------------------------------------------
# Git, validação da árvore e Dockerfile gerenciado
# ---------------------------------------------------------------------------
def _install_fake_git(tmp_path: Path) -> Path:
    path = tmp_path / "fake-git"
    code = f"""#!{sys.executable}
import json, os, pathlib, shutil, subprocess, sys, time

args = sys.argv[1:]
home = pathlib.Path(os.environ.get("HOME", ""))
gitconfig = pathlib.Path(os.environ.get("GIT_CONFIG_GLOBAL", ""))
info = {{
    "args": args,
    "env": dict(os.environ),
    "cwd": os.getcwd(),
    "gitconfig_exists": gitconfig.is_file(),
    "gitconfig_content": gitconfig.read_text(encoding="utf-8") if gitconfig.is_file() else None,
    "gitconfig_mode": (gitconfig.stat().st_mode & 0o777) if gitconfig.is_file() else None,
    "home_exists": home.is_dir(),
}}
pathlib.Path(os.environ["FAKE_GIT_LOG"]).write_text(json.dumps(info), encoding="utf-8")
mode = os.environ.get("FAKE_GIT_MODE", "ok")
if mode == "fail":
    sys.exit(1)
if mode == "fail-long":
    sys.stderr.write("x" * 1000 + "FIM\\n")
    sys.exit(1)
if mode == "timeout":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    pathlib.Path(os.environ["FAKE_GIT_CHILD_PID"]).write_text(str(child.pid), encoding="utf-8")
    time.sleep(60)
    sys.exit(0)
context = pathlib.Path(args[-1])
if mode == "missing-context":
    context.rmdir()
    sys.exit(0)
if mode == "context-file":
    context.rmdir()
    context.write_text("x", encoding="utf-8")
    sys.exit(0)
context.mkdir(parents=True, exist_ok=True)
(context / "Dockerfile").write_text("FROM alpine\\n", encoding="utf-8")
(context / "sub").mkdir(exist_ok=True)
(context / "sub" / "app.py").write_text("print(1)\\n", encoding="utf-8")
(context / ".git").mkdir(exist_ok=True)
(context / ".git" / "HEAD").write_text("ref: refs/heads/main\\n", encoding="utf-8")
if mode == "symlink":
    os.symlink("/etc/passwd", context / "link")
elif mode == "hardlink":
    os.link(context / "sub" / "app.py", context / "hard")
elif mode == "fifo":
    os.mkfifo(context / "fifo")
elif mode == "empty":
    for item in list(context.iterdir()):
        if item.name == ".git":
            continue
        if item.is_dir():
            shutil.rmtree(item)
        else:
            item.unlink()
"""
    path.write_text(code, encoding="utf-8")
    path.chmod(0o755)
    return path


def _no_staging(root: Path | None = None) -> bool:
    root = root or _root()
    if not root.exists():
        return True
    return not [p for p in root.iterdir() if p.name.startswith((".tmp-", ".upload-"))]


def test_clone_git_context_success_and_environment(tmp_path, monkeypatch):
    git_bin = _install_fake_git(tmp_path)
    log = tmp_path / "git-log.json"
    monkeypatch.setattr(build_contexts, "GIT_BIN", str(git_bin))
    monkeypatch.setenv("FAKE_GIT_LOG", str(log))
    monkeypatch.setenv("FAKE_GIT_MODE", "ok")
    monkeypatch.setenv("GIT_DIR", "/tmp/herdado")
    monkeypatch.setenv("GIT_ASKPASS", "/bin/echo")
    monkeypatch.setenv("FAKE_OTHER", "preservado")
    monkeypatch.setenv("DOCKPILOT_AUTH", "ana:segredo")

    url = "https://github.com/user/repo.git"
    result = build_contexts.clone_git_context(url, " feature/minha-branch ", now=FIXED_NOW)

    recorded = json.loads(log.read_text(encoding="utf-8"))
    staging = Path(recorded["cwd"])
    assert staging.name.startswith(".tmp-")
    assert staging.parent == _root()
    expected_args = [
        "clone",
        "--depth",
        "1",
        "--single-branch",
        "--no-tags",
        "--branch",
        "feature/minha-branch",
        "--",
        url,
        str(staging / "context"),
    ]
    assert recorded["args"] == expected_args

    env = recorded["env"]
    assert "GIT_DIR" not in env and "GIT_ASKPASS" not in env
    assert "DOCKPILOT_AUTH" not in env
    assert env["FAKE_OTHER"] == "preservado"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_ALLOW_PROTOCOL"] == "https:http"
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["HOME"] == str(staging / ".home")
    assert env["XDG_CONFIG_HOME"] == str(staging / ".home")
    assert env["GIT_CONFIG_GLOBAL"] == str(staging / ".home" / ".gitconfig")
    assert recorded["gitconfig_exists"] is True
    assert recorded["gitconfig_content"] == ""
    assert recorded["gitconfig_mode"] == 0o600
    assert recorded["home_exists"] is True

    assert result["source"] == "git"
    assert result["label"] == "repo.git"
    assert result["files"] == 2
    assert result["bytes"] == len(b"FROM alpine\n") + len(b"print(1)\n")
    assert result["has_dockerfile"] is True
    assert result["dockerfile_content"] == "FROM alpine\n"
    assert result["created_at"] == "2026-05-01T12:00:00+00:00"
    assert result["expires_at"] == "2026-05-01T18:00:00+00:00"
    context_id = result["context_id"]
    assert context_id.startswith("ctx-")
    package = _root() / context_id
    assert (package / "context/Dockerfile").read_text(encoding="utf-8") == "FROM alpine\n"
    assert (package / "context/sub/app.py").read_text(encoding="utf-8") == "print(1)\n"
    assert (package / "meta.json").is_file()
    names = {p.name for p in package.rglob("*")}
    assert ".git" not in names and ".home" not in names and ".git-output" not in names
    assert _no_staging()


def test_clone_git_context_without_ref_and_label_fallback(tmp_path, monkeypatch):
    git_bin = _install_fake_git(tmp_path)
    log = tmp_path / "git-log.json"
    monkeypatch.setattr(build_contexts, "GIT_BIN", str(git_bin))
    monkeypatch.setenv("FAKE_GIT_LOG", str(log))
    monkeypatch.setenv("FAKE_GIT_MODE", "ok")

    result = build_contexts.clone_git_context("http://example.com/team/projeto/", "")
    recorded = json.loads(log.read_text(encoding="utf-8"))
    assert recorded["args"][:5] == [
        "clone",
        "--depth",
        "1",
        "--single-branch",
        "--no-tags",
    ]
    assert "--branch" not in recorded["args"]
    assert recorded["args"][5:7] == ["--", "http://example.com/team/projeto/"]
    assert result["label"] == "git"
    assert result["source"] == "git"
    assert result["files"] == 2


def test_clone_git_context_rejects_invalid_url_or_ref_before_staging(tmp_path, monkeypatch):
    git_bin = _install_fake_git(tmp_path)
    log = tmp_path / "git-log.json"
    monkeypatch.setattr(build_contexts, "GIT_BIN", str(git_bin))
    monkeypatch.setenv("FAKE_GIT_LOG", str(log))

    for url, ref in (
        ("ftp://example.com/repo", ""),
        ("https://user:pass@example.com/repo", ""),
        ("https://example.com/repo?x=1", ""),
        ("https://example.com/repo", "-main"),
        ("https://example.com/repo", "a..b"),
    ):
        with pytest.raises(DockerError) as excinfo:
            build_contexts.clone_git_context(url, ref)
        assert excinfo.value.status_code == 400
    assert not log.exists()
    assert not _root().exists()


def test_clone_git_context_failures_and_hints(tmp_path, monkeypatch):
    git_bin = _install_fake_git(tmp_path)
    log = tmp_path / "git-log.json"
    monkeypatch.setattr(build_contexts, "GIT_BIN", str(git_bin))
    monkeypatch.setenv("FAKE_GIT_LOG", str(log))

    monkeypatch.setenv("FAKE_GIT_MODE", "fail")
    with pytest.raises(DockerError) as excinfo:
        build_contexts.clone_git_context("https://example.com/repo", "")
    assert excinfo.value.status_code == 400
    assert excinfo.value.message == "Não foi possível clonar o repositório Git."
    assert "Verifique a URL" in (excinfo.value.hint or "")
    assert _no_staging()

    monkeypatch.setenv("FAKE_GIT_MODE", "fail-long")
    with pytest.raises(DockerError) as excinfo:
        build_contexts.clone_git_context("https://example.com/repo", "")
    assert excinfo.value.status_code == 400
    assert len(excinfo.value.hint or "") == 500
    assert (excinfo.value.hint or "").endswith("FIM")

    monkeypatch.setenv("FAKE_GIT_MODE", "ok")
    log.unlink(missing_ok=True)
    monkeypatch.setattr(build_contexts, "GIT_BIN", str(tmp_path / "git-ausente"))
    with pytest.raises(DockerError) as excinfo:
        build_contexts.clone_git_context("https://example.com/repo", "")
    assert excinfo.value.status_code == 500
    assert "Git não encontrado" in excinfo.value.message
    assert "Instale o git" in (excinfo.value.hint or "")
    assert not log.exists()
    assert _no_staging()

    non_exec = tmp_path / "fake-git-nao-exec"
    non_exec.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    non_exec.chmod(0o644)
    monkeypatch.setattr(build_contexts, "GIT_BIN", str(non_exec))
    with pytest.raises(DockerError) as excinfo:
        build_contexts.clone_git_context("https://example.com/repo", "")
    assert excinfo.value.status_code == 500
    assert "Não foi possível executar o Git." in excinfo.value.message
    assert _no_staging()


def test_clone_git_context_timeout_kills_process_group(tmp_path, monkeypatch):
    git_bin = _install_fake_git(tmp_path)
    log = tmp_path / "git-log.json"
    pid_file = tmp_path / "child.pid"
    monkeypatch.setattr(build_contexts, "GIT_BIN", str(git_bin))
    monkeypatch.setenv("FAKE_GIT_LOG", str(log))
    monkeypatch.setenv("FAKE_GIT_MODE", "timeout")
    monkeypatch.setenv("FAKE_GIT_CHILD_PID", str(pid_file))
    monkeypatch.setattr(build_contexts, "GIT_TIMEOUT_SECONDS", 0.3)

    with pytest.raises(DockerError) as excinfo:
        build_contexts.clone_git_context("https://example.com/repo", "")
    assert excinfo.value.status_code == 504
    assert "Tempo limite de 0s" in excinfo.value.message
    assert "conectividade" in (excinfo.value.hint or "")
    assert _no_staging()

    child_pid = int(pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 3.0
    state = None
    while time.monotonic() < deadline:
        proc = Path(f"/proc/{child_pid}/stat")
        if not proc.exists():
            state = None
            break
        try:
            state = proc.read_text(encoding="utf-8").split(") ", 1)[1].split(" ", 1)[0]
        except (OSError, IndexError):
            state = None
        if state in (None, "Z", "X"):
            break
        time.sleep(0.05)
    assert state in (None, "Z", "X")


def test_clone_git_context_output_open_failure(tmp_path, monkeypatch):
    git_bin = _install_fake_git(tmp_path)
    monkeypatch.setattr(build_contexts, "GIT_BIN", str(git_bin))
    monkeypatch.setenv("FAKE_GIT_LOG", str(tmp_path / "log.json"))
    monkeypatch.setenv("FAKE_GIT_MODE", "ok")

    real_open = Path.open

    def fake_open(self, *args, **kwargs):
        if self.name == ".git-output":
            raise OSError("sem espaco")
        return real_open(self, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "open", fake_open)
        with pytest.raises(DockerError) as excinfo:
            build_contexts.clone_git_context("https://example.com/repo", "")
    assert excinfo.value.status_code == 500
    assert "saída do Git" in excinfo.value.message
    assert _no_staging()


@pytest.mark.parametrize("mode", ["symlink", "hardlink", "fifo"])
def test_clone_git_context_rejects_links_and_specials(tmp_path, monkeypatch, mode):
    git_bin = _install_fake_git(tmp_path)
    log = tmp_path / "git-log.json"
    monkeypatch.setattr(build_contexts, "GIT_BIN", str(git_bin))
    monkeypatch.setenv("FAKE_GIT_LOG", str(log))
    monkeypatch.setenv("FAKE_GIT_MODE", mode)

    with pytest.raises(DockerError) as excinfo:
        build_contexts.clone_git_context("https://example.com/repo", "")
    assert excinfo.value.status_code == 400
    assert log.exists()
    assert _no_staging()
    assert [p.name for p in _root().iterdir()] == []


@pytest.mark.parametrize("mode", ["missing-context", "context-file"])
def test_clone_git_context_invalid_output_directory(tmp_path, monkeypatch, mode):
    git_bin = _install_fake_git(tmp_path)
    log = tmp_path / "git-log.json"
    monkeypatch.setattr(build_contexts, "GIT_BIN", str(git_bin))
    monkeypatch.setenv("FAKE_GIT_LOG", str(log))
    monkeypatch.setenv("FAKE_GIT_MODE", mode)

    with pytest.raises(DockerError) as excinfo:
        build_contexts.clone_git_context("https://example.com/repo", "")
    assert excinfo.value.status_code == 400
    assert "contexto válido" in excinfo.value.message
    assert _no_staging()


def test_clone_git_context_empty_repository(tmp_path, monkeypatch):
    git_bin = _install_fake_git(tmp_path)
    log = tmp_path / "git-log.json"
    monkeypatch.setattr(build_contexts, "GIT_BIN", str(git_bin))
    monkeypatch.setenv("FAKE_GIT_LOG", str(log))
    monkeypatch.setenv("FAKE_GIT_MODE", "empty")

    result = build_contexts.clone_git_context("https://example.com/repo", "")
    assert result["files"] == 0
    assert result["bytes"] == 0
    assert result["has_dockerfile"] is False
    assert result["dockerfile_content"] is None
    package = _root() / result["context_id"]
    assert [p.name for p in (package / "context").iterdir()] == []
    assert _no_staging()


def test_validate_context_tree_valid_and_limits(tmp_path, monkeypatch):
    ctx = tmp_path / "ctx"
    (ctx / "a/b").mkdir(parents=True)
    (ctx / "a/b/file.txt").write_bytes(b"12345")
    (ctx / "root.txt").write_bytes(b"12")
    assert build_contexts._validate_context_tree(ctx) == (2, 7)

    link = ctx / "link"
    link.symlink_to(ctx / "root.txt")
    with pytest.raises(DockerError) as excinfo:
        build_contexts._validate_context_tree(ctx)
    assert excinfo.value.status_code == 400
    link.unlink()

    hard = ctx / "hard"
    os.link(ctx / "root.txt", hard)
    with pytest.raises(DockerError) as excinfo:
        build_contexts._validate_context_tree(ctx)
    assert excinfo.value.status_code == 400
    hard.unlink()

    fifo = ctx / "fifo"
    os.mkfifo(fifo)
    with pytest.raises(DockerError) as excinfo:
        build_contexts._validate_context_tree(ctx)
    assert excinfo.value.status_code == 400
    fifo.unlink()

    with monkeypatch.context() as mp:
        mp.setattr(build_contexts, "MAX_FILE_BYTES", 4)
        with pytest.raises(DockerError) as excinfo:
            build_contexts._validate_context_tree(ctx)
        assert excinfo.value.status_code == 413

    with monkeypatch.context() as mp:
        mp.setattr(build_contexts, "MAX_TOTAL_BYTES", 6)
        with pytest.raises(DockerError) as excinfo:
            build_contexts._validate_context_tree(ctx)
        assert excinfo.value.status_code == 413

    with monkeypatch.context() as mp:
        mp.setattr(build_contexts, "MAX_DEPTH", 1)
        with pytest.raises(DockerError) as excinfo:
            build_contexts._validate_context_tree(ctx)
        assert excinfo.value.status_code == 413

    with monkeypatch.context() as mp:
        mp.setattr(build_contexts, "MAX_ENTRIES", 2)
        with pytest.raises(DockerError) as excinfo:
            build_contexts._validate_context_tree(ctx)
        assert excinfo.value.status_code == 413


def test_save_dockerfile_and_prepare_managed_build(tmp_path, monkeypatch):
    context_id = _upload(_tar_bytes([{"name": "Dockerfile", "data": b"FROM old\n"}]))["context_id"]
    package = _root() / context_id
    context_dir = package / "context"

    assert build_contexts.save_dockerfile(context_id, "FROM novo\n", "") == "Dockerfile"
    assert (context_dir / "Dockerfile").read_text(encoding="utf-8") == "FROM novo\n"
    assert stat.S_IMODE((context_dir / "Dockerfile").stat().st_mode) == 0o644
    assert not [p for p in context_dir.iterdir() if p.name.startswith(".dockerfile-")]

    assert build_contexts.save_dockerfile(context_id, "FROM aninhado\n", "docker/app.Dockerfile") == "docker/app.Dockerfile"
    assert (context_dir / "docker/app.Dockerfile").read_text(encoding="utf-8") == "FROM aninhado\n"
    assert stat.S_IMODE((context_dir / "docker").stat().st_mode) == 0o755

    unicode_content = "FROM alpine\nLABEL texto=olá\n"
    assert build_contexts.save_dockerfile(context_id, unicode_content, "docker/utf8") == "docker/utf8"
    assert (context_dir / "docker/utf8").read_text(encoding="utf-8") == unicode_content

    with pytest.raises(DockerError) as excinfo:
        build_contexts.save_dockerfile(context_id, "FROM x", "../Dockerfile")
    assert excinfo.value.status_code == 400
    with pytest.raises(DockerError) as excinfo:
        build_contexts.save_dockerfile(context_id, "FROM x", "/Dockerfile")
    assert excinfo.value.status_code == 400
    with pytest.raises(DockerError) as excinfo:
        build_contexts.save_dockerfile("ctx-" + "a" * 32, "FROM x")
    assert excinfo.value.status_code == 404
    with pytest.raises(DockerError) as excinfo:
        build_contexts.save_dockerfile("invalido", "FROM x")
    assert excinfo.value.status_code == 400

    # Escrita atômica: falha em os.replace preserva o conteúdo anterior.
    with monkeypatch.context() as mp:
        mp.setattr(build_contexts.os, "replace", lambda *a, **k: (_ for _ in ()).throw(OSError("boom")))
        with pytest.raises(DockerError) as excinfo:
            build_contexts.save_dockerfile(context_id, "FROM falhou\n", "Dockerfile")
        assert excinfo.value.status_code == 500
    assert (context_dir / "Dockerfile").read_text(encoding="utf-8") == "FROM novo\n"
    assert not [p for p in context_dir.iterdir() if p.name.startswith(".dockerfile-")]

    # Alvos inválidos no contexto.
    (context_dir / "dir-target").mkdir()
    with pytest.raises(DockerError) as excinfo:
        build_contexts.save_dockerfile(context_id, "FROM x", "dir-target")
    assert excinfo.value.status_code == 400
    outside = tmp_path / "fora.txt"
    outside.write_text("nao mexer", encoding="utf-8")
    (context_dir / "link-target").symlink_to(outside)
    with pytest.raises(DockerError) as excinfo:
        build_contexts.save_dockerfile(context_id, "FROM x", "link-target")
    assert excinfo.value.status_code == 400
    assert outside.read_text(encoding="utf-8") == "nao mexer"
    (context_dir / "parent-file").write_text("x", encoding="utf-8")
    with pytest.raises(DockerError) as excinfo:
        build_contexts.save_dockerfile(context_id, "FROM x", "parent-file/Dockerfile")
    assert excinfo.value.status_code == 400
    (context_dir / "parent-link").symlink_to(tmp_path)
    with pytest.raises(DockerError) as excinfo:
        build_contexts.save_dockerfile(context_id, "FROM x", "parent-link/Dockerfile")
    assert excinfo.value.status_code == 400
    with pytest.raises(DockerError) as excinfo:
        build_contexts._write_dockerfile(context_dir, "bad", "\ud800")
    assert excinfo.value.status_code == 400

    resolved, effective = build_contexts.prepare_managed_build(context_id)
    assert resolved == str(context_dir.resolve())
    assert effective == ""

    resolved, effective = build_contexts.prepare_managed_build(
        context_id, dockerfile=" sub/Dockerfile "
    )
    assert resolved == str(context_dir.resolve())
    assert effective == "sub/Dockerfile"

    resolved, effective = build_contexts.prepare_managed_build(
        context_id, dockerfile="", dockerfile_content="FROM inline\n"
    )
    assert effective == "Dockerfile"
    assert (context_dir / "Dockerfile").read_text(encoding="utf-8") == "FROM inline\n"

    resolved, effective = build_contexts.prepare_managed_build(
        context_id, dockerfile="docker/inline.Dockerfile", dockerfile_content="FROM inline2\n"
    )
    assert effective == "docker/inline.Dockerfile"
    assert (context_dir / "docker/inline.Dockerfile").read_text(encoding="utf-8") == "FROM inline2\n"
    stored = build_contexts.get_context(context_id)
    assert stored["has_dockerfile"] is True
    assert stored["dockerfile_content"] == "FROM inline\n"

    with pytest.raises(DockerError) as excinfo:
        build_contexts.prepare_managed_build(context_id, dockerfile="../fora")
    assert excinfo.value.status_code == 400


def test_prepare_managed_build_expired_and_build_root(tmp_path, monkeypatch):
    context_id = _upload(_tar_bytes([{"name": "Dockerfile", "data": b"FROM alpine\n"}]))["context_id"]
    package = _root() / context_id
    meta_path = package / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["expires_at"] = "2020-01-01T00:00:00+00:00"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(DockerError) as excinfo:
        build_contexts.prepare_managed_build(context_id)
    assert excinfo.value.status_code == 404
    assert not package.exists()

    # Contexto dentro de DOCKPILOT_BUILD_ROOT funciona.
    monkeypatch.setattr(config, "BUILD_CONTEXTS_DIR", tmp_path / "builds" / "contexts")
    builds = tmp_path / "builds"
    builds.mkdir()
    monkeypatch.setenv("DOCKPILOT_BUILD_ROOT", str(builds))
    result_ctx = _upload(_tar_bytes([{"name": "Dockerfile", "data": b"FROM alpine\n"}]))
    resolved, effective = build_contexts.prepare_managed_build(result_ctx["context_id"])
    assert Path(resolved).is_relative_to(builds.resolve())
    assert effective == ""

    # Contexto fora de DOCKPILOT_BUILD_ROOT -> 500 com dica.
    other_builds = tmp_path / "other-builds"
    other_builds.mkdir()
    monkeypatch.setenv("DOCKPILOT_BUILD_ROOT", str(other_builds))
    with pytest.raises(DockerError) as excinfo:
        build_contexts.prepare_managed_build(result_ctx["context_id"])
    assert excinfo.value.status_code == 500
    assert "DOCKPILOT_BUILD_CONTEXTS_DIR" in (excinfo.value.hint or "")


# === APPEND_MARKER ===
