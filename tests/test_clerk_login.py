"""POST /auth/clerk against in-memory SQLite with Clerk verification stubbed."""

from __future__ import annotations

import jwt
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.api.main import app
from src.auth import routes
from src.auth.clerk_verify import ClerkNotConfigured
from src.db.models import User
from src.db.session import get_db

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def env(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(User.__table__.create)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def override_db():
        async with sessions() as db:
            yield db

    claims: dict = {}

    async def fake_verify(_token: str):
        if isinstance(claims.get("error"), Exception):
            raise claims["error"]
        return claims

    monkeypatch.setattr(routes, "verify_clerk_session_token", fake_verify)
    app.dependency_overrides[get_db] = override_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, sessions, claims
    app.dependency_overrides.clear()
    await engine.dispose()


async def _login(client):
    return await client.post("/auth/clerk", json={"session_token": "t"})


async def test_new_clerk_user_is_created_with_a_unique_username(env) -> None:
    client, sessions, claims = env
    async with sessions() as db:
        db.add(User(email="other@x.com", username="sam", hashed_password="x"))
        await db.commit()
    claims.update(sub="user_1", email="sam@x.com")

    resp = await _login(client)

    assert resp.status_code == 200
    async with sessions() as db:
        created = (await db.execute(select(User).where(User.clerk_user_id == "user_1"))).scalar_one()
    assert created.username == "sam2"


async def test_existing_password_account_is_not_adopted_by_email(env) -> None:
    client, sessions, claims = env
    async with sessions() as db:
        db.add(User(email="victim@x.com", username="victim", hashed_password="attackers-hash"))
        await db.commit()
    claims.update(sub="user_victim", email="victim@x.com")

    resp = await _login(client)

    assert resp.status_code == 409
    async with sessions() as db:
        user = (await db.execute(select(User))).scalar_one()
    assert user.clerk_user_id is None


async def test_returning_clerk_user_logs_in(env) -> None:
    client, sessions, claims = env
    async with sessions() as db:
        db.add(User(email="a@x.com", username="a", hashed_password="x", clerk_user_id="user_a"))
        await db.commit()
    claims.update(sub="user_a", email="a@x.com")

    resp = await _login(client)

    assert resp.status_code == 200
    assert resp.json()["access_token"]


async def test_invalid_token_gives_generic_401(env) -> None:
    client, _, claims = env
    claims["error"] = jwt.InvalidTokenError("secret internals: kid=abc")

    resp = await _login(client)

    assert resp.status_code == 401
    assert "internals" not in resp.text


async def test_missing_clerk_configuration_is_503(env) -> None:
    client, _, claims = env
    claims["error"] = ClerkNotConfigured("no key")

    assert (await _login(client)).status_code == 503


async def test_signup_reports_a_collision_with_two_different_users(env) -> None:
    client, sessions, _ = env
    async with sessions() as db:
        db.add_all([User(email="a@x.com", username="anna", hashed_password="x"),
                    User(email="b@x.com", username="bert", hashed_password="x")])
        await db.commit()

    resp = await client.post(
        "/auth/signup", json={"email": "a@x.com", "username": "bert", "password": "Passw0rdX"}
    )

    assert resp.status_code == 400


async def test_signup_rejects_a_password_bcrypt_would_truncate(env) -> None:
    client, _, _ = env
    body = {"email": "a@x.com", "username": "anna", "password": "Aa1" + "é" * 40}
    assert (await client.post("/auth/signup", json=body)).status_code == 422
