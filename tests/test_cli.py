from __future__ import annotations

import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

import app as cli
from docker_admin import config
from docker_admin import platform_compat as plat

PROJECT_ROOT = Path(__file__).resolve().parent.parent
APP_PATH = PROJECT_ROOT / "app.py"
RUN_SH = PROJECT_ROOT / "run.sh"
AUTH_ENV_KEYS = (
    "DOCKPILOT_AUTH",
    "DOCKPILOT_AUTH_USER",
    "DOCKPILOT_AUTH_PASSWORD",
    "DOCKPILOT_HOST",
    "DOCKPILOT_PORT",
    "DOCKPILOT_CLOUDFLARED_BIN",
    "DOCKPILOT_TUNNEL_DNS_CHECK",
)


@pytest.fixture
def isolated_data(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "PROFILES_FILE", data_dir / "profiles.json")
    monkeypatch.setattr(config, "SETTINGS_FILE", data_dir / "settings.json")
    return data_dir


def _clean_env(tmp_path, **extra):
    env = os.environ.copy()
    for key in AUTH_ENV_KEYS:
        env.pop(key, None)
    env["DOCKPILOT_DATA_DIR"] = str(tmp_path / "data")
    env.update(extra)
    return env


def _wait_until(predicate, timeout=10.0, interval=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _pid_alive(pid: int) -> bool:
    if plat.is_windows():
        return plat.pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return Path(f"/proc/{pid}").exists()


def _spawn_fake_app(tmp_path, *, ignore_sigterm=False):
    ready = tmp_path / f"ready-{time.time_ns()}"
    script = tmp_path / "app.py"
    body = "import sys, time\nfrom pathlib import Path\n"
    body += "Path(sys.argv[1]).write_text('ok')\n"
    if ignore_sigterm:
        body += "import signal\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    body += "time.sleep(60)\n"
    script.write_text(body, encoding="utf-8")
    proc = subprocess.Popen([sys.executable, str(script), str(ready)])
    assert _wait_until(ready.exists, timeout=5), "processo fake não iniciou"
    return proc


def test_acquire_pid_file_and_remove(isolated_data):
    pid_file = cli.acquire_pid_file("127.0.0.1", 8765, False)
    assert pid_file == isolated_data / "dockpilot.pid"
    data = json.loads(pid_file.read_text(encoding="utf-8"))
    assert data["pid"] == os.getpid()
    assert data["host"] == "127.0.0.1"
    assert data["port"] == 8765
    assert data["tunnel"] is False
    assert re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", data["started_at"])

    cli.acquire_pid_file("0.0.0.0", 9000, True)
    data = json.loads(pid_file.read_text(encoding="utf-8"))
    assert data["port"] == 9000 and data["tunnel"] is True

    cli.remove_pid_file(pid_file)
    assert not pid_file.exists()

    pid_file.write_text(json.dumps({"pid": os.getpid() + 999}), encoding="utf-8")
    cli.remove_pid_file(pid_file)
    assert pid_file.exists()
    pid_file.unlink()


def test_acquire_pid_file_refuses_second_instance(isolated_data, tmp_path):
    proc = _spawn_fake_app(tmp_path)
    try:
        (isolated_data / "dockpilot.pid").write_text(
            json.dumps({"pid": proc.pid, "host": "127.0.0.1", "port": 8765, "tunnel": False}),
            encoding="utf-8",
        )
        with pytest.raises(RuntimeError, match="já está em execução"):
            cli.acquire_pid_file("127.0.0.1", 8766, False)
        data = json.loads((isolated_data / "dockpilot.pid").read_text(encoding="utf-8"))
        assert data["pid"] == proc.pid
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_acquire_pid_file_replaces_stale_pid(isolated_data, tmp_path):
    proc = _spawn_fake_app(tmp_path)
    proc.terminate()
    proc.wait(timeout=5)
    (isolated_data / "dockpilot.pid").write_text(
        json.dumps({"pid": proc.pid, "host": "127.0.0.1", "port": 8765, "tunnel": False}),
        encoding="utf-8",
    )
    pid_file = cli.acquire_pid_file("127.0.0.1", 8766, False)
    assert json.loads(pid_file.read_text(encoding="utf-8"))["pid"] == os.getpid()


def test_stop_instance_without_file_and_invalid_file(isolated_data, capsys):
    assert cli.stop_instance() == 0
    assert "Nenhuma instância" in capsys.readouterr().out

    pid_file = isolated_data / "dockpilot.pid"
    pid_file.write_text("isto não é json", encoding="utf-8")
    assert cli.stop_instance() == 1
    assert not pid_file.exists()
    assert "inválido" in capsys.readouterr().err


def test_stop_instance_clears_stale_or_foreign_pid(isolated_data, tmp_path, capsys):
    proc = _spawn_fake_app(tmp_path)
    proc.terminate()
    proc.wait(timeout=5)
    pid_file = isolated_data / "dockpilot.pid"
    pid_file.write_text(
        json.dumps({"pid": proc.pid, "host": "127.0.0.1", "port": 8765}), encoding="utf-8"
    )
    assert cli.stop_instance() == 0
    assert not pid_file.exists()
    assert "não corresponde" in capsys.readouterr().out

    foreign = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        pid_file.write_text(
            json.dumps({"pid": foreign.pid, "host": "127.0.0.1", "port": 8765}),
            encoding="utf-8",
        )
        assert cli.stop_instance() == 0
        assert foreign.poll() is None
    finally:
        foreign.terminate()
        foreign.wait(timeout=5)


def test_stop_instance_terminates_dockpilot(isolated_data, tmp_path, capsys):
    proc = _spawn_fake_app(tmp_path)
    try:
        pid_file = isolated_data / "dockpilot.pid"
        pid_file.write_text(
            json.dumps({"pid": proc.pid, "host": "127.0.0.1", "port": 8765, "tunnel": True}),
            encoding="utf-8",
        )
        assert cli.stop_instance() == 0
        assert proc.wait(timeout=5) is not None
        assert not pid_file.exists()
        out = capsys.readouterr().out
        assert f"PID {proc.pid}" in out and "encerrado" in out
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_cli_help_lists_flags(tmp_path):
    result = subprocess.run(
        [sys.executable, str(APP_PATH), "--help"],
        cwd=PROJECT_ROOT,
        env=_clean_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    for flag in ("--host", "--port", "--reload", "--tunnel", "--share", "--online", "--auth", "--install", "--stop"):
        assert flag in result.stdout, flag
    assert "USUARIO:SENHA" in result.stdout


def test_cli_validation_errors(tmp_path):
    env = _clean_env(tmp_path)
    bad_auth = subprocess.run(
        [sys.executable, str(APP_PATH), "--auth", "sem-dois-pontos", "--port", "1"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert bad_auth.returncode == 2
    assert "Credenciais inválidas" in bad_auth.stderr

    conflict = subprocess.run(
        [sys.executable, str(APP_PATH), "--tunnel", "--reload"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert conflict.returncode == 2
    assert "não pode ser combinado" in conflict.stderr


def test_cli_stop_without_instance_and_tunnel_failure_cleanup(tmp_path):
    data_dir = tmp_path / "data"
    env = _clean_env(tmp_path)
    stop = subprocess.run(
        [sys.executable, str(APP_PATH), "--stop"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert stop.returncode == 0, stop.stderr
    assert "Nenhuma instância" in stop.stdout

    env_fail = _clean_env(
        tmp_path, DOCKPILOT_CLOUDFLARED_BIN=str(tmp_path / "cloudflared-inexistente")
    )
    failed = subprocess.run(
        [sys.executable, str(APP_PATH), "--port", str(_free_port()), "--tunnel"],
        cwd=PROJECT_ROOT,
        env=env_fail,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert failed.returncode == 1
    assert "DOCKPILOT_CLOUDFLARED_BIN não encontrado" in failed.stderr
    assert not (data_dir / "dockpilot.pid").exists()

    install = subprocess.run(
        [sys.executable, str(APP_PATH), "--install"],
        cwd=PROJECT_ROOT,
        env=env_fail,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert install.returncode == 1
    assert "DOCKPILOT_CLOUDFLARED_BIN não encontrado" in install.stderr


@pytest.mark.skipif(os.name == "nt", reason="run.sh/bash são do Linux/POSIX; run.ps1/run.bat/run.py são cobertos em test_windows_support.py")
def test_run_sh_syntax_help_and_stop(tmp_path):
    check = subprocess.run(["bash", "-n", str(RUN_SH)], capture_output=True, text=True, timeout=20)
    assert check.returncode == 0, check.stderr

    env = _clean_env(tmp_path)
    help_result = subprocess.run(
        [str(RUN_SH), "--help"], cwd=PROJECT_ROOT, env=env, capture_output=True, text=True, timeout=20
    )
    assert help_result.returncode == 0, help_result.stderr
    assert "--tunnel" in help_result.stdout and "--stop" in help_result.stdout

    stop = subprocess.run(
        [str(RUN_SH), "--stop"], cwd=PROJECT_ROOT, env=env, capture_output=True, text=True, timeout=20
    )
    assert stop.returncode == 0, stop.stderr
    assert "Nenhuma instância" in stop.stdout


@pytest.mark.skipif(os.name == "nt", reason="fake cloudflared é script shebang POSIX; fluxo Windows coberto em test_windows_support.py")
def test_tunnel_cli_full_flow_with_fake_cloudflared(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    fake_cf = tmp_path / "cloudflared-fake"
    cf_pidfile = tmp_path / "cloudflared.pid"
    fake_cf.write_text(
        "#!/usr/bin/env python3\n"
        "import os, signal, sys, time\n"
        "pidfile = os.environ.get('FAKE_CLOUDFLARED_PIDFILE')\n"
        "if pidfile:\n"
        "    open(pidfile, 'w').write(str(os.getpid()))\n"
        "print('INF Requesting new quick Tunnel on trycloudflare.com...', flush=True)\n"
        "print('INF |  https://api.trycloudflare.com/tunnel  |', flush=True)\n"
        "print('INF |  https://integracao-teste-abc.trycloudflare.com  |', flush=True)\n"
        "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))\n"
        "while True:\n"
        "    time.sleep(0.2)\n",
        encoding="utf-8",
    )
    fake_cf.chmod(0o755)
    env = _clean_env(
        tmp_path,
        DOCKPILOT_CLOUDFLARED_BIN=str(fake_cf),
        FAKE_CLOUDFLARED_PIDFILE=str(cf_pidfile),
        DOCKPILOT_TUNNEL_DNS_CHECK="0",
    )
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, str(APP_PATH), "--port", str(port), "--tunnel"],
        cwd=PROJECT_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    lines: list[str] = []
    ready = threading.Event()

    def _reader():
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.append(line)
            if "Senha" in line and ":" in line:
                ready.set()

    reader = threading.Thread(target=_reader, daemon=True)
    reader.start()
    cf_pid = None
    try:
        assert ready.wait(25), "banner do túnel não apareceu:\n" + "".join(lines)
        output = "".join(lines)
        url_match = re.search(r"URL pública\s*:\s*(https://\S+\.trycloudflare\.com)", output)
        user_match = re.search(r"Usuário\s*:\s*([^\s:]+)", output)
        pass_match = re.search(r"Senha\s*:\s*(\S+)", output)
        assert url_match and url_match.group(1) == "https://integracao-teste-abc.trycloudflare.com", output
        assert user_match and user_match.group(1) == "dockpilot", output
        assert pass_match and len(pass_match.group(1)) >= 10, output
        password = pass_match.group(1)

        base = f"http://127.0.0.1:{port}"
        anonymous = httpx.Client(base_url=base, follow_redirects=False, timeout=5)
        with anonymous:
            assert anonymous.get("/").status_code == 303
            api = anonymous.get("/api/system/health")
            assert api.status_code == 401
            login_page = anonymous.get("/login")
            assert login_page.status_code == 200
            assert "script-src 'self'" in login_page.headers["content-security-policy"]

            bad = anonymous.post(
                "/api/auth/login", data={"usuario": "dockpilot", "senha": "errada"}
            )
            assert bad.status_code == 303 and bad.headers["location"] == "/login?erro=1"

            ok = anonymous.post(
                "/api/auth/login", data={"usuario": "dockpilot", "senha": password}
            )
            assert ok.status_code == 303 and ok.headers["location"] == "/"
            status = anonymous.get("/api/auth/status")
            assert status.status_code == 200
            assert status.json() == {"auth_enabled": True, "authenticated": True}
            health = anonymous.get("/api/system/health")
            assert health.status_code == 200 and health.json()["status"] == "ok"

        pid_file = data_dir / "dockpilot.pid"
        assert _wait_until(pid_file.exists, timeout=3)
        pid_data = json.loads(pid_file.read_text(encoding="utf-8"))
        assert pid_data["pid"] == proc.pid
        assert pid_data["port"] == port and pid_data["tunnel"] is True

        assert _wait_until(cf_pidfile.exists, timeout=3)
        cf_pid = int(cf_pidfile.read_text())

        second = subprocess.run(
            [sys.executable, str(APP_PATH), "--port", str(_free_port()), "--tunnel"],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert second.returncode == 1
        assert "já está em execução" in second.stderr

        stop = subprocess.run(
            [sys.executable, str(APP_PATH), "--stop"],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert stop.returncode == 0, stop.stderr
        assert f"PID {proc.pid}" in stop.stdout and "encerrado" in stop.stdout
        assert proc.wait(timeout=10) in (0, -signal.SIGTERM)
        assert not pid_file.exists()
        assert _wait_until(lambda: not _pid_alive(cf_pid), timeout=5), "cloudflared fake ficou ativo"
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        if cf_pid is None and cf_pidfile.exists():
            try:
                cf_pid = int(cf_pidfile.read_text())
            except ValueError:
                cf_pid = None
        if cf_pid and _pid_alive(cf_pid):
            try:
                os.kill(cf_pid, signal.SIGKILL)
            except OSError:
                pass


def test_tunnel_banners_warn_until_dns_is_confirmed(monkeypatch, capsys):
    url = "https://exemplo-teste.trycloudflare.com"
    monkeypatch.delenv("DOCKPILOT_TUNNEL_DNS_CHECK", raising=False)
    assert cli._tunnel_dns_check_enabled() is True
    for disabled in ("0", "false", "NO", " off "):
        monkeypatch.setenv("DOCKPILOT_TUNNEL_DNS_CHECK", disabled)
        assert cli._tunnel_dns_check_enabled() is False
    monkeypatch.setenv("DOCKPILOT_TUNNEL_DNS_CHECK", "1")
    assert cli._tunnel_dns_check_enabled() is True
    monkeypatch.delenv("DOCKPILOT_TUNNEL_DNS_CHECK", raising=False)

    cli._print_tunnel_banner(url, "ana", "SenhaForte123")
    out = capsys.readouterr().out
    assert "aguardando DNS" in out
    assert f"URL pública : {url}" in out
    assert "Usuário     : ana" in out
    assert "Senha       : SenhaForte123" in out
    assert "NÃO abra nem compartilhe" in out
    assert "URL pronta para acesso" in out
    assert "disponível na internet" not in out

    cli._print_tunnel_ready(url, 12.34)
    out = capsys.readouterr().out
    assert "URL pronta para acesso — DNS confirmado em 12.3 s" in out
    assert f"URL pública : {url}" in out
    assert "Envie a URL e as credenciais" in out

    cli._print_tunnel_timeout(url, 900.0)
    out = capsys.readouterr().out
    assert "ainda não foi confirmado após 15.0 min" in out
    assert "O túnel continua ativo" in out
    assert "Ctrl+C" in out

    cli._print_tunnel_banner(url, "ana", None, dns_check=False)
    out = capsys.readouterr().out
    assert "checagem de DNS desativada" in out
    assert "a definida em --auth" in out
    assert "pode levar de segundos a vários minutos" in out


def test_cli_help_works_with_invalid_port_env(tmp_path):
    env = _clean_env(tmp_path, DOCKPILOT_PORT="invalida")
    result = subprocess.run(
        [sys.executable, str(APP_PATH), "--help"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert "--port" in result.stdout
    assert "Traceback" not in result.stderr


def test_cli_invalid_port_env_and_flag_exit_cleanly(tmp_path):
    for value in ("invalida", "0", "65536", "-1", "+80", "80.0"):
        env = _clean_env(tmp_path, DOCKPILOT_PORT=value)
        result = subprocess.run(
            [sys.executable, str(APP_PATH), "--stop"],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert result.returncode == 2, (value, result.stderr)
        assert "DOCKPILOT_PORT inválida" in result.stderr
        assert "Traceback" not in result.stderr

    for flag in ("0", "65536", "abc"):
        result = subprocess.run(
            [sys.executable, str(APP_PATH), "--port", flag, "--stop"],
            cwd=PROJECT_ROOT,
            env=_clean_env(tmp_path),
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert result.returncode == 2, (flag, result.stderr)
        assert "porta inválida" in result.stderr
        assert "Traceback" not in result.stderr
