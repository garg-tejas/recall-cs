"""Auth wiring and basic behaviour of the public RAG routes."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from src.api.main import app
from src.auth.dependencies import get_current_active_user
from src.db.models import User
from src.orchestrator import ConversationMemory

PROTECTED = [
    ("get", "/api/stats", None),
    ("post", "/api/search", {"query": "deadlock"}),
    ("post", "/api/chat", {"query": "What is deadlock?"}),
    ("delete", "/api/conversation", None),
]


@pytest.fixture
def anon() -> TestClient:
    return TestClient(app)


@pytest.fixture
def authed():
    app.dependency_overrides[get_current_active_user] = lambda: User(
        id=1, email="u@example.com", username="u", hashed_password="x"
    )
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_health(anon: TestClient) -> None:
    r = anon.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert isinstance(r.json()["chunks_loaded"], int)


@pytest.mark.parametrize(("method", "path", "body"), PROTECTED)
def test_protected_routes_reject_anonymous_requests(anon, method, path, body) -> None:
    assert getattr(anon, method)(path, **({"json": body} if body else {})).status_code == 401


def test_stats(authed: TestClient) -> None:
    r = authed.get("/api/stats")
    assert r.status_code == 200
    assert isinstance(r.json()["active_conversations"], int)


@pytest.mark.parametrize("path", ["/api/search", "/api/chat"])
def test_body_is_validated(authed: TestClient, path: str) -> None:
    assert authed.post(path, json={}).status_code == 422


@pytest.mark.parametrize(
    ("path", "body"),
    [("/api/search", {"query": "deadlock", "top_k": 3}), ("/api/chat", {"query": "deadlock?"})],
)
def test_503_until_index_is_loaded(authed: TestClient, path: str, body: dict) -> None:
    r = authed.post(path, json=body)
    assert r.status_code == 503
    assert "detail" in r.json()


def test_clear_conversation(authed: TestClient) -> None:
    r = authed.delete("/api/conversation?conversation_id=default")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "conversation_id": "default"}


def test_cleared_conversation_is_forgotten(authed: TestClient) -> None:
    app.state.sessions = {(1, "c"): ConversationMemory()}
    app.state.session_last_seen = {(1, "c"): 0.0}
    app.state.conversation_session_ttl_minutes = 10**9
    try:
        authed.delete("/api/conversation?conversation_id=c")
        assert app.state.sessions == {} and app.state.session_last_seen == {}
    finally:
        app.state.conversation_session_ttl_minutes = 120


def test_stream_reports_a_retrieval_failure(authed: TestClient) -> None:
    class Agent:
        def retrieve(self, *_args):
            raise RuntimeError("database gone")

    app.state.agent, app.state.chunks_loaded = Agent(), 1
    try:
        r = authed.post("/api/chat/stream", json={"query": "deadlock?"})
    finally:
        app.state.agent, app.state.chunks_loaded = None, 0
    assert r.text.startswith("event: error")
    assert "database gone" not in r.text


def test_swagger_page_may_load_its_assets(anon: TestClient) -> None:
    page = anon.get("/docs")
    assert "https://cdn.jsdelivr.net" in page.text
    assert "script-src 'unsafe-inline' https://cdn.jsdelivr.net" in page.headers["Content-Security-Policy"]
    assert anon.get("/api/health").headers["Content-Security-Policy"].startswith("default-src 'none'")


def test_responses_carry_a_request_id(anon: TestClient) -> None:
    assert anon.get("/api/health").headers["X-Request-ID"]
    assert anon.get("/api/health", headers={"X-Request-ID": "abc123"}).headers["X-Request-ID"] == "abc123"


class _FailingDb:
    async def execute(self, *_args, **_kwargs):
        raise RuntimeError("db down")


class _OkDb:
    async def execute(self, *_args, **_kwargs):
        return None


@pytest.mark.parametrize(("db", "expected"), [(_FailingDb(), "database_unavailable"), (_OkDb(), "ready")])
def test_readyz_checks_the_database(anon: TestClient, db, expected: str) -> None:
    from src.db.session import get_db

    app.state.agent = app.state.retriever = object()
    app.state.chunks_loaded = 3
    app.dependency_overrides[get_db] = lambda: db
    try:
        assert anon.get("/api/readyz").json()["status"] == expected
    finally:
        app.dependency_overrides.clear()
        app.state.agent = app.state.retriever = None
        app.state.chunks_loaded = 0
