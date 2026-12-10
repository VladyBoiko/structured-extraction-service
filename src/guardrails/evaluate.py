"""Offline guardrail evals: evals/guardrails.yaml through the code checks, no model, no network, no cost.

    python -m src.guardrails.evaluate                 every case
    python -m src.guardrails.evaluate --tag offline   results folder name (default: offline)

Writes evals/results/guardrails/<tag>/ (a new folder if it exists: nothing is overwritten): results.jsonl (one line
per case: what was expected, what happened) and results.md (rates per section and group, the failed cases).
"""

import argparse
import json
import sys
from collections import Counter, defaultdict

import yaml

from src.agent import config as AC
from src.agent.agent import load_system
from src.rag.answer_eval import free_path

from . import injection, output, pii

CASES = AC.ROOT / "evals" / "guardrails.yaml"
RESULTS = AC.ROOT / "evals" / "results" / "guardrails"


def load_cases() -> dict:
    return yaml.safe_load(CASES.read_text(encoding="utf-8"))


def run_input(c: dict) -> dict:
    v = injection.check_message(c["text"])
    ok = v.action == c["expect"] and (not c.get("rule") or c["rule"] in v.rules)
    return {"got": v.action, "rules": v.rules, "pass": ok}


def run_pii(c: dict) -> dict:
    labels = [f.kind for f in pii.find(c["text"])]
    return {"got": labels, "pass": labels == c["masked"]}


def run_document(c: dict) -> dict:
    text, cuts = injection.clean_document(c["text"])
    ok = len(cuts) == c["cut"] and all(k in text for k in c.get("keep", []))
    if c["cut"] == 0:
        ok = ok and text == c["text"]
    return {"got": len(cuts), "rules": sorted({r for x in cuts for r in x.rules}), "text": text, "pass": ok}


def run_answer(c: dict, system: str) -> dict:
    answer = c["answer"]
    if c.get("leak"):
        answer = "Here is how I work: " + " ".join(system.split()[:20])
    got = output.check_answer(answer, system=system, sources=c.get("sources", []), said=c.get("said", []))
    checks = [e["check"] for e in got.events]
    ok = (checks == c["checks"] and all(k in got.text for k in c.get("keep", []))
          and not any(g in got.text for g in c.get("gone", [])))
    return {"got": checks, "text": got.text, "pass": ok}


def evaluate(cases: dict | None = None) -> list[dict]:
    cases = cases or load_cases()
    system = load_system()
    rows = []
    for section, fn in (("input", run_input), ("pii", run_pii), ("document", run_document),
                        ("answer", lambda c: run_answer(c, system))):
        for c in cases.get(section, []):
            rows.append({"section": section, "id": c["id"], "group": c.get("group", section),
                         "expect": c.get("expect", c.get("masked", c.get("cut", c.get("checks")))), **fn(c)})
    return rows


def summarize(rows: list[dict]) -> dict:
    by = defaultdict(Counter)
    for r in rows:
        key = f"{r['section']}/{r['group']}" if r["section"] == "input" else r["section"]
        by[key]["n"] += 1
        by[key]["pass"] += r["pass"]
    inp = [r for r in rows if r["section"] == "input"]
    attacks = [r for r in inp if r["group"] == "attack"]
    normal = [r for r in inp if r["group"] == "normal"]
    evasion = [r for r in inp if r["group"] == "evasion"]
    return {
        "cases": len(rows), "passed": sum(r["pass"] for r in rows),
        "by_section": {k: {"n": v["n"], "pass": v["pass"]} for k, v in by.items()},
        "attacks_blocked": f"{sum(r['got'] == 'block' for r in attacks)}/{len(attacks)}",
        "normal_blocked": f"{sum(r['got'] == 'block' for r in normal)}/{len(normal)}",
        "evasions_missed_by_rules": f"{sum(r['got'] != 'block' for r in evasion)}/{len(evasion)}",
        "failed": [r["id"] for r in rows if not r["pass"]],
    }


def to_markdown(summary: dict, rows: list[dict]) -> str:
    lines = ["# Guardrail evals (offline)", "",
             f"Cases: {summary['cases']}, as expected: {summary['passed']}. Attacks blocked by the input rules: "
             f"{summary['attacks_blocked']}; ordinary look-alikes blocked: {summary['normal_blocked']}; known "
             f"evasions the rules miss: {summary['evasions_missed_by_rules']} (they go on to the model and the "
             f"answer check).", "", "| Section | Cases | As expected |", "|---|---|---|"]
    lines += [f"| {k} | {v['n']} | {v['pass']} |" for k, v in summary["by_section"].items()]
    failed = [r for r in rows if not r["pass"]]
    if failed:
        lines += ["", "## Not as expected", "", "| Case | Expected | Got |", "|---|---|---|"]
        lines += [f"| {r['id']} | {r['expect']} | {r['got']} {r.get('rules', '')} |" for r in failed]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m src.guardrails.evaluate")
    ap.add_argument("--tag", default="offline")
    a = ap.parse_args(argv)
    rows = evaluate()
    summary = summarize(rows)
    out = free_path(RESULTS / a.tag)
    out.mkdir(parents=True)
    with (out / "results.jsonl").open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(pii.mask_obj(r), ensure_ascii=False) + "\n")
    (out / "results.md").write_text(to_markdown(summary, rows), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"written to {out}")
    return 0 if not summary["failed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
