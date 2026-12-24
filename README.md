# Recall.cs

Spaced-repetition interview prep for operating systems, databases and computer networks, built on a hybrid-retrieval RAG pipeline. An LLM grades free-text answers against a rubric, SM-2 schedules each card from the grade, and a prerequisite graph with per-user mastery decides what to learn next. A streaming tutor answers questions with citations to the source textbook passages.

**3,914** cards · **70** topics joined by **99** prerequisite edges · **5,359** indexed passages

![Architecture](assets/architecture.png)

## Measured, not assumed

Retrieval was compared configuration by configuration on 500 generated questions, looking for the passage each question was written from:

| Configuration | Recall@1 | Recall@5 | MRR@10 |
| --- | --- | --- | --- |
| BM25 | 0.504 | 0.780 | 0.627 |
| Dense (MiniLM) | 0.532 | 0.774 | 0.632 |
| BM25 + dense, rank fusion | 0.574 | 0.814 | 0.681 |
| **Full pipeline with reranker** | **0.618** | **0.832** | **0.710** |

The measurements exposed two silent bugs:

- **The vector index missed about 85% of true neighbours.** IVFFlat picks its cluster centres when it is created, and the migration created it on an empty table. It found 15.5% of the exact top 20. HNSW, which needs no training data, finds 99.1%.
- **The reranker read only the first 512 characters of each passage.** Letting it read 2,000 raised MRR@10 by 0.059 (95% CI 0.037 to 0.082).

The labels are silver: one source passage per LLM-written question, not human relevance judgements. They are good for comparing configurations, not for quoting absolute accuracy. The table uses exact dense search, and HyDE was off. Script: [`run_retrieval_ablation.py`](eval/runners/run_retrieval_ablation.py). Results: [`retrieval_ablation.json`](eval/results/retrieval_ablation.json). Limits: [`eval/dataset/README.md`](eval/dataset/README.md).

## System

| Layer | What it does |
| --- | --- |
| Retrieval | BM25 + dense (pgvector) candidates fused with Reciprocal Rank Fusion, intent-aware rescoring, noise filtering, cross-encoder rerank |
| Grading | Rubric prompt per question type, strict JSON validation, one corrective retry, atomic-fact checklist |
| Scheduling | SM-2 with a proportional lapse reset; due cards first, then new cards in learning-path order |
| Learning path | Topological order over a validated prerequisite graph, re-weighted by mastery and SWOT bucket |
| Tutor | SSE token streaming, persisted conversations, subject-scoped retrieval, inline citations |
| Content pipeline | Generate → LLM score → structural quality gate → seed; only validated cards reach users, and all 3,914 in the bank passed both checks |

Stack: Python 3.12, FastAPI, async SQLAlchemy 2 + asyncpg, PostgreSQL + pgvector, Alembic, sentence-transformers, React 19 + TypeScript + Vite, Clerk, uv, pnpm, GitHub Actions.

## Retrieval

- **Candidates:** `rank_bm25` over chunk text and `all-MiniLM-L6-v2` embeddings stored as native `vector(384)` columns, searched in Postgres through an HNSW index. BM25 keeps short domain terms (`os`, `ip`, `db`).
- **Fusion:** RRF, `1 / (k + rank)` with `k = 60`; candidate depth `max(3 · top_k, candidate_k)`.
- **Intent-aware scoring:** a query analyzer classifies definition, procedural and comparative intent; definition chunks get ×1.5 on definition queries and chunks that negate the queried concept get ×0.25. Reference, exercise and bibliography chunks are dropped before ranking.
- **Subject scoping:** chunks carry a subject, and tutor conversations restrict retrieval to it.
- **Rerank:** `cross-encoder/ms-marco-MiniLM-L-6-v2`. Retrieval scores are taken relative to the best candidate and cross-encoder logits go through a sigmoid, so both sit on a 0–1 scale before the `alpha` blend. It reads up to 2,000 characters of each passage.
- **Query handling:** follow-ups are rewritten into standalone questions from the conversation, and the answer is generated from the rewritten question; compound questions ("what is X and how does Y work") are split into sub-queries and their results merged, while "TCP and UDP" stays one query.
- **HyDE** and query rewriting are available behind `RAGConfig` flags, both on by default.

## Grading

- The LLM client retries rate limits, timeouts, connection errors and 5xx with exponential backoff and jitter, and raises a typed `LLMError` instead of returning empty text.
- The grader requires a JSON object with an integer `score_0_5` in 0–5, retries once with a corrective note, and otherwise raises `GradingError`. The verdict is derived from the score, so feedback and schedule cannot disagree. On failure the answer endpoint returns `503` and records nothing, so the review state only ever changes on a valid grade.
- Rubrics differ by question type (definition, procedural, comparative, factual) and can include the card's atomic facts. The learner's answer is fenced in tags with a random name per request, so it cannot close its own fence, and the prompt tells the model not to follow instructions inside it.
- Grading runs off the event loop and holds no database connection while it waits, and answers within a session are serialised so a double submit cannot record a card twice.

## Scheduling and learning path

- **SM-2:** quality in `[0, 5]`; below 3 resets repetitions and shrinks the interval proportionally, `max(1, min(interval // 2, 7))`, so a 30-day card falls back to 7 days instead of 1. Otherwise the ease factor updates by the standard delta with a floor of 1.3 and intervals go 1 → 6 → `round(interval · EF)`.
- **Path:** prerequisite-aware topological sort; ties are broken by `priority = max(0, 100 − mastery) + bucket bonus` (weakness +28, threat +22, opportunity +14, strength +4). Cycles fall back to priority order.
- **Selection:** due cards first by due date, then unseen cards ordered by path rank. Generated variants are alternate wordings of a canonical card and are served in its place for due reviews, never counted as separate cards.
- **Topic assignment:** 2,752 of the 3,914 cards (70%) sit on a graph topic, covering 66 topics and both ends of 84 edges. Section-title rules place 1,355; a classifier over question embeddings places 1,397 more and agrees with held-out title rules 77.5% of the time. The rest are marked unsorted and quizzed after the path. There are no human topic labels ([report](data/card_topics.json)).
- **Graph build:** two LLM passes (candidate edges, then keep/drop with confidence), rule filters for self-loops, missing topics, duplicates and low confidence, and cycle breaking that drops the weakest edge.

## Tutor streaming

`POST /api/tutor/chat/stream` forwards tokens as the model produces them. A worker thread feeds an `asyncio.Queue` through `call_soon_threadsafe`, one deadline covers the whole generation, and the worker is told to stop if the client disconnects. Failures and timeouts arrive as an SSE `error` event, and an empty answer is never saved. The final `done` event carries citations and the chunks used.

## Auth and security

- Clerk session tokens are verified against a cached JWKS (refreshed on an unknown `kid`) and exchanged for the API's own access/refresh JWT pair; refresh tokens rotate and are tracked by `jti`.
- The frontend ships a Content Security Policy, and a Vercel build fails if that policy would block the API it was built for.
- An existing password account is never adopted by email through the Clerk path, and responses carry no exception text.
- Per-route rate limits on auth, quiz, search and chat; security headers and an explicit CORS allow-list.
- The embedding cache loads with `allow_pickle=False`.

## Quality gates

- **CI:** backend job against a `pgvector/pgvector:pg16` service (migrations, ruff, pytest) and a frontend job (eslint, `node --test`, tsc + build).
- **Tests:** retrieval, scoring and rerank blending, SM-2, learning path, grader validation and retry, streaming (tokens arrive before generation ends), tutor routes and auth routes on in-memory SQLite, concurrency (double submit), topic coverage, the vector index against exact search, and the topic-key migration.
- **Content evaluation:** the question evaluator rejects placeholder answers and missing relevance labels before loading retrieval models and has a compute-free `--validate-only` preflight; see [`eval/dataset/README.md`](eval/dataset/README.md).

## Operations

- `GET /api/health` (liveness) and `GET /api/readyz` (index loaded and the database answers).
- `X-Request-ID` on every response, repeated in the access log; `LOG_LEVEL` controls verbosity.
- Managed `DATABASE_URL` values (`postgres://…?sslmode=require`) are converted for asyncpg automatically.
- Docker image runs as a non-root user; `docker-compose.yml` brings up pgvector Postgres, backend and frontend; `.do/app.yaml` describes a DigitalOcean App Platform deployment.

## Quick start

```bash
cp .env.example .env                      # Postgres URL, LLM key, JWT secret
uv sync --extra cpu
uv run alembic upgrade head
uv run python -m scripts.seed_cards --apply       # the validated questions in this repo
uv run python -m scripts.sync_topic_dependency_graph
# To build a new bank instead (scoring and validation steps are in docs/SETUP.md):
#   uv run python -m eval.generation.batch_generate --subject os
#   uv run python -m scripts.seed_cards --input <validated_jsonl> --apply
#   uv run python -m scripts.sync_topic_dependency_graph --subject os --replace-subject
uv run uvicorn src.api.main:app --reload
cd frontend && pnpm install && pnpm dev
```

`docs/SETUP.md` covers the full setup and `docs/ARCHITECTURE.md` the data model and request flows.

## Layout

```text
src/       API, auth, DB models, RAG pipeline, grading, scheduling, quiz sessions
eval/      Question generation, scoring, validation, retrieval ablation
scripts/   Chunking, seeding, topic assignment, graph build and sync
frontend/  React SPA: dashboard, session setup, path preview, review, tutor
alembic/   Schema migrations
tests/     Backend tests
```
