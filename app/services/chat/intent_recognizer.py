from __future__ import annotations

import os
import pickle
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.core.config import settings
from app.services.chat.llm_gateway import llm_gateway

IntentLabel = Literal[
    "knowledge_query",
    "tool_use",
    "pandas_analyzer",
    "general_chat",
    "knowledge_base_management",
    "system_help",
]


@dataclass
class IntentResult:
    intent: IntentLabel
    confidence: float
    source: str


class IntentRecognizer:
    def __init__(self) -> None:
        self._model = None
        model_path = os.getenv("INTENT_MODEL_PATH", "").strip()
        if model_path:
            path = Path(model_path)
            if path.exists():
                try:
                    with path.open("rb") as f:
                        self._model = pickle.load(f)
                except Exception:
                    self._model = None

    def recognize(self, *, question: str, has_kb: bool, has_dataset: bool) -> IntentResult:
        question_lc = question.lower()

        llm_result = self._llm_route(question=question, has_kb=has_kb, has_dataset=has_dataset)
        if llm_result is not None:
            return llm_result

        # 1) Optional sklearn inference.
        if self._model is not None:
            try:
                pred = self._model.predict([question])[0]
                confidence = 0.7
                if hasattr(self._model, "predict_proba"):
                    probs = self._model.predict_proba([question])[0]
                    confidence = float(max(probs))
                intent = self._normalize_label(str(pred), has_kb=has_kb, has_dataset=has_dataset)
                return IntentResult(intent=intent, confidence=round(confidence, 4), source="sklearn")
            except Exception:
                pass

        # 0) 显式知识库方向词 —— 最高优先级规则。
        kb_signal_keywords = [
            "从知识库",
            "知识库中",
            "文档中",
            "资料中",
            "上传的文件",
            "上传文件",
            "按文档",
            "根据知识库",
            "知识库里",
            "文件中",
        ]
        if any(k in question_lc for k in kb_signal_keywords):
            return IntentResult(intent="knowledge_query", confidence=0.99, source="rule")

        # 2) Rule fallback.
        kb_manage_keywords = [
            "新增知识库",
            "创建知识库",
            "删除知识库",
            "修改知识库",
            "管理知识库",
            "上传文档",
            "导入文档",
            "重建索引",
            "删除文档",
            "知识库管理",
        ]
        help_keywords = [
            "帮助",
            "怎么用",
            "如何使用",
            "使用说明",
            "功能介绍",
            "系统说明",
            "接口文档",
            "调用示例",
            "权限",
        ]
        pandas_keywords = ["统计", "均值", "分组", "group by", "count", "mean", "sum", "同比", "环比"]
        tool_keywords = [
            "工具",
            "调用",
            "执行",
            "运行",
            "代码",
            "python",
            "pandas",
            "分析数据",
            "图表",
            "plot",
            "chart",
        ]

        if any(k in question_lc for k in [kw.lower() for kw in kb_manage_keywords]):
            return IntentResult(intent="knowledge_base_management", confidence=0.95, source="rule")

        if any(k in question_lc for k in [kw.lower() for kw in help_keywords]):
            return IntentResult(intent="system_help", confidence=0.92, source="rule")

        if has_dataset and any(k in question_lc for k in [kw.lower() for kw in pandas_keywords]):
            return IntentResult(intent="pandas_analyzer", confidence=0.88, source="rule")

        if any(k in question_lc for k in [kw.lower() for kw in tool_keywords]):
            return IntentResult(intent="tool_use", confidence=0.86, source="rule")

        if has_kb:
            return IntentResult(intent="knowledge_query", confidence=0.8, source="rule")

        return IntentResult(intent="general_chat", confidence=0.75, source="rule")

    def _llm_route(self, *, question: str, has_kb: bool, has_dataset: bool) -> IntentResult | None:
        if not llm_gateway.enabled:
            return None

        try:
            prompt = [
                {
                    "role": "system",
                    "content": (
                        "你是意图路由器。"
                        "只能输出一个标签，不要解释：knowledge_query、tool_use、general_chat、"
                        "knowledge_base_management、system_help、pandas_analyzer。"
                        f"可用条件：has_kb={has_kb}, has_dataset={has_dataset}。"
                        "如果用户提到运行分析/执行工具/代码，优先 tool_use；"
                        "如果是知识检索、信息查询或介绍类问题，且 has_kb=True，优先 knowledge_query；"
                        "general_chat 仅用于闲聊或无法归类的请求。"
                    ),
                },
                {"role": "user", "content": question},
            ]
            label = llm_gateway.generate(
                prompt,
                model=settings.chat.routing_model,
                temperature=0,
            ).strip().lower()

            if not label or label.startswith("当前未配置外部 llm"):
                return None

            for candidate in [
                "knowledge_query",
                "tool_use",
                "general_chat",
                "knowledge_base_management",
                "system_help",
                "pandas_analyzer",
            ]:
                if candidate in label:
                    intent = self._normalize_label(candidate, has_kb=has_kb, has_dataset=has_dataset)
                    return IntentResult(intent=intent, confidence=0.9, source="llm")
            return None
        except Exception:
            return None

    def _normalize_label(self, label: str, *, has_kb: bool, has_dataset: bool) -> IntentLabel:
        value = label.strip().lower()
        if value not in {
            "knowledge_query",
            "tool_use",
            "pandas_analyzer",
            "general_chat",
            "knowledge_base_management",
            "system_help",
        }:
            return "knowledge_query" if has_kb else "general_chat"
        if value == "pandas_analyzer" and not has_dataset:
            return "general_chat"
        if value == "knowledge_query" and not has_kb:
            return "general_chat"
        # 有知识库时 general_chat 与规则回退一致，改为 knowledge_query
        # （知识库QA平台的默认行为：有文档则先查文档）
        if value == "general_chat" and has_kb:
            return "knowledge_query"
        return value  # type: ignore[return-value]


intent_recognizer = IntentRecognizer()
