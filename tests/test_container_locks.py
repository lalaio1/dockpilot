from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from docker_admin.api import containers as containers_api
from docker_admin.docker_client import DockerError
from docker_admin.main import create_app
from docker_admin.models import AppSettings, TerminalConfig

AUTH_ENV_KEYS = (
    "DOCKPILOT_AUTH",
    "DOCKPILOT_AUTH_USER",
    "DOCKPILOT_AUTH_PASSWORD",
    "DOCKPILOT_AUTH_TOKEN",
    "dockpilot_auth_lower",
)


@pytest.fixture
def clean_auth_env(monkeypatch):
    for key in AUTH_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


def test_container_lock_nonblocking_conflict_release_and_names():
    with containers_api._container_lock("app"):
        with pytest.raises(DockerError) as excinfo:
            with containers_api._container_lock("app"):
                pass
        assert excinfo.value.status_code == 409
        assert "app" in excinfo.value.message
        assert excinfo.value.hint
        with containers_api._container_lock("outro"):
            pass
        with pytest.raises(DockerError):
            with containers_api._container_lock("  app  "):
                pass

    with containers_api._container_lock("app"):
        pass
    with pytest.raises(RuntimeError):
        with containers_api._container_lock("web"):
            raise RuntimeError("falha")
    with containers_api._container_lock("web"):
        pass
    with containers_api._container_lock(""):
        with containers_api._container_lock(""):
            pass
    assert containers_api._container_locks == {}
    assert containers_api._container_lock_refs == {}


def test_container_lock_keeps_entry_while_holder_active():
    with containers_api._container_lock("app"):
        assert "app" in containers_api._container_locks
        with pytest.raises(DockerError):
            with containers_api._container_lock("app"):
                pass
        assert "app" in containers_api._container_locks
        assert containers_api._container_lock_refs["app"] == 1
    assert containers_api._container_locks == {}
    assert containers_api._container_lock_refs == {}


def test_locked_endpoints_return_409_without_touching_docker(clean_auth_env, monkeypatch):
    touched = []

    def guard(name):
        def _fail(*args, **kwargs):
            touched.append((name, args))
            raise AssertionError(f"não deveria chamar {name}")

        return _fail

    for method in (
        "container_exists",
        "create_container",
        "inspect_container",
        "remove_container",
        "recreate_container",
    ):
        monkeypatch.setattr(containers_api.docker, method, guard(method))
    monkeypatch.setattr(containers_api.profiles, "update_terminal", guard("update_terminal"))
    monkeypatch.setattr(containers_api.profiles, "delete", guard("profiles.delete"))

    app = create_app()
    with TestClient(app) as client:
        with containers_api._container_lock("app"):
            responses = [
                (
                    "POST /api/containers",
                    client.post(
                        "/api/containers",
                        json={"spec": {"name": "app", "image": "alpine"}, "terminal": {}},
                    ),
                ),
                (
                    "PUT config",
                    client.put(
                        "/api/containers/app/config",
                        json={"spec": {"image": "alpine"}, "terminal": {}},
                    ),
                ),
                ("DELETE", client.delete("/api/containers/app")),
                (
                    "PUT terminal-config",
                    client.put(
                        "/api/containers/app/terminal-config",
                        json={"terminal": {"shell": "/bin/sh"}},
                    ),
                ),
            ]
            for label, resp in responses:
                assert resp.status_code == 409, (label, resp.text)
                body = resp.json()
                assert "outra operação em andamento" in body["detail"], label
                assert body["hint"], label
            assert touched == []

        calls = []

        def fake_remove(name, **kwargs):
            calls.append((name, kwargs))
            return "app"

        monkeypatch.setattr(containers_api.docker, "remove_container", fake_remove)
        deleted = client.delete("/api/containers/app?keep_profile=true&force=true")
        assert deleted.status_code == 200, deleted.text
        assert calls == [("app", {"force": True, "volumes": False})]

        def failing_remove(name, **kwargs):
            raise DockerError("falha simulada", status_code=500)

        monkeypatch.setattr(containers_api.docker, "remove_container", failing_remove)
        failed = client.delete("/api/containers/app")
        assert failed.status_code == 500
        with containers_api._container_lock("app"):
            pass


def test_container_action_endpoint_respects_lock(clean_auth_env, monkeypatch):
    called = []

    def fake_action(name, action):
        called.append((name, action))
        return "ok"

    monkeypatch.setattr(containers_api.docker, "container_action", fake_action)
    app = create_app()
    with TestClient(app) as client:
        with containers_api._container_lock("app"):
            blocked = client.post("/api/containers/app/action/stop")
        assert blocked.status_code == 409
        assert called == []
        ok = client.post("/api/containers/app/action/stop")
        assert ok.status_code == 200, ok.text
        assert called == [("app", "stop")]
        bad = client.post("/api/containers/app/action/rm")
        assert bad.status_code == 400


def test_get_routes_are_not_blocked_by_mutation_lock(clean_auth_env, monkeypatch):
    monkeypatch.setattr(
        containers_api.docker,
        "inspect_container",
        lambda name: {
            "Name": "/app",
            "State": {"Running": True, "Status": "running"},
        },
    )
    monkeypatch.setattr(containers_api.profiles, "get", lambda name: None)
    monkeypatch.setattr(containers_api.settings_store, "load", lambda: AppSettings())
    monkeypatch.setattr(
        containers_api.profiles,
        "resolved_terminal",
        lambda name, settings, profile=None: (TerminalConfig(shell="/bin/sh"), False),
    )
    app = create_app()
    with TestClient(app) as client:
        with containers_api._container_lock("app"):
            resp = client.get("/api/containers/app/terminal-config")
            assert resp.status_code == 200
            assert resp.json()["terminal"]["shell"] == "/bin/sh"


def _prepare_open_terminal(monkeypatch, terminal: TerminalConfig):
    inspect = {
        "Name": "/web",
        "State": {"Status": "running", "Running": True, "Paused": False},
    }
    monkeypatch.setattr(containers_api.docker, "inspect_container", lambda name: inspect)
    monkeypatch.setattr(containers_api.profiles, "get", lambda name: None)
    monkeypatch.setattr(containers_api.settings_store, "load", lambda: AppSettings())
    monkeypatch.setattr(
        containers_api.profiles,
        "resolved_terminal",
        lambda name, settings, profile=None: (terminal, False),
    )


def test_open_host_terminal_sanitizes_env_and_forwards_options(clean_auth_env, monkeypatch):
    _prepare_open_terminal(monkeypatch, TerminalConfig(shell="/bin/sh", env={"FOO": "bar"}, working_dir="/app"))
    monkeypatch.setattr(containers_api.plat, "host_platform", lambda: "posix")
    monkeypatch.setenv("SAFE_VAR", "permanece")
    monkeypatch.setenv("DISPLAY", ":99")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(
        containers_api.shutil,
        "which",
        lambda binary: "/usr/bin/xterm" if binary == "xterm" else None,
    )
    launched = {}

    class FakeProc:
        pass

    def fake_popen(args, **kwargs):
        launched["args"] = args
        launched["kwargs"] = kwargs
        return FakeProc()

    monkeypatch.setattr(containers_api.subprocess, "Popen", fake_popen)

    app = create_app()
    with TestClient(app) as client:
        for key in AUTH_ENV_KEYS:
            monkeypatch.setenv(
                key,
                "ana:segredo-super-secreto" if key == "DOCKPILOT_AUTH" else "segredo-super-secreto",
            )
        resp = client.post("/api/containers/web/open-terminal", json={})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["shell"] == "/bin/sh"
    assert body["command"] == "docker exec -it -e FOO=bar -w /app web /bin/sh"
    assert launched["args"] == [
        "/usr/bin/xterm",
        "-e",
        "/bin/sh",
        "-c",
        body["command"],
    ]
    kwargs = launched["kwargs"]
    assert kwargs["start_new_session"] is True
    assert kwargs["close_fds"] is True
    assert kwargs["stdin"] == containers_api.subprocess.DEVNULL
    assert kwargs["stdout"] == containers_api.subprocess.DEVNULL
    assert kwargs["stderr"] == containers_api.subprocess.DEVNULL
    env = kwargs["env"]
    assert not any(key.upper().startswith("DOCKPILOT_AUTH") for key in env)
    assert "segredo-super-secreto" not in repr(env)
    assert env.get("SAFE_VAR") == "permanece"


@pytest.mark.parametrize(
    ("exception", "status"),
    [(OSError("detalhe-secreto-socket"), 503), (ValueError("detalhe-secreto-valor"), 503)],
)
def test_open_host_terminal_popen_failure_is_generic(clean_auth_env, monkeypatch, caplog, exception, status):
    _prepare_open_terminal(monkeypatch, TerminalConfig(shell="/bin/bash"))
    monkeypatch.setattr(containers_api.plat, "host_platform", lambda: "posix")
    monkeypatch.setenv("DISPLAY", ":99")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(containers_api.shutil, "which", lambda binary: "/usr/bin/xterm")
    monkeypatch.setattr(containers_api.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(exception))
    caplog.set_level(logging.WARNING, logger="dockpilot.containers")

    app = create_app()
    with TestClient(app) as client:
        resp = client.post("/api/containers/web/open-terminal", json={})

    assert resp.status_code == status
    body = resp.json()
    assert body["detail"] == "Não foi possível abrir o terminal do PC."
    assert body["hint"] == containers_api._HOST_TERMINAL_HINT
    assert "detalhe-secreto" not in resp.text
    assert "detalhe-secreto" not in caplog.text
    assert type(exception).__name__ in caplog.text


def test_open_host_terminal_revalidates_shell_from_profile(clean_auth_env, monkeypatch):
    for bad_shell in ("/bin/bash -i", "/bin/ba\nsh", "relative/sh", "/bin/bash;touch /tmp/x"):
        _prepare_open_terminal(
            monkeypatch,
            TerminalConfig.model_construct(
                shell=bad_shell,
                init_commands=[],
                env={},
                working_dir="",
                run_init=True,
            ),
        )
        monkeypatch.setenv("DISPLAY", ":99")
        app = create_app()
        with TestClient(app) as client:
            resp = client.post("/api/containers/web/open-terminal", json={})
        assert resp.status_code == 400, bad_shell
        assert "Shell inválido" in resp.json()["detail"]
