from __future__ import annotations

from dataclasses import dataclass

try:
    import pycorrector  # type: ignore
except Exception:
    pycorrector = None


@dataclass
class CorrectionItem:
    wrong: str
    correct: str


_COMMON_TYPO_MAP = {
    "葡淘": "葡萄",
    "知试库": "知识库",
    "检索率": "召回率",
    "文挡": "文档",
}


def correct_semantic_errors(text: str) -> tuple[str, list[CorrectionItem]]:
    corrected = text
    changes: list[CorrectionItem] = []

    if pycorrector is not None:
        try:
            candidate, details = pycorrector.correct(text)
            corrected = candidate or text
            for item in details or []:
                # pycorrector returns tuples like: (wrong, right, begin, end)
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    wrong = str(item[0])
                    right = str(item[1])
                    if wrong and right and wrong != right:
                        changes.append(CorrectionItem(wrong=wrong, correct=right))
        except Exception:
            corrected = text

    # Rule-based fallback and reinforcement.
    for wrong, right in _COMMON_TYPO_MAP.items():
        if wrong in corrected:
            corrected = corrected.replace(wrong, right)
            changes.append(CorrectionItem(wrong=wrong, correct=right))

    # Deduplicate while preserving order.
    unique: dict[tuple[str, str], CorrectionItem] = {}
    for item in changes:
        unique[(item.wrong, item.correct)] = item

    return corrected, list(unique.values())
