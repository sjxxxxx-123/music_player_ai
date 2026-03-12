from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.feedback import ConversationFeedback
from app.schemas.chat import ConversationFeedbackRequest, ConversationFeedbackResponse, ChatMessage
from app.services.chat.llm_gateway import llm_gateway
from app.services.chat.memory_store import build_conversation_store
from app.core.config import settings


# 构建对话存储
conversation_store = build_conversation_store(
    backend=settings.memory.backend,
    redis_url=settings.memory.redis_url,
    max_messages=settings.memory.max_messages,
    max_rounds=settings.chat.max_context_rounds,
    max_context_tokens=settings.chat.max_context_tokens,
)


def _scoped_conversation_id(user_id: int, conversation_id: str) -> str:
    """根据用户ID和对话ID生成作用域ID"""
    return f"{user_id}:{conversation_id}"


class FeedbackService:
    """用户反馈管理服务"""

    @staticmethod
    def _regenerate_answer(
        user_id: int,
        conversation_id: str,
        message_id: str,
        timeout_seconds: int | None = None,
    ) -> str | None:
        """
        根据对话上下文重新生成答案。

        Args:
            user_id: 用户ID
            conversation_id: 会话ID
            message_id: 消息ID（用于定位要重新生成的消息）
            timeout_seconds: 生成超时时间

        Returns:
            新生成的答案，或None表示生成失败
        """
        try:
            scoped_conv_id = _scoped_conversation_id(user_id, conversation_id)
            history = conversation_store.get_history(scoped_conv_id)

            if not history:
                return None

            # 构建消息列表（只取用户的最后一条消息和前面的上下文）
            messages: list[dict[str, str]] = []

            # 添加对话历史作为上下文（最多保留最后10轮）
            context_messages = history[-20:]  # 最多20条消息（10轮）
            for msg in context_messages:
                messages.append({"role": msg.role, "content": msg.content})

            # 确保最后一条是用户消息
            if not messages or messages[-1]["role"] != "user":
                # 如果没有用户消息，返回None
                return None

            # 调用LLM重新生成
            answer = llm_gateway.generate(
                messages=messages,
                temperature=0.2,
                timeout_seconds=timeout_seconds,
            )

            return answer if answer else None

        except Exception as e:
            # 日志记录错误但不阻止用户反馈流程
            print(f"重新生成答案失败: {e}")
            return None

    @staticmethod
    def submit_feedback(
        db: Session,
        user_id: int,
        payload: ConversationFeedbackRequest,
    ) -> ConversationFeedbackResponse:
        """
        提交用户对某次对话的反馈。

        Args:
            db: 数据库会话
            user_id: 用户ID
            payload: 反馈数据

        Returns:
            反馈响应对象
        """
        feedback = ConversationFeedback(
            conversation_id=payload.conversation_id,
            message_id=payload.message_id,
            user_id=user_id,
            rating=payload.rating,
            correction=payload.correction,
            notes=payload.notes,
            relevance_score=payload.relevance_score,
        )
        db.add(feedback)
        db.commit()
        db.refresh(feedback)

        # 如果点踩且要求自动重新生成，则调用LLM
        regenerated_answer = None
        if payload.rating == -1 and payload.auto_regenerate:
            regenerated_answer = FeedbackService._regenerate_answer(
                user_id=user_id,
                conversation_id=payload.conversation_id,
                message_id=payload.message_id,
                timeout_seconds=payload.regenerate_timeout_seconds,
            )

        return ConversationFeedbackResponse(
            id=feedback.id,
            conversation_id=feedback.conversation_id,
            message_id=feedback.message_id,
            rating=feedback.rating,
            correction=feedback.correction,
            notes=feedback.notes,
            relevance_score=feedback.relevance_score,
            created_at=feedback.created_at,
            updated_at=feedback.updated_at,
            regenerated_answer=regenerated_answer,
        )

    @staticmethod
    def get_conversation_feedback(
        db: Session,
        user_id: int,
        conversation_id: str,
    ) -> list[ConversationFeedbackResponse]:
        """
        获取某次对话的所有反馈。

        Args:
            db: 数据库会话
            user_id: 用户ID
            conversation_id: 会话ID

        Returns:
            反馈列表
        """
        feedbacks = db.query(ConversationFeedback).filter(
            ConversationFeedback.user_id == user_id,
            ConversationFeedback.conversation_id == conversation_id,
        ).all()

        return [
            ConversationFeedbackResponse(
                id=feedback.id,
                conversation_id=feedback.conversation_id,
                message_id=feedback.message_id,
                rating=feedback.rating,
                correction=feedback.correction,
                notes=feedback.notes,
                relevance_score=feedback.relevance_score,
                created_at=feedback.created_at,
                updated_at=feedback.updated_at,
                regenerated_answer=None,  # 获取反馈列表时不返回新生成的答案
            )
            for feedback in feedbacks
        ]

    @staticmethod
    def get_feedback_stats(
        db: Session,
        user_id: int,
        conversation_id: str,
    ) -> dict:
        """
        获取某次对话的反馈统计。

        Args:
            db: 数据库会话
            user_id: 用户ID
            conversation_id: 会话ID

        Returns:
            统计信息dict：包含赞数、踩数、中立数、平均相关度等
        """
        feedbacks = db.query(ConversationFeedback).filter(
            ConversationFeedback.user_id == user_id,
            ConversationFeedback.conversation_id == conversation_id,
        ).all()

        likes = sum(1 for f in feedbacks if f.rating == 1)
        dislikes = sum(1 for f in feedbacks if f.rating == -1)
        neutral = sum(1 for f in feedbacks if f.rating == 0)

        relevance_scores = [f.relevance_score for f in feedbacks if f.relevance_score is not None]
        avg_relevance = sum(relevance_scores) / len(relevance_scores) if relevance_scores else None

        corrections = sum(1 for f in feedbacks if f.correction is not None)

        return {
            "total_feedbacks": len(feedbacks),
            "likes": likes,
            "dislikes": dislikes,
            "neutral": neutral,
            "corrections": corrections,
            "average_relevance_score": avg_relevance,
        }


feedback_service = FeedbackService()
