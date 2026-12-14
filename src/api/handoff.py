"""Handoff to a human operator: a background job.

When the agent cannot help (or the customer asks for a person), the client calls
POST /v1/sessions/{id}/handoff. The API answers 202 with a job id at once; the worker (src/api/worker.py) then

  1. reads the conversation from Redis;
  2. turns the customer's messages into a structured ticket with block 1's extraction: the same model, prompt
     (prompts/v2.md, the best configuration of block 1) and schema (src/schema.py TicketExtraction);
  3. puts the ticket into the operators' queue (Redis list es:operator_queue), with the whole conversation attached
     for the operator.

The job is safe to run twice: the ticket id is the job id, and a ticket is queued only once (SET NX). That matters
because arq re-runs a job whose worker died in the middle (up to max_tries).
"""

import datetime as dt
import json

from pydantic import ValidationError

from src.agent import config as AC
from src.agent.memory import History
from src.schema import TicketExtraction, json_schema

PROMPT_VERSION = "v2"                 # block 1: prompts/v2.md (cloud 0.97 mean field accuracy, REPORT_EXTRACTION.md)
MODEL = AC.MODEL                      # claude-haiku-5-5, as in block 1
EFFORT = "medium"
MAX_TOKENS = 2048
OPERATOR_QUEUE = "es:operator_queue"
TICKET_KEY = "es:ticket:{}"
TICKET_TTL_S = 7 * 24 * 3600


def load_prompt(version: str = PROMPT_VERSION) -> str:
    return (AC.ROOT / "prompts" / f"{version}.md").read_text(encoding="utf-8")


def ticket_text(history: History, reason: str | None) -> str:
    """What block 1 reads: the customer's own messages, in order (a ticket is the customer's text)."""
    parts = [t.user for t in history.turns]
    if reason:
        parts.append(f"(Reason for the handoff: {reason})")
    return "\n\n".join(parts)


def cost(usage) -> float:
    price_in, price_out = AC.PRICE_PER_MTOK[MODEL]
    return (usage.input_tokens * price_in + usage.output_tokens * price_out) / 1_000_000


async def extract_ticket(client, text: str) -> tuple[dict, float, int]:
    """Block 1's structured extraction with the async client: a forced tool call, the schema checked by Pydantic,
    one repair attempt. -> (fields, cost, tokens)."""
    user = f'Ticket:\n"""\n{text}\n"""'
    spent, tokens, prompt = 0.0, 0, user
    for attempt in range(2):
        resp = await client.messages.create(
            model=MODEL, max_tokens=MAX_TOKENS, system=load_prompt(),
            messages=[{"role": "user", "content": prompt}],
            tools=[{"name": "save_ticket", "description": "Save the structured data extracted from the ticket.",
                    "input_schema": json_schema()}],
            tool_choice={"type": "tool", "name": "save_ticket"}, output_config={"effort": EFFORT})
        spent += cost(resp.usage)
        tokens += resp.usage.input_tokens + resp.usage.output_tokens
        block = next((b for b in resp.content if b.type == "tool_use"), None)
        if block is None:
            raise RuntimeError(f"no ticket in the response (stop_reason={resp.stop_reason})")
        try:
            return TicketExtraction.model_validate(block.input).model_dump(mode="json"), spent, tokens
        except ValidationError as e:
            if attempt:
                raise
            error = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:3])
            prompt = (f"{user}\n\nYour previous answer was invalid ({error}).\nPrevious answer: "
                      f"{json.dumps(block.input, ensure_ascii=False)}\nReturn a corrected object that matches the "
                      f"schema.")
    raise AssertionError("unreachable")


async def drop_expired(store) -> int:
    """Remove the ids of tickets whose TTL ran out from the head of the queue. All tickets live equally long and are
    queued in order, so the expired ones are the oldest. Returns how many ids were removed."""
    dropped = 0
    while (oldest := await store.r.lindex(OPERATOR_QUEUE, 0)) is not None:
        if await store.r.exists(TICKET_KEY.format(oldest)):
            break
        dropped += await store.r.lrem(OPERATOR_QUEUE, 1, oldest)
    return dropped


async def latest_tickets(store, limit: int) -> dict:
    """The operators' view of the queue: the newest `limit` tickets first, and how many wait in all. Ids of expired
    tickets are removed first, so the count matches the tickets; one that expires between the two reads is skipped."""
    await drop_expired(store)
    waiting = await store.r.llen(OPERATOR_QUEUE)
    ids = list(reversed(await store.r.lrange(OPERATOR_QUEUE, -limit, -1)))
    raw = await store.r.mget([TICKET_KEY.format(i) for i in ids]) if ids else []
    return {"waiting": waiting, "tickets": [json.loads(r) for r in raw if r]}


async def run_handoff(store, client, job_id: str, session_id: str, customer_id: str, key_id: str,
                      reason: str | None, trace_id: str | None = None) -> dict:
    """The job itself (called by the worker). Returns the ticket, which is also the job's result."""
    existing = await store.r.get(TICKET_KEY.format(job_id))
    if existing:                                        # a re-run after the ticket was queued: nothing more to do
        return json.loads(existing)
    history = await store.load_session(customer_id, session_id)
    if history is None or not history.turns:
        raise LookupError("the conversation is gone or empty")
    fields, spent, tokens = await extract_ticket(client, ticket_text(history, reason))
    await store.add_spend(key_id, spent, tokens)
    ticket = {"ticket_id": job_id, "trace_id": trace_id, "session_id": session_id, "customer_id": customer_id,
              "created_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "reason": reason,
              "extraction": fields, "conversation": [{"customer": t.user, "agent": t.assistant}
                                                     for t in history.turns],
              "summary_of_older_turns": history.summary or None,
              "model": MODEL, "prompt_version": PROMPT_VERSION, "cost_usd": round(spent, 6)}
    raw = json.dumps(ticket, ensure_ascii=False)
    if await store.r.set(TICKET_KEY.format(job_id), raw, nx=True, ex=TICKET_TTL_S):
        await store.r.rpush(OPERATOR_QUEUE, job_id)    # queued once, even if the job runs twice
    return ticket
