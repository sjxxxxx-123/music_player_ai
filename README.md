# AI Knowledge Base Platform (Skeleton)

This repository contains a layered FastAPI project skeleton for an AI knowledge base platform.

## Tech Stack

- FastAPI
- SQLAlchemy
- Pydantic
- ChromaDB

## Project Structure

```text
app/
  api/
    routes/
  core/
  models/
  schemas/
  services/
config/
```

## Quick Start

1. Create and activate a Python virtual environment.
2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Set environment variables:
   ```bash
   copy .env.example .env
   ```
4. Run the service:
   ```bash
   uvicorn app.main:app --reload
   ```

## Notes

- `JWT_SECRET_KEY` must be set in environment variables before startup.
- Database default is SQLite (`./app.db`).
- ChromaDB persistence path is configured in `config/config.yaml`.
- Optional bootstrap admin can be created on startup by setting:
   - `BOOTSTRAP_ADMIN_USERNAME`
   - `BOOTSTRAP_ADMIN_PASSWORD`
   - `BOOTSTRAP_ADMIN_EMAIL`

## Chat Endpoint

- Path: `POST /api/v1/chat/completions`
- Auth: Bearer JWT (same token from `/api/v1/auth/login`)
- Format: OpenAI-compatible `chat.completions`
- Streaming: set `stream=true`, returns SSE (`text/event-stream`)

Request extension fields:

- `conversation_id`: multi-turn memory key (in-memory by default)
- `knowledge_base_id`: enables knowledge retrieval route
- `dataset_ref`: enables pandas analyzer route, file resolved under `pandas_analyzer.dataset_root_path`
- `top_k` / `score_threshold`: retrieval tuning for knowledge route
- `enable_conversation_kb`: user-controlled switch; when `true`, auto-create a dedicated KB per conversation, include it in retrieval, and ingest each turn into it

Conversation KB file upload endpoint:

- Path: `POST /api/v1/chat/conversations/{conversation_id}/knowledge-base/documents`
- Auth: Bearer JWT
- Supported file types: `pdf`, `doc`, `docx`, `csv`, `xlsx`, `txt`, `md`, `mid`, `midi`, `musicxml`, `mxl`, `xml`, `abc`

## AI 作曲能力

- Demo 分析接口: `POST /api/v1/chat/conversations/{conversation_id}/composition-demo`
   - 表单字段:
      - `file`: demo 文件（`mid/midi/musicxml/mxl/xml/abc/wav/mp3/m4a/webm/ogg/flac`）
      - `ingest_to_kb`: 可选，默认 `true`，会把 demo 分析文本入会话知识库
   - 返回: 调性、拍号、速度、主和弦、Roman Numeral、音程特征、推荐和弦模板
   - 音频分析策略: 远程音频模型优先；若账号无权限/网关异常，会自动切换本地兜底分析并继续返回结果
- 热门和弦模板接口: `GET /api/v1/chat/composition/popular-progressions`
   - 可选 query: `style`, `mood`, `section`, `limit`
- 聊天直连作曲输出: `POST /api/v1/chat/completions`
   - 当问题命中“作曲/和弦/编曲/副歌/Bass/鼓型”等关键词时，聊天会直接返回:
      - 和弦进行方案
      - 段落结构建议
      - 配器建议
      - Bass 走向建议
      - 鼓型建议
   - 若会话知识库中有 demo 分析内容，会优先融合 demo 信号做推荐

## 前端改造建议

建议在 AI 创作台的“AI 作曲”页拆成三个区块：

1) Demo 上传与解析
- 上传后调用 `POST /api/v1/chat/conversations/{conversation_id}/composition-demo`
- 将 `analysis_markdown` 渲染在“Demo 分析”面板
- 将 `suggested_progressions` 渲染为可点击卡片（点击可插入聊天输入框）
- 若上传音频（如 mp3），后端会走音频分析模型并把分析文本入会话知识库

2) 和弦模板探索
- 新增筛选器：`style`、`mood`、`section`
- 调用 `GET /api/v1/chat/composition/popular-progressions` 获取模板列表
- 每张卡片展示：进行、Roman Numeral、速度区间、编曲提示

3) 聊天作曲助手
- 统一调用 `POST /api/v1/chat/completions`
- 建议默认打开 `enable_conversation_kb=true`，确保 demo 分析能被后续聊天引用
- 推荐输入按钮：
   - “给我 3 个副歌和弦方案（偏流行）”
   - “基于刚才 demo，给一版主歌到副歌结构和配器”
   - “给这套和弦的 Bass 走向和鼓型建议”

前端状态管理建议：
- 每个创作会话固定 `conversation_id`
- 本地缓存最近一次 `composition-demo` 返回，切换标签页后可快速恢复
- 聊天消息中若包含 `## 推荐和弦方案` 标题，可自动提取生成“应用到编曲器”按钮

## Qwen Proxy Endpoint

- Path: `POST /v1/chat/completions`
- Provider: Alibaba DashScope OpenAI-compatible API
- Default model: `qwen-3.5-plus`
- Streaming: pass `"stream": true`, returns SSE chunks
- Tool-call ready: pass `tools` array and it will be forwarded to model API
- Authenticated mode: pass `Authorization: Bearer <token>` to route through conversation service and persist history/optional conversation KB ingestion

Environment variables (in `.env`):

- `QWEN_API_KEY` (required)
- `QWEN_BASE_URL` (default: `https://dashscope.aliyuncs.com/compatible-mode/v1`)
- `QWEN_MODEL` (default: `qwen-3.5-plus`)

## API Docs

- API reference markdown file: `docs/API_REFERENCE.md`
- Vector job quickstart guide: `docs/VECTOR_JOB_QUICKSTART.md`
- Generate or refresh docs:
   ```bash
   d:/桌面/code/music_player_ai_python/.venv/Scripts/python.exe scripts/generate_api_docs.py
   ```
- CI guard: `.github/workflows/api-docs-sync-check.yml`
   - If API changes but `docs/API_REFERENCE.md` is not updated, the workflow fails.
