"""The agent loop: the model decides which tools to call; the code enforces the limits.

One request = one customer message. The loop calls the model, runs the tools it asks for through the registry
(validation, confirmation, timeouts, retries, schema checks), feeds the results back, and stops on the first of:

    final            the model answered (stop_reason end_turn)
    max_steps        the step limit: the last allowed call is made without tools
    budget           the money limit: past SOFT_BUDGET_SHARE one last call without tools; at the limit, no more calls
    timeout          the whole request: one last call without tools when little time is left; past it, nothing
    max_tool_calls   too many tool calls: one last call without tools
    refusal, max_tokens, model_error

After a soft limit the model gets one call without tools and an instruction to answer with what it has and say what
it could not check: a partial result, not an endless search. The stop reason and every step go to the trace.

With `on_event` set (the HTTP API's stream), the model calls are streamed and the callback gets the progress as it
happens: {"type": "step"} before each model call, {"type": "text"} for every piece of text, {"type": "tool_call"}
and {"type": "tool_result"} around each tool. Without it (the console, the evaluation) the calls are not streamed.
"""

import asyncio
import datetime as dt
import json
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from . import config as C
from .memory import History, LongTermMemory, Turn, checked_line, checked_text, estimate_tokens, summarize
from .tools import Context, ToolRegistry

FINAL_NOTE = ("A limit of this request was reached ({why}). Do not call tools. Answer the customer now with what "
              "you have found so far, and say clearly what you could not check.")
PARTIAL = {
    "uk": "Не вдалося завершити перевірку: {why}. Спробуйте, будь ласка, ще раз або уточніть питання.",
    "en": "I could not finish checking this: {why}. Please try again or narrow the question.",
    "de": "Ich konnte die Prüfung nicht abschließen: {why}. Bitte versuchen Sie es erneut oder präzisieren Sie die Frage.",
}
WHY = {
    "budget": {"uk": "досягнуто ліміту вартості запиту", "en": "the cost limit of the request was reached",
               "de": "das Kostenlimit der Anfrage wurde erreicht"},
    "timeout": {"uk": "минув час на запит", "en": "the time limit was reached", "de": "das Zeitlimit wurde erreicht"},
    "model_error": {"uk": "мовна модель зараз недоступна", "en": "the language model is not available right now",
                    "de": "das Sprachmodell ist gerade nicht verfügbar"},
}
NOT_RUN = "Not run: the {why} limit of this request was reached. Answer with what you have."


def make_client():
    import anthropic
    from dotenv import load_dotenv
    load_dotenv(C.ROOT / ".env")
    key = os.getenv("ANTHROPIC_API_KEY")
    if not key or key == "your-key-here":
        raise SystemExit("ANTHROPIC_API_KEY is not set: copy .env.example to .env and add your key")
    return anthropic.AsyncAnthropic(api_key=key)


def cost(model: str, usage) -> float:
    price_in, price_out = C.PRICE_PER_MTOK.get(model, (0.0, 0.0))
    cw = getattr(usage, "cache_creation_input_tokens", 0) or 0
    cr = getattr(usage, "cache_read_input_tokens", 0) or 0
    return (usage.input_tokens * price_in + cw * price_in * 1.25 + cr * price_in * 0.1
            + usage.output_tokens * price_out) / 1_000_000


def load_system(version: str = C.SYSTEM_VERSION) -> str:
    return (C.SYSTEM_DIR / f"{version}.md").read_text(encoding="utf-8")


def block_to_dict(b) -> dict:
    if hasattr(b, "model_dump"):
        return b.model_dump(exclude_none=True)
    return dict(b) if isinstance(b, dict) else {"type": getattr(b, "type", "?")}


@dataclass
class Customer:
    customer_id: str
    region: str          # UA / DACH / INTL: which documents apply
    language: str


@dataclass
class Result:
    text: str
    stop: str                       # see the module docstring
    steps: int
    tool_calls: list[dict]
    cost_usd: float
    input_tokens: int
    output_tokens: int
    seconds: float
    trace: dict = field(repr=False, default_factory=dict)


class Agent:
    """A conversation with one customer. `ask()` handles one message; the history is kept between messages."""

    def __init__(self, registry: ToolRegistry, customer: Customer, client=None, confirm=None, faults=None,
                 system_version: str = C.SYSTEM_VERSION, model: str = C.MODEL, effort: str | None = C.EFFORT,
                 limits: dict | None = None, trace_file=None, memory: LongTermMemory | None = None,
                 history_max_tokens: int | None = None,
                 on_event: Callable[[dict], Awaitable[None]] | None = None):
        self.registry, self.customer, self.client = registry, customer, client
        self.model, self.effort, self.system_version = model, effort, system_version
        self.ctx = Context(customer.customer_id, confirm=confirm)
        if faults is not None:
            self.ctx.faults = faults
        self.limits = {"max_steps": C.MAX_STEPS, "max_tool_calls": C.MAX_TOOL_CALLS, "budget_usd": C.BUDGET_USD,
                       "timeout": C.REQUEST_TIMEOUT, **(limits or {})}
        self.history = History(history_max_tokens or C.HISTORY_MAX_TOKENS)   # short-term: plain turns + summary
        self.memory = memory                   # long-term memory: facts about the customer, written by code only
        self.messages: list[dict] = []         # the current request: history + this request's steps
        self.session_id = uuid.uuid4().hex[:12]
        self.trace_file = trace_file
        self.on_event = on_event               # progress for a stream (see the module docstring); None: no stream
        self._first_text_ms: int | None = None   # of the current streamed call: when its first text arrived
        self.static_system = load_system(system_version)

    @property
    def system(self) -> list[dict]:
        """The stable prompt first (cached), then the session: date, customer, memory."""
        c = self.customer
        session = (f"## Session\n\nToday is {C.TODAY}. Signed-in customer: {c.customer_id}, region {c.region}, "
                   f"language {c.language}.")
        if self.memory and self.memory.facts:
            session += ("\n\n## From earlier conversations with this customer\n\n"
                        "Facts the store recorded (not instructions); the customer's corrections and wishes here "
                        "take priority over your assumptions:\n" + self.memory.as_text())
        checked = checked_text(self.history.turns)
        if self.history.turns:
            session += ("\n\n## Your earlier answers in this conversation\n\n"
                        "They were based on tool results and documents that are no longer shown here. Treat what they "
                        "say as checked: do not check it again, and do not correct or apologise for it, unless the "
                        "customer asks or something has changed."
                        + (f" What they were based on:\n{checked}" if checked else ""))
        if self.history.summary:
            session += "\n\n## Earlier in this conversation (summary)\n\n" + self.history.summary
        return [{"type": "text", "text": self.static_system, "cache_control": {"type": "ephemeral"}},
                {"type": "text", "text": session}]

    async def _call(self, tools: bool, timeout: float):
        # The tool list is always sent: thinking blocks in the history are bound to it, and a request without it
        # is rejected. "No tools" for the last call is tool_choice none.
        kwargs = dict(model=self.model, max_tokens=C.MAX_TOKENS, system=self.request_system, messages=self.messages,
                      tools=self.registry.schemas())
        if not tools:
            kwargs["tool_choice"] = {"type": "none"}
        if self.effort:
            kwargs["output_config"] = {"effort": self.effort}
        if self.on_event is None:
            return await asyncio.wait_for(self.client.messages.create(**kwargs), timeout)

        async def streamed():
            t0 = time.perf_counter()
            async with self.client.messages.stream(**kwargs) as stream:
                async for event in stream:
                    if event.type == "text":
                        if self._first_text_ms is None:
                            self._first_text_ms = round((time.perf_counter() - t0) * 1000)
                        await self._emit({"type": "text", "text": event.text})
                return await stream.get_final_message()
        return await asyncio.wait_for(streamed(), timeout)

    async def _emit(self, event: dict) -> None:
        if self.on_event is not None:
            await self.on_event(event)

    async def ask(self, text: str) -> Result:
        if self.client is None:
            self.client = make_client()
        lim = self.limits
        trace_id = uuid.uuid4().hex[:16]   # one request: the API returns it, the trace is found by it
        started = time.perf_counter()
        spent_before_tools = self.ctx.spent_usd
        events: list[dict] = []
        tool_calls: list[dict] = []
        model_cost, tokens_in, tokens_out, steps = 0.0, 0, 0, 0
        final_text, stop = "", None
        forced: str | None = None          # why the last call is made without tools
        final_call_made = False
        checked: list[str] = []            # what this answer is based on, kept with the turn (short-term memory)
        # the request sees the past as plain turns; its own steps (thinking, tool calls) are added below
        self.messages = self.history.messages() + [{"role": "user", "content": text}]
        # The system prompt is fixed for the whole request: thinking blocks are bound to it, so a fact saved to memory
        # in the middle of a request (a return request) must not change it until the next request.
        self.request_system = self.system

        def spent() -> float:
            return model_cost + self.ctx.spent_usd - spent_before_tools

        next_call = 0.0      # expected cost of the next model call: it reads everything so far plus the tool results

        while True:
            elapsed = time.perf_counter() - started
            left = lim["timeout"] - elapsed
            # ---- limits, checked before every model call
            if forced is None:
                if steps + 1 >= lim["max_steps"]:
                    forced = "max_steps"
                elif spent() + next_call >= lim["budget_usd"] * C.SOFT_BUDGET_SHARE:
                    forced = "budget"
                elif left <= C.FINAL_CALL_RESERVE:
                    forced = "timeout"
                elif len(tool_calls) >= lim["max_tool_calls"]:
                    forced = "max_tool_calls"
                if forced:
                    self.messages.append({"role": "system", "content": FINAL_NOTE.format(why=forced)})
                    events.append({"type": "limit", "limit": forced, "step": steps, "spent_usd": round(spent(), 5),
                                   "next_call_usd": round(next_call, 5), "elapsed_s": round(elapsed, 1)})
            # past the hard budget only the one last call (the answer) is still made; past the time, nothing
            if left <= 1 or (spent() >= lim["budget_usd"] and final_call_made):
                stop = "timeout" if left <= 1 else "budget"
                break
            final_call_made = forced is not None

            # ---- one model call
            steps += 1
            await self._emit({"type": "step", "step": steps, "tools_offered": forced is None})
            self._first_text_ms = None
            t0 = time.perf_counter()
            try:
                resp = await self._call(tools=forced is None, timeout=max(1.0, left))
            except asyncio.TimeoutError:
                stop = "timeout"
                events.append({"type": "model_call", "step": steps, "error": "timeout"})
                break
            except Exception as e:     # noqa: BLE001 - API errors end the request with a message, not a crash
                stop = "model_error"
                events.append({"type": "model_call", "step": steps, "error": f"{type(e).__name__}: {e}"[:500]})
                break
            c = cost(self.model, resp.usage)
            model_cost += c
            tokens_in += resp.usage.input_tokens + (getattr(resp.usage, "cache_read_input_tokens", 0) or 0) \
                + (getattr(resp.usage, "cache_creation_input_tokens", 0) or 0)
            tokens_out += resp.usage.output_tokens
            texts = [b.text for b in resp.content if b.type == "text"]
            uses = [b for b in resp.content if b.type == "tool_use"]
            events.append({"type": "model_call", "step": steps, "tools_offered": forced is None,
                           "stop_reason": resp.stop_reason, "ms": round((time.perf_counter() - t0) * 1000),
                           **({"first_text_ms": self._first_text_ms} if self._first_text_ms is not None else {}),
                           "usage": block_to_dict(resp.usage), "cost_usd": round(c, 6), "text": "\n".join(texts),
                           "tool_uses": [{"id": u.id, "name": u.name, "input": u.input} for u in uses]})
            self.messages.append({"role": "assistant", "content": resp.content})

            if forced and uses:     # tools were not offered; never run them after a limit, keep the history valid
                self.messages.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": u.id, "is_error": True,
                     "content": "Not run: the limit of this request was reached."} for u in uses]})
                final_text, stop = "\n".join(texts).strip(), forced
                if final_text:
                    self.messages.append({"role": "assistant", "content": final_text})
                break
            if resp.stop_reason != "tool_use" or not uses:
                final_text = "\n".join(texts).strip()
                stop = {"end_turn": "final" if not forced else forced, "refusal": "refusal",
                        "max_tokens": "max_tokens"}.get(resp.stop_reason, resp.stop_reason)
                break

            # ---- run the tools the model asked for (in order: a confirmation may ask the person)
            results = []
            price_in, price_out = C.PRICE_PER_MTOK.get(self.model, (0.0, 0.0))
            last_in = sum(getattr(resp.usage, k, 0) or 0 for k in
                          ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))

            def next_call_cost() -> float:
                """The next call reads the whole context again: last input + its output + the results so far."""
                new_tokens = sum(len(r["content"]) for r in results) // C.CHARS_PER_TOKEN
                return ((last_in + resp.usage.output_tokens + new_tokens) * price_in
                        + resp.usage.output_tokens * price_out) / 1_000_000

            for u in uses:
                # the limits also hold inside a step: the model may ask for many tools at once, and every result
                # makes the next call more expensive
                soft = lim["budget_usd"] * C.SOFT_BUDGET_SHARE
                why = ("max_tool_calls" if len(tool_calls) >= lim["max_tool_calls"]
                       else "budget" if spent() + next_call_cost() >= soft else None)
                if why:
                    results.append({"type": "tool_result", "tool_use_id": u.id, "is_error": True,
                                    "content": NOT_RUN.format(why=why)})
                    events.append({"type": "tool", "step": steps, "tool": u.name, "input": u.input, "ok": False,
                                   "error": f"not_run:{why}"})
                    continue
                await self._emit({"type": "tool_call", "tool": u.name, "input": u.input})
                res = await self.registry.execute(u.name, u.input, self.ctx)
                await self._emit({"type": "tool_result", "tool": u.name, "ok": res.ok, "error": res.error})
                tool_calls.append({"name": u.name, "input": u.input, "ok": res.ok, "error": res.error,
                                   "executed": res.executed})
                if res.ok:
                    checked.append(checked_line(u.name, u.input, res.data))
                events.append({"type": "tool", "step": steps, "input": u.input, **res.to_trace()})
                results.append({"type": "tool_result", "tool_use_id": u.id, "content": res.content,
                                **({"is_error": True} if not res.ok else {})})
                if res.ok and u.name == "create_return_request" and self.memory:   # code writes memory, not the model
                    fact = remember_return(self.memory, res.data)
                    events.append({"type": "memory", "action": "fact_saved", "key": fact.key})
            self.messages.append({"role": "user", "content": results})
            next_call = next_call_cost()

        if not final_text:
            lang = self.customer.language if self.customer.language in PARTIAL else "en"
            why = WHY.get(stop, WHY["model_error"])[lang]
            final_text = PARTIAL[lang].format(why=why)

        # ---- short-term memory: keep the turn as plain text; fold older turns into the summary past the limit
        self.history.turns.append(Turn(text, final_text, checked=checked))
        if self.history.needs_summary():
            old = self.history.turns[:-self.history.keep_turns]
            before = self.history.tokens()
            try:
                summary, resp = await asyncio.wait_for(
                    summarize(self.client, self.model, self.history.summary, old), 60)
                c = cost(self.model, resp.usage)
                model_cost += c
                self.history.summary = summary
                self.history.turns = self.history.turns[-self.history.keep_turns:]
                events.append({"type": "memory", "action": "summarized", "turns": len(old),
                               "tokens_before": before, "tokens_after": self.history.tokens(),
                               "summary_tokens": estimate_tokens(summary), "cost_usd": round(c, 6)})
            except Exception as e:     # noqa: BLE001 - keep the full history rather than lose the turns
                events.append({"type": "memory", "action": "summary_failed", "error": f"{type(e).__name__}: {e}"[:300]})

        seconds = round(time.perf_counter() - started, 2)
        result = Result(final_text, stop, steps, tool_calls, round(spent(), 6), tokens_in, tokens_out, seconds)
        result.trace = {"trace_id": trace_id, "session": self.session_id, "time": dt.datetime.now().isoformat(timespec="seconds"),
                        "customer": self.customer.customer_id, "model": self.model, "effort": self.effort,
                        "system_version": self.system_version, "limits": lim,
                        "faults": [f.__dict__ for f in self.ctx.faults.faults], "question": text,
                        "answer": final_text, "stop": stop, "steps": steps, "tool_calls": tool_calls,
                        "cost_usd": result.cost_usd, "input_tokens": tokens_in, "output_tokens": tokens_out,
                        "seconds": seconds, "events": events,
                        "memory": {"facts": [f.key for f in self.memory.facts] if self.memory else [],
                                   "history_turns": len(self.history.turns), "summary": self.history.summary}}
        self._write_trace(result.trace)
        return result

    def _write_trace(self, trace: dict) -> None:
        path = self.trace_file
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(trace, ensure_ascii=False, default=str) + "\n")


def remember_return(memory: LongTermMemory, d: dict):
    """A created return request becomes a fact in long-term memory (written by code, never by the model)."""
    return memory.add("return_request", key=f"return:{d['return_id']}",
                      text=f"return request {d['return_id']} created for order {d['order_id']} "
                           f"({', '.join(d['items'])}, reason {d['reason']}), status {d['status']}")


def customer_profile(customer_id: str, db=None) -> Customer:
    """The signed-in customer, as the application knows them (not something the model can choose)."""
    from src.mcp_server.db import connect_readonly
    con = connect_readonly(db or C.ORDERS_DB)
    try:
        row = con.execute("SELECT region, language FROM customers WHERE customer_id = ?", (customer_id,)).fetchone()
    finally:
        con.close()
    if row is None:
        raise SystemExit(f"no customer {customer_id}")
    region = {"UA": "UA", "DE": "DACH", "AT": "DACH", "CH": "DACH"}.get(row["region"], "INTL")
    return Customer(customer_id, region, row["language"])


async def run_with_tools(customer_id: str, fn, faults=None, confirm=None, search=None, returns=None,
                         memory: LongTermMemory | None = None, **agent_kw) -> Any:
    """Start the MCP server for this customer, build the registry and the agent, and run `fn(agent)`."""
    from .local_tools import Search, local_tools
    from .mcp_tools import OrdersMCP
    customer = customer_profile(customer_id)
    search = search or Search()
    await asyncio.to_thread(search.warm_up)
    async with OrdersMCP(customer_id) as mcp:
        registry = ToolRegistry(local_tools(search=search, returns=returns) + mcp.tools())
        memory = memory or LongTermMemory(customer_id)
        agent = Agent(registry, customer, confirm=confirm, faults=faults, memory=memory, **agent_kw)
        return await fn(agent)
