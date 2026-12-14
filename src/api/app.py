"""The HTTP service: the block 3 agent behind FastAPI.

    POST /v1/chat                        one message -> the whole answer (JSON)
    POST /v1/chat/stream                 one message -> the answer as it is written (Server-Sent Events)
    POST /v1/actions/{action_id}/confirm the customer confirms an action the agent prepared (a return request)
    POST /v1/actions/{action_id}/decline ... or declines it
    POST /v1/sessions/{id}/handoff       hand the conversation to a person: 202 + job id (a background job)
    GET  /v1/jobs/{job_id}               the state of a background job and its result
    GET  /metrics                        the service's metrics, Prometheus text format (src/api/metrics.py)
    GET  /alerts                         the alert rules and which of them fire now (src/api/alerts.py)
    GET  /v1/me                          which customer this API key signs in as (for the demo page)
    GET  /v1/operator/tickets            the operators' queue of handed-off tickets (X-Operator-Key, not a customer's)
    GET  /demo                           a demo page: the customer's chat and the operator's panel (src/api/static/)
    GET  /health                         the process is up
    GET  /ready                          the models are loaded and Redis answers

Every response carries an X-Trace-Id header: the id of the request in the log lines, in the agent's trace
(data/agent/traces/) and, for a handoff, in the worker's log and the ticket (src/api/tracing.py).

Every /v1 request needs the X-API-Key header. The key identifies the signed-in customer: the agent sees only that
customer's orders, and the model cannot choose another one. Per key: a request rate per minute and a daily budget
(money and tokens); past either, 429 with Retry-After.

An action with a side effect is never done inside a chat request. The agent prepares it and the answer lists it in
`pending_actions`; it is done only by a separate confirm request with the same customer's key (checked in code).
"""

import asyncio
import datetime as dt
import hmac
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import Depends, FastAPI, Header, Path, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from redis.exceptions import RedisError

from src.agent.agent import Agent, customer_profile, remember_return
from src.agent.mcp_tools import OrdersMCP
from src.agent.memory import History, LongTermMemory, Turn
from src.agent.tools import PENDING, Context, ToolRegistry
from src.guardrails.logs import mask_logs
from src.guardrails.pii import mask_obj, mask_text
from src.mcp_server.server import build_server

from . import config as C
from .alerts import EVAL_EVERY_S
from .cache import cache_key, cacheable_question, cacheable_result
from .handoff import latest_tickets
from .metrics import CONTENT_TYPE as METRICS_TYPE
from .metrics import METRICS
from .schemas import (ActionResult, ChatRequest, ChatResponse, ErrorOut, HandoffRequest, JobOut, PendingActionOut,
                      ToolCall)
from .state import Runtime, build_runtime
from .store import key_id, seconds_to_utc_midnight
from .tracing import HEADER as TRACE_HEADER
from .tracing import TraceMiddleware, current_trace_id, new_trace_id

log = logging.getLogger("support_api")
ACTION_ID = r"^act_[0-9a-f]{16}$"
SESSION_ID = r"^[0-9a-f]{12}$"
JOB_ID = r"^handoff-[0-9a-f]{12}-\d{1,4}$"
JOB_OWNER = "es:job:{}"
DEMO_PAGE = C.ROOT_API / "static" / "demo.html"


class ApiError(Exception):
    def __init__(self, status: int, error: str, message: str, headers: dict | None = None):
        super().__init__(message)
        self.status, self.error, self.message, self.headers = status, error, message, headers


@dataclass
class Caller:
    customer_id: str
    key_id: str                         # a hash of the API key: limits are counted per key


# ---------------------------------------------------------------- dependencies (tests override get_runtime)
def get_runtime(request: Request) -> Runtime:
    rt = getattr(request.app.state, "runtime", None)
    if rt is None:
        raise ApiError(503, "not_ready", "the service is starting")
    return rt


def get_api_keys(request: Request) -> dict[str, str]:
    return request.app.state.api_keys


async def current_caller(x_api_key: str | None = Header(default=None, alias=C.API_KEY_HEADER),
                         keys: dict[str, str] = Depends(get_api_keys), rt: Runtime = Depends(get_runtime)) -> Caller:
    customer = None
    if x_api_key:
        for key, cid in keys.items():      # constant-time comparison of every key
            if hmac.compare_digest(key.encode(), x_api_key.encode()):
                customer = cid
    if customer is None:
        raise ApiError(401, "unauthorized", f"a valid {C.API_KEY_HEADER} header is required")
    caller = Caller(customer, key_id(x_api_key))
    allowed, retry = await rt.store.hit_rate(caller.key_id, rt.limits.rate_per_min)
    if not allowed:
        raise ApiError(429, "rate_limited", f"more than {rt.limits.rate_per_min} requests a minute",
                       headers={"Retry-After": str(retry)})
    return caller


async def current_operator(request: Request,
                           x_operator_key: str | None = Header(default=None, alias=C.OPERATOR_KEY_HEADER),
                           rt: Runtime = Depends(get_runtime)) -> str:
    """An operator of the store (OPERATOR_KEYS), not a customer: a customer's API key is refused here."""
    ok = False
    if x_operator_key:
        for key in request.app.state.operator_keys:      # constant-time comparison of every key
            ok |= hmac.compare_digest(key.encode(), x_operator_key.encode())
    if not ok:
        raise ApiError(401, "unauthorized", f"a valid {C.OPERATOR_KEY_HEADER} header is required")
    kid = key_id("operator:" + x_operator_key)
    allowed, retry = await rt.store.hit_rate(kid, rt.limits.rate_per_min)
    if not allowed:
        raise ApiError(429, "rate_limited", f"more than {rt.limits.rate_per_min} requests a minute",
                       headers={"Retry-After": str(retry)})
    return kid


async def within_budget(caller: Caller = Depends(current_caller), rt: Runtime = Depends(get_runtime)) -> Caller:
    """Checked before a request that may call the model. One request can still spend up to its own limit
    (src/agent/config.py BUDGET_USD), so the daily budget can be exceeded by at most that much."""
    usd, tokens = await rt.store.spent_today(caller.key_id)
    if usd >= rt.limits.daily_usd or tokens >= rt.limits.daily_tokens:
        raise ApiError(429, "budget_exceeded", "the daily budget of this API key is used up",
                       headers={"Retry-After": str(seconds_to_utc_midnight())})
    return caller


# ---------------------------------------------------------------- one turn of a conversation
@dataclass
class TurnState:
    session_id: str
    history: History | None             # None: a new conversation


async def open_turn(rt: Runtime, caller: Caller, session_id: str | None) -> TurnState:
    """Find the conversation and take its lock (released by run_turn)."""
    history = None
    if session_id:
        history = await rt.store.load_session(caller.customer_id, session_id)
        if history is None:
            raise ApiError(404, "session_not_found", "no such conversation (it may have expired): start a new one "
                                                     "without session_id")
    else:
        session_id = uuid.uuid4().hex[:12]
    if not await rt.store.lock_session(session_id):
        raise ApiError(409, "session_busy", "the previous message of this conversation is still being answered")
    return TurnState(session_id, history)


def trace_path(rt: Runtime):
    return rt.traces_dir / f"{dt.date.today().isoformat()}.jsonl"


def write_trace(rt: Runtime, record: dict) -> None:
    path = trace_path(rt)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:     # personal data never reaches a trace file
        f.write(json.dumps(mask_obj(record), ensure_ascii=False, default=str) + "\n")


async def run_turn(rt: Runtime, caller: Caller, turn: TurnState, message: str, on_event=None) -> ChatResponse:
    try:
        res = await _run_turn(rt, caller, turn, message, on_event)
    except Exception:
        rt.alerts.record_failure()
        raise
    finally:
        await rt.store.unlock_session(turn.session_id)
    rt.alerts.record_turn(res.stop, res.seconds, cached=res.cached)
    await rt.alerts.evaluate()          # the windows only; the budget rule is checked by the loop and the scrape
    return res


async def check_alerts(rt: Runtime) -> None:
    try:
        await rt.alerts.evaluate(rt.store, rt.limits)
    except RedisError as e:             # the windows are still checked
        log.error("alerts: redis: %s", e)
        await rt.alerts.evaluate()


async def alert_loop(app: FastAPI) -> None:
    """Checks the rules every EVAL_EVERY_S seconds, so an alert fires (and clears) with nobody looking."""
    while True:
        await asyncio.sleep(EVAL_EVERY_S)
        rt = app.state.runtime
        if rt is not None:
            try:
                await check_alerts(rt)
            except Exception:     # noqa: BLE001 - the loop must not die
                log.exception("alerts: the check failed")


async def _run_turn(rt: Runtime, caller: Caller, turn: TurnState, message: str, on_event) -> ChatResponse:
    cid, sid = caller.customer_id, turn.session_id
    customer = customer_profile(cid, rt.orders_db)
    memory = LongTermMemory(cid, rt.memory_dir)

    # ---- the cache: only a first message, with no memory facts and nothing personal in it (src/api/cache.py)
    ck = None
    if rt.limits.cache_ttl_s > 0 and turn.history is None and not memory.facts and cacheable_question(message):
        ck = cache_key(message, customer.region, customer.language, rt.corpus_version)
        hit = await rt.store.cache_get(ck)
        METRICS.cache.labels("hit" if hit is not None else "miss").inc()
        if hit is not None:
            return await _cached_turn(rt, caller, sid, message, hit, ck, on_event)

    pending: list[PendingActionOut] = []
    agent = Agent(ToolRegistry([]), customer, client=rt.client, faults=rt.faults, memory=memory,
                  trace_file=trace_path(rt), on_event=on_event)
    agent.session_id = sid
    if turn.history is not None:
        agent.history.turns, agent.history.summary = turn.history.turns, turn.history.summary

    async def confirm(question: str, args: dict):
        """The person is not at hand inside the request: the action waits for the confirm endpoint."""
        a = await rt.store.add_action(cid, sid, agent.ctx.action, args, question, trace_id=current_trace_id())
        out = PendingActionOut(action_id=a["action_id"], tool=a["tool"], question=question,
                               expires_at=a["expires_at"])
        pending.append(out)
        METRICS.actions.labels(a["tool"], "proposed").inc()
        if on_event:
            await on_event({"type": "pending_action", **out.model_dump()})
        return PENDING

    agent.ctx.confirm = confirm
    # the orders server for this customer: in-process, the same MCP protocol as over stdio
    async with OrdersMCP(cid, server=build_server(cid, rt.orders_db)) as mcp:
        agent.registry = ToolRegistry(rt.tools + mcp.tools())
        res = await agent.ask(message, trace_id=current_trace_id())
    await rt.store.save_session(sid, cid, agent.history)
    await rt.store.add_spend(caller.key_id, res.cost_usd, res.input_tokens + res.output_tokens)
    METRICS.observe_turn(res.trace, cached=False)
    log.info("turn %s", res.stop, extra={"fields": {
        "event": "turn", "session": sid, "stop": res.stop, "steps": res.steps, "tools": len(res.tool_calls),
        "cost_usd": round(res.cost_usd, 6), "seconds": res.seconds, "cached": False, "pending": len(pending)}})
    if ck and not pending and cacheable_result(res):
        await rt.store.cache_set(ck, {"answer": res.text, "tool_calls": res.tool_calls,
                                      "checked": agent.history.turns[-1].checked, "trace_id": res.trace["trace_id"]},
                                 rt.limits.cache_ttl_s)
    return ChatResponse(session_id=sid, trace_id=res.trace["trace_id"], answer=res.text, stop=res.stop,
                        tool_calls=[ToolCall(name=c["name"], ok=c["ok"], error=c["error"]) for c in res.tool_calls],
                        pending_actions=pending, cost_usd=res.cost_usd, input_tokens=res.input_tokens,
                        output_tokens=res.output_tokens, seconds=res.seconds, cached=False)


async def _cached_turn(rt, caller, sid, message, hit, ck, on_event) -> ChatResponse:
    trace_id = current_trace_id() or new_trace_id()
    history = History()
    history.turns = [Turn(message, hit["answer"], checked=hit.get("checked", []))]
    await rt.store.save_session(sid, caller.customer_id, history)       # the conversation goes on from here
    if on_event:
        await on_event({"type": "text", "text": hit["answer"]})
    write_trace(rt, {"trace_id": trace_id, "session": sid, "time": dt.datetime.now().isoformat(timespec="seconds"),
                     "customer": caller.customer_id, "question": message, "answer": hit["answer"], "stop": "final",
                     "cache": {"hit": True, "key": ck, "first_trace_id": hit.get("trace_id")}, "cost_usd": 0.0,
                     "steps": 0, "tool_calls": [], "events": []})
    METRICS.observe_turn({"stop": "final", "seconds": 0.0}, cached=True)
    log.info("turn final", extra={"fields": {"event": "turn", "session": sid, "stop": "final", "steps": 0, "tools": 0,
                                             "cost_usd": 0.0, "seconds": 0.0, "cached": True, "pending": 0}})
    return ChatResponse(session_id=sid, trace_id=trace_id, answer=hit["answer"], stop="final",
                        tool_calls=[ToolCall(name=c["name"], ok=c["ok"], error=c["error"]) for c in hit["tool_calls"]],
                        cost_usd=0.0, input_tokens=0, output_tokens=0, seconds=0.0, cached=True)


def sse(event: dict) -> str:
    return f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"


async def stream_turn(rt: Runtime, caller: Caller, turn: TurnState, message: str):
    queue: asyncio.Queue = asyncio.Queue()
    started, first_text = time.perf_counter(), True

    async def work():
        try:
            resp = await run_turn(rt, caller, turn, message, on_event=queue.put)
            await queue.put({"type": "done", **resp.model_dump()})
        except Exception:     # noqa: BLE001 - the stream ends with an error event, not a broken connection
            log.exception("stream failed")
            await queue.put({"type": "error", "error": "internal_error", "message": "the request failed",
                             "trace_id": current_trace_id()})
        finally:
            await queue.put(None)

    # If the client goes away, the turn still finishes (it is bounded by the request's own limits): its cost is
    # counted against the key's budget and the answer is kept in the conversation.
    task = asyncio.create_task(work())
    yield sse({"type": "start", "session_id": turn.session_id, "trace_id": current_trace_id()})
    while (event := await queue.get()) is not None:
        if first_text and event["type"] == "text":
            METRICS.first_text.observe(time.perf_counter() - started)
            first_text = False
        yield sse(event)
    await task


# ---------------------------------------------------------------- the app
def create_app(load_runtime: bool = True, api_keys: dict[str, str] | None = None,
               operator_keys: list[str] | None = None) -> FastAPI:
    """load_runtime=False: no model client, Redis or models are loaded (tests set get_runtime via
    dependency_overrides)."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.runtime = None
        mask_logs("uvicorn", "uvicorn.error", "uvicorn.access", "support_api")   # no personal data in the log
        if load_runtime:
            app.state.api_keys = C.api_keys_from_env() if api_keys is None else api_keys
            app.state.operator_keys = C.operator_keys_from_env() if operator_keys is None else operator_keys
            rt = await build_runtime()
            for customer in set(app.state.api_keys.values()):
                customer_profile(customer, rt.orders_db)          # fails at startup on an unknown customer
            if not app.state.api_keys:
                log.warning("API_KEYS is empty: every /v1 request will be refused")
            app.state.runtime = rt
        loop = asyncio.create_task(alert_loop(app)) if load_runtime else None
        try:
            yield
        finally:
            if loop is not None:
                loop.cancel()
            if app.state.runtime is not None:
                await app.state.runtime.close()

    app = FastAPI(title="ElectroStore support agent", version="1.0", lifespan=lifespan,
                  description=__doc__, responses={401: {"model": ErrorOut}, 429: {"model": ErrorOut}})
    app.state.api_keys = api_keys or {}
    app.state.operator_keys = operator_keys or []
    app.add_middleware(TraceMiddleware)

    @app.exception_handler(ApiError)
    async def api_error(request: Request, e: ApiError):
        METRICS.api_errors.labels(e.error).inc()
        return JSONResponse({"error": e.error, "message": e.message, "trace_id": current_trace_id()},
                            status_code=e.status, headers=e.headers)

    @app.exception_handler(RedisError)
    async def storage_error(request: Request, e: RedisError):
        log.error("redis: %s", e)
        METRICS.api_errors.labels("storage_unavailable").inc()
        return JSONResponse({"error": "storage_unavailable", "message": "the service cannot keep conversations "
                                                                        "right now; try again later",
                             "trace_id": current_trace_id()},
                            status_code=503, headers={"Retry-After": "30"})

    @app.exception_handler(Exception)
    async def internal_error(request: Request, e: Exception):
        log.exception("unhandled error")
        METRICS.api_errors.labels("internal_error").inc()
        tid = current_trace_id()   # this handler is outside the middleware: the header is set here
        return JSONResponse({"error": "internal_error", "message": "the request failed", "trace_id": tid},
                            status_code=500, headers={TRACE_HEADER: tid} if tid else None)

    @app.get("/metrics", include_in_schema=False)
    async def metrics(rt: Runtime = Depends(get_runtime)):
        """No API key: like /health, it is for the operator's scraper; the port is bound to 127.0.0.1
        (compose.yaml). It holds counts and times only, nothing about a customer."""
        await check_alerts(rt)
        try:
            body = await METRICS.render(rt.store, rt.jobs, rt.limits)
        except RedisError as e:                 # the process's own metrics are still worth having
            log.error("metrics: redis: %s", e)
            body = await METRICS.render() + b"# Redis unavailable: the worker's jobs and the budgets are missing\n"
        return Response(body, media_type=METRICS_TYPE)

    @app.get("/alerts")
    async def alerts(rt: Runtime = Depends(get_runtime)):
        """The alert rules (src/api/alerts.yaml) with their values now. No API key, like /metrics: it is for the
        operator, and it holds no customer data."""
        await check_alerts(rt)
        status = rt.alerts.status()
        return {"firing": [a["alert"] for a in status if a["state"] == "firing"], "alerts": status}

    @app.get("/demo", include_in_schema=False)
    async def demo():
        """A page for showing the service: it calls the same endpoints as any client, with a key typed into the
        page (kept in the browser tab only). The page holds no key and no data; like /docs it needs none to load."""
        return FileResponse(DEMO_PAGE, media_type="text/html; charset=utf-8",
                            headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})

    @app.get("/v1/me")
    async def me(caller: Caller = Depends(current_caller), rt: Runtime = Depends(get_runtime)):
        """Which customer this key signs in as: the demo page shows it next to the chat."""
        c = customer_profile(caller.customer_id, rt.orders_db)
        return {"customer_id": c.customer_id, "region": c.region, "language": c.language}

    @app.get("/v1/operator/tickets")
    async def operator_tickets(limit: int = Query(20, ge=1, le=100), _: str = Depends(current_operator),
                               rt: Runtime = Depends(get_runtime)):
        """The operators' queue, newest first: each handed-off conversation with block 1's fields. Needs an
        operator's key (OPERATOR_KEYS), never a customer's: the tickets hold the customers' own words."""
        return await latest_tickets(rt.store, limit)

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.get("/ready")
    async def ready(request: Request):
        rt = getattr(request.app.state, "runtime", None)
        ok = rt is not None
        if ok:
            try:
                await rt.store.r.ping()
            except RedisError:
                ok = False
        return JSONResponse({"ready": ok}, status_code=200 if ok else 503)

    @app.post("/v1/chat", response_model=ChatResponse,
              responses={404: {"model": ErrorOut}, 409: {"model": ErrorOut}})
    async def chat(req: ChatRequest, caller: Caller = Depends(within_budget), rt: Runtime = Depends(get_runtime)):
        turn = await open_turn(rt, caller, req.session_id)
        return await run_turn(rt, caller, turn, req.message)

    @app.post("/v1/chat/stream", responses={200: {"content": {"text/event-stream": {}}},
                                            404: {"model": ErrorOut}, 409: {"model": ErrorOut}})
    async def chat_stream(req: ChatRequest, caller: Caller = Depends(within_budget),
                          rt: Runtime = Depends(get_runtime)):
        """Events: start, step, text (a piece of the answer), tool_call, tool_result, pending_action, replace, then done
        (the same body as /v1/chat) or error. The text of a step that ends in a tool call is a preamble: the final
        answer is the one in `done`. `replace` comes when the check of the answer changed it: the client shows its
        text instead of what was streamed."""
        turn = await open_turn(rt, caller, req.session_id)
        return StreamingResponse(stream_turn(rt, caller, turn, req.message), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/v1/actions/{action_id}/confirm", response_model=ActionResult, responses={404: {"model": ErrorOut}})
    async def confirm_action(action_id: str = Path(pattern=ACTION_ID), caller: Caller = Depends(current_caller),
                             rt: Runtime = Depends(get_runtime)):
        cid = caller.customer_id
        a = await rt.store.take_action(cid, action_id)
        if a is None:
            raise ApiError(404, "action_not_found", "no such action waiting for confirmation (it may have expired "
                                                    "or been used)")

        async def yes(question, args):          # the person said yes: this request is that yes
            return True

        res = await rt.local_registry().execute(a["tool"], a["args"], Context(cid, confirm=yes, faults=rt.faults))
        if res.ok and a["tool"] == "create_return_request":
            remember_return(LongTermMemory(cid, rt.memory_dir), res.data)
        write_trace(rt, {"type": "action", "time": dt.datetime.now().isoformat(timespec="seconds"),
                         "trace_id": current_trace_id(), "proposed_in": a.get("trace_id"),
                         "action_id": action_id, "session": a["session_id"], "customer": cid,
                         "input": a["args"], "decision": "confirmed", **res.to_trace()})
        METRICS.actions.labels(a["tool"], "done" if res.ok else "failed").inc()
        log.info("action %s", "done" if res.ok else "failed", extra={"fields": {
            "event": "action", "tool": a["tool"], "decision": "confirmed", "ok": res.ok, "error": res.error,
            "proposed_in": a.get("trace_id")}})
        return ActionResult(action_id=action_id, status="done" if res.ok else "failed",
                            result=res.data if res.ok else None, error=res.error,
                            message=None if res.ok else res.content.split("\n")[0])

    @app.post("/v1/actions/{action_id}/decline", response_model=ActionResult, responses={404: {"model": ErrorOut}})
    async def decline_action(action_id: str = Path(pattern=ACTION_ID), caller: Caller = Depends(current_caller),
                             rt: Runtime = Depends(get_runtime)):
        a = await rt.store.take_action(caller.customer_id, action_id)
        if a is None:
            raise ApiError(404, "action_not_found", "no such action waiting for confirmation")
        write_trace(rt, {"type": "action", "time": dt.datetime.now().isoformat(timespec="seconds"),
                         "trace_id": current_trace_id(), "proposed_in": a.get("trace_id"),
                         "action_id": action_id, "session": a["session_id"], "customer": caller.customer_id,
                         "tool": a["tool"], "input": a["args"], "decision": "declined"})
        METRICS.actions.labels(a["tool"], "declined").inc()
        log.info("action declined", extra={"fields": {"event": "action", "tool": a["tool"], "decision": "declined",
                                                      "proposed_in": a.get("trace_id")}})
        return ActionResult(action_id=action_id, status="declined")

    @app.post("/v1/sessions/{session_id}/handoff", status_code=202, response_model=JobOut,
              responses={404: {"model": ErrorOut}})
    async def handoff(body: HandoffRequest | None = None, session_id: str = Path(pattern=SESSION_ID),
                      caller: Caller = Depends(within_budget), rt: Runtime = Depends(get_runtime)):
        """The conversation goes to a person. The answer comes at once (202); the ticket is made by the worker:
        follow status_url. The same conversation in the same state gives the same job (no duplicate tickets)."""
        history = await rt.store.load_session(caller.customer_id, session_id)
        if history is None or not history.turns:
            raise ApiError(404, "session_not_found", "no such conversation, or it has no messages yet")
        job_id = f"handoff-{session_id}-{len(history.turns)}"
        await rt.store.r.set(JOB_OWNER.format(job_id), caller.customer_id, ex=2 * 24 * 3600)
        await rt.jobs.enqueue_job("handoff", session_id, caller.customer_id, caller.key_id,
                                  mask_text(body.reason) if body and body.reason else None,
                                  trace_id=current_trace_id(), _job_id=job_id)   # None if it is already there
        log.info("handoff queued", extra={"fields": {"event": "handoff", "job_id": job_id, "session": session_id}})
        return JobOut(job_id=job_id, status="queued", status_url=f"/v1/jobs/{job_id}")

    @app.get("/v1/jobs/{job_id}", response_model=JobOut, responses={404: {"model": ErrorOut}})
    async def job_status(job_id: str = Path(pattern=JOB_ID), caller: Caller = Depends(current_caller),
                         rt: Runtime = Depends(get_runtime)):
        from arq.jobs import Job, JobStatus
        if await rt.store.r.get(JOB_OWNER.format(job_id)) != caller.customer_id:
            raise ApiError(404, "job_not_found", "no such job")
        job = Job(job_id, rt.jobs)
        status = await job.status()
        if status in (JobStatus.queued, JobStatus.deferred):
            return JobOut(job_id=job_id, status="queued")
        if status == JobStatus.in_progress:
            return JobOut(job_id=job_id, status="in_progress")
        if status == JobStatus.not_found:
            return JobOut(job_id=job_id, status="not_found")
        info = await job.result_info()
        if info.success:
            return JobOut(job_id=job_id, status="complete", result=info.result)
        return JobOut(job_id=job_id, status="failed", error=f"{type(info.result).__name__}: {info.result}"[:300])

    return app
