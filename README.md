# 🎵 AI 智能音乐与知识库平台 (AI Music & Knowledge Base Platform)

这是一个专门为**音乐创作、分析和知识检索**打造的 AI 智能知识库与对话平台。本项目将传统的大语言模型（LLM）能力、检索增强生成（RAG）、Agent 代理工作流，以及针对音乐领域的专业处理深度结合在一起。

## 🏗️ 核心特性

- 🤖 **统一对话引擎 (Unified Chat with LangGraph Agent)**
  - 通过 LangGraph 状态机自动识别用户意图（知识查询、通用对话、数据表格分析、音乐工具调用等）。
  - 提供兼容 OpenAI 格式的流式接口 `/chat/completions`，不仅可以自然对话，还会在检索不到答案时提供兜底策略。
- 🎸 **智能音乐与作曲辅助**
  - 内置针对流行、摇滚、R&B、K-Pop 等**经典和弦走向 (Progression) 的推荐系统**。
  - 支持**音乐文件上传解析** (`.mid`, `.musicxml` 等文件)，提取乐谱要素（调式、速度、和弦）。
  - 智能 Agent 可根据问询意图调用相关服务为用户提供定制化的音乐创作指导或信息检索。
- 📚 **高级知识库管理 (RAG)**
  - 支持多格式文档上传 (`pdf`, `docx`, `excel` 以及音乐类 `.mid`, `.xml`)。
  - 支持知识库资源的切分（Chunking）、向量化（Embedding）及 Chroma 存储管理，提供严密的权限区分和部门隔离 (RBAC)。
- 📊 **Pandas 安全沙盒**
  - 在安全的沙盒环境中运行生成的 Python Pandas 代码，处理并图表化表格数据的查询，专用于结构化数据集问答。

## 🛠️ 技术栈

- **后端开发**: `FastAPI`, `Pydantic`, `SQLAlchemy`
- **大模型 & Agent核心**: `LangChain`, `LangGraph`, `DashScope` (阿里千问)
- **数据库 & 向量存储**: SQLite/MySQL, `ChromaDB`
- **音乐专业处理**: `music21`
- **文档与数据处理**: `pypdf`, `python-docx`, `openpyxl`, `pandas`

## 📂 项目结构

```text
app/
  api/        # FastAPI 路由层
  core/       # 核心配置、数据库连接、Chroma 等全局单例
  models/     # SQLAlchemy 数据库模型
  schemas/    # Pydantic 校验模型 (DTO)
  services/   # 业务逻辑层 (LangGraph Agent, 作曲分析, RAG 检索等)
config/       # YAML 配置文件
data/         # 本地数据库文件 (SQLite, ChromaDB)
docs/         # 项目文档
scripts/      # 辅助脚本
```

## 🚀 快速开始

1. **环境准备与依赖安装** (推荐使用 Python 3.12/3.13)
   ```bash
   python -m venv .venv
   source .venv/bin/activate  # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   ```

2. **环境变量配置**
   ```bash
   cp .env.example .env
   ```
   必须配置项:
   - `JWT_SECRET_KEY`: 用于鉴权的密钥
   - `QWEN_API_KEY`: 阿里大模型 API Key（用于模型调用）
   - *(可选)* `BOOTSTRAP_ADMIN_USERNAME`, `BOOTSTRAP_ADMIN_PASSWORD` 用于初始化管理员账号。

3. **启动服务**

   python:

   ```bash
   uvicorn app.main:app --reload
   ```
   前端:

   ```bash
   npm run serve
   ```



## 🔗 核心 API 端点概览

### 统一对话与 RAG
- **Chat**: `POST /api/v1/chat/completions` - OpenAI 兼容的聊天接口，流式返回 (SSE)。
  - 支持 `conversation_id`, `knowledge_base_id` 等扩展字段用于触发 Agent 检索。
- **Qwen Proxy**: `POST /v1/chat/completions` - 直接透明代理至阿里云千问。

### 音乐创作分析
- **Demo 分析**: `POST /api/v1/chat/conversations/{id}/composition-demo` - 音乐 Demo 文件分析（支持各种音频与格式）。
- **和弦模板探索**: `GET /api/v1/chat/composition/popular-progressions` - 获取流行和弦模板。

### 资源管理
- **知识库**: `POST /api/v1/knowledge-bases` - 创建及管理私有知识库。
- **对话专属知识库文件上传**: `POST /api/v1/chat/conversations/{id}/knowledge-base/documents`

> **更多详细接口定义**，可通过运行项目后访问 `http://127.0.0.1:8000/docs` 查看 Swagger UI，或参考 `docs/API_REFERENCE.md`。
