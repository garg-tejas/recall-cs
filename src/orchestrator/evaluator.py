"""
Heuristic answer evaluator: completeness and grounding.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List


@dataclass
class EvalResult:
    """Result of answer evaluation."""

    is_complete: bool
    missing_aspects: List[str]


_MIN_ANSWER_LEN = 30
_CITATION_PATTERN = re.compile(r"\[\d+\]")


class AnswerEvaluator:
    """Heuristic evaluator: answer length, citation presence, context use."""

    def evaluate(self, query: str, answer: str, context: str) -> EvalResult:
        """
        Heuristic check: answer long enough, has citations, context not empty,
        citation indices valid, and cited claims grounded in source text.
        missing_aspects lists what failed.
        """
        missing: List[str] = []
        if len(answer.strip()) < _MIN_ANSWER_LEN:
            missing.append("answer_too_short")
        if not _CITATION_PATTERN.search(answer):
            missing.append("no_citations")
        if not (context or "").strip():
            missing.append("empty_context")

        answer_citations = {int(n) for n in re.findall(r"\[(\d+)\]", answer)}
        # Citation number -> its passage in the context.
        context_by_idx: dict[int, str] = {}
        for passage in re.split(r"(?=^\[\d+\])", context or "", flags=re.MULTILINE):
            marker = re.match(r"\[(\d+)\]", passage)
            if marker:
                context_by_idx[int(marker.group(1))] = passage.lower()

        if answer_citations - context_by_idx.keys():
            missing.append("invalid_citation")

        # The claim before each valid citation must share some words with its passage.
        ungrounded_count = 0
        for cite_idx in answer_citations & context_by_idx.keys():
            # Find text near this citation in the answer
            cite_pattern = re.escape(f"[{cite_idx}]")
            for m in re.finditer(cite_pattern, answer):
                # The claim is the text before the citation, back to the previous one;
                # "[1][2]" cites the same claim twice.
                before = re.sub(r"(\s*\[\d+\])+\s*$", "", answer[: m.start()])
                nearby_text = re.split(r"\[\d+\]", before)[-1][-150:].lower()
                # Extract content words (>3 chars)
                nearby_words = set(re.findall(r"[a-z]{4,}", nearby_text))
                if not nearby_words:
                    continue
                source_text = context_by_idx[cite_idx]
                overlap = sum(1 for w in nearby_words if w in source_text)
                overlap_ratio = overlap / len(nearby_words)
                if overlap_ratio < 0.15:
                    ungrounded_count += 1
                break  # Only check first occurrence of each citation

        if ungrounded_count > 0:
            missing.append("ungrounded_citation")

        return EvalResult(is_complete=not missing, missing_aspects=missing)
