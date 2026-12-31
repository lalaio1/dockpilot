from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from ..docker_client import DockerError, _build_args, _ensure_ref, _pull_args
from ..image_catalog import CATEGORY_IDS, catalog_payload
from ..models import (
    ImageBuildPayload,
    ImagePullPayload,
    ImageRemovePayload,
    ImageRunPayload,
    ImageTagPayload,
)
from ..runtime import docker
from .streams import _stream_command_progress, _streaming_response

router = APIRouter(prefix="/api/images", tags=["imagens"])


def _acquire_stream_slot():
    client = docker
    acquire = getattr(client, "acquire_heavy_slot", None) if client is not None else None
    release = getattr(client, "release_heavy_slot", None) if client is not None else None
    if not callable(acquire) or not callable(release):
        return lambda: None
    if not acquire():
        raise DockerError(
            "O DockPilot está ocupado com outras operações pesadas no Docker.",
            status_code=429,
            hint="Aguarde a conclusão de builds, pulls ou criações em andamento e tente novamente.",
        )
    released = False

    def _release() -> None:
        nonlocal released
        if not released:
            released = True
            release()

    return _release


async def _with_release(generator, release):
    try:
        async for chunk in generator:
            yield chunk
    finally:
        release()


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


@router.post("/pull/stream")
async def pull_image_stream(request: Request, payload: ImagePullPayload) -> StreamingResponse:
    args = _pull_args(payload.reference, platform=payload.platform)
    safe_reference = args[-1]
    release = _acquire_stream_slot()
    generator = _stream_command_progress(
        request,
        args,
        success_message=f"Imagem '{safe_reference}' baixada com sucesso.",
        output_limit=12_000,
        timeout=300.0,
    )
    return _streaming_response(
        _with_release(generator, release),
        background=BackgroundTask(release),
    )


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
        target=payload.target,
        labels=payload.labels,
        pull=payload.pull,
        network=payload.network,
        extra_hosts=payload.extra_hosts,
        cache_from=payload.cache_from,
        cache_to=payload.cache_to,
        no_cache_filter=payload.no_cache_filter,
    )


@router.post("/build/stream")
async def build_image_stream(request: Request, payload: ImageBuildPayload) -> StreamingResponse:
    args = _build_args(
        payload.tag,
        payload.context,
        dockerfile=payload.dockerfile,
        build_args=payload.build_args,
        no_cache=payload.no_cache,
        platform=payload.platform,
        target=payload.target,
        labels=payload.labels,
        pull=payload.pull,
        network=payload.network,
        extra_hosts=payload.extra_hosts,
        cache_from=payload.cache_from,
        cache_to=payload.cache_to,
        no_cache_filter=payload.no_cache_filter,
    )
    safe_tag = args[2]
    release = _acquire_stream_slot()
    generator = _stream_command_progress(
        request,
        args,
        success_message=f"Imagem '{safe_tag}' construída com sucesso.",
        output_limit=30_000,
        timeout=600.0,
    )
    return _streaming_response(
        _with_release(generator, release),
        background=BackgroundTask(release),
    )
