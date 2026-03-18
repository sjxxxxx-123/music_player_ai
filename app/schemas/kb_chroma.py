import os
import json
import re
import hashlib
import time
import io
from pathlib import Path
from typing import Dict, Any, Optional, List
from uuid import uuid4
from datetime import datetime, timezone
import pymysql
import torch
from sentence_transformers import SentenceTransformer
from langchain_text_splitters import RecursiveCharacterTextSplitter
import chromadb
from chromadb.config import Settings
from fastapi import UploadFile

# ---------- 配置区域 ----------
DB_CONFIG = {
    'host': os.getenv('DB_HOST', 'localhost'),
    'port': int(os.getenv('DB_PORT', 3306)),
    'user': os.getenv('DB_USER', 'root'),
    'password': os.getenv('DB_PASSWORD', '024513'),
    'database': os.getenv('DB_NAME', 'music'),
    'charset': 'utf8mb4'
}

CHROMA_PERSIST_DIR = "./chroma_data"  # Chroma 数据持久化目录
KB_META_DIR = "kb_meta"  # 存放知识库元数据的目录

# ---------- 本地 BGE 模型 ----------
class LocalBGEEmbeddings:
    def __init__(self, device="cpu"):
        self.device = device
        self.model = self._load_model()
        self.query_prefix = "为这个句子生成表示以用于检索相关文档："

    def _load_model(self):
        # 请根据你的本地模型路径修改
        base_dir = os.path.dirname(os.path.abspath(__file__))
        model_path = os.path.join(base_dir, "local_models", "models--BAAI--bge-base-zh-v1.5", "snapshots", "f03589ceff5aac7111bd60cfc7d497ca17ecac65")
        try:
            model = SentenceTransformer(
                model_name_or_path=model_path,
                device=self.device,
                cache_folder=os.path.join(base_dir, "local_models")
            )
            print(f"✅ BGE 模型加载成功，运行在 {self.device} 上")
            return model
        except Exception as e:
            print(f"❌ 模型加载失败：{e}")
            raise

    def embed_query(self, text):
        if not text or not text.strip():
            return []
        text = text.strip()
        embeddings = self.model.encode(
            self.query_prefix + text,
            normalize_embeddings=True,
            batch_size=1,
            show_progress_bar=False
        )
        return embeddings.tolist()

    def embed_documents(self, texts, batch_size=32):
        texts = [text.strip() for text in texts if text and text.strip()]
        if not texts:
            return []
        embeddings = self.model.encode(
            texts,
            normalize_embeddings=True,
            batch_size=batch_size,
            show_progress_bar=True,
            convert_to_numpy=True
        )
        return embeddings.tolist()

# 初始化模型（全局单例）
device = "cuda" if torch.cuda.is_available() else "cpu"
embedding_model = LocalBGEEmbeddings(device=device)

# ---------- Chroma 客户端 ----------
def _get_chroma_client():
    """初始化并返回 Chroma 客户端（持久化到本地）"""
    os.makedirs(CHROMA_PERSIST_DIR, exist_ok=True)
    client = chromadb.PersistentClient(
        path=CHROMA_PERSIST_DIR,
        settings=Settings(anonymized_telemetry=False)
    )
    return client

# ---------- 辅助函数 ----------
def _slugify(value: str) -> str:
    normalized = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip()).strip("-").lower()
    if not normalized:
        normalized = hashlib.md5(value.encode("utf-8")).hexdigest()[:10]
    normalized = re.sub(r"-+", "-", normalized)
    return normalized[:30]

def _gen_collection_name(kb_name: str) -> str:
    """生成 Chroma collection 名称（存入 chroma_collection_name 字段）"""
    return f"kb-{_slugify(kb_name)}-{uuid4().hex[:8]}"

# ---------- 元数据管理 ----------
def _ensure_kb_meta_dir() -> None:
    os.makedirs(KB_META_DIR, exist_ok=True)

def _kb_meta_path(kb_id: int) -> str:
    _ensure_kb_meta_dir()
    return os.path.join(KB_META_DIR, f"{kb_id}.json")

def _load_kb_meta(kb_id: int, owner_name: str = "") -> Dict[str, Any]:
    path = _kb_meta_path(kb_id)
    default = {
        "department": None,
        "owner_name": owner_name,
        "status": "active",
        "deleted_at": None,
    }
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        if isinstance(payload, dict):
            default.update(payload)
    except Exception:
        pass
    return default

def _save_kb_meta(kb_id: int, payload: Dict[str, Any]) -> None:
    path = _kb_meta_path(kb_id)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

# ---------- 向量计数 ----------
def _vector_count(collection_name: str) -> Optional[int]:
    """返回 Chroma collection 中的文档数量"""
    try:
        client = _get_chroma_client()
        collection = client.get_collection(name=collection_name)
        return collection.count()
    except Exception:
        return None

# ---------- 文档计数 ----------
def _count_documents(conn, kb_id: int) -> int:
    with conn.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) AS c FROM documents WHERE knowledge_base_id = %s", (kb_id,))
        row = cursor.fetchone()
    return int((row or {}).get("c", 0))

# ---------- 构建返回对象 ----------
def _build_kb_item(row: Dict[str, Any], doc_count: int = 0) -> Dict[str, Any]:
    meta = _load_kb_meta(int(row["id"]), owner_name=row.get("owner_username") or "")
    status = str(meta.get("status") or "active")
    if status not in {"active", "archived", "deleted"}:
        status = "active"

    collection_name = row.get("chroma_collection_name")
    return {
        "id": int(row["id"]),
        "name": row.get("name"),
        "description": row.get("description"),
        "owner_id": int(row.get("owner_id") or 0),
        "owner_name": meta.get("owner_name") or row.get("owner_username"),
        "department": meta.get("department"),
        "status": status,
        "embedding_model_name": row.get("embedding_model_name"),
        "collection_name": collection_name,  # 返回时用更通用的字段名
        "document_count": int(doc_count),
        "vector_count": _vector_count(collection_name) if collection_name else 0,
        "created_at": str(row.get("created_at")),
        "updated_at": str(row.get("updated_at")),
        "deleted_at": meta.get("deleted_at"),
    }

# ---------- 1. 创建知识库 ----------
def create_knowledge_base_local(
    name: str,
    description: Optional[str] = None,
    department: Optional[str] = None,
    owner_name: Optional[str] = None,
    owner_id: int = 14,
    embedding_model_name: Optional[str] = None,
    vector_dim: int = 768,  # Chroma 不强制需要，但保留兼容
) -> Dict[str, Any]:
    if not name or not str(name).strip():
        return {"success": False, "error": "知识库名称不能为空"}

    default_model = "bge-base-zh-v1.5"
    embedding_model = embedding_model_name or default_model
    collection_name = _gen_collection_name(name)

    conn = None
    try:
        conn = pymysql.connect(**DB_CONFIG, cursorclass=pymysql.cursors.DictCursor)
        with conn.cursor() as cursor:
            cursor.execute("SELECT id, username FROM users WHERE id = %s", (owner_id,))
            user_row = cursor.fetchone()
            if not user_row:
                cursor.execute("SELECT id, username FROM users ORDER BY id LIMIT 1")
                user_row = cursor.fetchone()
                if not user_row:
                    return {"success": False, "error": "数据库中没有用户，请先创建用户"}
                owner_id = user_row["id"]

            # 在 Chroma 中创建 collection（如果不存在）
            client = _get_chroma_client()
            try:
                client.get_collection(name=collection_name)
            except Exception:
                client.create_collection(
                    name=collection_name,
                    metadata={"embedding_model": embedding_model, "kb_name": name}
                )

            # 插入数据库记录，使用 chroma_collection_name 字段
            sql = """
                INSERT INTO knowledge_bases (name, description, owner_id, embedding_model_name, chroma_collection_name)
                VALUES (%s, %s, %s, %s, %s)
            """
            cursor.execute(sql, (name, description, owner_id, embedding_model, collection_name))
            kb_id = int(cursor.lastrowid)

            cursor.execute("SELECT * FROM knowledge_bases WHERE id = %s", (kb_id,))
            kb_row = cursor.fetchone()

        conn.commit()

        _save_kb_meta(
            kb_id,
            {
                "department": department,
                "owner_name": owner_name or user_row.get("username") or "",
                "status": "active",
                "deleted_at": None,
            }
        )

        return {
            "success": True,
            "knowledge_base": _build_kb_item({**(kb_row or {}), "owner_username": user_row.get("username")}, doc_count=0),
        }
    except Exception as e:
        return {"success": False, "error": f"创建知识库失败: {str(e)}"}
    finally:
        if conn:
            conn.close()

# ---------- 2. 列出知识库 ----------
def list_knowledge_bases_local(
    name: Optional[str] = None,
    department: Optional[str] = None,
    status: Optional[str] = None,
    created_after: Optional[str] = None,
    created_before: Optional[str] = None,
    include_deleted: bool = False,
) -> Dict[str, Any]:
    conn = None
    try:
        conn = pymysql.connect(**DB_CONFIG, cursorclass=pymysql.cursors.DictCursor)
        conditions: List[str] = []
        args: List[Any] = []

        if name:
            conditions.append("kb.name LIKE %s")
            args.append(f"%{name}%")
        if created_after:
            conditions.append("kb.created_at >= %s")
            args.append(created_after)
        if created_before:
            conditions.append("kb.created_at <= %s")
            args.append(created_before)

        where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        sql = f"""
            SELECT
                kb.*, u.username AS owner_username,
                COUNT(d.id) AS document_count
            FROM knowledge_bases kb
            LEFT JOIN users u ON u.id = kb.owner_id
            LEFT JOIN documents d ON d.knowledge_base_id = kb.id
            {where_sql}
            GROUP BY kb.id
            ORDER BY kb.created_at DESC
        """

        with conn.cursor() as cursor:
            cursor.execute(sql, args)
            rows = cursor.fetchall() or []

        items: List[Dict[str, Any]] = []
        for row in rows:
            item = _build_kb_item(row, doc_count=int(row.get("document_count") or 0))
            if not include_deleted and item["status"] == "deleted":
                continue
            if department and item.get("department") != department:
                continue
            if status and item.get("status") != status:
                continue
            items.append(item)

        return {"success": True, "total": len(items), "items": items}
    except Exception as e:
        return {"success": False, "error": f"查询知识库失败: {str(e)}"}
    finally:
        if conn:
            conn.close()

# ---------- 3. 更新知识库 ----------
def update_knowledge_base_local(
    kb_id: int,
    name: Optional[str] = None,
    description: Optional[str] = None,
    department: Optional[str] = None,
    owner_name: Optional[str] = None,
    embedding_model_name: Optional[str] = None,
    status: Optional[str] = None,
    files: Optional[List[UploadFile]] = None,
    chunk_size: int = 500,
    chunk_overlap: int = 50
) -> Dict[str, Any]:
    if kb_id <= 0:
        return {"success": False, "error": "kb_id 必须为正整数"}

    conn = None
    try:
        conn = pymysql.connect(**DB_CONFIG, cursorclass=pymysql.cursors.DictCursor)
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT kb.*, u.username AS owner_username FROM knowledge_bases kb LEFT JOIN xs_user u ON u.id=kb.owner_id WHERE kb.id=%s",
                (kb_id,),
            )
            row = cursor.fetchone()
            if not row:
                return {"success": False, "error": f"知识库 {kb_id} 不存在"}

            updates: List[str] = []
            args: List[Any] = []
            if name is not None:
                updates.append("name=%s")
                args.append(name)
            if description is not None:
                updates.append("description=%s")
                args.append(description)
            if embedding_model_name is not None:
                updates.append("embedding_model_name=%s")
                args.append(embedding_model_name)

            if updates:
                sql = f"UPDATE knowledge_bases SET {', '.join(updates)} WHERE id=%s"
                args.append(kb_id)
                cursor.execute(sql, args)

            cursor.execute(
                "SELECT kb.*, u.username AS owner_username FROM knowledge_bases kb LEFT JOIN xs_user u ON u.id=kb.owner_id WHERE kb.id=%s",
                (kb_id,),
            )
            new_row = cursor.fetchone() or row
            doc_count = _count_documents(conn, kb_id)

        conn.commit()

        meta = _load_kb_meta(kb_id, owner_name=row.get("owner_username") or "")
        if department is not None:
            meta["department"] = department
        if owner_name is not None:
            meta["owner_name"] = owner_name
        if status is not None:
            if status not in {"active", "archived", "deleted"}:
                return {"success": False, "error": "status 仅支持 active/archived/deleted"}
            meta["status"] = status
            if status == "deleted":
                meta["deleted_at"] = datetime.now(timezone.utc).isoformat()
            elif meta.get("deleted_at"):
                meta["deleted_at"] = None
        _save_kb_meta(kb_id, meta)

        # 处理上传的文件
        uploaded_files = []
        if files:
            for file in files:
                try:
                    # 读取文件内容
                    data = file.file.read()
                    # 解析文件
                    content = parse_document(file.filename or "document", data)
                    # 生成文件路径
                    file_path = f"uploads/{kb_id}/{file.filename}"
                    os.makedirs(os.path.dirname(file_path), exist_ok=True)
                    with open(file_path, "wb") as f:
                        f.write(data)
                    # 添加文档到知识库
                    title = Path(file.filename or "document").stem
                    add_result = add_document_to_kb(
                        kb_id=kb_id,
                        title=title,
                        content=content,
                        file_path=file_path,
                        chunk_size=chunk_size,
                        chunk_overlap=chunk_overlap
                    )
                    uploaded_files.append({
                        "filename": file.filename,
                        "result": add_result
                    })
                except Exception as e:
                    uploaded_files.append({
                        "filename": file.filename,
                        "error": str(e)
                    })
        
        result = {
            "success": True,
            "knowledge_base": _build_kb_item(new_row, doc_count=doc_count),
        }
        if uploaded_files:
            result["uploaded_files"] = uploaded_files
        
        return result
    except Exception as e:
        return {"success": False, "error": f"更新知识库失败: {str(e)}"}
    finally:
        if conn:
            conn.close()

# ---------- 4. 删除知识库 ----------
def delete_knowledge_base_local(kb_id: int, mode: str = "logical") -> Dict[str, Any]:
    if kb_id <= 0:
        return {"success": False, "error": "kb_id 必须为正整数"}
    if mode not in {"logical", "physical"}:
        return {"success": False, "error": "mode 仅支持 logical 或 physical"}

    conn = None
    try:
        conn = pymysql.connect(**DB_CONFIG, cursorclass=pymysql.cursors.DictCursor)
        with conn.cursor() as cursor:
            cursor.execute("SELECT * FROM knowledge_bases WHERE id=%s", (kb_id,))
            row = cursor.fetchone()
            if not row:
                return {"success": False, "error": f"知识库 {kb_id} 不存在"}

            if mode == "logical":
                meta = _load_kb_meta(kb_id)
                meta["status"] = "deleted"
                meta["deleted_at"] = datetime.now(timezone.utc).isoformat()
                _save_kb_meta(kb_id, meta)
                return {
                    "success": True,
                    "knowledge_base_id": kb_id,
                    "mode": "logical",
                    "message": "知识库已逻辑删除",
                }

            # 物理删除前检查是否有文档或日志引用
            cursor.execute("SELECT COUNT(*) AS c FROM documents WHERE knowledge_base_id=%s", (kb_id,))
            doc_count = int((cursor.fetchone() or {}).get("c", 0))
            cursor.execute("SELECT COUNT(*) AS c FROM chat_logs WHERE knowledge_base_id=%s", (kb_id,))
            log_count = int((cursor.fetchone() or {}).get("c", 0))

            if doc_count > 0 or log_count > 0:
                return {
                    "success": False,
                    "error": f"存在外部引用，无法物理删除（documents={doc_count}, chat_logs={log_count}）",
                }

            # 删除 Chroma collection
            collection_name = row.get("chroma_collection_name")
            if collection_name:
                try:
                    client = _get_chroma_client()
                    client.delete_collection(name=collection_name)
                except Exception:
                    pass

            # 删除数据库记录
            cursor.execute("DELETE FROM knowledge_bases WHERE id=%s", (kb_id,))

        conn.commit()

        meta_file = _kb_meta_path(kb_id)
        if os.path.exists(meta_file):
            try:
                os.remove(meta_file)
            except Exception:
                pass

        return {
            "success": True,
            "knowledge_base_id": kb_id,
            "mode": "physical",
            "message": "知识库已物理删除",
        }
    except Exception as e:
        return {"success": False, "error": f"删除知识库失败: {str(e)}"}
    finally:
        if conn:
            conn.close()

# ---------- 5. 克隆知识库 ----------
def clone_knowledge_base_local(
    source_kb_id: int,
    new_name: str,
    description: Optional[str] = None,
    department: Optional[str] = None,
    owner_name: Optional[str] = None,
    owner_id: int = 14,  # 改为存在的用户ID
    embedding_model_name: Optional[str] = None,
    include_documents: bool = True,
    include_vectors: bool = True,
) -> Dict[str, Any]:
    if source_kb_id <= 0:
        return {"success": False, "error": "source_kb_id 必须为正整数"}
    if not new_name or not new_name.strip():
        return {"success": False, "error": "新知识库名称不能为空"}

    conn = None
    try:
        conn = pymysql.connect(**DB_CONFIG, cursorclass=pymysql.cursors.DictCursor)
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT kb.*, u.username AS owner_username FROM knowledge_bases kb LEFT JOIN xs_user u ON u.id=kb.owner_id WHERE kb.id=%s",
                (source_kb_id,)
            )
            source = cursor.fetchone()
            if not source:
                return {"success": False, "error": f"源知识库 {source_kb_id} 不存在"}

            cursor.execute("SELECT id, username FROM users WHERE id=%s", (owner_id,))
            target_owner = cursor.fetchone()
            if not target_owner:
                return {"success": False, "error": f"owner_id={owner_id} 不存在"}

            model = embedding_model_name or source.get("embedding_model_name")
            target_collection = _gen_collection_name(new_name)

            # 创建目标 Chroma collection
            client = _get_chroma_client()
            source_collection_name = source.get("chroma_collection_name")
            if not source_collection_name:
                return {"success": False, "error": "源知识库缺少 collection 名称字段"}

            # 创建新的 collection
            try:
                client.get_collection(name=target_collection)
            except Exception:
                client.create_collection(
                    name=target_collection,
                    metadata={"embedding_model": model, "kb_name": new_name, "cloned_from": source_collection_name}
                )

            # 插入新知识库记录
            target_desc = description if description is not None else source.get("description")
            cursor.execute(
                """
                INSERT INTO knowledge_bases (name, description, owner_id, embedding_model_name, chroma_collection_name)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (new_name, target_desc, owner_id, model, target_collection)
            )
            target_kb_id = int(cursor.lastrowid)

            if include_documents:
                cursor.execute("SELECT * FROM documents WHERE knowledge_base_id=%s", (source_kb_id,))
                docs = cursor.fetchall() or []
                for idx, doc in enumerate(docs):
                    unique_hash = hashlib.sha256(
                        f"{doc.get('content_hash')}:{source_kb_id}:{target_kb_id}:{idx}:{time.time_ns()}".encode("utf-8")
                    ).hexdigest()
                    cursor.execute(
                        """
                        INSERT INTO documents (knowledge_base_id, title, file_path, content_hash, status)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        (
                            target_kb_id,
                            doc.get("title"),
                            doc.get("file_path"),
                            unique_hash,
                            doc.get("status") or "uploaded",
                        )
                    )

            cursor.execute(
                "SELECT kb.*, u.username AS owner_username FROM knowledge_bases kb LEFT JOIN xs_user u ON u.id=kb.owner_id WHERE kb.id=%s",
                (target_kb_id,)
            )
            target_row = cursor.fetchone()

        conn.commit()

        src_meta = _load_kb_meta(source_kb_id, owner_name=source.get("owner_username") or "")
        _save_kb_meta(
            target_kb_id,
            {
                "department": department if department is not None else src_meta.get("department"),
                "owner_name": owner_name if owner_name is not None else (target_owner.get("username") or src_meta.get("owner_name")),
                "status": "active",
                "deleted_at": None,
            }
        )

        if include_vectors and source_collection_name:
            try:
                _clone_collection_vectors(source_collection_name, target_collection)
            except Exception as e:
                print(f"克隆向量失败: {e}")

        conn2 = pymysql.connect(**DB_CONFIG, cursorclass=pymysql.cursors.DictCursor)
        try:
            doc_count = _count_documents(conn2, target_kb_id)
        finally:
            conn2.close()

        return {
            "success": True,
            "knowledge_base": _build_kb_item(target_row or {}, doc_count=doc_count),
            "cloned_from": source_kb_id,
        }
    except Exception as e:
        return {"success": False, "error": f"克隆知识库失败: {str(e)}"}
    finally:
        if conn:
            conn.close()

# ---------- 辅助函数：克隆 collection 向量 ----------
def _clone_collection_vectors(source_collection_name: str, target_collection_name: str):
    """从源 Chroma collection 复制所有数据到目标 collection"""
    client = _get_chroma_client()
    source = client.get_collection(name=source_collection_name)
    target = client.get_collection(name=target_collection_name)

    # 分批获取源数据
    batch_size = 100
    offset = 0
    while True:
        data = source.get(limit=batch_size, offset=offset, include=["documents", "metadatas", "embeddings"])
        ids = data.get("ids", [])
        if not ids:
            break
        # 准备目标数据
        target.add(
            ids=ids,
            documents=data.get("documents"),
            metadatas=data.get("metadatas"),
            embeddings=data.get("embeddings")
        )
        offset += len(ids)

# ---------- 文件处理功能 ----------

def _ext(filename: str) -> str:
    """获取文件扩展名"""
    return Path(filename).suffix.lower().lstrip(".")

def _validate_file(file: UploadFile) -> None:
    """校验文件类型"""
    allowed_extensions = {"pdf", "docx", "txt", "md", "docs", "csv", "xlsx", "xls"}
    ext = _ext(file.filename or "")
    if ext not in allowed_extensions:
        raise ValueError(f"不支持的文件类型 .{ext}，允许：{', '.join(sorted(allowed_extensions))}")

def _parse_pdf(data: bytes) -> str:
    """解析PDF文件"""
    try:
        import pypdf
    except ImportError:
        raise ImportError("解析 PDF 需要安装 pypdf：pip install pypdf")
    
    reader = pypdf.PdfReader(io.BytesIO(data))
    parts = []
    for page in reader.pages:
        text = page.extract_text() or ""
        parts.append(text)
    return "\n\n".join(parts)

def _parse_docx(data: bytes) -> str:
    """解析DOCX文件"""
    try:
        import docx
    except ImportError:
        raise ImportError("解析 DOCX 需要安装 python-docx：pip install python-docx")
    
    doc = docx.Document(io.BytesIO(data))
    return "\n\n".join(p.text for p in doc.paragraphs if p.text.strip())

def _parse_text(data: bytes) -> str:
    """解析文本文件"""
    return data.decode("utf-8", errors="ignore")

def parse_document(filename: str, data: bytes) -> str:
    """根据文件类型解析文档"""
    ext = _ext(filename)
    if ext == "pdf":
        return _parse_pdf(data)
    if ext in ["docx", "docs"]:
        return _parse_docx(data)
    if ext in ["txt", "md"]:
        return _parse_text(data)
    raise ValueError(f"不支持解析文件类型 .{ext}")

# ---------- 文档添加函数 ----------
import hashlib

def add_document_to_kb(
    kb_id: int,
    title: str,
    content: str,
    file_path: str = None,
    chunk_size: int = 500,
    chunk_overlap: int = 50
) -> Dict[str, Any]:
    """将文档添加到知识库，分块、向量化并存储到 Chroma。如果文档内容已存在，则返回重复文档信息。"""
    # 1. 获取知识库信息
    conn = pymysql.connect(**DB_CONFIG, cursorclass=pymysql.cursors.DictCursor)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT chroma_collection_name, embedding_model_name FROM knowledge_bases WHERE id = %s", (kb_id,))
            row = cursor.fetchone()
            if not row:
                return {"success": False, "error": f"知识库 {kb_id} 不存在"}
            collection_name = row["chroma_collection_name"]
    finally:
        conn.close()

    # 2. 计算内容哈希（用于去重）
    content_hash = hashlib.md5(content.encode('utf-8')).hexdigest()

    # 3. 检查是否已存在相同内容的文档
    conn = pymysql.connect(**DB_CONFIG, cursorclass=pymysql.cursors.DictCursor)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM documents WHERE knowledge_base_id = %s AND content_hash = %s",
                (kb_id, content_hash)
            )
            existing = cursor.fetchone()
            if existing:
                # 已存在，返回重复信息
                return {
                    "success": True,
                    "duplicate": True,
                    "document_id": existing["id"],
                    "message": "文档内容已存在于知识库中，未重复添加"
                }
    finally:
        conn.close()

    # 4. 文本分块
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", "。", "！", "？", "，", "、", " "]
    )
    chunks = splitter.split_text(content)
    if not chunks:
        return {"success": False, "error": "文档内容为空或分块后无结果"}

    # 5. 生成向量
    try:
        embeddings = embedding_model.embed_documents(chunks, batch_size=32)
    except Exception as e:
        return {"success": False, "error": f"向量生成失败: {e}"}

    # 6. 插入文档记录（包括 content_hash）
    conn = pymysql.connect(**DB_CONFIG, cursorclass=pymysql.cursors.DictCursor)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO documents (knowledge_base_id, title, file_path, status, content_hash) VALUES (%s, %s, %s, %s, %s)",
                (kb_id, title, file_path, "ready", content_hash)
            )
            doc_id = cursor.lastrowid
        conn.commit()
    except Exception as e:
        conn.rollback()
        return {"success": False, "error": f"插入文档记录失败: {e}"}
    finally:
        conn.close()

    # 7. 写入 Chroma
    client = _get_chroma_client()
    collection = client.get_collection(name=collection_name)

    ids = [f"doc_{doc_id}_chunk_{i}" for i in range(len(chunks))]
    safe_file_path = file_path if file_path is not None else ""
    metadatas = [{
        "document_id": doc_id,
        "chunk_index": i,
        "title": title,
        "file_path": safe_file_path
    } for i in range(len(chunks))]

    try:
        collection.add(
            ids=ids,
            documents=chunks,
            embeddings=embeddings,
            metadatas=metadatas
        )
    except Exception as e:
        return {"success": False, "error": f"Chroma 批量写入失败: {e}"}

    # 8. 记录分块到 MySQL（可选）
    conn = pymysql.connect(**DB_CONFIG, cursorclass=pymysql.cursors.DictCursor)
    try:
        with conn.cursor() as cursor:
            for i, chunk in enumerate(chunks):
                cursor.execute(
                    "INSERT INTO document_chunks (document_id, chunk_index, content) VALUES (%s, %s, %s)",
                    (doc_id, i, chunk)
                )
        conn.commit()
    except Exception as e:
        print(f"记录分块到 MySQL 失败: {e}")  # 不影响主流程
    finally:
        conn.close()

    return {
        "success": True,
        "duplicate": False,
        "document_id": doc_id,
        "chunks_count": len(chunks)
    }
# ---------- 文件上传处理函数 ----------
async def upload_file_to_kb(
    kb_id: int,
    file: UploadFile,
    chunk_size: int = 500,
    chunk_overlap: int = 50
) -> Dict[str, Any]:
    """上传文件到知识库，支持pdf、docx、docs、txt、md格式"""
    # 1. 校验文件类型
    _validate_file(file)
    
    # 2. 读取文件内容
    data = await file.read()
    
    # 3. 解析文件
    try:
        content = parse_document(file.filename or "document", data)
    except Exception as e:
        return {"success": False, "error": f"文件解析失败: {str(e)}"}
    
    # 4. 生成文件路径（可选）
    file_path = f"uploads/{kb_id}/{file.filename}"
    os.makedirs(os.path.dirname(file_path), exist_ok=True)
    with open(file_path, "wb") as f:
        f.write(data)
    
    # 5. 添加文档到知识库
    title = Path(file.filename or "document").stem
    result = add_document_to_kb(
        kb_id=kb_id,
        title=title,
        content=content,
        file_path=file_path,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap
    )
    
    return result

# ---------- 搜索函数 ----------
def search_kb(kb_id: int, query: str, top_k: int = 10) -> Dict[str, Any]:
    """在知识库中检索相似文本块"""
    # 1. 获取 collection 名称
    conn = pymysql.connect(**DB_CONFIG, cursorclass=pymysql.cursors.DictCursor)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT chroma_collection_name FROM knowledge_bases WHERE id = %s", (kb_id,))
            row = cursor.fetchone()
            if not row:
                return {"success": False, "error": f"知识库 {kb_id} 不存在"}
            collection_name = row["chroma_collection_name"]
    finally:
        conn.close()

    # 2. 生成查询向量
    try:
        query_vec = embedding_model.embed_query(query)
    except Exception as e:
        return {"success": False, "error": f"查询向量生成失败: {e}"}

    # 3. 执行 Chroma 相似度搜索
    client = _get_chroma_client()
    collection = client.get_collection(name=collection_name)
    try:
        results = collection.query(
            query_embeddings=[query_vec],
            n_results=top_k,
            include=["documents", "metadatas", "distances"]
        )
    except Exception as e:
        return {"success": False, "error": f"搜索失败: {e}"}

    # 4. 整理结果
    output = []
    if results and results['ids'] and results['ids'][0]:
        for i in range(len(results['ids'][0])):
            output.append({
                "score": 1 - results['distances'][0][i] if results['distances'] else 0,
                "text": results['documents'][0][i],
                "document_id": results['metadatas'][0][i].get("document_id"),
                "chunk_index": results['metadatas'][0][i].get("chunk_index"),
                "metadata": results['metadatas'][0][i]
            })

    return {"success": True, "total": len(output), "results": output}

# ---------- 主函数示例 ----------
if __name__ == "__main__":
    cloned_id=5
    print("\n=== 物理删除克隆库 ===")
    # 注意：物理删除会检查是否有文档引用，若有则拒绝。这里先手动删除文档（仅示例，生产环境应谨慎）
    conn = pymysql.connect(**DB_CONFIG)
    try:
        with conn.cursor() as cursor:
            cursor.execute("DELETE FROM documents WHERE knowledge_base_id = %s", (cloned_id,))
        conn.commit()
    finally:
        conn.close()
    phys_del = delete_knowledge_base_local(cloned_id, mode="physical")
    if phys_del["success"]:
        print(f"✅ {phys_del['message']}")
    else:
        print(f"❌ 物理删除失败：{phys_del['error']}")
