from __future__ import annotations

from pydantic import BaseModel


class ASRTranscribeResponse(BaseModel):
    text: str
    model: str
    provider: str = "openai-compatible"
    language: str | None = None
