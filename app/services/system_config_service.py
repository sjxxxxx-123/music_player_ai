from __future__ import annotations

from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import yaml

from app.core.config import DEFAULT_CONFIG_PATH, load_settings, reload_settings_inplace, settings
from app.schemas.system_settings import (
    EmbeddingModelItem,
    EmbeddingModelPatch,
    SystemSettingsPatch,
    SystemSettingsRead,
    TextSplitSettingsRead,
    RequestTimeoutSettingsRead,
)


def _load_raw_config() -> dict[str, Any]:
    with DEFAULT_CONFIG_PATH.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _validate_and_persist(candidate: dict[str, Any]) -> None:
    with NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8", delete=False) as tmp:
        temp_path = Path(tmp.name)
        yaml.safe_dump(candidate, tmp, allow_unicode=True, sort_keys=False)

    try:
        load_settings(temp_path)
    finally:
        temp_path.unlink(missing_ok=True)

    with DEFAULT_CONFIG_PATH.open("w", encoding="utf-8") as f:
        yaml.safe_dump(candidate, f, allow_unicode=True, sort_keys=False)

    reload_settings_inplace()


def _ensure_models_node(data: dict[str, Any]) -> dict[str, Any]:
    models = data.setdefault("models", {})
    models.setdefault("embedding_models", [])
    return models


def list_embedding_models() -> list[EmbeddingModelItem]:
    return [EmbeddingModelItem.model_validate(item.model_dump()) for item in settings.models.embedding_models]


def discover_local_embedding_models() -> list[dict[str, Any]]:
    root = Path(settings.models.model_root_path)
    if not root.is_absolute():
        root = (Path(__file__).resolve().parents[2] / root).resolve()

    if not root.exists() or not root.is_dir():
        return []

    items: list[dict[str, Any]] = []
    for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if not child.is_dir():
            continue
        items.append(
            {
                "name": child.name,
                "path": str(child),
                "description": "自动发现的本地模型目录",
            }
        )
    return items


def create_embedding_model(payload: EmbeddingModelItem) -> list[EmbeddingModelItem]:
    data = _load_raw_config()
    models = _ensure_models_node(data)
    items = list(models.get("embedding_models") or [])

    if any(str(item.get("name", "")).strip() == payload.name for item in items):
        raise ValueError("Embedding 模型名称已存在")

    items.append(payload.model_dump())
    models["embedding_models"] = items

    _validate_and_persist(data)
    return list_embedding_models()


def update_embedding_model(name: str, patch: EmbeddingModelPatch) -> list[EmbeddingModelItem]:
    data = _load_raw_config()
    models = _ensure_models_node(data)
    items = list(models.get("embedding_models") or [])

    changed = False
    patch_data = patch.model_dump(exclude_unset=True)
    for item in items:
        if str(item.get("name", "")).strip() != name:
            continue
        item.update(patch_data)
        changed = True
        break

    if not changed:
        raise ValueError("Embedding 模型不存在")

    models["embedding_models"] = items
    _validate_and_persist(data)
    return list_embedding_models()


def delete_embedding_model(name: str) -> list[EmbeddingModelItem]:
    if name == settings.models.default_embedding_model:
        raise ValueError("默认模型不能删除，请先切换默认模型")

    data = _load_raw_config()
    models = _ensure_models_node(data)
    items = list(models.get("embedding_models") or [])
    kept = [item for item in items if str(item.get("name", "")).strip() != name]

    if len(kept) == len(items):
        raise ValueError("Embedding 模型不存在")

    models["embedding_models"] = kept
    _validate_and_persist(data)
    return list_embedding_models()


def set_default_embedding_model(name: str) -> SystemSettingsRead:
    existing = {item.name for item in settings.models.embedding_models}
    if name not in existing:
        raise ValueError("默认模型必须在 embedding_models 列表中")

    data = _load_raw_config()
    models = _ensure_models_node(data)
    models["default_embedding_model"] = name
    _validate_and_persist(data)
    return get_system_settings()


def get_system_settings() -> SystemSettingsRead:
    return SystemSettingsRead(
        model_root_path=settings.models.model_root_path,
        default_embedding_model=settings.models.default_embedding_model,
        text_split=TextSplitSettingsRead(
            default_chunk_size=settings.text_split.default_chunk_size,
            default_chunk_overlap=settings.text_split.default_chunk_overlap,
        ),
        upload_max_file_size_mb=settings.upload.max_file_size_mb,
        chroma_persist_path=settings.vector_db.chroma_persist_path,
        request_timeout=RequestTimeoutSettingsRead(
            retrieval_timeout_seconds=settings.chat.retrieval_timeout_seconds,
            answer_generation_timeout_seconds=settings.chat.answer_generation_timeout_seconds,
        ),
    )


def update_system_settings(patch: SystemSettingsPatch) -> SystemSettingsRead:
    payload = patch.model_dump(exclude_unset=True)
    data = _load_raw_config()

    models = data.setdefault("models", {})
    upload = data.setdefault("upload", {})
    vector_db = data.setdefault("vector_db", {})
    chat = data.setdefault("chat", {})
    text_split = data.setdefault("text_split", {})

    if "model_root_path" in payload:
        models["model_root_path"] = payload["model_root_path"]

    if "default_embedding_model" in payload:
        models["default_embedding_model"] = payload["default_embedding_model"]

    if "upload_max_file_size_mb" in payload:
        upload["max_file_size_mb"] = payload["upload_max_file_size_mb"]

    if "chroma_persist_path" in payload:
        vector_db["chroma_persist_path"] = payload["chroma_persist_path"]

    if payload.get("request_timeout"):
        rt = payload["request_timeout"]
        if "retrieval_timeout_seconds" in rt:
            chat["retrieval_timeout_seconds"] = rt["retrieval_timeout_seconds"]
        if "answer_generation_timeout_seconds" in rt:
            chat["answer_generation_timeout_seconds"] = rt["answer_generation_timeout_seconds"]

    if payload.get("text_split"):
        split = payload["text_split"]
        if "default_chunk_size" in split:
            text_split["default_chunk_size"] = split["default_chunk_size"]
        if "default_chunk_overlap" in split:
            text_split["default_chunk_overlap"] = split["default_chunk_overlap"]

    _validate_and_persist(data)
    return get_system_settings()
