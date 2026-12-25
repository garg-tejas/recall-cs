"""
Core QA generation logic from chunks using LLM.
"""

from __future__ import annotations

import json
import re
from typing import Dict, List, Literal, Optional, Tuple

from src.llm.client import LLMClient
from src.rag.context_window import build_book_index
from src.rag.index import ChunkRecord
from src.skills.interview_quality import assess_interview_quality
from .llm_review import review_questions_with_llm
from .prompts import build_qa_generation_prompt


QualityMode = Literal["deterministic", "llm_hybrid", "llm_only"]


def parse_llm_response(response: str) -> List[Dict]:
    """
    Questions from a reply: a {"questions": [...]} object or a bare array of objects,
    with or without a markdown fence or text around it.
    """
    decoder = json.JSONDecoder()
    for start in re.finditer(r"[\[{]", response or ""):
        try:
            data, _end = decoder.raw_decode(response, start.start())
        except json.JSONDecodeError:
            continue
        questions = data.get("questions") if isinstance(data, dict) else data
        if isinstance(questions, list) and any(isinstance(q, dict) for q in questions):
            return [q for q in questions if isinstance(q, dict)]
    return []


def generate_questions_from_chunk(
    chunk: ChunkRecord,
    llm_client: LLMClient,
    num_questions: int = 2,
    max_retries: int = 2,
    min_score: int = 70,
    quality_mode: QualityMode = "llm_hybrid",
    llm_allow_rewrite: bool = True,
    *,
    prev_chunk: Optional[ChunkRecord] = None,
    next_chunk: Optional[ChunkRecord] = None,
) -> List[Dict]:
    """
    Generate questions from a single chunk.
    
    Args:
        chunk: The chunk to generate questions from
        llm_client: Initialized LLMClient
        num_questions: Number of questions to generate
        max_retries: Number of retries if parsing fails
        min_score: Minimum quality score (0-100)
        quality_mode: Quality filter strategy:
            - deterministic: structural-only post filter
            - llm_hybrid: LLM review + placement score blend
            - llm_only: LLM review as primary gate
        llm_allow_rewrite: Whether LLM reviewer may rewrite borderline questions
    
    Returns:
        List of question dictionaries with keys: query, answer, question_type, atomic_facts, difficulty
    """
    prompt = build_qa_generation_prompt(
        chunk,
        num_questions=num_questions,
        prev_chunk=prev_chunk,
        next_chunk=next_chunk,
    )

    for attempt in range(max_retries):
        try:
            response = llm_client.generate_single(
                prompt,
                max_tokens=1024,
                temperature=0.7,
                stop=["\n\n\n", "---"],
            )

            if not response or not response.strip():
                if attempt == max_retries - 1:
                    print(f"Warning: Empty response from LLM for chunk {chunk.id}")
                continue

            questions = parse_llm_response(response)

            if questions:
                # Add source metadata to every candidate.
                candidates = []
                for q in questions:
                    q["source_chunk_id"] = chunk.id
                    q["source_header"] = chunk.header_path
                    q["source_subject"] = chunk.subject or _infer_subject(chunk)
                    placement_score = q.get("placement_interview_score")
                    if placement_score is not None:
                        try:
                            q["placement_interview_score"] = int(placement_score)
                        except (TypeError, ValueError):
                            q["placement_interview_score"] = 100
                    else:
                        q["placement_interview_score"] = 100
                    candidates.append(q)

                # Optional LLM second-pass review (keep/rewrite/reject).
                if quality_mode in {"llm_hybrid", "llm_only"}:
                    review = review_questions_with_llm(
                        questions=candidates,
                        chunk=chunk,
                        llm_client=llm_client,
                        min_score=min_score,
                        allow_rewrite=llm_allow_rewrite,
                        max_retries=max_retries,
                    )
                    if review.success:
                        candidates = review.accepted
                    elif quality_mode == "llm_only":
                        # Strict mode: if reviewer fails, fail closed.
                        return []

                kept = []
                for q in candidates:
                    # Structural sanity gate (keyword-agnostic).
                    structural_quality = assess_interview_quality(
                        q,
                        min_score=0,
                    )
                    q["structural_quality_score"] = structural_quality.score
                    if structural_quality.reasons:
                        q["structural_quality_reasons"] = structural_quality.reasons

                    llm_score: Optional[int] = q.get("llm_interview_score")

                    # Final score composition by mode.
                    if quality_mode == "llm_only":
                        effective_score = llm_score or 0
                        keep = (
                            q.get("llm_review_decision") in {"keep", "rewrite"}
                            and effective_score >= min_score
                            and structural_quality.score >= 55
                        )
                    elif quality_mode == "llm_hybrid" and llm_score is not None:
                        effective_score = round(
                            0.35 * q["placement_interview_score"]
                            + 0.65 * llm_score
                        )
                        keep = (
                            effective_score >= min_score
                            and structural_quality.score >= 55
                        )
                    else:
                        effective_score = round(
                            0.4 * q["placement_interview_score"] + 0.6 * structural_quality.score
                        )
                        keep = (
                            structural_quality.score >= max(60, min_score - 10)
                            and effective_score >= min_score
                        )

                    q["quality_score"] = effective_score
                    if keep:
                        kept.append(q)
                return kept
            else:
                if attempt == max_retries - 1:
                    response_preview = response[:200] if response else "(empty)"
                    print(f"Warning: Failed to parse questions from chunk {chunk.id}. Response preview: {response_preview}...")

        except Exception as e:
            if attempt == max_retries - 1:
                print(f"Warning: Failed to generate questions for {chunk.id}: {e}")
                return []

    return []


def _infer_subject(chunk: ChunkRecord) -> str:
    """Subject guessed from the text of a chunk that has none."""
    header_lower = chunk.header_path.lower()
    text_lower = chunk.text[:500].lower()

    # DBMS keywords
    dbms_terms = ["database", "sql", "transaction", "acid", "index", "b+ tree", "normalization", "dbms"]
    if any(term in header_lower or term in text_lower for term in dbms_terms):
        return "dbms"

    # CN keywords
    cn_terms = ["tcp", "udp", "network", "protocol", "routing", "handshake", "http", "computer network"]
    if any(term in header_lower or term in text_lower for term in cn_terms):
        return "cn"

    return "os"


def book_neighbours(
    corpus: List[ChunkRecord],
) -> Dict[str, Tuple[Optional[ChunkRecord], Optional[ChunkRecord]]]:
    """The previous and next chunk in the same book, by chunk id."""
    out = {}
    for book in build_book_index(corpus).values():
        for before, chunk, after in zip([None, *book], book, [*book[1:], None]):
            out[chunk.id] = (before, after)
    return out


def generate_questions_batch(
    chunks: List[ChunkRecord],
    llm_client: LLMClient,
    questions_per_chunk: int = 2,
    min_score: int = 70,
    quality_mode: QualityMode = "llm_hybrid",
    llm_allow_rewrite: bool = True,
    *,
    corpus: List[ChunkRecord],
) -> List[Dict]:
    """
    Generate questions from multiple chunks in batch.

    `corpus` supplies each chunk's neighbours in its book as context. `min_score` (0-100)
    applies to the composed quality score.
    """
    all_questions: List[Dict] = []
    neighbours = book_neighbours(corpus)

    for idx, chunk in enumerate(chunks):
        prev_chunk, next_chunk = neighbours.get(chunk.id, (None, None))
        print(f"    Processing chunk {idx + 1}/{len(chunks)}: {chunk.id[:20]}...")
        questions = generate_questions_from_chunk(
            chunk,
            llm_client,
            num_questions=questions_per_chunk,
            min_score=min_score,
            quality_mode=quality_mode,
            llm_allow_rewrite=llm_allow_rewrite,
            prev_chunk=prev_chunk,
            next_chunk=next_chunk,
        )
        if questions:
            print(f"      Generated {len(questions)} questions")
        else:
            print("      No questions generated")
        all_questions.extend(questions)

    return all_questions
