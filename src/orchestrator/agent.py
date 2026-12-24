"""
RAG agent: query analysis, retrieval, and answer generation (single-hop and multi-hop).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

from src.generation import AnswerGenerator, Citation
from src.generation.context_builder import build_context
from src.rag.config import RAGConfig
from src.rag.retriever import Retriever, RetrievalResult

from .evaluator import AnswerEvaluator
from .memory import ConversationMemory
from .query_analyzer import QueryAnalyzer


@dataclass
class AgentResponse:
    """Response from the RAG agent."""

    answer: str
    citations: List[Citation]
    sources_used: List[str]


@dataclass
class Retrieval:
    """What to generate from: the standalone question and its passages, or a fallback reply."""

    question: str
    results: List[RetrievalResult]
    fallback: Optional[AgentResponse] = None


def _merge_results(
    result_lists: List[List[RetrievalResult]],
    max_results: int,
) -> List[RetrievalResult]:
    """Dedupe by chunk.id (keep highest score), then take top max_results."""
    by_id: dict[str, RetrievalResult] = {}
    for results in result_lists:
        for r in results:
            cid = r.chunk.id
            if cid not in by_id or r.score > by_id[cid].score:
                by_id[cid] = r
    merged = sorted(by_id.values(), key=lambda x: -x.score)
    return merged[:max_results]


NOT_TECHNICAL = (
    "I can only answer technical questions from the textbook. "
    "Ask about OS, DBMS, or computer networks."
)
NO_PASSAGES = "No relevant passages were found. Try rephrasing your question."


def _fallback(message: str) -> AgentResponse:
    return AgentResponse(answer=message, citations=[], sources_used=[])


class RAGAgent:
    """RAG agent: single-hop or multi-hop retrieval, then generate answer."""

    def __init__(
        self,
        retriever: Retriever,
        generator: AnswerGenerator,
        query_analyzer: Optional[QueryAnalyzer] = None,
        rag_config: Optional[RAGConfig] = None,
        evaluator: Optional[AnswerEvaluator] = None,
        memory: Optional[ConversationMemory] = None,
        max_iterations: int = 2,
    ):
        self.retriever = retriever
        self.generator = generator
        self.query_analyzer = query_analyzer or QueryAnalyzer()
        self.rag_config = rag_config or RAGConfig()
        self.evaluator = evaluator
        self.memory = memory
        self.max_iterations = max(1, max_iterations)

    def retrieve(
        self,
        query: str,
        history: Optional[List[dict]] = None,
        *,
        subject: Optional[str] = None,
    ) -> Retrieval:
        """Resolve follow-ups against the history, then retrieve. No answer is generated."""
        if history is None and self.memory is not None:
            history = self.memory.get_history()
        analysis = self.query_analyzer.analyze(query, history)
        question = analysis.reformulated_query or query
        if not analysis.requires_retrieval:
            return Retrieval(question, [], _fallback(NOT_TECHNICAL))
        top_k = self.rag_config.top_k
        search_kwargs: dict = {"subject": subject} if subject else {}
        if analysis.complexity == "multi-part" and len(analysis.sub_queries) >= 2:
            k_per = max(2, top_k // len(analysis.sub_queries))
            result_lists = [
                self.retriever.search(sq, k_per, **search_kwargs) for sq in analysis.sub_queries
            ]
            results = _merge_results(result_lists, top_k)
        else:
            results = self.retriever.search(question, top_k, **search_kwargs)
        if not results:
            return Retrieval(question, [], _fallback(NO_PASSAGES))
        return Retrieval(question, results)

    def answer(
        self,
        query: str,
        history: Optional[List[dict]] = None,
        *,
        subject: Optional[str] = None,
    ) -> AgentResponse:
        """Retrieve (single or multi-hop), then generate from the standalone question."""
        retrieval = self.retrieve(query, history, subject=subject)
        resp = retrieval.fallback or self._generate(retrieval, subject)
        if self.memory is not None:
            self.memory.add_turn(query, resp.answer, resp.sources_used)
        return resp

    def _generate(self, retrieval: Retrieval, subject: Optional[str]) -> AgentResponse:
        question, results = retrieval.question, retrieval.results
        top_k = self.rag_config.top_k
        search_kwargs: dict = {"subject": subject} if subject else {}
        resp: Optional[AgentResponse] = None
        for iteration in range(self.max_iterations):
            gen = self.generator.generate(question, results)
            resp = AgentResponse(
                answer=gen.answer,
                citations=gen.citations,
                sources_used=[r.chunk.id for r in results],
            )
            if self.evaluator is None:
                return resp
            context = build_context(results, max_tokens=2000)
            eval_result = self.evaluator.evaluate(question, gen.answer, context)
            if eval_result.is_complete or iteration == self.max_iterations - 1:
                return resp
            top_k = min(top_k + 5, self.rag_config.candidate_k)
            results = self.retriever.search(question, top_k, **search_kwargs)
            if not results:
                return resp
        assert resp is not None  # loop always executes at least once
        return resp
