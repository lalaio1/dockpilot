from __future__ import annotations

import asyncio
import gzip
import io
import json
import os
import stat
import subprocess
import sys
import tarfile
import time
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.requests import Request

from docker_admin import config
from docker_admin import container_files as cf
from docker_admin.api import files as files_api
from docker_admin.docker_client import DockerError
from docker_admin.main import create_app

ROOT = Path(__file__).resolve().parent.parent
AUTH_ENV_KEYS = ("DOCKPILOT_AUTH", "DOCKPILOT_AUTH_USER", "DOCKPILOT_AUTH_PASSWORD")


SHIM_BODY = r'''
import json
import os
import subprocess
import sys


def fail(message, code=1):
    sys.stderr.write(message + "\n")
    sys.stderr.flush()
    sys.exit(code)


root = os.environ["FAKE_DOCKER_ROOT"]
state_path = os.environ["FAKE_DOCKER_STATE"]
with open(state_path, "r", encoding="utf-8") as fh:
    state = json.load(fh)
containers = state.get("containers", {})
mode = os.environ.get("FAKE_DOCKER_MODE", "")

if mode == "not_found":
    fail("docker: command not found", 127)
if mode == "daemon":
    fail("Cannot connect to the Docker daemon at unix:///var/run/docker.sock.", 1)
if mode == "permission":
    fail("permission denied while trying to connect to the Docker daemon socket", 1)

args = sys.argv[1:]
if not args:
    fail("usage: fake-docker", 1)

if args[0] == "inspect":
    name = args[1] if len(args) > 1 else ""
    container = containers.get(name)
    if container is None:
        fail("Error response from daemon: No such container: " + name)
    info = {
        "Name": "/" + name,
        "State": {
            "Status": container.get("status", "running"),
            "Running": bool(container.get("running", True)),
            "Paused": bool(container.get("paused", False)),
        },
        "Config": {
            "Image": container.get("image", "alpine:latest"),
            "WorkingDir": container.get("workdir", "/"),
        },
    }
    sys.stdout.write(json.dumps([info]))
    sys.exit(0)

if args[0] != "exec":
    fail("unsupported command: " + args[0], 1)

rest = args[1:]
if rest and rest[0] == "-i":
    rest = rest[1:]
if len(rest) < 4 or rest[1:3] != ["sh", "-c"]:
    fail("unsupported exec invocation", 1)
name = rest[0]
script = rest[3]
extra = rest[4:]
if extra and extra[0] == "sh":
    extra = extra[1:]

container = containers.get(name)
if container is None:
    fail("Error response from daemon: No such container: " + name)
if container.get("paused") or container.get("status") == "paused":
    fail(
        "Error response from daemon: Container "
        + name
        + " is paused, unpause the container before exec"
    )
if not container.get("running", True) or container.get("status", "running") != "running":
    fail("Error response from daemon: container " + name + " is not running")


def map_arg(value):
    if not value.startswith("/"):
        return value
    if value != "/" and (value == root or value.startswith(root + "/")):
        return value
    if value == "/":
        return root
    return root + value


mapped = [map_arg(value) for value in extra]
proc = subprocess.run(["/bin/sh", "-c", script, "sh", *mapped])
sys.exit(proc.returncode)
'''


@pytest.fixture
def fake_docker(tmp_path, monkeypatch):
    for key in AUTH_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("FAKE_DOCKER_MODE", raising=False)

    root = tmp_path / "root"
    root.mkdir()
    state_path = tmp_path / "state.json"
    state = {
        "containers": {
            "app": {
                "status": "running",
                "running": True,
                "paused": False,
                "image": "nginx:1.27",
                "workdir": "/app",
            },
            "stopped": {
                "status": "exited",
                "running": False,
                "paused": False,
                "image": "alpine",
                "workdir": "/",
            },
            "paused": {
                "status": "paused",
                "running": True,
                "paused": True,
                "image": "alpine",
                "workdir": "/",
            },
        }
    }
    state_path.write_text(json.dumps(state), encoding="utf-8")

    shim = tmp_path / "fake-docker"
    shim.write_text(f"#!{sys.executable}\n{SHIM_BODY}", encoding="utf-8")
    shim.chmod(0o755)

    monkeypatch.setenv("FAKE_DOCKER_ROOT", str(root))
    monkeypatch.setenv("FAKE_DOCKER_STATE", str(state_path))
    monkeypatch.setattr(config, "DOCKER_BIN", str(shim))
    monkeypatch.setattr(cf.docker, "binary", str(shim))

    def host_path(container_path: str) -> Path:
        if container_path == "/":
            return root
        return root / container_path.lstrip("/")

    def write(container_path: str, data: bytes | str = b"", mtime: int | None = None) -> Path:
        if isinstance(data, str):
            data = data.encode("utf-8")
        path = host_path(container_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def mkdir(container_path: str, mtime: int | None = None) -> Path:
        path = host_path(container_path)
        path.mkdir(parents=True, exist_ok=True)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def symlink(container_path: str, target: str) -> Path:
        path = host_path(container_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, path)
        return path

    def fifo(container_path: str) -> Path | None:
        if not hasattr(os, "mkfifo"):
            return None
        path = host_path(container_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(path)
        return path

    return types.SimpleNamespace(
        root=root,
        shim=shim,
        state_path=state_path,
        host_path=host_path,
        write=write,
        mkdir=mkdir,
        symlink=symlink,
        fifo=fifo,
    )


@pytest.fixture
def client(fake_docker):
    app = create_app()
    with TestClient(app, base_url="http://localhost") as test_client:
        yield test_client


def _upload_raw(
    chunks,
    *,
    headers: dict[str, str],
    name: str = "app",
    path: str = "/app",
    filename: str = "arquivo.bin",
    overwrite: bool = False,
):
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
        "path": f"/api/containers/{name}/files/upload",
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
    return files_api.upload_file(request, name, path, filename, overwrite)


def _tar_members(payload: bytes) -> dict[str, tuple[tarfile.TarInfo, bytes]]:
    tar_bytes = gzip.decompress(payload)
    result: dict[str, tuple[tarfile.TarInfo, bytes]] = {}
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as archive:
        for member in archive.getmembers():
            data = b""
            if member.isfile():
                extracted = archive.extractfile(member)
                assert extracted is not None
                data = extracted.read()
            result[member.name] = (member, data)
    return result


def test_normalize_container_path_valid_and_invalid():
    assert cf.normalize_container_path("/") == "/"
    assert cf.normalize_container_path("/app//dir/./file") == "/app/dir/file"
    assert cf.normalize_container_path("/app/dir/..") == "/app"
    assert cf.normalize_container_path("/a/b/../c/") == "/a/c"
    assert cf.normalize_container_path("/app", allow_root=False) == "/app"

    with pytest.raises(DockerError) as exc:
        cf.normalize_container_path("/", allow_root=False)
    assert exc.value.status_code == 400

    for value in ("app", "../etc", "/../etc", "/a/../../b", "", "/app\nx", "/app\x7f"):
        with pytest.raises(DockerError) as exc:
            cf.normalize_container_path(value)
        assert exc.value.status_code == 400, value

    with pytest.raises(DockerError):
        cf.normalize_container_path("x" * (cf.MAX_PATH_LENGTH + 1))
    with pytest.raises(DockerError):
        cf.normalize_container_path(None)


def test_validate_filename_rules():
    assert cf.validate_filename("a.txt") == "a.txt"
    assert cf.validate_filename("relatório ç.txt") == "relatório ç.txt"
    assert cf.validate_filename(".oculto") == ".oculto"
    assert cf.validate_filename("a" * 255) == "a" * 255

    for bad in ("", ".", "..", "   ", "a/b", "a\\b", "a\x00b", "a\nb", "\x7f"):
        with pytest.raises(DockerError) as exc:
            cf.validate_filename(bad)
        assert exc.value.status_code == 400, repr(bad)

    with pytest.raises(DockerError) as exc:
        cf.validate_filename("é" * 128)
    assert exc.value.status_code == 400
    assert "bytes" in exc.value.message


def test_ensure_archive_path_allowed():
    for blocked in ("/", "/proc", "/proc/1", "/sys", "/sys/kernel", "/dev", "/dev/null"):
        with pytest.raises(DockerError) as exc:
            cf.ensure_archive_path_allowed(blocked)
        assert exc.value.status_code == 400, blocked
    for allowed in ("/app", "/etc", "/procfoo", "/devices", "/root/x"):
        cf.ensure_archive_path_allowed(allowed)


def test_path_helpers_and_limit_labels():
    assert cf.basename("/") == "/"
    assert cf.basename("/app") == "app"
    assert cf.basename("/app/dir/") == "dir"
    assert cf.join_container_path("/", "x.txt") == "/x.txt"
    assert cf.join_container_path("/app/", "x.txt") == "/app/x.txt"
    assert cf.parent_container_path("/") is None
    assert cf.parent_container_path("/app") == "/"
    assert cf.parent_container_path("/app/x") == "/app"

    assert cf._limit_label(1024) == "1 KB"
    assert cf._limit_label(256 * 1024) == "256 KB"
    assert cf._limit_label(1024**2) == "1 MB"
    assert cf._limit_label(1024**3) == "1 GB"
    assert cf._limit_label(500) == "500 bytes"
    assert cf._limit_label(1536) == "1536 bytes"


def test_parse_helpers_and_binary_detection():
    assert cf._decode_text(b"ol\xc3\xa1") == "olá"
    assert cf._decode_text(b"\xff") == "\ufffd"
    assert cf._parse_nonneg_int(b"12") == 12
    assert cf._parse_nonneg_int(b" 7 ") == 7
    assert cf._parse_nonneg_int(b"-1") == -1
    assert cf._parse_nonneg_int(b"abc") == -1
    assert cf._parse_nonneg_int("") == -1

    assert cf.is_binary(b"") is False
    assert cf.is_binary("texto normal\ncom acentos: ação\n".encode("utf-8")) is False
    assert cf.is_binary(b"abc\x00def") is True
    assert cf.is_binary(bytes(range(1, 32)) * 3) is True
    assert cf.is_binary(b"\xff\xfe\xfd\xfc") is True


def _fields(*values) -> bytes:
    return b"\0".join(value.encode("utf-8") if isinstance(value, str) else value for value in values) + b"\0"


def test_parse_list_output_protocol():
    raw = b"".join(
        [
            _fields("dir", "dir", "-5", "-7", "pasta", ""),
            _fields("file", "file", "10", "1700000001", "arquivo.txt", "ignorado"),
            _fields("symlink", "dir", "0", "0", "link", "pasta"),
            _fields("weird", "weird", "0", "0", "estranho", ""),
            _fields("file", "file", "0", "0", "..", ""),
            _fields("file", "file", "0", "0", "a/b", ""),
        ]
    )
    entries, truncated = cf._parse_list_output(raw)
    assert truncated is False
    assert [entry["name"] for entry in entries] == ["pasta", "arquivo.txt", "link", "estranho"]
    assert entries[0] == {
        "name": "pasta",
        "type": "dir",
        "target_type": "dir",
        "size": 0,
        "mtime": 0,
        "link_target": "",
    }
    assert entries[1]["size"] == 10
    assert entries[1]["mtime"] == 1700000001
    assert entries[1]["link_target"] == ""
    assert entries[2]["type"] == "symlink"
    assert entries[2]["target_type"] == "dir"
    assert entries[2]["link_target"] == "pasta"
    assert entries[3]["type"] == "other"
    assert entries[3]["target_type"] == "other"

    entries, truncated = cf._parse_list_output(
        _fields("file", "file", "1", "2", "um", "") + b"!\0" + _fields("file", "file", "1", "2", "dois", "")
    )
    assert truncated is True
    assert [entry["name"] for entry in entries] == ["um"]

    entries, truncated = cf._parse_list_output(b"file\0file\0" + b"1\0" + b"2")
    assert entries == []
    assert truncated is True


def test_parse_walk_output_protocol():
    raw = b"".join(
        [
            _fields("file", "a.txt", "/root/a.txt", "10", "1700000000", ""),
            _fields("dir", "sub", "/root/sub", "0", "0", ""),
            _fields("symlink", "link", "/root/link", "0", "0", "a.txt"),
            _fields("file", "neg", "/root/neg", "-3", "-9", ""),
        ]
    )
    records, flags = cf._parse_walk_output(raw)
    assert flags == {"entries_limit": False, "depth_limit": False, "unreadable": 0, "malformed": False}
    assert records[0] == {
        "kind": "file",
        "rel": "a.txt",
        "path": "/root/a.txt",
        "size": 10,
        "mtime": 1700000000,
    }
    assert records[1]["kind"] == "dir"
    assert records[2]["kind"] == "symlink"
    assert records[3]["size"] == 0
    assert records[3]["mtime"] == 0

    _, flags = cf._parse_walk_output(b"!\0")
    assert flags["entries_limit"] is True
    _, flags = cf._parse_walk_output(b"D\0P\0P\0")
    assert flags["depth_limit"] is True
    assert flags["unreadable"] == 2
    _, flags = cf._parse_walk_output(b"file\0a\0/b\0")
    assert flags["malformed"] is True


def test_archive_name_sanitization_and_deduplication():
    assert cf._sanitize_arc_component("a/b\\c") == "a_b_c"
    assert cf._sanitize_arc_component("a\nb\tc") == "a_b_c"
    assert cf._sanitize_arc_component("") == "_"
    assert cf._sanitize_arc_component(".") == "_"
    assert cf._sanitize_arc_component("..") == "__"
    assert len(cf._sanitize_arc_component("x" * 300)) == 255

    assert cf._safe_rel_arcname("a/b") == "a/b"
    assert cf._safe_rel_arcname("a\\b/c") == "a_b/c"
    assert cf._safe_rel_arcname("../a") is None
    assert cf._safe_rel_arcname("a/../b") is None
    assert cf._safe_rel_arcname("/") is None
    assert cf._safe_rel_arcname("./") is None

    used: set[str] = set()
    assert cf._unique_arcname("a.txt", used) == "a.txt"
    assert cf._unique_arcname("a.txt", used) == "a.txt-2"
    assert cf._unique_arcname("a.txt", used) == "a.txt-3"
    assert cf._unique_arcname("dir/", used) == "dir/"
    assert cf._unique_arcname("dir/", used) == "dir-2/"


def test_content_disposition_encoding_and_sanitization():
    value = files_api._content_disposition("relatório ç.txt")
    assert value.startswith('attachment; filename="')
    assert "filename*=UTF-8''relat%C3%B3rio%20%C3%A7.txt" in value
    assert 'filename="relat_rio _.txt"' in value

    tricky = files_api._content_disposition('a"b\\c\nd.txt')
    assert "\n" not in tricky
    assert 'filename="a_b_c_d.txt"' in tricky
    assert "filename*=UTF-8''a%22b%5Cc%0Ad.txt" in tricky

    long_name = files_api._content_disposition("x" * 300 + ".txt")
    fallback = long_name.split('filename="', 1)[1].split('"', 1)[0]
    assert len(fallback) <= 120

    assert 'filename="arquivo"' in files_api._content_disposition("")


def test_archive_payload_model_normalizes_and_validates():
    payload = files_api.ArchivePayload(paths=["/app//dir/../x.txt", "/app/x.txt", "/app/y.txt"])
    assert payload.paths == ["/app/x.txt", "/app/y.txt"]

    with pytest.raises(ValidationError):
        files_api.ArchivePayload(paths=[])
    with pytest.raises(ValidationError):
        files_api.ArchivePayload(paths=["relativo"])
    with pytest.raises(ValidationError):
        files_api.ArchivePayload(paths=["/../etc"])
    with pytest.raises(ValidationError):
        files_api.ArchivePayload(paths=["/app/a"] * (cf.MAX_ARCHIVE_SELECTION + 1))


def test_workdir_from_inspect():
    assert cf.workdir_from_inspect({"Config": {"WorkingDir": "/app/sub"}}) == "/app/sub"
    assert cf.workdir_from_inspect({"Config": {"WorkingDir": "/app/../work"}}) == "/work"
    assert cf.workdir_from_inspect({"Config": {"WorkingDir": ""}}) == "/"
    assert cf.workdir_from_inspect({"Config": {"WorkingDir": "relativo"}}) == "/"
    assert cf.workdir_from_inspect({}) == "/"
    assert cf.workdir_from_inspect({"Config": None}) == "/"


def test_exec_argv_is_list_without_shell_interpolation(monkeypatch):
    monkeypatch.setattr(config, "DOCKER_BIN", "/opt/docker bin/docker")
    script = "printf '%s' \"$1\""
    evil = "/app/a b; $(touch PWNED) 'aspas' \"duplas\" `id`"
    argv = cf._exec_argv("app", script, [evil], interactive=False)
    assert argv == [
        "/opt/docker bin/docker",
        "exec",
        "app",
        "sh",
        "-c",
        script,
        "sh",
        evil,
    ]
    assert isinstance(argv, list)
    assert all(isinstance(part, str) for part in argv)
    assert argv[-1] == evil

    argv_i = cf._exec_argv("app", script, ["/x"], interactive=True)
    assert argv_i[:4] == ["/opt/docker bin/docker", "exec", "-i", "app"]
    assert argv_i[-1] == "/x"


def test_spawn_process_posix_passes_sanitized_env_and_new_session(monkeypatch):
    captured = {}

    class FakePopen:
        def __init__(self, argv, **kwargs):
            captured["argv"] = argv
            captured["kwargs"] = kwargs

    monkeypatch.setattr(cf.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(cf.plat, "is_windows", lambda: False)
    monkeypatch.setenv("DOCKPILOT_AUTH", "ana:segredo")
    monkeypatch.setenv("DOCKPILOT_AUTH_PASSWORD", "segredo")
    monkeypatch.setenv("DOCKPILOT_TESTE_BENIGNO", "ok")

    sentinel = object()
    result = cf._spawn_process(["/usr/bin/docker", "exec", "app"], stdin=sentinel)
    assert isinstance(result, FakePopen)
    assert captured["argv"] == ["/usr/bin/docker", "exec", "app"]
    kwargs = captured["kwargs"]
    assert kwargs["stdin"] is sentinel
    assert kwargs["stdout"] is subprocess.PIPE
    assert kwargs["stderr"] is subprocess.PIPE
    assert kwargs["start_new_session"] is True
    assert "creationflags" not in kwargs
    env = kwargs["env"]
    assert not any(key.upper().startswith("DOCKPILOT_AUTH") for key in env)
    assert env["DOCKPILOT_TESTE_BENIGNO"] == "ok"


def test_spawn_process_windows_uses_creation_flags_no_window(monkeypatch):
    captured = {}

    class FakePopen:
        def __init__(self, argv, **kwargs):
            captured["argv"] = argv
            captured["kwargs"] = kwargs

    monkeypatch.setattr(cf.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(cf.plat, "is_windows", lambda: True)
    monkeypatch.setattr(cf.plat, "creation_flags_no_window", lambda: 0x08000000)

    cf._spawn_process(["docker", "exec", "app"])
    kwargs = captured["kwargs"]
    assert kwargs["creationflags"] == 0x08000000
    assert "start_new_session" not in kwargs


@pytest.mark.parametrize(
    ("error", "status", "fragment"),
    [
        (FileNotFoundError("docker"), 503, "Docker CLI não encontrado"),
        (PermissionError("negado"), 403, "Sem permissão para executar o Docker CLI"),
        (ValueError("arg"), 400, "Argumentos inválidos"),
        (OSError("detalhe interno secreto"), 503, "Não foi possível executar o Docker CLI"),
    ],
)
def test_spawn_process_maps_os_errors(monkeypatch, error, status, fragment):
    def boom(*args, **kwargs):
        raise error

    monkeypatch.setattr(cf.subprocess, "Popen", boom)
    with pytest.raises(DockerError) as exc:
        cf._spawn_process(["docker", "exec", "app"])
    assert exc.value.status_code == status
    assert fragment in exc.value.message
    if isinstance(error, OSError) and not isinstance(error, (FileNotFoundError, PermissionError)):
        assert "detalhe interno secreto" not in exc.value.message
        assert exc.value.hint


@pytest.mark.parametrize(
    ("code", "stderr", "status", "fragment"),
    [
        (1, "Error response from daemon: No such container: app", 404, "não encontrado"),
        (1, "No such object: abc", 404, "não encontrado"),
        (1, "Container app is paused, unpause the container", 409, "pausado"),
        (1, "container app is not running", 409, "não está em execução"),
        (1, "Cannot connect to the Docker daemon at unix:///x", 503, "conectar ao Docker"),
        (1, "failed to connect to the Docker daemon", 503, "conectar ao Docker"),
        (1, "permission denied while trying to connect to the Docker daemon", 403, "Sem permissão"),
        (127, "", 502, "executar comandos dentro do container"),
        (126, "executable file not found in $PATH", 502, "executar comandos"),
        (17, "", 404, "Caminho não encontrado"),
        (18, "", 403, "Sem permissão para acessar o caminho"),
        (19, "", 400, "link simbólico"),
        (20, "", 400, "diretório"),
        (21, "", 400, "não é um arquivo ou diretório regular"),
        (22, "", 502, "ler o arquivo"),
        (23, "", 400, "não é um diretório"),
        (24, "", 409, "Já existe um arquivo"),
        (25, "", 403, "gravar o arquivo"),
        (26, "", 400, "interrompido ou ficou incompleto"),
        (99, "", 502, "Não foi possível acessar os arquivos"),
    ],
)
def test_raise_exec_error_mapping(code, stderr, status, fragment):
    result = cf.ExecResult(code, b"", stderr.encode("utf-8"))
    with pytest.raises(DockerError) as exc:
        cf._raise_exec_error(result)
    assert exc.value.status_code == status
    assert fragment in exc.value.message
    if stderr:
        assert stderr.strip()[:30] not in exc.value.message
        if exc.value.details:
            assert exc.value.details == stderr.strip()


def test_raise_exec_error_hints_for_conflict_and_paused():
    with pytest.raises(DockerError) as exc:
        cf._raise_exec_error(cf.ExecResult(24, b"", b""))
    assert "substituição" in exc.value.hint
    with pytest.raises(DockerError) as exc:
        cf._raise_exec_error(cf.ExecResult(1, b"", b"Container app is paused"))
    assert "Retomar" in exc.value.hint


def test_kill_process_posix_and_windows(monkeypatch):
    class FakeProc:
        def __init__(self, pid=4242):
            self.pid = pid
            self.returncode = None
            self.polled = 0
            self.waits = []

        def poll(self):
            self.polled += 1
            return self.returncode

        def wait(self, timeout=None):
            self.waits.append(timeout)
            self.returncode = -9
            return self.returncode

        def kill(self):
            self.returncode = -9

    calls = []
    monkeypatch.setattr(cf.plat, "is_windows", lambda: False)
    monkeypatch.setattr(cf.os, "killpg", lambda pid, sig: calls.append((pid, sig)))
    proc = FakeProc()
    cf._kill_process(proc)
    assert calls == [(4242, cf.signal.SIGKILL)]
    assert proc.waits

    calls.clear()
    monkeypatch.setattr(cf.plat, "is_windows", lambda: True)
    monkeypatch.setattr(cf.plat, "kill_process_tree", lambda pid: calls.append(pid) or True)
    proc = FakeProc()
    cf._kill_process(proc)
    assert calls == [4242]

    calls.clear()
    proc = FakeProc()
    proc.returncode = 0
    cf._kill_process(proc)
    assert calls == []


def test_process_stream_read_bounded_and_iter_chunks():
    proc = cf._spawn_process(
        [sys.executable, "-u", "-c", "import sys; sys.stdout.write('a'*70000); sys.stderr.write('erro')"]
    )
    stream = cf._ProcessStream(proc)
    result = stream.read_bounded(10, 100000)
    assert result.returncode == 0
    assert result.stdout == b"a" * 70000
    assert result.stderr == b"erro"
    assert result.truncated is False

    proc = cf._spawn_process(
        [sys.executable, "-u", "-c", "import sys; sys.stdout.write('x'*200000); sys.stdout.flush()"]
    )
    stream = cf._ProcessStream(proc)
    result = stream.read_bounded(10, 1000)
    assert result.truncated is True
    assert result.stdout == b"x" * 1000

    proc = cf._spawn_process(
        [sys.executable, "-u", "-c", "import sys; sys.stdout.buffer.write(b'abc'*30000)"]
    )
    stream = cf._ProcessStream(proc)
    data = b"".join(stream.iter_chunks(timeout=10))
    assert data == b"abc" * 30000
    assert stream.returncode == 0


def test_process_stream_limits_stderr_and_times_out():
    proc = cf._spawn_process(
        [
            sys.executable,
            "-u",
            "-c",
            "import sys, time; sys.stderr.write('e'*30000); sys.stderr.flush(); time.sleep(0.15); sys.stdout.write('ok')",
        ]
    )
    stream = cf._ProcessStream(proc)
    result = stream.read_bounded(10, 100)
    assert result.stdout == b"ok"
    assert len(result.stderr) <= 16384
    assert len(result.stderr) > 0

    proc = cf._spawn_process([sys.executable, "-u", "-c", "import time; time.sleep(15)"])
    stream = cf._ProcessStream(proc)
    started = time.monotonic()
    with pytest.raises(DockerError) as exc:
        stream.read_bounded(0.3, 100)
    assert exc.value.status_code == 504
    assert time.monotonic() - started < 8

    proc = cf._spawn_process([sys.executable, "-u", "-c", "import time; time.sleep(15)"])
    stream = cf._ProcessStream(proc)
    chunks = stream.iter_chunks(timeout=0.3)
    with pytest.raises(DockerError) as exc:
        next(chunks)
    assert exc.value.status_code == 504


def test_list_files_requires_running_container(fake_docker):
    for name, status, fragment in (
        ("stopped", 409, "não está em execução"),
        ("paused", 409, "pausado"),
        ("missing", 404, "não encontrado"),
    ):
        with pytest.raises(DockerError) as exc:
            cf.list_directory(name, "/")
        assert exc.value.status_code == status, name
        assert fragment in exc.value.message

    data = cf.list_directory("app", "/")
    assert data["path"] == "/"
    assert data["entries"] == []


def test_require_running_container_edge_cases(monkeypatch):
    monkeypatch.setattr(cf.docker, "inspect_container", lambda name: {"State": {"Running": True}})
    assert cf.require_running_container("app")["State"]["Running"] is True

    monkeypatch.setattr(cf.docker, "inspect_container", lambda name: ["inesperado"])
    with pytest.raises(DockerError) as exc:
        cf.require_running_container("app")
    assert exc.value.status_code == 502

    monkeypatch.setattr(
        cf.docker,
        "inspect_container",
        lambda name: {"State": {"Running": True, "Status": "exited"}},
    )
    with pytest.raises(DockerError) as exc:
        cf.require_running_container("app")
    assert exc.value.status_code == 409


def test_validate_container_name_rejects_invalid(fake_docker):
    for bad in ("", "../app", "a/b", "-app", "app!", "x" * 200):
        with pytest.raises(DockerError) as exc:
            cf.validate_container_name(bad)
        assert exc.value.status_code == 400, bad
        assert "Nome de container inválido" in exc.value.message


def test_exec_race_container_stopped_between_inspect_and_exec(fake_docker, monkeypatch):
    monkeypatch.setattr(
        cf.docker,
        "inspect_container",
        lambda name: {"State": {"Running": True, "Status": "running", "Paused": False}},
    )
    with pytest.raises(DockerError) as exc:
        cf.list_directory("stopped", "/")
    assert exc.value.status_code == 409
    assert "não está em execução" in exc.value.message


def test_fake_docker_daemon_and_binary_errors(fake_docker, monkeypatch):
    monkeypatch.setenv("FAKE_DOCKER_MODE", "daemon")
    with pytest.raises(DockerError) as exc:
        cf.list_directory("app", "/")
    assert exc.value.status_code == 503
    assert "conectar ao daemon do Docker" in exc.value.message

    monkeypatch.setenv("FAKE_DOCKER_MODE", "permission")
    with pytest.raises(DockerError) as exc:
        cf.list_directory("app", "/")
    assert exc.value.status_code == 403

    monkeypatch.delenv("FAKE_DOCKER_MODE")
    with pytest.raises(DockerError) as exc:
        cf.require_running_container("missing")
    assert exc.value.status_code == 404


def test_list_directory_types_sorting_and_metadata(fake_docker):
    fake_docker.mkdir("/app/adir", mtime=1700000000)
    fake_docker.mkdir("/app/zdir")
    fake_docker.write("/app/Beta.txt", "beta", mtime=1700000002)
    fake_docker.write("/app/alpha.txt", "alpha", mtime=1700000003)
    fake_docker.write("/app/broken", "x")
    fake_docker.write("/app/.hidden", "h", mtime=1700000004)
    fake_docker.symlink("/app/link-dir", "adir")
    fake_docker.symlink("/app/link-file", "alpha.txt")
    os.unlink(fake_docker.host_path("/app/broken"))
    fake_docker.symlink("/app/broken", "nao-existe")

    data = cf.list_directory("app", "/app/.")
    assert data["container"] == "app"
    assert data["path"] == "/app"
    assert data["parent"] == "/"
    assert data["workdir"] == "/app"
    assert data["truncated"] is False
    assert data["limit"] == cf.MAX_LIST_ENTRIES
    names = [entry["name"] for entry in data["entries"]]
    assert names == [
        "adir",
        "zdir",
        ".hidden",
        "alpha.txt",
        "Beta.txt",
        "broken",
        "link-dir",
        "link-file",
    ]
    assert data["count"] == len(names)

    by_name = {entry["name"]: entry for entry in data["entries"]}
    assert by_name["adir"]["type"] == "dir"
    assert by_name["adir"]["mtime"] == 1700000000
    assert by_name["adir"]["path"] == "/app/adir"
    assert by_name["alpha.txt"]["type"] == "file"
    assert by_name["alpha.txt"]["size"] == 5
    assert by_name["alpha.txt"]["mtime"] == 1700000003
    assert by_name["alpha.txt"]["path"] == "/app/alpha.txt"

    link_dir = by_name["link-dir"]
    assert link_dir["type"] == "symlink"
    assert link_dir["target_type"] == "dir"
    assert link_dir["link_target"] == "adir"
    link_file = by_name["link-file"]
    assert link_file["type"] == "symlink"
    assert link_file["target_type"] == "file"
    assert link_file["link_target"] == "alpha.txt"
    broken = by_name["broken"]
    assert broken["type"] == "symlink"
    assert broken["target_type"] == "other"
    assert broken["link_target"] == "nao-existe"

    fake_docker.write("/top.txt", "root")
    root_data = cf.list_directory("app", "/")
    assert root_data["path"] == "/"
    assert root_data["parent"] is None
    assert root_data["entries"][0]["path"] == "/app"
    assert "/top.txt" in [entry["path"] for entry in root_data["entries"]]


def test_list_directory_limit_marks_truncated(fake_docker, monkeypatch):
    for index in range(6):
        fake_docker.write(f"/app/f{index}.txt", str(index))
    monkeypatch.setattr(cf, "MAX_LIST_ENTRIES", 3)
    data = cf.list_directory("app", "/app")
    assert data["limit"] == 3
    assert data["truncated"] is True
    assert len(data["entries"]) == 3
    assert [entry["name"] for entry in data["entries"]] == ["f0.txt", "f1.txt", "f2.txt"]


def test_list_directory_output_truncation_returns_truncated_flag(fake_docker, monkeypatch):
    fake_docker.write("/app/a.txt", "a")
    monkeypatch.setattr(cf, "MAX_LIST_OUTPUT", 5)
    data = cf.list_directory("app", "/app")
    assert data["truncated"] is True


def test_list_directory_errors(fake_docker):
    fake_docker.write("/app/file.txt", "x")
    with pytest.raises(DockerError) as exc:
        cf.list_directory("app", "/app/missing")
    assert exc.value.status_code == 404

    with pytest.raises(DockerError) as exc:
        cf.list_directory("app", "/app/file.txt")
    assert exc.value.status_code == 400
    assert "não é um diretório" in exc.value.message

    fake_docker.symlink("/app/link", ".")
    with pytest.raises(DockerError) as exc:
        cf.list_directory("app", "/app/link")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf.list_directory("app", "relativo")
    assert exc.value.status_code == 400


def test_list_directory_special_characters_are_not_shell_expanded(fake_docker):
    weird_dir = "/app/pasta; com $() e 'aspas'"
    weird_file = "arquivo; touch PWNED_XYZ"
    fake_docker.write(f"{weird_dir}/{weird_file}", "conteudo")
    data = cf.list_directory("app", weird_dir)
    assert data["entries"][0]["name"] == weird_file
    assert data["entries"][0]["path"] == f"{weird_dir}/{weird_file}"
    marker = ROOT / "PWNED_XYZ"
    try:
        assert not marker.exists()
    finally:
        marker.unlink(missing_ok=True)


def test_preview_text_empty_binary_and_truncated(fake_docker):
    fake_docker.write("/app/texto.txt", "olá\nmundo\n", mtime=1700000010)
    data = cf.preview_file("app", "/app/texto.txt")
    assert data["binary"] is False
    assert data["truncated"] is False
    assert data["content"] == "olá\nmundo\n"
    assert data["size"] == len("olá\nmundo\n".encode("utf-8"))
    assert data["mtime"] == 1700000010
    assert data["name"] == "texto.txt"
    assert data["path"] == "/app/texto.txt"
    assert data["limit"] == cf.MAX_PREVIEW_BYTES
    assert data["message"] == ""
    assert data["editable"] is True

    fake_docker.write("/app/vazio.txt", b"")
    empty = cf.preview_file("app", "/app/vazio.txt")
    assert empty["content"] == ""
    assert empty["binary"] is False
    assert empty["truncated"] is False
    assert empty["editable"] is True

    fake_docker.write("/app/bin.dat", b"abc\x00def")
    binary = cf.preview_file("app", "/app/bin.dat")
    assert binary["binary"] is True
    assert binary["content"] == ""
    assert binary["truncated"] is False
    assert binary["editable"] is False
    assert "binário" in binary["message"]

    fake_docker.write("/app/invalido.txt", b"a" * 100 + b"\xff\n")
    invalid_utf8 = cf.preview_file("app", "/app/invalido.txt")
    assert invalid_utf8["binary"] is False
    assert invalid_utf8["truncated"] is False
    assert invalid_utf8["editable"] is False
    assert "UTF-8" in invalid_utf8["message"]
    assert "\ufffd" in invalid_utf8["content"]

    big = b"a" * (cf.MAX_PREVIEW_BYTES + 120)
    fake_docker.write("/app/grande.txt", big)
    truncated = cf.preview_file("app", "/app/grande.txt")
    assert truncated["binary"] is False
    assert truncated["truncated"] is True
    assert len(truncated["content"]) == cf.MAX_PREVIEW_BYTES
    assert truncated["content"] == "a" * cf.MAX_PREVIEW_BYTES
    assert truncated["size"] == len(big)
    assert "Pré-visualização limitada" in truncated["message"]
    assert "2 MB" in truncated["message"]
    assert truncated["editable"] is False


def test_preview_exact_limit_is_not_truncated(fake_docker):
    content = b"b" * cf.MAX_PREVIEW_BYTES
    fake_docker.write("/app/exato.txt", content)
    data = cf.preview_file("app", "/app/exato.txt")
    assert data["truncated"] is False
    assert data["editable"] is True
    assert len(data["content"]) == cf.MAX_PREVIEW_BYTES


def test_preview_errors(fake_docker):
    fake_docker.write("/app/file.txt", "x")
    fake_docker.symlink("/app/link", "file.txt")
    with pytest.raises(DockerError) as exc:
        cf.preview_file("app", "/app/missing.txt")
    assert exc.value.status_code == 404

    with pytest.raises(DockerError) as exc:
        cf.preview_file("app", "/app")
    assert exc.value.status_code == 400
    assert "diretório" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf.preview_file("app", "/app/link")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf.preview_file("app", "/")
    assert exc.value.status_code == 400

    if hasattr(os, "mkfifo"):
        fake_docker.fifo("/app/tubo")
        with pytest.raises(DockerError) as exc:
            cf.preview_file("app", "/app/tubo")
        assert exc.value.status_code == 400


def test_write_text_file_success_and_preserves_mode(fake_docker):
    target = fake_docker.write("/app/config.txt", "antigo", mtime=1700000000)
    target.chmod(0o640)
    content = "novo conteúdo ç\nlinha 2\n"
    result = cf.write_text_file("app", "/app//config.txt", content)
    assert result["ok"] is True
    assert result["container"] == "app"
    assert result["path"] == "/app/config.txt"
    assert result["name"] == "config.txt"
    assert result["size"] == len(content.encode("utf-8"))
    assert result["mtime"] > 0
    assert result["message"] == "Arquivo 'config.txt' salvo com sucesso."
    assert target.read_text(encoding="utf-8") == content
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    leftovers = [
        p.name for p in target.parent.iterdir() if p.name.startswith(".dockpilot-edit-")
    ]
    assert leftovers == []

    fake_docker.write("/app/vazio.txt", "algo")
    empty_result = cf.write_text_file("app", "/app/vazio.txt", "")
    assert empty_result["size"] == 0
    assert fake_docker.host_path("/app/vazio.txt").read_bytes() == b""


def test_write_text_file_validation_and_errors(fake_docker):
    fake_docker.write("/app/file.txt", "original")
    fake_docker.mkdir("/app/dir")
    fake_docker.symlink("/app/link", "file.txt")

    with pytest.raises(DockerError) as exc:
        cf.write_text_file("app", "/app/missing.txt", "x")
    assert exc.value.status_code == 404

    with pytest.raises(DockerError) as exc:
        cf.write_text_file("app", "/app/dir", "x")
    assert exc.value.status_code == 400
    assert "diretório" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf.write_text_file("app", "/app/link", "x")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    for bad_path in ("/", "relativo", "../etc/passwd"):
        with pytest.raises(DockerError) as exc:
            cf.write_text_file("app", bad_path, "x")
        assert exc.value.status_code == 400, bad_path

    with pytest.raises(DockerError) as exc:
        cf.write_text_file("app", "/app/file.txt", "a\x00b")
    assert exc.value.status_code == 400
    assert "nulo" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf.write_text_file("app", "/app/file.txt", "a" * (cf.MAX_WRITE_BYTES + 1))
    assert exc.value.status_code == 413
    assert "2 MB" in exc.value.message

    for name, status in (("stopped", 409), ("paused", 409), ("missing", 404)):
        with pytest.raises(DockerError) as exc:
            cf.write_text_file(name, "/app/file.txt", "x")
        assert exc.value.status_code == status, name

    assert fake_docker.host_path("/app/file.txt").read_text(encoding="utf-8") == "original"
    leftovers = [
        p.name for p in fake_docker.host_path("/app").iterdir() if p.name.startswith(".dockpilot-edit-")
    ]
    assert leftovers == []


def test_file_content_payload_model_validates():
    payload = files_api.FileContentPayload(path="/app//dir/../x.txt", content="abc")
    assert payload.path == "/app/x.txt"
    assert payload.content == "abc"

    for bad in (
        {"path": "/", "content": ""},
        {"path": "relativo", "content": ""},
        {"path": "/app/x.txt", "content": "a\x00b"},
    ):
        with pytest.raises(ValidationError):
            files_api.FileContentPayload(**bad)


def test_download_info_and_stream_chunks(fake_docker):
    payload = bytes((index % 251 for index in range(200_000)))
    fake_docker.write("/app/dados.bin", payload, mtime=1700000020)
    info = cf.download_info("app", "/app//dados.bin")
    assert info == {
        "container": "app",
        "path": "/app/dados.bin",
        "filename": "dados.bin",
        "size": len(payload),
        "mtime": 1700000020,
    }

    stream = cf.open_download_stream("app", info["path"])
    chunks = list(cf.iter_download_chunks(stream))
    assert len(chunks) >= 2
    assert b"".join(chunks) == payload
    assert stream.returncode == 0

    stream = cf.open_download_stream("app", info["path"])
    limited = b"".join(cf.iter_download_chunks(stream, max_bytes=1000))
    assert limited == payload[:1000]

    stream = cf.open_download_stream("app", info["path"])
    generator = cf.iter_download_chunks(stream)
    first = next(generator)
    assert first
    generator.close()
    assert stream._closed is True


def test_download_info_errors_and_limits(fake_docker, monkeypatch):
    fake_docker.write("/app/file.txt", "12345")
    fake_docker.write("/app/huge.bin", "1234567890")
    fake_docker.symlink("/app/link", "file.txt")

    with pytest.raises(DockerError) as exc:
        cf.download_info("app", "/app/missing")
    assert exc.value.status_code == 404

    with pytest.raises(DockerError) as exc:
        cf.download_info("app", "/app")
    assert exc.value.status_code == 400
    assert "diretório" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf.download_info("app", "/app/link")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    monkeypatch.setattr(cf, "MAX_DOWNLOAD_BYTES", 5)
    info = cf.download_info("app", "/app/file.txt")
    assert info["size"] == 5
    with pytest.raises(DockerError) as exc:
        cf.download_info("app", "/app/huge.bin")
    assert exc.value.status_code == 413
    assert "grande demais" in exc.value.message
    assert "5 bytes" in exc.value.message


def test_download_chunks_discards_extra_and_warns_nonzero(fake_docker, caplog):
    fake_docker.write("/app/file.txt", "abcdef")

    class FakeStream:
        returncode = 1

        def __init__(self):
            self.closed = False

        def iter_chunks(self, timeout=None):
            yield b"abc"
            yield b"def"

        def close(self):
            self.closed = True

    stream = FakeStream()
    data = b"".join(cf.iter_download_chunks(stream, max_bytes=4))
    assert data == b"abcd"
    assert stream.closed is True
    assert "código 1" in caplog.text


def test_build_archive_plan_single_dir_skips_symlinks_and_special(fake_docker):
    fake_docker.write("/app/dir1/topo.txt", "root")
    fake_docker.write("/app/dir1/a.txt", "alpha")
    fake_docker.write("/app/dir1/sub/b.txt", "beta")
    fake_docker.write("/app/dir1/.oculto", "h")
    fake_docker.symlink("/app/dir1/link.txt", "a.txt")
    fake_docker.symlink("/app/dir1/linkdir", "sub")
    has_fifo = hasattr(os, "mkfifo")
    if has_fifo:
        fake_docker.fifo("/app/dir1/tubo")

    plan = cf.build_archive_plan("app", ["/app/dir1"])
    assert plan.container == "app"
    assert plan.filename == "dir1.tar.gz"
    arcnames = [entry.arcname for entry in plan.entries]
    assert arcnames[0] == "dir1/"
    assert set(arcnames[1:]) == {
        "dir1/.oculto",
        "dir1/a.txt",
        "dir1/sub/",
        "dir1/sub/b.txt",
        "dir1/topo.txt",
    }
    assert plan.files == 4
    assert plan.total_bytes == len(b"root") + len(b"alpha") + len(b"beta") + len(b"h")
    assert plan.skipped_symlinks == 2
    assert plan.skipped_other == (1 if has_fifo else 0)
    assert plan.skipped_unreadable == 0
    assert plan.used_arcnames == set()

    payload = b"".join(cf.iter_archive_gz(plan))
    assert payload[:2] == b"\x1f\x8b"
    members = _tar_members(payload)
    assert "dir1" in members
    assert members["dir1"][0].isdir()
    assert members["dir1/a.txt"][1] == b"alpha"
    assert members["dir1/sub"][0].isdir()
    assert members["dir1/sub/b.txt"][1] == b"beta"
    assert members["dir1/.oculto"][1] == b"h"
    assert not any("link" in name for name in members)
    assert not any(name.endswith("tubo") for name in members)


def test_build_archive_plan_files_dedup_and_unicode_pax(fake_docker):
    fake_docker.write("/app/topo.txt", "topo")
    fake_docker.write("/app/outro.txt", "outro", mtime=1700000030)
    fake_docker.write("/app/d1/mesmo.txt", "um")
    fake_docker.write("/app/d2/mesmo.txt", "dois")

    plan = cf.build_archive_plan("app", ["/app/d1/mesmo.txt", "/app/d2/mesmo.txt"])
    assert plan.filename == "app-arquivos.tar.gz"
    assert [entry.arcname for entry in plan.entries] == ["mesmo.txt", "mesmo.txt-2"]
    assert plan.files == 2
    assert plan.total_bytes == len("umdois")

    payload = b"".join(cf.iter_archive_gz(plan))
    members = _tar_members(payload)
    assert members["mesmo.txt"][1] == b"um"
    assert members["mesmo.txt-2"][1] == b"dois"

    fake_docker.write("/app/sanitize/a\\b.txt", "barra")
    fake_docker.write("/app/sanitize/a_b.txt", "sublinhado")
    fake_docker.write("/app/sanitize/tab\tname.txt", "tab")
    long_unicode = "é" * 80 + ".txt"
    fake_docker.write(f"/app/sanitize/{long_unicode}", "longo")
    long_ascii = "l" * 130 + ".txt"
    fake_docker.write(f"/app/sanitize/{long_ascii}", "ascii")

    plan = cf.build_archive_plan("app", ["/app/sanitize"])
    names = [entry.arcname for entry in plan.entries]
    assert "sanitize/a_b.txt" in names
    assert "sanitize/a_b.txt-2" in names
    assert names.count("sanitize/a_b.txt") == 1
    assert "sanitize/tab_name.txt" in names
    assert f"sanitize/{long_unicode}" in names
    assert f"sanitize/{long_ascii}" in names

    payload = b"".join(cf.iter_archive_gz(plan))
    members = _tar_members(payload)
    assert {
        members["sanitize/a_b.txt"][1],
        members["sanitize/a_b.txt-2"][1],
    } == {b"barra", b"sublinhado"}
    assert members[f"sanitize/{long_unicode}"][1] == b"longo"
    assert members[f"sanitize/{long_ascii}"][1] == b"ascii"
    assert members["sanitize/tab_name.txt"][1] == b"tab"
    assert b"PaxHeaders" in gzip.decompress(payload)


def test_build_archive_plan_prunes_nested_and_dedupes_selection(fake_docker):
    fake_docker.write("/app/dir/a.txt", "a")
    fake_docker.write("/app/dir/sub/b.txt", "b")
    plan = cf.build_archive_plan(
        "app",
        ["/app/dir", "/app/dir/a.txt", "/app/./dir/sub/../sub/"],
    )
    arcnames = [entry.arcname for entry in plan.entries]
    assert arcnames == ["dir/", "dir/a.txt", "dir/sub/", "dir/sub/b.txt"]
    assert plan.files == 2
    assert plan.filename == "dir.tar.gz"


def test_build_archive_plan_errors(fake_docker, monkeypatch):
    fake_docker.write("/app/file.txt", "12345")
    fake_docker.mkdir("/app/dir")
    fake_docker.symlink("/app/link", "file.txt")

    for paths, status in (
        ([], 400),
        (["/"], 400),
        (["/proc"], 400),
        (["/sys/x"], 400),
        (["/dev"], 400),
        (["/app/missing"], 404),
        (["/app/link"], 400),
    ):
        with pytest.raises(DockerError) as exc:
            cf.build_archive_plan("app", paths)
        assert exc.value.status_code == status, paths

    valid = cf.build_archive_plan("app", ["/app/file.txt"])
    assert valid.files == 1
    assert valid.total_bytes == 5


def test_build_archive_plan_selection_limit_counts_unique_paths(fake_docker, monkeypatch):
    for index in range(3):
        fake_docker.write(f"/app/f{index}.txt", "x")
    monkeypatch.setattr(cf, "MAX_ARCHIVE_SELECTION", 2)
    plan = cf.build_archive_plan("app", ["/app/f0.txt", "/app/./f0.txt"])
    assert plan.files == 1
    with pytest.raises(DockerError) as exc:
        cf.build_archive_plan("app", ["/app/f0.txt", "/app/f1.txt", "/app/f2.txt"])
    assert exc.value.status_code == 400
    assert "máximo 2" in exc.value.message


def test_build_archive_plan_entry_and_file_limits(fake_docker, monkeypatch):
    fake_docker.write("/app/dir/a.txt", "1")
    fake_docker.write("/app/dir/b.txt", "2")

    monkeypatch.setattr(cf, "MAX_ARCHIVE_ENTRIES", 2)
    with pytest.raises(DockerError) as exc:
        cf.build_archive_plan("app", ["/app/dir"])
    assert exc.value.status_code == 413
    assert "entradas" in exc.value.message

    monkeypatch.setattr(cf, "MAX_ARCHIVE_ENTRIES", 1000)
    monkeypatch.setattr(cf, "MAX_ARCHIVE_FILES", 1)
    with pytest.raises(DockerError) as exc:
        cf.build_archive_plan("app", ["/app/dir"])
    assert exc.value.status_code == 413
    assert "arquivos" in exc.value.message


def test_build_archive_plan_file_and_total_byte_limits(fake_docker, monkeypatch):
    fake_docker.write("/app/a.bin", b"12345")
    fake_docker.write("/app/b.bin", b"12345")

    monkeypatch.setattr(cf, "MAX_ARCHIVE_FILE_BYTES", 4)
    with pytest.raises(DockerError) as exc:
        cf.build_archive_plan("app", ["/app/a.bin"])
    assert exc.value.status_code == 413
    assert "excede o limite" in exc.value.message

    monkeypatch.setattr(cf, "MAX_ARCHIVE_FILE_BYTES", 100)
    monkeypatch.setattr(cf, "MAX_ARCHIVE_TOTAL_BYTES", 8)
    with pytest.raises(DockerError) as exc:
        cf.build_archive_plan("app", ["/app/a.bin", "/app/b.bin"])
    assert exc.value.status_code == 413
    assert "limite total" in exc.value.message

    fake_docker.write("/app/outro.bin", b"12345")
    with pytest.raises(DockerError) as exc:
        cf.build_archive_plan("app", ["/app/dir_ausente"])
    assert exc.value.status_code == 404


def test_build_archive_plan_depth_and_walk_output_limits(fake_docker, monkeypatch):
    fake_docker.write("/app/deep/sub/file.txt", "x")
    fake_docker.write("/app/flat/file.txt", "x")

    monkeypatch.setattr(cf, "MAX_ARCHIVE_DEPTH", 1)
    with pytest.raises(DockerError) as exc:
        cf.build_archive_plan("app", ["/app/deep"])
    assert exc.value.status_code == 413
    assert "profundidade" in exc.value.message

    monkeypatch.setattr(cf, "MAX_ARCHIVE_DEPTH", 32)
    monkeypatch.setattr(cf, "MAX_WALK_OUTPUT", 1)
    with pytest.raises(DockerError) as exc:
        cf.build_archive_plan("app", ["/app/flat"])
    assert exc.value.status_code == 413
    assert "entradas" in exc.value.message


def test_archive_streaming_handles_missing_file_with_zero_padding(fake_docker, caplog):
    path = fake_docker.write("/app/sumiu.txt", "abc")
    plan = cf.build_archive_plan("app", ["/app/sumiu.txt"])
    path.unlink()
    payload = b"".join(cf.iter_archive_gz(plan))
    members = _tar_members(payload)
    assert members["sumiu.txt"][1] == b"\x00\x00\x00"
    assert "terminou com código 17" in caplog.text


def test_upload_direct_new_file_and_cleanup(fake_docker):
    fake_docker.mkdir("/app")
    session = cf.start_upload("app", "/app", "novo.txt", False, 11)
    assert session.dest_path == "/app/novo.txt"
    assert session.overwritten is False
    session.write(b"hello ")
    session.write(b"world")
    session.close_stdin()
    result = cf.complete_upload(session)
    assert result["ok"] is True
    assert result["filename"] == "novo.txt"
    assert result["path"] == "/app/novo.txt"
    assert result["size"] == 11
    assert result["overwritten"] is False
    assert fake_docker.host_path("/app/novo.txt").read_bytes() == b"hello world"
    leftovers = [p.name for p in fake_docker.host_path("/app").iterdir() if p.name.startswith(".dockpilot-upload-")]
    assert leftovers == []


def test_upload_direct_root_empty_and_special_filename(fake_docker):
    session = cf.start_upload("app", "/", "vazio.txt", False, 0)
    result = cf.complete_upload(session)
    assert result["path"] == "/vazio.txt"
    assert fake_docker.host_path("/vazio.txt").read_bytes() == b""

    filename = "-rf; touch PWNED_XYZ ç.txt"
    marker = ROOT / "PWNED_XYZ"
    try:
        session = cf.start_upload("app", "/", filename, False, 3)
        session.write(b"abc")
        result = cf.complete_upload(session)
        assert result["filename"] == filename
        assert fake_docker.host_path(f"/{filename}").read_bytes() == b"abc"
        assert not marker.exists()
    finally:
        marker.unlink(missing_ok=True)


def test_upload_overwrite_and_conflicts(fake_docker):
    fake_docker.write("/app/existente.txt", "antigo")
    with pytest.raises(DockerError) as exc:
        cf.start_upload("app", "/app", "existente.txt", False, 4)
    assert exc.value.status_code == 409
    assert "Já existe um arquivo" in exc.value.message
    assert "substituição" in exc.value.hint

    session = cf.start_upload("app", "/app", "existente.txt", True, 4)
    assert session.overwritten is True
    session.write(b"novo")
    result = cf.complete_upload(session)
    assert result["overwritten"] is True
    assert fake_docker.host_path("/app/existente.txt").read_bytes() == b"novo"

    fake_docker.mkdir("/app/pasta")
    with pytest.raises(DockerError) as exc:
        cf.start_upload("app", "/app", "pasta", True, 1)
    assert exc.value.status_code == 409
    assert "diretório" in exc.value.message

    fake_docker.symlink("/app/link", "existente.txt")
    with pytest.raises(DockerError) as exc:
        cf.start_upload("app", "/app", "link", True, 1)
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message


def test_upload_destination_errors(fake_docker, monkeypatch):
    fake_docker.write("/app/arquivo", "x")
    fake_docker.mkdir("/app/realdir")
    fake_docker.symlink("/app/linkdir", "realdir")
    with pytest.raises(DockerError) as exc:
        cf.start_upload("app", "/app/arquivo", "novo.txt", False, 1)
    assert exc.value.status_code == 400
    assert "não é um diretório" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf.start_upload("app", "/app/ausente", "novo.txt", False, 1)
    assert exc.value.status_code == 404

    with pytest.raises(DockerError) as exc:
        cf.start_upload("app", "/app/linkdir", "novo.txt", False, 1)
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf.start_upload("stopped", "/app", "novo.txt", False, 1)
    assert exc.value.status_code == 409


def test_upload_input_validation(fake_docker, monkeypatch):
    fake_docker.mkdir("/app")
    for bad_name, status in (
        ("../evil", 400),
        ("a/b", 400),
        ("..", 400),
        ("\n", 400),
    ):
        with pytest.raises(DockerError) as exc:
            cf.start_upload("app", "/app", bad_name, False, 1)
        assert exc.value.status_code == status, repr(bad_name)

    with pytest.raises(DockerError) as exc:
        cf.start_upload("app", "/app", "x.txt", False, -1)
    assert exc.value.status_code == 400

    with pytest.raises(DockerError) as exc:
        cf.start_upload("app", "/app", "x.txt", True, True)
    assert exc.value.status_code == 400

    with pytest.raises(DockerError) as exc:
        cf.start_upload("app", "relativo", "x.txt", False, 1)
    assert exc.value.status_code == 400

    monkeypatch.setattr(cf, "MAX_UPLOAD_BYTES", 4)
    with pytest.raises(DockerError) as exc:
        cf.start_upload("app", "/app", "x.txt", False, 5)
    assert exc.value.status_code == 413
    assert "4 bytes" in exc.value.message


def test_upload_abort_and_incomplete_cleanup_tmp(fake_docker):
    fake_docker.mkdir("/app")
    session = cf.start_upload("app", "/app", "parcial.txt", False, 100)
    session.write(b"apenas parte")
    time.sleep(0.05)
    session.abort()
    assert session.proc.poll() is not None
    assert not fake_docker.host_path("/app/parcial.txt").exists()
    leftovers = [p.name for p in fake_docker.host_path("/app").iterdir() if p.name.startswith(".dockpilot-upload-")]
    assert leftovers == []

    session = cf.start_upload("app", "/app", "curto.txt", False, 10)
    session.write(b"abc")
    session.close_stdin()
    with pytest.raises(DockerError) as exc:
        cf.complete_upload(session)
    assert exc.value.status_code == 400
    assert "incompleto" in exc.value.message
    assert not fake_docker.host_path("/app/curto.txt").exists()
    leftovers = [p.name for p in fake_docker.host_path("/app").iterdir() if p.name.startswith(".dockpilot-upload-")]
    assert leftovers == []


def test_upload_race_conflict_maps_409(fake_docker):
    fake_docker.mkdir("/app")
    session = cf.start_upload("app", "/app", "corrida.txt", False, 5)
    session.write(b"123")
    time.sleep(0.05)
    fake_docker.write("/app/corrida.txt", "outro")
    session.write(b"45")
    session.close_stdin()
    with pytest.raises(DockerError) as exc:
        cf.complete_upload(session)
    assert exc.value.status_code == 409
    assert fake_docker.host_path("/app/corrida.txt").read_bytes() == b"outro"
    leftovers = [p.name for p in fake_docker.host_path("/app").iterdir() if p.name.startswith(".dockpilot-upload-")]
    assert leftovers == []


def test_upload_api_success_overwrite_and_large_body(client, fake_docker):
    fake_docker.mkdir("/app")
    response = client.post(
        "/api/containers/app/files/upload",
        params={"path": "/app", "filename": "nota.txt"},
        content=b"conteudo",
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["filename"] == "nota.txt"
    assert body["size"] == 8
    assert body["overwritten"] is False
    assert fake_docker.host_path("/app/nota.txt").read_bytes() == b"conteudo"

    conflict = client.post(
        "/api/containers/app/files/upload",
        params={"path": "/app", "filename": "nota.txt"},
        content=b"outro",
    )
    assert conflict.status_code == 409
    assert "Já existe um arquivo" in conflict.json()["detail"]
    assert "substituição" in conflict.json()["hint"]

    overwritten = client.post(
        "/api/containers/app/files/upload",
        params={"path": "/app", "filename": "nota.txt", "overwrite": "true"},
        content=b"substituido",
    )
    assert overwritten.status_code == 200
    assert overwritten.json()["overwritten"] is True
    assert fake_docker.host_path("/app/nota.txt").read_bytes() == b"substituido"

    big = bytes((i % 251 for i in range(1_200_000)))
    large = client.post(
        "/api/containers/app/files/upload",
        params={"path": "/app", "filename": "grande.bin"},
        content=big,
    )
    assert large.status_code == 200
    assert large.json()["size"] == len(big)
    assert fake_docker.host_path("/app/grande.bin").read_bytes() == big

    leftovers = [p.name for p in fake_docker.host_path("/app").iterdir() if p.name.startswith(".dockpilot-upload-")]
    assert leftovers == []


def test_upload_api_validation_errors(client, fake_docker):
    fake_docker.mkdir("/app")
    bad_filename = client.post(
        "/api/containers/app/files/upload",
        params={"path": "/app", "filename": "../fuga.txt"},
        content=b"x",
    )
    assert bad_filename.status_code == 400
    assert not fake_docker.host_path("/fuga.txt").exists()

    bad_path = client.post(
        "/api/containers/app/files/upload",
        params={"path": "../../etc", "filename": "x.txt"},
        content=b"x",
    )
    assert bad_path.status_code == 400

    missing_container = client.post(
        "/api/containers/missing/files/upload",
        params={"path": "/app", "filename": "x.txt"},
        content=b"x",
    )
    assert missing_container.status_code == 404

    stopped = client.post(
        "/api/containers/stopped/files/upload",
        params={"path": "/app", "filename": "x.txt"},
        content=b"x",
    )
    assert stopped.status_code == 409

    paused = client.post(
        "/api/containers/paused/files/upload",
        params={"path": "/app", "filename": "x.txt"},
        content=b"x",
    )
    assert paused.status_code == 409
    assert "pausado" in paused.json()["detail"]


def test_upload_api_requires_content_length_and_limits(fake_docker, monkeypatch):
    fake_docker.mkdir("/app")
    with pytest.raises(DockerError) as exc:
        asyncio.run(_upload_raw([b"abc"], headers={}))
    assert exc.value.status_code == 411
    assert "Content-Length" in exc.value.hint

    with pytest.raises(DockerError) as exc:
        asyncio.run(_upload_raw([b"abc"], headers={"content-length": "abc"}))
    assert exc.value.status_code == 400

    for invalid in ("+3", "-1", "²", "3 4"):
        with pytest.raises(DockerError) as exc:
            asyncio.run(_upload_raw([b"abc"], headers={"content-length": invalid}))
        assert exc.value.status_code == 400, invalid

    with pytest.raises(DockerError) as exc:
        asyncio.run(
            _upload_raw([], headers={"content-length": str(cf.MAX_UPLOAD_BYTES + 1)})
        )
    assert exc.value.status_code == 413
    assert "64 MB" in exc.value.message

    # Strings gigantes não devem chegar a int() (limite de dígitos/DoS).
    with pytest.raises(DockerError) as exc:
        asyncio.run(_upload_raw([], headers={"content-length": "9" * 10_000}))
    assert exc.value.status_code == 413
    assert "64 MB" in exc.value.message

    ok = asyncio.run(
        _upload_raw(
            [b"abc"],
            headers={"content-length": "0003"},
            filename="zeros.txt",
        )
    )
    assert ok["ok"] is True
    assert ok["size"] == 3
    assert fake_docker.host_path("/app/zeros.txt").read_bytes() == b"abc"


def test_upload_api_respects_container_lock(fake_docker):
    from docker_admin.api import containers as containers_api

    fake_docker.mkdir("/app")
    with containers_api._container_lock("app"):
        with pytest.raises(DockerError) as exc:
            asyncio.run(
                _upload_raw(
                    [b"x"],
                    headers={"content-length": "1"},
                    filename="bloqueado.txt",
                )
            )
        assert exc.value.status_code == 409
        assert "andamento" in exc.value.message
    assert not fake_docker.host_path("/app/bloqueado.txt").exists()
    assert [
        p.name for p in fake_docker.host_path("/app").iterdir() if p.name.startswith(".dockpilot-upload-")
    ] == []

    result = asyncio.run(
        _upload_raw(
            [b"ok"],
            headers={"content-length": "2"},
            filename="liberado.txt",
        )
    )
    assert result["ok"] is True
    assert fake_docker.host_path("/app/liberado.txt").read_bytes() == b"ok"


def test_upload_api_stream_mismatch_and_cleanup(fake_docker):
    fake_docker.mkdir("/app")
    with pytest.raises(DockerError) as exc:
        asyncio.run(
            _upload_raw(
                [b"abcd"],
                headers={"content-length": "2"},
                filename="excesso.txt",
            )
        )
    assert exc.value.status_code == 400
    assert not fake_docker.host_path("/app/excesso.txt").exists()
    assert [
        p.name for p in fake_docker.host_path("/app").iterdir() if p.name.startswith(".dockpilot-upload-")
    ] == []

    with pytest.raises(DockerError) as exc:
        asyncio.run(
            _upload_raw(
                [b"ab"],
                headers={"content-length": "5"},
                filename="incompleto.txt",
            )
        )
    assert exc.value.status_code == 400
    assert "incompleto" in exc.value.message
    assert not fake_docker.host_path("/app/incompleto.txt").exists()
    assert [
        p.name for p in fake_docker.host_path("/app").iterdir() if p.name.startswith(".dockpilot-upload-")
    ] == []


def test_upload_api_cancellation_aborts_and_cleans_tmp(fake_docker):
    fake_docker.mkdir("/app")
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            _upload_raw(
                [(b"parcial", True), asyncio.CancelledError()],
                headers={"content-length": "50"},
                filename="cancelado.txt",
            )
        )
    assert not fake_docker.host_path("/app/cancelado.txt").exists()
    leftovers = [
        p.name for p in fake_docker.host_path("/app").iterdir() if p.name.startswith(".dockpilot-upload-")
    ]
    assert leftovers == []


def test_upload_api_stream_matches_declared_chunks(fake_docker):
    fake_docker.mkdir("/app")
    result = asyncio.run(
        _upload_raw(
            [(b"abc", True), (b"def", False)],
            headers={"content-length": "6"},
            filename="fatias.txt",
        )
    )
    assert result["ok"] is True
    assert result["size"] == 6
    assert fake_docker.host_path("/app/fatias.txt").read_bytes() == b"abcdef"


def test_http_save_file_content_success_and_errors(client, fake_docker):
    target = fake_docker.write("/app/nota.txt", "antiga", mtime=1700000000)
    response = client.put(
        "/api/containers/app/files/content",
        json={"path": "/app/nota.txt", "content": "nova ação\n"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["path"] == "/app/nota.txt"
    assert body["name"] == "nota.txt"
    assert body["size"] == len("nova ação\n".encode("utf-8"))
    assert body["mtime"] > 0
    assert int(target.stat().st_mtime) == body["mtime"]
    assert target.read_text(encoding="utf-8") == "nova ação\n"

    preview = client.get(
        "/api/containers/app/files/preview", params={"path": "/app/nota.txt"}
    )
    assert preview.status_code == 200
    assert preview.json()["content"] == "nova ação\n"
    assert preview.json()["editable"] is True

    fake_docker.write("/app/dir/x.txt", "x")
    fake_docker.symlink("/app/link", "nota.txt")
    cases = [
        ("app", {"path": "/app/missing.txt", "content": "x"}, 404),
        ("app", {"path": "/app/dir", "content": "x"}, 400),
        ("app", {"path": "/app/link", "content": "x"}, 400),
        ("app", {"path": "/", "content": "x"}, 422),
        ("app", {"path": "relativo", "content": "x"}, 422),
        ("app", {"path": "/app/nota.txt", "content": "a\x00b"}, 422),
        ("stopped", {"path": "/app/nota.txt", "content": "x"}, 409),
        ("paused", {"path": "/app/nota.txt", "content": "x"}, 409),
        ("missing", {"path": "/app/nota.txt", "content": "x"}, 404),
    ]
    for name, payload, status in cases:
        bad = client.put(f"/api/containers/{name}/files/content", json=payload)
        assert bad.status_code == status, (name, payload)

    too_big = client.put(
        "/api/containers/app/files/content",
        json={"path": "/app/nota.txt", "content": "a" * (cf.MAX_WRITE_BYTES + 1)},
    )
    assert too_big.status_code == 413
    assert "2 MB" in too_big.json()["detail"]
    assert target.read_text(encoding="utf-8") == "nova ação\n"


def test_files_content_route_body_limit_and_fallback(fake_docker, monkeypatch):
    fake_docker.write("/app/nota.txt", "x")
    monkeypatch.setattr("docker_admin.main.MAX_FILE_CONTENT_BODY", 2048)
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        too_big = client.put(
            "/api/containers/app/files/content",
            json={"path": "/app/nota.txt", "content": "a" * 3000},
        )
        assert too_big.status_code == 413
        assert "muito grande" in too_big.json()["detail"]
        assert fake_docker.host_path("/app/nota.txt").read_text(encoding="utf-8") == "x"

        ok = client.put(
            "/api/containers/app/files/content",
            json={"path": "/app/nota.txt", "content": "ok"},
        )
        assert ok.status_code == 200

        huge = b"a" * (1024 * 1024 + 1)
        global_limit = client.put(
            "/api/containers/app/files/archive",
            content=huge,
            headers={"content-type": "application/json"},
        )
        assert global_limit.status_code == 413


def test_http_files_routes_and_download_headers(client, fake_docker):
    fake_docker.write("/app/texto.txt", "conteúdo ç", mtime=1700000040)
    fake_docker.symlink("/app/link", "texto.txt")
    fake_docker.write("/app/dir/a.txt", "a")

    listing = client.get("/api/containers/app/files", params={"path": "/app"})
    assert listing.status_code == 200
    data = listing.json()
    assert data["path"] == "/app"
    assert {entry["name"] for entry in data["entries"]} == {"texto.txt", "link", "dir"}

    preview = client.get(
        "/api/containers/app/files/preview", params={"path": "/app/texto.txt"}
    )
    assert preview.status_code == 200
    assert preview.json()["content"] == "conteúdo ç"

    download = client.get(
        "/api/containers/app/files/download", params={"path": "/app/texto.txt"}
    )
    assert download.status_code == 200
    assert download.content == "conteúdo ç".encode("utf-8")
    assert download.headers["content-type"] == "application/octet-stream"
    assert download.headers["content-length"] == str(len(download.content))
    disposition = download.headers["content-disposition"]
    assert disposition.startswith("attachment; ")
    assert "filename*=UTF-8''" in disposition
    assert download.headers["x-dockpilot-filename"] == "texto.txt"
    assert download.headers["x-dockpilot-size"] == str(len(download.content))

    for route, params, status in (
        ("/api/containers/app/files/preview", {"path": "/app/link"}, 400),
        ("/api/containers/app/files/preview", {"path": "/app/nao"}, 404),
        ("/api/containers/app/files/preview", {"path": "../etc/passwd"}, 400),
        ("/api/containers/app/files/download", {"path": "/app/dir"}, 400),
        ("/api/containers/stopped/files", {"path": "/"}, 409),
        ("/api/containers/paused/files", {"path": "/"}, 409),
        ("/api/containers/missing/files", {"path": "/"}, 404),
    ):
        response = client.get(route, params=params)
        assert response.status_code == status, (route, params)
        assert "detail" in response.json()

    invalid_name = client.get("/api/containers/bad%20name/files")
    assert invalid_name.status_code == 400
    assert "Nome de container inválido" in invalid_name.json()["detail"]


def test_http_archive_endpoint_headers_and_payload(client, fake_docker):
    fake_docker.write("/app/dir/a.txt", "alpha")
    fake_docker.write("/app/dir/sub/b.txt", "beta")
    fake_docker.symlink("/app/dir/link", "a.txt")

    response = client.post(
        "/api/containers/app/files/archive",
        json={"paths": ["/app/dir"]},
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/gzip"
    assert "dir.tar.gz" in response.headers["content-disposition"]
    assert response.headers["x-dockpilot-archive-entries"] == "4"
    assert response.headers["x-dockpilot-archive-files"] == "2"
    assert response.headers["x-dockpilot-archive-bytes"] == str(len("alphabeta"))
    assert response.headers["x-dockpilot-skipped-symlinks"] == "1"
    assert response.headers["x-dockpilot-skipped-other"] == "0"
    assert response.headers["x-dockpilot-skipped-unreadable"] == "0"
    members = _tar_members(response.content)
    assert members["dir/a.txt"][1] == b"alpha"
    assert members["dir/sub/b.txt"][1] == b"beta"
    assert "dir/link" not in members

    fake_docker.write("/app/relatório ç.txt", "x")
    uni = client.post(
        "/api/containers/app/files/archive",
        json={"paths": ["/app/relatório ç.txt"]},
    )
    assert uni.status_code == 200
    disp = uni.headers["content-disposition"]
    assert "filename*=UTF-8''relat%C3%B3rio%20%C3%A7.txt.tar.gz" in disp
    assert 'filename="relat_rio _.txt.tar.gz"' in disp

    for payload, status in (
        ({"paths": []}, 422),
        ({"paths": ["/"]}, 400),
        ({"paths": ["/proc"]}, 400),
        ({"paths": ["relativo"]}, 422),
        ({"paths": ["/app/missing"]}, 404),
        ({"paths": "/app/dir"}, 422),
    ):
        bad = client.post("/api/containers/app/files/archive", json=payload)
        assert bad.status_code == status, payload

    too_many = client.post(
        "/api/containers/app/files/archive",
        json={"paths": [f"/app/f{i}" for i in range(cf.MAX_ARCHIVE_SELECTION + 1)]},
    )
    assert too_many.status_code == 422

    stopped = client.post(
        "/api/containers/stopped/files/archive", json={"paths": ["/app/dir"]}
    )
    assert stopped.status_code == 409


def test_files_routes_require_auth_when_enabled(fake_docker, monkeypatch):
    fake_docker.write("/app/a.txt", "a")
    monkeypatch.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get("/api/containers/app/files").status_code == 401
        assert client.get(
            "/api/containers/app/files/preview", params={"path": "/app/a.txt"}
        ).status_code == 401
        assert client.post(
            "/api/containers/app/files/archive", json={"paths": ["/app/a.txt"]}
        ).status_code == 401
        assert client.post(
            "/api/containers/app/files/upload",
            params={"path": "/app", "filename": "novo.txt"},
            content=b"x",
        ).status_code == 401
        assert not fake_docker.host_path("/app/novo.txt").exists()

        login = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            follow_redirects=False,
        )
        assert login.status_code == 303
        assert client.get("/api/containers/app/files").status_code == 200
        assert client.get(
            "/api/containers/app/files/preview", params={"path": "/app/a.txt"}
        ).status_code == 200


def test_files_routes_keep_csrf_protection(fake_docker):
    fake_docker.write("/app/a.txt", "a")
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        evil = {"host": "localhost", "origin": "https://evil.example"}
        assert (
            client.post(
                "/api/containers/app/files/archive",
                json={"paths": ["/app/a.txt"]},
                headers=evil,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/containers/app/files/upload",
                params={"path": "/app", "filename": "csrf.txt"},
                content=b"x",
                headers=evil,
            ).status_code
            == 403
        )
        assert not fake_docker.host_path("/app/csrf.txt").exists()

        assert (
            client.get(
                "/api/containers/app/files",
                headers={"host": "localhost", "origin": "https://evil.example"},
            ).status_code
            == 200
        )
        ok = client.post(
            "/api/containers/app/files/archive",
            json={"paths": ["/app/a.txt"]},
            headers={"host": "localhost", "origin": "http://localhost"},
        )
        assert ok.status_code == 200


def test_openapi_lists_files_routes():
    app = create_app()
    schema = app.openapi()
    paths = schema["paths"]
    expected = {
        "/api/containers/{name}/files": {"get"},
        "/api/containers/{name}/files/preview": {"get"},
        "/api/containers/{name}/files/download": {"get"},
        "/api/containers/{name}/files/archive": {"post"},
        "/api/containers/{name}/files/upload": {"post"},
        "/api/containers/{name}/files/content": {"put"},
    }
    for route, methods in expected.items():
        assert route in paths, route
        assert methods.issubset(set(paths[route].keys())), route
        for method in methods:
            assert paths[route][method].get("tags")


def test_frontend_files_component_ux_and_safety_markers():
    source = (ROOT / "static/js/components/container-files.js").read_text(encoding="utf-8")
    assert "export function openContainerFilesModal" in source
    assert 'from "../ui.js"' in source
    assert 'from "../utils.js"' in source
    for fragment in (
        "modal-xl",
        'role="tree"',
        'role="treeitem"',
        "aria-expanded",
        'role="status" aria-live="polite"',
        "data-files-check",
        'data-files-action="toggle"',
        "autofocus",
        "captureTreeFocus",
        "restoreTreeFocus",
        "MAX_UPLOAD_BYTES = 64 * 1024 * 1024",
        "MAX_SELECTION = 100",
        "MAX_LIST_ENTRIES = 5000",
        "MAX_EDIT_BYTES = 2 * 1024 * 1024",
        "data-preview-edit",
        "data-preview-cancel-edit",
        "data-preview-save",
        "data-preview-editor",
        "api.containers.saveFile(",
        "Ctrl+S",
        "pre.textContent = data.content",
        "copyWithToast",
        "confirmDialog",
        "Substituir arquivo?",
        "substituí-lo",
        "overwrite: true",
        "api.containers.files(",
        "api.containers.previewFile(",
        "api.containers.downloadFile(",
        "api.containers.downloadArchive(",
        "api.containers.uploadFile(",
        "escapeHtml(node.path)",
        "Nenhum item selecionado",
        "Baixar selecionados",
        "Enviar arquivo",
        "Pré-visualizar",
        "Copiar caminho",
        "ilegível",
    ):
        assert fragment in source, fragment
    assert "pre.innerHTML = data.content" not in source
    assert "innerHTML = data.content" not in source


def test_frontend_entry_points_buttons_and_api_helpers():
    containers = (ROOT / "static/js/pages/containers.js").read_text(encoding="utf-8")
    dialogs = (ROOT / "static/js/components/container-dialogs.js").read_text(encoding="utf-8")
    api = (ROOT / "static/js/api.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/app.css").read_text(encoding="utf-8")

    assert "openContainerFilesModal" in containers
    assert 'data-action="files"' in containers
    assert 'data-name="${name}"' in containers
    assert 'title="Navegar pelos arquivos do container"' in containers
    assert "encodeURIComponent(name)" in containers
    assert 'label: "Arquivos"' in containers
    assert "hint: running ? \"\" : paused ? \"pausado\" : \"parado\"" in containers
    assert "Inicie o container antes de acessar os arquivos." in containers

    assert "openContainerFilesModal" in dialogs
    assert 'data-drawer="files"' in dialogs
    assert "Retome o container para acessar os arquivos" in dialogs
    assert "Inicie o container antes de acessar os arquivos" in dialogs
    assert "const filesBtn = $('[data-drawer=\"files\"]')" in dialogs
    assert "encodeURIComponent(name)" in dialogs

    assert "const enc = encodeURIComponent;" in api
    assert "/files${qs({ path })}" in api
    assert "/files/preview${qs({ path })}" in api
    assert "/files/download${qs({ path })}" in api
    assert "/files/archive" in api
    assert "/files/upload${qs({ path, filename, overwrite })}" in api
    assert "/files/content" in api
    assert "saveFile:" in api
    assert "Content-Disposition" in api
    assert "dispositionFilename" in api
    assert "URL.createObjectURL" in api
    assert "URL.revokeObjectURL" in api
    assert "X-DockPilot-Archive-Entries" in api
    assert "X-DockPilot-Skipped-Symlinks" in api
    assert "overwrite = false" in api

    for selector in (
        ".files-modal",
        ".files-toolbar",
        ".files-search",
        ".files-status",
        ".files-tree",
        ".files-row",
        ".files-name",
        ".files-check",
        ".files-chevron",
        ".files-actions",
        ".files-row-status",
        ".files-preview-pre",
        ".files-editor",
        ".files-edit-area",
        ".files-edit-foot",
        "@media (max-width: 640px)",
        ":focus-visible",
    ):
        assert selector in css, selector


def test_create_entry_file_dir_and_validation(fake_docker, monkeypatch):
    fake_docker.mkdir("/app")
    dir_result = cf.create_entry("app", "/app//nova-pasta/", "dir")
    assert dir_result["ok"] is True
    assert dir_result["path"] == "/app/nova-pasta"
    assert dir_result["parent"] == "/app"
    assert dir_result["name"] == "nova-pasta"
    assert dir_result["type"] == "dir"
    assert dir_result["size"] == 0
    assert dir_result["mtime"] > 0
    assert "Diretório 'nova-pasta' criado" in dir_result["message"]
    assert fake_docker.host_path("/app/nova-pasta").is_dir()

    content = "olá\nmundo ç\n"
    file_result = cf.create_entry("app", "/app/nova-pasta/nota.txt", "file", content)
    assert file_result["ok"] is True
    assert file_result["path"] == "/app/nova-pasta/nota.txt"
    assert file_result["parent"] == "/app/nova-pasta"
    assert file_result["name"] == "nota.txt"
    assert file_result["type"] == "file"
    assert file_result["size"] == len(content.encode("utf-8"))
    assert file_result["mtime"] > 0
    assert "Arquivo 'nota.txt' criado" in file_result["message"]
    assert (
        fake_docker.host_path("/app/nova-pasta/nota.txt").read_text(encoding="utf-8")
        == content
    )
    leftovers = [
        p.name
        for p in fake_docker.host_path("/app/nova-pasta").iterdir()
        if p.name.startswith(".dockpilot-create-")
    ]
    assert leftovers == []

    empty_result = cf.create_entry("app", "/app/vazio.txt")
    assert empty_result["type"] == "file"
    assert empty_result["size"] == 0
    assert fake_docker.host_path("/app/vazio.txt").read_bytes() == b""

    fake_docker.write("/app/existente.txt", "original")
    with pytest.raises(DockerError) as exc:
        cf.create_entry("app", "/app/existente.txt", "file", "novo")
    assert exc.value.status_code == 409
    assert "Já existe" in exc.value.message
    assert fake_docker.host_path("/app/existente.txt").read_text(encoding="utf-8") == "original"

    with pytest.raises(DockerError) as exc:
        cf.create_entry("app", "/app/nova-pasta", "dir")
    assert exc.value.status_code == 409

    with pytest.raises(DockerError) as exc:
        cf.create_entry("app", "/app/ausente/x.txt", "file")
    assert exc.value.status_code == 404

    with pytest.raises(DockerError) as exc:
        cf.create_entry("app", "/", "file")
    assert exc.value.status_code == 400
    assert "raiz" in exc.value.message

    for bad in ("/app/../x.txt", "/../x.txt", "../x.txt", "relativo"):
        with pytest.raises(DockerError) as exc:
            cf.create_entry("app", bad, "file")
        assert exc.value.status_code == 400, bad

    with pytest.raises(DockerError) as exc:
        cf.create_entry("app", "/app/a\\b.txt", "file")
    assert exc.value.status_code == 400
    with pytest.raises(DockerError) as exc:
        cf.create_entry("app", "/app/" + "x" * 256, "file")
    assert exc.value.status_code == 400

    with pytest.raises(DockerError) as exc:
        cf.create_entry("app", "/app/dir-com-conteudo", "dir", "x")
    assert exc.value.status_code == 400

    with pytest.raises(DockerError) as exc:
        cf.create_entry("app", "/app/nulo.txt", "file", "a\x00b")
    assert exc.value.status_code == 400

    with pytest.raises(DockerError) as exc:
        cf.create_entry("app", "/app/tipo.txt", "socket")
    assert exc.value.status_code == 400

    monkeypatch.setattr(cf, "MAX_WRITE_BYTES", 4)
    with pytest.raises(DockerError) as exc:
        cf.create_entry("app", "/app/grande.txt", "file", "12345")
    assert exc.value.status_code == 413
    assert "4 bytes" in exc.value.message
    assert not fake_docker.host_path("/app/grande.txt").exists()

    for name, status in (("stopped", 409), ("paused", 409), ("missing", 404)):
        with pytest.raises(DockerError) as exc:
            cf.create_entry(name, "/app/x.txt", "file")
        assert exc.value.status_code == status, name


def test_create_entry_rejects_symlinks_and_special_names(fake_docker):
    fake_docker.mkdir("/app/real")
    fake_docker.write("/app/real/base.txt", "base")
    fake_docker.symlink("/app/linkdir", "real")
    fake_docker.symlink("/app/linktarget", "real/base.txt")
    fake_docker.symlink("/app/quebrado", "nao-existe")

    with pytest.raises(DockerError) as exc:
        cf.create_entry("app", "/app/linkdir/novo.txt", "file")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message
    assert not fake_docker.host_path("/app/real/novo.txt").exists()

    with pytest.raises(DockerError) as exc:
        cf.create_entry("app", "/app/linktarget", "file")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf.create_entry("app", "/app/quebrado", "file")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    weird_name = "-rf; touch PWNED_CREATE ç.txt"
    weird_content = "$(touch PWNED_CREATE) `id`; echo oi\n"
    marker = ROOT / "PWNED_CREATE"
    marker2 = Path("/tmp/PWNED_CREATE")
    try:
        result = cf.create_entry("app", f"/app/{weird_name}", "file", weird_content)
        assert result["name"] == weird_name
        assert (
            fake_docker.host_path(f"/app/{weird_name}").read_text(encoding="utf-8")
            == weird_content
        )
        assert not marker.exists()
        assert not marker2.exists()
    finally:
        marker.unlink(missing_ok=True)
        marker2.unlink(missing_ok=True)


def test_rename_entry_success_and_errors(fake_docker):
    fake_docker.write("/app/arquivo.txt", "dados")
    fake_docker.mkdir("/app/pasta/sub")
    fake_docker.write("/app/pasta/sub/a.txt", "a")
    real = fake_docker.mkdir("/app/real")
    fake_docker.write("/app/real/x.txt", "x")
    fake_docker.symlink("/app/linkdir", "real")
    fake_docker.symlink("/app/linkorigem", "arquivo.txt")
    fake_docker.symlink("/app/linkdestino", "arquivo.txt")

    result = cf.rename_entry("app", "/app//arquivo.txt", "renomeado.txt")
    assert result["ok"] is True
    assert result["old_path"] == "/app/arquivo.txt"
    assert result["new_path"] == "/app/renomeado.txt"
    assert result["path"] == "/app/renomeado.txt"
    assert result["name"] == "renomeado.txt"
    assert result["type"] == "file"
    assert result["size"] == 5
    assert "renomeado para 'renomeado.txt'" in result["message"]
    assert not fake_docker.host_path("/app/arquivo.txt").exists()
    assert fake_docker.host_path("/app/renomeado.txt").read_text(encoding="utf-8") == "dados"

    dir_result = cf.rename_entry("app", "/app/pasta", "pasta-nova")
    assert dir_result["type"] == "dir"
    assert fake_docker.host_path("/app/pasta-nova/sub/a.txt").read_text(encoding="utf-8") == "a"

    with pytest.raises(DockerError) as exc:
        cf.rename_entry("app", "/app/renomeado.txt", "pasta-nova")
    assert exc.value.status_code == 409
    assert "Já existe" in exc.value.message
    assert fake_docker.host_path("/app/renomeado.txt").read_text(encoding="utf-8") == "dados"

    with pytest.raises(DockerError) as exc:
        cf.rename_entry("app", "/app/ausente.txt", "x.txt")
    assert exc.value.status_code == 404

    with pytest.raises(DockerError) as exc:
        cf.rename_entry("app", "/app/renomeado.txt", "renomeado.txt")
    assert exc.value.status_code == 400

    for bad_name in ("../fora", "a/b", "..", ""):
        with pytest.raises(DockerError) as exc:
            cf.rename_entry("app", "/app/renomeado.txt", bad_name)
        assert exc.value.status_code == 400, repr(bad_name)

    with pytest.raises(DockerError) as exc:
        cf.rename_entry("app", "/", "x")
    assert exc.value.status_code == 400
    assert "raiz" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf.rename_entry("app", "/app/linkorigem", "outro.txt")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message
    assert fake_docker.host_path("/app/renomeado.txt").exists()

    with pytest.raises(DockerError) as exc:
        cf.rename_entry("app", "/app/renomeado.txt", "linkdestino")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message
    assert fake_docker.host_path("/app/renomeado.txt").read_text(encoding="utf-8") == "dados"

    with pytest.raises(DockerError) as exc:
        cf.rename_entry("app", "/app/linkdir/x.txt", "y.txt")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message
    assert fake_docker.host_path("/app/real/x.txt").exists()
    assert not fake_docker.host_path("/app/real/y.txt").exists()

    with pytest.raises(DockerError) as exc:
        cf.rename_entry("app", "/app/./renomeado.txt/../renomeado.txt", "z.txt")
    assert exc.value.status_code == 400

    for name, status in (("stopped", 409), ("missing", 404)):
        with pytest.raises(DockerError) as exc:
            cf.rename_entry(name, "/app/renomeado.txt", "z.txt")
        assert exc.value.status_code == status, name


def test_move_entries_single_multiple_and_errors(fake_docker):
    fake_docker.write("/app/a.txt", "a")
    fake_docker.write("/app/src/b.txt", "b")
    fake_docker.mkdir("/app/src/sub")
    fake_docker.write("/app/src/sub/c.txt", "c")
    fake_docker.mkdir("/app/dest")

    result = cf.move_entries(
        "app", ["/app/a.txt", "/app/src/b.txt", "/app/src/sub"], "/app//dest/"
    )
    assert result["ok"] is True
    assert result["destination"] == "/app/dest"
    assert result["sources"] == ["/app/a.txt", "/app/src/b.txt", "/app/src/sub"]
    assert result["count"] == 3
    assert "3 itens movidos" in result["message"]
    assert result["moved"] == [
        {"from": "/app/a.txt", "to": "/app/dest/a.txt", "name": "a.txt"},
        {"from": "/app/src/b.txt", "to": "/app/dest/b.txt", "name": "b.txt"},
        {"from": "/app/src/sub", "to": "/app/dest/sub", "name": "sub"},
    ]
    assert fake_docker.host_path("/app/dest/a.txt").read_text(encoding="utf-8") == "a"
    assert fake_docker.host_path("/app/dest/b.txt").read_text(encoding="utf-8") == "b"
    assert fake_docker.host_path("/app/dest/sub/c.txt").read_text(encoding="utf-8") == "c"
    assert not fake_docker.host_path("/app/a.txt").exists()
    assert not fake_docker.host_path("/app/src/b.txt").exists()
    assert not fake_docker.host_path("/app/src/sub").exists()

    fake_docker.write("/app/root-move.txt", "r")
    root_result = cf.move_entries("app", ["/app/root-move.txt"], "/")
    assert root_result["destination"] == "/"
    assert root_result["moved"][0]["to"] == "/root-move.txt"
    assert fake_docker.host_path("/root-move.txt").read_text(encoding="utf-8") == "r"

    fake_docker.write("/app/conflito.txt", "src")
    fake_docker.write("/app/dest/conflito.txt", "dest")
    fake_docker.write("/app/outro.txt", "outro")
    with pytest.raises(DockerError) as exc:
        cf.move_entries(
            "app", ["/app/conflito.txt", "/app/outro.txt"], "/app/dest"
        )
    assert exc.value.status_code == 409
    assert "Já existe" in exc.value.message
    assert fake_docker.host_path("/app/conflito.txt").read_text(encoding="utf-8") == "src"
    assert fake_docker.host_path("/app/dest/conflito.txt").read_text(encoding="utf-8") == "dest"
    assert fake_docker.host_path("/app/outro.txt").read_text(encoding="utf-8") == "outro"

    fake_docker.write("/app/dup1/mesmo.txt", "um")
    fake_docker.write("/app/dup2/mesmo.txt", "dois")
    fake_docker.mkdir("/app/dupdest")
    with pytest.raises(DockerError) as exc:
        cf.move_entries("app", ["/app/dup1/mesmo.txt", "/app/dup2/mesmo.txt"], "/app/dupdest")
    assert exc.value.status_code == 409
    assert fake_docker.host_path("/app/dup1/mesmo.txt").exists()
    assert fake_docker.host_path("/app/dup2/mesmo.txt").exists()

    with pytest.raises(DockerError) as exc:
        cf.move_entries("app", ["/app/dest"], "/app/ausente")
    assert exc.value.status_code == 404

    fake_docker.write("/app/nao-dir", "x")
    with pytest.raises(DockerError) as exc:
        cf.move_entries("app", ["/app/dest/a.txt"], "/app/nao-dir")
    assert exc.value.status_code == 400

    fake_docker.mkdir("/app/self/sub")
    with pytest.raises(DockerError) as exc:
        cf.move_entries("app", ["/app/self"], "/app/self/sub")
    assert exc.value.status_code == 400
    assert "dentro dele mesmo" in exc.value.message
    assert fake_docker.host_path("/app/self").is_dir()

    with pytest.raises(DockerError) as exc:
        cf.move_entries("app", ["/app/self"], "/app/self")
    assert exc.value.status_code == 400

    for bad in (["/"], ["/app/../etc"], ["relativo"], []):
        with pytest.raises(DockerError) as exc:
            cf.move_entries("app", bad, "/app/dest")
        assert exc.value.status_code == 400, bad

    with pytest.raises(DockerError) as exc:
        cf.move_entries("app", ["/app/dest/a.txt"], "/app/../dest")
    assert exc.value.status_code == 400

    pruned = cf.move_entries(
        "app", ["/app/dest/sub", "/app/dest/sub/c.txt"], "/app/src"
    )
    assert pruned["ok"] is True
    assert pruned["count"] == 1
    assert pruned["sources"] == ["/app/dest/sub"]
    assert not fake_docker.host_path("/app/dest/sub").exists()
    assert fake_docker.host_path("/app/src/sub/c.txt").read_text(encoding="utf-8") == "c"

    fake_docker.write("/app/real/x.txt", "x")
    fake_docker.symlink("/app/linkdir", "real")
    fake_docker.symlink("/app/linkfile", "real/x.txt")
    fake_docker.mkdir("/app/alvo")
    with pytest.raises(DockerError) as exc:
        cf.move_entries("app", ["/app/linkfile"], "/app/alvo")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf.move_entries("app", ["/app/real/x.txt"], "/app/linkdir")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    fake_docker.write("/app/alvo/x.txt", "alvo")
    with pytest.raises(DockerError) as exc:
        cf.move_entries("app", ["/app/real/x.txt"], "/app/alvo")
    assert exc.value.status_code == 409

    for name, status in (("stopped", 409), ("missing", 404)):
        with pytest.raises(DockerError) as exc:
            cf.move_entries(name, ["/app/dest/a.txt"], "/app/dest")
        assert exc.value.status_code == status, name


def test_delete_entry_files_dirs_recursive_and_errors(fake_docker):
    fake_docker.write("/app/um.txt", "um")
    fake_docker.write("/app/dois.txt", "dois")
    fake_docker.write("/app/fora.txt", "fora")
    fake_docker.mkdir("/app/arvore/sub")
    fake_docker.write("/app/arvore/a.txt", "a")
    fake_docker.write("/app/arvore/.oculto", "h")
    fake_docker.symlink("/app/arvore/link-fora", "../fora.txt")

    single = cf.delete_entry("app", "/app//um.txt")
    assert single["ok"] is True
    assert single["paths"] == ["/app/um.txt"]
    assert single["deleted"] == ["/app/um.txt"]
    assert single["count"] == 1
    assert "'um.txt' excluído" in single["message"]
    assert not fake_docker.host_path("/app/um.txt").exists()

    recursive = cf.delete_entry("app", ["/app/arvore", "/app/arvore/a.txt"])
    assert recursive["count"] == 1
    assert recursive["paths"] == ["/app/arvore"]
    assert not fake_docker.host_path("/app/arvore").exists()
    assert fake_docker.host_path("/app/fora.txt").read_text(encoding="utf-8") == "fora"

    multi = cf.delete_entry("app", ["/app/dois.txt", "/app/fora.txt", "/app/dois.txt"])
    assert multi["count"] == 2
    assert set(multi["deleted"]) == {"/app/dois.txt", "/app/fora.txt"}
    assert "2 itens excluídos" in multi["message"]
    assert not fake_docker.host_path("/app/dois.txt").exists()
    assert not fake_docker.host_path("/app/fora.txt").exists()

    with pytest.raises(DockerError) as exc:
        cf.delete_entry("app", "/app/ausente.txt")
    assert exc.value.status_code == 404

    fake_docker.write("/app/real/seguro.txt", "seguro")
    fake_docker.symlink("/app/linkdir", "real")
    fake_docker.symlink("/app/linkfile", "real/seguro.txt")

    with pytest.raises(DockerError) as exc:
        cf.delete_entry("app", "/app/linkfile")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message
    assert fake_docker.host_path("/app/real/seguro.txt").exists()

    with pytest.raises(DockerError) as exc:
        cf.delete_entry("app", "/app/linkdir/seguro.txt")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message
    assert fake_docker.host_path("/app/real/seguro.txt").exists()

    for bad in ("/", "/app/..", "/../etc/passwd", "/app/../x", "relativo"):
        with pytest.raises(DockerError) as exc:
            cf.delete_entry("app", bad)
        assert exc.value.status_code == 400, bad

    with pytest.raises(DockerError) as exc:
        cf.delete_entry("app", [])
    assert exc.value.status_code == 400

    with pytest.raises(DockerError) as exc:
        cf.delete_entry("app", 123)
    assert exc.value.status_code == 400

    for name, status in (("stopped", 409), ("paused", 409), ("missing", 404)):
        with pytest.raises(DockerError) as exc:
            cf.delete_entry(name, "/app/real/seguro.txt")
        assert exc.value.status_code == status, name


def test_delete_entry_selection_limit(fake_docker, monkeypatch):
    monkeypatch.setattr(cf, "MAX_MUTATION_SELECTION", 2)
    fake_docker.write("/app/a", "a")
    with pytest.raises(DockerError) as exc:
        cf.delete_entry("app", ["/app/a", "/app/b", "/app/c"])
    assert exc.value.status_code == 400
    assert "máximo 2" in exc.value.message
    with pytest.raises(DockerError) as exc:
        cf.move_entries("app", ["/app/a", "/app/b", "/app/c"], "/app")
    assert exc.value.status_code == 400


@pytest.mark.parametrize(
    ("code", "status", "fragment"),
    [
        (29, 400, "raiz do container"),
        (30, 409, "Já existe um item"),
        (31, 404, "não existe"),
        (32, 400, "Destino ou entrada inválida"),
        (33, 400, "dentro dele mesmo"),
        (34, 403, "Sem permissão"),
        (35, 500, "Não foi possível concluir"),
        (36, 400, "Tipo de entrada"),
    ],
)
def test_raise_exec_error_new_mutation_codes(code, status, fragment):
    result = cf.ExecResult(code, b"", b"")
    with pytest.raises(DockerError) as exc:
        cf._raise_exec_error(result)
    assert exc.value.status_code == status
    assert fragment in exc.value.message
    assert exc.value.hint is not None


def test_new_file_mutation_payload_models_validate():
    payload = files_api.CreateEntryPayload(
        path="/app//dir/./novo.txt", type="file", content="abc"
    )
    assert payload.path == "/app/dir/novo.txt"
    assert payload.type == "file"
    assert payload.content == "abc"

    dir_payload = files_api.CreateEntryPayload(path="/app/nova", type="dir")
    assert dir_payload.type == "dir"
    assert dir_payload.content == ""

    for bad in (
        {"path": "/", "type": "file"},
        {"path": "/app/../x", "type": "file"},
        {"path": "relativo", "type": "file"},
        {"path": "/app/a\\b", "type": "file"},
        {"path": "/app/" + "x" * 256, "type": "file"},
        {"path": "/app/x", "type": "file", "content": "a\x00b"},
        {"path": "/app/x", "type": "dir", "content": "x"},
        {"path": "/app/x", "type": "socket"},
    ):
        with pytest.raises(ValidationError):
            files_api.CreateEntryPayload(**bad)

    rename = files_api.RenameEntryPayload(
        path="/app//dir/arquivo.txt", new_name="outro.txt"
    )
    assert rename.path == "/app/dir/arquivo.txt"
    assert rename.new_name == "outro.txt"
    for bad in (
        {"path": "/", "new_name": "x"},
        {"path": "/app/../x", "new_name": "x"},
        {"path": "relativo", "new_name": "x"},
        {"path": "/app/x", "new_name": "../fora"},
        {"path": "/app/x", "new_name": "a/b"},
        {"path": "/app/x", "new_name": ".."},
    ):
        with pytest.raises(ValidationError):
            files_api.RenameEntryPayload(**bad)

    move = files_api.MoveEntriesPayload(
        paths=["/app//a", "/app/a", "/app/b"],
        destination="/app//dest",
    )
    assert move.paths == ["/app/a", "/app/b"]
    assert move.destination == "/app/dest"
    root_dest = files_api.MoveEntriesPayload(paths=["/app/a"], destination="/")
    assert root_dest.destination == "/"

    too_many = [f"/app/f{i}" for i in range(cf.MAX_MUTATION_SELECTION + 1)]
    for bad in (
        {"paths": [], "destination": "/app"},
        {"paths": ["relativo"], "destination": "/app"},
        {"paths": ["/"], "destination": "/app"},
        {"paths": ["/app/../x"], "destination": "/app"},
        {"paths": ["/app/a"], "destination": "../dest"},
        {"paths": too_many, "destination": "/app"},
    ):
        with pytest.raises(ValidationError):
            files_api.MoveEntriesPayload(**bad)

    delete = files_api.DeleteEntriesPayload(paths=["/app//a", "/app/a", "/app/b"])
    assert delete.paths == ["/app/a", "/app/b"]
    for bad in (
        {"paths": []},
        {"paths": ["relativo"]},
        {"paths": ["/"]},
        {"paths": ["/app/../x"]},
        {"paths": too_many},
    ):
        with pytest.raises(ValidationError):
            files_api.DeleteEntriesPayload(**bad)


def test_http_file_mutation_routes_success(client, fake_docker):
    fake_docker.mkdir("/app")
    created_dir = client.post(
        "/api/containers/app/files/create",
        json={"path": "/app/nova", "type": "dir"},
    )
    assert created_dir.status_code == 200
    assert created_dir.json()["ok"] is True
    assert created_dir.json()["type"] == "dir"
    assert created_dir.json()["path"] == "/app/nova"
    assert fake_docker.host_path("/app/nova").is_dir()

    created_file = client.post(
        "/api/containers/app/files/create",
        json={"path": "/app/nova/nota.txt", "type": "file", "content": "conteúdo ç"},
    )
    assert created_file.status_code == 200
    body = created_file.json()
    assert body["ok"] is True
    assert body["type"] == "file"
    assert body["name"] == "nota.txt"
    assert body["size"] == len("conteúdo ç".encode("utf-8"))
    assert "message" in body
    assert (
        fake_docker.host_path("/app/nova/nota.txt").read_text(encoding="utf-8")
        == "conteúdo ç"
    )

    preview = client.get(
        "/api/containers/app/files/preview",
        params={"path": "/app/nova/nota.txt"},
    )
    assert preview.status_code == 200
    assert preview.json()["content"] == "conteúdo ç"

    renamed = client.post(
        "/api/containers/app/files/rename",
        json={"path": "/app/nova/nota.txt", "new_name": "renomeado.txt"},
    )
    assert renamed.status_code == 200
    assert renamed.json()["ok"] is True
    assert renamed.json()["path"] == "/app/nova/renomeado.txt"
    assert renamed.json()["old_path"] == "/app/nova/nota.txt"
    assert fake_docker.host_path("/app/nova/renomeado.txt").exists()

    moved = client.post(
        "/api/containers/app/files/move",
        json={
            "paths": ["/app/nova/renomeado.txt"],
            "destination": "/app",
        },
    )
    assert moved.status_code == 200
    assert moved.json()["ok"] is True
    assert moved.json()["count"] == 1
    assert moved.json()["moved"][0]["to"] == "/app/renomeado.txt"
    assert fake_docker.host_path("/app/renomeado.txt").exists()

    deleted = client.post(
        "/api/containers/app/files/delete",
        json={"paths": ["/app/renomeado.txt", "/app/nova"]},
    )
    assert deleted.status_code == 200
    assert deleted.json()["ok"] is True
    assert deleted.json()["count"] == 2
    assert not fake_docker.host_path("/app/renomeado.txt").exists()
    assert not fake_docker.host_path("/app/nova").exists()

    fake_docker.write("/app/query1.txt", "1")
    fake_docker.write("/app/query2.txt", "2")
    del_query = client.delete(
        "/api/containers/app/files",
        params=[("paths", "/app/query1.txt"), ("path", "/app/query2.txt")],
    )
    assert del_query.status_code == 200
    assert del_query.json()["ok"] is True
    assert del_query.json()["count"] == 2
    assert not fake_docker.host_path("/app/query1.txt").exists()
    assert not fake_docker.host_path("/app/query2.txt").exists()


def test_http_file_mutation_routes_errors(client, fake_docker, monkeypatch):
    fake_docker.write("/app/existente.txt", "x")
    fake_docker.write("/app/real/base.txt", "base")
    fake_docker.symlink("/app/linkdir", "real")
    fake_docker.symlink("/app/linkfile", "real/base.txt")
    fake_docker.mkdir("/app/dest")

    cases = [
        (
            "post",
            "/api/containers/app/files/create",
            {"path": "/app/existente.txt", "type": "file"},
            409,
        ),
        (
            "post",
            "/api/containers/app/files/create",
            {"path": "/app/ausente/x.txt", "type": "file"},
            404,
        ),
        (
            "post",
            "/api/containers/app/files/create",
            {"path": "/", "type": "file"},
            422,
        ),
        (
            "post",
            "/api/containers/app/files/create",
            {"path": "/app/x", "type": "socket"},
            422,
        ),
        (
            "post",
            "/api/containers/app/files/create",
            {"path": "/app/x", "type": "dir", "content": "x"},
            422,
        ),
        (
            "post",
            "/api/containers/app/files/create",
            {"path": "/app/linkdir/x", "type": "file"},
            400,
        ),
        (
            "post",
            "/api/containers/app/files/rename",
            {"path": "/app/existente.txt", "new_name": "dest"},
            409,
        ),
        (
            "post",
            "/api/containers/app/files/rename",
            {"path": "/app/ausente.txt", "new_name": "x"},
            404,
        ),
        (
            "post",
            "/api/containers/app/files/rename",
            {"path": "/app/linkfile", "new_name": "x"},
            400,
        ),
        (
            "post",
            "/api/containers/app/files/rename",
            {"path": "/app/existente.txt", "new_name": "../fora"},
            422,
        ),
        (
            "post",
            "/api/containers/app/files/rename",
            {"path": "/", "new_name": "x"},
            422,
        ),
        (
            "post",
            "/api/containers/app/files/move",
            {"paths": ["/app/existente.txt"], "destination": "/app/linkdir"},
            400,
        ),
        (
            "post",
            "/api/containers/app/files/move",
            {"paths": ["/"], "destination": "/app/dest"},
            422,
        ),
        (
            "post",
            "/api/containers/app/files/move",
            {"paths": ["/app/existente.txt"], "destination": "/app/ausente"},
            404,
        ),
        (
            "post",
            "/api/containers/app/files/move",
            {"paths": [], "destination": "/app/dest"},
            422,
        ),
        (
            "post",
            "/api/containers/app/files/delete",
            {"paths": ["/app/ausente.txt"]},
            404,
        ),
        (
            "post",
            "/api/containers/app/files/delete",
            {"paths": ["/app/linkfile"]},
            400,
        ),
        (
            "post",
            "/api/containers/app/files/delete",
            {"paths": ["/"]},
            422,
        ),
        (
            "post",
            "/api/containers/app/files/delete",
            {"paths": []},
            422,
        ),
        ("delete", "/api/containers/app/files", None, 400),
    ]
    for method, route, payload, status in cases:
        if method == "post":
            response = client.post(route, json=payload)
        else:
            response = client.delete(route)
        assert response.status_code == status, (route, payload)
        assert "detail" in response.json()

    root_query = client.delete(
        "/api/containers/app/files", params={"paths": "/"}
    )
    assert root_query.status_code == 400
    assert fake_docker.host_path("/app/existente.txt").exists()
    assert fake_docker.host_path("/app/real/base.txt").exists()
    assert fake_docker.host_path("/app/dest").is_dir()

    fake_docker.mkdir("/app/self/sub")
    self_move = client.post(
        "/api/containers/app/files/move",
        json={"paths": ["/app/self"], "destination": "/app/self/sub"},
    )
    assert self_move.status_code == 400
    assert "dentro dele mesmo" in self_move.json()["detail"]

    monkeypatch.setattr(cf, "MAX_WRITE_BYTES", 4)
    too_big = client.post(
        "/api/containers/app/files/create",
        json={"path": "/app/grande.txt", "type": "file", "content": "12345"},
    )
    assert too_big.status_code == 413
    assert not fake_docker.host_path("/app/grande.txt").exists()

    for name, status in (("stopped", 409), ("paused", 409), ("missing", 404)):
        response = client.post(
            f"/api/containers/{name}/files/delete",
            json={"paths": ["/app/existente.txt"]},
        )
        assert response.status_code == status, name
    assert fake_docker.host_path("/app/existente.txt").exists()


def test_http_new_mutation_routes_require_auth_and_csrf(fake_docker, monkeypatch):
    fake_docker.write("/app/a.txt", "a")
    fake_docker.mkdir("/app/dest")
    monkeypatch.setenv("DOCKPILOT_AUTH", "ana:senha")
    app = create_app()
    with TestClient(app, base_url="http://localhost") as client:
        requests = [
            ("post", "/api/containers/app/files/create", {"path": "/app/novo.txt", "type": "file"}),
            ("post", "/api/containers/app/files/rename", {"path": "/app/a.txt", "new_name": "b.txt"}),
            ("post", "/api/containers/app/files/move", {"paths": ["/app/a.txt"], "destination": "/app/dest"}),
            ("post", "/api/containers/app/files/delete", {"paths": ["/app/a.txt"]}),
        ]
        for method, route, payload in requests:
            response = client.post(route, json=payload)
            assert response.status_code == 401, route
        assert client.delete("/api/containers/app/files", params={"paths": "/app/a.txt"}).status_code == 401
        assert not fake_docker.host_path("/app/novo.txt").exists()
        assert fake_docker.host_path("/app/a.txt").exists()

        login = client.post(
            "/api/auth/login",
            data={"usuario": "ana", "senha": "senha"},
            follow_redirects=False,
        )
        assert login.status_code == 303
        ok = client.post(
            "/api/containers/app/files/create",
            json={"path": "/app/novo.txt", "type": "file", "content": "x"},
        )
        assert ok.status_code == 200
        assert fake_docker.host_path("/app/novo.txt").exists()

    monkeypatch.delenv("DOCKPILOT_AUTH", raising=False)
    app2 = create_app()
    with TestClient(app2, base_url="http://localhost") as client:
        evil = {"host": "localhost", "origin": "https://evil.example"}
        for method, route, payload in (
            ("post", "/api/containers/app/files/create", {"path": "/app/csrf.txt", "type": "file"}),
            ("post", "/api/containers/app/files/rename", {"path": "/app/a.txt", "new_name": "csrf.txt"}),
            ("post", "/api/containers/app/files/move", {"paths": ["/app/a.txt"], "destination": "/app/dest"}),
            ("post", "/api/containers/app/files/delete", {"paths": ["/app/a.txt"]}),
        ):
            response = client.post(route, json=payload, headers=evil)
            assert response.status_code == 403, route
        del_evil = client.delete(
            "/api/containers/app/files",
            params={"paths": "/app/a.txt"},
            headers=evil,
        )
        assert del_evil.status_code == 403
        assert not fake_docker.host_path("/app/csrf.txt").exists()
        assert fake_docker.host_path("/app/a.txt").exists()

        allowed = client.post(
            "/api/containers/app/files/create",
            json={"path": "/app/csrf.txt", "type": "file"},
            headers={"host": "localhost", "origin": "http://localhost"},
        )
        assert allowed.status_code == 200
        assert fake_docker.host_path("/app/csrf.txt").exists()


def test_openapi_lists_new_file_mutation_routes():
    app = create_app()
    schema = app.openapi()
    paths = schema["paths"]
    expected = {
        "/api/containers/{name}/files/create": {"post"},
        "/api/containers/{name}/files/rename": {"post"},
        "/api/containers/{name}/files/move": {"post"},
        "/api/containers/{name}/files/delete": {"post"},
        "/api/containers/{name}/files": {"get", "delete"},
    }
    for route, methods in expected.items():
        assert route in paths, route
        assert methods.issubset(set(paths[route].keys())), route
        for method in methods:
            assert paths[route][method].get("tags")


def test_http_file_mutation_routes_return_409_when_container_locked(
    client, fake_docker, monkeypatch
):
    fake_docker.write("/app/a.txt", "a")
    fake_docker.mkdir("/app/dest")

    def fail_backend(*args, **kwargs):
        raise AssertionError("backend chamado apesar do lock do container")

    for attr in (
        "write_text_file",
        "create_entry",
        "rename_entry",
        "move_entries",
        "delete_entry",
    ):
        monkeypatch.setattr(cf, attr, fail_backend)

    requests = [
        ("put", "/api/containers/app/files/content",
         {"path": "/app/a.txt", "content": "b"}),
        ("post", "/api/containers/app/files/create",
         {"path": "/app/novo.txt", "type": "file"}),
        ("post", "/api/containers/app/files/rename",
         {"path": "/app/a.txt", "new_name": "b.txt"}),
        ("post", "/api/containers/app/files/move",
         {"paths": ["/app/a.txt"], "destination": "/app/dest"}),
        ("post", "/api/containers/app/files/delete",
         {"paths": ["/app/a.txt"]}),
    ]
    with files_api._container_lock("app"):
        for method, route, payload in requests:
            response = getattr(client, method)(route, json=payload)
            assert response.status_code == 409, route
            assert "outra operação" in response.json().get("detail", "")
        delete_query = client.delete(
            "/api/containers/app/files", params={"paths": "/app/a.txt"}
        )
        assert delete_query.status_code == 409
    assert fake_docker.host_path("/app/a.txt").is_file()


def _setup_parent_symlinks(fake_docker):
    fake_docker.mkdir("/real/sub")
    fake_docker.write("/real/file.txt", "conteudo")
    fake_docker.write("/real/sub/inner.txt", "interno")
    fake_docker.symlink("/link", "real")
    fake_docker.mkdir("/a")
    fake_docker.symlink("/a/link", "../real")


@pytest.mark.parametrize("base", ["/link", "/a/link"])
def test_read_operations_reject_parent_symlink(fake_docker, base):
    _setup_parent_symlinks(fake_docker)

    with pytest.raises(DockerError) as exc:
        cf.list_directory("app", f"{base}/sub")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf._stat_path("app", f"{base}/file.txt")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf.preview_file("app", f"{base}/file.txt")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf.download_info("app", f"{base}/file.txt")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf._exec_checked("app", cf._CAT_SCRIPT, [f"{base}/file.txt"])
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf._exec_checked(
            "app",
            cf._WALK_SCRIPT,
            [f"{base}/sub", str(cf.MAX_ARCHIVE_DEPTH), "100"],
        )
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf.build_archive_plan("app", [f"{base}/sub"])
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message


@pytest.mark.parametrize("base", ["/link", "/a/link"])
def test_write_and_upload_reject_parent_symlink(fake_docker, base):
    _setup_parent_symlinks(fake_docker)

    with pytest.raises(DockerError) as exc:
        cf.write_text_file("app", f"{base}/file.txt", "alterado")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf.write_text_file("app", f"{base}/new.txt", "novo")
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    with pytest.raises(DockerError) as exc:
        cf.start_upload("app", f"{base}/sub", "novo.txt", False, 1)
    assert exc.value.status_code == 400
    assert "link simbólico" in exc.value.message

    assert fake_docker.host_path("/real/file.txt").read_bytes() == b"conteudo"
    assert not fake_docker.host_path("/real/new.txt").exists()
    assert not fake_docker.host_path("/real/sub/novo.txt").exists()
    leftovers = [
        p.name
        for folder in (fake_docker.host_path("/real"), fake_docker.host_path("/real/sub"))
        for p in folder.iterdir()
        if p.name.startswith(".dockpilot-")
    ]
    assert leftovers == []


def test_http_files_routes_reject_parent_symlink(client, fake_docker):
    _setup_parent_symlinks(fake_docker)

    for base in ("/link", "/a/link"):
        requests = [
            (
                "get",
                "/api/containers/app/files",
                {"params": {"path": f"{base}/sub"}},
            ),
            (
                "get",
                "/api/containers/app/files/preview",
                {"params": {"path": f"{base}/file.txt"}},
            ),
            (
                "get",
                "/api/containers/app/files/download",
                {"params": {"path": f"{base}/file.txt"}},
            ),
            (
                "put",
                "/api/containers/app/files/content",
                {"json": {"path": f"{base}/file.txt", "content": "x"}},
            ),
            (
                "post",
                "/api/containers/app/files/archive",
                {"json": {"paths": [f"{base}/sub"]}},
            ),
            (
                "post",
                "/api/containers/app/files/upload",
                {
                    "params": {"path": f"{base}/sub", "filename": "novo.txt"},
                    "content": b"x",
                },
            ),
        ]
        for method, route, kwargs in requests:
            response = getattr(client, method)(route, **kwargs)
            assert response.status_code == 400, (base, route)
            assert "link simbólico" in response.json()["detail"], (base, route)

    assert fake_docker.host_path("/real/file.txt").read_bytes() == b"conteudo"
    assert not fake_docker.host_path("/real/sub/novo.txt").exists()


def test_root_operations_still_work_with_symlinks_present(fake_docker):
    _setup_parent_symlinks(fake_docker)

    root = cf.list_directory("app", "/")
    names = {entry["name"] for entry in root["entries"]}
    assert {"real", "link", "a"}.issubset(names)
    assert cf._stat_path("app", "/")["type"] == "dir"

    session = cf.start_upload("app", "/", "raiz.txt", False, 2)
    session.write(b"ok")
    result = cf.complete_upload(session)
    assert result["ok"] is True
    assert fake_docker.host_path("/raiz.txt").read_bytes() == b"ok"


def test_create_script_falls_back_to_mv_when_hardlink_fails(tmp_path):
    root = tmp_path / "root"
    app_dir = root / "app"
    app_dir.mkdir(parents=True)
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    fake_ln = fake_bin / "ln"
    fake_ln.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    fake_ln.chmod(0o755)

    target = app_dir / "novo.txt"
    content = "conteúdo sem hardlink"
    env = os.environ.copy()
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    proc = subprocess.run(
        [
            "/bin/sh",
            "-c",
            cf._CREATE_SCRIPT,
            "sh",
            str(target),
            "file",
            str(len(content.encode("utf-8"))),
            ".dockpilot-create-tmp",
        ],
        input=content.encode("utf-8"),
        env=env,
        capture_output=True,
        timeout=10,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith(b"OK\x00")
    assert target.read_text(encoding="utf-8") == content
    leftovers = [p.name for p in app_dir.iterdir() if p.name.startswith(".dockpilot-create-")]
    assert leftovers == []
