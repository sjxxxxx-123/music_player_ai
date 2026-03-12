#!/usr/bin/env python
"""
测试反馈自动重新生成功能

这个脚本演示了新的反馈 API 中 auto_regenerate 功能的工作原理。
"""

from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime


# 模拟新的 schema
class ConversationFeedbackRequest(BaseModel):
    """用户反馈请求"""
    conversation_id: str = Field(min_length=1)
    message_id: str = Field(min_length=1)
    rating: int = Field(ge=-1, le=1, description="评分：1代表赞，-1代表踩，0代表中立")
    correction: Optional[str] = Field(default=None, description="修正答案文本")
    notes: Optional[str] = Field(default=None, description="用户自由反馈")
    relevance_score: Optional[float] = Field(default=None, ge=0.0, le=1.0, description="相关度评分")
    auto_regenerate: bool = Field(default=False, description="当rating=-1时，是否自动重新生成答案")
    regenerate_timeout_seconds: Optional[int] = Field(
        default=None,
        ge=1,
        le=300,
        description="重新生成超时时间（秒），范围1-300"
    )


class ConversationFeedbackResponse(BaseModel):
    """用户反馈响应"""
    id: int
    conversation_id: str
    message_id: str
    rating: int
    correction: Optional[str] = None
    notes: Optional[str] = None
    relevance_score: Optional[float] = None
    created_at: datetime
    updated_at: datetime
    regenerated_answer: Optional[str] = Field(
        default=None,
        description="当auto_regenerate=true且rating=-1时，返回新生成的答案"
    )


# 测试用例
if __name__ == "__main__":
    print("=" * 70)
    print("反馈自动重新生成功能测试")
    print("=" * 70)
    
    # 创建一个点踩但不自动重新生成的请求
    print("\n1. 点踩但不自动重新生成:")
    feedback_dislike = ConversationFeedbackRequest(
        conversation_id="conv-001",
        message_id="msg-12345",
        rating=-1,
        notes="答案不准确",
        auto_regenerate=False
    )
    print(f"   请求: {feedback_dislike.model_dump_json(indent=2)}")
    print("   预期响应: regenerated_answer=null")
    
    # 创建一个点踩并自动重新生成的请求
    print("\n2. 点踩并自动重新生成:")
    feedback_regen = ConversationFeedbackRequest(
        conversation_id="conv-001",
        message_id="msg-12345",
        rating=-1,
        notes="答案不准确",
        auto_regenerate=True,
        regenerate_timeout_seconds=30
    )
    print(f"   请求: {feedback_regen.model_dump_json(indent=2)}")
    print("   预期响应: regenerated_answer 包含新生成的答案")
    
    # 创建一个点赞的请求
    print("\n3. 点赞:")
    feedback_like = ConversationFeedbackRequest(
        conversation_id="conv-001",
        message_id="msg-12345",
        rating=1,
        notes="回答很准确",
        relevance_score=0.95,
        auto_regenerate=False  # 点赞时不需要重新生成
    )
    print(f"   请求: {feedback_like.model_dump_json(indent=2)}")
    print("   预期响应: regenerated_answer=null")
    
    # 模拟响应
    print("\n" + "=" * 70)
    print("API 响应示例")
    print("=" * 70)
    
    response_regen = ConversationFeedbackResponse(
        id=1,
        conversation_id="conv-001",
        message_id="msg-12345",
        rating=-1,
        notes="答案不准确",
        created_at=datetime.now(),
        updated_at=datetime.now(),
        regenerated_answer="这是根据对话上下文重新生成的改进答案..."
    )
    
    print("\n点踩+自动重新生成的响应:")
    print(response_regen.model_dump_json(indent=2, exclude_none=False))
    
    print("\n" + "=" * 70)
    print("关键特性说明")
    print("=" * 70)
    print("""
1. auto_regenerate 参数:
   - 当 rating = -1 (点踩) 且 auto_regenerate = true 时触发
   - 系统会从对话历史中获取上下文
   - 调用 LLM 生成改进的答案
   - 将新答案返回到 regenerated_answer 字段

2. regenerate_timeout_seconds 参数:
   - 可选参数，范围 1-300 秒
   - 控制 LLM 生成的超时时间
   - 如果不指定，使用默认超时设置

3. regenerated_answer 字段:
   - 只有在 auto_regenerate=true 且有新答案时才会被填充
   - 其他情况下为 null
   - 包含完整的改进答案文本

4. 流程:
   - 前端检测到点踩事件
   - 调用 POST /api/v1/chat/feedback，传递 rating=-1, auto_regenerate=true
   - 后端保存反馈记录
   - 后端调用 LLM 根据对话上下文重新生成答案
   - 返回新答案给前端显示或替换原答案
    """)
    
    print("\n✅ 测试完成！")
