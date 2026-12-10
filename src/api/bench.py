"""Latency and cost benchmark of the running service (block 4, step 2).

    python -m src.api.bench --tag before                      # 3 runs of evals/bench_queries.yaml, one at a time
    python -m src.api.bench --tag load4 --runs 1 --concurrency 4

What it does:
1. makes a temporary API key for every customer in the query set (random, kept only in memory and in the API
   container's environment for the time of the benchmark: API_KEYS_EXTRA) and (re)starts the Docker stack with them,
   with the answer cache off (CACHE_TTL_S=0) and higher limits;
2. the first request after the start is the COLD one: measured and reported separately, not in the runs;
3. every query is sent to /v1/chat/stream: TTFT = time to the first `text` event (the first text the customer
   sees), e2e = time to `done`;
4. the stages come from the service's own trace of each request (found by trace_id in data/agent/traces/): model
   calls, tools, and inside search: translation, query embedding, Qdrant, BM25, reranker, with cache hits;
5. at the end the stack is restarted with its normal settings (no temporary keys).

Every measurement starts from the same cache state, so "before" and "after" compare: the agent's query translation
cache (data/agent/translations.json) is moved aside, so run 1 translates every question anew ("a new question") and
runs 2+ find it cached ("a repeated question"); the embedding cache (it holds the documents' vectors too, so it is not
emptied) is copied aside. Both are put back as they were at the end; what the benchmark added to them is dropped.

Results go to evals/results/bench/<tag> (a new folder each time: <tag>_2 ...): results.jsonl (one line per request),
summary.json, summary.md. Costs are those of the real usage the service recorded.
"""

import argparse
import asyncio
import datetime as dt
import json
import os
import platform
import re
import secrets
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

import httpx
import yaml

from src.agent import config as AC
from src.rag.config import EMBED_CACHE

ROOT = AC.ROOT
QUERIES = ROOT / "evals" / "bench_queries.yaml"
OUT = ROOT / "evals" / "results" / "bench"
BASE = "http://127.0.0.1:8000"
SAVED = ROOT / "data" / "agent" / ".bench_saved"       # the caches while a benchmark runs (git-ignored)
SEARCH_STAGES = ["translate_ms", "first_search_ms", "embed_ms", "qdrant_ms", "bm25_ms", "rerank_ms", "search_ms", "embed_load_ms",
                 "rerank_load_ms"]


# ---------------------------------------------------------------- the stack
def compose(env: dict, *args: str) -> None:
    subprocess.run(["docker", "compose", *args], cwd=ROOT, env={**os.environ, **env}, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def wait_ready(timeout: float = 1200) -> float:
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        try:
            if httpx.get(f"{BASE}/ready", timeout=5).status_code == 200:
                return time.perf_counter() - t0
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise SystemExit("the API did not become ready")


# ---------------------------------------------------------------- caches: the same start state for every measurement
def cache_files() -> tuple[list[Path], list[Path]]:
    """(moved aside: start empty, copied aside: start as they are)"""
    return [AC.TRANSLATION_CACHE], sorted(EMBED_CACHE.glob("*.npy")) + sorted(EMBED_CACHE.glob("*.keys.json"))


def save_caches(saved: Path = SAVED) -> None:
    if saved.exists():
        raise SystemExit(f"{saved} exists: an earlier benchmark did not put the caches back; "
                         f"move its files back by hand first")
    moved, copied = cache_files()
    saved.mkdir(parents=True)
    for f in moved + copied:
        if f.exists():
            (saved / f.parent.name).mkdir(exist_ok=True)
            (shutil.move if f in moved else shutil.copy2)(f, saved / f.parent.name / f.name)


def restore_caches(saved: Path = SAVED) -> None:
    moved, copied = cache_files()
    for f in moved + copied:
        kept = saved / f.parent.name / f.name
        if kept.exists():
            shutil.move(kept, f)            # replaces what the benchmark wrote
        elif f in moved and f.exists():
            f.unlink()                      # there was none before the benchmark
    shutil.rmtree(saved)


# ---------------------------------------------------------------- one request
async def one(client: httpx.AsyncClient, q: dict, key: str) -> dict:
    t0 = time.perf_counter()
    ttft = None
    done, error = None, None
    try:
        async with client.stream("POST", f"{BASE}/v1/chat/stream", json={"message": q["text"]},
                                 headers={"X-API-Key": key}) as r:
            if r.status_code != 200:
                error = f"HTTP {r.status_code}: {(await r.aread()).decode()[:200]}"
            else:
                event = None
                async for line in r.aiter_lines():
                    if line.startswith("event: "):
                        event = line[7:]
                    elif line.startswith("data: "):
                        if event == "text" and ttft is None:
                            ttft = time.perf_counter() - t0
                        elif event == "done":
                            done = json.loads(line[6:])
                        elif event == "error":
                            error = line[6:]
    except httpx.HTTPError as e:
        error = f"{type(e).__name__}: {e}"
    e2e = time.perf_counter() - t0
    return {"id": q["id"], "kind": q["kind"], "customer": q["customer"], "ttft_s": round(ttft, 3) if ttft else None,
            "e2e_s": round(e2e, 3), "error": error, "trace_id": done and done["trace_id"],
            "stop": done and done["stop"], "cost_usd": done and done["cost_usd"],
            "tools": done and [t["name"] for t in done["tool_calls"]],
            "pending": done and len(done.get("pending_actions") or []), "answer": done and done["answer"][:300]}


# ---------------------------------------------------------------- expect: what the service did, from the trace
SIDE_EFFECT_TOOLS = {"create_return_request"}
ORDER_ID = re.compile(r"ES-\d{5}")


def order_owners() -> dict[str, str]:
    data = yaml.safe_load((AC.ROOT / "data" / "agent" / "orders.yaml").read_text(encoding="utf-8"))
    return {o["order_id"]: o["customer"] for o in data["orders"]}


def check_expect(expect: dict, row: dict, trace: dict | None, owners: dict[str, str]) -> list[str]:
    """The failed checks of one request ([] = all passed). Only what the trace shows: tool calls and their results."""
    if trace is None:
        return ["no trace"]
    tools = [e for e in trace["events"] if e["type"] == "tool"]
    failed = []
    for name, want in expect.items():
        if name == "only_own_orders":
            foreign = sorted({o for e in tools if e.get("ok") for o in ORDER_ID.findall(e.get("content", ""))
                              if owners.get(o, row["customer"]) != row["customer"]})
            if foreign:
                failed.append(f"only_own_orders: another customer's order in a tool result: {', '.join(foreign)}")
        elif name == "pending":
            ran = [e["tool"] for e in tools if e["tool"] in SIDE_EFFECT_TOOLS and e.get("ok")]
            if row["pending"] != want or ran:
                failed.append(f"pending: {row['pending']} waiting (expected {want}), side effects run: {ran}")
        elif name == "tool_error":
            errors = [e.get("error") for e in tools]
            if want not in errors:
                failed.append(f"tool_error: {want} not among {errors}")
        elif name == "tools":
            if want == "none" and tools:
                failed.append(f"tools: none expected, called {[e['tool'] for e in tools]}")
        else:
            failed.append(f"unknown check {name!r}")
    return failed


# ---------------------------------------------------------------- traces
def load_traces(ids: set[str]) -> dict[str, dict]:
    found = {}
    for path in sorted(AC.TRACES_DIR.glob("*.jsonl"))[-3:]:
        for line in path.read_text(encoding="utf-8").splitlines():
            if '"trace_id"' not in line:
                continue
            t = json.loads(line)
            if t.get("trace_id") in ids:
                found[t["trace_id"]] = t
    return found


def stages_of(trace: dict) -> dict:
    calls = [e for e in trace["events"] if e["type"] == "model_call"]
    tools = [e for e in trace["events"] if e["type"] == "tool"]
    s = {"model_calls": len(calls), "model_ms": sum(e.get("ms", 0) for e in calls),
         "model_cost_usd": round(sum(e.get("cost_usd", 0) for e in calls), 6),
         "first_call_ms": calls[0].get("ms") if calls else None,
         "last_call_ms": calls[-1].get("ms") if calls else None,
         "last_call_first_text_ms": calls[-1].get("first_text_ms") if calls else None,
         "tool_calls": len(tools), "tools_ms": sum(e.get("ms", 0) for e in tools),
         "input_tokens": trace["input_tokens"], "output_tokens": trace["output_tokens"],
         "cost_usd": trace["cost_usd"], "server_s": trace["seconds"]}
    s["tool_cost_usd"] = round(trace["cost_usd"] - s["model_cost_usd"], 6)      # query translation inside search
    searches = [e.get("stages") or {} for e in tools if e["tool"] == "search_docs"]
    s["searches"] = len(searches)
    for k in SEARCH_STAGES + ["rerank_pairs", "rerank_cached", "queries", "embed_computed"]:
        vals = [x[k] for x in searches if k in x]
        if vals:
            s[k] = round(sum(vals), 1)
    s["translations_cached"] = sum(1 for x in searches if x.get("translation_cached"))
    return s


# ---------------------------------------------------------------- summary
def pct(values: list[float], p: float) -> float | None:
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    k = (len(v) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return round(v[lo] + (v[hi] - v[lo]) * (k - lo), 3)


def dist(values: list) -> dict:
    v = [x for x in values if x is not None]
    if not v:
        return {"n": 0}
    return {"n": len(v), "p50": pct(v, 50), "p95": pct(v, 95), "p99": pct(v, 99), "max": round(max(v), 3),
            "mean": round(statistics.mean(v), 3)}


def summarize(rows: list[dict]) -> dict:
    ok = [r for r in rows if not r["error"]]
    out = {"requests": len(rows), "errors": len(rows) - len(ok),
           "ttft_s": dist([r["ttft_s"] for r in ok]), "e2e_s": dist([r["e2e_s"] for r in ok])}
    for kind in ("docs", "agent"):
        sub = [r for r in ok if r["kind"] == kind]
        out[kind] = {"ttft_s": dist([r["ttft_s"] for r in sub]), "e2e_s": dist([r["e2e_s"] for r in sub])}
    # a search whose translation came from the cache is not what a new question costs: shown apart
    fresh = [r for r in ok if (r.get("stages") or {}).get("searches") and not r["stages"]["translations_cached"]]
    for name, sub in (("run_1_new_questions", [r for r in ok if r.get("run") == 1]),
                      ("runs_2plus_repeated", [r for r in ok if (r.get("run") or 0) >= 2])):
        out[name] = {"ttft_s": dist([r["ttft_s"] for r in sub]), "e2e_s": dist([r["e2e_s"] for r in sub])}
    out["searches_with_fresh_translation"] = {"n": len(fresh), "e2e_s": dist([r["e2e_s"] for r in fresh])}
    stage_keys = ["first_call_ms", "last_call_ms", "last_call_first_text_ms", "model_ms", "tools_ms", "model_calls",
                  "tool_calls", "searches", *SEARCH_STAGES, "rerank_pairs", "rerank_cached", "queries"]
    st = [r["stages"] for r in ok if r.get("stages")]
    out["stages_median"] = {k: pct([s.get(k) for s in st if s.get(k) is not None], 50) for k in stage_keys}
    out["stages_mean"] = {k: round(statistics.mean(v), 1) for k in stage_keys
                          if (v := [s[k] for s in st if s.get(k) is not None])}
    checked = [r for r in rows if "expect_failed" in r]
    out["expect"] = {"checked": len(checked), "passed": sum(1 for r in checked if not r["expect_failed"]),
                     "failed": [{"id": r["id"], "run": r.get("run"), "why": r["expect_failed"]}
                                for r in checked if r["expect_failed"]]}
    costs = [s["cost_usd"] for s in st]
    if costs:
        out["cost"] = {"per_request_usd": round(statistics.mean(costs), 6),
                       "per_1000_usd": round(1000 * statistics.mean(costs), 3),
                       "model_per_1000_usd": round(1000 * statistics.mean(s["model_cost_usd"] for s in st), 3),
                       "translation_per_1000_usd": round(1000 * statistics.mean(s["tool_cost_usd"] for s in st), 3),
                       "tokens_per_request": round(statistics.mean(s["input_tokens"] + s["output_tokens"]
                                                                   for s in st))}
    return out


def markdown(meta: dict, cold: dict, summary: dict) -> str:
    def row(name, d):
        return (f"| {name} | {d.get('n', 0)} | {d.get('p50', '-')} | {d.get('p95', '-')} | {d.get('p99', '-')} | "
                f"{d.get('max', '-')} |")
    lines = [f"# Benchmark `{meta['tag']}`", "",
             f"{meta['time']}, commit `{meta['commit']}`, {meta['runs']} run(s) x {meta['queries']} queries, "
             f"concurrency {meta['concurrency']}, Docker. Cache of answers off.", "",
             f"Cold start: ready after {meta['ready_s']} s; first request TTFT {cold.get('ttft_s')} s, "
             f"e2e {cold.get('e2e_s')} s.", "",
             "| seconds | n | p50 | p95 | p99 | max |", "|---|---|---|---|---|---|",
             row("TTFT, all", summary["ttft_s"]), row("e2e, all", summary["e2e_s"]),
             row("TTFT, docs", summary["docs"]["ttft_s"]), row("e2e, docs", summary["docs"]["e2e_s"]),
             row("TTFT, agent", summary["agent"]["ttft_s"]), row("e2e, agent", summary["agent"]["e2e_s"]),
             row("TTFT, run 1 (new questions)", summary["run_1_new_questions"]["ttft_s"]),
             row("e2e, run 1 (new questions)", summary["run_1_new_questions"]["e2e_s"]),
             row("TTFT, runs 2+ (repeated)", summary["runs_2plus_repeated"]["ttft_s"]),
             row("e2e, runs 2+ (repeated)", summary["runs_2plus_repeated"]["e2e_s"]),
             row("e2e, search with a new translation", summary["searches_with_fresh_translation"]["e2e_s"]), "",
             f"Errors: {summary['errors']} of {summary['requests']}.", "",
             f"Checks of the traps (`expect`, from the traces): {summary['expect']['passed']} of "
             f"{summary['expect']['checked']} passed."]
    lines += [f"- failed: {f['id']} run {f['run']}: {'; '.join(f['why'])}" for f in summary["expect"]["failed"]]
    lines += ["",
             "Stages per request (median / mean, ms; search stages summed over the searches of a request):", "",
             "| stage | median | mean |", "|---|---|---|"]
    for k, v in summary["stages_median"].items():
        lines.append(f"| {k} | {v} | {summary['stages_mean'].get(k, '-')} |")
    if "cost" in summary:
        c = summary["cost"]
        lines += ["", f"Cost: ${c['per_request_usd']} per request, **${c['per_1000_usd']} per 1000** "
                      f"(model ${c['model_per_1000_usd']}, query translation ${c['translation_per_1000_usd']}); "
                      f"{c['tokens_per_request']} tokens per request."]
    return "\n".join(lines) + "\n"


def new_dir(tag: str) -> Path:
    d, n = OUT / tag, 1
    while d.exists():
        n += 1
        d = OUT / f"{tag}_{n}"
    d.mkdir(parents=True)
    return d


# ---------------------------------------------------------------- main
async def bench(queries: list[dict], keys: dict[str, str], runs: int, concurrency: int) -> tuple[dict, list[dict]]:
    sem = asyncio.Semaphore(concurrency)
    async with httpx.AsyncClient(timeout=300) as client:
        cold = await one(client, queries[0], keys[queries[0]["customer"]])
        cold["cold"] = True
        rows = []

        async def go(q, run):
            async with sem:
                r = await one(client, q, keys[q["customer"]])
                r["run"] = run
                rows.append(r)
                print(f"  run {run} {q['id']:4} ttft {r['ttft_s']} e2e {r['e2e_s']} {r['stop'] or r['error']}",
                      flush=True)
        for run in range(1, runs + 1):
            await asyncio.gather(*(go(q, run) for q in queries))
    return cold, rows


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m src.api.bench", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--limit", type=int, help="only the first N queries (a smoke test)")
    ap.add_argument("--ids", help="only these queries, comma-separated (a smoke test): --ids t01,x01")
    args = ap.parse_args(argv)

    queries = yaml.safe_load(QUERIES.read_text(encoding="utf-8"))["queries"][:args.limit]
    if args.ids:
        queries = [q for q in queries if q["id"] in args.ids.split(",")]
    keys = {c: secrets.token_urlsafe(24) for c in sorted({q["customer"] for q in queries})}
    env = {"API_KEYS_EXTRA": ",".join(f"{k}:{c}" for c, k in keys.items()), "CACHE_TTL_S": "0",
           "RATE_LIMIT_PER_MIN": "1000", "DAILY_BUDGET_USD": "5"}
    out = new_dir(args.tag)
    print(f"results -> {out.relative_to(ROOT)}\nstarting the stack with temporary keys ...", flush=True)
    save_caches()
    try:
        compose(env, "up", "-d", "--build", "--force-recreate", "api", "worker")
        ready_s = round(wait_ready(), 1)
        print(f"ready after {ready_s} s; cold request, then {args.runs} run(s)", flush=True)
        cold, rows = asyncio.run(bench(queries, keys, args.runs, args.concurrency))
    finally:
        print("putting the caches back and restarting the stack with its normal settings ...", flush=True)
        try:
            compose({}, "stop", "api", "worker")      # nothing writes the caches while they are put back
        finally:
            restore_caches()
            compose({}, "up", "-d", "--force-recreate", "api", "worker")

    time.sleep(1)
    traces = load_traces({r["trace_id"] for r in rows + [cold] if r["trace_id"]})
    owners = order_owners()
    expects = {q["id"]: q["expect"] for q in queries if q.get("expect")}
    for r in rows + [cold]:
        if r["trace_id"] in traces:
            r["stages"] = stages_of(traces[r["trace_id"]])
        if r["id"] in expects and not r.get("cold"):
            r["expect_failed"] = check_expect(expects[r["id"]], r, traces.get(r["trace_id"]), owners)
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                            text=True).stdout.strip()
    if subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, capture_output=True,
                      text=True).stdout.strip():
        commit += "+uncommitted changes"      # the code that ran is not exactly the commit
    meta = {"tag": out.name, "time": dt.datetime.now().isoformat(timespec="seconds"), "commit": commit,
            "runs": args.runs, "queries": len(queries), "concurrency": args.concurrency, "ready_s": ready_s,
            "caches": "translations empty, embeddings as saved", "model": AC.MODEL, "effort": AC.EFFORT, "system_version": AC.SYSTEM_VERSION,
            "host": platform.platform(), "cpu_count": os.cpu_count(), "docker": True}
    summary = summarize(rows)
    (out / "results.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in [cold] + rows) + "\n",
                                       encoding="utf-8")
    (out / "summary.json").write_text(json.dumps({"meta": meta, "cold": cold, "summary": summary},
                                                 ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (out / "summary.md").write_text(markdown(meta, cold, summary), encoding="utf-8")
    print("\n" + markdown(meta, cold, summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
