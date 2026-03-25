from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from langchain_text_splitters import RecursiveCharacterTextSplitter
from sqlalchemy import select
from sqlalchemy.orm import Session
import yaml

from app.core.chroma import get_chroma_client
from app.core.config import BASE_DIR, settings
from app.models.document import Document
from app.models.knowledge_base import KnowledgeBase
from app.services.chat.llm_gateway import llm_gateway
from app.services.chat.netease_tools import (
    get_album_detail,
    get_artist_info,
    get_similar_songs,
    get_song_artists,
    get_song_comments_by_id,
    get_song_comments_by_name,
    get_song_lyric,
    search_song,
    search_suggest,
)
from app.services.chat.pandas_sandbox import SandboxError, run_pandas_code


class ToolExecutionError(ValueError):
    pass


_CHUNK_SIZE = 800
_CHUNK_OVERLAP = 100
_TOOL_INGEST_DIR = BASE_DIR / "data" / "tool_ingest"

_NETEASE_BUILTIN_TOOLS: list[dict[str, Any]] = [
    {
        "name": "netease_search_song",
        "description": "网易云搜索歌曲（支持歌名、艺人名、关键词）。",
        "args_schema": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "搜索关键词，如 周杰伦 稻香"},
                "limit": {"type": "integer", "description": "返回条数，1-30", "default": 10},
                "auto_ingest_to_kb": {"type": "boolean", "description": "是否自动写入知识库向量库", "default": False},
                "knowledge_base_id": {"type": "integer", "description": "目标知识库ID（可选，不传则尝试使用当前会话首个知识库）"},
            },
            "required": ["keyword"],
        },
    },
    {
        "name": "netease_get_song_lyric",
        "description": "根据歌曲ID获取网易云歌词。",
        "args_schema": {
            "type": "object",
            "properties": {
                "song_id": {"type": "integer", "description": "歌曲ID"},
                "auto_ingest_to_kb": {"type": "boolean", "description": "是否自动写入知识库向量库", "default": False},
                "knowledge_base_id": {"type": "integer", "description": "目标知识库ID（可选）"},
            },
            "required": ["song_id"],
        },
    },
    {
        "name": "netease_get_album_detail",
        "description": "根据专辑ID获取网易云专辑详情与曲目。",
        "args_schema": {
            "type": "object",
            "properties": {
                "album_id": {"type": "integer", "description": "专辑ID"},
                "auto_ingest_to_kb": {"type": "boolean", "description": "是否自动写入知识库向量库", "default": False},
                "knowledge_base_id": {"type": "integer", "description": "目标知识库ID（可选）"},
            },
            "required": ["album_id"],
        },
    },
    {
        "name": "netease_get_artist_info",
        "description": "根据歌手ID获取网易云歌手详情。",
        "args_schema": {
            "type": "object",
            "properties": {
                "singer_id": {"type": "integer", "description": "歌手ID"},
                "auto_ingest_to_kb": {"type": "boolean", "description": "是否自动写入知识库向量库", "default": False},
                "knowledge_base_id": {"type": "integer", "description": "目标知识库ID（可选）"},
            },
            "required": ["singer_id"],
        },
    },
    {
        "name": "netease_get_similar_songs",
        "description": "根据歌曲ID获取网易云相似歌曲。",
        "args_schema": {
            "type": "object",
            "properties": {
                "song_id": {"type": "integer", "description": "歌曲ID"},
                "limit": {"type": "integer", "description": "返回条数，1-30", "default": 10},
                "auto_ingest_to_kb": {"type": "boolean", "description": "是否自动写入知识库向量库", "default": False},
                "knowledge_base_id": {"type": "integer", "description": "目标知识库ID（可选）"},
            },
            "required": ["song_id"],
        },
    },
    {
        "name": "netease_search_suggest",
        "description": "网易云搜索联想建议（歌曲/专辑等）。",
        "args_schema": {
            "type": "object",
            "properties": {
                "keywords": {"type": "string", "description": "联想关键词"},
                "auto_ingest_to_kb": {"type": "boolean", "description": "是否自动写入知识库向量库", "default": False},
                "knowledge_base_id": {"type": "integer", "description": "目标知识库ID（可选）"},
            },
            "required": ["keywords"],
        },
    },
    {
        "name": "netease_get_song_artists",
        "description": "根据歌曲ID列表查询歌手信息。",
        "args_schema": {
            "type": "object",
            "properties": {
                "song_ids": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "歌曲ID数组，如 [347230, 386538]",
                },
                "auto_ingest_to_kb": {"type": "boolean", "description": "是否自动写入知识库向量库", "default": False},
                "knowledge_base_id": {"type": "integer", "description": "目标知识库ID（可选）"},
            },
            "required": ["song_ids"],
        },
    },
    {
        "name": "netease_get_song_comments_by_id",
        "description": "根据歌曲ID查询评论（支持分页）。",
        "args_schema": {
            "type": "object",
            "properties": {
                "song_id": {"type": "integer", "description": "歌曲ID"},
                "limit": {"type": "integer", "description": "评论条数，1-500", "default": 50},
                "offset": {"type": "integer", "description": "分页偏移", "default": 0},
                "auto_ingest_to_kb": {"type": "boolean", "description": "是否自动写入知识库向量库", "default": False},
                "knowledge_base_id": {"type": "integer", "description": "目标知识库ID（可选）"},
            },
            "required": ["song_id"],
        },
    },
    {
        "name": "netease_get_song_comments_by_name",
        "description": "根据歌曲名（可选歌手）搜索并获取评论。",
        "args_schema": {
            "type": "object",
            "properties": {
                "song_name": {"type": "string", "description": "歌曲名称"},
                "artist": {"type": "string", "description": "歌手名称（可选）"},
                "limit": {"type": "integer", "description": "评论条数，1-500", "default": 50},
                "offset": {"type": "integer", "description": "分页偏移", "default": 0},
                "auto_ingest_to_kb": {"type": "boolean", "description": "是否自动写入知识库向量库", "default": False},
                "knowledge_base_id": {"type": "integer", "description": "目标知识库ID（可选）"},
            },
            "required": ["song_name"],
        },
    },
]


def _to_int(value: Any) -> int | None:
    try:
        if value is None:
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "on", "是", "开启"}
    return False


def _truncate_text(text: str, max_chars: int = 5000) -> str:
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "\n...（已截断）"


def _normalize_tool_definition(item: dict[str, Any]) -> dict[str, Any] | None:
    name = str(item.get("name") or "").strip()
    description = str(item.get("description") or "").strip()
    args_schema = item.get("args_schema")
    if not name or not description or not isinstance(args_schema, dict):
        return None
    return {
        "name": name,
        "description": description,
        "args_schema": args_schema,
    }


class ToolRegistry:
    def __init__(self) -> None:
        self._registry_path = self._resolve_path(settings.chat.tools_registry_file)
        self._registry_path.parent.mkdir(parents=True, exist_ok=True)
        if not self._registry_path.exists():
            self._registry_path.write_text("tools: []\n", encoding="utf-8")
        self._tools: list[dict[str, Any]] = []
        self.reload()

    def _resolve_path(self, value: str) -> Path:
        path = Path(value)
        if path.is_absolute():
            return path
        return (BASE_DIR / path).resolve()

    def reload(self) -> None:
        raw = yaml.safe_load(self._registry_path.read_text(encoding="utf-8")) or {}
        rows = raw.get("tools", []) if isinstance(raw, dict) else []

        tools: list[dict[str, Any]] = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            normalized = _normalize_tool_definition(item)
            if normalized is not None:
                tools.append(normalized)

        if not any(item["name"] == "pandas_analyzer" for item in tools):
            tools.append(
                {
                    "name": "pandas_analyzer",
                    "description": "运行时数据分析工具，输入数据集引用和分析问题，返回结果摘要。",
                    "args_schema": {
                        "type": "object",
                        "properties": {
                            "dataset_ref": {"type": "string", "description": "数据集文件引用"},
                            "question": {"type": "string", "description": "分析问题"},
                        },
                        "required": ["dataset_ref", "question"],
                    },
                }
            )

        for item in _NETEASE_BUILTIN_TOOLS:
            if not any(tool["name"] == item["name"] for tool in tools):
                tools.append(item)

        self._tools = sorted(tools, key=lambda row: row["name"])

    def list_tools(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._tools]

    def to_openai_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": item["name"],
                    "description": item["description"],
                    "parameters": item["args_schema"],
                },
            }
            for item in self._tools
        ]

    def has_tool(self, name: str) -> bool:
        return any(item["name"] == name for item in self._tools)

    def execute(
        self,
        *,
        name: str,
        arguments: dict[str, Any],
        question: str,
        dataset_ref: str | None,
        model: str,
        temperature: float,
        db: Session | None = None,
        knowledge_bases: list[KnowledgeBase] | None = None,
    ) -> dict[str, Any]:
        if name == "pandas_analyzer":
            return self._execute_pandas(
                arguments=arguments,
                question=question,
                dataset_ref=dataset_ref,
                model=model,
                temperature=temperature,
            )

        if name.startswith("netease_"):
            return self._execute_netease(
                name=name,
                arguments=arguments,
                question=question,
                db=db,
                knowledge_bases=knowledge_bases or [],
            )

        raise ToolExecutionError(
            f"Tool '{name}' is registered but has no execution handler. "
            "Please implement a backend handler for this tool."
        )

    def _execute_netease(
        self,
        *,
        name: str,
        arguments: dict[str, Any],
        question: str,
        db: Session | None,
        knowledge_bases: list[KnowledgeBase],
    ) -> dict[str, Any]:
        payload: dict[str, Any]
        query_label = question

        if name == "netease_search_song":
            keyword = str(arguments.get("keyword") or question).strip()
            if not keyword:
                raise ToolExecutionError("netease_search_song requires keyword.")
            limit = _to_int(arguments.get("limit")) or 10
            payload = search_song(keyword=keyword, limit=limit)
            query_label = keyword
        elif name == "netease_get_song_lyric":
            song_id = _to_int(arguments.get("song_id"))
            if song_id is None or song_id <= 0:
                raise ToolExecutionError("netease_get_song_lyric requires positive song_id.")
            payload = get_song_lyric(song_id=song_id)
            query_label = f"song_id={song_id}"
        elif name == "netease_get_album_detail":
            album_id = _to_int(arguments.get("album_id"))
            if album_id is None or album_id <= 0:
                raise ToolExecutionError("netease_get_album_detail requires positive album_id.")
            payload = get_album_detail(album_id=album_id)
            query_label = f"album_id={album_id}"
        elif name == "netease_get_artist_info":
            singer_id = _to_int(arguments.get("singer_id"))
            if singer_id is None or singer_id <= 0:
                raise ToolExecutionError("netease_get_artist_info requires positive singer_id.")
            payload = get_artist_info(singer_id=singer_id)
            query_label = f"singer_id={singer_id}"
        elif name == "netease_get_similar_songs":
            song_id = _to_int(arguments.get("song_id"))
            if song_id is None or song_id <= 0:
                raise ToolExecutionError("netease_get_similar_songs requires positive song_id.")
            limit = _to_int(arguments.get("limit")) or 10
            payload = get_similar_songs(song_id=song_id, limit=limit)
            query_label = f"song_id={song_id}"
        elif name == "netease_search_suggest":
            keywords = str(arguments.get("keywords") or question).strip()
            if not keywords:
                raise ToolExecutionError("netease_search_suggest requires keywords.")
            payload = search_suggest(keywords=keywords)
            query_label = keywords
        elif name == "netease_get_song_artists":
            raw_ids = arguments.get("song_ids")
            song_ids: list[int] = []
            if isinstance(raw_ids, list):
                for item in raw_ids:
                    parsed = _to_int(item)
                    if parsed is not None and parsed > 0:
                        song_ids.append(parsed)
            if not song_ids:
                raise ToolExecutionError("netease_get_song_artists requires non-empty song_ids.")
            payload = get_song_artists(song_ids=song_ids)
            query_label = f"song_ids={','.join(str(x) for x in song_ids)}"
        elif name == "netease_get_song_comments_by_id":
            song_id = _to_int(arguments.get("song_id"))
            if song_id is None or song_id <= 0:
                raise ToolExecutionError("netease_get_song_comments_by_id requires positive song_id.")
            limit = _to_int(arguments.get("limit")) or 50
            offset = _to_int(arguments.get("offset")) or 0
            payload = get_song_comments_by_id(song_id=song_id, limit=limit, offset=offset)
            query_label = f"song_id={song_id}"
        elif name == "netease_get_song_comments_by_name":
            song_name = str(arguments.get("song_name") or "").strip()
            if not song_name:
                raise ToolExecutionError("netease_get_song_comments_by_name requires song_name.")
            artist_value = arguments.get("artist")
            artist = str(artist_value).strip() if isinstance(artist_value, str) and artist_value.strip() else None
            limit = _to_int(arguments.get("limit")) or 50
            offset = _to_int(arguments.get("offset")) or 0
            payload = get_song_comments_by_name(song_name=song_name, artist=artist, limit=limit, offset=offset)
            query_label = f"song_name={song_name}" if not artist else f"song_name={song_name},artist={artist}"
        else:
            raise ToolExecutionError(f"Unsupported netease tool: {name}")

        if not payload.get("success"):
            raise ToolExecutionError(str(payload.get("error") or "网易云工具调用失败"))

        markdown = self._build_netease_markdown(name=name, payload=payload)
        result: dict[str, Any] = {
            "tool_name": name,
            "result": payload,
            "output_markdown": markdown,
        }

        if _to_bool(arguments.get("auto_ingest_to_kb")):
            target_kb_id = self._resolve_target_kb_id(arguments=arguments, knowledge_bases=knowledge_bases)
            ingest = self._ingest_tool_result_to_kb(
                db=db,
                kb_id=target_kb_id,
                tool_name=name,
                query_label=query_label,
                payload=payload,
            )
            result["ingest"] = ingest
            if ingest.get("ingested"):
                result["output_markdown"] += (
                    "\n\n### 入库状态\n"
                    f"- 已写入知识库 ID: `{ingest.get('knowledge_base_id')}`\n"
                    f"- 文档 ID: `{ingest.get('document_id')}`\n"
                    f"- 向量分块数: `{ingest.get('chunk_count')}`"
                )
            else:
                result["output_markdown"] += (
                    "\n\n### 入库状态\n"
                    f"- 未写入知识库：{ingest.get('reason', '未知原因')}"
                )

        return result

    def _build_netease_markdown(self, *, name: str, payload: dict[str, Any]) -> str:
        if name == "netease_search_song":
            rows = payload.get("songs") if isinstance(payload, dict) else None
            songs = rows if isinstance(rows, list) else []
            keyword = str(payload.get("keyword") or "")
            total = int(payload.get("count") or len(songs))
            shown = songs[:10]
            downloadable = 0
            failed = 0
            for song in shown:
                if not isinstance(song, dict):
                    continue
                if str(song.get("download_url") or "").strip():
                    downloadable += 1
                else:
                    failed += 1

            lines = [
                "## 歌曲搜索结果",
                f"### “{keyword}”",
                "",
                f"- 命中: `{total}` 首",
                f"- 已展示: `{len(shown)}` 首",
                f"- 可下载: `{downloadable}` 首",
                f"- 暂不可下载: `{failed}` 首",
                "",
                "| # | 歌曲 | 歌手 | 播放 | 下载 |",
                "|---|---|---|---|---|",
            ]

            for idx, song in enumerate(shown, start=1):
                if not isinstance(song, dict):
                    continue
                song_id = song.get("id")
                title = str(song.get("name") or "未知歌曲")
                artists = song.get("artists") or []
                artists_text = ", ".join(str(x) for x in artists if x) if isinstance(artists, list) else "未知"
                artists_text = artists_text or "未知"
                song_url = str(song.get("song_url") or "").strip()
                download_url = str(song.get("download_url") or "").strip()
                download_error = str(song.get("download_error") or "").strip()

                title_cell = f"{title} (ID: {song_id})"
                play_cell = f"[播放页]({song_url})" if song_url else "-"
                if download_url:
                    download_cell = f"[下载MP3]({download_url})"
                elif download_error:
                    download_cell = f"不可用：{download_error}"
                else:
                    download_cell = "不可用：未返回下载链接"

                lines.append(
                    f"| {idx} | {title_cell} | {artists_text} | {play_cell} | {download_cell} |"
                )

            if not shown:
                lines.append("\n未返回歌曲结果。")

            lines.extend(
                [
                    "",
                    "### 下一步",
                    "- 回复 `1`：推荐这批歌曲里的相似曲风",
                    "- 回复 `2`：只保留“可下载”歌曲",
                    "- 回复 `3`：将这次结果写入知识库",
                ]
            )
            return "\n".join(lines)

        pretty = _truncate_text(json.dumps(payload, ensure_ascii=False, indent=2), max_chars=5000)
        return (
            f"## 工具执行结果（{name}）\n"
            "- 数据源: 网易云 API\n"
            f"- 成功: `{payload.get('success')}`\n\n"
            "### 结构化结果\n"
            f"```json\n{pretty}\n```"
        )

    def _resolve_target_kb_id(
        self,
        *,
        arguments: dict[str, Any],
        knowledge_bases: list[KnowledgeBase],
    ) -> int | None:
        explicit = _to_int(arguments.get("knowledge_base_id"))
        if explicit is not None and explicit > 0:
            return explicit
        if knowledge_bases:
            return knowledge_bases[0].id
        return None

    def _ingest_tool_result_to_kb(
        self,
        *,
        db: Session | None,
        kb_id: int | None,
        tool_name: str,
        query_label: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if db is None:
            return {"ingested": False, "reason": "数据库连接不可用"}
        if kb_id is None:
            return {
                "ingested": False,
                "reason": "未指定知识库：请在请求中传入 knowledge_base_ids 或 knowledge_base_id，或先创建一个知识库"
            }

        kb = db.get(KnowledgeBase, kb_id)
        if kb is None:
            return {"ingested": False, "reason": f"knowledge base {kb_id} not found"}

        serialized = json.dumps(payload, ensure_ascii=False, indent=2)
        content = (
            f"source: netease_api\n"
            f"tool: {tool_name}\n"
            f"query: {query_label}\n"
            f"fetched_at: {datetime.now(timezone.utc).isoformat()}\n\n"
            f"{serialized}"
        )
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()

        existing = db.scalar(select(Document).where(Document.content_hash == content_hash))
        if existing is not None:
            if existing.knowledge_base_id == kb_id:
                return {
                    "ingested": True,
                    "knowledge_base_id": kb_id,
                    "document_id": existing.id,
                    "chunk_count": 0,
                    "reason": "duplicate content skipped",
                }
            return {
                "ingested": False,
                "reason": "duplicate content already exists in another knowledge base",
            }

        target_dir = _TOOL_INGEST_DIR / str(kb_id)
        target_dir.mkdir(parents=True, exist_ok=True)
        file_name = f"{tool_name}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{content_hash[:8]}.json"
        file_path = target_dir / file_name
        file_path.write_text(content, encoding="utf-8")

        try:
            splitter = RecursiveCharacterTextSplitter(
                chunk_size=_CHUNK_SIZE,
                chunk_overlap=_CHUNK_OVERLAP,
                separators=["\n\n", "\n", "。", "！", "？", "；", " ", ""],
            )
            chunks = splitter.split_text(content)
            if not chunks:
                chunks = [content[:_CHUNK_SIZE]]

            document = Document(
                knowledge_base_id=kb_id,
                title=f"{tool_name}:{query_label}"[:255],
                file_path=str(file_path),
                content_hash=content_hash,
                status="indexed",
            )
            db.add(document)
            db.flush()

            collection = get_chroma_client().get_or_create_collection(name=kb.chroma_collection_name)
            chunk_ids = [f"tool_doc{document.id}_chunk{i}_{uuid4().hex[:6]}" for i in range(len(chunks))]
            metadatas = [
                {
                    "doc_id": document.id,
                    "document_id": str(document.id),
                    "title": document.title,
                    "file_path": document.file_path,
                    "document_type": "json",
                    "tool_name": tool_name,
                    "source": "netease_api",
                    "chunk_index": i,
                    "knowledge_base_id": kb.id,
                    "knowledge_base_name": kb.name,
                }
                for i in range(len(chunks))
            ]
            collection.add(ids=chunk_ids, documents=chunks, metadatas=metadatas)
            db.commit()
            db.refresh(document)

            return {
                "ingested": True,
                "knowledge_base_id": kb_id,
                "document_id": document.id,
                "chunk_count": len(chunks),
                "file_path": str(file_path),
            }
        except Exception as exc:
            db.rollback()
            return {"ingested": False, "reason": f"ingest failed: {exc}"}

    def _execute_pandas(
        self,
        *,
        arguments: dict[str, Any],
        question: str,
        dataset_ref: str | None,
        model: str,
        temperature: float,
    ) -> dict[str, Any]:
        resolved_dataset = str(arguments.get("dataset_ref") or dataset_ref or "").strip()
        if not resolved_dataset:
            raise ToolExecutionError("pandas_analyzer requires dataset_ref.")

        analysis_question = str(arguments.get("question") or question).strip() or question
        code_prompt = [
            {
                "role": "system",
                "content": (
                    "你是数据分析代码生成器。根据问题生成 pandas 代码，"
                    "输入 DataFrame 变量名固定为 df。必须把最终结果赋值给变量 result。"
                    "只输出 Python 代码，不要解释。"
                ),
            },
            {
                "role": "user",
                "content": f"问题：{analysis_question}",
            },
        ]

        generated_code = llm_gateway.generate(
            code_prompt,
            model=settings.chat.pandas_generation_model or model,
            temperature=min(temperature, 0.2),
        ).strip()

        if not generated_code or generated_code.startswith("当前未配置外部 LLM"):
            generated_code = (
                "result = {\n"
                "    'rows': int(df.shape[0]),\n"
                "    'columns': int(df.shape[1]),\n"
                "    'describe': df.describe(include='all').to_dict()\n"
                "}\n"
            )

        if generated_code.startswith("```"):
            lines = generated_code.splitlines()
            if lines:
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            generated_code = "\n".join(lines).strip()

        try:
            payload = run_pandas_code(dataset_ref=resolved_dataset, code=generated_code)
        except SandboxError as exc:
            raise ToolExecutionError(str(exc)) from exc

        markdown = (
            "## 工具执行结果（pandas_analyzer）\n"
            f"- 数据集: `{payload['dataset']['dataset_ref']}`\n"
            f"- 行数: {payload['dataset']['rows']}\n"
            f"- 列数: {payload['dataset']['columns']}\n\n"
            "### 输出\n"
            f"```\n{payload.get('result')}\n```"
        )

        return {
            "tool_name": "pandas_analyzer",
            "generated_code": generated_code,
            "result": payload.get("result"),
            "dataset": payload.get("dataset"),
            "stdout": payload.get("stdout"),
            "output_markdown": markdown,
        }



def parse_tool_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return {}
    return {}


tool_registry = ToolRegistry()
