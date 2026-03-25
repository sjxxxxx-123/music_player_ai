from __future__ import annotations

import logging
import os
from typing import Any

from openai import OpenAI

from app.services.chat.runtime_controls import run_with_timeout


class LLMGateway:
    def __init__(self) -> None:
        self._logger = logging.getLogger(__name__)
        self._api_key = os.getenv("OPENAI_API_KEY")
        self._base_url = os.getenv("OPENAI_BASE_URL")
        self._default_model = os.getenv("OPENAI_MODEL", "qwen3.5-plus")
        self._client = None

        if self._api_key:
            self._client = OpenAI(api_key=self._api_key, base_url=self._base_url)

    @staticmethod
    def _normalize_model_name(model: str | None) -> str | None:
        if model is None:
            return None
        normalized = model.strip()
        if not normalized:
            return None

        aliases = {
            "qwen-3.5-plus": "qwen3.5-plus",
        }
        return aliases.get(normalized, normalized)

    @property
    def enabled(self) -> bool:
        return self._client is not None

    def generate(
        self,
        messages: list[dict[str, str]],
        model: str | None = None,
        temperature: float = 0.2,
        timeout_seconds: int | None = None,
    ) -> str:
        if not self._client:
            # Fallback keeps the system functional even without external LLM credentials.
            user_text = ""
            for item in reversed(messages):
                if item.get("role") == "user":
                    user_text = item.get("content", "")
                    break
            return f"当前未配置外部 LLM。以下是基于规则的回复：\n\n{user_text}"

        resolved_model = self._normalize_model_name(model) or self._normalize_model_name(self._default_model)
        try:
            completion = run_with_timeout(
                lambda: self._client.chat.completions.create(
                    model=resolved_model,
                    messages=messages,
                    temperature=temperature,
                ),
                timeout_seconds=timeout_seconds,
                message="LLM generation timed out.",
            )
        except Exception:
            self._logger.exception(
                "LLM generation failed (model=%s, timeout_seconds=%s)",
                resolved_model,
                timeout_seconds,
            )
            raise
        return completion.choices[0].message.content or ""


llm_gateway = LLMGateway()
