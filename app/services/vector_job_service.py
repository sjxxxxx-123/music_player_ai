from __future__ import annotations

import threading
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.models.document import Document
from app.models.knowledge_base import KnowledgeBase
from app.services import document_service

_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _set_job(job_id: str, **updates: Any) -> None:
    with _LOCK:
        job = _JOBS.get(job_id)
        if not job:
            return
        job.update(updates)
        job["updated_at"] = _now_iso()


def _create_job(*, job_type: str, requested_by: int, payload: dict[str, Any]) -> dict[str, Any]:
    job_id = f"vecjob_{uuid4().hex}"
    now = _now_iso()
    job = {
        "job_id": job_id,
        "job_type": job_type,
        "status": "pending",
        "progress": 0,
        "message": "任务已创建",
        "error": None,
        "requested_by": requested_by,
        "payload": payload,
        "result": {},
        "created_at": now,
        "updated_at": now,
        "finished_at": None,
    }
    with _LOCK:
        _JOBS[job_id] = job
    return deepcopy(job)


def get_job(job_id: str) -> dict[str, Any] | None:
    with _LOCK:
        job = _JOBS.get(job_id)
        return deepcopy(job) if job else None


def _complete_job(job_id: str, *, result: dict[str, Any]) -> None:
    _set_job(
        job_id,
        status="success",
        progress=100,
        message="任务完成",
        result=result,
        finished_at=_now_iso(),
    )


def _fail_job(job_id: str, *, message: str) -> None:
    _set_job(
        job_id,
        status="failed",
        message="任务失败",
        error=message,
        finished_at=_now_iso(),
    )


def _start_thread(target, *args) -> None:
    worker = threading.Thread(target=target, args=args, daemon=True)
    worker.start()


def _upload_job_worker(job_id: str, kb_id: int, filename: str, data: bytes, chunk_size: int, chunk_overlap: int) -> None:
    _set_job(job_id, status="running", progress=5, message="开始校验文件")
    db = SessionLocal()
    doc: Document | None = None

    try:
        max_bytes = settings.upload.max_file_size_mb * 1024 * 1024
        if len(data) > max_bytes:
            raise ValueError(f"文件超过大小限制（最大 {settings.upload.max_file_size_mb} MB）")

        ext = document_service._ext(filename)
        allowed = {e.lower() for e in settings.upload.allowed_extensions}
        if ext not in allowed:
            raise ValueError(f"不支持的文件类型 .{ext}，允许：{', '.join(sorted(allowed))}")

        kb = db.get(KnowledgeBase, kb_id)
        if kb is None:
            raise ValueError("知识库不存在")

        content_hash = document_service._sha256(data)
        existing = db.scalar(
            select(Document).where(
                Document.content_hash == content_hash,
                Document.knowledge_base_id == kb_id,
            )
        )
        if existing is not None:
            raise ValueError("该文档已存在于当前知识库中（内容相同）")

        _set_job(job_id, progress=20, message="保存文件")
        saved_path = document_service._save_file(kb_id, filename, data)

        _set_job(job_id, progress=35, message="解析文档")
        raw_text = document_service.parse_document(str(saved_path), filename)

        doc = Document(
            knowledge_base_id=kb_id,
            title=Path(filename).stem,
            file_path=str(saved_path),
            content_hash=content_hash,
            status="processing",
        )
        db.add(doc)
        db.commit()
        db.refresh(doc)

        _set_job(job_id, progress=55, message="文档分块", result={"document_id": doc.id})
        chunks = document_service._split_text(
            raw_text,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )

        _set_job(job_id, progress=75, message="生成并写入向量")
        document_service._embed_and_store(
            collection_name=kb.chroma_collection_name,
            doc_id=doc.id,
            filename=filename,
            file_path=str(saved_path),
            chunks=chunks,
        )

        doc.status = "indexed"
        db.add(doc)
        db.commit()
        db.refresh(doc)

        _complete_job(
            job_id,
            result={
                "document_id": doc.id,
                "knowledge_base_id": kb_id,
                "chunk_count": len(chunks),
                "status": doc.status,
            },
        )
    except Exception as exc:
        if doc is not None:
            doc.status = "error"
            db.add(doc)
            db.commit()
        _fail_job(job_id, message=str(exc))
    finally:
        db.close()


def create_upload_job(
    *,
    kb_id: int,
    filename: str,
    data: bytes,
    chunk_size: int,
    chunk_overlap: int,
    requested_by: int,
) -> dict[str, Any]:
    job = _create_job(
        job_type="upload_index",
        requested_by=requested_by,
        payload={
            "knowledge_base_id": kb_id,
            "filename": filename,
            "chunk_size": chunk_size,
            "chunk_overlap": chunk_overlap,
        },
    )
    _start_thread(_upload_job_worker, job["job_id"], kb_id, filename, data, chunk_size, chunk_overlap)
    return job


def _reindex_job_worker(job_id: str, kb_id: int, document_id: int | None) -> None:
    _set_job(job_id, status="running", progress=5, message="读取文档列表")
    db = SessionLocal()

    try:
        kb = db.get(KnowledgeBase, kb_id)
        if kb is None:
            raise ValueError("知识库不存在")

        stmt = select(Document).where(Document.knowledge_base_id == kb_id)
        if document_id is not None:
            stmt = stmt.where(Document.id == document_id)
        docs = list(db.scalars(stmt).all())
        if not docs:
            raise ValueError("未找到可重建向量的文档")

        total = len(docs)
        success = 0
        failed = 0

        for idx, doc in enumerate(docs, start=1):
            base_progress = 10 + int((idx - 1) / total * 80)
            _set_job(job_id, progress=base_progress, message=f"重建文档 {idx}/{total}", result={"current_document_id": doc.id})
            try:
                source_path = Path(doc.file_path)
                if not source_path.exists() or not source_path.is_file():
                    raise ValueError("源文件不存在")

                raw_text = document_service.parse_document(str(source_path), source_path.name)
                chunks = document_service._split_text(raw_text)
                document_service._delete_doc_vectors(kb.chroma_collection_name, doc.id)
                document_service._embed_and_store(
                    collection_name=kb.chroma_collection_name,
                    doc_id=doc.id,
                    filename=source_path.name,
                    file_path=str(source_path),
                    chunks=chunks,
                )
                doc.status = "indexed"
                success += 1
            except Exception:
                doc.status = "error"
                failed += 1
            finally:
                db.add(doc)
                db.commit()

        _complete_job(
            job_id,
            result={
                "knowledge_base_id": kb_id,
                "document_id": document_id,
                "total_documents": total,
                "success_documents": success,
                "failed_documents": failed,
            },
        )
    except Exception as exc:
        _fail_job(job_id, message=str(exc))
    finally:
        db.close()


def create_reindex_job(
    *,
    kb_id: int,
    document_id: int | None,
    requested_by: int,
) -> dict[str, Any]:
    job = _create_job(
        job_type="reindex",
        requested_by=requested_by,
        payload={"knowledge_base_id": kb_id, "document_id": document_id},
    )
    _start_thread(_reindex_job_worker, job["job_id"], kb_id, document_id)
    return job


def _optimize_job_worker(
    job_id: str,
    kb_id: int,
    document_id: int | None,
    normalize_vectors: bool,
    dedupe_mode: str,
    similarity_threshold: float,
    max_scan: int,
    sample_group_limit: int,
) -> None:
    _set_job(job_id, status="running", progress=5, message="开始优化任务")
    db = SessionLocal()

    try:
        kb = db.get(KnowledgeBase, kb_id)
        if kb is None:
            raise ValueError("知识库不存在")

        _set_job(job_id, progress=20, message="分析向量与重复文本")
        result = document_service.optimize_vectors(
            db,
            knowledge_base_id=kb_id,
            document_id=document_id,
            normalize_vectors=normalize_vectors,
            dedupe_mode=dedupe_mode,
            similarity_threshold=similarity_threshold,
            max_scan=max_scan,
            sample_group_limit=sample_group_limit,
        )

        _set_job(job_id, progress=95, message="写入优化结果")
        _complete_job(job_id, result=result)
    except Exception as exc:
        _fail_job(job_id, message=str(exc))
    finally:
        db.close()


def create_optimize_job(
    *,
    kb_id: int,
    document_id: int | None,
    normalize_vectors: bool,
    dedupe_mode: str,
    similarity_threshold: float,
    max_scan: int,
    sample_group_limit: int,
    requested_by: int,
) -> dict[str, Any]:
    job = _create_job(
        job_type="optimize",
        requested_by=requested_by,
        payload={
            "knowledge_base_id": kb_id,
            "document_id": document_id,
            "normalize_vectors": normalize_vectors,
            "dedupe_mode": dedupe_mode,
            "similarity_threshold": similarity_threshold,
            "max_scan": max_scan,
            "sample_group_limit": sample_group_limit,
        },
    )
    _start_thread(
        _optimize_job_worker,
        job["job_id"],
        kb_id,
        document_id,
        normalize_vectors,
        dedupe_mode,
        similarity_threshold,
        max_scan,
        sample_group_limit,
    )
    return job
