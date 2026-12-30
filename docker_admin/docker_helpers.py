from __future__ import annotations

import json
import os
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from . import platform_compat as plat
from .models import NAME_RE, validate_image_ref, validate_platform

MAX_OUTPUT = 200_000
MAX_LOG_OUTPUT = 400_000
MAX_COMMAND_LENGTH = 20_000
MAX_HEAVY_OPERATIONS = 4
MAX_EPHEMERAL_TIMEOUT = 300
_TRUNC_MARKER = "\n\n... [saída truncada] ...\n\n"
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_PROGRESS_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\r")


def _debug_errors_enabled() -> bool:
    raw = os.environ.get("DOCKPILOT_DEBUG_ERRORS", "").strip().lower()
    return raw in ("1", "true", "yes", "on")


class DockerError(Exception):

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 400,
        hint: str = "",
        details: str = "",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.hint = hint
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"detail": self.message}
        if self.hint:
            payload["hint"] = self.hint
        if self.details and _debug_errors_enabled():
            payload["docker_error"] = self.details[:2000]
        return payload


class _BoundedBuffer:

    def __init__(self, limit: int = MAX_OUTPUT, keep: str = "both") -> None:
        self.limit = max(1, int(limit))
        self.keep = keep if keep in ("both", "head", "tail") else "both"
        self._head = bytearray()
        self._tail = bytearray()
        self.total = 0
        self.truncated = False

    def feed(self, data: bytes) -> None:
        if not data:
            return
        self.total += len(data)
        if self.keep == "head":
            if len(self._head) + len(data) <= self.limit:
                self._head.extend(data)
            else:
                room = self.limit - len(self._head)
                if room > 0:
                    self._head.extend(data[:room])
                self.truncated = True
            return
        if self.keep == "tail":
            self._tail.extend(data)
            if len(self._tail) > self.limit:
                del self._tail[: len(self._tail) - self.limit]
                self.truncated = True
            return
        half = self.limit // 2
        tail_limit = self.limit - half
        room = half - len(self._head)
        if room > 0:
            self._head.extend(data[:room])
            data = data[room:]
        if data:
            self._tail.extend(data)
            if len(self._tail) > tail_limit:
                del self._tail[: len(self._tail) - tail_limit]
                self.truncated = True

    def text(self) -> str:
        if self.keep == "head":
            raw = bytes(self._head)
        elif self.keep == "tail":
            raw = bytes(self._tail)
        else:
            raw = bytes(self._head)
            if self.truncated:
                raw += _TRUNC_MARKER.encode("utf-8")
            raw += bytes(self._tail)
        return raw.decode("utf-8", errors="replace")


@dataclass
class RunResult:
    returncode: int
    stdout: str
    stderr: str
    stdout_truncated: bool = False
    stderr_truncated: bool = False


class _HeavyLimiter:

    def __init__(self, capacity: int = MAX_HEAVY_OPERATIONS) -> None:
        self.capacity = max(1, int(capacity))
        self._sem = threading.BoundedSemaphore(self.capacity)
        self._local = threading.local()

    @contextmanager
    def slot(self):
        depth = int(getattr(self._local, "depth", 0) or 0)
        if depth > 0:
            self._local.depth = depth + 1
            try:
                yield
            finally:
                self._local.depth = depth
            return
        if not self._sem.acquire(blocking=False):
            raise DockerError(
                "O DockPilot está ocupado com outras operações pesadas no Docker.",
                status_code=429,
                hint="Aguarde a conclusão de builds, pulls ou criações em andamento e tente novamente.",
            )
        self._local.depth = 1
        try:
            yield
        finally:
            self._local.depth = 0
            self._sem.release()


def _ensure_name(value: str, label: str = "Nome") -> str:
    text = (value or "").strip()
    if not NAME_RE.match(text):
        raise DockerError(f"{label} inválido.", status_code=400)
    return text


def _ensure_ref(value: str, label: str = "Imagem") -> str:
    try:
        return validate_image_ref(value)
    except ValueError as exc:
        raise DockerError(f"{label} inválida: {exc}", status_code=400) from exc


def _ensure_platform(value: str) -> str:
    try:
        return validate_platform(value)
    except ValueError as exc:
        raise DockerError(str(exc), status_code=400) from exc


def _ensure_command(command: str, *, allow_newlines: bool = False) -> str:
    text = str(command if command is not None else "")
    if not text.strip():
        raise DockerError("Informe um comando.", status_code=400)
    if len(text) > MAX_COMMAND_LENGTH:
        raise DockerError("Comando muito longo.", status_code=400)
    if "\x00" in text:
        raise DockerError("Comando inválido.", status_code=400)
    if not allow_newlines and ("\n" in text or "\r" in text):
        raise DockerError("Comando inválido (quebras de linha não permitidas).", status_code=400)
    return text


def _json_lines(text: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            items.append(obj)
    return items


def _labels_to_dict(raw: Any) -> dict[str, str]:
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    result: dict[str, str] = {}
    for part in str(raw or "").split(","):
        if "=" in part:
            key, value = part.split("=", 1)
            if key:
                result[key] = value
    return result


def _truncate(text: str, limit: int = MAX_OUTPUT, *, keep: str = "both") -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    if keep == "tail":
        return text[-limit:], True
    if keep == "head":
        return text[:limit], True
    half = limit // 2
    return text[:half] + _TRUNC_MARKER + text[-half:], True


def _clean_progress(text: str) -> str:
    cleaned = _PROGRESS_RE.sub("", text or "")
    lines = [line.rstrip() for line in cleaned.split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def _translate_error(raw: str, returncode: int) -> DockerError:
    raw = (raw or "").strip()
    low = raw.lower()
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    summary = lines[-1] if lines else f"Docker retornou código {returncode}."
    if len(summary) > 400:
        summary = summary[:397] + "..."

    def err(message: str, code: int, hint: str = "") -> DockerError:
        return DockerError(message, status_code=code, hint=hint, details=raw)

    if (
        "cannot connect to the docker daemon" in low
        or "failed to connect to the docker api" in low
        or "is the docker daemon running" in low
        or "error during connect" in low
        or "open //./pipe/docker" in low
    ):
        return err(
            "Não foi possível conectar ao daemon do Docker.",
            503,
            plat.docker_daemon_hint(),
        )
    if "permission denied" in low or "access is denied" in low:
        return err(
            "Permissão negada ao acessar o Docker.",
            403,
            plat.docker_permission_hint(),
        )
    if "no such container" in low or "no such object" in low:
        return err("Container não encontrado.", 404)
    if "no such image" in low:
        return err("Imagem não encontrada.", 404)
    if "no such volume" in low:
        return err("Volume não encontrado.", 404)
    if "no such network" in low or ("network" in low and "not found" in low):
        return err("Rede não encontrada.", 404)
    if "port is already allocated" in low or "address already in use" in low or "ports are not available" in low:
        return err(f"Conflito de porta: {summary}", 409, "Algum processo ou container já está usando essa porta no host.")
    if "is already in use" in low or "already exists" in low or "conflict" in low:
        return err(summary, 409)
    if "is not running" in low:
        return err("O container não está em execução.", 409)
    if "is not paused" in low or "is not stopped" in low:
        return err(summary, 409)
    if "invalid reference format" in low or "invalid repository name" in low:
        return err(f"Referência inválida: {summary}", 400)
    if "unable to find user" in low or "no matching entries in passwd file" in low:
        return err(f"Usuário inválido no container: {summary}", 400)
    if "unknown or bad format" in low or ("invalid" in low and "duration" in low):
        return err(f"Valor inválido: {summary}", 400)
    if "unrecognized" in low or "unknown flag" in low or "unknown shorthand flag" in low:
        return err(f"Opção inválida: {summary}", 400)
    if ("docker" in low and "not found" in low and "executable file" in low) or (
        "'docker'" in low and ("not recognized" in low or "não é reconhecido" in low)
    ):
        hint = plat.docker_not_found_hint() if plat.is_windows() else ""
        return err("Docker CLI não encontrado no PATH.", 503, hint)
    return err(f"Falha na operação do Docker: {summary}", 400)


_SIZE_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Z]*)\s*$")
_SIZE_UNITS = {
    "": 1,
    "b": 1,
    "k": 1000,
    "kb": 1000,
    "m": 1000**2,
    "mb": 1000**2,
    "g": 1000**3,
    "gb": 1000**3,
    "t": 1000**4,
    "tb": 1000**4,
    "p": 1000**5,
    "pb": 1000**5,
    "ki": 1024,
    "kib": 1024,
    "mi": 1024**2,
    "mib": 1024**2,
    "gi": 1024**3,
    "gib": 1024**3,
    "ti": 1024**4,
    "tib": 1024**4,
    "pi": 1024**5,
    "pib": 1024**5,
}


def _parse_size(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(value))
    text = str(value or "").strip()
    if not text:
        return 0
    match = _SIZE_RE.match(text)
    if not match:
        return 0
    try:
        number = float(match.group(1))
    except ValueError:
        return 0
    unit = (match.group(2) or "").lower()
    multiplier = _SIZE_UNITS.get(unit)
    if multiplier is None:
        return 0
    return max(0, int(number * multiplier))


def _parse_percent(value: Any) -> float:
    text = str(value or "").strip().rstrip("%").strip()
    try:
        number = float(text)
    except (TypeError, ValueError):
        return 0.0
    if number != number or number in (float("inf"), float("-inf")):
        return 0.0
    return max(0.0, round(number, 2))


def _parse_io_pair(value: Any) -> tuple[int, int]:
    text = str(value or "")
    if "/" in text:
        left, right = text.split("/", 1)
    else:
        left, right = text, ""
    return _parse_size(left), _parse_size(right)


def _to_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
