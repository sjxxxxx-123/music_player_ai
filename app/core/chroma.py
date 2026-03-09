from __future__ import annotations

from pathlib import Path

from chromadb import PersistentClient

from app.core.config import settings

_client: PersistentClient | None = None


def get_chroma_client() -> PersistentClient:
    global _client
    if _client is None:
        persist_path = Path(settings.vector_db.chroma_persist_path)
        persist_path.mkdir(parents=True, exist_ok=True)
        _client = PersistentClient(path=str(persist_path))
    return _client
