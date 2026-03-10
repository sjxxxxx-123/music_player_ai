from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class KnowledgeBaseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = None
    embedding_model_name: str | None = None
    chroma_collection_name: str | None = None


class KnowledgeBaseRead(BaseModel):
    id: int
    name: str
    description: str | None
    owner_id: int
    embedding_model_name: str
    chroma_collection_name: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class DocumentPreviewResponse(BaseModel):
    document_id: int
    knowledge_base_id: int
    title: str
    file_path: str
    preview_text: str | None = None
    preview_url: str
