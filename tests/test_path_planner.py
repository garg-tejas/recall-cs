from __future__ import annotations

import pytest

from src.skills.path_planner import LearningPathPlanner, PathNode

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _node(
    *,
    subject: str,
    topic_key: str,
    mastery_score: float,
    swot_bucket: str,
    priority_score: float,
) -> PathNode:
    return PathNode(
        subject=subject,
        topic_key=topic_key,
        display_name=topic_key,
        mastery_score=mastery_score,
        swot_bucket=swot_bucket,
        priority_score=priority_score,
    )


def test_order_nodes_respects_prerequisites_even_if_priority_lower():
    planner = LearningPathPlanner()
    os_process = _node(
        subject="os",
        topic_key="os:process",
        mastery_score=80.0,
        swot_bucket="strength",
        priority_score=20.0,
    )
    os_deadlock = _node(
        subject="os",
        topic_key="os:deadlock",
        mastery_score=20.0,
        swot_bucket="weakness",
        priority_score=95.0,
    )
    nodes = {
        ("os", "os:process"): os_process,
        ("os", "os:deadlock"): os_deadlock,
    }
    # deadlock depends on process
    ordered = planner.order_nodes(
        nodes=nodes,
        prerequisites=[(("os", "os:deadlock"), ("os", "os:process"))],
    )
    assert [n.topic_key for n in ordered] == ["os:process", "os:deadlock"]


def test_order_nodes_uses_priority_when_no_prerequisites():
    planner = LearningPathPlanner()
    a = _node(
        subject="dbms",
        topic_key="dbms:index",
        mastery_score=30.0,
        swot_bucket="weakness",
        priority_score=85.0,
    )
    b = _node(
        subject="dbms",
        topic_key="dbms:sql",
        mastery_score=70.0,
        swot_bucket="opportunity",
        priority_score=45.0,
    )
    ordered = planner.order_nodes(
        nodes={
            ("dbms", "dbms:index"): a,
            ("dbms", "dbms:sql"): b,
        },
        prerequisites=[],
    )
    assert [n.topic_key for n in ordered] == ["dbms:index", "dbms:sql"]


async def _build_path(taxonomy_keys, mastery_keys):
    from types import SimpleNamespace as Row

    mastery = [Row(subject="os", topic_key=k, mastery_score=0.0) for k in mastery_keys]
    taxonomy = [Row(subject="os", topic_key=k, display_name=k) for k in taxonomy_keys]
    rows = iter([mastery, [], taxonomy, []])

    class Session:
        async def execute(self, _statement):
            batch = next(rows)
            return Row(scalars=lambda: Row(all=lambda: batch))

    return [n.topic_key for n in await LearningPathPlanner().build_path(db=Session(), user_id=1)]


async def test_path_leaves_out_topics_that_are_not_on_the_graph():
    assert await _build_path(["os:deadlock"], ["os:deadlock", "os:unsorted"]) == ["os:deadlock"]


async def test_path_falls_back_to_studied_topics_without_a_graph():
    assert await _build_path([], ["os:unsorted"]) == ["os:unsorted"]
