from __future__ import annotations

import base64
import logging
import os
import shlex
import shutil
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query

from .. import config
from .. import platform_compat as plat
from ..docker_client import DockerError, _ensure_name
from ..models import (
    BulkContainerActionPayload,
    ContainerConfigPayload,
    ContainerCreatePayload,
    ContainerSpec,
    ExecPayload,
    HostTerminalPayload,
    TerminalConfig,
    TerminalPayload,
)
from ..runtime import docker, profiles, settings_store
from ..specs import canonical_spec, spec_from_inspect

router = APIRouter(prefix="/api/containers", tags=["containers"])
logger = logging.getLogger("dockpilot.containers")

_container_locks: dict[str, threading.Lock] = {}
_container_lock_refs: dict[str, int] = {}
_container_locks_guard = threading.Lock()


@contextmanager
def _container_lock(name: str):
    key = (name or "").strip()
    if not key:
        yield
        return
    with _container_locks_guard:
        lock = _container_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _container_locks[key] = lock
            _container_lock_refs[key] = 0
        _container_lock_refs[key] = _container_lock_refs.get(key, 0) + 1
    acquired = False
    try:
        if not lock.acquire(blocking=False):
            raise DockerError(
                f"Já existe outra operação em andamento para o container '{key}'.",
                status_code=409,
                hint="Aguarde a operação atual terminar e tente novamente.",
            )
        acquired = True
        yield
    finally:
        if acquired:
            lock.release()
        with _container_locks_guard:
            refs = _container_lock_refs.get(key, 1) - 1
            if refs <= 0:
                _container_lock_refs.pop(key, None)
                _container_locks.pop(key, None)
            else:
                _container_lock_refs[key] = refs

_ACTION_LABELS = {
    "start": "iniciado",
    "stop": "parado",
    "restart": "reiniciado",
    "pause": "pausado",
    "unpause": "retomado",
    "kill": "encerrado (SIGKILL)",
}


def _container_name(name: str) -> str:
    try:
        return _ensure_name(name, "Nome do container")
    except DockerError as exc:
        raise DockerError("Nome de container inválido.", status_code=400) from exc


_TERMINAL_EMULATORS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("x-terminal-emulator", ("-e",)),
    ("gnome-terminal", ("--",)),
    ("konsole", ("-e",)),
    ("xfce4-terminal", ("-x",)),
    ("alacritty", ("-e",)),
    ("kitty", ()),
    ("xterm", ("-e",)),
)

_HOST_TERMINAL_HINT = (
    "O navegador não pode abrir o terminal do seu computador diretamente. "
    "Copie o comando e cole em um terminal na máquina que executa o Docker."
)


def _powershell_command(parts: list[str]) -> str:
    joined = plat.join_args_powershell(parts)
    if plat.quote_arg_powershell(parts[0]).startswith("'"):
        return f"& {joined}"
    return joined


def _host_exec_command(
    name: str,
    terminal: TerminalConfig,
    shell: str,
    *,
    running: bool,
    paused: bool,
    host_platform: str | None = None,
) -> str:
    platform_name = host_platform or plat.host_platform()
    exec_parts: list[str] = [config.DOCKER_BIN, "exec", "-it"]
    for key, value in terminal.env.items():
        exec_parts += ["-e", f"{key}={value}"]
    if terminal.working_dir:
        exec_parts += ["-w", terminal.working_dir]
    exec_parts += [name, shell]

    if platform_name == "windows":
        exec_command = _powershell_command(exec_parts)
        if paused:
            start = _powershell_command([config.DOCKER_BIN, "unpause", name])
            return f"{start}; if ($LASTEXITCODE -eq 0) {{ {exec_command} }}"
        if not running:
            start = _powershell_command([config.DOCKER_BIN, "start", name])
            return f"{start}; if ($LASTEXITCODE -eq 0) {{ {exec_command} }}"
        return exec_command

    exec_command = shlex.join(exec_parts)
    if paused:
        return f"{shlex.join([config.DOCKER_BIN, 'unpause', name])} && {exec_command}"
    if not running:
        return f"{shlex.join([config.DOCKER_BIN, 'start', name])} && {exec_command}"
    return exec_command


def _find_terminal_emulator() -> tuple[str, tuple[str, ...]] | None:
    for binary, prefix in _TERMINAL_EMULATORS:
        path = shutil.which(binary)
        if path:
            return path, prefix
    return None


def _find_powershell() -> str | None:
    for binary in ("powershell.exe", "powershell", "pwsh"):
        path = shutil.which(binary)
        if path:
            return path
    for env_var in ("SystemRoot", "WINDIR"):
        root = os.environ.get(env_var)
        if not root:
            continue
        candidate = (
            Path(root)
            / "System32"
            / "WindowsPowerShell"
            / "v1.0"
            / "powershell.exe"
        )
        try:
            if candidate.exists():
                return str(candidate)
        except OSError:
            continue
    return None


def _enrich(item: dict[str, Any], profile_map: dict[str, dict[str, Any]], settings: Any) -> dict[str, Any]:
    name = item["name"]
    profile = profile_map.get(name)
    summary = profiles.summary(name, profile)
    item.update(summary)
    terminal, explicit = profiles.resolved_terminal(name, settings, profile)
    item["terminal_commands"] = len(terminal.init_commands)
    item["terminal_explicit"] = explicit
    return item


@router.get("")
def list_containers() -> list[dict[str, Any]]:
    settings = settings_store.load()
    profile_map = profiles.all()
    items = docker.list_containers()
    return [_enrich(item, profile_map, settings) for item in items]


@router.post("", status_code=201)
def create_container(payload: ContainerCreatePayload) -> dict[str, Any]:
    spec = payload.spec
    with _container_lock(spec.name):
        if spec.name and docker.container_exists(spec.name):
            raise DockerError(
                f"Já existe um container chamado '{spec.name}'.",
                status_code=409,
                hint="Escolha outro nome ou remova o container existente.",
            )

        container_id = docker.create_container(spec)
        try:
            if spec.start:
                docker.container_action(container_id, "start")
        except Exception:
            try:
                docker.remove_container(container_id, force=True)
            except DockerError:
                pass
            raise

        info = docker.inspect_container(container_id)
        actual_name = str(info.get("Name") or "").lstrip("/")
        actual_spec = spec.model_copy(update={"name": actual_name})
        canonical = canonical_spec(actual_spec)
        profile = profiles.save_created(actual_name, canonical, payload.terminal, canonical)
        if spec.start:
            message = f"Container '{actual_name}' criado e iniciado com sucesso."
        else:
            message = f"Container '{actual_name}' criado com sucesso (parado)."
        return {
            "ok": True,
            "id": container_id,
            "name": actual_name,
            "message": message,
            "spec": actual_spec.model_dump(mode="json"),
            "profile": profile,
            "terminal": payload.terminal.model_dump(mode="json"),
        }


@router.post("/bulk")
def bulk_container_action(payload: BulkContainerActionPayload) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    succeeded = 0
    failed = 0
    for name in payload.names:
        try:
            with _container_lock(name):
                output = docker.container_action(name, payload.action)
            succeeded += 1
            results.append(
                {
                    "name": name,
                    "ok": True,
                    "message": f"Container '{name}' {_ACTION_LABELS[payload.action]}.",
                    "output": output,
                }
            )
        except DockerError as exc:
            failed += 1
            results.append(
                {
                    "name": name,
                    "ok": False,
                    "status": exc.status_code,
                    "error": exc.message,
                    "hint": exc.hint,
                }
            )
    total = len(results)
    if failed == 0:
        message = f"{total} container(s) processado(s) com sucesso."
    else:
        message = f"{succeeded} de {total} container(s) processado(s); {failed} falhou(ram)."
    return {
        "ok": failed == 0,
        "action": payload.action,
        "total": total,
        "succeeded": succeeded,
        "failed": failed,
        "message": message,
        "results": results,
    }


@router.get("/{name}")
def get_container(name: str) -> dict[str, Any]:
    name = _container_name(name)
    inspect = docker.inspect_container(name)
    profile = profiles.get(name)
    terminal, explicit = profiles.resolved_terminal(name, settings_store.load(), profile)
    return {
        "inspect": inspect,
        "profile": profile,
        "summary": profiles.summary(name, profile),
        "terminal": terminal.model_dump(mode="json"),
        "terminal_explicit": explicit,
        "host_platform": plat.host_platform(),
    }


def _profile_edit_data(name: str) -> dict[str, Any]:
    profile = profiles.get(name)
    if not profile:
        raise DockerError("Container não encontrado.", status_code=404)
    raw_spec = profile.get("spec")
    if not isinstance(raw_spec, dict):
        raw_spec = profile.get("applied_spec")
    if not isinstance(raw_spec, dict):
        raise DockerError(
            f"O perfil '{name}' não tem uma configuração de container salva.",
            status_code=404,
            hint="Este perfil guarda apenas comandos de terminal.",
        )
    try:
        spec = ContainerSpec.model_validate({**raw_spec, "name": name})
    except Exception as exc:
        raise DockerError(
            f"O perfil '{name}' tem uma configuração inválida e não pode ser usado como modelo.",
            status_code=422,
        ) from exc
    terminal, explicit = profiles.resolved_terminal(name, settings_store.load(), profile)
    return {
        "name": name,
        "spec": spec.model_dump(mode="json"),
        "terminal": terminal.model_dump(mode="json"),
        "terminal_explicit": explicit,
        "has_pending_changes": False,
        "running": False,
        "state": "",
        "managed": bool(profile.get("managed")),
        "stored_spec_used": True,
        "from_profile": True,
    }


@router.get("/{name}/edit-data")
def get_edit_data(name: str, allow_profile: bool = Query(default=False)) -> dict[str, Any]:
    name = _container_name(name)
    try:
        current = docker.inspect_container(name)
    except DockerError as exc:
        if allow_profile and exc.status_code == 404:
            return _profile_edit_data(name)
        raise
    existing = profiles.get(name)
    inspect_spec = spec_from_inspect(current, name=name)

    spec = inspect_spec
    stored_spec_used = False
    if existing and isinstance(existing.get("spec"), dict):
        try:
            candidate = ContainerSpec.model_validate(existing["spec"]).model_copy(update={"name": name})
            spec = candidate
            stored_spec_used = True
        except Exception:
            spec = inspect_spec

    if existing and existing.get("applied_spec") is not None:
        applied = existing["applied_spec"]
    else:
        applied = canonical_spec(inspect_spec)

    terminal, explicit = profiles.resolved_terminal(name, settings_store.load(), existing)
    pending = False
    if stored_spec_used:
        pending = profiles.canonical_json(spec.model_dump(mode="json", exclude={"start"})) != profiles.canonical_json(applied)

    state = current.get("State") or {}
    return {
        "name": name,
        "spec": spec.model_dump(mode="json"),
        "terminal": terminal.model_dump(mode="json"),
        "terminal_explicit": explicit,
        "has_pending_changes": pending,
        "running": bool(state.get("Running")),
        "state": str(state.get("Status") or ""),
        "managed": bool(existing.get("managed")) if existing else False,
        "stored_spec_used": stored_spec_used,
    }


@router.put("/{name}/config")
def update_config(name: str, payload: ContainerConfigPayload) -> dict[str, Any]:
    name = _container_name(name)
    with _container_lock(name):
        current = docker.inspect_container(name)
        existing = profiles.get(name)
        current_spec = spec_from_inspect(current, name=name)

        spec = payload.spec.model_copy(update={"name": name})
        canonical = canonical_spec(spec)

        if payload.apply:
            was_running = bool((current.get("State") or {}).get("Running"))
            docker.recreate_container(name, spec, was_running=was_running)
            profile = profiles.apply_spec(name, canonical, payload.terminal)
            if was_running:
                message = f"Configuração aplicada: container '{name}' recriado e iniciado."
            else:
                message = f"Configuração aplicada: container '{name}' recriado (permaneceu parado)."
            return {
                "ok": True,
                "message": message,
                "recreated": True,
                "has_pending_changes": False,
                "running": was_running,
                "terminal": payload.terminal.model_dump(mode="json"),
                "profile": profile,
            }

        if existing and existing.get("applied_spec") is not None:
            baseline = existing["applied_spec"]
        else:
            baseline = canonical_spec(current_spec)

        profile = profiles.save_config(
            name, canonical, payload.terminal, applied_spec=baseline, applied=False
        )
        pending = profiles.has_pending_changes(name, profile)
        if pending:
            message = (
                f"Configuração salva. O container '{name}' ainda não foi alterado: "
                "use 'Aplicar e recriar' para efetivar as mudanças estruturais."
            )
        else:
            message = f"Configuração salva. Nenhuma alteração estrutural pendente para '{name}'."
        return {
            "ok": True,
            "message": message,
            "recreated": False,
            "has_pending_changes": pending,
            "running": bool((current.get("State") or {}).get("Running")),
            "terminal": payload.terminal.model_dump(mode="json"),
            "profile": profile,
        }


@router.delete("/{name}")
def delete_container(
    name: str,
    force: bool = Query(default=False),
    volumes: bool = Query(default=False),
    keep_profile: bool = Query(default=False),
) -> dict[str, Any]:
    name = _container_name(name)
    with _container_lock(name):
        output = docker.remove_container(name, force=force, volumes=volumes)
        kept = False
        if not keep_profile:
            profiles.delete(name)
        else:
            kept = profiles.get(name) is not None
        return {
            "ok": True,
            "message": f"Container '{name}' removido.",
            "output": output,
            "profile_kept": kept,
        }


@router.post("/{name}/action/{action}")
def container_action(name: str, action: str) -> dict[str, Any]:
    name = _container_name(name)
    if action not in _ACTION_LABELS:
        raise DockerError("Ação inválida.", status_code=400)
    with _container_lock(name):
        output = docker.container_action(name, action)
    return {
        "ok": True,
        "message": f"Container '{name}' {_ACTION_LABELS[action]}.",
        "output": output,
    }


@router.get("/{name}/logs")
def container_logs(
    name: str,
    tail: int = Query(default=200, ge=1, le=5000),
    timestamps: bool = Query(default=False),
) -> dict[str, Any]:
    name = _container_name(name)
    logs = docker.container_logs(name, tail=tail, timestamps=timestamps)
    return {"name": name, "tail": tail, "logs": logs}


@router.post("/{name}/exec")
def exec_command(name: str, payload: ExecPayload) -> dict[str, Any]:
    name = _container_name(name)
    return docker.exec_command(name, payload.command, shell=payload.shell, timeout=payload.timeout)


@router.post("/{name}/open-terminal")
def open_host_terminal(name: str, payload: HostTerminalPayload | None = None) -> dict[str, Any]:
    name = _container_name(name)
    inspect = docker.inspect_container(name)
    profile = profiles.get(name)
    terminal, _ = profiles.resolved_terminal(name, settings_store.load(), profile)
    shell = (payload.shell if payload else "") or terminal.shell or "/bin/bash"
    if (
        not isinstance(shell, str)
        or not shell.startswith("/")
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in shell)
    ):
        raise DockerError("Shell inválido para abrir o terminal.", status_code=400)

    state = inspect.get("State") or {}
    running = bool(state.get("Running"))
    paused = str(state.get("Status") or "").lower() == "paused" or bool(state.get("Paused"))
    host_platform = plat.host_platform()
    command = _host_exec_command(
        name,
        terminal,
        shell,
        running=running,
        paused=paused,
        host_platform=host_platform,
    )

    if host_platform == "windows":
        powershell = _find_powershell()
        if powershell is None:
            raise DockerError(
                "Não foi possível abrir o terminal do PC.",
                status_code=503,
                hint=(
                    "PowerShell não foi encontrado no Windows. "
                    "Copie o comando e cole em um terminal PowerShell."
                ),
            )
        encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
        try:
            subprocess.Popen(
                [powershell, "-NoLogo", "-NoExit", "-EncodedCommand", encoded],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=plat.creation_flags_new_console(),
                close_fds=True,
                env=config.sanitized_env(),
            )
        except (OSError, ValueError) as exc:
            logger.warning("Falha ao abrir terminal do host: %s", type(exc).__name__)
            raise DockerError(
                "Não foi possível abrir o terminal do PC.",
                status_code=503,
                hint=_HOST_TERMINAL_HINT,
            ) from exc
        return {
            "ok": True,
            "message": f"Terminal aberto para o container '{name}'.",
            "command": command,
            "shell": shell,
            "hint": _HOST_TERMINAL_HINT,
        }

    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        raise DockerError(
            "Não foi possível abrir o terminal do PC.",
            status_code=503,
            hint=(
                "O DockPilot está rodando sem ambiente gráfico (ou em outro computador/container). "
                "Copie o comando e cole no seu terminal."
            ),
        )
    emulator = _find_terminal_emulator()
    if emulator is None:
        raise DockerError(
            "Não foi possível abrir o terminal do PC.",
            status_code=503,
            hint=(
                "Nenhum emulador de terminal gráfico foi encontrado no servidor "
                "(ex.: gnome-terminal, konsole, xterm). Copie o comando e cole no seu terminal."
            ),
        )
    binary, prefix = emulator
    try:
        subprocess.Popen(
            [binary, *prefix, "/bin/sh", "-c", command],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
            env=config.sanitized_env(),
        )
    except (OSError, ValueError) as exc:
        logger.warning("Falha ao abrir terminal gráfico do host: %s", type(exc).__name__)
        raise DockerError(
            "Não foi possível abrir o terminal do PC.",
            status_code=503,
            hint=_HOST_TERMINAL_HINT,
        ) from exc
    return {
        "ok": True,
        "message": f"Terminal aberto para o container '{name}'.",
        "command": command,
        "shell": shell,
        "hint": _HOST_TERMINAL_HINT,
    }


@router.get("/{name}/terminal-config")
def get_terminal_config(name: str) -> dict[str, Any]:
    name = _container_name(name)
    inspect = docker.inspect_container(name)
    profile = profiles.get(name)
    terminal, explicit = profiles.resolved_terminal(name, settings_store.load(), profile)
    state = inspect.get("State") or {}
    return {
        "name": name,
        "terminal": terminal.model_dump(mode="json"),
        "explicit": explicit,
        "running": bool(state.get("Running")),
    }


@router.put("/{name}/terminal-config")
def put_terminal_config(name: str, payload: TerminalPayload) -> dict[str, Any]:
    name = _container_name(name)
    with _container_lock(name):
        docker.inspect_container(name)
        profiles.update_terminal(name, payload.terminal)
    commands = payload.terminal.init_commands
    if commands:
        message = (
            f"{len(commands)} comando(s) de inicialização salvos. "
            "Eles serão executados sempre que o terminal deste container for aberto."
        )
    else:
        message = "Configuração de terminal salva (sem comandos de inicialização)."
    return {
        "ok": True,
        "message": message,
        "terminal": payload.terminal.model_dump(mode="json"),
        "explicit": True,
    }
