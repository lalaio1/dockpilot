from __future__ import annotations

import json
import logging

from docker_admin.models import AppSettings, TerminalConfig
from docker_admin.store import ProfileStore, SettingsStore, default_settings


def test_settings_store_corrupt_and_invalid_fall_back_to_defaults(tmp_path, caplog):
    path = tmp_path / "settings.json"
    store = SettingsStore(path)

    assert store.load() == AppSettings()
    path.write_text("", encoding="utf-8")
    assert store.load() == default_settings()

    path.write_text("{invalido", encoding="utf-8")
    assert store.load() == AppSettings()
    path.write_bytes(b"\xff\xfe\x00\x00")
    assert store.load() == AppSettings()

    for raw in ("[]", '"texto"', "123", "null", "true"):
        path.write_text(raw, encoding="utf-8")
        assert store.load() == AppSettings(), raw

    caplog.set_level(logging.WARNING, logger="dockpilot.store")
    path.write_text(
        '{"default_shell": "/bin/ba\\nsh", "terminal_font_size": 18}',
        encoding="utf-8",
    )
    assert store.load() == AppSettings()
    assert "Configurações inválidas" in caplog.text

    path.write_text('{"terminal_font_size": 999}', encoding="utf-8")
    assert store.load() == AppSettings()
    path.write_text('{"default_terminal_commands": ["echo \\u0000"]}', encoding="utf-8")
    assert store.load() == AppSettings()

    path.write_text('{"terminal_font_size": 18, "default_shell": "/bin/zsh"}', encoding="utf-8")
    loaded = store.load()
    assert loaded.terminal_font_size == 18
    assert loaded.default_shell == "/bin/zsh"
    assert loaded.default_terminal_commands == []
    assert loaded.default_run_init is True

    directory = tmp_path / "settings-dir"
    directory.mkdir()
    assert SettingsStore(directory).load() == AppSettings()


def test_profile_store_handles_corrupt_files_and_shapes(tmp_path):
    path = tmp_path / "profiles.json"
    store = ProfileStore(path)
    assert store.all() == {}

    path.write_text("{quebrado", encoding="utf-8")
    assert store.all() == {}
    path.write_bytes(b"\xff\xfe")
    assert store.all() == {}
    path.write_text("[]", encoding="utf-8")
    assert store.all() == {}

    path.write_text(
        '{"app": {"spec": {"image": "alpine"}}, "lixo": "texto", "n": 1}',
        encoding="utf-8",
    )
    assert set(store.all()) == {"app"}
    assert store.get("app")["spec"] == {"image": "alpine"}

    path.write_text('{"profiles": "invalido", "other": {}}', encoding="utf-8")
    assert set(store.all()) == {"other"}
    assert store.get("profiles") is None


def test_profile_store_supports_profile_named_profiles_and_legacy_wrapper(tmp_path):
    path = tmp_path / "profiles.json"
    store = ProfileStore(path)

    path.write_text(
        json.dumps(
            {
                "profiles": {
                    "spec": {"image": "alpine"},
                    "managed": True,
                }
            }
        ),
        encoding="utf-8",
    )
    assert set(store.all()) == {"profiles"}
    profile = store.get("profiles")
    assert profile is not None and profile["spec"] == {"image": "alpine"}
    assert profile["managed"] is True

    path.write_text(
        json.dumps(
            {
                "version": 1,
                "profiles": {
                    "app": {"spec": {"image": "nginx"}, "managed": True},
                    "web": {"spec": {"image": "httpd"}},
                },
            }
        ),
        encoding="utf-8",
    )
    assert set(store.all()) == {"app", "web"}
    assert store.get("app")["spec"]["image"] == "nginx"
    assert store.get("web")["spec"]["image"] == "httpd"
    assert store.get("profiles") is None

    path.write_text(
        json.dumps({"version": 2, "profiles": {"app": {"spec": {"image": "x"}}}}),
        encoding="utf-8",
    )
    assert set(store.all()) == {"profiles"}
    assert store.get("app") is None


def test_resolved_terminal_prefers_container_profile(tmp_path):
    store = ProfileStore(tmp_path / "profiles.json")
    settings = AppSettings(
        default_shell="/bin/sh",
        default_terminal_commands=["echo padrao"],
        default_run_init=True,
    )
    store.update_terminal(
        "app",
        TerminalConfig(
            shell="/bin/zsh",
            init_commands=["echo container"],
            run_init=False,
            env={"TERM": "xterm-256color"},
            working_dir="/srv",
        ),
    )
    terminal, explicit = store.resolved_terminal("app", settings)
    assert explicit is True
    assert terminal.shell == "/bin/zsh"
    assert terminal.init_commands == ["echo container"]
    assert terminal.run_init is False
    assert terminal.env == {"TERM": "xterm-256color"}
    assert terminal.working_dir == "/srv"


def test_resolved_terminal_uses_settings_default_without_profile(tmp_path):
    store = ProfileStore(tmp_path / "profiles.json")
    settings = AppSettings(
        default_shell="/bin/bash",
        default_terminal_commands=["export EDITOR=vim"],
        default_run_init=False,
    )
    terminal, explicit = store.resolved_terminal("inexistente", settings)
    assert explicit is False
    assert terminal.shell == "/bin/bash"
    assert terminal.init_commands == ["export EDITOR=vim"]
    assert terminal.run_init is False

    store.save_config("web", {"image": "alpine"}, TerminalConfig(shell="/bin/sh"))
    profile = store.get("web")
    profile.pop("terminal", None)
    terminal, explicit = store.resolved_terminal("web", settings, profile=profile)
    assert explicit is False
    assert terminal.shell == "/bin/bash"


def test_resolved_terminal_invalid_profile_falls_back_to_settings(tmp_path, caplog):
    store = ProfileStore(tmp_path / "profiles.json")
    settings = AppSettings(
        default_shell="/bin/bash",
        default_terminal_commands=["echo padrao"],
        default_run_init=True,
    )
    corrupt_profiles = [
        {"terminal": {"shell": "/bin/ba\nsh"}},
        {"terminal": {"shell": "relative"}},
        {"terminal": {"init_commands": ["echo \x00"]}},
        {"terminal": {"shell": 123}},
        {"terminal": {"shell": ["/bin/bash"]}},
        {"terminal": {"env": {"1BAD": "x"}}},
        {"terminal": {"working_dir": "relativo"}},
        {"terminal": ["nao", "e", "dict"]},
    ]
    caplog.set_level(logging.WARNING, logger="dockpilot.store")
    for profile in corrupt_profiles:
        terminal, explicit = store.resolved_terminal("app", settings, profile=profile)
        assert explicit is False, profile
        assert terminal.shell == "/bin/bash"
        assert terminal.init_commands == ["echo padrao"]
        assert terminal.run_init is True

    assert "Terminal inválido no perfil" in caplog.text


def test_resolved_terminal_invalid_settings_uses_safe_fallback(tmp_path, caplog):
    store = ProfileStore(tmp_path / "profiles.json")
    caplog.set_level(logging.WARNING, logger="dockpilot.store")

    bad = AppSettings.model_construct(
        default_shell="/bin/ba\nsh",
        default_terminal_commands=["echo \x00"],
        default_run_init=False,
    )
    terminal, explicit = store.resolved_terminal("app", bad)
    assert explicit is False
    assert terminal.shell == ""
    assert terminal.init_commands == []
    assert terminal.run_init is False
    assert "Configuração padrão de terminal inválida" in caplog.text

    bad_true = AppSettings.model_construct(
        default_shell="nao-absoluto",
        default_terminal_commands=[],
        default_run_init=True,
    )
    terminal, explicit = store.resolved_terminal("app", bad_true)
    assert explicit is False
    assert terminal.shell == ""
    assert terminal.init_commands == []
    assert terminal.run_init is True

    class Weird:
        default_shell = "/bin/ba\nsh"
        default_terminal_commands = ["x" * 20001]
        default_run_init = "sim"

    terminal, explicit = store.resolved_terminal("app", Weird())
    assert explicit is False
    assert terminal.shell == ""
    assert terminal.init_commands == []
    assert terminal.run_init is True


def test_corrupt_state_is_logged_on_load_and_preserved_on_save(tmp_path, caplog):
    settings_path = tmp_path / "settings.json"
    settings = SettingsStore(settings_path)
    caplog.set_level(logging.WARNING, logger="dockpilot.store")

    settings_path.write_text("{corrompido", encoding="utf-8")
    assert settings.load() == AppSettings()
    assert "corrompido ou ilegível" in caplog.text
    assert not (tmp_path / "settings.json.corrupt").exists()

    settings.save(AppSettings(terminal_font_size=18))
    backup = tmp_path / "settings.json.corrupt"
    assert backup.read_text(encoding="utf-8") == "{corrompido"
    assert settings.load().terminal_font_size == 18

    settings_path.write_text('{"terminal_font_size": 999}', encoding="utf-8")
    assert settings.load() == AppSettings()
    settings.save(AppSettings(terminal_font_size=20))
    assert backup.read_text(encoding="utf-8") == '{"terminal_font_size": 999}'

    # Um estado válido não deve gerar backup novo.
    backup.write_text("anterior", encoding="utf-8")
    settings.save(AppSettings(terminal_font_size=22))
    assert backup.read_text(encoding="utf-8") == "anterior"

    profiles_path = tmp_path / "profiles.json"
    profiles = ProfileStore(profiles_path)
    profiles_path.write_text("{quebrado", encoding="utf-8")
    caplog.clear()
    assert profiles.all() == {}
    assert "corrompido ou ilegível" in caplog.text
    assert not (tmp_path / "profiles.json.corrupt").exists()

    profiles._save({"app": {"name": "app"}})
    assert (tmp_path / "profiles.json.corrupt").read_text(encoding="utf-8") == "{quebrado"
    assert set(profiles.all()) == {"app"}


def test_profile_store_preserves_semantically_invalid_versioned_payload(tmp_path):
    path = tmp_path / "profiles.json"
    store = ProfileStore(path)
    original = '{"version": 1, "profiles": {"bom": {"name": "bom"}, "ruim": "nao-e-dict"}}'
    path.write_text(original, encoding="utf-8")
    assert set(store.all()) == {"bom"}

    profiles = store.all()
    profiles["novo"] = {"name": "novo"}
    store._save(profiles)
    backup = tmp_path / "profiles.json.corrupt"
    assert backup.read_text(encoding="utf-8") == original
    assert set(store.all()) == {"bom", "novo"}

    backup.write_text("anterior", encoding="utf-8")
    store._save(store.all())
    assert backup.read_text(encoding="utf-8") == "anterior"


def test_profile_store_preserves_invalid_legacy_and_mixed_payload(tmp_path):
    cases = [
        '{"app": {"spec": {"image": "alpine"}}, "lixo": "texto", "n": 1}',
        '{"profiles": "invalido", "other": {}}',
    ]
    for index, original in enumerate(cases):
        path = tmp_path / f"profiles-{index}.json"
        store = ProfileStore(path)
        path.write_text(original, encoding="utf-8")
        assert store.all(), original

        store._save({"novo": {"name": "novo"}})
        backup = path.with_name(f"{path.name}.corrupt")
        assert backup.read_text(encoding="utf-8") == original
        assert set(store.all()) == {"novo"}


def test_profile_store_does_not_backup_valid_versioned_or_legacy_profiles(tmp_path):
    path = tmp_path / "profiles.json"
    store = ProfileStore(path)
    for raw in (
        {"version": 1, "profiles": {"app": {"spec": {"image": "alpine"}}}},
        {"app": {"spec": {"image": "alpine"}}},
    ):
        path.write_text(json.dumps(raw), encoding="utf-8")
        store._save({"app": {"spec": {"image": "alpine"}}})
        assert not (tmp_path / "profiles.json.corrupt").exists()


def test_profile_store_preserves_versioned_payload_with_unknown_top_level_keys(tmp_path):
    path = tmp_path / "profiles.json"
    store = ProfileStore(path)
    original = '{"version": 1, "profiles": {"app": {}}, "extra": 1}'
    path.write_text(original, encoding="utf-8")
    assert set(store.all()) == {"app"}

    store._save(store.all())
    backup = tmp_path / "profiles.json.corrupt"
    assert backup.read_text(encoding="utf-8") == original
    assert set(store.all()) == {"app"}
