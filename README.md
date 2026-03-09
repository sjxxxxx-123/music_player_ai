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

- Path: `POST /chat/completions` (also available at `POST /api/v1/chat/completions`)
- Auth: Bearer JWT (same token from `/api/v1/auth/login`)
- Format: OpenAI-compatible `chat.completions`
- Streaming: set `stream=true`, returns SSE (`text/event-stream`)

Request extension fields:

- `conversation_id`: multi-turn memory key (in-memory by default)
- `knowledge_base_id`: enables knowledge retrieval route
- `dataset_ref`: enables pandas analyzer route, file resolved under `pandas_analyzer.dataset_root_path`
- `top_k` / `score_threshold`: retrieval tuning for knowledge route

## Qwen Proxy Endpoint

- Path: `POST /v1/chat/completions`
- Provider: Alibaba DashScope OpenAI-compatible API
- Default model: `qwen-3.5-plus`
- Streaming: pass `"stream": true`, returns SSE chunks
- Tool-call ready: pass `tools` array and it will be forwarded to model API

Environment variables (in `.env`):

- `QWEN_API_KEY` (required)
- `QWEN_BASE_URL` (default: `https://dashscope.aliyuncs.com/compatible-mode/v1`)
- `QWEN_MODEL` (default: `qwen-3.5-plus`)
