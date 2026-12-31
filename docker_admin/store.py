from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import config
from .models import NAME_RE, AppSettings, ContainerSpec, TerminalConfig

_UNSET = object()
logger = logging.getLogger("dockpilot.store")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except OSError:
            pass


def _read_json(path: Path, *, label: str = "estado") -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning(
            "Arquivo de %s corrompido ou ilegível em %s (%s); usando fallback seguro.",
            label,
            path,
            type(exc).__name__,
        )
        return None


def _write_bytes_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except OSError:
            pass


def _preserve_corrupt_state(path: Path, validator: Any) -> None:
    try:
        if not path.is_file():
            return
        payload = path.read_bytes()
    except OSError:
        return
    try:
        valid = bool(validator(payload))
    except Exception:
        valid = False
    if valid:
        return
    backup_path = path.with_name(f"{path.name}.corrupt")
    try:
        _write_bytes_atomic(backup_path, payload)
        logger.warning(
            "Arquivo de estado inválido em %s preservado em %s antes de sobrescrever.",
            path,
            backup_path,
        )
    except OSError as exc:
        logger.warning(
            "Não foi possível preservar o backup do estado inválido %s (%s).",
            path,
            type(exc).__name__,
        )


def _valid_settings_payload(payload: bytes) -> bool:
    try:
        data = json.loads(payload.decode("utf-8"))
        if not isinstance(data, dict):
            return False
        AppSettings.model_validate(data)
        return True
    except Exception:
        return False


def _profiles_mapping(data: Any) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        return None
    if data.get("version") == 1 and isinstance(data.get("profiles"), dict):
        return data["profiles"]
    return data


def _valid_profiles_payload(payload: bytes) -> bool:
    try:
        data = json.loads(payload.decode("utf-8"))
    except Exception:
        return False
    profiles = _profiles_mapping(data)
    if profiles is None:
        return False
    if data.get("version") == 1 and isinstance(data.get("profiles"), dict):
        if set(data) - {"version", "profiles"}:
            return False
    return all(isinstance(value, dict) for value in profiles.values())


class SettingsStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or config.SETTINGS_FILE
        self._lock = threading.RLock()

    def load(self) -> AppSettings:
        with self._lock:
            raw = _read_json(self.path, label="configurações")
            if raw is None:
                return AppSettings()
            if not isinstance(raw, dict):
                logger.warning(
                    "Configurações inválidas em %s; usando padrões seguros (formato inesperado).",
                    self.path,
                )
                return AppSettings()
            try:
                return AppSettings.model_validate(raw)
            except Exception as exc:
                logger.warning(
                    "Configurações inválidas em %s; usando padrões seguros (%s).",
                    self.path,
                    type(exc).__name__,
                )
                return AppSettings()

    def save(self, settings: AppSettings) -> AppSettings:
        with self._lock:
            _preserve_corrupt_state(self.path, _valid_settings_payload)
            _atomic_write_json(self.path, settings.model_dump(mode="json"))
            return settings


class ProfileStore:

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or config.PROFILES_FILE
        self._lock = threading.RLock()

    def _load(self) -> dict[str, dict[str, Any]]:
        raw = _read_json(self.path, label="perfis")
        profiles = _profiles_mapping(raw)
        if profiles is None:
            if raw is not None:
                logger.warning(
                    "Perfis inválidos em %s; usando fallback seguro (formato inesperado).",
                    self.path,
                )
            profiles = {}
        return {str(k): v for k, v in profiles.items() if isinstance(v, dict)}

    def _save(self, profiles: dict[str, dict[str, Any]]) -> None:
        _preserve_corrupt_state(self.path, _valid_profiles_payload)
        _atomic_write_json(self.path, {"version": 1, "profiles": profiles})

    def all(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return deepcopy(self._load())

    def get(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            profile = self._load().get(name)
            return deepcopy(profile) if profile is not None else None

    @staticmethod
    def _terminal_dict(terminal: TerminalConfig | dict[str, Any] | None) -> dict[str, Any] | None:
        if terminal is None:
            return None
        if isinstance(terminal, TerminalConfig):
            return terminal.model_dump(mode="json")
        return TerminalConfig.model_validate(terminal).model_dump(mode="json")

    def save_created(
        self,
        name: str,
        spec: dict[str, Any],
        terminal: TerminalConfig | dict[str, Any],
        applied_spec: dict[str, Any],
    ) -> dict[str, Any]:
        with self._lock:
            profiles = self._load()
            now = _now_iso()
            existing = profiles.get(name) or {}
            profile = {
                "name": name,
                "spec": deepcopy(spec),
                "applied_spec": deepcopy(applied_spec),
                "terminal": self._terminal_dict(terminal),
                "managed": True,
                "created_at": existing.get("created_at") or now,
                "updated_at": now,
                "applied_at": now,
            }
            profiles[name] = profile
            self._save(profiles)
            return deepcopy(profile)

    def save_config(
        self,
        name: str,
        spec: dict[str, Any],
        terminal: TerminalConfig | dict[str, Any],
        *,
        applied_spec: dict[str, Any] | None | object = _UNSET,
        applied: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            profiles = self._load()
            now = _now_iso()
            existing = profiles.get(name) or {}
            profile = {
                "name": name,
                "spec": deepcopy(spec),
                "applied_spec": deepcopy(existing.get("applied_spec")),
                "terminal": self._terminal_dict(terminal),
                "managed": bool(existing.get("managed", False)),
                "created_at": existing.get("created_at") or now,
                "updated_at": now,
                "applied_at": existing.get("applied_at"),
            }
            if applied_spec is not _UNSET:
                profile["applied_spec"] = deepcopy(applied_spec)
            if applied:
                profile["applied_spec"] = deepcopy(spec)
                profile["applied_at"] = now
            profiles[name] = profile
            self._save(profiles)
            return deepcopy(profile)

    def apply_spec(
        self,
        name: str,
        spec: dict[str, Any],
        terminal: TerminalConfig | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            profiles = self._load()
            now = _now_iso()
            existing = profiles.get(name) or {}
            profile = {
                "name": name,
                "spec": deepcopy(spec),
                "applied_spec": deepcopy(spec),
                "terminal": (
                    self._terminal_dict(terminal)
                    if terminal is not None
                    else existing.get("terminal")
                ),
                "managed": True,
                "created_at": existing.get("created_at") or now,
                "updated_at": now,
                "applied_at": now,
            }
            profiles[name] = profile
            self._save(profiles)
            return deepcopy(profile)

    def update_terminal(
        self, name: str, terminal: TerminalConfig | dict[str, Any]
    ) -> dict[str, Any]:
        with self._lock:
            profiles = self._load()
            now = _now_iso()
            existing = profiles.get(name) or {}
            profile = {
                "name": name,
                "spec": deepcopy(existing.get("spec")),
                "applied_spec": deepcopy(existing.get("applied_spec")),
                "terminal": self._terminal_dict(terminal),
                "managed": bool(existing.get("managed", False)),
                "created_at": existing.get("created_at") or now,
                "updated_at": now,
                "applied_at": existing.get("applied_at"),
            }
            profiles[name] = profile
            self._save(profiles)
            return deepcopy(profile)

    def delete(self, name: str) -> bool:
        with self._lock:
            profiles = self._load()
            existed = profiles.pop(name, None) is not None
            if existed:
                self._save(profiles)
            return existed

    def export_data(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return deepcopy(self._load())

    def restore(self, profiles: dict[str, dict[str, Any]], *, mode: str = "merge") -> int:
        if mode not in ("merge", "replace"):
            raise ValueError("Modo de importação inválido.")
        if not isinstance(profiles, dict):
            raise ValueError("Perfis inválidos no backup.")
        if len(profiles) > 200:
            raise ValueError("O backup contém perfis demais (máximo 200).")
        prepared: dict[str, dict[str, Any]] = {}
        now = _now_iso()
        for raw_name, raw_profile in profiles.items():
            name = str(raw_name).strip()
            if not NAME_RE.match(name):
                raise ValueError(f"Nome de perfil inválido no backup: {str(raw_name)[:80]!r}")
            if not isinstance(raw_profile, dict):
                raise ValueError(f"Perfil inválido no backup: {name!r}")
            spec_valid: dict[str, Any] | None = None
            spec_raw = raw_profile.get("spec")
            if spec_raw is not None:
                try:
                    candidate = {**spec_raw, "name": name} if isinstance(spec_raw, dict) else spec_raw
                    spec_valid = ContainerSpec.model_validate(candidate).model_dump(mode="json")
                except Exception as exc:
                    raise ValueError(f"Perfil '{name}': configuração inválida no backup.") from exc
            applied_valid: dict[str, Any] | None = None
            applied_raw = raw_profile.get("applied_spec")
            if applied_raw is not None:
                try:
                    candidate = (
                        {**applied_raw, "name": name}
                        if isinstance(applied_raw, dict)
                        else applied_raw
                    )
                    applied_valid = ContainerSpec.model_validate(candidate).model_dump(mode="json")
                except Exception as exc:
                    raise ValueError(f"Perfil '{name}': configuração aplicada inválida no backup.") from exc
            terminal_valid: dict[str, Any] | None = None
            terminal_raw = raw_profile.get("terminal")
            if terminal_raw is not None:
                try:
                    terminal_valid = TerminalConfig.model_validate(terminal_raw).model_dump(mode="json")
                except Exception as exc:
                    raise ValueError(f"Perfil '{name}': terminal inválido no backup.") from exc
            prepared[name] = {
                "name": name,
                "spec": spec_valid,
                "applied_spec": applied_valid,
                "terminal": terminal_valid,
                "managed": bool(raw_profile.get("managed", False)),
                "created_at": str(raw_profile.get("created_at") or now)[:64],
                "updated_at": now,
                "applied_at": str(raw_profile.get("applied_at") or "")[:64] or None,
            }
        with self._lock:
            current = {} if mode == "replace" else self._load()
            current.update(prepared)
            self._save(current)
        return len(prepared)

    @staticmethod
    def canonical_json(data: Any) -> str:
        return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))

    def has_pending_changes(self, name: str, profile: dict[str, Any] | None = None) -> bool:
        profile = profile if profile is not None else self.get(name)
        if not profile or not profile.get("spec"):
            return False
        applied = profile.get("applied_spec")
        if applied is None:
            return True
        return self.canonical_json(profile["spec"]) != self.canonical_json(applied)

    def resolved_terminal(
        self, name: str, settings: AppSettings, profile: dict[str, Any] | None = None
    ) -> tuple[TerminalConfig, bool]:
        profile = profile if profile is not None else self.get(name)
        if profile and isinstance(profile.get("terminal"), dict):
            try:
                return TerminalConfig.model_validate(profile["terminal"]), True
            except Exception as exc:
                logger.warning(
                    "Terminal inválido no perfil %s; usando configuração padrão (%s).",
                    name,
                    type(exc).__name__,
                )
        try:
            return (
                TerminalConfig(
                    shell=settings.default_shell,
                    init_commands=list(settings.default_terminal_commands),
                    run_init=settings.default_run_init,
                ),
                False,
            )
        except Exception as exc:
            logger.warning(
                "Configuração padrão de terminal inválida; usando fallback seguro (%s).",
                type(exc).__name__,
            )
            try:
                return (
                    TerminalConfig(
                        shell="",
                        init_commands=[],
                        run_init=bool(getattr(settings, "default_run_init", True)),
                    ),
                    False,
                )
            except Exception:
                return TerminalConfig(), False

    def summary(self, name: str, profile: dict[str, Any] | None = None) -> dict[str, Any]:
        profile = profile if profile is not None else self.get(name)
        if not profile:
            return {
                "has_profile": False,
                "managed": False,
                "terminal_commands": 0,
                "has_pending_changes": False,
            }
        terminal = profile.get("terminal") or {}
        return {
            "has_profile": True,
            "managed": bool(profile.get("managed")),
            "terminal_commands": len(terminal.get("init_commands") or []),
            "has_pending_changes": self.has_pending_changes(name, profile),
        }


def default_settings() -> AppSettings:
    return AppSettings()
