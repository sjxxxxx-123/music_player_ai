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
    query_text: str = Field(min_length=1, description="用于比较相似度的查询文本")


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
