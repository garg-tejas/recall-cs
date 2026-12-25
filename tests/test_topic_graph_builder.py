from __future__ import annotations

import json
import sys

import pytest

from scripts import build_topic_dependency_graph as builder
from scripts.build_topic_dependency_graph import (
    PrereqEdge,
    _break_cycles,
    _filter_edges,
)
from src.rag import ChunkRecord


def _edge(
    topic: str,
    prerequisite: str,
    confidence: float,
    *,
    subject: str = "os",
) -> PrereqEdge:
    return PrereqEdge(
        subject=subject,
        topic_key=topic,
        prerequisite_key=prerequisite,
        confidence=confidence,
        rationale="test",
    )


def test_filter_edges_drops_unknown_and_low_confidence() -> None:
    edges = [
        _edge("os:deadlock", "os:process", 0.90),
        _edge("os:deadlock", "os:unknown", 0.90),
        _edge("os:sync", "os:process", 0.40),
    ]
    filtered = _filter_edges(
        edges=edges,
        allowed_topic_keys={"os:deadlock", "os:sync", "os:process"},
        min_confidence=0.70,
    )
    assert len(filtered) == 1
    assert filtered[0].topic_key == "os:deadlock"
    assert filtered[0].prerequisite_key == "os:process"


def test_break_cycles_removes_lowest_confidence_in_cycle() -> None:
    # Edges represent prereq -> topic direction as (topic, prerequisite)
    # A cycle:
    # process -> threads -> sync -> process
    edges = [
        _edge("os:threads", "os:process", 0.95),
        _edge("os:sync", "os:threads", 0.88),
        _edge("os:process", "os:sync", 0.35),
    ]

    acyclic, dropped = _break_cycles(edges)
    assert len(dropped) == 1
    assert dropped[0]["topic_key"] == "os:process"
    assert dropped[0]["prerequisite_key"] == "os:sync"
    assert len(acyclic) == 2


def test_break_cycles_keeps_acyclic_graph_intact() -> None:
    edges = [
        _edge("os:threads", "os:process", 0.95),
        _edge("os:sync", "os:threads", 0.88),
    ]
    acyclic, dropped = _break_cycles(edges)
    assert len(dropped) == 0
    assert len(acyclic) == 2


def _chunk(i: int, book: str, heading: str, subject: str = "os") -> ChunkRecord:
    return ChunkRecord(id=str(i), book_id=book, header_path=f"Ch > {heading}", chunk_type="section",
                       key_terms=[], text="t", subject=subject)


def test_prompt_context_samples_every_book() -> None:
    chunks = [_chunk(i, "a", f"First topic {i}") for i in range(300)]
    chunks += [_chunk(i, "b", f"Second topic {i}") for i in range(300, 400)]
    chunks.append(_chunk(400, "b", "2."))

    context = builder._build_subject_context(chunks)
    seeds = builder._extract_candidate_topics(chunks, subject="os", max_topics=20)

    assert "Second topic" in context and "- 2." not in context
    assert len(context.splitlines()) == 120
    assert len(seeds) == 20 and any("second" in t.topic_key for t in seeds)


def _run(monkeypatch, tmp_path, replies: list[str], *args: str) -> None:
    class Client:
        def generate_single(self, *_args, **_kwargs):
            return replies.pop(0)

    monkeypatch.setattr(builder, "create_client", lambda **_: Client())
    monkeypatch.setattr(builder, "load_chunks",
                        lambda path: [_chunk(1, "a", "Paging"), _chunk(2, "a", "TCP", "cn")])
    monkeypatch.setattr(sys, "argv", ["build", "--output-dir", str(tmp_path), *args])
    builder.main()


TOPICS = '{"topics": [{"topic_key": "a"}, {"topic_key": "b"}], "edges": []}'
EDGES = '{"validated_edges": [{"topic_key": "a", "prerequisite_key": "b", "confidence": 0.9}]}'


def test_a_single_subject_run_keeps_the_other_subjects(monkeypatch, tmp_path) -> None:
    _run(monkeypatch, tmp_path, [TOPICS, EDGES, TOPICS, EDGES])
    _run(monkeypatch, tmp_path, [TOPICS, '{"validated_edges": []}'], "--subject", "os")

    graph = json.loads((tmp_path / "topic_graph.validated.json").read_text())
    assert [(s["subject"], len(s["validated_edges"])) for s in graph["subjects"]] == [
        ("cn", 1), ("os", 0),
    ]


def test_an_unusable_validation_reply_leaves_the_graph_alone(monkeypatch, tmp_path) -> None:
    _run(monkeypatch, tmp_path, [TOPICS, EDGES, TOPICS, EDGES])
    before = (tmp_path / "topic_graph.validated.json").read_text()
    with pytest.raises(RuntimeError, match="validated_edges"):
        _run(monkeypatch, tmp_path, [TOPICS, "Sorry, no."], "--subject", "os")
    assert (tmp_path / "topic_graph.validated.json").read_text() == before
