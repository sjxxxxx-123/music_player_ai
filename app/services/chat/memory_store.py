from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from threading import Lock
from time import time
from typing import Protocol
from uuid import uuid4

from app.schemas.chat import ChatMessage, SourceItem


@dataclass
class ConversationTurnRecord:
    turn_id: str
    user_message: ChatMessage
    assistant_message: ChatMessage
    route: str
    sources: list[SourceItem] = field(default_factory=list)
    top_similarity_score: float | None = None
    created_at: int = field(default_factory=lambda: int(time()))


class ConversationStore(Protocol):
    def get_history(self, conversation_id: str) -> list[ChatMessage]:
        ...

    def get_turns(self, conversation_id: str) -> list[ConversationTurnRecord]:
        ...

    def append_turn(
        self,
        conversation_id: str,
        user_message: ChatMessage,
        assistant_message: ChatMessage,
        route: str,
        sources: list[SourceItem],
        top_similarity_score: float | None,
    ) -> None:
        ...

    def clear_conversation(self, conversation_id: str) -> None:
        ...

    def rollback_to_turn(self, conversation_id: str, turn_id: str) -> bool:
        ...

    def set_max_rounds(self, conversation_id: str, max_rounds: int) -> None:
        ...

    def get_max_rounds(self, conversation_id: str) -> int:
        ...


class InMemoryConversationStore:
    def __init__(self, max_messages: int = 50, max_rounds: int = 10) -> None:
        self._max_messages = max_messages
        self._default_max_rounds = max_rounds
        self._max_rounds: dict[str, int] = {}
        self._turns: dict[str, list[ConversationTurnRecord]] = defaultdict(list)
        self._lock = Lock()

    def get_history(self, conversation_id: str) -> list[ChatMessage]:
        messages: list[ChatMessage] = []
        with self._lock:
            for turn in self._turns.get(conversation_id, []):
                messages.extend([turn.user_message, turn.assistant_message])
        return messages

    def get_turns(self, conversation_id: str) -> list[ConversationTurnRecord]:
        with self._lock:
            return list(self._turns.get(conversation_id, []))

    def append_turn(
        self,
        conversation_id: str,
        user_message: ChatMessage,
        assistant_message: ChatMessage,
        route: str,
        sources: list[SourceItem],
        top_similarity_score: float | None,
    ) -> None:
        with self._lock:
            rows = self._turns[conversation_id]
            rows.append(
                ConversationTurnRecord(
                    turn_id=uuid4().hex,
                    user_message=user_message,
                    assistant_message=assistant_message,
                    route=route,
                    sources=sources,
                    top_similarity_score=top_similarity_score,
                )
            )

            max_rounds = self._max_rounds.get(conversation_id, self._default_max_rounds)
            if len(rows) > max_rounds:
                self._turns[conversation_id] = rows[-max_rounds:]

            # Secondary protection for abnormal message growth.
            if len(self._turns[conversation_id]) * 2 > self._max_messages:
                keep = max(1, self._max_messages // 2)
                self._turns[conversation_id] = self._turns[conversation_id][-keep:]

    def clear_conversation(self, conversation_id: str) -> None:
        with self._lock:
            self._turns.pop(conversation_id, None)

    def rollback_to_turn(self, conversation_id: str, turn_id: str) -> bool:
        with self._lock:
            rows = self._turns.get(conversation_id, [])
            for idx, turn in enumerate(rows):
                if turn.turn_id == turn_id:
                    self._turns[conversation_id] = rows[: idx + 1]
                    return True
        return False

    def set_max_rounds(self, conversation_id: str, max_rounds: int) -> None:
        with self._lock:
            self._max_rounds[conversation_id] = max(1, max_rounds)
            rows = self._turns.get(conversation_id, [])
            if len(rows) > self._max_rounds[conversation_id]:
                self._turns[conversation_id] = rows[-self._max_rounds[conversation_id] :]

    def get_max_rounds(self, conversation_id: str) -> int:
        with self._lock:
            return self._max_rounds.get(conversation_id, self._default_max_rounds)


class RedisConversationStore:
    """Redis-backed store placeholder, interface kept for future swap-in."""

    def __init__(self, redis_url: str, max_messages: int = 50) -> None:
        self.redis_url = redis_url
        self.max_messages = max_messages

    def get_history(self, conversation_id: str) -> list[ChatMessage]:
        raise NotImplementedError("RedisConversationStore is reserved for future implementation.")

    def get_turns(self, conversation_id: str) -> list[ConversationTurnRecord]:
        raise NotImplementedError("RedisConversationStore is reserved for future implementation.")

    def append_turn(
        self,
        conversation_id: str,
        user_message: ChatMessage,
        assistant_message: ChatMessage,
        route: str,
        sources: list[SourceItem],
        top_similarity_score: float | None,
    ) -> None:
        raise NotImplementedError("RedisConversationStore is reserved for future implementation.")

    def clear_conversation(self, conversation_id: str) -> None:
        raise NotImplementedError("RedisConversationStore is reserved for future implementation.")

    def rollback_to_turn(self, conversation_id: str, turn_id: str) -> bool:
        raise NotImplementedError("RedisConversationStore is reserved for future implementation.")

    def set_max_rounds(self, conversation_id: str, max_rounds: int) -> None:
        raise NotImplementedError("RedisConversationStore is reserved for future implementation.")

    def get_max_rounds(self, conversation_id: str) -> int:
        raise NotImplementedError("RedisConversationStore is reserved for future implementation.")


def build_conversation_store(
    backend: str,
    redis_url: str | None,
    max_messages: int,
    max_rounds: int,
) -> ConversationStore:
    if backend == "redis":
        if not redis_url:
            raise ValueError("memory.backend is redis but redis_url is empty.")
        return RedisConversationStore(redis_url=redis_url, max_messages=max_messages)
    return InMemoryConversationStore(max_messages=max_messages, max_rounds=max_rounds)
