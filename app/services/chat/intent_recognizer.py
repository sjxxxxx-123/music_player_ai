from __future__ import annotations

import os
import pickle
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

IntentLabel = Literal[
    "knowledge_query",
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

        if any(k in question_lc for k in [kw.lower() for kw in kb_manage_keywords]):
            return IntentResult(intent="knowledge_base_management", confidence=0.95, source="rule")

        if any(k in question_lc for k in [kw.lower() for kw in help_keywords]):
            return IntentResult(intent="system_help", confidence=0.92, source="rule")

        if has_dataset and any(k in question_lc for k in [kw.lower() for kw in pandas_keywords]):
            return IntentResult(intent="pandas_analyzer", confidence=0.88, source="rule")

        if has_kb:
            return IntentResult(intent="knowledge_query", confidence=0.8, source="rule")

        return IntentResult(intent="general_chat", confidence=0.75, source="rule")

    def _normalize_label(self, label: str, *, has_kb: bool, has_dataset: bool) -> IntentLabel:
        value = label.strip().lower()
        if value not in {
            "knowledge_query",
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
        return value  # type: ignore[return-value]


intent_recognizer = IntentRecognizer()
