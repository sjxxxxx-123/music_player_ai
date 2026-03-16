from mimetypes import guess_type
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.knowledge_base import (
    DocumentDeleteResponse,
    DocumentChunkPreview,
    DocumentPreviewResponse,
    DocumentRead,
    KnowledgeBaseCloneRequest,
    KnowledgeBaseCreate,
    KnowledgeBaseDeleteResponse,
    KnowledgeBaseListQuery,
    KnowledgeBaseRead,
    KnowledgeBaseUpdate,
)
from app.services.document_service import (
    build_document_preview_text,
    delete_document,
    get_document_chunk_count,
    list_documents,
    list_document_chunks,
    upload_document,
)
from app.services.knowledge_base_service import (
    clone_knowledge_base,
    create_knowledge_base,
    delete_knowledge_base,
    get_document_for_user,
    list_knowledge_bases,
    update_knowledge_base,
)

router = APIRouter(prefix="/knowledge-bases", tags=["knowledge-bases"])


def _get_file_size(file_path: str) -> int | None:
    try:
        path = Path(file_path)
        if not path.exists() or not path.is_file():
            return None
        return path.stat().st_size
    except OSError:
        return None


def _to_document_read(document: object) -> DocumentRead:
    payload = DocumentRead.model_validate(document)
    return payload


@router.post("/", response_model=KnowledgeBaseRead)
def create_kb(
    payload: KnowledgeBaseCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> KnowledgeBaseRead:
    return create_knowledge_base(
        db,
        payload,
        owner_id=current_user.id,
        owner_name=current_user.username,
    )


@router.get("/", response_model=list[KnowledgeBaseRead])
def list_kb(
    name: str | None = Query(default=None, description="按名称模糊筛选"),
    department: str | None = Query(default=None, description="按部门精确筛选"),
    status_filter: Literal["active", "archived", "deleted"] | None = Query(
        default=None,
        alias="status",
        description="按状态筛选：active/archived/deleted",
    ),
    created_after: datetime | None = Query(default=None, description="创建时间起点（ISO8601）"),
    created_before: datetime | None = Query(default=None, description="创建时间终点（ISO8601）"),
    include_deleted: bool = Query(default=False, description="是否包含逻辑删除数据"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[KnowledgeBaseRead]:
    query = KnowledgeBaseListQuery(
        name=name,
        department=department,
        status=status_filter,
        created_after=created_after,
        created_before=created_before,
        include_deleted=include_deleted,
    )
    return list_knowledge_bases(
        db,
        current_user_id=current_user.id,
        current_role=current_user.role,
        query=query,
    )


@router.patch("/{knowledge_base_id}", response_model=KnowledgeBaseRead)
def update_kb(
    knowledge_base_id: int,
    payload: KnowledgeBaseUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> KnowledgeBaseRead:
    try:
        return update_knowledge_base(
            db,
            kb_id=knowledge_base_id,
            payload=payload,
            current_user=current_user,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.delete("/{knowledge_base_id}", response_model=KnowledgeBaseDeleteResponse)
def delete_kb(
    knowledge_base_id: int,
    mode: Literal["logical", "physical"] = Query(default="logical", description="删除模式：logical/physical"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> KnowledgeBaseDeleteResponse:
    try:
        return delete_knowledge_base(
            db,
            kb_id=knowledge_base_id,
            mode=mode,
            current_user=current_user,
        )
    except ValueError as exc:
        detail = str(exc)
        status_code = status.HTTP_409_CONFLICT if "外部引用" in detail else status.HTTP_404_NOT_FOUND
        raise HTTPException(status_code=status_code, detail=detail) from exc


@router.post("/{knowledge_base_id}/clone", response_model=KnowledgeBaseRead)
def clone_kb(
    knowledge_base_id: int,
    payload: KnowledgeBaseCloneRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> KnowledgeBaseRead:
    try:
        return clone_knowledge_base(
            db,
            source_kb_id=knowledge_base_id,
            payload=payload,
            current_user=current_user,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/documents/{document_id}/preview", response_model=DocumentPreviewResponse)
def preview_document(
    document_id: int,
    max_chars: int = Query(default=4000, ge=200, le=50000, description="原文预览最大字符数"),
    max_chunks: int = Query(default=20, ge=1, le=200, description="返回的分块预览数量上限"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DocumentPreviewResponse:
    document = get_document_for_user(db=db, current_user=current_user, document_id=document_id)
    if document is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")

    preview_text, preview_truncated = build_document_preview_text(document, max_chars=max_chars)
    chunk_count = get_document_chunk_count(db=db, document=document)
    chunk_items = list_document_chunks(db=db, document=document, max_chunks=max_chunks)

    return DocumentPreviewResponse(
        document_id=document.id,
        knowledge_base_id=document.knowledge_base_id,
        title=document.title,
        file_path=document.file_path,
        chunk_count=chunk_count,
        preview_text=preview_text,
        original_text=preview_text,
        original_text_truncated=preview_truncated,
        chunk_preview_truncated=chunk_count > len(chunk_items),
        chunks=[DocumentChunkPreview.model_validate(item) for item in chunk_items],
        preview_url=f"/api/v1/knowledge-bases/documents/{document.id}/preview",
        download_url=f"/api/v1/knowledge-bases/documents/{document.id}/download",
    )


@router.get("/documents/{document_id}/download")
def download_document(
    document_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> FileResponse:
    document = get_document_for_user(db=db, current_user=current_user, document_id=document_id)
    if document is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")

    path = Path(document.file_path)
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document file not found.")

    media_type = guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(
        path=path,
        media_type=media_type,
        filename=path.name,
        headers={"Content-Disposition": f'inline; filename="{path.name}"'},
    )


@router.post("/{knowledge_base_id}/documents", response_model=DocumentRead, status_code=status.HTTP_201_CREATED)
async def upload_document_to_kb(
    knowledge_base_id: int,
    file: UploadFile = File(..., description="待上传文件（pdf/txt/md/docx）"),
    chunk_size: int = Form(default=800, ge=100, le=10000, description="每个文本块的目标字符数（默认 800）"),
    chunk_overlap: int = Form(default=100, ge=0, le=2000, description="相邻文本块的重叠字符数（默认 100）"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DocumentRead:
    """上传文档到指定知识库，自动解析分块并写入向量库。"""
    # 权限校验：非 admin 只能操作自己的知识库
    from app.models.knowledge_base import KnowledgeBase
    from app.models.user import UserRole
    from sqlalchemy import select

    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id))
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")
    if current_user.role != UserRole.admin and kb.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权操作该知识库")

    try:
        doc = await upload_document(db=db, kb_id=knowledge_base_id, file=file, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    payload = _to_document_read(doc)
    return payload.model_copy(
        update={
            "file_size": _get_file_size(payload.file_path),
            "chunk_count": get_document_chunk_count(db=db, document=doc),
        }
    )


@router.get("/{knowledge_base_id}/documents", response_model=list[DocumentRead])
def list_documents_in_kb(
    knowledge_base_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[DocumentRead]:
    """列出知识库中所有文档。"""
    from app.models.knowledge_base import KnowledgeBase
    from app.models.user import UserRole
    from sqlalchemy import select

    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id))
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")
    if current_user.role != UserRole.admin and kb.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权操作该知识库")

    docs = list_documents(db=db, kb_id=knowledge_base_id)
    result: list[DocumentRead] = []
    for document in docs:
        payload = _to_document_read(document)
        result.append(
            payload.model_copy(
                update={
                    "file_size": _get_file_size(payload.file_path),
                    "chunk_count": get_document_chunk_count(db=db, document=document),
                }
            )
        )
    return result


@router.delete("/{knowledge_base_id}/documents/{document_id}", response_model=DocumentDeleteResponse)
def delete_document_from_kb(
    knowledge_base_id: int,
    document_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DocumentDeleteResponse:
    """删除知识库中指定文档，同步清理向量。"""
    from app.models.knowledge_base import KnowledgeBase
    from app.models.user import UserRole
    from sqlalchemy import select

    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id))
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")
    if current_user.role != UserRole.admin and kb.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权操作该知识库")

    deleted = delete_document(db=db, kb_id=knowledge_base_id, doc_id=document_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文档不存在")

    return DocumentDeleteResponse(document_id=document_id, success=True)
