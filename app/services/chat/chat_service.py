from __future__ import annotations

from uuid import uuid4

from app.core.config import settings
from app.schemas.chat import ChatCompletionRequest, ChatMessage
from app.services.chat.langgraph_agent import chat_graph
from app.services.chat.memory_store import build_conversation_store

conversation_store = build_conversation_store(
    backend=settings.memory.backend,
    redis_url=settings.memory.redis_url,
    max_messages=settings.memory.max_messages,
)


def handle_chat_completion(db, payload: ChatCompletionRequest, user_id: int) -> dict:
    conversation_id = payload.conversation_id or uuid4().hex
    scoped_conversation_id = f"{user_id}:{conversation_id}"
    history = conversation_store.get_history(scoped_conversation_id)

    latest_user = None
    for message in reversed(payload.messages):
        if message.role == "user":
            latest_user = message
            break

    if latest_user is None:
        latest_user = payload.messages[-1]

    state = {
        "model": payload.model,
        "temperature": payload.temperature,
        "db": db,
        "user_question": latest_user.content,
        "history": history,
        "knowledge_base_id": payload.knowledge_base_id,
        "dataset_ref": payload.dataset_ref,
        "top_k": payload.top_k or settings.chat.retrieval_top_k,
        "score_threshold": (
            payload.score_threshold
            if payload.score_threshold is not None
            else settings.chat.score_threshold
        ),
        "intent": "general_chat",
        "rewritten_query": latest_user.content,
        "sources": [],
        "answer_markdown": "",
    }

    result = chat_graph.invoke(state)

    conversation_store.append_message(scoped_conversation_id, ChatMessage(role="user", content=latest_user.content))
    conversation_store.append_message(
        scoped_conversation_id,
        ChatMessage(role="assistant", content=result["answer_markdown"]),
    )

    return {
        "conversation_id": conversation_id,
        "route": result["intent"],
        "answer_markdown": result["answer_markdown"],
        "sources": [item.model_dump() for item in result["sources"]],
    }
