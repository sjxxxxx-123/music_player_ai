from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any

from app.core.config import BASE_DIR, settings


@dataclass
class InputDecision:
    filtered_question: str
    route: str | None = None
    answer_markdown: str | None = None


class DialogueRuleEngine:
    def __init__(self) -> None:
        self._lock = Lock()
        self._sensitive_mtime = -1.0
        self._rule_mtime = -1.0
        self._refusal_mtime = -1.0
        self._sensitive_words: list[str] = []
        self._rules: list[dict[str, Any]] = []
        self._refusal: dict[str, Any] = {
            "enabled": settings.dialogue.refusal_enabled,
            "keywords": list(settings.dialogue.refusal_keywords),
            "message": settings.dialogue.refusal_message,
        }
        self._ensure_rule_files()
        self.reload()

    def _resolve_path(self, value: str) -> Path:
        path = Path(value)
        if path.is_absolute():
            return path
        return (BASE_DIR / path).resolve()

    @property
    def sensitive_words_path(self) -> Path:
        return self._resolve_path(settings.dialogue.sensitive_words_file)

    @property
    def keyword_rules_path(self) -> Path:
        return self._resolve_path(settings.dialogue.keyword_rules_file)

    @property
    def refusal_config_path(self) -> Path:
        return self._resolve_path(settings.dialogue.refusal_config_file)

    def _ensure_rule_files(self) -> None:
        sensitive_path = self.sensitive_words_path
        sensitive_path.parent.mkdir(parents=True, exist_ok=True)
        if not sensitive_path.exists():
            sensitive_path.write_text("违规词\n", encoding="utf-8")

        keyword_path = self.keyword_rules_path
        keyword_path.parent.mkdir(parents=True, exist_ok=True)
        if not keyword_path.exists():
            keyword_path.write_text('{"rules": []}\n', encoding="utf-8")

        refusal_path = self.refusal_config_path
        refusal_path.parent.mkdir(parents=True, exist_ok=True)
        if not refusal_path.exists():
            refusal_payload = {
                "enabled": settings.dialogue.refusal_enabled,
                "keywords": list(settings.dialogue.refusal_keywords),
                "message": settings.dialogue.refusal_message,
            }
            refusal_path.write_text(json.dumps(refusal_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def _refresh_if_changed(self) -> None:
        sensitive_stat = self.sensitive_words_path.stat()
        if sensitive_stat.st_mtime != self._sensitive_mtime:
            self._sensitive_mtime = sensitive_stat.st_mtime
            self._sensitive_words = self._load_sensitive_words()

        rule_stat = self.keyword_rules_path.stat()
        if rule_stat.st_mtime != self._rule_mtime:
            self._rule_mtime = rule_stat.st_mtime
            self._rules = self._load_keyword_rules()

        refusal_stat = self.refusal_config_path.stat()
        if refusal_stat.st_mtime != self._refusal_mtime:
            self._refusal_mtime = refusal_stat.st_mtime
            self._refusal = self._load_refusal_config()

    def reload(self) -> None:
        with self._lock:
            self._sensitive_words = self._load_sensitive_words()
            self._rules = self._load_keyword_rules()
            self._refusal = self._load_refusal_config()
            self._sensitive_mtime = self.sensitive_words_path.stat().st_mtime
            self._rule_mtime = self.keyword_rules_path.stat().st_mtime
            self._refusal_mtime = self.refusal_config_path.stat().st_mtime

    def _load_sensitive_words(self) -> list[str]:
        words: list[str] = []
        content = self.sensitive_words_path.read_text(encoding="utf-8", errors="ignore")
        for line in content.splitlines():
            item = line.strip()
            if not item or item.startswith("#"):
                continue
            words.append(item)
        words.sort(key=len, reverse=True)
        return words

    def _load_keyword_rules(self) -> list[dict[str, Any]]:
        try:
            payload = json.loads(self.keyword_rules_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            payload = {"rules": []}

        raw_rules = payload.get("rules", []) if isinstance(payload, dict) else []
        rules: list[dict[str, Any]] = []
        for item in raw_rules:
            if not isinstance(item, dict):
                continue
            keywords = item.get("keywords")
            response = item.get("response")
            if not isinstance(keywords, list) or not isinstance(response, str):
                continue
            normalized_keywords = [str(word).strip() for word in keywords if str(word).strip()]
            if not normalized_keywords:
                continue
            rules.append(
                {
                    "id": str(item.get("id") or f"rule-{len(rules) + 1}"),
                    "keywords": normalized_keywords,
                    "response": response.strip(),
                    "priority": int(item.get("priority", 0)),
                    "enabled": bool(item.get("enabled", True)),
                    "match": str(item.get("match", "any")).lower(),
                }
            )

        rules.sort(key=lambda row: row.get("priority", 0), reverse=True)
        return rules

    def _load_refusal_config(self) -> dict[str, Any]:
        default_payload = {
            "enabled": settings.dialogue.refusal_enabled,
            "keywords": list(settings.dialogue.refusal_keywords),
            "message": settings.dialogue.refusal_message,
        }
        try:
            payload = json.loads(self.refusal_config_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return default_payload

        if not isinstance(payload, dict):
            return default_payload

        keywords = payload.get("keywords", [])
        normalized_keywords = [str(item).strip() for item in keywords if str(item).strip()] if isinstance(keywords, list) else []
        return {
            "enabled": bool(payload.get("enabled", default_payload["enabled"])),
            "keywords": normalized_keywords or list(default_payload["keywords"]),
            "message": str(payload.get("message", default_payload["message"])).strip() or default_payload["message"],
        }

    def _mask(self, text: str) -> str:
        replacement = settings.dialogue.sensitive_words_replacement or "*"
        if replacement == "*":
            return "*" * max(1, len(text))
        return replacement

    def filter_text(self, text: str) -> tuple[str, list[str]]:
        if not settings.dialogue.sensitive_words_enabled:
            return text, []

        with self._lock:
            self._refresh_if_changed()
            words = list(self._sensitive_words)

        filtered = text
        matched: list[str] = []
        for word in words:
            if not word:
                continue
            pattern = re.compile(re.escape(word), flags=re.IGNORECASE)
            if pattern.search(filtered):
                matched.append(word)
                filtered = pattern.sub(lambda m: self._mask(m.group(0)), filtered)

        return filtered, matched

    def _contains_keyword(self, text: str, keyword: str) -> bool:
        return keyword.lower() in text.lower()

    def _match_rule(self, text: str) -> dict[str, Any] | None:
        if not settings.dialogue.keyword_rules_enabled:
            return None

        with self._lock:
            self._refresh_if_changed()
            rules = list(self._rules)

        for rule in rules:
            if not rule.get("enabled", True):
                continue
            keywords = rule.get("keywords", [])
            if rule.get("match") == "all":
                hit = all(self._contains_keyword(text, item) for item in keywords)
            else:
                hit = any(self._contains_keyword(text, item) for item in keywords)
            if hit:
                return rule
        return None

    def _should_refuse(self, text: str) -> bool:
        with self._lock:
            self._refresh_if_changed()
            refusal = dict(self._refusal)

        if not refusal.get("enabled", False):
            return False
        for item in refusal.get("keywords", []):
            if self._contains_keyword(text, item):
                return True
        return False

    def process_input(self, question: str, *, enable_keyword_rules: bool = True) -> InputDecision:
        filtered_question, _ = self.filter_text(question)

        if self._should_refuse(filtered_question):
            refusal = self.get_refusal_config()
            return InputDecision(
                filtered_question=filtered_question,
                route="refusal_reply",
                answer_markdown=f"## 回复\n{refusal['message']}",
            )

        rule = self._match_rule(filtered_question) if enable_keyword_rules else None
        if rule is not None:
            return InputDecision(
                filtered_question=filtered_question,
                route="rule_match",
                answer_markdown=f"## 规则回复\n{rule.get('response', '')}",
            )

        return InputDecision(filtered_question=filtered_question)

    def get_sensitive_words(self) -> list[str]:
        with self._lock:
            self._refresh_if_changed()
            return list(self._sensitive_words)

    def update_sensitive_words(self, words: list[str]) -> list[str]:
        normalized = sorted({item.strip() for item in words if item and item.strip()}, key=len, reverse=True)
        lines = ["# 每行一个敏感词，支持管理员后续维护"] + normalized
        self.sensitive_words_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.reload()
        return self.get_sensitive_words()

    def get_keyword_rules_payload(self) -> dict[str, Any]:
        with self._lock:
            self._refresh_if_changed()
            return {"rules": list(self._rules)}

    def get_refusal_config(self) -> dict[str, Any]:
        with self._lock:
            self._refresh_if_changed()
            return dict(self._refusal)

    def update_keyword_rules_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        rules = payload.get("rules", []) if isinstance(payload, dict) else []
        if not isinstance(rules, list):
            raise ValueError("rules must be a list")

        normalized: dict[str, Any] = {"rules": []}
        for item in rules:
            if not isinstance(item, dict):
                continue
            rule = {
                "id": str(item.get("id") or ""),
                "keywords": [str(word).strip() for word in item.get("keywords", []) if str(word).strip()],
                "response": str(item.get("response") or "").strip(),
                "priority": int(item.get("priority", 0)),
                "enabled": bool(item.get("enabled", True)),
                "match": "all" if str(item.get("match", "any")).lower() == "all" else "any",
            }
            if not rule["id"] or not rule["keywords"] or not rule["response"]:
                continue
            normalized["rules"].append(rule)

        self.keyword_rules_path.write_text(
            json.dumps(normalized, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        self.reload()
        return self.get_keyword_rules_payload()

    def update_refusal_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        current = self.get_refusal_config()
        enabled = bool(payload.get("enabled", current.get("enabled", True)))
        keywords = payload.get("keywords", current.get("keywords", []))
        raw_message = payload.get("message", current.get("message", ""))
        message = str(raw_message).strip()

        if not isinstance(keywords, list):
            raise ValueError("keywords must be a list")
        normalized_keywords = [str(item).strip() for item in keywords if str(item).strip()]
        if not normalized_keywords:
            raise ValueError("keywords cannot be empty")
        if not message:
            raise ValueError("message cannot be empty")

        next_payload = {
            "enabled": enabled,
            "keywords": normalized_keywords,
            "message": message,
        }
        self.refusal_config_path.write_text(
            json.dumps(next_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        self.reload()
        return self.get_refusal_config()


dialogue_rule_engine = DialogueRuleEngine()
