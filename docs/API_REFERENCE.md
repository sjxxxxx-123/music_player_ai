# AI Knowledge Base Platform API 参考

- 版本: `0.1.0`
- 生成时间(UTC): `2026-03-12 10:12:00Z`
- 来源: FastAPI OpenAPI (`app.main:app.openapi()`) 自动生成

## 更新方式

每次接口变更后执行：

```bash
d:/桌面/code/music_player_ai_python/.venv/Scripts/python.exe scripts/generate_api_docs.py
```

## 基础地址说明

- 文档示例默认直连后端：`http://127.0.0.1:8000`
- 若通过网关并暴露前缀 `/ai-api`，外部访问通常是：`http://<gateway-host>/ai-api`
- 服务已内置兼容别名（`app.external_prefix_aliases`），默认包含 `/ai-api`。
  在未配置网关改写时，也可直接访问 `/ai-api/api/v1/*` 与 `/ai-api/chat/*`。

常见两种网关转发方式：

1. 网关会去掉前缀再转发到后端（推荐）

- 外部调用：`POST http://<gateway-host>/ai-api/api/v1/chat/completions`
- 后端实际收到：`POST /api/v1/chat/completions`

2. 网关不去掉前缀，原样转发

- 后端会收到：`POST /ai-api/api/v1/chat/completions`
- 当前服务未注册 `/ai-api/*` 路径，会返回 `404`
- 需要在网关侧增加 `StripPrefix/Rewrite` 规则，或统一改为去前缀转发

排查提示：

- FastAPI 的 404 一般是 `{"detail":"Not Found"}`
- 若返回类似 `timestamp/status/error/path` 的结构，通常是网关或其他上游服务返回，而不是本服务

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
- 说明: 主聊天接口（支持知识检索/多轮上下文/网易云优先混合链路/快捷流程）。
- 认证: 是（Bearer Token）
- 响应码: `200, 422`

调用示例：

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/chat/completions" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "qwen3.5-plus",
    "messages": [{"role": "user", "content": "请在多个知识库中总结葡萄品种特点"}],
    "conversation_id": "conv-001",
    "knowledge_base_ids": [1, 2, 3],
    "top_k": 6,
    "score_threshold": 0.35,
    "retrieval_filter": {
      "document_types": ["pdf", "md"],
      "uploaded_after": "2024-01-01T00:00:00Z"
    },
    "enable_semantic_correction": true,
    "enable_question_rewrite": true,
    "enable_llm_enhancement": true,
    "enable_followup_guidance": true,
    "stream": false
  }'
```

调用示例（网易云优先混合链路）：

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/chat/completions" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "qwen3.5-plus",
    "messages": [{"role": "user", "content": "帮我查周杰伦最近热门歌曲并结合知识库给出推荐理由"}],
    "conversation_id": "conv-music-001",
    "knowledge_base_ids": [1],
    "enable_question_rewrite": true,
    "enable_llm_enhancement": true,
    "enable_followup_guidance": true,
    "stream": false
  }'
```

网易云优先链路行为（已实现）：

- 系统先分析问题是否属于网易云能力范围（歌曲/歌词/专辑/歌手/联想/相似推荐）。
- 命中后优先调用 `netease_*` 工具，并默认开启 `auto_ingest_to_kb=true`（若会话中有可用知识库则自动入库并向量化）。
- 入库成功后立即执行知识库检索，返回带引用的 RAG 结果；若开启 `enable_llm_enhancement`，答案会进一步润色。
- 若网易云工具没有可匹配方法或调用失败，自动回退到“知识库检索 -> 通用大模型回答”。
- 若无可用知识库，则直接基于网易云工具结果生成/美化回答。

模块二扩展参数：

- `knowledge_base_ids`: 多知识库检索列表；和 `knowledge_base_id` 都不传时，默认检索当前用户全部可见知识库。
- `retrieval_filter.document_types`: 按文档类型过滤，如 `pdf/md/txt`。
- `retrieval_filter.uploaded_after` / `retrieval_filter.uploaded_before`: 按上传时间过滤（ISO8601）。
- `enable_semantic_correction`: 是否开启语义纠错（错别字修正等，已增强音乐领域术语/歌手/歌名纠错）。
- `enable_question_rewrite`: 是否开启问题重写。
- `enable_llm_enhancement`: 是否开启 LLM 增强答案（关闭时走规则拼接）。
- `enable_followup_guidance`: 是否在答案末尾自动追加 2-3 条追问引导。
- `score_threshold`: 相似度阈值，低于该阈值的片段不返回。

模块五扩展参数：

- `tools`: OpenAI 风格工具定义数组（`type=function`，携带 `name/description/parameters`）。
- `tool_choice`: 工具选择策略（`auto/none/required` 或指定工具对象）。
- `knowledge_base_ids`: 在网易云工具自动入库场景下，优先使用列表第一个知识库作为入库与后续检索目标。
- `enable_llm_enhancement`: 在网易云工具返回后，用于控制是否执行答案美化与整合输出。

内置网易云工具（模块五）：

- `netease_search_song`: 搜索歌曲。
- `netease_get_song_lyric`: 获取歌词。
- `netease_get_album_detail`: 获取专辑详情。
- `netease_get_artist_info`: 获取歌手信息。
- `netease_get_similar_songs`: 获取相似歌曲。
- `netease_search_suggest`: 获取搜索联想。
- `netease_get_song_artists`: 根据歌曲ID列表查询歌手。

模块六扩展参数与行为：

- 全局默认值来自 `config/config.yaml > chat`，会话级配置通过 settings 接口覆盖。
- 生效优先级：请求级显式参数（如 `top_k/score_threshold`） > 会话级 settings > 全局默认配置。
- `chat.retrieval_timeout_seconds`: 知识检索超时时间；超时后返回友好提示，并建议缩小检索范围。
- `chat.answer_generation_timeout_seconds`: 答案生成超时时间；超时后返回简化兜底回复或基于检索结果的快速摘要。
- `chat.max_answer_chars`: 最终回答最大字符数；超过后自动截断，并追加“内容已按长度限制截断”提示。
- `chat.max_context_tokens`: 会话上下文 token 近似上限；超出后会自动清理最旧对话，优先保留最新一轮。

模块二关键响应字段：

- `recognized_intent`: 意图识别结果（如 `knowledge_query/system_help/knowledge_base_management`）。
- `corrected_question`: 纠错后的问题文本。
- `rewritten_query`: 检索前重写后的查询。
- `searched_knowledge_base_ids`: 实际参与检索的知识库 ID 列表。
- `top_similarity_score`: 本次命中片段中的最高相似度。

模块三关键响应字段：

- `citations`: 结构化引用信息列表（含来源标签、文档ID、预览链接）。
- `choices[0].message.content`: Markdown 格式答案（包含拼接结果、引用标注、追问引导）。

模块五关键响应字段：

- `choices[0].message.tool_calls`: 工具调用对象数组（OpenAI 兼容）。
- `choices[0].finish_reason`: 可能为 `stop` 或 `tool_calls`。
- `sources[].source_location`: 溯源位置（文件名/URL/预览链接）。

模块四关键行为：

- 知识库兜底：当检索结果为空或低于阈值时，返回 `dialogue.kb_fallback_message`。
- 规则优先：命中关键词规则时，优先返回规则回复（`route=rule_match`），不进入知识库检索。
- 拒绝回答：命中拒答关键词时，返回统一拒答话术（`route=refusal_reply`）。
- 敏感词过滤：对用户输入与最终回答执行双向过滤，匹配词会替换为 `*`（或自定义替换符）。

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

说明：

- 响应中的 `settings` 字段会返回当前会话生效中的上下文配置，包括 `max_rounds/max_context_tokens/top_k/score_threshold/retrieval_timeout_seconds/answer_generation_timeout_seconds/max_answer_chars`。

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

## `GET /api/v1/chat/conversations/{conversation_id}/settings`
- 名称: `Get Context Settings`
- 说明: 获取指定会话当前生效的上下文与运行时配置。
- 认证: 是（Bearer Token）
- 响应码: `200, 422`

调用示例：

```bash
curl -X GET "http://127.0.0.1:8000/api/v1/chat/conversations/conv-001/settings" \
  -H "Authorization: Bearer <TOKEN>"
```

## `POST /api/v1/chat/conversations/{conversation_id}/settings`
- 名称: `Update Context Settings`
- 说明: 设置会话级上下文与运行时配置，未传字段保持原值。
- 认证: 是（Bearer Token）
- 响应码: `200, 422`

可设置字段：

- `max_rounds`: 多轮上下文保留轮数。
- `max_context_tokens`: 会话上下文 token 近似上限。
- `top_k`: 默认检索召回条数。
- `score_threshold`: 默认检索相似度阈值。
- `retrieval_timeout_seconds`: 默认检索超时时间。
- `answer_generation_timeout_seconds`: 默认答案生成超时时间。
- `max_answer_chars`: 最终回答最大字符数。

调用示例：

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/chat/conversations/conv-001/settings" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "max_rounds": 10,
    "max_context_tokens": 3000,
    "top_k": 6,
    "score_threshold": 0.35,
    "retrieval_timeout_seconds": 8,
    "answer_generation_timeout_seconds": 20,
    "max_answer_chars": 500
  }'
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
  -d '{
    "question": "请按 PDF 文档回答：葡萄的主要品种有哪些？",
    "conversation_id": "conv-001",
    "knowledge_base_ids": [1, 2],
    "top_k": 5,
    "score_threshold": 0.3,
    "retrieval_filter": {
      "document_types": ["pdf"],
      "uploaded_after": "2023-01-01T00:00:00Z"
    },
    "enable_semantic_correction": true,
    "enable_question_rewrite": true,
    "enable_llm_enhancement": true,
    "enable_followup_guidance": true
  }'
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

## `GET /api/v1/chat/moderation/sensitive-words`
- 名称: `Get Sensitive Words`
- 说明: 获取当前敏感词库（管理员）。
- 认证: 是（Bearer Token，Admin）
- 响应码: `200, 403`

调用示例：

```bash
curl -X GET "http://127.0.0.1:8000/api/v1/chat/moderation/sensitive-words" \
  -H "Authorization: Bearer <ADMIN_TOKEN>"
```

## `PUT /api/v1/chat/moderation/sensitive-words`
- 名称: `Update Sensitive Words`
- 说明: 覆盖更新敏感词库（管理员）。
- 认证: 是（Bearer Token，Admin）
- 响应码: `200, 403, 422`

调用示例：

```bash
curl -X PUT "http://127.0.0.1:8000/api/v1/chat/moderation/sensitive-words" \
  -H "Authorization: Bearer <ADMIN_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "words": ["违规词", "恶意词"]
  }'
```

## `GET /api/v1/chat/rules/keyword`
- 名称: `Get Keyword Rules`
- 说明: 获取关键词问答规则（管理员）。
- 认证: 是（Bearer Token，Admin）
- 响应码: `200, 403`

调用示例：

```bash
curl -X GET "http://127.0.0.1:8000/api/v1/chat/rules/keyword" \
  -H "Authorization: Bearer <ADMIN_TOKEN>"
```

## `PUT /api/v1/chat/rules/keyword`
- 名称: `Update Keyword Rules`
- 说明: 更新关键词规则（优先级高于知识库检索，管理员）。
- 认证: 是（Bearer Token，Admin）
- 响应码: `200, 403, 422`

调用示例：

```bash
curl -X PUT "http://127.0.0.1:8000/api/v1/chat/rules/keyword" \
  -H "Authorization: Bearer <ADMIN_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "rules": [
      {
        "id": "help-rule",
        "keywords": ["帮助", "怎么用"],
        "response": "系统使用指南：请先登录后调用 /api/v1/chat/completions。",
        "priority": 100,
        "enabled": true,
        "match": "any"
      }
    ]
  }'
```

## `GET /api/v1/chat/rules/refusal`
- 名称: `Get Refusal Config`
- 说明: 获取拒答配置（管理员）。
- 认证: 是（Bearer Token，Admin）
- 响应码: `200, 403`

调用示例：

```bash
curl -X GET "http://127.0.0.1:8000/api/v1/chat/rules/refusal" \
  -H "Authorization: Bearer <ADMIN_TOKEN>"
```

## `PUT /api/v1/chat/rules/refusal`
- 名称: `Update Refusal Config`
- 说明: 更新拒答关键词与拒答话术（管理员）。
- 认证: 是（Bearer Token，Admin）
- 响应码: `200, 403, 422`

调用示例：

```bash
curl -X PUT "http://127.0.0.1:8000/api/v1/chat/rules/refusal" \
  -H "Authorization: Bearer <ADMIN_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "enabled": true,
    "keywords": ["恶意攻击", "仇恨"],
    "message": "该问题不在可回答范围内，请咨询平台业务相关内容。"
  }'
```

## `GET /api/v1/knowledge-bases/`
- 名称: `List Kb`
- 说明: 查询当前用户可见的知识库列表（支持筛选与统计字段）。
- 认证: 是（Bearer Token）
- 响应码: `200, 422`

筛选参数（Query）：

- `name`: 按名称模糊匹配。
- `department`: 按部门精确匹配。
- `status`: 状态筛选（`active/archived/deleted`）。
- `created_after`: 创建时间起点（ISO8601）。
- `created_before`: 创建时间终点（ISO8601）。
- `include_deleted`: 是否包含逻辑删除数据（默认 `false`）。

关键返回字段：

- `owner_name`: 负责人名称。
- `department`: 所属部门。
- `status`: 状态（`active/archived/deleted`）。
- `document_count`: 文档数量统计。
- `vector_count`: 向量数量统计（来自 Chroma）。
- `deleted_at`: 逻辑删除时间（仅删除后有值）。

调用示例：

```bash
curl -X GET "http://127.0.0.1:8000/api/v1/knowledge-bases/" \
  -G \
  --data-urlencode "name=音乐" \
  --data-urlencode "department=内容部" \
  --data-urlencode "status=active" \
  -H "Authorization: Bearer <TOKEN>"
```

## `POST /api/v1/knowledge-bases/`
- 名称: `Create Kb`
- 说明: 创建知识库（会创建并关联 Chroma collection，支持部门/负责人/Embedding 模型）。
- 认证: 是（Bearer Token）
- 响应码: `200, 422`

请求体字段：

- `name`: 知识库名称（必填）。
- `description`: 描述（可选）。
- `department`: 所属部门（可选）。
- `owner_name`: 负责人名称（可选，默认当前用户）。
- `embedding_model_name`: Embedding 模型（可选，默认全局模型）。
- `chroma_collection_name`: 自定义 collection 名称（可选，不传则自动生成）。

调用示例：

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/knowledge-bases/" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "音乐知识库",
    "description": "存放歌曲/歌手/曲风资料",
    "department": "内容部",
    "owner_name": "小王",
    "embedding_model_name": "bge-base-zh-v1.5",
    "chroma_collection_name": "kb_music_docs"
  }'
```

## `PATCH /api/v1/knowledge-bases/{knowledge_base_id}`
- 名称: `Update Kb`
- 说明: 更新知识库元信息（名称、描述、负责人、部门、Embedding 模型、状态）。
- 认证: 是（Bearer Token）
- 响应码: `200, 404, 422`

说明：

- 切换 `embedding_model_name` 时会更新知识库配置与 collection 元数据，不会删除已有向量数据。

调用示例：

```bash
curl -X PATCH "http://127.0.0.1:8000/api/v1/knowledge-bases/1" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "音乐知识库-新版",
    "description": "更新后的说明",
    "department": "产品与内容中心",
    "owner_name": "小李",
    "embedding_model_name": "bge-small-zh-v1.5",
    "status": "archived"
  }'
```

## `DELETE /api/v1/knowledge-bases/{knowledge_base_id}`
- 名称: `Delete Kb`
- 说明: 删除知识库，支持逻辑删除与物理删除。
- 认证: 是（Bearer Token）
- 响应码: `200, 404, 409, 422`

Query 参数：

- `mode`: 删除模式（`logical` 或 `physical`，默认 `logical`）。

说明：

- `logical`：仅将状态置为 `deleted`，可用于后续恢复。
- `physical`：会删除 Chroma collection、本地元数据文件和数据库记录；删除前会校验外部引用（如文档、聊天日志），存在引用会返回 `409`。

调用示例（逻辑删除）：

```bash
curl -X DELETE "http://127.0.0.1:8000/api/v1/knowledge-bases/1?mode=logical" \
  -H "Authorization: Bearer <TOKEN>"
```

调用示例（物理删除）：

```bash
curl -X DELETE "http://127.0.0.1:8000/api/v1/knowledge-bases/1?mode=physical" \
  -H "Authorization: Bearer <TOKEN>"
```

## `POST /api/v1/knowledge-bases/{knowledge_base_id}/clone`
- 名称: `Clone Kb`
- 说明: 克隆指定知识库，支持复制文档记录和向量数据。
- 认证: 是（Bearer Token）
- 响应码: `200, 404, 422`

请求体字段：

- `name`: 新知识库名称（必填）。
- `description`: 新描述（可选，不传则沿用源库）。
- `department`: 新部门（可选，不传则沿用源库）。
- `owner_name`: 新负责人（可选，不传则沿用源库）。
- `embedding_model_name`: 新模型（可选，不传则沿用源库）。
- `include_documents`: 是否复制文档记录（默认 `true`）。
- `include_vectors`: 是否复制向量数据（默认 `true`）。

调用示例：

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/knowledge-bases/1/clone" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "音乐知识库-克隆副本",
    "description": "用于实验的新副本",
    "department": "AI创新组",
    "owner_name": "小赵",
    "embedding_model_name": "bge-base-zh-v1.5",
    "include_documents": true,
    "include_vectors": true
  }'
```

## `GET /api/v1/knowledge-bases/documents/{document_id}/preview`
- 名称: `Preview Document`
- 说明: 预览指定文档内容（返回解析后的原文片段、分块数、分块预览，用于引用点击跳转）。
- 认证: 是（Bearer Token）
- 响应码: `200, 404, 422`

Query 参数：

- `max_chars`: 原文预览最大字符数，默认 `4000`。
- `max_chunks`: 返回的分块预览条数上限，默认 `20`。

关键返回字段：

- `chunk_count`: 文档总分块数。
- `original_text`: 解析后的原文预览文本。
- `original_text_truncated`: 原文是否被截断。
- `chunk_preview_truncated`: 分块预览是否被截断。
- `chunks[]`: 切分后的块列表，含 `chunk_id/chunk_index/char_count/content`。
- `download_url`: 原始文件下载/浏览地址。

调用示例：

```bash
curl -X GET "http://127.0.0.1:8000/api/v1/knowledge-bases/documents/1/preview?max_chars=6000&max_chunks=30" \
  -H "Authorization: Bearer <TOKEN>"
```

## `GET /api/v1/knowledge-bases/documents/{document_id}/download`
- 名称: `Download Document`
- 说明: 下载或浏览原始文档文件。PDF 等浏览器支持的类型可直接内嵌预览。
- 认证: 是（Bearer Token）
- 响应码: `200, 404`

调用示例：

```bash
curl -X GET "http://127.0.0.1:8000/api/v1/knowledge-bases/documents/1/download" \
  -H "Authorization: Bearer <TOKEN>"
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

## `POST /chat/completions`
- 名称: `Unified Chat Completions`
- 说明: 模块五统一入口（OpenAI 风格，支持智能路由、工具调用、网易云优先混合链路、流式响应）。
- 认证: 是（Bearer Token）
- 响应码: `200, 401, 422`

调用示例（工具调用）：

```bash
curl -X POST "http://127.0.0.1:8000/chat/completions" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "qwen-3.5-plus",
    "messages": [{"role": "user", "content": "请调用工具 order_lookup 查询订单A1001状态"}],
    "tools": [
      {
        "type": "function",
        "function": {
          "name": "order_lookup",
          "description": "查询订单状态",
          "parameters": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"]
          }
        }
      }
    ],
    "tool_choice": "auto",
    "stream": false
  }'
```

调用示例（网易云优先 + 自动入库 + 检索增强）：

```bash
curl -X POST "http://127.0.0.1:8000/chat/completions" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "qwen-3.5-plus",
    "messages": [{"role": "user", "content": "查周杰伦的热门歌并给我推荐三首，结合我知识库里的风格偏好"}],
    "knowledge_base_ids": [1],
    "tool_choice": "auto",
    "stream": false
  }'
```

统一入口链路说明：

- 音乐相关问题优先尝试 `netease_*` 工具。
- 工具结果可自动向量入库（有可用知识库时）。
- 随后进入知识库检索与答案增强；失败则自动回退到知识库/通用大模型路径。

会话持久化说明（模块五 INT-005）：

- `memory.backend=memory`：默认内存会话。
- `memory.backend=redis`：Redis 持久化会话（需配置 `memory.redis_url`）。
- `memory.backend=sql`：SQL 持久化会话（跟随 `database.url`，可切换 MySQL）。

工具注册说明（模块五 INT-003）：

- 默认从 `data/tools/tools.yaml` 读取工具定义。
- 开发者仅需声明 `name`、`description`、`args_schema(parameters)` 即可注册。

## `POST /api/v1/chat/feedback`
- 名称: `Submit Feedback`
- 说明: 用户提交对对话轮次的反馈（赞、踩或修正答案），支持点踩时自动重新生成答案。
- 认证: 是（Bearer Token）
- 响应码: `200, 422`

请求体：

- `conversation_id`: 会话ID
- `message_id`: 消息ID
- `rating`: 评分（1=赞、-1=踩、0=中立）
- `correction`: 可选的修正答案文本
- `notes`: 可选的用户备注
- `relevance_score`: 可选的相关度评分(0-1)
- `auto_regenerate`: 可选布尔值(默认false)。当 rating=-1 时，若为 true，系统会自动调用 LLM 根据对话上下文重新生成答案
- `regenerate_timeout_seconds`: 可选整数(1-300)。重新生成答案的超时时间（秒）

响应体：

- `id`: 反馈记录ID
- `conversation_id`: 会话ID
- `message_id`: 消息ID
- `rating`: 评分
- `correction`: 修正答案（如果有）
- `notes`: 用户备注
- `relevance_score`: 相关度评分
- `created_at`: 创建时间
- `updated_at`: 更新时间
- `regenerated_answer`: 当 auto_regenerate=true 且 rating=-1 时返回新生成的答案，否则为 null

调用示例（点踩且自动重新生成）：

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/chat/feedback" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "conversation_id": "conv-001",
    "message_id": "msg-12345",
    "rating": -1,
    "correction": null,
    "notes": "答案不准确",
    "relevance_score": null,
    "auto_regenerate": true,
    "regenerate_timeout_seconds": 30
  }'
```

响应示例：

```json
{
  "id": 1,
  "conversation_id": "conv-001",
  "message_id": "msg-12345",
  "rating": -1,
  "correction": null,
  "notes": "答案不准确",
  "relevance_score": null,
  "created_at": "2026-03-11T10:30:45.123Z",
  "updated_at": "2026-03-11T10:30:45.123Z",
  "regenerated_answer": "这是根据对话上下文重新生成的答案..."
}
```

调用示例（点赞）：

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/chat/feedback" \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{
    "conversation_id": "conv-001",
    "message_id": "msg-12345",
    "rating": 1,
    "correction": null,
    "notes": "回答很准确和有用",
    "relevance_score": 0.95
  }'
```

## `GET /api/v1/chat/conversations/{conversation_id}/feedback`
- 名称: `Get Conversation Feedback`
- 说明: 获取某次对话的所有反馈记录。
- 认证: 是（Bearer Token）
- 响应码: `200, 422`

调用示例：

```bash
curl -X GET "http://127.0.0.1:8000/api/v1/chat/conversations/conv-001/feedback" \
  -H "Authorization: Bearer <TOKEN>"
```

## `GET /api/v1/chat/conversations/{conversation_id}/feedback/stats`
- 名称: `Get Feedback Stats`
- 说明: 获取某次对话的反馈统计信息（赞数、踩数、相关度等）。
- 认证: 是（Bearer Token）
- 响应码: `200, 422`

返回值：

- `total_feedbacks`: 总反馈数
- `likes`: 点赞数
- `dislikes`: 点踩数
- `neutral`: 中立反馈数
- `corrections`: 包含修正答案的反馈数
- `average_relevance_score`: 平均相关度评分

调用示例：

```bash
curl -X GET "http://127.0.0.1:8000/api/v1/chat/conversations/conv-001/feedback/stats" \
  -H "Authorization: Bearer <TOKEN>"
```
