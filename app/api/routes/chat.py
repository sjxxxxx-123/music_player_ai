from __future__ import annotations

import json
import time
from collections.abc import Generator
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi import HTTPException, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.database import get_db
from app.models.user import User
from app.schemas.asr import ASRTranscribeResponse
from app.schemas.chat import (
    ChatChoiceMessage,
    ChatCompletionChoice,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ConversationContextConfigRequest,
    ConversationHistoryResponse,
    ConversationRollbackRequest,
    QuickAskRequest,
    QuickQuestionsResponse,
)
from app.services.chat import (
    clear_conversation_context,
    get_conversation_history,
    get_quick_questions,
    handle_chat_completion,
    rollback_conversation_context,
    set_conversation_max_rounds,
)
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
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        "route": route,
        "conversation_id": conversation_id,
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
        )
        return StreamingResponse(stream_gen, media_type="text/event-stream")

    return ChatCompletionResponse(
        id=response_id,
        created=created,
        model=model,
        choices=[
            ChatCompletionChoice(
                message=ChatChoiceMessage(content=result["answer_markdown"]),
            )
        ],
        conversation_id=result["conversation_id"],
        route=result["route"],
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


@router.post("/conversations/{conversation_id}/settings")
def update_context_settings(
    conversation_id: str,
    payload: ConversationContextConfigRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, int]:
    value = set_conversation_max_rounds(
        user_id=current_user.id,
        conversation_id=conversation_id,
        max_rounds=payload.max_rounds,
    )
    return {"max_rounds": value}


@router.get("/quick-questions", response_model=QuickQuestionsResponse)
def quick_questions(
    current_user: User = Depends(get_current_user),
) -> QuickQuestionsResponse:
    _ = current_user
    return QuickQuestionsResponse(items=get_quick_questions())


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
                message=ChatChoiceMessage(content=completion["answer_markdown"]),
            )
        ],
        conversation_id=completion["conversation_id"],
        route=completion["route"],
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
