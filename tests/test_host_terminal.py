from fastapi.testclient import TestClient

from docker_admin.api import containers as containers_api
from docker_admin.main import create_app
from docker_admin.models import AppSettings, TerminalConfig


def _prepare_container(monkeypatch, *, status="running", terminal=None):
    running = status == "running"
    paused = status == "paused"
    inspect = {"Name": "/web", "State": {"Status": status, "Running": running, "Paused": paused}}
    terminal = terminal or TerminalConfig(shell="/bin/bash")
    monkeypatch.setattr(containers_api.docker, "inspect_container", lambda name: inspect)
    monkeypatch.setattr(containers_api.profiles, "get", lambda name: None)
    monkeypatch.setattr(containers_api.settings_store, "load", lambda: AppSettings())
    monkeypatch.setattr(
        containers_api.profiles,
        "resolved_terminal",
        lambda name, settings, profile=None: (terminal, False),
    )


def test_host_exec_command_builds_running_paused_and_stopped_commands():
    terminal = TerminalConfig(shell="/bin/sh", env={"FOO": "A B"}, working_dir="/app")
    running = containers_api._host_exec_command(
        "web", terminal, "/bin/sh", running=True, paused=False, host_platform="posix"
    )
    assert running == "docker exec -it -e 'FOO=A B' -w /app web /bin/sh"

    paused = containers_api._host_exec_command(
        "web", terminal, "/bin/sh", running=True, paused=True, host_platform="posix"
    )
    assert paused == "docker unpause web && docker exec -it -e 'FOO=A B' -w /app web /bin/sh"

    stopped = containers_api._host_exec_command(
        "web", terminal, "/bin/bash", running=False, paused=False, host_platform="posix"
    )
    assert stopped == "docker start web && docker exec -it -e 'FOO=A B' -w /app web /bin/bash"


def test_host_exec_command_builds_powershell_commands_on_windows():
    terminal = TerminalConfig(shell="/bin/sh", env={"FOO": "A B"}, working_dir="/app")
    running = containers_api._host_exec_command(
        "web", terminal, "/bin/sh", running=True, paused=False, host_platform="windows"
    )
    assert running == (
        "docker exec -it -e 'FOO=A B' -w /app web /bin/sh"
    )

    paused = containers_api._host_exec_command(
        "web", terminal, "/bin/sh", running=True, paused=True, host_platform="windows"
    )
    assert paused == (
        "docker unpause web; if ($LASTEXITCODE -eq 0) { "
        "docker exec -it -e 'FOO=A B' -w /app web /bin/sh }"
    )

    stopped = containers_api._host_exec_command(
        "web", terminal, "/bin/bash", running=False, paused=False, host_platform="windows"
    )
    assert stopped == (
        "docker start web; if ($LASTEXITCODE -eq 0) { "
        "docker exec -it -e 'FOO=A B' -w /app web /bin/bash }"
    )


def test_open_host_terminal_without_display_returns_503(monkeypatch):
    _prepare_container(monkeypatch)
    monkeypatch.setattr(containers_api.plat, "host_platform", lambda: "posix")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)

    with TestClient(create_app()) as client:
        resp = client.post("/api/containers/web/open-terminal", json={})

    assert resp.status_code == 503
    body = resp.json()
    assert "terminal do PC" in body["detail"]
    assert "Copie o comando" in body["hint"]


def test_open_host_terminal_launches_emulator(monkeypatch):
    _prepare_container(
        monkeypatch,
        status="exited",
        terminal=TerminalConfig(shell="/bin/sh", env={"FOO": "bar"}, working_dir="/app"),
    )
    monkeypatch.setattr(containers_api.plat, "host_platform", lambda: "posix")
    monkeypatch.setenv("DISPLAY", ":99")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(
        containers_api.shutil,
        "which",
        lambda binary: "/usr/bin/gnome-terminal" if binary == "gnome-terminal" else None,
    )

    launched = {}

    class FakeProc:
        pass

    def fake_popen(args, **kwargs):
        launched["args"] = args
        launched["kwargs"] = kwargs
        return FakeProc()

    monkeypatch.setattr(containers_api.subprocess, "Popen", fake_popen)

    with TestClient(create_app()) as client:
        resp = client.post("/api/containers/web/open-terminal", json={"shell": "/bin/bash"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["shell"] == "/bin/bash"
    assert body["command"].startswith("docker start web && docker exec -it")
    assert body["command"].endswith("-w /app web /bin/bash")
    args = launched["args"]
    assert args[:4] == ["/usr/bin/gnome-terminal", "--", "/bin/sh", "-c"]
    assert args[4] == body["command"]
    assert launched["kwargs"]["start_new_session"] is True
    assert launched["kwargs"]["stdin"] == containers_api.subprocess.DEVNULL


def test_open_host_terminal_rejects_invalid_shell(monkeypatch):
    _prepare_container(monkeypatch)

    with TestClient(create_app()) as client:
        resp = client.post("/api/containers/web/open-terminal", json={"shell": "bash"})

    assert resp.status_code == 422
    assert "caminho absoluto" in resp.json()["detail"]
