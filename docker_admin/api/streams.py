from __future__ import annotations

import asyncio
import codecs
import json
import logging
import os
import re
import signal
from typing import Any, AsyncIterator

import anyio
from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from .. import config
from .. import platform_compat as plat
from ..docker_client import _ensure_name
from ..docker_helpers import _ANSI_RE, _clean_progress, _translate_error, _truncate

router = APIRouter(prefix="/api", tags=["streams"])
logger = logging.getLogger("dockpilot.streams")

AUTH_RECHECK_INTERVAL = 5.0
HEARTBEAT_INTERVAL = 15.0
READ_CHUNK = 8192
POLL_TIMEOUT = 1.0


def _sse(event: str, data: Any) -> bytes:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n".encode("utf-8")


def _auth_context(request: Request) -> tuple[Any, str | None, str | None]:
    auth = getattr(request.app.state, "auth", None)
    state = request.scope.get("state") or {}
    return auth, state.get("auth_sid"), state.get("auth_token")


def _auth_valid(auth: Any, auth_sid: str | None, auth_token: str | None) -> bool:
    if auth is None:
        return True
    if not auth_sid:
        return False
    return auth.session_id_from_token(auth_token) == auth_sid


async def _start_process(args: list[str], *, merge_stderr: bool) -> asyncio.subprocess.Process:
    kwargs: dict[str, Any] = {}
    if plat.is_windows():
        kwargs["creationflags"] = plat.creation_flags_no_window()
    else:
        kwargs["start_new_session"] = True
    return await asyncio.create_subprocess_exec(
        config.DOCKER_BIN,
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT if merge_stderr else asyncio.subprocess.PIPE,
        env=config.sanitized_env(),
        **kwargs,
    )


async def _cleanup_process(proc: asyncio.subprocess.Process | None) -> None:
    if proc is None:
        return
    with anyio.CancelScope(shield=True):
        if proc.returncode is None:
            try:
                if plat.is_windows():
                    try:
                        plat.kill_process_tree(proc.pid)
                    except Exception:
                        pass
                    try:
                        proc.kill()
                    except (ProcessLookupError, OSError):
                        pass
                else:
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    except OSError:
                        try:
                            proc.terminate()
                        except (ProcessLookupError, OSError):
                            pass
            except Exception:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=1.5)
            except Exception:
                try:
                    if plat.is_windows():
                        proc.kill()
                    else:
                        os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, OSError):
                    try:
                        proc.kill()
                    except (ProcessLookupError, OSError):
                        pass
                try:
                    await asyncio.wait_for(proc.wait(), timeout=1.5)
                except Exception:
                    pass


def _spawn_error_event(exc: Exception) -> dict[str, str]:
    if isinstance(exc, FileNotFoundError):
        return {
            "message": "Docker CLI não encontrado.",
            "hint": plat.docker_not_found_hint(),
        }
    return {
        "message": "Não foi possível executar o Docker CLI.",
        "hint": "Verifique a instalação do Docker e a variável DOCKPILOT_DOCKER_BIN.",
    }


async def _stream_process_events(
    request: Request,
    args: list[str],
    *,
    merge_stderr: bool,
) -> AsyncIterator[bytes]:
    auth, auth_sid, auth_token = _auth_context(request)
    loop = asyncio.get_running_loop()
    revoked = asyncio.Event()
    listener = None
    if auth is not None and auth_sid:
        def _on_revoke(sid: str) -> None:
            if sid == auth_sid:
                try:
                    loop.call_soon_threadsafe(revoked.set)
                except RuntimeError:
                    pass

        listener = _on_revoke
        auth.add_listener(listener)

    proc: asyncio.subprocess.Process | None = None
    try:
        if not _auth_valid(auth, auth_sid, auth_token):
            yield _sse("end", {"reason": "auth"})
            return
        try:
            proc = await _start_process(args, merge_stderr=merge_stderr)
        except (FileNotFoundError, OSError) as exc:
            logger.warning("Falha ao iniciar stream do Docker: %s", type(exc).__name__)
            yield _sse("error", _spawn_error_event(exc))
            yield _sse("end", {"reason": "error"})
            return

        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        now = loop.time()
        last_auth = now
        last_beat = now
        ended_reason = "exit"

        while True:
            now = loop.time()
            if revoked.is_set() or now - last_auth >= AUTH_RECHECK_INTERVAL:
                if revoked.is_set() or not _auth_valid(auth, auth_sid, auth_token):
                    ended_reason = "auth"
                    break
                last_auth = now
            if now - last_beat >= HEARTBEAT_INTERVAL:
                last_beat = now
                yield b": ping\n\n"
            if proc.stdout is None:
                break
            try:
                chunk = await asyncio.wait_for(proc.stdout.read(READ_CHUNK), timeout=POLL_TIMEOUT)
            except asyncio.TimeoutError:
                continue
            if not chunk:
                break
            text = decoder.decode(chunk)
            if text:
                last_beat = loop.time()
                yield _sse("log", {"text": text})

        if ended_reason == "exit":
            rest = decoder.decode(b"", final=True)
            if rest:
                yield _sse("log", {"text": rest})
            try:
                returncode = await asyncio.wait_for(proc.wait(), timeout=5.0)
            except Exception:
                returncode = proc.returncode
            payload: dict[str, Any] = {"reason": "exit", "code": returncode}
            if not merge_stderr and returncode not in (0, None) and proc.stderr is not None:
                try:
                    err = await asyncio.wait_for(proc.stderr.read(), timeout=2.0)
                    detail = err.decode("utf-8", errors="replace").strip()
                    if detail:
                        payload["message"] = detail[:1000]
                except Exception:
                    pass
            yield _sse("end", payload)
        else:
            if ended_reason == "auth":
                yield _sse("end", {"reason": "auth"})
    finally:
        if listener is not None:
            auth.remove_listener(listener)
        await _cleanup_process(proc)


def normalize_docker_event(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    actor = raw.get("Actor") if isinstance(raw.get("Actor"), dict) else {}
    attrs = actor.get("Attributes") if isinstance(actor.get("Attributes"), dict) else {}
    action = str(raw.get("Action") or raw.get("status") or "").strip()
    if not action:
        return None
    kind = "health" if action.startswith("health_status") else "container"
    item_id = str(raw.get("id") or actor.get("ID") or "")
    name = str(attrs.get("name") or "").strip()
    if not name and attrs.get("container"):
        name = str(attrs.get("container") or "").strip()
    image = str(attrs.get("image") or raw.get("from") or "").strip()
    try:
        event_time = int(raw.get("time") or 0)
    except (TypeError, ValueError):
        event_time = 0
    return {
        "action": action,
        "kind": kind,
        "name": name,
        "id": item_id,
        "image": image,
        "time": event_time,
    }


async def _stream_docker_events(request: Request) -> AsyncIterator[bytes]:
    auth, auth_sid, auth_token = _auth_context(request)
    loop = asyncio.get_running_loop()
    revoked = asyncio.Event()
    listener = None
    if auth is not None and auth_sid:
        def _on_revoke(sid: str) -> None:
            if sid == auth_sid:
                try:
                    loop.call_soon_threadsafe(revoked.set)
                except RuntimeError:
                    pass

        listener = _on_revoke
        auth.add_listener(listener)

    proc: asyncio.subprocess.Process | None = None
    args = ["events", "--format", "{{json .}}", "--filter", "type=container"]
    try:
        if not _auth_valid(auth, auth_sid, auth_token):
            yield _sse("end", {"reason": "auth"})
            return
        try:
            proc = await _start_process(args, merge_stderr=False)
        except (FileNotFoundError, OSError) as exc:
            logger.warning("Falha ao iniciar stream de eventos do Docker: %s", type(exc).__name__)
            yield _sse("error", _spawn_error_event(exc))
            yield _sse("end", {"reason": "error"})
            return

        now = loop.time()
        last_auth = now
        last_beat = now
        ended_reason = "exit"

        while True:
            now = loop.time()
            if revoked.is_set() or now - last_auth >= AUTH_RECHECK_INTERVAL:
                if revoked.is_set() or not _auth_valid(auth, auth_sid, auth_token):
                    ended_reason = "auth"
                    break
                last_auth = now
            if now - last_beat >= HEARTBEAT_INTERVAL:
                last_beat = now
                yield b": ping\n\n"
            if proc.stdout is None:
                break
            try:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=POLL_TIMEOUT)
            except asyncio.TimeoutError:
                continue
            except (ValueError, asyncio.LimitOverrunError):
                continue
            if not line:
                break
            text = line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                raw = json.loads(text)
            except json.JSONDecodeError:
                continue
            event = normalize_docker_event(raw)
            if event is None:
                continue
            last_beat = loop.time()
            yield _sse("docker", event)

        if ended_reason == "auth":
            yield _sse("end", {"reason": "auth"})
        else:
            try:
                returncode = await asyncio.wait_for(proc.wait(), timeout=5.0)
            except Exception:
                returncode = proc.returncode
            payload: dict[str, Any] = {"reason": "exit", "code": returncode}
            if returncode not in (0, None) and proc.stderr is not None:
                try:
                    err = await asyncio.wait_for(proc.stderr.read(), timeout=2.0)
                    detail = err.decode("utf-8", errors="replace").strip()
                    if detail:
                        payload["message"] = detail[:1000]
                except Exception:
                    pass
            if returncode not in (0, None):
                yield _sse("error", {"message": "Stream de eventos do Docker encerrado.", "detail": payload.get("message", "")})
            yield _sse("end", payload)
    finally:
        if listener is not None:
            auth.remove_listener(listener)
        await _cleanup_process(proc)


_LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")
MAX_STREAM_OUTPUT = 256_000
COMMAND_QUEUE_MAXSIZE = 256
MAX_COMMAND_LINE_CHARS = 64 * 1024
MAX_COMMAND_STREAM_CHARS = 8 * 1024 * 1024


def _clean_stream_line(raw: str) -> str:
    text = _ANSI_RE.sub("", raw or "")
    return text.strip()


def _enqueue_end(queue: "asyncio.Queue[tuple[str, str | None]]", name: str) -> None:
    """Tenta inserir o marcador de fim sem bloquear nem descartar linhas.

    Se a fila estiver cheia, o consumidor detecta o encerramento pelas tasks
    concluídas (e por ``proc.returncode``) depois de drenar o conteúdo.
    """
    try:
        queue.put_nowait((name, None))
    except asyncio.QueueFull:
        pass
    except Exception:
        pass


async def _emit_command_piece(
    queue: "asyncio.Queue[tuple[str, str | None]]", name: str, piece: str
) -> None:
    line = _clean_stream_line(piece)
    if line:
        await queue.put((name, line))


async def _pump_command_stream(
    stream: asyncio.StreamReader | None,
    name: str,
    queue: "asyncio.Queue[tuple[str, str | None]]",
) -> None:
    if stream is None:
        _enqueue_end(queue, name)
        return
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    buffer = ""
    try:
        while True:
            chunk = await stream.read(READ_CHUNK)
            if not chunk:
                break
            buffer += decoder.decode(chunk)
            while True:
                match = _LINE_BREAK_RE.search(buffer)
                if match is not None and match.start() <= MAX_COMMAND_LINE_CHARS:
                    piece = buffer[: match.start()]
                    buffer = buffer[match.end() :]
                    await _emit_command_piece(queue, name, piece)
                    continue
                if len(buffer) > MAX_COMMAND_LINE_CHARS:
                    piece = buffer[:MAX_COMMAND_LINE_CHARS]
                    buffer = buffer[MAX_COMMAND_LINE_CHARS:]
                    await _emit_command_piece(queue, name, piece)
                    continue
                break
        buffer += decoder.decode(b"", final=True)
        while buffer:
            if len(buffer) > MAX_COMMAND_LINE_CHARS:
                piece = buffer[:MAX_COMMAND_LINE_CHARS]
                buffer = buffer[MAX_COMMAND_LINE_CHARS:]
            else:
                piece = buffer
                buffer = ""
            await _emit_command_piece(queue, name, piece)
    except (asyncio.CancelledError, OSError, ValueError):
        pass
    finally:
        _enqueue_end(queue, name)


async def _stream_command_progress(
    request: Request,
    args: list[str],
    *,
    success_message: str,
    output_limit: int = 12_000,
    timeout: float = 300.0,
) -> AsyncIterator[bytes]:
    """Executa um comando Docker e transmite cada linha como evento SSE.

    Emite ``event: progress`` com ``{"line": ..., "stream": "stdout"|"stderr"}``
    durante a execução e, ao final, ``event: done`` com o resultado ou
    ``event: error`` com a mensagem de falha.
    """
    auth, auth_sid, auth_token = _auth_context(request)
    loop = asyncio.get_running_loop()
    revoked = asyncio.Event()
    listener = None
    if auth is not None and auth_sid:
        def _on_revoke(sid: str) -> None:
            if sid == auth_sid:
                try:
                    loop.call_soon_threadsafe(revoked.set)
                except RuntimeError:
                    pass

        listener = _on_revoke
        auth.add_listener(listener)

    proc: asyncio.subprocess.Process | None = None
    tasks: list[asyncio.Task[None]] = []
    try:
        if not _auth_valid(auth, auth_sid, auth_token):
            yield _sse("error", {"message": "Sessão expirada.", "reason": "auth"})
            return
        try:
            proc = await _start_process(args, merge_stderr=False)
        except (FileNotFoundError, OSError) as exc:
            logger.warning("Falha ao iniciar stream do Docker: %s", type(exc).__name__)
            yield _sse("error", _spawn_error_event(exc))
            return

        queue: asyncio.Queue[tuple[str, str | None]] = asyncio.Queue(
            maxsize=COMMAND_QUEUE_MAXSIZE
        )
        streams: list[tuple[str, asyncio.StreamReader | None]] = []
        if proc.stdout is not None:
            streams.append(("stdout", proc.stdout))
        if proc.stderr is not None:
            streams.append(("stderr", proc.stderr))
        if not streams:
            streams.append(("stdout", None))
        for name, stream in streams:
            tasks.append(asyncio.create_task(_pump_command_stream(stream, name, queue)))
        active = len(tasks)

        collected: list[str] = []
        collected_chars = 0
        output_truncated = False
        stream_chars = 0
        now = loop.time()
        started_at = now
        last_auth = now
        last_beat = now
        ended_reason = "exit"

        while active > 0:
            now = loop.time()
            if revoked.is_set() or now - last_auth >= AUTH_RECHECK_INTERVAL:
                if revoked.is_set() or not _auth_valid(auth, auth_sid, auth_token):
                    ended_reason = "auth"
                    break
                last_auth = now
            if now - started_at >= timeout:
                ended_reason = "timeout"
                break
            if now - last_beat >= HEARTBEAT_INTERVAL:
                last_beat = now
                yield b": ping\n\n"
            try:
                stream_name, line = await asyncio.wait_for(queue.get(), timeout=POLL_TIMEOUT)
            except asyncio.TimeoutError:
                if proc.returncode is not None and all(task.done() for task in tasks):
                    break
                continue
            if line is None:
                active -= 1
                continue
            last_beat = loop.time()
            stream_chars += len(line) + 1
            if stream_chars > MAX_COMMAND_STREAM_CHARS:
                ended_reason = "limit"
                break
            collected.append(line)
            collected_chars += len(line) + 1
            while collected_chars > MAX_STREAM_OUTPUT and len(collected) > 1:
                removed = collected.pop(0)
                collected_chars -= len(removed) + 1
                output_truncated = True
            yield _sse("progress", {"line": line, "stream": stream_name})

        if ended_reason == "exit":
            try:
                returncode = await asyncio.wait_for(proc.wait(), timeout=5.0)
            except Exception:
                returncode = proc.returncode
            raw_output = _clean_progress("\n".join(collected))
            if returncode not in (0, None):
                err = _translate_error(raw_output, returncode)
                payload: dict[str, Any] = {"message": err.message, "code": returncode}
                if err.hint:
                    payload["hint"] = err.hint
                yield _sse("error", payload)
            else:
                output, truncated = _truncate(raw_output, output_limit, keep="tail")
                yield _sse(
                    "done",
                    {
                        "ok": True,
                        "message": success_message,
                        "output": output,
                        "truncated": bool(output_truncated or truncated),
                    },
                )
        elif ended_reason == "auth":
            yield _sse("error", {"message": "Sessão expirada.", "reason": "auth"})
        elif ended_reason == "timeout":
            yield _sse(
                "error",
                {
                    "message": "Tempo limite excedido aguardando o Docker.",
                    "hint": "A operação pode continuar em segundo plano no Docker. Tente novamente ou aumente o tempo limite.",
                },
            )
        elif ended_reason == "limit":
            yield _sse(
                "error",
                {
                    "message": "A saída do comando excedeu o limite permitido e o stream foi encerrado.",
                    "hint": "Verifique os logs do Docker para acompanhar o restante da operação.",
                },
            )
    finally:
        if listener is not None:
            auth.remove_listener(listener)
        with anyio.CancelScope(shield=True):
            for task in tasks:
                task.cancel()
            for task in tasks:
                try:
                    await task
                except BaseException:
                    pass
            await _cleanup_process(proc)


def _streaming_response(
    generator: AsyncIterator[bytes], *, background: Any = None
) -> StreamingResponse:
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
        background=background,
    )


@router.get("/containers/{name}/logs/stream")
async def stream_container_logs(
    request: Request,
    name: str,
    tail: int = Query(default=200, ge=1, le=5000),
    timestamps: bool = Query(default=False),
) -> StreamingResponse:
    safe_name = _ensure_name(name, "Nome do container")
    args = ["logs", "--follow", "--tail", str(tail)]
    if timestamps:
        args.append("--timestamps")
    args.append(safe_name)
    return _streaming_response(_stream_process_events(request, args, merge_stderr=True))


@router.get("/system/events/stream")
async def stream_system_events(request: Request) -> StreamingResponse:
    return _streaming_response(_stream_docker_events(request))
