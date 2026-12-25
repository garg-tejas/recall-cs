"""
LLM-based review for generated interview questions.

This module adds a second pass where an LLM evaluates each generated question
for interview depth and can rewrite shallow prompts into stronger variants.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List

from src.llm.client import LLMClient
from src.llm.json_reply import extract_json_object
from src.rag.index import ChunkRecord
from src.skills.interview_quality import VALID_DIFFICULTY, VALID_QUESTION_TYPES
from .prompts import build_bulk_qa_scoring_prompt, build_qa_review_prompt


@dataclass
class LLMReviewOutcome:
    success: bool
    accepted: List[Dict[str, Any]]
    rejected: List[Dict[str, Any]]


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):  # OverflowError: Infinity
        return default


def _coerce_rewrite(original: Dict[str, Any], revised: Dict[str, Any]) -> Dict[str, Any] | None:
    query = str(revised.get("query") or "").strip()
    answer = str(revised.get("answer") or "").strip()
    question_type = str(revised.get("question_type") or "").strip().lower()
    difficulty = str(revised.get("difficulty") or "").strip().lower()
    atomic_facts = revised.get("atomic_facts")

    if not query or not answer:
        return None
    if question_type not in VALID_QUESTION_TYPES:
        return None
    if difficulty not in VALID_DIFFICULTY:
        return None
    if not isinstance(atomic_facts, list) or len(atomic_facts) < 2:
        return None

    rewritten = dict(original)
    rewritten["query"] = query
    rewritten["answer"] = answer
    rewritten["question_type"] = question_type
    rewritten["difficulty"] = difficulty
    rewritten["atomic_facts"] = [str(x).strip() for x in atomic_facts if str(x).strip()]
    rewritten["llm_rewritten"] = True
    return rewritten


def _request_results(
    llm_client: LLMClient, prompt: str, *, max_tokens: int, max_retries: int
) -> Dict[int, Dict[str, Any]] | None:
    """The reviewer's entry per question index, or None if no attempt gave a usable reply."""
    for attempt in range(1, max_retries + 1):
        raw = llm_client.generate_single(
            prompt,
            max_tokens=max_tokens,
            temperature=0.1,
            stop=["\n\n\n", "---"],
        )
        results = (extract_json_object(raw) or {}).get("results")
        if isinstance(results, list):
            return {
                _safe_int(entry.get("index"), default=-1): entry
                for entry in results
                if isinstance(entry, dict)
            }
        print(f"Warning: LLM review gave no 'results' list (attempt {attempt}/{max_retries})")
    return None


def _apply_review(
    original: Dict[str, Any], entry: Dict[str, Any], *, allow_rewrite: bool
) -> Dict[str, Any]:
    """The question with the reviewer's decision, score, reasons and any valid rewrite."""
    decision = str(entry.get("decision") or "reject").strip().lower()
    if decision not in {"keep", "rewrite", "reject"}:
        decision = "reject"
    reasons_raw = entry.get("reasons")
    reasons = (
        [str(x).strip() for x in reasons_raw if str(x).strip()]
        if isinstance(reasons_raw, list)
        else []
    )

    working = dict(original)
    if decision == "rewrite":
        revised = entry.get("revised")
        rewritten = (
            _coerce_rewrite(original, revised)
            if allow_rewrite and isinstance(revised, dict)
            else None
        )
        if rewritten is None:
            decision = "reject"
            reasons.append("rewrite payload missing, invalid or not allowed")
        else:
            working = rewritten

    working["llm_review_decision"] = decision
    working["llm_interview_score"] = max(0, min(100, _safe_int(entry.get("score"))))
    if reasons:
        working["llm_interview_reasons"] = reasons
    return working


def _payload(questions: List[Dict[str, Any]], *fields: str) -> List[Dict[str, Any]]:
    return [{"index": i, **{f: q.get(f) for f in fields}} for i, q in enumerate(questions)]


def review_questions_with_llm(
    *,
    questions: List[Dict[str, Any]],
    chunk: ChunkRecord,
    llm_client: LLMClient,
    min_score: int = 70,
    allow_rewrite: bool = True,
    max_retries: int = 2,
) -> LLMReviewOutcome:
    """
    Review generated questions and keep only interview-suitable entries.

    The LLM can keep, rewrite, or reject each question.
    """
    if not questions:
        return LLMReviewOutcome(success=True, accepted=[], rejected=[])

    prompt = build_qa_review_prompt(
        chunk=chunk,
        candidate_questions=_payload(
            questions, "query", "question_type", "difficulty", "source_header"
        ),
        min_score=min_score,
        allow_rewrite=allow_rewrite,
    )
    results = _request_results(llm_client, prompt, max_tokens=1800, max_retries=max_retries)
    if results is None:
        # Hard failure: caller can decide fallback strategy.
        return LLMReviewOutcome(success=False, accepted=[], rejected=[])

    accepted: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    for idx, original in enumerate(questions):
        entry = results.get(idx) or {"reasons": ["missing LLM review result"]}
        reviewed = _apply_review(original, entry, allow_rewrite=allow_rewrite)
        keep = (
            reviewed["llm_review_decision"] != "reject"
            and reviewed["llm_interview_score"] >= min_score
        )
        (accepted if keep else rejected).append(reviewed)
    return LLMReviewOutcome(success=True, accepted=accepted, rejected=rejected)


def score_questions_batch_with_llm(
    *,
    questions: List[Dict[str, Any]],
    llm_client: LLMClient,
    min_score: int = 70,
    allow_rewrite: bool = False,
    max_retries: int = 2,
) -> List[Dict[str, Any]]:
    """
    Bulk-score existing questions with a single sequential LLM request.

    Returns only the questions the LLM scored, so a failure is never recorded as a verdict.
    """
    prompt = build_bulk_qa_scoring_prompt(
        candidate_questions=_payload(
            questions, "query", "question_type", "difficulty", "source_subject", "source_header"
        ),
        min_score=min_score,
        allow_rewrite=allow_rewrite,
    )
    results = _request_results(llm_client, prompt, max_tokens=2200, max_retries=max_retries) or {}
    return [
        _apply_review(question, results[idx], allow_rewrite=allow_rewrite)
        for idx, question in enumerate(questions)
        if idx in results
    ]
