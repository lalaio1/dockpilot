from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from ..docker_client import _ensure_ref
from ..image_catalog import CATEGORY_IDS, catalog_payload
from ..models import (
    ImageBuildPayload,
    ImagePullPayload,
    ImageRemovePayload,
    ImageRunPayload,
    ImageTagPayload,
)
from ..runtime import docker

router = APIRouter(prefix="/api/images", tags=["imagens"])


class PrunePayload(BaseModel):
    all: bool = False


@router.get("")
def list_images() -> list[dict[str, Any]]:
    return docker.list_images()


@router.get("/store")
def image_store(
    category: str = Query(
        default="",
        max_length=32,
        description="Filtra por sistema operacional: windows, linux ou outros.",
    ),
    q: str = Query(
        default="",
        max_length=120,
        description="Busca por nome, descrição, referência ou tag.",
    ),
) -> dict[str, Any]:
    selected = category.strip().lower()
    if selected and selected not in CATEGORY_IDS:
        raise HTTPException(
            status_code=422,
            detail="Categoria inválida. Use 'windows', 'linux' ou 'outros'.",
        )
    return catalog_payload(category=selected or None, query=q)


@router.get("/inspect")
def inspect_image(reference: str = Query(..., min_length=1)) -> dict[str, Any]:
    return docker.inspect_image(reference)


@router.post("/pull")
def pull_image(payload: ImagePullPayload) -> dict[str, Any]:
    return docker.pull_image(payload.reference, platform=payload.platform)


@router.post("/run")
def run_image_command(payload: ImageRunPayload) -> dict[str, Any]:
    return docker.run_ephemeral(
        payload.image, payload.command, shell=payload.shell, timeout=payload.timeout
    )


@router.post("/remove")
def remove_image(payload: ImageRemovePayload, reference: str = Query(..., min_length=1)) -> dict[str, Any]:
    ref = _ensure_ref(reference)
    output = docker.remove_image(ref, force=payload.force)
    return {"ok": True, "message": f"Imagem '{ref}' removida.", "output": output}


@router.post("/prune")
def prune_images(payload: PrunePayload) -> dict[str, Any]:
    output = docker.prune_images(all_images=payload.all)
    return {
        "ok": True,
        "message": "Imagens sem uso removidas." if not payload.all else "Imagens sem uso (incluindo com tag) removidas.",
        "output": output,
    }


@router.post("/tag")
def tag_image(payload: ImageTagPayload) -> dict[str, Any]:
    output = docker.tag_image(payload.source, payload.target)
    return {"ok": True, "message": f"Imagem marcada como '{payload.target}'.", "output": output}


@router.post("/build")
def build_image(payload: ImageBuildPayload) -> dict[str, Any]:
    return docker.build_image(
        payload.tag,
        payload.context,
        dockerfile=payload.dockerfile,
        build_args=payload.build_args,
        no_cache=payload.no_cache,
        platform=payload.platform,
    )
