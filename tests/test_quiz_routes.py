"""Quiz routes on in-memory SQLite: per-user topic stats and double-submit protection."""

from __future__ import annotations

import asyncio
import datetime as dt

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.api.main import app
from src.api.quiz_routes import _to_path_nodes
from src.auth.dependencies import get_current_active_user
from src.db.models import Card, ReviewState, Topic, User
from src.db.session import get_db
from src.skills.path_planner import PathNode
from src.skills.session_service import QuizSessionState

pytestmark = pytest.mark.anyio


@pytest.fixture
async def env():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for model in (User, Topic, Card, ReviewState):
            await conn.run_sync(model.__table__.create)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def override_db():
        async with sessions() as db:
            yield db

    async def override_user():
        return User(id=1, email="a@x.com", username="a", hashed_password="x")

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_active_user] = override_user
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, sessions
    app.dependency_overrides.clear()
    app.state.quiz_sessions = {}
    app.state.session_service = None
    await engine.dispose()


def _card(id_: int, topic_id: int, variant_of: int | None = None) -> Card:
    return Card(
        id=id_, topic_id=topic_id, question=f"Q{id_}", answer="A", difficulty="easy",
        question_type="definition", variant_of_card_id=variant_of,
    )


async def test_topics_report_per_user_progress_and_ignore_variants(env) -> None:
    client, sessions = env
    past = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=2)
    async with sessions() as db:
        db.add_all([User(id=1, email="a@x.com", username="a", hashed_password="x"), Topic(id=1, name="os")])
        await db.flush()
        db.add_all([_card(1, 1), _card(2, 1), _card(3, 1, variant_of=1)])
        await db.flush()
        db.add(ReviewState(user_id=1, card_id=1, repetitions=2, interval_days=1,
                           ease_factor=2.5, due_at=past, lapses=0))
        await db.commit()

    resp = await client.get("/api/quiz/topics")

    assert resp.status_code == 200
    [row] = resp.json()
    assert (row["topic"], row["total"], row["learned"]) == ("os", 2, 1)
    assert row["due_today"] + row["overdue"] == 1


async def test_concurrent_submits_record_only_one_answer(env) -> None:
    client, _ = env
    calls = []

    class SlowService:
        async def submit_current_answer(self, *, state, **_):
            if state.cursor >= state.total:
                raise ValueError("Session is already complete")
            calls.append(state.cursor)
            await asyncio.sleep(0.05)
            state.cursor += 1
            return _Outcome()

    class _Grade:
        score_0_5, verdict = 4, "correct"
        should_remediate, concept_summary = False, ""
        where_you_missed: list[str] = []

    class _State:
        due_at, interval_days = None, 1

    class _Outcome:
        answer, explanation, source_chunk_id = "A", None, None
        grade = _Grade()
        updated_state, next_card = _State(), None

    state = QuizSessionState(session_id="s1", user_id=1, card_ids=[1], cards_by_id={},
                             review_states_by_card={})
    app.state.quiz_sessions = {"s1": state}
    app.state.session_service = SlowService()
    body = {"card_id": 1, "user_answer": "x"}

    first, second = await asyncio.gather(
        client.post("/api/quiz/sessions/s1/answer", json=body),
        client.post("/api/quiz/sessions/s1/answer", json=body),
    )

    assert sorted([first.status_code, second.status_code]) == [200, 400]
    assert calls == [0]


async def test_path_nodes_reach_the_response_with_their_prerequisites() -> None:
    node = PathNode(
        subject="os", topic_key="os:b", display_name="B", mastery_score=10.0,
        swot_bucket="threat", priority_score=112.0, prerequisite_topic_keys=["os:a"],
    )
    [out] = _to_path_nodes([node])
    assert out.model_dump() == vars(node)
