"""GET /metrics: the service's state in the Prometheus text format, four signals.

    latency           support_http_request_seconds{method,route}, support_turn_seconds{cached},
                      support_stream_first_text_seconds, support_model_call_seconds, support_tool_call_seconds{tool}
    traffic, errors   support_http_requests_total{method,route,status}, support_api_errors_total{error},
                      support_turns_total{stop,cached}, support_tool_calls_total{tool,outcome},
                      support_model_errors_total{kind} (429, 5xx, timeout, connection, 4xx, other),
                      support_doc_turns_total{found}: turns that searched the documents, found=no when no search
                      scored above block 2's "I don't know" threshold (the share of "don't know" answers)
    cost              support_model_cost_usd_total, support_model_tokens_total{direction},
                      support_cache_lookups_total{result}, support_budget_used_max_ratio (read from Redis)
    quality, safety   support_guardrail_events_total{check,action}, support_actions_total{tool,decision}
    alerts            support_alert_firing{alert}: 1 while a rule of src/api/alerts.yaml fires (src/api/alerts.py)

The background worker is another process: its jobs are counted in Redis (es:jobs:count, written by the worker) and
read here at each scrape, with the length of the job queue and of the operators' queue.

Labels are routes (templates, not paths with ids), stop reasons, tool names and error codes only: never a customer,
a session or any text, so the metrics carry no personal data and their number stays fixed. The counters live in the
process (one API worker, src/api/__main__.py); a restart starts them from zero, which Prometheus handles as a reset.
"""

import datetime as dt

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
JOBS_COUNT = "es:jobs:count"            # hash "<job>:<status>" -> count, written by the worker
OPERATOR_QUEUE = "es:operator_queue"
ARQ_QUEUE = "arq:queue"
SECONDS = (0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 8, 12, 18, 25, 30, 45, 60, 90)


class Metrics:
    def __init__(self):
        r = self.registry = CollectorRegistry()
        # ---- latency
        self.http_seconds = Histogram("support_http_request_seconds", "HTTP request time, to the last byte",
                                      ["method", "route"], buckets=SECONDS, registry=r)
        self.turn_seconds = Histogram("support_turn_seconds", "one turn of the agent, server side",
                                      ["cached"], buckets=SECONDS, registry=r)
        self.first_text = Histogram("support_stream_first_text_seconds",
                                    "stream: from the request to the first piece of the answer", buckets=SECONDS,
                                    registry=r)
        self.model_seconds = Histogram("support_model_call_seconds", "one call of the model", buckets=SECONDS,
                                       registry=r)
        self.tool_seconds = Histogram("support_tool_call_seconds", "one tool call", ["tool"], buckets=SECONDS,
                                      registry=r)
        # ---- traffic and errors
        self.http_requests = Counter("support_http_requests_total", "HTTP requests", ["method", "route", "status"],
                                     registry=r)
        self.api_errors = Counter("support_api_errors_total", "error answers by code (401, 404, 409, 429, 5xx ...)",
                                  ["error"], registry=r)
        self.turns = Counter("support_turns_total", "agent turns by why they stopped", ["stop", "cached"],
                             registry=r)
        self.tool_calls = Counter("support_tool_calls_total", "tool calls: ok or the error code", ["tool", "outcome"],
                                  registry=r)
        self.model_errors = Counter("support_model_errors_total", "model calls that failed, after the SDK's retries: "
                                    "429, 5xx, timeout, connection, 4xx, other", ["kind"], registry=r)
        self.doc_turns = Counter("support_doc_turns_total", "turns that searched the documents; found=no: no search "
                                 "scored above the I-don't-know threshold of block 2 (MIN_RERANK_SCORE)", ["found"],
                                 registry=r)
        # ---- cost
        self.cost = Counter("support_model_cost_usd_total", "model spend of chat turns, USD", registry=r)
        self.tokens = Counter("support_model_tokens_total", "model tokens of chat turns", ["direction"], registry=r)
        self.cache = Counter("support_cache_lookups_total", "answer cache: hit, miss (looked up, not found)",
                             ["result"], registry=r)
        # ---- quality and safety
        self.guardrails = Counter("support_guardrail_events_total", "guardrail interventions",
                                  ["check", "action"], registry=r)
        self.actions = Counter("support_actions_total", "actions with a side effect: proposed, confirmed (done or "
                                                        "failed), declined", ["tool", "decision"], registry=r)
        self.alert_firing = Gauge("support_alert_firing", "1 while the alert fires (src/api/alerts.yaml)", ["alert"],
                                  registry=r)
        self.up = Gauge("support_up", "1 while the process serves", registry=r)
        self.up.set(1)

    # ---------------------------------------------------------------- recording
    def observe_http(self, method: str, route: str, status: int, seconds: float) -> None:
        self.http_requests.labels(method, route, str(status)).inc()
        self.http_seconds.labels(method, route).observe(seconds)

    def observe_turn(self, trace: dict, cached: bool) -> None:
        """From the agent's trace of one turn (src/agent/agent.py): stop, cost, model and tool calls, guardrails."""
        c = "true" if cached else "false"
        self.turns.labels(trace.get("stop") or "unknown", c).inc()
        self.turn_seconds.labels(c).observe(float(trace.get("seconds") or 0.0))
        if cached:
            return
        self.cost.inc(max(0.0, float(trace.get("cost_usd") or 0.0)))
        self.tokens.labels("input").inc(int(trace.get("input_tokens") or 0))
        self.tokens.labels("output").inc(int(trace.get("output_tokens") or 0))
        best: list[float | None] = []         # the best reranker score of each document search of the turn
        for e in trace.get("events", []):
            kind = e.get("type")
            if kind == "model_call":
                if e.get("error"):
                    self.model_errors.labels(e.get("kind") or ("timeout" if e["error"] == "timeout" else "other")).inc()
                elif "ms" in e:
                    self.model_seconds.observe(e["ms"] / 1000)
            elif kind == "tool":
                tool = e.get("tool") or "unknown"
                self.tool_calls.labels(tool, "ok" if e.get("ok") else (e.get("error") or "error")).inc()
                if "ms" in e:
                    self.tool_seconds.labels(tool).observe(e["ms"] / 1000)
                if tool == "search_docs" and e.get("ok"):
                    best.append(e.get("best_score"))
            elif kind == "guardrail":
                check = e.get("check") or "unknown"
                self.guardrails.labels(check, e.get("action") or "unknown").inc()
        if best:
            from src.rag.config import MIN_RERANK_SCORE
            found = any(b is not None and b >= MIN_RERANK_SCORE for b in best)
            self.doc_turns.labels("yes" if found else "no").inc()

    # ---------------------------------------------------------------- the page
    async def render(self, store=None, jobs=None, limits=None) -> bytes:
        """The process's metrics, then what is read from Redis now (the worker's jobs, the queues, the budgets)."""
        out = generate_latest(self.registry)
        if store is None:
            return out
        extra = CollectorRegistry()
        extra.register(_Snapshot(await _read_redis(store, jobs, limits)))
        return out + generate_latest(extra)


async def _read_redis(store, jobs, limits) -> dict:
    r = store.r
    snap = {"jobs": await r.hgetall(JOBS_COUNT), "operator_queue": await r.llen(OPERATOR_QUEUE),
            "job_queue": await (jobs or r).zcard(ARQ_QUEUE), "budget_ratio": 0.0}
    if limits is not None:
        snap["budget_ratio"] = await budget_used_max_ratio(store, limits)
    return snap


async def budget_used_max_ratio(store, limits) -> float:
    """Today's spend of the API key closest to its daily budget, as a share of it (money or tokens)."""
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    ratio = 0.0
    async for k in store.r.scan_iter(match=f"es:spend:*:{today}", count=200):
        h = await store.r.hgetall(k)
        ratio = max(ratio, float(h.get("usd", 0)) / limits.daily_usd if limits.daily_usd else 0.0,
                    int(h.get("tokens", 0)) / limits.daily_tokens if limits.daily_tokens else 0.0)
    return ratio


class _Snapshot:
    def __init__(self, snap: dict):
        self.snap = snap

    def collect(self):
        jobs = CounterMetricFamily("support_jobs", "background jobs finished, by the worker (from Redis)",
                                   labels=["job", "status"])
        for key, n in sorted(self.snap["jobs"].items()):
            job, _, status = key.partition(":")
            jobs.add_metric([job, status], float(n))
        yield jobs
        yield GaugeMetricFamily("support_job_queue_length", "jobs waiting for the worker", self.snap["job_queue"])
        yield GaugeMetricFamily("support_operator_queue_length", "tickets waiting for an operator",
                                self.snap["operator_queue"])
        yield GaugeMetricFamily("support_budget_used_max_ratio", "today's spend of the API key closest to its daily "
                                                                 "budget, as a share of it (money or tokens)",
                                self.snap["budget_ratio"])


METRICS = Metrics()
