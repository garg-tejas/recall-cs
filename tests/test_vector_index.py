"""The migrated vector index must agree with an exact scan when vectors arrive after it."""

from __future__ import annotations

import os

import numpy as np
import psycopg
import pytest

from src.rag import ChunkRecord, pgvector_dense
from src.rag.pgvector_dense import (
    EMBEDDING_MODEL,
    PgVectorDenseIndex,
    _database_url_for_psycopg,
    _vector_literal,
)

pytestmark = pytest.mark.needs_db

MODEL = "index-recall-test"
SEARCH = """
    SELECT id FROM document_chunks WHERE embedding_model = %s
    ORDER BY embedding_vector <=> %s::vector LIMIT 10
"""


# Shadows the real table for this connection. INCLUDING ALL copies the migrated index too.
EMPTY_COPY = "CREATE TEMP TABLE document_chunks (LIKE public.document_chunks INCLUDING ALL)"


def _vectors(rng: np.random.Generator, centres: np.ndarray, count: int) -> np.ndarray:
    points = centres[rng.integers(0, len(centres), count)] + rng.normal(0, 0.04, (count, 384))
    return points / np.linalg.norm(points, axis=1, keepdims=True)


def _insert(conn, vectors: np.ndarray, model: str) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO document_chunks (id, book_id, header_path, chunk_type, key_terms, text,
                potential_questions, subject, embedding_model, embedding_vector)
            VALUES (%s, 'b', 'h', 'section', '[]', 't', '[]', 'os', %s, %s::vector)
            """,
            [(f"v{i}", model, _vector_literal(v)) for i, v in enumerate(vectors)],
        )


def test_index_recall_against_exact_scan() -> None:
    rng = np.random.default_rng(0)
    centres = rng.normal(0, 0.05, (40, 384))
    stored, queries = _vectors(rng, centres, 1500), _vectors(rng, centres, 25)

    with psycopg.connect(_database_url_for_psycopg(os.environ["DATABASE_URL"])) as conn:
        conn.execute(EMPTY_COPY)
        _insert(conn, stored, MODEL)
        conn.execute("SET LOCAL enable_seqscan = off")
        conn.execute("SET LOCAL enable_bitmapscan = off")
        conn.execute("SET LOCAL enable_sort = off")
        literal = _vector_literal(queries[0])
        plan = "\n".join(r[0] for r in conn.execute("EXPLAIN " + SEARCH, (MODEL, literal)))
        recalls = []
        for query in queries:
            found = {r[0] for r in conn.execute(SEARCH, (MODEL, _vector_literal(query)))}
            exact = {f"v{i}" for i in np.argsort(-(stored @ query))[:10]}
            recalls.append(len(found & exact) / 10)
        conn.rollback()

    assert "Index Scan using document_chunks_embedding_vector_idx" in plan
    assert np.mean(recalls) >= 0.9


def test_search_returns_as_many_candidates_as_requested(monkeypatch) -> None:
    rng = np.random.default_rng(1)
    vectors = _vectors(rng, np.zeros((1, 384)), 200)

    class Model:
        def encode(self, _texts, **_kwargs):
            return vectors[:1]

    url = _database_url_for_psycopg(os.environ["DATABASE_URL"])
    with psycopg.connect(url) as conn:
        conn.execute(EMPTY_COPY)
        _insert(conn, vectors, EMBEDDING_MODEL)
        for option in ("enable_seqscan", "enable_bitmapscan", "enable_sort"):
            conn.execute(f"SET LOCAL {option} = off")

        class Shared:
            """Search inside this transaction, so nothing is committed."""

            __enter__ = lambda self: conn  # noqa: E731
            __exit__ = lambda *_args: None  # noqa: E731

        monkeypatch.setattr(pgvector_dense.psycopg, "connect", lambda _url: Shared())
        found = PgVectorDenseIndex(model=Model(), database_url=url).search("q", top_k=60)
        conn.rollback()

    assert len(found) == 60


def test_sync_drops_removed_chunks_and_search_respects_the_subject() -> None:
    def vector(text: str) -> np.ndarray:
        out = np.zeros(384)
        out[int(text)] = 1.0
        return out

    class Model:
        def encode(self, texts, **_kwargs):
            return np.array([vector(t) for t in texts])

    def chunk(i: int, subject: str) -> ChunkRecord:
        return ChunkRecord(id=f"s{i}", book_id="b", header_path="h", chunk_type="section",
                           key_terms=[], text=str(i), subject=subject)

    url = _database_url_for_psycopg(os.environ["DATABASE_URL"])
    index = PgVectorDenseIndex(model=Model(), database_url=url)
    chunks = [chunk(i, "cn" if i < 200 else "os") for i in range(201)]
    try:
        index.sync_chunks(chunks)
        assert [c.id for c, _ in index.search("0", top_k=5, subject="OS")] == ["s200"]
        index.sync_chunks(chunks[:2])
        assert {c.id for c, _ in index.search("0", top_k=60)} == {"s0", "s1"}
    finally:
        with psycopg.connect(url) as conn:
            conn.execute("DELETE FROM document_chunks")
