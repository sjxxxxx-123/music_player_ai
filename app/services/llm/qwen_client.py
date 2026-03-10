from __future__ import annotations

import os

from openai import (
    APIError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    BadRequestError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
)


class LLMServiceError(Exception):
    def __init__(self, message: str, status_code: int = 500) -> None:
        self.message = message
        self.status_code = status_code
        super().__init__(message)


class QwenAsyncClient:
    def __init__(self) -> None:
        self._api_key = os.getenv("QWEN_API_KEY")
        self._base_url = os.getenv(
            "QWEN_BASE_URL",
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
        )
        self._default_model = os.getenv("QWEN_MODEL", "qwen-3.5-plus")
        self._client: AsyncOpenAI | None = None

    def _ensure_client(self) -> AsyncOpenAI:
        if not self._api_key:
            raise LLMServiceError("未配置 Qwen API Key，请在 .env 中设置 QWEN_API_KEY。", status_code=500)

        if self._client is None:
            self._client = AsyncOpenAI(api_key=self._api_key, base_url=self._base_url)
        return self._client

    async def get_streaming_response(
        self,
        *,
        messages: list[dict],
        stream: bool = True,
        model: str | None = None,
        temperature: float | None = 0.2,
        max_tokens: int | None = None,
        tools: list[dict] | None = None,
    ):
        client = self._ensure_client()

        payload: dict = {
            "model": model or self._default_model,
            "messages": messages,
            "stream": stream,
        }

        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if tools:
            payload["tools"] = tools

        try:
            return await client.chat.completions.create(**payload)
        except APITimeoutError as exc:
            raise LLMServiceError("模型服务请求超时，请稍后重试。", status_code=504) from exc
        except AuthenticationError as exc:
            raise LLMServiceError("模型服务认证失败，请检查 API Key 是否有效。", status_code=401) from exc
        except PermissionDeniedError as exc:
            raise LLMServiceError("当前账号无权访问该模型，请检查百炼权限配置。", status_code=403) from exc
        except RateLimitError as exc:
            message = str(exc).lower()
            if "insufficient" in message or "quota" in message or "balance" in message:
                raise LLMServiceError("模型服务额度不足，请充值或调整配额。", status_code=402) from exc
            raise LLMServiceError("请求过于频繁，请稍后再试。", status_code=429) from exc
        except BadRequestError as exc:
            message = str(exc).lower()
            if "api key" in message or "invalid_api_key" in message or "incorrect api key" in message:
                raise LLMServiceError("API Key 无效，请检查 .env 配置。", status_code=401) from exc
            raise LLMServiceError("请求参数不合法，请检查 messages/tools 格式。", status_code=400) from exc
        except NotFoundError as exc:
            message = str(exc).lower()
            if "model" in message:
                raise LLMServiceError(
                    "模型不存在或当前账号无权限访问，请在 .env 中更换 QWEN_MODEL。",
                    status_code=404,
                ) from exc
            raise LLMServiceError("请求资源不存在，请检查接口路径与参数。", status_code=404) from exc
        except APIError as exc:
            raise LLMServiceError("模型服务暂时不可用，请稍后再试。", status_code=502) from exc


qwen_async_client = QwenAsyncClient()
