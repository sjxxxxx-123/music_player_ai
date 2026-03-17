from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import require_roles
from app.core.config import reload_settings_inplace
from app.models.user import UserRole
from app.schemas.system_settings import (
    EmbeddingDefaultUpdate,
    EmbeddingModelItem,
    EmbeddingModelPatch,
    SystemSettingsPatch,
    SystemSettingsRead,
)
from app.services.system_config_service import (
    create_embedding_model,
    delete_embedding_model,
    discover_local_embedding_models,
    get_system_settings,
    list_embedding_models,
    set_default_embedding_model,
    update_embedding_model,
    update_system_settings,
)


router = APIRouter(prefix="/system", tags=["system-settings"])
admin_required = require_roles([UserRole.admin])


@router.get("/embedding-models", response_model=list[EmbeddingModelItem])
def get_embedding_models(_: object = Depends(admin_required)) -> list[EmbeddingModelItem]:
    return list_embedding_models()


@router.get("/embedding-models/discover")
def discover_embedding_models(_: object = Depends(admin_required)) -> dict[str, list[dict[str, object]]]:
    return {"items": discover_local_embedding_models()}


@router.post("/embedding-models", response_model=list[EmbeddingModelItem], status_code=status.HTTP_201_CREATED)
def create_embedding_model_item(
    payload: EmbeddingModelItem,
    _: object = Depends(admin_required),
) -> list[EmbeddingModelItem]:
    try:
        return create_embedding_model(payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.patch("/embedding-models/{name}", response_model=list[EmbeddingModelItem])
def patch_embedding_model_item(
    name: str,
    payload: EmbeddingModelPatch,
    _: object = Depends(admin_required),
) -> list[EmbeddingModelItem]:
    try:
        return update_embedding_model(name, payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.delete("/embedding-models/{name}", response_model=list[EmbeddingModelItem])
def delete_embedding_model_item(
    name: str,
    _: object = Depends(admin_required),
) -> list[EmbeddingModelItem]:
    try:
        return delete_embedding_model(name)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.put("/embedding-models/default", response_model=SystemSettingsRead)
def update_default_embedding_model(
    payload: EmbeddingDefaultUpdate,
    _: object = Depends(admin_required),
) -> SystemSettingsRead:
    try:
        return set_default_embedding_model(payload.name)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/settings", response_model=SystemSettingsRead)
def get_settings(_: object = Depends(admin_required)) -> SystemSettingsRead:
    return get_system_settings()


@router.patch("/settings", response_model=SystemSettingsRead)
def patch_settings(
    payload: SystemSettingsPatch,
    _: object = Depends(admin_required),
) -> SystemSettingsRead:
    try:
        return update_system_settings(payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/settings/reload", response_model=SystemSettingsRead)
def reload_settings(_: object = Depends(admin_required)) -> SystemSettingsRead:
    reload_settings_inplace()
    return get_system_settings()
