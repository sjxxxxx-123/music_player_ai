from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.chroma import get_chroma_client
from app.models.knowledge_base import KnowledgeBase
from app.schemas.chat import SourceItem


def _distance_to_score(distance: float) -> float:
    return max(0.0, 1.0 - float(distance))


def retrieve_knowledge_sources(
    db: Session,
    query: str,
    knowledge_base_id: int,
    top_k: int,
    score_threshold: float,
) -> list[SourceItem]:
    kb = db.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        return []

    chroma = get_chroma_client()
    collection = chroma.get_or_create_collection(name=kb.chroma_collection_name)
    rows: dict[str, Any] = collection.query(query_texts=[query], n_results=top_k)

    documents = rows.get("documents", [[]])[0]
    distances = rows.get("distances", [[]])[0]
    metadatas = rows.get("metadatas", [[]])[0]
    ids = rows.get("ids", [[]])[0]

    sources: list[SourceItem] = []
    for idx, content in enumerate(documents):
        distance = float(distances[idx]) if idx < len(distances) else 1.0
        score = _distance_to_score(distance)
        if score < score_threshold:
            continue

        metadata = metadatas[idx] if idx < len(metadatas) and metadatas[idx] else {}
        source_id = str(ids[idx]) if idx < len(ids) else f"chunk-{idx}"

        sources.append(
            SourceItem(
                id=source_id,
                score=round(score, 4),
                content=content,
                metadata=metadata,
            )
        )

    return sources
