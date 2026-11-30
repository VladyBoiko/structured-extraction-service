"""The agent's memory.

Short-term (one conversation): after a request ends, only the customer's message and the agent's final answer stay
in the history; tool calls, tool results and thinking are dropped. When the history grows past HISTORY_MAX_TOKENS,
the older turns (all but the last HISTORY_KEEP_TURNS) are folded into a running summary by one cheap model call; the
summary goes into the session part of the system prompt.

Long-term (between conversations): facts about the customer in data/agent/memory/<customer>.json. Only code writes
them (a created return request, the customer's feedback), never the model, so neither the model nor a document with
an injected instruction can plant a fact. Every fact has an expiry date; expired facts are deleted when the memory is
loaded, a newer fact with the same key replaces the older one, and at most MAX_FACTS are kept (oldest go first).
"""

import datetime as dt
import json
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import config as C


def estimate_tokens(text: str) -> int:
    return len(text) // C.CHARS_PER_TOKEN


# ---------------------------------------------------------------- long-term
@dataclass
class Fact:
    key: str          # facts with the same key replace each other (e.g. preference:language)
    kind: str         # return_request | correction | preference
    text: str
    created: str      # ISO date
    expires: str      # ISO date
    source: str       # tool | feedback


class LongTermMemory:
    def __init__(self, customer_id: str, folder: Path = C.MEMORY_DIR, today: str = C.TODAY):
        self.customer_id, self.today = customer_id, dt.date.fromisoformat(today)
        self.path = folder / f"{customer_id}.json"
        self.facts: list[Fact] = []
        self.removed_on_load: list[str] = []
        if self.path.exists():
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            facts = [Fact(**f) for f in raw.get("facts", [])]
            self.facts = [f for f in facts if dt.date.fromisoformat(f.expires) >= self.today]
            self.removed_on_load = [f.key for f in facts if f not in self.facts]
            if self.removed_on_load:
                self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"customer": self.customer_id, "facts": [asdict(f) for f in self.facts]},
                                        ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    def add(self, kind: str, text: str, key: str | None = None, source: str = "tool") -> Fact:
        fact = Fact(key=key or f"{kind}:{uuid.uuid4().hex[:8]}", kind=kind, text=text,
                    created=self.today.isoformat(),
                    expires=(self.today + dt.timedelta(days=C.MEMORY_TTL_DAYS[kind])).isoformat(), source=source)
        self.facts = [f for f in self.facts if f.key != fact.key] + [fact]
        self.facts = self.facts[-C.MAX_FACTS:]
        self._save()
        return fact

    def forget(self) -> None:
        self.facts = []
        self.path.unlink(missing_ok=True)

    def as_text(self) -> str:
        return "\n".join(f"- {f.created}: {f.text}" for f in self.facts)


# ---------------------------------------------------------------- short-term
@dataclass
class Turn:
    user: str
    assistant: str
    checked: list[str] = field(default_factory=list)   # what the answer was based on: tool calls and documents


def checked_line(name: str, args: dict, data) -> str:
    """A short record of one successful tool call, kept with the turn after its details are dropped."""
    if name == "search_docs" and isinstance(data, dict):
        docs = list(dict.fromkeys(p.get("document", "") for p in data.get("results", [])))[:3]
        return f"search_docs \"{args.get('query', '')}\" -> {'; '.join(docs)}"
    key = args.get("order_id") or args.get("tracking_number") or ""
    return f"{name} {key}".strip()


def checked_text(turns: list[Turn]) -> str:
    lines = [f"- answer {i}: {', '.join(t.checked)}" for i, t in enumerate(turns, 1) if t.checked]
    return "\n".join(lines)


class History:
    """The conversation as plain turns, with a running summary of the older ones."""

    def __init__(self, max_tokens: int = C.HISTORY_MAX_TOKENS, keep_turns: int = C.HISTORY_KEEP_TURNS):
        self.turns: list[Turn] = []
        self.summary = ""
        self.max_tokens, self.keep_turns = max_tokens, keep_turns

    def messages(self) -> list[dict]:
        out = []
        for t in self.turns:
            out += [{"role": "user", "content": t.user}, {"role": "assistant", "content": t.assistant}]
        return out

    def tokens(self) -> int:
        return sum(estimate_tokens(t.user) + estimate_tokens(t.assistant) for t in self.turns)

    def needs_summary(self) -> bool:
        return self.tokens() > self.max_tokens and len(self.turns) > self.keep_turns


def load_summary_prompt(version: str = C.MEMORY_PROMPT_VERSION) -> str:
    return (C.MEMORY_PROMPT_DIR / f"{version}.md").read_text(encoding="utf-8")


async def summarize(client, model: str, previous: str, turns: list[Turn]) -> tuple[str, object]:
    """Fold `turns` into the running summary. Returns the new summary and the API response (for the cost)."""
    transcript = "\n\n".join(f"Customer: {t.user}\nAgent: {t.assistant}" for t in turns)
    user = (f"Summary so far:\n{previous or '(none)'}\n\nNew part of the conversation:\n{transcript}\n\n"
            f"Write the updated summary.")
    resp = await client.messages.create(model=model, max_tokens=1024, system=load_summary_prompt(),
                                        messages=[{"role": "user", "content": user}],
                                        output_config={"effort": "low"})
    text = "\n".join(b.text for b in resp.content if b.type == "text").strip()
    return text, resp
