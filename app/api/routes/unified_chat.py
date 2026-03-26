from __future__ import annotations

import json
import time
from collections.abc import Generator
from uuid import uuid4

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.database import get_db
from app.models.user import User
from app.schemas.chat import (
    ChatChoiceMessage,
    ChatCompletionChoice,
    ChatCompletionRequest,
    ChatCompletionResponse,
)
from app.services.chat import handle_chat_completion

router = APIRouter(prefix="/chat", tags=["chat-unified"])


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
    tool_calls: list[dict],
    conversation_kb_id: int | None,
    conversation_kb_ingested: bool | None,
    latest_turn_id: str | None,
    rollback_available: bool,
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
                "delta": {"tool_calls": tool_calls} if tool_calls else {},
                "finish_reason": "tool_calls" if tool_calls else "stop",
            }
        ],
        "route": route,
        "conversation_id": conversation_id,
        "sources": sources,
        "conversation_kb_id": conversation_kb_id,
        "conversation_kb_ingested": conversation_kb_ingested,
        "latest_turn_id": latest_turn_id,
        "rollback_available": rollback_available,
    }
    yield f"data: {json.dumps(final_chunk, ensure_ascii=False)}\\n\\n"
    yield "data: [DONE]\\n\\n"


@router.post("/completions", response_model=ChatCompletionResponse)
def unified_chat_completions(
    payload: ChatCompletionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = handle_chat_completion(db=db, payload=payload, user_id=current_user.id)

    response_id = f"chatcmpl-{uuid4().hex}"
    created = int(time.time())
    model = payload.model or settings.chat.default_model
    tool_calls = result.get("tool_calls", [])

    if payload.stream:
        stream_gen = _stream_openai_chunks(
            response_id=response_id,
            model=model,
            created=created,
            content=result["answer_markdown"],
            route=result["route"],
            conversation_id=result["conversation_id"],
            sources=result["sources"],
            tool_calls=tool_calls,
            conversation_kb_id=result.get("conversation_kb_id"),
            conversation_kb_ingested=result.get("conversation_kb_ingested"),
            latest_turn_id=result.get("latest_turn_id"),
            rollback_available=result.get("rollback_available", False),
        )
        return StreamingResponse(stream_gen, media_type="text/event-stream")

    return ChatCompletionResponse(
        id=response_id,
        created=created,
        model=model,
        choices=[
            ChatCompletionChoice(
                message=ChatChoiceMessage(content=result["answer_markdown"], tool_calls=tool_calls or None),
                finish_reason="tool_calls" if tool_calls else "stop",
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
        conversation_kb_id=result.get("conversation_kb_id"),
        conversation_kb_ingested=result.get("conversation_kb_ingested"),
        latest_turn_id=result.get("latest_turn_id"),
        rollback_available=result.get("rollback_available", False),
    )
