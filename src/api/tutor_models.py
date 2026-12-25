"""
Request and response models for the AI Tutor API.
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field

from src.api.models import ChunkSummary, CitationOut


class TutorChatRequest(BaseModel):
    """Request body for POST /api/tutor/chat/stream."""

    query: str = Field(..., min_length=1, max_length=2000, description="User question")
    conversation_id: Optional[int] = Field(
        None, description="Conversation ID for history"
    )
    subject: Optional[str] = Field(
        None, description="Optional subject scope (os, cn, dbms)"
    )


class ChatMessageOut(BaseModel):
    """Single chat message in a conversation."""

    id: int
    role: str
    content: str
    citations: List[CitationOut] = Field(default_factory=list)
    chunks: List[ChunkSummary] = Field(default_factory=list)
    created_at: datetime


class ConversationOut(BaseModel):
    """Conversation metadata."""

    id: int
    title: Optional[str]
    subject: Optional[str]
    topic_key: Optional[str]
    created_at: datetime
    updated_at: datetime
    message_count: int = 0


class ConversationDetailOut(ConversationOut):
    """Conversation with messages."""

    messages: List[ChatMessageOut] = Field(default_factory=list)


class CreateConversationRequest(BaseModel):
    """Request to create a new conversation."""

    title: Optional[str] = None
    subject: Optional[str] = None
    topic_key: Optional[str] = None


class ConversationListResponse(BaseModel):
    """List of conversations."""

    conversations: List[ConversationOut] = Field(default_factory=list)
