"""
Tests for orchestrator: query analyzer, RAG agent (single-hop), conversation memory.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.generation import AnswerGenerator, Citation, GeneratedAnswer
from src.rag import ChunkRecord, RetrievalResult

from src.orchestrator import (
    AgentResponse,
    AnswerEvaluator,
    ConversationMemory,
    QueryAnalyzer,
    RAGAgent,
)


# --- Query analyzer ---


def test_query_analyzer_greeting_no_retrieval():
    analyzer = QueryAnalyzer()
    for q in ("hi", "hello!", "thanks", "bye"):
        r = analyzer.analyze(q)
        assert r.requires_retrieval is False
        assert r.complexity == "simple"


def test_query_analyzer_multi_part_decomposes():
    analyzer = QueryAnalyzer()
    r = analyzer.analyze("What is deadlock and how to prevent it?")
    assert r.complexity == "multi-part"
    assert len(r.sub_queries) >= 2


def test_query_analyzer_empty_query():
    analyzer = QueryAnalyzer()
    assert analyzer.analyze("").requires_retrieval is False
    assert analyzer.analyze("   ").requires_retrieval is False


# --- Conversation memory ---


def test_memory_add_turn_get_history():
    mem = ConversationMemory(max_turns=5)
    assert mem.get_history() == []
    mem.add_turn("What is deadlock?", "Deadlock is when processes wait for each other.")
    mem.add_turn("How to prevent it?", "Use ordering or timeouts.")
    hist = mem.get_history(last_n=2)
    assert len(hist) == 2
    assert hist[0]["query"] == "What is deadlock?"
    assert hist[0]["answer"] == "Deadlock is when processes wait for each other."
    assert hist[1]["query"] == "How to prevent it?"


def test_memory_clear():
    mem = ConversationMemory(max_turns=5)
    mem.add_turn("Q", "A")
    mem.clear()
    assert mem.get_history() == []


def test_memory_max_turns_trimmed():
    mem = ConversationMemory(max_turns=2)
    mem.add_turn("Q1", "A1")
    mem.add_turn("Q2", "A2")
    mem.add_turn("Q3", "A3")
    hist = mem.get_history(last_n=10)
    assert len(hist) == 2
    assert hist[0]["query"] == "Q2"
    assert hist[1]["query"] == "Q3"


# --- Answer evaluator ---


def test_evaluator_short_answer_incomplete():
    ev = AnswerEvaluator()
    r = ev.evaluate("q", "Short.", "context")
    assert r.is_complete is False
    assert r.missing_aspects == ["answer_too_short", "no_citations"]


CONTEXT = (
    "[1] OS > Deadlock: Processes wait forever for resources held by one another.\n\n"
    "[2] CN > TCP: The handshake exchanges segments before data transfer."
)


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("Processes wait forever for resources [1]. The handshake exchanges segments [2].", []),
        ("Processes wait forever for resources [1][1]. The handshake exchanges segments [2]", []),
        ("Bananas contain potassium vitamins sugar [1].", ["ungrounded_citation"]),
    ],
)
def test_evaluator_grounds_the_claim_before_each_citation(answer, expected):
    assert AnswerEvaluator().evaluate("q", answer, CONTEXT).missing_aspects == expected


# --- RAG agent (single-hop with mocks) ---


def _make_chunk(cid: str, text: str = "Sample text.") -> ChunkRecord:
    return ChunkRecord(
        id=cid,
        book_id="book",
        header_path="Chapter 1",
        chunk_type="section",
        key_terms=[],
        text=text,
    )


@pytest.fixture
def mock_retriever():
    chunk = _make_chunk("chunk_1", "Deadlock is when two processes wait for each other.")
    results = [RetrievalResult(chunk=chunk, score=0.9, source="hybrid")]

    ret = MagicMock()
    ret.search = MagicMock(return_value=results)
    return ret


@pytest.fixture
def mock_generator():
    gen = MagicMock(spec=AnswerGenerator)
    gen.generate = MagicMock(
        return_value=GeneratedAnswer(
            answer="A deadlock occurs when two or more processes block each other [1].",
            citations=[Citation(index=1, chunk_id="chunk_1", snippet="Deadlock is when...")],
        )
    )
    return gen


def test_agent_single_hop_returns_answer_and_citations(mock_retriever, mock_generator):
    agent = RAGAgent(retriever=mock_retriever, generator=mock_generator)
    resp = agent.answer("What is deadlock?")
    assert isinstance(resp, AgentResponse)
    assert resp.answer
    assert isinstance(resp.citations, list)
    assert isinstance(resp.sources_used, list)
    assert "chunk_1" in resp.sources_used
    mock_retriever.search.assert_called_once()
    mock_generator.generate.assert_called_once()


def test_agent_greeting_returns_fallback_no_retrieval(mock_retriever, mock_generator):
    agent = RAGAgent(retriever=mock_retriever, generator=mock_generator)
    resp = agent.answer("hello")
    assert "technical questions" in resp.answer.lower()
    assert resp.citations == []
    assert resp.sources_used == []
    mock_retriever.search.assert_not_called()
    mock_generator.generate.assert_not_called()


def test_agent_no_results_returns_message(mock_generator):
    empty_ret = MagicMock()
    empty_ret.search = MagicMock(return_value=[])
    agent = RAGAgent(retriever=empty_ret, generator=mock_generator)
    resp = agent.answer("obscure query xyz")
    assert "relevant passages" in resp.answer.lower() or "rephrasing" in resp.answer.lower()
    assert resp.citations == []
    assert resp.sources_used == []
    mock_generator.generate.assert_not_called()


def test_decompose_keeps_compound_subjects_whole():
    from src.orchestrator.query_analyzer import _decompose

    assert _decompose("Difference between TCP and UDP") == ["Difference between TCP and UDP"]
    assert _decompose("Compare paging and segmentation") == ["Compare paging and segmentation"]
    assert _decompose("What is deadlock and how to prevent it?") == [
        "What is deadlock",
        "how to prevent it",
    ]


def test_follow_up_with_chat_style_history_does_not_crash(monkeypatch):
    from src.orchestrator import query_analyzer

    seen = {}

    class Stub:
        def generate_single(self, prompt, **_):
            seen["prompt"] = prompt
            return "What is the cause of deadlock in operating systems?"

    monkeypatch.setattr(query_analyzer, "create_client", lambda: Stub())
    history = [
        {"role": "user", "content": "What is deadlock?"},
        {"role": "assistant", "content": "A state where processes wait forever."},
    ]

    result = QueryAnalyzer().analyze("What causes it?", history=history)

    assert "User: What is deadlock?" in seen["prompt"]
    assert result.reformulated_query.startswith("What is the cause")


@pytest.mark.parametrize(
    ("query", "expected"),
    [("And for UDP?", True), ("why?", True), ("What is a semaphore?", False), ("deadlock", False)],
)
def test_short_continuations_are_follow_ups(query, expected):
    from src.orchestrator.query_analyzer import _is_follow_up

    assert _is_follow_up(query, HISTORY) is expected
    assert _is_follow_up(query, []) is False


HISTORY = [
    {"role": "user", "content": "What is paging?"},
    {"role": "assistant", "content": "Paging maps virtual pages to frames."},
]


@pytest.mark.parametrize("rewrite", ["How does paging work?", ""])
def test_follow_up_reaches_the_generator_with_its_context(
    monkeypatch, mock_retriever, mock_generator, rewrite
):
    """The generator has no history, so the question it gets must stand alone, even if rewriting fails."""
    from src.orchestrator import query_analyzer

    client = MagicMock()
    client.generate_single.return_value = rewrite
    monkeypatch.setattr(query_analyzer, "create_client", lambda: client)

    RAGAgent(mock_retriever, mock_generator).answer("How does it work?", HISTORY)

    question = mock_generator.generate.call_args.args[0]
    assert "paging" in question.lower()
    assert mock_retriever.search.call_args.args[0] == question
