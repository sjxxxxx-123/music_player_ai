from __future__ import annotations

import re
from uuid import uuid4

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.chat_log import ChatLog
from app.models.knowledge_base import KnowledgeBase
from app.models.user import User
from app.schemas.chat import (
    ChatCompletionRequest,
    ChatMessage,
    ConversationContextConfigRequest,
    ConversationContextConfigResponse,
    ConversationHistoryResponse,
    ConversationTurn,
    QuickQuestionItem,
)
from app.services.document_service import ingest_text_document
from app.services.chat.langgraph_agent import chat_graph
from app.services.chat.dialogue_rules import dialogue_rule_engine
from app.services.chat.memory_store import ConversationRuntimeConfigRecord, build_conversation_store
from app.services.chat.retriever import resolve_target_knowledge_bases
from app.services.chat.runtime_controls import trim_answer_markdown
from app.services.chat.semantic_corrector import correct_semantic_errors
from app.services.composition_service import is_composition_request, is_lyric_request
from app.services.knowledge_base_service import ensure_conversation_knowledge_base


def _extract_effective_user_question(text: str) -> str:
    content = (text or "").strip()
    if not content:
        return content

    patterns = [
        r"(?:用户需求|用户要求|用户问题|需求|问题)\s*[：:]\s*(.+)$",
        r"(?:请根据以下需求创作|请基于以下需求回答)\s*[：:]\s*(.+)$",
    ]
    for pattern in patterns:
        matched = re.search(pattern, content, flags=re.IGNORECASE | re.DOTALL)
        if matched:
            extracted = matched.group(1).strip()
            if extracted:
                return extracted

    return content


def _detect_creator_mode(original_prompt: str, effective_question: str) -> str | None:
    raw = f"{original_prompt or ''}\n{effective_question or ''}".lower()
    if not raw.strip():
        return None

    # 显式知识库方向词：永远不进入创作模式
    _KB_EXPLICIT_SIGNALS = ["从知识库", "知识库中", "文档中", "资料中", "上传的文件", "上传文件", "根据文档"]
    if any(signal in raw for signal in _KB_EXPLICIT_SIGNALS):
        return None

    if any(token in raw for token in ["ai作词", "作词", "歌词创作", "写词", "填词"]):
        return "lyric"
    if any(token in raw for token in ["ai作曲", "作曲", "编曲", "和弦"]):
        return "compose"
    if is_lyric_request(effective_question):
        return "lyric"
    if is_composition_request(effective_question):
        return "compose"
    return None

conversation_store = build_conversation_store(
    backend=settings.memory.backend,
    redis_url=settings.memory.redis_url,
    max_messages=settings.memory.max_messages,
    max_rounds=settings.chat.max_context_rounds,
    max_context_tokens=settings.chat.max_context_tokens,
)

# 记录每个 scoped_conversation_id 最近一次的 creator_mode，用于检测模式切换
_conversation_creator_modes: dict[str, str] = {}


def _scoped_conversation_id(user_id: int, conversation_id: str) -> str:
    return f"{user_id}:{conversation_id}"


def _is_user_ai_conversation(conversation_id: str) -> bool:
    return (conversation_id or "").strip().lower().startswith("user-ai-")


def _build_contextual_query(history: list[ChatMessage], question: str, max_rounds: int) -> str:
    if not history:
        return question

    context_messages = history[-(max_rounds * 2) :]
    context_lines: list[str] = []
    for message in context_messages:
        if message.role not in {"user", "assistant"}:
            continue
        speaker = "用户" if message.role == "user" else "助手"
        context_lines.append(f"{speaker}: {message.content}")

    if not context_lines:
        return question

    return (
        "请结合以下最近对话上下文理解当前问题中的指代关系并执行检索。\n"
        + "\n".join(context_lines)
        + f"\n当前问题: {question}"
    )


def _effective_conversation_config(
    *,
    conversation_id: str,
    scoped_conversation_id: str,
) -> ConversationContextConfigResponse:
    runtime = conversation_store.get_runtime_config(scoped_conversation_id)
    return ConversationContextConfigResponse(
        conversation_id=conversation_id,
        max_rounds=conversation_store.get_max_rounds(scoped_conversation_id),
        max_context_tokens=runtime.max_context_tokens or settings.chat.max_context_tokens,
        top_k=runtime.top_k or settings.chat.retrieval_top_k,
        score_threshold=(
            runtime.score_threshold
            if runtime.score_threshold is not None
            else settings.chat.score_threshold
        ),
        retrieval_timeout_seconds=(
            runtime.retrieval_timeout_seconds or settings.chat.retrieval_timeout_seconds
        ),
        answer_generation_timeout_seconds=(
            runtime.answer_generation_timeout_seconds or settings.chat.answer_generation_timeout_seconds
        ),
        max_answer_chars=runtime.max_answer_chars or settings.chat.max_answer_chars,
    )


def _resolve_turn_meta(scoped_conversation_id: str) -> tuple[str | None, bool]:
    turns = conversation_store.get_turns(scoped_conversation_id)
    if not turns:
        return None, False
    latest_turn_id = turns[-1].turn_id
    rollback_available = len(turns) >= 2
    return latest_turn_id, rollback_available


def _resolve_conversation_kb_id(
    *,
    db: Session,
    user_id: int,
    conversation_id: str,
    enabled: bool,
) -> int | None:
    if not enabled:
        return None

    owner = db.get(User, user_id)
    if owner is None:
        return None

    try:
        kb = ensure_conversation_knowledge_base(
            db,
            owner=owner,
            conversation_id=conversation_id,
        )
    except Exception:
        return None
    return kb.id


def _ingest_turn_into_conversation_kb(
    *,
    db: Session,
    kb_id: int | None,
    user_id: int,
    conversation_id: str,
    question: str,
    answer: str,
    route: str,
) -> bool:
    if kb_id is None:
        return False

    text = (
        f"# 会话对话记录\n"
        f"- conversation_id: {conversation_id}\n"
        f"- user_id: {user_id}\n"
        f"- route: {route}\n\n"
        "## 用户问题\n"
        f"{question}\n\n"
        "## 助手回答\n"
        f"{answer}\n"
    )

    try:
        ingest_text_document(
            db=db,
            kb_id=kb_id,
            title=f"conversation_{conversation_id}",
            text=text,
            source_filename=f"conversation_{conversation_id}.md",
            document_type="conversation",
            extra_metadata={
                "source": "conversation_chat",
                "conversation_id": conversation_id,
                "user_id": str(user_id),
                "route": route,
            },
            dedupe_key=f"{user_id}:{conversation_id}:{uuid4().hex}",
        )
        return True
    except Exception:
        return False


def handle_chat_completion(db: Session, payload: ChatCompletionRequest, user_id: int) -> dict:
    conversation_id = payload.conversation_id or uuid4().hex
    is_user_ai = _is_user_ai_conversation(conversation_id)
    # 用户AI先关闭会话知识库，避免检索链路覆盖工具调用结果。
    conversation_kb_enabled = bool(payload.enable_conversation_kb and not is_user_ai)
    scoped_conversation_id = _scoped_conversation_id(user_id=user_id, conversation_id=conversation_id)
    resolved_model = (payload.model or settings.chat.default_model).strip() or settings.chat.default_model
    conversation_kb_id = _resolve_conversation_kb_id(
        db=db,
        user_id=user_id,
        conversation_id=conversation_id,
        enabled=conversation_kb_enabled,
    )

    if payload.max_rounds is not None:
        conversation_store.set_max_rounds(scoped_conversation_id, payload.max_rounds)

    effective_config = _effective_conversation_config(
        conversation_id=conversation_id,
        scoped_conversation_id=scoped_conversation_id,
    )
    max_rounds = effective_config.max_rounds
    history = conversation_store.get_history(scoped_conversation_id)

    latest_user = None
    for message in reversed(payload.messages):
        if message.role == "user":
            latest_user = message
            break

    if latest_user is None:
        latest_user = payload.messages[-1]

    original_prompt = latest_user.content
    merged_question = _extract_effective_user_question(original_prompt)
    creator_mode = _detect_creator_mode(original_prompt, merged_question)

    # 检测作词/作曲模式切换：若当前会话已有历史且模式发生改变，自动发起新对话
    new_conversation_started = False
    if creator_mode is not None:
        stored_mode = _conversation_creator_modes.get(scoped_conversation_id)
        if (
            stored_mode is not None
            and stored_mode != creator_mode
            and len(conversation_store.get_history(scoped_conversation_id)) > 0
        ):
            conversation_id = uuid4().hex
            is_user_ai = _is_user_ai_conversation(conversation_id)
            conversation_kb_enabled = bool(payload.enable_conversation_kb and not is_user_ai)
            scoped_conversation_id = _scoped_conversation_id(user_id=user_id, conversation_id=conversation_id)
            new_conversation_started = True
            # 重新解析会话 KB（新对话）
            conversation_kb_id = _resolve_conversation_kb_id(
                db=db,
                user_id=user_id,
                conversation_id=conversation_id,
                enabled=conversation_kb_enabled,
            )
        _conversation_creator_modes[scoped_conversation_id] = creator_mode
    if payload.image_ocr_text:
        merged_question += f"\n[图片OCR文本]\n{payload.image_ocr_text}"
    if payload.audio_asr_text:
        merged_question += f"\n[语音ASR文本]\n{payload.audio_asr_text}"

    original_question = original_prompt
    if payload.image_ocr_text:
        original_question += f"\n[图片OCR文本]\n{payload.image_ocr_text}"
    if payload.audio_asr_text:
        original_question += f"\n[语音ASR文本]\n{payload.audio_asr_text}"

    input_decision = dialogue_rule_engine.process_input(
        merged_question,
        enable_keyword_rules=creator_mode not in {"compose", "lyric"},
    )

    corrected_question = input_decision.filtered_question
    if payload.enable_semantic_correction:
        corrected_question, _ = correct_semantic_errors(corrected_question)

    if input_decision.route is not None and input_decision.answer_markdown is not None:
        direct_answer, _ = dialogue_rule_engine.filter_text(input_decision.answer_markdown)
        direct_answer = trim_answer_markdown(direct_answer, effective_config.max_answer_chars)
        searched_kb_ids = [conversation_kb_id] if conversation_kb_id is not None else []
        conversation_store.append_turn(
            scoped_conversation_id,
            user_message=ChatMessage(role="user", content=merged_question),
            assistant_message=ChatMessage(role="assistant", content=direct_answer),
            route=input_decision.route,
            sources=[],
            top_similarity_score=None,
        )
        latest_turn_id, rollback_available = _resolve_turn_meta(scoped_conversation_id)
        try:
            db.add(ChatLog(user_id=user_id, knowledge_base_id=None, question=merged_question, answer=direct_answer))
            db.commit()
        except Exception:
            db.rollback()

        conversation_kb_ingested = _ingest_turn_into_conversation_kb(
            db=db,
            kb_id=conversation_kb_id,
            user_id=user_id,
            conversation_id=conversation_id,
            question=merged_question,
            answer=direct_answer,
            route=input_decision.route,
        )

        return {
            "conversation_id": conversation_id,
            "route": input_decision.route,
            "recognized_intent": input_decision.route,
            "corrected_question": corrected_question,
            "rewritten_query": corrected_question,
            "searched_knowledge_base_ids": searched_kb_ids,
            "tool_calls": [],
            "citations": [],
            "answer_markdown": direct_answer,
            "sources": [],
            "top_similarity_score": None,
            "max_rounds": max_rounds,
            "conversation_kb_id": conversation_kb_id,
            "conversation_kb_ingested": conversation_kb_ingested,
            "latest_turn_id": latest_turn_id,
            "rollback_available": rollback_available,
            "new_conversation_started": new_conversation_started,
        }

    knowledge_bases = resolve_target_knowledge_bases(
        db=db,
        user_id=user_id,
        knowledge_base_id=payload.knowledge_base_id,
        knowledge_base_ids=payload.knowledge_base_ids,
        enable_pinned_kb=payload.enable_pinned_kb,
    )
    
    if payload.enable_conversation_kb and conversation_kb_id is not None:
        conv_kb = db.get(KnowledgeBase, conversation_kb_id)
        if conv_kb is not None:
            existing_ids = {kb.id for kb in knowledge_bases}
            if conv_kb.id not in existing_ids:
                knowledge_bases.append(conv_kb)
    
    selected_kb_ids = [item.id for item in knowledge_bases]

    contextual_query = _build_contextual_query(history, corrected_question, max_rounds=max_rounds)

    state = {
        "model": resolved_model,
        "temperature": payload.temperature,
        "db": db,
        "is_user_ai": is_user_ai,
        "user_question": contextual_query,
        "original_question": original_question,
        "corrected_question": corrected_question,
        "history": history,
        "knowledge_bases": knowledge_bases,
        "dataset_ref": payload.dataset_ref,
        "top_k": payload.top_k or effective_config.top_k,
        "score_threshold": (
            payload.score_threshold
            if payload.score_threshold is not None
            else effective_config.score_threshold
        ),
        "retrieval_timeout_seconds": effective_config.retrieval_timeout_seconds,
        "answer_generation_timeout_seconds": effective_config.answer_generation_timeout_seconds,
        "retrieval_filter": payload.retrieval_filter,
        "enable_question_rewrite": payload.enable_question_rewrite,
        "enable_llm_enhancement": payload.enable_llm_enhancement,
        "enable_followup_guidance": payload.enable_followup_guidance,
        "request_tools": payload.tools,
        "tool_choice": payload.tool_choice,
        "creator_mode": creator_mode,
        "intent": "general_chat",
        "recognized_intent": "general_chat",
        "rewritten_query": corrected_question,
        "tool_calls": [],
        "citations": [],
        "sources": [],
        "answer_markdown": "",
        "top_similarity_score": None,
        "searched_knowledge_base_ids": selected_kb_ids,
    }

    result = chat_graph.invoke(state)
    filtered_answer, _ = dialogue_rule_engine.filter_text(result["answer_markdown"])
    filtered_answer = trim_answer_markdown(filtered_answer, effective_config.max_answer_chars)

    conversation_store.append_turn(
        scoped_conversation_id,
        user_message=ChatMessage(role="user", content=merged_question),
        assistant_message=ChatMessage(role="assistant", content=filtered_answer),
        route=result["intent"],
        sources=result["sources"],
        top_similarity_score=result.get("top_similarity_score"),
    )
    latest_turn_id, rollback_available = _resolve_turn_meta(scoped_conversation_id)
    try:
        primary_kb_id = selected_kb_ids[0] if selected_kb_ids else None
        db.add(ChatLog(user_id=user_id, knowledge_base_id=primary_kb_id, question=merged_question, answer=filtered_answer))
        db.commit()
    except Exception:
        db.rollback()

    conversation_kb_ingested = _ingest_turn_into_conversation_kb(
        db=db,
        kb_id=conversation_kb_id,
        user_id=user_id,
        conversation_id=conversation_id,
        question=merged_question,
        answer=filtered_answer,
        route=result["intent"],
    )

    return {
        "conversation_id": conversation_id,
        "route": result["intent"],
        "recognized_intent": result.get("recognized_intent", result["intent"]),
        "corrected_question": corrected_question,
        "rewritten_query": result.get("rewritten_query", corrected_question),
        "searched_knowledge_base_ids": result.get("searched_knowledge_base_ids", selected_kb_ids),
        "tool_calls": result.get("tool_calls", []),
        "citations": [item.model_dump() for item in result.get("citations", [])],
        "answer_markdown": filtered_answer,
        "sources": [item.model_dump() for item in result["sources"]],
        "top_similarity_score": result.get("top_similarity_score"),
        "max_rounds": max_rounds,
        "conversation_kb_id": conversation_kb_id,
        "conversation_kb_ingested": conversation_kb_ingested,
        "latest_turn_id": latest_turn_id,
        "rollback_available": rollback_available,
        "new_conversation_started": new_conversation_started,
    }


def get_conversation_history(user_id: int, conversation_id: str) -> ConversationHistoryResponse:
    scoped = _scoped_conversation_id(user_id=user_id, conversation_id=conversation_id)
    turns = conversation_store.get_turns(scoped)
    return ConversationHistoryResponse(
        conversation_id=conversation_id,
        max_rounds=conversation_store.get_max_rounds(scoped),
        settings=_effective_conversation_config(
            conversation_id=conversation_id,
            scoped_conversation_id=scoped,
        ),
        turns=[
            ConversationTurn(
                turn_id=turn.turn_id,
                user_message=turn.user_message.content,
                assistant_message=turn.assistant_message.content,
                route=turn.route,
                sources=turn.sources,
                top_similarity_score=turn.top_similarity_score,
                created_at=turn.created_at,
            )
            for turn in turns
        ],
    )


def clear_conversation_context(user_id: int, conversation_id: str) -> dict[str, str]:
    scoped = _scoped_conversation_id(user_id=user_id, conversation_id=conversation_id)
    conversation_store.clear_conversation(scoped)
    return {"message": "Conversation context cleared."}


def rollback_conversation_context(user_id: int, conversation_id: str, turn_id: str) -> dict[str, str | int | bool | None]:
    scoped = _scoped_conversation_id(user_id=user_id, conversation_id=conversation_id)
    turns = conversation_store.get_turns(scoped)
    if not turns:
        return {
            "ok": False,
            "reason": "empty_conversation",
            "removed_turns": 0,
            "applied_turn_id": None,
            "latest_turn_id": None,
            "rollback_available": False,
        }

    applied_turn_id = turn_id
    if turns[-1].turn_id == turn_id:
        if len(turns) < 2:
            return {
                "ok": False,
                "reason": "no_previous_turn",
                "removed_turns": 0,
                "applied_turn_id": None,
                "latest_turn_id": turns[-1].turn_id,
                "rollback_available": False,
            }
        # 当前端直接传 latest_turn_id 时，按“回滚上一轮”语义回退到上一轮。
        applied_turn_id = turns[-2].turn_id

    before_len = len(turns)
    ok = conversation_store.rollback_to_turn(scoped, applied_turn_id)
    if not ok:
        return {
            "ok": False,
            "reason": "turn_not_found",
            "removed_turns": 0,
            "applied_turn_id": None,
            "latest_turn_id": turns[-1].turn_id,
            "rollback_available": len(turns) >= 2,
        }

    after_turns = conversation_store.get_turns(scoped)
    removed_turns = max(0, before_len - len(after_turns))
    latest_turn_id = after_turns[-1].turn_id if after_turns else None
    return {
        "ok": removed_turns > 0,
        "reason": "ok" if removed_turns > 0 else "noop",
        "removed_turns": removed_turns,
        "applied_turn_id": applied_turn_id,
        "latest_turn_id": latest_turn_id,
        "rollback_available": len(after_turns) >= 2,
    }


def set_conversation_max_rounds(user_id: int, conversation_id: str, max_rounds: int) -> int:
    scoped = _scoped_conversation_id(user_id=user_id, conversation_id=conversation_id)
    conversation_store.set_max_rounds(scoped, max_rounds)
    return conversation_store.get_max_rounds(scoped)


def get_conversation_config(user_id: int, conversation_id: str) -> ConversationContextConfigResponse:
    scoped = _scoped_conversation_id(user_id=user_id, conversation_id=conversation_id)
    return _effective_conversation_config(
        conversation_id=conversation_id,
        scoped_conversation_id=scoped,
    )


def update_conversation_config(
    user_id: int,
    conversation_id: str,
    payload: ConversationContextConfigRequest,
) -> ConversationContextConfigResponse:
    scoped = _scoped_conversation_id(user_id=user_id, conversation_id=conversation_id)

    if payload.max_rounds is not None:
        conversation_store.set_max_rounds(scoped, payload.max_rounds)

    conversation_store.update_runtime_config(
        scoped,
        ConversationRuntimeConfigRecord(
            top_k=payload.top_k,
            score_threshold=payload.score_threshold,
            retrieval_timeout_seconds=payload.retrieval_timeout_seconds,
            answer_generation_timeout_seconds=payload.answer_generation_timeout_seconds,
            max_answer_chars=payload.max_answer_chars,
            max_context_tokens=payload.max_context_tokens,
        ),
    )

    return _effective_conversation_config(
        conversation_id=conversation_id,
        scoped_conversation_id=scoped,
    )


def get_quick_questions() -> list[QuickQuestionItem]:
    return [QuickQuestionItem(id=f"q{idx + 1}", question=item) for idx, item in enumerate(settings.chat.quick_questions)]
