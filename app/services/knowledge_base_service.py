from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.chroma import get_chroma_client
from app.core.config import BASE_DIR, settings
from app.models.chat_log import ChatLog
from app.models.document import Document
from app.models.knowledge_base import KnowledgeBase
from app.models.user import User, UserRole
from app.services.permission_service import can_edit_kb, can_view_kb, list_accessible_kb_ids
from app.schemas.knowledge_base import (
    KnowledgeBaseCloneRequest,
    KnowledgeBaseCreate,
    KnowledgeBaseDeleteResponse,
    KnowledgeBaseListQuery,
    KnowledgeBaseRead,
    KnowledgeBaseUpdate,
)

_KB_META_DIR = BASE_DIR / "data" / "knowledge_bases" / "metadata"


def _slugify_name(name: str) -> str:
    normalized = re.sub(r"[^a-zA-Z0-9]+", "_", name.strip())
    normalized = re.sub(r"_+", "_", normalized).strip("_")
    return normalized.lower() or "kb"


def _slugify_collection_name(name: str) -> str:
    normalized = re.sub(r"[^a-zA-Z0-9_-]+", "_", name.strip()).lower()
    normalized = re.sub(r"_+", "_", normalized).strip("_-")
    normalized = normalized[:50]
    normalized = re.sub(r"^[^a-z0-9]+", "", normalized)
    normalized = re.sub(r"[^a-z0-9]+$", "", normalized)

    if not normalized:
        digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:12]
        normalized = f"kb{digest}"
    return normalized


def _build_collection_name(name: str) -> str:
    # Chroma collection name must be ASCII-safe with strict start/end constraints.
    slug = _slugify_collection_name(name)
    return f"kb_{slug}_{uuid4().hex[:8]}"


def _conversation_kb_name(conversation_id: str) -> str:
    suffix = _slugify_name(conversation_id)[:64]
    return f"会话_{suffix or uuid4().hex[:8]}"


def _kb_meta_path(kb_id: int) -> Path:
    _KB_META_DIR.mkdir(parents=True, exist_ok=True)
    return _KB_META_DIR / f"{kb_id}.json"


def _default_kb_meta(*, owner_name: str = "") -> dict:
    return {
        "department": None,
        "owner_name": owner_name,
        "status": "active",
        "deleted_at": None,
        "retrieval_enabled": True,
        "is_pinned": False,
        "scope": "general",
    }


def _meta_bool(meta: dict, key: str, *, default: bool) -> bool:
    value = meta.get(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return default


def _load_kb_meta(kb_id: int, *, owner_name: str = "") -> dict:
    path = _kb_meta_path(kb_id)
    if not path.exists():
        return _default_kb_meta(owner_name=owner_name)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return _default_kb_meta(owner_name=owner_name)
    except Exception:
        return _default_kb_meta(owner_name=owner_name)

    default = _default_kb_meta(owner_name=owner_name)
    default.update(payload)
    return default


def _save_kb_meta(kb_id: int, payload: dict) -> None:
    path = _kb_meta_path(kb_id)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _vector_count(collection_name: str) -> int | None:
    try:
        collection = get_chroma_client().get_collection(name=collection_name)
        return int(collection.count())
    except Exception:
        return None


def _clone_document_file(source_file_path: str, target_kb_id: int) -> str:
    source_path = Path(source_file_path)
    if not source_path.exists() or not source_path.is_file():
        return source_file_path

    target_dir = BASE_DIR / "data" / "uploads" / str(target_kb_id)
    target_dir.mkdir(parents=True, exist_ok=True)

    target_path = target_dir / source_path.name
    if target_path.exists():
        target_path = target_dir / f"{source_path.stem}_{uuid4().hex[:6]}{source_path.suffix}"

    shutil.copy2(source_path, target_path)
    return str(target_path)


def _extract_doc_id_from_chunk_id(chunk_id: str) -> int | None:
    match = re.match(r"^doc(\d+)_chunk\d+$", chunk_id)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _document_count_map(db: Session, kb_ids: list[int]) -> dict[int, int]:
    if not kb_ids:
        return {}
    rows = db.execute(
        select(Document.knowledge_base_id, func.count(Document.id))
        .where(Document.knowledge_base_id.in_(kb_ids))
        .group_by(Document.knowledge_base_id)
    ).all()
    return {int(kb_id): int(count) for kb_id, count in rows}


def _as_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except Exception:
        return None


def _to_read_model(kb: KnowledgeBase, *, document_count: int, meta: dict, include_vector_count: bool = True) -> KnowledgeBaseRead:
    owner_name = str(meta.get("owner_name") or getattr(kb.owner, "username", ""))
    status = str(meta.get("status") or "active")
    if status not in {"active", "archived", "deleted"}:
        status = "active"
    retrieval_enabled = _meta_bool(meta, "retrieval_enabled", default=True)
    is_pinned = _meta_bool(meta, "is_pinned", default=False)
    scope = str(meta.get("scope") or "general")

    return KnowledgeBaseRead(
        id=kb.id,
        name=kb.name,
        description=kb.description,
        owner_id=kb.owner_id,
        owner_name=owner_name,
        department=meta.get("department"),
        status=status,  # type: ignore[arg-type]
        retrieval_enabled=retrieval_enabled,
        is_pinned=is_pinned,
        scope=scope,
        embedding_model_name=kb.embedding_model_name,
        chroma_collection_name=kb.chroma_collection_name,
        document_count=document_count,
        vector_count=_vector_count(kb.chroma_collection_name) if include_vector_count else None,
        created_at=kb.created_at,
        updated_at=kb.updated_at,
        deleted_at=_as_datetime(meta.get("deleted_at")),
    )


def _is_kb_supervisor(role: UserRole) -> bool:
    return role in {UserRole.admin, UserRole.kb_admin}


def _query_accessible_kb(db: Session, *, kb_id: int, current_user: User) -> KnowledgeBase | None:
    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == kb_id))
    if kb is None:
        return None
    return kb if can_view_kb(db, current_user=current_user, kb=kb) else None


def _find_conversation_kb(db: Session, *, owner_id: int, conversation_id: str) -> KnowledgeBase | None:
    rows = list(db.scalars(select(KnowledgeBase).where(KnowledgeBase.owner_id == owner_id)).all())
    for row in rows:
        meta = _load_kb_meta(row.id)
        if str(meta.get("scope") or "") != "conversation":
            continue
        if str(meta.get("conversation_id") or "") != conversation_id:
            continue
        if str(meta.get("status") or "active") == "deleted":
            continue
        return row
    return None


def create_knowledge_base(
    db: Session,
    payload: KnowledgeBaseCreate,
    *,
    owner_id: int,
    owner_name: str,
) -> KnowledgeBaseRead:
    embedding_model_name = payload.embedding_model_name or settings.models.default_embedding_model
    chroma_collection_name = payload.chroma_collection_name or _build_collection_name(payload.name)

    chroma_client = get_chroma_client()
    chroma_client.get_or_create_collection(
        name=chroma_collection_name,
        metadata={
            "embedding_model": embedding_model_name,
            "knowledge_base_name": payload.name,
        },
    )

    knowledge_base = KnowledgeBase(
        name=payload.name,
        description=payload.description,
        owner_id=owner_id,
        embedding_model_name=embedding_model_name,
        chroma_collection_name=chroma_collection_name,
    )
    db.add(knowledge_base)
    db.commit()
    db.refresh(knowledge_base)

    _save_kb_meta(
        knowledge_base.id,
        {
            "department": payload.department,
            "owner_name": payload.owner_name or owner_name,
            "status": "active",
            "deleted_at": None,
        },
    )

    return _to_read_model(
        knowledge_base,
        document_count=0,
        meta=_load_kb_meta(knowledge_base.id, owner_name=owner_name),
    )


def list_knowledge_bases(
    db: Session,
    *,
    current_user_id: int,
    current_role: UserRole,
    query: KnowledgeBaseListQuery,
) -> list[KnowledgeBaseRead]:
    statement = select(KnowledgeBase)
    if not _is_kb_supervisor(current_role):
        current_user = db.get(User, current_user_id)
        if current_user is None:
            return []
        accessible_ids = list_accessible_kb_ids(db, current_user=current_user, edit=False)
        if accessible_ids is not None:
            if not accessible_ids:
                return []
            statement = statement.where(KnowledgeBase.id.in_(accessible_ids))

    if query.name:
        statement = statement.where(KnowledgeBase.name.ilike(f"%{query.name}%"))
    if query.created_after:
        statement = statement.where(KnowledgeBase.created_at >= query.created_after)
    if query.created_before:
        statement = statement.where(KnowledgeBase.created_at <= query.created_before)

    rows = list(db.scalars(statement).all())
    count_map = _document_count_map(db, [row.id for row in rows])

    result: list[KnowledgeBaseRead] = []
    for row in rows:
        owner_name_fallback = getattr(row.owner, "username", "") if row.owner is not None else ""
        meta = _load_kb_meta(row.id, owner_name=owner_name_fallback)
        status = str(meta.get("status") or "active")

        if not query.include_deleted and status == "deleted":
            continue
        if query.department and (meta.get("department") or "") != query.department:
            continue
        if query.status and status != query.status:
            continue

        result.append(
            _to_read_model(
                row,
                document_count=count_map.get(row.id, 0),
                meta=meta,
            )
        )
    return result


def update_knowledge_base(
    db: Session,
    *,
    kb_id: int,
    payload: KnowledgeBaseUpdate,
    current_user: User,
) -> KnowledgeBaseRead:
    kb = _query_accessible_kb(db, kb_id=kb_id, current_user=current_user)
    if kb is None:
        raise ValueError("知识库不存在或无权限访问")
    if not can_edit_kb(db, current_user=current_user, kb=kb):
        raise ValueError("知识库不存在或无权限访问")

    patch = payload.model_dump(exclude_unset=True)
    if "name" in patch:
        kb.name = patch["name"]
    if "description" in patch:
        kb.description = patch["description"]
    if "embedding_model_name" in patch and patch["embedding_model_name"]:
        kb.embedding_model_name = patch["embedding_model_name"]
        try:
            collection = get_chroma_client().get_collection(name=kb.chroma_collection_name)
            collection.modify(
                metadata={
                    "embedding_model": kb.embedding_model_name,
                    "knowledge_base_name": kb.name,
                }
            )
        except Exception:
            # Best effort only: metadata sync failure should not break update.
            pass

    meta = _load_kb_meta(kb.id, owner_name=getattr(kb.owner, "username", ""))
    if "department" in patch:
        meta["department"] = patch["department"]
    if "owner_name" in patch:
        meta["owner_name"] = patch["owner_name"]
    if "status" in patch:
        meta["status"] = patch["status"]
        if patch["status"] == "deleted":
            meta["deleted_at"] = datetime.now(timezone.utc).isoformat()
        elif meta.get("deleted_at"):
            meta["deleted_at"] = None
    if "retrieval_enabled" in patch and patch["retrieval_enabled"] is not None:
        meta["retrieval_enabled"] = bool(patch["retrieval_enabled"])
    if "is_pinned" in patch and patch["is_pinned"] is not None:
        meta["is_pinned"] = bool(patch["is_pinned"])
        if meta["is_pinned"]:
            meta["scope"] = "pinned"
            meta["retrieval_enabled"] = True
        elif str(meta.get("scope") or "") == "pinned":
            meta["scope"] = "general"

    _save_kb_meta(kb.id, meta)
    db.add(kb)
    db.commit()
    db.refresh(kb)

    count_map = _document_count_map(db, [kb.id])
    return _to_read_model(kb, document_count=count_map.get(kb.id, 0), meta=meta)


def get_knowledge_base_read(
    db: Session,
    *,
    kb_id: int,
    current_user: User,
) -> KnowledgeBaseRead | None:
    kb = _query_accessible_kb(db, kb_id=kb_id, current_user=current_user)
    if kb is None:
        return None
    owner_name = getattr(kb.owner, "username", "") if kb.owner is not None else ""
    meta = _load_kb_meta(kb.id, owner_name=owner_name)
    count_map = _document_count_map(db, [kb.id])
    return _to_read_model(kb, document_count=count_map.get(kb.id, 0), meta=meta)


def _is_conversation_knowledge_base(db: Session, kb: KnowledgeBase) -> bool:
    """检查是否为会话知识库"""
    meta = _load_kb_meta(kb.id)
    return str(meta.get("scope", "")) == "conversation"


def _is_pinned_knowledge_base(db: Session, kb: KnowledgeBase) -> bool:
    """检查是否为置顶知识库"""
    meta = _load_kb_meta(kb.id)
    return str(meta.get("scope", "")) == "pinned" or _meta_bool(meta, "is_pinned", default=False)


def _force_delete_knowledge_base_data(db: Session, kb: KnowledgeBase):
    """强制删除知识库的所有相关数据"""
    import logging
    logger = logging.getLogger(__name__)
    from app.services.document_service import _delete_doc_vectors

    try:
        logger.info(f"开始强制清理会话知识库数据: kb_id={kb.id}, collection={kb.chroma_collection_name}")

        # 1. 先逐个删除文档向量（为了彻底清理）
        documents = db.scalars(select(Document).where(Document.knowledge_base_id == kb.id)).all()
        for doc in documents:
            try:
                _delete_doc_vectors(kb.chroma_collection_name, doc.id)
            except Exception:
                pass

        # 2. 删除所有文档文件
        for doc in documents:
            try:
                file_path = Path(doc.file_path)
                if file_path.exists() and file_path.is_file():
                    file_path.unlink()
                    logger.info(f"✅ 删除文档文件: {file_path}")
            except Exception as e:
                logger.warning(f"⚠️ 删除文档文件失败: {str(e)}")

        # 3. 删除知识库上传目录
        kb_upload_dir = BASE_DIR / "data" / "uploads" / str(kb.id)
        if kb_upload_dir.exists() and kb_upload_dir.is_dir():
            try:
                shutil.rmtree(kb_upload_dir)
                logger.info(f"✅ 删除上传目录: {kb_upload_dir}")
            except Exception as e:
                logger.warning(f"⚠️ 删除上传目录失败: {str(e)}")

        # 4. 直接删除所有文档记录
        deleted_docs = db.execute(Document.__table__.delete().where(Document.knowledge_base_id == kb.id))
        logger.info(f"✅ 删除文档记录数: {deleted_docs.rowcount}")

        # 5. 直接删除所有相关的聊天记录
        deleted_chat_logs = db.execute(ChatLog.__table__.delete().where(ChatLog.knowledge_base_id == kb.id))
        logger.info(f"✅ 删除聊天记录数: {deleted_chat_logs.rowcount}")

        db.commit()
        logger.info(f"✅ 会话知识库数据强制清理完成: kb_id={kb.id}")

    except Exception as e:
        db.rollback()
        logger.error(f"❌ 强制清理会话知识库数据失败: {str(e)}", exc_info=True)
        raise


def delete_knowledge_base(
    db: Session,
    *,
    kb_id: int,
    mode: Literal["logical", "physical"],
    current_user: User,
) -> KnowledgeBaseDeleteResponse:
    import logging
    logger = logging.getLogger(__name__)

    kb = _query_accessible_kb(db, kb_id=kb_id, current_user=current_user)
    if kb is None:
        raise ValueError("知识库不存在或无权限访问")
    if not can_edit_kb(db, current_user=current_user, kb=kb):
        raise ValueError("知识库不存在或无权限访问")

    if mode == "logical":
        meta = _load_kb_meta(kb.id, owner_name=getattr(kb.owner, "username", ""))
        meta["status"] = "deleted"
        meta["deleted_at"] = datetime.now(timezone.utc).isoformat()
        _save_kb_meta(kb.id, meta)
        return KnowledgeBaseDeleteResponse(
            knowledge_base_id=kb.id,
            mode="logical",
            success=True,
            message="知识库已逻辑删除",
        )

    # 检查是否为会话知识库或置顶知识库，如果是则强制清理所有相关数据
    is_conversation_kb = _is_conversation_knowledge_base(db, kb)
    is_pinned_kb = _is_pinned_knowledge_base(db, kb)

    if not is_conversation_kb and not is_pinned_kb:
        # 普通知识库：检查是否有外部引用
        doc_count = int(db.scalar(select(func.count(Document.id)).where(Document.knowledge_base_id == kb.id)) or 0)
        chat_log_count = int(db.scalar(select(func.count(ChatLog.id)).where(ChatLog.knowledge_base_id == kb.id)) or 0)
        if doc_count > 0 or chat_log_count > 0:
            raise ValueError(
                f"存在外部引用，无法物理删除（documents={doc_count}, chat_logs={chat_log_count}）。"
            )
    else:
        # 会话知识库或置顶知识库：强制清理所有相关数据
        _force_delete_knowledge_base_data(db, kb)

    # 删除向量库集合
    logger.info(f"尝试删除向量库集合: {kb.chroma_collection_name}")
    try:
        chroma_client = get_chroma_client()
        # 先检查集合是否存在
        collections = chroma_client.list_collections()
        collection_names = [col.name for col in collections]
        logger.info(f"当前所有向量库集合: {collection_names}")

        if kb.chroma_collection_name in collection_names:
            chroma_client.delete_collection(name=kb.chroma_collection_name)
            logger.info(f"✅ 向量库集合删除成功: {kb.chroma_collection_name}")
        else:
            logger.warning(f"⚠️ 向量库集合不存在，跳过删除: {kb.chroma_collection_name}")
    except Exception as e:
        logger.error(f"❌ 删除向量库集合时出错: {str(e)}", exc_info=True)
        # 即使删除向量库失败，也要继续清理其他数据

    # 删除元数据文件
    meta_path = _kb_meta_path(kb.id)
    if meta_path.exists():
        try:
            meta_path.unlink()
            logger.info(f"✅ 元数据文件删除成功: {meta_path}")
        except Exception as e:
            logger.error(f"❌ 删除元数据文件时出错: {str(e)}")

    # 删除知识库记录
    db.delete(kb)
    db.commit()
    logger.info(f"✅ 知识库记录删除成功: kb_id={kb_id}")

    return KnowledgeBaseDeleteResponse(
        knowledge_base_id=kb_id,
        mode="physical",
        success=True,
        message="知识库已物理删除",
    )


def _clone_collection_vectors(
    source_collection_name: str,
    target_collection_name: str,
    *,
    doc_id_map: dict[int, int] | None = None,
) -> None:
    client = get_chroma_client()
    source = client.get_collection(name=source_collection_name)
    target = client.get_collection(name=target_collection_name)
    doc_id_map = doc_id_map or {}

    offset = 0
    batch_size = 200
    while True:
        chunk = source.get(
            limit=batch_size,
            offset=offset,
            include=["documents", "metadatas", "embeddings"],
        )
        source_ids = list(chunk.get("ids") or [])
        source_metadatas = list(chunk.get("metadatas") or [])
        source_documents = chunk.get("documents")
        source_embeddings = chunk.get("embeddings")
        ids: list[str] = []
        metadatas: list[dict] = []

        for idx, raw_id in enumerate(source_ids):
            chunk_id = str(raw_id)
            metadata = source_metadatas[idx] if idx < len(source_metadatas) and isinstance(source_metadatas[idx], dict) else {}
            new_metadata = dict(metadata)

            old_doc_id: int | None = None
            doc_id_raw = new_metadata.get("doc_id")
            if isinstance(doc_id_raw, int):
                old_doc_id = doc_id_raw
            elif isinstance(doc_id_raw, str) and doc_id_raw.isdigit():
                old_doc_id = int(doc_id_raw)
            else:
                document_id_raw = new_metadata.get("document_id")
                if isinstance(document_id_raw, str) and document_id_raw.isdigit():
                    old_doc_id = int(document_id_raw)
                else:
                    old_doc_id = _extract_doc_id_from_chunk_id(chunk_id)

            new_doc_id = doc_id_map.get(old_doc_id) if old_doc_id is not None else None
            if new_doc_id is not None:
                new_metadata["doc_id"] = new_doc_id
                new_metadata["document_id"] = str(new_doc_id)
                chunk_match = re.match(r"^doc\d+_chunk(\d+)$", chunk_id)
                if chunk_match:
                    chunk_id = f"doc{new_doc_id}_chunk{chunk_match.group(1)}"

            ids.append(chunk_id)
            metadatas.append(new_metadata)

        if not ids:
            break

        kwargs: dict = {"ids": ids}
        if source_documents is not None:
            kwargs["documents"] = source_documents
        if metadatas:
            kwargs["metadatas"] = metadatas
        if source_embeddings is not None:
            kwargs["embeddings"] = source_embeddings

        target.add(**kwargs)
        offset += len(ids)


def clone_knowledge_base(
    db: Session,
    *,
    source_kb_id: int,
    payload: KnowledgeBaseCloneRequest,
    current_user: User,
) -> KnowledgeBaseRead:
    source = _query_accessible_kb(db, kb_id=source_kb_id, current_user=current_user)
    if source is None:
        raise ValueError("源知识库不存在或无权限访问")

    embedding_model_name = payload.embedding_model_name or source.embedding_model_name
    chroma_collection_name = _build_collection_name(payload.name)

    client = get_chroma_client()
    client.get_or_create_collection(
        name=chroma_collection_name,
        metadata={
            "embedding_model": embedding_model_name,
            "knowledge_base_name": payload.name,
            "cloned_from": source.chroma_collection_name,
        },
    )

    description = payload.description if payload.description is not None else source.description
    clone_kb = KnowledgeBase(
        name=payload.name,
        description=description,
        owner_id=current_user.id,
        embedding_model_name=embedding_model_name,
        chroma_collection_name=chroma_collection_name,
    )
    db.add(clone_kb)
    db.commit()
    db.refresh(clone_kb)

    source_meta = _load_kb_meta(source.id, owner_name=getattr(source.owner, "username", ""))
    _save_kb_meta(
        clone_kb.id,
        {
            "department": payload.department if payload.department is not None else source_meta.get("department"),
            "owner_name": payload.owner_name
            if payload.owner_name is not None
            else (source_meta.get("owner_name") or current_user.username),
            "status": "active",
            "deleted_at": None,
        },
    )

    if payload.include_documents:
        source_docs = list(db.scalars(select(Document).where(Document.knowledge_base_id == source.id)).all())
        doc_id_map: dict[int, int] = {}
        for index, doc in enumerate(source_docs):
            unique_hash = hashlib.sha256(
                f"{doc.content_hash}:{source.id}:{clone_kb.id}:{index}".encode("utf-8")
            ).hexdigest()
            new_doc = Document(
                knowledge_base_id=clone_kb.id,
                title=doc.title,
                file_path=_clone_document_file(doc.file_path, clone_kb.id),
                content_hash=unique_hash,
                status=doc.status,
            )
            db.add(new_doc)
            db.flush()
            doc_id_map[doc.id] = new_doc.id
        db.commit()
    else:
        doc_id_map = {}

    if payload.include_vectors:
        try:
            _clone_collection_vectors(
                source.chroma_collection_name,
                clone_kb.chroma_collection_name,
                doc_id_map=doc_id_map,
            )
        except Exception:
            # Keep cloned KB metadata/documents even if vector copy fails.
            pass

    count_map = _document_count_map(db, [clone_kb.id])
    return _to_read_model(
        clone_kb,
        document_count=count_map.get(clone_kb.id, 0),
        meta=_load_kb_meta(clone_kb.id, owner_name=current_user.username),
    )


def get_document_for_user(db: Session, current_user: User, document_id: int) -> Document | None:
    document = db.scalar(select(Document).where(Document.id == document_id))
    if document is None:
        return None
    kb = db.get(KnowledgeBase, document.knowledge_base_id)
    if kb is None:
        return None
    return document if can_view_kb(db, current_user=current_user, kb=kb) else None


def build_document_preview_text(document: Document, max_chars: int = 4000) -> str | None:
    path = Path(document.file_path)
    if not path.exists() or not path.is_file():
        return None

    if path.suffix.lower() not in {".txt", ".md", ".csv", ".json", ".log", ".py", ".yaml", ".yml"}:
        return "当前文件类型暂不支持文本预览，请下载后查看原文档。"

    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return "文档读取失败，暂时无法预览。"

    text = text.strip()
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "\n...（预览已截断）"


def ensure_conversation_knowledge_base(
    db: Session,
    *,
    owner: User,
    conversation_id: str,
) -> KnowledgeBase:
    """确保会话拥有独立知识库，不存在时自动创建。"""
    existing = _find_conversation_kb(db, owner_id=owner.id, conversation_id=conversation_id)
    if existing is not None:
        return existing

    kb_name = _conversation_kb_name(conversation_id)
    created = create_knowledge_base(
        db,
        KnowledgeBaseCreate(
            name=kb_name,
            description=f"会话自动知识库（conversation_id={conversation_id}）",
            owner_name=owner.username,
        ),
        owner_id=owner.id,
        owner_name=owner.username,
    )

    kb = db.get(KnowledgeBase, created.id)
    if kb is None:
        raise ValueError("会话知识库创建失败")

    meta = _load_kb_meta(kb.id, owner_name=owner.username)
    meta.update(
        {
            "scope": "conversation",
            "conversation_id": conversation_id,
            "status": "active",
            "deleted_at": None,
            "retrieval_enabled": True,
            "is_pinned": False,
        }
    )
    _save_kb_meta(kb.id, meta)
    return kb


def ensure_pinned_knowledge_base(
    db: Session,
    *,
    owner: User,
    name: str | None = None,
) -> KnowledgeBase:
    """确保用户存在一个置顶知识库（用于默认检索）。"""
    rows = list(db.scalars(select(KnowledgeBase).where(KnowledgeBase.owner_id == owner.id)).all())
    for row in rows:
        meta = _load_kb_meta(row.id, owner_name=owner.username)
        status = str(meta.get("status") or "active").lower()
        if status == "deleted":
            continue
        if _meta_bool(meta, "is_pinned", default=False):
            return row

    kb_name = (name or "置顶知识库").strip() or "置顶知识库"
    created = create_knowledge_base(
        db,
        KnowledgeBaseCreate(
            name=kb_name,
            description="系统默认置顶知识库（可配置启用/禁用默认检索）",
            owner_name=owner.username,
        ),
        owner_id=owner.id,
        owner_name=owner.username,
    )

    kb = db.get(KnowledgeBase, created.id)
    if kb is None:
        raise ValueError("置顶知识库创建失败")

    meta = _load_kb_meta(kb.id, owner_name=owner.username)
    meta.update(
        {
            "scope": "pinned",
            "status": "active",
            "is_pinned": True,
            "retrieval_enabled": True,
            "deleted_at": None,
        }
    )
    _save_kb_meta(kb.id, meta)
    return kb
