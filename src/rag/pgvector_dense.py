"""pgvector-backed dense semantic retriever."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass, field
from typing import List, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import psycopg
from psycopg.types.json import Json
from psycopg_pool import ConnectionPool, PoolTimeout
from sentence_transformers import SentenceTransformer

from .dense import EMBEDDING_MODEL
from .index import ChunkRecord

logger = logging.getLogger(__name__)

VECTOR_DIMENSION = 384


def _database_url_for_psycopg(raw_url: str) -> str:
    """Convert the app's async SQLAlchemy URL into a libpq-compatible URL."""
    parts = urlsplit(raw_url)
    scheme = parts.scheme.split("+", 1)[0]
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    ssl = query.pop("ssl", None)  # asyncpg takes libpq's sslmode names under this key
    if ssl:
        query.setdefault("sslmode", ssl)
    return urlunsplit((scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _chunk_hash(chunk: ChunkRecord) -> str:
    payload = {
        "book_id": chunk.book_id,
        "header_path": chunk.header_path,
        "chunk_type": chunk.chunk_type,
        "key_terms": chunk.key_terms,
        "text": chunk.text,
        "potential_questions": chunk.potential_questions,
        "subject": chunk.subject,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _vector_literal(values) -> str:
    return "[" + ",".join(f"{float(value):.8f}" for value in values) + "]"


@dataclass
class PgVectorDenseIndex:
    """Dense semantic retrieval index persisted in PostgreSQL pgvector."""

    model: SentenceTransformer
    database_url: str
    _pool: ConnectionPool = field(init=False, repr=False)

    def __post_init__(self) -> None:
        # A new connection costs several round trips to a remote database, so searches reuse them.
        self._pool = ConnectionPool(
            self.database_url,
            min_size=0,
            max_size=8,
            max_idle=240,  # under Neon's 5-minute suspend
            timeout=10,
            # No server-side prepared statements: they break behind transaction-mode poolers.
            kwargs={"autocommit": True, "prepare_threshold": None},
            open=True,
        )

    @classmethod
    def from_chunks(cls, chunks: List[ChunkRecord]) -> "PgVectorDenseIndex":
        raw_database_url = os.getenv("DATABASE_URL")
        if not raw_database_url:
            raise RuntimeError("DATABASE_URL is required for pgvector dense search")

        model = SentenceTransformer(EMBEDDING_MODEL)
        dimension = model.get_sentence_embedding_dimension()
        if dimension != VECTOR_DIMENSION:
            raise RuntimeError(
                f"EMBEDDING_MODEL={EMBEDDING_MODEL} emits {dimension} dimensions; "
                f"pgvector schema expects {VECTOR_DIMENSION}."
            )

        index = cls(model=model, database_url=_database_url_for_psycopg(raw_database_url))
        index.sync_chunks(chunks)
        return index

    def sync_chunks(self, chunks: List[ChunkRecord]) -> None:
        """Make the table match `chunks`: upsert metadata, fill stale vectors, drop other rows."""
        chunk_by_id = {chunk.id: chunk for chunk in chunks}
        hash_by_id = {chunk.id: _chunk_hash(chunk) for chunk in chunks}

        with psycopg.connect(self.database_url) as conn:
            with conn.cursor() as cur:
                # Write only new or changed chunks: rewriting every row on each boot is slow.
                cur.execute(
                    "SELECT id, embedding_model, embedding_content_hash FROM document_chunks"
                )
                stored = {row[0]: (row[1], row[2]) for row in cur.fetchall()}
                changed = [
                    chunk
                    for chunk in chunks
                    if stored.get(chunk.id) != (EMBEDDING_MODEL, hash_by_id[chunk.id])
                ]

                cur.executemany(
                        """
                        INSERT INTO document_chunks (
                            id,
                            book_id,
                            header_path,
                            chunk_type,
                            key_terms,
                            text,
                            potential_questions,
                            subject,
                            embedding_model,
                            embedding_content_hash
                        )
                        VALUES (
                            %(id)s,
                            %(book_id)s,
                            %(header_path)s,
                            %(chunk_type)s,
                            %(key_terms)s,
                            %(text)s,
                            %(potential_questions)s,
                            %(subject)s,
                            %(embedding_model)s,
                            %(embedding_content_hash)s
                        )
                        ON CONFLICT (id) DO UPDATE SET
                            book_id = EXCLUDED.book_id,
                            header_path = EXCLUDED.header_path,
                            chunk_type = EXCLUDED.chunk_type,
                            key_terms = EXCLUDED.key_terms,
                            text = EXCLUDED.text,
                            potential_questions = EXCLUDED.potential_questions,
                            subject = EXCLUDED.subject,
                            embedding_vector = CASE
                                WHEN document_chunks.embedding_model IS DISTINCT FROM EXCLUDED.embedding_model
                                  OR document_chunks.embedding_content_hash IS DISTINCT FROM EXCLUDED.embedding_content_hash
                                THEN NULL
                                ELSE document_chunks.embedding_vector
                            END,
                            embedding_model = EXCLUDED.embedding_model,
                            embedding_content_hash = EXCLUDED.embedding_content_hash
                        """,
                    [
                        {
                            "id": chunk.id,
                            "book_id": chunk.book_id,
                            "header_path": chunk.header_path,
                            "chunk_type": chunk.chunk_type,
                            "key_terms": Json(chunk.key_terms),
                            "text": chunk.text,
                            "potential_questions": Json(chunk.potential_questions),
                            "subject": chunk.subject,
                            "embedding_model": EMBEDDING_MODEL,
                            "embedding_content_hash": hash_by_id[chunk.id],
                        }
                        for chunk in changed
                    ],
                )

                cur.execute(
                    """
                    SELECT id
                    FROM document_chunks
                    WHERE embedding_model = %s
                      AND embedding_vector IS NULL
                      AND id = ANY(%s)
                    ORDER BY id
                    """,
                    (EMBEDDING_MODEL, list(chunk_by_id)),
                )
                missing_ids = [row[0] for row in cur.fetchall()]

                if missing_ids:
                    logger.info("Encoding %s document chunks for pgvector", len(missing_ids))
                    texts = [chunk_by_id[chunk_id].text for chunk_id in missing_ids]
                    embeddings = self.model.encode(
                        texts,
                        batch_size=64,
                        show_progress_bar=True,
                        convert_to_numpy=True,
                        normalize_embeddings=True,
                    )
                    cur.executemany(
                        """
                        UPDATE document_chunks
                        SET embedding_vector = %s::vector
                        WHERE id = %s
                        """,
                        [
                            (_vector_literal(embedding), chunk_id)
                            for chunk_id, embedding in zip(missing_ids, embeddings)
                        ],
                    )

                cur.execute(
                    "DELETE FROM document_chunks WHERE id <> ALL(%s)", (list(chunk_by_id),)
                )
                if changed or missing_ids or cur.rowcount:
                    cur.execute("ANALYZE document_chunks")

    def search(
        self, query: str, top_k: int = 5, *, subject: str | None = None
    ) -> List[Tuple[ChunkRecord, float]]:
        """Search for top-k chunks with pgvector cosine similarity."""
        query_embedding = self.model.encode(
            [query],
            convert_to_numpy=True,
            normalize_embeddings=True,
        )[0]

        vector = _vector_literal(query_embedding)
        try:
            rows = self._nearest(vector, top_k, subject)
        except PoolTimeout:
            raise
        except psycopg.OperationalError:
            self._pool.check()  # discard connections the server closed while they were idle
            rows = self._nearest(vector, top_k, subject)

        return [
            (
                ChunkRecord(
                    id=row[0],
                    book_id=row[1],
                    header_path=row[2],
                    chunk_type=row[3],
                    key_terms=row[4] or [],
                    text=row[5],
                    potential_questions=row[6] or [],
                    subject=row[7],
                ),
                float(row[8]),
            )
            for row in rows
        ]

    def _nearest(self, vector: str, top_k: int, subject: str | None) -> list[tuple]:
        # The whole transaction is sent as one pipeline, so a search is one round trip.
        with self._pool.connection() as conn, conn.cursor() as control, conn.cursor() as cur:
            with conn.pipeline():
                control.execute("BEGIN")
                if subject:
                    # The index would pick its rows before the subject filter and leave too few.
                    control.execute("SELECT set_config('enable_indexscan', 'off', true)")
                # HNSW returns at most ef_search rows, 40 by default; candidate lists can be longer.
                control.execute(
                    "SELECT set_config('hnsw.ef_search', %s, true)", (str(max(40, top_k)),)
                )
                cur.execute(
                    """
                    SELECT
                        id,
                        book_id,
                        header_path,
                        chunk_type,
                        key_terms,
                        text,
                        potential_questions,
                        subject,
                        1 - (embedding_vector <=> %s::vector) AS score
                    FROM document_chunks
                    WHERE embedding_model = %s
                      AND embedding_vector IS NOT NULL
                      AND (%s::text IS NULL OR subject IS NULL OR subject = ''
                           OR lower(subject) = lower(%s))
                    ORDER BY embedding_vector <=> %s::vector
                    LIMIT %s
                    """,
                    (
                        vector,
                        EMBEDDING_MODEL,
                        subject or None,
                        subject,
                        vector,
                        top_k,
                    ),
                )
                control.execute("COMMIT")
            # Read after the pipeline has synced; fetching inside it costs a second round trip.
            return cur.fetchall()
