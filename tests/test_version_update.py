from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from urllib.error import URLError

import pytest
from fastapi.testclient import TestClient

import docker_admin
from docker_admin import config, updates
from docker_admin.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _clear_update_cache():
    updates.clear_update_cache()
    yield
    updates.clear_update_cache()


def test_version_file_is_single_source():
    version = (PROJECT_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
    assert config.APP_VERSION == version
    assert docker_admin.__version__ == version

    app = create_app()
    with TestClient(app) as client:
        health = client.get("/api/system/health")
        assert health.status_code == 200
        assert health.json()["version"] == version

        overview = client.get("/api/system/overview")
        assert overview.status_code == 200
        assert overview.json()["app"]["version"] == version


def test_version_parsing_and_comparison():
    assert updates.parse_version("v1.2.3") == (1, 2, 3)
    assert updates.parse_version("1.2.3-beta.1") == (1, 2, 3)
    assert updates.parse_version("inválida") is None
    assert updates.parse_version("") is None

    assert updates.is_newer_version("1.3.0", "1.2.0") is True
    assert updates.is_newer_version("v1.2.1", "1.2.0") is True
    assert updates.is_newer_version("1.2.0", "1.2.0") is False
    assert updates.is_newer_version("1.1.9", "1.2.0") is False
    assert updates.is_newer_version("x", "1.2.0") is False


def test_semver_strictness_and_prerelease_ordering():
    assert updates.parse_version("1.2.3+build.5") == (1, 2, 3)
    for invalid in ("1.2", "1.2.3.4", "1.2.3-", "1.2.3-beta..1", "1.2.3+", "v1.2.x"):
        assert updates.parse_version(invalid) is None, invalid

    assert updates.is_newer_version("1.2.0-beta.1", "1.1.0") is True
    assert updates.is_newer_version("1.2.0-beta.1", "1.2.0") is False
    assert updates.is_newer_version("1.2.0", "1.2.0-beta.1") is True
    assert updates.is_newer_version("1.2.0-beta.2", "1.2.0-beta.1") is True
    assert updates.is_newer_version("1.2.0-beta.10", "1.2.0-beta.2") is True
    assert updates.is_newer_version("1.2.0-rc.1", "1.2.0-beta.10") is True
    assert updates.is_newer_version("1.2.0-alpha.1", "1.2.0-beta.1") is False
    assert updates.is_newer_version("1.2.0-beta.1", "1.2.0-beta") is True
    assert updates.is_newer_version("1.2.0+build2", "1.2.0") is False


def test_update_repo_and_release_url_strict_validation(monkeypatch):
    monkeypatch.setenv("DOCKPILOT_UPDATE_REPO", "my-org_1/repo.name-2")
    assert updates.update_repo() == "my-org_1/repo.name-2"
    for invalid in (
        "-bad/repo",
        "bad-/repo",
        "bad/repo-",
        "bad/.repo",
        "bad/repo.",
        "a/b/c",
        "a b/c",
        "a/b?x",
        "",
    ):
        monkeypatch.setenv("DOCKPILOT_UPDATE_REPO", invalid)
        assert updates.update_repo() == updates.DEFAULT_UPDATE_REPO, invalid

    repo = "lalaio1/dockpilot"
    for bad_url in (
        "https://github.com.evil.example/lalaio1/dockpilot/releases/tag/v1.2.3",
        "https://user:pass@github.com/lalaio1/dockpilot/releases/tag/v1.2.3",
        "http://github.com/lalaio1/dockpilot/releases/tag/v1.2.3",
        "javascript:alert(1)",
        "",
    ):
        url = updates._safe_release_url(repo, {"html_url": bad_url, "tag_name": "v1.2.3"})
        assert url == "https://github.com/lalaio1/dockpilot/releases/tag/v1.2.3", bad_url
    assert updates._safe_release_url(
        repo, {"html_url": "https://www.github.com/lalaio1/dockpilot/releases/tag/v1.2.3"}
    ) == "https://www.github.com/lalaio1/dockpilot/releases/tag/v1.2.3"
    assert updates._safe_release_url(repo, {"tag_name": "v1.2.3/../evil?x=1"}) == (
        "https://github.com/lalaio1/dockpilot/releases/tag/v1.2.3%2F..%2Fevil%3Fx%3D1"
    )

    monkeypatch.setenv("DOCKPILOT_UPDATE_REPO", repo)
    status = updates.get_update_status(
        current_version="1.2.0",
        fetcher=lambda repo: {
            "latest_version": "1.3.0",
            "release_url": "https://evil.example/releases",
        },
        now=1.0,
    )
    assert status["release_url"] == "https://github.com/lalaio1/dockpilot/releases"


def test_update_status_coalesces_concurrent_force_and_does_not_block_other_versions(monkeypatch):
    monkeypatch.setenv("DOCKPILOT_UPDATE_CHECK", "1")
    monkeypatch.setenv("DOCKPILOT_UPDATE_REPO", "lalaio1/dockpilot")
    calls = []

    def fetcher(repo):
        calls.append(repo)
        return {
            "latest_version": "1.4.0",
            "release_url": "https://github.com/lalaio1/dockpilot/releases/tag/v1.4.0",
        }

    key_lock = updates._key_lock("lalaio1/dockpilot|1.2.0")
    key_lock.acquire()
    real_key_lock = updates._key_lock
    arrived = 0
    arrived_cond = threading.Condition()
    errors: list[BaseException] = []

    def hooked_key_lock(cache_key: str):
        nonlocal arrived
        with arrived_cond:
            arrived += 1
            arrived_cond.notify_all()
        return real_key_lock(cache_key)

    monkeypatch.setattr(updates, "_key_lock", hooked_key_lock)

    results: list[dict] = []

    def worker() -> None:
        try:
            results.append(
                updates.get_update_status(
                    current_version="1.2.0", fetcher=fetcher, force=True, now=10.0
                )
            )
        except BaseException as exc:  # pragma: no cover - diagnóstico
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    try:
        with arrived_cond:
            assert arrived_cond.wait_for(lambda: arrived == 2, timeout=3.0)
    finally:
        key_lock.release()
    for thread in threads:
        thread.join(3.0)
        assert not thread.is_alive()
    assert errors == []
    assert len(results) == 2
    assert len(calls) == 1
    assert all(result["latest_version"] == "1.4.0" for result in results)
    assert all(result["cached"] is False for result in results)

    # Uma consulta lenta de uma versão não pode bloquear outra chave/versão.
    started = threading.Event()
    release = threading.Event()

    def slow_fetcher(repo):
        if threading.current_thread().name == "slow-update":
            started.set()
            release.wait(3.0)
        return {
            "latest_version": "9.9.9",
            "release_url": "https://github.com/lalaio1/dockpilot/releases/tag/v9.9.9",
        }

    slow_errors: list[BaseException] = []

    def slow_worker() -> None:
        try:
            updates.get_update_status(
                current_version="1.0.0", fetcher=slow_fetcher, now=20.0
            )
        except BaseException as exc:  # pragma: no cover - diagnóstico
            slow_errors.append(exc)

    slow = threading.Thread(target=slow_worker, name="slow-update")
    slow.start()
    try:
        assert started.wait(3.0)
        other: list[dict] = []

        def other_worker() -> None:
            other.append(
                updates.get_update_status(
                    current_version="2.0.0", fetcher=slow_fetcher, now=20.0
                )
            )

        fast = threading.Thread(target=other_worker, name="fast-update")
        fast.start()
        fast.join(2.0)
        assert not fast.is_alive(), "outra versão foi bloqueada pela consulta em andamento"
        assert other and other[0]["latest_version"] == "9.9.9"
    finally:
        release.set()
        slow.join(3.0)
    assert slow_errors == []
    # Garante que o teste não deixou threads penduradas.
    time.sleep(0.01)


def test_update_status_force_generation_is_scoped_per_key(monkeypatch):
    monkeypatch.setenv("DOCKPILOT_UPDATE_CHECK", "1")
    monkeypatch.setenv("DOCKPILOT_UPDATE_REPO", "lalaio1/dockpilot")
    calls = {"a": 0, "b": 0}

    def fetch_a(repo):
        calls["a"] += 1
        return {
            "latest_version": "1.4.0",
            "release_url": "https://github.com/lalaio1/dockpilot/releases/tag/v1.4.0",
        }

    def fetch_b(repo):
        calls["b"] += 1
        return {
            "latest_version": "2.1.0",
            "release_url": "https://github.com/lalaio1/dockpilot/releases/tag/v2.1.0",
        }

    seeded = updates.get_update_status(
        current_version="1.2.0", fetcher=fetch_a, now=10.0
    )
    assert seeded["latest_version"] == "1.4.0"
    assert calls == {"a": 1, "b": 0}

    real_key_lock = updates._key_lock
    triggered = False

    def hooked_key_lock(cache_key: str):
        nonlocal triggered
        if cache_key.endswith("|1.2.0") and not triggered:
            triggered = True
            # Uma atualização de OUTRA chave incrementa o cache global, mas
            # não pode fazer a força desta chave reaproveitar cache antigo.
            other = updates.get_update_status(
                current_version="2.0.0", fetcher=fetch_b, now=10.0
            )
            assert other["latest_version"] == "2.1.0"
        return real_key_lock(cache_key)

    monkeypatch.setattr(updates, "_key_lock", hooked_key_lock)
    forced = updates.get_update_status(
        current_version="1.2.0", fetcher=fetch_a, force=True, now=11.0
    )
    assert forced["cached"] is False
    assert forced["latest_version"] == "1.4.0"
    assert calls == {"a": 2, "b": 1}
    assert updates._cache_generations["lalaio1/dockpilot|1.2.0"] == 2
    assert updates._cache_generations["lalaio1/dockpilot|2.0.0"] == 1

    updates.clear_update_cache()
    assert updates._cache == {}
    assert updates._cache_generations == {}


def test_update_status_caches_and_force_refreshes(monkeypatch):
    monkeypatch.setenv("DOCKPILOT_UPDATE_CHECK", "1")
    monkeypatch.setenv("DOCKPILOT_UPDATE_REPO", "lalaio1/dockpilot")
    calls = []
    release = {
        "latest_version": "1.3.0",
        "release_name": "DockPilot 1.3.0",
        "release_url": "https://github.com/lalaio1/dockpilot/releases/tag/v1.3.0",
        "published_at": "2026-12-30T12:00:00Z",
        "notes": "Novidades",
    }

    def fetcher(repo):
        calls.append(repo)
        return dict(release)

    first = updates.get_update_status(current_version="1.2.0", fetcher=fetcher, now=100.0)
    assert first["checked"] is True
    assert first["cached"] is False
    assert first["update_available"] is True
    assert first["latest_version"] == "1.3.0"
    assert first["release_name"] == "DockPilot 1.3.0"
    assert first["notes"] == "Novidades"
    assert calls == ["lalaio1/dockpilot"]

    cached = updates.get_update_status(current_version="1.2.0", fetcher=fetcher, now=200.0)
    assert cached["cached"] is True
    assert cached["update_available"] is True
    assert len(calls) == 1

    forced = updates.get_update_status(current_version="1.2.0", fetcher=fetcher, force=True, now=201.0)
    assert forced["cached"] is False
    assert len(calls) == 2

    expiry = updates.UPDATE_TTL_SECONDS + 202.0
    updates.get_update_status(current_version="1.2.0", fetcher=fetcher, now=expiry)
    assert len(calls) == 3


def test_update_status_handles_network_failure_and_cache(monkeypatch):
    monkeypatch.setenv("DOCKPILOT_UPDATE_CHECK", "1")
    calls = []

    def failing(repo):
        calls.append(repo)
        raise URLError("offline")

    first = updates.get_update_status(current_version="1.2.0", fetcher=failing, now=50.0)
    assert first["checked"] is False
    assert first["update_available"] is False
    assert first["latest_version"] is None
    assert "conexão" in first["error"].lower()
    assert len(calls) == 1

    cached = updates.get_update_status(current_version="1.2.0", fetcher=failing, now=60.0)
    assert cached["cached"] is True
    assert cached["error"] == first["error"]
    assert len(calls) == 1

    updates.get_update_status(current_version="1.2.0", fetcher=failing, force=True, now=61.0)
    assert len(calls) == 2


def test_update_status_disabled_and_repo_sanitization(monkeypatch):
    called = []
    monkeypatch.setenv("DOCKPILOT_UPDATE_CHECK", "0")
    status = updates.get_update_status(
        current_version="1.2.0", fetcher=lambda repo: called.append(repo), now=1.0
    )
    assert status["enabled"] is False
    assert status["update_available"] is False
    assert called == []

    monkeypatch.setenv("DOCKPILOT_UPDATE_CHECK", "1")
    monkeypatch.setenv("DOCKPILOT_UPDATE_REPO", "inválido com espaços")
    assert updates.update_repo() == updates.DEFAULT_UPDATE_REPO
    monkeypatch.setenv("DOCKPILOT_UPDATE_REPO", "minha-org/dockpilot-fork")
    assert updates.update_repo() == "minha-org/dockpilot-fork"


def test_safe_release_url_rejects_non_github_schemes():
    repo = "lalaio1/dockpilot"
    assert updates._safe_release_url(repo, {"html_url": "javascript:alert(1)", "tag_name": "v1.2.3"}) == (
        "https://github.com/lalaio1/dockpilot/releases/tag/v1.2.3"
    )
    assert updates._safe_release_url(
        repo, {"html_url": "https://github.com/lalaio1/dockpilot/releases/tag/v1.2.3"}
    ).endswith("/v1.2.3")


def test_update_endpoint_uses_update_module(monkeypatch):
    monkeypatch.setenv("DOCKPILOT_UPDATE_CHECK", "1")
    monkeypatch.setenv("DOCKPILOT_UPDATE_REPO", "lalaio1/dockpilot")
    calls = []

    def fake_fetch(repo):
        calls.append(repo)
        return {
            "latest_version": "2.0.0",
            "release_name": "DockPilot 2.0.0",
            "release_url": "https://github.com/lalaio1/dockpilot/releases/tag/v2.0.0",
            "published_at": "2026-12-30T00:00:00Z",
            "notes": "Release de teste",
        }

    monkeypatch.setattr(updates, "_fetch_latest_release", fake_fetch)
    app = create_app()
    with TestClient(app) as client:
        resp = client.get("/api/system/update")
        assert resp.status_code == 200
        body = resp.json()
        assert body["current_version"] == config.APP_VERSION
        assert body["latest_version"] == "2.0.0"
        assert body["update_available"] is True
        assert body["checked"] is True
        assert body["release_url"].endswith("/v2.0.0")

        cached = client.get("/api/system/update")
        assert cached.status_code == 200
        assert cached.json()["cached"] is True

        forced = client.get("/api/system/update", params={"force": "true"})
        assert forced.status_code == 200
        assert forced.json()["cached"] is False
        assert len(calls) == 2


def test_update_frontend_markers_and_css_safety():
    template = (PROJECT_ROOT / "templates/index.html").read_text(encoding="utf-8")
    app_js = (PROJECT_ROOT / "static/js/app.js").read_text(encoding="utf-8")
    settings_js = (PROJECT_ROOT / "static/js/pages/settings.js").read_text(encoding="utf-8")
    css = (PROJECT_ROOT / "static/css/updates.css").read_text(encoding="utf-8")

    assert 'id="sidebar-version-text"' in template
    assert 'id="topbar-update"' in template
    assert 'id="topbar-update-label"' in template
    assert "/static/css/updates.css" in template
    assert "DockPilot v1.1.0" not in template

    assert "api.system.update(force)" in app_js
    assert "setSidebarVersion" in app_js
    assert "safeUpdateUrl" in app_js
    assert "dockpilot:update" in app_js
    assert "sessionStorage" in app_js
    assert "Nova versão" in app_js

    assert 'data-action="check-update"' in settings_js
    assert "refreshUpdateInfo" in settings_js
    assert "api.system.update(force)" in settings_js
    assert "Atualize com" in settings_js
    assert "appInfo.version || \"1.1.0\"" not in settings_js
    assert "https://github.com/${esc(repo)}" in settings_js
    assert 'data-action="check-update"' in settings_js

    assert ".topbar-update" in css
    assert ".update-card" in css
    assert "url(" not in css.lower()
    assert "http://" not in css.lower()
    assert "https://" not in css.lower()
    assert "@import" not in css.lower()
    assert css.count("{") == css.count("}")
