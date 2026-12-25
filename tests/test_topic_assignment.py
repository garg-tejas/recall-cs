"""Every seeded card must land on the prerequisite graph or in an explicit unsorted topic."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from scripts.backfill_topic_keys import remap_topics
from scripts.seed_cards import load_questions
from scripts.topic_assignment import GRAPH_PATH, graph_topics, topic_for_card
from src.db.models import Base, Card, Topic, User, UserTopicMastery, UserTopicSWOT

QUESTIONS = Path("eval/generation/output/generated_questions.validated.jsonl")


def _key(q: dict) -> str:
    return topic_for_card(q["source_subject"], q["query"], q["source_header"])


def test_seed_questions_cover_the_graph() -> None:
    keys = [_key(q) for q in load_questions(QUESTIONS)]
    on_graph = {k for k in keys if k in graph_topics()}
    edges = [e for s in json.loads(GRAPH_PATH.read_text())["subjects"] for e in s["validated_edges"]]
    usable = [e for e in edges if {e["topic_key"], e["prerequisite_key"]} <= on_graph]

    assert {k for k in keys if k not in graph_topics()} == {
        "os:unsorted", "dbms:unsorted", "cn:unsorted"
    }
    assert sum(k in graph_topics() for k in keys) / len(keys) >= 0.70
    assert len(on_graph) >= 66
    assert len(usable) >= 84


@pytest.mark.parametrize(
    ("header", "expected"),
    [("Ch 7 > Deadlock Avoidance", "os:deadlock"), ("Ch 1 > 3. 2.", "os:unsorted"),
     (None, "os:unsorted")],
)
def test_a_new_question_falls_back_to_its_heading(header, expected) -> None:
    assert topic_for_card("os", "A question that is not in the bank?", header) == expected


@pytest.mark.anyio
async def test_existing_cards_are_remapped_and_stale_progress_dropped(tmp_path) -> None:
    question = next(q for q in load_questions(QUESTIONS) if _key(q) == "os:deadlock")
    models = (User, Topic, Card, UserTopicMastery, UserTopicSWOT)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[m.__table__ for m in models])
    async with async_sessionmaker(engine)() as db:
        db.add_all([User(id=1, email="a@x.com", username="a", hashed_password="x"),
                    Topic(id=1, name="os")])
        await db.flush()
        db.add(Card(id=1, topic_id=1, question=question["query"], answer="A", topic_key="os:1-1"))
        await db.flush()
        db.add(Card(id=2, topic_id=1, question="Reworded", answer="A", topic_key="os:1-1",
                    variant_of_card_id=1))
        db.add_all([UserTopicMastery(user_id=1, subject="os", topic_key=k)
                    for k in ("os:1-1", "os:deadlock")])
        await db.flush()

        assert await remap_topics(db) == 2

        keys = (await db.execute(select(Card.topic_key))).scalars().all()
        mastery = (await db.execute(select(UserTopicMastery.topic_key))).scalars().all()
    await engine.dispose()
    assert keys == ["os:deadlock", "os:deadlock"]
    assert mastery == ["os:deadlock"]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
