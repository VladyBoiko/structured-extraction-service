"""Per-stage timing of one search, for the traces and the benchmark (block 4).

    with collect() as stages:          # the caller (the agent's search tool) opens a collection
        retrieve(...)                  # code inside marks its stages
    stages -> {"translate_ms": 1210.4, "translation_cached": False, "embed_query_ms": 85.1, ...}

    with stage("rerank_ms"): ...       # adds the time to the stage (a stage may run several times per search)
    note("rerank_pairs", 20, add=True) # a count or a flag

Outside a collection every call is a no-op, so block 2's own runs are not affected. The collection is a context
variable: it follows the search into asyncio.to_thread and does not mix concurrent searches.
"""

import contextvars
import time
from contextlib import contextmanager

_current: contextvars.ContextVar[dict | None] = contextvars.ContextVar("search_stages", default=None)


@contextmanager
def collect():
    stages: dict = {}
    token = _current.set(stages)
    try:
        yield stages
    finally:
        _current.reset(token)


@contextmanager
def stage(name: str):
    stages = _current.get()
    if stages is None:
        yield
        return
    t0 = time.perf_counter()
    try:
        yield
    finally:
        stages[name] = round(stages.get(name, 0.0) + (time.perf_counter() - t0) * 1000, 1)


def note(name: str, value, add: bool = False) -> None:
    stages = _current.get()
    if stages is not None:
        stages[name] = stages.get(name, 0) + value if add else value
