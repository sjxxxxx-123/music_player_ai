# 反馈自动重新生成功能实现指南

## 功能概述

当用户对 AI 的回答不满意（点踩），系统可以自动调用大模型基于对话上下文重新生成一个改进的答案。这通过 **反馈 API** 中的新参数 `auto_regenerate` 来实现。

## 架构设计

### 核心流程

```
前端 (检测点踩事件)
    ↓
调用 POST /api/v1/chat/feedback { rating: -1, auto_regenerate: true }
    ↓
后端 FeedbackService.submit_feedback()
    ├─ 保存反馈记录到数据库
    ├─ 检查 rating=-1 且 auto_regenerate=true
    └─ 调用 _regenerate_answer()
        ├─ 从 ConversationStore 获取对话历史
        ├─ 构建消息列表 (包含最后N轮对话)
        ├─ 调用 llm_gateway.generate()
        └─ 返回新生成的答案
    ↓
返回 ConversationFeedbackResponse { regenerated_answer: "..." }
    ↓
前端显示新答案
```

## API 改动说明

### 请求体新增字段

| 字段 | 类型 | 默认值 | 描述 |
|------|------|--------|------|
| `auto_regenerate` | bool | false | 当 rating=-1 时，是否自动重新生成答案 |
| `regenerate_timeout_seconds` | int\|null | null | 重新生成的超时时间，范围 1-300 秒 |

### 响应体新增字段

| 字段 | 类型 | 描述 |
|------|------|------|
| `regenerated_answer` | str\|null | 新生成的答案（仅当 auto_regenerate=true 时返回） |

## 使用示例

### 场景 1: 点踩并自动重新生成

**请求:**
```bash
curl -X POST "http://127.0.0.1:8000/api/v1/chat/feedback" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "conversation_id": "conv-abc123",
    "message_id": "msg-xyz789",
    "rating": -1,
    "notes": "答案质量不好，请重新生成",
    "auto_regenerate": true,
    "regenerate_timeout_seconds": 30
  }'
```

**响应 (200 OK):**
```json
{
  "id": 42,
  "conversation_id": "conv-abc123",
  "message_id": "msg-xyz789",
  "rating": -1,
  "correction": null,
  "notes": "答案质量不好，请重新生成",
  "relevance_score": null,
  "created_at": "2026-03-11T10:30:45.123Z",
  "updated_at": "2026-03-11T10:30:45.123Z",
  "regenerated_answer": "基于之前的对话上下文，这是一个改进的答案..."
}
```

### 场景 2: 点踩但不自动重新生成

**请求:**
```bash
curl -X POST "http://127.0.0.1:8000/api/v1/chat/feedback" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "conversation_id": "conv-abc123",
    "message_id": "msg-xyz789",
    "rating": -1,
    "correction": "这才是正确答案...",
    "auto_regenerate": false
  }'
```

**响应:**
```json
{
  "id": 43,
  "conversation_id": "conv-abc123",
  "message_id": "msg-xyz789",
  "rating": -1,
  "correction": "这才是正确答案...",
  "notes": null,
  "relevance_score": null,
  "created_at": "2026-03-11T10:31:00.000Z",
  "updated_at": "2026-03-11T10:31:00.000Z",
  "regenerated_answer": null
}
```

### 场景 3: 点赞不需要重新生成

**请求:**
```bash
curl -X POST "http://127.0.0.1:8000/api/v1/chat/feedback" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "conversation_id": "conv-abc123",
    "message_id": "msg-xyz789",
    "rating": 1,
    "notes": "很好！",
    "relevance_score": 0.95
  }'
```

**响应:**
```json
{
  "id": 44,
  "conversation_id": "conv-abc123",
  "message_id": "msg-xyz789",
  "rating": 1,
  "correction": null,
  "notes": "很好！",
  "relevance_score": 0.95,
  "created_at": "2026-03-11T10:32:00.000Z",
  "updated_at": "2026-03-11T10:32:00.000Z",
  "regenerated_answer": null
}
```

## 前端集成建议

### React/Vue 示例伪代码

```javascript
// 当用户点击"踩"按钮时
async function handleDislike(messageId, conversationId) {
  try {
    const response = await fetch('/api/v1/chat/feedback', {
      method: 'POST',
      headers: {
        'Authorization': `Bearer ${token}`,
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({
        conversation_id: conversationId,
        message_id: messageId,
        rating: -1,
        auto_regenerate: true,
        regenerate_timeout_seconds: 30,
        notes: '请改进答案'
      })
    });

    const result = await response.json();

    if (result.regenerated_answer) {
      // 显示新生成的答案，或与原答案进行对比
      showRegeneratedAnswer(result.regenerated_answer);
      // 或使用悬浮窗显示新答案
      displayComparisonView(originalAnswer, result.regenerated_answer);
    } else {
      showMessage('无法生成新答案，请稍后重试');
    }
  } catch (error) {
    showError('提交反馈失败: ' + error.message);
  }
}
```

## 实现细节

### 1. Schema 修改 (`app/schemas/chat.py`)

```python
class ConversationFeedbackRequest(BaseModel):
    # ... 已有字段 ...
    auto_regenerate: bool = Field(default=False, ...)
    regenerate_timeout_seconds: int | None = Field(default=None, ...)

class ConversationFeedbackResponse(BaseModel):
    # ... 已有字段 ...
    regenerated_answer: str | None = Field(default=None, ...)
```

### 2. Service 实现 (`app/services/chat/feedback_service.py`)

关键方法：
- `_regenerate_answer()`: 从对话历史中获取上下文，调用 LLM 生成新答案
- `submit_feedback()`: 修改为检查 auto_regenerate 参数并调用重新生成逻辑

```python
@staticmethod
def _regenerate_answer(
    user_id: int,
    conversation_id: str,
    message_id: str,
    timeout_seconds: int | None = None,
) -> str | None:
    """根据对话上下文重新生成答案"""
    # 1. 获取对话历史
    # 2. 构建消息列表
    # 3. 调用 LLM
    # 4. 返回新答案
```

### 3. 上下文构建

- 获取对话中最后 20 条消息（约 10 轮对话）
- 保留用户和助手的对话历史作为上下文
- 确保最后一条消息是用户消息

### 4. 错误处理

如果重新生成失败（LLM 超时、错误等）：
- 异常被捕获并记录
- 返回 `regenerated_answer: null`
- 反馈记录仍然被保存
- 前端收到 200 OK 响应，但没有新答案

## 配置参数

### 环境变量

- `OPENAI_API_KEY`: OpenAI API 密钥（必需）
- `OPENAI_BASE_URL`: 自定义 API 端点（可选）
- `OPENAI_MODEL`: 使用的模型，默认 `gpt-4o-mini`

### 超时配置

- 请求参数 `regenerate_timeout_seconds`: 1-300 秒（可选）
- 默认使用全局配置中的 `answer_generation_timeout_seconds`

## 限制和注意事项

### 1. 仅支持点踩时重新生成

- `rating` 必须为 -1
- `auto_regenerate` 必须为 true
- 其他情况不触发重新生成

### 2. 超时保护

- 单次生成最多等待 300 秒
- 如果超时，返回 `regenerated_answer: null`
- 前端应显示友好的超时提示

### 3. 对话历史要求

- 对话历史为空时无法生成答案
- 返回 `regenerated_answer: null`

### 4. 成本考虑

- 每次点踩且自动重新生成都会消耗 LLM 配额
- 建议在前端添加用户确认或冷却期
- 监控成本并设置每用户/每日限制（可选）

## 监控和日志

### 日志位置

重新生成逻辑中的错误会被捕获并记录：
```python
except Exception as e:
    print(f"重新生成答案失败: {e}")
```

### 建议的监控项

1. 反馈提交率
2. 自动重新生成成功率
3. 平均重新生成时间
4. LLM API 调用次数和成本

## 后续优化方向

1. **智能重新生成触发**
   - 根据对话质量自动决定是否重新生成
   - 根据用户历史反馈学习何时应该重新生成

2. **提示词优化**
   - 根据反馈类型调整重新生成的提示
   - 对不同领域采用不同的生成策略

3. **多轮重新生成**
   - 允许用户逐步改进（多次点踩+重新生成）
   - 记录每次重新生成的历史

4. **用户反馈循环**
   - 收集用户对重新生成答案的反馈
   - 用于训练更好的改进模型

5. **费用控制**
   - 基于用户订阅等级的重新生成次数限制
   - 每日/每月的重新生成预算

## 测试清单

- [ ] 点踩+自动重新生成能正常调用 LLM
- [ ] 点踩+不自动生成返回 null
- [ ] 点赞不触发重新生成
- [ ] 超时情况下返回 null
- [ ] 对话历史为空时返回 null
- [ ] 反馈记录始终被正确保存
- [ ] 前端能正确显示新答案
- [ ] API 文档准确反映新字段

---

**最后更新**: 2026-03-11
