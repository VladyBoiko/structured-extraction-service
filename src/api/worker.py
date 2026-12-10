"""The background worker (arq): runs the jobs the API puts into the Redis queue.

    arq src.api.worker.WorkerSettings          (in compose.yaml: the "worker" service)

Jobs are kept in Redis, not in the API process: a restart of the API loses nothing, and a job whose worker dies in
the middle is run again by the next worker (up to max_tries). FastAPI's BackgroundTasks would run the job inside the
API process after the response: a restart or a crash there loses it, and there is no status to ask for.
"""

import os

from arq import Retry
from arq.connections import RedisSettings

from . import config as C
from .handoff import run_handoff


async def startup(ctx: dict) -> None:
    import redis.asyncio as redis

    from src.agent.agent import make_client

    from src.guardrails.logs import mask_logs

    from .store import Store
    mask_logs("arq", "arq.worker", "arq.jobs")     # arq logs a job's arguments: a handoff reason is the customer's text
    ctx["store"] = Store(redis.from_url(C.REDIS_URL, decode_responses=True))
    ctx["client"] = make_client()           # the async Anthropic client, once per worker


async def shutdown(ctx: dict) -> None:
    await ctx["store"].r.aclose()
    await ctx["client"].close()


async def handoff(ctx: dict, session_id: str, customer_id: str, key_id: str, reason: str | None = None) -> dict:
    import anthropic
    try:
        return await run_handoff(ctx["store"], ctx["client"], ctx["job_id"], session_id, customer_id, key_id, reason)
    except (anthropic.APIConnectionError, anthropic.RateLimitError, anthropic.InternalServerError) as e:
        # the model provider is busy or down: try again later (up to max_tries); other errors fail the job
        raise Retry(defer=10 * ctx["job_try"]) from e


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
