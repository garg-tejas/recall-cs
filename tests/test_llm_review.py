from __future__ import annotations

import json
import sys

import pytest

from eval.dataset import build_questions
from eval.generation import score_questions
from eval.generation.batch_generate import OUTPUT_DIR
from eval.generation.generate_qa import (
    book_neighbours,
    generate_questions_from_chunk,
    parse_llm_response,
)
from eval.generation.llm_review import review_questions_with_llm
from src.rag.index import ChunkRecord


class FakeLLMClient:
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)

    def generate_single(self, *_args, **_kwargs) -> str:
        if not self._responses:
            return ""
        return self._responses.pop(0)


def _chunk() -> ChunkRecord:
    return ChunkRecord(
        id="chunk_1",
        book_id="Computer Networks",
        header_path="Chapter 1 > Packet Switching",
        chunk_type="protocol",
        key_terms=["packet switching", "latency", "throughput"],
        text=(
            "Packet switching shares links among flows and improves utilization. "
            "It introduces queueing delays under congestion but avoids dedicated "
            "idle circuits for bursty traffic."
        ),
        subject="cn",
    )


def test_llm_review_rewrite_accepts_revised_question() -> None:
    client = FakeLLMClient(
        [
            """{
              "results": [
                {
                  "index": 0,
                  "decision": "rewrite",
                  "score": 84,
                  "reasons": ["original was too shallow"],
                  "revised": {
                    "query": "Why does packet switching usually provide better link utilization than circuit switching for bursty traffic?",
                    "answer": "Packet switching multiplexes many bursty flows on shared links, so capacity is not reserved for idle senders. Circuit switching reserves bandwidth even during silence, which can waste capacity. Under bursty workloads, statistical sharing tends to increase utilization while trading off queueing delay.",
                    "question_type": "comparative",
                    "atomic_facts": [
                      "circuit switching reserves idle bandwidth",
                      "packet switching statistically multiplexes flows",
                      "higher utilization comes with delay trade-offs"
                    ],
                    "difficulty": "medium"
                  }
                }
              ]
            }"""
        ]
    )
    question = {
        "query": "What is packet switching?",
        "answer": "It is a method of sending data in packets.",
        "question_type": "definition",
        "difficulty": "easy",
        "atomic_facts": ["data is split into packets", "packets are forwarded hop-by-hop"],
    }

    outcome = review_questions_with_llm(
        questions=[question],
        chunk=_chunk(),
        llm_client=client,  # type: ignore[arg-type]
        min_score=70,
        allow_rewrite=True,
    )

    assert outcome.success is True
    assert len(outcome.accepted) == 1
    rewritten = outcome.accepted[0]
    assert rewritten.get("llm_rewritten") is True
    assert rewritten["question_type"] == "comparative"
    assert rewritten["llm_review_decision"] == "rewrite"


def test_llm_review_rejects_low_score_even_if_keep() -> None:
    client = FakeLLMClient(
        [
            """{
              "results": [
                {
                  "index": 0,
                  "decision": "keep",
                  "score": 62,
                  "reasons": ["too basic for interview depth"]
                }
              ]
            }"""
        ]
    )
    question = {
        "query": "What is the Internet?",
        "answer": "The Internet is a network of networks.",
        "question_type": "definition",
        "difficulty": "easy",
        "atomic_facts": ["global network", "interconnected systems"],
    }

    outcome = review_questions_with_llm(
        questions=[question],
        chunk=_chunk(),
        llm_client=client,  # type: ignore[arg-type]
        min_score=70,
    )

    assert outcome.success is True
    assert len(outcome.accepted) == 0
    assert len(outcome.rejected) == 1


def test_generate_questions_from_chunk_llm_only_uses_second_pass() -> None:
    generation_json = """{
      "questions": [
        {
          "query": "What is packet switching?",
          "answer": "Packet switching sends data as packets.",
          "question_type": "definition",
          "atomic_facts": ["data split in packets", "packets forwarded independently"],
          "difficulty": "easy",
          "placement_interview_score": 96
        }
      ]
    }"""
    review_json = """{
      "results": [
        {
          "index": 0,
          "decision": "rewrite",
          "score": 86,
          "reasons": ["requires deeper framing"],
          "revised": {
            "query": "How does packet switching trade throughput efficiency against queueing delay during congestion?",
            "answer": "Packet switching keeps links busy by multiplexing many flows rather than reserving dedicated circuits. During congestion, queues build and delay can increase even as utilization stays high. This is a core efficiency versus latency trade-off in packet networks.",
            "question_type": "procedural",
            "atomic_facts": [
              "statistical multiplexing increases utilization",
              "congestion increases queueing delay",
              "design involves efficiency-latency trade-off"
            ],
            "difficulty": "medium"
          }
        }
      ]
    }"""

    client = FakeLLMClient([generation_json, review_json])
    result = generate_questions_from_chunk(
        _chunk(),
        client,  # type: ignore[arg-type]
        num_questions=1,
        min_score=70,
        quality_mode="llm_only",
    )

    assert len(result) == 1
    assert result[0]["llm_review_decision"] == "rewrite"
    assert result[0]["quality_score"] >= 70
    assert result[0]["query"].lower().startswith("how does packet switching")



@pytest.mark.parametrize(
    "reply",
    [
        '[{"query": "a [b]?"}, {"query": "c"}]',
        '```json\n[{"query": "a [b]?"}, {"query": "c"}]\n```',
        'Here you go: {"questions": [{"query": "a [b]?"}, {"query": "c"}]} Done.',
        '```\n{"questions": [{"query": "a [b]?"}, {"query": "c"}]}\n```',
    ],
)
def test_parse_llm_response_reads_objects_and_bare_arrays(reply) -> None:
    assert [q["query"] for q in parse_llm_response(reply)] == ["a [b]?", "c"]


@pytest.mark.parametrize("reply", ["", "no json", "[]", '{"a": 1}', '{"questions": []}'])
def test_parse_llm_response_without_questions(reply) -> None:
    assert parse_llm_response(reply) == []


def test_neighbours_come_from_the_same_book() -> None:
    corpus = [
        ChunkRecord(id=i, book_id=b, header_path="h", chunk_type="section", key_terms=[], text="t")
        for i, b in (("a1", "a"), ("a2", "a"), ("b1", "b"))
    ]
    found = {
        key: tuple(c.id if c else None for c in pair)
        for key, pair in book_neighbours(corpus).items()
    }
    assert found == {"a1": (None, "a2"), "a2": ("a1", None), "b1": (None, None)}


def test_generated_questions_are_saved_inside_the_repository() -> None:
    assert (OUTPUT_DIR.parent / "batch_generate.py").exists()


def _score(monkeypatch, tmp_path, rows: list[dict], responses: list[str]) -> list[str]:
    """Run the scoring CLI on `rows`; return the accepted queries."""
    source = tmp_path / "q.jsonl"
    source.write_text("".join(json.dumps(r) + "\n" for r in rows))
    client = FakeLLMClient(responses)
    client.model_name, client.base_url = "fake", "fake"
    monkeypatch.setattr(score_questions, "create_client", lambda **_: client)
    monkeypatch.setattr(sys, "argv", ["score", str(source), "--batch-size", "1"])
    score_questions.main()
    return [r["query"] for r in score_questions._load_jsonl(tmp_path / "q.scored.jsonl")]


def test_scoring_retries_failed_batches_and_never_reuses_another_questions_score(
    monkeypatch, tmp_path
) -> None:
    def row(name: str) -> dict:
        return {
            "query": f"Why does {name} improve link utilization under bursty traffic?",
            "answer": f"Because {name} shares capacity among flows instead of reserving it for idle senders.",
            "question_type": "comparative",
            "difficulty": "medium",
            "atomic_facts": ["capacity is shared", "idle senders reserve nothing"],
        }

    keep = '{"results": [{"index": 0, "decision": "keep", "score": 96}]}'
    a, b, c = row("a"), row("b"), row("c")

    # b gets no usable reply on either attempt.
    assert _score(monkeypatch, tmp_path, [a, b], [keep, "oops", ""]) == [a["query"]]
    # A rerun asks for b only.
    assert _score(monkeypatch, tmp_path, [a, b], [keep]) == [a["query"], b["query"]]
    # A regenerated file with another question in first place asks for that question.
    assert _score(monkeypatch, tmp_path, [c, a, b], [""]) == [a["query"], b["query"]]


def test_import_keeps_the_source_chunk_as_the_label(monkeypatch, tmp_path) -> None:
    dataset = tmp_path / "questions.jsonl"
    monkeypatch.setattr(build_questions, "QUESTIONS_PATH", dataset)
    monkeypatch.setattr(build_questions, "load_questions", lambda: [])
    source = tmp_path / "generated.jsonl"
    source.write_text(json.dumps({"query": "q", "source_chunk_id": "c1", "source_subject": "cn"}))

    build_questions.import_from_llm(source)

    [saved] = score_questions._load_jsonl(dataset)
    assert saved["supporting_chunk_ids"] == ["c1"] and saved["subject"] == "cn"
