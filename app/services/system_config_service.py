from __future__ import annotations

import logging
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import yaml

from app.core.config import BASE_DIR, DEFAULT_CONFIG_PATH, load_settings, reload_settings_inplace, settings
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


logger = logging.getLogger(__name__)


def _ensure_models_node(data: dict[str, Any]) -> dict[str, Any]:
    models = data.setdefault("models", {})
    models.setdefault("embedding_models", [])
    return models


def _resolve_path(raw_path: str) -> Path:
    p = Path(raw_path)
    if not p.is_absolute():
        p = (BASE_DIR / p).resolve()
    return p


def _validate_local_model(name: str, path: str, declared_dimension: int | None) -> None:
    """校验本地模型路径存在，并在声明了维度时验证实际维度是否匹配。"""
    resolved = _resolve_path(path)
    if not resolved.exists() or not resolved.is_dir():
        raise ValueError(
            f"模型路径不存在或不是目录: {resolved}\n"
            "请确认路径正确，或先将模型文件放到该目录下再添加。"
        )

    if declared_dimension is None:
        return  # 未声明维度时只校验路径，不加载模型

    try:
        import torch
        from sentence_transformers import SentenceTransformer

        device = "cuda" if torch.cuda.is_available() else "cpu"
        logger.info(f"[validate] 加载本地模型以验证维度: {resolved}")
        model = SentenceTransformer(model_name_or_path=str(resolved), device=device)
        test_vec = model.encode(["test"], normalize_embeddings=True, convert_to_numpy=True)
        actual_dim = test_vec.shape[1]
        if actual_dim != declared_dimension:
            raise ValueError(
                f"填写的维度 {declared_dimension} 与模型实际维度 {actual_dim} 不符，"
                f"请将 dimension 修改为 {actual_dim}。"
            )
        logger.info(f"[validate] 维度验证通过: {name}, dimension={actual_dim}")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"模型加载校验失败 ({name}): {exc}") from exc


def list_embedding_models() -> list[EmbeddingModelItem]:
    return [EmbeddingModelItem.model_validate(item.model_dump()) for item in settings.models.embedding_models]


def _resolve_discover_model_path(model_dir: Path) -> Path:
    """Return a loadable model path; for HF cache dirs, prefer snapshots/<hash>."""
    if not model_dir.name.startswith("models--"):
        return model_dir

    snapshots_dir = model_dir / "snapshots"
    if not snapshots_dir.exists() or not snapshots_dir.is_dir():
        return model_dir

    snapshot_candidates = [p for p in snapshots_dir.iterdir() if p.is_dir()]
    if not snapshot_candidates:
        return model_dir

    # Prefer the most recently modified snapshot if multiple hashes exist.
    snapshot_candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return snapshot_candidates[0]


def discover_local_embedding_models() -> list[dict[str, Any]]:
    # 每次都直接读 YAML，不依赖内存缓存，确保改完配置文件后立即生效
    raw = _load_raw_config()
    raw_path = (raw.get("models") or {}).get("model_root_path") or settings.models.model_root_path

    root = _resolve_path(raw_path)

    if not root.exists() or not root.is_dir():
        logger.warning(f"discover: model_root_path 目录不存在: {root}")
        return []

    # 已注册路径集合，用于标记是否已注册。
    registered_paths: set[str] = set()
    for item in settings.models.embedding_models:
        try:
            registered_paths.add(str(_resolve_path(item.path)))
        except Exception:
            continue

    items: list[dict[str, Any]] = []
    for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if not child.is_dir():
            continue

        resolved_model_path = _resolve_discover_model_path(child)
        items.append(
            {
                "name": child.name,
                "path": str(resolved_model_path),
                "description": "自动发现的本地模型目录",
                "is_registered": str(resolved_model_path.resolve()) in registered_paths,
            }
        )
    return items


def create_embedding_model(payload: EmbeddingModelItem) -> list[EmbeddingModelItem]:
    data = _load_raw_config()
    models = _ensure_models_node(data)
    items = list(models.get("embedding_models") or [])

    if any(str(item.get("name", "")).strip() == payload.name for item in items):
        raise ValueError("Embedding 模型名称已存在")

    # local 模型：校验路径存在且维度正确
    if payload.backend.lower().strip() == "local":
        _validate_local_model(payload.name, payload.path, payload.dimension)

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

        # 如果涉及 local 模型的路径或维度变更，重新校验
        merged_backend = str(item.get("backend", "local")).lower().strip()
        if merged_backend == "local" and (
            "path" in patch_data or "dimension" in patch_data
        ):
            _validate_local_model(
                name,
                item["path"],
                item.get("dimension"),
            )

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
