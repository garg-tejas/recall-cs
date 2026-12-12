"""Shared helpers for SSE chat endpoints."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import Executor
from typing import Any

SNIPPET_CHARS = 300
STREAM_TIMEOUT_SECONDS = 45.0


def sse_event(event: str, data: Any) -> str:
    """Format one SSE event; data is always JSON-encoded."""
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def snippet(text: str) -> str:
    return text[:SNIPPET_CHARS] + "..." if len(text) > SNIPPET_CHARS else text


def chunk_summaries(chunk_ids: list[str], chunks_by_id: dict) -> list[dict]:
    """Summaries of the chunks behind an answer; unknown ids keep an empty stub."""
    out = []
    for cid in chunk_ids:
        chunk = chunks_by_id.get(cid)
        if chunk is None:
            out.append({"id": cid, "header_path": "", "snippet": ""})
        else:
            out.append(
                {"id": chunk.id, "header_path": chunk.header_path, "snippet": snippet(chunk.text)}
            )
    return out


async def stream_tokens(
    make_iterator: Callable[[], Iterator[str]],
    executor: Executor | None,
    timeout: float = STREAM_TIMEOUT_SECONDS,
) -> AsyncIterator[str]:
    """Yield tokens as a blocking iterator produces them.

    The iterator runs on a worker thread. Raises TimeoutError past `timeout`
    seconds in total, and re-raises whatever the iterator raised. If the consumer
    stops early the worker is told to stop at its next token.
    """
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
    stop = threading.Event()

    def put(item: tuple[str, Any]) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, item)

    def work() -> None:
        try:
            for token in make_iterator():
                if stop.is_set():
                    return
                put(("token", token))
            put(("end", None))
        except Exception as exc:
            put(("error", exc))

    future = loop.run_in_executor(executor, work)
    deadline = loop.time() + timeout
    try:
        while True:
            try:
                kind, value = await asyncio.wait_for(
                    queue.get(), timeout=max(0.0, deadline - loop.time())
                )
            except asyncio.TimeoutError:
                raise TimeoutError("LLM stream timed out") from None
            if kind == "token":
                yield value
            elif kind == "error":
                raise value
            else:
                return
    finally:
        stop.set()
        future.cancel()
