from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.chroma import get_chroma_client
from app.core.config import settings
from app.models.knowledge_base import KnowledgeBase
from app.models.user import UserRole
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
