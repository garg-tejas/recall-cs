"""Cleaning and chunking the textbooks, and loading seed files."""

from __future__ import annotations

import sys

import pytest

from scripts import seed_cards
from scripts.build_chunks import infer_subject
from scripts.chunking.metadata_extractor import extract_potential_questions
from scripts.chunking.structural_chunker import chunk_mmd_file, is_qa_excluded
from scripts.preprocess.clean_mmd import dedup_repeated_sentences


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("## 2.1 Paging", "## 2.1 Paging"),
        ("Speedup is 3.5 times faster than before", "Speedup is 3.5 times faster than before"),
        ("One. One. Two is unfinished", "One. Two is unfinished"),
        ("", ""),
    ],
)
def test_sentence_dedupe_only_drops_repeats(line, expected) -> None:
    assert dedup_repeated_sentences(line) == expected


@pytest.mark.parametrize(
    ("heading", "kind", "excluded"),
    [
        ("10.3 Tree-Structured Indexing", "section", False),
        ("6.2 The Critical-Section Problem", "section", False),
        ("Memory References", "section", False),
        ("References", "references", True),
        ("Selected Bibliography", "bibliography", True),
        ("Bibliographical Notes", "bibliography", True),
        ("Appendix B: Windows", "appendix", True),
        ("Review Questions", "exercise", True),
        ("Homework Problems and Questions", "exercise", True),
        ("5.12 Exercises", "exercise", True),
        ("Acknowledgments", "section", True),
        ("Index", "section", True),
    ],
)
def test_only_back_matter_is_excluded(tmp_path, heading, kind, excluded) -> None:
    book = tmp_path / "book.mmd"
    book.write_text(f"## {heading}\nBody text.\n### Detail\nMore text.\n")
    parent, child = chunk_mmd_file(book)
    assert (parent.chunk_type, is_qa_excluded(parent)) == (kind, excluded)
    assert is_qa_excluded(child) is excluded


def test_question_concept_drops_the_whole_prefix() -> None:
    [question] = extract_potential_questions("Ch 6 > What is the critical section", "section", "")
    assert question == "Explain how critical section behaves in practice."


def test_an_unknown_book_is_an_error() -> None:
    assert infer_subject("Modern Operating Systems 4e") == "os"
    with pytest.raises(SystemExit, match="Compilers"):
        infer_subject("Compilers")


def test_seeding_stops_on_a_missing_or_malformed_file(monkeypatch, tmp_path) -> None:
    source = tmp_path / "q.jsonl"
    monkeypatch.setattr(sys, "argv", ["seed", "--input", str(source), "--apply"])
    with pytest.raises(SystemExit, match="not found"):
        seed_cards.main()
    source.write_text('// header\n{"query": "ok"}\n{"query": \n')
    with pytest.raises(SystemExit, match="q.jsonl:3"):
        seed_cards.main()
