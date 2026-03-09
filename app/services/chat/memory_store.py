from __future__ import annotations

from collections import defaultdict
from threading import Lock
from typing import Protocol

from app.schemas.chat import ChatMessage


class ConversationStore(Protocol):
    def get_history(self, conversation_id: str) -> list[ChatMessage]:
        ...

    def append_message(self, conversation_id: str, message: ChatMessage) -> None:
        ...


class InMemoryConversationStore:
    def __init__(self, max_messages: int = 50) -> None:
        self._max_messages = max_messages
        self._data: dict[str, list[ChatMessage]] = defaultdict(list)
        self._lock = Lock()

    def get_history(self, conversation_id: str) -> list[ChatMessage]:
        with self._lock:
            return list(self._data.get(conversation_id, []))

    def append_message(self, conversation_id: str, message: ChatMessage) -> None:
        with self._lock:
            rows = self._data[conversation_id]
            rows.append(message)
            if len(rows) > self._max_messages:
                self._data[conversation_id] = rows[-self._max_messages :]


class RedisConversationStore:
    """Redis-backed store placeholder, interface kept for future swap-in."""

    def __init__(self, redis_url: str, max_messages: int = 50) -> None:
        self.redis_url = redis_url
        self.max_messages = max_messages

    def get_history(self, conversation_id: str) -> list[ChatMessage]:
        raise NotImplementedError("RedisConversationStore is reserved for future implementation.")

    def append_message(self, conversation_id: str, message: ChatMessage) -> None:
        raise NotImplementedError("RedisConversationStore is reserved for future implementation.")


def build_conversation_store(
    backend: str,
    redis_url: str | None,
    max_messages: int,
) -> ConversationStore:
    if backend == "redis":
        if not redis_url:
            raise ValueError("memory.backend is redis but redis_url is empty.")
        return RedisConversationStore(redis_url=redis_url, max_messages=max_messages)
    return InMemoryConversationStore(max_messages=max_messages)
