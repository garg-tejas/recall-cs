"""
The result type of retrieval.
"""

from __future__ import annotations

from dataclasses import dataclass

from .index import ChunkRecord


@dataclass
class RetrievalResult:
    """Result from a retrieval operation."""

    chunk: ChunkRecord
    score: float
    source: str
