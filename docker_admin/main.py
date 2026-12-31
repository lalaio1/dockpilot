from __future__ import annotations

import logging
import secrets
import time
import traceback
from contextlib import asynccontextmanager
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import build_contexts, config
from .api import apps, containers, files, images, profiles, resources, streams, system, terminal_ws
from .audit import MUTATING_METHODS, record_auth_event, record_request
from .auth import (
    COOKIE_NAME,
    AuthMiddleware,
    LoginRateLimiter,
    auth_from_env,
    client_key,
    get_cookie,
    parse_host_header,
    render_login_page,
    request_origin_allowed,
)
from .docker_client import DockerError

logger = logging.getLogger("dockpilot")

MAX_LOGIN_BODY = 8192
MAX_REQUEST_BODY = 1024 * 1024
MAX_FILE_CONTENT_BODY = 16 * 1024 * 1024
_AUDIT_BLOCKED_CACHE_MAX = 512

DESCRIPTION = """
Interface web local para administrar o Docker: containers, imagens, volumes, redes,
terminal interativo com comandos de inicialização por container e muito mais.

**Atenção:** esta aplicação concede controle equivalente ao usuário que executa o Docker.
Por padrão ela escuta apenas em `127.0.0.1` (localhost).
"""

APP_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'{nonce}; "
    "style-src-attr 'unsafe-inline'; img-src 'self' data:; font-src 'self'; "
    "connect-src 'self'{extra_ws}; object-src 'none'; frame-src 'none'; "
    "worker-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)
CSP_NONCE_PLACEHOLDER = "{{CSP_NONCE}}"
LOGIN_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
    "object-src 'none'; frame-src 'none'; worker-src 'none'; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)
DOCS_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
    "object-src 'none'; frame-src 'none'; worker-src 'none'; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)
PERMISSIONS_POLICY = (
    "camera=(), microphone=(), geolocation=(), payment=(), usb=(), "
    "magnetometer=(), gyroscope=(), accelerometer=(), browsing-topics=()"
)


class BodyLimitMiddleware:

    def __init__(
        self,
        app,
        max_bytes: int = MAX_REQUEST_BODY,
        skip_paths=("/api/auth/login",),
        skip_suffixes=(),
        route_limits=None,
    ):
        self.app = app
        self.max_bytes = max_bytes
        self.skip_paths = frozenset(skip_paths)
        self.skip_suffixes = tuple(skip_suffixes)
        self.route_limits = {
            str(suffix): int(limit) for suffix, limit in (route_limits or {}).items()
        }

    async def _too_large(self, scope, receive, send) -> None:
        response = JSONResponse(
            {"detail": "Corpo da requisição muito grande."}, status_code=413
        )
        await response(scope, receive, send)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path") or ""
        if path in self.skip_paths or any(path.endswith(s) for s in self.skip_suffixes):
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method", "GET")).upper()
        if method in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        limit = self.max_bytes
        for suffix, route_limit in self.route_limits.items():
            if path.endswith(suffix):
                limit = route_limit
                break
        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }
        content_length = headers.get("content-length")
        if content_length is not None:
            try:
                declared = int(content_length.strip())
            except ValueError:
                declared = None
            if declared is not None and declared > limit:
                await self._too_large(scope, receive, send)
                return

        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                return
            if message.get("type") != "http.request":
                continue
            body = message.get("body", b"") or b""
            total += len(body)
            if total > limit:
                await self._too_large(scope, receive, send)
                return
            chunks.append(body)
            if not message.get("more_body", False):
                break
        full_body = b"".join(chunks)
        delivered = False

        async def replay_receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": full_body, "more_body": False}
            return await receive()

        await self.app(scope, replay_receive, send)


@asynccontextmanager
async def lifespan(_: FastAPI):
    config.ensure_data_dir()
    try:
        await run_in_threadpool(build_contexts.cleanup_expired)
    except Exception as exc:
        logger.warning(
            "Falha ao limpar contextos de build expirados (%s).",
            type(exc).__name__,
        )
    yield


def _is_https(request: Request) -> bool:
    forwarded_proto = (
        request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    )
    return request.url.scheme == "https" or forwarded_proto == "https"


def _safe_ws_source(request: Request) -> str:
    host = request.headers.get("host", "").strip().lower()
    if not host or parse_host_header(host) is None:
        return ""
    if any(ch in host for ch in " ;'\"\\"):
        return ""
    return f" ws://{host} wss://{host}"


def _load_audit_settings() -> tuple[bool, int]:
    try:
        audit_settings = system.settings_store.load()
    except Exception as exc:
        logger.warning(
            "Não foi possível carregar configurações de auditoria (%s); usando padrões.",
            type(exc).__name__,
        )
        return True, 1000
    return bool(audit_settings.audit_enabled), int(audit_settings.audit_max_entries)


def _request_remote(request: Request) -> str:
    peer = request.client.host if request.client else None
    return client_key(peer, request.headers.get("cf-connecting-ip"))


def _audit_auth_event(
    action: str,
    request: Request,
    *,
    status: int,
    outcome: str | None = None,
    actor: str = "",
    remote: str = "",
    target: str = "",
    reason: str = "",
) -> None:
    try:
        enabled, max_entries = _load_audit_settings()
        record_auth_event(
            action,
            request=request,
            status=status,
            outcome=outcome,
            actor=actor,
            remote=remote or _request_remote(request),
            target=target,
            reason=reason,
            enabled=enabled,
            max_entries=max_entries,
        )
    except Exception as exc:
        logger.warning(
            "Falha ao registrar auditoria de autenticação (%s).",
            type(exc).__name__,
        )


async def _audit_auth_event_async(
    action: str,
    request: Request,
    *,
    status: int,
    outcome: str | None = None,
    actor: str = "",
    remote: str = "",
    target: str = "",
    reason: str = "",
) -> None:
    """Executa a gravação síncrona de auditoria fora do event loop."""
    try:
        await run_in_threadpool(
            _audit_auth_event,
            action,
            request,
            status=status,
            outcome=outcome,
            actor=actor,
            remote=remote,
            target=target,
            reason=reason,
        )
    except Exception as exc:
        logger.warning(
            "Falha ao registrar auditoria de autenticação (%s).",
            type(exc).__name__,
        )


def _should_audit_blocked(app: FastAPI, key: str, reason: str, window: float = 60.0) -> bool:
    """Evita amplificação de auditoria por tentativas bloqueadas repetidas."""
    cache = getattr(app.state, "audit_blocked_cache", None)
    if not isinstance(cache, dict):
        cache = {}
        app.state.audit_blocked_cache = cache
    now = time.monotonic()
    token = (key, reason)
    last = cache.get(token)
    if isinstance(last, (int, float)) and now - last < window:
        return False
    cache.pop(token, None)
    cutoff = now - window
    while cache:
        oldest_key = next(iter(cache))
        oldest_time = cache[oldest_key]
        if not isinstance(oldest_time, (int, float)) or oldest_time <= cutoff:
            cache.pop(oldest_key, None)
        else:
            break
    while len(cache) >= _AUDIT_BLOCKED_CACHE_MAX:
        oldest_key = next(iter(cache))
        cache.pop(oldest_key, None)
    cache[token] = now
    return True


def _docs_html() -> str:
    return """<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>DockPilot API — Documentação</title>
  <link rel="icon" href="/favicon.ico">
  <link rel="stylesheet" href="/static/vendor/swagger/swagger-ui.css">
</head>
<body>
  <div id="swagger-ui"></div>
  <script src="/static/vendor/swagger/swagger-ui-bundle.js"></script>
  <script src="/static/vendor/swagger/swagger-ui-standalone-preset.js"></script>
  <script src="/static/js/docs.js"></script>
</body>
</html>
"""


def create_app() -> FastAPI:
    app = FastAPI(
        title=f"{config.APP_NAME} API",
        description=DESCRIPTION,
        version=config.APP_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )

    app.mount("/static", StaticFiles(directory=str(config.STATIC_DIR)), name="static")

    auth = auth_from_env()
    app.state.auth = auth
    app.state.login_limiter = LoginRateLimiter()

    app.add_middleware(
        BodyLimitMiddleware,
        max_bytes=MAX_REQUEST_BODY,
        skip_suffixes=("/files/upload", "/images/contexts/upload"),
        route_limits={"/files/content": MAX_FILE_CONTENT_BODY},
    )
    if auth is not None:
        app.add_middleware(AuthMiddleware, auth=auth)

    @app.middleware("http")
    async def _headers(request: Request, call_next):
        response: Response | None = None
        method = request.method.upper()
        path = request.url.path
        audit_enabled = True
        audit_max_entries = 1000
        should_audit = method in MUTATING_METHODS and path.startswith("/api/")
        if should_audit:
            audit_enabled, audit_max_entries = await run_in_threadpool(
                _load_audit_settings
            )

        def _write_audit(status_code: int) -> None:
            try:
                current_auth = app.state.auth
                if current_auth is None:
                    actor = "local"
                elif getattr(request.state, "auth_sid", None):
                    actor = current_auth.user
                else:
                    actor = ""
                record_request(
                    request,
                    status=status_code,
                    actor=actor,
                    remote=_request_remote(request),
                    enabled=audit_enabled,
                    max_entries=audit_max_entries,
                )
            except Exception as exc:
                logger.warning(
                    "Falha ao registrar auditoria de %s %s (%s).",
                    method,
                    path,
                    type(exc).__name__,
                )

        csp_nonce = secrets.token_urlsafe(24) if path == "/" else ""
        if csp_nonce:
            request.state.csp_nonce = csp_nonce
        if method in MUTATING_METHODS:
            if not request_origin_allowed(
                request.headers.get("origin"),
                request.headers.get("referer"),
                request.headers.get("host"),
            ):
                response = JSONResponse(
                    {"detail": "Origem da requisição não permitida."}, status_code=403
                )
                if path == "/api/auth/login" and _should_audit_blocked(
                    app, _request_remote(request), "origin_not_allowed"
                ):
                    await _audit_auth_event_async(
                        "auth.login.blocked",
                        request,
                        status=403,
                        outcome="error",
                        reason="origin_not_allowed",
                    )
        if response is None:
            try:
                response = await call_next(request)
            except Exception:
                if should_audit:
                    await run_in_threadpool(_write_audit, 500)
                raise
        path = request.url.path
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault(
            "Referrer-Policy", "same-origin" if path in ("/", "/login") else "no-referrer"
        )
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Permissions-Policy", PERMISSIONS_POLICY)
        if _is_https(request):
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        if path.startswith("/api/") or path == "/login":
            response.headers.setdefault("Cache-Control", "no-store")
        if path == "/login":
            response.headers.setdefault("Content-Security-Policy", LOGIN_CSP)
        elif path == "/api/docs":
            response.headers.setdefault("Content-Security-Policy", DOCS_CSP)
        elif path == "/" or path.startswith("/static/"):
            ws_extra = _safe_ws_source(request) if path == "/" else ""
            nonce_part = f" 'nonce-{csp_nonce}'" if csp_nonce else ""
            response.headers.setdefault(
                "Content-Security-Policy",
                APP_CSP.format(extra_ws=ws_extra, nonce=nonce_part),
            )
        if should_audit:
            await run_in_threadpool(_write_audit, response.status_code)
        return response

    @app.exception_handler(DockerError)
    async def _docker_error_handler(_: Request, exc: DockerError) -> JSONResponse:
        logger.warning(
            "DockerError (%s): %s%s",
            exc.status_code,
            exc.message,
            f" | detalhes: {exc.details[:1000]}" if exc.details else "",
        )
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict())

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        messages: list[str] = []
        for error in exc.errors():
            loc = [str(part) for part in error.get("loc", ()) if part not in ("body", "query", "path")]
            field = ".".join(loc)
            msg = str(error.get("msg", "Valor inválido."))
            if msg.startswith("Value error, "):
                msg = msg[len("Value error, "):]
            messages.append(f"{field}: {msg}" if field else msg)
        detail = "; ".join(messages[:4]) or "Dados inválidos."
        if len(messages) > 4:
            detail += f" (+{len(messages) - 4} erro(s))"
        return JSONResponse(status_code=422, content={"detail": detail, "errors": _jsonable_errors(exc.errors())})

    @app.exception_handler(Exception)
    async def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
        error_id = secrets.token_hex(8)
        logger.error(
            "Erro não tratado [%s] em %s %s: %s\n%s",
            error_id,
            request.method,
            request.url.path,
            type(exc).__name__,
            traceback.format_exc(),
        )
        return JSONResponse(
            status_code=500,
            content={
                "detail": "Erro interno inesperado.",
                "error_id": error_id,
                "hint": "Consulte os logs do servidor do DockPilot usando o código informado.",
            },
        )

    app.include_router(system.router)
    app.include_router(containers.router)
    app.include_router(files.router)
    app.include_router(profiles.router)
    app.include_router(terminal_ws.router)
    app.include_router(streams.router)
    app.include_router(images.router)
    app.include_router(apps.router)
    app.include_router(resources.router)

    @app.get("/", include_in_schema=False)
    def index(request: Request) -> HTMLResponse:
        template = (config.TEMPLATES_DIR / "index.html").read_text(encoding="utf-8")
        nonce = getattr(request.state, "csp_nonce", "")
        return HTMLResponse(
            template.replace(CSP_NONCE_PLACEHOLDER, nonce),
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> FileResponse:
        return FileResponse(str(config.STATIC_DIR / "favicon.svg"), media_type="image/svg+xml")

    @app.get("/api", include_in_schema=False)
    def api_root() -> dict:
        return {
            "app": config.APP_NAME,
            "version": config.APP_VERSION,
            "docs": "/api/docs",
            "openapi": "/api/openapi.json",
        }

    @app.get("/api/docs", include_in_schema=False)
    def api_docs() -> HTMLResponse:
        return HTMLResponse(_docs_html())

    @app.get("/login", include_in_schema=False)
    def login_page(request: Request, erro: str = ""):
        current = app.state.auth
        if current is None:
            return RedirectResponse("/", status_code=303)
        if current.verify_token(get_cookie(request.headers.get("cookie"))):
            return RedirectResponse("/", status_code=303)
        return HTMLResponse(render_login_page(error=erro == "1"))

    @app.post("/api/auth/login", include_in_schema=False)
    async def login_submit(request: Request):
        current = app.state.auth
        if current is None:
            return RedirectResponse("/", status_code=303)
        limiter: LoginRateLimiter = app.state.login_limiter
        peer = request.client.host if request.client else None
        key = client_key(peer, request.headers.get("cf-connecting-ip"))
        blocked, wait = limiter.is_blocked(key)
        if blocked:
            logger.warning("Login bloqueado por excesso de tentativas (cliente %s).", key)
            if _should_audit_blocked(app, key, "rate_limited"):
                await _audit_auth_event_async(
                    "auth.login.blocked",
                    request,
                    status=429,
                    outcome="error",
                    remote=key,
                    reason="rate_limited",
                )
            return JSONResponse(
                {"detail": "Muitas tentativas de login. Tente novamente em breve."},
                status_code=429,
                headers={"Retry-After": str(wait)},
            )

        async def reject_invalid_request() -> JSONResponse:
            limiter.record_failure(key)
            if _should_audit_blocked(app, key, "invalid_request"):
                await _audit_auth_event_async(
                    "auth.login.failed",
                    request,
                    status=400,
                    outcome="error",
                    remote=key,
                    reason="invalid_request",
                )
            return JSONResponse({"detail": "Requisição inválida."}, status_code=400)

        content_length = request.headers.get("content-length")
        if content_length is not None:
            value = content_length.strip()
            if not value.isdigit() or int(value) > MAX_LOGIN_BODY:
                return await reject_invalid_request()

        body = bytearray()
        try:
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_LOGIN_BODY:
                    return await reject_invalid_request()
                body.extend(chunk)
        except Exception:
            return await reject_invalid_request()

        form = parse_qs(bytes(body).decode("utf-8", errors="replace"))
        user = (form.get("usuario") or [""])[0]
        password = (form.get("senha") or [""])[0]
        if not current.check_credentials(user, password):
            limiter.record_failure(key)
            logger.warning(
                "Tentativa de login falhou (cliente %s, usuário %r).",
                key,
                user[:64],
            )
            await _audit_auth_event_async(
                "auth.login.failed",
                request,
                status=303,
                outcome="error",
                actor=user,
                target=user,
                remote=key,
                reason="invalid_credentials",
            )
            return RedirectResponse("/login?erro=1", status_code=303)
        limiter.reset(key)
        logger.info("Login bem-sucedido (cliente %s, usuário %r).", key, user[:64])
        await _audit_auth_event_async(
            "auth.login",
            request,
            status=303,
            outcome="success",
            actor=user,
            target=user,
            remote=key,
        )
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(
            COOKIE_NAME,
            current.make_token(),
            max_age=current.ttl,
            httponly=True,
            samesite="lax",
            secure=_is_https(request),
            path="/",
        )
        return response

    @app.post("/api/auth/logout", include_in_schema=False)
    def logout(request: Request):
        current = app.state.auth
        if current is None:
            return RedirectResponse("/", status_code=303)
        token = get_cookie(request.headers.get("cookie"))
        sid = current.session_id_from_token(token)
        if sid is None:
            return JSONResponse(
                {"detail": "Faça login para continuar.", "auth_required": True},
                status_code=401,
            )
        current.revoke_session(sid)
        logger.info("Sessão revogada no logout (sid %.8s…).", sid)
        _audit_auth_event(
            "auth.logout",
            request,
            status=303,
            outcome="success",
            actor=current.user,
            target=current.user,
            reason="revoked",
        )
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(
            COOKIE_NAME,
            path="/",
            httponly=True,
            samesite="lax",
            secure=_is_https(request),
        )
        return response

    @app.get("/api/auth/status", include_in_schema=False)
    def auth_status(request: Request):
        current = app.state.auth
        token = get_cookie(request.headers.get("cookie"))
        return {
            "auth_enabled": current is not None,
            "authenticated": bool(current and current.verify_token(token)),
        }

    return app


def _jsonable_errors(errors: list[dict]) -> list[dict]:
    result = []
    for error in errors:
        item = {k: v for k, v in error.items() if k in ("loc", "msg", "type")}
        item["loc"] = list(item.get("loc", ()))
        item["msg"] = str(item.get("msg", ""))
        result.append(item)
    return result


app = create_app()
