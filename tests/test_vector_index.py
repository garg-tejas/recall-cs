"""The migrated vector index must agree with an exact scan when vectors arrive after it."""

from __future__ import annotations

import os

import numpy as np
import psycopg
import pytest

from src.rag.pgvector_dense import _database_url_for_psycopg, _vector_literal

pytestmark = pytest.mark.needs_db

MODEL = "index-recall-test"
SEARCH = """
    SELECT id FROM document_chunks WHERE embedding_model = %s
    ORDER BY embedding_vector <=> %s::vector LIMIT 10
"""


def _vectors(rng: np.random.Generator, centres: np.ndarray, count: int) -> np.ndarray:
    points = centres[rng.integers(0, len(centres), count)] + rng.normal(0, 0.04, (count, 384))
    return points / np.linalg.norm(points, axis=1, keepdims=True)


def test_index_recall_against_exact_scan() -> None:
    rng = np.random.default_rng(0)
    centres = rng.normal(0, 0.05, (40, 384))
    stored, queries = _vectors(rng, centres, 1500), _vectors(rng, centres, 25)

    with psycopg.connect(_database_url_for_psycopg(os.environ["DATABASE_URL"])) as conn:
        # Everything below is rolled back, including the delete.
        conn.execute("DELETE FROM document_chunks")
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO document_chunks (id, book_id, header_path, chunk_type, key_terms, text,
                    potential_questions, subject, embedding_model, embedding_vector)
                VALUES (%s, 'b', 'h', 'section', '[]', 't', '[]', 'os', %s, %s::vector)
                """,
                [(f"v{i}", MODEL, _vector_literal(v)) for i, v in enumerate(stored)],
            )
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

    assert "ix_document_chunks_embedding_vector" in plan
    assert np.mean(recalls) >= 0.9
