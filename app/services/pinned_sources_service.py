from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.chroma import get_chroma_client
from app.core.config import BASE_DIR
from app.models.document import Document
from app.models.knowledge_base import KnowledgeBase
from app.models.user import User
from app.services.document_service import ingest_text_document, parse_document
from app.services.knowledge_base_service import ensure_pinned_knowledge_base

logger = logging.getLogger(__name__)

PINNED_SOURCES_DIR = BASE_DIR / "data" / "pinned_sources"
PINNED_SOURCES_STATE_FILE = PINNED_SOURCES_DIR / ".sync_state.json"


def _get_file_hash(file_path: Path) -> str:
    """计算文件的SHA256哈希值"""
    hash_sha256 = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(4096), b""):
            hash_sha256.update(chunk)
    return hash_sha256.hexdigest()


def _load_sync_state() -> dict[str, Any]:
    """加载同步状态"""
    if PINNED_SOURCES_STATE_FILE.exists():
        try:
            return json.loads(PINNED_SOURCES_STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"files": {}}


def _save_sync_state(state: dict[str, Any]) -> None:
    """保存同步状态"""
    PINNED_SOURCES_STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _collect_pinned_files() -> list[Path]:
    """收集 /data/pinned_sources 目录下除 README.md 之外的所有文件"""
    files: list[Path] = []
    if not PINNED_SOURCES_DIR.exists():
        return files
    
    for item in PINNED_SOURCES_DIR.rglob("*"):
        if item.is_file() and item.name.lower() != "readme.md":
            files.append(item)
    
    return files


def _get_relative_path(file_path: Path) -> str:
    """获取相对于 PINNED_SOURCES_DIR 的路径"""
    return str(file_path.relative_to(PINNED_SOURCES_DIR)).replace("\\", "/")


def sync_pinned_sources_to_kb(
    db: Session,
    *,
    owner: User,
) -> dict[str, Any]:
    """
    同步 /data/pinned_sources 目录下的文件到置顶知识库
    
    功能：
    1. 检查新文件，添加到知识库
    2. 检查被删除的文件，从知识库移除
    3. 检查被修改的文件，更新知识库
    
    Returns:
        同步结果统计
    """
    logger.info("开始同步置顶知识库源文件")
    
    pinned_kb = ensure_pinned_knowledge_base(db, owner=owner)
    
    state = _load_sync_state()
    current_files = _collect_pinned_files()
    
    added_files: list[str] = []
    updated_files: list[str] = []
    deleted_files: list[str] = []
    
    current_file_map = {_get_relative_path(f): f for f in current_files}
    previous_file_map = state.get("files", {})
    
    for rel_path, file_path in current_file_map.items():
        file_hash = _get_file_hash(file_path)
        previous_hash = previous_file_map.get(rel_path, {}).get("hash")
        
        if rel_path not in previous_file_map:
            try:
                logger.info(f"添加新文件到置顶知识库: {rel_path}")
                _add_file_to_pinned_kb(db, pinned_kb, file_path, rel_path)
                added_files.append(rel_path)
                state["files"][rel_path] = {
                    "hash": file_hash,
                    "last_sync": datetime.now(timezone.utc).isoformat(),
                }
            except Exception as e:
                logger.error(f"添加文件失败 {rel_path}: {e}")
        elif previous_hash != file_hash:
            try:
                logger.info(f"更新文件到置顶知识库: {rel_path}")
                _remove_file_from_pinned_kb(db, pinned_kb, rel_path)
                _add_file_to_pinned_kb(db, pinned_kb, file_path, rel_path)
                updated_files.append(rel_path)
                state["files"][rel_path] = {
                    "hash": file_hash,
                    "last_sync": datetime.now(timezone.utc).isoformat(),
                }
            except Exception as e:
                logger.error(f"更新文件失败 {rel_path}: {e}")
    
    for rel_path in previous_file_map:
        if rel_path not in current_file_map:
            try:
                logger.info(f"从置顶知识库移除文件: {rel_path}")
                _remove_file_from_pinned_kb(db, pinned_kb, rel_path)
                deleted_files.append(rel_path)
                del state["files"][rel_path]
            except Exception as e:
                logger.error(f"移除文件失败 {rel_path}: {e}")
    
    _save_sync_state(state)
    db.commit()
    
    result = {
        "knowledge_base_id": pinned_kb.id,
        "knowledge_base_name": pinned_kb.name,
        "added_count": len(added_files),
        "updated_count": len(updated_files),
        "deleted_count": len(deleted_files),
        "added_files": added_files,
        "updated_files": updated_files,
        "deleted_files": deleted_files,
        "synced_at": datetime.now(timezone.utc).isoformat(),
    }
    
    logger.info(f"置顶知识库同步完成: {result}")
    return result


def _add_file_to_pinned_kb(
    db: Session,
    kb: KnowledgeBase,
    file_path: Path,
    rel_path: str,
) -> None:
    """添加单个文件到置顶知识库"""
    content = parse_document(str(file_path), rel_path)
    ingest_text_document(
        db=db,
        kb_id=kb.id,
        title=rel_path,
        text=content,
        source_filename=rel_path,
        document_type="pinned_source",
        extra_metadata={
            "source": "pinned_sources",
            "relative_path": rel_path,
            "original_path": str(file_path),
        },
    )


def _remove_file_from_pinned_kb(
    db: Session,
    kb: KnowledgeBase,
    rel_path: str,
) -> None:
    """从置顶知识库移除单个文件"""
    from app.services.document_service import _delete_doc_vectors
    
    from sqlalchemy import select
    documents = db.scalars(
        select(Document)
        .where(
            Document.knowledge_base_id == kb.id,
            Document.title == rel_path
        )
    ).all()
    
    for doc in documents:
        try:
            _delete_doc_vectors(kb.chroma_collection_name, doc.id)
        except Exception:
            pass
        db.delete(doc)
