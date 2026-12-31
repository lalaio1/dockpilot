from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import quote, urlsplit

from . import config

DEFAULT_UPDATE_REPO = "lalaio1/dockpilot"
UPDATE_TTL_SECONDS = 6 * 60 * 60
ERROR_TTL_SECONDS = 5 * 60
REQUEST_TIMEOUT_SECONDS = 3.0
MAX_RELEASE_BODY = 12_000

_REPO_SEGMENT = r"[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9])?"
_REPO_RE = re.compile(rf"^{_REPO_SEGMENT}/{_REPO_SEGMENT}$")
_VERSION_RE = re.compile(
    r"^v?(\d+)\.(\d+)\.(\d+)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)

_cache: dict[str, dict[str, Any]] = {}
_cache_lock = threading.Lock()
_cache_generations: dict[str, int] = {}
_key_locks: dict[str, threading.Lock] = {}
_key_locks_guard = threading.Lock()


def update_repo() -> str:
    """Retorna o repositório GitHub configurado (owner/name)."""
    configured = os.environ.get("DOCKPILOT_UPDATE_REPO", DEFAULT_UPDATE_REPO).strip()
    return configured if _REPO_RE.match(configured) else DEFAULT_UPDATE_REPO


def update_check_enabled() -> bool:
    """Permite desativar a verificação de atualizações via ambiente."""
    raw = os.environ.get("DOCKPILOT_UPDATE_CHECK", "1").strip().lower()
    return raw not in {"0", "false", "no", "off", "disabled", "nao", "não"}


def _parse_semver(value: Any) -> tuple[tuple[int, int, int], tuple[str, ...] | None] | None:
    match = _VERSION_RE.match(str(value or "").strip())
    if not match:
        return None
    major, minor, patch, pre, _build = match.groups()
    try:
        core = (int(major), int(minor), int(patch))
    except ValueError:
        return None
    prerelease = tuple(pre.split(".")) if pre else None
    return core, prerelease


def parse_version(value: Any) -> tuple[int, int, int] | None:
    parsed = _parse_semver(value)
    return parsed[0] if parsed else None


def _compare_prerelease(
    left: tuple[str, ...] | None, right: tuple[str, ...] | None
) -> int:
    if left is None and right is None:
        return 0
    if left is None:
        return 1
    if right is None:
        return -1
    for left_part, right_part in zip(left, right):
        if left_part == right_part:
            continue
        left_numeric = left_part.isdigit()
        right_numeric = right_part.isdigit()
        if left_numeric and right_numeric:
            left_num, right_num = int(left_part), int(right_part)
            if left_num != right_num:
                return -1 if left_num < right_num else 1
            continue
        if left_numeric != right_numeric:
            return -1 if left_numeric else 1
        return -1 if left_part < right_part else 1
    if len(left) == len(right):
        return 0
    return -1 if len(left) < len(right) else 1


def is_newer_version(latest: Any, current: Any) -> bool:
    latest_parsed = _parse_semver(latest)
    current_parsed = _parse_semver(current)
    if latest_parsed is None or current_parsed is None:
        return False
    latest_core, latest_pre = latest_parsed
    current_core, current_pre = current_parsed
    if latest_core != current_core:
        return latest_core > current_core
    return _compare_prerelease(latest_pre, current_pre) > 0


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_github_url(value: Any) -> bool:
    candidate = str(value or "").strip()
    if not candidate:
        return False
    try:
        parts = urlsplit(candidate)
    except ValueError:
        return False
    if parts.scheme != "https" or parts.username or parts.password:
        return False
    return (parts.hostname or "").lower() in {"github.com", "www.github.com"}


def _safe_release_url(repo: str, data: dict[str, Any]) -> str:
    candidate = str(data.get("html_url") or "").strip()
    if _is_github_url(candidate):
        return candidate
    tag = str(data.get("tag_name") or "").strip()
    if tag:
        return f"https://github.com/{repo}/releases/tag/{quote(tag, safe='')}"
    return f"https://github.com/{repo}/releases"


def _fetch_latest_release(repo: str, *, timeout: float = REQUEST_TIMEOUT_SECONDS) -> dict[str, Any]:
    """Busca a release mais recente na API pública do GitHub (sem token)."""
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urlrequest.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"{config.APP_NAME}/{config.APP_VERSION}",
        },
        method="GET",
    )
    with urlrequest.urlopen(req, timeout=timeout) as response:
        raw = response.read(512 * 1024)
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Resposta inválida do GitHub.")
    tag = str(data.get("tag_name") or data.get("name") or "").strip()
    if not parse_version(tag):
        raise ValueError("A release mais recente não possui uma versão semver válida.")
    body = str(data.get("body") or "").strip()
    if len(body) > MAX_RELEASE_BODY:
        body = body[:MAX_RELEASE_BODY].rstrip() + "…"
    return {
        "latest_version": tag.lstrip("vV"),
        "tag": tag,
        "release_name": str(data.get("name") or tag).strip(),
        "release_url": _safe_release_url(repo, data),
        "published_at": str(data.get("published_at") or "").strip() or None,
        "notes": body or None,
    }


def _friendly_error(exc: Exception) -> str:
    if isinstance(exc, urlerror.HTTPError):
        if exc.code == 404:
            return "Nenhuma release publicada no repositório até o momento."
        if exc.code in (403, 429):
            return "Limite temporário de consultas ao GitHub atingido. Tente novamente mais tarde."
        return "Não foi possível consultar as atualizações no GitHub."
    if isinstance(exc, (urlerror.URLError, TimeoutError, OSError)):
        return "Não foi possível consultar as atualizações agora. Verifique a conexão."
    if isinstance(exc, (ValueError, json.JSONDecodeError)):
        return "A resposta do GitHub não pôde ser interpretada."
    return "Não foi possível verificar atualizações."


def _base_payload(repo: str, current_version: str) -> dict[str, Any]:
    return {
        "current_version": current_version,
        "latest_version": None,
        "update_available": False,
        "release_name": None,
        "release_url": f"https://github.com/{repo}/releases",
        "published_at": None,
        "notes": None,
        "checked": False,
        "checked_at": None,
        "cached": False,
        "enabled": True,
        "repo": repo,
        "error": None,
    }


def get_update_status(
    *,
    force: bool = False,
    current_version: str | None = None,
    fetcher: Callable[..., dict[str, Any]] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Consulta a release mais recente com cache em memória e degradação graciosa."""
    current = str(current_version or config.APP_VERSION)
    repo = update_repo()
    payload = _base_payload(repo, current)

    if not update_check_enabled():
        payload["enabled"] = False
        payload["error"] = "Verificação de atualizações desativada."
        return payload

    fetch = fetcher or _fetch_latest_release
    current_time = time.monotonic() if now is None else float(now)
    cache_key = f"{repo}|{current}"

    with _cache_lock:
        seen_generation = _cache_generations.get(cache_key, 0)
    key_lock = _key_lock(cache_key)
    # Serializa apenas chamadas para a mesma chave, sem segurar o lock global
    # durante a consulta de rede (evita bloquear outras versões/repositórios).
    with key_lock:
        with _cache_lock:
            cached = _cache.get(cache_key)
            if cached and current_time < cached["expires_at"]:
                if not force:
                    result = dict(cached["payload"])
                    result["cached"] = True
                    return result
                if _cache_generations.get(cache_key, 0) > seen_generation:
                    # Outra chamada forçada simultânea já atualizou o cache
                    # desta chave depois que esta requisição começou:
                    # reaproveita o resultado fresco sem repetir a rede.
                    result = dict(cached["payload"])
                    result["cached"] = False
                    return result

        payload["checked_at"] = _now_iso()
        try:
            release = fetch(repo)
            if not isinstance(release, dict):
                raise ValueError("Resposta inválida do verificador de atualizações.")
            latest = str(release.get("latest_version") or "").strip()
            if not parse_version(latest):
                raise ValueError("Versão mais recente inválida.")
            raw_url = release.get("release_url")
            release_url = (
                str(raw_url).strip()
                if _is_github_url(raw_url)
                else f"https://github.com/{repo}/releases"
            )
            payload.update(
                {
                    "latest_version": latest,
                    "update_available": is_newer_version(latest, current),
                    "release_name": release.get("release_name") or latest,
                    "release_url": release_url,
                    "published_at": release.get("published_at"),
                    "notes": release.get("notes"),
                    "checked": True,
                    "error": None,
                }
            )
            expires_at = current_time + UPDATE_TTL_SECONDS
        except Exception as exc:  # falha de rede nunca deve derrubar a interface
            payload["error"] = _friendly_error(exc)
            expires_at = current_time + ERROR_TTL_SECONDS

        with _cache_lock:
            _cache_generations[cache_key] = _cache_generations.get(cache_key, 0) + 1
            _cache[cache_key] = {"payload": dict(payload), "expires_at": expires_at}
        return dict(payload)


def _key_lock(cache_key: str) -> threading.Lock:
    with _key_locks_guard:
        lock = _key_locks.get(cache_key)
        if lock is None:
            lock = threading.Lock()
            _key_locks[cache_key] = lock
        return lock


def clear_update_cache() -> None:
    """Limpa o cache em memória (útil em testes e em verificações forçadas)."""
    with _cache_lock:
        _cache.clear()
        _cache_generations.clear()
