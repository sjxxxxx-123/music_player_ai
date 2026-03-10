from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str = Field(min_length=1)
    name: str | None = None


class SourceItem(BaseModel):
    id: str
    score: float
    source_location: str | None = None
    content: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class CitationItem(BaseModel):
    source_index: int
    source_id: str
    label: str
    document_id: int | None = None
    preview_url: str | None = None
    knowledge_base_name: str | None = None


class RetrievalFilter(BaseModel):
    document_types: list[str] | None = Field(
        default=None,
        description="按文档类型过滤，如 ['pdf', 'md', 'txt']",
    )
    uploaded_after: datetime | None = Field(
        default=None,
        description="仅检索该时间(含)之后上传的文档，ISO8601 时间",
    )
    uploaded_before: datetime | None = Field(
        default=None,
        description="仅检索该时间(含)之前上传的文档，ISO8601 时间",
    )


class ChatCompletionRequest(BaseModel):
    model: str = "gpt-4o-mini"
    messages: list[ChatMessage] = Field(min_length=1)
    stream: bool = False
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)

    conversation_id: str | None = None
    knowledge_base_id: int | None = Field(
        default=None,
        description="单知识库检索（兼容参数）",
    )
    knowledge_base_ids: list[int] | None = Field(
        default=None,
        description="多知识库检索ID列表；留空时默认检索当前用户全部可见知识库",
    )
    dataset_ref: str | None = None
    top_k: int | None = Field(default=None, ge=1, le=20, description="检索召回条数上限")
    score_threshold: float | None = Field(
        default=None,
        ge=0.0,
        description="相似度阈值；低于该值的候选会被过滤",
    )
    retrieval_filter: RetrievalFilter | None = Field(
        default=None,
        description="按文档类型/上传时间过滤检索结果",
    )
    enable_semantic_correction: bool = Field(
        default=True,
        description="是否启用语义纠错（如错别字修正）",
    )
    enable_question_rewrite: bool = Field(
        default=True,
        description="是否启用问题重写（提升检索召回）",
    )
    enable_llm_enhancement: bool = Field(
        default=True,
        description="是否启用 LLM 增强答案生成（关闭时走规则拼接）",
    )
    enable_followup_guidance: bool = Field(
        default=True,
        description="是否在答案末尾附加追问引导问题",
    )
    tools: list[dict[str, Any]] | None = Field(
        default=None,
        description="OpenAI tool definitions",
    )
    tool_choice: str | dict[str, Any] | None = Field(
        default=None,
        description="OpenAI tool_choice",
    )
    max_rounds: int | None = Field(default=None, ge=1, le=100)
    image_ocr_text: str | None = None
    audio_asr_text: str | None = None


class ChatChoiceMessage(BaseModel):
    role: Literal["assistant"] = "assistant"
    content: str | None = None
    tool_calls: list[dict[str, Any]] | None = None


class ChatCompletionChoice(BaseModel):
    index: int = 0
    message: ChatChoiceMessage
    finish_reason: Literal["stop", "tool_calls"] = "stop"


class ChatCompletionResponse(BaseModel):
    id: str
    object: Literal["chat.completion"] = "chat.completion"
    created: int
    model: str
    choices: list[ChatCompletionChoice]

    conversation_id: str
    route: Literal[
        "knowledge_query",
        "tool_use",
        "pandas_analyzer",
        "general_chat",
        "knowledge_base_management",
        "system_help",
        "rule_match",
        "refusal_reply",
    ]
    recognized_intent: str | None = Field(default=None, description="意图识别结果")
    corrected_question: str | None = Field(default=None, description="语义纠错后的问题")
    rewritten_query: str | None = Field(default=None, description="问题重写后的检索查询")
    searched_knowledge_base_ids: list[int] = Field(
        default_factory=list,
        description="本次实际参与检索的知识库ID列表",
    )
    citations: list[CitationItem] = Field(default_factory=list)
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
    knowledge_base_ids: list[int] | None = None
    retrieval_filter: RetrievalFilter | None = None
    top_k: int | None = Field(default=None, ge=1, le=20)
    score_threshold: float | None = Field(default=None, ge=0.0)
    enable_semantic_correction: bool = True
    enable_question_rewrite: bool = True
    enable_llm_enhancement: bool = True
    enable_followup_guidance: bool = True
    stream: bool = False


class SensitiveWordsResponse(BaseModel):
    words: list[str] = Field(default_factory=list)


class SensitiveWordsUpdateRequest(BaseModel):
    words: list[str] = Field(default_factory=list)


class DialogueKeywordRule(BaseModel):
    id: str
    keywords: list[str] = Field(default_factory=list)
    response: str
    priority: int = 0
    enabled: bool = True
    match: Literal["any", "all"] = "any"


class DialogueRulesResponse(BaseModel):
    rules: list[DialogueKeywordRule] = Field(default_factory=list)


class DialogueRulesUpdateRequest(BaseModel):
    rules: list[DialogueKeywordRule] = Field(default_factory=list)


class RefusalConfigResponse(BaseModel):
    enabled: bool
    keywords: list[str] = Field(default_factory=list)
    message: str
