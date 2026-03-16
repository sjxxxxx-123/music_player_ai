from __future__ import annotations

from app.services.chat.llm_gateway import llm_gateway


def _rule_rewrite(question: str) -> str:
    text = question.strip()
    if not text:
        return question

    lower = text.lower()
    if lower in {"葡萄怎么样", "葡萄如何", "葡萄好不好"}:
        return "葡萄的口感、主要品种、营养价值和常见食用方式怎么样？"

    for ending in ["怎么样", "如何", "好不好", "是什么"]:
        if text.endswith(ending) and len(text) <= 12:
            subject = text[: -len(ending)].strip(" ，。?？")
            if subject:
                return f"{subject}的定义、核心特点、常见类型和使用建议是什么？"

    if len(text) <= 8:
        return f"请详细说明“{text}”的核心概念、关键特征与实际应用场景。"

    return question


def rewrite_query(question: str, model: str, temperature: float, enable_llm: bool = True) -> str:
    rule_rewritten = _rule_rewrite(question)
    if not enable_llm:
        return rule_rewritten

    try:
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
            return rule_rewritten

        # Fallback 模式下会返回固定前缀，避免污染检索 query。
        if rewritten.startswith("当前未配置外部 LLM"):
            return rule_rewritten

        return rewritten
    except Exception:
        return rule_rewritten
