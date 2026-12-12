"""Tutor conversation routes against in-memory SQLite (no Postgres needed)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.api.main import app
from src.auth.dependencies import get_current_active_user
from src.db.models import ChatMessage, Conversation, User
from src.db.session import get_db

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
