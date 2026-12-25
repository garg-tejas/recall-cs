from __future__ import annotations

import asyncio
import os

import pytest

UNREACHABLE = "postgresql+asyncpg://test:test@127.0.0.1:1/no_test_database"


def _database_identity(url: str) -> tuple[str, int, str]:
    from sqlalchemy.engine import make_url

    parsed = make_url(url)
    host = parsed.host or "localhost"
    host = "localhost" if host in ("127.0.0.1", "::1") else host
    return host.lower(), parsed.port or 5432, parsed.database or ""


def isolate_environment(environ: dict[str, str] | os._Environ[str]) -> None:
    """Point the app at TEST_DATABASE_URL only; the configured database is never used by tests."""
    configured, test_url = environ.get("DATABASE_URL"), environ.get("TEST_DATABASE_URL")
    if configured and test_url and _database_identity(configured) == _database_identity(test_url):
        raise pytest.UsageError("TEST_DATABASE_URL must not be the database in DATABASE_URL")
    environ["DATABASE_URL"] = test_url or UNREACHABLE
    # No corpus sync into Postgres and no paid API calls either.
    environ["RAG_USE_PGVECTOR"] = "false"
    environ["RAG_REQUIRE_PGVECTOR"] = "false"
    environ["LLM_API_KEY"] = ""
    environ["HF_ROUTER_API_KEY"] = ""
    environ.setdefault("JWT_SECRET", "test-only-secret-0123456789-0123456789")


def _database_reachable() -> bool:
    from sqlalchemy import text

    from src.db.session import engine

    async def probe() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        await engine.dispose()

    try:
        asyncio.run(asyncio.wait_for(probe(), timeout=5))
    except Exception:
        return False
    return True


@pytest.fixture(autouse=True)
def _isolated_embedding_cache(monkeypatch, tmp_path):
    """Fixture chunks must not overwrite the real corpus cache under data/."""
    monkeypatch.setattr("src.rag.dense.EMBEDDING_CACHE_PATH", tmp_path / "embeddings.npz")


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def pytest_configure(config: pytest.Config) -> None:
    import src.config  # noqa: F401  (loads .env now, so it cannot undo the isolation later)

    isolate_environment(os.environ)
    config.addinivalue_line(
        "markers", "needs_db: requires a migrated Postgres in TEST_DATABASE_URL"
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    db_items = [item for item in items if "needs_db" in item.keywords]
    if not db_items or _database_reachable():
        return
    skip = pytest.mark.skip(reason="no reachable database in TEST_DATABASE_URL")
    for item in db_items:
        item.add_marker(skip)
