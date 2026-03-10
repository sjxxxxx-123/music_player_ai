from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import os
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("JWT_SECRET_KEY", "docs-generation-placeholder")

from app.main import app

OUTPUT_PATH = Path("docs/API_REFERENCE.md")


ENDPOINT_NOTES = {
    "GET /health": "健康检查接口，用于探活。",
    "POST /api/v1/auth/login": "用户登录，返回 JWT 访问令牌。",
    "POST /api/v1/auth/register": "注册普通用户账号。",
    "GET /api/v1/users/me": "获取当前登录用户信息。",
    "GET /api/v1/users/admin/ping": "管理员权限探针接口。",
    "POST /api/v1/knowledge-bases/": "创建知识库（会关联向量库 collection）。",
    "GET /api/v1/knowledge-bases/": "查询当前用户可见的知识库列表。",
    "POST /api/v1/chat/completions": "主聊天接口（支持知识检索/多轮上下文/快捷流程）。",
    "POST /chat/completions": "聊天接口别名（与 /api/v1/chat/completions 同逻辑）。",
    "GET /api/v1/chat/conversations/{conversation_id}/history": "获取会话历史记录。",
    "GET /chat/conversations/{conversation_id}/history": "会话历史接口别名。",
    "POST /api/v1/chat/conversations/{conversation_id}/clear": "清空指定会话上下文。",
    "POST /chat/conversations/{conversation_id}/clear": "清空会话接口别名。",
    "POST /api/v1/chat/conversations/{conversation_id}/rollback": "回滚到指定 turn_id。",
    "POST /chat/conversations/{conversation_id}/rollback": "回滚接口别名。",
    "POST /api/v1/chat/conversations/{conversation_id}/settings": "设置会话上下文最大轮数。",
    "POST /chat/conversations/{conversation_id}/settings": "会话设置接口别名。",
    "GET /api/v1/chat/quick-questions": "获取快捷提问模板列表。",
    "GET /chat/quick-questions": "快捷提问列表接口别名。",
    "POST /api/v1/chat/quick-ask": "提交快捷问题并执行问答。",
    "POST /chat/quick-ask": "快捷提问接口别名。",
    "POST /api/v1/chat/asr/transcribe": "上传音频并进行 ASR 转文字。",
    "POST /chat/asr/transcribe": "ASR 接口别名。",
    "POST /v1/chat/completions": "Qwen OpenAI 兼容透传接口（可用于前端直连后端代理）。",
}


EXAMPLES = {
    "GET /health": "curl -X GET \"http://127.0.0.1:8000/health\"",
    "POST /api/v1/auth/login": (
        "curl -X POST \"http://127.0.0.1:8000/api/v1/auth/login\" \\\n"
        "  -H \"Content-Type: application/x-www-form-urlencoded\" \\\n"
        "  -d \"grant_type=password&username=admin&password=123456&scope=\""
    ),
    "POST /api/v1/auth/register": (
        "curl -X POST \"http://127.0.0.1:8000/api/v1/auth/register\" \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{\n"
        "    \"username\": \"user01\",\n"
        "    \"email\": \"user01@example.com\",\n"
        "    \"password\": \"12345678\"\n"
        "  }'"
    ),
    "GET /api/v1/users/me": (
        "curl -X GET \"http://127.0.0.1:8000/api/v1/users/me\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\""
    ),
    "GET /api/v1/users/admin/ping": (
        "curl -X GET \"http://127.0.0.1:8000/api/v1/users/admin/ping\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\""
    ),
    "POST /api/v1/knowledge-bases/": (
        "curl -X POST \"http://127.0.0.1:8000/api/v1/knowledge-bases/\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\" \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{\n"
        "    \"name\": \"产品文档库\",\n"
        "    \"description\": \"存放FAQ和手册\",\n"
        "    \"embedding_model_name\": \"bge-base-zh-v1.5\",\n"
        "    \"chroma_collection_name\": \"kb_product_docs\"\n"
        "  }'"
    ),
    "GET /api/v1/knowledge-bases/": (
        "curl -X GET \"http://127.0.0.1:8000/api/v1/knowledge-bases/\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\""
    ),
    "POST /api/v1/chat/completions": (
        "curl -X POST \"http://127.0.0.1:8000/api/v1/chat/completions\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\" \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{\n"
        "    \"model\": \"qwen3.5-plus\",\n"
        "    \"messages\": [{\"role\": \"user\", \"content\": \"请总结该知识库内容\"}],\n"
        "    \"conversation_id\": \"conv-001\",\n"
        "    \"knowledge_base_id\": 1,\n"
        "    \"stream\": false\n"
        "  }'"
    ),
    "POST /chat/completions": (
        "curl -X POST \"http://127.0.0.1:8000/chat/completions\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\" \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{\"messages\":[{\"role\":\"user\",\"content\":\"你好\"}],\"stream\":false}'"
    ),
    "GET /api/v1/chat/conversations/{conversation_id}/history": (
        "curl -X GET \"http://127.0.0.1:8000/api/v1/chat/conversations/conv-001/history\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\""
    ),
    "GET /chat/conversations/{conversation_id}/history": (
        "curl -X GET \"http://127.0.0.1:8000/chat/conversations/conv-001/history\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\""
    ),
    "POST /api/v1/chat/conversations/{conversation_id}/clear": (
        "curl -X POST \"http://127.0.0.1:8000/api/v1/chat/conversations/conv-001/clear\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\""
    ),
    "POST /chat/conversations/{conversation_id}/clear": (
        "curl -X POST \"http://127.0.0.1:8000/chat/conversations/conv-001/clear\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\""
    ),
    "POST /api/v1/chat/conversations/{conversation_id}/rollback": (
        "curl -X POST \"http://127.0.0.1:8000/api/v1/chat/conversations/conv-001/rollback\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\" \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{\"turn_id\":\"<TURN_ID>\"}'"
    ),
    "POST /chat/conversations/{conversation_id}/rollback": (
        "curl -X POST \"http://127.0.0.1:8000/chat/conversations/conv-001/rollback\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\" \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{\"turn_id\":\"<TURN_ID>\"}'"
    ),
    "POST /api/v1/chat/conversations/{conversation_id}/settings": (
        "curl -X POST \"http://127.0.0.1:8000/api/v1/chat/conversations/conv-001/settings\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\" \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{\"max_rounds\":10}'"
    ),
    "POST /chat/conversations/{conversation_id}/settings": (
        "curl -X POST \"http://127.0.0.1:8000/chat/conversations/conv-001/settings\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\" \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{\"max_rounds\":10}'"
    ),
    "GET /api/v1/chat/quick-questions": (
        "curl -X GET \"http://127.0.0.1:8000/api/v1/chat/quick-questions\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\""
    ),
    "GET /chat/quick-questions": (
        "curl -X GET \"http://127.0.0.1:8000/chat/quick-questions\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\""
    ),
    "POST /api/v1/chat/quick-ask": (
        "curl -X POST \"http://127.0.0.1:8000/api/v1/chat/quick-ask\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\" \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{\"question\":\"知识库中有多少份文档？\",\"conversation_id\":\"conv-001\",\"knowledge_base_id\":1}'"
    ),
    "POST /chat/quick-ask": (
        "curl -X POST \"http://127.0.0.1:8000/chat/quick-ask\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\" \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{\"question\":\"知识库中有多少份文档？\"}'"
    ),
    "POST /api/v1/chat/asr/transcribe": (
        "curl -X POST \"http://127.0.0.1:8000/api/v1/chat/asr/transcribe\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\" \\\n"
        "  -F \"file=@D:/audio/test.wav\" \\\n"
        "  -F \"language=zh\""
    ),
    "POST /chat/asr/transcribe": (
        "curl -X POST \"http://127.0.0.1:8000/chat/asr/transcribe\" \\\n"
        "  -H \"Authorization: Bearer <TOKEN>\" \\\n"
        "  -F \"file=@D:/audio/test.wav\""
    ),
    "POST /v1/chat/completions": (
        "curl -X POST \"http://127.0.0.1:8000/v1/chat/completions\" \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{\n"
        "    \"model\": \"qwen3.5-plus\",\n"
        "    \"messages\": [{\"role\": \"user\", \"content\": \"你好\"}],\n"
        "    \"stream\": false\n"
        "  }'"
    ),
}


def _auth_text(operation: dict) -> str:
    if operation.get("security"):
        return "是（Bearer Token）"
    return "否"


def _response_codes(operation: dict) -> str:
    codes = sorted(operation.get("responses", {}).keys())
    return ", ".join(codes) if codes else "N/A"


def _default_example(method: str, path: str, auth: bool) -> str:
    if method == "GET":
        header = " \\\n  -H \"Authorization: Bearer <TOKEN>\"" if auth else ""
        return f"curl -X GET \"http://127.0.0.1:8000{path}\"{header}"

    header_auth = " \\\n  -H \"Authorization: Bearer <TOKEN>\"" if auth else ""
    return (
        f"curl -X {method} \"http://127.0.0.1:8000{path}\"{header_auth} \\\n"
        "  -H \"Content-Type: application/json\" \\\n"
        "  -d '{}'"
    )


def build_markdown() -> str:
    spec = app.openapi()
    title = spec.get("info", {}).get("title", "API")
    version = spec.get("info", {}).get("version", "0.0.0")
    paths: dict = spec.get("paths", {})

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")

    lines: list[str] = []
    lines.append(f"# {title} API 参考")
    lines.append("")
    lines.append(f"- 版本: `{version}`")
    lines.append(f"- 生成时间(UTC): `{now}`")
    lines.append("- 来源: FastAPI OpenAPI (`app.main:app.openapi()`) 自动生成")
    lines.append("")
    lines.append("## 更新方式")
    lines.append("")
    lines.append("每次接口变更后执行：")
    lines.append("")
    lines.append("```bash")
    lines.append("d:/桌面/code/music_player_ai_python/.venv/Scripts/python.exe scripts/generate_api_docs.py")
    lines.append("```")
    lines.append("")
    lines.append("---")
    lines.append("")

    for path in sorted(paths.keys()):
        methods = paths[path]
        for method in sorted(methods.keys()):
            operation = methods[method]
            method_upper = method.upper()
            key = f"{method_upper} {path}"
            summary = operation.get("summary", "")
            notes = ENDPOINT_NOTES.get(key, "")
            auth_required = bool(operation.get("security"))
            example = EXAMPLES.get(key, _default_example(method_upper, path, auth_required))

            lines.append(f"## `{method_upper} {path}`")
            if summary:
                lines.append(f"- 名称: `{summary}`")
            if notes:
                lines.append(f"- 说明: {notes}")
            lines.append(f"- 认证: {_auth_text(operation)}")
            lines.append(f"- 响应码: `{_response_codes(operation)}`")
            lines.append("")
            lines.append("调用示例：")
            lines.append("")
            lines.append("```bash")
            lines.append(example)
            lines.append("```")
            lines.append("")

    return "\n".join(lines)


def main() -> None:
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(build_markdown(), encoding="utf-8")
    print(f"Generated: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
