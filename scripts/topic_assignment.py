"""Which learning-path topic a card belongs to.

Assignments are precomputed by scripts/assign_card_topics.py and committed, so seeding
is deterministic and needs no model. A card nobody could place confidently gets
"<subject>:unsorted": it is still quizzed, after the topics on the path.
"""

from __future__ import annotations

import hashlib
import json
import re
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
GRAPH_PATH = ROOT / "eval/generation/output/topic_graph.validated.json"
RULES_PATH = ROOT / "data/topic_title_rules.json"
ASSIGNMENTS_PATH = ROOT / "data/card_topics.json"


def question_id(question: str) -> str:
    return hashlib.sha256(question.strip().encode()).hexdigest()[:16]


def unsorted_key(subject: str) -> str:
    return f"{subject}:unsorted"


@lru_cache
def graph_topics() -> dict[str, str]:
    """Topic key to display name for every node of the prerequisite graph."""
    subjects = json.loads(GRAPH_PATH.read_text(encoding="utf-8"))["subjects"]
    return {t["topic_key"]: t["display_name"] for s in subjects for t in s["topics"]}


@lru_cache
def _title_rules() -> list[dict]:
    return json.loads(RULES_PATH.read_text(encoding="utf-8"))


@lru_cache
def _assignments() -> dict[str, str]:
    if not ASSIGNMENTS_PATH.exists():
        return {}
    return json.loads(ASSIGNMENTS_PATH.read_text(encoding="utf-8"))["assignments"]


def topic_from_title(subject: str, header: Optional[str]) -> Optional[str]:
    """First rule whose pattern matches the last heading of the source passage."""
    slug = re.sub(r"[^a-z0-9]+", "-", (header or "").split(">")[-1].lower()).strip("-")
    for rule in _title_rules():
        if rule["topic_key"].startswith(f"{subject}:") and any(
            fnmatchcase(slug, pattern) for pattern in rule["title_patterns"]
        ):
            return rule["topic_key"]
    return None


def topic_for_card(subject: str, question: str, header: Optional[str] = None) -> str:
    return (
        _assignments().get(question_id(question))
        or topic_from_title(subject, header)
        or unsorted_key(subject)
    )
