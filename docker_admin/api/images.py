from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from .. import build_contexts
from ..docker_client import DockerError, _build_args, _ensure_ref, _pull_args
from ..image_catalog import CATEGORY_IDS, catalog_payload
from ..models import (
    BuildContextGitPayload,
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


def _context_upload_size(request: Request) -> int:
    raw_length = request.headers.get("content-length")
    if raw_length is None or not raw_length.strip():
        raise DockerError(
            "Tamanho do contexto não informado.",
            status_code=411,
            hint="Envie o arquivo .tar.gz com o cabeçalho Content-Length.",
        )
    value = raw_length.strip()
    if not value or not value.isascii() or not value.isdigit():
        raise DockerError("Cabeçalho Content-Length inválido.", status_code=400)
    normalized = value.lstrip("0") or "0"
    limit_text = str(build_contexts.MAX_UPLOAD_BYTES)
    if len(normalized) > len(limit_text) or (
        len(normalized) == len(limit_text) and normalized > limit_text
    ):
        limit_mib = build_contexts.MAX_UPLOAD_BYTES // (1024 * 1024)
        raise DockerError(
            f"Arquivo de contexto grande demais para upload (limite de {limit_mib} MiB).",
            status_code=413,
            hint="Envie um arquivo .tar.gz menor.",
        )
    return int(normalized)


@router.post("/contexts/upload")
async def upload_build_context(
    request: Request,
    filename: str = Query(default=""),
) -> dict[str, Any]:
    size = _context_upload_size(request)
    session = await run_in_threadpool(build_contexts.start_upload)
    try:
        received = 0
        async for chunk in request.stream():
            if not chunk:
                continue
            received += len(chunk)
            if received > size:
                raise DockerError(
                    "O corpo enviado excede o tamanho declarado.",
                    status_code=400,
                )
            await run_in_threadpool(build_contexts.write_upload_chunk, session, chunk)
        if received != size:
            raise DockerError(
                "O upload do contexto ficou incompleto. Tente novamente.",
                status_code=400,
            )
        return await run_in_threadpool(build_contexts.finish_upload, session, filename)
    except BaseException:
        await run_in_threadpool(build_contexts.abort_upload, session)
        raise


@router.post("/contexts/git")
def create_git_build_context(payload: BuildContextGitPayload) -> dict[str, Any]:
    return build_contexts.clone_git_context(payload.url, payload.ref)


@router.delete("/contexts/{context_id}")
def delete_build_context(context_id: str) -> dict[str, Any]:
    return build_contexts.delete_context(context_id)


def _prepare_build_target(payload: ImageBuildPayload) -> tuple[str, str]:
    if payload.context_id:
        return build_contexts.prepare_managed_build(
            payload.context_id,
            dockerfile=payload.dockerfile,
            dockerfile_content=payload.dockerfile_content,
        )
    return payload.context, payload.dockerfile


@router.post("/build")
def build_image(payload: ImageBuildPayload) -> dict[str, Any]:
    context, dockerfile = _prepare_build_target(payload)
    return docker.build_image(
        payload.tag,
        context,
        dockerfile=dockerfile,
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
    context, dockerfile = await run_in_threadpool(_prepare_build_target, payload)
    args = _build_args(
        payload.tag,
        context,
        dockerfile=dockerfile,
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
