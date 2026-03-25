from __future__ import annotations

import json
import logging
import os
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
from app.services.document_service import _get_embedding_model as _get_ingestion_embedding_model

logger = logging.getLogger(__name__)

_embedding_model = None
_embedding_model_type = None


def _resolve_local_model_path() -> Path | None:
    """解析本地 embedding 模型路径，兼容新旧目录结构。"""
    configured_root = Path(settings.models.model_root_path)
    if not configured_root.is_absolute():
        configured_root = (BASE_DIR / configured_root).resolve()

    default_model = settings.models.default_embedding_model
    legacy_root = Path(__file__).resolve().parent.parent.parent / "schemas" / "local_models"
    candidates = [
        configured_root / default_model,
        configured_root,
        configured_root / f"models--BAAI--{default_model}" / "snapshots" / "f03589ceff5aac7111bd60cfc7d497ca17ecac65",
        legacy_root / f"models--BAAI--{default_model}" / "snapshots" / "f03589ceff5aac7111bd60cfc7d497ca17ecac65",
    ]

    for path in candidates:
        if path.exists():
            return path
    return None


def _try_load_local_model():
    """尝试加载本地 BGE Embedding 模型"""
    global _embedding_model, _embedding_model_type
    try:
        model_path = _resolve_local_model_path()
        if model_path is None:
            logger.warning("本地 embedding 模型路径不存在（已检查 config.models.model_root_path 与 legacy 路径）")
            return False

        device = "cuda" if torch.cuda.is_available() else "cpu"
        logger.info(f"尝试加载本地 BGE 模型，设备: {device}")
        logger.info(f"模型路径: {model_path}")

        _embedding_model = SentenceTransformer(
            model_name_or_path=str(model_path),
            device=device,
            cache_folder=str((BASE_DIR / settings.models.model_root_path).resolve())
        )
        _embedding_model_type = "local_bge"
        logger.info("✅ 本地 BGE 模型加载成功")
        return True
    except Exception as e:
        logger.warning(f"❌ 本地 BGE 模型加载失败: {str(e)}")
        return False


def _try_load_qwen_model():
    """尝试加载千问 Embedding 模型"""
    global _embedding_model, _embedding_model_type
    try:
        from langchain_community.embeddings import DashScopeEmbeddings

        api_key = os.getenv("DASHSCOPE_API_KEY") or os.getenv("QWEN_API_KEY")
        if not api_key:
            raise ValueError("未配置 DASHSCOPE_API_KEY 或 QWEN_API_KEY")

        logger.info("尝试加载千问模型")
        _embedding_model = DashScopeEmbeddings(
            model="text-embedding-v2",
            dashscope_api_key=api_key,
        )
        _embedding_model_type = "qwen"
        logger.info("✅ 千问模型加载成功")
        return True
    except Exception as e:
        logger.warning(f"❌ 千问模型加载失败: {str(e)}")
        return False


def _get_embedding_model():
    """获取 Embedding 模型（与文档入库保持一致）。"""
    global _embedding_model, _embedding_model_type
    if _embedding_model is not None:
        return _embedding_model, _embedding_model_type

    model, model_type = _get_ingestion_embedding_model()
    _embedding_model = model
    _embedding_model_type = model_type
    return _embedding_model, _embedding_model_type


def _embed_query(query: str):
    """使用与存储时相同的模型生成查询向量。"""
    model, model_type = _get_embedding_model()
    logger.info(f"使用模型类型: {model_type} 生成查询向量")

    if hasattr(model, "encode"):
        embedding = model.encode(
            query,
            normalize_embeddings=True,
            convert_to_numpy=True
        )
        return embedding.tolist()
    if hasattr(model, "embed_query"):
        embeddings = model.embed_query(query)
        return embeddings
    if hasattr(model, "embed_documents"):
        embeddings = model.embed_documents([query])
        return embeddings[0] if embeddings else []
    raise ValueError(f"未知的模型能力: {model_type}")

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
    
    # 生成查询向量
    query_embedding = _embed_query(query)
    
    for kb in knowledge_bases:
        collection = chroma.get_or_create_collection(name=kb.chroma_collection_name)
        try:
            rows: dict[str, Any] = collection.query(query_embeddings=[query_embedding], n_results=top_k)
        except Exception as exc:
            # 避免单个知识库维度不一致导致通用聊天整体失败。
            if "dimension" in str(exc).lower() and "embedding" in str(exc).lower():
                logger.warning(
                    "跳过维度不匹配的知识库检索: kb_id=%s, collection=%s, error=%s",
                    kb.id,
                    kb.chroma_collection_name,
                    str(exc),
                )
                continue
            raise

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
