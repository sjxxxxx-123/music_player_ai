from __future__ import annotations

import hashlib
import io
import json
import time
from pathlib import Path
from collections.abc import Generator
from uuid import uuid4
from urllib.parse import unquote

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi import HTTPException, status
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.core.config import settings
from app.core.database import get_db
from app.models.user import User
from app.models.user import UserRole
from app.schemas.asr import ASRTranscribeResponse
from app.schemas.chat import (
    ChatChoiceMessage,
    ChatCompletionChoice,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ConversationContextConfigResponse,
    ConversationContextConfigRequest,
    ConversationHistoryResponse,
    ConversationRollbackRequest,
    QuickAskRequest,
    QuickQuestionsResponse,
    DialogueRulesResponse,
    DialogueRulesUpdateRequest,
    RefusalConfigResponse,
    SensitiveWordsResponse,
    SensitiveWordsUpdateRequest,
    ConversationFeedbackRequest,
    ConversationFeedbackResponse,
)
from app.schemas.composition import CompositionDemoAnalysisResponse, CompositionProgressionItem, CompositionProgressionResponse
from app.schemas.knowledge_base import DocumentRead
from app.services.document_service import ingest_text_document, upload_document
from app.services.chat import (
    clear_conversation_context,
    get_conversation_config,
    get_conversation_history,
    get_quick_questions,
    handle_chat_completion,
    feedback_service,
    rollback_conversation_context,
    update_conversation_config,
)
from app.services.chat.dialogue_rules import dialogue_rule_engine
from app.services.knowledge_base_service import ensure_conversation_knowledge_base
from app.services.composition_service import (
    analyze_audio_demo_fallback,
    analyze_symbolic_demo,
    extract_demo_signals_from_text,
    get_popular_progressions,
    is_supported_symbolic_file,
    suggest_progressions_from_analysis,
)
from app.services.asr import ASRServiceError, analyze_reference_audio, transcribe_audio

router = APIRouter(prefix="/chat", tags=["chat"])

_SUPPORTED_AUDIO_EXTENSIONS = {"wav", "mp3", "m4a", "webm", "ogg", "flac"}
_MUSIC_DOWNLOAD_DIR = (Path(__file__).resolve().parents[3] / "music_MP3").resolve()


def _chunk_text(content: str, chunk_size: int) -> list[str]:
    if chunk_size <= 0:
        return [content]
    return [content[idx : idx + chunk_size] for idx in range(0, len(content), chunk_size)]


def _stream_openai_chunks(
    response_id: str,
    model: str,
    created: int,
    content: str,
    route: str,
    conversation_id: str,
    sources: list[dict],
    recognized_intent: str | None,
    rewritten_query: str | None,
    corrected_question: str | None,
    searched_knowledge_base_ids: list[int],
    citations: list[dict],
    tool_calls: list[dict],
    conversation_kb_id: int | None,
    conversation_kb_ingested: bool | None,
    latest_turn_id: str | None,
    rollback_available: bool,
    new_conversation_started: bool = False,
) -> Generator[str, None, None]:
    first_chunk = {
        "id": response_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
    }
    yield f"data: {json.dumps(first_chunk, ensure_ascii=False)}\\n\\n"

    for piece in _chunk_text(content, settings.chat.sse_chunk_size):
        chunk = {
            "id": response_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}],
        }
        yield f"data: {json.dumps(chunk, ensure_ascii=False)}\\n\\n"

    final_chunk = {
        "id": response_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": ({"tool_calls": tool_calls} if tool_calls else {}),
                "finish_reason": "tool_calls" if tool_calls else "stop",
            }
        ],
        "route": route,
        "recognized_intent": recognized_intent,
        "conversation_id": conversation_id,
        "rewritten_query": rewritten_query,
        "corrected_question": corrected_question,
        "searched_knowledge_base_ids": searched_knowledge_base_ids,
        "citations": citations,
        "sources": sources,
        "conversation_kb_id": conversation_kb_id,
        "conversation_kb_ingested": conversation_kb_ingested,
        "latest_turn_id": latest_turn_id,
        "rollback_available": rollback_available,
        "new_conversation_started": new_conversation_started,
    }
    yield f"data: {json.dumps(final_chunk, ensure_ascii=False)}\\n\\n"
    yield "data: [DONE]\\n\\n"


@router.get(
    "/music/files/{file_name}",
    openapi_extra={"security": []},  # 标记为不需要安全认证
)
def download_music_file(file_name: str) -> FileResponse:
    # 对URL编码的文件名进行解码（处理中文等特殊字符）
    decoded_file_name = unquote(file_name)
    safe_name = Path(decoded_file_name).name
    if safe_name != decoded_file_name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="非法文件名")

    target = (_MUSIC_DOWNLOAD_DIR / safe_name).resolve()
    if _MUSIC_DOWNLOAD_DIR not in target.parents or not target.exists() or not target.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文件不存在")

    return FileResponse(
        path=str(target),
        filename=safe_name,
        media_type="audio/mpeg",
        headers={"X-Public-Endpoint": "true"},  # 告诉前端这是公开端点
    )


@router.post("/completions", response_model=ChatCompletionResponse)
def chat_completions(
    payload: ChatCompletionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = handle_chat_completion(db=db, payload=payload, user_id=current_user.id)

    response_id = f"chatcmpl-{uuid4().hex}"
    created = int(time.time())
    model = payload.model or settings.chat.default_model

    if payload.stream:
        stream_gen = _stream_openai_chunks(
            response_id=response_id,
            model=model,
            created=created,
            content=result["answer_markdown"],
            route=result["route"],
            conversation_id=result["conversation_id"],
            sources=result["sources"],
            recognized_intent=result.get("recognized_intent"),
            rewritten_query=result.get("rewritten_query"),
            corrected_question=result.get("corrected_question"),
            searched_knowledge_base_ids=result.get("searched_knowledge_base_ids", []),
            citations=result.get("citations", []),
            tool_calls=result.get("tool_calls", []),
            conversation_kb_id=result.get("conversation_kb_id"),
            conversation_kb_ingested=result.get("conversation_kb_ingested"),
            latest_turn_id=result.get("latest_turn_id"),
            rollback_available=result.get("rollback_available", False),
            new_conversation_started=result.get("new_conversation_started", False),
        )
        return StreamingResponse(stream_gen, media_type="text/event-stream")

    finish_reason = "tool_calls" if result.get("tool_calls") else "stop"
    return ChatCompletionResponse(
        id=response_id,
        created=created,
        model=model,
        choices=[
            ChatCompletionChoice(
                message=ChatChoiceMessage(
                    content=result["answer_markdown"],
                    tool_calls=result.get("tool_calls") or None,
                ),
                finish_reason=finish_reason,
            )
        ],
        conversation_id=result["conversation_id"],
        route=result["route"],
        recognized_intent=result.get("recognized_intent"),
        corrected_question=result.get("corrected_question"),
        rewritten_query=result.get("rewritten_query"),
        searched_knowledge_base_ids=result.get("searched_knowledge_base_ids", []),
        citations=result.get("citations", []),
        sources=result["sources"],
        top_similarity_score=result.get("top_similarity_score"),
        conversation_kb_id=result.get("conversation_kb_id"),
        conversation_kb_ingested=result.get("conversation_kb_ingested"),
        latest_turn_id=result.get("latest_turn_id"),
        rollback_available=result.get("rollback_available", False),
        new_conversation_started=result.get("new_conversation_started", False),
    )


@router.get("/conversations/{conversation_id}/history", response_model=ConversationHistoryResponse)
def chat_history(
    conversation_id: str,
    current_user: User = Depends(get_current_user),
) -> ConversationHistoryResponse:
    return get_conversation_history(user_id=current_user.id, conversation_id=conversation_id)


@router.post(
    "/conversations/{conversation_id}/knowledge-base/documents",
    response_model=DocumentRead,
    status_code=status.HTTP_201_CREATED,
)
async def upload_document_to_conversation_kb(
    conversation_id: str,
    file: UploadFile = File(..., description="待上传文件（pdf/doc/docx/csv/xlsx/txt/md/mid/midi/musicxml/mxl/xml/abc）"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DocumentRead:
    """上传文件到会话专属知识库。"""
    try:
        kb = ensure_conversation_knowledge_base(
            db,
            owner=current_user,
            conversation_id=conversation_id,
        )
        doc = await upload_document(db=db, kb_id=kb.id, file=file)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return DocumentRead.model_validate(doc)


@router.get(
    "/conversations/{conversation_id}/knowledge-base/documents",
    response_model=list[DocumentRead],
)
def list_conversation_kb_documents(
    conversation_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[DocumentRead]:
    """列出会话专属知识库中的所有文档。"""
    from app.services.document_service import list_documents, get_document_chunk_count
    from app.models.knowledge_base import KnowledgeBase
    from sqlalchemy import select
    from pathlib import Path

    kb_name = f"会话_{conversation_id[:64]}" if len(conversation_id) <= 64 else f"会话_{conversation_id[:56]}"
    
    stmt = select(KnowledgeBase).where(
        KnowledgeBase.owner_id == current_user.id,
        KnowledgeBase.name.like(f"会话_%")
    )
    all_kbs = db.scalars(stmt).all()
    
    kb = None
    for candidate in all_kbs:
        if candidate.description and f"conversation_id={conversation_id}" in candidate.description:
            kb = candidate
            break
    
    if kb is None:
        return []

    docs = list_documents(db=db, kb_id=kb.id)
    result: list[DocumentRead] = []
    
    def _get_file_size(file_path: str) -> int | None:
        path = Path(file_path)
        if path.exists() and path.is_file():
            return path.stat().st_size
        return None

    for document in docs:
        # 过滤掉系统自动生成的文件（如以 "conversation_cre-" 开头的文件）
        if document.title.startswith("conversation_cre-"):
            continue
            
        payload = DocumentRead.model_validate(document)
        result.append(
            payload.model_copy(
                update={
                    "file_size": _get_file_size(payload.file_path),
                    "chunk_count": get_document_chunk_count(db=db, document=document),
                }
            )
        )
    return result


@router.post(
    "/conversations/{conversation_id}/composition-demo",
    response_model=CompositionDemoAnalysisResponse,
)
async def analyze_composition_demo(
    conversation_id: str,
    file: UploadFile = File(..., description="demo 文件（mid/midi/musicxml/mxl/xml/abc/wav/mp3/m4a/webm/ogg/flac）"),
    ingest_to_kb: bool = Form(default=True),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CompositionDemoAnalysisResponse:
    filename = file.filename or "demo"
    ext = Path(filename).suffix.lower().lstrip(".")
    file_bytes = await file.read()
    is_symbolic = is_supported_symbolic_file(filename)
    is_audio = ext in _SUPPORTED_AUDIO_EXTENSIONS

    if not is_symbolic and not is_audio:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="仅支持 mid/midi/musicxml/mxl/xml/abc/wav/mp3/m4a/webm/ogg/flac。",
        )

    if is_symbolic:
        try:
            analysis = analyze_symbolic_demo(filename, file_bytes)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        except ImportError as exc:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc
    else:
        try:
            audio_result = await analyze_reference_audio(
                filename=filename,
                file_bytes=file_bytes,
                content_type=file.content_type,
            )
            parsed = extract_demo_signals_from_text(audio_result.get("analysis_markdown") or "")
            analysis = {
                "filename": filename,
                "format": ext or "audio",
                "key_signature": parsed.get("key_signature"),
                "mode": parsed.get("mode"),
                "time_signature": parsed.get("time_signature"),
                "tempo_bpm": parsed.get("tempo_bpm"),
                "measure_count": None,
                "note_count": 0,
                "pitch_range": None,
                "top_pitches": [],
                "top_intervals": parsed.get("top_intervals") or [],
                "primary_chords": parsed.get("primary_chords") or [],
                "roman_numerals": [],
                "instruments": [],
                "analysis_markdown": audio_result.get("analysis_markdown") or "## Demo 分析概览\n- 音频分析结果为空",
            }
        except ASRServiceError as exc:
            if exc.status_code in {401, 403, 404, 429, 502, 504}:
                analysis = analyze_audio_demo_fallback(
                    filename,
                    file_bytes,
                    reason=exc.message,
                )
            else:
                raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    conversation_kb_id: int | None = None
    conversation_kb_ingested = False
    document_id: int | None = None

    if ingest_to_kb:
        try:
            kb = ensure_conversation_knowledge_base(
                db,
                owner=current_user,
                conversation_id=conversation_id,
            )
            if is_symbolic:
                upload = UploadFile(
                    file=io.BytesIO(file_bytes),
                    filename=filename,
                    headers=file.headers,
                )
                document = await upload_document(db=db, kb_id=kb.id, file=upload)
            else:
                digest = hashlib.sha256(file_bytes).hexdigest()[:12]
                stem = Path(filename).stem or "audio_demo"
                text_doc = ingest_text_document(
                    db=db,
                    kb_id=kb.id,
                    title=f"{stem}_analysis",
                    text=analysis.get("analysis_markdown") or "",
                    source_filename=f"{stem}_analysis.md",
                    document_type="composition_audio_analysis",
                    extra_metadata={
                        "source": "composition_audio",
                        "conversation_id": conversation_id,
                        "origin_filename": filename,
                        "origin_extension": ext,
                    },
                    dedupe_key=f"{conversation_id}:{filename}:{digest}",
                )
                document = text_doc
            conversation_kb_id = kb.id
            conversation_kb_ingested = document.status == "indexed"
            document_id = document.id
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    suggested_progressions = [
        CompositionProgressionItem.model_validate(item)
        for item in suggest_progressions_from_analysis(analysis)
    ]

    return CompositionDemoAnalysisResponse(
        conversation_id=conversation_id,
        suggested_progressions=suggested_progressions,
        conversation_kb_id=conversation_kb_id,
        conversation_kb_ingested=conversation_kb_ingested,
        document_id=document_id,
        **analysis,
    )


@router.get("/composition/popular-progressions", response_model=CompositionProgressionResponse)
def list_popular_progressions(
    style: str | None = None,
    mood: str | None = None,
    section: str | None = None,
    limit: int = 10,
    current_user: User = Depends(get_current_user),
) -> CompositionProgressionResponse:
    _ = current_user
    items = [
        CompositionProgressionItem.model_validate(item)
        for item in get_popular_progressions(style=style, mood=mood, section=section, limit=limit)
    ]
    return CompositionProgressionResponse(items=items)


@router.post("/conversations/{conversation_id}/clear")
def clear_history(
    conversation_id: str,
    current_user: User = Depends(get_current_user),
) -> dict[str, str]:
    return clear_conversation_context(user_id=current_user.id, conversation_id=conversation_id)


@router.post("/conversations/{conversation_id}/rollback")
def rollback_history(
    conversation_id: str,
    payload: ConversationRollbackRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, str | bool | int | None]:
    result = rollback_conversation_context(
        user_id=current_user.id,
        conversation_id=conversation_id,
        turn_id=payload.turn_id,
    )
    if not bool(result.get("ok")):
        reason = str(result.get("reason") or "turn_not_found")
        if reason in {"empty_conversation", "no_previous_turn", "noop"}:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No previous turn can be rolled back.",
            )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Target turn_id not found in this conversation.",
        )
    return {
        "message": "Conversation rolled back successfully.",
        "latest_turn_id": result.get("latest_turn_id"),
        "rollback_available": bool(result.get("rollback_available")),
        "removed_turns": int(result.get("removed_turns") or 0),
    }


@router.get("/conversations/{conversation_id}/settings", response_model=ConversationContextConfigResponse)
def get_context_settings(
    conversation_id: str,
    current_user: User = Depends(get_current_user),
) -> ConversationContextConfigResponse:
    return get_conversation_config(user_id=current_user.id, conversation_id=conversation_id)


@router.post("/conversations/{conversation_id}/settings")
def update_context_settings(
    conversation_id: str,
    payload: ConversationContextConfigRequest,
    current_user: User = Depends(get_current_user),
) -> ConversationContextConfigResponse:
    return update_conversation_config(
        user_id=current_user.id,
        conversation_id=conversation_id,
        payload=payload,
    )


@router.get("/quick-questions", response_model=QuickQuestionsResponse)
def quick_questions(
    current_user: User = Depends(get_current_user),
) -> QuickQuestionsResponse:
    _ = current_user
    return QuickQuestionsResponse(items=get_quick_questions())


@router.get("/moderation/sensitive-words", response_model=SensitiveWordsResponse)
def get_sensitive_words(
    current_admin: User = Depends(require_roles([UserRole.admin])),
) -> SensitiveWordsResponse:
    _ = current_admin
    return SensitiveWordsResponse(words=dialogue_rule_engine.get_sensitive_words())


@router.put("/moderation/sensitive-words", response_model=SensitiveWordsResponse)
def update_sensitive_words(
    payload: SensitiveWordsUpdateRequest,
    current_admin: User = Depends(require_roles([UserRole.admin])),
) -> SensitiveWordsResponse:
    _ = current_admin
    words = dialogue_rule_engine.update_sensitive_words(payload.words)
    return SensitiveWordsResponse(words=words)


@router.get("/rules/keyword", response_model=DialogueRulesResponse)
def get_keyword_rules(
    current_admin: User = Depends(require_roles([UserRole.admin])),
) -> DialogueRulesResponse:
    _ = current_admin
    payload = dialogue_rule_engine.get_keyword_rules_payload()
    return DialogueRulesResponse(**payload)


@router.put("/rules/keyword", response_model=DialogueRulesResponse)
def update_keyword_rules(
    payload: DialogueRulesUpdateRequest,
    current_admin: User = Depends(require_roles([UserRole.admin])),
) -> DialogueRulesResponse:
    _ = current_admin
    updated = dialogue_rule_engine.update_keyword_rules_payload(payload.model_dump())
    return DialogueRulesResponse(**updated)


@router.get("/rules/refusal", response_model=RefusalConfigResponse)
def get_refusal_config(
    current_admin: User = Depends(require_roles([UserRole.admin])),
) -> RefusalConfigResponse:
    _ = current_admin
    return RefusalConfigResponse(**dialogue_rule_engine.get_refusal_config())


@router.put("/rules/refusal", response_model=RefusalConfigResponse)
def update_refusal_config(
    payload: RefusalConfigResponse,
    current_admin: User = Depends(require_roles([UserRole.admin])),
) -> RefusalConfigResponse:
    _ = current_admin
    try:
        updated = dialogue_rule_engine.update_refusal_config(payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    return RefusalConfigResponse(**updated)


@router.post("/quick-ask", response_model=ChatCompletionResponse)
def quick_ask(
    payload: QuickAskRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ChatCompletionResponse:
    completion = handle_chat_completion(
        db=db,
        user_id=current_user.id,
        payload=ChatCompletionRequest(
            messages=[{"role": "user", "content": payload.question}],
            stream=payload.stream,
            conversation_id=payload.conversation_id,
            knowledge_base_id=payload.knowledge_base_id,
            knowledge_base_ids=payload.knowledge_base_ids,
            retrieval_filter=payload.retrieval_filter,
            top_k=payload.top_k,
            score_threshold=payload.score_threshold,
            enable_semantic_correction=payload.enable_semantic_correction,
            enable_question_rewrite=payload.enable_question_rewrite,
            enable_llm_enhancement=payload.enable_llm_enhancement,
            enable_followup_guidance=payload.enable_followup_guidance,
            enable_conversation_kb=payload.enable_conversation_kb,
        ),
    )

    response_id = f"chatcmpl-{uuid4().hex}"
    created = int(time.time())
    return ChatCompletionResponse(
        id=response_id,
        created=created,
        model=settings.chat.default_model,
        choices=[
            ChatCompletionChoice(
                message=ChatChoiceMessage(
                    content=completion["answer_markdown"],
                    tool_calls=completion.get("tool_calls") or None,
                ),
                finish_reason=("tool_calls" if completion.get("tool_calls") else "stop"),
            )
        ],
        conversation_id=completion["conversation_id"],
        route=completion["route"],
        recognized_intent=completion.get("recognized_intent"),
        corrected_question=completion.get("corrected_question"),
        rewritten_query=completion.get("rewritten_query"),
        searched_knowledge_base_ids=completion.get("searched_knowledge_base_ids", []),
        citations=completion.get("citations", []),
        sources=completion["sources"],
        top_similarity_score=completion.get("top_similarity_score"),
        conversation_kb_id=completion.get("conversation_kb_id"),
        conversation_kb_ingested=completion.get("conversation_kb_ingested"),
    )


@router.post("/asr/transcribe", response_model=ASRTranscribeResponse)
async def asr_transcribe(
    file: UploadFile = File(...),
    language: str | None = Form(default=None),
    current_user: User = Depends(get_current_user),
) -> ASRTranscribeResponse:
    _ = current_user
    file_bytes = await file.read()

    try:
        payload = await transcribe_audio(
            filename=file.filename or "audio.wav",
            file_bytes=file_bytes,
            content_type=file.content_type,
            language=language,
        )
        return ASRTranscribeResponse(**payload)
    except ASRServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.post("/feedback", response_model=ConversationFeedbackResponse)
def submit_feedback(
    payload: ConversationFeedbackRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConversationFeedbackResponse:
    """
    提交用户对对话轮次的反馈。

    - **conversation_id**: 会话ID
    - **message_id**: 消息ID
    - **rating**: 评分（1=赞，-1=踩，0=中立）
    - **correction**: 可选的修正答案
    - **notes**: 可选的用户备注
    - **relevance_score**: 可选的相关度评分（0-1）
    """
    return feedback_service.submit_feedback(
        db=db,
        user_id=current_user.id,
        payload=payload,
    )


@router.get("/conversations/{conversation_id}/feedback", response_model=list[ConversationFeedbackResponse])
def get_conversation_feedback(
    conversation_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ConversationFeedbackResponse]:
    """获取某次对话的所有反馈记录。"""
    return feedback_service.get_conversation_feedback(
        db=db,
        user_id=current_user.id,
        conversation_id=conversation_id,
    )


@router.get("/conversations/{conversation_id}/feedback/stats")
def get_feedback_stats(
    conversation_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """获取某次对话的反馈统计信息。"""
    return feedback_service.get_feedback_stats(
        db=db,
        user_id=current_user.id,
        conversation_id=conversation_id,
    )


# ---------------------------------------------------------------------------
# 聊天记录查询（仅管理员）
# ---------------------------------------------------------------------------


@router.get("/logs", dependencies=[Depends(require_roles(UserRole.admin))])
def list_chat_logs(
    user_id: int | None = None,
    knowledge_base_id: int | None = None,
    keyword: str | None = None,
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
) -> list[dict]:
    """查询聊天记录（仅管理员可访问）。

    支持按用户、知识库、关键词筛选，支持分页。
    """
    from datetime import datetime

    from sqlalchemy import select, or_
    from app.models.chat_log import ChatLog

    stmt = select(ChatLog)
    if user_id is not None:
        stmt = stmt.where(ChatLog.user_id == user_id)
    if knowledge_base_id is not None:
        stmt = stmt.where(ChatLog.knowledge_base_id == knowledge_base_id)
    if keyword:
        kw = f"%{keyword}%"
        stmt = stmt.where(or_(ChatLog.question.ilike(kw), ChatLog.answer.ilike(kw)))

    stmt = stmt.order_by(ChatLog.created_at.desc()).offset(offset).limit(min(limit, 200))
    rows = list(db.scalars(stmt).all())

    return [
        {
            "id": row.id,
            "user_id": row.user_id,
            "knowledge_base_id": row.knowledge_base_id,
            "question": row.question,
            "answer": row.answer,
            "created_at": row.created_at.isoformat() if isinstance(row.created_at, datetime) else str(row.created_at),
        }
        for row in rows
    ]