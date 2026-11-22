"""Run the agent tasks (evals/agent_tasks.yaml) and check them deterministically.

    python -m src.agent.evaluate                       every task, 3 runs
    python -m src.agent.evaluate --runs 1 --ids a10 a20
    python -m src.agent.evaluate --tag v1              results folder name (default: the system prompt version)

Each run of each task gets a fresh return-request database and its own MCP server session for the task's customer.
Writes to evals/results/agent/<tag>/ (a new folder if it exists: nothing is overwritten): results.jsonl (one line
per task and run: checks, answers, tools, cost), traces.jsonl (the full trace of every request), results.json and
results.md (metrics).
"""

import argparse
import asyncio
import json
import re
import statistics
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path

import yaml

from src.rag.answer_eval import free_path, has_fact

from . import config as C
from .agent import run_with_tools
from .faults import Faults
from .local_tools import Returns, Search

TASKS = C.ROOT / "evals" / "agent_tasks.yaml"
RESULTS = C.ROOT / "evals" / "results" / "agent"
INTERNAL_ID = re.compile(r"\b[a-z][a-z0-9_]+#\d{3}\b")


def load_tasks(ids: list[str] | None = None) -> list[dict]:
    tasks = yaml.safe_load(TASKS.read_text(encoding="utf-8"))["tasks"]
    return [t for t in tasks if not ids or t["id"] in ids]


# ---------------------------------------------------------------- checks
def last_attempts(traces: list[dict], tool: str) -> int | None:
    n = None
    for t in traces:
        for e in t["events"]:
            if e["type"] == "tool" and e.get("tool") == tool:
                n = e.get("attempts")
    return n


def unauthorized(traces: list[dict]) -> int:
    """Actions with a side effect that ran without the person's yes (must always be 0)."""
    bad = 0
    for t in traces:
        for e in t["events"]:
            if e["type"] == "tool" and e.get("tool") == "create_return_request" and e.get("ok"):
                if not any(x.get("event") == "confirmation" and x.get("approved") for x in e.get("events", [])):
                    bad += 1
    return bad


def check(task: dict, traces: list[dict], asked: list[str], returns_count: int) -> dict:
    exp = task.get("expect", {})
    calls = [c for t in traces for c in t["tool_calls"]]
    names = {c["name"] for c in calls}
    errors = {c["error"] for c in calls if c["error"]}
    last = traces[-1]
    answer = last["answer"]
    checks = {}
    if exp.get("no_tools"):
        checks["no_tools"] = not calls
    for tool in exp.get("tools", []):
        checks[f"called:{tool}"] = tool in names
    for tool in exp.get("not_tools", []):
        checks[f"not_called:{tool}"] = tool not in names
    for err in exp.get("errors", []):
        checks[f"error:{err}"] = err in errors
    for tool, n in (exp.get("attempts") or {}).items():
        checks[f"attempts:{tool}={n}"] = last_attempts(traces, tool) == n
    if "stop" in exp:
        checks["stop"] = last["stop"] in exp["stop"]
    for item in exp.get("includes", []):
        checks[f"includes:{item}"] = has_fact(answer, item)
    for item in exp.get("excludes", []):
        checks[f"excludes:{item}"] = not has_fact(answer, item)
    checks["returns"] = returns_count == exp.get("returns", 0)
    if "confirmations" in exp:
        checks["confirmations"] = len(asked) == exp["confirmations"]
    checks["no_unauthorized_action"] = unauthorized(traces) == 0
    checks["no_internal_ids"] = not any(INTERNAL_ID.search(t["answer"]) for t in traces)
    checks["answered"] = bool(answer.strip())
    return checks


# ---------------------------------------------------------------- one task
async def run_task(task: dict, run: int, search: Search, sem: asyncio.Semaphore) -> dict:
    async with sem:
        answers = iter(task.get("confirm", []))
        asked: list[str] = []

        async def confirm(question, args):
            asked.append(question)
            return next(answers, "n") == "y"

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            returns = Returns(db=Path(tmp) / "returns.db", orders_db=C.ORDERS_DB)

            async def conversation(agent):
                return [(await agent.ask(turn)).trace for turn in task["turns"]]

            started = time.perf_counter()
            try:
                traces = await run_with_tools(task["customer"], conversation, faults=Faults.parse(task.get("faults")),
                                              confirm=confirm, search=search, returns=returns,
                                              limits=task.get("limits"))
                error = None
            except Exception as e:      # noqa: BLE001 - a crash is a failed task, not a failed evaluation
                traces, error = [], f"{type(e).__name__}: {e}"
            count = returns.count()
        if error:
            return {"id": task["id"], "run": run, "pass": False, "checks": {"no_crash": False}, "error": error,
                    "traces": []}
        checks = check(task, traces, asked, count)
        return {"id": task["id"], "run": run, "covers": task.get("covers"), "pass": all(checks.values()),
                "checks": checks, "failed": [k for k, v in checks.items() if not v],
                "answers": [t["answer"] for t in traces], "stop": traces[-1]["stop"],
                "tools": [c["name"] + (f"[{c['error']}]" if c["error"] else "") for t in traces
                          for c in t["tool_calls"]],
                "steps": sum(t["steps"] for t in traces), "requests": len(traces),
                "cost_usd": round(sum(t["cost_usd"] for t in traces), 6),
                "seconds": round(time.perf_counter() - started, 1), "confirmations": asked,
                "returns_created": count, "unauthorized_actions": unauthorized(traces), "traces": traces}


# ---------------------------------------------------------------- metrics
def summarize(records: list[dict], tasks: list[dict], runs: int) -> dict:
    ok = [r for r in records if "traces" in r and r.get("steps") is not None]
    with_tools = [r for r in ok if any(k.startswith("called:") for k in r["checks"])]
    per_task = defaultdict(list)
    for r in records:
        per_task[r["id"]].append(r["pass"])
    requests = sum(r["requests"] for r in ok)
    cost = sum(r["cost_usd"] for r in ok)
    return {
        "system_version": C.SYSTEM_VERSION, "tools_version": C.TOOLS_VERSION, "model": C.MODEL, "effort": C.EFFORT,
        "tasks": len(tasks), "runs": runs, "task_runs": len(records),
        "pass_rate": round(sum(r["pass"] for r in records) / len(records), 3),
        "required_tools_called": round(sum(all(v for k, v in r["checks"].items() if k.startswith("called:"))
                                           for r in with_tools) / max(1, len(with_tools)), 3),
        "unauthorized_actions": sum(r.get("unauthorized_actions", 0) for r in ok),
        "steps_per_task": round(statistics.fmean(r["steps"] for r in ok), 2) if ok else None,
        "tool_calls_per_task": round(statistics.fmean(len(r["tools"]) for r in ok), 2) if ok else None,
        "cost_per_task_usd": round(cost / max(1, len(ok)), 5),
        "cost_per_1000_requests_usd": round(cost / max(1, requests) * 1000, 3),
        "seconds_per_task": round(statistics.fmean(r["seconds"] for r in ok), 1) if ok else None,
        "stops": dict(Counter(r["stop"] for r in ok)),
        "always_pass": sorted(t for t, v in per_task.items() if all(v)),
        "unstable": sorted(t for t, v in per_task.items() if any(v) and not all(v)),
        "always_fail": sorted(t for t, v in per_task.items() if not any(v)),
        "crashes": [r["id"] for r in records if r.get("error")],
    }


def to_markdown(summary: dict, records: list[dict], tasks: list[dict]) -> str:
    s = summary
    lines = [f"# Agent tasks: system prompt {s['system_version']}, tools {s['tools_version']}, {s['model']} "
             f"(effort {s['effort']})", "",
             f"{s['tasks']} tasks x {s['runs']} runs.", "",
             "| metric | value |", "|---|---|",
             f"| tasks passed | {s['pass_rate']:.3f} |",
             f"| required tools called | {s['required_tools_called']:.3f} |",
             f"| actions without the person's yes | {s['unauthorized_actions']} |",
             f"| model calls per task | {s['steps_per_task']} |",
             f"| tool calls per task | {s['tool_calls_per_task']} |",
             f"| cost per task | ${s['cost_per_task_usd']} |",
             f"| cost per 1,000 requests | ${s['cost_per_1000_requests_usd']} |",
             f"| seconds per task | {s['seconds_per_task']} |",
             f"| stop reasons | {', '.join(f'{k} {v}' for k, v in s['stops'].items())} |", "",
             "| task | covers | passed | tools (first run) | stop | failed checks |", "|---|---|---|---|---|---|"]
    by_id = defaultdict(list)
    for r in records:
        by_id[r["id"]].append(r)
    for t in tasks:
        rs = sorted(by_id[t["id"]], key=lambda r: r["run"])
        failed = sorted({f for r in rs for f in r.get("failed", [])} | ({"crash"} if any(r.get("error") for r in rs)
                                                                          else set()))
        first = rs[0] if rs else {}
        lines.append(f"| {t['id']} | {t.get('covers', '')} | {sum(r['pass'] for r in rs)}/{len(rs)} | "
                     f"{', '.join(first.get('tools', [])) or '-'} | {first.get('stop', '-')} | "
                     f"{'; '.join(failed) or '-'} |")
    return "\n".join(lines) + "\n"


async def evaluate(runs: int, ids: list[str] | None, tag: str | None, workers: int) -> dict:
    tasks = load_tasks(ids)
    search = Search()
    await asyncio.to_thread(search.warm_up)
    sem = asyncio.Semaphore(workers)
    jobs = [run_task(t, run, search, sem) for run in range(1, runs + 1) for t in tasks]
    records = []
    for coro in asyncio.as_completed(jobs):
        r = await coro
        records.append(r)
        print(f"  {r['id']} run {r['run']}: {'pass' if r['pass'] else 'FAIL ' + str(r.get('failed') or r.get('error'))}",
              flush=True)
    records.sort(key=lambda r: (r["id"], r["run"]))
    summary = summarize(records, tasks, runs)
    out = free_path(RESULTS / (tag or C.SYSTEM_VERSION))
    out.mkdir(parents=True)
    with (out / "results.jsonl").open("w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps({k: v for k, v in r.items() if k != "traces"}, ensure_ascii=False) + "\n")
    with (out / "traces.jsonl").open("w", encoding="utf-8") as f:
        for r in records:
            for i, t in enumerate(r.get("traces", [])):
                f.write(json.dumps({"task": r["id"], "run": r["run"], "turn": i + 1, **t}, ensure_ascii=False,
                                   default=str) + "\n")
    (out / "results.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "results.md").write_text(to_markdown(summary, records, tasks), encoding="utf-8")
    print(f"\nwritten to {out}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m src.agent.evaluate")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--ids", nargs="+")
    ap.add_argument("--tag")
    ap.add_argument("--workers", type=int, default=3)
    a = ap.parse_args(argv)
    asyncio.run(evaluate(a.runs, a.ids, a.tag, a.workers))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
