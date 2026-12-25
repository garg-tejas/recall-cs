"""The suite must never reach the database a developer configured for the app."""

from __future__ import annotations

import pytest

from src.db.session import DATABASE_URL
from src.rag import RAGConfig
from tests.conftest import UNREACHABLE, isolate_environment

REAL = "postgresql+asyncpg://app:pw@db.example.com:5432/app"


def test_configured_database_is_replaced() -> None:
    env = {"DATABASE_URL": REAL, "LLM_API_KEY": "key"}
    isolate_environment(env)
    assert env["DATABASE_URL"] == UNREACHABLE
    assert env["LLM_API_KEY"] == ""


def test_test_database_is_used_when_given() -> None:
    env = {"DATABASE_URL": REAL, "TEST_DATABASE_URL": "postgresql+asyncpg://t:t@localhost/t"}
    isolate_environment(env)
    assert env["DATABASE_URL"] == env["TEST_DATABASE_URL"]


@pytest.mark.parametrize(
    ("configured", "test_url"),
    [
        (REAL, "postgres://other:pw@db.example.com/app?sslmode=require"),
        ("postgresql://a:b@127.0.0.1:5432/app", "postgresql+asyncpg://a:b@localhost/app"),
    ],
)
def test_the_same_database_is_refused(configured: str, test_url: str) -> None:
    with pytest.raises(pytest.UsageError):
        isolate_environment({"DATABASE_URL": configured, "TEST_DATABASE_URL": test_url})


def test_this_run_is_isolated() -> None:
    import os

    assert DATABASE_URL in (UNREACHABLE, os.environ.get("TEST_DATABASE_URL"))
    assert RAGConfig().use_pgvector is False
