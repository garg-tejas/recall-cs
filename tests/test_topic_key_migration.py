"""The v3 topic-key remap must map every key to the first matching entry, once."""

from __future__ import annotations

import importlib.util
import re
import sqlite3
from pathlib import Path

PATH = next(Path("alembic/versions").glob("b4c2d5e6f8a9_*.py"))
spec = importlib.util.spec_from_file_location("remap_migration", PATH)
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


def _first_match(key: str, mapping) -> str | None:
    for new_key, patterns in mapping:
        for pattern in patterns:
            if re.fullmatch(re.escape(pattern).replace("%", ".*"), key, re.I):
                return new_key
    return None


def test_each_key_lands_on_the_first_matching_entry() -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE cards (id INTEGER PRIMARY KEY, topic_key TEXT)")
    samples = {}
    for mapping in (migration._CN_MAPPING, migration._DBMS_MAPPING, migration._OS_MAPPING):
        for _, patterns in mapping:
            for pattern in patterns:
                samples[pattern.replace("%", "x")] = mapping
    conn.executemany("INSERT INTO cards (topic_key) VALUES (?)", [(k,) for k in samples])

    for mapping in (migration._CN_MAPPING, migration._DBMS_MAPPING, migration._OS_MAPPING):
        for stmt in migration._build_update_sql("cards", "topic_key", mapping):
            conn.execute(stmt)

    final = {
        old: conn.execute("SELECT topic_key FROM cards WHERE id = ?", (i,)).fetchone()[0]
        for i, old in enumerate(samples, start=1)
    }
    for old, mapping in samples.items():
        expected = _first_match(old, mapping)
        assert final[old] == (expected or old), old
