from __future__ import annotations

from typing import Literal, TypedDict

from langgraph.graph import END, StateGraph
from sqlalchemy.orm import Session

from app.schemas.chat import ChatMessage, SourceItem
from app.services.chat.llm_gateway import llm_gateway
from app.services.chat.pandas_sandbox import SandboxError, run_pandas_code
from app.services.chat.query_optimizer import rewrite_query
from app.services.chat.retriever import retrieve_knowledge_sources

Intent = Literal["knowledge_query", "pandas_analyzer", "general_chat"]


class AgentState(TypedDict):
    model: str
    temperature: float
    db: Session

    user_question: str
    original_question: str
    history: list[ChatMessage]

    knowledge_base_id: int | None
    dataset_ref: str | None
    top_k: int
    score_threshold: float

    intent: Intent
    rewritten_query: str
    sources: list[SourceItem]
    answer_markdown: str
    top_similarity_score: float | None


def _classify_intent(question: str, has_kb: bool, has_dataset: bool, model: str) -> Intent:
    classifier_prompt = [
        {
            "role": "system",
            "content": (
                "你是路由分类器。根据问题意图，只输出一个标签："
                "knowledge_query 或 pandas_analyzer 或 general_chat。"
                "可用信号："
                f"has_kb={has_kb}, has_dataset={has_dataset}。"
                "如果用户明确是数据统计/聚合/分组分析并且 has_dataset=true，优先 pandas_analyzer。"
                "如果问题更依赖知识库事实并且 has_kb=true，优先 knowledge_query。"
            ),
        },
        {"role": "user", "content": question},
    ]
    label = llm_gateway.generate(classifier_prompt, model=model, temperature=0).strip().lower()
    if "knowledge_query" in label:
        return "knowledge_query" if has_kb else "general_chat"
    if "pandas_analyzer" in label:
        return "pandas_analyzer" if has_dataset else "general_chat"

    if has_dataset and any(keyword in question.lower() for keyword in ["统计", "均值", "分组", "group", "mean", "count"]):
        return "pandas_analyzer"
    if has_kb:
        return "knowledge_query"
    return "general_chat"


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
    lines = [answer.strip(), "", "### 猜你想问"]
    for item in followups[:3]:
        lines.append(f"- {item}")
    return "\n".join(lines)


def _intent_node(state: AgentState) -> AgentState:
    state["intent"] = _classify_intent(
        state["original_question"],
        has_kb=state["knowledge_base_id"] is not None,
        has_dataset=state["dataset_ref"] is not None,
        model=state["model"],
    )
    return state


def _knowledge_node(state: AgentState) -> AgentState:
    question = state["original_question"]
    retrieval_query = state["user_question"]
    rewritten = rewrite_query(question=retrieval_query, model=state["model"], temperature=state["temperature"])
    state["rewritten_query"] = rewritten

    if state["knowledge_base_id"] is None:
        state["sources"] = []
        state["top_similarity_score"] = None
        state["answer_markdown"] = _build_markdown_with_followups(
            "## 回答\n未提供 `knowledge_base_id`，无法进行知识库检索。",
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
        knowledge_base_id=state["knowledge_base_id"],
        top_k=state["top_k"],
        score_threshold=state["score_threshold"],
    )
    state["sources"] = sources
    state["top_similarity_score"] = max((item.score for item in sources), default=None)

    if not sources:
        state["top_similarity_score"] = None
        state["answer_markdown"] = _build_markdown_with_followups(
            "## 回答\n未检索到足够相关内容，请尝试换一种问法或降低阈值。",
            [
                "能帮我重写查询以提高召回吗？",
                "阈值设置为多少更合适？",
                "如何查看知识库中的原始文档？",
            ],
        )
        return state

    context_blocks = []
    for idx, source in enumerate(sources, start=1):
        context_blocks.append(f"[S{idx}] score={source.score}\n{source.content}")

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

    sources_block = [
        f"- [S{idx}] 相似度 `{source.score}`，片段ID `{source.id}`"
        for idx, source in enumerate(sources, start=1)
    ]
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

    followups = [
        "这个结论的依据分别来自哪些段落？",
        "如果换一种检索阈值，结果会有什么变化？",
        "能按步骤给出可执行建议吗？",
    ]
    state["answer_markdown"] = _build_markdown_with_followups(formatted_answer, followups)
    return state


def _pandas_node(state: AgentState) -> AgentState:
    question = state["original_question"]
    dataset_ref = state["dataset_ref"]
    if not dataset_ref:
        state["sources"] = []
        state["top_similarity_score"] = None
        state["answer_markdown"] = _build_markdown_with_followups(
            "## 数据分析结果\n未提供 `dataset_ref`，无法执行 Pandas 分析。",
            ["如何传入 dataset_ref？", "支持哪些文件格式？", "如何查看样例分析问题？"],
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
        state["answer_markdown"] = _build_markdown_with_followups(answer, followups)
    except SandboxError as exc:
        state["answer_markdown"] = _build_markdown_with_followups(
            f"## 数据分析结果\n沙箱执行失败：`{exc}`",
            ["如何修复数据格式问题？", "可以先看前 10 行样本吗？", "如何换一个更简单的分析任务？"],
        )

    state["sources"] = []
    state["top_similarity_score"] = None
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
    prompt.append({"role": "user", "content": state["original_question"]})

    answer = llm_gateway.generate(prompt, model=state["model"], temperature=state["temperature"])
    state["answer_markdown"] = _build_markdown_with_followups(
        f"## 回答\n{answer}",
        ["能再给一个更简短版本吗？", "可以给我一个示例吗？", "这个方案的风险点有哪些？"],
    )
    state["sources"] = []
    state["top_similarity_score"] = None
    return state


def _route(state: AgentState) -> str:
    return state["intent"]


def build_chat_graph():
    graph = StateGraph(AgentState)
    graph.add_node("intent_router", _intent_node)
    graph.add_node("knowledge_query", _knowledge_node)
    graph.add_node("pandas_analyzer", _pandas_node)
    graph.add_node("general_chat", _general_node)

    graph.set_entry_point("intent_router")
    graph.add_conditional_edges(
        "intent_router",
        _route,
        {
            "knowledge_query": "knowledge_query",
            "pandas_analyzer": "pandas_analyzer",
            "general_chat": "general_chat",
        },
    )
    graph.add_edge("knowledge_query", END)
    graph.add_edge("pandas_analyzer", END)
    graph.add_edge("general_chat", END)

    return graph.compile()


chat_graph = build_chat_graph()
