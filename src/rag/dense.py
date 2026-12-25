"""
Dense semantic retriever using sentence-transformers.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass
from itertools import islice
from typing import List, Tuple

import numpy as np
from sentence_transformers import SentenceTransformer

from .index import CHUNKS_PATH, ChunkRecord, in_subject

logger = logging.getLogger(__name__)

EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "all-MiniLM-L6-v2")
EMBEDDING_CACHE_PATH = CHUNKS_PATH.with_name("embeddings_cache.npz")


def _cache_key(chunks: List[ChunkRecord]) -> str:
    """Changes with the model, the chunk order and any chunk's text."""
    raw = json.dumps([EMBEDDING_MODEL, [[c.id, c.text] for c in chunks]])
    return hashlib.sha256(raw.encode()).hexdigest()


def _load_cached_embeddings(chunks: List[ChunkRecord]) -> np.ndarray | None:
    """Cached embeddings, if they were built from exactly these chunks with this model."""
    if not EMBEDDING_CACHE_PATH.exists():
        return None
    try:
        data = np.load(EMBEDDING_CACHE_PATH, allow_pickle=False)
        if "cache_key" in data and str(data["cache_key"]) == _cache_key(chunks):
            return data["embeddings"]
    except Exception as e:
        logger.warning("Failed to load embedding cache: %s", e)
        return None
    return None


def _save_cached_embeddings(embeddings: np.ndarray, chunks: List[ChunkRecord]) -> None:
    """Persist embeddings to disk for faster subsequent startups."""
    try:
        EMBEDDING_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        np.savez(EMBEDDING_CACHE_PATH, embeddings=embeddings, cache_key=_cache_key(chunks))
    except Exception as e:
        logger.warning("Failed to save embedding cache: %s", e)


@dataclass
class DenseIndex:
    """Dense semantic retrieval index."""

    model: SentenceTransformer
    embeddings: np.ndarray  # shape: (n_chunks, dim)
    chunks: List[ChunkRecord]

    @classmethod
    def from_chunks(cls, chunks: List[ChunkRecord]) -> "DenseIndex":
        """Build dense index from chunks with caching."""
        model = SentenceTransformer(EMBEDDING_MODEL)

        emb = _load_cached_embeddings(chunks)
        if emb is None:
            texts = [c.text for c in chunks]
            emb = model.encode(
                texts,
                batch_size=64,
                show_progress_bar=True,
                convert_to_numpy=True,
                normalize_embeddings=True,
            )
            _save_cached_embeddings(emb, chunks)

        return cls(model=model, embeddings=emb, chunks=chunks)

    def search(
        self, query: str, top_k: int = 5, *, subject: str | None = None
    ) -> List[Tuple[ChunkRecord, float]]:
        """Search for top-k chunks using cosine similarity."""
        q_emb = self.model.encode(
            [query],
            convert_to_numpy=True,
            normalize_embeddings=True,
        )[0]
        sims = np.dot(self.embeddings, q_emb)
        ranked = (i for i in np.argsort(-sims) if in_subject(self.chunks[int(i)], subject))
        idxs = islice(ranked, top_k)
        results: List[Tuple[ChunkRecord, float]] = []
        for idx in idxs:
            score = float(sims[idx])
            results.append((self.chunks[int(idx)], score))
        return results
