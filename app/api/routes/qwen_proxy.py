from __future__ import annotations

import json
import time
from collections.abc import AsyncGenerator

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse

from app.schemas.llm_proxy import ChatCompletionProxyRequest
from app.services.llm import LLMServiceError, qwen_async_client

router = APIRouter(prefix="/v1/chat", tags=["qwen-proxy"])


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
async def proxy_chat_completions(payload: ChatCompletionProxyRequest):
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
