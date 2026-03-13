from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import Any

import httpx

from app.core.config import settings

_ALLOWED_SUFFIXES = {".wav", ".mp3", ".m4a", ".webm", ".ogg", ".flac"}
_MIME_BY_SUFFIX = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".webm": "audio/webm",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
}
_INLINE_AUDIO_LIMIT_MB = 7
_LANGUAGE_ALIASES = {
    "chinese": "zh",
    "zh-cn": "zh",
    "zh_cn": "zh",
    "mandarin": "zh",
    "english": "en",
}

_DEFAULT_COMPOSITION_AUDIO_MODEL = "qwen-audio-turbo-latest"


class ASRServiceError(Exception):
    def __init__(self, message: str, status_code: int = 500) -> None:
        self.message = message
        self.status_code = status_code
        super().__init__(message)


def _ensure_audio_file(filename: str, file_bytes: bytes) -> None:
    suffix = Path(filename).suffix.lower()
    if suffix not in _ALLOWED_SUFFIXES:
        raise ASRServiceError(
            "不支持的音频格式，请上传 wav/mp3/m4a/webm/ogg/flac。",
            status_code=400,
        )

    max_size_mb = min(settings.asr.max_audio_size_mb, _INLINE_AUDIO_LIMIT_MB)
    max_size = max_size_mb * 1024 * 1024
    if len(file_bytes) > max_size:
        raise ASRServiceError(
            f"音频文件超过限制（{max_size_mb}MB）。",
            status_code=413,
        )


def _normalize_language(language: str | None) -> str | None:
    if language is None:
        return None
    normalized = language.strip().lower()
    if not normalized:
        return None
    return _LANGUAGE_ALIASES.get(normalized, normalized)


def _resolve_dashscope_native_base(base_url: str | None) -> str:
    value = (base_url or "https://dashscope.aliyuncs.com/compatible-mode/v1").rstrip("/")
    if value.endswith("/compatible-mode/v1"):
        return value[: -len("/compatible-mode/v1")] + "/api/v1"
    if value.endswith("/compatible-mode"):
        return value[: -len("/compatible-mode")] + "/api/v1"
    return value


def _build_data_uri(filename: str, file_bytes: bytes, content_type: str | None) -> str:
    suffix = Path(filename).suffix.lower()
    mime = content_type or _MIME_BY_SUFFIX.get(suffix) or "application/octet-stream"
    encoded = base64.b64encode(file_bytes).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _extract_transcript_text(data: dict[str, Any]) -> str:
    output = data.get("output")
    if not isinstance(output, dict):
        return ""
    choices = output.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    message = (choices[0] or {}).get("message")
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""

    texts: list[str] = []
    for item in content:
        if isinstance(item, str):
            value = item.strip()
            if value:
                texts.append(value)
            continue
        if not isinstance(item, dict):
            continue
        value = item.get("text")
        if isinstance(value, str) and value.strip():
            texts.append(value.strip())
    return "\n".join(texts).strip()


def _get_error_message(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    message = payload.get("message")
    if isinstance(message, str) and message.strip():
        return message.strip()
    code = payload.get("code")
    if isinstance(code, str) and code.strip():
        return code.strip()
    return ""


def _resolve_audio_credentials(*, prefer_qwen: bool) -> tuple[str | None, str | None]:
    qwen_api_key = os.getenv("QWEN_API_KEY")
    qwen_base_url = os.getenv("QWEN_BASE_URL")
    asr_api_key = os.getenv("ASR_API_KEY")
    asr_base_url = os.getenv("ASR_BASE_URL")

    if prefer_qwen:
        return qwen_api_key or asr_api_key, qwen_base_url or asr_base_url
    return asr_api_key or qwen_api_key, asr_base_url or qwen_base_url


async def transcribe_audio(
    *,
    filename: str,
    file_bytes: bytes,
    content_type: str | None = None,
    language: str | None = None,
) -> dict:
    _ensure_audio_file(filename, file_bytes)

    api_key = os.getenv("ASR_API_KEY") or os.getenv("QWEN_API_KEY")
    base_url = os.getenv("ASR_BASE_URL") or os.getenv("QWEN_BASE_URL")
    model = os.getenv("ASR_MODEL") or settings.asr.model

    if not api_key:
        raise ASRServiceError("未配置 ASR_API_KEY 或 QWEN_API_KEY。", status_code=500)

    language = _normalize_language(language)
    endpoint_base = _resolve_dashscope_native_base(base_url)
    endpoint = f"{endpoint_base}/services/aigc/multimodal-generation/generation"
    payload = {
        "model": model,
        "input": {
            "messages": [
                {
                    "role": "user",
                    "content": [{"audio": _build_data_uri(filename, file_bytes, content_type)}],
                }
            ]
        },
    }

    try:
        async with httpx.AsyncClient(timeout=90) as client:
            response = await client.post(
                endpoint,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
        data = response.json() if response.content else {}
        if response.status_code >= 400:
            detail = _get_error_message(data)
            detail_lower = detail.lower()
            if response.status_code == 401:
                raise ASRServiceError("ASR 服务认证失败，请检查 Key。", status_code=401)
            if response.status_code == 403:
                raise ASRServiceError("当前账号无权访问 ASR 模型，请检查模型权限。", status_code=403)
            if response.status_code == 404:
                raise ASRServiceError(
                    "ASR 模型不存在或当前模型不支持该接入方式，请检查 ASR_MODEL。",
                    status_code=404,
                )
            if response.status_code == 429:
                if "insufficient" in detail_lower or "quota" in detail_lower or "balance" in detail_lower:
                    raise ASRServiceError("ASR 额度不足，请充值或调整配额。", status_code=402)
                raise ASRServiceError("ASR 请求频率过高，请稍后重试。", status_code=429)
            if response.status_code >= 500:
                raise ASRServiceError(
                    f"ASR 服务暂时不可用，请稍后重试。上游信息：{detail or 'internal error'}",
                    status_code=502,
                )
            raise ASRServiceError(
                f"音频参数不合法或模型不支持该格式：{detail or 'bad request'}",
                status_code=400,
            )

        text = _extract_transcript_text(data)
        if not text:
            raise ASRServiceError("语音识别结果为空，请更换音频后重试。", status_code=422)

        return {
            "text": text,
            "model": model,
            "language": language,
        }
    except httpx.TimeoutException as exc:
        raise ASRServiceError("ASR 服务请求超时，请稍后重试。", status_code=504) from exc
    except httpx.RequestError as exc:
        raise ASRServiceError(
            "ASR 上游连接失败，请检查 ASR_BASE_URL、网络或代理设置。",
            status_code=502,
        ) from exc


async def analyze_reference_audio(
    *,
    filename: str,
    file_bytes: bytes,
    content_type: str | None = None,
) -> dict[str, Any]:
    """分析参考音频，输出作曲相关的结构化 markdown 文本。"""
    _ensure_audio_file(filename, file_bytes)

    api_key, base_url = _resolve_audio_credentials(prefer_qwen=True)
    model = os.getenv("COMPOSITION_AUDIO_MODEL") or _DEFAULT_COMPOSITION_AUDIO_MODEL

    if not api_key:
        raise ASRServiceError("未配置 QWEN_API_KEY 或 ASR_API_KEY。", status_code=500)

    endpoint_base = _resolve_dashscope_native_base(base_url)
    endpoint = f"{endpoint_base}/services/aigc/multimodal-generation/generation"
    prompt = (
        "请分析这段音乐demo，并严格使用中文 Markdown 输出：\n"
        "1) `## Demo 分析概览`：调性、拍号、速度（BPM）、情绪\n"
        "2) `## 主要和弦`：列出常见和弦\n"
        "3) `## Roman Numeral 走向`：给出常见走向\n"
        "4) `## 常见旋律音程`：给出主要音程\n"
        "5) `## 作曲建议`：给出可执行建议\n"
        "若无法确定某项，请写“未知”并继续分析其余项。"
    )

    payload = {
        "model": model,
        "input": {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"text": prompt},
                        {"audio": _build_data_uri(filename, file_bytes, content_type)},
                    ],
                }
            ]
        },
    }

    try:
        async with httpx.AsyncClient(timeout=90) as client:
            response = await client.post(
                endpoint,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
        data = response.json() if response.content else {}

        if response.status_code >= 400:
            detail = _get_error_message(data)
            if response.status_code == 401:
                raise ASRServiceError("音频分析服务认证失败，请检查 API Key。", status_code=401)
            if response.status_code == 403:
                raise ASRServiceError("当前账号无权访问音频分析模型，请检查模型权限。", status_code=403)
            if response.status_code == 404:
                raise ASRServiceError("音频分析模型不可用，请检查 COMPOSITION_AUDIO_MODEL。", status_code=404)
            if response.status_code == 429:
                raise ASRServiceError("音频分析请求过于频繁，请稍后重试。", status_code=429)
            if response.status_code >= 500:
                raise ASRServiceError("音频分析服务暂时不可用，请稍后重试。", status_code=502)
            raise ASRServiceError(
                f"音频分析失败：{detail or 'bad request'}",
                status_code=400,
            )

        analysis_text = _extract_transcript_text(data)
        if not analysis_text:
            raise ASRServiceError("音频分析结果为空，请更换音频后重试。", status_code=422)

        return {
            "analysis_markdown": analysis_text,
            "model": model,
        }
    except httpx.TimeoutException as exc:
        raise ASRServiceError("音频分析请求超时，请稍后重试。", status_code=504) from exc
    except httpx.RequestError as exc:
        raise ASRServiceError(
            "音频分析上游连接失败，请检查网络或模型网关设置。",
            status_code=502,
        ) from exc
