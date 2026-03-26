from __future__ import annotations

import json
import logging
import re
from uuid import uuid4
from typing import Literal, TypedDict

from langgraph.graph import END, StateGraph
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.document import Document
from app.models.knowledge_base import KnowledgeBase
from app.schemas.chat import ChatMessage, CitationItem, RetrievalFilter, SourceItem
from app.services.chat.intent_recognizer import intent_recognizer
from app.services.chat.llm_gateway import llm_gateway
from app.services.chat.pandas_sandbox import SandboxError, run_pandas_code
from app.services.chat.query_optimizer import rewrite_query
from app.services.chat.retriever import retrieve_knowledge_sources
from app.services.chat.runtime_controls import OperationTimeoutError, run_with_timeout
from app.services.chat.tool_registry import ToolExecutionError, parse_tool_arguments, tool_registry
from app.services.composition_service import (
    build_composition_guidance_markdown,
    extract_composition_preferences,
    extract_demo_signals_from_text,
    get_popular_progressions,
    is_composition_request,
    is_lyric_request,
    suggest_progressions_from_analysis,
)

Intent = Literal[
    "knowledge_query",
    "tool_use",
    "pandas_analyzer",
    "general_chat",
    "knowledge_base_management",
    "system_help",
]

logger = logging.getLogger(__name__)


_MIN_CONFIDENCE_FOR_KB_ANSWER = 0.4


class AgentState(TypedDict):
    model: str
    temperature: float
    db: Session
    is_user_ai: bool

    user_question: str
    original_question: str
    corrected_question: str
    history: list[ChatMessage]

    knowledge_bases: list[KnowledgeBase]
    dataset_ref: str | None
    top_k: int
    score_threshold: float
    retrieval_timeout_seconds: int
    answer_generation_timeout_seconds: int
    retrieval_filter: RetrievalFilter | None
    enable_question_rewrite: bool
    enable_llm_enhancement: bool
    enable_followup_guidance: bool
    request_tools: list[dict] | None
    tool_choice: str | dict | None
    creator_mode: str | None

    intent: Intent
    recognized_intent: str
    rewritten_query: str
    tool_calls: list[dict]
    citations: list[CitationItem]
    sources: list[SourceItem]
    answer_markdown: str
    top_similarity_score: float | None
    searched_knowledge_base_ids: list[int]


def _strip_python_fence(code: str) -> str:
    text = code.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines)
    return text.strip()


def _build_markdown_with_followups(answer: str, followups: list[str]) -> str:
    if not followups:
        return answer.strip()
    lines = [answer.strip(), "", "### 猜你想问"]
    for item in followups[:3]:
        lines.append(f"- {item}")
    return "\n".join(lines)


def _normalize_markdown(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized


def _extract_focus_sentence(content: str) -> str:
    for chunk in re.split(r"[。！？!?\n]", content):
        sentence = chunk.strip(" \t-:：")
        if len(sentence) >= 8:
            return sentence[:140]
    return content.strip().replace("\n", " ")[:140]


def _source_label(source: SourceItem) -> str:
    metadata = source.metadata
    for key in ["document_title", "title", "file_name", "source", "file_path"]:
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().replace("\\", "/").split("/")[-1]
    return source.id


def _is_conversation_source(source: SourceItem) -> bool:
    meta = source.metadata or {}
    source_name = str(meta.get("source") or "").strip().lower()
    if source_name == "conversation_chat":
        return True
    doc_type = str(meta.get("document_type") or meta.get("file_type") or "").strip().lower()
    return doc_type == "conversation"


def _to_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# 明确的音乐查询动词：只有这些动词+音乐对象才触发网易云
_NETEASE_QUERY_VERBS = ["搜", "查", "找", "看", "听", "推荐", "相似", "咋", "如何", "怎样", "怎么", "获取", "给我"]

# 明确的音乐对象：歌曲、歌手、歌词等
_NETEASE_MUSIC_OBJECTS = [
    "网易云",
    "歌曲",
    "歌单",
    "歌手",
    "专辑",
    "歌词",
    "评论",
    "热评",
    "乐评",
    "评价",
    "弹幕",
]


def _is_netease_question(text: str) -> bool:
    """严格检查：网易云触发需要 (明确提网易云) 或 (有查询动词+音乐对象)."""
    lowered = text.lower()
    
    # 强意图：直接提到网易云
    if "网易云" in lowered:
        return True
    
    # 二级检查：需要同时有查询动词和音乐对象
    has_query_verb = any(verb in lowered for verb in _NETEASE_QUERY_VERBS)
    has_music_object = any(obj in lowered for obj in _NETEASE_MUSIC_OBJECTS if obj != "网易云")
    
    return has_query_verb and has_music_object


def _is_user_ai_music_query(text: str) -> bool:
    """用户AI的兜底音乐检索判定：放宽到“搜索意图 + 音乐实体”。"""
    lowered = (text or "").lower()
    if not lowered.strip():
        return False

    search_hints = [
        "搜索",
        "搜",
        "查",
        "查询",
        "找",
        "推荐",
        "播放",
        "点播",
        "听",
        "相似",
        "热门",
        "榜单",
    ]
    music_hints = [
        "歌",
        "歌曲",
        "音乐",
        "歌手",
        "专辑",
        "歌词",
        "曲目",
        "网易云",
    ]
    return any(item in lowered for item in search_hints) and any(item in lowered for item in music_hints)


def _first_positive_int_from_text(text: str) -> int | None:
    matched = re.search(r"(\d{2,})", text)
    if not matched:
        return None
    value = _to_int(matched.group(1))
    if value is None or value <= 0:
        return None
    return value


def _extract_song_name_for_comment(text: str) -> str:
    cleaned = text.strip()
    patterns = [
        r"网易云",
        r"音乐",
        r"歌曲",
        r"评论区?",
        r"热评",
        r"乐评",
        r"评价",
        r"弹幕",
        r"评论",
        r"帮我",
        r"请",
        r"一下",
        r"看下",
        r"看看",
        r"查一下",
        r"查下",
        r"查询",
        r"查",
        r"获取",
        r"搜索",
        r"搜",
        r"的",
    ]
    for pattern in patterns:
        cleaned = re.sub(pattern, " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .,:;!?，。；：！？")
    return cleaned or text.strip()


def _source_preview_url(source: SourceItem) -> str | None:
    value = source.metadata.get("preview_url")
    if isinstance(value, str) and value.strip():
        return value.strip()
    doc_id = _to_int(source.metadata.get("document_id") or source.metadata.get("doc_id"))
    if doc_id is None:
        return None
    return f"/api/v1/knowledge-bases/documents/{doc_id}/preview"


def _build_citations(sources: list[SourceItem]) -> tuple[list[CitationItem], list[str]]:
    citations: list[CitationItem] = []
    markdown_lines: list[str] = []
    for idx, source in enumerate(sources, start=1):
        label = _source_label(source)
        preview_url = _source_preview_url(source)
        doc_id = _to_int(source.metadata.get("document_id") or source.metadata.get("doc_id"))
        kb_name = source.metadata.get("knowledge_base_name")
        kb_text = str(kb_name) if kb_name is not None else "未知"

        citations.append(
            CitationItem(
                source_index=idx,
                source_id=source.id,
                label=label,
                document_id=doc_id,
                preview_url=preview_url,
                knowledge_base_name=str(kb_name) if kb_name is not None else None,
            )
        )

        if preview_url:
            markdown_lines.append(
                f"- [S{idx}] 【来源：[{label}]({preview_url})】（知识库：`{kb_text}`，相似度：`{source.score}`）"
            )
        else:
            markdown_lines.append(
                f"- [S{idx}] 【来源：{label}】（知识库：`{kb_text}`，片段ID：`{source.id}`，相似度：`{source.score}`）"
            )

    return citations, markdown_lines


def _build_rule_spliced_answer(question: str, sources: list[SourceItem]) -> str:
    lines = ["系统根据检索片段进行拼接与润色，得到以下结论：", ""]
    for idx, source in enumerate(sources[:4], start=1):
        sentence = _extract_focus_sentence(source.content)
        lines.append(f"- {sentence} [S{idx}]")
    lines.append("")
    lines.append(f"以上内容围绕问题“{question}”进行组织，可继续追问更细节的事实。")
    return "\n".join(lines)


def _is_kb_inventory_question(question: str) -> bool:
    text = question.strip().lower()
    if not text:
        return False

    keywords = [
        "知识库里有什么",
        "知识库有什么",
        "库里有什么",
        "有哪些文档",
        "包含什么",
        "内容有哪些",
        "有什么资料",
    ]
    return any(item in text for item in keywords)


def _build_kb_inventory_answer(db: Session, knowledge_bases: list[KnowledgeBase]) -> str:
    if not knowledge_bases:
        return "## 回答\n当前没有可检索的知识库，请先上传文档。"

    lines: list[str] = ["## 知识库概览"]
    total_docs = 0
    for kb in knowledge_bases:
        docs = list(
            db.scalars(
                select(Document)
                .where(Document.knowledge_base_id == kb.id)
                .order_by(Document.created_at.desc(), Document.id.desc())
            ).all()
        )
        total_docs += len(docs)

        lines.append(f"- 知识库：{kb.name}（ID: {kb.id}），文档数：{len(docs)}")
        if not docs:
            continue

        lines.append("  最近文档：")
        for doc in docs[:8]:
            lines.append(f"  - {doc.title}（{doc.status}）")

    lines.insert(1, f"- 已选知识库数量：{len(knowledge_bases)}")
    lines.insert(2, f"- 文档总数：{total_docs}")
    return "\n".join(lines)


def _merge_progression_candidates(
    preferred: list[dict],
    fallback: list[dict],
    *,
    limit: int,
) -> list[dict]:
    rows: list[dict] = []
    seen: set[str] = set()
    for item in preferred + fallback:
        name = str(item.get("name") or "").strip().lower()
        if not name or name in seen:
            continue
        seen.add(name)
        rows.append(item)
        if len(rows) >= limit:
            break
    return rows


def _collect_demo_signals_from_sources(sources: list[SourceItem]) -> dict:
    merged: dict[str, object] = {
        "key_signature": None,
        "mode": None,
        "time_signature": None,
        "tempo_bpm": None,
        "primary_chords": [],
        "top_intervals": [],
    }

    for source in sources:
        signal = extract_demo_signals_from_text(source.content)
        if signal.get("key_signature") and not merged["key_signature"]:
            merged["key_signature"] = signal["key_signature"]
        if signal.get("mode") and not merged["mode"]:
            merged["mode"] = signal["mode"]
        if signal.get("time_signature") and not merged["time_signature"]:
            merged["time_signature"] = signal["time_signature"]
        if signal.get("tempo_bpm") and merged["tempo_bpm"] is None:
            merged["tempo_bpm"] = signal["tempo_bpm"]

        for key in ["primary_chords", "top_intervals"]:
            existing = list(merged.get(key) or [])
            for item in signal.get(key) or []:
                if item not in existing:
                    existing.append(item)
            merged[key] = existing[:8]

    return merged


def _build_composition_chat_answer(question: str, sources: list[SourceItem]) -> tuple[str, bool]:
    preferences = extract_composition_preferences(question)
    limit = int(preferences.get("limit") or 3)
    base_rows = get_popular_progressions(
        style=preferences.get("style"),
        mood=preferences.get("mood"),
        section=preferences.get("section"),
        limit=max(limit, 6),
    )

    demo_signals = _collect_demo_signals_from_sources(sources)
    has_demo = bool(
        demo_signals.get("key_signature")
        or demo_signals.get("tempo_bpm") is not None
        or demo_signals.get("primary_chords")
        or demo_signals.get("top_intervals")
    )

    preferred_rows: list[dict] = []
    if has_demo:
        demo_analysis = {
            "mode": demo_signals.get("mode"),
            "tempo_bpm": demo_signals.get("tempo_bpm"),
            "primary_chords": demo_signals.get("primary_chords"),
            "time_signature": demo_signals.get("time_signature"),
        }
        preferred_rows = suggest_progressions_from_analysis(
            demo_analysis,
            limit=max(limit + 2, 4),
        )

        style = preferences.get("style")
        mood = preferences.get("mood")
        section = preferences.get("section")
        if style:
            preferred_rows = [item for item in preferred_rows if item.get("style") == style]
        if mood:
            preferred_rows = [item for item in preferred_rows if mood in str(item.get("mood") or "")]
        if section:
            preferred_rows = [item for item in preferred_rows if item.get("section") == section]

    picked_rows = _merge_progression_candidates(preferred_rows, base_rows, limit=limit)
    markdown = build_composition_guidance_markdown(
        question=question,
        progressions=picked_rows,
        demo_signals=demo_signals,
        style=preferences.get("style"),
        mood=preferences.get("mood"),
        section=preferences.get("section"),
        input_progression=preferences.get("input_progression"),
    )
    return markdown, has_demo


def _should_route_to_composition(*, question: str, creator_mode: str | None) -> bool:
    if creator_mode == "lyric":
        return False
    if creator_mode == "compose":
        return True
    if is_lyric_request(question):
        return False
    return is_composition_request(question)


def _answer_without_kb_sources(
    state: AgentState,
    *,
    question: str,
    reason: str,
) -> AgentState:
    state["tool_calls"] = []
    state["citations"] = []
    state["sources"] = []
    state["top_similarity_score"] = None
    if state.get("knowledge_bases"):
        state["searched_knowledge_base_ids"] = [item.id for item in state["knowledge_bases"]]
    else:
        state["searched_knowledge_base_ids"] = []

    creator_mode = state.get("creator_mode")
    if creator_mode == "lyric":
        system_prompt = "你是作词助手。先说明知识库未命中，再给出可直接使用的歌词与结构建议，使用 Markdown。"
        title = "## 作词建议"
    elif creator_mode == "compose":
        system_prompt = "你是作曲助手。先说明知识库未命中，再给出可执行的作曲方案（和弦/结构/节奏建议），使用 Markdown。"
        title = "## 作曲建议"
    else:
        system_prompt = "你是智能助手。先简要说明知识库未命中，再给出准确、简洁的回答，使用 Markdown。"
        title = "## 回答"

    prompt = [{"role": "system", "content": system_prompt}]
    for item in state["history"][-12:]:
        prompt.append({"role": item.role, "content": item.content})
    prompt.append(
        {
            "role": "user",
            "content": f"用户问题：{question}\n\n检索状态：{reason}\n请给出最终回答。",
        }
    )

    try:
        answer = llm_gateway.generate(
            prompt,
            model=state["model"],
            temperature=state["temperature"],
            timeout_seconds=state["answer_generation_timeout_seconds"],
        )
    except Exception as exc:
        logger.exception(
            "LLM fallback generation failed in _answer_without_kb_sources (model=%s, reason=%s): %s",
            state.get("model"),
            reason,
            exc,
        )
        answer = "知识库未命中，且当前大模型回答失败，请稍后重试。"

    state["answer_markdown"] = _build_markdown_with_followups(
        f"{title}\n{answer}",
        (
            [
                "要不要我换一组关键词再检索一次？",
                "是否只限定在某个文档中回答？",
                "需要我给一个更简短版本吗？",
            ]
            if state["enable_followup_guidance"]
            else []
        ),
    )
    return state


def _build_followups(
    question: str,
    sources: list[SourceItem],
    model: str,
    temperature: float,
    enable_llm: bool,
    timeout_seconds: int | None,
) -> list[str]:
    if not sources:
        return [
            "这个问题可以换个关键词再检索一次吗？",
            "是否需要限定文档类型或时间范围？",
            "我可以帮你拆成更具体的子问题吗？",
        ]

    if enable_llm and llm_gateway.enabled:
        labels = [f"S{idx}:{_source_label(item)}" for idx, item in enumerate(sources[:4], start=1)]
        prompt = [
            {
                "role": "system",
                "content": "你是追问生成助手。请给出3条简洁中文追问，每行一条，不要编号。",
            },
            {
                "role": "user",
                "content": f"用户问题：{question}\n参考来源：{'; '.join(labels)}",
            },
        ]
        try:
            generated = llm_gateway.generate(
                prompt,
                model=model,
                temperature=min(temperature, 0.4),
                timeout_seconds=timeout_seconds,
            ).strip()
        except Exception:
            generated = ""
        if generated and not generated.startswith("当前未配置外部 LLM"):
            parsed: list[str] = []
            for line in generated.splitlines():
                text = re.sub(r"^[\-\d\.、\s]+", "", line).strip()
                if text:
                    parsed.append(text)
                if len(parsed) >= 3:
                    break
            if parsed:
                return parsed

    labels = [_source_label(item) for item in sources[:3]]
    fallback = [
        f"{label}里还有哪些关键细节值得关注？" for label in labels
    ]
    while len(fallback) < 3:
        fallback.append("这个结论在不同文档中的差异是什么？")
    return fallback[:3]


def _resolve_openai_tools(state: AgentState) -> list[dict]:
    runtime_tools = state.get("request_tools")
    if isinstance(runtime_tools, list) and runtime_tools:
        return runtime_tools
    return tool_registry.to_openai_tools()


def _extract_tool_name(tool_choice: str | dict | None) -> str | None:
    if isinstance(tool_choice, str):
        value = tool_choice.strip()
        if value and value not in {"auto", "none", "required"}:
            return value
        return None
    if isinstance(tool_choice, dict):
        function = tool_choice.get("function")
        if isinstance(function, dict):
            name = function.get("name")
            if isinstance(name, str) and name.strip():
                return name.strip()
    return None


def _rule_pick_tool(state: AgentState, tools: list[dict]) -> tuple[str | None, dict]:
    explicit = _extract_tool_name(state.get("tool_choice"))
    question = state["corrected_question"]
    dataset_ref = state.get("dataset_ref")

    if explicit:
        args = {"question": question}
        if dataset_ref:
            args["dataset_ref"] = dataset_ref
        return explicit, args

    if isinstance(state.get("tool_choice"), str) and str(state.get("tool_choice")).strip().lower() == "none":
        return None, {}

    tool_names = {
        (item.get("function", {}).get("name") if isinstance(item.get("function"), dict) else None)
        for item in tools
    }
    normalized_names = [name for name in tool_names if isinstance(name, str) and name]
    lowered = question.lower()

    # Respect required selection by choosing the first declared tool.
    choice_raw = state.get("tool_choice")
    if isinstance(choice_raw, str) and choice_raw.strip().lower() == "required" and normalized_names:
        picked = normalized_names[0]
        args = {"question": question}
        if dataset_ref:
            args["dataset_ref"] = dataset_ref
        return picked, args

    # If user explicitly mentions a tool name, route to it directly.
    for name in normalized_names:
        if name.lower() in lowered:
            args = {"question": question}
            if dataset_ref:
                args["dataset_ref"] = dataset_ref
            return name, args

    data_keywords = ["分析", "统计", "图表", "同比", "环比", "趋势", "pandas", "python", "执行"]
    if dataset_ref and "pandas_analyzer" in tool_names and any(item in lowered for item in data_keywords):
        return "pandas_analyzer", {"dataset_ref": dataset_ref, "question": question}

    is_user_ai_music_query = bool(state.get("is_user_ai")) and _is_user_ai_music_query(question)
    if _is_netease_question(question) or is_user_ai_music_query:
        maybe_id = _first_positive_int_from_text(question)

        if any(item in lowered for item in ["评论", "热评", "评论区", "乐评", "评价", "弹幕"]):
            if "netease_get_song_comments_by_id" in tool_names and maybe_id is not None:
                return "netease_get_song_comments_by_id", {"song_id": maybe_id}
            if "netease_get_song_comments_by_name" in tool_names:
                return "netease_get_song_comments_by_name", {"song_name": _extract_song_name_for_comment(question)}

        if "netease_get_song_lyric" in tool_names and any(item in lowered for item in ["歌词", "lyric"]):
            if maybe_id is not None:
                return "netease_get_song_lyric", {"song_id": maybe_id}

        if "netease_get_album_detail" in tool_names and any(item in lowered for item in ["专辑", "album"]):
            if maybe_id is not None:
                return "netease_get_album_detail", {"album_id": maybe_id}

        if "netease_get_artist_info" in tool_names and any(item in lowered for item in ["歌手", "艺人", "artist"]):
            if maybe_id is not None:
                return "netease_get_artist_info", {"singer_id": maybe_id}

        if "netease_get_similar_songs" in tool_names and any(item in lowered for item in ["相似", "类似", "推荐"]):
            if maybe_id is not None:
                return "netease_get_similar_songs", {"song_id": maybe_id}

        if "netease_search_suggest" in tool_names and any(item in lowered for item in ["联想", "建议", "suggest"]):
            return "netease_search_suggest", {"keywords": question}

        if "netease_search_song" in tool_names:
            args = {"keyword": question}
            if state.get("knowledge_bases") and not state.get("is_user_ai"):
                args["knowledge_base_id"] = state["knowledge_bases"][0].id
            return "netease_search_song", args

    return None, {}


def _llm_pick_tool(state: AgentState, tools: list[dict]) -> tuple[str | None, dict]:
    if not llm_gateway.enabled:
        return None, {}

    serialized_tools = []
    for item in tools:
        fn = item.get("function") if isinstance(item, dict) else None
        if not isinstance(fn, dict):
            continue
        serialized_tools.append(
            {
                "name": fn.get("name"),
                "description": fn.get("description"),
                "parameters": fn.get("parameters"),
            }
        )

    if not serialized_tools:
        return None, {}

    prompt = [
        {
            "role": "system",
            "content": (
                "你是工具路由器。根据用户意图，选择一个最合适的工具。"
                "只输出 JSON：{\"name\":\"工具名\",\"arguments\":{...}}。"
                "如果无需工具，输出 {\"name\":null,\"arguments\":{}}。"
            ),
        },
        {
            "role": "user",
            "content": json.dumps(
                {
                    "question": state["corrected_question"],
                    "dataset_ref": state.get("dataset_ref"),
                    "tool_choice": state.get("tool_choice"),
                    "tools": serialized_tools,
                },
                ensure_ascii=False,
            ),
        },
    ]
    try:
        raw = llm_gateway.generate(prompt, model=settings.chat.tool_call_model, temperature=0).strip()
        if not raw or raw.startswith("当前未配置外部 LLM"):
            return None, {}
    except Exception:
        return None, {}

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None, {}

    if not isinstance(payload, dict):
        return None, {}

    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        return None, {}

    arguments = payload.get("arguments", {})
    if not isinstance(arguments, dict):
        arguments = {}
    return name.strip(), arguments


def _intent_node(state: AgentState) -> AgentState:
    creator_mode = state.get("creator_mode")
    result = intent_recognizer.recognize(
        question=state["corrected_question"],
        has_kb=bool(state["knowledge_bases"]),
        has_dataset=state["dataset_ref"] is not None,
    )
    resolved_intent = result.intent

    # Creator 模式优先级：作词强制走通用生成，作曲优先走知识/工具。
    if creator_mode == "lyric":
        resolved_intent = "general_chat"
    elif creator_mode == "compose" and resolved_intent == "general_chat":
        resolved_intent = "knowledge_query" if state["knowledge_bases"] else "general_chat"

    # 显式知识库方向词：无论路由结果如何，强制走知识库检索
    _KB_SIGNAL_KEYWORDS = [
        "从知识库", "知识库中", "文档中", "资料中", "上传的文件",
        "上传文件", "根据文档", "知识库里", "文件中",
    ]
    question_lc = state["corrected_question"].lower()
    if (
        creator_mode is None
        and bool(state["knowledge_bases"])
        and any(kw in question_lc for kw in _KB_SIGNAL_KEYWORDS)
    ):
        resolved_intent = "knowledge_query"

    is_user_ai = bool(state.get("is_user_ai"))
    is_user_ai_music_query = is_user_ai and _is_user_ai_music_query(state["corrected_question"])

    # If client explicitly provides tools, bias to tool_use for deterministic
    # OpenAI-style tool calling semantics.
    openai_tools = _resolve_openai_tools(state)
    if openai_tools:
        q_lc = state["corrected_question"].lower()
        choice = state.get("tool_choice")
        tool_names = [
            t.get("function", {}).get("name", "")
            for t in openai_tools
            if isinstance(t, dict)
        ]
        tool_names = [name.lower() for name in tool_names if isinstance(name, str) and name]
        mentions_tool_name = any(name in q_lc for name in tool_names)

        force_tool = False
        if isinstance(choice, str) and choice.lower() == "required":
            force_tool = True
        elif isinstance(choice, dict):
            force_tool = True
        elif mentions_tool_name:
            force_tool = True

        if force_tool:
            resolved_intent = "tool_use"

        has_netease_tool = any(
            isinstance(t, dict)
            and isinstance(t.get("function"), dict)
            and isinstance(t.get("function", {}).get("name"), str)
            and str(t.get("function", {}).get("name", "")).startswith("netease_")
            for t in openai_tools
        )
        if has_netease_tool and (
            _is_netease_question(state["corrected_question"]) or is_user_ai_music_query
        ):
            resolved_intent = "tool_use"

    # 统一策略：只要存在可检索知识库，普通问答一律先走 knowledge_query。
    # tool_use / pandas_analyzer / 管理类意图保持原样。
    if bool(state["knowledge_bases"]) and resolved_intent == "general_chat":
        resolved_intent = "knowledge_query"

    state["intent"] = resolved_intent
    state["recognized_intent"] = result.intent
    return state


def _knowledge_node(state: AgentState) -> AgentState:
    question = state["corrected_question"]
    creator_mode = state.get("creator_mode")
    state["tool_calls"] = []

    if _is_kb_inventory_question(question):
        state["citations"] = []
        state["sources"] = []
        state["top_similarity_score"] = None
        state["searched_knowledge_base_ids"] = [item.id for item in state["knowledge_bases"]]
        summary = _build_kb_inventory_answer(state["db"], state["knowledge_bases"])
        state["answer_markdown"] = _build_markdown_with_followups(
            summary,
            (
                [
                    "我可以按某个文档继续问答吗？",
                    "需要我只在上传文档中检索（排除会话沉淀）吗？",
                    "要不要列出每个文档的预览入口？",
                ]
                if state["enable_followup_guidance"]
                else []
            ),
        )
        return state

    retrieval_query = state["user_question"]
    rewritten = rewrite_query(
        question=retrieval_query,
        model=state["model"],
        temperature=state["temperature"],
        enable_llm=state["enable_question_rewrite"],
    )
    state["rewritten_query"] = rewritten

    if not state["knowledge_bases"]:
        return _answer_without_kb_sources(
            state,
            question=question,
            reason="当前没有可检索知识库。",
        )

    try:
        sources = run_with_timeout(
            lambda: retrieve_knowledge_sources(
                db=state["db"],
                query=rewritten,
                knowledge_bases=state["knowledge_bases"],
                top_k=state["top_k"],
                score_threshold=state["score_threshold"],
                retrieval_filter=state["retrieval_filter"],
            ),
            timeout_seconds=state["retrieval_timeout_seconds"],
            message="知识检索超时，请稍后重试或缩小检索范围。",
        )

        # 兜底：若高阈值导致结果被全部过滤，自动降阈值重试一次，减少误判“无结果”。
        if not sources and state["score_threshold"] > 0:
            sources = run_with_timeout(
                lambda: retrieve_knowledge_sources(
                    db=state["db"],
                    query=rewritten,
                    knowledge_bases=state["knowledge_bases"],
                    top_k=state["top_k"],
                    score_threshold=0.0,
                    retrieval_filter=state["retrieval_filter"],
                ),
                timeout_seconds=state["retrieval_timeout_seconds"],
                message="知识检索超时，请稍后重试或缩小检索范围。",
            )
    except OperationTimeoutError:
        return _answer_without_kb_sources(
            state,
            question=question,
            reason="知识库检索超时，已回退到大模型回答。",
        )
    state["sources"] = sources
    state["top_similarity_score"] = max((item.score for item in sources), default=None)
    state["searched_knowledge_base_ids"] = [item.id for item in state["knowledge_bases"]]

    if not sources:
        return _answer_without_kb_sources(
            state,
            question=question,
            reason="知识库中未检索到足够相关的内容。",
        )

    # 仅命中会话沉淀片段时，视为检索不足，回退大模型以避免“自我复读”。
    if all(_is_conversation_source(item) for item in sources):
        return _answer_without_kb_sources(
            state,
            question=question,
            reason="仅命中会话沉淀内容，未命中有效文档证据。",
        )

    # 命中结果相关性过低时，回退大模型回答，避免低质量引用导致答非所问。
    top_similarity = state.get("top_similarity_score")
    if top_similarity is not None and float(top_similarity) < _MIN_CONFIDENCE_FOR_KB_ANSWER:
        return _answer_without_kb_sources(
            state,
            question=question,
            reason=(
                f"知识库命中相关度不足（最高相似度={float(top_similarity):.4f}），"
                "已回退到大模型回答。"
            ),
        )

    if _should_route_to_composition(question=question, creator_mode=creator_mode):
        composition_answer, has_demo = _build_composition_chat_answer(question, sources)
        citations, sources_block = _build_citations(sources)
        state["citations"] = citations

        source_section = ""
        if sources_block:
            source_section = "\n\n## 参考来源\n" + "\n".join(sources_block)

        followups = [
            "需要我按你选定的一套和弦继续写 8 小节旋律动机吗？",
            "要不要我给这套和弦做主歌/副歌的鼓组变化版本？",
            "你希望编曲更偏流行、R&B 还是电子？我可以再细化一版。",
        ]
        if has_demo:
            followups[0] = "要不要我基于你这个 demo 的动机继续扩成主歌+副歌？"

        state["answer_markdown"] = _build_markdown_with_followups(
            composition_answer + source_section,
            followups if state["enable_followup_guidance"] else [],
        )
        return state

    context_blocks = []
    for idx, source in enumerate(sources, start=1):
        kb_name = source.metadata.get("knowledge_base_name", "未知知识库")
        context_blocks.append(f"[S{idx}] kb={kb_name} score={source.score}\n{source.content}")

    answer = ""
    use_llm_enhancement = state["enable_llm_enhancement"] and llm_gateway.enabled
    answer_timed_out = False
    timeout_error = None
    if use_llm_enhancement:
        answer_prompt = [
            {
                "role": "system",
                "content": (
                    "你是知识库问答助手。请仅基于给定上下文回答，使用 Markdown。"
                    "如果上下文不足要明确说明。回答后引用来源编号如 [S1]。"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"问题：{question}\n\n"
                    f"检索重写：{rewritten}\n\n"
                    f"上下文：\n" + "\n\n".join(context_blocks)
                ),
            },
        ]
        try:
            answer = llm_gateway.generate(
                answer_prompt,
                model=state["model"],
                temperature=state["temperature"],
                timeout_seconds=state["answer_generation_timeout_seconds"],
            )
        except OperationTimeoutError as e:
            answer_timed_out = True
            timeout_error = str(e)
            answer = ""
        except Exception as e:
            answer_timed_out = True
            timeout_error = str(e)
            answer = ""
        if answer.startswith("当前未配置外部 LLM"):
            use_llm_enhancement = False

    if not use_llm_enhancement:
        answer = _build_rule_spliced_answer(question=question, sources=sources)
    elif answer_timed_out:
        timeout_msg = f"提示：答案生成超时（超时时间: {state['answer_generation_timeout_seconds']} 秒），以下返回基于检索结果的快速摘要。"
        if timeout_error:
            timeout_msg += f" 错误详情: {timeout_error}"
        answer = timeout_msg + "\n\n" + _build_rule_spliced_answer(
            question=question,
            sources=sources,
        )

    answer = _normalize_markdown(answer)
    citations, sources_block = _build_citations(sources)
    state["citations"] = citations

    confidence = state["top_similarity_score"]
    confidence_block = f"- 最高相似度: `{confidence}`" if confidence is not None else "- 最高相似度: `N/A`"

    formatted_answer = (
        "## 核心答案\n"
        f"{answer}\n\n"
        "## 引用来源\n"
        + "\n".join(sources_block)
        + "\n\n"
        "## 相似度得分\n"
        f"{confidence_block}"
    )

    followups = (
        _build_followups(
            question=question,
            sources=sources,
            model=state["model"],
            temperature=state["temperature"],
            enable_llm=state["enable_llm_enhancement"],
            timeout_seconds=state["answer_generation_timeout_seconds"],
        )
        if state["enable_followup_guidance"]
        else []
    )
    state["answer_markdown"] = _build_markdown_with_followups(formatted_answer, followups)
    return state


def _tool_use_node(state: AgentState) -> AgentState:
    def _fallback_to_knowledge_then_general(reason: str) -> AgentState:
        note_prefix = f"## 路由说明\n{reason}\n\n"
        if state.get("knowledge_bases"):
            kb_state = _knowledge_node(state)
            if kb_state.get("sources"):
                kb_state["answer_markdown"] = note_prefix + kb_state["answer_markdown"]
                return kb_state
        general_state = _general_node(state)
        general_state["answer_markdown"] = note_prefix + general_state["answer_markdown"]
        return general_state

    question = state["corrected_question"]
    is_user_ai = bool(state.get("is_user_ai"))
    is_netease_query = _is_netease_question(question) or (is_user_ai and _is_user_ai_music_query(question))

    state["citations"] = []
    state["sources"] = []
    state["top_similarity_score"] = None
    state["searched_knowledge_base_ids"] = []
    state["rewritten_query"] = state["corrected_question"]

    tools = _resolve_openai_tools(state)
    picked_name, picked_args = _llm_pick_tool(state, tools)
    if not picked_name:
        picked_name, picked_args = _rule_pick_tool(state, tools)

    if not picked_name:
        if is_netease_query:
            return _fallback_to_knowledge_then_general("未匹配到可执行的网易云接口方法，已回退到知识库/大模型路径。")

        state["tool_calls"] = []
        state["answer_markdown"] = _build_markdown_with_followups(
            "## 工具路由\n未匹配到可执行工具，已回退到通用对话流程。",
            (
                ["你希望我调用哪个工具？", "是否需要我改为知识库检索？", "是否传入 dataset_ref 执行数据分析？"]
                if state["enable_followup_guidance"]
                else []
            ),
        )
        state["intent"] = "general_chat"
        return _general_node(state)

    tool_call = {
        "id": f"call_{uuid4().hex[:12]}",
        "type": "function",
        "function": {
            "name": picked_name,
            "arguments": json.dumps(picked_args, ensure_ascii=False),
        },
    }
    state["tool_calls"] = [tool_call]

    parsed_arguments = parse_tool_arguments(tool_call["function"]["arguments"])
    is_netease_tool = picked_name.startswith("netease_")
    if is_netease_tool:
        if is_user_ai:
            parsed_arguments["auto_ingest_to_kb"] = False
        else:
            parsed_arguments.setdefault("auto_ingest_to_kb", True)
        if (
            not is_user_ai
            and "knowledge_base_id" not in parsed_arguments
            and state.get("knowledge_bases")
        ):
            parsed_arguments["knowledge_base_id"] = state["knowledge_bases"][0].id

    if not tool_registry.has_tool(picked_name):
        if is_netease_query:
            return _fallback_to_knowledge_then_general(
                f"路由到了工具 `{picked_name}`，但该工具未注册，已回退到知识库/大模型路径。"
            )

        state["answer_markdown"] = _build_markdown_with_followups(
            "## 工具调用规划\n"
            f"已生成工具调用：`{picked_name}`，但该工具未在平台注册中心中找到可执行定义。\n"
            "请注册该工具或由业务后端接管执行。",
            (
                ["请展示这次 tool_calls JSON", "如何注册新工具到 tools.yaml？", "可以改用 pandas_analyzer 吗？"]
                if state["enable_followup_guidance"]
                else []
            ),
        )
        return state

    try:
        execution = tool_registry.execute(
            name=picked_name,
            arguments=parsed_arguments,
            question=state["corrected_question"],
            dataset_ref=state.get("dataset_ref"),
            model=state["model"],
            temperature=state["temperature"],
            db=state["db"],
            knowledge_bases=state.get("knowledge_bases", []),
        )

        if is_netease_tool:
            tool_markdown = str(execution.get("output_markdown") or "## 网易云工具执行结果\n执行完成。")
            tool_markdown = _normalize_markdown(tool_markdown)

            if state.get("knowledge_bases") and not is_user_ai:
                raw_tool_result = json.dumps(execution.get("result", {}), ensure_ascii=False)
                state["user_question"] = (
                    state["user_question"]
                    + "\n\n请结合以下网易云实时结果进行知识库检索并回答：\n"
                    + raw_tool_result[:1500]
                )

                kb_state = _knowledge_node(state)
                if kb_state.get("sources"):
                    return kb_state

                # 知识库没有命中时，直接回退到大模型生成
                general_state = _general_node(state)
                return general_state

            # 无可用知识库时，直接基于工具结果生成答案。
            # 对歌曲搜索结果保留后端生成的下载链接，避免模型改写成不可访问的相对路径。
            if picked_name != "netease_search_song" and state["enable_llm_enhancement"] and llm_gateway.enabled:
                prompt = [
                    {
                        "role": "system",
                        "content": "你是音乐问答助手。请基于给定工具结果，用中文Markdown给出精炼且可执行的回答。",
                    },
                    {
                        "role": "user",
                        "content": (
                            f"用户问题：{question}\n\n"
                            "工具结果(JSON)：\n"
                            + json.dumps(execution.get("result", {}), ensure_ascii=False)
                        ),
                    },
                ]
                try:
                    enhanced = llm_gateway.generate(
                        prompt,
                        model=state["model"],
                        temperature=state["temperature"],
                        timeout_seconds=state["answer_generation_timeout_seconds"],
                    )
                except OperationTimeoutError:
                    enhanced = ""

                if enhanced and not enhanced.startswith("当前未配置外部 LLM"):
                    state["answer_markdown"] = _build_markdown_with_followups(
                        _normalize_markdown(enhanced),
                        (
                            ["要不要我把结果结构化成表格？", "是否需要推荐相似歌曲？", "是否保存到知识库供后续检索？"]
                            if state["enable_followup_guidance"]
                            else []
                        ),
                    )
                    return state

            # 无LLM增强时，直接返回工具的美化输出
            state["answer_markdown"] = _build_markdown_with_followups(
                tool_markdown,
                (
                    ["要不要我把结果结构化成表格？", "是否需要推荐相似歌曲？", "要不要把结果写入知识库？"]
                    if state["enable_followup_guidance"]
                    else []
                ),
            )
            return state

        answer = execution.get("output_markdown") or "## 工具执行结果\n执行完成。"
        state["answer_markdown"] = _build_markdown_with_followups(
            str(answer),
            (
                ["能解释这个结果的业务含义吗？", "是否需要继续生成图表建议？", "可以把执行参数导出吗？"]
                if state["enable_followup_guidance"]
                else []
            ),
        )
    except ToolExecutionError as exc:
        if is_netease_query:
            return _fallback_to_knowledge_then_general(f"网易云工具调用失败：{exc}。已回退到知识库/大模型路径。")

        state["answer_markdown"] = _build_markdown_with_followups(
            f"## 工具执行失败\n{exc}",
            (
                ["请检查工具参数是否完整", "是否切换到知识库问答模式？", "请展示推荐的请求参数模板"]
                if state["enable_followup_guidance"]
                else []
            ),
        )

    return state


def _pandas_node(state: AgentState) -> AgentState:
    question = state["corrected_question"]
    state["tool_calls"] = []
    dataset_ref = state["dataset_ref"]
    if not dataset_ref:
        state["citations"] = []
        state["sources"] = []
        state["top_similarity_score"] = None
        state["answer_markdown"] = _build_markdown_with_followups(
            "## 数据分析结果\n未提供 `dataset_ref`，无法执行 Pandas 分析。",
            (
                ["如何传入 dataset_ref？", "支持哪些文件格式？", "如何查看样例分析问题？"]
                if state["enable_followup_guidance"]
                else []
            ),
        )
        return state

    code_prompt = [
        {
            "role": "system",
            "content": (
                "你是数据分析代码生成器。根据问题生成 pandas 代码，"
                "输入 DataFrame 变量名固定为 df。必须把最终结果赋值给变量 result。"
                "只输出 Python 代码，不要解释。"
            ),
        },
        {"role": "user", "content": f"问题：{question}"},
    ]

    try:
        generated_code = llm_gateway.generate(
            code_prompt,
            model=state["model"],
            temperature=0,
            timeout_seconds=state["answer_generation_timeout_seconds"],
        )
    except OperationTimeoutError:
        generated_code = ""
    generated_code = _strip_python_fence(generated_code)
    if not generated_code or generated_code.startswith("当前未配置外部 LLM"):
        generated_code = (
            "result = {\n"
            "    'rows': int(df.shape[0]),\n"
            "    'columns': int(df.shape[1]),\n"
            "    'describe': df.describe(include='all').to_dict()\n"
            "}\n"
        )

    try:
        payload = run_pandas_code(dataset_ref=dataset_ref, code=generated_code)
        answer = (
            "## 数据分析结果\n"
            f"- 数据集: `{payload['dataset']['dataset_ref']}`\n"
            f"- 行数: {payload['dataset']['rows']}\n"
            f"- 列数: {payload['dataset']['columns']}\n\n"
            "### 输出\n"
            f"```\n{payload.get('result')}\n```\n"
        )
        if payload.get("stdout"):
            answer += f"\n### 标准输出\n```\n{payload['stdout']}\n```\n"

        followups = [
            "可以按时间维度再做趋势分析吗？",
            "能帮我找出异常值并解释吗？",
            "把这次分析转成可视化建议。",
        ]
        state["answer_markdown"] = _build_markdown_with_followups(
            answer,
            followups if state["enable_followup_guidance"] else [],
        )
    except SandboxError as exc:
        state["answer_markdown"] = _build_markdown_with_followups(
            f"## 数据分析结果\n沙箱执行失败：`{exc}`",
            (
                ["如何修复数据格式问题？", "可以先看前 10 行样本吗？", "如何换一个更简单的分析任务？"]
                if state["enable_followup_guidance"]
                else []
            ),
        )

    state["citations"] = []
    state["sources"] = []
    state["top_similarity_score"] = None
    state["searched_knowledge_base_ids"] = []
    return state


def _knowledge_base_management_node(state: AgentState) -> AgentState:
    state["tool_calls"] = []
    state["citations"] = []
    state["sources"] = []
    state["top_similarity_score"] = None
    state["searched_knowledge_base_ids"] = []
    state["rewritten_query"] = state["corrected_question"]
    state["answer_markdown"] = _build_markdown_with_followups(
        "## 知识库管理引导\n"
        "检测到你在进行知识库管理操作。可直接调用以下接口：\n"
        "- `POST /api/v1/knowledge-bases/`：创建知识库\n"
        "- `GET /api/v1/knowledge-bases/`：查看可用知识库\n"
        "\n"
        "如果你告诉我具体目标（例如“创建一个葡萄知识库”），我可以帮你生成可直接执行的请求参数。",
        (
            [
                "帮我创建一个知识库请求体",
                "如何给知识库上传文档？",
                "如何删除不再使用的知识库？",
            ]
            if state["enable_followup_guidance"]
            else []
        ),
    )
    return state


def _system_help_node(state: AgentState) -> AgentState:
    state["tool_calls"] = []
    state["citations"] = []
    state["sources"] = []
    state["top_similarity_score"] = None
    state["searched_knowledge_base_ids"] = []
    state["rewritten_query"] = state["corrected_question"]
    state["answer_markdown"] = _build_markdown_with_followups(
        "## 系统帮助\n"
        "可用功能包括：\n"
        "- 知识库问答：`POST /api/v1/chat/completions`\n"
        "- 多知识库检索：传 `knowledge_base_ids` 或留空默认检索全部有权限知识库\n"
        "- 检索过滤：传 `retrieval_filter.document_types/uploaded_after/uploaded_before`\n"
        "- 语音转写：`POST /api/v1/chat/asr/transcribe`\n"
        "\n"
        "如果你说出你的目标（比如“我要按 PDF 且最近 7 天文档检索”），我可以直接给你请求示例。",
        (
            [
                "给我一个多知识库检索示例",
                "如何设置相似度阈值？",
                "如何清空会话上下文？",
            ]
            if state["enable_followup_guidance"]
            else []
        ),
    )
    return state


def _general_node(state: AgentState) -> AgentState:
    state["tool_calls"] = []
    user_prompt = state["original_question"] or state["corrected_question"]
    creator_mode = state.get("creator_mode")

    # 若有知识库且非创作模式，先尝试知识库检索
    # （防止路由误判为 general_chat 导致跳过 KB）
    if (
        creator_mode is None
        and bool(state.get("knowledge_bases"))
        and not _should_route_to_composition(question=user_prompt, creator_mode=creator_mode)
    ):
        kb_state = _knowledge_node(state)
        if kb_state.get("sources"):
            return kb_state
        # KB 无结果，继续走通用生成

    if creator_mode == "lyric":
        prompt = [
            {
                "role": "system",
                "content": "你是作词助手。请优先产出歌词内容与结构建议，避免输出和弦/编曲建议，使用 Markdown。",
            }
        ]

        for item in state["history"][-12:]:
            prompt.append({"role": item.role, "content": item.content})
        prompt.append({"role": "user", "content": user_prompt})

        try:
            answer = llm_gateway.generate(
                prompt,
                model=state["model"],
                temperature=state["temperature"],
                timeout_seconds=state["answer_generation_timeout_seconds"],
            )
        except OperationTimeoutError:
            answer = "当前作词生成超时，请稍后重试。"

        state["citations"] = []
        state["sources"] = []
        state["top_similarity_score"] = None
        state["searched_knowledge_base_ids"] = []
        state["answer_markdown"] = _build_markdown_with_followups(
            f"## 作词建议\n{answer}",
            (
                [
                    "要不要我再给你一个更口语化版本？",
                    "要不要我按主歌-预副歌-副歌重排歌词结构？",
                    "是否需要押韵字表和替换词建议？",
                ]
                if state["enable_followup_guidance"]
                else []
            ),
        )
        return state

    if _should_route_to_composition(question=user_prompt, creator_mode=creator_mode):
        answer, _ = _build_composition_chat_answer(user_prompt, [])
        state["citations"] = []
        state["sources"] = []
        state["top_similarity_score"] = None
        state["searched_knowledge_base_ids"] = []
        state["answer_markdown"] = _build_markdown_with_followups(
            answer,
            (
                [
                    "要不要我再给你 2 套更偏大调明亮的副歌和弦？",
                    "你想把这套方案拓展成完整段落结构吗？",
                    "需要我继续给出旋律节奏型和歌词句式建议吗？",
                ]
                if state["enable_followup_guidance"]
                else []
            ),
        )
        return state

    prompt = [
        {
            "role": "system",
            "content": "你是智能助手，请用 Markdown 输出，回答准确且简洁。",
        }
    ]

    for item in state["history"][-12:]:
        prompt.append({"role": item.role, "content": item.content})
    prompt.append({"role": "user", "content": user_prompt})

    try:
        answer = llm_gateway.generate(
            prompt,
            model=state["model"],
            temperature=state["temperature"],
            timeout_seconds=state["answer_generation_timeout_seconds"],
        )
    except Exception:
        answer = "当前回答生成失败，请稍后重试，或把问题拆成更短的一轮继续提问。"
    state["citations"] = []
    state["answer_markdown"] = _build_markdown_with_followups(
        f"## 回答\n{answer}",
        (
            ["能再给一个更简短版本吗？", "可以给我一个示例吗？", "这个方案的风险点有哪些？"]
            if state["enable_followup_guidance"]
            else []
        ),
    )
    state["sources"] = []
    state["top_similarity_score"] = None
    state["searched_knowledge_base_ids"] = []
    return state


def _route(state: AgentState) -> str:
    return state["intent"]


def build_chat_graph():
    graph = StateGraph(AgentState)
    graph.add_node("intent_router", _intent_node)
    graph.add_node("knowledge_query", _knowledge_node)
    graph.add_node("tool_use", _tool_use_node)
    graph.add_node("pandas_analyzer", _pandas_node)
    graph.add_node("knowledge_base_management", _knowledge_base_management_node)
    graph.add_node("system_help", _system_help_node)
    graph.add_node("general_chat", _general_node)

    graph.set_entry_point("intent_router")
    graph.add_conditional_edges(
        "intent_router",
        _route,
        {
            "knowledge_query": "knowledge_query",
            "tool_use": "tool_use",
            "pandas_analyzer": "pandas_analyzer",
            "knowledge_base_management": "knowledge_base_management",
            "system_help": "system_help",
            "general_chat": "general_chat",
        },
    )
    graph.add_edge("knowledge_query", END)
    graph.add_edge("tool_use", END)
    graph.add_edge("pandas_analyzer", END)
    graph.add_edge("knowledge_base_management", END)
    graph.add_edge("system_help", END)
    graph.add_edge("general_chat", END)

    return graph.compile()


chat_graph = build_chat_graph()
