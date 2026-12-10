"""Alerts, checked in the service itself: the rules are in src/api/alerts.yaml.

The API records every chat turn here (failed or not, refused by the guardrail or not, how long it took); a rule looks
at the turns of its last `window_s` seconds. The budget rule reads Redis. When a rule starts to fire, the service
writes a WARNING log line (event "alert", state "firing") and sets support_alert_firing{alert} to 1 in /metrics; when
it clears, an INFO line (state "resolved") and 0. GET /alerts shows every rule with its value now.

There is no Prometheus or Alertmanager in this setup: the log line is the notification. With Prometheus the same
rules would be written in PromQL over /metrics; the counters there carry the same signals.

The windows are kept in the process (one API process, src/api/__main__.py): a restart empties them.
"""

import datetime as dt
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .metrics import METRICS, budget_used_max_ratio

log = logging.getLogger("support_api.alerts")
RULES = Path(__file__).with_name("alerts.yaml")
FAILED_STOPS = {"model_error", "timeout"}       # the model did not answer
SIGNALS = {"turn_failed_share", "turn_seconds_p95", "blocked_share", "budget_used_max_ratio"}
EVAL_EVERY_S = 30


@dataclass
class Rule:
    name: str
    signal: str
    above: float
    window_s: float | None = None
    min_count: int = 0
    summary: str = ""
    notify: str = ""                    # who gets it
    action: str = ""                    # what they do first


@dataclass
class State:
    firing: bool = False
    value: float | None = None
    count: int | None = None
    since: str | None = None            # when it started to fire, UTC


@dataclass
class TurnRecord:
    t: float
    failed: bool
    blocked: bool
    seconds: float | None               # None: an answer from the cache, or a turn that ended in an error


def load_rules(path: Path = RULES) -> list[Rule]:
    rules = [Rule(**r) for r in yaml.safe_load(path.read_text(encoding="utf-8"))["alerts"]]
    for r in rules:
        if r.signal not in SIGNALS:
            raise ValueError(f"{path.name}: unknown signal {r.signal!r} in {r.name}; known: {sorted(SIGNALS)}")
        if r.signal != "budget_used_max_ratio" and not r.window_s:
            raise ValueError(f"{path.name}: {r.name} needs window_s")
        if not r.notify or not r.action:     # an alert nobody acts on does not count
            raise ValueError(f"{path.name}: {r.name} needs notify and action")
    return rules


def p95(values: list[float]) -> float:
    s = sorted(values)
    return s[max(0, -(-95 * len(s) // 100) - 1)]          # nearest rank


@dataclass
class Alerts:
    rules: list[Rule] = field(default_factory=load_rules)
    clock: object = time.monotonic                        # tests move it
    turns: deque = field(default_factory=deque)
    states: dict = field(default_factory=dict)

    def __post_init__(self):
        for r in self.rules:
            self.states[r.name] = State()
            METRICS.alert_firing.labels(r.name).set(0)
        self.keep_s = max((r.window_s or 0) for r in self.rules) if self.rules else 0

    # ---------------------------------------------------------------- recording
    def record_turn(self, stop: str | None, seconds: float | None, cached: bool = False) -> None:
        self.turns.append(TurnRecord(self.clock(), stop in FAILED_STOPS, stop == "blocked",
                                     None if cached or stop in FAILED_STOPS else seconds))
        self._prune()

    def record_failure(self) -> None:
        """A chat request that ended in an error (an exception: 5xx, a broken stream)."""
        self.turns.append(TurnRecord(self.clock(), True, False, None))
        self._prune()

    def _prune(self) -> None:
        oldest = self.clock() - self.keep_s
        while self.turns and self.turns[0].t < oldest:
            self.turns.popleft()

    # ---------------------------------------------------------------- checking
    def _window(self, rule: Rule) -> tuple[float | None, int]:
        since = self.clock() - rule.window_s
        turns = [t for t in self.turns if t.t >= since]
        if rule.signal == "turn_failed_share":
            return (sum(t.failed for t in turns) / len(turns) if turns else None), len(turns)
        if rule.signal == "blocked_share":
            return (sum(t.blocked for t in turns) / len(turns) if turns else None), len(turns)
        times = [t.seconds for t in turns if t.seconds is not None]
        return (p95(times) if times else None), len(times)

    async def evaluate(self, store=None, limits=None) -> dict[str, State]:
        """Check every rule. Without a store the budget rule keeps its last state (it needs Redis)."""
        self._prune()
        for rule in self.rules:
            if rule.signal == "budget_used_max_ratio":
                if store is None or limits is None:
                    continue
                value, count, enough = await budget_used_max_ratio(store, limits), None, True
            else:
                value, count = self._window(rule)
                enough = count >= rule.min_count
            self._set(rule, value, count, enough and value is not None and value > rule.above)
        return self.states

    def _set(self, rule: Rule, value, count, firing: bool) -> None:
        st = self.states[rule.name]
        st.value, st.count = (round(value, 4) if value is not None else None), count
        if firing == st.firing:
            return
        st.firing = firing
        st.since = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds") if firing else None
        METRICS.alert_firing.labels(rule.name).set(1 if firing else 0)
        fields = {"event": "alert", "alert": rule.name, "state": "firing" if firing else "resolved",
                  "value": st.value, "threshold": rule.above, "window_s": rule.window_s, "count": count,
                  **({"notify": rule.notify, "action": rule.action} if firing else {})}
        if firing:
            log.warning("alert firing: %s: %s", rule.name, rule.summary, extra={"fields": fields})
        else:
            log.info("alert resolved: %s", rule.name, extra={"fields": fields})

    def status(self) -> list[dict]:
        return [{"alert": r.name, "state": "firing" if self.states[r.name].firing else "ok",
                 "value": self.states[r.name].value, "threshold": r.above, "window_s": r.window_s,
                 "count": self.states[r.name].count, "min_count": r.min_count or None,
                 "since": self.states[r.name].since, "summary": r.summary, "notify": r.notify,
                 "action": r.action} for r in self.rules]
