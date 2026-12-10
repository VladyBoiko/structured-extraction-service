"""The background worker (arq): runs the jobs the API puts into the Redis queue.

    arq src.api.worker.WorkerSettings          (in compose.yaml: the "worker" service)

Jobs are kept in Redis, not in the API process: a restart of the API loses nothing, and a job whose worker dies in
the middle is run again by the next worker (up to max_tries). FastAPI's BackgroundTasks would run the job inside the
API process after the response: a restart or a crash there loses it, and there is no status to ask for.
"""

import logging
import os
import time

from arq import Retry
from arq.connections import RedisSettings

from . import config as C
from .handoff import run_handoff
from .metrics import JOBS_COUNT
from .tracing import TRACE_ID, setup_logging

log = logging.getLogger("support_api.worker")


async def startup(ctx: dict) -> None:
    import redis.asyncio as redis

    from src.agent.agent import make_client

    from .store import Store
    # JSON lines with the trace_id, masked; arq's per-job lines with the job's arguments are off (src/api/tracing.py)
    setup_logging()
    ctx["store"] = Store(redis.from_url(C.REDIS_URL, decode_responses=True))
    ctx["client"] = make_client()           # the async Anthropic client, once per worker


async def shutdown(ctx: dict) -> None:
    await ctx["store"].r.aclose()
    await ctx["client"].close()


async def count(ctx: dict, job: str, status: str) -> None:
    """The worker's jobs for GET /metrics of the API (src/api/metrics.py): the worker has no /metrics of its own."""
    try:
        await ctx["store"].r.hincrby(JOBS_COUNT, f"{job}:{status}", 1)
    except Exception:          # noqa: BLE001 - a metric must not fail the job
        log.warning("job count not written", exc_info=True)


async def handoff(ctx: dict, session_id: str, customer_id: str, key_id: str, reason: str | None = None,
                  trace_id: str | None = None) -> dict:
    """trace_id: the id of the HTTP request that queued the job; the job's log lines and the ticket carry it."""
    import anthropic
    TRACE_ID.set(trace_id)
    job = {"event": "job", "job": "handoff", "job_id": ctx["job_id"], "try": ctx["job_try"]}
    started = time.perf_counter()
    log.info("job started", extra={"fields": job})
    try:
        ticket = await run_handoff(ctx["store"], ctx["client"], ctx["job_id"], session_id, customer_id, key_id,
                                   reason, trace_id=trace_id)
    except (anthropic.APIConnectionError, anthropic.RateLimitError, anthropic.InternalServerError) as e:
        # the model provider is busy or down: try again later (up to max_tries); other errors fail the job
        log.warning("job retry", extra={"fields": {**job, "status": "retry", "error": type(e).__name__}})
        await count(ctx, "handoff", "retry")
        raise Retry(defer=10 * ctx["job_try"]) from e
    except Exception as e:
        log.error("job failed", extra={"fields": {**job, "status": "failed", "error": type(e).__name__}})
        await count(ctx, "handoff", "failed")
        raise
    await count(ctx, "handoff", "done")
    log.info("job done", extra={"fields": {**job, "status": "done", "cost_usd": ticket.get("cost_usd"),
                                           "ms": round((time.perf_counter() - started) * 1000)}})
    return ticket


class WorkerSettings:
    functions = [handoff]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(os.getenv("REDIS_URL", C.REDIS_URL))
    max_tries = 3                 # a job interrupted by a dying worker is run again
    job_timeout = 120             # seconds
    keep_result = 24 * 3600       # GET /v1/jobs/{id} can read the result for a day
    max_jobs = 4
    log_results = False           # the result is the ticket with the conversation: the operator reads it, not the log
