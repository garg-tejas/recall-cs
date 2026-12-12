"""Auth wiring and basic behaviour of the public RAG routes."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from src.api.main import app
from src.auth.dependencies import get_current_active_user
from src.db.models import User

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
