from __future__ import annotations

import asyncio

import pytest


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


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "needs_db: requires the Postgres configured in DATABASE_URL"
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    db_items = [item for item in items if "needs_db" in item.keywords]
    if not db_items or _database_reachable():
        return
    skip = pytest.mark.skip(reason="database in DATABASE_URL is not reachable")
    for item in db_items:
        item.add_marker(skip)
