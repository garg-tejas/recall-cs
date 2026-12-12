"""
Answer generator: builds context, calls LLM, returns answer text.
Citations are populated separately by citation extraction (see citations.py).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator, List, Optional

from .citations import Citation, extract_citations
from .config import GenerationConfig
from .context_builder import build_context
from .prompts import ANSWER_PROMPT
from src.llm.client import LLMClient
from src.rag.retriever import RetrievalResult


@dataclass
class GeneratedAnswer:
    answer: str
    citations: List[Citation]
    confidence: float = 0.0


class AnswerGenerator:
    """Generates answers using an LLM client."""

    def __init__(self, client: LLMClient):
        self.client = client

    def generate(
        self,
        query: str,
        results: List[RetrievalResult],
        config: Optional[GenerationConfig] = None,
    ) -> GeneratedAnswer:
        """Build context from results, call LLM, return answer. Raises LLMError on failure."""
        config = config or GenerationConfig()
        context = build_context(results, max_tokens=config.context_max_tokens)
        prompt = ANSWER_PROMPT.format(context=context, query=query)
        answer_str = self.client.complete(
            prompt,
            max_tokens=config.max_tokens,
            temperature=config.temperature,
        )
        citations = extract_citations(answer_str, results)
        return GeneratedAnswer(
            answer=answer_str,
            citations=citations,
            confidence=0.0,
        )

    def generate_stream(
        self,
        query: str,
        results: List[RetrievalResult],
        config: Optional[GenerationConfig] = None,
    ) -> Iterator[str]:
        """Yield token chunks from the LLM. Caller accumulates and runs extract_citations when done."""
        config = config or GenerationConfig()
        context = build_context(results, max_tokens=config.context_max_tokens)
        prompt = ANSWER_PROMPT.format(context=context, query=query)
        for chunk in self.client.stream(
            prompt,
            max_tokens=config.max_tokens,
            temperature=config.temperature,
        ):
            if chunk:
                yield chunk
