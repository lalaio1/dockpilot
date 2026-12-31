from __future__ import annotations

import logging
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator, model_validator
from starlette.concurrency import run_in_threadpool

from .. import container_files as cf
from ..docker_client import DockerError
from .containers import _container_lock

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


class CreateEntryPayload(BaseModel):
    path: str = Field(min_length=1)
    type: Literal["file", "dir"] = "file"
    content: str = ""

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("Caminho inválido.")
        try:
            normalized = cf._normalize_mutation_path(
                value, allow_root=False, label="Caminho"
            )
            cf.validate_filename(cf.basename(normalized))
            return normalized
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

    @model_validator(mode="after")
    def _validate_directory_content(self) -> "CreateEntryPayload":
        if self.type == "dir" and self.content:
            raise ValueError("Um diretório não pode ser criado com conteúdo.")
        return self


class RenameEntryPayload(BaseModel):
    path: str = Field(min_length=1)
    new_name: str = Field(min_length=1)

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("Caminho inválido.")
        try:
            return cf._normalize_mutation_path(
                value, allow_root=False, label="Caminho"
            )
        except DockerError as exc:
            raise ValueError(exc.message) from exc

    @field_validator("new_name")
    @classmethod
    def _validate_new_name(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("Nome de arquivo inválido.")
        try:
            return cf.validate_filename(value)
        except DockerError as exc:
            raise ValueError(exc.message) from exc


def _validate_mutation_paths(value: list[str]) -> list[str]:
    if not isinstance(value, list):
        raise ValueError("Lista de caminhos inválida.")
    normalized: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise ValueError("Cada caminho deve ser um texto.")
        try:
            norm = cf._normalize_mutation_path(
                item, allow_root=False, label="Caminho"
            )
        except DockerError as exc:
            raise ValueError(exc.message) from exc
        if norm not in seen:
            seen.add(norm)
            normalized.append(norm)
    return normalized


class MoveEntriesPayload(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=cf.MAX_MUTATION_SELECTION)
    destination: str = Field(min_length=1)

    @field_validator("paths")
    @classmethod
    def _validate_paths(cls, value: list[str]) -> list[str]:
        return _validate_mutation_paths(value)

    @field_validator("destination")
    @classmethod
    def _validate_destination(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("Destino inválido.")
        try:
            return cf._normalize_mutation_path(
                value, allow_root=True, label="Destino"
            )
        except DockerError as exc:
            raise ValueError(exc.message) from exc


class DeleteEntriesPayload(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=cf.MAX_MUTATION_SELECTION)

    @field_validator("paths")
    @classmethod
    def _validate_paths(cls, value: list[str]) -> list[str]:
        return _validate_mutation_paths(value)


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
    with _container_lock(name):
        return cf.write_text_file(name, payload.path, payload.content)


@router.post("/{name}/files/create")
def create_entry(name: str, payload: CreateEntryPayload) -> dict:
    with _container_lock(name):
        return cf.create_entry(name, payload.path, payload.type, payload.content)


@router.post("/{name}/files/rename")
def rename_entry(name: str, payload: RenameEntryPayload) -> dict:
    with _container_lock(name):
        return cf.rename_entry(name, payload.path, payload.new_name)


@router.post("/{name}/files/move")
def move_entries(name: str, payload: MoveEntriesPayload) -> dict:
    with _container_lock(name):
        return cf.move_entries(name, payload.paths, payload.destination)


@router.post("/{name}/files/delete")
def delete_entries(name: str, payload: DeleteEntriesPayload) -> dict:
    with _container_lock(name):
        return cf.delete_entry(name, payload.paths)


@router.delete("/{name}/files")
def delete_entries_query(
    name: str,
    path: list[str] | None = Query(default=None),
    paths: list[str] | None = Query(default=None),
) -> dict:
    combined = [*(paths or []), *(path or [])]
    with _container_lock(name):
        return cf.delete_entry(name, combined)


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
    if not value or not value.isascii() or not value.isdigit():
        raise DockerError("Cabeçalho Content-Length inválido.", status_code=400)
    normalized = value.lstrip("0") or "0"
    limit_text = str(cf.MAX_UPLOAD_BYTES)
    if len(normalized) > len(limit_text) or (
        len(normalized) == len(limit_text) and normalized > limit_text
    ):
        raise DockerError(
            f"Arquivo grande demais para upload (limite de {cf._limit_label(cf.MAX_UPLOAD_BYTES)}).",
            status_code=413,
            hint="Envie um arquivo menor.",
        )
    size = int(normalized)

    with _container_lock(name):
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
