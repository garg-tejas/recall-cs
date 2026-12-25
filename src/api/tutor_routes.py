"""
AI Tutor API routes: conversation CRUD and streaming chat.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.api.tutor_models import (
    ChatMessageOut,
    ChunkSummary,
    CitationOut,
    ConversationDetailOut,
    ConversationListResponse,
    ConversationOut,
    CreateConversationRequest,
    TutorChatRequest,
)
from src.api.rate_limit import limiter
from src.api.streaming import chunk_summaries, sse_event, stream_tokens
from src.auth.dependencies import get_current_active_user
from src.db.models import ChatMessage, Conversation, User
from src.db.session import get_db
from src.generation import extract_citations
from src.llm import LLMError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/tutor", tags=["tutor"])


@router.get("/conversations", response_model=ConversationListResponse)
async def list_conversations(
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> ConversationListResponse:
    """List all conversations for the current user."""
    result = await db.execute(
        select(Conversation, func.count(ChatMessage.id))
        .outerjoin(ChatMessage, ChatMessage.conversation_id == Conversation.id)
        .where(Conversation.user_id == current_user.id)
        .group_by(Conversation.id)
        .order_by(desc(Conversation.updated_at))
    )

    out = []
    for conv, msg_count in result.all():
        out.append(
            ConversationOut(
                id=conv.id,
                title=conv.title,
                subject=conv.subject,
                topic_key=conv.topic_key,
                created_at=conv.created_at,
                updated_at=conv.updated_at,
                message_count=msg_count,
            )
        )
    return ConversationListResponse(conversations=out)


@router.post("/conversations", response_model=ConversationDetailOut)
async def create_conversation(
    payload: CreateConversationRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> ConversationDetailOut:
    """Create a new conversation."""
    conv = Conversation(
        user_id=current_user.id,
        title=payload.title,
        subject=payload.subject,
        topic_key=payload.topic_key,
    )
    db.add(conv)
    await db.commit()
    await db.refresh(conv)
    return ConversationDetailOut(
        id=conv.id,
        title=conv.title,
        subject=conv.subject,
        topic_key=conv.topic_key,
        created_at=conv.created_at,
        updated_at=conv.updated_at,
        message_count=0,
        messages=[],
    )


@router.get("/conversations/{conversation_id}", response_model=ConversationDetailOut)
async def get_conversation(
    conversation_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> ConversationDetailOut:
    """Get a single conversation with all messages."""
    result = await db.execute(
        select(Conversation)
        .options(selectinload(Conversation.messages))
        .where(
            Conversation.id == conversation_id,
            Conversation.user_id == current_user.id,
        )
    )
    conv = result.scalar_one_or_none()
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    messages_out = []
    for msg in conv.messages or []:
        citations = json.loads(msg.citations_json) if msg.citations_json else []
        chunks = json.loads(msg.chunks_json) if msg.chunks_json else []
        messages_out.append(
            ChatMessageOut(
                id=msg.id,
                role=msg.role,
                content=msg.content,
                citations=[CitationOut(**c) for c in citations],
                chunks=[ChunkSummary(**c) for c in chunks],
                created_at=msg.created_at,
            )
        )

    return ConversationDetailOut(
        id=conv.id,
        title=conv.title,
        subject=conv.subject,
        topic_key=conv.topic_key,
        created_at=conv.created_at,
        updated_at=conv.updated_at,
        message_count=len(messages_out),
        messages=messages_out,
    )


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(
    conversation_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> dict:
    """Delete a conversation and all its messages."""
    result = await db.execute(
        select(Conversation)
        .options(selectinload(Conversation.messages))
        .where(
            Conversation.id == conversation_id,
            Conversation.user_id == current_user.id,
        )
    )
    conv = result.scalar_one_or_none()
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    await db.delete(conv)
    await db.commit()
    return {"ok": True}


async def _load_conversation_history(
    db: AsyncSession, user_id: int, conversation_id: int | None
) -> tuple[Conversation | None, list[dict]]:
    """Load conversation and return (conv, history_list)."""
    if conversation_id is None:
        return None, []

    result = await db.execute(
        select(Conversation)
        .options(selectinload(Conversation.messages))
        .where(
            Conversation.id == conversation_id,
            Conversation.user_id == user_id,
        )
    )
    conv = result.scalar_one_or_none()
    if conv is None:
        return None, []

    history = []
    for msg in conv.messages or []:
        history.append({"role": msg.role, "content": msg.content})
    # The caller waits on retrieval and the LLM next; do not hold a connection meanwhile.
    await db.commit()
    return conv, history


async def _save_message(
    db: AsyncSession,
    conversation_id: int,
    role: str,
    content: str,
    citations: list[dict] | None = None,
    chunks: list[dict] | None = None,
) -> None:
    """Persist a chat message and move its conversation to the top of the list."""
    msg = ChatMessage(
        conversation_id=conversation_id,
        role=role,
        content=content,
        citations_json=json.dumps(citations) if citations else None,
        chunks_json=json.dumps(chunks) if chunks else None,
    )
    db.add(msg)
    await db.execute(
        update(Conversation)
        .where(Conversation.id == conversation_id)
        .values(updated_at=datetime.now(timezone.utc))
    )
    await db.commit()


async def _stream_tutor_chat(
    request: Request,
    body: TutorChatRequest,
    db: AsyncSession,
    current_user: User,
):
    """Stream tutor answer tokens via SSE."""
    tutor_agent = getattr(request.app.state, "tutor_agent", None)
    chunks_by_id = getattr(request.app.state, "chunks_by_id", {})

    if tutor_agent is None:
        yield sse_event("error", {"detail": "Tutor service unavailable."})
        return

    conv, history = await _load_conversation_history(
        db, current_user.id, body.conversation_id
    )
    subject = body.subject or (conv.subject if conv else None)

    if conv is None:
        title = body.query[:60] + ("..." if len(body.query) > 60 else "")
        conv = Conversation(
            user_id=current_user.id,
            title=title,
            subject=subject,
        )
        db.add(conv)
        await db.commit()
        await db.refresh(conv)

    await _save_message(db, conv.id, "user", body.query)

    def error(detail: str) -> str:
        # The question is saved by now, so a retry must continue this conversation.
        return sse_event("error", {"detail": detail, "conversation_id": conv.id})

    try:
        retrieval = await asyncio.to_thread(
            tutor_agent.retrieve, body.query, history, subject=subject
        )
    except Exception:
        logger.exception("Tutor retrieval failed")
        yield error("The tutor is unavailable.")
        return
    results, fallback = retrieval.results, retrieval.fallback
    if fallback is not None:
        await _save_message(db, conv.id, "assistant", fallback.answer)
        yield sse_event("token", {"token": fallback.answer})
        yield sse_event(
            "done", {"citations": [], "chunks_used": [], "conversation_id": conv.id}
        )
        return

    parts: list[str] = []
    try:
        async for token in stream_tokens(
            lambda: tutor_agent.generator.generate_stream(retrieval.question, results),
            getattr(request.app.state, "llm_executor", None),
        ):
            parts.append(token)
            yield sse_event("token", {"token": token})
    except TimeoutError:
        yield error("LLM stream timed out")
        return
    except LLMError:
        logger.exception("Tutor stream failed")
        yield error("The tutor is unavailable.")
        return

    full_text = "".join(parts)
    if not full_text.strip():
        yield error("The tutor returned no answer.")
        return

    citations = extract_citations(full_text, results)
    chunks_used = chunk_summaries([r.chunk.id for r in results], chunks_by_id)
    citations_out = [
        {"index": c.index, "chunk_id": c.chunk_id, "snippet": c.snippet}
        for c in citations
    ]

    await _save_message(
        db,
        conv.id,
        "assistant",
        full_text,
        citations=citations_out,
        chunks=chunks_used,
    )

    yield sse_event(
        "done",
        {
            "citations": citations_out,
            "chunks_used": chunks_used,
            "conversation_id": conv.id,
        },
    )


@router.post("/chat/stream", response_model=None)
@limiter.limit("20/minute")
async def tutor_chat_stream(
    body: TutorChatRequest,
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> StreamingResponse | JSONResponse:
    """Stream tutor answer tokens via SSE; final event has citations and chunks_used."""
    return StreamingResponse(
        _stream_tutor_chat(request, body, db, current_user),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
