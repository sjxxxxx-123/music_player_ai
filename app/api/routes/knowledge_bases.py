from mimetypes import guess_type
from datetime import datetime
from typing import Literal, List
from pathlib import Path
import yaml

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse, PlainTextResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.config import BASE_DIR
from app.core.database import get_db
from app.models.user import User, UserRole
from app.schemas.knowledge_base import (
    AsyncUploadAccepted,
    ChunkSimilarityQueryRequest,
    ChunkSimilarityRead,
    DocumentDeleteResponse,
    DocumentTextUpdateRequest,
    DocumentChunkPreview,
    DocumentPreviewResponse,
    DocumentRead,
    KnowledgeBaseCloneRequest,
    KnowledgeBaseCreate,
    KnowledgeBaseDeleteResponse,
    KnowledgeBaseListQuery,
    KnowledgeBaseRead,
    PinnedKBSyncResponse,
    PinnedSourcesSyncResponse,
    SourcesYamlUpdateRequest,
    SourcesYamlUpdateResponse,
    KnowledgeBaseUpdate,
    VectorJobRead,
    VectorOptimizationPreviewRead,
    VectorOptimizationRequest,
    VectorReindexRequest,
)
from app.services.document_service import (
    build_document_preview_text,
    delete_document,
    get_chunk_similarity,
    get_chunk_similarity_by_query_text,
    get_document_chunk_count,
    list_documents,
    list_document_chunks,
    preview_vector_optimization,
    update_document_text,
    upload_document,
)
from app.services.vector_job_service import create_optimize_job, create_reindex_job, create_upload_job, get_job
from app.services.knowledge_base_service import (
    clone_knowledge_base,
    create_knowledge_base,
    delete_knowledge_base,
    ensure_pinned_knowledge_base,
    get_knowledge_base_read,
    get_document_for_user,
    list_knowledge_bases,
    update_knowledge_base,
)
from app.services.pinned_kb_ingestion_service import sync_pinned_kb_from_sources
from app.services.pinned_sources_service import sync_pinned_sources_to_kb


router = APIRouter(prefix="/knowledge-bases", tags=["knowledge-bases"])


def _can_manage_kb(current_user: User, owner_id: int) -> bool:
    if current_user.role in {UserRole.admin, UserRole.kb_admin}:
        return True
    return owner_id == current_user.id


def _can_view_vector_job(current_user: User, requested_by: int | None) -> bool:
    if current_user.role in {UserRole.admin, UserRole.kb_admin}:
        return True
    return requested_by == current_user.id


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


@router.post("", response_model=KnowledgeBaseRead, include_in_schema=False)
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


@router.get("", response_model=list[KnowledgeBaseRead], include_in_schema=False)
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


@router.get("/pinned/sources-yaml", response_class=PlainTextResponse)
def get_pinned_sources_yaml(
    current_user: User = Depends(get_current_user),
) -> PlainTextResponse:
    path = BASE_DIR / "config" / "sources.yaml"
    if not path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="sources.yaml 不存在")
    return PlainTextResponse(path.read_text(encoding="utf-8"), media_type="text/yaml; charset=utf-8")


@router.put("/pinned/sources-yaml", response_model=SourcesYamlUpdateResponse)
def update_pinned_sources_yaml(
    payload: SourcesYamlUpdateRequest,
    current_user: User = Depends(get_current_user),
) -> SourcesYamlUpdateResponse:
    """更新 sources.yaml 配置文件（在线编辑保存）"""
    path = BASE_DIR / "config" / "sources.yaml"
    
    # 验证YAML格式（但允许内容为空或注释）
    try:
        yaml.safe_load(payload.content)
    except yaml.YAMLError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"YAML 格式错误: {str(exc)}"
        ) from exc
    
    # 创建备份文件
    backup_path = None
    if path.exists():
        from datetime import datetime as dt
        timestamp = dt.now().strftime("%Y%m%d_%H%M%S")
        backup_path = path.parent / f"sources.yaml.backup.{timestamp}"
        try:
            backup_path.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"创建备份失败: {str(exc)}"
            ) from exc
    
    # 保存新内容
    try:
        path.write_text(payload.content, encoding="utf-8")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"保存文件失败: {str(exc)}"
        ) from exc
    
    return SourcesYamlUpdateResponse(
        success=True,
        message="sources.yaml 已成功更新" + (f"，备份保存到 {backup_path.name}" if backup_path else ""),
        backup_path=str(backup_path) if backup_path else None,
        file_path=str(path),
        content_length=len(payload.content),
        saved_at=datetime.now().isoformat(),
    )


@router.post("/pinned/ensure", response_model=KnowledgeBaseRead)
def ensure_pinned_kb(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> KnowledgeBaseRead:
    kb = ensure_pinned_knowledge_base(db, owner=current_user)
    read_model = get_knowledge_base_read(db, kb_id=kb.id, current_user=current_user)
    if read_model is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="置顶知识库不存在")
    return read_model


@router.post("/pinned/sync", response_model=PinnedKBSyncResponse)
def sync_pinned_kb(
    config_path: str | None = Query(default=None, description="sources.yaml 路径，默认 config/sources.yaml"),
    index_mode: Literal["all", "vector", "keyword"] = Query(default="all", description="索引刷新模式"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PinnedKBSyncResponse:
    try:
        payload = sync_pinned_kb_from_sources(
            db,
            owner=current_user,
            config_path=config_path,
            index_mode=index_mode,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"同步失败: {exc}") from exc
    return PinnedKBSyncResponse.model_validate(payload)


@router.post("/pinned/sync-sources", response_model=PinnedSourcesSyncResponse)
def sync_pinned_sources(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PinnedSourcesSyncResponse:
    try:
        payload = sync_pinned_sources_to_kb(
            db,
            owner=current_user,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"同步失败: {exc}") from exc
    return PinnedSourcesSyncResponse.model_validate(payload)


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
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DocumentPreviewResponse:
    document = get_document_for_user(db=db, current_user=current_user, document_id=document_id)
    if document is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")

    preview_text, preview_truncated = build_document_preview_text(document, max_chars=None)
    chunk_count = get_document_chunk_count(db=db, document=document)
    chunk_items = list_document_chunks(db=db, document=document, max_chunks=None)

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


@router.post("/{knowledge_base_id}/documents/{document_id}/chunks/{chunk_id}/similarity", response_model=ChunkSimilarityRead)
def preview_chunk_similarity(
    knowledge_base_id: int,
    document_id: int,
    chunk_id: str,
    payload: ChunkSimilarityQueryRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ChunkSimilarityRead:
    from app.models.knowledge_base import KnowledgeBase
    from sqlalchemy import select

    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id))
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")
    if not _can_manage_kb(current_user, kb.owner_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权操作该知识库")

    try:
        similarity_payload = get_chunk_similarity(
            db,
            knowledge_base_id=knowledge_base_id,
            document_id=document_id,
            chunk_id=chunk_id,
            top_k=payload.top_k,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"相似度计算失败: {exc}") from exc

    return ChunkSimilarityRead.model_validate(similarity_payload)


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


@router.post("/{knowledge_base_id}/documents", response_model=DocumentRead | AsyncUploadAccepted, status_code=status.HTTP_201_CREATED)
async def upload_document_to_kb(
    knowledge_base_id: int,
    file: UploadFile = File(..., description="待上传文件（pdf/txt/md/docx）"),
    chunk_size: int = Form(default=settings.text_split.default_chunk_size, ge=100, le=10000, description="每个文本块的目标字符数（默认取系统配置）"),
    chunk_overlap: int = Form(default=settings.text_split.default_chunk_overlap, ge=0, le=2000, description="相邻文本块的重叠字符数（默认取系统配置）"),
    async_index: bool = Form(default=False, description="是否异步执行向量化（true 时返回 job_id）"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DocumentRead | AsyncUploadAccepted:
    """上传文档到指定知识库，自动解析分块并写入向量库。"""
    # 权限校验：非 admin 只能操作自己的知识库
    from app.models.knowledge_base import KnowledgeBase
    from sqlalchemy import select

    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id))
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")
    if not _can_manage_kb(current_user, kb.owner_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权操作该知识库")

    if async_index:
        data = await file.read()
        filename = file.filename or "document"
        job = create_upload_job(
            kb_id=knowledge_base_id,
            filename=filename,
            data=data,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            requested_by=current_user.id,
        )
        return AsyncUploadAccepted(job=VectorJobRead.model_validate(job))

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


@router.post("/vector-jobs/reindex", response_model=VectorJobRead, status_code=status.HTTP_202_ACCEPTED)
def trigger_reindex_job(
    payload: VectorReindexRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> VectorJobRead:
    from app.models.knowledge_base import KnowledgeBase
    from sqlalchemy import select

    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == payload.knowledge_base_id))
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")
    if not _can_manage_kb(current_user, kb.owner_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权操作该知识库")

    job = create_reindex_job(
        kb_id=payload.knowledge_base_id,
        document_id=payload.document_id,
        requested_by=current_user.id,
    )
    return VectorJobRead.model_validate(job)


@router.post("/vector-jobs/optimize-preview", response_model=VectorOptimizationPreviewRead)
def preview_optimize_job(
    payload: VectorOptimizationRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> VectorOptimizationPreviewRead:
    from app.models.knowledge_base import KnowledgeBase
    from sqlalchemy import select

    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == payload.knowledge_base_id))
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")
    if not _can_manage_kb(current_user, kb.owner_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权操作该知识库")

    try:
        result = preview_vector_optimization(
            db,
            knowledge_base_id=payload.knowledge_base_id,
            document_id=payload.document_id,
            normalize_vectors=payload.normalize_vectors,
            dedupe_mode=payload.dedupe_mode,
            similarity_threshold=payload.similarity_threshold,
            max_scan=payload.max_scan,
            sample_group_limit=payload.sample_group_limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return VectorOptimizationPreviewRead.model_validate(result)


@router.post("/vector-jobs/optimize", response_model=VectorJobRead, status_code=status.HTTP_202_ACCEPTED)
def trigger_optimize_job(
    payload: VectorOptimizationRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> VectorJobRead:
    from app.models.knowledge_base import KnowledgeBase
    from sqlalchemy import select

    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == payload.knowledge_base_id))
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")
    if not _can_manage_kb(current_user, kb.owner_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权操作该知识库")

    job = create_optimize_job(
        kb_id=payload.knowledge_base_id,
        document_id=payload.document_id,
        normalize_vectors=payload.normalize_vectors,
        dedupe_mode=payload.dedupe_mode,
        similarity_threshold=payload.similarity_threshold,
        max_scan=payload.max_scan,
        sample_group_limit=payload.sample_group_limit,
        requested_by=current_user.id,
    )
    return VectorJobRead.model_validate(job)


@router.get("/vector-jobs/{job_id}", response_model=VectorJobRead)
def get_vector_job_status(
    job_id: str,
    current_user: User = Depends(get_current_user),
) -> VectorJobRead:
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="任务不存在")

    if not _can_view_vector_job(current_user, job.get("requested_by")):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权查看该任务")

    return VectorJobRead.model_validate(job)


@router.get("/{knowledge_base_id}/documents", response_model=list[DocumentRead])
def list_documents_in_kb(
    knowledge_base_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[DocumentRead]:
    """列出知识库中所有文档。"""
    from app.models.knowledge_base import KnowledgeBase
    from sqlalchemy import select

    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id))
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")
    if not _can_manage_kb(current_user, kb.owner_id):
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
    from sqlalchemy import select

    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id))
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")
    if not _can_manage_kb(current_user, kb.owner_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权操作该知识库")

    deleted = delete_document(db=db, kb_id=knowledge_base_id, doc_id=document_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文档不存在")

    return DocumentDeleteResponse(document_id=document_id, success=True)


@router.patch("/{knowledge_base_id}/documents/{document_id}", response_model=DocumentRead)
def patch_document_text_in_kb(
    knowledge_base_id: int,
    document_id: int,
    payload: DocumentTextUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DocumentRead:
    """手动更新文档文本并自动重建向量。"""
    from app.models.knowledge_base import KnowledgeBase
    from sqlalchemy import select

    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id))
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")
    if not _can_manage_kb(current_user, kb.owner_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权操作该知识库")

    try:
        doc = update_document_text(
            db=db,
            kb_id=knowledge_base_id,
            doc_id=document_id,
            text=payload.text,
            title=payload.title,
            chunk_size=payload.chunk_size,
            chunk_overlap=payload.chunk_overlap,
        )
    except ValueError as exc:
        detail = str(exc)
        if detail in {"知识库不存在", "文档不存在"}:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail) from exc
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail) from exc

    result = _to_document_read(doc)
    return result.model_copy(
        update={
            "file_size": _get_file_size(result.file_path),
            "chunk_count": get_document_chunk_count(db=db, document=doc),
        }
    )


# ========== 创作者界面API ==========

@router.post("/creator/upload", status_code=status.HTTP_201_CREATED)
async def creator_upload_to_kb(
    knowledge_base_id: int = Form(..., description="目标知识库ID"),
    files: List[UploadFile] = File(..., description="待上传文件"),
    chunk_size: int = Form(default=settings.text_split.default_chunk_size, ge=100, le=10000, description="每个文本块的目标字符数"),
    chunk_overlap: int = Form(default=settings.text_split.default_chunk_overlap, ge=0, le=2000, description="相邻文本块重叠字符数"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """创作者界面上传文件到知识库，支持pdf、docx、docs、txt、md格式。"""
    from app.models.knowledge_base import KnowledgeBase
    from app.models.user import UserRole
    from sqlalchemy import select

    # 检查知识库是否存在并验证权限
    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id))
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")
    if not _can_manage_kb(current_user, kb.owner_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权操作该知识库")

    # 逐个上传文件
    results = []
    for file in files:
        try:
            doc = await upload_document(
                db=db,
                kb_id=knowledge_base_id,
                file=file,
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
            )
            results.append({
                "filename": file.filename,
                "success": True,
                "document_id": doc.id,
                "message": "上传成功"
            })
        except Exception as e:
            results.append({
                "filename": file.filename,
                "success": False,
                "error": str(e)
            })

    success_count = sum(1 for r in results if r["success"])
    fail_count = len(results) - success_count

    return {
        "success": True,
        "total": len(results),
        "success_count": success_count,
        "fail_count": fail_count,
        "results": results
    }


@router.post("/creator/create-and-upload", status_code=status.HTTP_201_CREATED)
async def creator_create_kb_and_upload(
    name: str = Form(..., description="知识库名称"),
    description: str = Form(None, description="知识库描述"),
    files: List[UploadFile] = File(..., description="待上传文件"),
    chunk_size: int = Form(default=settings.text_split.default_chunk_size, ge=100, le=10000, description="每个文本块的目标字符数"),
    chunk_overlap: int = Form(default=settings.text_split.default_chunk_overlap, ge=0, le=2000, description="相邻文本块重叠字符数"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """创作者界面创建知识库并上传文件，一步到位。"""
    from app.schemas.knowledge_base import KnowledgeBaseCreate

    # 1. 创建知识库，正确关联当前用户
    payload = KnowledgeBaseCreate(
        name=name,
        description=description,
        department="创作者"
    )

    kb_read = create_knowledge_base(
        db,
        payload,
        owner_id=current_user.id,
        owner_name=current_user.username,
    )

    knowledge_base_id = kb_read.id

    # 2. 上传文件
    results = []
    for file in files:
        try:
            doc = await upload_document(
                db=db,
                kb_id=knowledge_base_id,
                file=file,
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
            )
            results.append({
                "filename": file.filename,
                "success": True,
                "document_id": doc.id,
                "message": "上传成功"
            })
        except Exception as e:
            results.append({
                "filename": file.filename,
                "success": False,
                "error": str(e)
            })

    success_count = sum(1 for r in results if r["success"])
    fail_count = len(results) - success_count

    # 转换为字典格式用于返回
    kb_dict = {
        "id": kb_read.id,
        "name": kb_read.name,
        "description": kb_read.description,
        "owner_id": kb_read.owner_id,
        "owner_name": kb_read.owner_name,
        "department": kb_read.department,
        "status": kb_read.status,
        "document_count": kb_read.document_count,
        "created_at": kb_read.created_at.isoformat() if kb_read.created_at else None,
    }

    return {
        "success": True,
        "knowledge_base": kb_dict,
        "total": len(results),
        "success_count": success_count,
        "fail_count": fail_count,
        "results": results
    }


@router.get("/creator/list", response_model=list)
def creator_list_knowledge_bases(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list:
    """创作者界面获取用户的知识库列表。"""
    from app.schemas.knowledge_base import KnowledgeBaseListQuery
    query = KnowledgeBaseListQuery(status="active")
    return list_knowledge_bases(
        db,
        current_user_id=current_user.id,
        current_role=current_user.role,
        query=query,
    )


@router.get("/creator/{knowledge_base_id}/documents", response_model=list)
def creator_list_documents(
    knowledge_base_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list:
    """创作者界面获取知识库中的文档列表。"""
    from app.models.knowledge_base import KnowledgeBase
    from sqlalchemy import select
    from pathlib import Path

    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id))
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")
    if not _can_manage_kb(current_user, kb.owner_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权访问该知识库")

    docs = list_documents(db, knowledge_base_id)

    result = []
    for doc in docs:
        file_size = 0
        try:
            file_path = Path(doc.file_path)
            if file_path.exists():
                file_size = file_path.stat().st_size
        except Exception:
            pass

        result.append({
            "id": doc.id,
            "title": doc.title,
            "file_path": doc.file_path,
            "status": doc.status,
            "created_at": doc.created_at.isoformat() if doc.created_at else None,
            "updated_at": doc.created_at.isoformat() if doc.created_at else None,
            "file_size": file_size,
        })

    return result


@router.delete("/creator/{knowledge_base_id}", status_code=status.HTTP_200_OK)
def creator_delete_knowledge_base(
    knowledge_base_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """创作者界面删除知识库。"""
    try:
        result = delete_knowledge_base(
            db,
            kb_id=knowledge_base_id,
            mode="physical",
            current_user=current_user,
        )
        return {
            "success": True,
            "message": "知识库已删除",
        }
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from None


@router.delete("/creator/{knowledge_base_id}/documents/{document_id}", status_code=status.HTTP_200_OK)
def creator_delete_document(
    knowledge_base_id: int,
    document_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """创作者界面删除知识库中的文档。"""
    from app.models.knowledge_base import KnowledgeBase
    from sqlalchemy import select

    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == knowledge_base_id))
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")
    if not _can_manage_kb(current_user, kb.owner_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权操作该知识库")

    success = delete_document(db, knowledge_base_id, document_id)
    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文档不存在")

    return {
        "success": True,
        "message": "文档已删除",
    }
