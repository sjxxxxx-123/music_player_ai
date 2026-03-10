from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from app.core.config import BASE_DIR, settings
from app.services.chat.llm_gateway import llm_gateway
from app.services.chat.pandas_sandbox import SandboxError, run_pandas_code


class ToolExecutionError(ValueError):
    pass


def _normalize_tool_definition(item: dict[str, Any]) -> dict[str, Any] | None:
    name = str(item.get("name") or "").strip()
    description = str(item.get("description") or "").strip()
    args_schema = item.get("args_schema")
    if not name or not description or not isinstance(args_schema, dict):
        return None
    return {
        "name": name,
        "description": description,
        "args_schema": args_schema,
    }


class ToolRegistry:
    def __init__(self) -> None:
        self._registry_path = self._resolve_path(settings.chat.tools_registry_file)
        self._registry_path.parent.mkdir(parents=True, exist_ok=True)
        if not self._registry_path.exists():
            self._registry_path.write_text("tools: []\n", encoding="utf-8")
        self._tools: list[dict[str, Any]] = []
        self.reload()

    def _resolve_path(self, value: str) -> Path:
        path = Path(value)
        if path.is_absolute():
            return path
        return (BASE_DIR / path).resolve()

    def reload(self) -> None:
        raw = yaml.safe_load(self._registry_path.read_text(encoding="utf-8")) or {}
        rows = raw.get("tools", []) if isinstance(raw, dict) else []

        tools: list[dict[str, Any]] = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            normalized = _normalize_tool_definition(item)
            if normalized is not None:
                tools.append(normalized)

        if not any(item["name"] == "pandas_analyzer" for item in tools):
            tools.append(
                {
                    "name": "pandas_analyzer",
                    "description": "运行时数据分析工具，输入数据集引用和分析问题，返回结果摘要。",
                    "args_schema": {
                        "type": "object",
                        "properties": {
                            "dataset_ref": {"type": "string", "description": "数据集文件引用"},
                            "question": {"type": "string", "description": "分析问题"},
                        },
                        "required": ["dataset_ref", "question"],
                    },
                }
            )

        self._tools = sorted(tools, key=lambda row: row["name"])

    def list_tools(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._tools]

    def to_openai_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": item["name"],
                    "description": item["description"],
                    "parameters": item["args_schema"],
                },
            }
            for item in self._tools
        ]

    def has_tool(self, name: str) -> bool:
        return any(item["name"] == name for item in self._tools)

    def execute(
        self,
        *,
        name: str,
        arguments: dict[str, Any],
        question: str,
        dataset_ref: str | None,
        model: str,
        temperature: float,
    ) -> dict[str, Any]:
        if name == "pandas_analyzer":
            return self._execute_pandas(
                arguments=arguments,
                question=question,
                dataset_ref=dataset_ref,
                model=model,
                temperature=temperature,
            )

        raise ToolExecutionError(
            f"Tool '{name}' is registered but has no execution handler. "
            "Please implement a backend handler for this tool."
        )

    def _execute_pandas(
        self,
        *,
        arguments: dict[str, Any],
        question: str,
        dataset_ref: str | None,
        model: str,
        temperature: float,
    ) -> dict[str, Any]:
        resolved_dataset = str(arguments.get("dataset_ref") or dataset_ref or "").strip()
        if not resolved_dataset:
            raise ToolExecutionError("pandas_analyzer requires dataset_ref.")

        analysis_question = str(arguments.get("question") or question).strip() or question
        code_prompt = [
            {
                "role": "system",
                "content": (
                    "你是数据分析代码生成器。根据问题生成 pandas 代码，"
                    "输入 DataFrame 变量名固定为 df。必须把最终结果赋值给变量 result。"
                    "只输出 Python 代码，不要解释。"
                ),
            },
            {
                "role": "user",
                "content": f"问题：{analysis_question}",
            },
        ]

        generated_code = llm_gateway.generate(
            code_prompt,
            model=settings.chat.pandas_generation_model or model,
            temperature=min(temperature, 0.2),
        ).strip()

        if not generated_code or generated_code.startswith("当前未配置外部 LLM"):
            generated_code = (
                "result = {\n"
                "    'rows': int(df.shape[0]),\n"
                "    'columns': int(df.shape[1]),\n"
                "    'describe': df.describe(include='all').to_dict()\n"
                "}\n"
            )

        if generated_code.startswith("```"):
            lines = generated_code.splitlines()
            if lines:
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            generated_code = "\n".join(lines).strip()

        try:
            payload = run_pandas_code(dataset_ref=resolved_dataset, code=generated_code)
        except SandboxError as exc:
            raise ToolExecutionError(str(exc)) from exc

        markdown = (
            "## 工具执行结果（pandas_analyzer）\n"
            f"- 数据集: `{payload['dataset']['dataset_ref']}`\n"
            f"- 行数: {payload['dataset']['rows']}\n"
            f"- 列数: {payload['dataset']['columns']}\n\n"
            "### 输出\n"
            f"```\n{payload.get('result')}\n```"
        )

        return {
            "tool_name": "pandas_analyzer",
            "generated_code": generated_code,
            "result": payload.get("result"),
            "dataset": payload.get("dataset"),
            "stdout": payload.get("stdout"),
            "output_markdown": markdown,
        }



def parse_tool_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return {}
    return {}


tool_registry = ToolRegistry()
