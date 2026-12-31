"""Enriquecimento puro das métricas de monitoramento.

Este módulo não faz chamadas ao Docker nem I/O. Ele cruza a lista de métricas
retornada por ``docker.stats()`` com a listagem de containers
(``docker.list_containers()``) para acrescentar estado/saúde e sinalizar
containers que precisam de atenção, incluindo containers sem métricas (por
exemplo, em reinício ou parados).
"""

from __future__ import annotations

from typing import Any

ALERT_UNHEALTHY = "unhealthy"
ALERT_RESTARTING = "restarting"


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _normalized_name(value: Any) -> str:
    return _text(value).lstrip("/").strip().casefold()


def _normalized_id(value: Any) -> str:
    return _text(value).casefold()


def _normalize_health(value: Any) -> str:
    raw = _text(value).casefold()
    if not raw or raw in {"none", "-", "n/a"}:
        return ""
    if "unhealthy" in raw:
        return "unhealthy"
    if raw == "starting" or "health: starting" in raw or "(starting" in raw:
        return "starting"
    if "healthy" in raw:
        return "healthy"
    return raw


def _health_from_status(status: Any) -> str:
    raw = _text(status).casefold()
    if not raw:
        return ""
    if "unhealthy" in raw:
        return "unhealthy"
    if "health: starting" in raw or "(starting" in raw:
        return "starting"
    if "healthy" in raw:
        return "healthy"
    return ""


def _derive_health(health_value: Any, status_value: Any = "") -> str:
    health = _normalize_health(health_value)
    if health:
        return health
    return _health_from_status(status_value)


def _detect_alerts(state: str, status: str, health: str) -> list[str]:
    haystack = " ".join(part for part in (state, status, health) if part).casefold()
    alerts: list[str] = []
    if ALERT_UNHEALTHY in haystack:
        alerts.append(ALERT_UNHEALTHY)
    if ALERT_RESTARTING in haystack:
        alerts.append(ALERT_RESTARTING)
    return alerts


def _ids_match(first: str, second: str) -> bool:
    if not first or not second:
        return False
    return (
        first == second
        or first.startswith(second)
        or second.startswith(first)
    )


def _matches_container(stat: dict[str, Any], container: dict[str, Any]) -> bool:
    stat_name = _normalized_name(stat.get("name"))
    container_name = _normalized_name(container.get("name"))
    if stat_name and container_name and stat_name == container_name:
        return True
    stat_id = _normalized_id(stat.get("id"))
    if not stat_id:
        return False
    container_ids = (
        _normalized_id(container.get("id")),
        _normalized_id(container.get("short_id")),
    )
    return any(_ids_match(stat_id, candidate_id) for candidate_id in container_ids)


def _id_already_seen(container: dict[str, Any], seen_ids: list[str]) -> bool:
    if not seen_ids:
        return False
    for key in ("id", "short_id"):
        candidate_id = _normalized_id(container.get(key))
        if candidate_id and any(_ids_match(candidate_id, seen_id) for seen_id in seen_ids):
            return True
    return False


def enrich_stats(
    stats: list[dict[str, Any]] | None,
    containers: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Retorna uma nova lista de métricas enriquecida com estado e alertas.

    Contrato dos campos adicionados/garantidos em cada item:

    - ``state`` (str): estado do container em minúsculas (ex.: ``"running"``,
      ``"restarting"``). Vazio quando desconhecido.
    - ``status`` (str): texto de status do Docker (ex.:
      ``"Restarting (1) 5 seconds ago"``). Vazio quando desconhecido.
    - ``health`` (str): ``"healthy"``, ``"unhealthy"``, ``"starting"`` ou o
      valor normalizado informado; vazio quando ausente/desconhecido.
    - ``alerts`` (list[str]): códigos detectados, na ordem canônica
      ``["unhealthy", "restarting"]`` (apenas os aplicáveis).
    - ``needs_attention`` (bool): atalho booleano equivalente a
      ``bool(alerts)``.

    Todos os campos originais de cada item de ``stats`` são preservados por
    cópia superficial (as entradas de entrada não são mutadas). Containers de
    ``containers`` que não apareceram em ``stats`` são acrescentados com as
    métricas numéricas zeradas, sem duplicar por nome/id. A ordem de ``stats``
    é preservada e os itens extras são ordenados por nome/id.
    """

    stat_items = [
        item for item in (stats if isinstance(stats, (list, tuple)) else []) if isinstance(item, dict)
    ]
    container_items = [
        item
        for item in (containers if isinstance(containers, (list, tuple)) else [])
        if isinstance(item, dict)
    ]

    result: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    seen_ids: list[str] = []

    for raw in stat_items:
        matched = next(
            (container for container in container_items if _matches_container(raw, container)),
            None,
        )
        if matched is not None:
            state = _text(matched.get("state") or raw.get("state")).casefold()
            status = _text(matched.get("status") or raw.get("status"))
            health_raw = matched.get("health") or raw.get("health")
        else:
            state = _text(raw.get("state")).casefold()
            status = _text(raw.get("status"))
            health_raw = raw.get("health")
        health = _derive_health(health_raw, status)
        alerts = _detect_alerts(state, status, health)

        enriched = dict(raw)
        enriched["state"] = state
        enriched["status"] = status
        enriched["health"] = health
        enriched["alerts"] = alerts
        enriched["needs_attention"] = bool(alerts)
        result.append(enriched)

        name_key = _normalized_name(enriched.get("name"))
        if name_key:
            seen_names.add(name_key)
        stat_id = _normalized_id(enriched.get("id"))
        if stat_id:
            seen_ids.append(stat_id)

    candidates: list[tuple[str, str, dict[str, Any], str, str]] = []
    for container in container_items:
        name = _text(container.get("name")).lstrip("/").strip()
        container_id = _text(container.get("id")) or _text(container.get("short_id"))
        if not name and not container_id:
            continue
        if not name:
            name = container_id
        name_key = _normalized_name(name)
        if name_key in seen_names or _id_already_seen(container, seen_ids):
            continue
        candidates.append((name_key, container_id.casefold(), container, name, container_id))

    candidates.sort(key=lambda item: (item[0], item[1]))

    for name_key, _sort_id, container, name, container_id in candidates:
        if name_key in seen_names or _id_already_seen(container, seen_ids):
            continue
        state = _text(container.get("state")).casefold()
        status = _text(container.get("status"))
        health = _derive_health(container.get("health"), status)
        alerts = _detect_alerts(state, status, health)
        result.append(
            {
                "id": container_id,
                "name": name,
                "cpu_percent": 0.0,
                "mem_percent": 0.0,
                "mem_used": 0,
                "mem_limit": 0,
                "net_rx": 0,
                "net_tx": 0,
                "block_read": 0,
                "block_write": 0,
                "pids": 0,
                "state": state,
                "status": status,
                "health": health,
                "alerts": alerts,
                "needs_attention": bool(alerts),
            }
        )
        seen_names.add(name_key)
        if container_id:
            seen_ids.append(_normalized_id(container_id))

    return result


# Aliás descritivo para integração em rotas/API.
merge_container_monitoring = enrich_stats
