from __future__ import annotations

import hashlib
import hmac
import ipaddress
import math
import os
import re
import secrets
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from typing import Callable
from urllib.parse import urlsplit

from fastapi.responses import JSONResponse, RedirectResponse

AUTH_ENV = "DOCKPILOT_AUTH"
COOKIE_NAME = "dockpilot_session"
SESSION_TTL = 12 * 3600
MAX_COOKIE_HEADER = 8192
MAX_TOKEN_LENGTH = 512
PUBLIC_PATHS = frozenset(
    {
        "/login",
        "/api/auth/login",
        "/favicon.ico",
        "/static/css/login.css",
    }
)
_LOOPBACK_NAMES = {"localhost", "::1", "127.0.0.1"}
_IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
_HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$")
_SID_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")


def parse_auth_spec(spec: str) -> tuple[str, str]:
    text = str(spec or "").strip()
    if ":" not in text:
        raise ValueError("Credenciais inválidas. Use USUARIO:SENHA.")
    user, password = text.split(":", 1)
    user = user.strip()
    if not user or not password:
        raise ValueError("Credenciais inválidas. Informe usuário e senha (USUARIO:SENHA).")
    return user, password


@dataclass
class AuthConfig:
    user: str
    password: str
    secret: bytes = field(default_factory=lambda: secrets.token_bytes(32))
    ttl: int = SESSION_TTL
    sessions: dict[str, int] = field(default_factory=dict)
    listeners: list[Callable[[str], None]] = field(default_factory=list)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def check_credentials(self, user: str, password: str) -> bool:
        ok_user = hmac.compare_digest(str(user).encode("utf-8"), self.user.encode("utf-8"))
        ok_pass = hmac.compare_digest(
            str(password).encode("utf-8"), self.password.encode("utf-8")
        )
        return ok_user and ok_pass

    def make_token(self, now: float | None = None) -> str:
        current = time.time() if now is None else now
        expiry = int(current + self.ttl)
        sid = secrets.token_urlsafe(24)
        expiry_text = str(expiry)
        payload = f"{sid}.{expiry_text}"
        signature = hmac.new(
            self.secret, payload.encode("ascii"), hashlib.sha256
        ).hexdigest()
        with self._lock:
            expired = [key for key, exp in self.sessions.items() if exp < current]
            for key in expired:
                self.sessions.pop(key, None)
            self.sessions[sid] = expiry
        return f"{payload}.{signature}"

    def _signed_sid(self, token: str | None) -> tuple[str, int] | None:
        if not token or len(token) > MAX_TOKEN_LENGTH or token.count(".") != 2:
            return None
        sid, expiry_text, signature = token.split(".")
        if not _SID_RE.fullmatch(sid):
            return None
        if not expiry_text.isdigit() or len(expiry_text) > 12:
            return None
        try:
            expiry = int(expiry_text)
        except ValueError:
            return None
        payload = f"{sid}.{expiry_text}"
        expected = hmac.new(
            self.secret, payload.encode("ascii"), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return None
        return sid, expiry

    def session_id_from_token(self, token: str | None, now: float | None = None) -> str | None:
        parsed = self._signed_sid(token)
        if parsed is None:
            return None
        sid, expiry = parsed
        current = time.time() if now is None else now
        with self._lock:
            stored = self.sessions.get(sid)
            if stored is None:
                return None
            if stored != expiry:
                return None
            if expiry < current:
                self.sessions.pop(sid, None)
                return None
            return sid

    def verify_token(self, token: str | None, now: float | None = None) -> bool:
        return self.session_id_from_token(token, now=now) is not None

    def revoke_session(self, sid: str) -> bool:
        with self._lock:
            removed = self.sessions.pop(sid, None) is not None
            listeners = list(self.listeners)
        if removed:
            for listener in listeners:
                try:
                    listener(sid)
                except Exception:
                    pass
        return removed

    def revoke_token(self, token: str | None) -> str | None:
        parsed = self._signed_sid(token)
        if parsed is None:
            return None
        sid, _ = parsed
        self.revoke_session(sid)
        return sid

    def add_listener(self, listener: Callable[[str], None]) -> None:
        with self._lock:
            if listener not in self.listeners:
                self.listeners.append(listener)

    def remove_listener(self, listener: Callable[[str], None]) -> None:
        with self._lock:
            try:
                self.listeners.remove(listener)
            except ValueError:
                pass


class LoginRateLimiter:

    def __init__(
        self,
        *,
        max_attempts: int = 5,
        window: float = 300.0,
        global_max_attempts: int = 100,
        max_keys: int = 1024,
        sweep_interval: int = 256,
    ) -> None:
        self.max_attempts = max_attempts
        self.window = float(window)
        self.global_max_attempts = global_max_attempts
        self.max_keys = max(1, int(max_keys))
        self.sweep_interval = max(1, int(sweep_interval))
        self._lock = threading.Lock()
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()
        self._global: deque[float] = deque()
        self._prune_calls = 0

    def _prune_expired(self, cutoff: float) -> None:
        stale: list[str] = []
        for key, bucket in self._failures.items():
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                stale.append(key)
        for key in stale:
            self._failures.pop(key, None)

    def _prune(self, key: str, now: float) -> deque[float]:
        cutoff = now - self.window
        self._prune_calls += 1
        if self._prune_calls >= self.sweep_interval:
            self._prune_calls = 0
            self._prune_expired(cutoff)
        bucket = self._failures.get(key)
        if bucket is not None:
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                self._failures.pop(key, None)
                bucket = deque()
            else:
                self._failures.move_to_end(key)
        else:
            bucket = deque()
        while self._global and self._global[0] <= cutoff:
            self._global.popleft()
        return bucket

    def retry_after(self, key: str, now: float | None = None) -> int:
        current = time.time() if now is None else now
        with self._lock:
            bucket = self._prune(key, now=current)
            wait = 0.0
            if len(bucket) >= self.max_attempts and bucket:
                wait = max(wait, bucket[0] + self.window - current)
            if len(self._global) >= self.global_max_attempts and self._global:
                wait = max(wait, self._global[0] + self.window - current)
        if wait <= 0:
            return 0
        return max(1, int(math.ceil(wait)))

    def is_blocked(self, key: str, now: float | None = None) -> tuple[bool, int]:
        wait = self.retry_after(key, now=now)
        return (wait > 0), wait

    def record_failure(self, key: str, now: float | None = None) -> None:
        current = time.time() if now is None else now
        with self._lock:
            self._prune(key, now=current)
            bucket = self._failures.get(key)
            if bucket is None:
                if len(self._failures) >= self.max_keys:
                    self._failures.popitem(last=False)
                bucket = deque()
                self._failures[key] = bucket
            else:
                self._failures.move_to_end(key)
            bucket.append(current)
            self._global.append(current)

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


def auth_from_env(environ: dict[str, str] | None = None) -> AuthConfig | None:
    env = os.environ if environ is None else environ
    spec = env.get(AUTH_ENV, "").strip()
    user = env.get("DOCKPILOT_AUTH_USER", "").strip()
    password = env.get("DOCKPILOT_AUTH_PASSWORD", "")
    if spec:
        user, password = parse_auth_spec(spec)
    if not user and not password:
        return None
    if not user or not password:
        raise ValueError(
            "Defina DOCKPILOT_AUTH=USUARIO:SENHA ou DOCKPILOT_AUTH_USER e DOCKPILOT_AUTH_PASSWORD."
        )
    return AuthConfig(user=user, password=password)


def get_cookie(header: str | None, name: str = COOKIE_NAME) -> str | None:
    if not header or len(header) > MAX_COOKIE_HEADER:
        return None
    for part in header.split(";"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        if key.strip() != name:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if len(value) > MAX_TOKEN_LENGTH:
            return None
        return value
    return None


def _is_loopback_text(value: str) -> bool:
    text = str(value or "").strip().strip("[]").lower()
    if text in ("localhost", "::1", "127.0.0.1"):
        return True
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    if getattr(address, "ipv4_mapped", None) is not None:
        return address.ipv4_mapped.is_loopback
    return address.is_loopback


def client_key(peer_host: str | None, cf_connecting_ip: str | None) -> str:
    peer = str(peer_host or "desconhecido").strip()
    if _is_loopback_text(peer):
        cf = str(cf_connecting_ip or "").strip()
        if cf:
            try:
                ipaddress.ip_address(cf)
            except ValueError:
                pass
            else:
                return cf[:128]
    return peer[:128]


def parse_host_header(value: str | None) -> tuple[str, int | None] | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text or len(text) > 255:
        return None
    if any(ord(ch) < 33 or ch in " /\\@?#;" for ch in text):
        return None
    port: str | None = None
    if text.startswith("["):
        end = text.find("]")
        if end == -1:
            return None
        host = text[1:end]
        rest = text[end + 1 :]
        if rest:
            if not rest.startswith(":"):
                return None
            port = rest[1:]
    elif text.count(":") == 1:
        host, port = text.split(":", 1)
    elif ":" in text:
        host = text
    else:
        host = text
    if not host:
        return None
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not _HOSTNAME_RE.fullmatch(host) or ".." in host:
            return None
    if port is not None:
        if not port.isdigit() or len(port) > 5:
            return None
        port_number = int(port)
        if port_number < 1 or port_number > 65535:
            return None
        return host, port_number
    return host, None


def allowed_websocket_hosts_extra() -> list[str]:
    raw = os.environ.get("DOCKPILOT_ALLOWED_HOSTS", "")
    items: list[str] = []
    for part in raw.replace(",", " ").split():
        entry = part.strip().lower()
        if entry:
            items.append(entry)
    return items


def is_allowed_websocket_host(host_header: str | None) -> bool:
    parsed = parse_host_header(host_header)
    if parsed is None:
        return False
    host, _ = parsed
    if host == "localhost":
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    if host == "trycloudflare.com" or host.endswith(".trycloudflare.com"):
        return True
    for entry in allowed_websocket_hosts_extra():
        if entry.startswith("*."):
            suffix = entry[1:]
            if host.endswith(suffix) and host != suffix[1:]:
                return True
        elif host == entry:
            return True
    return False


def _url_matches_host(url: str | None, host_header: str | None, *, strict_origin: bool) -> bool:
    if not url or not host_header:
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if strict_origin and (parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        return False
    host_parsed = parse_host_header(host_header)
    if host_parsed is None:
        return False
    host_name, host_port = host_parsed
    origin_host = (parsed.hostname or "").lower()
    try:
        origin_port = parsed.port
    except ValueError:
        return False
    default_port = 443 if parsed.scheme == "https" else 80
    origin_port = origin_port or default_port
    effective_host_port = host_port or default_port
    return origin_host == host_name and origin_port == effective_host_port


def is_allowed_websocket_origin(origin: str | None, host_header: str | None) -> bool:
    if not origin or origin.strip().lower() == "null":
        return False
    return _url_matches_host(origin.strip(), host_header, strict_origin=True)


def request_origin_allowed(
    origin: str | None, referer: str | None, host_header: str | None
) -> bool:
    if origin is not None:
        if not origin.strip() or origin.strip().lower() == "null":
            return False
        return _url_matches_host(origin.strip(), host_header, strict_origin=True)
    if referer is not None:
        if not referer.strip():
            return False
        return _url_matches_host(referer.strip(), host_header, strict_origin=False)
    return True


class AuthMiddleware:

    def __init__(self, app, auth: AuthConfig):
        self.app = app
        self.auth = auth

    async def __call__(self, scope, receive, send):
        scope_type = scope.get("type")
        if scope_type not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        path = scope.get("path") or ""
        if path in PUBLIC_PATHS:
            await self.app(scope, receive, send)
            return

        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }
        if scope_type == "websocket":
            host = headers.get("host", "")
            origin = headers.get("origin")
            if not is_allowed_websocket_host(host) or not is_allowed_websocket_origin(
                origin, host
            ):
                await send({"type": "websocket.close", "code": 1008})
                return

        token = get_cookie(headers.get("cookie"))
        sid = self.auth.session_id_from_token(token)
        if sid is not None:
            state = scope.setdefault("state", {})
            state["auth_sid"] = sid
            state["auth_token"] = token
            await self.app(scope, receive, send)
            return

        if scope_type == "websocket":
            await send({"type": "websocket.accept"})
            await send({"type": "websocket.close", "code": 4401})
            return

        if path == "/api" or path.startswith("/api/"):
            response = JSONResponse(
                {"detail": "Faça login para continuar.", "auth_required": True},
                status_code=401,
            )
        else:
            response = RedirectResponse("/login", status_code=303)
        await response(scope, receive, send)


def render_login_page(error: bool = False) -> str:
    error_html = (
        '<div class="alert" role="alert">Usuário ou senha incorretos. Tente novamente.</div>'
        if error
        else ""
    )
    return f"""<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Entrar · DockPilot</title>
  <link rel="stylesheet" href="/static/css/login.css">
</head>
<body>
  <main class="card">
    <div class="brand">
      <div class="mark" aria-hidden="true">D</div>
      <div>
        <strong>DockPilot</strong>
        <span>Administração de Docker</span>
      </div>
    </div>
    <h1>Entrar</h1>
    <p class="sub">Esta instância está protegida. Informe usuário e senha para continuar.</p>
    {error_html}
    <form method="post" action="/api/auth/login" autocomplete="on">
      <label for="usuario">Usuário</label>
      <input id="usuario" name="usuario" type="text" autocomplete="username" autocapitalize="none" spellcheck="false" autofocus required>
      <label for="senha">Senha</label>
      <input id="senha" name="senha" type="password" autocomplete="current-password" required>
      <button type="submit">Entrar</button>
    </form>
    <div class="foot">Acesso restrito — controle total do Docker.<br>Não compartilhe suas credenciais.</div>
  </main>
</body>
</html>
"""
