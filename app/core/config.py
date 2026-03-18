from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, ValidationError

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config" / "config.yaml"
_ENV_VAR_PATTERN = re.compile(r"^\$\{([A-Z0-9_]+)\}$")

load_dotenv(BASE_DIR / ".env")


class AppSettings(BaseModel):
    name: str = "AI Knowledge Base Platform"
    version: str = "0.1.0"
    external_prefix_aliases: list[str] = Field(default_factory=list)


class DatabaseSettings(BaseModel):
    url: str = "sqlite:///./app.db"


class SecuritySettings(BaseModel):
    jwt_secret_key: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 120


class EmbeddingModelItem(BaseModel):
    name: str
    path: str
    dimension: int | None = Field(default=None, ge=1)
    description: str | None = None
    backend: str = "local"
    remote_model: str | None = None
    enabled: bool = True


class ModelSettings(BaseModel):
    model_root_path: str
    default_embedding_model: str
    embedding_models: list[EmbeddingModelItem] = Field(default_factory=list)

    model_config = ConfigDict(protected_namespaces=())


class VectorDBSettings(BaseModel):
    chroma_persist_path: str


class ChatSettings(BaseModel):
    default_model: str = "qwen-3.5-plus"
    routing_model: str = "qwen-turbo"
    tool_call_model: str = "qwen-turbo"
    pandas_generation_model: str = "qwen-max"
    tools_registry_file: str = "./data/tools/tools.yaml"
    retrieval_top_k: int = Field(default=20, ge=1, le=20)
    score_threshold: float = Field(default=0.0, ge=0.0)
    retrieval_timeout_seconds: int = Field(default=120, ge=1, le=120)
    answer_generation_timeout_seconds: int = Field(default=300, ge=1, le=300)
    max_answer_chars: int = Field(default=5000, ge=100, le=5000)
    sse_chunk_size: int = Field(default=40, ge=1)
    max_context_rounds: int = Field(default=100, ge=1, le=100)
    max_context_tokens: int = Field(default=50000, ge=128, le=50000)
    quick_questions: list[str] = Field(
        default_factory=lambda: [
            "知识库中有多少份文档？",
            "请概述当前知识库的核心主题。",
            "葡萄的主要品种有哪些？",
        ]
    )


class DialogueSettings(BaseModel):
    kb_fallback_message: str = "未在知识库中找到相关答案，请换个问题试试。"
    sensitive_words_enabled: bool = True
    sensitive_words_replacement: str = "*"
    sensitive_words_file: str = "./data/rules/sensitive_words.txt"
    keyword_rules_enabled: bool = True
    keyword_rules_file: str = "./data/rules/dialogue_rules.json"
    refusal_enabled: bool = True
    refusal_config_file: str = "./data/rules/refusal_config.json"
    refusal_keywords: list[str] = Field(
        default_factory=lambda: [
            "政治敏感",
            "仇恨",
            "暴力",
            "色情",
            "恶意攻击",
            "辱骂",
            "外挂",
            "刷单",
        ]
    )
    refusal_message: str = "该问题不在可回答范围内，请咨询平台业务相关内容。"


class MemorySettings(BaseModel):
    backend: str = "memory"
    redis_url: str | None = None
    max_messages: int = Field(default=80, ge=10)


class PandasAnalyzerSettings(BaseModel):
    dataset_root_path: str = "./data/datasets"
    execution_timeout_seconds: int = Field(default=12, ge=1, le=120)


class ASRSettings(BaseModel):
    model: str = "whisper-1"
    max_audio_size_mb: int = Field(default=20, ge=1, le=200)


class UploadSettings(BaseModel):
    max_file_size_mb: int = Field(default=20, ge=1)
    allowed_extensions: list[str] = Field(
        default_factory=lambda: [
            "pdf", "doc", "docx", "csv", "xlsx", "xslx", "txt", "md",
            "mid", "midi", "musicxml", "mxl", "xml", "abc",
        ]
    )


class TextSplitSettings(BaseModel):
    default_chunk_size: int = Field(default=500, ge=100, le=10000)
    default_chunk_overlap: int = Field(default=50, ge=0, le=2000)


class CORSSettings(BaseModel):
    allow_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    allow_methods: list[str] = Field(default_factory=lambda: ["*"])
    allow_headers: list[str] = Field(default_factory=lambda: ["*"])


class Settings(BaseModel):
    app: AppSettings
    database: DatabaseSettings
    security: SecuritySettings
    models: ModelSettings
    vector_db: VectorDBSettings
    chat: ChatSettings = Field(default_factory=ChatSettings)
    dialogue: DialogueSettings = Field(default_factory=DialogueSettings)
    memory: MemorySettings = Field(default_factory=MemorySettings)
    pandas_analyzer: PandasAnalyzerSettings = Field(default_factory=PandasAnalyzerSettings)
    asr: ASRSettings = Field(default_factory=ASRSettings)
    upload: UploadSettings
    text_split: TextSplitSettings = Field(default_factory=TextSplitSettings)
    cors: CORSSettings


def _resolve_env_placeholders(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _resolve_env_placeholders(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_env_placeholders(item) for item in value]
    if isinstance(value, str):
        match = _ENV_VAR_PATTERN.match(value)
        if not match:
            return value
        env_key = match.group(1)
        env_value = os.getenv(env_key)
        if env_value is None:
            raise ValueError(f"Environment variable '{env_key}' is required by config.")
        return env_value
    return value


def load_settings(config_path: Path | None = None) -> Settings:
    path = config_path or DEFAULT_CONFIG_PATH
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")

    with path.open("r", encoding="utf-8") as file:
        raw_data = yaml.safe_load(file) or {}

    resolved_data = _resolve_env_placeholders(raw_data)

    try:
        return Settings.model_validate(resolved_data)
    except ValidationError as exc:
        raise ValueError(f"Invalid configuration: {exc}") from exc


settings = load_settings()


def reload_settings_inplace(config_path: Path | None = None) -> Settings:
    """Reload config file and update the global settings object in-place."""
    updated = load_settings(config_path=config_path)
    settings.__dict__.clear()
    settings.__dict__.update(updated.__dict__)
    return settings
