from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Float, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class ConversationMemoryTurn(Base):
    __tablename__ = "conversation_memory_turns"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    conversation_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    turn_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    user_message: Mapped[str] = mapped_column(Text(), nullable=False)
    assistant_message: Mapped[str] = mapped_column(Text(), nullable=False)
    route: Mapped[str] = mapped_column(String(64), nullable=False)
    sources_json: Mapped[str] = mapped_column(Text(), nullable=False, default="[]")
    top_similarity_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        index=True,
    )


class ConversationMemoryState(Base):
    __tablename__ = "conversation_memory_states"

    conversation_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    max_rounds: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
