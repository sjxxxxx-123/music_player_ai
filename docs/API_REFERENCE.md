# AI Knowledge Base Platform API 参考

- 版本: `0.1.0`
- 生成时间(UTC): `2026-03-10 03:26:39Z`
- 来源: FastAPI OpenAPI (`app.main:app.openapi()`) 自动生成

## 更新方式

每次接口变更后执行：

```bash
d:/桌面/code/music_player_ai_python/.venv/Scripts/python.exe scripts/generate_api_docs.py
```

---

## `POST /api/v1/auth/login`
- 名称: `Login`
- 说明: 用户登录，返回 JWT 访问令牌。
- 认证: 否
- 响应码: `200, 422`

调用示例：

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/auth/login" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "grant_type=password&username=admin&password=123456&scope="
```

## `POST /api/v1/auth/register`
- 名称: `Register`
- 说明: 注册普通用户账号。
- 认证: 否
- 响应码: `201, 422`

调用示例：

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/auth/register" \
  -H "Content-Type: application/json" \
  -d '{
    "username": "user01",
    "email": "user01@example.com",
    "password": "12345678"
  }'
```

## `POST /api/v1/chat/asr/transcribe`
- 名称: `Asr Transcribe`
- 说明: 上传音频并进行 ASR 转文字。
- 认证: 是（Bearer Token）
- 响应码: `200, 422`

调用示例：

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/chat/asr/transcribe" \
  -H "Authorization: Bearer <TOKEN>" \
  -F "file=@D:/audio/test.wav" \
  -F "language=zh"
```

## `POST /api/v1/chat/completions`
- 名称: `Chat Completions`
- 说明: 主聊天接口（支持知识检索/多轮上下文/快捷流程）。
- 认证: 是（Bearer Token）
- 响应码: `200, 422`

调用示例：

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/chat/completions" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "qwen3.5-plus",
    "messages": [{"role": "user", "content": "请总结该知识库内容"}],
    "conversation_id": "conv-001",
    "knowledge_base_id": 1,
    "stream": false
  }'
```

## `POST /api/v1/chat/conversations/{conversation_id}/clear`
- 名称: `Clear History`
- 说明: 清空指定会话上下文。
- 认证: 是（Bearer Token）
- 响应码: `200, 422`

调用示例：

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/chat/conversations/conv-001/clear" \
  -H "Authorization: Bearer <TOKEN>"
```

## `GET /api/v1/chat/conversations/{conversation_id}/history`
- 名称: `Chat History`
- 说明: 获取会话历史记录。
- 认证: 是（Bearer Token）
- 响应码: `200, 422`

调用示例：

```bash
curl -X GET "http://127.0.0.1:8000/api/v1/chat/conversations/conv-001/history" \
  -H "Authorization: Bearer <TOKEN>"
```

## `POST /api/v1/chat/conversations/{conversation_id}/rollback`
- 名称: `Rollback History`
- 说明: 回滚到指定 turn_id。
- 认证: 是（Bearer Token）
- 响应码: `200, 422`

调用示例：

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/chat/conversations/conv-001/rollback" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"turn_id":"<TURN_ID>"}'
```

## `POST /api/v1/chat/conversations/{conversation_id}/settings`
- 名称: `Update Context Settings`
- 说明: 设置会话上下文最大轮数。
- 认证: 是（Bearer Token）
- 响应码: `200, 422`

调用示例：

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/chat/conversations/conv-001/settings" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"max_rounds":10}'
```

## `POST /api/v1/chat/quick-ask`
- 名称: `Quick Ask`
- 说明: 提交快捷问题并执行问答。
- 认证: 是（Bearer Token）
- 响应码: `200, 422`

调用示例：

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/chat/quick-ask" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"question":"知识库中有多少份文档？","conversation_id":"conv-001","knowledge_base_id":1}'
```

## `GET /api/v1/chat/quick-questions`
- 名称: `Quick Questions`
- 说明: 获取快捷提问模板列表。
- 认证: 是（Bearer Token）
- 响应码: `200`

调用示例：

```bash
curl -X GET "http://127.0.0.1:8000/api/v1/chat/quick-questions" \
  -H "Authorization: Bearer <TOKEN>"
```

## `GET /api/v1/knowledge-bases/`
- 名称: `List Kb`
- 说明: 查询当前用户可见的知识库列表。
- 认证: 是（Bearer Token）
- 响应码: `200`

调用示例：

```bash
curl -X GET "http://127.0.0.1:8000/api/v1/knowledge-bases/" \
  -H "Authorization: Bearer <TOKEN>"
```

## `POST /api/v1/knowledge-bases/`
- 名称: `Create Kb`
- 说明: 创建知识库（会关联向量库 collection）。
- 认证: 是（Bearer Token）
- 响应码: `200, 422`

调用示例：

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/knowledge-bases/" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "产品文档库",
    "description": "存放FAQ和手册",
    "embedding_model_name": "bge-base-zh-v1.5",
    "chroma_collection_name": "kb_product_docs"
  }'
```

## `GET /api/v1/users/admin/ping`
- 名称: `Admin Ping`
- 说明: 管理员权限探针接口。
- 认证: 是（Bearer Token）
- 响应码: `200`

调用示例：

```bash
curl -X GET "http://127.0.0.1:8000/api/v1/users/admin/ping" \
  -H "Authorization: Bearer <TOKEN>"
```

## `GET /api/v1/users/me`
- 名称: `Get Profile`
- 说明: 获取当前登录用户信息。
- 认证: 是（Bearer Token）
- 响应码: `200`

调用示例：

```bash
curl -X GET "http://127.0.0.1:8000/api/v1/users/me" \
  -H "Authorization: Bearer <TOKEN>"
```

## `GET /health`
- 名称: `Health`
- 说明: 健康检查接口，用于探活。
- 认证: 否
- 响应码: `200`

调用示例：

```bash
curl -X GET "http://127.0.0.1:8000/health"
```

## `POST /v1/chat/completions`
- 名称: `Proxy Chat Completions`
- 说明: Qwen OpenAI 兼容透传接口（可用于前端直连后端代理）。
- 认证: 否
- 响应码: `200, 422`

调用示例：

```bash
curl -X POST "http://127.0.0.1:8000/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "qwen3.5-plus",
    "messages": [{"role": "user", "content": "你好"}],
    "stream": false
  }'
```
