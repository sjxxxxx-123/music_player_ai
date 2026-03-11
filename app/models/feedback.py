from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, Float, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class ConversationFeedback(Base):
    """用户对对话轮次的反馈记录"""

    __tablename__ = "conversation_feedbacks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    message_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    
    # 评分：1代表点赞，-1代表点踩，0代表中立
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    
    # 可选的修正答案内容
    correction: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    
    # 用户自由文本反馈/备注
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    
    # 相关度评分（可选）：0到1之间
    relevance_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    
    # 创建和更新时间
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        index=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    def __repr__(self) -> str:
        return (
            f"<ConversationFeedback(id={self.id}, conversation_id={self.conversation_id}, "
            f"message_id={self.message_id}, rating={self.rating})>"
        )
