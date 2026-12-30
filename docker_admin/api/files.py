from __future__ import annotations

import logging
from urllib.parse import quote

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool

from .. import container_files as cf
from ..docker_client import DockerError

router = APIRouter(prefix="/api/containers", tags=["container-files"])
logger = logging.getLogger("dockpilot.files")


class FileContentPayload(BaseModel):
    path: str = Field(min_length=1)
    content: str

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("Caminho inválido.")
        try:
            return cf.normalize_container_path(value, allow_root=False, label="Caminho")
        except DockerError as exc:
            raise ValueError(exc.message) from exc

    @field_validator("content")
    @classmethod
    def _validate_content(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("Conteúdo inválido.")
        if "\x00" in value:
            raise ValueError("O conteúdo contém caracteres inválidos (byte nulo).")
        return value


class ArchivePayload(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=cf.MAX_ARCHIVE_SELECTION)

    @field_validator("paths")
    @classmethod
    def _validate_paths(cls, value: list[str]) -> list[str]:
        if not isinstance(value, list):
            raise ValueError("Lista de caminhos inválida.")
        normalized: list[str] = []
        seen: set[str] = set()
        for item in value:
            if not isinstance(item, str):
                raise ValueError("Cada caminho deve ser um texto.")
            try:
                norm = cf.normalize_container_path(item, allow_root=True, label="Caminho")
            except DockerError as exc:
                raise ValueError(exc.message) from exc
            if norm not in seen:
                seen.add(norm)
                normalized.append(norm)
        return normalized


def _content_disposition(filename: str) -> str:
    fallback = "".join(
        ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in filename
    )
    fallback = (fallback[:120] or "arquivo").strip() or "arquivo"
    encoded = quote(filename, safe="")
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"


@router.get("/{name}/files")
def list_files(name: str, path: str = Query(default="/")) -> dict:
    return cf.list_directory(name, path)


@router.get("/{name}/files/preview")
def preview_file(name: str, path: str = Query(...)) -> dict:
    return cf.preview_file(name, path)


@router.put("/{name}/files/content")
def save_file_content(name: str, payload: FileContentPayload) -> dict:
    return cf.write_text_file(name, payload.path, payload.content)


@router.get("/{name}/files/download")
def download_file(name: str, path: str = Query(...)) -> StreamingResponse:
    info = cf.download_info(name, path)
    stream = cf.open_download_stream(name, info["path"])
    headers = {
        "Content-Disposition": _content_disposition(info["filename"]),
        "Content-Length": str(info["size"]),
        "X-DockPilot-Filename": quote(info["filename"], safe=""),
        "X-DockPilot-Size": str(info["size"]),
    }
    return StreamingResponse(
        cf.iter_download_chunks(stream, max_bytes=info["size"], name=name),
        media_type="application/octet-stream",
        headers=headers,
    )


@router.post("/{name}/files/archive")
def download_archive(name: str, payload: ArchivePayload) -> StreamingResponse:
    plan = cf.build_archive_plan(name, payload.paths)
    headers = {
        "Content-Disposition": _content_disposition(plan.filename),
        "X-DockPilot-Archive-Entries": str(len(plan.entries)),
        "X-DockPilot-Archive-Files": str(plan.files),
        "X-DockPilot-Archive-Bytes": str(plan.total_bytes),
        "X-DockPilot-Skipped-Symlinks": str(plan.skipped_symlinks),
        "X-DockPilot-Skipped-Other": str(plan.skipped_other),
        "X-DockPilot-Skipped-Unreadable": str(plan.skipped_unreadable),
    }
    return StreamingResponse(
        cf.iter_archive_gz(plan),
        media_type="application/gzip",
        headers=headers,
    )


@router.post("/{name}/files/upload")
async def upload_file(
    request: Request,
    name: str,
    path: str = Query(default="/"),
    filename: str = Query(...),
    overwrite: bool = Query(default=False),
) -> dict:
    raw_length = request.headers.get("content-length")
    if raw_length is None or not raw_length.strip():
        raise DockerError(
            "Tamanho do arquivo não informado.",
            status_code=411,
            hint="Envie o arquivo com o cabeçalho Content-Length.",
        )
    value = raw_length.strip()
    if not value.isdigit():
        raise DockerError("Cabeçalho Content-Length inválido.", status_code=400)
    size = int(value)
    if size > cf.MAX_UPLOAD_BYTES:
        raise DockerError(
            f"Arquivo grande demais para upload (limite de {cf._limit_label(cf.MAX_UPLOAD_BYTES)}).",
            status_code=413,
            hint="Envie um arquivo menor.",
        )

    session = await run_in_threadpool(
        cf.start_upload, name, path, filename, overwrite, size
    )
    received = 0
    try:
        async for chunk in request.stream():
            if not chunk:
                continue
            received += len(chunk)
            if received > size:
                raise DockerError(
                    "O corpo enviado excede o tamanho declarado.", status_code=400
                )
            try:
                await run_in_threadpool(session.write, chunk)
            except (BrokenPipeError, OSError):
                session.close_stdin()
                result = await run_in_threadpool(session.finish, 10.0)
                if result.returncode != 0:
                    cf._raise_exec_error(result)
                raise DockerError(
                    "Não foi possível enviar o arquivo para o container.",
                    status_code=400,
                )
        if received != size:
            raise DockerError(
                "O upload ficou incompleto. Tente novamente.", status_code=400
            )
        await run_in_threadpool(session.close_stdin)
        return await run_in_threadpool(cf.complete_upload, session)
    except DockerError:
        await run_in_threadpool(session.abort)
        raise
    except Exception as exc:
        await run_in_threadpool(session.abort)
        raise DockerError(
            "O upload foi interrompido. Tente novamente.", status_code=400
        ) from exc
    except BaseException:
        await run_in_threadpool(session.abort)
        raise
