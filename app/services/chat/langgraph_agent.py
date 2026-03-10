from __future__ import annotations

import re
from typing import Literal, TypedDict

from langgraph.graph import END, StateGraph
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.knowledge_base import KnowledgeBase
from app.schemas.chat import ChatMessage, CitationItem, RetrievalFilter, SourceItem
from app.services.chat.intent_recognizer import intent_recognizer
from app.services.chat.llm_gateway import llm_gateway
from app.services.chat.pandas_sandbox import SandboxError, run_pandas_code
from app.services.chat.query_optimizer import rewrite_query
from app.services.chat.retriever import retrieve_knowledge_sources

Intent = Literal[
    "knowledge_query",
    "pandas_analyzer",
    "general_chat",
    "knowledge_base_management",
    "system_help",
]


class AgentState(TypedDict):
    model: str
    temperature: float
    db: Session

    user_question: str
    original_question: str
    corrected_question: str
    history: list[ChatMessage]

    knowledge_bases: list[KnowledgeBase]
    dataset_ref: str | None
    top_k: int
    score_threshold: float
    retrieval_filter: RetrievalFilter | None
    enable_question_rewrite: bool
    enable_llm_enhancement: bool
    enable_followup_guidance: bool

    intent: Intent
    recognized_intent: str
    rewritten_query: str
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


def _to_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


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


def _build_followups(
    question: str,
    sources: list[SourceItem],
    model: str,
    temperature: float,
    enable_llm: bool,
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
        generated = llm_gateway.generate(prompt, model=model, temperature=min(temperature, 0.4)).strip()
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


def _intent_node(state: AgentState) -> AgentState:
    result = intent_recognizer.recognize(
        question=state["corrected_question"],
        has_kb=bool(state["knowledge_bases"]),
        has_dataset=state["dataset_ref"] is not None,
    )
    state["intent"] = result.intent
    state["recognized_intent"] = result.intent
    return state


def _knowledge_node(state: AgentState) -> AgentState:
    question = state["corrected_question"]
    retrieval_query = state["user_question"]
    rewritten = rewrite_query(
        question=retrieval_query,
        model=state["model"],
        temperature=state["temperature"],
        enable_llm=state["enable_question_rewrite"],
    )
    state["rewritten_query"] = rewritten

    if not state["knowledge_bases"]:
        state["citations"] = []
        state["sources"] = []
        state["top_similarity_score"] = None
        state["searched_knowledge_base_ids"] = []
        state["answer_markdown"] = _build_markdown_with_followups(
            "## 回答\n当前没有可检索的知识库，请先创建或选择有权限的知识库。",
            [
                "如何选择正确的知识库？",
                "如何上传文档到知识库？",
                "知识库检索阈值该如何设置？",
            ],
        )
        return state

    sources = retrieve_knowledge_sources(
        db=state["db"],
        query=rewritten,
        knowledge_bases=state["knowledge_bases"],
        top_k=state["top_k"],
        score_threshold=state["score_threshold"],
        retrieval_filter=state["retrieval_filter"],
    )
    state["sources"] = sources
    state["top_similarity_score"] = max((item.score for item in sources), default=None)
    state["searched_knowledge_base_ids"] = [item.id for item in state["knowledge_bases"]]

    if not sources:
        state["citations"] = []
        state["top_similarity_score"] = None
        state["answer_markdown"] = _build_markdown_with_followups(
            f"## 回答\n{settings.dialogue.kb_fallback_message}",
            (
                [
                    "能帮我重写查询以提高召回吗？",
                    "阈值设置为多少更合适？",
                    "如何查看知识库中的原始文档？",
                ]
                if state["enable_followup_guidance"]
                else []
            ),
        )
        return state

    context_blocks = []
    for idx, source in enumerate(sources, start=1):
        kb_name = source.metadata.get("knowledge_base_name", "未知知识库")
        context_blocks.append(f"[S{idx}] kb={kb_name} score={source.score}\n{source.content}")

    answer = ""
    use_llm_enhancement = state["enable_llm_enhancement"] and llm_gateway.enabled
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
        answer = llm_gateway.generate(answer_prompt, model=state["model"], temperature=state["temperature"])
        if answer.startswith("当前未配置外部 LLM"):
            use_llm_enhancement = False

    if not use_llm_enhancement:
        answer = _build_rule_spliced_answer(question=question, sources=sources)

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
        )
        if state["enable_followup_guidance"]
        else []
    )
    state["answer_markdown"] = _build_markdown_with_followups(formatted_answer, followups)
    return state


def _pandas_node(state: AgentState) -> AgentState:
    question = state["corrected_question"]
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

    generated_code = llm_gateway.generate(code_prompt, model=state["model"], temperature=0)
    generated_code = _strip_python_fence(generated_code)
    if generated_code.startswith("当前未配置外部 LLM"):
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
    prompt = [
        {
            "role": "system",
            "content": "你是智能助手，请用 Markdown 输出，回答准确且简洁。",
        }
    ]

    for item in state["history"][-12:]:
        prompt.append({"role": item.role, "content": item.content})
    prompt.append({"role": "user", "content": state["corrected_question"]})

    answer = llm_gateway.generate(prompt, model=state["model"], temperature=state["temperature"])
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
            "pandas_analyzer": "pandas_analyzer",
            "knowledge_base_management": "knowledge_base_management",
            "system_help": "system_help",
            "general_chat": "general_chat",
        },
    )
    graph.add_edge("knowledge_query", END)
    graph.add_edge("pandas_analyzer", END)
    graph.add_edge("knowledge_base_management", END)
    graph.add_edge("system_help", END)
    graph.add_edge("general_chat", END)

    return graph.compile()


chat_graph = build_chat_graph()
