from __future__ import annotations

from .docker_client import DockerClient
from .store import ProfileStore, SettingsStore

docker = DockerClient()
settings_store = SettingsStore()
profiles = ProfileStore()
