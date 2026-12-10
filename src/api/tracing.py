"""One trace_id per request, from the HTTP request to the worker, in every log line.

- The middleware gives each HTTP request a new trace_id (an incoming header is not trusted: a client could reuse
  another request's id). It is returned in the X-Trace-Id header and in the body of an error, and it is the id of the
  agent's trace in data/agent/traces/, so the response, the log lines and the trace are found by the same id.
- The id lives in a context variable: everything the request runs (the agent, the stream's task, log calls) sees it
  without passing it around. A background job gets it as an argument and sets it in the worker.
- Log lines are one JSON object each (time, level, logger, message, trace_id, extra fields), masked by
  src/guardrails/logs.py before they are written.
"""

import json
import logging
import sys
import time
import uuid
from contextvars import ContextVar

from src.guardrails.logs import MaskPersonalData

from .metrics import METRICS

HEADER = "X-Trace-Id"
TRACE_ID: ContextVar[str | None] = ContextVar("trace_id", default=None)
access_log = logging.getLogger("support_api.access")


def new_trace_id() -> str:
    return uuid.uuid4().hex[:16]


def current_trace_id() -> str | None:
    return TRACE_ID.get()


class TraceIdFilter(logging.Filter):
    """Puts the current trace_id on every record (a record that already has one keeps it)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, "trace_id", None) is None:
            record.trace_id = TRACE_ID.get()
        return True


class JsonFormatter(logging.Formatter):
    """One line of JSON per record. `extra={"fields": {...}}` adds fields (no personal data: ids, codes, numbers)."""

    def format(self, record: logging.LogRecord) -> str:
        out = {"time": self.formatTime(record, "%Y-%m-%dT%H:%M:%S") + f".{int(record.msecs):03d}",
               "level": record.levelname, "logger": record.name, "message": record.getMessage(),
               "trace_id": getattr(record, "trace_id", None)}
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            out.update({k: v for k, v in fields.items() if k not in out})
        if record.exc_info and not record.exc_text:
            record.exc_text = self.formatException(record.exc_info)
        if record.exc_text:
            out["exception"] = record.exc_text
        return json.dumps(out, ensure_ascii=False, default=str)


def json_handler(stream=None) -> logging.Handler:
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.addFilter(TraceIdFilter())
    handler.addFilter(MaskPersonalData())      # masks the message and the exception before the formatter sees them
    handler.setFormatter(JsonFormatter())
    return handler


def setup_logging(level: int = logging.INFO) -> None:
    """The root logger writes JSON lines to stdout; uvicorn's and arq's loggers pass their records up to it."""
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    root.addHandler(json_handler())
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "arq", "arq.worker", "arq.jobs"):
        lg = logging.getLogger(name)
        for h in list(lg.handlers):
            lg.removeHandler(h)
        lg.propagate = True
    # arq's INFO line for each job prints the job's arguments (a handoff's are the session, the customer and the
    # customer's own reason): the worker writes its own job lines (src/api/worker.py) instead. arq's warnings and
    # errors still come through.
    logging.getLogger("arq.worker").setLevel(logging.WARNING)


class TraceMiddleware:
    """ASGI middleware: a trace_id for each HTTP request, the X-Trace-Id header, one access log line."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        trace_id = new_trace_id()
        TRACE_ID.set(trace_id)        # not reset afterwards: the error handler outside this middleware still reads it
        started, status = time.perf_counter(), 500

        async def send_with_id(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message.setdefault("headers", [])
                message["headers"] = [*message["headers"], (HEADER.lower().encode(), trace_id.encode())]
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            route = getattr(scope.get("route"), "path", None) or "unmatched"   # the template: no ids in a label
            METRICS.observe_http(scope.get("method", ""), route, status, time.perf_counter() - started)
            access_log.info("%s %s %s", scope.get("method"), scope.get("path"), status,
                            extra={"fields": {"method": scope.get("method"), "path": scope.get("path"),
                                              "status": status,
                                              "ms": round((time.perf_counter() - started) * 1000)}})
