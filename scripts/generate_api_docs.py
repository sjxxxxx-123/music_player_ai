#!/usr/bin/env python
"""从 FastAPI OpenAPI schema 自动生成 docs/API_REFERENCE.md。

用法：
    python scripts/generate_api_docs.py

将在项目根目录读取 config/config.yaml（如果存在），然后把当前 OpenAPI
JSON 渲染为 Markdown，写入 docs/API_REFERENCE.md。

CI 管道在此文件生成后会运行 `git diff --exit-code` 来校验文档是否与代码同步。
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

# 确保项目根目录在 sys.path 前面
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 设置最低限度的环境变量，让 Settings 可以加载（CI 环境用占位符）
os.environ.setdefault("JWT_SECRET_KEY", "docs-generation-placeholder")

from app.main import app  # noqa: E402  (需要在 sys.path 设置之后导入)

DOCS_DIR = ROOT / "docs"
OUTPUT_FILE = DOCS_DIR / "API_REFERENCE.md"


# ---------------------------------------------------------------------------
# Markdown 生成函数
# ---------------------------------------------------------------------------

def _ref_name(ref: str) -> str:
    """从 $ref 路径提取 schema 名称，例如 '#/components/schemas/Foo' → 'Foo'。"""
    return ref.split("/")[-1]


def _type_str(schema: dict, components: dict) -> str:
    """将 OpenAPI schema 片段转换为可读类型字符串。"""
    if "$ref" in schema:
        return _ref_name(schema["$ref"])
    t = schema.get("type", "")
    fmt = schema.get("format", "")
    if t == "array":
        items = schema.get("items", {})
        return f"array[{_type_str(items, components)}]"
    if t == "object":
        return "object"
    if fmt:
        return f"{t}({fmt})"
    return t or "any"


def _render_schema_table(schema: dict, components: dict, indent: int = 0) -> list[str]:
    """将 request/response schema 渲染为 Markdown 表格行。"""
    lines: list[str] = []
    prefix = "  " * indent

    if "$ref" in schema:
        ref_name = _ref_name(schema["$ref"])
        resolved = components.get("schemas", {}).get(ref_name, {})
        return _render_schema_table(resolved, components, indent)

    props = schema.get("properties", {})
    required_fields = set(schema.get("required", []))

    if not props:
        return lines

    for field, field_schema in props.items():
        required_mark = "✓" if field in required_fields else ""
        type_label = _type_str(field_schema, components)
        description = field_schema.get("description", field_schema.get("title", ""))
        default = field_schema.get("default", "")
        default_str = f"`{default}`" if default != "" else ""
        lines.append(
            f"| {prefix}{field} | {type_label} | {required_mark} | {default_str} | {description} |"
        )
    return lines


def _render_endpoint(path: str, method: str, operation: dict, components: dict) -> list[str]:
    lines: list[str] = []

    operation_id = operation.get("operationId", "")
    summary = operation.get("summary", operation_id)
    description = operation.get("description", "")
    tags = ", ".join(operation.get("tags", []))

    lines.append(f"### `{method.upper()} {path}`")
    if summary:
        lines.append(f"\n**{summary}**")
    if description:
        lines.append(f"\n{description}")
    if tags:
        lines.append(f"\n> Tags: `{tags}`")
    lines.append("")

    # Path/Query 参数
    params = operation.get("parameters", [])
    if params:
        lines.append("**参数**\n")
        lines.append("| 名称 | 位置 | 类型 | 必填 | 说明 |")
        lines.append("|------|------|------|------|------|")
        for p in params:
            p_name = p.get("name", "")
            p_in = p.get("in", "")
            p_required = "✓" if p.get("required", False) else ""
            p_schema = p.get("schema", {})
            p_type = _type_str(p_schema, components)
            p_desc = p.get("description", "")
            lines.append(f"| `{p_name}` | {p_in} | {p_type} | {p_required} | {p_desc} |")
        lines.append("")

    # Request Body
    req_body = operation.get("requestBody", {})
    if req_body:
        lines.append("**请求体**\n")
        content = req_body.get("content", {})
        for media_type, media_schema in content.items():
            schema = media_schema.get("schema", {})
            lines.append(f"Content-Type: `{media_type}`\n")
            table_rows = _render_schema_table(schema, components)
            if table_rows:
                lines.append("| 字段 | 类型 | 必填 | 默认值 | 说明 |")
                lines.append("|------|------|------|--------|------|")
                lines.extend(table_rows)
        lines.append("")

    # Responses
    responses = operation.get("responses", {})
    if responses:
        lines.append("**响应**\n")
        for status_code, resp in responses.items():
            resp_desc = resp.get("description", "")
            lines.append(f"- **{status_code}**: {resp_desc}")
        lines.append("")

    return lines


def generate_markdown(openapi: dict) -> str:
    """将 OpenAPI dict 转换为完整 Markdown 文档字符串。"""
    components = openapi.get("components", {})
    info = openapi.get("info", {})
    title = info.get("title", "API Reference")
    version = info.get("version", "")
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")

    md_lines: list[str] = [
        f"# {title} API 参考",
        "",
        f"- 版本: `{version}`",
        f"- 生成时间(UTC): `{now_utc}`",
        "- 来源: FastAPI OpenAPI (`app.main:app.openapi()`) 自动生成",
        "",
        "## 更新方式",
        "",
        "每次接口变更后执行：",
        "",
        "```bash",
        "python scripts/generate_api_docs.py",
        "```",
        "",
        "## 基础地址说明",
        "",
        "- 文档示例默认直连后端：`http://127.0.0.1:8000`",
        "- 若通过网关并暴露前缀 `/ai-api`，外部访问通常是：`http://<gateway-host>/ai-api`",
        "- 服务已内置兼容别名（`app.external_prefix_aliases`），默认包含 `/ai-api`。",
        "  在未配置网关改写时，也可直接访问 `/ai-api/api/v1/*` 与 `/ai-api/chat/*`。",
        "",
        "常见两种网关转发方式：",
        "",
        "1. 网关会去掉前缀再转发到后端（推荐）",
        "",
        "- 外部调用：`POST http://<gateway-host>/ai-api/api/v1/chat/completions`",
        "- 后端实际收到：`POST /api/v1/chat/completions`",
        "",
        "2. 网关不去掉前缀，原样转发",
        "",
        "---",
        "",
        "## 接口列表",
        "",
    ]

    # 按 tag 分组
    tag_sections: dict[str, list[str]] = {}

    for path, path_item in openapi.get("paths", {}).items():
        for method, operation in path_item.items():
            if method.lower() not in {"get", "post", "put", "patch", "delete", "options", "head"}:
                continue
            if not isinstance(operation, dict):
                continue
            tags = operation.get("tags", ["其他"])
            tag = tags[0] if tags else "其他"
            if tag not in tag_sections:
                tag_sections[tag] = []
            tag_sections[tag].extend(_render_endpoint(path, method, operation, components))
            tag_sections[tag].append("---")
            tag_sections[tag].append("")

    for tag, section_lines in tag_sections.items():
        md_lines.append(f"## {tag}")
        md_lines.append("")
        md_lines.extend(section_lines)

    return "\n".join(md_lines) + "\n"


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def main() -> None:
    openapi_schema = app.openapi()
    markdown = generate_markdown(openapi_schema)

    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_FILE.write_text(markdown, encoding="utf-8")
    print(f"[generate_api_docs] 已生成 {OUTPUT_FILE} ({len(markdown)} 字符)")


if __name__ == "__main__":
    main()
