"""
Cross-encoder reranker for second-stage re-ranking of retrieved chunks.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import Iterable, List, Tuple

from sentence_transformers import CrossEncoder

from .index import ChunkRecord

# Characters of each chunk the cross-encoder reads. About 500 tokens, the model's input limit;
# most chunks are longer than 512 characters, so a smaller window hides the relevant text.
RERANK_CHARS = 2000

DEFAULT_RERANKER_MODEL = os.getenv("RERANKER_MODEL", "cross-encoder/ms-marco-MiniLM-L-6-v2")


def blend_scores(
    retrieval_scores: List[float], cross_encoder_logits: List[float], alpha: float
) -> List[float]:
    """Blend on a common 0-1 scale: retrieval scores relative to the best, sigmoid of logits."""
    best = max(retrieval_scores)
    blended = []
    for score, logit in zip(retrieval_scores, cross_encoder_logits):
        retrieval = score / best if best > 0 else 1.0
        semantic = 1.0 / (1.0 + math.exp(-max(-60.0, min(60.0, logit))))
        blended.append((1.0 - alpha) * retrieval + alpha * semantic)
    return blended


@dataclass
class CrossEncoderReranker:
    """Cross-encoder reranker for improving retrieval quality."""

    model_name: str = DEFAULT_RERANKER_MODEL
    alpha: float = 0.5

    def __post_init__(self) -> None:
        """Initialize the cross-encoder model."""
        self._model = CrossEncoder(self.model_name)

    def rerank(
        self,
        query: str,
        candidates: Iterable[Tuple[ChunkRecord, float]],
    ) -> List[Tuple[ChunkRecord, float]]:
        """
        Re-rank candidates using cross-encoder.

        Args:
            query: User query
            candidates: List of (chunk, score) pairs to re-rank

        Returns:
            Re-ranked list sorted by combined score.
        """
        pairs: List[Tuple[ChunkRecord, float]] = list(candidates)
        if not pairs:
            return []

        texts = []
        for chunk, _orig_score in pairs:
            doc_text = f"{chunk.header_path}. {chunk.text[:RERANK_CHARS].replace('\n', ' ')}"
            texts.append((query, doc_text))

        ce_scores = self._model.predict(texts, batch_size=16)

        combined = blend_scores(
            [score for _, score in pairs], [float(s) for s in ce_scores], self.alpha
        )
        reranked = [(chunk, score) for (chunk, _), score in zip(pairs, combined)]

        reranked.sort(key=lambda x: x[1], reverse=True)
        return reranked
