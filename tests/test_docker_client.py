import pytest

from docker_admin.docker_client import DockerClient, DockerError
from docker_admin.models import ContainerSpec, NAME_RE


def _make_client(monkeypatch):
    client = DockerClient(binary="docker")
    calls = []
    owners = {"app": "old-id"}
    renamed = []

    def fake_run(args, **kwargs):
        calls.append((list(args), kwargs))
        return None

    def fake_inspect(ref):
        owner = owners.get(ref)
        if owner is None:
            raise DockerError("Container não encontrado.", status_code=404)
        return {"Id": owner}

    def fake_rename(old, new):
        renamed.append((old, new))
        owner = owners.pop(old, None)
        if owner is not None:
            owners[new] = owner
        return new

    monkeypatch.setattr(client, "_run", fake_run)
    monkeypatch.setattr(client, "inspect_container", fake_inspect)
    monkeypatch.setattr(client, "rename_container", fake_rename)
    return client, calls, owners, renamed


def test_recreate_stopped_container_stays_stopped(monkeypatch):
    client, calls, _, renamed = _make_client(monkeypatch)
    monkeypatch.setattr(client, "create_container", lambda spec, name_override=None: "new-id")

    new_id = client.recreate_container(
        "app", ContainerSpec(image="nginx:alpine", start=False), was_running=False
    )

    assert new_id == "new-id"
    assert len(renamed) == 1
    assert renamed[0][0] == "app"
    assert renamed[0][1].startswith("app-dockpilot-old-")
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args == ["rm", "-f", "old-id"]
    assert kwargs["check"] is False
    assert not any(cmd and cmd[0] in ("start", "stop") for cmd, _ in calls)


def test_recreate_running_container_starts_new_instance(monkeypatch):
    client, calls, _, renamed = _make_client(monkeypatch)
    monkeypatch.setattr(client, "create_container", lambda spec, name_override=None: "new-id")

    new_id = client.recreate_container(
        "app", ContainerSpec(image="nginx:alpine", start=True), was_running=True
    )

    assert new_id == "new-id"
    commands = [args for args, _ in calls]
    assert commands == [
        ["stop", "old-id"],
        ["start", "new-id"],
        ["rm", "-f", "old-id"],
    ]
    assert renamed[0][0] == "app" and renamed[0][1].startswith("app-dockpilot-old-")


def test_recreate_rolls_back_when_new_container_fails(monkeypatch):
    client, calls, owners, renamed = _make_client(monkeypatch)

    def fail_create(spec, name_override=None):
        owners["app"] = "partial-id"
        raise RuntimeError("falha ao criar")

    monkeypatch.setattr(client, "create_container", fail_create)

    with pytest.raises(RuntimeError):
        client.recreate_container(
            "app", ContainerSpec(image="nginx:alpine", start=False), was_running=False
        )

    backup = renamed[0][1]
    commands = [args for args, _ in calls]
    assert commands == [
        ["rm", "-f", "partial-id"],
        ["rename", "old-id", "app"],
    ]
    assert backup.startswith("app-dockpilot-old-")
    assert all(kwargs["check"] is False for _, kwargs in calls)


def test_recreate_rollback_restarts_old_running_container_by_id(monkeypatch):
    client, calls, owners, renamed = _make_client(monkeypatch)

    def fail_create(spec, name_override=None):
        raise RuntimeError("falha ao criar")

    monkeypatch.setattr(client, "create_container", fail_create)

    with pytest.raises(RuntimeError):
        client.recreate_container(
            "app", ContainerSpec(image="nginx:alpine", start=True), was_running=True
        )

    backup = renamed[0][1]
    assert backup.startswith("app-dockpilot-old-")
    commands = [args for args, _ in calls]
    assert commands == [
        ["rename", "old-id", "app"],
        ["start", "old-id"],
    ]
    assert all(kwargs["check"] is False for _, kwargs in calls)


@pytest.mark.parametrize("length", [105, 106, 128])
def test_recreate_long_container_name_uses_valid_backup(monkeypatch, length):
    old_name = "a" * length
    client, calls, owners, renamed = _make_client(monkeypatch)
    owners.clear()
    owners[old_name] = "old-id"
    created = []
    monkeypatch.setattr(
        client,
        "create_container",
        lambda spec, name_override=None: (created.append(name_override), "new-id")[1],
    )

    new_id = client.recreate_container(
        old_name, ContainerSpec(image="nginx:alpine", start=False), was_running=False
    )

    assert new_id == "new-id"
    assert created == [old_name]
    backup = renamed[0][1]
    assert len(backup) <= 128
    assert NAME_RE.match(backup)
    assert backup.startswith(old_name[:105] + "-dockpilot-old-")
    assert [args for args, _ in calls] == [["rm", "-f", "old-id"]]


def test_recreate_short_container_name_keeps_backup_format(monkeypatch):
    client, _, _, renamed = _make_client(monkeypatch)
    monkeypatch.setattr(client, "create_container", lambda spec, name_override=None: "new-id")

    client.recreate_container(
        "app", ContainerSpec(image="nginx:alpine", start=False), was_running=False
    )

    backup = renamed[0][1]
    assert backup.startswith("app-dockpilot-old-")
    assert len(backup) == len("app-dockpilot-old-") + 8


def test_recreate_rollback_refuses_to_rename_foreign_backup(monkeypatch):
    client, calls, owners, renamed = _make_client(monkeypatch)

    def fail_create(spec, name_override=None):
        winners = [name for name, owner in owners.items() if owner == "old-id"]
        if winners:
            owners.pop(winners[0])
        owners[renamed[0][1]] = "foreign-id"
        raise RuntimeError("falha ao criar")

    monkeypatch.setattr(client, "create_container", fail_create)

    with pytest.raises(RuntimeError):
        client.recreate_container(
            "app", ContainerSpec(image="nginx:alpine", start=False), was_running=False
        )

    commands = [args for args, _ in calls]
    assert not any(cmd[0] == "rename" for cmd in commands)


def test_docker_helpers_extracted_with_compat_reexports():
    from docker_admin import docker_client, docker_helpers

    assert docker_client.DockerError is docker_helpers.DockerError
    assert docker_client.RunResult is docker_helpers.RunResult
    assert docker_client._BoundedBuffer is docker_helpers._BoundedBuffer
    assert docker_client._HeavyLimiter is docker_helpers._HeavyLimiter
    assert docker_client._translate_error is docker_helpers._translate_error
    assert docker_client._parse_size is docker_helpers._parse_size
    assert docker_client._ensure_name is docker_helpers._ensure_name
    # Helpers de processo continuam em docker_client para respeitar monkeypatches.
    assert not hasattr(docker_helpers, "_kill_process_group")
    assert not hasattr(docker_helpers, "_pump_windows_process")
    assert callable(docker_client._kill_process_group)
    assert callable(docker_client._pump_windows_process)
