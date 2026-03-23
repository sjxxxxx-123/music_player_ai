from __future__ import annotations

import logging
import os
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


def _is_model_candidate_dir(path: Path) -> bool:
    if not path.exists() or not path.is_dir():
        return False

    # 直接模型目录（含 config.json）
    if (path / "config.json").exists():
        return True

    # HuggingFace 缓存结构（models--xxx/snapshots/<hash>/config.json）
    snapshots_dir = path / "snapshots"
    if snapshots_dir.exists() and snapshots_dir.is_dir():
        for child in snapshots_dir.iterdir():
            if child.is_dir() and (child / "config.json").exists():
                return True

    return False


def _is_writable_directory(path: Path) -> bool:
    try:
        with NamedTemporaryFile("w", dir=str(path), delete=True):
            pass
        return True
    except Exception:
        return False


def browse_server_directories(path: str | None, kind: str = "model") -> dict[str, Any]:
    if kind not in {"model", "vector"}:
        raise ValueError("kind 必须是 model 或 vector")

    if path:
        current = _resolve_path(path)
    elif kind == "model":
        current = _resolve_path(settings.models.model_root_path)
    else:
        current = _resolve_path(settings.vector_db.chroma_persist_path)

    if not current.exists():
        raise ValueError(f"目录不存在: {current}")
    if not current.is_dir():
        raise ValueError(f"路径不是目录: {current}")

    items: list[dict[str, Any]] = []
    for child in sorted(current.iterdir(), key=lambda p: p.name.lower()):
        if not child.is_dir():
            continue
        items.append(
            {
                "name": child.name,
                "path": str(child.resolve()),
                "is_dir": True,
                "is_model_candidate": _is_model_candidate_dir(child) if kind == "model" else False,
            }
        )

    parent_path = str(current.parent.resolve()) if current.parent != current else None
    return {
        "current_path": str(current.resolve()),
        "parent_path": parent_path,
        "items": items,
    }


def validate_server_path(path: str, kind: str = "model") -> dict[str, Any]:
    if kind not in {"model", "vector"}:
        raise ValueError("kind 必须是 model 或 vector")

    resolved = _resolve_path(path)
    exists = resolved.exists()
    is_dir = resolved.is_dir() if exists else False

    if kind == "model":
        model_candidate = _is_model_candidate_dir(resolved) if is_dir else False
        valid = exists and is_dir
        if not exists:
            message = "模型目录不存在"
        elif not is_dir:
            message = "模型路径不是目录"
        elif not model_candidate:
            message = "目录存在，但未检测到模型标识文件（可继续保存，由运行时加载再校验）"
        else:
            message = "模型目录校验通过"

        return {
            "path": path,
            "resolved_path": str(resolved),
            "kind": kind,
            "exists": exists,
            "is_dir": is_dir,
            "writable": None,
            "valid": valid,
            "message": message,
            "is_model_candidate": model_candidate,
        }

    writable = False
    if exists and is_dir:
        writable = _is_writable_directory(resolved)
        valid = writable
        message = "向量目录可写" if writable else "向量目录存在但不可写"
    elif exists and not is_dir:
        valid = False
        message = "向量路径不是目录"
    else:
        parent = resolved.parent
        writable = parent.exists() and parent.is_dir() and _is_writable_directory(parent)
        valid = writable
        message = "目录不存在，但父目录可写（可在运行时自动创建）" if writable else "目录不存在且父目录不可写"

    return {
        "path": path,
        "resolved_path": str(resolved),
        "kind": kind,
        "exists": exists,
        "is_dir": is_dir,
        "writable": writable,
        "valid": valid,
        "message": message,
        "is_model_candidate": None,
    }


def _resolve_model_for_validation(path: Path) -> Path:
    """若路径是 HuggingFace 缓存结构，自动解析到最新快照；否则返回原路径。"""
    if not path.name.startswith("models--"):
        return path
    
    snapshots_dir = path / "snapshots"
    if not snapshots_dir.exists() or not snapshots_dir.is_dir():
        return path  # 无快照目录，返回原路径让后续加载时报错
    
    candidates = [p for p in snapshots_dir.iterdir() if p.is_dir()]
    if not candidates:
        return path
    
    # 选最新改动时间的快照
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def _validate_local_model(name: str, path: str, declared_dimension: int | None) -> None:
    """校验本地模型路径存在，若声明了维度则验证维度是否匹配。
    
    支持两种路径：
    1. 直接模型快照目录（如 /path/to/bge-base-zh-v1.5/snapshots/<hash>）
    2. HuggingFace 缓存父目录（如 models--BAAI--bge-base-zh-v1.5），会自动找最新快照
    """
    resolved = _resolve_path(path)
    if not resolved.exists() or not resolved.is_dir():
        raise ValueError(
            f"模型路径不存在或不是目录: {resolved}\n"
            "请确认路径正确，或先将模型文件放到该目录下再添加。"
        )
    
    if declared_dimension is None:
        logger.info(f"[validate] 未声明维度，保存模型配置: {name} -> {resolved}")
        return
    
    # 若是 HF 缓存结构，自动解析到快照目录
    model_load_path = _resolve_model_for_validation(resolved)
    
    try:
        import torch
        from sentence_transformers import SentenceTransformer
        
        device = "cuda" if torch.cuda.is_available() else "cpu"
        logger.info(f"[validate] 加载模型验证维度: {name}, 加载路径={model_load_path}")
        model = SentenceTransformer(model_name_or_path=str(model_load_path), device=device)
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
