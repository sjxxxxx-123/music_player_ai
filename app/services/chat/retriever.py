from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import torch
from sqlalchemy import select
from sqlalchemy.orm import Session
from sentence_transformers import SentenceTransformer

from app.core.chroma import get_chroma_client
from app.core.config import BASE_DIR, settings
from app.models.document import Document
from app.models.knowledge_base import KnowledgeBase
from app.models.user import User, UserRole
from app.schemas.chat import RetrievalFilter, SourceItem

logger = logging.getLogger(__name__)

_embedding_model_cache: dict[str, tuple[Any, str, int | None]] = {}
_model_lock = threading.Lock()


def _resolve_model_path(raw_path: str) -> Path:
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = BASE_DIR / candidate
    return candidate.resolve()


def _pick_snapshot_dir(models_cache_dir: Path) -> Path | None:
    snapshots_dir = models_cache_dir / "snapshots"
    if not snapshots_dir.exists() or not snapshots_dir.is_dir():
        return None
    candidates = [p for p in snapshots_dir.iterdir() if p.is_dir()]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def _resolve_local_model_path(model_name: str, configured_model_path: str) -> Path | None:
    """解析本地 embedding 模型路径，兼容配置路径与 HuggingFace 缓存结构。"""
    configured_root = Path(settings.models.model_root_path)
    if not configured_root.is_absolute():
        configured_root = (BASE_DIR / configured_root).resolve()

    configured_full_path = _resolve_model_path(configured_model_path)
    legacy_root = Path(__file__).resolve().parent.parent / "schemas" / "local_models"

    candidates: list[Path] = [
        configured_full_path,
        configured_root / f"models--BAAI--{model_name}",
        configured_root / model_name,
        legacy_root / f"models--BAAI--{model_name}",
        legacy_root / model_name,
    ]

    for candidate in candidates:
        if not candidate.exists() or not candidate.is_dir():
            continue

        # HuggingFace cache path: use snapshots/<hash> as actual load directory.
        if candidate.name.startswith("models--"):
            snapshot = _pick_snapshot_dir(candidate)
            if snapshot is not None:
                return snapshot
            continue

        # Only treat directory as model if there is a config.json.
        if (candidate / "config.json").exists():
            return candidate

    return None


def _iter_embedding_candidates(preferred_name: str | None = None):
    configured = [m for m in settings.models.embedding_models if m.enabled]
    if not configured:
        return []

    default_name = settings.models.default_embedding_model

    ordered: list[Any] = []
    used: set[str] = set()

    def _append_by_name(name: str | None):
        if not name:
            return
        for item in configured:
            if item.name == name and item.name not in used:
                ordered.append(item)
                used.add(item.name)
                return

    _append_by_name(preferred_name)
    _append_by_name(default_name)
    for item in configured:
        if item.name not in used:
            ordered.append(item)
            used.add(item.name)

    return ordered


def _try_load_local_model(model_name: str, model_path: str, declared_dimension: int | None):
    """尝试加载本地 BGE Embedding 模型"""
    try:
        resolved_path = _resolve_local_model_path(model_name, model_path)
        if resolved_path is None:
            logger.warning(
                "本地 embedding 模型路径不存在或不包含可加载模型: name=%s, configured_path=%s",
                model_name,
                model_path,
            )
            return None

        device = "cuda" if torch.cuda.is_available() else "cpu"
        logger.info("尝试加载本地 Embedding 模型: name=%s, device=%s", model_name, device)
        logger.info("模型路径: %s", resolved_path)

        model = SentenceTransformer(
            model_name_or_path=str(resolved_path),
            device=device,
            cache_folder=str((BASE_DIR / settings.models.model_root_path).resolve())
        )

        actual_dimension = declared_dimension
        if actual_dimension is None and hasattr(model, "get_sentence_embedding_dimension"):
            try:
                actual_dimension = int(model.get_sentence_embedding_dimension())
            except Exception:
                actual_dimension = None

        logger.info(
            "✅ 本地模型加载成功: name=%s, dimension=%s",
            model_name,
            actual_dimension,
        )
        return model, "local", actual_dimension
    except Exception as e:
        logger.warning("❌ 本地模型加载失败: name=%s, error=%s", model_name, str(e))
        return None


def _try_load_qwen_model(model_name: str, remote_model: str | None, declared_dimension: int | None):
    """尝试加载千问 Embedding 模型"""
    try:
        from langchain_community.embeddings import DashScopeEmbeddings

        api_key = os.getenv("DASHSCOPE_API_KEY") or os.getenv("QWEN_API_KEY")
        if not api_key:
            raise ValueError("未配置 DASHSCOPE_API_KEY 或 QWEN_API_KEY")

        target_remote_model = remote_model or "text-embedding-v2"
        logger.info("尝试加载千问模型: name=%s, remote_model=%s", model_name, target_remote_model)
        model = DashScopeEmbeddings(
            model=target_remote_model,
            dashscope_api_key=api_key,
        )
        logger.info(
            "✅ 千问模型加载成功: name=%s, dimension=%s",
            model_name,
            declared_dimension,
        )
        return model, "qwen", declared_dimension
    except Exception as e:
        logger.warning("❌ 千问模型加载失败: name=%s, error=%s", model_name, str(e))
        return None


def _get_embedding_model(candidate_name: str) -> tuple[Any, str, int | None]:
    """按配置项名称加载并缓存 Embedding 模型。"""
    cached = _embedding_model_cache.get(candidate_name)
    if cached is not None:
        return cached

    with _model_lock:
        cached = _embedding_model_cache.get(candidate_name)
        if cached is not None:
            return cached

        candidate = next((item for item in settings.models.embedding_models if item.name == candidate_name and item.enabled), None)
        if candidate is None:
            raise RuntimeError(f"Embedding 模型配置不存在或已禁用: {candidate_name}")

        backend = candidate.backend.lower().strip()
        loaded: tuple[Any, str, int | None] | None = None
        if backend == "local":
            loaded = _try_load_local_model(candidate.name, candidate.path, candidate.dimension)
        elif backend in {"dashscope", "qwen"}:
            loaded = _try_load_qwen_model(candidate.name, candidate.remote_model, candidate.dimension)
        else:
            raise RuntimeError(f"不支持的 embedding backend: {candidate.backend}")

        if loaded is None:
            raise RuntimeError(f"无法加载 embedding 模型: {candidate.name}")

        _embedding_model_cache[candidate_name] = loaded
        return loaded


def _embed_query_with_model(query: str, model: Any, model_type: str) -> list[float]:
    """使用指定模型生成查询向量。"""
    if model_type == "local":
        embedding = model.encode(
            [query],
            normalize_embeddings=True,
            convert_to_numpy=True
        )[0]
        return embedding.tolist()
    if model_type == "qwen":
        return list(model.embed_query(query))
    raise ValueError(f"未知的模型类型: {model_type}")


def _collection_dimension_from_exception(exc: Exception) -> int | None:
    match = re.search(r"collection dimensionality\s+(\d+)", str(exc))
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _detect_collection_dimension(collection: Any) -> int | None:
    """尽量读取集合已写入向量维度，空集合返回 None。"""
    try:
        payload = collection.get(limit=1, include=["embeddings"])
        embeddings = payload.get("embeddings") or []
        if embeddings and embeddings[0] is not None:
            return int(len(embeddings[0]))
    except Exception:
        return None
    return None


def _build_query_embedding(
    *,
    query: str,
    preferred_model_name: str | None,
    expected_dimension: int | None,
) -> tuple[list[float], str, int]:
    """为当前集合选择可用且维度匹配的 embedding 模型。"""
    errors: list[str] = []
    for candidate in _iter_embedding_candidates(preferred_name=preferred_model_name):
        if expected_dimension is not None and candidate.dimension is not None and candidate.dimension != expected_dimension:
            errors.append(
                f"{candidate.name}: 配置维度 {candidate.dimension} 与集合维度 {expected_dimension} 不匹配"
            )
            continue

        try:
            model, model_type, _ = _get_embedding_model(candidate.name)
            vector = _embed_query_with_model(query, model, model_type)
        except Exception as exc:
            errors.append(f"{candidate.name}: {exc}")
            continue

        actual_dimension = len(vector)
        if expected_dimension is not None and actual_dimension != expected_dimension:
            errors.append(
                f"{candidate.name}: 实际维度 {actual_dimension} 与集合维度 {expected_dimension} 不匹配"
            )
            continue

        logger.info(
            "检索向量生成成功: model=%s, dimension=%s, expected_dimension=%s",
            candidate.name,
            actual_dimension,
            expected_dimension,
        )
        return vector, candidate.name, actual_dimension

    raise RuntimeError("; ".join(errors) if errors else "没有可用的 embedding 模型")

_KB_META_DIR = BASE_DIR / "data" / "knowledge_bases" / "metadata"


def _distance_to_score(distance: float) -> float:
    return max(0.0, 1.0 - float(distance))


def _normalize_doc_type(value: str) -> str:
    text = value.strip().lower()
    if text.startswith("."):
        text = text[1:]
    return text


def _extract_doc_type(metadata: dict[str, Any]) -> str | None:
    candidates = [
        metadata.get("document_type"),
        metadata.get("file_type"),
        metadata.get("ext"),
        metadata.get("extension"),
    ]
    for item in candidates:
        if isinstance(item, str) and item.strip():
            return _normalize_doc_type(item)

    for path_key in ["file_path", "source", "title", "file_name"]:
        value = metadata.get(path_key)
        if isinstance(value, str) and value.strip():
            suffix = Path(value).suffix
            if suffix:
                return _normalize_doc_type(suffix)
    return None


def _parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=UTC)
        except Exception:
            return None
    if isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


def _extract_uploaded_at(metadata: dict[str, Any]) -> datetime | None:
    for key in ["uploaded_at", "created_at", "upload_time", "doc_created_at"]:
        parsed = _parse_datetime(metadata.get(key))
        if parsed is not None:
            return parsed
    return None


def _to_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _is_logically_deleted(kb_id: int) -> bool:
    payload = _load_kb_meta_payload(kb_id)
    return str(payload.get("status") or "").lower() == "deleted"


def _load_kb_meta_payload(kb_id: int) -> dict[str, Any]:
    path = _KB_META_DIR / f"{kb_id}.json"
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(payload, dict):
        return {}
    return payload


def _is_retrieval_enabled(kb_id: int) -> bool:
    payload = _load_kb_meta_payload(kb_id)
    status = str(payload.get("status") or "active").lower()
    if status in {"deleted", "archived"}:
        return False

    value = payload.get("retrieval_enabled", True)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"false", "0", "off", "no"}:
            return False
    return True


def _is_enabled_pinned_kb(kb_id: int) -> bool:
    payload = _load_kb_meta_payload(kb_id)
    is_pinned = payload.get("is_pinned", False)
    if isinstance(is_pinned, str):
        is_pinned = is_pinned.strip().lower() in {"1", "true", "yes", "on"}
    return bool(is_pinned) and _is_retrieval_enabled(kb_id)


def _resolve_document_record(db: Session, kb_id: int, metadata: dict[str, Any]) -> Document | None:
    doc_id = _to_int(metadata.get("document_id") or metadata.get("doc_id"))
    if doc_id is not None:
        statement = select(Document).where(Document.id == doc_id, Document.knowledge_base_id == kb_id)
        row = db.scalar(statement)
        if row is not None:
            return row

    for key in ["file_path", "source"]:
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            statement = select(Document).where(
                Document.knowledge_base_id == kb_id,
                Document.file_path == value.strip(),
            )
            row = db.scalar(statement)
            if row is not None:
                return row

    for key in ["document_title", "title", "file_name"]:
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            statement = select(Document).where(
                Document.knowledge_base_id == kb_id,
                Document.title == value.strip(),
            )
            row = db.scalar(statement)
            if row is not None:
                return row

    return None


def _matches_filter(metadata: dict[str, Any], retrieval_filter: RetrievalFilter | None) -> bool:
    if retrieval_filter is None:
        return True

    if retrieval_filter.document_types:
        wanted = {_normalize_doc_type(item) for item in retrieval_filter.document_types if item.strip()}
        current = _extract_doc_type(metadata)
        if current is None or current not in wanted:
            return False

    if retrieval_filter.uploaded_after or retrieval_filter.uploaded_before:
        uploaded_at = _extract_uploaded_at(metadata)
        if uploaded_at is None:
            return False
        if retrieval_filter.uploaded_after is not None:
            after = (
                retrieval_filter.uploaded_after
                if retrieval_filter.uploaded_after.tzinfo
                else retrieval_filter.uploaded_after.replace(tzinfo=UTC)
            )
            if uploaded_at < after:
                return False
        if retrieval_filter.uploaded_before is not None:
            before = (
                retrieval_filter.uploaded_before
                if retrieval_filter.uploaded_before.tzinfo
                else retrieval_filter.uploaded_before.replace(tzinfo=UTC)
            )
            if uploaded_at > before:
                return False

    return True


def _is_conversation_source(metadata: dict[str, Any]) -> bool:
    source = str(metadata.get("source") or "").strip().lower()
    if source == "conversation_chat":
        return True
    doc_type = _extract_doc_type(metadata)
    return doc_type == "conversation"


def resolve_target_knowledge_bases(
    *,
    db: Session,
    user_id: int,
    knowledge_base_id: int | None,
    knowledge_base_ids: list[int] | None,
) -> list[KnowledgeBase]:
    selected: set[int] = set(knowledge_base_ids or [])
    if knowledge_base_id is not None:
        selected.add(knowledge_base_id)

    current_user = db.get(User, user_id)
    if current_user is None:
        return []

    statement = select(KnowledgeBase)
    if current_user.role != UserRole.admin:
        statement = statement.where(KnowledgeBase.owner_id == user_id)

    all_accessible_rows = list(db.scalars(statement).all())
    all_accessible_rows = [
        row for row in all_accessible_rows
        if not _is_logically_deleted(row.id) and _is_retrieval_enabled(row.id)
    ]

    if selected:
        rows = [row for row in all_accessible_rows if row.id in selected]
    else:
        rows = list(all_accessible_rows)

    # 自动包含已启用置顶知识库（不重复）
    existing = {row.id for row in rows}
    pinned_rows = [row for row in all_accessible_rows if _is_enabled_pinned_kb(row.id)]
    for row in pinned_rows:
        if row.id not in existing:
            rows.append(row)
            existing.add(row.id)

    rows.sort(key=lambda item: item.id)
    return rows


def retrieve_knowledge_sources(
    *,
    db: Session,
    query: str,
    knowledge_bases: list[KnowledgeBase],
    top_k: int,
    score_threshold: float,
    retrieval_filter: RetrievalFilter | None = None,
) -> list[SourceItem]:
    if not knowledge_bases:
        return []

    chroma = get_chroma_client()
    sources: list[SourceItem] = []
    embedding_cache: dict[tuple[str | None, int | None], tuple[list[float], str, int]] = {}
    
    for kb in knowledge_bases:
        try:
            collection = chroma.get_or_create_collection(name=kb.chroma_collection_name)
            expected_dimension = _detect_collection_dimension(collection)
            preferred_model_name = kb.embedding_model_name or settings.models.default_embedding_model
            cache_key = (preferred_model_name, expected_dimension)

            if cache_key not in embedding_cache:
                embedding_cache[cache_key] = _build_query_embedding(
                    query=query,
                    preferred_model_name=preferred_model_name,
                    expected_dimension=expected_dimension,
                )
            query_embedding, selected_model_name, selected_dimension = embedding_cache[cache_key]

            logger.info(
                "开始检索知识库: kb_id=%s, collection=%s, model=%s, query_dim=%s, collection_dim=%s",
                kb.id,
                kb.chroma_collection_name,
                selected_model_name,
                selected_dimension,
                expected_dimension,
            )

            try:
                rows: dict[str, Any] = collection.query(query_embeddings=[query_embedding], n_results=top_k)
            except Exception as exc:
                # 某些集合在空集合或 metadata 缺失时无法提前探测维度，按异常维度重试一次。
                inferred_dimension = _collection_dimension_from_exception(exc)
                if inferred_dimension is None:
                    raise

                retry_key = (preferred_model_name, inferred_dimension)
                if retry_key not in embedding_cache:
                    embedding_cache[retry_key] = _build_query_embedding(
                        query=query,
                        preferred_model_name=preferred_model_name,
                        expected_dimension=inferred_dimension,
                    )
                retry_embedding, retry_model_name, retry_dimension = embedding_cache[retry_key]
                logger.info(
                    "检索维度重试: kb_id=%s, model=%s, query_dim=%s, collection_dim=%s",
                    kb.id,
                    retry_model_name,
                    retry_dimension,
                    inferred_dimension,
                )
                rows = collection.query(query_embeddings=[retry_embedding], n_results=top_k)

        except Exception as exc:
            logger.exception(
                "知识库检索失败，已跳过该知识库: kb_id=%s, collection=%s, error=%s",
                kb.id,
                kb.chroma_collection_name,
                str(exc),
            )
            continue

        documents = rows.get("documents", [[]])[0]
        distances = rows.get("distances", [[]])[0]
        metadatas = rows.get("metadatas", [[]])[0]
        ids = rows.get("ids", [[]])[0]

        for idx, content in enumerate(documents):
            distance = float(distances[idx]) if idx < len(distances) else 1.0
            score = _distance_to_score(distance)
            if score < score_threshold:
                continue

            metadata = metadatas[idx] if idx < len(metadatas) and metadatas[idx] else {}
            if not isinstance(metadata, dict):
                metadata = {}
            metadata = dict(metadata)
            source_id = str(ids[idx]) if idx < len(ids) else f"kb-{kb.id}-chunk-{idx}"
            metadata.setdefault("knowledge_base_id", kb.id)
            metadata.setdefault("knowledge_base_name", kb.name)

            doc = _resolve_document_record(db=db, kb_id=kb.id, metadata=metadata)
            if doc is not None:
                metadata.setdefault("document_id", doc.id)
                metadata.setdefault("document_title", doc.title)
                metadata.setdefault("file_path", doc.file_path)
                metadata.setdefault("preview_url", f"/api/v1/knowledge-bases/documents/{doc.id}/preview")

            if "citation_label" not in metadata:
                for key in ["document_title", "title", "file_name", "source", "file_path"]:
                    value = metadata.get(key)
                    if isinstance(value, str) and value.strip():
                        metadata["citation_label"] = value.strip().replace("\\", "/").split("/")[-1]
                        break
                metadata.setdefault("citation_label", source_id)

            if not _matches_filter(metadata, retrieval_filter):
                continue

            sources.append(
                SourceItem(
                    id=source_id,
                    score=round(score, 4),
                    source_location=str(
                        metadata.get("preview_url")
                        or metadata.get("file_path")
                        or metadata.get("source")
                        or metadata.get("document_title")
                        or source_id
                    ),
                    content=content,
                    metadata=metadata,
                )
            )

    # Prefer uploaded/source documents over conversation-ingested turns.
    sources.sort(
        key=lambda item: (
            1 if _is_conversation_source(item.metadata) else 0,
            -item.score,
        )
    )
    deduplicated: list[SourceItem] = []
    seen: set[str] = set()
    for item in sources:
        key = f"{item.metadata.get('knowledge_base_id', 'na')}::{item.id}"
        if key in seen:
            continue
        seen.add(key)
        deduplicated.append(item)
        if len(deduplicated) >= top_k:
            break

    return deduplicated
