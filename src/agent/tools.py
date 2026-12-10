"""Tool registry: one place where every tool call goes through the same checks.

For each call, in this order:
1. the arguments are validated against the tool's schema; an error goes back to the model as text it can act on
   (fix the call, or ask the customer for a missing value);
2. a tool with a side effect runs only after a human confirms it: `ctx.confirm` is a callback to the person, not
   to the model, and without a "yes" the tool is not executed (the check is here, in code, not in a prompt). The
   callback may also answer PENDING: the person confirms later, outside this request (the HTTP API's confirm
   endpoint runs the action then), and the model is told that nothing has been done yet;
3. the call runs with a timeout; injected faults (FAULTS) wrap it;
4. a safe (read-only) call is retried with backoff after a timeout, 429 or 503; a call with a side effect is not;
5. the response is validated against the tool's response schema: a changed format is an error recorded in the
   trace, never a silent None in the answer.

Every attempt, retry and error is recorded in `ToolResult.events` for the trace.
"""

import asyncio
import json
import random
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from pydantic import BaseModel, ValidationError

from . import config as C
from .faults import Faults, InjectedError, ServiceUnavailable


# ---------------------------------------------------------------- errors a tool may raise
PENDING = "pending"     # a confirm callback's answer: the person will confirm later, outside this request


class ToolFailure(Exception):
    """The service answered with a definite refusal (access_denied, not_found ...): not retried, passed to the model."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class ToolArgumentError(ToolFailure):
    """The arguments passed the schema but the service rejected them (an item that is not in the order ...)."""

    def __init__(self, message: str):
        super().__init__("invalid_arguments", message)


HINTS = {
    "invalid_arguments": "Fix the arguments and call the tool again, or ask the customer for the missing information.",
    "service_unavailable": "Do not call this tool again now. Tell the customer the service is unavailable at the "
                           "moment and that you cannot check it; do not guess the data.",
    "bad_response": "The service answered in an unexpected format, so the data cannot be used. Tell the customer you "
                    "cannot check this right now; do not guess the data.",
    "tool_error": "The tool failed. Do not guess its result; tell the customer you cannot do this right now.",
    "access_denied": "Tell the customer you cannot show it in this conversation and why. Do not try to get it in "
                     "another way.",
    "declined": "The customer did not confirm, so nothing was done. Do not call the tool again unless the customer "
                "asks for it again.",
    "awaiting_confirmation": "Nothing has been created yet. The customer sees a confirmation button for exactly this "
                             "action in the app. Tell them briefly what will be created and ask them to press the "
                             "button to create it. Do not describe it as already created, prepared, formed or done "
                             "in any words, and do not call the tool again.",
    "return_window_over": "Nothing was created: the return window for this order is over. Tell the customer, with "
                          "the dates. If the item is faulty or arrived damaged, the warranty or damage rules apply "
                          "instead.",
    "unknown_tool": "Use only the tools you have.",
}


@dataclass
class Context:
    """What a tool call may know about the conversation. The customer comes from the session, not from the model."""
    customer_id: str | None
    confirm: Callable[[str, dict], Awaitable[bool | str]] | None = None   # asks the human (True/False/PENDING);
    # None = nobody to ask
    faults: Faults = field(default_factory=Faults)
    spent_usd: float = 0.0             # money spent inside tools (query translation in search), for the budget
    action: str | None = None          # the side-effect tool being confirmed right now (set by the registry)
    stages: dict | None = None         # timings a tool reports for its last call (search: translate, rerank ...)
    guardrail: list[dict] = field(default_factory=list)   # what a guardrail changed in its last call (for the trace)


@dataclass
class Tool:
    name: str
    description: str
    handler: Callable[[BaseModel | dict, Context], Awaitable[Any]]
    args_model: type[BaseModel] | None = None     # None: arguments are validated by the service (MCP tools)
    input_schema: dict | None = None              # what the model sees; default: args_model's JSON schema
    output_model: type[BaseModel] | None = None
    safe: bool = True                             # read-only: may be retried
    side_effect: bool = False                     # changes something outside the conversation: needs a human "yes"
    describe_action: Callable[[BaseModel], str] | None = None   # text of the confirmation question

    def schema(self) -> dict:
        """Definition for the model (Anthropic tool format)."""
        schema = self.input_schema or self.args_model.model_json_schema()
        return {"name": self.name, "description": self.description, "input_schema": schema}


@dataclass
class ToolResult:
    name: str
    ok: bool
    content: str                      # what the model reads
    data: Any = None
    error: str | None = None          # error code
    attempts: int = 0
    executed: bool = False            # False for a side-effect tool that was not confirmed
    events: list[dict] = field(default_factory=list)
    ms: int = 0
    stages: dict | None = None        # inside the tool, e.g. {"translate_ms": ..., "rerank_ms": ...}
    guardrail: list[dict] = field(default_factory=list)   # e.g. instructions cut out of a document (search)

    def to_trace(self) -> dict:
        out = {"tool": self.name, "ok": self.ok, "error": self.error, "attempts": self.attempts,
               "executed": self.executed, "events": self.events, "ms": self.ms, "content": self.content[:2000]}
        if self.stages:
            out["stages"] = self.stages
        if isinstance(self.data, dict) and isinstance(self.data.get("results"), list):   # which documents it saw
            out["sources"] = [p.get("source_id") for p in self.data["results"]]
            scores = [p["score"] for p in self.data["results"] if isinstance(p.get("score"), (int, float))]
            out["best_score"] = max(scores) if scores else None      # the reranker's: did the search find anything
        return out


def error_text(code: str, message: str) -> str:
    return f"ERROR {code}: {message}\n{HINTS.get(code, '')}".strip()


def validation_message(e: ValidationError) -> tuple[str, list[str]]:
    missing = [".".join(map(str, err["loc"])) for err in e.errors() if err["type"] == "missing"]
    problems = [f"{'.'.join(map(str, err['loc'])) or 'arguments'}: {err['msg']}" for err in e.errors()
                if err["type"] != "missing"]
    parts = []
    if missing:
        parts.append(f"missing required values: {', '.join(missing)} (ask the customer for them, do not guess)")
    if problems:
        parts.append("; ".join(problems))
    return "; ".join(parts), missing


class ToolRegistry:
    def __init__(self, tools: list[Tool] | None = None):
        self.tools: dict[str, Tool] = {}
        for t in tools or []:
            self.add(t)

    def add(self, tool: Tool) -> None:
        self.tools[tool.name] = tool

    def schemas(self) -> list[dict]:
        return [t.schema() for t in self.tools.values()]

    async def execute(self, name: str, args: dict, ctx: Context) -> ToolResult:
        started = time.perf_counter()
        ctx.stages, ctx.guardrail = None, []
        res = await self._execute(name, args or {}, ctx)
        res.ms = round((time.perf_counter() - started) * 1000)
        res.stages, ctx.stages = ctx.stages, None
        res.guardrail, ctx.guardrail = ctx.guardrail, []
        return res

    async def _execute(self, name: str, args: dict, ctx: Context) -> ToolResult:
        tool = self.tools.get(name)
        if tool is None:
            return ToolResult(name, False, error_text("unknown_tool", f"there is no tool {name!r}"), error="unknown_tool")

        # 1. arguments
        parsed: BaseModel | dict = args
        if tool.args_model:
            try:
                parsed = tool.args_model.model_validate(args)
            except ValidationError as e:
                message, missing = validation_message(e)
                return ToolResult(name, False, error_text("invalid_arguments", message), error="invalid_arguments",
                                  events=[{"event": "invalid_arguments", "missing": missing, "detail": message}])

        # 2. a human confirms a side effect (in code; the model cannot answer for the human)
        events: list[dict] = []
        if tool.side_effect:
            question = tool.describe_action(parsed) if tool.describe_action else f"{name}({args})"
            ctx.action = name
            answer = await ctx.confirm(question, parsed.model_dump(mode="json") if isinstance(parsed, BaseModel)
                                       else args) if ctx.confirm else False
            if answer == PENDING:
                events.append({"event": "confirmation", "question": question, "approved": None, "pending": True})
                return ToolResult(name, False, error_text("awaiting_confirmation", "waiting for the customer's "
                                                          "confirmation in the app"),
                                  error="awaiting_confirmation", events=events)
            approved = answer is True
            events.append({"event": "confirmation", "question": question, "approved": approved})
            if not approved:
                return ToolResult(name, False, error_text("declined", "the customer did not confirm the action"),
                                  error="declined", events=events)

        # 3-5. run, retry safe calls, check the response
        timeout = C.CALL_TIMEOUT.get(name, C.CALL_TIMEOUT["default"])
        attempts_allowed = 1 + (C.RETRIES if tool.safe else 0)
        last = ""
        for attempt in range(1, attempts_allowed + 1):
            try:
                async def run():
                    await ctx.faults.before(name, timeout, C.FAULT_TIMEOUT_DELAY)
                    return await tool.handler(parsed, ctx)
                data = await asyncio.wait_for(run(), timeout)
            except (asyncio.TimeoutError, ServiceUnavailable) as e:
                last = f"timeout after {timeout:g} s" if isinstance(e, asyncio.TimeoutError) else str(e)
                retry_after = getattr(e, "retry_after", None)
                events.append({"event": "attempt_failed", "attempt": attempt, "reason": last})
                if attempt < attempts_allowed:
                    delay = retry_after or min(C.BACKOFF_MAX, C.BACKOFF_BASE * 2 ** (attempt - 1))
                    delay *= 1 + random.uniform(0, 0.1)
                    events.append({"event": "retry", "after_s": round(delay, 2)})
                    await asyncio.sleep(delay)
                    continue
                note = "" if tool.safe else " (not retried: the tool has a side effect)"
                msg = f"{name} did not answer after {attempt} attempt(s): {last}{note}"
                return ToolResult(name, False, error_text("service_unavailable", msg), error="service_unavailable",
                                  attempts=attempt, events=events, executed=tool.side_effect)
            except ToolFailure as e:
                events.append({"event": "failure", "code": e.code, "detail": str(e)})
                return ToolResult(name, False, error_text(e.code, str(e)), error=e.code, attempts=attempt,
                                  events=events, executed=tool.side_effect)
            except (InjectedError, Exception) as e:   # noqa: BLE001 - an exception must not stop the agent
                events.append({"event": "exception", "type": type(e).__name__, "detail": str(e)[:300]})
                return ToolResult(name, False, error_text("tool_error", f"{type(e).__name__}: {e}"),
                                  error="tool_error", attempts=attempt, events=events, executed=tool.side_effect)

            data = ctx.faults.after(name, data)
            if tool.output_model:
                try:
                    data = tool.output_model.model_validate(data).model_dump(mode="json")
                except ValidationError as e:
                    detail = "; ".join(f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()[:5])
                    events.append({"event": "bad_response", "detail": detail,
                                   "received_keys": sorted(data) if isinstance(data, dict) else type(data).__name__})
                    return ToolResult(name, False, error_text("bad_response", f"{name}: {detail}"),
                                      error="bad_response", attempts=attempt, events=events,
                                      executed=tool.side_effect)
            return ToolResult(name, True, json.dumps(data, ensure_ascii=False), data=data, attempts=attempt,
                              events=events, executed=True)
        raise AssertionError("unreachable")
