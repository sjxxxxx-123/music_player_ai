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

_MUSIC_DOMAIN_KEYWORDS = {
    "音乐",
    "歌曲",
    "歌",
    "歌手",
    "乐队",
    "专辑",
    "单曲",
    "歌词",
    "旋律",
    "和弦",
    "调式",
    "节奏",
    "编曲",
    "作曲",
    "作词",
    "混音",
    "母带",
    "伴奏",
    "翻唱",
    "说唱",
    "副歌",
    "hook",
    "chorus",
    "bridge",
    "beat",
    "bpm",
    "remix",
}

# 音乐领域常见错字/同音字纠错。
_MUSIC_TYPO_MAP = {
    "周杰轮": "周杰伦",
    "林浚杰": "林俊杰",
    "王非": "王菲",
    "王利宏": "王力宏",
    "许松": "许嵩",
    "陶吉吉": "陶喆",
    "陈义迅": "陈奕迅",
    "告白汽球": "告白气球",
    "青花慈": "青花瓷",
    "夜曲子": "夜曲",
    "七里香香": "七里香",
    "晴天的": "晴天",
    "稻香香": "稻香",
    "海阔天空空": "海阔天空",
    "夜空中最亮得星": "夜空中最亮的星",
    "孤勇着": "孤勇者",
    "起风乐": "起风了",
    "修炼爱琴": "修炼爱情",
    "可不可以你也刚好喜欢我": "可不可以",
    "弦律": "旋律",
    "节拍器速": "节拍速度",
    "和旋": "和弦",
    "副哥": "副歌",
    "桥段": "Bridge",
}

# 保护术语，避免通用纠错器将音乐实体误改。
_MUSIC_PROTECTED_TERMS = {
    "周杰伦",
    "林俊杰",
    "王菲",
    "陈奕迅",
    "五月天",
    "许嵩",
    "陶喆",
    "周深",
    "邓紫棋",
    "YOASOBI",
    "Aimer",
    "RADWIMPS",
    "Numb",
    "Believer",
    "Shape of You",
    "青花瓷",
    "告白气球",
    "七里香",
    "晴天",
    "稻香",
    "夜曲",
    "海阔天空",
    "夜空中最亮的星",
    "孤勇者",
    "起风了",
    "修炼爱情",
}

_MARKER_PREFIX = "__MUSIC_TERM_"
_MARKER_SUFFIX = "__"


def _is_music_query(text: str) -> bool:
    lower = text.lower()
    if any(keyword in lower for keyword in _MUSIC_DOMAIN_KEYWORDS):
        return True
    if any(wrong in text for wrong in _MUSIC_TYPO_MAP):
        return True
    if any(term.lower() in lower for term in _MUSIC_PROTECTED_TERMS):
        return True
    return False


def _protect_terms(text: str, terms: set[str]) -> tuple[str, dict[str, str]]:
    protected = text
    markers: dict[str, str] = {}
    idx = 0
    for term in sorted(terms, key=len, reverse=True):
        if term and term in protected:
            marker = f"{_MARKER_PREFIX}{idx}{_MARKER_SUFFIX}"
            protected = protected.replace(term, marker)
            markers[marker] = term
            idx += 1
    return protected, markers


def _restore_terms(text: str, markers: dict[str, str]) -> str:
    restored = text
    for marker, term in markers.items():
        restored = restored.replace(marker, term)
    return restored


def _apply_typo_map(
    text: str,
    typo_map: dict[str, str],
    changes: list[CorrectionItem],
) -> str:
    corrected = text
    for wrong, right in typo_map.items():
        if wrong in corrected:
            corrected = corrected.replace(wrong, right)
            changes.append(CorrectionItem(wrong=wrong, correct=right))
    return corrected


def correct_semantic_errors(text: str) -> tuple[str, list[CorrectionItem]]:
    corrected = text
    changes: list[CorrectionItem] = []
    is_music = _is_music_query(text)
    protected_terms = _MUSIC_PROTECTED_TERMS if is_music else set()

    source_for_model, markers = _protect_terms(text, protected_terms)
    corrected_for_model = source_for_model

    if pycorrector is not None:
        try:
            candidate, details = pycorrector.correct(source_for_model)
            corrected_for_model = candidate or source_for_model
            for item in details or []:
                # pycorrector returns tuples like: (wrong, right, begin, end)
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    wrong = str(item[0])
                    right = str(item[1])
                    # Skip technical placeholders used for protected terms.
                    if _MARKER_PREFIX in wrong or _MARKER_PREFIX in right:
                        continue
                    if wrong and right and wrong != right:
                        changes.append(CorrectionItem(wrong=wrong, correct=right))
        except Exception:
            corrected_for_model = source_for_model

    corrected = _restore_terms(corrected_for_model, markers)

    # Music-domain typo map first to improve artist/song title precision.
    if is_music:
        corrected = _apply_typo_map(corrected, _MUSIC_TYPO_MAP, changes)

    # Rule-based fallback and reinforcement.
    corrected = _apply_typo_map(corrected, _COMMON_TYPO_MAP, changes)

    # Deduplicate while preserving order.
    unique: dict[tuple[str, str], CorrectionItem] = {}
    for item in changes:
        unique[(item.wrong, item.correct)] = item

    return corrected, list(unique.values())
