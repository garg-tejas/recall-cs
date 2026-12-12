from __future__ import annotations

import json
import threading
import time

import pytest

from src.api.streaming import chunk_summaries, sse_event, stream_tokens
from src.llm import LLMError

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def test_tokens_arrive_before_generation_finishes() -> None:
    release = threading.Event()

    def slow():
        yield "a"
        release.wait(5)
        yield "b"

    stream = stream_tokens(slow, None)
    assert await anext(stream) == "a"  # would hang if the stream were buffered
    release.set()
    assert [t async for t in stream] == ["b"]


async def test_iterator_errors_propagate() -> None:
    def broken():
        yield "a"
        raise LLMError("boom")

    seen = []
    with pytest.raises(LLMError):
        async for token in stream_tokens(broken, None):
            seen.append(token)
    assert seen == ["a"]


async def test_timeout_raises_and_stops_the_worker() -> None:
    stopped = threading.Event()

    def endless():
        try:
            while True:
                time.sleep(0.02)
                yield "x"
        finally:
            stopped.set()

    with pytest.raises(TimeoutError):
        async for _ in stream_tokens(endless, None, timeout=0.2):
            pass
    assert stopped.wait(2)


def test_sse_event_json_encodes_payload() -> None:
    frame = sse_event("token", {"token": 'say "hi"\n'})
    assert frame.startswith("event: token\ndata: ")
    assert json.loads(frame.split("data: ", 1)[1]) == {"token": 'say "hi"\n'}


def test_chunk_summaries_keep_unknown_ids() -> None:
    assert chunk_summaries(["gone"], {}) == [{"id": "gone", "header_path": "", "snippet": ""}]
