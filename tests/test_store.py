import json

from docker_admin.models import AppSettings, ContainerSpec, TerminalConfig
from docker_admin.specs import canonical_spec
from docker_admin.store import ProfileStore, SettingsStore


def test_settings_roundtrip_and_corrupt_fallback(tmp_path):
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    assert store.load() == AppSettings()

    settings = AppSettings(
        default_shell="/bin/bash",
        default_terminal_commands=["export EDITOR=vim", "alias ll='ls -la'"],
        terminal_font_size=16,
    )
    store.save(settings)
    assert SettingsStore(path).load() == settings

    path.write_text("{invalido", encoding="utf-8")
    assert store.load() == AppSettings()


def test_profile_pending_lifecycle(tmp_path):
    store = ProfileStore(tmp_path / "profiles.json")
    spec = ContainerSpec(image="debian", env={"A": "1"})
    terminal = TerminalConfig(init_commands=["echo oi"])
    store.save_created("app", canonical_spec(spec), terminal, canonical_spec(spec))
    assert not store.has_pending_changes("app")

    changed = spec.model_copy(update={"env": {"A": "2"}})
    store.save_config(
        "app",
        canonical_spec(changed),
        terminal,
        applied_spec=canonical_spec(spec),
    )
    assert store.has_pending_changes("app")

    applied = store.apply_spec("app", canonical_spec(changed), terminal)
    assert not store.has_pending_changes("app")
    assert applied["managed"] is True
    assert applied["terminal"]["init_commands"] == ["echo oi"]


def test_terminal_only_change_does_not_create_pending(tmp_path):
    store = ProfileStore(tmp_path / "profiles.json")
    spec = ContainerSpec(image="debian")
    canonical = canonical_spec(spec)
    store.save_created("app", canonical, TerminalConfig(), canonical)
    updated = TerminalConfig(init_commands=["export X=1"])
    profile = store.save_config("app", canonical, updated, applied_spec=canonical)
    assert profile["terminal"]["init_commands"] == ["export X=1"]
    assert not store.has_pending_changes("app", profile)
    assert store.resolved_terminal("app", AppSettings())[0].init_commands == ["export X=1"]


def test_resolved_terminal_falls_back_to_settings(tmp_path):
    store = ProfileStore(tmp_path / "profiles.json")
    settings = AppSettings(
        default_shell="/bin/sh",
        default_terminal_commands=["export A=1"],
        default_run_init=False,
    )
    terminal, explicit = store.resolved_terminal("sem-perfil", settings)
    assert explicit is False
    assert terminal.shell == "/bin/sh"
    assert terminal.init_commands == ["export A=1"]
    assert terminal.run_init is False


def test_delete_and_legacy_format(tmp_path):
    path = tmp_path / "profiles.json"
    path.write_text(json.dumps({"app": {"spec": {"image": "alpine"}}}), encoding="utf-8")
    store = ProfileStore(path)
    assert store.get("app")["spec"]["image"] == "alpine"
    assert store.delete("app") is True
    assert store.delete("app") is False
    assert store.all() == {}
