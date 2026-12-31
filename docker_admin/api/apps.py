from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Path, Query

from ..apps_catalog import (
    CATEGORY_IDS,
    CatalogError,
    catalog_payload,
    get_app,
)

router = APIRouter(prefix="/api/apps", tags=["aplicações"])


@router.get("")
def list_apps(
    category: str = Query(
        default="",
        max_length=32,
        description="Filtra por categoria: linguagens, bancos, web, devops, monitoramento, midia, produtividade ou seguranca.",
    ),
    q: str = Query(
        default="",
        max_length=120,
        description="Busca por nome, descrição, referência, tag ou variável de ambiente.",
    ),
) -> dict[str, Any]:
    selected = category.strip().lower()
    if selected and selected not in CATEGORY_IDS:
        raise HTTPException(
            status_code=422,
            detail=(
                "Categoria inválida. Use: linguagens, bancos, web, devops, "
                "monitoramento, midia, produtividade ou seguranca."
            ),
        )
    return catalog_payload(category=selected or None, query=q)


@router.get("/{app_id}")
def app_details(
    app_id: str = Path(..., min_length=1, max_length=64),
) -> dict[str, Any]:
    try:
        return get_app(app_id)
    except CatalogError as exc:
        raise HTTPException(
            status_code=404,
            detail="Aplicativo não encontrado no catálogo.",
        ) from exc
