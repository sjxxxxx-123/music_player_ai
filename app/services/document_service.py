"""文档上传、解析、分块与向量化服务。

支持格式：PDF / DOC / DOCX / CSV / XLSX / TXT / MD / MID / MIDI / MusicXML / MXL / XML / ABC
向量写入 Chroma，Document 记录写入关系数据库。
"""
from __future__ import annotations

import hashlib
import io
import re
import uuid
from datetime import datetime, timezone
from sqlalchemy import or_
from pathlib import Path
from typing import Any

from fastapi import UploadFile
from langchain_text_splitters import RecursiveCharacterTextSplitter
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.chroma import get_chroma_client
from app.core.config import BASE_DIR, settings
from app.models.document import Document
from app.models.knowledge_base import KnowledgeBase
from app.services.composition_service import extract_symbolic_music_text, is_supported_symbolic_file

# 上传文件落盘目录
_UPLOAD_DIR = BASE_DIR / "data" / "uploads"

# 每个分块的目标字符数（中文约 300~500 字/块）
_CHUNK_SIZE = 800
_CHUNK_OVERLAP = 100


# ---------------------------------------------------------------------------
# 内部工具函数
# ---------------------------------------------------------------------------

def _ext(filename: str) -> str:
    return Path(filename).suffix.lower().lstrip(".")


def _validate_upload(file: UploadFile) -> None:
    """校验文件大小与扩展名（安全边界层）。"""
    allowed = {e.lower() for e in settings.upload.allowed_extensions}
    ext = _ext(file.filename or "")
    if ext not in allowed:
        raise ValueError(f"不支持的文件类型 .{ext}，允许：{', '.join(sorted(allowed))}")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _save_file(kb_id: int, filename: str, data: bytes) -> Path:
    """将上传文件落盘，返回绝对路径。"""
    dest_dir = _UPLOAD_DIR / str(kb_id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^\w.\-]", "_", Path(filename).name)
    dest_path = dest_dir / safe_name
    # 若同名文件已存在（例如同名重传），追加短 UUID 区分
    if dest_path.exists():
        stem = Path(safe_name).stem
        suffix = Path(safe_name).suffix
        dest_path = dest_dir / f"{stem}_{uuid.uuid4().hex[:6]}{suffix}"
    dest_path.write_bytes(data)
    return dest_path


# ---------------------------------------------------------------------------
# 文档解析：Returns plain-text string
# ---------------------------------------------------------------------------

def _parse_pdf(data: bytes) -> str:
    try:
        import pypdf  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError("解析 PDF 需要安装 pypdf：pip install pypdf") from exc

    reader = pypdf.PdfReader(io.BytesIO(data))
    parts: list[str] = []
    for page in reader.pages:
        text = page.extract_text() or ""
        parts.append(text)
    return "\n\n".join(parts)


def _parse_docx(data: bytes) -> str:
    try:
        import docx  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError("解析 DOCX 需要安装 python-docx：pip install python-docx") from exc

    doc = docx.Document(io.BytesIO(data))
    return "\n\n".join(p.text for p in doc.paragraphs if p.text.strip())


def _extract_printable_lines(text: str) -> str:
    cleaned = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", text)
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    return "\n".join(lines)


def _parse_doc(data: bytes) -> str:
    """解析老式 .doc 文档。

    优先使用 olefile 读取 OLE 容器中的 WordDocument 流，并尝试从
    UTF-16LE 与 Latin-1 两种视角提取可读文本。
    """
    try:
        import olefile  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError("解析 DOC 需要安装 olefile：pip install olefile") from exc

    try:
        with olefile.OleFileIO(io.BytesIO(data)) as ole:
            if not ole.exists("WordDocument"):
                raise ValueError("DOC 文件缺少 WordDocument 流")
            raw = ole.openstream("WordDocument").read()
    except Exception as exc:
        raise ValueError(f"DOC 解析失败：{exc}") from exc

    utf16_candidate = _extract_printable_lines(raw.decode("utf-16le", errors="ignore"))
    ascii_chunks = re.findall(rb"[\x20-\x7e]{4,}", raw)
    ascii_candidate = _extract_printable_lines(
        "\n".join(chunk.decode("latin1", errors="ignore") for chunk in ascii_chunks)
    )

    def _score(content: str) -> int:
        return sum(ch.isalnum() or ("\u4e00" <= ch <= "\u9fff") for ch in content)

    picked = utf16_candidate if _score(utf16_candidate) >= _score(ascii_candidate) else ascii_candidate
    picked = picked.strip()
    if not picked:
        raise ValueError("DOC 文档未提取到可用文本")
    return picked


def _rows_to_text(rows: list[list[str]], *, sheet_name: str | None = None) -> str:
    body = "\n".join("\t".join(cell for cell in row) for row in rows if any(cell for cell in row))
    if not sheet_name:
        return body
    return f"### 工作表: {sheet_name}\n{body}"


def _parse_csv(data: bytes) -> str:
    try:
        import pandas as pd  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError("解析 CSV 需要安装 pandas：pip install pandas") from exc

    last_error: Exception | None = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "latin1"):
        try:
            df = pd.read_csv(
                io.BytesIO(data),
                dtype=str,
                encoding=encoding,
                keep_default_na=False,
                na_filter=False,
            )
            rows: list[list[str]] = [
                [str(col).strip() for col in df.columns],
                *[[str(value).strip() for value in row] for row in df.itertuples(index=False, name=None)],
            ]
            return _rows_to_text(rows)
        except Exception as exc:
            last_error = exc

    fallback = data.decode("utf-8", errors="ignore").strip()
    if fallback:
        return fallback
    raise ValueError(f"CSV 解析失败：{last_error}")


def _parse_xlsx(data: bytes) -> str:
    try:
        import pandas as pd  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError("解析 XLSX 需要安装 pandas 和 openpyxl") from exc

    workbook = pd.read_excel(io.BytesIO(data), sheet_name=None, dtype=str)
    if not workbook:
        return ""

    parts: list[str] = []
    for sheet_name, frame in workbook.items():
        frame = frame.fillna("")
        rows: list[list[str]] = [
            [str(col).strip() for col in frame.columns],
            *[[str(value).strip() for value in row] for row in frame.itertuples(index=False, name=None)],
        ]
        section = _rows_to_text(rows, sheet_name=str(sheet_name))
        if section.strip():
            parts.append(section)
    return "\n\n".join(parts)


def _parse_text(data: bytes) -> str:
    return data.decode("utf-8", errors="ignore")


def parse_document(filename: str, data: bytes) -> str:
    """根据扩展名分派解析器，返回纯文本。"""
    ext = _ext(filename)
    if ext == "xslx":
        ext = "xlsx"
    if is_supported_symbolic_file(filename):
        return extract_symbolic_music_text(filename, data)
    if ext == "pdf":
        return _parse_pdf(data)
    if ext == "doc":
        return _parse_doc(data)
    if ext == "docx":
        return _parse_docx(data)
    if ext == "csv":
        return _parse_csv(data)
    if ext == "xlsx":
        return _parse_xlsx(data)
    if ext in {"txt", "md"}:
        return _parse_text(data)
    raise ValueError(f"不支持解析文件类型 .{ext}")


def _load_document_text(file_path: str) -> str | None:
    path = Path(file_path)
    if not path.exists() or not path.is_file():
        return None

    try:
        data = path.read_bytes()
        text = parse_document(path.name, data).strip()
    except Exception:
        return None

    return text or None


# ---------------------------------------------------------------------------
# 向量化写入 Chroma
# ---------------------------------------------------------------------------

def _split_text(
    text: str,
    chunk_size: int = _CHUNK_SIZE,
    chunk_overlap: int = _CHUNK_OVERLAP,
) -> list[str]:
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", "。", "！", "？", "；", " ", ""],
    )
    return splitter.split_text(text)


def _embed_and_store(
    collection_name: str,
    doc_id: int,
    filename: str,
    file_path: str,
    chunks: list[str],
    *,
    document_type: str | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> None:
    """将文本块添加到 Chroma collection（Chroma 内置 embedding）。"""
    if not chunks:
        return

    client = get_chroma_client()
    collection = client.get_collection(name=collection_name)

    chunk_ids: list[str] = [f"doc{doc_id}_chunk{i}" for i in range(len(chunks))]
    metadatas: list[dict[str, Any]] = [
        {
            "doc_id": doc_id,
            "document_id": str(doc_id),
            "title": Path(filename).stem,
            "file_path": file_path,
            "document_type": document_type or _ext(filename),
            "chunk_index": i,
            "uploaded_at": datetime.now(timezone.utc).isoformat(),
        }
        for i in range(len(chunks))
    ]

    if extra_metadata:
        for item in metadatas:
            item.update(extra_metadata)

    collection.add(
        ids=chunk_ids,
        documents=chunks,
        metadatas=metadatas,
    )


def _get_document_collection_name(db: Session, document: Document) -> str | None:
    kb = db.get(KnowledgeBase, document.knowledge_base_id)
    if kb is None:
        return None
    return kb.chroma_collection_name


def _fetch_document_chunk_payload(
    collection_name: str,
    doc_id: int,
    *,
    include: list[str],
) -> dict[str, Any]:
    collection = get_chroma_client().get_collection(name=collection_name)
    for where in ({"document_id": str(doc_id)}, {"doc_id": doc_id}):
        payload = collection.get(where=where, include=include)
        ids = payload.get("ids") or []
        if ids:
            return payload
    return {"ids": [], "documents": [], "metadatas": []}


# ---------------------------------------------------------------------------
# 删除文档的向量
# ---------------------------------------------------------------------------

def _delete_doc_vectors(collection_name: str, doc_id: int) -> None:
    """从 Chroma 集合删除某文档的所有向量块。"""
    try:
        client = get_chroma_client()
        collection = client.get_collection(name=collection_name)
        collection.delete(where={"doc_id": doc_id})
    except Exception:
        # 集合不存在等异常时静默处理，不影响 DB 记录删除
        pass


def ingest_text_document(
    db: Session,
    kb_id: int,
    *,
    title: str,
    text: str,
    source_filename: str | None = None,
    document_type: str = "conversation",
    extra_metadata: dict[str, Any] | None = None,
    dedupe_key: str | None = None,
) -> Document:
    """将纯文本直接写入知识库并向量化。

    主要用于会话内容沉淀为可检索知识。
    """
    normalized = text.strip()
    if not normalized:
        raise ValueError("文本内容为空，无法入库")

    kb = db.get(KnowledgeBase, kb_id)
    if kb is None:
        raise ValueError("知识库不存在")

    hash_seed = f"{dedupe_key or ''}\n{normalized}".encode("utf-8")
    content_hash = _sha256(hash_seed)
    existing = db.scalar(select(Document).where(Document.content_hash == content_hash))
    if existing is not None:
        return existing

    safe_title = re.sub(r"[^\w.-]", "_", title)[:48] or "conversation"
    file_name = source_filename or f"{safe_title}.md"
    saved_path = _save_file(kb_id, file_name, normalized.encode("utf-8"))

    doc = Document(
        knowledge_base_id=kb_id,
        title=title[:255],
        file_path=str(saved_path),
        content_hash=content_hash,
        status="processing",
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)

    try:
        chunks = _split_text(normalized)
        _embed_and_store(
            collection_name=kb.chroma_collection_name,
            doc_id=doc.id,
            filename=file_name,
            file_path=str(saved_path),
            chunks=chunks,
            document_type=document_type,
            extra_metadata=extra_metadata,
        )
        doc.status = "indexed"
    except Exception:
        doc.status = "error"
    finally:
        db.add(doc)
        db.commit()
        db.refresh(doc)

    return doc


# ---------------------------------------------------------------------------
# 公开 API
# ---------------------------------------------------------------------------

async def upload_document(
    db: Session,
    kb_id: int,
    file: UploadFile,
    *,
    chunk_size: int = _CHUNK_SIZE,
    chunk_overlap: int = _CHUNK_OVERLAP,
) -> Document:
    """上传单个文档：校验 → 落盘 → 解析 → 分块 → 写向量 → 写 DB。

    Args:
        db: 数据库 session。
        kb_id: 目标知识库 ID。
        file: FastAPI UploadFile 对象（已通过路由层权限校验）。
        chunk_size: 每个分块的目标字符数，默认 800。
        chunk_overlap: 相邻分块的重叠字符数，默认 100。

    Returns:
        已持久化的 Document ORM 对象。
    """
    _validate_upload(file)

    data = await file.read()

    # 文件大小限制
    max_bytes = settings.upload.max_file_size_mb * 1024 * 1024
    if len(data) > max_bytes:
        raise ValueError(f"文件超过大小限制（最大 {settings.upload.max_file_size_mb} MB）")

    raw_content_hash = _sha256(data)
    # 以知识库为作用域生成存储哈希，避免跨知识库上传相同文件时触发全局唯一冲突。
    scoped_content_hash = hashlib.sha256(f"{kb_id}:{raw_content_hash}".encode("utf-8")).hexdigest()

    # 拒绝同 KB 内重复文件（兼容历史数据：旧版本可能存的是未加作用域的原始哈希）。
    existing = db.scalar(
        select(Document).where(
            Document.knowledge_base_id == kb_id,
            or_(
                Document.content_hash == scoped_content_hash,
                Document.content_hash == raw_content_hash,
            ),
        )
    )
    if existing is not None:
        raise ValueError("该文档已存在于知识库中（内容相同）")

    # 获取知识库信息（调用方已确保权限）
    kb = db.get(KnowledgeBase, kb_id)
    if kb is None:
        raise ValueError("知识库不存在")

    # 落盘
    saved_path = _save_file(kb_id, file.filename or "document", data)

    # 解析
    raw_text = parse_document(file.filename or "document", data)

    # 写 DB（先获取 ID）
    doc = Document(
        knowledge_base_id=kb_id,
        title=Path(file.filename or "document").stem,
        file_path=str(saved_path),
        content_hash=scoped_content_hash,
        status="processing",
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)

    # 分块 + 向量化
    try:
        chunks = _split_text(raw_text, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
        _embed_and_store(
            collection_name=kb.chroma_collection_name,
            doc_id=doc.id,
            filename=file.filename or "document",
            file_path=str(saved_path),
            chunks=chunks,
        )
        doc.status = "indexed"
    except Exception:
        doc.status = "error"
    finally:
        db.add(doc)
        db.commit()
        db.refresh(doc)

    return doc


def build_document_preview_text(document: Document, max_chars: int = 4000) -> tuple[str | None, bool]:
    text = _load_document_text(document.file_path)
    if text is None:
        return None, False

    if len(text) <= max_chars:
        return text, False
    return text[:max_chars] + "\n...（预览已截断）", True


def get_document_chunk_count(db: Session, document: Document) -> int:
    collection_name = _get_document_collection_name(db, document)
    if not collection_name:
        return 0

    try:
        payload = _fetch_document_chunk_payload(
            collection_name,
            document.id,
            include=["metadatas"],
        )
    except Exception:
        return 0
    return len(payload.get("ids") or [])


def list_document_chunks(
    db: Session,
    document: Document,
    *,
    max_chunks: int | None = None,
) -> list[dict[str, Any]]:
    collection_name = _get_document_collection_name(db, document)
    if not collection_name:
        return []

    try:
        payload = _fetch_document_chunk_payload(
            collection_name,
            document.id,
            include=["documents", "metadatas"],
        )
    except Exception:
        return []

    ids = list(payload.get("ids") or [])
    documents = list(payload.get("documents") or [])
    metadatas = list(payload.get("metadatas") or [])

    items: list[dict[str, Any]] = []
    for idx, chunk_id in enumerate(ids):
        metadata = metadatas[idx] if idx < len(metadatas) and isinstance(metadatas[idx], dict) else {}
        content = str(documents[idx] or "") if idx < len(documents) else ""
        chunk_index_raw = metadata.get("chunk_index", idx)
        try:
            chunk_index = int(chunk_index_raw)
        except (TypeError, ValueError):
            chunk_index = idx

        items.append(
            {
                "chunk_id": str(chunk_id),
                "chunk_index": chunk_index,
                "char_count": len(content),
                "content": content,
            }
        )

    items.sort(key=lambda item: item["chunk_index"])
    if max_chunks is not None:
        return items[:max_chunks]
    return items


def list_documents(db: Session, kb_id: int) -> list[Document]:
    """列举某知识库下的全部文档。"""
    return list(
        db.scalars(
            select(Document)
            .where(Document.knowledge_base_id == kb_id)
            .order_by(Document.created_at.desc())
        ).all()
    )


def delete_document(db: Session, kb_id: int, doc_id: int) -> bool:
    """删除文档，同步清理向量。

    Returns:
        True if deleted, False if not found.
    """
    doc = db.scalar(
        select(Document).where(
            Document.id == doc_id,
            Document.knowledge_base_id == kb_id,
        )
    )
    if doc is None:
        return False

    # 清理向量
    kb = db.get(KnowledgeBase, kb_id)
    if kb is not None:
        _delete_doc_vectors(kb.chroma_collection_name, doc_id)

    # 落盘文件（可选保留，此处删除）
    try:
        file_path = Path(doc.file_path)
        if file_path.exists() and file_path.is_file():
            file_path.unlink()
    except Exception:
        pass

    db.delete(doc)
    db.commit()
    return True
