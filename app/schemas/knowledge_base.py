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


class DocumentPreviewResponse(BaseModel):
    document_id: int
    knowledge_base_id: int
    title: str
    file_path: str
    preview_text: str | None = None
    preview_url: str


class DocumentRead(BaseModel):
    id: int
    knowledge_base_id: int
    title: str
    file_path: str
    file_size: int | None = None
    content_hash: str
    status: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class DocumentDeleteResponse(BaseModel):
    document_id: int
    success: bool
