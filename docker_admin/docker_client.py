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
from .docker_helpers import (
    DockerError,
    MAX_COMMAND_LENGTH,
    MAX_EPHEMERAL_TIMEOUT,
    MAX_HEAVY_OPERATIONS,
    MAX_LOG_OUTPUT,
    MAX_OUTPUT,
    RunResult,
    _ANSI_RE,
    _BoundedBuffer,
    _HeavyLimiter,
    _PROGRESS_RE,
    _SIZE_RE,
    _SIZE_UNITS,
    _TRUNC_MARKER,
    _clean_progress,
    _debug_errors_enabled,
    _ensure_command,
    _ensure_name,
    _ensure_platform,
    _ensure_ref,
    _json_lines,
    _labels_to_dict,
    _parse_io_pair,
    _parse_percent,
    _parse_size,
    _to_int,
    _translate_error,
    _truncate,
)

logger = logging.getLogger("dockpilot.docker")


def _pull_args(reference: str, platform: str = "") -> list[str]:
    """Valida e monta os argumentos de ``docker pull``.

    Usado tanto pelo endpoint bloqueante quanto pelo streaming SSE para manter
    exatamente as mesmas validações de segurança e a mesma linha de comando.
    """
    safe_reference = _ensure_ref(reference)
    safe_platform = _ensure_platform(platform)
    args = ["pull"]
    if safe_platform:
        args += ["--platform", safe_platform]
    args.append(safe_reference)
    return args


def _build_args(
    tag: str,
    context: str,
    *,
    dockerfile: str = "",
    build_args: dict[str, str] | None = None,
    no_cache: bool = False,
    platform: str = "",
    target: str = "",
    labels: dict[str, str] | None = None,
    pull: bool = False,
    network: str = "",
    extra_hosts: list[str] | None = None,
    cache_from: list[str] | None = None,
    cache_to: str = "",
    no_cache_filter: str = "",
) -> list[str]:
    """Valida e monta os argumentos de ``docker build``.

    Compartilhado entre o endpoint bloqueante e o streaming SSE.
    """
    safe_tag = _ensure_ref(tag, "Tag")
    safe_platform = _ensure_platform(platform)
    raw_context = str(context or "").strip()
    if not raw_context:
        raise DockerError("Informe o diretório de contexto do build.", status_code=400)
    try:
        context_path = Path(raw_context).expanduser()
        if not context_path.is_absolute():
            context_path = config.BASE_DIR / context_path
        context_path = context_path.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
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

    args = ["build", "-t", safe_tag, "--progress", "plain"]
    if dockerfile:
        try:
            raw_df = Path(str(dockerfile)).expanduser()
            df = raw_df if raw_df.is_absolute() else (context_path / raw_df)
            df = df.resolve(strict=True)
        except (OSError, RuntimeError, ValueError) as exc:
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
    if safe_platform:
        args += ["--platform", safe_platform]
    for key, value in (build_args or {}).items():
        k = str(key)
        v = str(value if value is not None else "")
        if "\x00" in k or "\x00" in v or "\n" in k or "\r" in k or "\n" in v or "\r" in v:
            raise DockerError("Argumento de build inválido.", status_code=400)
        args += ["--build-arg", f"{k}={v}"]

    # Opções adicionais (somente emitidas quando informadas, preservando o
    # comando legado byte a byte quando não são usadas).
    safe_target = str(target or "").strip()
    if safe_target:
        if len(safe_target) > 256 or any(
            ord(ch) < 32 for ch in safe_target
        ) or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$", safe_target):
            raise DockerError("Nome de estágio inválido para --target.", status_code=400)
        args += ["--target", safe_target]

    for key, value in (labels or {}).items():
        k = str(key).strip()
        v = str(value if value is not None else "")
        if (
            not k
            or len(k) > 256
            or "=" in k
            or len(v) > 4096
            or any(ch in k for ch in "\x00\r\n")
            or any(ch in v for ch in "\x00\r\n")
        ):
            raise DockerError("Label de build inválida.", status_code=400)
        args += ["--label", f"{k}={v}"]

    if pull:
        args.append("--pull")

    safe_network = str(network or "").strip()
    if safe_network:
        if len(safe_network) > 128 or any(ord(ch) < 32 for ch in safe_network) or not re.match(
            r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$", safe_network
        ):
            raise DockerError("Rede de build inválida.", status_code=400)
        args += ["--network", safe_network]

    safe_hosts: list[str] = []
    raw_hosts = extra_hosts
    if isinstance(raw_hosts, str):
        raw_hosts = [line.strip() for line in raw_hosts.splitlines() if line.strip()]
    for entry in raw_hosts or []:
        host_value = str(entry if entry is not None else "").strip()
        if (
            len(host_value) > 512
            or host_value.startswith("-")
            or ":" not in host_value
            or any(ch.isspace() or ord(ch) < 32 for ch in host_value)
        ):
            raise DockerError(
                "Host extra inválido para o build (use host:ip).", status_code=400
            )
        if host_value not in safe_hosts:
            safe_hosts.append(host_value)
    if len(safe_hosts) > 64:
        raise DockerError("Limite de hosts extras excedido.", status_code=400)
    for host_value in safe_hosts:
        args += ["--add-host", host_value]

    raw_cache_from = cache_from
    if isinstance(raw_cache_from, str):
        raw_cache_from = [line.strip() for line in raw_cache_from.splitlines() if line.strip()]
    cache_refs: list[str] = []
    for entry in raw_cache_from or []:
        ref = _ensure_ref(str(entry if entry is not None else ""), "Imagem de cache")
        if ref not in cache_refs:
            cache_refs.append(ref)
    if len(cache_refs) > 32:
        raise DockerError("Limite de imagens de cache excedido.", status_code=400)
    for ref in cache_refs:
        args += ["--cache-from", ref]

    safe_cache_to = str(cache_to or "").strip()
    if safe_cache_to:
        if len(safe_cache_to) > 512 or not re.match(
            r"^[A-Za-z0-9_][A-Za-z0-9_./:=,@+-]{0,511}$", safe_cache_to
        ):
            raise DockerError("Destino de cache inválido para --cache-to.", status_code=400)
        args += ["--cache-to", safe_cache_to]

    safe_no_cache_filter = str(no_cache_filter or "").strip()
    if safe_no_cache_filter:
        if len(safe_no_cache_filter) > 256 or any(
            ord(ch) < 32 for ch in safe_no_cache_filter
        ) or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$", safe_no_cache_filter):
            raise DockerError("Nome de estágio inválido para --no-cache-filter.", status_code=400)
        args += ["--no-cache-filter", safe_no_cache_filter]

    args.append(str(context_path))
    return args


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
        try:
            data = json.loads(proc.stdout or "{}")
        except (json.JSONDecodeError, ValueError) as exc:
            raise DockerError(
                "Resposta inválida do Docker ao consultar a versão.", status_code=502
            ) from exc
        if not isinstance(data, dict):
            raise DockerError(
                "Resposta inválida do Docker ao consultar a versão.", status_code=502
            )
        server = data.get("Server")
        client = data.get("Client")
        if server is not None and not isinstance(server, dict):
            raise DockerError(
                "Resposta inválida do Docker ao consultar a versão.", status_code=502
            )
        if client is not None and not isinstance(client, dict):
            raise DockerError(
                "Resposta inválida do Docker ao consultar a versão.", status_code=502
            )
        server = server or {}
        client = client or {}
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
            if not isinstance(info, dict):
                raise ValueError("Resposta inesperada do Docker.")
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

    @staticmethod
    def _parse_container_inspect(raw: str) -> dict[str, Any]:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise DockerError("Resposta inválida do Docker ao inspecionar o container.", status_code=502) from exc
        if not isinstance(data, list) or not data:
            raise DockerError("Container não encontrado.", status_code=404)
        if not isinstance(data[0], dict):
            raise DockerError(
                "Resposta inválida do Docker ao inspecionar o container.", status_code=502
            )
        return data[0]

    def inspect_container(self, name: str) -> dict[str, Any]:
        name = _ensure_name(name, "Nome do container")
        proc = self._run(["inspect", name], timeout=20)
        return self._parse_container_inspect(proc.stdout)

    def container_exists(self, name: str) -> bool:
        name = _ensure_name(name, "Nome do container")
        proc = self._run(["inspect", name], timeout=20, check=False)
        if proc.returncode != 0:
            raw = proc.stderr or proc.stdout
            error = _translate_error(raw, proc.returncode)
            if error.status_code == 404:
                return False
            raise error
        try:
            self._parse_container_inspect(proc.stdout)
        except DockerError as exc:
            if exc.status_code == 404:
                return False
            raise
        return True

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
            backup_suffix = f"-dockpilot-old-{uuid.uuid4().hex[:8]}"
            backup = f"{old_name[: 128 - len(backup_suffix)]}{backup_suffix}"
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
            elif tag == "<none>":
                reference = full_id
                display = repository
            elif repository == "<none>":
                reference = full_id
                display = tag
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
        if not isinstance(data[0], dict):
            raise DockerError(
                "Resposta inválida do Docker ao inspecionar a imagem.", status_code=502
            )
        return data[0]

    def acquire_heavy_slot(self) -> bool:
        """Reserva um slot de operação pesada sem bloquear (para streaming)."""
        return bool(self._heavy._sem.acquire(blocking=False))

    def release_heavy_slot(self) -> None:
        """Libera um slot reservado por :meth:`acquire_heavy_slot`."""
        self._heavy._sem.release()

    def pull_image(self, reference: str, *, platform: str = "") -> dict[str, Any]:
        args = _pull_args(reference, platform)
        safe_reference = args[-1]
        with self._heavy.slot():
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
                "message": f"Imagem '{safe_reference}' baixada com sucesso.",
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
        target: str = "",
        labels: dict[str, str] | None = None,
        pull: bool = False,
        network: str = "",
        extra_hosts: list[str] | None = None,
        cache_from: list[str] | None = None,
        cache_to: str = "",
        no_cache_filter: str = "",
    ) -> dict[str, Any]:
        args = _build_args(
            tag,
            context,
            dockerfile=dockerfile,
            build_args=build_args,
            no_cache=no_cache,
            platform=platform,
            target=target,
            labels=labels,
            pull=pull,
            network=network,
            extra_hosts=extra_hosts,
            cache_from=cache_from,
            cache_to=cache_to,
            no_cache_filter=no_cache_filter,
        )
        safe_tag = args[2]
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
                "message": f"Imagem '{safe_tag}' construída com sucesso.",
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
