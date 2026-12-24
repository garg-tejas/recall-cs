"""
Compare retrieval configurations on the silver benchmark and record the result.

Labels are silver: the one chunk each LLM-written question came from, checked by nobody
(limits in eval/dataset/README.md). Read differences between rows, not absolute values.
HyDE is off because it needs an LLM key, so its effect is not measured here.

Dense retrieval is exact in the main table. With --database-url the script also measures
how closely pgvector's IVFFlat and HNSW indexes match exact search when, as in this app,
the index exists before the vectors are inserted. It uses a temporary table only.

Usage:
  uv run python -m eval.runners.run_retrieval_ablation
  uv run python -m eval.runners.run_retrieval_ablation --database-url postgresql://...
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path
from typing import Callable

import numpy as np

import src.rag.reranker as reranker_module
from eval.dataset.validation import SILVER_PATH, load_questions, silver_questions, validate_questions
from src.rag import HybridSearcher, RAGConfig, load_chunks
from src.rag.bm25 import BM25Index
from src.rag.dense import DenseIndex
from src.rag.pgvector_dense import _database_url_for_psycopg, _vector_literal
from src.rag.query_rewriter import QueryRewriter
from src.rag.reranker import CrossEncoderReranker
from src.rag.rrf_merger import rrf_merge

OUTPUT = Path(__file__).resolve().parents[1] / "results/retrieval_ablation.json"
TOP_K = 10
CANDIDATES = 30  # what HybridSearcher fetches from each retriever for ten results
INDEX_K = 20
INDEXES = {
    "ivfflat (lists=100)": "ivfflat (v vector_cosine_ops) WITH (lists = 100)",
    "hnsw (defaults)": "hnsw (v vector_cosine_ops)",
}


def ranks(search: Callable[[str], list[str]], questions: list[dict]) -> np.ndarray:
    """1-based rank of the labelled chunk within TOP_K, or 0 when it is missing."""
    found = []
    for question in questions:
        ids, gold = search(question["query"])[:TOP_K], question["supporting_chunk_ids"][0]
        found.append(ids.index(gold) + 1 if gold in ids else 0)
    return np.array(found)


def reciprocal(rank: np.ndarray) -> np.ndarray:
    return np.divide(1.0, rank, out=np.zeros(len(rank)), where=rank > 0)


def summarise(rank: np.ndarray) -> dict:
    return {
        "recall@1": round(float((rank == 1).mean()), 3),
        "recall@5": round(float(((rank > 0) & (rank <= 5)).mean()), 3),
        "recall@10": round(float((rank > 0).mean()), 3),
        "mrr@10": round(float(reciprocal(rank).mean()), 3),
    }


def paired_ci(a: np.ndarray, b: np.ndarray, draws: int = 5000) -> dict:
    """MRR@10 of a minus b over the same questions, with a 95% bootstrap interval."""
    diff = reciprocal(a) - reciprocal(b)
    picks = np.random.default_rng(0).integers(0, len(diff), (draws, len(diff)))
    low, high = np.percentile(diff[picks].mean(axis=1), [2.5, 97.5])
    return {
        "mrr@10_difference": round(float(diff.mean()), 3),
        "ci95": [round(float(low), 3), round(float(high), 3)],
    }


def index_agreement(url: str, dense: DenseIndex, questions: list[dict]) -> dict:
    import psycopg

    queries = dense.model.encode([q["query"] for q in questions], normalize_embeddings=True)
    exact = [set(np.argsort(-(dense.embeddings @ q))[:INDEX_K]) for q in queries]
    gold = {c.id: i for i, c in enumerate(dense.chunks)}
    report = {
        "exact": {
            f"recall@{INDEX_K}_vs_exact": 1.0,
            f"source_chunk_in_top_{INDEX_K}": round(
                float(np.mean([gold[q["supporting_chunk_ids"][0]] in e
                               for q, e in zip(questions, exact)])), 3
            ),
        }
    }
    with psycopg.connect(_database_url_for_psycopg(url)) as conn:
        for name, definition in INDEXES.items():
            conn.execute("DROP TABLE IF EXISTS pg_temp.vectors")
            conn.execute("CREATE TEMP TABLE vectors (id int, v vector(384))")
            conn.execute(f"CREATE INDEX ON vectors USING {definition}")  # before the rows
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO vectors VALUES (%s, %s::vector)",
                    [(i, _vector_literal(v)) for i, v in enumerate(dense.embeddings)],
                )
            conn.execute("ANALYZE vectors")
            conn.execute("SET LOCAL enable_seqscan = off")
            overlap, hits = [], []
            for question, query, truth in zip(questions, queries, exact):
                rows = conn.execute(
                    "SELECT id FROM vectors ORDER BY v <=> %s::vector LIMIT %s",
                    (_vector_literal(query), INDEX_K),
                )
                found = {row[0] for row in rows}
                overlap.append(len(found & truth) / INDEX_K)
                hits.append(gold[question["supporting_chunk_ids"][0]] in found)
            report[name] = {
                f"recall@{INDEX_K}_vs_exact": round(float(np.mean(overlap)), 3),
                f"source_chunk_in_top_{INDEX_K}": round(float(np.mean(hits)), 3),
            }
        conn.rollback()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare retrieval configurations.")
    parser.add_argument("--sample", type=int, default=500)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--database-url", help="Postgres with pgvector, for the index comparison")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()

    chunks = load_chunks()
    questions = silver_questions(load_questions(SILVER_PATH))
    validate_questions(questions, known_chunk_ids={c.id for c in chunks})
    questions = random.Random(args.seed).sample(questions, min(args.sample, len(questions)))

    bm25, dense = BM25Index.from_chunks(chunks), DenseIndex.from_chunks(chunks)
    cross_encoder = CrossEncoderReranker()

    def ids(results) -> list[str]:
        return [chunk.id for chunk, _score in results]

    def fused(query: str) -> list[str]:
        lists = [[(c.id, s) for c, s in index.search(query, CANDIDATES)] for index in (bm25, dense)]
        return [chunk_id for chunk_id, _score in rrf_merge(lists, k=TOP_K)]

    def pipeline(reranker=None, window: int = reranker_module.RERANK_CHARS):
        searcher = HybridSearcher(
            bm25, dense, RAGConfig(use_hyde=False), reranker=reranker, query_rewriter=QueryRewriter()
        )

        def search(query: str) -> list[str]:
            reranker_module.RERANK_CHARS = window
            return ids(searcher.search_raw(query, TOP_K))

        return search

    shipped = "shipped: fusion, rules, rewriting, reranker reading 2000 characters"
    old = "same, reranker reading 512 characters"
    rrf = "BM25 + dense, reciprocal rank fusion"
    systems = {
        "BM25": lambda q: ids(bm25.search(q, TOP_K)),
        "dense (MiniLM, exact)": lambda q: ids(dense.search(q, TOP_K)),
        rrf: fused,
        "fusion, rules, rewriting, no reranker": pipeline(),
        old: pipeline(cross_encoder, 512),
        shipped: pipeline(cross_encoder),
    }
    found = {}
    for name, search in systems.items():
        found[name] = ranks(search, questions)
        print(name, summarise(found[name]), flush=True)

    report = {
        "labels": "silver: the chunk each LLM-written question was generated from; not human-reviewed",
        "questions": len(questions),
        "seed": args.seed,
        "chunks": len(chunks),
        "hyde": "off (needs an LLM key)",
        "results": {name: summarise(rank) for name, rank in found.items()},
        "paired_differences": {
            f"{shipped} MINUS {old}": paired_ci(found[shipped], found[old]),
            f"{shipped} MINUS {rrf}": paired_ci(found[shipped], found[rrf]),
        },
    }
    if args.database_url:
        report["index_created_before_vectors"] = index_agreement(
            args.database_url, dense, questions
        )
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
