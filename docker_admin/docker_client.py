from __future__ import annotations

import json
import logging
import os
import re
import selectors
import shlex
import signal
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import config
from . import platform_compat as plat
from .models import (
    NAME_RE,
    ContainerSpec,
    NetworkCreatePayload,
    VolumeCreatePayload,
    validate_image_ref,
    validate_platform,
)
from .specs import build_create_args, extra_network_connections

logger = logging.getLogger("dockpilot.docker")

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


def _kill_process_group(proc: subprocess.Popen[bytes]) -> None:
    if plat.is_windows():
        try:
            plat.kill_process_tree(proc.pid)
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass


def _pump_windows_process(
    proc: subprocess.Popen[bytes],
    stdout_buf: _BoundedBuffer,
    stderr_buf: _BoundedBuffer,
    merge_stderr: bool,
    timeout_seconds: float,
) -> bool:
    lock = threading.Lock()
    streams: list[tuple[Any, _BoundedBuffer]] = []
    if proc.stdout is not None:
        streams.append((proc.stdout, stdout_buf))
    if not merge_stderr and proc.stderr is not None:
        streams.append((proc.stderr, stderr_buf))
    threads: list[threading.Thread] = []

    def pump(stream: Any, buf: _BoundedBuffer) -> None:
        read = getattr(stream, "read1", None) or stream.read
        try:
            while True:
                chunk = read(65536)
                if not chunk:
                    break
                with lock:
                    buf.feed(chunk)
        except (OSError, ValueError):
            pass

    for stream, buf in streams:
        thread = threading.Thread(
            target=pump,
            args=(stream, buf),
            daemon=True,
            name="dockpilot-docker-pipe",
        )
        thread.start()
        threads.append(thread)

    def join_threads(limit: float) -> None:
        deadline = time.monotonic() + limit
        for thread in threads:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))

    try:
        proc.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        _kill_process_group(proc)
        join_threads(0.5)
        return True

    join_threads(0.5)
    if any(thread.is_alive() for thread in threads):
        _kill_process_group(proc)
        join_threads(0.5)
    return False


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


class DockerClient:
    def __init__(self, binary: str | None = None, *, max_heavy_ops: int = MAX_HEAVY_OPERATIONS) -> None:
        self.binary = binary or config.DOCKER_BIN
        self._heavy = _HeavyLimiter(max_heavy_ops)
        self._stats_lock = threading.Lock()

    def _run(
        self,
        args: list[str],
        *,
        timeout: float = 30,
        check: bool = True,
        merge_stderr: bool = False,
        cwd: str | None = None,
        max_output: int = MAX_OUTPUT,
        keep: str = "both",
    ) -> RunResult:
        if not isinstance(args, (list, tuple)) or not all(isinstance(a, str) for a in args):
            raise DockerError("Argumentos inválidos para o Docker.", status_code=400)
        if any("\x00" in a for a in args):
            raise DockerError("Argumentos inválidos para o Docker.", status_code=400)
        try:
            timeout_seconds = max(0.1, float(timeout))
        except (TypeError, ValueError) as exc:
            raise DockerError("Tempo limite inválido.", status_code=400) from exc

        command = [self.binary, *args]
        popen_kwargs: dict[str, Any] = {}
        if plat.is_windows():
            popen_kwargs["creationflags"] = plat.creation_flags_no_window()
        else:
            popen_kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
                cwd=cwd,
                env=config.sanitized_env(),
                **popen_kwargs,
            )
        except FileNotFoundError as exc:
            raise DockerError(
                "Docker CLI não encontrado.",
                status_code=503,
                hint=plat.docker_not_found_hint(),
            ) from exc
        except PermissionError as exc:
            raise DockerError("Sem permissão para executar o Docker CLI.", status_code=403) from exc
        except ValueError as exc:
            raise DockerError("Argumentos inválidos para o Docker.", status_code=400) from exc
        except OSError as exc:
            logger.warning("Falha ao iniciar Docker CLI: %s", exc)
            raise DockerError(
                "Não foi possível executar o Docker CLI.",
                status_code=503,
                hint=(
                    "Verifique a instalação do Docker Desktop e a variável DOCKPILOT_DOCKER_BIN."
                    if plat.is_windows()
                    else "Verifique a instalação do Docker e a variável DOCKPILOT_DOCKER_BIN."
                ),
            ) from exc

        stdout_buf = _BoundedBuffer(max_output, keep)
        stderr_buf = _BoundedBuffer(max_output, keep)
        selector = None
        timed_out = False
        try:
            if plat.is_windows():
                if _pump_windows_process(
                    proc, stdout_buf, stderr_buf, merge_stderr, timeout_seconds
                ):
                    raise DockerError(
                        "Tempo limite excedido aguardando o Docker.",
                        status_code=504,
                        hint="A operação pode continuar em segundo plano no Docker. Tente novamente ou aumente o tempo limite.",
                    )
            else:
                selector = selectors.DefaultSelector()
                for stream, buf in ((proc.stdout, stdout_buf), (proc.stderr if not merge_stderr else None, stderr_buf)):
                    if stream is None:
                        continue
                    try:
                        fd = stream.fileno()
                        os.set_blocking(fd, False)
                        selector.register(fd, selectors.EVENT_READ, buf)
                    except (OSError, ValueError):
                        continue

                deadline = time.monotonic() + timeout_seconds
                exited_at: float | None = None
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    try:
                        events = selector.select(min(remaining, 0.2))
                    except OSError as exc:
                        logger.warning("Erro ao ler saída do Docker: %s", exc)
                        break
                    if events:
                        exited_at = None
                        for key, _ in events:
                            try:
                                chunk = os.read(key.fd, 65536)
                            except (BlockingIOError, InterruptedError):
                                continue
                            except OSError:
                                chunk = b""
                            if chunk:
                                key.data.feed(chunk)
                            else:
                                try:
                                    selector.unregister(key.fd)
                                except Exception:
                                    pass
                        continue
                    if proc.poll() is not None:
                        now = time.monotonic()
                        if exited_at is None:
                            exited_at = now
                        elif now - exited_at > 0.3:
                            break
                    else:
                        exited_at = None

                if not timed_out:
                    remaining = max(0.05, deadline - time.monotonic())
                    try:
                        proc.wait(timeout=remaining)
                    except subprocess.TimeoutExpired:
                        timed_out = True

                if timed_out:
                    _kill_process_group(proc)
                    drain_end = time.monotonic() + 0.2
                    while selector.get_map() and time.monotonic() < drain_end:
                        try:
                            events = selector.select(0.05)
                        except OSError:
                            break
                        if not events:
                            continue
                        for key, _ in events:
                            try:
                                chunk = os.read(key.fd, 65536)
                            except (BlockingIOError, InterruptedError):
                                continue
                            except OSError:
                                chunk = b""
                            if chunk:
                                key.data.feed(chunk)
                            else:
                                try:
                                    selector.unregister(key.fd)
                                except Exception:
                                    pass
                    raise DockerError(
                        "Tempo limite excedido aguardando o Docker.",
                        status_code=504,
                        hint="A operação pode continuar em segundo plano no Docker. Tente novamente ou aumente o tempo limite.",
                    )
        except DockerError:
            raise
        except OSError as exc:
            logger.warning("Erro ao executar Docker CLI: %s", exc)
            raise DockerError("Falha ao executar o Docker CLI.", status_code=503) from exc
        finally:
            if selector is not None:
                try:
                    selector.close()
                except Exception:
                    pass
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
            if proc.poll() is None:
                _kill_process_group(proc)
            else:
                try:
                    proc.wait(timeout=1)
                except Exception:
                    pass

        stdout_text = stdout_buf.text()
        stderr_text = "" if merge_stderr else stderr_buf.text()
        result = RunResult(
            returncode=int(proc.returncode if proc.returncode is not None else -1),
            stdout=stdout_text,
            stderr=stderr_text,
            stdout_truncated=stdout_buf.truncated,
            stderr_truncated=(False if merge_stderr else stderr_buf.truncated),
        )

        if check and result.returncode != 0:
            raw = stderr_text if not merge_stderr else stdout_text
            if not raw and stdout_text:
                raw = stdout_text
            err = _translate_error(raw, result.returncode)
            logger.warning(
                "Docker retornou código %s para %r: %s",
                result.returncode,
                args[:3],
                (raw or "").strip()[:2000],
            )
            raise err
        return result

    def ping(self) -> dict[str, Any]:
        proc = self._run(["version", "--format", "{{json .}}"], timeout=10)
        data = json.loads(proc.stdout or "{}")
        server = data.get("Server") or {}
        client = data.get("Client") or {}
        if not server.get("Version"):
            raise DockerError("Daemon do Docker indisponível.", status_code=503)
        return {
            "client_version": client.get("Version") or "",
            "server_version": server.get("Version") or "",
            "api_version": server.get("ApiVersion") or "",
            "os": server.get("Os") or "",
            "arch": server.get("Arch") or "",
        }

    def overview(self) -> dict[str, Any]:
        try:
            version = self.ping()
            info_raw = self._run(["info", "--format", "{{json .}}"], timeout=15).stdout
            info = json.loads(info_raw or "{}")
            df_proc = self._run(
                ["system", "df", "--format", "{{json .}}"], timeout=20, check=False
            )
            disk = []
            for item in _json_lines(df_proc.stdout if df_proc.returncode == 0 else ""):
                disk.append(
                    {
                        "type": item.get("Type") or "",
                        "total_count": _to_int(item.get("TotalCount")),
                        "active": _to_int(item.get("Active")),
                        "size": item.get("Size") or "0B",
                        "reclaimable": item.get("Reclaimable") or "0B",
                    }
                )
            return {
                "connected": True,
                "version": version,
                "info": {
                    "name": info.get("Name") or "",
                    "server_version": info.get("ServerVersion") or "",
                    "operating_system": info.get("OperatingSystem") or "",
                    "os_type": info.get("OSType") or "",
                    "architecture": info.get("Architecture") or "",
                    "kernel_version": info.get("KernelVersion") or "",
                    "cpus": info.get("NCPU") or 0,
                    "memory_total": info.get("MemTotal") or 0,
                    "driver": info.get("Driver") or "",
                    "docker_root_dir": info.get("DockerRootDir") or "",
                    "cgroup_version": info.get("CgroupVersion") or "",
                    "cgroup_driver": info.get("CgroupDriver") or "",
                    "default_runtime": info.get("DefaultRuntime") or "",
                    "live_restore_enabled": bool(info.get("LiveRestoreEnabled")),
                    "security_options": info.get("SecurityOptions") or [],
                    "warnings": info.get("Warnings") or [],
                    "containers": info.get("Containers") or 0,
                    "containers_running": info.get("ContainersRunning") or 0,
                    "containers_paused": info.get("ContainersPaused") or 0,
                    "containers_stopped": info.get("ContainersStopped") or 0,
                    "images": info.get("Images") or 0,
                },
                "disk_usage": disk,
            }
        except DockerError as exc:
            logger.warning(
                "Falha ao consultar visão geral do Docker: %s%s",
                exc.message,
                f" | {exc.details[:1000]}" if exc.details else "",
            )
            payload: dict[str, Any] = {
                "connected": False,
                "error": exc.message,
                "hint": exc.hint,
            }
            if _debug_errors_enabled() and exc.details:
                payload["docker_error"] = exc.details[:1000]
            return payload
        except (json.JSONDecodeError, ValueError) as exc:
            logger.warning("Resposta inesperada do Docker em overview: %s", type(exc).__name__)
            return {
                "connected": False,
                "error": "Resposta inesperada do Docker.",
                "hint": "",
            }

    def list_containers(self) -> list[dict[str, Any]]:
        proc = self._run(
            ["ps", "-a", "--no-trunc", "--format", "{{json .}}"], timeout=20
        )
        items: list[dict[str, Any]] = []
        for raw in _json_lines(proc.stdout):
            cid = str(raw.get("ID") or "")
            name = str(raw.get("Names") or "").split(",")[0]
            items.append(
                {
                    "id": cid,
                    "short_id": cid[:12],
                    "name": name,
                    "image": str(raw.get("Image") or ""),
                    "command": str(raw.get("Command") or ""),
                    "created_at": str(raw.get("CreatedAt") or ""),
                    "running_for": str(raw.get("RunningFor") or ""),
                    "ports": str(raw.get("Ports") or ""),
                    "state": str(raw.get("State") or "").lower(),
                    "status": str(raw.get("Status") or ""),
                    "size": str(raw.get("Size") or ""),
                    "networks": str(raw.get("Networks") or ""),
                    "mounts": str(raw.get("Mounts") or ""),
                }
            )
        order = {"running": 0, "restarting": 1, "paused": 2, "created": 3, "exited": 4, "dead": 5}
        items.sort(key=lambda c: (order.get(c["state"], 9), c["name"].lower()))
        return items

    def inspect_container(self, name: str) -> dict[str, Any]:
        name = _ensure_name(name, "Nome do container")
        proc = self._run(["inspect", name], timeout=20)
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise DockerError("Resposta inválida do Docker ao inspecionar o container.", status_code=502) from exc
        if not isinstance(data, list) or not data:
            raise DockerError("Container não encontrado.", status_code=404)
        return data[0]

    def container_exists(self, name: str) -> bool:
        try:
            self.inspect_container(name)
            return True
        except DockerError as exc:
            if exc.status_code == 404:
                return False
            raise

    def container_action(self, name: str, action: str) -> str:
        name = _ensure_name(name, "Nome do container")
        allowed = {"start", "stop", "restart", "pause", "unpause", "kill"}
        if action not in allowed:
            raise DockerError("Ação inválida.", status_code=400)
        proc = self._run([action, name], timeout=60)
        return (proc.stdout or "").strip()

    def remove_container(self, name: str, *, force: bool = False, volumes: bool = False) -> str:
        name = _ensure_name(name, "Nome do container")
        args = ["rm"]
        if force:
            args.append("-f")
        if volumes:
            args.append("-v")
        args.append(name)
        proc = self._run(args, timeout=60)
        return (proc.stdout or "").strip()

    def rename_container(self, old_name: str, new_name: str) -> str:
        old_name = _ensure_name(old_name, "Nome do container")
        new_name = _ensure_name(new_name, "Novo nome")
        proc = self._run(["rename", old_name, new_name], timeout=30)
        return (proc.stdout or "").strip()

    def container_logs(self, name: str, *, tail: int = 200, timestamps: bool = False) -> str:
        name = _ensure_name(name, "Nome do container")
        tail = max(1, min(int(tail), 5000))
        args = ["logs", "--tail", str(tail)]
        if timestamps:
            args.append("--timestamps")
        args.append(name)
        proc = self._run(
            args,
            timeout=30,
            merge_stderr=True,
            max_output=MAX_LOG_OUTPUT,
            keep="tail",
        )
        output, _ = _truncate(proc.stdout or "", MAX_LOG_OUTPUT, keep="tail")
        return output

    def create_container(self, spec: ContainerSpec, *, name_override: str | None = None) -> str:
        with self._heavy.slot():
            args = build_create_args(spec, name_override=name_override)
            proc = self._run(args, timeout=120)
            lines = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
            if not lines:
                raise DockerError("O Docker não retornou o ID do container criado.", status_code=502)
            container_id = lines[-1]
            try:
                for extra in extra_network_connections(spec):
                    conn = ["network", "connect"]
                    if extra["ipv4_address"]:
                        conn += ["--ip", extra["ipv4_address"]]
                    for alias in extra["aliases"]:
                        conn += ["--alias", alias]
                    conn += [extra["name"], container_id]
                    self._run(conn, timeout=30, cwd=None)
            except DockerError:
                try:
                    self._run(["rm", "-f", container_id], timeout=30, check=False)
                except DockerError:
                    pass
                raise
            return container_id

    def _container_id_or_none(self, ref: str) -> str | None:
        try:
            info = self.inspect_container(ref)
        except DockerError:
            return None
        cid = str(info.get("Id") or "").strip()
        return cid or None

    def _rollback_recreate(
        self,
        old_name: str,
        old_id: str,
        backup: str,
        new_id: str | None,
        was_running: bool,
    ) -> None:
        if new_id and new_id != old_id:
            try:
                self._run(["rm", "-f", new_id], timeout=60, check=False)
            except DockerError:
                logger.warning("Rollback: falha ao remover novo container %s.", new_id)

        try:
            owner = self._container_id_or_none(old_name)
            if owner and owner != old_id:
                self._run(["rm", "-f", owner], timeout=60, check=False)
        except DockerError:
            logger.warning("Rollback: falha ao liberar o nome %s.", old_name)

        try:
            backup_owner = self._container_id_or_none(backup)
        except DockerError:
            backup_owner = None
        if backup_owner == old_id:
            try:
                self._run(["rename", old_id, old_name], timeout=30, check=False)
            except DockerError:
                logger.warning("Rollback: falha ao restaurar o nome %s.", old_name)
        elif backup_owner is None:
            logger.warning("Rollback: container antigo %s não encontrado em %s.", old_id, backup)

        if was_running:
            try:
                self._run(["start", old_id], timeout=60, check=False)
            except DockerError:
                logger.warning("Rollback: falha ao reiniciar o container antigo %s.", old_id)

    def recreate_container(
        self, old_name: str, spec: ContainerSpec, *, was_running: bool
    ) -> str:
        old_name = _ensure_name(old_name, "Nome do container")
        with self._heavy.slot():
            inspect = self.inspect_container(old_name)
            old_id = str(inspect.get("Id") or "").strip()
            if not old_id or not NAME_RE.match(old_id):
                raise DockerError(
                    "Não foi possível identificar o container a recriar.",
                    status_code=502,
                )
            backup = f"{old_name}-dockpilot-old-{uuid.uuid4().hex[:8]}"
            self.rename_container(old_name, backup)
            new_id: str | None = None
            try:
                new_id = self.create_container(spec, name_override=old_name)
                if was_running:
                    self._run(["stop", old_id], timeout=60, check=False)
                    self._run(["start", new_id], timeout=120)
            except Exception:
                self._rollback_recreate(old_name, old_id, backup, new_id, was_running)
                raise
            self._run(["rm", "-f", old_id], timeout=60, check=False)
            return new_id

    def exec_command(
        self, name: str, command: str, *, shell: bool = True, timeout: int = 30
    ) -> dict[str, Any]:
        name = _ensure_name(name, "Nome do container")
        command = _ensure_command(command, allow_newlines=shell)
        try:
            timeout_int = int(timeout)
        except (TypeError, ValueError) as exc:
            raise DockerError("Tempo limite inválido.", status_code=400) from exc
        if timeout_int < 1 or timeout_int > 300:
            raise DockerError("Tempo limite inválido (use entre 1 e 300 segundos).", status_code=400)
        inspect = self.inspect_container(name)
        state = (inspect.get("State") or {})
        if not state.get("Running"):
            raise DockerError(
                "O container não está em execução.",
                status_code=409,
                hint="Inicie o container antes de executar comandos.",
            )
        if shell:
            exec_args = ["sh", "-c", command]
        else:
            try:
                exec_args = shlex.split(command)
            except ValueError as exc:
                raise DockerError("Comando inválido.", status_code=400) from exc
            if not exec_args:
                raise DockerError("Informe um comando.", status_code=400)
        proc = self._run(
            ["exec", name, *exec_args],
            timeout=timeout_int,
            check=False,
            merge_stderr=True,
            max_output=MAX_OUTPUT,
        )
        return {
            "exit_code": proc.returncode,
            "output": proc.stdout,
            "truncated": bool(proc.stdout_truncated),
        }

    def list_images(self) -> list[dict[str, Any]]:
        proc = self._run(
            ["image", "ls", "--all", "--no-trunc", "--format", "{{json .}}"], timeout=20
        )
        items: list[dict[str, Any]] = []
        for raw in _json_lines(proc.stdout):
            full_id = str(raw.get("ID") or "")
            digest_id = full_id.split(":", 1)[1] if full_id.startswith("sha256:") else full_id
            repository = str(raw.get("Repository") or "<none>")
            tag = str(raw.get("Tag") or "<none>")
            dangling = repository == "<none>" and tag == "<none>"
            if dangling:
                reference = full_id
                display = "<sem tag>"
            else:
                reference = f"{repository}:{tag}"
                display = reference
            items.append(
                {
                    "id": full_id,
                    "short_id": digest_id[:12],
                    "repository": repository,
                    "tag": tag,
                    "reference": reference,
                    "display_name": display,
                    "dangling": dangling,
                    "size": str(raw.get("Size") or ""),
                    "created_since": str(raw.get("CreatedSince") or ""),
                    "created_at": str(raw.get("CreatedAt") or ""),
                    "containers": str(raw.get("Containers") or "0"),
                    "digest": str(raw.get("Digest") or ""),
                    "unique_size": str(raw.get("UniqueSize") or ""),
                }
            )
        items.sort(key=lambda i: (i["dangling"], i["repository"].lower(), i["tag"].lower()))
        return items

    def inspect_image(self, reference: str) -> dict[str, Any]:
        reference = _ensure_ref(reference)
        proc = self._run(["image", "inspect", reference], timeout=20)
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise DockerError("Resposta inválida do Docker ao inspecionar a imagem.", status_code=502) from exc
        if not isinstance(data, list) or not data:
            raise DockerError("Imagem não encontrada.", status_code=404)
        return data[0]

    def pull_image(self, reference: str, *, platform: str = "") -> dict[str, Any]:
        reference = _ensure_ref(reference)
        platform = _ensure_platform(platform)
        with self._heavy.slot():
            args = ["pull"]
            if platform:
                args += ["--platform", platform]
            args.append(reference)
            proc = self._run(
                args,
                timeout=300,
                merge_stderr=True,
                max_output=256_000,
                keep="tail",
            )
            cleaned = _clean_progress(proc.stdout or "")
            output, truncated = _truncate(cleaned, 12_000, keep="tail")
            return {
                "ok": True,
                "message": f"Imagem '{reference}' baixada com sucesso.",
                "output": output,
                "truncated": bool(proc.stdout_truncated or truncated),
            }

    def remove_image(self, reference: str, *, force: bool = False) -> str:
        reference = _ensure_ref(reference)
        args = ["image", "rm"]
        if force:
            args.append("-f")
        args.append(reference)
        proc = self._run(args, timeout=120)
        return (proc.stdout or proc.stderr or "").strip()

    def prune_images(self, *, all_images: bool = False) -> str:
        args = ["image", "prune", "-f"]
        if all_images:
            args.append("-a")
        with self._heavy.slot():
            proc = self._run(args, timeout=300)
        return (proc.stdout or "").strip()

    def tag_image(self, source: str, target: str) -> str:
        source = _ensure_ref(source)
        target = _ensure_ref(target)
        proc = self._run(["tag", source, target], timeout=30)
        return (proc.stdout or "").strip()

    def build_image(
        self,
        tag: str,
        context: str,
        *,
        dockerfile: str = "",
        build_args: dict[str, str] | None = None,
        no_cache: bool = False,
        platform: str = "",
    ) -> dict[str, Any]:
        tag = _ensure_ref(tag, "Tag")
        platform = _ensure_platform(platform)
        raw_context = str(context or "").strip()
        if not raw_context:
            raise DockerError("Informe o diretório de contexto do build.", status_code=400)
        context_path = Path(raw_context).expanduser()
        if not context_path.is_absolute():
            context_path = config.BASE_DIR / context_path
        try:
            context_path = context_path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise DockerError(
                "Diretório de contexto não encontrado.",
                status_code=400,
                hint="Informe um caminho existente no servidor onde o DockPilot está rodando.",
            ) from exc
        if not context_path.is_dir():
            raise DockerError("O contexto do build deve ser um diretório.", status_code=400)

        build_root_raw = os.environ.get("DOCKPILOT_BUILD_ROOT", "").strip()
        if build_root_raw:
            try:
                build_root = Path(build_root_raw).expanduser().resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                raise DockerError(
                    "A raiz de builds configurada (DOCKPILOT_BUILD_ROOT) não existe.",
                    status_code=500,
                ) from exc
            if not context_path.is_relative_to(build_root):
                raise DockerError(
                    "O diretório de contexto está fora da raiz permitida para builds (DOCKPILOT_BUILD_ROOT).",
                    status_code=400,
                )

        args = ["build", "-t", tag, "--progress", "plain"]
        if dockerfile:
            raw_df = Path(str(dockerfile)).expanduser()
            df = raw_df if raw_df.is_absolute() else (context_path / raw_df)
            try:
                df = df.resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                raise DockerError("Dockerfile não encontrado.", status_code=400) from exc
            if not df.is_relative_to(context_path):
                raise DockerError(
                    "O Dockerfile deve estar dentro do diretório de contexto do build.",
                    status_code=400,
                )
            if not df.is_file():
                raise DockerError("Dockerfile não encontrado.", status_code=400)
            args += ["-f", str(df)]
        if no_cache:
            args.append("--no-cache")
        if platform:
            args += ["--platform", platform]
        for key, value in (build_args or {}).items():
            k = str(key)
            v = str(value if value is not None else "")
            if "\x00" in k or "\x00" in v or "\n" in k or "\r" in k or "\n" in v or "\r" in v:
                raise DockerError("Argumento de build inválido.", status_code=400)
            args += ["--build-arg", f"{k}={v}"]
        args.append(str(context_path))
        with self._heavy.slot():
            proc = self._run(
                args,
                timeout=600,
                merge_stderr=True,
                max_output=256_000,
                keep="both",
            )
            cleaned = _clean_progress(proc.stdout or "")
            output, truncated = _truncate(cleaned, 30_000, keep="tail")
            return {
                "ok": True,
                "message": f"Imagem '{tag}' construída com sucesso.",
                "output": output,
                "truncated": bool(proc.stdout_truncated or truncated),
            }

    def run_ephemeral(
        self, image: str, command: str, *, shell: bool = True, timeout: int = 60
    ) -> dict[str, Any]:
        image = _ensure_ref(image)
        command = _ensure_command(command, allow_newlines=shell)
        try:
            timeout_int = int(timeout)
        except (TypeError, ValueError) as exc:
            raise DockerError("Tempo limite inválido.", status_code=400) from exc
        if timeout_int < 1 or timeout_int > MAX_EPHEMERAL_TIMEOUT:
            raise DockerError(
                f"Tempo limite inválido (use entre 1 e {MAX_EPHEMERAL_TIMEOUT} segundos).",
                status_code=400,
            )
        run_name = f"dockpilot-run-{uuid.uuid4().hex[:10]}"
        args = ["run", "--rm", "--name", run_name, "--label", "dockpilot.ephemeral=true"]
        if shell:
            args += ["--entrypoint", "/bin/sh", image, "-c", command]
        else:
            try:
                tokens = shlex.split(command)
            except ValueError as exc:
                raise DockerError("Comando inválido.", status_code=400) from exc
            if not tokens:
                raise DockerError("Informe um comando.", status_code=400)
            args += ["--entrypoint", tokens[0], image, *tokens[1:]]
        with self._heavy.slot():
            try:
                proc = self._run(
                    args,
                    timeout=timeout_int,
                    check=False,
                    merge_stderr=True,
                    max_output=MAX_OUTPUT,
                )
            except DockerError as exc:
                if exc.status_code == 504:
                    try:
                        self._run(["rm", "-f", run_name], timeout=20, check=False)
                    except DockerError:
                        pass
                    raise DockerError(
                        f"Tempo limite de {timeout_int}s excedido. O container temporário foi encerrado.",
                        status_code=504,
                        hint="Aumente o tempo limite ou execute uma tarefa mais curta.",
                    ) from exc
                raise
            cleaned = _clean_progress(proc.stdout or "")
            output, truncated = _truncate(cleaned, MAX_OUTPUT)
            return {
                "exit_code": proc.returncode,
                "output": output,
                "truncated": bool(proc.stdout_truncated or truncated),
            }

    def list_volumes(self) -> list[dict[str, Any]]:
        proc = self._run(["volume", "ls", "--format", "{{json .}}"], timeout=20)
        items: list[dict[str, Any]] = []
        for raw in _json_lines(proc.stdout):
            driver = str(raw.get("Driver") or "")
            name = str(raw.get("Name") or "")
            items.append(
                {
                    "name": name,
                    "driver": driver or "local",
                    "mountpoint": str(raw.get("Mountpoint") or ""),
                    "created_at": str(raw.get("CreatedAt") or ""),
                    "labels": _labels_to_dict(raw.get("Labels")),
                    "scope": str(raw.get("Scope") or "local"),
                }
            )
        items.sort(key=lambda v: v["name"].lower())
        return items

    def create_volume(self, payload: VolumeCreatePayload) -> dict[str, Any]:
        if payload.name:
            _ensure_name(payload.name, "Nome do volume")
        if (payload.driver or "local") != "local":
            raise DockerError("Driver de volume inválido. Use apenas 'local'.", status_code=400)
        args = ["volume", "create"]
        args += ["--driver", "local"]
        for key, value in payload.labels.items():
            k, v = str(key), str(value)
            if (
                not k
                or "=" in k
                or len(k) > 256
                or len(v) > 4096
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in k + v)
            ):
                raise DockerError("Label inválida.", status_code=400)
            args += ["--label", f"{k}={v}"]
        if payload.name:
            args.append(payload.name)
        proc = self._run(args, timeout=30)
        name = (proc.stdout or "").strip() or payload.name
        return {"ok": True, "message": f"Volume '{name}' criado.", "output": name}

    def remove_volume(self, name: str, *, force: bool = False) -> str:
        name = _ensure_name(name, "Nome do volume")
        args = ["volume", "rm"]
        if force:
            args.append("-f")
        args.append(name)
        proc = self._run(args, timeout=60)
        return (proc.stdout or "").strip()

    def list_networks(self) -> list[dict[str, Any]]:
        proc = self._run(["network", "ls", "--format", "{{json .}}"], timeout=20)
        builtin = {"bridge", "host", "none"}
        items: list[dict[str, Any]] = []
        for raw in _json_lines(proc.stdout):
            name = str(raw.get("Name") or "")
            items.append(
                {
                    "id": str(raw.get("ID") or ""),
                    "name": name,
                    "driver": str(raw.get("Driver") or ""),
                    "scope": str(raw.get("Scope") or ""),
                    "ipv6": str(raw.get("IPv6") or "false").lower() == "true",
                    "internal": str(raw.get("Internal") or "false").lower() == "true",
                    "labels": _labels_to_dict(raw.get("Labels")),
                    "created_at": str(raw.get("CreatedAt") or ""),
                    "builtin": name in builtin,
                }
            )
        items.sort(key=lambda n: (not n["builtin"], n["name"].lower()))
        return items

    def create_network(self, payload: NetworkCreatePayload) -> dict[str, Any]:
        _ensure_name(payload.name, "Nome da rede")
        args = ["network", "create", "--driver", payload.driver]
        if payload.subnet:
            args += ["--subnet", payload.subnet]
        if payload.gateway:
            args += ["--gateway", payload.gateway]
        if payload.internal:
            args.append("--internal")
        if payload.attachable and payload.driver == "overlay":
            args.append("--attachable")
        for key, value in payload.labels.items():
            args += ["--label", f"{key}={value}"]
        args.append(payload.name)
        proc = self._run(args, timeout=60)
        network_id = (proc.stdout or "").strip()
        return {"ok": True, "message": f"Rede '{payload.name}' criada.", "output": network_id, "id": network_id}

    def remove_network(self, name: str) -> str:
        name = _ensure_name(name, "Nome da rede")
        proc = self._run(["network", "rm", name], timeout=60)
        return (proc.stdout or "").strip()

    def inspect_volume(self, name: str) -> dict[str, Any]:
        name = _ensure_name(name, "Nome do volume")
        proc = self._run(["volume", "inspect", name], timeout=20)
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise DockerError(
                "Resposta inválida do Docker ao inspecionar o volume.", status_code=502
            ) from exc
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            raise DockerError("Volume não encontrado.", status_code=404)
        return data[0]

    def inspect_network(self, name: str) -> dict[str, Any]:
        name = _ensure_name(name, "Nome da rede")
        proc = self._run(["network", "inspect", name], timeout=20)
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise DockerError(
                "Resposta inválida do Docker ao inspecionar a rede.", status_code=502
            ) from exc
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            raise DockerError("Rede não encontrada.", status_code=404)
        return data[0]

    def disk_usage(self) -> list[dict[str, Any]]:
        proc = self._run(["system", "df", "--format", "{{json .}}"], timeout=20, check=False)
        disk: list[dict[str, Any]] = []
        for item in _json_lines(proc.stdout if proc.returncode == 0 else ""):
            disk.append(
                {
                    "type": item.get("Type") or "",
                    "total_count": _to_int(item.get("TotalCount")),
                    "active": _to_int(item.get("Active")),
                    "size": item.get("Size") or "0B",
                    "reclaimable": item.get("Reclaimable") or "0B",
                }
            )
        return disk

    def host_resources(self) -> dict[str, Any]:
        proc = self._run(["info", "--format", "{{json .}}"], timeout=15)
        try:
            info = json.loads(proc.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise DockerError("Resposta inválida do Docker ao consultar o host.", status_code=502) from exc
        if not isinstance(info, dict):
            info = {}
        return {
            "cpus": _to_int(info.get("NCPU")),
            "memory_total": _to_int(info.get("MemTotal")),
            "containers": _to_int(info.get("Containers")),
            "containers_running": _to_int(info.get("ContainersRunning")),
            "containers_paused": _to_int(info.get("ContainersPaused")),
            "containers_stopped": _to_int(info.get("ContainersStopped")),
            "images": _to_int(info.get("Images")),
            "server_version": str(info.get("ServerVersion") or ""),
            "operating_system": str(info.get("OperatingSystem") or ""),
        }

    def stats(self) -> list[dict[str, Any]]:
        if not self._stats_lock.acquire(timeout=20):
            raise DockerError(
                "Já existe uma coleta de métricas em andamento.",
                status_code=429,
                hint="Aguarde alguns segundos e tente novamente.",
            )
        try:
            proc = self._run(
                ["stats", "--no-stream", "--no-trunc", "--format", "{{json .}}"],
                timeout=25,
            )
        finally:
            self._stats_lock.release()
        items: list[dict[str, Any]] = []
        for raw in _json_lines(proc.stdout):
            net_rx, net_tx = _parse_io_pair(raw.get("NetIO"))
            block_read, block_write = _parse_io_pair(raw.get("BlockIO"))
            mem_used, mem_limit = _parse_io_pair(raw.get("MemUsage"))
            items.append(
                {
                    "id": str(raw.get("ID") or ""),
                    "name": str(raw.get("Name") or ""),
                    "cpu_percent": _parse_percent(raw.get("CPUPerc")),
                    "mem_percent": _parse_percent(raw.get("MemPerc")),
                    "mem_used": mem_used,
                    "mem_limit": mem_limit,
                    "net_rx": net_rx,
                    "net_tx": net_tx,
                    "block_read": block_read,
                    "block_write": block_write,
                    "pids": _to_int(raw.get("PIDs")),
                }
            )
        items.sort(key=lambda item: item["name"].lower())
        return items

    def prune_containers(self) -> str:
        with self._heavy.slot():
            proc = self._run(["container", "prune", "-f"], timeout=300)
        return (proc.stdout or "").strip()

    def prune_volumes(self) -> str:
        with self._heavy.slot():
            proc = self._run(["volume", "prune", "-f"], timeout=300)
        return (proc.stdout or "").strip()

    def prune_networks(self) -> str:
        with self._heavy.slot():
            proc = self._run(["network", "prune", "-f"], timeout=300)
        return (proc.stdout or "").strip()

    def prune_build_cache(self) -> str:
        with self._heavy.slot():
            proc = self._run(["builder", "prune", "-f"], timeout=300)
        return (proc.stdout or "").strip()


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
