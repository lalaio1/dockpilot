from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "DockPilot"

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
TEMPLATES_DIR = BASE_DIR / "templates"


def _read_app_version() -> str:
    """Lê a versão da raiz do projeto (fonte única de verdade)."""
    try:
        value = (BASE_DIR / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        value = ""
    return value or "0.0.0"


APP_VERSION = _read_app_version()

DATA_DIR = Path(os.environ.get("DOCKPILOT_DATA_DIR", str(BASE_DIR / "data"))).expanduser()
PROFILES_FILE = DATA_DIR / "profiles.json"
SETTINGS_FILE = DATA_DIR / "settings.json"
AUDIT_FILE = DATA_DIR / "audit.jsonl"
BUILD_CONTEXTS_DIR = Path(
    os.environ.get("DOCKPILOT_BUILD_CONTEXTS_DIR", str(DATA_DIR / "build-contexts"))
).expanduser()

DOCKER_BIN = os.environ.get("DOCKPILOT_DOCKER_BIN", "docker")


def ensure_data_dir() -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DATA_DIR


def sanitized_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("DOCKPILOT_AUTH")
    }
    if extra:
        env.update(extra)
    return env
