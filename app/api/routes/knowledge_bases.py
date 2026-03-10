from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.knowledge_base import (
    DocumentPreviewResponse,
    KnowledgeBaseCreate,
    KnowledgeBaseRead,
)
from app.services.knowledge_base_service import (
    build_document_preview_text,
    create_knowledge_base,
    get_document_for_user,
    list_knowledge_bases,
)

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


@router.get("/documents/{document_id}/preview", response_model=DocumentPreviewResponse)
def preview_document(
    document_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DocumentPreviewResponse:
    document = get_document_for_user(db=db, current_user=current_user, document_id=document_id)
    if document is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")

    return DocumentPreviewResponse(
        document_id=document.id,
        knowledge_base_id=document.knowledge_base_id,
        title=document.title,
        file_path=document.file_path,
        preview_text=build_document_preview_text(document),
        preview_url=f"/api/v1/knowledge-bases/documents/{document.id}/preview",
    )
