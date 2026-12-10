"""The runtime of the service: created once at startup (the FastAPI lifespan) and shared by all requests.

Conversations, pending actions, limits and the cache are in Redis (src/api/store.py), so the process itself holds no
per-customer state and a restart loses nothing but the requests in flight. One worker still: the embedded Qdrant index
of block 2 can be opened by one process.
"""

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.agent import config as AC
from src.agent.faults import Faults
from src.agent.local_tools import Returns, Search, local_tools
from src.agent.tools import Tool, ToolRegistry

from . import config as C
from .alerts import Alerts
from .store import Store


@dataclass
class Limits:
    rate_per_min: int = C.RATE_LIMIT_PER_MIN
    daily_usd: float = C.DAILY_BUDGET_USD
    daily_tokens: int = C.DAILY_TOKENS
    cache_ttl_s: int = C.CACHE_TTL_S


@dataclass
class Runtime:
    client: Any                        # anthropic.AsyncAnthropic
    search: Search
    returns: Returns
    store: Store
    orders_db: Path = AC.ORDERS_DB
    memory_dir: Path = AC.MEMORY_DIR
    traces_dir: Path = AC.TRACES_DIR
    faults: Faults = field(default_factory=Faults)
    limits: Limits = field(default_factory=Limits)
    corpus_version: str = "none"
    jobs: Any = None                   # arq.ArqRedis: the queue of background jobs (src/api/worker.py)
    tools: list[Tool] = field(default_factory=list)
    alerts: Alerts = field(default_factory=Alerts)   # src/api/alerts.yaml, checked in this process

    def __post_init__(self):
        self.tools = self.tools or local_tools(search=self.search, returns=self.returns)

    def local_registry(self) -> ToolRegistry:
        return ToolRegistry(self.tools)

    async def close(self) -> None:
        for obj in (self.client, self.store.r, self.jobs):
            close = getattr(obj, "aclose", None) or getattr(obj, "close", None)
            if obj is not None and close is not None:
                await close()


async def build_runtime() -> Runtime:
    """The real runtime: the Anthropic async client, Redis, block 2's search with its models loaded, the services."""
    import redis.asyncio as redis

    from src.agent.agent import make_client
    from src.mcp_server import db as D

    from .cache import corpus_version
    from arq import create_pool
    from arq.connections import RedisSettings
    r = redis.from_url(C.REDIS_URL, decode_responses=True)
    await r.ping()                                # fail at startup, not on the first customer
    jobs = await create_pool(RedisSettings.from_dsn(C.REDIS_URL))
    client = make_client()
    if not AC.ORDERS_DB.exists():
        D.seed()
    search = Search()
    await asyncio.to_thread(search.warm_up)      # load the embedding model, the reranker and the index once
    return Runtime(client=client, search=search, returns=Returns(), store=Store(r), faults=Faults.from_env(),
                   corpus_version=corpus_version(), jobs=jobs)
