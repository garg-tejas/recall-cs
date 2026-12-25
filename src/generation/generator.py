"""
Answer generator: builds context, calls LLM, returns answer text.
Citations are populated separately by citation extraction (see citations.py).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator, List

from .citations import Citation, extract_citations
from .context_builder import build_context
from .prompts import ANSWER_PROMPT
from src.llm.client import LLMClient
from src.rag.retriever import RetrievalResult

MAX_TOKENS = 1024
TEMPERATURE = 0.3
CONTEXT_MAX_TOKENS = 2000


@dataclass
class GeneratedAnswer:
    answer: str
    citations: List[Citation]


class AnswerGenerator:
    """Generates answers using an LLM client."""

    def __init__(self, client: LLMClient):
        self.client = client

    def generate(
        self,
        query: str,
        results: List[RetrievalResult],
    ) -> GeneratedAnswer:
        """Build context from results, call LLM, return answer. Raises LLMError on failure."""
        context = build_context(results, max_tokens=CONTEXT_MAX_TOKENS)
        prompt = ANSWER_PROMPT.format(context=context, query=query)
        answer_str = self.client.complete(
            prompt,
            max_tokens=MAX_TOKENS,
            temperature=TEMPERATURE,
        )
        citations = extract_citations(answer_str, results)
        return GeneratedAnswer(
            answer=answer_str,
            citations=citations,
        )

    def generate_stream(
        self,
        query: str,
        results: List[RetrievalResult],
    ) -> Iterator[str]:
        """Yield token chunks from the LLM. Caller accumulates and runs extract_citations when done."""
        context = build_context(results, max_tokens=CONTEXT_MAX_TOKENS)
        prompt = ANSWER_PROMPT.format(context=context, query=query)
        for chunk in self.client.stream(
            prompt,
            max_tokens=MAX_TOKENS,
            temperature=TEMPERATURE,
        ):
            if chunk:
                yield chunk
