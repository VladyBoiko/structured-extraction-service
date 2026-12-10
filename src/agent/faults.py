"""Fault injection: a wrapper that replaces tool responses with failures, switched on by a flag.

    FAULTS=503                    every tool call answers 503
    FAULTS=get_order=503x2        get_order answers 503 twice, then works (a transient outage)
    FAULTS=timeout,schema         every call times out; ... (several faults, comma-separated)
    FAULTS=get_order=schema       get_order's response comes back in a changed format (a field renamed)
    FAULTS=list_orders=schema_drop   a required field is missing from the response
    FAULTS=model=error            every call of the language model fails at once (nothing is sent, nothing is paid)

Kinds: timeout, 429, 503, error (an unexpected exception), schema (a field renamed), schema_drop (a field removed).
`xN` limits a fault to the first N calls of that tool; without it the fault is permanent. The model is hit only by a
fault named for it (`model=error`, `model=503x2`; kinds error, 429, 503): a fault without a name is for the tools.
"""

import asyncio
import os
from dataclasses import dataclass, field

KINDS = {"timeout", "429", "503", "error", "schema", "schema_drop"}
BEFORE = {"timeout", "429", "503", "error"}     # replace the call
AFTER = {"schema", "schema_drop"}               # damage the response of a call that worked
MODEL = "model"                                 # the name of the language model in FAULTS
MODEL_KINDS = {"429", "503", "error"}
RENAMES = {"delivered_at": "delivery_date", "status": "state", "orders": "order_list", "results": "hits"}


class ServiceUnavailable(Exception):
    """429 / 503 from the service behind a tool: safe to retry."""

    def __init__(self, status: int, retry_after: float | None = None):
        super().__init__(f"HTTP {status}")
        self.status, self.retry_after = status, retry_after


class InjectedError(Exception):
    """An unexpected exception inside a tool."""


@dataclass
class Fault:
    kind: str
    tool: str | None = None      # None: every tool
    times: int | None = None     # None: always


@dataclass
class Faults:
    faults: list[Fault] = field(default_factory=list)
    calls: dict[str, int] = field(default_factory=dict)

    @classmethod
    def parse(cls, spec: str | None) -> "Faults":
        out = []
        for part in filter(None, (p.strip() for p in (spec or "").split(","))):
            tool, _, kind = part.rpartition("=")
            kind, _, times = kind.partition("x")
            if kind not in KINDS:
                raise ValueError(f"unknown fault {kind!r} in FAULTS={spec!r}; known: {sorted(KINDS)}")
            if tool == MODEL and kind not in MODEL_KINDS:
                raise ValueError(f"fault {kind!r} cannot hit the model in FAULTS={spec!r}; known: {sorted(MODEL_KINDS)}")
            out.append(Fault(kind, tool or None, int(times) if times else None))
        return cls(out)

    @classmethod
    def from_env(cls) -> "Faults":
        return cls.parse(os.environ.get("FAULTS"))

    def __bool__(self) -> bool:
        return bool(self.faults)

    def _active(self, tool: str, kinds: set[str]) -> list[Fault]:
        n = self.calls.get(tool, 0)     # 1-based number of the current call of this tool
        return [f for f in self.faults if f.kind in kinds and (f.tool == tool or (f.tool is None and tool != MODEL))
                and (f.times is None or n <= f.times)]

    async def before(self, tool: str, timeout: float, delay: float | None = None) -> str | None:
        """Called before every attempt. Raises or sleeps for a fault; returns the fault kind applied, if any."""
        self.calls[tool] = self.calls.get(tool, 0) + 1
        for f in self._active(tool, BEFORE):
            if f.kind == "timeout":
                await asyncio.sleep(delay if delay is not None else timeout + 1)   # the caller's timeout fires
            if f.kind in ("429", "503"):
                raise ServiceUnavailable(int(f.kind), retry_after=1.0 if f.kind == "429" else None)
            if f.kind == "error":
                raise InjectedError("injected fault: unexpected exception in "
                                    + ("the model call" if tool == MODEL else "the tool"))
            return f.kind
        return None

    def after(self, tool: str, data):
        """Called on a response that came back. Returns it, possibly in a changed format."""
        for f in self._active(tool, AFTER):
            if isinstance(data, dict) and data:
                data = dict(data)
                key = next((k for k in RENAMES if k in data), next(iter(data)))
                value = data.pop(key)
                if f.kind == "schema":
                    data[RENAMES.get(key, key + "_v2")] = value
        return data
