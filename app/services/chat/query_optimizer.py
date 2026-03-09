from __future__ import annotations

from app.services.chat.llm_gateway import llm_gateway


def rewrite_query(question: str, model: str, temperature: float) -> str:
    prompt = [
        {
            "role": "system",
            "content": (
                "你是检索优化助手。请将用户问题重写为更适合向量检索的查询，"
                "保持语义一致、补充关键实体，不要输出解释。"
            ),
        },
        {"role": "user", "content": question},
    ]

    rewritten = llm_gateway.generate(prompt, model=model, temperature=min(temperature, 0.2)).strip()
    if not rewritten:
        return question

    # Fallback 模式下会返回固定前缀，避免污染检索 query。
    if rewritten.startswith("当前未配置外部 LLM"):
        return question

    return rewritten
