from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from .. import config, updates
from ..audit import audit_log
from ..docker_client import DockerError, _parse_size
from ..models import AppSettings, CleanupPayload, RestorePayload
from ..monitoring import enrich_stats
from ..runtime import docker, profiles, settings_store

router = APIRouter(prefix="/api/system", tags=["sistema"])
logger = logging.getLogger("dockpilot.system")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _size_from_docker_text(value: str) -> int:
    first = str(value or "").strip().split()[0] if str(value or "").strip() else ""
    return _parse_size(first)


def _reclaimable_from_disk(disk: list[dict[str, Any]]) -> int:
    total = 0
    for item in disk:
        total += _size_from_docker_text(str(item.get("reclaimable") or ""))
    return total


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "app": config.APP_NAME, "version": config.APP_VERSION}


@router.get("/overview")
def overview() -> dict:
    data = docker.overview()
    data["app"] = {"name": config.APP_NAME, "version": config.APP_VERSION}
    return data


@router.get("/update")
def check_update(force: bool = Query(default=False)) -> dict[str, Any]:
    return updates.get_update_status(force=force)


@router.get("/settings", response_model=AppSettings)
def get_settings() -> AppSettings:
    return settings_store.load()


@router.put("/settings", response_model=AppSettings)
def put_settings(payload: AppSettings) -> AppSettings:
    return settings_store.save(payload)


@router.get("/audit")
def list_audit(limit: int = Query(default=200, ge=1, le=1000)) -> dict[str, Any]:
    entries, total = audit_log.list(limit=limit)
    current = settings_store.load()
    return {
        "entries": entries,
        "total": total,
        "enabled": bool(current.audit_enabled),
        "max_entries": int(current.audit_max_entries),
    }


@router.delete("/audit")
def clear_audit() -> dict[str, Any]:
    removed = audit_log.clear()
    return {
        "ok": True,
        "removed": int(removed),
        "message": "Registro de auditoria limpo.",
    }


@router.get("/stats")
def system_stats() -> dict[str, Any]:
    containers = docker.stats()
    try:
        inventory = docker.list_containers()
    except Exception:
        inventory = []
    containers = enrich_stats(containers, inventory)
    host = docker.host_resources()
    return {"timestamp": _now_iso(), "containers": containers, "host": host}


@router.get("/cleanup-preview")
def cleanup_preview() -> dict[str, Any]:
    containers = docker.list_containers()
    images = docker.list_images()
    volumes = docker.list_volumes()
    networks = docker.list_networks()
    disk = docker.disk_usage()

    used_volumes: set[str] = set()
    used_networks: set[str] = set()
    for container in containers:
        for mount in str(container.get("mounts") or "").split(","):
            source = mount.strip().split(":", 1)[0].strip()
            if source:
                used_volumes.add(source)
        for net in str(container.get("networks") or "").split(","):
            name = net.strip()
            if name:
                used_networks.add(name)

    stopped = [c for c in containers if c.get("state") in ("created", "exited", "dead")]
    dangling = [i for i in images if i.get("dangling")]
    unused_images = [i for i in images if str(i.get("containers") or "0").strip() == "0"]
    unused_volumes = [v for v in volumes if v.get("name") not in used_volumes]
    unused_networks = [
        n for n in networks if not n.get("builtin") and n.get("name") not in used_networks
    ]
    build_cache = next((d for d in disk if d.get("type") == "Build Cache"), None)

    limit = 100
    return {
        "timestamp": _now_iso(),
        "containers": {
            "count": len(stopped),
            "names": [c["name"] for c in stopped[:limit]],
        },
        "images": {
            "dangling_count": len(dangling),
            "dangling": [i.get("display_name") or i.get("reference") or i.get("id") for i in dangling[:limit]],
            "unused_count": len(unused_images),
            "unused": [i.get("display_name") or i.get("reference") or i.get("id") for i in unused_images[:limit]],
        },
        "volumes": {
            "count": len(unused_volumes),
            "names": [v["name"] for v in unused_volumes[:limit]],
        },
        "networks": {
            "count": len(unused_networks),
            "names": [n["name"] for n in unused_networks[:limit]],
        },
        "builder": {
            "count": int((build_cache or {}).get("total_count") or 0),
            "size": str((build_cache or {}).get("size") or "0B"),
            "reclaimable": str((build_cache or {}).get("reclaimable") or "0B"),
            "reclaimable_bytes": _size_from_docker_text(
                str((build_cache or {}).get("reclaimable") or "0B")
            ),
        },
        "disk_usage": disk,
        "total_reclaimable_bytes": _reclaimable_from_disk(disk),
    }


_CLEANUP_LABELS = {
    "containers": "Containers parados removidos.",
    "images": "Imagens sem uso removidas.",
    "volumes": "Volumes sem uso removidos.",
    "networks": "Redes sem uso removidas.",
    "builder": "Cache de build removido.",
}


@router.post("/cleanup")
def cleanup(payload: CleanupPayload) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    failed: list[str] = []
    succeeded = 0
    for target in payload.targets:
        if target == "images":
            label = (
                "Imagens sem uso (incluindo com tag) removidas."
                if payload.all_images
                else _CLEANUP_LABELS["images"]
            )
        else:
            label = _CLEANUP_LABELS[target]
        try:
            if target == "containers":
                output = docker.prune_containers()
            elif target == "images":
                output = docker.prune_images(all_images=payload.all_images)
            elif target == "volumes":
                output = docker.prune_volumes()
            elif target == "networks":
                output = docker.prune_networks()
            else:
                output = docker.prune_build_cache()
        except DockerError as exc:
            failed.append(target)
            logger.warning(
                "Falha ao limpar %s: %s", target, exc.message
            )
            results.append(
                {
                    "target": target,
                    "label": label,
                    "output": None,
                    "ok": False,
                    "error": exc.message,
                    "hint": exc.hint,
                    "status_code": exc.status_code,
                }
            )
            continue
        succeeded += 1
        results.append({"target": target, "label": label, "output": output, "ok": True})

    if not failed:
        done = ", ".join(r["target"] for r in results)
        return {
            "ok": True,
            "message": f"Limpeza concluída ({done}).",
            "results": results,
        }
    if succeeded == 0:
        message = f"Não foi possível concluir a limpeza ({', '.join(failed)})."
    else:
        message = (
            f"Limpeza concluída parcialmente: {succeeded} de {len(results)} tipo(s). "
            f"Falha em: {', '.join(failed)}."
        )
    return {
        "ok": False,
        "message": message,
        "results": results,
    }


@router.get("/backup")
def export_backup() -> JSONResponse:
    now = datetime.now(timezone.utc)
    payload = {
        "app": config.APP_NAME,
        "schema": 1,
        "version": config.APP_VERSION,
        "exported_at": now.isoformat(timespec="seconds"),
        "settings": settings_store.load().model_dump(mode="json"),
        "profiles": profiles.export_data(),
    }
    filename = f"dockpilot-backup-{now.strftime('%Y%m%d-%H%M%S')}.json"
    return JSONResponse(
        payload,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/restore")
def restore_backup(payload: RestorePayload) -> dict[str, Any]:
    imported = 0
    if payload.mode == "replace" or payload.profiles:
        try:
            imported = profiles.restore(payload.profiles, mode=payload.mode)
        except ValueError as exc:
            raise DockerError(str(exc), status_code=400) from exc
    settings_restored = False
    if payload.settings is not None:
        settings_store.save(payload.settings)
        settings_restored = True
    mode_label = (
        "substituindo os perfis existentes" if payload.mode == "replace" else "mesclando com os existentes"
    )
    parts = []
    if settings_restored:
        parts.append("configurações restauradas")
    if imported or payload.mode == "replace":
        parts.append(f"{imported} perfil(is) importado(s), {mode_label}")
    if not parts:
        parts.append("nada para importar")
    return {
        "ok": True,
        "message": "Backup importado: " + "; ".join(parts) + ".",
        "settings_restored": settings_restored,
        "profiles_imported": imported,
        "mode": payload.mode,
    }
