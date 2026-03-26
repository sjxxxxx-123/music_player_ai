from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from threading import Lock
from time import time
from typing import Protocol
from uuid import uuid4

import redis
from sqlalchemy import delete, select
from sqlalchemy.exc import DataError

from app.core.database import SessionLocal
from app.models.conversation_memory import (
    ConversationMemoryState,
    ConversationMemoryTurn,
    ConversationRuntimeConfig,
)
from app.schemas.chat import ChatMessage, SourceItem


_SOURCES_STORAGE_MAX_BYTES = 60 * 1024
_SOURCES_STORAGE_MAX_ITEMS = 12
_SOURCES_STORAGE_MAX_METADATA_ITEMS = 16


def _truncate_text(value: str, max_chars: int) -> str:
    text = (value or "").strip()
    if len(text) <= max_chars:
        return text
    if max_chars <= 1:
        return text[:max_chars]
    return text[: max_chars - 1] + "…"


def _compact_source_for_storage(item: SourceItem, *, content_max_chars: int, include_metadata: bool) -> dict:
    payload: dict = {
        "id": item.id,
        "score": float(item.score),
        "source_location": item.source_location,
        "content": _truncate_text(item.content, content_max_chars),
    }

    if include_metadata:
        compact_meta: dict[str, str | int | float | bool | None] = {}
        for idx, (key, value) in enumerate(item.metadata.items()):
            if idx >= _SOURCES_STORAGE_MAX_METADATA_ITEMS:
                break
            key_text = str(key)[:64]
            if isinstance(value, (str, int, float, bool)) or value is None:
                normalized = value
            else:
                normalized = _truncate_text(str(value), 256)
            if isinstance(normalized, str):
                normalized = _truncate_text(normalized, 256)
            compact_meta[key_text] = normalized
        payload["metadata"] = compact_meta

    return payload


def _serialize_sources_for_storage(sources: list[SourceItem]) -> str:
    if not sources:
        return "[]"

    selected = sources[:_SOURCES_STORAGE_MAX_ITEMS]
    for content_limit, include_metadata in ((1200, True), (600, True), (300, False), (120, False)):
        packed = [
            _compact_source_for_storage(item, content_max_chars=content_limit, include_metadata=include_metadata)
            for item in selected
        ]
        encoded = json.dumps(packed, ensure_ascii=False, separators=(",", ":"))
        while len(encoded.encode("utf-8")) > _SOURCES_STORAGE_MAX_BYTES and len(packed) > 1:
            packed.pop()
            encoded = json.dumps(packed, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) <= _SOURCES_STORAGE_MAX_BYTES:
            return encoded

    return "[]"


@dataclass
class ConversationTurnRecord:
    turn_id: str
    user_message: ChatMessage
    assistant_message: ChatMessage
    route: str
    sources: list[SourceItem] = field(default_factory=list)
    top_similarity_score: float | None = None
    created_at: int = field(default_factory=lambda: int(time()))


@dataclass
class ConversationRuntimeConfigRecord:
    top_k: int | None = None
    score_threshold: float | None = None
    retrieval_timeout_seconds: int | None = None
    answer_generation_timeout_seconds: int | None = None
    max_answer_chars: int | None = None
    max_context_tokens: int | None = None


def _estimate_text_tokens(text: str) -> int:
    if not text:
        return 0

    cjk_count = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = max(0, len(text) - cjk_count)
    return cjk_count + max(1, (other + 3) // 4)


def _estimate_turn_tokens(turn: ConversationTurnRecord) -> int:
    return _estimate_text_tokens(turn.user_message.content) + _estimate_text_tokens(turn.assistant_message.content)


def _trim_turns_by_token_limit(
    turns: list[ConversationTurnRecord],
    max_context_tokens: int | None,
) -> list[ConversationTurnRecord]:
    if not max_context_tokens or max_context_tokens <= 0:
        return turns

    trimmed = list(turns)
    while len(trimmed) > 1 and sum(_estimate_turn_tokens(turn) for turn in trimmed) > max_context_tokens:
        trimmed.pop(0)
    return trimmed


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

    def update_runtime_config(self, conversation_id: str, config: ConversationRuntimeConfigRecord) -> None:
        ...

    def get_runtime_config(self, conversation_id: str) -> ConversationRuntimeConfigRecord:
        ...


class InMemoryConversationStore:
    def __init__(self, max_messages: int = 50, max_rounds: int = 10, max_context_tokens: int = 3000) -> None:
        self._max_messages = max_messages
        self._default_max_rounds = max_rounds
        self._default_max_context_tokens = max_context_tokens
        self._max_rounds: dict[str, int] = {}
        self._runtime_config: dict[str, ConversationRuntimeConfigRecord] = {}
        self._turns: dict[str, list[ConversationTurnRecord]] = defaultdict(list)
        self._lock = Lock()

    def _resolve_max_context_tokens(self, conversation_id: str) -> int:
        config = self._runtime_config.get(conversation_id)
        if config and config.max_context_tokens is not None:
            return max(1, int(config.max_context_tokens))
        return self._default_max_context_tokens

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

            self._turns[conversation_id] = _trim_turns_by_token_limit(
                self._turns[conversation_id],
                self._resolve_max_context_tokens(conversation_id),
            )

    def clear_conversation(self, conversation_id: str) -> None:
        with self._lock:
            self._turns.pop(conversation_id, None)
            self._max_rounds.pop(conversation_id, None)
            self._runtime_config.pop(conversation_id, None)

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

    def update_runtime_config(self, conversation_id: str, config: ConversationRuntimeConfigRecord) -> None:
        with self._lock:
            current = self._runtime_config.get(conversation_id, ConversationRuntimeConfigRecord())
            for field_name, value in config.__dict__.items():
                if value is not None:
                    setattr(current, field_name, value)
            self._runtime_config[conversation_id] = current
            if conversation_id in self._turns:
                self._turns[conversation_id] = _trim_turns_by_token_limit(
                    self._turns[conversation_id],
                    self._resolve_max_context_tokens(conversation_id),
                )

    def get_runtime_config(self, conversation_id: str) -> ConversationRuntimeConfigRecord:
        with self._lock:
            current = self._runtime_config.get(conversation_id)
            return ConversationRuntimeConfigRecord(**current.__dict__) if current else ConversationRuntimeConfigRecord()


class RedisConversationStore:
    def __init__(
        self,
        redis_url: str,
        max_messages: int = 50,
        max_rounds: int = 10,
        max_context_tokens: int = 3000,
    ) -> None:
        self._client = redis.Redis.from_url(redis_url, decode_responses=True)
        self.max_messages = max_messages
        self.default_max_rounds = max_rounds
        self.default_max_context_tokens = max_context_tokens

    def _turns_key(self, conversation_id: str) -> str:
        return f"conv:{conversation_id}:turns"

    def _max_rounds_key(self, conversation_id: str) -> str:
        return f"conv:{conversation_id}:max_rounds"

    def _config_key(self, conversation_id: str) -> str:
        return f"conv:{conversation_id}:runtime_config"

    def _dump_turn(self, record: ConversationTurnRecord) -> str:
        payload = {
            "turn_id": record.turn_id,
            "user_message": record.user_message.model_dump(),
            "assistant_message": record.assistant_message.model_dump(),
            "route": record.route,
            "sources": [item.model_dump() for item in record.sources],
            "top_similarity_score": record.top_similarity_score,
            "created_at": record.created_at,
        }
        return json.dumps(payload, ensure_ascii=False)

    def _load_turn(self, value: str) -> ConversationTurnRecord:
        payload = json.loads(value)
        return ConversationTurnRecord(
            turn_id=str(payload.get("turn_id") or uuid4().hex),
            user_message=ChatMessage.model_validate(payload.get("user_message") or {"role": "user", "content": ""}),
            assistant_message=ChatMessage.model_validate(
                payload.get("assistant_message") or {"role": "assistant", "content": ""}
            ),
            route=str(payload.get("route") or "general_chat"),
            sources=[SourceItem.model_validate(item) for item in payload.get("sources", [])],
            top_similarity_score=payload.get("top_similarity_score"),
            created_at=int(payload.get("created_at") or int(time())),
        )

    def _load_runtime_config(self, conversation_id: str) -> ConversationRuntimeConfigRecord:
        raw = self._client.get(self._config_key(conversation_id))
        if not raw:
            return ConversationRuntimeConfigRecord()
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return ConversationRuntimeConfigRecord()
        return ConversationRuntimeConfigRecord(**payload)

    def _dump_runtime_config(self, config: ConversationRuntimeConfigRecord) -> str:
        return json.dumps(config.__dict__, ensure_ascii=False)

    def _resolve_max_context_tokens(self, conversation_id: str) -> int:
        config = self._load_runtime_config(conversation_id)
        if config.max_context_tokens is not None:
            return max(1, int(config.max_context_tokens))
        return self.default_max_context_tokens

    def _trim_turns_by_token_limit(self, conversation_id: str) -> None:
        max_context_tokens = self._resolve_max_context_tokens(conversation_id)
        rows = self.get_turns(conversation_id)
        trimmed = _trim_turns_by_token_limit(rows, max_context_tokens)
        if len(trimmed) == len(rows):
            return
        key = self._turns_key(conversation_id)
        self._client.delete(key)
        if trimmed:
            self._client.rpush(key, *[self._dump_turn(item) for item in trimmed])

    def get_history(self, conversation_id: str) -> list[ChatMessage]:
        messages: list[ChatMessage] = []
        for turn in self.get_turns(conversation_id):
            messages.extend([turn.user_message, turn.assistant_message])
        return messages

    def get_turns(self, conversation_id: str) -> list[ConversationTurnRecord]:
        rows = self._client.lrange(self._turns_key(conversation_id), 0, -1)
        return [self._load_turn(item) for item in rows]

    def append_turn(
        self,
        conversation_id: str,
        user_message: ChatMessage,
        assistant_message: ChatMessage,
        route: str,
        sources: list[SourceItem],
        top_similarity_score: float | None,
    ) -> None:
        record = ConversationTurnRecord(
            turn_id=uuid4().hex,
            user_message=user_message,
            assistant_message=assistant_message,
            route=route,
            sources=sources,
            top_similarity_score=top_similarity_score,
        )
        turns_key = self._turns_key(conversation_id)
        self._client.rpush(turns_key, self._dump_turn(record))

        max_rounds = self.get_max_rounds(conversation_id)
        total = self._client.llen(turns_key)
        if total > max_rounds:
            self._client.ltrim(turns_key, total - max_rounds, -1)

        total = self._client.llen(turns_key)
        if total * 2 > self.max_messages:
            keep = max(1, self.max_messages // 2)
            self._client.ltrim(turns_key, max(0, total - keep), -1)

        self._trim_turns_by_token_limit(conversation_id)

    def clear_conversation(self, conversation_id: str) -> None:
        self._client.delete(
            self._turns_key(conversation_id),
            self._max_rounds_key(conversation_id),
            self._config_key(conversation_id),
        )

    def rollback_to_turn(self, conversation_id: str, turn_id: str) -> bool:
        rows = self._client.lrange(self._turns_key(conversation_id), 0, -1)
        for idx, raw in enumerate(rows):
            if self._load_turn(raw).turn_id == turn_id:
                self._client.ltrim(self._turns_key(conversation_id), 0, idx)
                return True
        return False

    def set_max_rounds(self, conversation_id: str, max_rounds: int) -> None:
        value = max(1, int(max_rounds))
        self._client.set(self._max_rounds_key(conversation_id), value)

        turns_key = self._turns_key(conversation_id)
        total = self._client.llen(turns_key)
        if total > value:
            self._client.ltrim(turns_key, total - value, -1)

    def update_runtime_config(self, conversation_id: str, config: ConversationRuntimeConfigRecord) -> None:
        current = self._load_runtime_config(conversation_id)
        for field_name, value in config.__dict__.items():
            if value is not None:
                setattr(current, field_name, value)
        self._client.set(self._config_key(conversation_id), self._dump_runtime_config(current))
        self._trim_turns_by_token_limit(conversation_id)

    def get_runtime_config(self, conversation_id: str) -> ConversationRuntimeConfigRecord:
        return self._load_runtime_config(conversation_id)

    def get_max_rounds(self, conversation_id: str) -> int:
        value = self._client.get(self._max_rounds_key(conversation_id))
        if value is None:
            return self.default_max_rounds
        try:
            return max(1, int(value))
        except ValueError:
            return self.default_max_rounds


class SQLConversationStore:
    def __init__(self, max_messages: int = 50, max_rounds: int = 10, max_context_tokens: int = 3000) -> None:
        self.max_messages = max_messages
        self.default_max_rounds = max_rounds
        self.default_max_context_tokens = max_context_tokens

    def _load_sources(self, value: str) -> list[SourceItem]:
        try:
            payload = json.loads(value)
        except json.JSONDecodeError:
            return []
        if not isinstance(payload, list):
            return []
        return [SourceItem.model_validate(item) for item in payload]

    def get_history(self, conversation_id: str) -> list[ChatMessage]:
        messages: list[ChatMessage] = []
        for turn in self.get_turns(conversation_id):
            messages.extend([turn.user_message, turn.assistant_message])
        return messages

    def get_turns(self, conversation_id: str) -> list[ConversationTurnRecord]:
        with SessionLocal() as db:
            rows = list(
                db.scalars(
                    select(ConversationMemoryTurn)
                    .where(ConversationMemoryTurn.conversation_id == conversation_id)
                    .order_by(ConversationMemoryTurn.created_at.asc(), ConversationMemoryTurn.id.asc())
                ).all()
            )

        return [
            ConversationTurnRecord(
                turn_id=item.turn_id,
                user_message=ChatMessage(role="user", content=item.user_message),
                assistant_message=ChatMessage(role="assistant", content=item.assistant_message),
                route=item.route,
                sources=self._load_sources(item.sources_json),
                top_similarity_score=item.top_similarity_score,
                created_at=int(item.created_at.timestamp()),
            )
            for item in rows
        ]

    def _get_runtime_config_row(self, db, conversation_id: str) -> ConversationRuntimeConfig | None:
        return db.get(ConversationRuntimeConfig, conversation_id)

    def _resolve_max_context_tokens(self, db, conversation_id: str) -> int:
        row = self._get_runtime_config_row(db, conversation_id)
        if row is not None and row.max_context_tokens is not None:
            return max(1, int(row.max_context_tokens))
        return self.default_max_context_tokens

    def _enforce_limits(self, db, conversation_id: str, max_rounds: int) -> None:
        rows = list(
            db.scalars(
                select(ConversationMemoryTurn)
                .where(ConversationMemoryTurn.conversation_id == conversation_id)
                .order_by(ConversationMemoryTurn.created_at.asc(), ConversationMemoryTurn.id.asc())
            ).all()
        )
        limit = max_rounds
        if len(rows) * 2 > self.max_messages:
            limit = min(limit, max(1, self.max_messages // 2))
        if len(rows) <= limit:
            max_context_tokens = self._resolve_max_context_tokens(db, conversation_id)
            trimmed_rows = list(rows)
        else:
            trimmed_rows = rows[len(rows) - limit :]

        max_context_tokens = self._resolve_max_context_tokens(db, conversation_id)
        while len(trimmed_rows) > 1 and sum(
            _estimate_text_tokens(item.user_message) + _estimate_text_tokens(item.assistant_message)
            for item in trimmed_rows
        ) > max_context_tokens:
            trimmed_rows.pop(0)

        keep_ids = {item.id for item in trimmed_rows}
        delete_ids = [item.id for item in rows if item.id not in keep_ids]
        if delete_ids:
            db.execute(delete(ConversationMemoryTurn).where(ConversationMemoryTurn.id.in_(delete_ids)))

    def append_turn(
        self,
        conversation_id: str,
        user_message: ChatMessage,
        assistant_message: ChatMessage,
        route: str,
        sources: list[SourceItem],
        top_similarity_score: float | None,
    ) -> None:
        sources_json = _serialize_sources_for_storage(sources)
        with SessionLocal() as db:
            turn_id = uuid4().hex
            record = ConversationMemoryTurn(
                conversation_id=conversation_id,
                turn_id=turn_id,
                user_message=user_message.content,
                assistant_message=assistant_message.content,
                route=route,
                sources_json=sources_json,
                top_similarity_score=top_similarity_score,
            )
            db.add(record)
            try:
                db.flush()
            except DataError:
                db.rollback()
                db.add(
                    ConversationMemoryTurn(
                        conversation_id=conversation_id,
                        turn_id=turn_id,
                        user_message=user_message.content,
                        assistant_message=assistant_message.content,
                        route=route,
                        sources_json="[]",
                        top_similarity_score=top_similarity_score,
                    )
                )
                db.flush()
            self._enforce_limits(db, conversation_id, self.get_max_rounds(conversation_id))
            db.commit()

    def clear_conversation(self, conversation_id: str) -> None:
        with SessionLocal() as db:
            db.execute(delete(ConversationMemoryTurn).where(ConversationMemoryTurn.conversation_id == conversation_id))
            db.execute(delete(ConversationMemoryState).where(ConversationMemoryState.conversation_id == conversation_id))
            db.execute(delete(ConversationRuntimeConfig).where(ConversationRuntimeConfig.conversation_id == conversation_id))
            db.commit()

    def rollback_to_turn(self, conversation_id: str, turn_id: str) -> bool:
        with SessionLocal() as db:
            rows = list(
                db.scalars(
                    select(ConversationMemoryTurn)
                    .where(ConversationMemoryTurn.conversation_id == conversation_id)
                    .order_by(ConversationMemoryTurn.created_at.asc(), ConversationMemoryTurn.id.asc())
                ).all()
            )
            rollback_index = None
            for idx, item in enumerate(rows):
                if item.turn_id == turn_id:
                    rollback_index = idx
                    break
            if rollback_index is None:
                return False
            delete_ids = [item.id for item in rows[rollback_index + 1 :]]
            if delete_ids:
                db.execute(delete(ConversationMemoryTurn).where(ConversationMemoryTurn.id.in_(delete_ids)))
                db.commit()
            return True

    def set_max_rounds(self, conversation_id: str, max_rounds: int) -> None:
        value = max(1, int(max_rounds))
        with SessionLocal() as db:
            state = db.get(ConversationMemoryState, conversation_id)
            if state is None:
                db.add(ConversationMemoryState(conversation_id=conversation_id, max_rounds=value))
            else:
                state.max_rounds = value
            self._enforce_limits(db, conversation_id, value)
            db.commit()

    def get_max_rounds(self, conversation_id: str) -> int:
        with SessionLocal() as db:
            state = db.get(ConversationMemoryState, conversation_id)
            if state is None:
                return self.default_max_rounds
            return max(1, int(state.max_rounds))

    def update_runtime_config(self, conversation_id: str, config: ConversationRuntimeConfigRecord) -> None:
        with SessionLocal() as db:
            row = self._get_runtime_config_row(db, conversation_id)
            if row is None:
                row = ConversationRuntimeConfig(conversation_id=conversation_id)
                db.add(row)
            for field_name, value in config.__dict__.items():
                if value is not None:
                    setattr(row, field_name, value)
            self._enforce_limits(db, conversation_id, self.get_max_rounds(conversation_id))
            db.commit()

    def get_runtime_config(self, conversation_id: str) -> ConversationRuntimeConfigRecord:
        with SessionLocal() as db:
            row = self._get_runtime_config_row(db, conversation_id)
            if row is None:
                return ConversationRuntimeConfigRecord()
            return ConversationRuntimeConfigRecord(
                top_k=row.top_k,
                score_threshold=row.score_threshold,
                retrieval_timeout_seconds=row.retrieval_timeout_seconds,
                answer_generation_timeout_seconds=row.answer_generation_timeout_seconds,
                max_answer_chars=row.max_answer_chars,
                max_context_tokens=row.max_context_tokens,
            )


def build_conversation_store(
    backend: str,
    redis_url: str | None,
    max_messages: int,
    max_rounds: int,
    max_context_tokens: int,
) -> ConversationStore:
    if backend == "redis":
        if not redis_url:
            raise ValueError("memory.backend is redis but redis_url is empty.")
        return RedisConversationStore(
            redis_url=redis_url,
            max_messages=max_messages,
            max_rounds=max_rounds,
            max_context_tokens=max_context_tokens,
        )
    if backend in {"sql", "mysql"}:
        return SQLConversationStore(
            max_messages=max_messages,
            max_rounds=max_rounds,
            max_context_tokens=max_context_tokens,
        )
    return InMemoryConversationStore(
        max_messages=max_messages,
        max_rounds=max_rounds,
        max_context_tokens=max_context_tokens,
    )
