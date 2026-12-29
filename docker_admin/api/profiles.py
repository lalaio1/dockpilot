from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ..docker_client import DockerError, _ensure_name
from ..models import ContainerSpec
from ..runtime import profiles, settings_store

router = APIRouter(prefix="/api/profiles", tags=["perfis"])


def _profile_name(name: str) -> str:
    try:
        return _ensure_name(name, "Nome do perfil")
    except DockerError as exc:
        raise DockerError("Nome de perfil inválido.", status_code=400) from exc


def _profile_spec(profile: dict[str, Any], name: str) -> dict[str, Any] | None:
    raw = profile.get("spec")
    if not isinstance(raw, dict):
        raw = profile.get("applied_spec")
    if not isinstance(raw, dict):
        return None
    try:
        return ContainerSpec.model_validate({**raw, "name": name}).model_dump(mode="json")
    except Exception:
        return None


@router.get("")
def list_profiles() -> list[dict[str, Any]]:
    settings = settings_store.load()
    items: list[dict[str, Any]] = []
    for name, profile in sorted(profiles.all().items()):
        if not isinstance(profile, dict):
            continue
        spec = _profile_spec(profile, name)
        terminal, explicit = profiles.resolved_terminal(name, settings, profile)
        items.append(
            {
                "name": name,
                "image": (spec or {}).get("image", ""),
                "managed": bool(profile.get("managed")),
                "has_spec": spec is not None,
                "has_pending_changes": profiles.has_pending_changes(name, profile),
                "terminal_commands": len(terminal.init_commands),
                "terminal_explicit": explicit,
                "updated_at": str(profile.get("updated_at") or ""),
            }
        )
    return items


@router.get("/{name}")
def get_profile(name: str) -> dict[str, Any]:
    name = _profile_name(name)
    profile = profiles.get(name)
    if not profile:
        raise DockerError(f"Perfil '{name}' não encontrado.", status_code=404)
    spec = _profile_spec(profile, name)
    if spec is None:
        raise DockerError(
            f"O perfil '{name}' não tem uma configuração de container salva.",
            status_code=404,
            hint="Este perfil guarda apenas comandos de terminal.",
        )
    terminal, explicit = profiles.resolved_terminal(name, settings_store.load(), profile)
    return {
        "name": name,
        "spec": spec,
        "terminal": terminal.model_dump(mode="json"),
        "terminal_explicit": explicit,
        "has_pending_changes": profiles.has_pending_changes(name, profile),
        "stored_spec_used": True,
        "running": False,
        "state": "",
        "managed": bool(profile.get("managed")),
        "from_profile": True,
    }
