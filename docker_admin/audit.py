from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from . import config

logger = logging.getLogger("dockpilot.audit")

MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
MAX_PATH_LENGTH = 512
MAX_TARGET_LENGTH = 200
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _now_iso(now: datetime | None = None) -> str:
    current = now or datetime.now(timezone.utc)
    return current.astimezone(timezone.utc).isoformat(timespec="seconds")


def _clean_text(value: Any, *, limit: int, decode: bool = False) -> str:
    text = str(value or "")
    if decode:
        try:
            text = unquote(text)
        except Exception:
            pass
    text = _CONTROL_RE.sub("", text).strip()
    if len(text) > limit:
        text = text[:limit]
    return text


def _clean_path(value: Any) -> str:
    text = str(value or "")
    text = _CONTROL_RE.sub("", text).strip()
    if len(text) > MAX_PATH_LENGTH:
        text = text[:MAX_PATH_LENGTH]
    return text


def describe_action(method: str, path: str) -> tuple[str, str]:
    verb = str(method or "").upper()
    clean_path = _clean_path(path)
    parts = [part for part in clean_path.split("/") if part]
    if not parts or parts[0] != "api":
        return f"http.{verb.lower()}", ""
    if len(parts) >= 2 and parts[1] == "containers":
        if len(parts) == 2:
            return ("container.create" if verb == "POST" else "container.request"), ""
        if len(parts) >= 3 and parts[2] == "bulk":
            return "container.bulk", "containers"
        name = _clean_text(parts[2], limit=MAX_TARGET_LENGTH, decode=True)
        if len(parts) == 3 and verb == "DELETE":
            return "container.remove", name
        if len(parts) == 4 and parts[3] == "config" and verb == "PUT":
            return "container.update", name
        if len(parts) == 4 and parts[3] == "terminal-config" and verb == "PUT":
            return "container.terminal.update", name
        if len(parts) == 4 and parts[3] == "exec" and verb == "POST":
            return "container.exec", name
        if len(parts) == 4 and parts[3] == "open-terminal" and verb == "POST":
            return "container.terminal.open", name
        if len(parts) == 5 and parts[3] == "action" and verb == "POST":
            action = _clean_text(parts[4], limit=64, decode=True).lower()
            return f"container.{action or 'action'}", name
        if len(parts) == 4 and parts[3] == "files" and verb == "DELETE":
            return "container.file.delete", name
        if len(parts) == 5 and parts[3] == "files":
            sub = _clean_text(parts[4], limit=64, decode=True).lower()
            if sub == "content" and verb == "PUT":
                return "container.file.write", name
            if sub == "upload" and verb == "POST":
                return "container.file.upload", name
            if sub == "archive" and verb == "POST":
                return "container.file.archive", name
            if sub == "create" and verb == "POST":
                return "container.file.create", name
            if sub == "rename" and verb == "POST":
                return "container.file.rename", name
            if sub == "move" and verb == "POST":
                return "container.file.move", name
            if sub == "delete" and verb == "POST":
                return "container.file.delete", name
            return f"container.file.{sub or verb.lower()}", name
        return f"container.{verb.lower()}", name
    if len(parts) >= 2 and parts[1] == "system":
        if len(parts) == 3 and parts[2] == "settings" and verb == "PUT":
            return "settings.update", "settings"
        if len(parts) == 3 and parts[2] == "cleanup" and verb == "POST":
            return "system.cleanup", "system"
        if len(parts) == 3 and parts[2] == "restore" and verb == "POST":
            return "system.restore", "backup"
        if len(parts) == 3 and parts[2] == "audit" and verb == "DELETE":
            return "audit.clear", "audit"
        return f"system.{verb.lower()}", "system"
    if len(parts) >= 2 and parts[1] == "apps":
        if len(parts) == 2:
            return "app.list", "apps"
        target = _clean_text(parts[2], limit=MAX_TARGET_LENGTH, decode=True)
        return "app.view", target
    if len(parts) >= 2 and parts[1] == "images":
        if len(parts) == 4 and parts[2] == "contexts":
            if parts[3] == "upload" and verb == "POST":
                return "image.context.upload", "images"
            if parts[3] == "git" and verb == "POST":
                return "image.context.git", "images"
            if verb == "DELETE":
                return "image.context.delete", "images"
        if len(parts) == 4 and parts[3] == "stream" and verb == "POST":
            action = _clean_text(parts[2], limit=64, decode=True).lower()
            return f"image.{action or 'action'}", "images"
        if len(parts) == 3 and verb == "POST":
            action = _clean_text(parts[2], limit=64, decode=True).lower()
            return f"image.{action or 'action'}", "images"
        return f"image.{verb.lower()}", "images"
    if len(parts) >= 2 and parts[1] in ("volumes", "networks"):
        resource = "volume" if parts[1] == "volumes" else "network"
        if len(parts) == 2 and verb == "POST":
            return f"{resource}.create", resource
        if len(parts) == 3 and parts[2] == "prune" and verb == "POST":
            return f"{resource}.prune", resource
        if len(parts) == 3 and verb == "DELETE":
            target = _clean_text(parts[2], limit=MAX_TARGET_LENGTH, decode=True)
            return f"{resource}.remove", target
        return f"{resource}.{verb.lower()}", resource
    if len(parts) >= 2 and parts[1] == "profiles":
        if len(parts) == 3:
            target = _clean_text(parts[2], limit=MAX_TARGET_LENGTH, decode=True)
            return f"profile.{verb.lower()}", target
        return f"profile.{verb.lower()}", "profiles"
    target = _clean_text(clean_path.removeprefix("/api/"), limit=MAX_TARGET_LENGTH)
    return f"api.{verb.lower()}", target


def build_entry(
    method: str,
    path: str,
    status: int,
    *,
    actor: str = "",
    remote: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    verb = str(method or "").upper()
    clean_path = _clean_path(path)
    action, target = describe_action(verb, clean_path)
    code = int(status or 0)
    entry: dict[str, Any] = {
        "timestamp": _now_iso(now),
        "action": action,
        "method": verb,
        "path": clean_path,
        "target": target,
        "status": code,
        "outcome": "success" if 200 <= code < 400 else "error",
        "actor": _clean_text(actor, limit=128),
    }
    cleaned_remote = _clean_text(remote, limit=128)
    if cleaned_remote:
        entry["remote"] = cleaned_remote
    return entry


class AuditLog:
    def __init__(self, path: Path | str | None = None) -> None:
        self._path = Path(path) if path is not None else None
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._path if self._path is not None else config.AUDIT_FILE

    def _read_valid_locked(self) -> list[dict[str, Any]]:
        target = self.path
        entries: list[dict[str, Any]] = []
        skipped = 0
        try:
            with target.open("r", encoding="utf-8") as handle:
                for line in handle:
                    text = line.strip()
                    if not text:
                        continue
                    try:
                        item = json.loads(text)
                    except (TypeError, ValueError):
                        skipped += 1
                        continue
                    if not isinstance(item, dict):
                        skipped += 1
                        continue
                    entries.append(item)
        except FileNotFoundError:
            return []
        if skipped:
            logger.warning(
                "Registro de auditoria em %s ignorou %s linha(s) inválida(s).",
                target,
                skipped,
            )
        return entries

    def _write_entries_locked(self, entries: list[dict[str, Any]]) -> None:
        target = self.path
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                for entry in entries:
                    handle.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")))
                    handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, target)
        finally:
            try:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
            except OSError:
                pass

    def append(self, entry: dict[str, Any], *, max_entries: int = 1000) -> bool:
        if not isinstance(entry, dict):
            return False
        try:
            limit = max(1, int(max_entries))
        except (TypeError, ValueError):
            limit = 1000
        with self._lock:
            try:
                entries = self._read_valid_locked()
                entries.append(dict(entry))
                if len(entries) > limit:
                    entries = entries[-limit:]
                self._write_entries_locked(entries)
                return True
            except Exception as exc:
                logger.warning(
                    "Não foi possível gravar o registro de auditoria em %s (%s).",
                    self.path,
                    type(exc).__name__,
                )
                return False

    def record(self, entry: dict[str, Any], *, max_entries: int = 1000) -> bool:
        try:
            return self.append(entry, max_entries=max_entries)
        except Exception as exc:
            logger.warning("Falha inesperada ao registrar auditoria (%s).", type(exc).__name__)
            return False

    def list(self, limit: int = 200) -> tuple[list[dict[str, Any]], int]:
        try:
            max_items = max(1, int(limit))
        except (TypeError, ValueError):
            max_items = 200
        with self._lock:
            try:
                entries = self._read_valid_locked()
            except Exception as exc:
                logger.warning(
                    "Não foi possível ler o registro de auditoria em %s (%s).",
                    self.path,
                    type(exc).__name__,
                )
                entries = []
        total = len(entries)
        newest_first = list(reversed(entries))
        return newest_first[:max_items], total

    def clear(self) -> int:
        with self._lock:
            try:
                entries = self._read_valid_locked()
                removed = len(entries)
                self._write_entries_locked([])
                return removed
            except Exception as exc:
                logger.warning(
                    "Não foi possível limpar o registro de auditoria em %s (%s).",
                    self.path,
                    type(exc).__name__,
                )
                return 0


audit_log = AuditLog()

AUTH_ACTIONS = frozenset(
    {
        "auth.login",
        "auth.login.failed",
        "auth.login.blocked",
        "auth.logout",
    }
)
_AUTH_DEFAULT_PATHS = {
    "auth.login": "/api/auth/login",
    "auth.login.failed": "/api/auth/login",
    "auth.login.blocked": "/api/auth/login",
    "auth.logout": "/api/auth/logout",
}
MAX_AUTH_ACTOR_LENGTH = 128
MAX_AUTH_REASON_LENGTH = 64
MAX_USER_AGENT_LENGTH = 256


def _load_audit_settings() -> tuple[bool, int]:
    store = None
    try:
        from .api import system as system_api

        store = getattr(system_api, "settings_store", None)
    except Exception:
        store = None
    if store is None:
        try:
            from . import runtime

            store = runtime.settings_store
        except Exception:
            return True, 1000
    try:
        settings = store.load()
        return bool(settings.audit_enabled), int(settings.audit_max_entries)
    except Exception:
        return True, 1000


def _request_client_host(request: Any) -> str:
    client = getattr(request, "client", None)
    return str(getattr(client, "host", "") or "") if client is not None else ""


def _request_header(request: Any, name: str) -> str:
    headers = getattr(request, "headers", None)
    if headers is None:
        return ""
    try:
        return str(headers.get(name, "") or "")
    except Exception:
        return ""


def _request_path(request: Any) -> str:
    url = getattr(request, "url", None)
    return str(getattr(url, "path", "") or "") if url is not None else ""


def build_auth_entry(
    action: str,
    *,
    status: int = 0,
    outcome: str | None = None,
    actor: str = "",
    remote: str = "",
    target: str = "",
    reason: str = "",
    path: str = "",
    method: str = "POST",
    user_agent: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    clean_action = _clean_text(action, limit=64)
    clean_path = _clean_path(path or _AUTH_DEFAULT_PATHS.get(clean_action, ""))
    clean_path = clean_path.split("?", 1)[0].split("#", 1)[0]
    verb = str(method or "POST").upper()[:16]
    try:
        code = int(status or 0)
    except (TypeError, ValueError):
        code = 0
    if outcome is None:
        if clean_action in ("auth.login", "auth.logout") and 200 <= code < 400:
            clean_outcome = "success"
        else:
            clean_outcome = "error"
    else:
        clean_outcome = "success" if str(outcome).strip().lower() == "success" else "error"
    entry: dict[str, Any] = {
        "timestamp": _now_iso(now),
        "action": clean_action,
        "method": verb,
        "path": clean_path,
        "target": _clean_text(target, limit=MAX_TARGET_LENGTH),
        "status": code,
        "outcome": clean_outcome,
        "actor": _clean_text(actor, limit=MAX_AUTH_ACTOR_LENGTH),
    }
    cleaned_remote = _clean_text(remote, limit=128)
    if cleaned_remote:
        entry["remote"] = cleaned_remote
    cleaned_reason = _clean_text(reason, limit=MAX_AUTH_REASON_LENGTH)
    if cleaned_reason:
        entry["reason"] = cleaned_reason
    cleaned_user_agent = _clean_text(user_agent, limit=MAX_USER_AGENT_LENGTH)
    if cleaned_user_agent:
        entry["user_agent"] = cleaned_user_agent
    return entry


def record_auth_event(
    action: str,
    *,
    request: Any = None,
    status: int = 0,
    outcome: str | None = None,
    actor: str = "",
    remote: str = "",
    target: str = "",
    reason: str = "",
    path: str = "",
    method: str | None = None,
    enabled: bool | None = None,
    max_entries: int | None = None,
    log: AuditLog | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Registra um evento explícito de autenticação sem credenciais/sessão."""
    try:
        if enabled is None or max_entries is None:
            settings_enabled, settings_max_entries = _load_audit_settings()
            if enabled is None:
                enabled = settings_enabled
            if max_entries is None:
                max_entries = settings_max_entries
        if not enabled:
            return None
        clean_action = _clean_text(action, limit=64)
        if not clean_action:
            return None
        resolved_path = path
        if not resolved_path and request is not None:
            resolved_path = _request_path(request)
        if not resolved_path:
            resolved_path = _AUTH_DEFAULT_PATHS.get(clean_action, "")
        resolved_method = method
        if resolved_method is None:
            resolved_method = getattr(request, "method", None) if request is not None else None
        resolved_remote = remote
        if not resolved_remote and request is not None:
            resolved_remote = _request_client_host(request)
        resolved_user_agent = _request_header(request, "user-agent") if request is not None else ""
        entry = build_auth_entry(
            clean_action,
            status=status,
            outcome=outcome,
            actor=actor,
            remote=resolved_remote,
            target=target,
            reason=reason,
            path=resolved_path,
            method=resolved_method or "POST",
            user_agent=resolved_user_agent,
            now=now,
        )
        target_log = log if log is not None else audit_log
        target_log.record(entry, max_entries=max_entries if max_entries is not None else 1000)
        return entry
    except Exception as exc:
        logger.warning(
            "Falha ao registrar evento de autenticação na auditoria (%s).",
            type(exc).__name__,
        )
        return None


def record_request(
    request: Any,
    response: Any = None,
    *,
    status: int | None = None,
    actor: str = "",
    remote: str = "",
    enabled: bool = True,
    max_entries: int = 1000,
    log: AuditLog | None = None,
) -> dict[str, Any] | None:
    if not enabled:
        return None
    method = str(getattr(request, "method", "") or "").upper()
    path = str(getattr(request, "url", None).path if getattr(request, "url", None) else "")
    if method not in MUTATING_METHODS or not path.startswith("/api/"):
        return None
    if path.startswith("/api/auth/"):
        return None
    if method == "DELETE" and path == "/api/system/audit":
        return None
    if status is None:
        status = int(getattr(response, "status_code", 0) or 0)
    entry = build_entry(method, path, status, actor=actor, remote=remote)
    target = log if log is not None else audit_log
    target.record(entry, max_entries=max_entries)
    return entry
