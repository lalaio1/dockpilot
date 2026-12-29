from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from ..docker_client import _ensure_name
from ..models import NetworkCreatePayload, VolumeCreatePayload
from ..runtime import docker

router = APIRouter(prefix="/api", tags=["recursos"])


@router.get("/volumes")
def list_volumes() -> list[dict[str, Any]]:
    return docker.list_volumes()


@router.post("/volumes", status_code=201)
def create_volume(payload: VolumeCreatePayload) -> dict[str, Any]:
    return docker.create_volume(payload)


@router.post("/volumes/prune")
def prune_volumes() -> dict[str, Any]:
    output = docker.prune_volumes()
    return {"ok": True, "message": "Volumes sem uso removidos.", "output": output}


@router.get("/volumes/{name}")
def inspect_volume(name: str) -> dict[str, Any]:
    name = _ensure_name(name, "Nome do volume")
    return docker.inspect_volume(name)


@router.delete("/volumes/{name}")
def delete_volume(name: str, force: bool = Query(default=False)) -> dict[str, Any]:
    name = _ensure_name(name, "Nome do volume")
    output = docker.remove_volume(name, force=force)
    return {"ok": True, "message": f"Volume '{name}' removido.", "output": output}


@router.get("/networks")
def list_networks() -> list[dict[str, Any]]:
    return docker.list_networks()


@router.post("/networks", status_code=201)
def create_network(payload: NetworkCreatePayload) -> dict[str, Any]:
    return docker.create_network(payload)


@router.post("/networks/prune")
def prune_networks() -> dict[str, Any]:
    output = docker.prune_networks()
    return {"ok": True, "message": "Redes sem uso removidas.", "output": output}


@router.get("/networks/{name}")
def inspect_network(name: str) -> dict[str, Any]:
    name = _ensure_name(name, "Nome da rede")
    return docker.inspect_network(name)


@router.delete("/networks/{name}")
def delete_network(name: str) -> dict[str, Any]:
    name = _ensure_name(name, "Nome da rede")
    output = docker.remove_network(name)
    return {"ok": True, "message": f"Rede '{name}' removida.", "output": output}
