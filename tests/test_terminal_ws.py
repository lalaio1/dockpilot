from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

try:
    import pty
except ImportError:
    pty = None

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from docker_admin import config
from docker_admin.api import terminal_ws
from docker_admin.docker_client import DockerError
from docker_admin.main import create_app
from docker_admin.models import AppSettings, TerminalConfig

pytestmark = pytest.mark.skipif(
    pty is None,
    reason=(
        "testes E2E do PTY POSIX; o caminho Windows (pywinpty/ConPTY) é "
        "coberto em tests/test_windows_support.py"
    ),
)

AUTH_ENV_KEYS = (
    "DOCKPILOT_AUTH",
    "DOCKPILOT_AUTH_USER",
    "DOCKPILOT_AUTH_PASSWORD",
    "DOCKPILOT_ALLOWED_HOSTS",
)

FAKE_DOCKER_SCRIPT = """#!/bin/sh
if [ -n "${FAKE_DOCKER_LOG:-}" ]; then
  {
    printf 'ARGS:'
    printf ' %s' "$@"
    printf '\\n'
    if env | grep -qi '^DOCKPILOT_AUTH'; then
      echo "LEAK_AUTH_ENV"
      env | grep -i '^DOCKPILOT_AUTH'
    fi
  } >> "$FAKE_DOCKER_LOG"
fi
if [ "$1" = "sleep-probe" ]; then
  sleep 10
  exit 0
fi
if [ "$1" = "exec" ]; then
  case " $* " in
    *" test -x "*)
      last=""
      for arg in "$@"; do last="$arg"; done
      if [ -n "${FAKE_ONLY_SHELL:-}" ] && [ "$last" != "$FAKE_ONLY_SHELL" ]; then
        exit 1
      fi
      exit 0
      ;;
  esac
  exec /bin/sh
fi
exit 0
"""


@pytest.fixture
def clean_auth_env(monkeypatch):
    for key in AUTH_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


@pytest.fixture
def fake_docker_bin(tmp_path, monkeypatch):
    script = tmp_path / "fake-docker"
    script.write_text(FAKE_DOCKER_SCRIPT, encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setattr(config, "DOCKER_BIN", str(script))
    return script


@pytest.fixture(autouse=True)
def isolated_terminal_state():
    assert terminal_ws.terminal_sessions.active == 0
    yield
    deadline = time.monotonic() + 3
    while terminal_ws.terminal_sessions.active and time.monotonic() < deadline:
        time.sleep(0.05)
    assert terminal_ws.terminal_sessions.active == 0


class FakeDocker:
    def __init__(self, *, running: bool = True, error: DockerError | None = None):
        self.running = running
        self.error = error
        self.inspected: list[str] = []

    def inspect_container(self, name: str):
        self.inspected.append(name)
        if self.error is not None:
            raise self.error
        status = "running" if self.running else "exited"
        return {
            "Name": "/" + name,
            "Id": "cid-123",
            "State": {"Running": self.running, "Status": status, "Paused": False},
        }


def _prepare_app(
    monkeypatch,
    *,
    running: bool = True,
    docker_error: DockerError | None = None,
    terminal: TerminalConfig | None = None,
):
    fake_docker = FakeDocker(running=running, error=docker_error)
    terminal = terminal or TerminalConfig(shell="/bin/bash")
    monkeypatch.setattr(terminal_ws, "docker", fake_docker)
    monkeypatch.setattr(terminal_ws.profiles, "get", lambda name: None)
    monkeypatch.setattr(terminal_ws.settings_store, "load", lambda: AppSettings())
    monkeypatch.setattr(
        terminal_ws.profiles,
        "resolved_terminal",
        lambda name, settings, profile=None: (terminal, False),
    )
    return create_app(), fake_docker


def _ws_headers(
    host: str = "localhost",
    origin: str | None = None,
    cookie: str | None = None,
):
    headers = {"host": host}
    if origin is not None:
        headers["origin"] = origin
    else:
        headers["origin"] = f"http://{host}"
    if cookie:
        headers["cookie"] = cookie
    return headers


def _receive_until_close(ws, limit: int = 200):
    chunks: list[bytes] = []
    for _ in range(limit):
        message = ws.receive()
        if message.get("type") == "websocket.close":
            return b"".join(chunks), message.get("code")
        if message.get("type") == "websocket.send":
            if message.get("bytes"):
                chunks.append(message["bytes"])
            if message.get("text"):
                chunks.append(message["text"].encode("utf-8"))
        else:
            return b"".join(chunks), None
    raise AssertionError("WebSocket não fechou dentro do limite de mensagens")


def _receive_until(ws, marker: bytes, limit: int = 300) -> bytes:
    data = bytearray()
    for _ in range(limit):
        message = ws.receive()
        assert message.get("type") != "websocket.close", (
            f"WebSocket fechou antes de receber {marker!r}: {message} / {bytes(data)!r}"
        )
        if message.get("bytes"):
            data.extend(message["bytes"])
        elif message.get("text"):
            data.extend(message["text"].encode("utf-8"))
        if marker in data:
            return bytes(data)
    raise AssertionError(f"marcador {marker!r} não chegou; recebido: {bytes(data)!r}")


def _login_cookie(client: TestClient, user: str = "ana", password: str = "senha") -> tuple[str, str]:
    response = client.post(
        "/api/auth/login",
        data={"usuario": user, "senha": password},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    cookie_pair = response.headers["set-cookie"].split(";", 1)[0]
    assert cookie_pair.startswith("dockpilot_session=")
    return cookie_pair, cookie_pair.split("=", 1)[1]


def test_session_limiter_and_safe_int_helpers():
    limiter = terminal_ws._SessionLimiter(limit=2)
    assert limiter.active == 0
    assert limiter.acquire() is True
    assert limiter.acquire() is True
    assert limiter.acquire() is False
    assert limiter.active == 2
    limiter.release()
    assert limiter.active == 1
    assert limiter.acquire() is True
    assert limiter.active == 2
    limiter.release()
    limiter.release()
    limiter.release()
    assert limiter.active == 0
    assert terminal_ws._SessionLimiter(limit=0).limit == 1
    assert terminal_ws._SessionLimiter(limit=-3).limit == 1

    assert terminal_ws._safe_int("10", 5, 2, 8) == 8
    assert terminal_ws._safe_int("-3", 5, 2, 8) == 2
    assert terminal_ws._safe_int(" 7 ", 5, 2, 8) == 7
    assert terminal_ws._safe_int(None, 5, 2, 8) == 5
    assert terminal_ws._safe_int("abc", 5, 2, 8) == 5


def test_probe_errors_success_and_timeout(monkeypatch, fake_docker_bin, tmp_path):
    missing = str(tmp_path / "docker-inexistente")
    monkeypatch.setattr(config, "DOCKER_BIN", missing)
    assert asyncio.run(terminal_ws._probe(["version"], timeout=1)) == (
        127,
        "",
        "Docker CLI não encontrado.",
    )

    monkeypatch.setattr(config, "DOCKER_BIN", str(fake_docker_bin))
    start = time.monotonic()
    code, out, err = asyncio.run(terminal_ws._probe(["sleep-probe"], timeout=0.2))
    elapsed = time.monotonic() - start
    assert (code, out, err) == (124, "", "Tempo esgotado.")
    assert elapsed < 3

    code, out, err = asyncio.run(
        terminal_ws._probe(["exec", "web", "test", "-x", "/bin/bash"], timeout=2)
    )
    assert (code, out, err) == (0, "", "")

    async def raise_os_error(*args, **kwargs):
        raise OSError("EACCES")

    monkeypatch.setattr(terminal_ws.asyncio, "create_subprocess_exec", raise_os_error)
    assert asyncio.run(terminal_ws._probe(["version"], timeout=1)) == (
        126,
        "",
        "Falha ao executar o Docker CLI.",
    )


def test_origin_host_rejected_before_accept_and_allowed_hosts(
    clean_auth_env, fake_docker_bin, monkeypatch
):
    app, _ = _prepare_app(monkeypatch)
    with TestClient(app) as client:
        bad_headers = [
            {"host": "localhost"},
            {"host": "localhost", "origin": "https://evil.example"},
            {"host": "localhost", "origin": "null"},
            {"host": "localhost", "origin": "http://localhost:9999"},
            {"host": "localhost:8765", "origin": "http://localhost"},
            {"host": "evil.example", "origin": "http://evil.example"},
            {"host": "localhost.evil.com", "origin": "http://localhost.evil.com"},
            {
                "host": "abc.trycloudflare.com.evil.com",
                "origin": "https://abc.trycloudflare.com.evil.com",
            },
            {"host": "localhost", "origin": "http://user:pass@localhost"},
            {"host": "testserver", "origin": "http://testserver"},
        ]
        for headers in bad_headers:
            with pytest.raises(WebSocketDisconnect) as excinfo:
                with client.websocket_connect(
                    "/api/containers/web/terminal/ws", headers=headers
                ):
                    pass
            assert excinfo.value.code == 1008, headers
        assert terminal_ws.terminal_sessions.active == 0

        allowed = [
            ("localhost", "http://localhost"),
            ("localhost:8765", "http://localhost:8765"),
            ("127.0.0.1:8765", "http://127.0.0.1:8765"),
            ("[::1]:8765", "http://[::1]:8765"),
            ("abc-def.trycloudflare.com", "https://abc-def.trycloudflare.com"),
        ]
        for host, origin in allowed:
            with client.websocket_connect(
                "/api/containers/web/terminal/ws",
                headers=_ws_headers(host=host, origin=origin),
            ) as ws:
                banner = ws.receive()
            assert banner["type"] == "websocket.send"
            assert b"DockPilot" in banner["bytes"], (host, banner)
            assert terminal_ws.terminal_sessions.active == 0

        monkeypatch.setenv("DOCKPILOT_ALLOWED_HOSTS", "painel.minha-casa.local, *.meudominio.com")
        for host, origin in (
            ("painel.minha-casa.local:8765", "http://painel.minha-casa.local:8765"),
            ("app.meudominio.com", "https://app.meudominio.com"),
        ):
            with client.websocket_connect(
                "/api/containers/web/terminal/ws",
                headers=_ws_headers(host=host, origin=origin),
            ) as ws:
                banner = ws.receive()
            assert banner["type"] == "websocket.send"
            assert b"DockPilot" in banner["bytes"]
        with pytest.raises(WebSocketDisconnect) as excinfo:
            with client.websocket_connect(
                "/api/containers/web/terminal/ws",
                headers=_ws_headers(host="meudominio.com", origin="https://meudominio.com"),
            ):
                pass
        assert excinfo.value.code == 1008
        assert terminal_ws.terminal_sessions.active == 0


def test_origin_rejected_before_accept_even_with_auth(
    clean_auth_env, fake_docker_bin, monkeypatch
):
    clean_auth_env.setenv("DOCKPILOT_AUTH", "ana:senha")
    app, _ = _prepare_app(monkeypatch)
    with TestClient(app) as client:
        for headers in (
            {"host": "localhost"},
            {"host": "localhost", "origin": "https://evil.example"},
            {"host": "evil.example", "origin": "http://evil.example"},
        ):
            with pytest.raises(WebSocketDisconnect) as excinfo:
                with client.websocket_connect(
                    "/api/containers/web/terminal/ws", headers=headers
                ):
                    pass
            assert excinfo.value.code == 1008

        for cookie in (None, "dockpilot_session=abc.def.ghi", "dockpilot_session=" + "9" * 5000):
            headers = _ws_headers()
            if cookie:
                headers["cookie"] = cookie
            with client.websocket_connect(
                "/api/containers/web/terminal/ws", headers=headers
            ) as ws:
                message = ws.receive()
            assert message == {"type": "websocket.close", "code": 4401}, cookie
        assert terminal_ws.terminal_sessions.active == 0


def test_authenticated_terminal_echo_and_revocation(
    clean_auth_env, fake_docker_bin, monkeypatch
):
    clean_auth_env.setenv("DOCKPILOT_AUTH", "ana:senha")
    app, fake_docker = _prepare_app(
        monkeypatch,
        terminal=TerminalConfig(
            shell="/bin/bash",
            env={"FOO": "bar"},
            working_dir="/app",
            init_commands=[],
        ),
    )
    with TestClient(app, base_url="http://localhost") as client:
        cookie_pair, token = _login_cookie(client)
        assert app.state.auth.verify_token(token) is True
        sid = app.state.auth.session_id_from_token(token)
        assert sid

        headers = _ws_headers(
            host="abc.trycloudflare.com",
            origin="https://abc.trycloudflare.com",
            cookie=cookie_pair,
        )
        with client.websocket_connect(
            "/api/containers/web/terminal/ws?cols=120&rows=40", headers=headers
        ) as ws:
            banner = ws.receive()
            assert banner["type"] == "websocket.send"
            assert b"DockPilot" in banner["bytes"]
            assert b"(/bin/bash)" in banner["bytes"]
            assert terminal_ws.terminal_sessions.active == 1

            ws.send_bytes(b"echo MARK-123\n")
            assert b"MARK-123" in _receive_until(ws, b"MARK-123")

            payload = json.dumps({"type": "input", "data": "echo JSON-789\n"})
            ws.send_text(payload)
            assert b"JSON-789" in _receive_until(ws, b"JSON-789")

            ws.send_text("echo TEXTO-555\n")
            assert b"TEXTO-555" in _receive_until(ws, b"TEXTO-555")

            ws.send_text(json.dumps({"type": "resize", "rows": 50, "cols": 140}))
            ws.send_text(json.dumps({"type": "resize", "rows": "abc", "cols": None}))
            ws.send_text(json.dumps({"type": "ping"}))
            for _ in range(50):
                message = ws.receive()
                assert message.get("type") != "websocket.close"
                if message.get("type") == "websocket.send" and message.get("bytes") == b"":
                    break
            else:
                raise AssertionError("resposta do ping não recebida")

            ws.send_text(json.dumps({"type": "input", "data": "echo ANTES-REVOGAR\n"}))
            assert b"ANTES-REVOGAR" in _receive_until(ws, b"ANTES-REVOGAR")

            start = time.monotonic()
            assert app.state.auth.revoke_session(sid) is True
            _, close_code = _receive_until_close(ws)
            assert close_code == 4401
            assert time.monotonic() - start < 3

        assert terminal_ws.terminal_sessions.active == 0
        assert app.state.auth.listeners == []
        assert fake_docker.inspected == ["web"]


def test_logout_closes_active_terminal_websocket(
    clean_auth_env, fake_docker_bin, monkeypatch
):
    clean_auth_env.setenv("DOCKPILOT_AUTH", "ana:senha")
    app, _ = _prepare_app(monkeypatch)
    with TestClient(app, base_url="http://localhost") as client:
        cookie_pair, _ = _login_cookie(client)
        headers = _ws_headers(cookie=cookie_pair)
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=headers
        ) as ws:
            banner = ws.receive()
            assert banner["type"] == "websocket.send"
            assert terminal_ws.terminal_sessions.active == 1

            start = time.monotonic()
            logout = client.post(
                "/api/auth/logout",
                headers={
                    "host": "localhost",
                    "origin": "http://localhost",
                    "cookie": cookie_pair,
                },
                follow_redirects=False,
            )
            assert logout.status_code == 303
            _, close_code = _receive_until_close(ws)
            assert close_code == 4401
            assert time.monotonic() - start < 3

        assert terminal_ws.terminal_sessions.active == 0
        assert app.state.auth.listeners == []


def test_terminal_session_limit_returns_4429(clean_auth_env, fake_docker_bin, monkeypatch):
    monkeypatch.setattr(terminal_ws, "terminal_sessions", terminal_ws._SessionLimiter(limit=1))
    app, _ = _prepare_app(monkeypatch)
    with TestClient(app) as client:
        assert terminal_ws.terminal_sessions.acquire() is True
        try:
            with client.websocket_connect(
                "/api/containers/web/terminal/ws", headers=_ws_headers()
            ) as ws:
                data, close_code = _receive_until_close(ws)
            assert close_code == 4429
            assert "Limite de sess".encode() in data
            assert terminal_ws.terminal_sessions.active == 1
        finally:
            terminal_ws.terminal_sessions.release()
        assert terminal_ws.terminal_sessions.active == 0

        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            banner = ws.receive()
            assert banner["type"] == "websocket.send"
            assert b"DockPilot" in banner["bytes"]
            assert terminal_ws.terminal_sessions.active == 1
        assert terminal_ws.terminal_sessions.active == 0


@pytest.mark.parametrize("kind", ["bytes", "text"])
def test_terminal_oversized_frame_closes_1009(
    clean_auth_env, fake_docker_bin, monkeypatch, kind
):
    app, _ = _prepare_app(monkeypatch)
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            banner = ws.receive()
            assert banner["type"] == "websocket.send"
            oversized = "x" * (terminal_ws.MAX_FRAME_BYTES + 1)
            if kind == "bytes":
                ws.send_bytes(oversized.encode())
            else:
                ws.send_text(oversized)
            _, close_code = _receive_until_close(ws)
            assert close_code == 1009
        assert terminal_ws.terminal_sessions.active == 0


def test_terminal_idle_timeout_returns_4408(clean_auth_env, fake_docker_bin, monkeypatch):
    monkeypatch.setattr(terminal_ws, "IDLE_TIMEOUT", 0.35)
    monkeypatch.setattr(terminal_ws, "AUTH_RECHECK_INTERVAL", 0.05)
    app, _ = _prepare_app(monkeypatch)
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            banner = ws.receive()
            assert banner["type"] == "websocket.send"
            start = time.monotonic()
            _, close_code = _receive_until_close(ws)
            elapsed = time.monotonic() - start
            assert close_code == 4408
            assert 0.2 <= elapsed < 5
        assert terminal_ws.terminal_sessions.active == 0


def test_terminal_validation_and_docker_errors(clean_auth_env, fake_docker_bin, monkeypatch):
    app, _ = _prepare_app(monkeypatch)
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/containers/nome%20invalido/terminal/ws", headers=_ws_headers()
        ) as ws:
            data, close_code = _receive_until_close(ws)
        assert close_code == 4400
        assert b"Nome de container inv" in data
        assert terminal_ws.terminal_sessions.active == 0

    stopped_app, _ = _prepare_app(monkeypatch, running=False)
    with TestClient(stopped_app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            data, close_code = _receive_until_close(ws)
        assert close_code == 4409
        assert b"n\xc3\xa3o est\xc3\xa1 em execu\xc3\xa7\xc3\xa3o" in data
        assert terminal_ws.terminal_sessions.active == 0

    missing_app, _ = _prepare_app(
        monkeypatch, docker_error=DockerError("Container não encontrado.", status_code=404)
    )
    with TestClient(missing_app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            data, close_code = _receive_until_close(ws)
        assert close_code == 4404
        assert "Container não encontrado".encode() in data
        assert terminal_ws.terminal_sessions.active == 0

    broken_app, _ = _prepare_app(
        monkeypatch,
        docker_error=DockerError("Docker indisponível.", status_code=503, details="segredo-interno"),
    )
    with TestClient(broken_app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            data, close_code = _receive_until_close(ws)
        assert close_code == 4500
        assert b"Docker indispon" in data
        assert b"segredo-interno" not in data
        assert terminal_ws.terminal_sessions.active == 0


def test_terminal_init_commands_and_shell_fallback(
    clean_auth_env, fake_docker_bin, monkeypatch
):
    monkeypatch.setenv("FAKE_ONLY_SHELL", "/bin/bash")
    app, _ = _prepare_app(
        monkeypatch,
        terminal=TerminalConfig(
            shell="/bin/zsh",
            init_commands=["echo INIT-777"],
            run_init=True,
        ),
    )
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            banner = ws.receive()
            assert banner["type"] == "websocket.send"
            text = banner["bytes"].decode("utf-8", errors="replace")
            assert "não existe neste container" in text
            assert "Executando 1 comando" in text
            assert "INIT-777" in text
            assert b"INIT-777" in _receive_until(ws, b"INIT-777")
        assert terminal_ws.terminal_sessions.active == 0


def test_terminal_run_init_disabled_banner(clean_auth_env, fake_docker_bin, monkeypatch):
    app, _ = _prepare_app(
        monkeypatch,
        terminal=TerminalConfig(
            shell="/bin/bash",
            init_commands=["echo NAO-EXECUTAR-999"],
            run_init=False,
        ),
    )
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            banner = ws.receive()
            assert banner["type"] == "websocket.send"
            text = banner["bytes"].decode("utf-8", errors="replace")
            assert "desativados para este perfil" in text
            assert "NAO-EXECUTAR-999" not in text
        assert terminal_ws.terminal_sessions.active == 0


def test_terminal_sanitizes_env_and_passes_profile_options(
    clean_auth_env, fake_docker_bin, monkeypatch, tmp_path
):
    log_file = tmp_path / "docker.log"
    monkeypatch.setenv("FAKE_DOCKER_LOG", str(log_file))
    app, _ = _prepare_app(
        monkeypatch,
        terminal=TerminalConfig(
            shell="/bin/bash",
            env={"FOO": "bar"},
            working_dir="/app",
            run_init=False,
        ),
    )
    with TestClient(app) as client:
        monkeypatch.setenv("DOCKPILOT_AUTH", "ana:segredo-super-secreto")
        monkeypatch.setenv("DOCKPILOT_AUTH_USER", "ana")
        monkeypatch.setenv("DOCKPILOT_AUTH_PASSWORD", "segredo-super-secreto")
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            banner = ws.receive()
            assert banner["type"] == "websocket.send"
            ws.send_bytes(b"echo ENV-OK\n")
            assert b"ENV-OK" in _receive_until(ws, b"ENV-OK")
        assert terminal_ws.terminal_sessions.active == 0

    log = log_file.read_text(encoding="utf-8")
    assert "LEAK_AUTH_ENV" not in log
    assert "DOCKPILOT_AUTH" not in log
    assert "segredo-super-secreto" not in log
    lines = [line for line in log.splitlines() if line.startswith("ARGS:")]
    assert any("test -x /bin/bash" in line for line in lines)
    terminal_lines = [line for line in lines if " -it " in line]
    assert len(terminal_lines) == 1, lines
    exec_line = terminal_lines[0]
    assert "-e TERM=xterm-256color" in exec_line
    assert "-e COLORTERM=truecolor" in exec_line
    assert "-e FOO=bar" in exec_line
    assert "-w /app" in exec_line
    assert exec_line.endswith(" web /bin/bash")


def test_terminal_internal_failures_are_generic(
    clean_auth_env, fake_docker_bin, monkeypatch
):
    real_openpty = pty.openpty
    app, _ = _prepare_app(monkeypatch)

    def fail_openpty():
        raise OSError("detalhe-secreto-pty")

    monkeypatch.setattr(terminal_ws.pty, "openpty", fail_openpty)
    with TestClient(app) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            data, close_code = _receive_until_close(ws)
        assert close_code == 4500
        assert b"PTY" in data
        assert b"detalhe-secreto-pty" not in data
        assert terminal_ws.terminal_sessions.active == 0

    monkeypatch.setattr(terminal_ws.pty, "openpty", real_openpty)
    app2, _ = _prepare_app(monkeypatch)

    def fail_popen(*args, **kwargs):
        raise OSError("detalhe-secreto-popen")

    monkeypatch.setattr(terminal_ws.subprocess, "Popen", fail_popen)
    with TestClient(app2) as client:
        with client.websocket_connect(
            "/api/containers/web/terminal/ws", headers=_ws_headers()
        ) as ws:
            data, close_code = _receive_until_close(ws)
        assert close_code == 4500
        assert b"N\xc3\xa3o foi poss\xc3\xadvel iniciar o terminal" in data
        assert b"detalhe-secreto-popen" not in data
        assert terminal_ws.terminal_sessions.active == 0


def test_cleanup_terminates_process_and_closes_pty():
    master_fd, slave_fd = pty.openpty()
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        close_fds=True,
        start_new_session=True,
    )
    os.close(slave_fd)
    try:
        terminal_ws._cleanup(master_fd, proc)
        assert proc.poll() is not None
        with pytest.raises(OSError):
            os.fstat(master_fd)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)

    proc2 = subprocess.Popen([sys.executable, "-c", "pass"])
    proc2.wait(timeout=5)
    terminal_ws._cleanup(999_999, proc2)
