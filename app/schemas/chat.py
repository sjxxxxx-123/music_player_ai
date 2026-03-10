from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1)
    name: str | None = None


class SourceItem(BaseModel):
    id: str
    score: float
    content: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class ChatCompletionRequest(BaseModel):
    model: str = "gpt-4o-mini"
    messages: list[ChatMessage] = Field(min_length=1)
    stream: bool = False
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)

    conversation_id: str | None = None
    knowledge_base_id: int | None = None
    dataset_ref: str | None = None
    top_k: int | None = Field(default=None, ge=1, le=20)
    score_threshold: float | None = Field(default=None, ge=0.0)
    max_rounds: int | None = Field(default=None, ge=1, le=100)
    image_ocr_text: str | None = None
    audio_asr_text: str | None = None


class ChatChoiceMessage(BaseModel):
    role: Literal["assistant"] = "assistant"
    content: str


class ChatCompletionChoice(BaseModel):
    index: int = 0
    message: ChatChoiceMessage
    finish_reason: Literal["stop"] = "stop"


class ChatCompletionResponse(BaseModel):
    id: str
    object: Literal["chat.completion"] = "chat.completion"
    created: int
    model: str
    choices: list[ChatCompletionChoice]

    conversation_id: str
    route: Literal["knowledge_query", "pandas_analyzer", "general_chat"]
    sources: list[SourceItem] = Field(default_factory=list)
    top_similarity_score: float | None = None


class ConversationTurn(BaseModel):
    turn_id: str
    user_message: str
    assistant_message: str
    route: str
    sources: list[SourceItem] = Field(default_factory=list)
    top_similarity_score: float | None = None
    created_at: int


class ConversationHistoryResponse(BaseModel):
    conversation_id: str
    max_rounds: int
    turns: list[ConversationTurn] = Field(default_factory=list)


class ConversationRollbackRequest(BaseModel):
    turn_id: str


class ConversationContextConfigRequest(BaseModel):
    max_rounds: int = Field(default=10, ge=1, le=100)


class QuickQuestionItem(BaseModel):
    id: str
    question: str


class QuickQuestionsResponse(BaseModel):
    items: list[QuickQuestionItem] = Field(default_factory=list)


class QuickAskRequest(BaseModel):
    question: str = Field(min_length=1)
    conversation_id: str | None = None
    knowledge_base_id: int | None = None
    stream: bool = False
