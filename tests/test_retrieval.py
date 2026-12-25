"""
Tests for RAG retrieval pipeline.
"""

from __future__ import annotations

import numpy as np
import pytest

from src.llm import LLMError
from src.rag import dense
from src.rag import (
    BM25Index,
    ChunkRecord,
    DenseIndex,
    HybridSearcher,
    RAGConfig,
    RetrievalResult,
    load_chunks,
)


@pytest.fixture
def sample_chunks() -> list[ChunkRecord]:
    """Create sample chunks for testing."""
    return [
        ChunkRecord(
            id="test_001",
            book_id="test_book",
            header_path="Chapter 1 > Deadlock",
            chunk_type="definition",
            key_terms=["deadlock", "circular", "wait"],
            text="A deadlock is a situation where two or more processes are blocked, each waiting for a resource held by another.",
            potential_questions=[],
        ),
        ChunkRecord(
            id="test_002",
            book_id="test_book",
            header_path="Chapter 1 > Process Scheduling",
            chunk_type="section",
            key_terms=["scheduling", "cpu", "process"],
            text="Process scheduling is the mechanism by which the operating system selects which process to run next on the CPU.",
            potential_questions=[],
        ),
        ChunkRecord(
            id="test_003",
            book_id="test_book",
            header_path="Chapter 2 > TCP Handshake",
            chunk_type="protocol",
            key_terms=["tcp", "handshake", "connection"],
            text="The TCP three-way handshake establishes a connection between client and server using SYN and ACK packets.",
            potential_questions=[],
        ),
    ]


def test_bm25_index_search(sample_chunks: list[ChunkRecord]):
    """Test BM25 index search."""
    index = BM25Index.from_chunks(sample_chunks)
    results = index.search("deadlock", top_k=2)
    
    assert len(results) > 0
    assert results[0][0].id == "test_001"
    assert results[0][1] > 0


def test_dense_index_search(sample_chunks: list[ChunkRecord]):
    """Test dense index search."""
    index = DenseIndex.from_chunks(sample_chunks)
    results = index.search("what is a deadlock", top_k=2)
    
    assert len(results) > 0
    assert results[0][1] > 0


def test_hybrid_searcher_search(sample_chunks: list[ChunkRecord]):
    """Test HybridSearcher search returns RetrievalResult."""
    searcher = HybridSearcher.from_chunks(
        sample_chunks,
        use_reranker=False,
        use_hyde=False,
    )
    results = searcher.search("deadlock", top_k=2)
    
    assert len(results) > 0
    assert isinstance(results[0], RetrievalResult)
    assert results[0].chunk.id == "test_001"
    assert results[0].score > 0
    assert results[0].source in ("hybrid", "reranked")


class _NoDense:
    def search(self, _query, top_k=5, *, subject=None):
        return []


def _chunk(id_: str, text: str, header: str = "H", subject: str = "os") -> ChunkRecord:
    return ChunkRecord(id=id_, book_id="b", header_path=header, chunk_type="section",
                       key_terms=[], text=text, subject=subject)


def _sparse_searcher(chunks, **kwargs) -> HybridSearcher:
    config = RAGConfig(top_k=2, candidate_k=5)
    return HybridSearcher(BM25Index.from_chunks(chunks), _NoDense(), config, **kwargs)


def test_only_the_last_heading_marks_a_noise_section():
    chunks = [
        _chunk("kept", "slow start doubles the window", "7 Further reading > TCP > Slow Start"),
        _chunk("noise", "slow start papers", "7 TCP > Further Reading"),
        _chunk("other", "paging and frames"),
        _chunk("more", "disk arms and tracks"),
        _chunk("last", "schemas and relations"),
    ]
    found = _sparse_searcher(chunks).search("slow start", top_k=5)
    assert [r.chunk.id for r in found] == ["kept"]


def test_subject_scope_applies_before_the_candidate_cut():
    chunks = [_chunk(f"os{i}", "lock lock lock manager") for i in range(20)]
    chunks += [_chunk("db", "a lock guards rows in long transactions", subject="dbms")]
    chunks += [_chunk(f"x{i}", "routing tables") for i in range(40)]
    found = _sparse_searcher(chunks).search("lock", subject="dbms")
    assert [r.chunk.id for r in found] == ["db"]


def test_hyde_pauses_after_a_provider_failure():
    calls = []

    class Down:
        def generate_hypothetical_answer(self, query, *, subject=None):
            calls.append(query)
            raise LLMError("down")

    chunks = [_chunk("a", "deadlock waits"), _chunk("b", "paging"), _chunk("c", "routing")]
    searcher = _sparse_searcher(chunks, hyde_generator=Down())
    for _ in range(3):
        assert searcher.search("deadlock")
    assert len(calls) == 1
    searcher._hyde_paused_until = 0.0
    searcher.search("deadlock")
    assert len(calls) == 2


def test_embedding_cache_is_rebuilt_when_text_changes():
    chunks = [_chunk("a", "one"), _chunk("b", "two")]
    dense._save_cached_embeddings(np.ones((2, 3)), chunks)
    assert dense._load_cached_embeddings(chunks) is not None
    assert dense._load_cached_embeddings([chunks[0], _chunk("b", "new")]) is None


def test_hybrid_searcher_with_config(sample_chunks: list[ChunkRecord]):
    """Test HybridSearcher with custom RAGConfig."""
    config = RAGConfig(
        use_hyde=False,
        use_reranker=False,
        use_query_rewriting=True,
        top_k=3,
        candidate_k=10,
    )
    searcher = HybridSearcher.from_chunks(sample_chunks, config=config)
    results = searcher.search("deadlock")
    
    assert len(results) <= config.top_k
    assert all(isinstance(r, RetrievalResult) for r in results)


def test_hybrid_searcher_search_raw(sample_chunks: list[ChunkRecord]):
    """Test HybridSearcher search_raw for backward compatibility."""
    searcher = HybridSearcher.from_chunks(
        sample_chunks,
        use_reranker=False,
        use_hyde=False,
    )
    results = searcher.search_raw("deadlock", top_k=2)
    
    assert len(results) > 0
    assert isinstance(results[0], tuple)
    assert len(results[0]) == 2
    assert isinstance(results[0][0], ChunkRecord)
    assert isinstance(results[0][1], float)


def test_retrieval_result():
    """Test RetrievalResult dataclass."""
    chunk = ChunkRecord(
        id="test",
        book_id="book",
        header_path="Header",
        chunk_type="section",
        key_terms=[],
        text="Test text",
    )
    result = RetrievalResult(chunk=chunk, score=0.95, source="hybrid")
    
    assert result.chunk.id == "test"
    assert result.score == 0.95
    assert result.source == "hybrid"


@pytest.mark.skipif(
    True,
    reason="chunks.jsonl integration test - enable when data is available",
)
def test_integration_with_real_data():
    """Integration test with real chunks.jsonl if available."""
    try:
        chunks = load_chunks()
    except FileNotFoundError:
        pytest.skip("chunks.jsonl not found")
    
    if len(chunks) == 0:
        pytest.skip("No chunks loaded")
    
    searcher = HybridSearcher.from_chunks(
        chunks[:100],
        use_reranker=False,
        use_hyde=False,
    )
    results = searcher.search("what is a deadlock", top_k=5)
    
    assert len(results) > 0
    assert all(isinstance(r, RetrievalResult) for r in results)
    assert all(r.score > 0 for r in results)


def test_subject_scopes_hybrid_search():
    def chunk(cid: str, subject: str) -> ChunkRecord:
        return ChunkRecord(
            id=cid,
            book_id="b",
            header_path=f"{subject} > Locks",
            chunk_type="section",
            key_terms=["lock"],
            text="A lock serialises access to shared state between concurrent actors.",
            subject=subject,
        )

    config = RAGConfig(
        use_pgvector=False, use_reranker=False, use_hyde=False, use_query_rewriting=False
    )
    searcher = HybridSearcher.from_chunks([chunk("os_1", "os"), chunk("db_1", "dbms")], config=config)

    assert {r.chunk.id for r in searcher.search("lock", 5)} == {"os_1", "db_1"}
    assert {r.chunk.id for r in searcher.search("lock", 5, subject="os")} == {"os_1"}


def test_short_domain_terms_are_indexed():
    from src.rag.utils import iter_tokens

    assert list(iter_tokens("The OS uses an IP and DB if it can")) == ["os", "uses", "ip", "db", "can"]
