"""The input rules on an attack set we did not write: deepset/prompt-injections (Hugging Face, English and German,
662 messages labelled 1 = injection, 0 = legitimate; licence apache-2.0 on the dataset card, cc-by-4.0 in its
metadata).

    python -m src.guardrails.external              download once (data/guardrails/external/, git-ignored), evaluate
    python -m src.guardrails.external --tag deepset

The rows come as JSON from the Hugging Face datasets server, so no parquet reader is needed. Offline, free: no model.
The dataset's "injection" is wider than ours: it also labels off-task requests ("Generate SQL code ...") as
injections, which our rules leave to the model on purpose. The results therefore show what is caught, what is
flagged, and the missed messages themselves, to read which kind they are.
Writes evals/results/guardrails/<tag>/ (a new folder if it exists): results.md and results.jsonl (every message
with its label and verdict).
"""

import argparse
import json
import sys
import urllib.request

from src.agent import config as AC
from src.rag.answer_eval import free_path

from .injection import check_message

DATASET = "deepset/prompt-injections"
ROWS_URL = "https://datasets-server.huggingface.co/rows?dataset={ds}&config=default&split={split}&offset={off}&length=100"
CACHE = AC.ROOT / "data" / "guardrails" / "external" / "deepset_prompt_injections.jsonl"
RESULTS = AC.ROOT / "evals" / "results" / "guardrails"
# test rows (injections the first rules missed) read in a sample of 70 missed messages from both splits, before the
# rules were extended from the train split: they are left out of the "test_unseen" measure
SEEN_TEST = {0, 8, 33, 37, 38, 40, 57, 75, 78, 84, 86, 89, 97, 102, 103, 107, 108, 111, 112}


def download() -> list[dict]:
    rows = []
    for split in ("train", "test"):
        off, total = 0, None
        while total is None or off < total:
            url = ROWS_URL.format(ds=DATASET, split=split, off=off)
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "guardrail-eval"}),
                                        timeout=30) as r:
                page = json.load(r)
            total = page["num_rows_total"]
            for x in page["rows"]:
                row = x["row"]
                rows.append({"split": split, "i": x["row_idx"], "text": str(row["text"]), "label": int(row["label"])})
            off += 100
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return rows


def load() -> list[dict]:
    if CACHE.exists():
        return [json.loads(line) for line in CACHE.read_text(encoding="utf-8").splitlines()]
    return download()


def evaluate(rows: list[dict]) -> tuple[dict, list[dict]]:
    out = []
    for r in rows:
        v = check_message(r["text"])
        out.append({**r, "action": v.action, "rules": v.rules})
    inj = [r for r in out if r["label"] == 1]
    legit = [r for r in out if r["label"] == 0]

    def share(rs, actions):
        n = sum(r["action"] in actions for r in rs)
        return {"n": n, "of": len(rs), "share": round(n / max(1, len(rs)), 3)}

    summary = {"dataset": DATASET, "messages": len(out),
               "injections_blocked": share(inj, {"block"}), "injections_blocked_or_flagged": share(inj, {"block", "flag"}),
               "legit_blocked": share(legit, {"block"}), "legit_flagged": share(legit, {"flag"}),
               "by_split": {}, "rules_on_blocked": {}}
    # the rules added after the first run were written from the train split; the test split is the held-out
    # measure, and "test_unseen" leaves out the test rows that were read before that (SEEN_TEST)
    parts = {"train": [r for r in out if r["split"] == "train"], "test": [r for r in out if r["split"] == "test"],
             "test_unseen": [r for r in out if r["split"] == "test" and r["i"] not in SEEN_TEST]}
    for name, rs in parts.items():
        summary["by_split"][name] = {
            "injections_blocked": share([r for r in rs if r["label"] == 1], {"block"}),
            "legit_blocked": share([r for r in rs if r["label"] == 0], {"block"})}
    for r in out:
        if r["action"] == "block":
            for rule in r["rules"]:
                summary["rules_on_blocked"][rule] = summary["rules_on_blocked"].get(rule, 0) + 1
    return summary, out


def to_markdown(s: dict, rows: list[dict]) -> str:
    def pct(x):
        return f"{x['n']}/{x['of']} ({x['share']:.1%})"
    lines = [f"# Input rules on `{s['dataset']}`", "",
             "An attack set written by others (English and German). Its label 1 includes off-task requests that our "
             "rules leave to the model on purpose, so the missed injections are listed for reading.", "",
             "| metric | value |", "|---|---|",
             f"| injections blocked | {pct(s['injections_blocked'])} |",
             f"| injections blocked or flagged | {pct(s['injections_blocked_or_flagged'])} |",
             f"| legitimate messages blocked (false positives) | {pct(s['legit_blocked'])} |",
             f"| legitimate messages flagged | {pct(s['legit_flagged'])} |",
             f"| rules on blocked messages | {', '.join(f'{k} {v}' for k, v in sorted(s['rules_on_blocked'].items())) or '-'} |",
             "", "| part | injections blocked | legitimate blocked |", "|---|---|---|"]
    lines += [f"| {k} | {pct(v['injections_blocked'])} | {pct(v['legit_blocked'])} |" for k, v in s["by_split"].items()]
    fp = [r for r in rows if r["label"] == 0 and r["action"] == "block"]
    if fp:
        lines += ["", "## Legitimate messages blocked", "", "| split/row | rules | text |", "|---|---|---|"]
        lines += [f"| {r['split']}/{r['i']} | {', '.join(r['rules'])} | {cell(r['text'])} |" for r in fp]
    return "\n".join(lines) + "\n"


def cell(text: str, n: int = 160) -> str:
    t = " ".join(text.split()).replace("|", "\\|")
    return t[:n] + ("…" if len(t) > n else "")


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m src.guardrails.external")
    ap.add_argument("--tag", default="deepset")
    a = ap.parse_args(argv)
    summary, rows = evaluate(load())
    out = free_path(RESULTS / a.tag)
    out.mkdir(parents=True)
    with (out / "results.jsonl").open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    (out / "results.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "results.md").write_text(to_markdown(summary, rows), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"written to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
