from __future__ import annotations

import asyncio
import codecs
import json
import logging
import os
import signal
import struct
import subprocess
import threading
import time
from typing import Any

import anyio

try:
    import fcntl
    import pty
    import termios
except ImportError:
    fcntl = None
    pty = None
    termios = None

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from .. import config
from .. import platform_compat as plat
from ..auth import is_allowed_websocket_host, is_allowed_websocket_origin
from ..docker_client import DockerError, _ensure_name
from ..runtime import docker, profiles, settings_store

router = APIRouter(prefix="/api/containers", tags=["terminal"])
logger = logging.getLogger("dockpilot.terminal")

MAX_TERMINAL_SESSIONS = 4
QUEUE_MAXSIZE = 32
MAX_FRAME_BYTES = 64 * 1024
MAX_PENDING_WRITE = 256 * 1024
IDLE_TIMEOUT = 30 * 60.0
AUTH_RECHECK_INTERVAL = 5.0
PTY_READ_SIZE = 65536

_FALLBACK_SHELLS = ("/bin/bash", "/bin/sh", "/bin/ash", "/bin/zsh")
_CYAN = "\x1b[38;2;224;164;88m"
_GREEN = "\x1b[38;2;78;203;140m"
_YELLOW = "\x1b[38;2;233;184;79m"
_RED = "\x1b[38;2;230;106;92m"
_DIM = "\x1b[2m"
_BOLD = "\x1b[1m"
_RESET = "\x1b[0m"


class _SessionLimiter:

    def __init__(self, limit: int = MAX_TERMINAL_SESSIONS) -> None:
        self.limit = max(1, int(limit))
        self._active = 0
        self._lock = threading.Lock()

    def acquire(self) -> bool:
        with self._lock:
            if self._active >= self.limit:
                return False
            self._active += 1
            return True

    def release(self) -> None:
        with self._lock:
            if self._active > 0:
                self._active -= 1

    @property
    def active(self) -> int:
        with self._lock:
            return self._active


terminal_sessions = _SessionLimiter()


def _set_winsize(fd: int, rows: int, cols: int) -> None:
    rows = max(2, min(int(rows), 500))
    cols = max(2, min(int(cols), 1000))
    if fcntl is None or termios is None:
        return
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def _build_exec_args(name: str, shell: str, terminal) -> list[str]:
    exec_args = [
        config.DOCKER_BIN,
        "exec",
        "-it",
        "-e",
        "TERM=xterm-256color",
        "-e",
        "COLORTERM=truecolor",
    ]
    for key, value in terminal.env.items():
        exec_args += ["-e", f"{key}={value}"]
    if terminal.working_dir:
        exec_args += ["-w", terminal.working_dir]
    exec_args += [name, shell]
    return exec_args


def _build_shell_env() -> dict[str, str]:
    return config.sanitized_env(
        {
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
        }
    )


def _banner_bytes(name: str, shell: str, warning: str, terminal) -> bytes:
    lines = [
        "",
        f"{_CYAN}● DockPilot{_RESET} {_DIM}·{_RESET} terminal em {_BOLD}{name}{_RESET} "
        f"{_DIM}({shell}){_RESET}",
    ]
    if warning:
        lines.append(f"{_YELLOW}⚠ {warning}{_RESET}")
    commands = list(terminal.init_commands)
    if commands and terminal.run_init:
        lines.append(
            f"{_GREEN}▸ Executando {len(commands)} comando(s) de inicialização...{_RESET}"
        )
        for command in commands:
            preview = command if len(command) <= 160 else command[:157] + "..."
            lines.append(f"{_DIM}  $ {preview}{_RESET}")
    elif commands:
        lines.append(
            f"{_DIM}▸ {len(commands)} comando(s) de inicialização salvos, mas desativados para este perfil.{_RESET}"
        )
    lines.append("")
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


async def _run_cleanup_in_thread(func, *args) -> None:
    loop = asyncio.get_running_loop()
    future = loop.run_in_executor(None, func, *args)
    cancellation: asyncio.CancelledError | None = None
    while True:
        try:
            with anyio.CancelScope(shield=True):
                await asyncio.shield(future)
            break
        except asyncio.CancelledError as exc:
            if cancellation is None:
                cancellation = exc
            if future.done():
                break
    if cancellation is not None:
        raise cancellation


async def _probe(args: list[str], timeout: float = 8.0) -> tuple[int, str, str]:
    subprocess_kwargs: dict[str, Any] = {}
    if plat.is_windows():
        subprocess_kwargs["creationflags"] = plat.creation_flags_no_window()
    else:
        subprocess_kwargs["start_new_session"] = True
    try:
        proc = await asyncio.create_subprocess_exec(
            config.DOCKER_BIN,
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=config.sanitized_env(),
            **subprocess_kwargs,
        )
    except FileNotFoundError:
        return 127, "", "Docker CLI não encontrado."
    except OSError:
        return 126, "", "Falha ao executar o Docker CLI."
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        if plat.is_windows():
            try:
                proc.kill()
            except (ProcessLookupError, OSError):
                pass
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
        try:
            await proc.wait()
        except Exception:
            pass
        return 124, "", "Tempo esgotado."
    return (
        proc.returncode or 0,
        out.decode("utf-8", errors="replace"),
        err.decode("utf-8", errors="replace"),
    )


async def _choose_shell(name: str, preferred: str) -> tuple[str, str]:
    warning = ""
    if preferred:
        code, _, _ = await _probe(["exec", name, "test", "-x", preferred])
        if code == 0:
            return preferred, ""
        warning = (
            f"O shell configurado ({preferred}) não existe neste container; "
            "usando um shell alternativo."
        )
    for candidate in _FALLBACK_SHELLS:
        code, _, _ = await _probe(["exec", name, "test", "-x", candidate])
        if code == 0:
            return candidate, warning
    return "/bin/sh", warning


async def _fail(websocket: WebSocket, message: str, code: int) -> None:
    try:
        text = f"\r\n{_RED}✖ {message}{_RESET}\r\n"
        await websocket.send_bytes(text.encode("utf-8"))
    except Exception:
        pass
    try:
        await websocket.close(code=code)
    except Exception:
        pass


def _origin_host_allowed(websocket: WebSocket) -> bool:
    host = websocket.headers.get("host")
    origin = websocket.headers.get("origin")
    return is_allowed_websocket_host(host) and is_allowed_websocket_origin(origin, host)


@router.websocket("/{name}/terminal/ws")
async def terminal_ws(websocket: WebSocket, name: str) -> None:
    if not _origin_host_allowed(websocket):
        try:
            await websocket.close(code=1008)
        except Exception:
            pass
        return

    await websocket.accept()

    try:
        name = _ensure_name(name, "Nome do container")
    except DockerError:
        await _fail(websocket, "Nome de container inválido.", 4400)
        return

    scope_state = websocket.scope.get("state") or {}
    auth_sid = scope_state.get("auth_sid")
    auth_token = scope_state.get("auth_token")
    auth_cfg = getattr(websocket.app.state, "auth", None)
    if auth_cfg is not None:
        if not auth_sid or auth_cfg.session_id_from_token(auth_token) != auth_sid:
            await _fail(websocket, "Sessão expirada. Faça login novamente.", 4401)
            return

    if not terminal_sessions.acquire():
        await _fail(
            websocket,
            "Limite de sessões de terminal simultâneas atingido. Feche outro terminal e tente novamente.",
            4429,
        )
        return

    try:
        await _handle_session(
            websocket, name, auth_cfg=auth_cfg, auth_sid=auth_sid, auth_token=auth_token
        )
    finally:
        terminal_sessions.release()


async def _handle_session(
    websocket: WebSocket,
    name: str,
    *,
    auth_cfg,
    auth_sid: str | None,
    auth_token: str | None,
) -> None:
    loop = asyncio.get_running_loop()
    revoked = asyncio.Event()
    listener = None
    if auth_cfg is not None and auth_sid:
        def _on_revoke(sid: str) -> None:
            if sid == auth_sid:
                try:
                    loop.call_soon_threadsafe(revoked.set)
                except RuntimeError:
                    pass

        listener = _on_revoke
        auth_cfg.add_listener(listener)

    cols = _safe_int(websocket.query_params.get("cols"), 100, 20, 400)
    rows = _safe_int(websocket.query_params.get("rows"), 30, 5, 200)

    try:
        inspect = await asyncio.to_thread(docker.inspect_container, name)
    except DockerError as exc:
        await _fail(websocket, exc.message, 4404 if exc.status_code == 404 else 4500)
        if listener is not None:
            auth_cfg.remove_listener(listener)
        return

    state = inspect.get("State") or {}
    if not state.get("Running"):
        await _fail(
            websocket,
            f"O container '{name}' não está em execução. Inicie-o antes de abrir o terminal.",
            4409,
        )
        if listener is not None:
            auth_cfg.remove_listener(listener)
        return

    settings = settings_store.load()
    profile = profiles.get(name)
    terminal, _ = profiles.resolved_terminal(name, settings, profile)
    shell, warning = await _choose_shell(name, terminal.shell)
    exec_args = _build_exec_args(name, shell, terminal)
    shell_env = _build_shell_env()
    banner = _banner_bytes(name, shell, warning, terminal)

    if plat.is_windows():
        try:
            await _handle_windows_session(
                websocket,
                name=name,
                exec_args=exec_args,
                shell_env=shell_env,
                banner=banner,
                terminal=terminal,
                rows=rows,
                cols=cols,
                auth_cfg=auth_cfg,
                auth_sid=auth_sid,
                auth_token=auth_token,
                revoked=revoked,
                loop=loop,
            )
        finally:
            if listener is not None:
                auth_cfg.remove_listener(listener)
        return

    if pty is None:
        await _fail(websocket, "Não foi possível criar o terminal (PTY).", 4500)
        if listener is not None:
            auth_cfg.remove_listener(listener)
        return
    try:
        master_fd, slave_fd = pty.openpty()
    except OSError as exc:
        logger.warning("Falha ao criar PTY do terminal: %s", type(exc).__name__)
        await _fail(websocket, "Não foi possível criar o terminal (PTY).", 4500)
        if listener is not None:
            auth_cfg.remove_listener(listener)
        return

    _set_winsize(master_fd, rows, cols)
    try:
        os.set_blocking(master_fd, False)
    except OSError:
        pass

    def _preexec() -> None:
        try:
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        except OSError:
            pass

    try:
        proc = subprocess.Popen(
            exec_args,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            close_fds=True,
            start_new_session=True,
            preexec_fn=_preexec,
            env=shell_env,
            cwd=str(config.BASE_DIR),
        )
    except Exception as exc:
        logger.warning("Falha ao iniciar terminal do container: %s", type(exc).__name__)
        os.close(master_fd)
        os.close(slave_fd)
        await _fail(websocket, "Não foi possível iniciar o terminal.", 4500)
        if listener is not None:
            auth_cfg.remove_listener(listener)
        return

    os.close(slave_fd)

    commands = list(terminal.init_commands)
    try:
        await websocket.send_bytes(banner)
    except Exception:
        await _run_cleanup_in_thread(_cleanup, master_fd, proc)
        if listener is not None:
            auth_cfg.remove_listener(listener)
        return
    except BaseException:
        await _run_cleanup_in_thread(_cleanup, master_fd, proc)
        if listener is not None:
            auth_cfg.remove_listener(listener)
        raise

    queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=QUEUE_MAXSIZE)
    eof_sent = False
    reader_paused = False
    pending_out = bytearray()
    writer_registered = False
    write_space = asyncio.Event()
    write_space.set()
    send_lock = asyncio.Lock()
    activity = [time.monotonic()]

    def _pause_reader() -> None:
        nonlocal reader_paused
        if reader_paused:
            return
        try:
            loop.remove_reader(master_fd)
        except Exception:
            pass
        reader_paused = True

    def _resume_reader() -> None:
        nonlocal reader_paused
        if not reader_paused or eof_sent:
            return
        try:
            loop.add_reader(master_fd, _on_readable)
            reader_paused = False
        except Exception:
            pass

    def _on_readable() -> None:
        nonlocal eof_sent
        if eof_sent:
            return
        if queue.full():
            _pause_reader()
            return
        try:
            chunk = os.read(master_fd, PTY_READ_SIZE)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            chunk = b""
        if chunk:
            try:
                queue.put_nowait(chunk)
            except asyncio.QueueFull:
                _pause_reader()
                return
            if queue.full():
                _pause_reader()
        else:
            eof_sent = True
            try:
                loop.remove_reader(master_fd)
            except Exception:
                pass
            try:
                queue.put_nowait(None)
            except asyncio.QueueFull:
                _pause_reader()

    def _on_writable() -> None:
        nonlocal writer_registered
        while pending_out:
            try:
                written = os.write(master_fd, pending_out)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                pending_out.clear()
                break
            if written <= 0:
                break
            del pending_out[:written]
        if writer_registered:
            try:
                loop.remove_writer(master_fd)
            except Exception:
                pass
            writer_registered = False
        write_space.set()

    async def write_pty(data: bytes) -> None:
        nonlocal writer_registered
        if not data:
            return
        while pending_out and len(pending_out) + len(data) > MAX_PENDING_WRITE:
            write_space.clear()
            await write_space.wait()
        pending_out.extend(data)
        if not writer_registered:
            try:
                loop.add_writer(master_fd, _on_writable)
                writer_registered = True
            except Exception:
                pass

    try:
        loop.add_reader(master_fd, _on_readable)

        async def sender() -> int:
            while True:
                chunk = await queue.get()
                if chunk is None:
                    return 1000
                if reader_paused and not queue.full() and not eof_sent:
                    _resume_reader()
                async with send_lock:
                    await websocket.send_bytes(chunk)

        async def receiver() -> int | None:
            while True:
                message = await websocket.receive()
                activity[0] = time.monotonic()
                if message.get("type") == "websocket.disconnect":
                    return None
                raw_bytes = message.get("bytes")
                if raw_bytes is not None:
                    if len(raw_bytes) > MAX_FRAME_BYTES:
                        return 1009
                    if raw_bytes:
                        await write_pty(raw_bytes)
                    continue
                text = message.get("text")
                if text is None:
                    continue
                if len(text.encode("utf-8", "ignore")) > MAX_FRAME_BYTES:
                    return 1009
                if not text:
                    continue
                try:
                    payload: dict[str, Any] = json.loads(text)
                except (json.JSONDecodeError, TypeError):
                    await write_pty(text.encode("utf-8"))
                    continue
                if not isinstance(payload, dict):
                    continue
                kind = payload.get("type")
                if kind == "input":
                    data = str(payload.get("data") or "")
                    if data:
                        await write_pty(data.encode("utf-8"))
                elif kind == "resize":
                    try:
                        _set_winsize(
                            master_fd,
                            int(payload.get("rows", rows)),
                            int(payload.get("cols", cols)),
                        )
                    except (OSError, ValueError, TypeError):
                        pass
                elif kind == "ping":
                    try:
                        async with send_lock:
                            await websocket.send_bytes(b"")
                    except Exception:
                        return None

        async def init_writer() -> None:
            if not (commands and terminal.run_init):
                return
            await asyncio.sleep(0.3)
            script = "\n".join(commands) + "\n"
            try:
                await write_pty(script.encode("utf-8"))
            except Exception:
                pass

        async def auth_watcher() -> int:
            while True:
                if auth_cfg is not None:
                    if revoked.is_set() or auth_cfg.session_id_from_token(auth_token) != auth_sid:
                        return 4401
                now = time.monotonic()
                elapsed = now - activity[0]
                if IDLE_TIMEOUT > 0 and elapsed >= IDLE_TIMEOUT:
                    return 4408
                wait_time = AUTH_RECHECK_INTERVAL
                if IDLE_TIMEOUT > 0:
                    wait_time = min(wait_time, max(0.01, IDLE_TIMEOUT - elapsed))
                try:
                    await asyncio.wait_for(revoked.wait(), timeout=max(0.01, wait_time))
                except asyncio.TimeoutError:
                    pass
                except asyncio.CancelledError:
                    raise
                else:
                    if auth_cfg is None:
                        revoked.clear()

        sender_task = asyncio.create_task(sender())
        receiver_task = asyncio.create_task(receiver())
        auth_task = asyncio.create_task(auth_watcher())
        init_task = asyncio.create_task(init_writer())
        tasks = (sender_task, receiver_task, auth_task, init_task)
        close_code = 1000
        try:
            done, _pending = await asyncio.wait(
                {sender_task, receiver_task, auth_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in done:
                try:
                    result = task.result()
                except (WebSocketDisconnect, RuntimeError, asyncio.CancelledError, OSError):
                    result = None
                if isinstance(result, int) and (result != 1000 or close_code == 1000):
                    close_code = result
            if close_code == 1000:
                for task in done:
                    if task is auth_task:
                        try:
                            code = task.result()
                        except Exception:
                            code = None
                        if isinstance(code, int):
                            close_code = code
        finally:
            with anyio.CancelScope(shield=True):
                try:
                    pending_tasks = [task for task in tasks if not task.done()]
                    for task in pending_tasks:
                        task.cancel()
                    if pending_tasks:
                        await asyncio.gather(*pending_tasks, return_exceptions=True)
                    if websocket.client_state == WebSocketState.CONNECTED:
                        try:
                            await websocket.close(code=close_code)
                        except Exception:
                            pass
                finally:
                    try:
                        loop.remove_reader(master_fd)
                    except Exception:
                        pass
                    if writer_registered:
                        try:
                            loop.remove_writer(master_fd)
                        except Exception:
                            pass
                    pending_out.clear()
                    await _run_cleanup_in_thread(_cleanup, master_fd, proc)
    finally:
        if listener is not None:
            auth_cfg.remove_listener(listener)


def _load_winpty():
    try:
        from winpty import PtyProcess
    except Exception as exc:
        raise RuntimeError("pywinpty não está instalado.") from exc
    return PtyProcess


def _cleanup_windows_session(proc) -> None:
    try:
        if proc.isalive():
            proc.terminate(force=True)
    except Exception:
        pass
    try:
        proc.close(force=True)
    except Exception:
        pass
    try:
        if proc.isalive():
            plat.kill_process_tree(proc.pid)
    except Exception:
        pass


async def _handle_windows_session(
    websocket: WebSocket,
    *,
    name: str,
    exec_args: list[str],
    shell_env: dict[str, str],
    banner: bytes,
    terminal,
    rows: int,
    cols: int,
    auth_cfg,
    auth_sid: str | None,
    auth_token: str | None,
    revoked: asyncio.Event,
    loop: asyncio.AbstractEventLoop,
) -> None:
    try:
        pty_process_cls = _load_winpty()
    except RuntimeError as exc:
        logger.warning("Terminal web indisponível: %s", exc)
        await _fail(
            websocket,
            "Terminal web indisponível no Windows (instale pywinpty).",
            4500,
        )
        return

    try:
        proc = pty_process_cls.spawn(
            exec_args,
            cwd=str(config.BASE_DIR),
            env=shell_env,
            dimensions=(rows, cols),
        )
    except Exception as exc:
        logger.warning("Falha ao iniciar terminal do container: %s", type(exc).__name__)
        await _fail(websocket, "Não foi possível iniciar o terminal.", 4500)
        return

    try:
        await websocket.send_bytes(banner)
    except Exception:
        await _run_cleanup_in_thread(_cleanup_windows_session, proc)
        return
    except BaseException:
        await _run_cleanup_in_thread(_cleanup_windows_session, proc)
        raise

    queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=QUEUE_MAXSIZE)
    slots = threading.Semaphore(max(1, QUEUE_MAXSIZE - 1))
    stop_reader = threading.Event()
    eof_sent = False
    send_lock = asyncio.Lock()
    write_lock = asyncio.Lock()
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    activity = [time.monotonic()]

    def _enqueue_chunk(data: str) -> None:
        if stop_reader.is_set() or eof_sent:
            slots.release()
            return
        try:
            queue.put_nowait(data)
        except asyncio.QueueFull:
            slots.release()

    def _enqueue_eof() -> None:
        nonlocal eof_sent
        if eof_sent or stop_reader.is_set():
            return
        eof_sent = True
        try:
            queue.put_nowait(None)
        except asyncio.QueueFull:
            pass

    def _reader_loop() -> None:
        while not stop_reader.is_set():
            acquired = False
            while not stop_reader.is_set():
                if slots.acquire(timeout=0.2):
                    acquired = True
                    break
            if not acquired:
                return
            if stop_reader.is_set():
                slots.release()
                return
            try:
                data = proc.read(PTY_READ_SIZE)
            except EOFError:
                slots.release()
                try:
                    loop.call_soon_threadsafe(_enqueue_eof)
                except RuntimeError:
                    pass
                return
            except Exception:
                slots.release()
                try:
                    loop.call_soon_threadsafe(_enqueue_eof)
                except RuntimeError:
                    pass
                return
            if not data:
                slots.release()
                continue
            try:
                loop.call_soon_threadsafe(_enqueue_chunk, data)
            except RuntimeError:
                slots.release()
                return

    reader = threading.Thread(
        target=_reader_loop,
        daemon=True,
        name="dockpilot-winpty-reader",
    )
    reader.start()

    async def write_pty_text(text: str) -> None:
        if not text:
            return
        async with write_lock:
            try:
                await asyncio.to_thread(proc.write, text)
            except Exception:
                pass

    async def write_pty(data: bytes) -> None:
        text = decoder.decode(data, final=False)
        await write_pty_text(text)

    try:
        async def sender() -> int:
            while True:
                chunk = await queue.get()
                if chunk is None:
                    return 1000
                slots.release()
                async with send_lock:
                    await websocket.send_bytes(chunk.encode("utf-8", "replace"))

        async def receiver() -> int | None:
            while True:
                message = await websocket.receive()
                activity[0] = time.monotonic()
                if message.get("type") == "websocket.disconnect":
                    return None
                raw_bytes = message.get("bytes")
                if raw_bytes is not None:
                    if len(raw_bytes) > MAX_FRAME_BYTES:
                        return 1009
                    if raw_bytes:
                        await write_pty(raw_bytes)
                    continue
                text = message.get("text")
                if text is None:
                    continue
                if len(text.encode("utf-8", "ignore")) > MAX_FRAME_BYTES:
                    return 1009
                if not text:
                    continue
                try:
                    payload: dict[str, Any] = json.loads(text)
                except (json.JSONDecodeError, TypeError):
                    await write_pty_text(text)
                    continue
                if not isinstance(payload, dict):
                    continue
                kind = payload.get("type")
                if kind == "input":
                    data = str(payload.get("data") or "")
                    if data:
                        await write_pty_text(data)
                elif kind == "resize":
                    try:
                        new_rows = max(2, min(int(payload.get("rows", rows)), 500))
                        new_cols = max(2, min(int(payload.get("cols", cols)), 1000))
                        await asyncio.to_thread(proc.setwinsize, new_rows, new_cols)
                    except (TypeError, ValueError, OSError):
                        pass
                    except Exception:
                        pass
                elif kind == "ping":
                    try:
                        async with send_lock:
                            await websocket.send_bytes(b"")
                    except Exception:
                        return None

        async def init_writer() -> None:
            commands = list(terminal.init_commands)
            if not (commands and terminal.run_init):
                return
            await asyncio.sleep(0.3)
            script = "\n".join(commands) + "\n"
            try:
                await write_pty_text(script)
            except Exception:
                pass

        async def auth_watcher() -> int:
            while True:
                if auth_cfg is not None:
                    if revoked.is_set() or auth_cfg.session_id_from_token(auth_token) != auth_sid:
                        return 4401
                now = time.monotonic()
                elapsed = now - activity[0]
                if IDLE_TIMEOUT > 0 and elapsed >= IDLE_TIMEOUT:
                    return 4408
                wait_time = AUTH_RECHECK_INTERVAL
                if IDLE_TIMEOUT > 0:
                    wait_time = min(wait_time, max(0.01, IDLE_TIMEOUT - elapsed))
                try:
                    await asyncio.wait_for(revoked.wait(), timeout=max(0.01, wait_time))
                except asyncio.TimeoutError:
                    pass
                except asyncio.CancelledError:
                    raise
                else:
                    if auth_cfg is None:
                        revoked.clear()

        sender_task = asyncio.create_task(sender())
        receiver_task = asyncio.create_task(receiver())
        auth_task = asyncio.create_task(auth_watcher())
        init_task = asyncio.create_task(init_writer())
        tasks = (sender_task, receiver_task, auth_task, init_task)
        close_code = 1000
        try:
            done, _pending = await asyncio.wait(
                {sender_task, receiver_task, auth_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in done:
                try:
                    result = task.result()
                except (WebSocketDisconnect, RuntimeError, asyncio.CancelledError, OSError):
                    result = None
                if isinstance(result, int) and (result != 1000 or close_code == 1000):
                    close_code = result
            if close_code == 1000:
                for task in done:
                    if task is auth_task:
                        try:
                            code = task.result()
                        except Exception:
                            code = None
                        if isinstance(code, int):
                            close_code = code
        finally:
            with anyio.CancelScope(shield=True):
                try:
                    pending_tasks = [task for task in tasks if not task.done()]
                    for task in pending_tasks:
                        task.cancel()
                    if pending_tasks:
                        await asyncio.gather(*pending_tasks, return_exceptions=True)
                    if websocket.client_state == WebSocketState.CONNECTED:
                        try:
                            await websocket.close(code=close_code)
                        except Exception:
                            pass
                finally:
                    stop_reader.set()
                    await _run_cleanup_in_thread(_cleanup_windows_session, proc)
    finally:
        stop_reader.set()


def _cleanup(master_fd: int, proc: subprocess.Popen[bytes]) -> None:
    try:
        os.close(master_fd)
    except OSError:
        pass
    if proc.poll() is None:
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass
    else:
        try:
            proc.wait(timeout=0.1)
        except Exception:
            pass


def _safe_int(value: str | None, default: int, minimum: int, maximum: int) -> int:
    try:
        number = int(str(value))
    except (TypeError, ValueError):
        return default
    return max(minimum, min(number, maximum))
