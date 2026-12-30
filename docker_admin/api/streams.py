from __future__ import annotations

import asyncio
import codecs
import json
import logging
import os
import signal
from typing import Any, AsyncIterator

import anyio
from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from .. import config
from .. import platform_compat as plat
from ..docker_client import _ensure_name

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


def _streaming_response(generator: AsyncIterator[bytes]) -> StreamingResponse:
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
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
