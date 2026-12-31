from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

import app as cli
from docker_admin import config
from docker_admin import tunnel as tunnel_module

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def cli_isolated(tmp_path):
    saved_env = os.environ.copy()
    for key in list(os.environ):
        if key.upper().startswith("DOCKPILOT_"):
            os.environ.pop(key, None)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    saved_cfg = (config.DATA_DIR, config.PROFILES_FILE, config.SETTINGS_FILE)
    config.DATA_DIR = data_dir
    config.PROFILES_FILE = data_dir / "profiles.json"
    config.SETTINGS_FILE = data_dir / "settings.json"
    try:
        yield data_dir
    finally:
        config.DATA_DIR, config.PROFILES_FILE, config.SETTINGS_FILE = saved_cfg
        os.environ.clear()
        os.environ.update(saved_env)


class _ServerStub:
    def __init__(self):
        self.calls: list[dict] = []

    def __call__(self, args, **kwargs):
        pid_file = kwargs["pid_file"]
        entry = {
            "args": args,
            "kwargs": kwargs,
            "pid_data": json.loads(pid_file.read_text(encoding="utf-8")),
            "pid_mode": stat.S_IMODE(pid_file.stat().st_mode),
            "env_auth": {
                key: value
                for key, value in os.environ.items()
                if key.upper().startswith("DOCKPILOT_AUTH")
            },
        }
        self.calls.append(entry)


def _run_main(monkeypatch, argv: list[str]) -> _ServerStub:
    stub = _ServerStub()
    monkeypatch.setattr(cli, "_start_server", stub)
    monkeypatch.setattr(sys, "argv", ["app.py", *argv])
    cli.main()
    assert len(stub.calls) == 1
    return stub


def _expect_exit(monkeypatch, argv: list[str], expected_code: int) -> None:
    monkeypatch.setattr(sys, "argv", ["app.py", *argv])
    with pytest.raises(SystemExit) as excinfo:
        cli.main()
    code = excinfo.value.code
    if isinstance(code, str):
        code = 1
    assert code == expected_code


def _spawn_script(tmp_path: Path, name: str, body: str, *args: str) -> subprocess.Popen:
    script = tmp_path / name
    script.write_text(body, encoding="utf-8")
    return subprocess.Popen([sys.executable, str(script), *args])


def _spawn_fake_tunnel(tmp_path: Path) -> subprocess.Popen:
    return _spawn_script(
        tmp_path,
        "tunnel_launcher.py",
        "import time\ntime.sleep(120)\n",
    )


def _spawn_fake_dockpilot(tmp_path: Path, ready: Path) -> subprocess.Popen:
    body = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "Path(sys.argv[1]).write_text('ok')\n"
        "time.sleep(120)\n"
    )
    proc = _spawn_script(tmp_path, "app.py", body, str(ready))
    deadline = time.time() + 5
    while time.time() < deadline and not ready.exists():
        time.sleep(0.05)
    assert ready.exists(), "fake app.py não iniciou"
    return proc


def _wait_gone(proc: subprocess.Popen, timeout: float = 5.0) -> bool:
    try:
        proc.wait(timeout=timeout)
        return True
    except subprocess.TimeoutExpired:
        return False


def _cleanup_proc(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def test_is_loopback_host_classification():
    for value in ("127.0.0.1", "127.0.0.2", "::1", "[::1]", "localhost", "LOCALHOST"):
        assert cli._is_loopback_host(value) is True, value
    for value in ("", "0.0.0.0", "::", "[::]", "192.168.1.10", "10.0.0.1", "example.com", "127.0.0.1.evil", "::ffff:127.0.0.1"):
        assert cli._is_loopback_host(value) is False, value


def test_bind_external_without_auth_fails_closed(cli_isolated, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_start_server", lambda *a, **k: pytest.fail("servidor não deveria iniciar"))
    for host in ("0.0.0.0", "::", "192.168.1.50", "meu-host.local"):
        _expect_exit(monkeypatch, ["--host", host, "--port", "8765"], 1)
        err = capsys.readouterr().err
        assert "controle administrativo sobre o Docker" in err, host
        assert "sem autenticação" in err, host
        assert "--auth-file/--tunnel" in err or "--auth" in err, host
        assert not (cli_isolated / "dockpilot.pid").exists()


def test_bind_external_with_allow_insecure_warns_and_starts(cli_isolated, monkeypatch, capsys):
    stub = _run_main(
        monkeypatch,
        ["--host", "0.0.0.0", "--port", "9123", "--allow-insecure"],
    )
    err = capsys.readouterr().err
    assert "AVISO" in err
    assert "--allow-insecure" in err
    assert "0.0.0.0:9123" in err
    call = stub.calls[0]
    assert call["kwargs"]["auth_user"] == ""
    assert call["kwargs"]["generated_password"] is None
    assert call["args"].host == "0.0.0.0"
    assert call["pid_data"]["host"] == "0.0.0.0" and call["pid_data"]["port"] == 9123
    assert not (cli_isolated / "dockpilot.pid").exists()


def test_bind_loopback_without_auth_starts_without_warning(cli_isolated, monkeypatch, capsys):
    for host in ("127.0.0.1", "localhost", "::1"):
        stub = _run_main(monkeypatch, ["--host", host, "--port", "8765"])
        err = capsys.readouterr().err
        assert "AVISO" not in err, host
        assert stub.calls[0]["kwargs"]["auth_user"] == ""
        assert not (cli_isolated / "dockpilot.pid").exists()


def _write_auth_file(tmp_path: Path, name: str, content: bytes, mode: int) -> Path:
    path = tmp_path / name
    path.write_bytes(content)
    path.chmod(mode)
    return path


def test_auth_file_rejects_unsafe_permissions_and_invalid_content(
    cli_isolated, tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(cli, "_start_server", lambda *a, **k: pytest.fail("servidor não deveria iniciar"))
    payload = b"ana:senha-super-secreta"

    if os.name != "nt":
        for mode in (0o644, 0o640, 0o660, 0o604, 0o601, 0o666, 0o777):
            path = _write_auth_file(tmp_path, f"auth-{mode:o}", payload, mode)
            _expect_exit(monkeypatch, ["--auth-file", str(path)], 2)
            err = capsys.readouterr().err
            assert "permissão 0600" in err, oct(mode)
            assert not (cli_isolated / "dockpilot.pid").exists()

    directory = tmp_path / "auth-dir"
    directory.mkdir(mode=0o700)
    _expect_exit(monkeypatch, ["--auth-file", str(directory)], 2)
    assert "não é um arquivo regular" in capsys.readouterr().err

    missing = tmp_path / "nao-existe"
    _expect_exit(monkeypatch, ["--auth-file", str(missing)], 2)
    assert "Não foi possível ler" in capsys.readouterr().err

    empty = _write_auth_file(tmp_path, "vazio", b"  \n\t\n", 0o600)
    _expect_exit(monkeypatch, ["--auth-file", str(empty)], 2)
    assert "está vazio" in capsys.readouterr().err

    too_big = _write_auth_file(tmp_path, "grande", b"ana:" + b"x" * 4095, 0o600)
    assert too_big.stat().st_size == 4099
    _expect_exit(monkeypatch, ["--auth-file", str(too_big)], 2)
    assert "grande demais" in capsys.readouterr().err

    malformed = _write_auth_file(tmp_path, "malformado", b"sem-dois-pontos", 0o600)
    _expect_exit(monkeypatch, ["--auth-file", str(malformed)], 2)
    assert "Credenciais inválidas" in capsys.readouterr().err

    no_password = _write_auth_file(tmp_path, "sem-senha", b"ana:\n", 0o600)
    _expect_exit(monkeypatch, ["--auth-file", str(no_password)], 2)
    assert "Credenciais inválidas" in capsys.readouterr().err


def test_auth_file_0600_is_loaded_and_used(cli_isolated, tmp_path, monkeypatch, capsys):
    path = _write_auth_file(tmp_path, "auth", b"  ana:senha-super-secreta \n", 0o600)
    stub = _run_main(
        monkeypatch,
        ["--host", "0.0.0.0", "--port", "8765", "--auth-file", str(path)],
    )
    err = capsys.readouterr().err
    assert "AVISO" in err and "login ativado" in err and "ana" in err
    call = stub.calls[0]
    assert call["kwargs"]["auth_user"] == "ana"
    assert call["kwargs"]["generated_password"] is None
    assert call["env_auth"] == {"DOCKPILOT_AUTH": "ana:senha-super-secreta"}


def test_auth_and_auth_file_conflict_is_rejected(cli_isolated, tmp_path, monkeypatch, capsys):
    path = _write_auth_file(tmp_path, "auth", b"ana:senha-super-secreta", 0o600)
    monkeypatch.setattr(cli, "_start_server", lambda *a, **k: pytest.fail("servidor não deveria iniciar"))
    _expect_exit(monkeypatch, ["--auth", "ana:outra-senha-longa", "--auth-file", str(path)], 2)
    assert "Use apenas uma das opções" in capsys.readouterr().err


def test_tunnel_rejects_short_manual_password(cli_isolated, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_start_server", lambda *a, **k: pytest.fail("servidor não deveria iniciar"))
    monkeypatch.setattr(
        tunnel_module,
        "ensure_cloudflared",
        lambda: pytest.fail("não deveria baixar cloudflared com senha curta"),
    )
    for short in ("a", "12345678901"):
        _expect_exit(monkeypatch, ["--tunnel", "--auth", f"ana:{short}"], 2)
        err = capsys.readouterr().err
        assert "pelo menos 12 caracteres" in err
        assert not (cli_isolated / "dockpilot.pid").exists()

    os.environ["DOCKPILOT_AUTH"] = "ana:curta"
    _expect_exit(monkeypatch, ["--tunnel"], 2)
    assert "pelo menos 12 caracteres" in capsys.readouterr().err
    assert not (cli_isolated / "dockpilot.pid").exists()


def test_tunnel_accepts_twelve_char_manual_password(cli_isolated, monkeypatch, capsys):
    fake_binary = Path("/fake/cloudflared")
    monkeypatch.setattr(tunnel_module, "ensure_cloudflared", lambda: fake_binary)
    password = "123456789012"
    stub = _run_main(monkeypatch, ["--tunnel", "--auth", f"ana:{password}"])
    call = stub.calls[0]
    assert call["kwargs"]["auth_user"] == "ana"
    assert call["kwargs"]["generated_password"] is None
    assert call["kwargs"]["binary"] == fake_binary
    assert call["env_auth"] == {"DOCKPILOT_AUTH": f"ana:{password}"}
    assert call["pid_data"]["tunnel"] is True
    assert call["pid_data"]["tunnel_pid"] is None
    if os.name != "nt":
        assert call["pid_mode"] == 0o600
    assert not (cli_isolated / "dockpilot.pid").exists()


def test_tunnel_without_auth_generates_strong_password(cli_isolated, monkeypatch, capsys):
    fake_binary = Path("/fake/cloudflared")
    monkeypatch.setattr(tunnel_module, "ensure_cloudflared", lambda: fake_binary)
    token_calls: list[int] = []

    def fake_token_urlsafe(nbytes: int) -> str:
        token_calls.append(nbytes)
        return "A" * 24

    monkeypatch.setattr(cli.secrets, "token_urlsafe", fake_token_urlsafe)

    stub = _run_main(monkeypatch, ["--tunnel", "--port", "8765"])
    assert token_calls == [18]
    call = stub.calls[0]
    assert call["kwargs"]["auth_user"] == "dockpilot"
    assert call["kwargs"]["generated_password"] == "A" * 24
    assert call["kwargs"]["binary"] == fake_binary
    assert call["env_auth"] == {"DOCKPILOT_AUTH": "dockpilot:" + "A" * 24}
    assert call["pid_data"]["tunnel"] is True
    if os.name != "nt":
        assert call["pid_mode"] == 0o600
    assert not (cli_isolated / "dockpilot.pid").exists()


def test_pid_file_records_tunnel_pid_and_update_only_own_pid(cli_isolated):
    pid_file = cli._pid_path()
    assert pid_file == cli_isolated / "dockpilot.pid"

    cli._write_pid_data(
        pid_file,
        {"pid": os.getpid() + 999, "host": "127.0.0.1", "port": 8765, "tunnel": True, "tunnel_pid": None},
    )
    if os.name != "nt":
        assert stat.S_IMODE(pid_file.stat().st_mode) == 0o600
    original = pid_file.read_text(encoding="utf-8")
    cli._update_pid_file(pid_file, tunnel_pid=4242)
    assert pid_file.read_text(encoding="utf-8") == original

    pid_file = cli.acquire_pid_file("127.0.0.1", 8765, True, tunnel_pid=1111)
    data = json.loads(pid_file.read_text(encoding="utf-8"))
    assert data["pid"] == os.getpid() and data["tunnel_pid"] == 1111
    if os.name != "nt":
        assert stat.S_IMODE(pid_file.stat().st_mode) == 0o600
    cli._update_pid_file(pid_file, tunnel_pid=2222)
    data = json.loads(pid_file.read_text(encoding="utf-8"))
    assert data["tunnel_pid"] == 2222
    assert data["port"] == 8765 and data["tunnel"] is True and data["pid"] == os.getpid()

    pid_file.unlink()
    cli._update_pid_file(pid_file, tunnel_pid=3333)
    assert not pid_file.exists()
    pid_file.write_text("nao-json", encoding="utf-8")
    cli._update_pid_file(pid_file, tunnel_pid=3333)
    assert pid_file.read_text(encoding="utf-8") == "nao-json"


def test_cleanup_orphan_tunnel_without_file_or_foreign_pid(cli_isolated, tmp_path, capsys):
    pid_file = cli_isolated / "dockpilot.pid"
    assert cli.cleanup_orphan_tunnel() is None

    foreign = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait(timeout=5)
        pid_file.write_text(
            json.dumps({"pid": dead.pid, "tunnel_pid": foreign.pid}),
            encoding="utf-8",
        )
        assert cli.cleanup_orphan_tunnel() is None
        assert foreign.poll() is None
        assert "Encerrando túnel órfão" not in capsys.readouterr().err
    finally:
        _cleanup_proc(foreign)


def test_cleanup_orphan_tunnel_with_live_server_keeps_tunnel(cli_isolated, tmp_path, capsys):
    ready = tmp_path / "ready"
    server = _spawn_fake_dockpilot(tmp_path, ready)
    tunnel = _spawn_fake_tunnel(tmp_path)
    try:
        pid_file = cli_isolated / "dockpilot.pid"
        pid_file.write_text(
            json.dumps({"pid": server.pid, "tunnel_pid": tunnel.pid}),
            encoding="utf-8",
        )
        assert cli.cleanup_orphan_tunnel() is None
        assert server.poll() is None and tunnel.poll() is None
        assert "Encerrando túnel órfão" not in capsys.readouterr().err
    finally:
        _cleanup_proc(server)
        _cleanup_proc(tunnel)


def test_cleanup_orphan_tunnel_terminates_tunnel_and_clears_pid(
    cli_isolated, tmp_path, capsys
):
    tunnel = _spawn_fake_tunnel(tmp_path)
    try:
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait(timeout=5)
        pid_file = cli_isolated / "dockpilot.pid"
        pid_file.write_text(
            json.dumps({"pid": dead.pid, "host": "127.0.0.1", "port": 8765, "tunnel": True, "tunnel_pid": tunnel.pid}),
            encoding="utf-8",
        )
        assert cli.cleanup_orphan_tunnel() is None
        assert _wait_gone(tunnel), "túnel órfão continuou ativo"
        data = json.loads(pid_file.read_text(encoding="utf-8"))
        assert data["tunnel_pid"] is None
        assert data["port"] == 8765 and data["tunnel"] is True
        if os.name != "nt":
            assert stat.S_IMODE(pid_file.stat().st_mode) == 0o600
        err = capsys.readouterr().err
        assert "Encerrando túnel órfão" in err and str(tunnel.pid) in err
    finally:
        _cleanup_proc(tunnel)


def test_main_fails_closed_when_orphan_tunnel_cannot_be_terminated(
    cli_isolated, tmp_path, monkeypatch, capsys
):
    tunnel = _spawn_fake_tunnel(tmp_path)
    try:
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait(timeout=5)
        pid_file = cli_isolated / "dockpilot.pid"
        pid_file.write_text(
            json.dumps({"pid": dead.pid, "tunnel_pid": tunnel.pid}),
            encoding="utf-8",
        )
        monkeypatch.setattr(cli, "_terminate_pid", lambda *a, **k: False)
        monkeypatch.setattr(cli, "_start_server", lambda *a, **k: pytest.fail("servidor não deveria iniciar"))

        _expect_exit(monkeypatch, ["--host", "127.0.0.1"], 1)
        err = capsys.readouterr().err
        assert "túnel ativo conhecido" in err
        assert str(tunnel.pid) in err
        assert tunnel.poll() is None
    finally:
        _cleanup_proc(tunnel)


def test_stop_terminates_orphan_tunnel_and_removes_pid(cli_isolated, tmp_path, monkeypatch, capsys):
    tunnel = _spawn_fake_tunnel(tmp_path)
    try:
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait(timeout=5)
        pid_file = cli_isolated / "dockpilot.pid"
        pid_file.write_text(
            json.dumps({"pid": dead.pid, "host": "127.0.0.1", "port": 8765, "tunnel": True, "tunnel_pid": tunnel.pid}),
            encoding="utf-8",
        )
        _expect_exit(monkeypatch, ["--stop"], 0)
        assert _wait_gone(tunnel), "túnel órfão continuou ativo após --stop"
        assert not pid_file.exists()
        out = capsys.readouterr().out
        assert "Túnel do Cloudflare" in out and str(tunnel.pid) in out and "encerrado" in out
    finally:
        _cleanup_proc(tunnel)


def test_stop_never_kills_foreign_pid_from_pid_file(cli_isolated, tmp_path, monkeypatch, capsys):
    foreign = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait(timeout=5)
        pid_file = cli_isolated / "dockpilot.pid"
        pid_file.write_text(
            json.dumps({"pid": dead.pid, "tunnel_pid": foreign.pid}),
            encoding="utf-8",
        )
        _expect_exit(monkeypatch, ["--stop"], 0)
        assert foreign.poll() is None
        assert not pid_file.exists()
        assert "não corresponde" in capsys.readouterr().out
    finally:
        _cleanup_proc(foreign)


@pytest.mark.skipif(os.name == "nt", reason="SIGTERM/SIGKILL são POSIX; no Windows _terminate_pid usa taskkill/TerminateProcess")
def test_terminate_pid_escalates_to_sigkill(tmp_path):
    ready = tmp_path / "pronto"
    script = (
        "import pathlib, signal, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "pathlib.Path(sys.argv[1]).write_text('ok')\n"
        "time.sleep(60)\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", script, str(ready)])
    try:
        deadline = time.time() + 5
        while time.time() < deadline and not ready.exists():
            time.sleep(0.05)
        assert ready.exists(), "processo não instalou o handler de SIGTERM"
        started = time.monotonic()
        assert cli._terminate_pid(proc.pid, lambda pid: proc.poll() is None, timeout=0.3) is True
        elapsed = time.monotonic() - started
        assert elapsed < 5
        proc.wait(timeout=5)
        assert proc.returncode == -signal.SIGKILL
    finally:
        _cleanup_proc(proc)


def test_help_lists_security_flags(cli_isolated, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["app.py", "--help"])
    with pytest.raises(SystemExit) as excinfo:
        cli.main()
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    for flag in ("--host", "--port", "--tunnel", "--auth", "--auth-file", "--allow-insecure", "--stop"):
        assert flag in out, flag
    assert "USUARIO:SENHA" in out
    if os.name == "nt":
        assert "ACL NTFS" in out
    else:
        assert "0600" in out
    assert not (cli_isolated / "dockpilot.pid").exists()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (1, 1),
        ("1", 1),
        ("80", 80),
        ("0080", 80),
        (" 8765 ", 8765),
        ("65535", 65535),
    ],
)
def test_port_type_accepts_valid_values(raw, expected):
    assert cli._port_type(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "0",
        "000",
        "65536",
        "70000",
        "-1",
        "+80",
        "80.0",
        "abc",
        "80 80",
        "²",
        "9" * 10_000,
        "0" * 10_000,
    ],
)
def test_port_type_rejects_invalid_values(raw):
    with pytest.raises(cli.argparse.ArgumentTypeError):
        cli._port_type(raw)


def test_main_uses_env_port_and_flag_overrides_invalid_env(cli_isolated, monkeypatch):
    monkeypatch.setenv("DOCKPILOT_PORT", " 9124 ")
    stub = _run_main(monkeypatch, ["--host", "127.0.0.1"])
    assert stub.calls[0]["args"].port == 9124
    assert stub.calls[0]["pid_data"]["port"] == 9124

    monkeypatch.setenv("DOCKPILOT_PORT", "invalida")
    stub = _run_main(monkeypatch, ["--host", "127.0.0.1", "--port", "9125"])
    assert stub.calls[0]["args"].port == 9125
    assert stub.calls[0]["pid_data"]["port"] == 9125


def test_main_rejects_invalid_env_port(cli_isolated, monkeypatch, capsys):
    monkeypatch.setenv("DOCKPILOT_PORT", "invalida")
    monkeypatch.setattr(
        cli, "_start_server", lambda *a, **k: pytest.fail("servidor não deveria iniciar")
    )
    _expect_exit(monkeypatch, ["--host", "127.0.0.1"], 2)
    err = capsys.readouterr().err
    assert "DOCKPILOT_PORT inválida" in err
    assert not (cli_isolated / "dockpilot.pid").exists()


def test_write_pid_data_is_atomic_and_cleans_temp_on_replace_failure(tmp_path, monkeypatch):
    pid_file = tmp_path / "dockpilot.pid"
    pid_file.write_text("original", encoding="utf-8")
    real_replace = os.replace
    replaced = []

    def failing_replace(src, dst):
        replaced.append((Path(src), Path(dst)))
        raise OSError("falha ao substituir")

    monkeypatch.setattr(cli.os, "replace", failing_replace)
    with pytest.raises(OSError, match="falha ao substituir"):
        cli._write_pid_data(pid_file, {"pid": 1})

    assert replaced and replaced[0][1] == pid_file
    assert replaced[0][0].name.startswith(".dockpilot.pid.")
    assert pid_file.read_text(encoding="utf-8") == "original"
    assert [path.name for path in tmp_path.iterdir()] == ["dockpilot.pid"]

    monkeypatch.setattr(cli.os, "replace", real_replace)
    cli._write_pid_data(pid_file, {"pid": 2})
    assert json.loads(pid_file.read_text(encoding="utf-8")) == {"pid": 2}
    assert [path.name for path in tmp_path.iterdir()] == ["dockpilot.pid"]


@pytest.mark.skipif(os.name == "nt", reason="fcntl.flock é POSIX")
def test_pid_file_lock_serializes_and_releases(cli_isolated, monkeypatch):
    import fcntl

    pid_file = cli_isolated / "dockpilot.pid"
    lock_path = pid_file.with_name(pid_file.name + ".lock")
    real_write = cli._write_pid_data
    observed = []

    def checking_write(target, data):
        fd = os.open(lock_path, os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
        observed.append(True)
        real_write(target, data)

    monkeypatch.setattr(cli, "_write_pid_data", checking_write)
    acquired = cli.acquire_pid_file("127.0.0.1", 8765, False)
    assert acquired == pid_file
    assert observed == [True]
    assert lock_path.is_file()

    fd = os.open(lock_path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


@pytest.mark.skipif(os.name == "nt", reason="valida escolha por os.name em POSIX")
def test_pid_file_lock_uses_os_name_even_if_platform_mocked(tmp_path, monkeypatch):
    from docker_admin import platform_compat as plat

    monkeypatch.setattr(plat, "is_windows", lambda: True)
    pid_file = tmp_path / "dockpilot.pid"
    with cli._pid_file_lock(pid_file):
        assert (tmp_path / "dockpilot.pid.lock").is_file()
    with cli._pid_file_lock(pid_file):
        pass
