from __future__ import annotations

import json
import time
from collections.abc import Generator
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi import HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.config import settings
from app.core.database import get_db
from app.models.user import User
from app.models.user import UserRole
from app.schemas.asr import ASRTranscribeResponse
from app.schemas.chat import (
    ChatChoiceMessage,
    ChatCompletionChoice,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ConversationContextConfigResponse,
    ConversationContextConfigRequest,
    ConversationHistoryResponse,
    ConversationRollbackRequest,
    QuickAskRequest,
    QuickQuestionsResponse,
    DialogueRulesResponse,
    DialogueRulesUpdateRequest,
    RefusalConfigResponse,
    SensitiveWordsResponse,
    SensitiveWordsUpdateRequest,
    ConversationFeedbackRequest,
    ConversationFeedbackResponse,
)
from app.services.chat import (
    clear_conversation_context,
    get_conversation_config,
    get_conversation_history,
    get_quick_questions,
    handle_chat_completion,
    feedback_service,
    rollback_conversation_context,
    update_conversation_config,
)
from app.services.chat.dialogue_rules import dialogue_rule_engine
from app.services.asr import ASRServiceError, transcribe_audio

router = APIRouter(prefix="/chat", tags=["chat"])


def _chunk_text(content: str, chunk_size: int) -> list[str]:
    if chunk_size <= 0:
        return [content]
    return [content[idx : idx + chunk_size] for idx in range(0, len(content), chunk_size)]


def _stream_openai_chunks(
    response_id: str,
    model: str,
    created: int,
    content: str,
    route: str,
    conversation_id: str,
    sources: list[dict],
    recognized_intent: str | None,
    rewritten_query: str | None,
    corrected_question: str | None,
    searched_knowledge_base_ids: list[int],
    citations: list[dict],
    tool_calls: list[dict],
) -> Generator[str, None, None]:
    first_chunk = {
        "id": response_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
    }
    yield f"data: {json.dumps(first_chunk, ensure_ascii=False)}\\n\\n"

    for piece in _chunk_text(content, settings.chat.sse_chunk_size):
        chunk = {
            "id": response_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}],
        }
        yield f"data: {json.dumps(chunk, ensure_ascii=False)}\\n\\n"

    final_chunk = {
        "id": response_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": ({"tool_calls": tool_calls} if tool_calls else {}),
                "finish_reason": "tool_calls" if tool_calls else "stop",
            }
        ],
        "route": route,
        "recognized_intent": recognized_intent,
        "conversation_id": conversation_id,
        "rewritten_query": rewritten_query,
        "corrected_question": corrected_question,
        "searched_knowledge_base_ids": searched_knowledge_base_ids,
        "citations": citations,
        "sources": sources,
    }
    yield f"data: {json.dumps(final_chunk, ensure_ascii=False)}\\n\\n"
    yield "data: [DONE]\\n\\n"


@router.post("/completions", response_model=ChatCompletionResponse)
def chat_completions(
    payload: ChatCompletionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = handle_chat_completion(db=db, payload=payload, user_id=current_user.id)

    response_id = f"chatcmpl-{uuid4().hex}"
    created = int(time.time())
    model = payload.model or settings.chat.default_model

    if payload.stream:
        stream_gen = _stream_openai_chunks(
            response_id=response_id,
            model=model,
            created=created,
            content=result["answer_markdown"],
            route=result["route"],
            conversation_id=result["conversation_id"],
            sources=result["sources"],
            recognized_intent=result.get("recognized_intent"),
            rewritten_query=result.get("rewritten_query"),
            corrected_question=result.get("corrected_question"),
            searched_knowledge_base_ids=result.get("searched_knowledge_base_ids", []),
            citations=result.get("citations", []),
            tool_calls=result.get("tool_calls", []),
        )
        return StreamingResponse(stream_gen, media_type="text/event-stream")

    finish_reason = "tool_calls" if result.get("tool_calls") else "stop"
    return ChatCompletionResponse(
        id=response_id,
        created=created,
        model=model,
        choices=[
            ChatCompletionChoice(
                message=ChatChoiceMessage(
                    content=result["answer_markdown"],
                    tool_calls=result.get("tool_calls") or None,
                ),
                finish_reason=finish_reason,
            )
        ],
        conversation_id=result["conversation_id"],
        route=result["route"],
        recognized_intent=result.get("recognized_intent"),
        corrected_question=result.get("corrected_question"),
        rewritten_query=result.get("rewritten_query"),
        searched_knowledge_base_ids=result.get("searched_knowledge_base_ids", []),
        citations=result.get("citations", []),
        sources=result["sources"],
        top_similarity_score=result.get("top_similarity_score"),
    )


@router.get("/conversations/{conversation_id}/history", response_model=ConversationHistoryResponse)
def chat_history(
    conversation_id: str,
    current_user: User = Depends(get_current_user),
) -> ConversationHistoryResponse:
    return get_conversation_history(user_id=current_user.id, conversation_id=conversation_id)


@router.post("/conversations/{conversation_id}/clear")
def clear_history(
    conversation_id: str,
    current_user: User = Depends(get_current_user),
) -> dict[str, str]:
    return clear_conversation_context(user_id=current_user.id, conversation_id=conversation_id)


@router.post("/conversations/{conversation_id}/rollback")
def rollback_history(
    conversation_id: str,
    payload: ConversationRollbackRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, str]:
    ok = rollback_conversation_context(
        user_id=current_user.id,
        conversation_id=conversation_id,
        turn_id=payload.turn_id,
    )
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Target turn_id not found in this conversation.",
        )
    return {"message": "Conversation rolled back successfully."}


@router.get("/conversations/{conversation_id}/settings", response_model=ConversationContextConfigResponse)
def get_context_settings(
    conversation_id: str,
    current_user: User = Depends(get_current_user),
) -> ConversationContextConfigResponse:
    return get_conversation_config(user_id=current_user.id, conversation_id=conversation_id)


@router.post("/conversations/{conversation_id}/settings")
def update_context_settings(
    conversation_id: str,
    payload: ConversationContextConfigRequest,
    current_user: User = Depends(get_current_user),
) -> ConversationContextConfigResponse:
    return update_conversation_config(
        user_id=current_user.id,
        conversation_id=conversation_id,
        payload=payload,
    )


@router.get("/quick-questions", response_model=QuickQuestionsResponse)
def quick_questions(
    current_user: User = Depends(get_current_user),
) -> QuickQuestionsResponse:
    _ = current_user
    return QuickQuestionsResponse(items=get_quick_questions())


@router.get("/moderation/sensitive-words", response_model=SensitiveWordsResponse)
def get_sensitive_words(
    current_admin: User = Depends(require_roles([UserRole.admin])),
) -> SensitiveWordsResponse:
    _ = current_admin
    return SensitiveWordsResponse(words=dialogue_rule_engine.get_sensitive_words())


@router.put("/moderation/sensitive-words", response_model=SensitiveWordsResponse)
def update_sensitive_words(
    payload: SensitiveWordsUpdateRequest,
    current_admin: User = Depends(require_roles([UserRole.admin])),
) -> SensitiveWordsResponse:
    _ = current_admin
    words = dialogue_rule_engine.update_sensitive_words(payload.words)
    return SensitiveWordsResponse(words=words)


@router.get("/rules/keyword", response_model=DialogueRulesResponse)
def get_keyword_rules(
    current_admin: User = Depends(require_roles([UserRole.admin])),
) -> DialogueRulesResponse:
    _ = current_admin
    payload = dialogue_rule_engine.get_keyword_rules_payload()
    return DialogueRulesResponse(**payload)


@router.put("/rules/keyword", response_model=DialogueRulesResponse)
def update_keyword_rules(
    payload: DialogueRulesUpdateRequest,
    current_admin: User = Depends(require_roles([UserRole.admin])),
) -> DialogueRulesResponse:
    _ = current_admin
    updated = dialogue_rule_engine.update_keyword_rules_payload(payload.model_dump())
    return DialogueRulesResponse(**updated)


@router.get("/rules/refusal", response_model=RefusalConfigResponse)
def get_refusal_config(
    current_admin: User = Depends(require_roles([UserRole.admin])),
) -> RefusalConfigResponse:
    _ = current_admin
    return RefusalConfigResponse(**dialogue_rule_engine.get_refusal_config())


@router.put("/rules/refusal", response_model=RefusalConfigResponse)
def update_refusal_config(
    payload: RefusalConfigResponse,
    current_admin: User = Depends(require_roles([UserRole.admin])),
) -> RefusalConfigResponse:
    _ = current_admin
    try:
        updated = dialogue_rule_engine.update_refusal_config(payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    return RefusalConfigResponse(**updated)


@router.post("/quick-ask", response_model=ChatCompletionResponse)
def quick_ask(
    payload: QuickAskRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ChatCompletionResponse:
    completion = handle_chat_completion(
        db=db,
        user_id=current_user.id,
        payload=ChatCompletionRequest(
            messages=[{"role": "user", "content": payload.question}],
            stream=payload.stream,
            conversation_id=payload.conversation_id,
            knowledge_base_id=payload.knowledge_base_id,
            knowledge_base_ids=payload.knowledge_base_ids,
            retrieval_filter=payload.retrieval_filter,
            top_k=payload.top_k,
            score_threshold=payload.score_threshold,
            enable_semantic_correction=payload.enable_semantic_correction,
            enable_question_rewrite=payload.enable_question_rewrite,
            enable_llm_enhancement=payload.enable_llm_enhancement,
            enable_followup_guidance=payload.enable_followup_guidance,
        ),
    )

    response_id = f"chatcmpl-{uuid4().hex}"
    created = int(time.time())
    return ChatCompletionResponse(
        id=response_id,
        created=created,
        model=settings.chat.default_model,
        choices=[
            ChatCompletionChoice(
                message=ChatChoiceMessage(
                    content=completion["answer_markdown"],
                    tool_calls=completion.get("tool_calls") or None,
                ),
                finish_reason=("tool_calls" if completion.get("tool_calls") else "stop"),
            )
        ],
        conversation_id=completion["conversation_id"],
        route=completion["route"],
        recognized_intent=completion.get("recognized_intent"),
        corrected_question=completion.get("corrected_question"),
        rewritten_query=completion.get("rewritten_query"),
        searched_knowledge_base_ids=completion.get("searched_knowledge_base_ids", []),
        citations=completion.get("citations", []),
        sources=completion["sources"],
        top_similarity_score=completion.get("top_similarity_score"),
    )


@router.post("/asr/transcribe", response_model=ASRTranscribeResponse)
async def asr_transcribe(
    file: UploadFile = File(...),
    language: str | None = Form(default=None),
    current_user: User = Depends(get_current_user),
) -> ASRTranscribeResponse:
    _ = current_user
    file_bytes = await file.read()

    try:
        payload = await transcribe_audio(
            filename=file.filename or "audio.wav",
            file_bytes=file_bytes,
            content_type=file.content_type,
            language=language,
        )
        return ASRTranscribeResponse(**payload)
    except ASRServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.post("/feedback", response_model=ConversationFeedbackResponse)
def submit_feedback(
    payload: ConversationFeedbackRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConversationFeedbackResponse:
    """
    提交用户对对话轮次的反馈。

    - **conversation_id**: 会话ID
    - **message_id**: 消息ID
    - **rating**: 评分（1=赞，-1=踩，0=中立）
    - **correction**: 可选的修正答案
    - **notes**: 可选的用户备注
    - **relevance_score**: 可选的相关度评分（0-1）
    """
    return feedback_service.submit_feedback(
        db=db,
        user_id=current_user.id,
        payload=payload,
    )


@router.get("/conversations/{conversation_id}/feedback", response_model=list[ConversationFeedbackResponse])
def get_conversation_feedback(
    conversation_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ConversationFeedbackResponse]:
    """获取某次对话的所有反馈记录。"""
    return feedback_service.get_conversation_feedback(
        db=db,
        user_id=current_user.id,
        conversation_id=conversation_id,
    )


@router.get("/conversations/{conversation_id}/feedback/stats")
def get_feedback_stats(
    conversation_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """获取某次对话的反馈统计信息。"""
    return feedback_service.get_feedback_stats(
        db=db,
        user_id=current_user.id,
        conversation_id=conversation_id,
    )


# ---------------------------------------------------------------------------
# 聊天记录查询（仅管理员）
# ---------------------------------------------------------------------------


@router.get("/logs", dependencies=[Depends(require_roles(UserRole.admin))])
def list_chat_logs(
    user_id: int | None = None,
    knowledge_base_id: int | None = None,
    keyword: str | None = None,
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
) -> list[dict]:
    """查询聊天记录（仅管理员可访问）。

    支持按用户、知识库、关键词筛选，支持分页。
    """
    from datetime import datetime

    from sqlalchemy import select, or_
    from app.models.chat_log import ChatLog

    stmt = select(ChatLog)
    if user_id is not None:
        stmt = stmt.where(ChatLog.user_id == user_id)
    if knowledge_base_id is not None:
        stmt = stmt.where(ChatLog.knowledge_base_id == knowledge_base_id)
    if keyword:
        kw = f"%{keyword}%"
        stmt = stmt.where(or_(ChatLog.question.ilike(kw), ChatLog.answer.ilike(kw)))

    stmt = stmt.order_by(ChatLog.created_at.desc()).offset(offset).limit(min(limit, 200))
    rows = list(db.scalars(stmt).all())

    return [
        {
            "id": row.id,
            "user_id": row.user_id,
            "knowledge_base_id": row.knowledge_base_id,
            "question": row.question,
            "answer": row.answer,
            "created_at": row.created_at.isoformat() if isinstance(row.created_at, datetime) else str(row.created_at),
        }
        for row in rows
    ]