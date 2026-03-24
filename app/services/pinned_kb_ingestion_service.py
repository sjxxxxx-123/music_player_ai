from __future__ import annotations

import hashlib
import importlib
import json
import logging
import os
import re
import sqlite3
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import pandas as pd
import requests
import yaml
from langchain_text_splitters import RecursiveCharacterTextSplitter
from sqlalchemy.orm import Session

from app.core.chroma import get_chroma_client
from app.core.config import BASE_DIR
from app.models.knowledge_base import KnowledgeBase
from app.models.user import User
from app.services.document_service import _get_embedding_model, parse_document
from app.services.knowledge_base_service import ensure_pinned_knowledge_base

logger = logging.getLogger(__name__)

IndexMode = Literal["all", "vector", "keyword"]

DEFAULT_SOURCES_CONFIG = BASE_DIR / "config" / "sources.yaml"
DEFAULT_KEYWORD_DB = BASE_DIR / "data" / "keyword" / "search_index.sqlite3"


def _jsonable(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    return str(value)


def _load_yaml_config(config_path: Path) -> dict[str, Any]:
    if not config_path.exists():
        raise ValueError(f"sources.yaml 不存在: {config_path}")
    payload = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(payload, dict):
        raise ValueError("sources.yaml 顶层结构必须是对象")
    return payload


def _stable_document_id(source_id: str, location: str) -> str:
    raw = f"{source_id}::{location}".encode("utf-8", errors="ignore")
    return hashlib.sha1(raw).hexdigest()[:20]


def _as_records_dataframe(records: list[dict[str, Any]]) -> pd.DataFrame:
    if not records:
        return pd.DataFrame(columns=["content", "metadata"])
    rows: list[dict[str, Any]] = []
    for record in records:
        content = str(record.get("content") or "").strip()
        if not content:
            continue
        metadata = record.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        rows.append({"content": content, "metadata": _jsonable(metadata)})
    if not rows:
        return pd.DataFrame(columns=["content", "metadata"])
    return pd.DataFrame(rows, columns=["content", "metadata"])


def _extract_filesystem_records(source: dict[str, Any]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    source_id = str(source.get("id") or "filesystem")
    path_patterns = source.get("paths") or source.get("globs") or []
    if isinstance(path_patterns, str):
        path_patterns = [path_patterns]

    for pattern in path_patterns:
        pattern_text = str(pattern).strip()
        if not pattern_text:
            continue
        absolute_pattern = (BASE_DIR / pattern_text).as_posix()
        for path in Path(BASE_DIR).glob(pattern_text):
            if not path.exists() or not path.is_file():
                continue
            try:
                content = parse_document(str(path), path.name).strip()
            except Exception:
                continue
            if not content:
                continue
            location = str(path.resolve())
            records.append(
                {
                    "content": content,
                    "metadata": {
                        "source_id": source_id,
                        "source_type": "filesystem",
                        "location": location,
                        "document_id": _stable_document_id(source_id, location),
                        "path_pattern": absolute_pattern,
                    },
                }
            )

    return records


def _extract_tabular_records(source: dict[str, Any], *, source_type: Literal["csv", "excel"]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    source_id = str(source.get("id") or source_type)
    path_text = str(source.get("path") or "").strip()
    if not path_text:
        return records

    absolute_path = (BASE_DIR / path_text).resolve()
    if not absolute_path.exists() or not absolute_path.is_file():
        return records

    if source_type == "csv":
        try:
            frame = pd.read_csv(absolute_path, dtype=str, encoding="utf-8")
        except UnicodeDecodeError:
            frame = pd.read_csv(absolute_path, dtype=str, encoding="gb18030")
    else:
        frame = pd.read_excel(absolute_path, dtype=str, sheet_name=source.get("sheet_name", 0))
        if isinstance(frame, dict):
            merged: list[pd.DataFrame] = []
            for sheet, sub in frame.items():
                sub = sub.copy()
                sub["__sheet_name"] = str(sheet)
                merged.append(sub)
            frame = pd.concat(merged, ignore_index=True) if merged else pd.DataFrame()

    if frame is None or frame.empty:
        return records

    frame = frame.fillna("")
    row_template = source.get("row_template")
    location = str(absolute_path)
    document_id = _stable_document_id(source_id, location)

    for idx, row in frame.iterrows():
        row_data = {str(k): str(v) for k, v in row.to_dict().items()}
        # 为结构化数据提供可读的默认内容，后续可通过 row_template 重写
        default_text = "，".join(f"{k}:{v}" for k, v in row_data.items() if str(v).strip())
        if not default_text:
            continue

        metadata = {
            "source_id": source_id,
            "source_type": source_type,
            "location": location,
            "row_index": int(idx),
            "row_data": row_data,
            "row_template": str(row_template) if row_template else None,
            "document_id": document_id,
        }
        records.append({"content": default_text, "metadata": metadata})

    return records


def _strip_html(raw_html: str) -> str:
    text = re.sub(r"<script[\\s\\S]*?</script>", " ", raw_html, flags=re.IGNORECASE)
    text = re.sub(r"<style[\\s\\S]*?</style>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\\s+", " ", text)
    return text.strip()


def _extract_url_records(source: dict[str, Any]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    source_id = str(source.get("id") or "url")
    urls = source.get("urls") or []
    if isinstance(urls, str):
        urls = [urls]

    timeout_seconds = int(source.get("timeout_seconds") or 20)
    headers = source.get("headers") if isinstance(source.get("headers"), dict) else {}

    for url in urls:
        link = str(url).strip()
        if not link:
            continue
        try:
            response = requests.get(link, timeout=timeout_seconds, headers=headers)
            response.raise_for_status()
        except Exception as exc:
            logger.warning("URL 抽取失败: %s (%s)", link, exc)
            continue

        content_type = str(response.headers.get("content-type") or "").lower()
        raw = response.text
        content = _strip_html(raw) if "html" in content_type else raw.strip()
        if not content:
            continue

        records.append(
            {
                "content": content,
                "metadata": {
                    "source_id": source_id,
                    "source_type": "url",
                    "location": link,
                    "document_id": _stable_document_id(source_id, link),
                    "content_type": content_type,
                },
            }
        )

    return records


def _extract_confluence_records(source: dict[str, Any]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    source_id = str(source.get("id") or "confluence")
    base_url = str(source.get("base_url") or "").rstrip("/")
    page_ids = source.get("page_ids") or []
    if isinstance(page_ids, (str, int)):
        page_ids = [page_ids]
    if not base_url or not page_ids:
        return records

    auth_cfg = source.get("auth") if isinstance(source.get("auth"), dict) else {}
    email = os.getenv(str(auth_cfg.get("email_env") or ""))
    token = os.getenv(str(auth_cfg.get("token_env") or ""))
    auth = (email, token) if email and token else None

    timeout_seconds = int(source.get("timeout_seconds") or 20)

    for page_id in page_ids:
        page_str = str(page_id).strip()
        if not page_str:
            continue
        url = f"{base_url}/wiki/rest/api/content/{page_str}"
        params = {"expand": "body.storage,version,space"}
        try:
            response = requests.get(url, params=params, timeout=timeout_seconds, auth=auth)
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            logger.warning("Confluence 抽取失败: page_id=%s (%s)", page_str, exc)
            continue

        body_html = (
            payload.get("body", {})
            .get("storage", {})
            .get("value", "")
        )
        content = _strip_html(str(body_html or ""))
        if not content:
            continue

        page_link = f"{base_url}/wiki/spaces/~?pageId={page_str}"
        records.append(
            {
                "content": content,
                "metadata": {
                    "source_id": source_id,
                    "source_type": "confluence",
                    "location": page_link,
                    "document_id": _stable_document_id(source_id, page_str),
                    "page_id": page_str,
                    "title": str(payload.get("title") or ""),
                },
            }
        )

    return records


def _run_git_command(args: list[str], *, cwd: Path | None = None) -> None:
    subprocess.run(args, cwd=str(cwd) if cwd else None, check=True, capture_output=True)


def _extract_git_records(source: dict[str, Any]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    source_id = str(source.get("id") or "git")
    repo_url = str(source.get("repo_url") or "").strip()
    branch = str(source.get("branch") or "main").strip() or "main"
    include_globs = source.get("include_globs") or ["**/*.md", "**/*.txt", "**/*.rst"]
    if isinstance(include_globs, str):
        include_globs = [include_globs]
    if not repo_url:
        return records

    cache_root = (BASE_DIR / "data" / "ingestion" / "git_cache").resolve()
    cache_root.mkdir(parents=True, exist_ok=True)
    repo_key = hashlib.sha1(repo_url.encode("utf-8")).hexdigest()[:16]
    repo_dir = cache_root / repo_key

    try:
        if not repo_dir.exists():
            _run_git_command(["git", "clone", "--depth", "1", "--branch", branch, repo_url, str(repo_dir)])
        else:
            _run_git_command(["git", "fetch", "origin", branch], cwd=repo_dir)
            _run_git_command(["git", "checkout", branch], cwd=repo_dir)
            _run_git_command(["git", "pull", "--ff-only", "origin", branch], cwd=repo_dir)
    except Exception as exc:
        logger.warning("Git 抽取失败: %s (%s)", repo_url, exc)
        return records

    for pattern in include_globs:
        for path in repo_dir.glob(str(pattern)):
            if not path.exists() or not path.is_file():
                continue
            try:
                content = parse_document(str(path), path.name).strip()
            except Exception:
                continue
            if not content:
                continue

            relative_location = str(path.relative_to(repo_dir)).replace("\\\\", "/")
            location = f"{repo_url}#{relative_location}"
            records.append(
                {
                    "content": content,
                    "metadata": {
                        "source_id": source_id,
                        "source_type": "git",
                        "location": location,
                        "repo_url": repo_url,
                        "branch": branch,
                        "document_id": _stable_document_id(source_id, location),
                    },
                }
            )

    return records


def extract_sources_dataframe(config: dict[str, Any]) -> pd.DataFrame:
    all_records: list[dict[str, Any]] = []
    sources = config.get("sources")
    if not isinstance(sources, list):
        return pd.DataFrame(columns=["content", "metadata"])

    for source in sources:
        if not isinstance(source, dict):
            continue
        if source.get("enabled") is False:
            continue

        source_type = str(source.get("type") or "").strip().lower()
        records: list[dict[str, Any]] = []
        if source_type == "filesystem":
            records = _extract_filesystem_records(source)
        elif source_type == "csv":
            records = _extract_tabular_records(source, source_type="csv")
        elif source_type in {"excel", "xlsx"}:
            records = _extract_tabular_records(source, source_type="excel")
        elif source_type == "url":
            records = _extract_url_records(source)
        elif source_type == "confluence":
            records = _extract_confluence_records(source)
        elif source_type == "git":
            records = _extract_git_records(source)
        else:
            logger.warning("未支持的数据源类型: %s", source_type)
            continue

        logger.info("数据源抽取完成: source_type=%s, rows=%s", source_type, len(records))
        all_records.extend(records)

    return _as_records_dataframe(all_records)


def run_cleaning_pipeline(df: pd.DataFrame, config: dict[str, Any]) -> tuple[pd.DataFrame, list[str]]:
    result = df.copy()
    logs: list[str] = []

    cleaning = config.get("cleaning") if isinstance(config.get("cleaning"), dict) else {}
    steps = cleaning.get("steps") if isinstance(cleaning.get("steps"), list) else []

    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            continue
        step_type = str(step.get("type") or "").strip().lower()
        before = int(len(result))

        if step_type == "regex_replace":
            pattern = str(step.get("pattern") or "")
            repl = str(step.get("repl") or "")
            target_column = str(step.get("column") or "content")
            if pattern and target_column in result.columns:
                result[target_column] = result[target_column].astype(str).apply(
                    lambda item: re.sub(pattern, repl, item)
                )

        elif step_type == "dropna":
            subset = step.get("subset")
            if isinstance(subset, list) and subset:
                columns = [str(item) for item in subset if str(item) in result.columns]
                result = result.dropna(subset=columns if columns else None)
            else:
                result = result.dropna()

        elif step_type == "fillna":
            fill_value = step.get("value", "")
            result = result.fillna(fill_value)

        elif step_type == "drop_duplicates":
            subset = step.get("subset")
            if isinstance(subset, list) and subset:
                columns = [str(item) for item in subset if str(item) in result.columns]
                result = result.drop_duplicates(subset=columns if columns else None)
            else:
                result = result.drop_duplicates()

        elif step_type == "custom":
            function_path = str(step.get("function") or "").strip()
            if function_path:
                module_name, _, function_name = function_path.rpartition(".")
                if module_name and function_name:
                    module = importlib.import_module(module_name)
                    fn = getattr(module, function_name)
                    custom_result = fn(result)
                    if isinstance(custom_result, pd.DataFrame):
                        result = custom_result

        after = int(len(result))
        logs.append(f"step#{index}:{step_type} rows {before}->{after}")

    if "content" in result.columns:
        result["content"] = result["content"].astype(str).str.strip()
        result = result[result["content"].str.len() > 0]

    return result.reset_index(drop=True), logs


def apply_row_template(df: pd.DataFrame) -> pd.DataFrame:
    result = df.copy()
    descriptions: list[str] = []

    for _, row in result.iterrows():
        content = str(row.get("content") or "").strip()
        metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        row_data = metadata.get("row_data") if isinstance(metadata.get("row_data"), dict) else {}
        template = metadata.get("row_template")

        text = content
        if isinstance(template, str) and template.strip() and row_data:
            try:
                text = template.format(**{k: str(v) for k, v in row_data.items()}).strip()
            except Exception:
                text = content
        descriptions.append(text if text else content)

    result["natural_language_description"] = descriptions
    return result


def _split_sentences(text: str) -> list[str]:
    raw = re.split(r"(?<=[。！？.!?；;])\\s+", text.strip())
    parts = [item.strip() for item in raw if item and item.strip()]
    return parts if parts else [text.strip()]


def _semantic_split_text(text: str, *, chunk_size: int, chunk_overlap: int) -> list[str]:
    cleaned = text.strip()
    if not cleaned:
        return []

    paragraphs = [part.strip() for part in re.split(r"\\n\\s*\\n", cleaned) if part.strip()]
    units: list[str] = []
    for paragraph in paragraphs:
        units.extend(_split_sentences(paragraph))

    chunks: list[str] = []
    current = ""
    for unit in units:
        candidate = f"{current}{unit}" if current else unit
        if len(candidate) <= chunk_size:
            current = candidate + (" " if not candidate.endswith(" ") else "")
            continue

        if current:
            chunks.append(current.strip())
            if chunk_overlap > 0:
                overlap = current.strip()[-chunk_overlap:]
                current = f"{overlap}{unit}".strip()
            else:
                current = unit
        else:
            chunks.append(unit[:chunk_size])
            current = unit[chunk_size - chunk_overlap :] if chunk_overlap > 0 and len(unit) > chunk_overlap else ""

    if current.strip():
        chunks.append(current.strip())

    return [chunk for chunk in chunks if chunk]


def _recursive_split_text(text: str, *, chunk_size: int, chunk_overlap: int) -> list[str]:
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", "。", "！", "？", "；", "，", " ", ""],
    )
    return splitter.split_text(text)


def build_chunks(
    df: pd.DataFrame,
    *,
    strategy: Literal["semantic", "recursive"],
    chunk_size: int,
    chunk_overlap: int,
    cleaning_logs: list[str],
) -> list[dict[str, Any]]:
    chunks: list[dict[str, Any]] = []
    clean_status = "cleaned" if cleaning_logs else "raw"

    for _, row in df.iterrows():
        metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        text = str(row.get("natural_language_description") or row.get("content") or "").strip()
        if not text:
            continue

        chunk_texts = (
            _semantic_split_text(text, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
            if strategy == "semantic"
            else _recursive_split_text(text, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
        )

        source_id = str(metadata.get("source_id") or "unknown")
        source_type = str(metadata.get("source_type") or "unknown")
        location = str(metadata.get("location") or "")
        document_id = str(metadata.get("document_id") or _stable_document_id(source_id, location))
        page = metadata.get("page")
        page_value = int(page) if isinstance(page, int) else None

        for position, chunk_text in enumerate(chunk_texts):
            chunk_id = f"{document_id}_{position}_{uuid.uuid4().hex[:8]}"
            chunks.append(
                {
                    "chunk_id": chunk_id,
                    "document_id": document_id,
                    "source_type": source_type,
                    "source_id": source_id,
                    "location": location,
                    "page": page_value,
                    "position": position,
                    "clean_status": clean_status,
                    "content": chunk_text,
                    "metadata": metadata,
                }
            )

    return chunks


_QWEN_EMBEDDING_MAX_CHARS = 2000


def _prepare_texts_for_embedding(
    texts: list[str],
    *,
    model_type: str,
    model_backend: str | None = None,
) -> list[str]:
    prepared: list[str] = []
    is_qwen_backend = (model_backend or "").lower() in {"qwen", "dashscope"}
    for text in texts:
        normalized = str(text or "").strip()
        if not normalized:
            normalized = "空文本"
        if is_qwen_backend and len(normalized) > _QWEN_EMBEDDING_MAX_CHARS:
            normalized = normalized[:_QWEN_EMBEDDING_MAX_CHARS]
        prepared.append(normalized)
    return prepared


def _embed_texts(texts: list[str]) -> list[list[float]]:
    model, model_type, model_backend = _get_embedding_model()
    embedding_texts = _prepare_texts_for_embedding(
        texts,
        model_type=model_type,
        model_backend=model_backend,
    )
    if hasattr(model, "encode"):
        vectors = model.encode(
            embedding_texts,
            normalize_embeddings=True,
            batch_size=32,
            show_progress_bar=False,
            convert_to_numpy=True,
        )
        return vectors.tolist()
    if hasattr(model, "embed_documents"):
        return model.embed_documents(embedding_texts)
    raise RuntimeError(f"不支持的 embedding 模型能力: {model_type} ({model_backend})")


def _init_keyword_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS keyword_chunks (
            chunk_id TEXT PRIMARY KEY,
            kb_id INTEGER NOT NULL,
            document_id TEXT NOT NULL,
            source_type TEXT,
            source_location TEXT,
            page INTEGER,
            position INTEGER,
            clean_status TEXT,
            metadata_json TEXT,
            content TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS keyword_chunks_fts
        USING fts5(content, chunk_id UNINDEXED, document_id UNINDEXED, source_type UNINDEXED, tokenize='unicode61')
        """
    )


def _keyword_replace_chunks(conn: sqlite3.Connection, *, kb_id: int, chunks: list[dict[str, Any]]) -> None:
    _init_keyword_tables(conn)
    doc_ids = sorted({str(item["document_id"]) for item in chunks})
    if doc_ids:
        placeholders = ",".join("?" for _ in doc_ids)
        conn.execute(
            f"DELETE FROM keyword_chunks WHERE kb_id=? AND document_id IN ({placeholders})",
            [kb_id, *doc_ids],
        )
        conn.execute(
            f"DELETE FROM keyword_chunks_fts WHERE document_id IN ({placeholders})",
            doc_ids,
        )

    now_text = datetime.now(timezone.utc).isoformat()
    for item in chunks:
        metadata_json = json.dumps(_jsonable(item.get("metadata") or {}), ensure_ascii=False)
        conn.execute(
            """
            INSERT OR REPLACE INTO keyword_chunks
            (chunk_id, kb_id, document_id, source_type, source_location, page, position, clean_status, metadata_json, content, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                item["chunk_id"],
                kb_id,
                str(item["document_id"]),
                str(item.get("source_type") or ""),
                str(item.get("location") or ""),
                item.get("page"),
                int(item.get("position") or 0),
                str(item.get("clean_status") or "raw"),
                metadata_json,
                str(item.get("content") or ""),
                now_text,
            ],
        )
        conn.execute(
            """
            INSERT INTO keyword_chunks_fts(content, chunk_id, document_id, source_type)
            VALUES (?, ?, ?, ?)
            """,
            [
                str(item.get("content") or ""),
                item["chunk_id"],
                str(item["document_id"]),
                str(item.get("source_type") or ""),
            ],
        )


def _vector_replace_chunks(collection_name: str, chunks: list[dict[str, Any]]) -> None:
    collection = get_chroma_client().get_or_create_collection(name=collection_name)
    doc_ids = sorted({str(item["document_id"]) for item in chunks})
    for doc_id in doc_ids:
        try:
            collection.delete(where={"document_id": doc_id})
        except Exception:
            continue

    texts = [str(item.get("content") or "") for item in chunks]
    if not texts:
        return
    vectors = _embed_texts(texts)

    metadatas: list[dict[str, Any]] = []
    for item in chunks:
        meta = {
            "chunk_id": str(item["chunk_id"]),
            "document_id": str(item["document_id"]),
            "source_type": str(item.get("source_type") or ""),
            "source_id": str(item.get("source_id") or ""),
            "source_location": str(item.get("location") or ""),
            "position": int(item.get("position") or 0),
            "page": int(item["page"]) if isinstance(item.get("page"), int) else -1,
            "clean_status": str(item.get("clean_status") or "raw"),
            "uploaded_at": datetime.now(timezone.utc).isoformat(),
        }
        metadatas.append(meta)

    collection.add(
        ids=[str(item["chunk_id"]) for item in chunks],
        documents=texts,
        embeddings=vectors,
        metadatas=metadatas,
    )


def load_chunks_to_indices(
    *,
    kb: KnowledgeBase,
    chunks: list[dict[str, Any]],
    index_mode: IndexMode,
    keyword_db_path: Path,
) -> dict[str, int]:
    if not chunks:
        return {"vector_chunks": 0, "keyword_chunks": 0}

    vector_count = 0
    keyword_count = 0
    inserted_vector_ids: list[str] = []

    if index_mode in {"all", "keyword"}:
        keyword_db_path.parent.mkdir(parents=True, exist_ok=True)

    conn: sqlite3.Connection | None = None
    try:
        if index_mode in {"all", "keyword"}:
            conn = sqlite3.connect(keyword_db_path)
            conn.execute("BEGIN")
            _keyword_replace_chunks(conn, kb_id=kb.id, chunks=chunks)
            keyword_count = len(chunks)

        if index_mode in {"all", "vector"}:
            _vector_replace_chunks(kb.chroma_collection_name, chunks)
            inserted_vector_ids = [str(item["chunk_id"]) for item in chunks]
            vector_count = len(chunks)

        if conn is not None:
            conn.commit()
    except Exception:
        if conn is not None:
            conn.rollback()
        if inserted_vector_ids:
            try:
                collection = get_chroma_client().get_or_create_collection(name=kb.chroma_collection_name)
                collection.delete(ids=inserted_vector_ids)
            except Exception:
                pass
        raise
    finally:
        if conn is not None:
            conn.close()

    return {"vector_chunks": vector_count, "keyword_chunks": keyword_count}


def sync_pinned_kb_from_sources(
    db: Session,
    *,
    owner: User,
    config_path: str | None = None,
    index_mode: IndexMode = "all",
) -> dict[str, Any]:
    cfg_path = Path(config_path).resolve() if config_path else DEFAULT_SOURCES_CONFIG
    config = _load_yaml_config(cfg_path)

    pinned_kb = ensure_pinned_knowledge_base(db, owner=owner)

    extracted_df = extract_sources_dataframe(config)
    extracted_rows = int(len(extracted_df))

    cleaned_df, cleaning_logs = run_cleaning_pipeline(extracted_df, config)
    templated_df = apply_row_template(cleaned_df)

    chunking_cfg = config.get("chunking") if isinstance(config.get("chunking"), dict) else {}
    strategy = str(chunking_cfg.get("strategy") or "semantic").strip().lower()
    if strategy not in {"semantic", "recursive"}:
        strategy = "semantic"
    chunk_size = int(chunking_cfg.get("chunk_size") or 500)
    chunk_overlap = int(chunking_cfg.get("chunk_overlap") or 50)

    chunks = build_chunks(
        templated_df,
        strategy=strategy,  # type: ignore[arg-type]
        chunk_size=max(100, chunk_size),
        chunk_overlap=max(0, min(chunk_overlap, chunk_size // 2)),
        cleaning_logs=cleaning_logs,
    )

    indexing_cfg = config.get("indexing") if isinstance(config.get("indexing"), dict) else {}
    keyword_db = Path(str(indexing_cfg.get("keyword_sqlite_path") or DEFAULT_KEYWORD_DB))
    if not keyword_db.is_absolute():
        keyword_db = (BASE_DIR / keyword_db).resolve()

    counts = load_chunks_to_indices(
        kb=pinned_kb,
        chunks=chunks,
        index_mode=index_mode,
        keyword_db_path=keyword_db,
    )

    return {
        "knowledge_base_id": pinned_kb.id,
        "knowledge_base_name": pinned_kb.name,
        "config_path": str(cfg_path),
        "index_mode": index_mode,
        "extracted_rows": extracted_rows,
        "cleaned_rows": int(len(templated_df)),
        "chunk_count": int(len(chunks)),
        "vector_chunks": counts["vector_chunks"],
        "keyword_chunks": counts["keyword_chunks"],
        "cleaning_logs": cleaning_logs,
        "chunk_strategy": strategy,
        "chunk_size": chunk_size,
        "chunk_overlap": chunk_overlap,
        "indexed_at": datetime.now(timezone.utc).isoformat(),
    }