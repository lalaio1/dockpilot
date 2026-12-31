from __future__ import annotations

import json
import os
import re
import secrets
import stat
import subprocess
import tarfile
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import config
from . import platform_compat as plat
from .docker_client import _kill_process_group
from .docker_helpers import DockerError
from .models import (
    validate_build_context_git_ref,
    validate_build_context_git_url,
)

CONTEXT_ID_RE = re.compile(r"^ctx-[0-9a-f]{32}$")
CONTEXT_TTL = timedelta(hours=6)
STAGING_MAX_AGE_SECONDS = 3600

MAX_UPLOAD_BYTES = 64 * 1024 * 1024
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
MAX_ENTRIES = 5000
MAX_DEPTH = 32
MAX_DOCKERFILE_BYTES = 256 * 1024

GIT_BIN = "git"
GIT_TIMEOUT_SECONDS = 120
GIT_OUTPUT_LIMIT = 16 * 1024

_UPLOAD_CHUNK = 64 * 1024


def contexts_root() -> Path:
    raw = os.environ.get("DOCKPILOT_BUILD_CONTEXTS_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path(config.BUILD_CONTEXTS_DIR).expanduser()


def _normalize_dt(value: datetime | None = None) -> datetime:
    current = value or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return _normalize_dt(value).isoformat(timespec="seconds")


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _resolved_build_root() -> Path | None:
    raw = os.environ.get("DOCKPILOT_BUILD_ROOT", "").strip()
    if not raw:
        return None
    try:
        root = Path(raw).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise DockerError(
            "A raiz de builds configurada (DOCKPILOT_BUILD_ROOT) não existe.",
            status_code=500,
        ) from exc
    if not root.is_dir():
        raise DockerError(
            "A raiz de builds configurada (DOCKPILOT_BUILD_ROOT) não é um diretório.",
            status_code=500,
        )
    return root


def _check_build_root_for(path: Path) -> None:
    build_root = _resolved_build_root()
    if build_root is None:
        return
    try:
        candidate = path.expanduser().resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise DockerError(
            "Não foi possível validar a raiz de contextos de build.",
            status_code=500,
        ) from exc
    if not candidate.is_relative_to(build_root):
        raise DockerError(
            "A raiz de contextos de build está fora da raiz permitida para builds (DOCKPILOT_BUILD_ROOT).",
            status_code=500,
            hint="Defina DOCKPILOT_BUILD_CONTEXTS_DIR para um diretório dentro de DOCKPILOT_BUILD_ROOT.",
        )


def ensure_root() -> Path:
    root = contexts_root()
    _check_build_root_for(root)
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DockerError(
            "Não foi possível preparar o diretório de contextos de build.",
            status_code=500,
        ) from exc
    try:
        is_link = root.is_symlink()
    except OSError:
        is_link = True
    if is_link or not root.is_dir():
        raise DockerError(
            "O diretório de contextos de build é inválido.",
            status_code=500,
        )
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    return root


def _remove_path(path: Path) -> None:
    try:
        st = os.lstat(path)
    except OSError:
        return
    if stat.S_ISDIR(st.st_mode):
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
        try:
            with os.scandir(path) as entries:
                children = [Path(entry.path) for entry in entries]
        except OSError:
            children = []
        for child in children:
            _remove_path(child)
        try:
            os.rmdir(path)
        except OSError:
            pass
        return
    try:
        os.unlink(path)
    except OSError:
        pass


def _create_staging(prefix: str) -> Path:
    root = ensure_root()
    staging: Path | None = None
    try:
        staging = Path(tempfile.mkdtemp(prefix=prefix, dir=str(root)))
        os.chmod(staging, 0o700)
        context_dir = staging / "context"
        context_dir.mkdir(mode=0o755)
        os.chmod(context_dir, 0o755)
    except OSError as exc:
        if staging is not None:
            try:
                _remove_path(staging)
            except Exception:
                pass
        raise DockerError(
            "Não foi possível preparar a área temporária do contexto de build.",
            status_code=500,
        ) from exc
    return staging


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    fd: int | None = None
    tmp_name: str | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".meta-", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = None
            json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
        tmp_name = None
    except OSError as exc:
        raise DockerError(
            "Não foi possível salvar os metadados do contexto de build.",
            status_code=500,
        ) from exc
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def sanitize_label(value: Any, fallback: str = "upload") -> str:
    text = str(value or "")
    text = text.replace("\\", "/")
    text = text.rsplit("/", 1)[-1]
    text = "".join(ch for ch in text if ord(ch) >= 32 and ord(ch) != 127)
    text = " ".join(text.split())
    text = text.strip()
    if len(text) > 120:
        text = text[:120].rstrip()
    return text or fallback


def _read_meta_file(package: Path) -> dict[str, Any] | None:
    meta_path = package / "meta.json"
    try:
        st = os.lstat(meta_path)
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None
    if st.st_size > 64 * 1024:
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _expiry_of(package: Path, meta: dict[str, Any] | None) -> datetime | None:
    if meta:
        expires = _parse_iso(meta.get("expires_at"))
        if expires is not None:
            return expires
        created = _parse_iso(meta.get("created_at"))
        if created is not None:
            return created + CONTEXT_TTL
    try:
        mtime = datetime.fromtimestamp(os.lstat(package).st_mtime, tz=timezone.utc)
    except OSError:
        return None
    return mtime + CONTEXT_TTL


def _dockerfile_info(context_dir: Path) -> tuple[bool, str | None]:
    path = context_dir / "Dockerfile"
    try:
        st = os.lstat(path)
    except OSError:
        return False, None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return False, None
    if st.st_size > MAX_DOCKERFILE_BYTES:
        return True, None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return True, None
    try:
        with os.fdopen(fd, "rb") as handle:
            raw = handle.read(MAX_DOCKERFILE_BYTES + 1)
    except OSError:
        return True, None
    if len(raw) > MAX_DOCKERFILE_BYTES:
        return True, None
    try:
        return True, raw.decode("utf-8")
    except UnicodeDecodeError:
        return True, None


def _safe_int(value: Any, fallback: int = 0) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return fallback
    return number if number >= 0 else fallback


def _payload_from_meta(meta: dict[str, Any], context_dir: Path) -> dict[str, Any]:
    has_dockerfile, dockerfile_content = _dockerfile_info(context_dir)
    return {
        "context_id": str(meta.get("context_id") or ""),
        "source": str(meta.get("source") or ""),
        "label": str(meta.get("label") or ""),
        "files": _safe_int(meta.get("files")),
        "bytes": _safe_int(meta.get("bytes")),
        "created_at": str(meta.get("created_at") or ""),
        "expires_at": str(meta.get("expires_at") or ""),
        "has_dockerfile": has_dockerfile,
        "dockerfile_content": dockerfile_content,
    }


def _finalize_staging(
    staging: Path,
    *,
    source: str,
    label: str,
    files: int,
    bytes_total: int,
    now: datetime | None = None,
) -> dict[str, Any]:
    root = contexts_root()
    context_id = "ctx-" + secrets.token_hex(16)
    tries = 0
    while os.path.lexists(root / context_id):
        tries += 1
        if tries > 16:
            _remove_path(staging)
            raise DockerError(
                "Não foi possível gerar um identificador para o contexto de build.",
                status_code=500,
            )
        context_id = "ctx-" + secrets.token_hex(16)
    current = _normalize_dt(now)
    expires = current + CONTEXT_TTL
    context_dir = staging / "context"
    has_dockerfile, _ = _dockerfile_info(context_dir)
    meta = {
        "context_id": context_id,
        "source": source,
        "label": label,
        "files": int(files),
        "bytes": int(bytes_total),
        "created_at": _iso(current),
        "expires_at": _iso(expires),
        "has_dockerfile": bool(has_dockerfile),
    }
    try:
        _write_json_atomic(staging / "meta.json", meta)
        os.replace(staging, root / context_id)
    except DockerError:
        _remove_path(staging)
        raise
    except OSError as exc:
        _remove_path(staging)
        raise DockerError(
            "Não foi possível salvar o contexto de build.",
            status_code=500,
        ) from exc
    return _payload_from_meta(meta, root / context_id / "context")


def validate_context_id(context_id: Any) -> str:
    value = str(context_id or "").strip()
    if not CONTEXT_ID_RE.match(value):
        raise DockerError("Identificador de contexto inválido.", status_code=400)
    return value


def _load_context(context_id: Any, *, now: datetime | None = None) -> tuple[Path, dict[str, Any]]:
    safe_id = validate_context_id(context_id)
    root = contexts_root()
    _check_build_root_for(root)
    if not os.path.lexists(root):
        raise DockerError("Contexto de build não encontrado ou expirado.", status_code=404)
    if os.path.islink(root) or not root.is_dir():
        raise DockerError("Diretório de contextos de build inválido.", status_code=500)
    package = root / safe_id
    try:
        st = os.lstat(package)
    except OSError as exc:
        raise DockerError("Contexto de build não encontrado ou expirado.", status_code=404) from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise DockerError("Contexto de build não encontrado ou expirado.", status_code=404)
    meta = _read_meta_file(package)
    if meta is None or meta.get("context_id") not in (None, safe_id):
        raise DockerError("Contexto de build não encontrado ou expirado.", status_code=404)
    expires = _expiry_of(package, meta)
    if expires is not None and expires <= _normalize_dt(now):
        _remove_path(package)
        raise DockerError("Contexto de build não encontrado ou expirado.", status_code=404)
    context_dir = package / "context"
    try:
        ctx_st = os.lstat(context_dir)
    except OSError as exc:
        raise DockerError("Contexto de build não encontrado ou expirado.", status_code=404) from exc
    if stat.S_ISLNK(ctx_st.st_mode) or not stat.S_ISDIR(ctx_st.st_mode):
        raise DockerError("Contexto de build não encontrado ou expirado.", status_code=404)
    return package, meta


def get_context(context_id: Any, *, now: datetime | None = None) -> dict[str, Any]:
    package, meta = _load_context(context_id, now=now)
    return _payload_from_meta(meta, package / "context")


def delete_context(context_id: Any) -> dict[str, Any]:
    safe_id = validate_context_id(context_id)
    root = contexts_root()
    _check_build_root_for(root)
    try:
        root_is_link = os.path.islink(root)
        root_exists = os.path.lexists(root)
    except OSError as exc:
        raise DockerError("Diretório de contextos de build inválido.", status_code=500) from exc
    if root_is_link or (root_exists and not root.is_dir()):
        raise DockerError("Diretório de contextos de build inválido.", status_code=500)
    package = root / safe_id
    try:
        st = os.lstat(package)
    except OSError as exc:
        raise DockerError("Contexto de build não encontrado.", status_code=404) from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise DockerError("Contexto de build não encontrado.", status_code=404)
    _remove_path(package)
    if os.path.lexists(package):
        raise DockerError("Não foi possível descartar o contexto de build.", status_code=500)
    return {
        "ok": True,
        "context_id": safe_id,
        "message": "Contexto de build descartado.",
    }


def cleanup_expired(*, now: datetime | None = None) -> int:
    root = contexts_root()
    try:
        if not os.path.lexists(root) or os.path.islink(root) or not root.is_dir():
            return 0
        with os.scandir(root) as entries:
            items = list(entries)
    except OSError:
        return 0
    current = _normalize_dt(now)
    staging_cutoff = current - timedelta(seconds=STAGING_MAX_AGE_SECONDS)
    removed = 0
    for entry in items:
        name = entry.name
        path = Path(entry.path)
        try:
            st = os.lstat(path)
        except OSError:
            continue
        try:
            if CONTEXT_ID_RE.match(name) and stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode):
                meta = _read_meta_file(path)
                expires = _expiry_of(path, meta)
                if expires is not None and expires <= current:
                    _remove_path(path)
                    removed += 1
            elif name.startswith((".upload-", ".tmp-")):
                mtime = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
                if mtime <= staging_cutoff:
                    _remove_path(path)
                    removed += 1
        except OSError:
            continue
    return removed


def _parse_member_parts(name: str, *, is_dir: bool) -> list[str]:
    if "\x00" in name or "\\" in name:
        raise DockerError(
            "O arquivo de contexto contém caminhos inválidos.",
            status_code=400,
        )
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        raise DockerError(
            "O arquivo de contexto contém caminhos absolutos não permitidos.",
            status_code=400,
        )
    text = name
    while text.startswith("./"):
        text = text[2:]
    if is_dir:
        text = text.rstrip("/")
    if text in ("", "."):
        return []
    parts = text.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise DockerError(
            "O arquivo de contexto contém caminhos inválidos.",
            status_code=400,
        )
    if len(parts) > MAX_DEPTH:
        raise DockerError(
            "O contexto do build excede a profundidade máxima permitida.",
            status_code=413,
        )
    return parts


def _ensure_context_dir(base: Path, parts: list[str]) -> Path:
    current = base
    for part in parts:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            try:
                os.mkdir(current, 0o755)
                os.chmod(current, 0o755)
            except OSError as exc:
                raise DockerError(
                    "Não foi possível extrair o contexto de build.",
                    status_code=400,
                ) from exc
            continue
        except OSError as exc:
            raise DockerError(
                "Não foi possível extrair o contexto de build.",
                status_code=400,
            ) from exc
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise DockerError(
                "O contexto do build contém caminhos conflitantes.",
                status_code=400,
            )
    return current


def _write_member_file(
    dest: Path,
    source: Any,
    mode: int,
    *,
    remaining_total: int,
) -> int:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(dest, flags, mode)
    except FileExistsError as exc:
        raise DockerError(
            "O arquivo de contexto contém entradas duplicadas.",
            status_code=400,
        ) from exc
    except OSError as exc:
        raise DockerError(
            "Não foi possível extrair o contexto de build.",
            status_code=400,
        ) from exc
    written = 0
    try:
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            while True:
                try:
                    chunk = source.read(_UPLOAD_CHUNK)
                except (OSError, tarfile.TarError, EOFError) as exc:
                    raise DockerError(
                        "Arquivo de contexto inválido. Envie um arquivo .tar.gz válido.",
                        status_code=400,
                    ) from exc
                if not chunk:
                    break
                written += len(chunk)
                if written > MAX_FILE_BYTES:
                    raise DockerError(
                        "Arquivo grande demais no contexto (limite de 64 MiB por arquivo).",
                        status_code=413,
                    )
                if written > remaining_total:
                    raise DockerError(
                        "O contexto do build excede o limite total de 256 MiB.",
                        status_code=413,
                    )
                try:
                    handle.write(chunk)
                except OSError as exc:
                    raise DockerError(
                        "Não foi possível extrair o contexto de build.",
                        status_code=400,
                    ) from exc
        os.chmod(dest, mode)
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
    return written


def _extract_tar(tar_path: Path, context_dir: Path) -> tuple[int, int]:
    files = 0
    total = 0
    entries = 0
    seen: dict[str, str] = {}
    try:
        with tarfile.open(name=str(tar_path), mode="r|gz") as archive:
            for member in archive:
                entries += 1
                if entries > MAX_ENTRIES:
                    raise DockerError(
                        "O contexto do build excede o limite de 5.000 entradas.",
                        status_code=413,
                    )
                is_dir = member.isdir()
                if member.issym() or member.islnk():
                    raise DockerError(
                        "O arquivo de contexto contém links simbólicos ou físicos não permitidos.",
                        status_code=400,
                    )
                if member.ischr() or member.isblk() or member.isfifo() or member.isdev():
                    raise DockerError(
                        "O arquivo de contexto contém arquivos especiais não permitidos.",
                        status_code=400,
                    )
                if not (is_dir or member.isreg()):
                    raise DockerError(
                        "O arquivo de contexto contém tipos de entrada não permitidos.",
                        status_code=400,
                    )
                parts = _parse_member_parts(member.name, is_dir=is_dir)
                if not parts:
                    continue
                rel = "/".join(parts)
                if rel in seen:
                    raise DockerError(
                        f"O arquivo de contexto contém entradas duplicadas: {rel}.",
                        status_code=400,
                    )
                if any(existing.startswith(rel + "/") for existing in seen):
                    raise DockerError(
                        f"Colisão de arquivo e diretório no contexto: {rel}.",
                        status_code=400,
                    )
                for depth in range(1, len(parts)):
                    parent = "/".join(parts[:depth])
                    if seen.get(parent) == "file":
                        raise DockerError(
                            f"Colisão de arquivo e diretório no contexto: {parent}.",
                            status_code=400,
                        )
                if is_dir:
                    _ensure_context_dir(context_dir, parts)
                    seen[rel] = "dir"
                    continue
                declared = int(member.size or 0)
                if declared < 0 or declared > MAX_FILE_BYTES:
                    raise DockerError(
                        f"Arquivo grande demais no contexto (limite de 64 MiB por arquivo): {rel}.",
                        status_code=413,
                    )
                if total + declared > MAX_TOTAL_BYTES:
                    raise DockerError(
                        "O contexto do build excede o limite total de 256 MiB.",
                        status_code=413,
                    )
                parent = _ensure_context_dir(context_dir, parts[:-1])
                dest = parent / parts[-1]
                source = None
                try:
                    source = archive.extractfile(member)
                except (OSError, tarfile.TarError, EOFError) as exc:
                    raise DockerError(
                        "Arquivo de contexto inválido. Envie um arquivo .tar.gz válido.",
                        status_code=400,
                    ) from exc
                if source is None:
                    raise DockerError(
                        "Não foi possível ler um arquivo do contexto.",
                        status_code=400,
                    )
                mode_bits = int(member.mode or 0)
                mode = 0o755 if (mode_bits & 0o111) else 0o644
                written = _write_member_file(
                    dest,
                    source,
                    mode,
                    remaining_total=MAX_TOTAL_BYTES - total,
                )
                total += written
                files += 1
                seen[rel] = "file"
    except DockerError:
        raise
    except (tarfile.TarError, OSError, EOFError, ValueError) as exc:
        raise DockerError(
            "Arquivo de contexto inválido. Envie um arquivo .tar.gz válido.",
            status_code=400,
        ) from exc
    return files, total


def start_upload() -> dict[str, Any]:
    staging = _create_staging(".upload-")
    tar_path = staging / ".upload.tar.gz"
    fd: int | None = None
    handle: Any = None
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        fd = os.open(tar_path, flags, 0o600)
        handle = os.fdopen(fd, "wb")
        fd = None
        os.chmod(tar_path, 0o600)
    except OSError as exc:
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass
        elif fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        _remove_path(staging)
        raise DockerError(
            "Não foi possível preparar o upload do contexto de build.",
            status_code=500,
        ) from exc
    return {
        "staging": staging,
        "path": tar_path,
        "handle": handle,
        "closed": False,
    }


def write_upload_chunk(session: dict[str, Any], chunk: bytes) -> None:
    if not chunk:
        return
    handle = session.get("handle")
    if handle is None or session.get("closed"):
        raise DockerError("O upload do contexto foi encerrado.", status_code=400)
    try:
        handle.write(chunk)
    except OSError as exc:
        raise DockerError(
            "Não foi possível gravar o upload do contexto de build.",
            status_code=500,
        ) from exc


def abort_upload(session: dict[str, Any]) -> None:
    handle = session.get("handle")
    if handle is not None and not session.get("closed"):
        session["closed"] = True
        try:
            handle.close()
        except OSError:
            pass
    staging = session.get("staging")
    if staging is not None:
        _remove_path(Path(staging))


def finish_upload(session: dict[str, Any], filename: str = "") -> dict[str, Any]:
    staging = Path(session["staging"])
    tar_path = Path(session["path"])
    handle = session.get("handle")
    try:
        if handle is not None and not session.get("closed"):
            session["closed"] = True
            handle.flush()
            handle.close()
        label = sanitize_label(filename, "upload")
        files, total = _extract_tar(tar_path, staging / "context")
        try:
            os.unlink(tar_path)
        except OSError:
            pass
        return _finalize_staging(
            staging,
            source="upload",
            label=label,
            files=files,
            bytes_total=total,
        )
    except BaseException:
        abort_upload(session)
        raise


def _validate_context_tree(context_dir: Path) -> tuple[int, int]:
    files = 0
    total = 0
    entries = 0

    def walk(directory: Path, depth: int) -> None:
        nonlocal files, total, entries
        try:
            with os.scandir(directory) as scan:
                children = list(scan)
        except OSError as exc:
            raise DockerError(
                "Não foi possível inspecionar o contexto do build.",
                status_code=400,
            ) from exc
        for child in children:
            entries += 1
            if entries > MAX_ENTRIES:
                raise DockerError(
                    "O contexto do build excede o limite de 5.000 entradas.",
                    status_code=413,
                )
            if depth + 1 > MAX_DEPTH:
                raise DockerError(
                    "O contexto do build excede a profundidade máxima permitida.",
                    status_code=413,
                )
            path = Path(child.path)
            try:
                st = os.lstat(path)
            except OSError as exc:
                raise DockerError(
                    "Não foi possível inspecionar o contexto do build.",
                    status_code=400,
                ) from exc
            mode = st.st_mode
            if stat.S_ISLNK(mode):
                raise DockerError(
                    "O contexto do build contém links simbólicos não permitidos.",
                    status_code=400,
                )
            if stat.S_ISDIR(mode):
                walk(path, depth + 1)
                continue
            if not stat.S_ISREG(mode):
                raise DockerError(
                    "O contexto do build contém arquivos especiais não permitidos.",
                    status_code=400,
                )
            if st.st_nlink > 1:
                raise DockerError(
                    "O contexto do build contém links físicos não permitidos.",
                    status_code=400,
                )
            if st.st_size > MAX_FILE_BYTES:
                raise DockerError(
                    "Arquivo grande demais no contexto (limite de 64 MiB por arquivo).",
                    status_code=413,
                )
            total += int(st.st_size)
            if total > MAX_TOTAL_BYTES:
                raise DockerError(
                    "O contexto do build excede o limite total de 256 MiB.",
                    status_code=413,
                )
            files += 1

    walk(context_dir, 0)
    return files, total


def _read_limited_output(path: Path) -> str:
    try:
        with path.open("rb") as handle:
            data = handle.read(GIT_OUTPUT_LIMIT)
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace").strip()


def clone_git_context(
    url: Any,
    ref: Any = "",
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    try:
        safe_url = validate_build_context_git_url(url)
        safe_ref = validate_build_context_git_ref(ref)
    except ValueError as exc:
        raise DockerError(str(exc), status_code=400) from exc

    staging = _create_staging(".tmp-")
    context_dir = staging / "context"
    home_dir = staging / ".home"
    output_path = staging / ".git-output"
    try:
        os.mkdir(home_dir, 0o700)
        os.chmod(home_dir, 0o700)
        git_config = home_dir / ".gitconfig"
        git_config.write_text("", encoding="utf-8")
        os.chmod(git_config, 0o600)

        env = {
            key: value
            for key, value in config.sanitized_env().items()
            if not key.upper().startswith("GIT_")
        }
        env.update(
            {
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_ALLOW_PROTOCOL": "https:http",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": str(git_config),
                "HOME": str(home_dir),
                "XDG_CONFIG_HOME": str(home_dir),
            }
        )
        args = [GIT_BIN, "clone", "--depth", "1", "--single-branch", "--no-tags"]
        if safe_ref:
            args += ["--branch", safe_ref]
        args += ["--", safe_url, str(context_dir)]
        try:
            out_handle = output_path.open("wb")
        except OSError as exc:
            raise DockerError(
                "Não foi possível preparar a saída do Git.",
                status_code=500,
            ) from exc
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": out_handle,
            "stderr": subprocess.STDOUT,
            "env": env,
            "cwd": str(staging),
        }
        if plat.is_windows():
            popen_kwargs["creationflags"] = plat.creation_flags_no_window()
        else:
            popen_kwargs["start_new_session"] = True
        proc: subprocess.Popen[bytes] | None = None
        try:
            try:
                proc = subprocess.Popen(args, **popen_kwargs)
            except FileNotFoundError as exc:
                raise DockerError(
                    "Git não encontrado no servidor.",
                    status_code=500,
                    hint="Instale o git e garanta que ele esteja no PATH do DockPilot.",
                ) from exc
            except OSError as exc:
                raise DockerError(
                    "Não foi possível executar o Git.",
                    status_code=500,
                ) from exc
            finally:
                out_handle.close()
            timeout = float(GIT_TIMEOUT_SECONDS)
            try:
                returncode = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                _kill_process_group(proc)
                raise DockerError(
                    f"Tempo limite de {int(timeout)}s excedido ao clonar o repositório Git.",
                    status_code=504,
                    hint="Verifique a conectividade com o repositório ou tente novamente com um repositório menor.",
                ) from exc
            output = _read_limited_output(output_path)
            if returncode != 0:
                hint = output[-500:] if output else (
                    "Verifique a URL, a referência e se o repositório é acessível pelo servidor."
                )
                raise DockerError(
                    "Não foi possível clonar o repositório Git.",
                    status_code=400,
                    hint=hint,
                )
        finally:
            if proc is not None and proc.poll() is None:
                _kill_process_group(proc)

        try:
            ctx_st = os.lstat(context_dir)
        except OSError as exc:
            raise DockerError(
                "O repositório Git não produziu um contexto válido.",
                status_code=400,
            ) from exc
        if stat.S_ISLNK(ctx_st.st_mode) or not stat.S_ISDIR(ctx_st.st_mode):
            raise DockerError(
                "O repositório Git não produziu um contexto válido.",
                status_code=400,
            )
        _remove_path(context_dir / ".git")
        files, total = _validate_context_tree(context_dir)
        _remove_path(home_dir)
        try:
            os.unlink(output_path)
        except OSError:
            pass
        return _finalize_staging(
            staging,
            source="git",
            label=sanitize_label(safe_url, "git"),
            files=files,
            bytes_total=total,
            now=now,
        )
    except BaseException:
        _remove_path(staging)
        raise


def validate_relative_dockerfile(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise DockerError("Informe um caminho relativo de Dockerfile.", status_code=400)
    if (
        len(text) > 4096
        or "\x00" in text
        or "\\" in text
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in text)
    ):
        raise DockerError("Caminho do Dockerfile inválido.", status_code=400)
    while text.startswith("./"):
        text = text[2:]
    if not text or text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise DockerError(
            "O Dockerfile do contexto gerenciado deve usar um caminho relativo.",
            status_code=400,
        )
    parts = text.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise DockerError("Caminho do Dockerfile inválido.", status_code=400)
    if len(parts) > MAX_DEPTH:
        raise DockerError("Profundidade do caminho do Dockerfile excedida.", status_code=400)
    return "/".join(parts)


def _write_dockerfile(context_dir: Path, relative: str, content: str) -> None:
    parts = relative.split("/")
    parent = _ensure_context_dir(context_dir, parts[:-1])
    target = parent / parts[-1]
    try:
        existing = os.lstat(target)
    except FileNotFoundError:
        existing = None
    except OSError as exc:
        raise DockerError("Caminho do Dockerfile inválido.", status_code=400) from exc
    if existing is not None and (
        stat.S_ISLNK(existing.st_mode)
        or stat.S_ISDIR(existing.st_mode)
        or not stat.S_ISREG(existing.st_mode)
    ):
        raise DockerError("Caminho do Dockerfile inválido no contexto.", status_code=400)
    try:
        payload = str(content).encode("utf-8")
    except UnicodeEncodeError as exc:
        raise DockerError("Conteúdo do Dockerfile inválido.", status_code=400) from exc
    fd: int | None = None
    tmp_name: str | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".dockerfile-", dir=str(parent))
        with os.fdopen(fd, "wb") as handle:
            fd = None
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, target)
        tmp_name = None
    except OSError as exc:
        raise DockerError(
            "Não foi possível gravar o Dockerfile no contexto gerenciado.",
            status_code=500,
        ) from exc
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def save_dockerfile(context_id: Any, content: str, dockerfile: str = "Dockerfile") -> str:
    package, _ = _load_context(context_id)
    relative = validate_relative_dockerfile(dockerfile or "Dockerfile")
    _write_dockerfile(package / "context", relative, content)
    return relative


def prepare_managed_build(
    context_id: Any,
    *,
    dockerfile: str = "",
    dockerfile_content: str | None = None,
) -> tuple[str, str]:
    package, _meta = _load_context(context_id)
    context_dir = package / "context"
    try:
        resolved_context = context_dir.resolve(strict=True)
        resolved_root = contexts_root().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise DockerError("Contexto de build não encontrado ou expirado.", status_code=404) from exc
    if not resolved_context.is_relative_to(resolved_root) or resolved_context == resolved_root:
        raise DockerError("Contexto de build inválido.", status_code=400)
    _check_build_root_for(resolved_context)
    raw_dockerfile = str(dockerfile or "").strip()
    if dockerfile_content is not None:
        relative = validate_relative_dockerfile(raw_dockerfile or "Dockerfile")
        _write_dockerfile(context_dir, relative, dockerfile_content)
        effective = relative
    elif raw_dockerfile:
        effective = validate_relative_dockerfile(raw_dockerfile)
    else:
        effective = ""
    return str(resolved_context), effective
