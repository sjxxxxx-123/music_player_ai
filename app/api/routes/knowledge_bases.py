from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.knowledge_base import KnowledgeBaseCreate, KnowledgeBaseRead
from app.services.knowledge_base_service import create_knowledge_base, list_knowledge_bases

router = APIRouter(prefix="/knowledge-bases", tags=["knowledge-bases"])


@router.post("/", response_model=KnowledgeBaseRead)
def create_kb(
    payload: KnowledgeBaseCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> KnowledgeBaseRead:
    knowledge_base = create_knowledge_base(db, payload, owner_id=current_user.id)
    return KnowledgeBaseRead.model_validate(knowledge_base)


@router.get("/", response_model=list[KnowledgeBaseRead])
def list_kb(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[KnowledgeBaseRead]:
    rows = list_knowledge_bases(db, current_user_id=current_user.id, current_role=current_user.role)
    return [KnowledgeBaseRead.model_validate(item) for item in rows]
