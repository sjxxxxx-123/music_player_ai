from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ChatCompletionProxyRequest(BaseModel):
    model: str | None = None
    messages: list[dict[str, Any]] = Field(min_length=1)
    stream: bool = False
    temperature: float | None = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)
    tools: list[dict[str, Any]] | None = None
    tool_choice: str | dict[str, Any] | None = None

    conversation_id: str | None = None
    knowledge_base_id: int | None = Field(default=None, ge=1)
    knowledge_base_ids: list[int] | None = None
    top_k: int | None = Field(default=None, ge=1, le=20)
    score_threshold: float | None = Field(default=None, ge=0.0, le=1.0)

    enable_semantic_correction: bool = True
    enable_question_rewrite: bool = True
    enable_llm_enhancement: bool = True
    enable_followup_guidance: bool = True
    enable_conversation_kb: bool = False
