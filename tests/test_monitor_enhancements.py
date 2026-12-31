from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from docker_admin.api import system as system_api
from docker_admin.main import create_app
from docker_admin.monitoring import (
    ALERT_RESTARTING,
    ALERT_UNHEALTHY,
    enrich_stats,
    merge_container_monitoring,
)

ROOT = Path(__file__).resolve().parent.parent


def _stat(**overrides):
    item = {
        "id": "a" * 12,
        "name": "web",
        "cpu_percent": 12.5,
        "mem_percent": 25.0,
        "mem_used": 1024,
        "mem_limit": 4096,
        "net_rx": 10,
        "net_tx": 20,
        "block_read": 3,
        "block_write": 4,
        "pids": 2,
    }
    item.update(overrides)
    return item


def _container(**overrides):
    item = {
        "id": "a" * 64,
        "short_id": "a" * 12,
        "name": "web",
        "state": "running",
        "status": "Up 2 hours",
    }
    item.update(overrides)
    return item


def test_enrich_stats_preserves_metrics_and_does_not_mutate_inputs():
    stats = [_stat(extra_field="preservar")]
    containers = [_container(status="Up 2 hours (healthy)")]
    original_stats = [dict(item) for item in stats]
    original_containers = [dict(item) for item in containers]

    result = enrich_stats(stats, containers)

    assert len(result) == 1
    item = result[0]
    assert item is not stats[0]
    for key in (
        "id",
        "name",
        "cpu_percent",
        "mem_percent",
        "mem_used",
        "mem_limit",
        "net_rx",
        "net_tx",
        "block_read",
        "block_write",
        "pids",
        "extra_field",
    ):
        assert item[key] == stats[0][key], key

    assert item["state"] == "running"
    assert item["status"] == "Up 2 hours (healthy)"
    assert item["health"] == "healthy"
    assert item["alerts"] == []
    assert item["needs_attention"] is False

    # Entradas originais permanecem intactas (sem mutação).
    assert stats == original_stats
    assert containers == original_containers
    assert "alerts" not in stats[0]
    assert "state" not in stats[0]


def test_enrich_stats_detects_unhealthy_and_health_starting():
    stats = [
        _stat(id="a" * 12, name="db", health="UNHEALTHY"),
        _stat(id="b" * 12, name="api", status="Up 5 minutes (unhealthy)"),
        _stat(id="c" * 12, name="worker", status="Up 3 seconds (health: starting)"),
    ]
    containers = [
        _container(id="a" * 64, short_id="a" * 12, name="db", state="running", status="Up 1 hour (unhealthy)"),
        _container(id="b" * 64, short_id="b" * 12, name="api", state="running", status="Up 5 minutes (unhealthy)"),
        _container(id="c" * 64, short_id="c" * 12, name="worker", state="running", status="Up 3 seconds (health: starting)"),
    ]

    result = {item["name"]: item for item in enrich_stats(stats, containers)}

    assert result["db"]["health"] == "unhealthy"
    assert result["db"]["alerts"] == [ALERT_UNHEALTHY]
    assert result["db"]["needs_attention"] is True
    assert result["api"]["health"] == "unhealthy"
    assert result["api"]["alerts"] == [ALERT_UNHEALTHY]
    assert result["worker"]["health"] == "starting"
    assert result["worker"]["alerts"] == []
    assert result["worker"]["needs_attention"] is False


def test_enrich_stats_includes_restarting_container_missing_from_stats_with_zero_metrics():
    stats = [_stat()]
    containers = [
        _container(id="z" * 64, short_id="z" * 12, name="zumbi", state="exited", status="Exited (0) 2 minutes ago"),
        _container(status="Up 2 hours (healthy)"),
        _container(
            id="b" * 64,
            short_id="b" * 12,
            name="api",
            state="Restarting",
            status="Restarting (1) 5 seconds ago",
        ),
    ]

    result = enrich_stats(stats, containers)

    # Ordem de stats preservada; restantes ordenados por nome.
    assert [item["name"] for item in result] == ["web", "api", "zumbi"]
    web, api, zumbi = result
    assert web["cpu_percent"] == 12.5
    assert api["state"] == "restarting"
    assert api["status"] == "Restarting (1) 5 seconds ago"
    # "Restarting" não deve ser confundido com health "starting".
    assert api["health"] == ""
    assert api["alerts"] == [ALERT_RESTARTING]
    assert api["needs_attention"] is True
    for key in (
        "cpu_percent",
        "mem_percent",
        "mem_used",
        "mem_limit",
        "net_rx",
        "net_tx",
        "block_read",
        "block_write",
        "pids",
    ):
        assert api[key] == (0.0 if key in {"cpu_percent", "mem_percent"} else 0), key
        assert zumbi[key] == (0.0 if key in {"cpu_percent", "mem_percent"} else 0), key
    assert zumbi["state"] == "exited"
    assert zumbi["alerts"] == []
    assert zumbi["needs_attention"] is False


def test_enrich_stats_matches_by_id_and_combines_alerts_in_canonical_order():
    stats = [_stat(id="abc123def456789", name="nome-antigo")]
    containers = [
        _container(
            id="abc123def456789" + "0" * 51,
            short_id="abc123def456",
            name="nome-novo",
            state="restarting",
            status="Up 1 minute (unhealthy)",
        )
    ]

    result = enrich_stats(stats, containers)

    assert len(result) == 1
    item = result[0]
    assert item["name"] == "nome-antigo"
    assert item["state"] == "restarting"
    assert item["health"] == "unhealthy"
    assert item["alerts"] == [ALERT_UNHEALTHY, ALERT_RESTARTING]
    assert item["needs_attention"] is True


def test_enrich_stats_deduplicates_by_name_case_insensitive_and_id():
    stats = [_stat(id="a" * 12, name="Web")]
    containers = [
        _container(id="a" * 64, short_id="a" * 12, name="web", state="running", status="Up"),
        _container(id="b" * 64, short_id="b" * 12, name="api", state="running", status="Up"),
        _container(id="c" * 64, short_id="c" * 12, name="API", state="restarting", status="Restarting"),
        _container(id="a" * 64, short_id="a" * 12, name="outro-nome", state="running", status="Up"),
    ]

    result = enrich_stats(stats, containers)

    assert len(result) == 2
    assert [item["name"] for item in result] == ["Web", "api"]
    assert result[0]["alerts"] == []
    assert result[1]["alerts"] == []
    assert result[1]["status"] == "Up"


def test_enrich_stats_handles_none_empty_and_missing_fields_safely():
    assert enrich_stats(None, None) == []
    assert enrich_stats([], []) == []

    unmatched = enrich_stats([_stat(id="", name="sem-info")], None)
    assert len(unmatched) == 1
    item = unmatched[0]
    assert item["state"] == ""
    assert item["status"] == ""
    assert item["health"] == ""
    assert item["alerts"] == []
    assert item["needs_attention"] is False

    from_inventory = enrich_stats(
        None,
        [
            _container(
                id="r" * 12,
                short_id="",
                name="crash",
                state="restarting",
                status="Restarting (137) 2 seconds ago",
            )
        ],
    )
    assert len(from_inventory) == 1
    assert from_inventory[0]["name"] == "crash"
    assert from_inventory[0]["alerts"] == [ALERT_RESTARTING]
    assert from_inventory[0]["cpu_percent"] == 0.0

    assert merge_container_monitoring is enrich_stats


class _FakeStatsDocker:
    def __init__(self, stats, containers=None, fail_inventory=False):
        self._stats = stats
        self._containers = containers or []
        self._fail_inventory = fail_inventory

    def stats(self):
        return self._stats

    def list_containers(self):
        if self._fail_inventory:
            raise RuntimeError("inventário indisponível")
        return self._containers

    def host_resources(self):
        return {"cpus": 4, "mem_total": 1024}


def test_system_stats_endpoint_enriches_inventory_and_adds_restarting(monkeypatch):
    fake = _FakeStatsDocker(
        [_stat()],
        [
            _container(status="Up 2 hours (unhealthy)"),
            _container(
                id="b" * 64,
                short_id="b" * 12,
                name="api",
                state="restarting",
                status="Restarting (1) 5 seconds ago",
            ),
        ],
    )
    monkeypatch.setattr(system_api, "docker", fake)

    with TestClient(create_app()) as client:
        resp = client.get("/api/system/stats")

    assert resp.status_code == 200
    body = resp.json()
    by_name = {item["name"]: item for item in body["containers"]}
    assert by_name["web"]["health"] == "unhealthy"
    assert by_name["web"]["alerts"] == [ALERT_UNHEALTHY]
    assert by_name["web"]["needs_attention"] is True
    assert by_name["api"]["state"] == "restarting"
    assert by_name["api"]["alerts"] == [ALERT_RESTARTING]
    assert by_name["api"]["needs_attention"] is True
    assert by_name["api"]["cpu_percent"] == 0.0
    assert body["host"]["cpus"] == 4


def test_system_stats_endpoint_keeps_stats_when_inventory_fails(monkeypatch):
    fake = _FakeStatsDocker([_stat()], fail_inventory=True)
    monkeypatch.setattr(system_api, "docker", fake)

    with TestClient(create_app()) as client:
        resp = client.get("/api/system/stats")

    assert resp.status_code == 200
    containers = resp.json()["containers"]
    assert len(containers) == 1
    assert containers[0]["name"] == "web"
    assert containers[0]["cpu_percent"] == 12.5
    assert containers[0]["alerts"] == []
    assert containers[0]["needs_attention"] is False


def test_frontend_monitor_has_container_history_and_alert_ui_markers():
    js = (ROOT / "static" / "js" / "pages" / "monitor.js").read_text(encoding="utf-8")
    charts = (ROOT / "static" / "js" / "charts.js").read_text(encoding="utf-8")

    # API de gráficos preservada e sparkline utilizada por container.
    assert "export function sparkline(" in charts
    assert "export function gauge(" in charts
    assert "export function lineChart(" in charts
    assert 'from "../charts.js"' in js
    assert "sparkline" in js
    assert js.count("sparkline(hist.") >= 4

    # Histórico global e por container com o mesmo limite.
    assert "const MAX_HISTORY = 40;" in js
    assert "const containerHistory = new Map();" in js
    assert "recordContainerHistory(" in js
    assert "containerHistory.get(" in js
    assert "containerHistory.delete(" in js
    for key in ("cpu", "mem", "netRx", "netTx"):
        assert f".{key}.push(" in js, key

    # Alertas e destaque acessível de unhealthy/reinício.
    for marker in (
        'id="monitor-alerts"',
        'role="alert"',
        'aria-live="polite"',
        "monitor-alert-banner",
        "monitor-row-alert",
        "monitor-row-unhealthy",
        "monitor-row-restarting",
        "monitor-badge-unhealthy",
        "monitor-badge-restarting",
        'data-alerts="',
        "unhealthy",
        "restarting",
        "sr-only",
        "renderAlerts(",
        "containerAlerts(",
    ):
        assert marker in js, marker

    # Marcadores existentes do monitor preservados.
    for marker in (
        "const history = {",
        "api.system.stats()",
        "monitor-live-btn",
        "monitor-table-wrap",
        "monitor-search",
        "monitor-sort",
        'data-action="refresh"',
        'data-action="toggle-live"',
        'data-testid="monitor-row"',
        "hasOpenOverlay",
        "MAX_HISTORY",
        "schedule()",
        "silentRefresh",
        "const focusSnapshot =",
        'focused.id === "monitor-search" || focused.id === "monitor-sort"',
        "next.focus({ preventScroll: true });",
        "next.setSelectionRange(",
        "focusSnapshot.direction",
    ):
        assert marker in js, marker

    # Dados dinâmicos escapados e sem handlers inline.
    assert 'const name = escapeHtml(c.name || "?");' in js
    assert "escapeHtml(item.name)" in js
    assert "escapeHtml(meta.title)" in js
    assert re.search(r"\son[a-z]+\s*=", js, re.IGNORECASE) is None
    assert "innerHTML = c." not in js


def test_monitor_css_is_scoped_safe_and_responsive():
    css = (ROOT / "static" / "css" / "monitor.css").read_text(encoding="utf-8")

    assert len(css) > 500
    assert css.count("{") == css.count("}")
    assert "@import" not in css
    assert "http://" not in css and "https://" not in css
    assert "url(" not in css
    assert "<script" not in css.lower()
    assert "expression(" not in css.lower()

    for selector in (
        ".monitor-alerts",
        ".monitor-alert-banner",
        ".monitor-alert-icon",
        ".monitor-alert-body",
        ".monitor-alert-chip",
        ".monitor-row-alert",
        ".monitor-row-unhealthy",
        ".monitor-row-restarting",
        ".monitor-row-badges",
        ".monitor-badge-unhealthy",
        ".monitor-badge-restarting",
        ".monitor-spark-wrap",
        ".monitor-net-sparks",
    ):
        assert selector in css, selector

    assert "var(--" in css
    assert ":focus-visible" in css
    assert "@media" in css
    assert "prefers-reduced-motion" in css
