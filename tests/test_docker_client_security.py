from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from docker_admin import docker_client as dc
from docker_admin import config
from docker_admin import platform_compat as plat
from docker_admin.docker_client import (
    DockerClient,
    DockerError,
    MAX_HEAVY_OPERATIONS,
    MAX_LOG_OUTPUT,
    RunResult,
    _BoundedBuffer,
    _HeavyLimiter,
    _TRUNC_MARKER,
    _translate_error,
    _truncate,
)
from docker_admin.models import (
    ContainerSpec,
    NetworkAttachment,
    VolumeCreatePayload,
)


def _proc_dead(pid: int) -> bool:
    if os.name == "nt":
        return not plat.pid_alive(pid)
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return True
    state = stat.rsplit(")", 1)[1].split()[0]
    return state in ("Z", "X", "x")


def _wait_dead(pid: int, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _proc_dead(pid):
            return True
        time.sleep(0.05)
    return _proc_dead(pid)


@contextmanager
def _hold_slot_in_other_thread(client: DockerClient):
    acquired = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with client._heavy.slot():
            acquired.set()
            release.wait(5)

    thread = threading.Thread(target=holder, daemon=True)
    thread.start()
    assert acquired.wait(2)
    try:
        yield
    finally:
        release.set()
        thread.join(2)


def _capture_run(client: DockerClient, monkeypatch, results):
    calls = []

    def fake_run(args, **kwargs):
        calls.append((list(args), kwargs))
        if len(results) == 1:
            result = results[0]
        else:
            result = results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    monkeypatch.setattr(client, "_run", fake_run)
    return calls


def test_bounded_buffer_both_head_and_tail():
    buf = _BoundedBuffer(limit=10, keep="both")
    buf.feed(b"")
    assert buf.total == 0 and buf.truncated is False
    buf.feed(b"0123456789")
    assert buf.text() == "0123456789" and buf.truncated is False
    buf.feed(b"ABCDEF")
    assert buf.total == 16
    assert buf.truncated is True
    assert buf.text() == "01234" + _TRUNC_MARKER + "BCDEF"

    buf = _BoundedBuffer(limit=5, keep="both")
    for chunk in (b"a", b"bc", b"def", b"ghij"):
        buf.feed(chunk)
    assert buf.truncated is True
    assert buf.text() == "ab" + _TRUNC_MARKER + "hij"


def test_bounded_buffer_head_and_tail_modes():
    head = _BoundedBuffer(limit=5, keep="head")
    head.feed(b"abc")
    head.feed(b"defgh")
    assert head.text() == "abcde" and head.truncated is True and head.total == 8

    tail = _BoundedBuffer(limit=5, keep="tail")
    tail.feed(b"abc")
    assert tail.text() == "abc" and tail.truncated is False
    tail.feed(b"defgh")
    assert tail.text() == "defgh"
    assert tail.truncated is True and tail.total == 8

    default = _BoundedBuffer(limit=0, keep="invalido")
    assert default.limit == 1 and default.keep == "both"
    default.feed(b"xyz")
    assert default.truncated is True
    assert default.text() == _TRUNC_MARKER + "z"

    bad = _BoundedBuffer(limit=10, keep="tail")
    bad.feed(b"\xffok")
    assert "\ufffdok" == bad.text()


def test_truncate_helper_modes():
    assert _truncate("curto", 10) == ("curto", False)
    assert _truncate("0123456789", 10) == ("0123456789", False)
    text = "0123456789ABCDEFGHIJ"
    assert _truncate(text, 10, keep="head") == ("0123456789", True)
    assert _truncate(text, 10, keep="tail") == ("ABCDEFGHIJ", True)
    assert _truncate(text, 10, keep="both") == (
        "01234" + _TRUNC_MARKER + "FGHIJ",
        True,
    )


def test_heavy_limiter_capacity_nonblocking_and_release():
    limiter = _HeavyLimiter(capacity=2)
    assert limiter.capacity == 2
    releases = []
    threads = []

    def hold_slot() -> None:
        started = threading.Event()
        release = threading.Event()
        releases.append(release)

        def holder() -> None:
            with limiter.slot():
                started.set()
                release.wait(5)

        thread = threading.Thread(target=holder, daemon=True)
        thread.start()
        assert started.wait(2)
        threads.append(thread)

    hold_slot()
    hold_slot()
    with pytest.raises(DockerError) as excinfo:
        with limiter.slot():
            pass
    assert excinfo.value.status_code == 429
    assert "ocupado" in excinfo.value.message
    assert excinfo.value.hint

    releases[0].set()
    threads[0].join(2)
    with limiter.slot():
        pass
    releases[1].set()
    threads[1].join(2)

    with pytest.raises(RuntimeError):
        with limiter.slot():
            raise RuntimeError("falha")
    with limiter.slot():
        pass

    assert _HeavyLimiter(capacity=0).capacity == 1


def test_heavy_limiter_reentrant_same_thread_and_other_thread_blocked():
    limiter = _HeavyLimiter(capacity=1)
    with limiter.slot():
        with limiter.slot():
            with limiter.slot():
                pass
        blocked = []
        errors = []

        def other() -> None:
            try:
                with limiter.slot():
                    blocked.append(True)
            except DockerError as exc:
                errors.append(exc.status_code)

        thread = threading.Thread(target=other)
        thread.start()
        thread.join(2)
        assert blocked == []
        assert errors == [429]
    got = []
    thread = threading.Thread(target=lambda: got.append(limiter.slot().__enter__()))
    thread.start()
    thread.join(2)
    assert got == [None]


def test_client_heavy_operations_return_429_when_busy(tmp_path, monkeypatch):
    client = DockerClient(binary="docker", max_heavy_ops=1)
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    called = []

    def fail_run(args, **kwargs):
        called.append(args)
        raise AssertionError("não deveria executar o Docker")

    monkeypatch.setattr(client, "_run", fail_run)
    spec = ContainerSpec(image="alpine")
    with _hold_slot_in_other_thread(client):
        operations = [
            lambda: client.create_container(spec),
            lambda: client.pull_image("alpine"),
            lambda: client.prune_images(),
            lambda: client.run_ephemeral("alpine", "echo oi"),
            lambda: client.build_image("app:1", str(ctx)),
            lambda: client.recreate_container("app", spec, was_running=False),
        ]
        for operation in operations:
            with pytest.raises(DockerError) as excinfo:
                operation()
            assert excinfo.value.status_code == 429
    assert called == []

    monkeypatch.setattr(client, "inspect_container", lambda ref: {"Id": "old-id"})
    monkeypatch.setattr(client, "rename_container", lambda old, new: new)
    monkeypatch.setattr(client, "create_container", lambda spec, name_override=None: "new-id")
    calls = []
    monkeypatch.setattr(
        client,
        "_run",
        lambda args, **kwargs: (calls.append((list(args), kwargs)), RunResult(0, "", ""))[1],
    )
    with client._heavy.slot():
        assert client.recreate_container("app", spec, was_running=False) == "new-id"
    assert calls[0][0] == ["rm", "-f", "old-id"]


def test_run_limits_output_both_and_tail():
    client = DockerClient(binary=sys.executable)
    script = "import sys; sys.stdout.write('a' * 150000 + 'b' * 150000)"

    both = client._run(["-c", script], timeout=20, max_output=1000, keep="both")
    assert both.returncode == 0
    assert both.stdout_truncated is True
    assert both.stdout.startswith("a" * 500)
    assert both.stdout.endswith("b" * 500)
    assert _TRUNC_MARKER in both.stdout
    assert len(both.stdout) == 1000 + len(_TRUNC_MARKER)

    tail = client._run(["-c", script], timeout=20, max_output=1000, keep="tail")
    assert tail.stdout == "b" * 1000 and tail.stdout_truncated is True

    small = client._run(["-c", "print('ok')"], timeout=20)
    assert small.stdout.strip() == "ok" and small.stdout_truncated is False
    assert small.stderr == "" and small.stderr_truncated is False


def test_run_merge_stderr_and_check_translation():
    client = DockerClient(binary=sys.executable)
    script = (
        "import sys; sys.stdout.write('saida\\n'); "
        "sys.stderr.write('erro-fatal\\n'); sys.exit(3)"
    )
    proc = client._run(["-c", script], timeout=20, check=False)
    assert proc.returncode == 3
    assert proc.stdout == "saida\n"
    assert proc.stderr == "erro-fatal\n"

    merged = client._run(["-c", script], timeout=20, check=False, merge_stderr=True)
    assert merged.returncode == 3
    assert "saida" in merged.stdout and "erro-fatal" in merged.stdout
    assert merged.stderr == "" and merged.stderr_truncated is False

    with pytest.raises(DockerError) as excinfo:
        client._run(["-c", script], timeout=20)
    err = excinfo.value
    assert err.status_code == 400
    assert "erro-fatal" in err.message
    assert "erro-fatal" in err.details
    assert "docker_error" not in err.to_dict()

    with pytest.raises(DockerError) as merged_exc:
        client._run(["-c", script], timeout=20, merge_stderr=True)
    assert merged_exc.value.status_code == 400
    assert "erro-fatal" in merged_exc.value.details


def test_run_sanitizes_environment_and_uses_new_session(monkeypatch):
    client = DockerClient(binary=sys.executable)
    for key in (
        "DOCKPILOT_AUTH",
        "DOCKPILOT_AUTH_USER",
        "DOCKPILOT_AUTH_PASSWORD",
        "dockpilot_auth_extra",
    ):
        monkeypatch.setenv(key, "segredo")
    monkeypatch.setenv("SAFE_VAR", "ok")
    script = (
        "import json, os; "
        "print(json.dumps({"
        "'auth': sorted(k for k in os.environ if k.upper().startswith('DOCKPILOT_AUTH')), "
        "'safe': os.environ.get('SAFE_VAR'), "
        "'pgid_ok': (os.getpgid(0) == os.getpid()) if hasattr(os, 'getpgid') else True}))"
    )
    proc = client._run(["-c", script], timeout=20)
    data = json.loads(proc.stdout)
    assert data == {"auth": [], "safe": "ok", "pgid_ok": True}
    assert "segredo" not in proc.stdout


def test_run_timeout_kills_process_group_including_grandchild(tmp_path):
    client = DockerClient(binary=sys.executable)
    pids_file = tmp_path / "pids.txt"
    if os.name == "nt":
        script = (
            "import os, pathlib, subprocess, sys, time\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "pathlib.Path(sys.argv[1]).write_text(f'{os.getpid()} {p.pid}')\n"
            "print('iniciado', flush=True)\n"
            "time.sleep(60)\n"
        )
    else:
        script = (
            "import os, pathlib, subprocess, sys, time\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "pathlib.Path(sys.argv[1]).write_text("
            "f'{os.getpid()} {p.pid} {os.getpgid(0)} {os.getpgid(p.pid)}')\n"
            "print('iniciado', flush=True)\n"
            "time.sleep(60)\n"
        )
    started = time.monotonic()
    with pytest.raises(DockerError) as excinfo:
        client._run(["-c", script, str(pids_file)], timeout=1.0)
    elapsed = time.monotonic() - started
    err = excinfo.value
    assert err.status_code == 504
    assert "Tempo limite" in err.message
    assert err.hint
    assert elapsed < 6

    assert pids_file.exists(), "processo filho não iniciou a tempo"
    if os.name == "nt":
        child_pid, grandchild_pid = map(int, pids_file.read_text().split())
        assert _wait_dead(child_pid)
        assert _wait_dead(grandchild_pid)
    else:
        child_pid, grandchild_pid, child_pgid, grandchild_pgid = map(
            int, pids_file.read_text().split()
        )
        assert child_pgid == child_pid
        assert grandchild_pgid == child_pid
        assert _wait_dead(child_pid)
        assert _wait_dead(grandchild_pid)
        assert os.getpgid(0) != child_pid


def test_run_invalid_arguments_and_timeout():
    client = DockerClient(binary=sys.executable)
    for args in ("version", ["version", 1], ["version\x00"], {"a": "b"}):
        with pytest.raises(DockerError) as excinfo:
            client._run(args)
        assert excinfo.value.status_code == 400
        assert "Argumentos inválidos" in excinfo.value.message
    for timeout in ("abc", None, object()):
        with pytest.raises(DockerError) as excinfo:
            client._run(["-c", "pass"], timeout=timeout)
        assert excinfo.value.status_code == 400
        assert "Tempo limite inválido" in excinfo.value.message

    proc = client._run(["-c", "print('ok')"], timeout=0)
    assert proc.stdout.strip() == "ok"


def test_run_missing_binary_and_popen_errors(monkeypatch, tmp_path, caplog):
    missing = DockerClient(binary=str(tmp_path / "docker-inexistente"))
    with pytest.raises(DockerError) as excinfo:
        missing._run(["version"])
    assert excinfo.value.status_code == 503
    assert excinfo.value.message == "Docker CLI não encontrado."
    assert "DOCKPILOT_DOCKER_BIN" in excinfo.value.hint
    assert "docker-inexistente" not in excinfo.value.message

    client = DockerClient(binary="docker")
    cases = [
        (FileNotFoundError("segredo"), 503, "Docker CLI não encontrado."),
        (PermissionError("segredo"), 403, "Sem permissão para executar o Docker CLI."),
        (ValueError("embedded null byte"), 400, "Argumentos inválidos para o Docker."),
        (OSError("exec format error segredo"), 503, "Não foi possível executar o Docker CLI."),
    ]
    caplog.set_level(logging.WARNING, logger="dockpilot.docker")
    for exception, status, message in cases:
        def raise_exc(*args, _exc=exception, **kwargs):
            raise _exc

        monkeypatch.setattr(dc.subprocess, "Popen", raise_exc)
        with pytest.raises(DockerError) as excinfo:
            client._run(["version"])
        assert excinfo.value.status_code == status
        assert excinfo.value.message == message
        assert "segredo" not in str(excinfo.value)
        assert "segredo" not in json.dumps(excinfo.value.to_dict())

    assert "Falha ao iniciar Docker CLI" in caplog.text


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on", " 1 "])
def test_docker_error_exposes_details_only_with_debug(monkeypatch, value):
    monkeypatch.setenv("DOCKPILOT_DEBUG_ERRORS", value)
    err = DockerError("Falha", status_code=400, hint="Dica", details="detalhe" * 500)
    payload = err.to_dict()
    assert payload["detail"] == "Falha" and payload["hint"] == "Dica"
    assert len(payload["docker_error"]) == 2000
    assert payload["docker_error"].startswith("detalhe")


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off", "sim"])
def test_docker_error_hides_details_by_default(monkeypatch, value):
    if value:
        monkeypatch.setenv("DOCKPILOT_DEBUG_ERRORS", value)
    else:
        monkeypatch.delenv("DOCKPILOT_DEBUG_ERRORS", raising=False)
    err = DockerError("Falha", status_code=409, details="segredo")
    assert err.to_dict() == {"detail": "Falha"}
    assert "segredo" not in json.dumps(err.to_dict())
    assert DockerError("Falha").to_dict() == {"detail": "Falha"}


def test_overview_hides_and_debug_exposes_docker_details(monkeypatch, caplog):
    client = DockerClient(binary="docker")
    monkeypatch.delenv("DOCKPILOT_DEBUG_ERRORS", raising=False)

    def failing_ping():
        raise DockerError(
            "Não foi possível conectar ao daemon do Docker.",
            status_code=503,
            hint="Verifique o Docker.",
            details="segredo-detalhe-do-daemon",
        )

    monkeypatch.setattr(client, "ping", failing_ping)
    caplog.set_level(logging.WARNING, logger="dockpilot.docker")
    result = client.overview()
    assert result == {
        "connected": False,
        "error": "Não foi possível conectar ao daemon do Docker.",
        "hint": "Verifique o Docker.",
    }
    assert "segredo-detalhe-do-daemon" not in json.dumps(result)
    assert "segredo-detalhe-do-daemon" in caplog.text

    monkeypatch.setenv("DOCKPILOT_DEBUG_ERRORS", "1")
    debug_result = client.overview()
    assert debug_result["docker_error"] == "segredo-detalhe-do-daemon"


def test_overview_success_and_invalid_json(monkeypatch, caplog):
    client = DockerClient(binary="docker")
    monkeypatch.setattr(
        client,
        "ping",
        lambda: {
            "client_version": "27.0",
            "server_version": "27.0",
            "api_version": "1.47",
            "os": "linux",
            "arch": "amd64",
        },
    )
    info = {"Name": "host", "ServerVersion": "27.0", "NCPU": 4, "Containers": 2}
    disk = [
        {"Type": "Images", "TotalCount": "3", "Active": "x", "Size": "1GB", "Reclaimable": "0B"},
        {"Type": "Containers", "TotalCount": 5, "Active": 1, "Size": "2GB"},
    ]
    calls = []

    def fake_run(args, **kwargs):
        calls.append((list(args), kwargs))
        if args[0] == "info":
            return RunResult(0, json.dumps(info), "")
        return RunResult(0, "\n".join(json.dumps(item) for item in disk), "")

    monkeypatch.setattr(client, "_run", fake_run)
    result = client.overview()
    assert result["connected"] is True
    assert result["version"]["server_version"] == "27.0"
    assert result["info"]["name"] == "host"
    assert result["info"]["cpus"] == 4
    assert result["info"]["containers"] == 2
    assert result["disk_usage"] == [
        {"type": "Images", "total_count": 3, "active": 0, "size": "1GB", "reclaimable": "0B"},
        {"type": "Containers", "total_count": 5, "active": 1, "size": "2GB", "reclaimable": "0B"},
    ]
    assert calls[1][0][0] == "system" and calls[1][1]["check"] is False

    def bad_run(args, **kwargs):
        if args[0] == "info":
            return RunResult(0, "isto-nao-e-json", "")
        return RunResult(0, "", "")

    caplog.set_level(logging.WARNING, logger="dockpilot.docker")
    monkeypatch.setattr(client, "_run", bad_run)
    bad = client.overview()
    assert bad == {
        "connected": False,
        "error": "Resposta inesperada do Docker.",
        "hint": "",
    }
    assert "Resposta inesperada" in caplog.text


@pytest.mark.parametrize(
    ("raw", "returncode", "status", "fragment"),
    [
        ("Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?", 1, 503, "daemon"),
        ("Got permission denied while trying to connect to the Docker daemon socket", 1, 403, "Permissão"),
        ("Error response from daemon: No such container: abc", 1, 404, "Container não encontrado"),
        ("Error response from daemon: No such image: foo", 1, 404, "Imagem não encontrada"),
        ("Error response from daemon: No such volume: v", 1, 404, "Volume não encontrado"),
        ("Error response from daemon: network foo not found", 1, 404, "Rede não encontrada"),
        ("Bind for 0.0.0.0:80 failed: port is already allocated", 125, 409, "Conflito de porta"),
        ('Conflict. The container name "/web" is already in use', 125, 409, "already in use"),
        ("Container abc is not running", 1, 409, "não está em execução"),
        ("invalid reference format", 125, 400, "Referência inválida"),
        ("unknown flag: --foo", 125, 400, "Opção inválida"),
        ("docker: not found executable file", 127, 503, "Docker CLI não encontrado"),
        ("primeira linha\nlinha final", 1, 400, "linha final"),
    ],
)
def test_translate_error_mapping(raw, returncode, status, fragment):
    err = _translate_error(raw, returncode)
    assert err.status_code == status
    assert fragment in err.message
    assert err.details == raw.strip()
    assert err.status_code in (400, 403, 404, 409, 503)


def test_translate_error_empty_and_long_summary():
    empty = _translate_error("", 7)
    assert empty.status_code == 400
    assert "código 7" in empty.message
    assert empty.details == ""

    long_line = "x" * 1000
    err = _translate_error(long_line, 1)
    assert err.status_code == 400
    summary = long_line[:397] + "..."
    assert summary in err.message
    assert len(err.details) == 1000


def test_ensure_helpers_validate_inputs():
    with pytest.raises(DockerError) as excinfo:
        dc._ensure_name("-bad")
    assert excinfo.value.status_code == 400
    assert dc._ensure_name(" app ") == "app"

    for ref in ("", "-flag", "img com espaco", "img\x00", "x" * 513):
        with pytest.raises(DockerError) as excinfo:
            dc._ensure_ref(ref)
        assert excinfo.value.status_code == 400
    assert dc._ensure_ref(" debian:bookworm ") == "debian:bookworm"

    for platform in ("linux", "linux/amd 64", "linux/amd64/extra/v1"):
        with pytest.raises(DockerError) as excinfo:
            dc._ensure_platform(platform)
        assert excinfo.value.status_code == 400
    assert dc._ensure_platform("linux/arm64") == "linux/arm64"

    for command in ("", "   ", "echo\x00", "echo\noi", "x" * (dc.MAX_COMMAND_LENGTH + 1)):
        with pytest.raises(DockerError) as excinfo:
            dc._ensure_command(command)
        assert excinfo.value.status_code == 400
    assert dc._ensure_command("echo\noi", allow_newlines=True) == "echo\noi"


def test_build_image_containment_dockerfile_and_args(tmp_path, monkeypatch):
    root = tmp_path / "builds"
    ctx = root / "app"
    ctx.mkdir(parents=True)
    dockerfile = ctx / "Dockerfile"
    dockerfile.write_text("FROM alpine\n", encoding="utf-8")
    outside = tmp_path / "fora"
    outside.mkdir()
    outside_df = outside / "Dockerfile"
    outside_df.write_text("FROM alpine\n", encoding="utf-8")
    (ctx / "dir-dockerfile").mkdir()
    monkeypatch.setenv("DOCKPILOT_BUILD_ROOT", str(root))
    monkeypatch.delenv("DOCKPILOT_DEBUG_ERRORS", raising=False)
    client = DockerClient(binary="docker")

    calls = []
    monkeypatch.setattr(
        client,
        "_run",
        lambda args, **kwargs: (
            calls.append((list(args), kwargs)),
            RunResult(0, "\x1b[31mhello\x1b[0m\r\nworld\n", ""),
        )[1],
    )
    result = client.build_image(
        "app:1",
        str(ctx),
        dockerfile="Dockerfile",
        build_args={"A": "1"},
        no_cache=True,
        platform="linux/amd64",
    )
    assert result == {
        "ok": True,
        "message": "Imagem 'app:1' construída com sucesso.",
        "output": "hello\nworld",
        "truncated": False,
    }
    args, kwargs = calls[0]
    assert args == [
        "build",
        "-t",
        "app:1",
        "--progress",
        "plain",
        "-f",
        str(dockerfile.resolve()),
        "--no-cache",
        "--platform",
        "linux/amd64",
        "--build-arg",
        "A=1",
        str(ctx.resolve()),
    ]
    assert kwargs == {
        "timeout": 600,
        "merge_stderr": True,
        "max_output": 256_000,
        "keep": "both",
    }

    with pytest.raises(DockerError) as excinfo:
        client.build_image("app:1", str(outside))
    assert excinfo.value.status_code == 400
    assert "DOCKPILOT_BUILD_ROOT" in excinfo.value.message

    for bad_df in ("../../fora/Dockerfile", str(outside_df)):
        with pytest.raises(DockerError) as excinfo:
            client.build_image("app:1", str(ctx), dockerfile=bad_df)
        assert excinfo.value.status_code == 400
        assert "dentro do diretório de contexto" in excinfo.value.message

    for bad_df in ("nao-existe", "dir-dockerfile"):
        with pytest.raises(DockerError) as excinfo:
            client.build_image("app:1", str(ctx), dockerfile=bad_df)
        assert excinfo.value.status_code == 400
        assert "Dockerfile não encontrado" in excinfo.value.message

    file_ctx = tmp_path / "arquivo.txt"
    file_ctx.write_text("x", encoding="utf-8")
    for bad_ctx in (str(tmp_path / "nao-existe"), str(file_ctx), ""):
        with pytest.raises(DockerError) as excinfo:
            client.build_image("app:1", bad_ctx)
        assert excinfo.value.status_code == 400

    monkeypatch.setenv("DOCKPILOT_BUILD_ROOT", str(tmp_path / "raiz-inexistente"))
    with pytest.raises(DockerError) as excinfo:
        client.build_image("app:1", str(ctx))
    assert excinfo.value.status_code == 500
    assert "DOCKPILOT_BUILD_ROOT" in excinfo.value.message


def test_build_image_relative_context_output_truncation_and_invalid_args(tmp_path, monkeypatch):
    base = tmp_path / "base"
    ctx = base / "projeto"
    ctx.mkdir(parents=True)
    monkeypatch.setattr(config, "BASE_DIR", base)
    monkeypatch.delenv("DOCKPILOT_BUILD_ROOT", raising=False)
    client = DockerClient(binary="docker")

    calls = []
    monkeypatch.setattr(
        client,
        "_run",
        lambda args, **kwargs: (
            calls.append((list(args), kwargs)),
            RunResult(0, "x" * 40_000, "", stdout_truncated=False),
        )[1],
    )
    result = client.build_image("app:1", "projeto")
    assert calls[0][0][-1] == str(ctx.resolve())
    assert result["truncated"] is True
    assert len(result["output"]) == 30_000
    assert set(result["output"]) == {"x"}

    for bad_args in ({"A": "1\n2"}, {"A": "1\r2"}, {"A\x00": "1"}, {"A": "1\x002"}):
        with pytest.raises(DockerError) as excinfo:
            client.build_image("app:1", str(ctx), build_args=bad_args)
        assert excinfo.value.status_code == 400
        assert "Argumento de build inválido" in excinfo.value.message

    for bad_tag, bad_platform in (("-flag", ""), ("app:1", "linux")):
        with pytest.raises(DockerError) as excinfo:
            client.build_image(bad_tag, str(ctx), platform=bad_platform)
        assert excinfo.value.status_code == 400


def test_run_ephemeral_validation_and_cleanup_on_timeout(monkeypatch):
    client = DockerClient(binary="docker")
    calls = []

    def fake_run(args, **kwargs):
        calls.append((list(args), kwargs))
        if args[0] == "run":
            raise DockerError(
                "Tempo limite excedido aguardando o Docker.",
                status_code=504,
                hint="original",
            )
        return RunResult(0, "", "")

    monkeypatch.setattr(client, "_run", fake_run)
    with pytest.raises(DockerError) as excinfo:
        client.run_ephemeral("alpine", "sleep 99", timeout=300)
    err = excinfo.value
    assert err.status_code == 504
    assert "container temporário foi encerrado" in err.message
    assert "300s" in err.message
    assert err.hint
    assert len(calls) == 2
    run_args = calls[0][0]
    run_name = run_args[run_args.index("--name") + 1]
    assert run_name.startswith("dockpilot-run-")
    assert run_args[:5] == ["run", "--rm", "--name", run_name, "--label"]
    assert calls[0][1]["timeout"] == 300
    assert calls[0][1]["check"] is False
    assert calls[1][0] == ["rm", "-f", run_name]
    assert calls[1][1]["check"] is False
    assert calls[1][1]["timeout"] == 20

    for timeout in (0, -1, 301, "abc", None):
        with pytest.raises(DockerError) as excinfo:
            client.run_ephemeral("alpine", "echo ok", timeout=timeout)
        assert excinfo.value.status_code == 400
    for bad_image in ("-flag", "", "img com espaco"):
        with pytest.raises(DockerError) as excinfo:
            client.run_ephemeral(bad_image, "echo ok")
        assert excinfo.value.status_code == 400
    with pytest.raises(DockerError) as excinfo:
        client.run_ephemeral("alpine", "echo 'aspas", shell=False)
    assert excinfo.value.status_code == 400
    with pytest.raises(DockerError) as excinfo:
        client.run_ephemeral("alpine", "echo\noi", shell=False)
    assert excinfo.value.status_code == 400

    calls.clear()
    monkeypatch.setattr(
        client, "_run", lambda args, **kwargs: (calls.append((list(args), kwargs)), RunResult(0, "ok", ""))[1]
    )
    result = client.run_ephemeral("alpine", "echo 'a b'", shell=False, timeout=5)
    assert result == {"exit_code": 0, "output": "ok", "truncated": False}
    args = calls[0][0]
    assert args[args.index("--entrypoint") + 1] == "echo"
    assert args[-3:] == ["echo", "alpine", "a b"]
    assert args[args.index("--name") + 1].startswith("dockpilot-run-")
    assert "dockpilot.ephemeral=true" in args


def test_run_ephemeral_rejects_when_heavy_limiter_busy(monkeypatch):
    client = DockerClient(binary="docker", max_heavy_ops=1)
    with _hold_slot_in_other_thread(client):
        with pytest.raises(DockerError) as excinfo:
            client.run_ephemeral("alpine", "echo ok")
        assert excinfo.value.status_code == 429


def test_exec_command_checks_state_timeout_and_shell_mode(monkeypatch):
    client = DockerClient(binary="docker")
    calls = []
    state = {"Running": True}
    monkeypatch.setattr(client, "inspect_container", lambda name: {"State": state})
    monkeypatch.setattr(
        client,
        "_run",
        lambda args, **kwargs: (
            calls.append((list(args), kwargs)),
            RunResult(0, "saida", "erro", stdout_truncated=True),
        )[1],
    )

    result = client.exec_command("web", "echo oi", shell=True, timeout=10)
    assert result == {"exit_code": 0, "output": "saida", "truncated": True}
    args, kwargs = calls[0]
    assert args == ["exec", "web", "sh", "-c", "echo oi"]
    assert kwargs == {
        "timeout": 10,
        "check": False,
        "merge_stderr": True,
        "max_output": dc.MAX_OUTPUT,
    }

    calls.clear()
    client.exec_command("web", "echo 'a b'", shell=False)
    assert calls[0][0] == ["exec", "web", "echo", "a b"]

    calls.clear()
    client.exec_command("web", "echo a\necho b", shell=True)
    assert calls[0][0][-1] == "echo a\necho b"
    with pytest.raises(DockerError) as excinfo:
        client.exec_command("web", "echo a\necho b", shell=False)
    assert excinfo.value.status_code == 400

    for timeout in (0, 301, -5, "abc", None):
        with pytest.raises(DockerError) as excinfo:
            client.exec_command("web", "true", timeout=timeout)
        assert excinfo.value.status_code == 400
    with pytest.raises(DockerError) as excinfo:
        client.exec_command("web", "echo 'aspas", shell=False)
    assert excinfo.value.status_code == 400
    with pytest.raises(DockerError) as excinfo:
        client.exec_command("web", "echo\x00")
    assert excinfo.value.status_code == 400
    with pytest.raises(DockerError) as excinfo:
        client.exec_command("-bad", "true")
    assert excinfo.value.status_code == 400

    state["Running"] = False
    with pytest.raises(DockerError) as excinfo:
        client.exec_command("web", "true")
    assert excinfo.value.status_code == 409
    assert "não está em execução" in excinfo.value.message


def test_container_logs_uses_tail_and_limits_output(monkeypatch):
    client = DockerClient(binary="docker")
    calls = []
    big = "L" * 500_000 + "FIM"
    monkeypatch.setattr(
        client,
        "_run",
        lambda args, **kwargs: (calls.append((list(args), kwargs)), RunResult(0, big, ""))[1],
    )
    output = client.container_logs("web", tail=10_000, timestamps=True)
    assert len(output) == MAX_LOG_OUTPUT
    assert output.endswith("FIM")
    assert output == big[-MAX_LOG_OUTPUT:]
    args, kwargs = calls[0]
    assert args == ["logs", "--tail", "5000", "--timestamps", "web"]
    assert kwargs == {
        "timeout": 30,
        "merge_stderr": True,
        "max_output": MAX_LOG_OUTPUT,
        "keep": "tail",
    }

    client.container_logs("web", tail=0)
    assert calls[1][0] == ["logs", "--tail", "1", "web"]
    client.container_logs("web", tail=-5)
    assert calls[2][0] == ["logs", "--tail", "1", "web"]

    with pytest.raises(DockerError) as excinfo:
        client.container_logs("-bad")
    assert excinfo.value.status_code == 400


def test_create_container_removes_partial_on_network_failure(monkeypatch):
    client = DockerClient(binary="docker")
    spec = ContainerSpec(
        image="alpine",
        networks=[
            NetworkAttachment(name="net1", ipv4_address="172.28.0.5", aliases=["api"]),
            NetworkAttachment(name="net2", ipv4_address="172.28.0.9", aliases=["api2"]),
        ],
    )
    calls = []

    def fake_run(args, **kwargs):
        calls.append((list(args), kwargs))
        if args[0] == "create":
            return RunResult(0, "cid-novo\n", "")
        if args[0] == "network":
            raise DockerError("Rede não encontrada.", status_code=404)
        return RunResult(0, "", "")

    monkeypatch.setattr(client, "_run", fake_run)
    with pytest.raises(DockerError) as excinfo:
        client.create_container(spec)
    assert excinfo.value.status_code == 404
    assert len(calls) == 3
    create_args = calls[0][0]
    assert create_args[0] == "create"
    assert create_args[-1] == "alpine"
    assert "net1" in create_args
    assert calls[1][0] == [
        "network",
        "connect",
        "--ip",
        "172.28.0.9",
        "--alias",
        "api2",
        "net2",
        "cid-novo",
    ]
    assert calls[2][0] == ["rm", "-f", "cid-novo"]
    assert calls[2][1]["check"] is False

    calls.clear()

    def ok_run(args, **kwargs):
        calls.append((list(args), kwargs))
        return RunResult(0, "cid-novo\n", "") if args[0] == "create" else RunResult(0, "", "")

    monkeypatch.setattr(client, "_run", ok_run)
    assert client.create_container(spec) == "cid-novo"
    assert [args[0] for args, _ in calls] == ["create", "network"]

    monkeypatch.setattr(client, "_run", lambda args, **kwargs: RunResult(0, "\n", ""))
    with pytest.raises(DockerError) as excinfo:
        client.create_container(ContainerSpec(image="alpine"))
    assert excinfo.value.status_code == 502


def test_create_volume_validates_fields_and_builds_args(monkeypatch):
    client = DockerClient(binary="docker")
    calls = []
    monkeypatch.setattr(
        client,
        "_run",
        lambda args, **kwargs: (calls.append((list(args), kwargs)), RunResult(0, "meu-vol\n", ""))[1],
    )
    payload = VolumeCreatePayload(name="meu-vol", labels={"app": "db"})
    result = client.create_volume(payload)
    assert result == {"ok": True, "message": "Volume 'meu-vol' criado.", "output": "meu-vol"}
    args, kwargs = calls[0]
    assert args == ["volume", "create", "--driver", "local", "--label", "app=db", "meu-vol"]
    assert kwargs["timeout"] == 30

    calls.clear()
    unnamed = client.create_volume(VolumeCreatePayload())
    assert unnamed["output"] == "meu-vol"
    assert calls[0][0] == ["volume", "create", "--driver", "local"]

    bad_payloads = [
        VolumeCreatePayload.model_construct(name="-flag", driver="local", labels={}),
        VolumeCreatePayload.model_construct(name="nome com espaco", driver="local", labels={}),
        VolumeCreatePayload.model_construct(name="../fora", driver="local", labels={}),
        VolumeCreatePayload.model_construct(name="ok", driver="nfs", labels={}),
        VolumeCreatePayload.model_construct(name="ok", driver="", labels={"a": "b\nc"}),
        VolumeCreatePayload.model_construct(name="ok", driver="local", labels={"a\nb": "c"}),
        VolumeCreatePayload.model_construct(name="ok", driver="local", labels={"a": "b\x00c"}),
        VolumeCreatePayload.model_construct(name="ok", driver="local", labels={"a": "b\rc"}),
        VolumeCreatePayload.model_construct(name="ok", driver="local", labels={"a": "b\tc"}),
        VolumeCreatePayload.model_construct(name="ok", driver="local", labels={"a=b": "c"}),
        VolumeCreatePayload.model_construct(name="ok", driver="local", labels={"": "c"}),
    ]
    for bad in bad_payloads:
        with pytest.raises(DockerError) as excinfo:
            client.create_volume(bad)
        assert excinfo.value.status_code == 400, bad


def test_ping_rejects_invalid_json_shapes_and_missing_server(monkeypatch):
    client = DockerClient(binary="docker")

    for stdout in (
        "isto-nao-e-json",
        "[]",
        '"texto"',
        "123",
        '{"Server": "invalido"}',
        '{"Server": {"Version": "27.0"}, "Client": []}',
    ):
        monkeypatch.setattr(
            client, "_run", lambda args, **kw: RunResult(0, stdout, "")
        )
        with pytest.raises(DockerError) as excinfo:
            client.ping()
        assert excinfo.value.status_code == 502, stdout
        assert "Resposta inválida" in excinfo.value.message

    monkeypatch.setattr(client, "_run", lambda args, **kw: RunResult(0, "{}", ""))
    with pytest.raises(DockerError) as excinfo:
        client.ping()
    assert excinfo.value.status_code == 503

    payload = {
        "Client": {"Version": "27.0.1"},
        "Server": {
            "Version": "27.0.2",
            "ApiVersion": "1.47",
            "Os": "linux",
            "Arch": "amd64",
        },
    }
    monkeypatch.setattr(
        client, "_run", lambda args, **kw: RunResult(0, json.dumps(payload), "")
    )
    assert client.ping() == {
        "client_version": "27.0.1",
        "server_version": "27.0.2",
        "api_version": "1.47",
        "os": "linux",
        "arch": "amd64",
    }


@pytest.mark.parametrize("info_raw", ["[]", '"texto"', "123", "true", "null"])
def test_overview_rejects_non_dict_info(monkeypatch, caplog, info_raw):
    client = DockerClient(binary="docker")
    monkeypatch.setattr(
        client,
        "ping",
        lambda: {
            "client_version": "27.0",
            "server_version": "27.0",
            "api_version": "1.47",
            "os": "linux",
            "arch": "amd64",
        },
    )
    monkeypatch.setattr(
        client, "_run", lambda args, **kw: RunResult(0, info_raw, "")
    )
    caplog.set_level(logging.WARNING, logger="dockpilot.docker")
    result = client.overview()
    assert result == {
        "connected": False,
        "error": "Resposta inesperada do Docker.",
        "hint": "",
    }
    assert "Resposta inesperada" in caplog.text


def test_container_exists_missing_is_quiet_and_errors_propagate(monkeypatch, caplog):
    client = DockerClient(binary="docker")
    calls = []

    def missing(args, **kwargs):
        calls.append((list(args), kwargs))
        return RunResult(1, "", "error: no such object: python")

    monkeypatch.setattr(client, "_run", missing)
    caplog.set_level(logging.WARNING, logger="dockpilot.docker")
    assert client.container_exists("python") is False
    assert calls == [(["inspect", "python"], {"timeout": 20, "check": False})]
    assert "Docker retornou código" not in caplog.text

    def found(args, **kwargs):
        return RunResult(0, json.dumps([{"Id": "abc"}]), "")

    monkeypatch.setattr(client, "_run", found)
    assert client.container_exists("python") is True

    def daemon_down(args, **kwargs):
        return RunResult(
            1,
            "",
            "Cannot connect to the Docker daemon at unix:///var/run/docker.sock.",
        )

    monkeypatch.setattr(client, "_run", daemon_down)
    with pytest.raises(DockerError) as excinfo:
        client.container_exists("python")
    assert excinfo.value.status_code == 503


@pytest.mark.parametrize("payload", ["[]", "{}", "null", '"texto"', "123"])
def test_container_exists_rc0_empty_or_non_list_payload_is_false(monkeypatch, payload):
    client = DockerClient(binary="docker")
    monkeypatch.setattr(
        client,
        "_run",
        lambda args, **kw: RunResult(0, payload, ""),
    )
    assert client.container_exists("python") is False


@pytest.mark.parametrize("payload", ["not-json", "[123]", "[null]", '["texto"]', "[[]]"])
def test_container_exists_rc0_invalid_payload_still_raises_502(monkeypatch, payload):
    client = DockerClient(binary="docker")
    monkeypatch.setattr(
        client,
        "_run",
        lambda args, **kw: RunResult(0, payload, ""),
    )
    with pytest.raises(DockerError) as excinfo:
        client.container_exists("python")
    assert excinfo.value.status_code == 502


def test_inspect_container_and_image_reject_non_dict_entries(monkeypatch):
    client = DockerClient(binary="docker")
    for payload in ([123], ["texto"], [None], [[]]):
        monkeypatch.setattr(
            client,
            "_run",
            lambda args, **kw: RunResult(0, json.dumps(payload), ""),
        )
        with pytest.raises(DockerError) as excinfo:
            client.inspect_container("app")
        assert excinfo.value.status_code == 502
        with pytest.raises(DockerError) as excinfo:
            client.inspect_image("alpine")
        assert excinfo.value.status_code == 502


def test_list_images_handles_digest_only_and_partial_none_entries(monkeypatch):
    client = DockerClient(binary="docker")
    rows = [
        {
            "ID": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "Repository": "alpine",
            "Tag": "3.20",
            "Size": "7MB",
        },
        {
            "ID": "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            "Repository": "repo-sem-tag",
            "Tag": "<none>",
            "Size": "1MB",
        },
        {
            "ID": "sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
            "Repository": "<none>",
            "Tag": "tag-solta",
            "Size": "2MB",
        },
        {
            "ID": "sha256:dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd",
            "Repository": "<none>",
            "Tag": "<none>",
            "Size": "3MB",
        },
    ]
    stdout = "\n".join(json.dumps(row) for row in rows)
    monkeypatch.setattr(client, "_run", lambda args, **kw: RunResult(0, stdout, ""))

    items = client.list_images()
    by_repo_tag = {
        (item["repository"], item["tag"]): item for item in items
    }

    normal = by_repo_tag[("alpine", "3.20")]
    assert normal["reference"] == "alpine:3.20"
    assert normal["display_name"] == "alpine:3.20"
    assert normal["dangling"] is False
    assert normal["short_id"] == "a" * 12

    no_tag = by_repo_tag[("repo-sem-tag", "<none>")]
    assert no_tag["reference"] == rows[1]["ID"]
    assert no_tag["display_name"] == "repo-sem-tag"
    assert no_tag["dangling"] is False

    no_repo = by_repo_tag[("<none>", "tag-solta")]
    assert no_repo["reference"] == rows[2]["ID"]
    assert no_repo["display_name"] == "tag-solta"
    assert no_repo["dangling"] is False

    dangling = by_repo_tag[("<none>", "<none>")]
    assert dangling["reference"] == rows[3]["ID"]
    assert dangling["display_name"] == "<sem tag>"
    assert dangling["dangling"] is True
