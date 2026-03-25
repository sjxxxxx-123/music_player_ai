"""文档上传、解析、分块与向量化服务。

支持格式：PDF / DOC / DOCX / CSV / XLSX / TXT / MD / MID / MIDI / MusicXML / MXL / XML / ABC
向量写入 Chroma，Document 记录写入关系数据库。
"""
from __future__ import annotations

import importlib
import json
import hashlib
import io
import logging
import os
import re
import uuid
import threading
import math
from datetime import datetime, timezone
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from pathlib import Path
from typing import Any, Literal

import numpy as np
import torch
from fastapi import UploadFile
from langchain_text_splitters import RecursiveCharacterTextSplitter
from sentence_transformers import SentenceTransformer
from sqlalchemy import select
from sqlalchemy.orm import Session

try:
    from langchain_community.document_loaders import (
        TextLoader,
        PyMuPDFLoader,
        Docx2txtLoader,
        JSONLoader,
        UnstructuredWordDocumentLoader,
    )
    HAVE_LANGCHAIN_LOADERS = True
except ImportError:
    HAVE_LANGCHAIN_LOADERS = False

from app.core.chroma import get_chroma_client
from app.core.config import BASE_DIR, settings
from app.models.document import Document
from app.models.knowledge_base import KnowledgeBase
from app.services.composition_service import extract_symbolic_music_text, is_supported_symbolic_file

logger = logging.getLogger(__name__)

# 模型配置
_embedding_model = None
_embedding_model_type = None
_embedding_model_backend = None
_model_lock = threading.Lock()  # 线程安全保护


def _resolve_model_path(raw_path: str) -> Path:
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = BASE_DIR / candidate
    return candidate.resolve()


def _pick_snapshot_dir(models_cache_dir: Path) -> Path | None:
    snapshots_dir = models_cache_dir / "snapshots"
    if not snapshots_dir.exists() or not snapshots_dir.is_dir():
        return None
    candidates = [p for p in snapshots_dir.iterdir() if p.is_dir()]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def _resolve_local_model_path(model_name: str, configured_model_path: str) -> Path | None:
    """解析本地 embedding 模型路径，兼容配置路径与 HuggingFace 缓存结构。"""
    configured_root = Path(settings.models.model_root_path)
    if not configured_root.is_absolute():
        configured_root = (BASE_DIR / configured_root).resolve()

    legacy_root = Path(__file__).resolve().parent.parent / "schemas" / "local_models"

    # 策略：
    # 1. 如果配置路径是完整的模型快照路径（已包含 snapshots/xxx），优先使用
    # 2. 如果是 models--BAAI-- 目录，自动查找最新快照
    # 3. 回退到其他候选路径
    
    candidates: list[Path] = []
    
    # 首选：配置路径本身（可能已是完整快照路径）
    configured_full_path = _resolve_model_path(configured_model_path)
    candidates.append(configured_full_path)
    
    # 备选：配置根目录下的标准 HuggingFace 结构
    candidates.append(configured_root / f"models--BAAI--{model_name}")
    
    # 兼容：传统 legacy 路径
    candidates.append(legacy_root / f"models--BAAI--{model_name}")
    candidates.append(legacy_root / model_name)
    candidates.append(configured_root / model_name)

    logger.info(f"模型路径解析: model_name={model_name}, 尝试候选项: {[str(p) for p in candidates][:3]}")
    
    for candidate in candidates:
        if not candidate.exists():
            logger.debug(f"  候选路径不存在: {candidate}")
            continue
        
        logger.info(f"  候选路径存在: {candidate}")
        
        # 若候选项是 HuggingFace 缓存结构（models--BAAI--...），自动找最新快照
        if candidate.name.startswith("models--"):
            snapshot = _pick_snapshot_dir(candidate)
            if snapshot is not None:
                logger.info(f"  使用快照目录: {snapshot}")
                return snapshot
            logger.debug(f"  未找到快照目录: {candidate}/snapshots")
            continue
        
        # 否则直接返回候选路径（假设它是模型目录）
        logger.info(f"  使用模型路径: {candidate}")
        return candidate
    
    logger.warning(f"未找到任何有效的本地模型路径: model_name={model_name}, configured_path={configured_model_path}")
    return None


def _try_load_local_model(model_name: str, model_path: str) -> bool:
    """尝试加载本地 Embedding 模型。"""
    global _embedding_model, _embedding_model_type, _embedding_model_backend
    try:
        path = _resolve_local_model_path(model_name, model_path)

        if path is None or not path.exists():
            logger.error(
                f"❌ 本地模型路径不存在或无法解析: "
                f"model_name={model_name}, configured_path={model_path}"
            )
            return False

        device = "cuda" if torch.cuda.is_available() else "cpu"
        logger.info(f"开始加载本地 Embedding 模型: {model_name}")
        logger.info(f"  设备: {device}")
        logger.info(f"  路径: {path}")
        logger.info(f"  配置维度: 768 (BGE)")

        _embedding_model = SentenceTransformer(
            model_name_or_path=str(path),
            device=device,
            cache_folder=str(_resolve_model_path(settings.models.model_root_path))
        )
        
        # 验证加载的模型
        if hasattr(_embedding_model, 'get_sentence_embedding_dimension'):
            actual_dim = _embedding_model.get_sentence_embedding_dimension()
            logger.info(f"  实际维度: {actual_dim}")
            if actual_dim != 768:
                logger.warning(f"  维度不匹配: 期望 768，但模型返回 {actual_dim}")
        
        _embedding_model_type = model_name
        _embedding_model_backend = "local"
        logger.info(f"✅ 本地模型加载成功: {model_name}")
        return True
    except Exception as e:
        logger.error(
            f"❌ 本地模型加载失败 ({model_name}): {str(e)}\n"
            f"  检查项:\n"
            f"  1. 路径是否存在: {path if 'path' in locals() else 'N/A'}\n"
            f"  2. config.json 是否包含 model_type\n"
            f"  3. 文件权限是否正确"
        )
        return False


def _try_load_dashscope_model(model_name: str, remote_model: str | None) -> bool:
    """尝试加载 DashScope Embedding 模型。"""
    global _embedding_model, _embedding_model_type, _embedding_model_backend
    try:
        from langchain_community.embeddings import DashScopeEmbeddings

        target_remote_model = remote_model or "text-embedding-v2"
        logger.info(f"尝试加载 DashScope 模型: {model_name} -> {target_remote_model}")
        _embedding_model = DashScopeEmbeddings(model=target_remote_model)
        _embedding_model_type = model_name
        _embedding_model_backend = "dashscope"
        logger.info(f"✅ DashScope 模型加载成功: {model_name}")
        return True
    except Exception as e:
        logger.warning(f"❌ DashScope 模型加载失败 ({model_name}): {str(e)}")
        return False


def _iter_embedding_candidates():
    configured = [m for m in settings.models.embedding_models if m.enabled]
    default_name = settings.models.default_embedding_model

    # 默认模型优先，其余模型按配置顺序回退。
    configured.sort(key=lambda item: 0 if item.name == default_name else 1)
    return configured


def _get_embedding_model():
    """获取 Embedding 模型（按配置顺序回退）。线程安全。"""
    global _embedding_model, _embedding_model_type, _embedding_model_backend
    
    # 快速检查（无锁）
    if _embedding_model is not None:
        return _embedding_model, _embedding_model_type, _embedding_model_backend
    
    # 获取锁进行初始化
    with _model_lock:
        # 双重检查锁
        if _embedding_model is not None:
            return _embedding_model, _embedding_model_type, _embedding_model_backend
        
        logger.info("=" * 80)
        logger.info("开始初始化 Embedding 模型（线程安全）...")
        logger.info("=" * 80)

        for candidate in _iter_embedding_candidates():
            backend = candidate.backend.lower().strip()
            logger.info(f"\n尝试加载: {candidate.name} ({backend})")
            
            if backend == "local":
                if _try_load_local_model(candidate.name, candidate.path):
                    logger.info(f"✅ 初始化成功，当前使用模型: {_embedding_model_type} ({_embedding_model_backend})")
                    logger.info("=" * 80)
                    return _embedding_model, _embedding_model_type, _embedding_model_backend
                logger.warning(f"❌ 本地模型加载失败，继续尝试下一个候选...")
                continue
            
            if backend in {"dashscope", "qwen"}:
                if _try_load_dashscope_model(candidate.name, candidate.remote_model):
                    logger.info(f"✅ 初始化成功，当前使用模型: {_embedding_model_type} ({_embedding_model_backend})")
                    logger.info("=" * 80)
                    return _embedding_model, _embedding_model_type, _embedding_model_backend
                logger.warning(f"❌ DashScope 模型加载失败，继续尝试下一个候选...")
                continue
            
            logger.warning(f"⚠️  跳过未知 backend 的模型配置: name={candidate.name}, backend={candidate.backend}")

        logger.warning("=" * 80)
        logger.warning("配置的所有模型都加载失败，尝试兼容性兜底加载...")
        if _try_load_dashscope_model("qwen-text-embedding-v2", "text-embedding-v2"):
            logger.info(f"✅ 兜底成功，当前使用模型: {_embedding_model_type} ({_embedding_model_backend})")
            logger.info("=" * 80)
            return _embedding_model, _embedding_model_type, _embedding_model_backend

        logger.error("=" * 80)
        logger.error("❌ 致命错误：无法加载任何 Embedding 模型")
        logger.error("   请检查:")
        logger.error("   1. 本地模型路径和文件是否完整")
        logger.error("   2. DASHSCOPE_API_KEY 是否已设置")
        logger.error("   3. 网络连接是否正常")
        logger.error("=" * 80)
        raise RuntimeError("无法加载任何 Embedding 模型，请检查模型列表配置与 API Key")

# 上传文件落盘目录
_UPLOAD_DIR = BASE_DIR / "data" / "uploads"

# 每个分块的默认参数（可通过全局配置覆盖）
_DEFAULT_CHUNK_SIZE = settings.text_split.default_chunk_size
_DEFAULT_CHUNK_OVERLAP = settings.text_split.default_chunk_overlap


# ---------------------------------------------------------------------------
# 内部工具函数
# ---------------------------------------------------------------------------

def _ext(filename: str) -> str:
    raw = Path(filename).suffix.lower().lstrip(".")
    aliases = {
        "docs": "docx",
        "xslx": "xlsx",
    }
    return aliases.get(raw, raw)


def _validate_upload(file: UploadFile) -> None:
    """校验文件大小与扩展名（安全边界层）。"""
    allowed = {e.lower() for e in settings.upload.allowed_extensions}
    ext = _ext(file.filename or "")
    logger.info(f"校验文件: filename={file.filename}, ext={ext}, allowed_extensions={allowed}")
    if ext not in allowed:
        logger.error(f"不支持的文件类型: filename={file.filename}, ext={ext}")
        raise ValueError(f"不支持的文件类型 .{ext}，允许：{', '.join(sorted(allowed))}")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _scoped_content_hash(data: bytes, kb_id: int) -> str:
    """基于内容 + KB 作用域生成哈希，避免跨 KB 冲突。"""
    seed = data + f"\nkb:{kb_id}".encode("utf-8")
    return hashlib.sha256(seed).hexdigest()


def _save_file(kb_id: int, filename: str, data: bytes) -> Path:
    """将上传文件落盘，返回绝对路径。"""
    logger.info(f"保存文件: kb_id={kb_id}, filename={filename}, size={len(data)} bytes")
    dest_dir = _UPLOAD_DIR / str(kb_id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^\w.\-]", "_", Path(filename).name)
    dest_path = dest_dir / safe_name
    # 若同名文件已存在（例如同名重传），追加短 UUID 区分
    if dest_path.exists():
        stem = Path(safe_name).stem
        suffix = Path(safe_name).suffix
        dest_path = dest_dir / f"{stem}_{uuid.uuid4().hex[:6]}{suffix}"
        logger.warning(f"文件已存在，重命名为: {dest_path.name}")
    dest_path.write_bytes(data)
    logger.info(f"文件保存成功: {dest_path}")
    return dest_path


# ---------------------------------------------------------------------------
# 文档解析：使用 langchain 加载器
# ---------------------------------------------------------------------------

def _load_document_with_langchain(file_path: str, ext: str) -> str:
    """使用 langchain 加载器加载文档，返回纯文本。"""
    if not HAVE_LANGCHAIN_LOADERS:
        logger.warning("langchain_community 加载器不可用，使用备用方法")
        return None

    try:
        logger.info(f"使用 langchain 加载器解析文档: {file_path}")

        if ext == "pdf":
            loader = PyMuPDFLoader(file_path=file_path)
        elif ext == "docx":
            loader = Docx2txtLoader(file_path=file_path)
        elif ext in {"txt", "md"}:
            loader = TextLoader(file_path=file_path, encoding="utf-8")
        elif ext == "json":
            loader = JSONLoader(
                file_path=file_path,
                jq_schema=".",
                text_content=False
            )
        elif ext == "doc":
            loader = UnstructuredWordDocumentLoader(file_path=file_path)
        elif ext == "csv":
            from langchain_community.document_loaders import CSVLoader
            loader = CSVLoader(file_path=file_path, encoding="utf-8")
        elif ext in ["xlsx", "xls"]:
            from langchain_community.document_loaders import UnstructuredExcelLoader
            loader = UnstructuredExcelLoader(file_path=file_path)
        else:
            logger.warning(f"langchain 加载器不支持的文件类型: .{ext}")
            return None

        docs = loader.load()
        logger.info(f"langchain 加载器成功加载: 文档数量={len(docs)}")

        all_text = "\n\n".join([doc.page_content for doc in docs])
        logger.info(f"langchain 加载器解析完成: 总文本长度={len(all_text)}")
        return all_text

    except Exception as e:
        logger.warning(f"langchain 加载器失败: {str(e)}，使用备用方法")
        return None


def _parse_text_file(file_path: str) -> str:
    with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
        return f.read()


def _parse_json_file(file_path: str) -> str:
    raw = _parse_text_file(file_path)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    return json.dumps(data, ensure_ascii=False, indent=2)


def _parse_csv_file(file_path: str) -> str:
    import pandas as pd

    try:
        df = pd.read_csv(file_path, dtype=str, encoding="utf-8")
    except UnicodeDecodeError:
        df = pd.read_csv(file_path, dtype=str, encoding="gb18030")

    if df.empty:
        return ""
    return df.fillna("").to_csv(index=False)


def _parse_xlsx_file(file_path: str) -> str:
    import pandas as pd

    sheets = pd.read_excel(file_path, sheet_name=None, dtype=str)
    parts: list[str] = []
    for sheet_name, df in sheets.items():
        if df is None or df.empty:
            continue
        parts.append(f"## Sheet: {sheet_name}")
        parts.append(df.fillna("").to_csv(index=False))

    return "\n\n".join(parts)


def _parse_pdf_file(file_path: str) -> str:
    try:
        PdfReader = importlib.import_module("pypdf").PdfReader
    except ImportError as exc:
        raise ImportError("解析 PDF 需要依赖 pypdf，请先安装：pip install pypdf") from exc

    reader = PdfReader(file_path)
    parts: list[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        try:
            content = (page.extract_text() or "").strip()
        except Exception as exc:
            logger.warning(f"PDF 第 {idx} 页提取失败: {str(exc)}")
            continue
        if content:
            parts.append(content)

    return "\n\n".join(parts)


def _parse_docx_file(file_path: str) -> str:
    try:
        DocxDocument = importlib.import_module("docx").Document
    except ImportError as exc:
        raise ImportError("解析 DOCX 需要依赖 python-docx，请先安装：pip install python-docx") from exc

    doc = DocxDocument(file_path)
    parts: list[str] = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]

    for table in doc.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text and cell.text.strip()]
            if cells:
                parts.append(" | ".join(cells))

    return "\n".join(parts)


def _parse_symbolic_file(file_path: str, filename: str) -> str:
    data = Path(file_path).read_bytes()
    return extract_symbolic_music_text(filename, data)


def parse_document(file_path: str, filename: str) -> str:
    """根据扩展名分派解析器，返回纯文本。"""
    ext = _ext(filename)
    logger.info(f"解析文档: filename={filename}, ext={ext}, path={file_path}")

    try:
        # 优先使用 langchain 加载器
        text = _load_document_with_langchain(file_path, ext)
        if text is not None:
            return text

        logger.warning("langchain 加载器不可用，使用备用解析方法")

        # 备用方法
        if ext in {"txt", "md"}:
            logger.info("备用方法：解析文本文件")
            result = _parse_text_file(file_path)
        elif ext == "json":
            logger.info("备用方法：解析 JSON 文件")
            result = _parse_json_file(file_path)
        elif ext == "csv":
            logger.info("备用方法：解析 CSV 文件")
            result = _parse_csv_file(file_path)
        elif ext == "xlsx":
            logger.info("备用方法：解析 XLSX 文件")
            result = _parse_xlsx_file(file_path)
        elif ext == "pdf":
            logger.info("备用方法：解析 PDF 文件")
            result = _parse_pdf_file(file_path)
        elif ext == "docx":
            logger.info("备用方法：解析 DOCX 文件")
            result = _parse_docx_file(file_path)
        elif ext == "doc":
            logger.error("当前不支持 .doc（旧版 Word）")
            raise ValueError("不支持解析文件类型 .doc，请先转换为 .docx")
        elif is_supported_symbolic_file(filename):
            logger.info("备用方法：解析符号音乐文件")
            result = _parse_symbolic_file(file_path, filename)
        else:
            logger.error(f"不支持解析文件类型: .{ext}")
            raise ValueError(f"不支持解析文件类型 .{ext}")

        result = (result or "").strip()
        if not result:
            raise ValueError(f"文件 .{ext} 内容为空或无法提取文本")

        logger.info(f"备用解析完成: 文本长度={len(result)}")
        return result

    except Exception as e:
        logger.exception(f"文档解析失败: filename={filename}, error={str(e)}")
        raise


def _load_document_text(file_path: str) -> str | None:
    path = Path(file_path)
    if not path.exists() or not path.is_file():
        return None

    try:
        text = parse_document(str(path), path.name).strip()
    except Exception:
        # 兼容历史数据：若扩展名与真实内容不一致（如 .pdf 中存的是纯文本），尝试按文本兜底读取。
        try:
            raw = path.read_bytes()
            text = raw.decode("utf-8", errors="ignore").strip()
        except Exception:
            return None

    return text or None


# ---------------------------------------------------------------------------
# 向量化写入 Chroma
# ---------------------------------------------------------------------------

def _split_text(
    text: str,
    *,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
) -> list[str]:
    actual_chunk_size = chunk_size or settings.text_split.default_chunk_size or _DEFAULT_CHUNK_SIZE
    actual_chunk_overlap = chunk_overlap if chunk_overlap is not None else settings.text_split.default_chunk_overlap
    actual_chunk_overlap = max(0, min(actual_chunk_overlap, actual_chunk_size - 1))

    logger.info(
        f"开始文本分块: 文本长度={len(text)}, chunk_size={actual_chunk_size}, chunk_overlap={actual_chunk_overlap}"
    )
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=actual_chunk_size,
        chunk_overlap=actual_chunk_overlap,
        separators=["\n\n", "\n", "。", "！", "？", "；", "，", " ", ""],
    )
    chunks = splitter.split_text(text)
    logger.info(f"文本分块完成: 共生成 {len(chunks)} 个文本块")
    return chunks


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
    """将文本块添加到 Chroma collection（自动选择模型）。"""
    if not chunks:
        logger.warning("没有文本块需要存储")
        return

    logger.info(f"开始向量化存储: collection_name={collection_name}, doc_id={doc_id}, chunk_count={len(chunks)}")

    try:
        # 获取 Embedding 模型
        model, model_type, _ = _get_embedding_model()
        logger.info(f"使用模型类型: {model_type}")

        # 根据模型能力生成 embeddings
        if hasattr(model, "encode"):
            logger.info("使用本地 sentence-transformers 模型生成向量...")
            embeddings = model.encode(
                chunks,
                normalize_embeddings=True,
                batch_size=32,
                show_progress_bar=True,
                convert_to_numpy=True
            )
            embeddings_list = embeddings.tolist()
            logger.info(f"向量生成完成: embeddings_shape={embeddings.shape}")
        elif hasattr(model, "embed_documents"):
            logger.info("使用远程 Embedding 模型生成向量...")
            embeddings_list = model.embed_documents(chunks)
            logger.info(f"向量生成完成: vector_count={len(embeddings_list)}")
        else:
            raise ValueError(f"未知的模型能力: {model_type}")

        # 存储到 ChromaDB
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

        logger.info(f"添加向量到 Chroma: chunk_ids={chunk_ids[0]}...{chunk_ids[-1] if len(chunk_ids) > 1 else ''}")
        collection.add(
            ids=chunk_ids,
            embeddings=embeddings_list,
            documents=chunks,
            metadatas=metadatas,
        )
        logger.info(f"✅ 向量化存储成功: doc_id={doc_id}, chunk_count={len(chunks)}, model={model_type}")
    except Exception as e:
        logger.exception(f"❌ 向量化存储失败: collection_name={collection_name}, doc_id={doc_id}, error={str(e)}")
        raise


def _get_document_collection_name(db: Session, document: Document) -> str | None:
    kb = db.get(KnowledgeBase, document.knowledge_base_id)
    if kb is None:
        return None
    return kb.chroma_collection_name


def _to_list_safe(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, (tuple, set)):
        return list(value)
    if isinstance(value, (str, bytes)):
        return [value]
    try:
        return list(value)
    except TypeError:
        return [value]


def _first_row_list_safe(value: Any) -> list[Any]:
    rows = _to_list_safe(value)
    if not rows:
        return []
    return _to_list_safe(rows[0])


def _fetch_document_chunk_payload(
    collection_name: str,
    doc_id: int,
    *,
    include: list[str],
) -> dict[str, Any]:
    collection = get_chroma_client().get_collection(name=collection_name)

    def _normalize_doc_id(value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value)
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            if text.isdigit() or (text.startswith("-") and text[1:].isdigit()):
                try:
                    return int(text)
                except ValueError:
                    return None
        return None

    # 兼容不同历史写入格式：doc_id/document_id 可能是 str/int。
    for where in (
        {"document_id": str(doc_id)},
        {"document_id": doc_id},
        {"doc_id": str(doc_id)},
        {"doc_id": doc_id},
    ):
        payload = collection.get(where=where, include=include)
        ids = _to_list_safe(payload.get("ids"))
        if ids:
            return payload

    # 最后兜底：通过 chunk_id 前缀或 metadata 过滤，避免 where 类型不匹配导致统计为 0。
    full_payload = collection.get(include=include)
    ids = _to_list_safe(full_payload.get("ids"))
    documents = _to_list_safe(full_payload.get("documents"))
    metadatas = _to_list_safe(full_payload.get("metadatas"))
    prefix = f"doc{doc_id}_chunk"

    selected_indexes: list[int] = []
    for idx, chunk_id in enumerate(ids):
        chunk_id_text = str(chunk_id)
        if chunk_id_text.startswith(prefix):
            selected_indexes.append(idx)
            continue

        metadata = metadatas[idx] if idx < len(metadatas) and isinstance(metadatas[idx], dict) else {}
        raw_doc_id = metadata.get("document_id", metadata.get("doc_id"))
        if _normalize_doc_id(raw_doc_id) == doc_id:
            selected_indexes.append(idx)

    if not selected_indexes:
        return {"ids": [], "documents": [], "metadatas": []}

    result: dict[str, Any] = {
        "ids": [ids[idx] for idx in selected_indexes],
        "documents": [documents[idx] if idx < len(documents) else "" for idx in selected_indexes],
        "metadatas": [metadatas[idx] if idx < len(metadatas) else {} for idx in selected_indexes],
    }
    if "embeddings" in full_payload:
        embeddings = _to_list_safe(full_payload.get("embeddings"))
        result["embeddings"] = [embeddings[idx] if idx < len(embeddings) else None for idx in selected_indexes]
    if "distances" in full_payload:
        distances = _to_list_safe(full_payload.get("distances"))
        result["distances"] = [distances[idx] if idx < len(distances) else None for idx in selected_indexes]
    return result


# ---------------------------------------------------------------------------
# 删除文档的向量
# ---------------------------------------------------------------------------

def _delete_doc_vectors(collection_name: str, doc_id: int) -> None:
    """从 Chroma 集合删除某文档的所有向量块。"""
    try:
        client = get_chroma_client()
        collection = client.get_collection(name=collection_name)

        payload = _fetch_document_chunk_payload(
            collection_name,
            doc_id,
            include=["metadatas"],
        )
        chunk_ids = [str(item) for item in _to_list_safe(payload.get("ids")) if item]
        if chunk_ids:
            collection.delete(ids=chunk_ids)

        # 再执行 where 删除，清理可能遗漏的历史脏数据。
        for where in (
            {"doc_id": doc_id},
            {"doc_id": str(doc_id)},
            {"document_id": doc_id},
            {"document_id": str(doc_id)},
        ):
            try:
                collection.delete(where=where)
            except Exception:
                continue
    except Exception:
        # 集合不存在等异常时静默处理，不影响 DB 记录删除
        pass


def get_chunk_similarity(
    db: Session,
    *,
    knowledge_base_id: int,
    document_id: int,
    chunk_id: str,
    top_k: int = 5,
) -> dict[str, Any]:
    kb = db.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise ValueError("知识库不存在")

    collection = get_chroma_client().get_collection(name=kb.chroma_collection_name)
    seed = collection.get(ids=[chunk_id], include=["documents", "metadatas", "embeddings"])
    seed_ids = _to_list_safe(seed.get("ids"))
    if not seed_ids:
        raise ValueError("文本块不存在")

    seed_embeddings = _to_list_safe(seed.get("embeddings"))
    # 安全地获取第一个向量，处理 numpy 数组
    if len(seed_embeddings) == 0:
        raise ValueError("文本块缺少向量数据")
    
    query_embedding_raw = seed_embeddings[0]
    if query_embedding_raw is None:
        raise ValueError("文本块缺少向量数据")
    
    # 将 numpy 数组转换为列表以确保兼容性
    if isinstance(query_embedding_raw, np.ndarray):
        query_embedding = query_embedding_raw.tolist()
    else:
        query_embedding = list(query_embedding_raw) if not isinstance(query_embedding_raw, list) else query_embedding_raw

    query_rows = collection.query(
        query_embeddings=[query_embedding],
        n_results=max(2, min(max(top_k, 1) + 1, 50)),
        include=["documents", "metadatas", "distances"],
    )

    row_ids = _first_row_list_safe(query_rows.get("ids"))
    row_documents = _first_row_list_safe(query_rows.get("documents"))
    row_metadatas = _first_row_list_safe(query_rows.get("metadatas"))
    row_distances = _first_row_list_safe(query_rows.get("distances"))

    best_match: dict[str, Any] | None = None
    for idx, candidate_id in enumerate(row_ids):
        cid = str(candidate_id)
        if cid == chunk_id:
            continue
        distance = float(row_distances[idx]) if idx < len(row_distances) else 1.0
        score = max(0.0, 1.0 - distance)
        metadata = row_metadatas[idx] if idx < len(row_metadatas) and isinstance(row_metadatas[idx], dict) else {}
        matched_doc_raw = metadata.get("document_id", metadata.get("doc_id"))
        try:
            matched_doc_id = int(matched_doc_raw) if matched_doc_raw is not None else None
        except (TypeError, ValueError):
            matched_doc_id = None

        best_match = {
            "similarity_score": round(score, 4),
            "matched_chunk_id": cid,
            "matched_document_id": matched_doc_id,
            "matched_content": str(row_documents[idx] or "") if idx < len(row_documents) else "",
        }
        break

    return {
        "knowledge_base_id": knowledge_base_id,
        "document_id": document_id,
        "chunk_id": chunk_id,
        "similarity_score": best_match.get("similarity_score") if best_match else None,
        "matched_chunk_id": best_match.get("matched_chunk_id") if best_match else None,
        "matched_document_id": best_match.get("matched_document_id") if best_match else None,
        "matched_content": best_match.get("matched_content") if best_match else None,
    }


def _embed_query_text(query_text: str) -> list[float]:
    model, _, _ = _get_embedding_model()

    if hasattr(model, "encode"):
        vector = model.encode(
            [query_text],
            normalize_embeddings=True,
            convert_to_numpy=True,
        )[0]
        return vector.tolist()

    if hasattr(model, "embed_query"):
        result = model.embed_query(query_text)
        if result is None:
            return []
        if isinstance(result, np.ndarray):
            return result.tolist()
        return list(result)

    if hasattr(model, "embed_documents"):
        vectors = model.embed_documents([query_text])
        # 避免对 numpy 数组做布尔判断，统一使用显式空值/长度检查
        if vectors is None:
            raise ValueError("查询文本向量化失败")
        if isinstance(vectors, np.ndarray):
            if vectors.size == 0:
                raise ValueError("查询文本向量化失败")
            first_vector = vectors[0]
        else:
            if len(vectors) == 0:
                raise ValueError("查询文本向量化失败")
            first_vector = vectors[0]
        if first_vector is None:
            raise ValueError("查询文本向量化失败")
        # 处理 numpy 数组或其他类型
        if isinstance(first_vector, np.ndarray):
            return first_vector.tolist()
        return list(first_vector)

    raise ValueError("当前 Embedding 模型不支持向量化接口")


def _cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if len(vec_a) != len(vec_b):
        raise ValueError(f"向量维度不一致: {len(vec_a)} vs {len(vec_b)}")

    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for a, b in zip(vec_a, vec_b):
        dot += a * b
        norm_a += a * a
        norm_b += b * b

    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return dot / (math.sqrt(norm_a) * math.sqrt(norm_b))


def _normalize_text_for_dedupe(text: str) -> str:
    normalized = (text or "").strip().lower()
    if not normalized:
        return ""
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized


def _coerce_vector(raw: Any) -> list[float] | None:
    if raw is None:
        return None
    if isinstance(raw, np.ndarray):
        if raw.size == 0:
            return None
        return [float(v) for v in raw.tolist()]
    if isinstance(raw, list):
        if len(raw) == 0:
            return None
        return [float(v) for v in raw]
    if isinstance(raw, tuple):
        if len(raw) == 0:
            return None
        return [float(v) for v in list(raw)]
    try:
        converted = list(raw)
    except TypeError:
        return None
    if len(converted) == 0:
        return None
    return [float(v) for v in converted]


def _vector_norm(vec: list[float] | None) -> float:
    if vec is None or len(vec) == 0:
        return 0.0
    total = 0.0
    for value in vec:
        total += float(value) * float(value)
    return math.sqrt(total)


def _l2_normalize_vector(vec: list[float] | None) -> list[float] | None:
    if vec is None or len(vec) == 0:
        return None
    norm = _vector_norm(vec)
    if norm <= 0.0:
        return None
    return [float(v) / norm for v in vec]


def _metadata_doc_id(metadata: dict[str, Any] | None) -> int | None:
    if not isinstance(metadata, dict):
        return None
    raw = metadata.get("document_id", metadata.get("doc_id"))
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _safe_similarity(vec_a: list[float] | None, vec_b: list[float] | None) -> float:
    if vec_a is None or vec_b is None:
        return 0.0
    if len(vec_a) == 0 or len(vec_b) == 0:
        return 0.0
    if len(vec_a) != len(vec_b):
        return 0.0
    try:
        return max(0.0, min(1.0, float(_cosine_similarity(vec_a, vec_b))))
    except Exception:
        return 0.0


def _build_quality_scores(items: list[dict[str, Any]]) -> dict[str, float]:
    scores: dict[str, float] = {}
    for idx, item in enumerate(items):
        item_id = str(item["chunk_id"])
        text = str(item.get("text") or "")
        own_vec = item.get("vector")

        sim_sum = 0.0
        sim_count = 0
        for jdx, other in enumerate(items):
            if idx == jdx:
                continue
            sim_sum += _safe_similarity(own_vec, other.get("vector"))
            sim_count += 1

        avg_sim = (sim_sum / sim_count) if sim_count > 0 else 1.0
        length_bonus = min(len(text), 1000) / 100000.0
        scores[item_id] = avg_sim + length_bonus
    return scores


def _build_vector_optimization_plan(
    db: Session,
    *,
    knowledge_base_id: int,
    document_id: int | None,
    normalize_vectors: bool,
    dedupe_mode: Literal["exact", "semantic", "both", "off"],
    similarity_threshold: float,
    max_scan: int,
    sample_group_limit: int,
) -> dict[str, Any]:
    kb = db.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise ValueError("知识库不存在")

    if dedupe_mode not in {"exact", "semantic", "both", "off"}:
        raise ValueError("dedupe_mode 不合法")

    collection = get_chroma_client().get_collection(name=kb.chroma_collection_name)
    payload = collection.get(include=["documents", "metadatas", "embeddings"])

    ids = [str(v) for v in _to_list_safe(payload.get("ids"))]
    documents = _to_list_safe(payload.get("documents"))
    metadatas = _to_list_safe(payload.get("metadatas"))
    embeddings = _to_list_safe(payload.get("embeddings"))

    items: list[dict[str, Any]] = []
    warnings: list[str] = []

    for idx, chunk_id in enumerate(ids):
        metadata = metadatas[idx] if idx < len(metadatas) and isinstance(metadatas[idx], dict) else {}
        item_doc_id = _metadata_doc_id(metadata)
        if document_id is not None and item_doc_id != document_id:
            continue

        text = str(documents[idx] or "") if idx < len(documents) else ""
        vector_raw = embeddings[idx] if idx < len(embeddings) else None
        vector = _coerce_vector(vector_raw)
        normalized_vector = _l2_normalize_vector(vector)
        original_norm = _vector_norm(vector)
        need_normalize = bool(
            normalize_vectors
            and vector is not None
            and normalized_vector is not None
            and abs(original_norm - 1.0) > 1e-3
        )

        items.append(
            {
                "chunk_id": chunk_id,
                "doc_id": item_doc_id,
                "metadata": metadata,
                "text": text,
                "text_norm": _normalize_text_for_dedupe(text),
                "vector": normalized_vector if normalized_vector is not None else vector,
                "normalize_target": normalized_vector,
                "need_normalize": need_normalize,
            }
        )

        if len(items) >= max_scan:
            break

    if not items:
        raise ValueError("未找到可优化的向量块")

    total_scope = len(items)
    truncated = total_scope < (len(ids) if document_id is None else 10**9)
    if truncated:
        warnings.append("本次扫描被 max_scan 限制，结果仅覆盖部分向量块")

    delete_ids: set[str] = set()
    groups: list[dict[str, Any]] = []

    def _append_group(reason: Literal["exact", "semantic"], group_items: list[dict[str, Any]]) -> None:
        if len(group_items) <= 1:
            return

        score_map = _build_quality_scores(group_items)
        sorted_items = sorted(
            group_items,
            key=lambda item: (score_map.get(str(item["chunk_id"]), 0.0), -len(str(item.get("text") or "")), str(item["chunk_id"])),
            reverse=True,
        )
        keep_item = sorted_items[0]
        keep_id = str(keep_item["chunk_id"])
        keep_score = float(score_map.get(keep_id, 0.0))

        avg_sim = None
        if reason == "semantic":
            sims: list[float] = []
            for item in group_items:
                cid = str(item["chunk_id"])
                if cid == keep_id:
                    continue
                sims.append(_safe_similarity(keep_item.get("vector"), item.get("vector")))
            if sims:
                avg_sim = round(sum(sims) / len(sims), 4)

        delete_chunk_ids: list[str] = []
        for item in sorted_items[1:]:
            cid = str(item["chunk_id"])
            if cid not in delete_ids:
                delete_ids.add(cid)
                delete_chunk_ids.append(cid)

        if delete_chunk_ids:
            groups.append(
                {
                    "keep_chunk_id": keep_id,
                    "keep_document_id": keep_item.get("doc_id"),
                    "keep_quality_score": round(keep_score, 6),
                    "delete_chunk_ids": delete_chunk_ids,
                    "reason": reason,
                    "average_similarity": avg_sim,
                    "sample_text": str(keep_item.get("text") or "")[:200],
                }
            )

    if dedupe_mode in {"exact", "both"}:
        by_text: dict[str, list[dict[str, Any]]] = {}
        for item in items:
            key = str(item.get("text_norm") or "")
            if not key:
                continue
            by_text.setdefault(key, []).append(item)

        for grouped in by_text.values():
            if len(grouped) > 1:
                _append_group("exact", grouped)

    if dedupe_mode in {"semantic", "both"}:
        candidates = [
            item
            for item in items
            if str(item["chunk_id"]) not in delete_ids and item.get("vector") is not None
        ]
        used: set[str] = set()

        for idx, seed in enumerate(candidates):
            seed_id = str(seed["chunk_id"])
            if seed_id in used:
                continue
            cluster = [seed]
            used.add(seed_id)
            seed_vector = seed.get("vector")

            for jdx in range(idx + 1, len(candidates)):
                other = candidates[jdx]
                other_id = str(other["chunk_id"])
                if other_id in used:
                    continue
                score = _safe_similarity(seed_vector, other.get("vector"))
                if score >= similarity_threshold:
                    cluster.append(other)
                    used.add(other_id)

            if len(cluster) > 1:
                _append_group("semantic", cluster)

    normalize_updates: list[tuple[str, list[float]]] = []
    if normalize_vectors:
        for item in items:
            cid = str(item["chunk_id"])
            if cid in delete_ids:
                continue
            if not bool(item.get("need_normalize")):
                continue
            target = item.get("normalize_target")
            if target is None:
                continue
            normalize_updates.append((cid, target))

    groups.sort(key=lambda g: len(g.get("delete_chunk_ids", [])), reverse=True)
    sampled_groups = groups[:sample_group_limit]

    if dedupe_mode == "off" and not normalize_vectors:
        warnings.append("当前配置不会产生任何优化动作")

    if dedupe_mode in {"semantic", "both"}:
        vector_count = sum(1 for item in items if item.get("vector") is not None)
        if vector_count < 2:
            warnings.append("可用于语义去重的向量不足，未执行语义去重")

    return {
        "kb": kb,
        "collection_name": kb.chroma_collection_name,
        "knowledge_base_id": knowledge_base_id,
        "document_id": document_id,
        "normalize_vectors": normalize_vectors,
        "dedupe_mode": dedupe_mode,
        "similarity_threshold": similarity_threshold,
        "scanned_chunks": total_scope,
        "truncated": truncated,
        "estimated_total_chunks": total_scope,
        "estimated_duplicate_chunks": len(delete_ids),
        "estimated_delete_chunks": len(delete_ids),
        "estimated_keep_chunks": max(0, total_scope - len(delete_ids)),
        "estimated_normalized_chunks": len(normalize_updates),
        "sample_groups": sampled_groups,
        "warnings": warnings,
        "delete_ids": sorted(delete_ids),
        "normalize_updates": normalize_updates,
    }


def preview_vector_optimization(
    db: Session,
    *,
    knowledge_base_id: int,
    document_id: int | None,
    normalize_vectors: bool,
    dedupe_mode: Literal["exact", "semantic", "both", "off"],
    similarity_threshold: float,
    max_scan: int,
    sample_group_limit: int,
) -> dict[str, Any]:
    plan = _build_vector_optimization_plan(
        db,
        knowledge_base_id=knowledge_base_id,
        document_id=document_id,
        normalize_vectors=normalize_vectors,
        dedupe_mode=dedupe_mode,
        similarity_threshold=similarity_threshold,
        max_scan=max_scan,
        sample_group_limit=sample_group_limit,
    )
    return {
        "knowledge_base_id": plan["knowledge_base_id"],
        "document_id": plan["document_id"],
        "normalize_vectors": plan["normalize_vectors"],
        "dedupe_mode": plan["dedupe_mode"],
        "similarity_threshold": plan["similarity_threshold"],
        "scanned_chunks": plan["scanned_chunks"],
        "truncated": plan["truncated"],
        "estimated_total_chunks": plan["estimated_total_chunks"],
        "estimated_duplicate_chunks": plan["estimated_duplicate_chunks"],
        "estimated_delete_chunks": plan["estimated_delete_chunks"],
        "estimated_keep_chunks": plan["estimated_keep_chunks"],
        "estimated_normalized_chunks": plan["estimated_normalized_chunks"],
        "sample_groups": plan["sample_groups"],
        "warnings": plan["warnings"],
    }


def optimize_vectors(
    db: Session,
    *,
    knowledge_base_id: int,
    document_id: int | None,
    normalize_vectors: bool,
    dedupe_mode: Literal["exact", "semantic", "both", "off"],
    similarity_threshold: float,
    max_scan: int,
    sample_group_limit: int,
) -> dict[str, Any]:
    plan = _build_vector_optimization_plan(
        db,
        knowledge_base_id=knowledge_base_id,
        document_id=document_id,
        normalize_vectors=normalize_vectors,
        dedupe_mode=dedupe_mode,
        similarity_threshold=similarity_threshold,
        max_scan=max_scan,
        sample_group_limit=sample_group_limit,
    )

    collection = get_chroma_client().get_collection(name=plan["collection_name"])

    normalize_updates = list(plan.get("normalize_updates") or [])
    delete_ids = [str(v) for v in list(plan.get("delete_ids") or [])]

    if normalize_updates:
        batch_size = 128
        for start in range(0, len(normalize_updates), batch_size):
            batch = normalize_updates[start:start + batch_size]
            batch_ids = [row[0] for row in batch]
            batch_embeddings = [row[1] for row in batch]
            collection.update(ids=batch_ids, embeddings=batch_embeddings)

    if delete_ids:
        batch_size = 256
        for start in range(0, len(delete_ids), batch_size):
            batch_ids = delete_ids[start:start + batch_size]
            collection.delete(ids=batch_ids)

    before_chunks = int(plan.get("estimated_total_chunks", 0))
    deleted_chunks = len(delete_ids)
    after_chunks = max(0, before_chunks - deleted_chunks)

    return {
        "knowledge_base_id": plan["knowledge_base_id"],
        "document_id": plan["document_id"],
        "normalize_vectors": plan["normalize_vectors"],
        "dedupe_mode": plan["dedupe_mode"],
        "similarity_threshold": plan["similarity_threshold"],
        "scanned_chunks": plan["scanned_chunks"],
        "truncated": plan["truncated"],
        "before_chunks": before_chunks,
        "after_chunks": after_chunks,
        "deleted_chunks": deleted_chunks,
        "normalized_chunks": len(normalize_updates),
        "kept_chunks": after_chunks,
        "warnings": plan["warnings"],
        "sample_groups": plan["sample_groups"],
    }


def get_chunk_similarity_by_query_text(
    db: Session,
    *,
    knowledge_base_id: int,
    document_id: int,
    chunk_id: str,
    query_text: str,
) -> dict[str, Any]:
    kb = db.get(KnowledgeBase, knowledge_base_id)
    if kb is None:
        raise ValueError("知识库不存在")

    text = (query_text or "").strip()
    if not text:
        raise ValueError("query_text 不能为空")

    collection = get_chroma_client().get_collection(name=kb.chroma_collection_name)
    target = collection.get(ids=[chunk_id], include=["documents", "metadatas", "embeddings"])
    target_ids = _to_list_safe(target.get("ids"))
    if not target_ids:
        raise ValueError("文本块不存在")

    target_embeddings = _to_list_safe(target.get("embeddings"))
    # 安全地检查空列表，避免 numpy 数组的模糊布尔值
    if len(target_embeddings) == 0:
        raise ValueError("文本块缺少向量数据")
    
    target_embedding_raw = target_embeddings[0]
    if target_embedding_raw is None:
        raise ValueError("文本块缺少向量数据")
    
    # 将 numpy 数组转换为列表
    if isinstance(target_embedding_raw, np.ndarray):
        target_embedding = target_embedding_raw.tolist()
    else:
        target_embedding = list(target_embedding_raw)
    query_embedding = _embed_query_text(text)
    score = _cosine_similarity(query_embedding, target_embedding)
    score = max(0.0, min(1.0, float(score)))

    target_documents = _to_list_safe(target.get("documents"))
    target_metadatas = _to_list_safe(target.get("metadatas"))
    metadata = target_metadatas[0] if target_metadatas and isinstance(target_metadatas[0], dict) else {}
    matched_doc_raw = metadata.get("document_id", metadata.get("doc_id"))
    try:
        matched_doc_id = int(matched_doc_raw) if matched_doc_raw is not None else None
    except (TypeError, ValueError):
        matched_doc_id = None

    return {
        "knowledge_base_id": knowledge_base_id,
        "document_id": document_id,
        "chunk_id": chunk_id,
        "similarity_score": round(score, 4),
        "matched_chunk_id": str(target_ids[0]),
        "matched_document_id": matched_doc_id,
        "matched_content": str(target_documents[0] or "") if target_documents else "",
    }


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
    raw_content_hash = _sha256(hash_seed)
    content_hash = _scoped_content_hash(hash_seed, kb_id)
    compatible_hashes = [content_hash, raw_content_hash]

    existing = db.scalar(
        select(Document).where(
            Document.knowledge_base_id == kb_id,
            Document.content_hash.in_(compatible_hashes),
        )
    )
    if existing is not None:
        return existing

    clean_title = re.sub(r'[^\w.\-]', '_', title)[:48] or 'conversation'
    file_name = source_filename or f"{clean_title}.md"
    saved_path = _save_file(kb_id, file_name, normalized.encode("utf-8"))

    doc = Document(
        knowledge_base_id=kb_id,
        title=title[:255],
        file_path=str(saved_path),
        content_hash=content_hash,
        status="processing",
    )
    db.add(doc)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        duplicated = db.scalar(
            select(Document).where(
                Document.knowledge_base_id == kb_id,
                Document.content_hash.in_(compatible_hashes),
            )
        )
        if duplicated is not None:
            return duplicated
        raise ValueError("文本入库写入冲突，请稍后重试") from exc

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
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
) -> Document:
    """上传单个文档：校验 → 落盘 → 解析 → 分块 → 写向量 → 写 DB。

    Args:
        db: 数据库 session。
        kb_id: 目标知识库 ID。
        file: FastAPI UploadFile 对象（已通过路由层权限校验）。
        chunk_size: 每个分块的目标字符数，未传时使用全局默认值。
        chunk_overlap: 相邻分块的重叠字符数，未传时使用全局默认值。

    Returns:
        已持久化的 Document ORM 对象。
    """
    logger.info(f"开始文档上传流程: kb_id={kb_id}, filename={file.filename}")

    try:
        _validate_upload(file)
        logger.info("文件校验通过")

        data = await file.read()
        logger.info(f"文件读取成功: size={len(data)} bytes")

        # 文件大小限制
        max_bytes = settings.upload.max_file_size_mb * 1024 * 1024
        if len(data) > max_bytes:
            error_msg = f"文件超过大小限制（最大 {settings.upload.max_file_size_mb} MB）"
            logger.error(error_msg)
            raise ValueError(error_msg)

        raw_content_hash = _sha256(data)
        content_hash = _scoped_content_hash(data, kb_id)
        compatible_hashes = [content_hash, raw_content_hash]

        # 获取知识库信息（调用方已确保权限）
        kb = db.get(KnowledgeBase, kb_id)
        if kb is None:
            error_msg = f"知识库不存在: kb_id={kb_id}"
            logger.error(error_msg)
            raise ValueError(error_msg)
        logger.info(f"找到目标知识库: kb_name={kb.name}, chroma_collection={kb.chroma_collection_name}")

        # 拒绝重复文件（仅在同一 KB 内）
        existing = db.scalar(
            select(Document).where(
                Document.content_hash.in_(compatible_hashes),
                Document.knowledge_base_id == kb_id
            )
        )
        if existing is not None:
            if existing.status == "error":
                logger.warning(
                    "检测到同内容历史文档状态为 error，执行重建索引: "
                    f"doc_id={existing.id}, kb_id={kb_id}"
                )

                saved_path = _save_file(kb_id, file.filename or "document", data)
                raw_text = parse_document(str(saved_path), file.filename or "document")

                existing.title = Path(file.filename or "document").stem
                existing.file_path = str(saved_path)
                existing.content_hash = content_hash
                existing.status = "processing"
                db.add(existing)
                db.commit()
                db.refresh(existing)

                try:
                    chunks = _split_text(raw_text)
                    _delete_doc_vectors(kb.chroma_collection_name, existing.id)
                    _embed_and_store(
                        collection_name=kb.chroma_collection_name,
                        doc_id=existing.id,
                        filename=file.filename or "document",
                        file_path=str(saved_path),
                        chunks=chunks,
                    )
                    existing.status = "indexed"
                    logger.info(f"历史 error 文档重建索引成功: doc_id={existing.id}")
                except Exception as e:
                    existing.status = "error"
                    logger.exception(
                        f"历史 error 文档重建索引失败: doc_id={existing.id}, error={str(e)}"
                    )
                finally:
                    db.add(existing)
                    db.commit()
                    db.refresh(existing)

                return existing

            error_msg = "该文档已存在于当前知识库中（内容相同）"
            logger.warning(error_msg)
            raise ValueError(error_msg)

        # 落盘
        saved_path = _save_file(kb_id, file.filename or "document", data)

        # 解析（从文件路径加载）
        raw_text = parse_document(str(saved_path), file.filename or "document")

        # 写 DB（先获取 ID）
        doc = Document(
            knowledge_base_id=kb_id,
            title=Path(file.filename or "document").stem,
            file_path=str(saved_path),
            content_hash=content_hash,
            status="processing",
        )
        db.add(doc)
        db.commit()
        db.refresh(doc)
        logger.info(f"文档记录已写入数据库: doc_id={doc.id}")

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
            logger.info(f"文档处理完成: doc_id={doc.id}, status=indexed")
        except Exception as e:
            doc.status = "error"
            logger.exception(f"文档向量化处理失败: doc_id={doc.id}, error={str(e)}")
        finally:
            db.add(doc)
            db.commit()
            db.refresh(doc)

        logger.info(f"文档上传流程完成: doc_id={doc.id}, status={doc.status}")
        return doc
    except Exception as e:
        logger.exception(f"文档上传流程异常: filename={file.filename}, error={str(e)}")
        raise


def build_document_preview_text(document: Document, max_chars: int | None = None) -> tuple[str | None, bool]:
    text = _load_document_text(document.file_path)
    if text is None:
        return None, False

    if max_chars is None or len(text) <= max_chars:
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


def update_document_text(
    db: Session,
    kb_id: int,
    doc_id: int,
    *,
    text: str,
    title: str | None = None,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
) -> Document:
    """手动更新文档文本并重建向量。"""
    normalized = text.strip()
    if not normalized:
        raise ValueError("文本内容为空，无法更新")

    kb = db.get(KnowledgeBase, kb_id)
    if kb is None:
        raise ValueError("知识库不存在")

    doc = db.scalar(
        select(Document).where(
            Document.id == doc_id,
            Document.knowledge_base_id == kb_id,
        )
    )
    if doc is None:
        raise ValueError("文档不存在")

    original_path = Path(doc.file_path)
    editable_stem = re.sub(r"[^\w.\-]", "_", original_path.stem) or f"doc_{doc.id}"
    file_path = (_UPLOAD_DIR / str(kb_id) / f"{editable_stem}_edited.md").resolve()

    try:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(normalized, encoding="utf-8")
    except Exception as exc:
        raise ValueError(f"文档写入失败: {exc}") from exc

    doc.file_path = str(file_path)
    doc.content_hash = _scoped_content_hash(normalized.encode("utf-8"), kb_id)
    if title is not None and title.strip():
        doc.title = title.strip()[:255]
    doc.status = "processing"
    db.add(doc)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ValueError("编辑后的内容与当前知识库中其他文档重复") from exc

    db.refresh(doc)

    try:
        chunks = _split_text(
            normalized,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
        _delete_doc_vectors(kb.chroma_collection_name, doc.id)
        _embed_and_store(
            collection_name=kb.chroma_collection_name,
            doc_id=doc.id,
            filename=file_path.name,
            file_path=str(file_path),
            chunks=chunks,
            document_type="text_edit",
        )
        doc.status = "indexed"
    except Exception:
        doc.status = "error"
        logger.exception(f"文档编辑后重建向量失败: doc_id={doc.id}")
    finally:
        db.add(doc)
        db.commit()
        db.refresh(doc)

    return doc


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
