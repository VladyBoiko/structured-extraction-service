"""Everything the service keeps between requests, in Redis.

    es:session:<id>        a conversation: the customer, the turns and the summary (short-term memory); TTL
    es:lock:<id>           one message at a time per conversation (SET NX with a TTL)
    es:action:<id>         an action waiting for the customer's confirmation; TTL; taken once (GETDEL)
    es:rate:<key>:<minute> requests of an API key in this minute: INCR + EXPIRE in one transaction (MULTI)
    es:spend:<key>:<date>  model spend of an API key today (UTC): usd and tokens in a hash
    es:cache:<hash>        cached answers (src/api/cache.py)

API keys are never stored: <key> is a hash of the key. A restart of the service keeps all of it; a restart of Redis
loses it (conversations start again; created return requests are in the returns database, not here).
"""

import datetime as dt
import hashlib
import json
import time
import uuid
from dataclasses import asdict

from src.agent.memory import History, Turn

from . import config as C

P = "es:"


def key_id(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()[:16]


def seconds_to_utc_midnight(now: dt.datetime | None = None) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    tomorrow = (now + dt.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((tomorrow - now).total_seconds()))


class Store:
    def __init__(self, redis):
        self.r = redis          # redis.asyncio.Redis with decode_responses=True

    # ---------------------------------------------------------------- conversations
    async def load_session(self, customer_id: str, session_id: str) -> History | None:
        """Another customer's conversation is "not found", like a missing one."""
        raw = await self.r.get(f"{P}session:{session_id}")
        if raw is None:
            return None
        data = json.loads(raw)
        if data["customer_id"] != customer_id:
            return None
        h = History()
        h.turns = [Turn(**t) for t in data["turns"]]
        h.summary = data["summary"]
        return h

    async def save_session(self, session_id: str, customer_id: str, history: History) -> None:
        data = {"customer_id": customer_id, "turns": [asdict(t) for t in history.turns], "summary": history.summary}
        await self.r.set(f"{P}session:{session_id}", json.dumps(data, ensure_ascii=False), ex=C.SESSION_TTL_S)

    async def lock_session(self, session_id: str) -> bool:
        return bool(await self.r.set(f"{P}lock:{session_id}", "1", nx=True, ex=C.SESSION_LOCK_S))

    async def unlock_session(self, session_id: str) -> None:
        await self.r.delete(f"{P}lock:{session_id}")

    # ---------------------------------------------------------------- actions waiting for confirmation
    async def add_action(self, customer_id: str, session_id: str, tool: str, args: dict, question: str,
                         trace_id: str | None = None) -> dict:
        """trace_id: the request in which the agent proposed the action (the confirm request has its own)."""
        expires_at = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=C.PENDING_TTL_S))
        a = {"action_id": f"act_{uuid.uuid4().hex[:16]}", "customer_id": customer_id, "session_id": session_id,
             "tool": tool, "args": args, "question": question, "expires_at": expires_at.isoformat(timespec="seconds"),
             "trace_id": trace_id}
        await self.r.set(f"{P}action:{a['action_id']}", json.dumps(a, ensure_ascii=False), ex=C.PENDING_TTL_S)
        return a

    async def take_action(self, customer_id: str, action_id: str) -> dict | None:
        """The action, if it is this customer's and not expired; it is removed, so it can be used once. Another
        customer's action is left in place and reported as not found."""
        k = f"{P}action:{action_id}"
        raw = await self.r.get(k)
        if raw is None or json.loads(raw)["customer_id"] != customer_id:
            return None
        raw = await self.r.getdel(k)          # atomic: of two confirms at once, one gets it
        return json.loads(raw) if raw else None

    # ---------------------------------------------------------------- limits per API key
    async def hit_rate(self, kid: str, limit: int) -> tuple[bool, int]:
        """Count this request in the current minute. -> (allowed, seconds until the next minute)."""
        now = time.time()
        k = f"{P}rate:{kid}:{int(now // 60)}"
        async with self.r.pipeline(transaction=True) as p:      # MULTI: INCR and EXPIRE together
            p.incr(k)
            p.expire(k, 61)
            count, _ = await p.execute()
        return count <= limit, max(1, 60 - int(now % 60))

    def _spend_key(self, kid: str) -> str:
        return f"{P}spend:{kid}:{dt.datetime.now(dt.timezone.utc).date().isoformat()}"

    async def spent_today(self, kid: str) -> tuple[float, int]:
        h = await self.r.hgetall(self._spend_key(kid))
        return float(h.get("usd", 0)), int(h.get("tokens", 0))

    async def add_spend(self, kid: str, usd: float, tokens: int) -> None:
        k = self._spend_key(kid)
        async with self.r.pipeline(transaction=True) as p:
            p.hincrbyfloat(k, "usd", usd)
            p.hincrby(k, "tokens", tokens)
            p.expire(k, 2 * 24 * 3600)
            await p.execute()

    # ---------------------------------------------------------------- cache
    async def cache_get(self, key: str) -> dict | None:
        raw = await self.r.get(f"{P}cache:{key}")
        return json.loads(raw) if raw else None

    async def cache_set(self, key: str, value: dict, ttl_s: int) -> None:
        await self.r.set(f"{P}cache:{key}", json.dumps(value, ensure_ascii=False), ex=ttl_s)
