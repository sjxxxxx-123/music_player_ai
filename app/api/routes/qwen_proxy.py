from __future__ import annotations

import json
import time
from collections.abc import AsyncGenerator, Generator
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.security import decode_access_token
from app.models.user import User
from app.schemas.chat import ChatCompletionRequest
from app.schemas.llm_proxy import ChatCompletionProxyRequest
from app.services.auth_service import get_user_by_username
from app.services.chat import handle_chat_completion
from app.services.llm import LLMServiceError, qwen_async_client

router = APIRouter(prefix="/v1/chat", tags=["qwen-proxy"])
_optional_oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login", auto_error=False)


def _to_chunk_payload(*, completion_id: str, created: int, model: str, content: str | None, done: bool):
    return {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": ({"content": content} if content is not None else {}),
                "finish_reason": "stop" if done else None,
            }
        ],
    }


def _chunk_text(content: str, chunk_size: int) -> list[str]:
    if chunk_size <= 0:
        return [content]
    return [content[idx : idx + chunk_size] for idx in range(0, len(content), chunk_size)]


def _stream_chat_result(
    *,
    response_id: str,
    model: str,
    created: int,
    content: str,
    tool_calls: list[dict],
    route: str,
    conversation_id: str,
    conversation_kb_id: int | None,
    conversation_kb_ingested: bool | None,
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
        "conversation_id": conversation_id,
        "conversation_kb_id": conversation_kb_id,
        "conversation_kb_ingested": conversation_kb_ingested,
    }
    yield f"data: {json.dumps(final_chunk, ensure_ascii=False)}\\n\\n"
    yield "data: [DONE]\\n\\n"


def _resolve_optional_user(token: str | None, db: Session) -> User | None:
    if not token:
        return None
    try:
        payload = decode_access_token(token)
    except HTTPException:
        return None

    username = payload.get("sub")
    if not isinstance(username, str) or not username.strip():
        return None

    user = get_user_by_username(db, username)
    if user is None or not user.is_active:
        return None
    return user


async def _stream_sse(payload: ChatCompletionProxyRequest) -> AsyncGenerator[str, None]:
    try:
        stream = await qwen_async_client.get_streaming_response(
            messages=payload.messages,
            stream=True,
            model=payload.model,
            temperature=payload.temperature,
            max_tokens=payload.max_tokens,
            tools=payload.tools,
        )

        async for chunk in stream:
            choice = chunk.choices[0] if chunk.choices else None
            delta = choice.delta if choice else None
            text = delta.content if delta else ""

            if not text:
                continue

            for ch in text:
                data = _to_chunk_payload(
                    completion_id=chunk.id,
                    created=chunk.created,
                    model=chunk.model,
                    content=ch,
                    done=False,
                )
                yield f"data: {json.dumps(data, ensure_ascii=False)}\\n\\n"

        final_data = _to_chunk_payload(
            completion_id="chatcmpl-finished",
            created=int(time.time()),
            model=payload.model or "qwen-3.5-plus",
            content=None,
            done=True,
        )
        yield f"data: {json.dumps(final_data, ensure_ascii=False)}\\n\\n"
        yield "data: [DONE]\\n\\n"
    except LLMServiceError as exc:
        error_payload = {"error": {"message": exc.message, "type": "llm_service_error", "code": exc.status_code}}
        yield f"event: error\\ndata: {json.dumps(error_payload, ensure_ascii=False)}\\n\\n"
        yield "data: [DONE]\\n\\n"


@router.post("/completions")
async def proxy_chat_completions(
    payload: ChatCompletionProxyRequest,
    db: Session = Depends(get_db),
    token: str | None = Depends(_optional_oauth2_scheme),
):
    current_user = _resolve_optional_user(token, db)

    # 有登录态时，统一走会话服务以支持历史落库与多轮记忆。
    if current_user is not None:
        chat_payload = ChatCompletionRequest(
            model=payload.model or settings.chat.default_model,
            messages=payload.messages,
            stream=payload.stream,
            temperature=(payload.temperature if payload.temperature is not None else 0.2),
            conversation_id=payload.conversation_id,
            knowledge_base_id=payload.knowledge_base_id,
            knowledge_base_ids=payload.knowledge_base_ids,
            top_k=payload.top_k,
            score_threshold=payload.score_threshold,
            tools=payload.tools,
            tool_choice=payload.tool_choice,
            enable_semantic_correction=payload.enable_semantic_correction,
            enable_question_rewrite=payload.enable_question_rewrite,
            enable_llm_enhancement=payload.enable_llm_enhancement,
            enable_followup_guidance=payload.enable_followup_guidance,
            enable_conversation_kb=payload.enable_conversation_kb,
        )
        result = handle_chat_completion(db=db, payload=chat_payload, user_id=current_user.id)

        response_id = f"chatcmpl-{uuid4().hex}"
        created = int(time.time())
        model = chat_payload.model
        tool_calls = result.get("tool_calls", [])

        if payload.stream:
            stream_gen = _stream_chat_result(
                response_id=response_id,
                model=model,
                created=created,
                content=result["answer_markdown"],
                tool_calls=tool_calls,
                route=result["route"],
                conversation_id=result["conversation_id"],
                conversation_kb_id=result.get("conversation_kb_id"),
                conversation_kb_ingested=result.get("conversation_kb_ingested"),
            )
            return StreamingResponse(stream_gen, media_type="text/event-stream")

        return JSONResponse(
            content={
                "id": response_id,
                "object": "chat.completion",
                "created": created,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": result["answer_markdown"],
                            "tool_calls": tool_calls or None,
                        },
                        "finish_reason": "tool_calls" if tool_calls else "stop",
                    }
                ],
                "conversation_id": result["conversation_id"],
                "route": result["route"],
                "recognized_intent": result.get("recognized_intent"),
                "corrected_question": result.get("corrected_question"),
                "rewritten_query": result.get("rewritten_query"),
                "searched_knowledge_base_ids": result.get("searched_knowledge_base_ids", []),
                "citations": result.get("citations", []),
                "sources": result.get("sources", []),
                "top_similarity_score": result.get("top_similarity_score"),
                "conversation_kb_id": result.get("conversation_kb_id"),
                "conversation_kb_ingested": result.get("conversation_kb_ingested"),
            }
        )

    # 无登录态时，保持原代理能力（不落会话历史）。
    if payload.stream:
        return StreamingResponse(_stream_sse(payload), media_type="text/event-stream")

    try:
        completion = await qwen_async_client.get_streaming_response(
            messages=payload.messages,
            stream=False,
            model=payload.model,
            temperature=payload.temperature,
            max_tokens=payload.max_tokens,
            tools=payload.tools,
        )
        return JSONResponse(content=completion.model_dump())
    except LLMServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
