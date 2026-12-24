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


async def _start(db, monkeypatch):
    async def skip_swot(**_kwargs):
        return None

    # SWOT compares timezone-aware dates, which SQLite does not keep.
    monkeypatch.setattr(session_service, "refresh_user_swot", skip_swot)
    return await QuizSessionService().start_session(
        db=db, user_id=1, path_topics_ordered=["os:first", "os:second", "os:third"]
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
