from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class KnowledgeBaseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = None
    department: str | None = Field(default=None, max_length=120)
    owner_name: str | None = Field(default=None, max_length=80)
    embedding_model_name: str | None = None
    chroma_collection_name: str | None = None


class KnowledgeBaseRead(BaseModel):
    id: int
    name: str
    description: str | None
    owner_id: int
    owner_name: str
    department: str | None
    status: Literal["active", "archived", "deleted"]
    retrieval_enabled: bool = True
    is_pinned: bool = False
    scope: str | None = None
    embedding_model_name: str
    chroma_collection_name: str
    document_count: int = 0
    vector_count: int | None = None
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


class KnowledgeBaseListQuery(BaseModel):
    name: str | None = None
    department: str | None = None
    status: Literal["active", "archived", "deleted"] | None = None
    created_after: datetime | None = None
    created_before: datetime | None = None
    include_deleted: bool = False


class KnowledgeBaseUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None
    department: str | None = Field(default=None, max_length=120)
    owner_name: str | None = Field(default=None, max_length=80)
    embedding_model_name: str | None = None
    status: Literal["active", "archived"] | None = None
    retrieval_enabled: bool | None = None
    is_pinned: bool | None = None


class KnowledgeBaseDeleteResponse(BaseModel):
    knowledge_base_id: int
    mode: Literal["logical", "physical"]
    success: bool
    message: str


class KnowledgeBaseCloneRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = None
    department: str | None = Field(default=None, max_length=120)
    owner_name: str | None = Field(default=None, max_length=80)
    embedding_model_name: str | None = None
    include_documents: bool = True
    include_vectors: bool = True


class DocumentChunkPreview(BaseModel):
    chunk_id: str
    chunk_index: int
    char_count: int
    content: str


class ChunkSimilarityRead(BaseModel):
    knowledge_base_id: int
    document_id: int
    chunk_id: str
    similarity_score: float | None = None
    matched_chunk_id: str | None = None
    matched_document_id: int | None = None
    matched_content: str | None = None


class ChunkSimilarityQueryRequest(BaseModel):
    query_text: str | None = Field(default=None, description="已弃用：历史上用于比较相似度的查询文本")
    top_k: int = Field(default=5, ge=1, le=50, description="检索候选数量（排除自身后返回最相似项）")


class DocumentPreviewResponse(BaseModel):
    document_id: int
    knowledge_base_id: int
    title: str
    file_path: str
    chunk_count: int = 0
    preview_text: str | None = None
    original_text: str | None = None
    original_text_truncated: bool = False
    chunk_preview_truncated: bool = False
    chunks: list[DocumentChunkPreview] = Field(default_factory=list)
    preview_url: str
    download_url: str | None = None


class DocumentRead(BaseModel):
    id: int
    knowledge_base_id: int
    title: str
    file_path: str
    file_size: int | None = None
    chunk_count: int = 0
    content_hash: str
    status: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class DocumentTextUpdateRequest(BaseModel):
    text: str = Field(min_length=1, description="更新后的文档文本内容")
    title: str | None = Field(default=None, min_length=1, max_length=255, description="可选：更新文档标题")
    chunk_size: int | None = Field(default=None, ge=100, le=10000, description="可选：文本分块大小")
    chunk_overlap: int | None = Field(default=None, ge=0, le=2000, description="可选：文本分块重叠大小")


class DocumentDeleteResponse(BaseModel):
    document_id: int
    success: bool


class VectorJobRead(BaseModel):
    job_id: str
    job_type: str
    status: Literal["pending", "running", "success", "failed"]
    progress: int = Field(default=0, ge=0, le=100)
    message: str
    error: str | None = None
    requested_by: int
    payload: dict = Field(default_factory=dict)
    result: dict = Field(default_factory=dict)
    created_at: str
    updated_at: str
    finished_at: str | None = None


class VectorReindexRequest(BaseModel):
    knowledge_base_id: int
    document_id: int | None = None


class VectorOptimizationRequest(BaseModel):
    knowledge_base_id: int
    document_id: int | None = None
    normalize_vectors: bool = Field(default=True, description="是否执行向量 L2 归一化")
    dedupe_mode: Literal["exact", "semantic", "both", "off"] = Field(
        default="both",
        description="去重模式：exact=精确文本去重，semantic=语义去重，both=两者都做，off=仅归一化",
    )
    similarity_threshold: float = Field(default=0.92, ge=0.5, le=0.999, description="语义去重相似度阈值")
    max_scan: int = Field(default=20000, ge=100, le=200000, description="本次最多扫描的向量块数量")
    sample_group_limit: int = Field(default=20, ge=1, le=100, description="预览返回的重复组样例数量")


class VectorOptimizationGroupSample(BaseModel):
    keep_chunk_id: str
    keep_document_id: int | None = None
    keep_quality_score: float
    delete_chunk_ids: list[str] = Field(default_factory=list)
    reason: Literal["exact", "semantic"]
    average_similarity: float | None = None
    sample_text: str | None = None


class VectorOptimizationPreviewRead(BaseModel):
    knowledge_base_id: int
    document_id: int | None = None
    normalize_vectors: bool
    dedupe_mode: Literal["exact", "semantic", "both", "off"]
    similarity_threshold: float
    scanned_chunks: int
    truncated: bool
    estimated_total_chunks: int
    estimated_duplicate_chunks: int
    estimated_delete_chunks: int
    estimated_keep_chunks: int
    estimated_normalized_chunks: int
    sample_groups: list[VectorOptimizationGroupSample] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class VectorOptimizationResultRead(BaseModel):
    knowledge_base_id: int
    document_id: int | None = None
    normalize_vectors: bool
    dedupe_mode: Literal["exact", "semantic", "both", "off"]
    similarity_threshold: float
    scanned_chunks: int
    truncated: bool
    before_chunks: int
    after_chunks: int
    deleted_chunks: int
    normalized_chunks: int
    kept_chunks: int
    warnings: list[str] = Field(default_factory=list)
    sample_groups: list[VectorOptimizationGroupSample] = Field(default_factory=list)


class AsyncUploadAccepted(BaseModel):
    accepted: bool = True
    mode: Literal["async"] = "async"
    job: VectorJobRead


class PinnedKBSyncResponse(BaseModel):
    knowledge_base_id: int
    knowledge_base_name: str
    config_path: str
    index_mode: Literal["all", "vector", "keyword"]
    extracted_rows: int
    cleaned_rows: int
    chunk_count: int
    vector_chunks: int
    keyword_chunks: int
    cleaning_logs: list[str] = Field(default_factory=list)
    chunk_strategy: str
    chunk_size: int
    chunk_overlap: int
    indexed_at: str


class PinnedSourcesSyncResponse(BaseModel):
    knowledge_base_id: int
    knowledge_base_name: str
    added_count: int
    updated_count: int
    deleted_count: int
    added_files: list[str]
    updated_files: list[str]
    deleted_files: list[str]
    synced_at: str


class SourcesYamlUpdateRequest(BaseModel):
    content: str = Field(description="sources.yaml 的完整内容")


class SourcesYamlUpdateResponse(BaseModel):
    success: bool
    message: str
    backup_path: str | None = None
    file_path: str
    content_length: int
    saved_at: str
