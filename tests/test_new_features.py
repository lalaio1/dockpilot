from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from docker_admin.api import containers as containers_api
from docker_admin.api import profiles as profiles_api
from docker_admin.api import resources as resources_api
from docker_admin.api import system as system_api
from docker_admin.docker_client import (
    DockerClient,
    DockerError,
    RunResult,
    _parse_io_pair,
    _parse_percent,
    _parse_size,
)
from docker_admin.main import create_app
from docker_admin.models import (
    AppSettings,
    BulkContainerActionPayload,
    CleanupPayload,
    ContainerSpec,
    RestorePayload,
    TerminalConfig,
)
from docker_admin.store import ProfileStore, SettingsStore


def test_settings_accent_and_monitor_interval_validation():
    defaults = AppSettings()
    assert defaults.accent == "amber"
    assert defaults.monitor_interval == 5

    custom = AppSettings(accent="emerald", monitor_interval=12)
    assert custom.accent == "emerald"
    assert custom.monitor_interval == 12

    for bad in (
        {"accent": "neon"},
        {"accent": "<script>"},
        {"monitor_interval": 1},
        {"monitor_interval": 31},
        {"monitor_interval": "abc"},
    ):
        with pytest.raises(ValidationError):
            AppSettings(**bad)


def test_bulk_payload_validation_and_dedupe():
    payload = BulkContainerActionPayload(names=["app", "db", "app"], action="start")
    assert payload.names == ["app", "db"]

    for bad in (
        {"names": [], "action": "start"},
        {"names": ["app"], "action": "rm"},
        {"names": ["app;rm -rf /"], "action": "stop"},
        {"names": ["app"] * 65, "action": "stop"},
        {"names": "app", "action": "stop"},
        {"names": [123], "action": "stop"},
    ):
        with pytest.raises(ValidationError):
            BulkContainerActionPayload(**bad)


def test_cleanup_payload_validation():
    payload = CleanupPayload(targets=["containers", "images", "containers"], all_images=True)
    assert payload.targets == ["containers", "images"]
    assert payload.all_images is True

    for bad in (
        {"targets": []},
        {"targets": ["system"]},
        {"targets": "containers"},
        {"targets": [1]},
        {"targets": ["containers", "images", "volumes", "networks", "builder", "containers"]},
    ):
        with pytest.raises(ValidationError):
            CleanupPayload(**bad)


def test_restore_payload_validates_profile_names_and_limit():
    payload = RestorePayload(
        settings={"accent": "rose"},
        profiles={"app": {"spec": {"image": "nginx"}, "terminal": {}}},
        mode="replace",
    )
    assert payload.mode == "replace"
    assert payload.settings.accent == "rose"
    assert payload.profiles["app"]["spec"]["image"] == "nginx"

    for bad in (
        {"profiles": {"nome inválido": {}}},
        {"profiles": {"app": "não é objeto"}},
        {"profiles": {f"c{i}": {} for i in range(201)}},
        {"profiles": []},
        {"mode": "apagar"},
    ):
        with pytest.raises(ValidationError):
            RestorePayload(**bad)


def test_parse_size_percent_and_io_pair():
    assert _parse_size("0B") == 0
    assert _parse_size("1kB") == 1000
    assert _parse_size("1.5KiB") == 1536
    assert _parse_size("2.5MiB") == int(2.5 * 1024 * 1024)
    assert _parse_size("1GB") == 1000**3
    assert _parse_size("lixo") == 0
    assert _parse_size(None) == 0
    assert _parse_size(True) == 0
    assert _parse_size(123) == 123

    assert _parse_percent("12.5%") == 12.5
    assert _parse_percent("--") == 0.0
    assert _parse_percent("-5%") == 0.0
    assert _parse_percent(float("nan")) == 0.0
    assert _parse_percent(None) == 0.0

    assert _parse_io_pair("1.2kB / 3.4kB") == (1200, 3400)
    assert _parse_io_pair("") == (0, 0)
    assert _parse_io_pair(None) == (0, 0)


def test_stats_parses_docker_json_lines(monkeypatch):
    client = DockerClient(binary="docker")
    lines = [
        {
            "ID": "abc123",
            "Name": "web",
            "CPUPerc": "12.50%",
            "MemUsage": "64MiB / 512MiB",
            "MemPerc": "12.50%",
            "NetIO": "1.5kB / 2.5kB",
            "BlockIO": "0B / 4KiB",
            "PIDs": "7",
        },
        {
            "ID": "def456",
            "Name": "api",
            "CPUPerc": "--",
            "MemUsage": "0B / 0B",
            "MemPerc": "--",
            "NetIO": "0B / 0B",
            "BlockIO": "0B / 0B",
            "PIDs": "0",
        },
    ]

    def fake_run(args, **kwargs):
        assert args[0] == "stats"
        assert "--no-stream" in args
        return RunResult(0, "\n".join(json.dumps(line) for line in lines) + "\n", "")

    monkeypatch.setattr(client, "_run", fake_run)
    items = client.stats()
    assert [i["name"] for i in items] == ["api", "web"]
    web = items[1]
    assert web["cpu_percent"] == 12.5
    assert web["mem_percent"] == 12.5
    assert web["mem_used"] == 64 * 1024 * 1024
    assert web["mem_limit"] == 512 * 1024 * 1024
    assert web["net_rx"] == 1500 and web["net_tx"] == 2500
    assert web["block_read"] == 0 and web["block_write"] == 4096
    assert web["pids"] == 7
    api = items[0]
    assert api["cpu_percent"] == 0.0 and api["mem_percent"] == 0.0


def test_stats_serializes_concurrent_collections_and_releases_lock(monkeypatch):
    import threading
    import time

    client = DockerClient(binary="docker")
    started = threading.Event()
    release = threading.Event()
    active = {"count": 0, "max": 0}

    def fake_run(args, **kwargs):
        active["count"] += 1
        active["max"] = max(active["max"], active["count"])
        started.set()
        release.wait(2)
        active["count"] -= 1
        return RunResult(0, "", "")

    monkeypatch.setattr(client, "_run", fake_run)
    results = []
    first = threading.Thread(target=lambda: results.append(client.stats()))
    first.start()
    assert started.wait(1)
    second = threading.Thread(target=lambda: results.append(client.stats()))
    second.start()
    time.sleep(0.15)
    release.set()
    first.join(3)
    second.join(3)
    assert active["max"] == 1
    assert results == [[], []]

    calls = []

    def failing_run(args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise DockerError("falha simulada", status_code=500)
        return RunResult(0, "", "")

    monkeypatch.setattr(client, "_run", failing_run)
    with pytest.raises(DockerError):
        client.stats()
    assert client.stats() == []


def test_inspect_and_prune_methods(monkeypatch):
    client = DockerClient(binary="docker")
    calls = []

    def fake_run(args, **kwargs):
        calls.append(list(args))
        if args[:2] == ["volume", "inspect"]:
            return RunResult(0, json.dumps([{"Name": args[-1], "Driver": "local"}]), "")
        if args[:2] == ["network", "inspect"]:
            return RunResult(0, json.dumps([{"Name": args[-1], "Driver": "bridge"}]), "")
        if args[:2] == ["volume", "inspect"] and args[-1] == "missing":
            return RunResult(1, "", "not found")
        return RunResult(0, f"ok-{args[0]}\n", "")

    monkeypatch.setattr(client, "_run", fake_run)
    assert client.inspect_volume("dados")["Name"] == "dados"
    assert client.inspect_network("rede")["Name"] == "rede"
    assert client.prune_containers() == "ok-container"
    assert client.prune_volumes() == "ok-volume"
    assert client.prune_networks() == "ok-network"
    assert client.prune_build_cache() == "ok-builder"
    assert ["container", "prune", "-f"] in calls
    assert ["volume", "prune", "-f"] in calls
    assert ["network", "prune", "-f"] in calls
    assert ["builder", "prune", "-f"] in calls


def test_inspect_invalid_json_and_empty(monkeypatch):
    client = DockerClient(binary="docker")
    monkeypatch.setattr(client, "_run", lambda args, **kw: RunResult(0, "não-json", ""))
    with pytest.raises(DockerError) as excinfo:
        client.inspect_volume("v")
    assert excinfo.value.status_code == 502
    with pytest.raises(DockerError) as excinfo:
        client.inspect_network("n")
    assert excinfo.value.status_code == 502

    monkeypatch.setattr(client, "_run", lambda args, **kw: RunResult(0, "[]", ""))
    with pytest.raises(DockerError) as excinfo:
        client.inspect_volume("v")
    assert excinfo.value.status_code == 404
    with pytest.raises(DockerError) as excinfo:
        client.inspect_network("n")
    assert excinfo.value.status_code == 404


def test_host_resources_parses_info(monkeypatch):
    client = DockerClient(binary="docker")
    info = {
        "NCPU": 8,
        "MemTotal": 16 * 1024**3,
        "Containers": 5,
        "ContainersRunning": 3,
        "ContainersPaused": 1,
        "ContainersStopped": 1,
        "Images": 9,
        "ServerVersion": "27.1",
        "OperatingSystem": "Debian",
    }
    monkeypatch.setattr(client, "_run", lambda args, **kw: RunResult(0, json.dumps(info), ""))
    host = client.host_resources()
    assert host["cpus"] == 8
    assert host["memory_total"] == 16 * 1024**3
    assert host["containers_running"] == 3
    assert host["server_version"] == "27.1"

    monkeypatch.setattr(client, "_run", lambda args, **kw: RunResult(0, "não-json", ""))
    with pytest.raises(DockerError) as excinfo:
        client.host_resources()
    assert excinfo.value.status_code == 502


def test_profile_store_restore_merge_replace_and_validation(tmp_path):
    store = ProfileStore(tmp_path / "profiles.json")
    spec = ContainerSpec(name="app", image="nginx").model_dump(mode="json")
    terminal = TerminalConfig(shell="/bin/bash", init_commands=["echo oi"]).model_dump(mode="json")
    store.save_created("app", spec, terminal, spec)

    imported = store.restore(
        {
            "db": {"spec": {"image": "postgres"}, "terminal": {"shell": "/bin/sh"}, "managed": True},
            "app": {"spec": {"image": "nginx:1.25"}, "terminal": {}},
        },
        mode="merge",
    )
    assert imported == 2
    profiles = store.all()
    assert set(profiles) == {"app", "db"}
    assert profiles["app"]["spec"]["image"] == "nginx:1.25"
    assert profiles["app"]["spec"]["name"] == "app"
    assert profiles["db"]["terminal"]["shell"] == "/bin/sh"

    exported = store.export_data()
    store.restore(exported, mode="replace")
    assert set(store.all()) == {"app", "db"}

    store.restore({"novo": {"spec": {"image": "alpine"}}}, mode="replace")
    assert set(store.all()) == {"novo"}

    before = store.all()
    with pytest.raises(ValueError):
        store.restore(
            {"ok": {"spec": {"image": "alpine"}}, "ruim": {"spec": {"image": "invalida com espaço"}}},
            mode="merge",
        )
    assert store.all() == before
    with pytest.raises(ValueError):
        store.restore({"ruim": {"terminal": {"shell": "relativo"}}}, mode="merge")
    with pytest.raises(ValueError):
        store.restore({}, mode="outro")
    with pytest.raises(ValueError):
        store.restore({"x" * 200: {}}, mode="merge")


class FakeDocker:

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.fail_for: dict[str, DockerError] = {}
        self.containers = [
            {
                "id": "a" * 64,
                "short_id": "a" * 12,
                "name": "web",
                "image": "nginx",
                "state": "running",
                "ports": "8080->80/tcp",
                "networks": "app-net",
                "mounts": "pgdata:/data",
            },
            {
                "id": "b" * 64,
                "short_id": "b" * 12,
                "name": "old",
                "image": "busybox",
                "state": "exited",
                "ports": "",
                "networks": "bridge",
                "mounts": "",
            },
        ]
        self.images = [
            {"id": "sha256:1", "repository": "nginx", "tag": "1.25", "reference": "nginx:1.25", "display_name": "nginx:1.25", "dangling": False, "containers": "1"},
            {"id": "sha256:2", "repository": "alpine", "tag": "latest", "reference": "alpine:latest", "display_name": "alpine:latest", "dangling": False, "containers": "0"},
            {"id": "sha256:3", "repository": "<none>", "tag": "<none>", "reference": "sha256:3", "display_name": "<sem tag>", "dangling": True, "containers": "0"},
        ]
        self.volumes = [
            {"name": "pgdata", "driver": "local"},
            {"name": "backup-old", "driver": "local"},
        ]
        self.networks = [
            {"id": "n1", "name": "bridge", "driver": "bridge", "builtin": True},
            {"id": "n2", "name": "app-net", "driver": "bridge", "builtin": False},
            {"id": "n3", "name": "monitoring", "driver": "bridge", "builtin": False},
        ]
        self.disk = [
            {"type": "Images", "total_count": 3, "active": 1, "size": "412MB", "reclaimable": "120MB (29%)"},
            {"type": "Build Cache", "total_count": 2, "active": 0, "size": "64MB", "reclaimable": "64MB"},
        ]

    def list_containers(self):
        return [dict(c) for c in self.containers]

    def list_images(self):
        return [dict(i) for i in self.images]

    def list_volumes(self):
        return [dict(v) for v in self.volumes]

    def list_networks(self):
        return [dict(n) for n in self.networks]

    def disk_usage(self):
        return [dict(d) for d in self.disk]

    def stats(self):
        self.calls.append(("stats",))
        return [{"id": "a" * 12, "name": "web", "cpu_percent": 12.5, "mem_percent": 25.0, "mem_used": 1024, "mem_limit": 4096, "net_rx": 10, "net_tx": 20, "block_read": 0, "block_write": 0, "pids": 3}]

    def host_resources(self):
        return {"cpus": 4, "memory_total": 4096, "containers": 2, "containers_running": 1}

    def container_action(self, name, action):
        self.calls.append(("action", name, action))
        if name in self.fail_for:
            raise self.fail_for[name]
        return name

    def prune_containers(self):
        self.calls.append(("prune", "containers"))
        return "Deleted Containers:\nold"

    def prune_images(self, *, all_images=False):
        self.calls.append(("prune", "images", all_images))
        return "Total reclaimed space: 5MB"

    def prune_volumes(self):
        self.calls.append(("prune", "volumes"))
        return "Total reclaimed space: 8MB"

    def prune_networks(self):
        self.calls.append(("prune", "networks"))
        return "Deleted Networks:\nmonitoring"

    def prune_build_cache(self):
        self.calls.append(("prune", "builder"))
        return "Total reclaimed space: 64MB"

    def inspect_volume(self, name):
        if name == "missing":
            raise DockerError("Volume não encontrado.", status_code=404)
        return {"Name": name, "Driver": "local"}

    def inspect_network(self, name):
        if name == "missing":
            raise DockerError("Rede não encontrada.", status_code=404)
        return {"Name": name, "Driver": "bridge"}

    def inspect_container(self, name):
        for container in self.containers:
            if container["name"] == name:
                return {
                    "Name": f"/{name}",
                    "State": {"Running": container["state"] == "running", "Status": container["state"]},
                    "Config": {"Image": container["image"], "Env": [], "Labels": {}},
                    "NetworkSettings": {"Networks": {}},
                    "Mounts": [],
                    "HostConfig": {},
                }
        raise DockerError("Container não encontrado.", status_code=404)


@pytest.fixture
def fake_env(tmp_path, monkeypatch):
    fake = FakeDocker()
    monkeypatch.setattr(system_api, "docker", fake)
    monkeypatch.setattr(system_api, "settings_store", SettingsStore(tmp_path / "settings.json"))
    monkeypatch.setattr(system_api, "profiles", ProfileStore(tmp_path / "profiles.json"))
    monkeypatch.setattr(resources_api, "docker", fake)
    monkeypatch.setattr(containers_api, "docker", fake)
    monkeypatch.setattr(containers_api, "profiles", ProfileStore(tmp_path / "containers-profiles.json"))
    monkeypatch.setattr(profiles_api, "profiles", containers_api.profiles)
    monkeypatch.setattr(profiles_api, "settings_store", containers_api.settings_store)
    return fake


def test_system_stats_endpoint(fake_env):
    with TestClient(create_app()) as client:
        resp = client.get("/api/system/stats")
        assert resp.status_code == 200
        body = resp.json()
        assert body["timestamp"].endswith("+00:00")
        assert body["containers"][0]["name"] == "web"
        assert body["host"]["cpus"] == 4


def test_cleanup_preview_and_cleanup_endpoint(fake_env):
    with TestClient(create_app()) as client:
        preview = client.get("/api/system/cleanup-preview")
        assert preview.status_code == 200
        data = preview.json()
        assert data["containers"]["count"] == 1
        assert data["containers"]["names"] == ["old"]
        assert data["images"]["dangling_count"] == 1
        assert data["images"]["unused_count"] == 2
        assert data["volumes"] == {"count": 1, "names": ["backup-old"]}
        assert data["networks"] == {"count": 1, "names": ["monitoring"]}
        assert data["builder"]["count"] == 2
        assert data["builder"]["reclaimable_bytes"] == 64 * 1000 * 1000
        assert data["total_reclaimable_bytes"] == 184 * 1000 * 1000

        bad = client.post("/api/system/cleanup", json={"targets": []})
        assert bad.status_code == 422

        resp = client.post(
            "/api/system/cleanup",
            json={"targets": ["containers", "images", "builder"], "all_images": True},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert [r["target"] for r in body["results"]] == ["containers", "images", "builder"]
        assert ("prune", "images", True) in fake_env.calls
        assert ("prune", "builder") in fake_env.calls

        resp2 = client.post("/api/system/cleanup", json={"targets": ["volumes", "networks"]})
        assert resp2.status_code == 200
        assert ("prune", "volumes") in fake_env.calls
        assert ("prune", "networks") in fake_env.calls


def test_cleanup_continues_after_docker_error_and_reports_partial(fake_env, monkeypatch):
    def boom():
        raise DockerError("Falha simulada.", status_code=429, hint="Tente novamente.")

    monkeypatch.setattr(fake_env, "prune_volumes", boom)
    with TestClient(create_app()) as client:
        resp = client.post(
            "/api/system/cleanup", json={"targets": ["volumes", "networks"]}
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is False
        assert "parcialmente" in body["message"]
        assert [r["target"] for r in body["results"]] == ["volumes", "networks"]
        volume, network = body["results"]
        assert volume["ok"] is False
        assert volume["error"] == "Falha simulada."
        assert volume["hint"] == "Tente novamente."
        assert volume["output"] is None
        assert network["ok"] is True
        assert ("prune", "networks") in fake_env.calls

        monkeypatch.setattr(
            fake_env,
            "prune_volumes",
            lambda: (_ for _ in ()).throw(DockerError("Docker indisponível.", status_code=503)),
        )
        failed = client.post("/api/system/cleanup", json={"targets": ["volumes"]})
        assert failed.status_code == 200
        failed_body = failed.json()
        assert failed_body["ok"] is False
        assert "Não foi possível" in failed_body["message"]
        assert failed_body["results"][0]["ok"] is False
        assert failed_body["results"][0]["error"] == "Docker indisponível."


def test_cleanup_frontend_handles_partial_failure():
    from pathlib import Path

    source = (Path(__file__).resolve().parent.parent / "static/js/components/cleanup-modal.js").read_text(
        encoding="utf-8"
    )
    assert "response.ok === false" in source
    assert "item.ok === false" in source
    assert 'showInlineAlert(' in source
    assert 'onDone?.(response)' in source


def test_backup_export_and_restore_endpoints(fake_env, tmp_path, monkeypatch):
    store = system_api.settings_store
    store.save(AppSettings(accent="violet", monitor_interval=9))
    profiles_store = system_api.profiles
    spec = ContainerSpec(name="web", image="nginx").model_dump(mode="json")
    profiles_store.save_created("web", spec, TerminalConfig(shell="/bin/sh"), spec)

    with TestClient(create_app()) as client:
        resp = client.get("/api/system/backup")
        assert resp.status_code == 200
        assert "attachment" in resp.headers["content-disposition"]
        backup = resp.json()
        assert backup["app"] == "DockPilot"
        assert backup["settings"]["accent"] == "violet"
        assert "web" in backup["profiles"]

        payload = {
            "settings": {**backup["settings"], "accent": "cyan"},
            "profiles": {
                **backup["profiles"],
                "db": {"spec": {"image": "postgres"}, "terminal": {}},
            },
            "mode": "replace",
        }
        restored = client.post("/api/system/restore", json=payload)
        assert restored.status_code == 200, restored.text
        body = restored.json()
        assert body["ok"] is True
        assert body["profiles_imported"] == 2
        assert body["settings_restored"] is True
        assert store.load().accent == "cyan"
        assert set(profiles_store.all()) == {"web", "db"}

        before = profiles_store.all()
        bad = client.post(
            "/api/system/restore",
            json={"profiles": {"x": {"spec": {"image": "com espaço"}}}, "mode": "replace"},
        )
        assert bad.status_code == 400
        assert profiles_store.all() == before

        assert client.post("/api/system/restore", json={"profiles": {"ruim!": {}}}).status_code == 422


def test_apply_config_persists_terminal_only_after_recreate(fake_env, monkeypatch):
    store = containers_api.profiles
    spec = ContainerSpec(name="web", image="nginx").model_dump(mode="json")
    store.save_created("web", spec, TerminalConfig(shell="/bin/bash"), spec)
    original_profile = store.get("web")

    def fail_recreate(*args, **kwargs):
        raise DockerError("Falha ao recriar.", status_code=500)

    monkeypatch.setattr(fake_env, "recreate_container", fail_recreate, raising=False)
    with TestClient(create_app()) as client:
        failed = client.put(
            "/api/containers/web/config",
            json={
                "spec": {"image": "nginx"},
                "terminal": {"shell": "/bin/sh", "init_commands": ["echo ola"]},
                "apply": True,
            },
        )
        assert failed.status_code == 500
        after_failure = store.get("web")
        assert after_failure["terminal"] == original_profile["terminal"]
        assert after_failure["spec"] == original_profile["spec"]

        recreated = []

        def fake_recreate(name, spec, was_running=False):
            recreated.append((name, spec.image, was_running))
            return "new-id"

        monkeypatch.setattr(fake_env, "recreate_container", fake_recreate)
        applied = client.put(
            "/api/containers/web/config",
            json={
                "spec": {"image": "nginx"},
                "terminal": {"shell": "/bin/sh", "init_commands": ["echo ola"]},
                "apply": True,
            },
        )
        assert applied.status_code == 200, applied.text
        assert recreated == [("web", "nginx", True)]
        saved = store.get("web")
        assert saved["terminal"]["shell"] == "/bin/sh"
        assert saved["terminal"]["init_commands"] == ["echo ola"]
        assert saved["applied_spec"]["image"] == "nginx"


def test_saved_profiles_as_templates_and_clone_fallback(fake_env, monkeypatch):
    monkeypatch.setattr(containers_api, "settings_store", profiles_api.settings_store)
    store = containers_api.profiles
    spec = ContainerSpec(
        name="db",
        image="alpine:latest",
        env={"SECRET_TOKEN": "segredo-do-perfil"},
        start=True,
    )
    spec_json = spec.model_dump(mode="json")
    store.save_created(
        "db",
        spec_json,
        TerminalConfig(shell="/bin/sh", init_commands=["echo ola"]),
        spec_json,
    )

    with TestClient(create_app()) as client:
        listed = client.get("/api/profiles")
        assert listed.status_code == 200, listed.text
        body = listed.json()
        assert [p["name"] for p in body] == ["db"]
        entry = body[0]
        assert entry["has_spec"] is True
        assert entry["image"] == "alpine:latest"
        assert entry["terminal_commands"] == 1
        assert "segredo-do-perfil" not in listed.text
        assert "SECRET_TOKEN" not in listed.text

        detail = client.get("/api/profiles/db")
        assert detail.status_code == 200, detail.text
        data = detail.json()
        assert data["from_profile"] is True
        assert data["spec"]["image"] == "alpine:latest"
        assert data["spec"]["name"] == "db"
        assert data["terminal"]["init_commands"] == ["echo ola"]

        assert client.get("/api/containers/db/edit-data").status_code == 404
        clone = client.get("/api/containers/db/edit-data", params={"allow_profile": "true"})
        assert clone.status_code == 200, clone.text
        clone_data = clone.json()
        assert clone_data["from_profile"] is True
        assert clone_data["spec"]["image"] == "alpine:latest"
        assert clone_data["spec"]["name"] == "db"
        assert clone_data["terminal"]["shell"] == "/bin/sh"

        assert client.get("/api/profiles/nome%20invalido").status_code == 400
        assert client.get("/api/profiles/nao-existe").status_code == 404
        store.save_created("so-terminal", None, TerminalConfig(shell="/bin/sh"), None)
        assert client.get("/api/profiles/so-terminal").status_code == 404
        assert (
            client.get(
                "/api/containers/so-terminal/edit-data",
                params={"allow_profile": "true"},
            ).status_code
            == 404
        )

        store._save({**store.all(), "quebrado": {"spec": {"image": "com espaço"}}})
        listed = client.get("/api/profiles")
        assert listed.status_code == 200
        quebrado = next(p for p in listed.json() if p["name"] == "quebrado")
        assert quebrado["has_spec"] is False
        bad = client.get(
            "/api/containers/quebrado/edit-data",
            params={"allow_profile": "true"},
        )
        assert bad.status_code in (404, 422)


def test_resources_inspect_and_prune_endpoints(fake_env):
    with TestClient(create_app()) as client:
        v = client.get("/api/volumes/pgdata")
        assert v.status_code == 200
        assert v.json()["Name"] == "pgdata"
        assert client.get("/api/volumes/missing").status_code == 404
        assert client.get("/api/volumes/nome%20invalido").status_code == 400

        n = client.get("/api/networks/app-net")
        assert n.status_code == 200
        assert n.json()["Name"] == "app-net"
        assert client.get("/api/networks/missing").status_code == 404

        pv = client.post("/api/volumes/prune")
        assert pv.status_code == 200
        assert "removidos" in pv.json()["message"]
        pn = client.post("/api/networks/prune")
        assert pn.status_code == 200
        assert ("prune", "volumes") in fake_env.calls
        assert ("prune", "networks") in fake_env.calls


def test_bulk_action_endpoint_partial_results(fake_env):
    fake_env.fail_for["old"] = DockerError("Container 'old' não está em execução.", status_code=409)
    with TestClient(create_app()) as client:
        resp = client.post(
            "/api/containers/bulk",
            json={"names": ["web", "old"], "action": "start"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is False
        assert body["total"] == 2
        assert body["succeeded"] == 1
        assert body["failed"] == 1
        results = {r["name"]: r for r in body["results"]}
        assert results["web"]["ok"] is True
        assert results["old"]["ok"] is False
        assert results["old"]["status"] == 409
        assert "não está em execução" in results["old"]["error"]

        ok = client.post("/api/containers/bulk", json={"names": ["web"], "action": "restart"})
        assert ok.status_code == 200
        assert ok.json()["ok"] is True
        assert ok.json()["message"].endswith("com sucesso.")

        bad = client.post("/api/containers/bulk", json={"names": ["web"], "action": "rm"})
        assert bad.status_code == 422


def test_bulk_action_respects_container_lock(fake_env):
    with TestClient(create_app()) as client:
        with containers_api._container_lock("web"):
            resp = client.post(
                "/api/containers/bulk", json={"names": ["web", "old"], "action": "stop"}
            )
        assert resp.status_code == 200
        body = resp.json()
        results = {r["name"]: r for r in body["results"]}
        assert results["web"]["status"] == 409
        assert results["old"]["ok"] is True
