"""Tutor conversation routes against in-memory SQLite (no Postgres needed)."""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.api.main import app
from src.auth.dependencies import get_current_active_user
from src.db.models import ChatMessage, Conversation, User
from src.db.session import get_db
from src.llm import LLMError
from src.orchestrator.agent import AgentResponse, Retrieval

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def env():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    tables = [m.__table__ for m in (User, Conversation, ChatMessage)]
    async with engine.begin() as conn:
        for table in tables:
            await conn.run_sync(table.create)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async with sessions() as db:
        user = User(email="a@example.com", username="a", hashed_password="x")
        other = User(email="b@example.com", username="b", hashed_password="x")
        db.add_all([user, other])
        await db.commit()
        user_id, other_id = user.id, other.id

    async def override_db():
        async with sessions() as db:
            yield db

    async def override_user():
        async with sessions() as db:
            return await db.get(User, user_id)

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_active_user] = override_user
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client, sessions, other_id
    app.dependency_overrides.clear()
    await engine.dispose()


async def _seed(sessions, user_id: int, messages: int) -> int:
    async with sessions() as db:
        conv = Conversation(user_id=user_id, title="t")
        db.add(conv)
        await db.flush()
        for i in range(messages):
            db.add(ChatMessage(conversation_id=conv.id, role="user", content=f"m{i}"))
        await db.commit()
        return conv.id


async def test_list_reports_message_counts(env) -> None:
    client, sessions, _ = env
    await _seed(sessions, 1, 3)

    resp = await client.get("/api/tutor/conversations")

    assert resp.status_code == 200
    assert [c["message_count"] for c in resp.json()["conversations"]] == [3]


async def test_detail_returns_messages_in_order(env) -> None:
    client, sessions, _ = env
    conv_id = await _seed(sessions, 1, 2)

    resp = await client.get(f"/api/tutor/conversations/{conv_id}")

    assert resp.status_code == 200
    assert [m["content"] for m in resp.json()["messages"]] == ["m0", "m1"]


async def test_delete_removes_conversation_and_messages(env) -> None:
    client, sessions, _ = env
    conv_id = await _seed(sessions, 1, 2)

    assert (await client.delete(f"/api/tutor/conversations/{conv_id}")).status_code == 200
    assert (await client.get(f"/api/tutor/conversations/{conv_id}")).status_code == 404
    async with sessions() as db:
        assert (await db.get(ChatMessage, 1)) is None


async def test_other_users_conversation_is_hidden(env) -> None:
    client, sessions, other_id = env
    conv_id = await _seed(sessions, other_id, 1)

    assert (await client.get(f"/api/tutor/conversations/{conv_id}")).status_code == 404
    assert (await client.delete(f"/api/tutor/conversations/{conv_id}")).status_code == 404


class _FakeGenerator:
    def __init__(self, tokens, fail=False):
        self.tokens, self.fail = tokens, fail
        self.questions = []

    def generate_stream(self, query, results):
        self.questions.append(query)
        yield from self.tokens
        if self.fail:
            raise LLMError("provider down")


class _FakeAgent:
    def __init__(self, generator):
        self.generator = generator

    def retrieve(self, query, history, subject=None):
        return Retrieval(f"standalone: {query}", [])


def _events(body: str) -> list[tuple[str, dict]]:
    out = []
    for frame in body.strip().split("\n\n"):
        event, data = frame.split("\n", 1)
        out.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return out


@pytest.fixture
def tutor(env):
    app.state.llm_executor = None
    yield env
    app.state.tutor_agent = None


async def _messages(sessions) -> list[ChatMessage]:
    async with sessions() as db:
        return list((await db.execute(select(ChatMessage))).scalars())


async def test_stream_emits_tokens_then_done_and_saves_answer(tutor) -> None:
    client, sessions, _ = tutor
    app.state.tutor_agent = _FakeAgent(_FakeGenerator(["Dead", "lock"]))

    resp = await client.post("/api/tutor/chat/stream", json={"query": "deadlock?"})

    events = _events(resp.text)
    assert [e for e, _ in events] == ["token", "token", "done"]
    assert [d["token"] for _, d in events[:2]] == ["Dead", "lock"]
    saved = await _messages(sessions)
    assert [(m.role, m.content) for m in saved] == [("user", "deadlock?"), ("assistant", "Deadlock")]


async def test_stream_failure_reports_error_and_saves_no_answer(tutor) -> None:
    client, sessions, _ = tutor
    app.state.tutor_agent = _FakeAgent(_FakeGenerator([], fail=True))

    resp = await client.post("/api/tutor/chat/stream", json={"query": "deadlock?"})

    assert [e for e, _ in _events(resp.text)] == ["error"]
    assert [m.role for m in await _messages(sessions)] == ["user"]


async def test_retrieval_failure_reports_error_with_the_conversation(tutor) -> None:
    client, sessions, _ = tutor

    class Broken:
        def retrieve(self, *_args, **_kwargs):
            raise RuntimeError("database gone")

    app.state.tutor_agent = Broken()

    resp = await client.post("/api/tutor/chat/stream", json={"query": "deadlock?"})

    [(event, data)] = _events(resp.text)
    assert event == "error" and "database gone" not in resp.text
    [question] = await _messages(sessions)
    assert data["conversation_id"] == question.conversation_id


async def test_fallback_reply_is_saved(tutor) -> None:
    client, sessions, _ = tutor

    class Greeter:
        def retrieve(self, query, _history, subject=None):
            return Retrieval(query, [], AgentResponse("Ask me about OS.", [], []))

    app.state.tutor_agent = Greeter()

    resp = await client.post("/api/tutor/chat/stream", json={"query": "hello"})

    assert _events(resp.text)[-1][1]["conversation_id"]
    assert [m.content for m in await _messages(sessions)] == ["hello", "Ask me about OS."]


async def test_a_new_message_moves_its_conversation_to_the_top(tutor) -> None:
    client, sessions, _ = tutor
    older, newer = await _seed(sessions, 1, 1), await _seed(sessions, 1, 1)
    app.state.tutor_agent = _FakeAgent(_FakeGenerator(["ok"]))

    async def order() -> list[int]:
        body = (await client.get("/api/tutor/conversations")).json()
        return [c["id"] for c in body["conversations"]]

    assert await order() == [newer, older]
    await client.post("/api/tutor/chat/stream", json={"query": "q", "conversation_id": older})
    assert await order() == [older, newer]


async def test_stream_generates_from_the_standalone_question(tutor) -> None:
    client, _, _ = tutor
    generator = _FakeGenerator(["ok"])
    app.state.tutor_agent = _FakeAgent(generator)

    await client.post("/api/tutor/chat/stream", json={"query": "how does it work?"})

    assert generator.questions == ["standalone: how does it work?"]
