"""Session ordering and connection use, on a file-backed SQLite database with a real pool."""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.auth.dependencies import get_current_user
from src.auth.service import create_access_token
from src.db.models import (
    Base,
    Card,
    ReviewAttempt,
    ReviewState,
    Topic,
    TopicPrerequisite,
    TopicTaxonomyNode,
    User,
    UserTopicMastery,
    UserTopicSWOT,
)
from src.skills import session_service
from src.skills.grader import GradeResult
from src.skills.session_service import QuizSessionService

pytestmark = pytest.mark.anyio

MODELS = (User, Topic, Card, ReviewState, ReviewAttempt, TopicTaxonomyNode, TopicPrerequisite,
          UserTopicMastery, UserTopicSWOT)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def env(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[m.__table__ for m in MODELS])
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as db:
        db.add_all([User(id=1, email="a@x.com", username="a", hashed_password="x"),
                    Topic(id=1, name="os")])
        await db.flush()
        db.add_all([
            Card(id=i, topic_id=1, question=f"Q{i}", answer="A", topic_key=key)
            for i, key in [(1, "os:first"), (2, "os:second"), (3, "os:third"), (4, "os:third")]
        ])
        await db.commit()
    yield engine, sessions
    await engine.dispose()


async def _start(db, monkeypatch, **scope):
    async def skip_swot(**_kwargs):
        return None

    # SWOT compares timezone-aware dates, which SQLite does not keep.
    monkeypatch.setattr(session_service, "refresh_user_swot", skip_swot)
    return await QuizSessionService().start_session(
        db=db, user_id=1, **(scope or {"path_topics_ordered": ["os:first", "os:second", "os:third"]})
    )


async def test_due_cards_come_first_by_due_date_then_new_cards_by_path(env, monkeypatch) -> None:
    _, sessions = env
    now = dt.datetime.now(dt.timezone.utc)
    async with sessions() as db:
        states = [
            ReviewState(user_id=1, card_id=card, repetitions=1, interval_days=1, ease_factor=2.5,
                        due_at=now - dt.timedelta(days=days), lapses=0)
            for card, days in [(2, 1), (4, 9)]
        ]
        real_execute = db.execute

        async def execute(statement, *args, **kwargs):
            result = await real_execute(statement, *args, **kwargs)
            if statement.is_select and statement.column_descriptions[0]["entity"] is ReviewState:
                return _Rows(states)
            return result

        monkeypatch.setattr(db, "execute", execute)
        state = await _start(db, monkeypatch)

    # Overdue longest, overdue, then new cards along the path.
    assert state.card_ids == [4, 2, 1, 3]


async def test_new_cards_follow_the_path_when_the_client_sends_only_subjects(env, monkeypatch) -> None:
    _, sessions = env
    async with sessions() as db:
        db.add_all([TopicTaxonomyNode(subject="os", topic_key=f"os:{n}", display_name=n)
                    for n in ("first", "second", "third")])
        db.add_all([TopicPrerequisite(subject="os", topic_key=f"os:{a}", prerequisite_key=f"os:{b}")
                    for a, b in (("first", "second"), ("second", "third"))])
        await db.commit()
        state = await _start(db, monkeypatch, path_topics_ordered=["os"])
    assert state.card_ids == [3, 4, 2, 1]


@pytest.mark.parametrize(
    ("scope", "expected"),
    [({"topics": ["OS"]}, [1, 2, 3, 4]), ({"topics": [" OS:Second "]}, [2]),
     ({"topics": ["cn"]}, []), ({"subject": "OS"}, [1, 2, 3, 4])],
)
async def test_scope_selects_subjects_and_topic_keys(env, monkeypatch, scope, expected) -> None:
    _, sessions = env
    async with sessions() as db:
        assert (await _start(db, monkeypatch, **scope)).card_ids == expected


async def test_a_difficulty_filter_does_not_rewrite_mastery(env, monkeypatch) -> None:
    _, sessions = env
    calls = []

    async def refresh(**_kwargs):
        calls.append(1)

    monkeypatch.setattr(session_service, "refresh_user_swot", refresh)
    async with sessions() as db:
        await QuizSessionService().start_session(db=db, user_id=1, difficulty="easy")
        card = await db.get(Card, 1)
        card.difficulty = "easy"
        await db.commit()
        state = await QuizSessionService().start_session(db=db, user_id=1, difficulty="easy")
    assert state.card_ids == [1] and calls == []


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def scalars(self):
        return self

    def all(self):
        return self.rows


async def test_no_connection_is_held_while_an_answer_is_graded(env, monkeypatch) -> None:
    engine, sessions = env
    held = []

    async def grade(**_kwargs):
        held.append(engine.pool.checkedout())
        return GradeResult(5, "correct", [], [], "", [], False)

    monkeypatch.setattr(session_service, "grade_answer", grade)
    async with sessions() as db:
        await get_current_user(create_access_token(1), db)
        assert engine.pool.checkedout() == 0
        state = await _start(db, monkeypatch)
        await db.execute(select(User))  # leave a transaction open, as a request would
        assert engine.pool.checkedout() == 1
        await QuizSessionService().submit_current_answer(
            db=db, state=state, card_id=state.card_ids[0], user_answer="x"
        )
        assert (await db.execute(select(ReviewAttempt))).scalars().one().quality == 5

    assert held == [0]
