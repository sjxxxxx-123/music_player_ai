from uuid import uuid4
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.chroma import get_chroma_client
from app.core.config import settings
from app.models.document import Document
from app.models.knowledge_base import KnowledgeBase
from app.models.user import User, UserRole
from app.schemas.knowledge_base import KnowledgeBaseCreate


def create_knowledge_base(db: Session, payload: KnowledgeBaseCreate, owner_id: int) -> KnowledgeBase:
    embedding_model_name = payload.embedding_model_name or settings.models.default_embedding_model
    chroma_collection_name = payload.chroma_collection_name or f"kb_{uuid4().hex[:12]}"

    chroma_client = get_chroma_client()
    chroma_client.get_or_create_collection(
        name=chroma_collection_name,
        metadata={"embedding_model": embedding_model_name},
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
    return knowledge_base


def list_knowledge_bases(db: Session, current_user_id: int, current_role: UserRole) -> list[KnowledgeBase]:
    statement = select(KnowledgeBase)
    if current_role != UserRole.admin:
        statement = statement.where(KnowledgeBase.owner_id == current_user_id)
    return list(db.scalars(statement).all())


def get_document_for_user(db: Session, current_user: User, document_id: int) -> Document | None:
    statement = (
        select(Document)
        .join(KnowledgeBase, KnowledgeBase.id == Document.knowledge_base_id)
        .where(Document.id == document_id)
    )
    if current_user.role != UserRole.admin:
        statement = statement.where(KnowledgeBase.owner_id == current_user.id)
    return db.scalar(statement)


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
