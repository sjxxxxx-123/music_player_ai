from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class EmbeddingModelItem(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    path: str = Field(min_length=1)
    dimension: int | None = Field(default=None, ge=1)
    description: str | None = None
    backend: str = Field(default="local", min_length=1)
    remote_model: str | None = None
    enabled: bool = True

    model_config = ConfigDict(protected_namespaces=())


class EmbeddingModelPatch(BaseModel):
    path: str | None = None
    dimension: int | None = Field(default=None, ge=1)
    description: str | None = None
    backend: str | None = None
    remote_model: str | None = None
    enabled: bool | None = None

    model_config = ConfigDict(protected_namespaces=())


class EmbeddingDefaultUpdate(BaseModel):
    name: str = Field(min_length=1)

    model_config = ConfigDict(protected_namespaces=())


class TextSplitSettingsRead(BaseModel):
    default_chunk_size: int
    default_chunk_overlap: int

    model_config = ConfigDict(protected_namespaces=())


class TextSplitSettingsPatch(BaseModel):
    default_chunk_size: int | None = Field(default=None, ge=100, le=10000)
    default_chunk_overlap: int | None = Field(default=None, ge=0, le=2000)

    model_config = ConfigDict(protected_namespaces=())


class RequestTimeoutSettingsRead(BaseModel):
    retrieval_timeout_seconds: int
    answer_generation_timeout_seconds: int

    model_config = ConfigDict(protected_namespaces=())


class RequestTimeoutSettingsPatch(BaseModel):
    retrieval_timeout_seconds: int | None = Field(default=None, ge=1, le=120)
    answer_generation_timeout_seconds: int | None = Field(default=None, ge=1, le=300)

    model_config = ConfigDict(protected_namespaces=())


class SystemSettingsRead(BaseModel):
    model_root_path: str
    default_embedding_model: str
    text_split: TextSplitSettingsRead
    upload_max_file_size_mb: int
    chroma_persist_path: str
    request_timeout: RequestTimeoutSettingsRead

    model_config = ConfigDict(protected_namespaces=())


class SystemSettingsPatch(BaseModel):
    model_root_path: str | None = None
    default_embedding_model: str | None = None
    text_split: TextSplitSettingsPatch | None = None
    upload_max_file_size_mb: int | None = Field(default=None, ge=1)
    chroma_persist_path: str | None = None
    request_timeout: RequestTimeoutSettingsPatch | None = None

    model_config = ConfigDict(protected_namespaces=())
