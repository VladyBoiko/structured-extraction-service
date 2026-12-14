"""The simpler tool, measured: a plain FAQ search with no language model, on the same questions and the same checks.

The customer types a question and is shown the best passage the search finds. Two versions:
  bm25    keyword search (BM25) over the current documents, the best passage: a classic site search
  rerank  this project's own search without the model (vector + BM25, then the reranker), the best passage, and
          "nothing found" when the best reranker score is under MIN_RERANK_SCORE: the strongest search-only tool
          we can build from block 2 (the query translation is left out: it calls the model)

Every question of evals/testset.yaml is scored with block 2's scorers (src/rag/answer_eval.score): the passage is
the answer and its own source. Two differences, both in the search's favour:
  - a whole passage is checked for the key facts, while the RAG answer has to state them; a passage that holds the
    fact somewhere in 300 tokens passes;
  - no "source id shown to the customer" check: a passage has no source ids, and product names like "S23" would
    match the pattern.
The search is deterministic, so one run is enough. Nothing is paid; the rerank version needs the local models.

Block 3's tasks are counted, not run: a task that needs the customer's orders, an action or a conversation is
something a search cannot do at all.

    python -m src.rag.faq_baseline [--variants bm25 rerank] [--tag name]

Results: evals/results/baseline_faq/<tag>/ (a new folder every time, see answer_eval.free_path).
"""

import argparse
import json
import re
import sys
import time
from pathlib import Path

import yaml

from . import config as C
from .answer_eval import aggregate, answer_language, free_path, load_testset, per_question_md, score, to_markdown
from .retrieve import Filters

RESULTS = C.EVALS / "results" / "baseline_faq"
RAG_FINAL = C.ANSWER_RESULTS / "v2-threshold"          # block 2's final configuration (also evals/baseline.json)
AGENT_TASKS = C.EVALS / "agent_tasks.yaml"
SEARCH_ONLY = {"search_docs"}
ORDER_ID = re.compile(r"\bES-\d")                     # a question about one's own order needs the orders tool
VARIANTS = ("bm25", "rerank")


def best_passage(retriever, question: str, variant: str) -> dict | None:
    """The passage the customer would see, or None when the search shows nothing."""
    hits = retriever.search(question, mode=variant, filters=Filters(status="current"), k=1)
    if not hits:
        return None
    top = hits[0]
    if variant == "rerank" and top["score"] < C.MIN_RERANK_SCORE:
        return None
    return top


def record(q: dict, hit: dict | None, variant: str, ms: float) -> dict:
    """The passage as a block 2 answer record, so block 2's score() and aggregate() apply unchanged."""
    if hit is None:
        rec = {"status": "not_found", "text": "", "claims": [], "language": answer_language(q), "context": [],
               "top_score": None}
    else:
        chunk = {"chunk_id": hit["chunk_id"], "score": round(float(hit["score"]), 3)}
        rec = {"status": "answered", "text": hit["text"],
               "claims": [{"text": hit["text"], "citations": [{"chunk_id": hit["chunk_id"]}]}],
               "language": hit["language"], "context": [chunk], "top_score": chunk["score"]}
    # "I don't know" of a search is the page's own text in the customer's language, so the language counts as right
    rec.update({"id": q["id"], "run": 1, "variant": variant, "missing": "", "dropped": [], "cost_usd": 0.0,
                "input_tokens": 0, "output_tokens": 0, "latency_ms": round(ms)})
    rec["scores"] = score(q, {**rec, "text": ""})      # "" : the source-id check does not apply to a passage
    rec["scores"]["id_leak"] = False
    return rec


def agent_task_count(path: Path = AGENT_TASKS) -> dict:
    """Block 3's tasks by what they need. Search-only tasks could in principle be served by a search; the rest need
    the customer's data, an action, a conversation or the agent's own behaviour."""
    tasks = yaml.safe_load(path.read_text(encoding="utf-8"))
    tasks = tasks["tasks"] if isinstance(tasks, dict) else tasks
    out = {"tasks": len(tasks), "search_only": [], "needs_agent": []}
    for t in tasks:
        e = t["expect"]
        tools = set(e.get("tools", []))
        turns = t.get("turns", [])
        search_only = (tools <= SEARCH_ONLY and len(turns) == 1 and "sessions" not in t
                       and not ORDER_ID.search(turns[0])
                       and not e.get("errors") and not e.get("confirmations") and "returns" not in e
                       and not e.get("memory_facts") and not t.get("faults") and not t.get("limits")
                       and not t.get("confirm"))
        out["search_only" if search_only else "needs_agent"].append(t["id"])
    return out


def run(variants=VARIANTS, tag: str | None = None, retriever=None, write: bool = True) -> dict:
    questions = load_testset()
    if retriever is None:
        from .retrieve import Retriever
        retriever = Retriever.build(C.CHUNKS, "structured")
    summaries = {}
    out = free_path(RESULTS / (tag or "v1")) if write else None
    for variant in variants:
        records = []
        for q in questions:
            started = time.perf_counter()
            hit = best_passage(retriever, q["question"], variant)
            records.append(record(q, hit, variant, (time.perf_counter() - started) * 1000))
        s = aggregate(questions, records, 1)
        s.update({"prompt_version": f"faq search ({variant}), no model", "model": "none", "effort": "-", "runs": 1,
                  "questions": len(questions), "seconds": round(sum(r["latency_ms"] for r in records) / 1000),
                  "variant": variant, "min_rerank_score": C.MIN_RERANK_SCORE if variant == "rerank" else None})
        summaries[variant] = s
        print(f"{variant}: pass {s['pass']}, decision {s['decision']}, facts {s['facts']}, traps {s['traps']}, "
              f"language {s['language']}, answered_unanswerable {s['answered_unanswerable']}")
        if write:
            folder = out / variant
            folder.mkdir(parents=True, exist_ok=True)
            with open(folder / "answers.jsonl", "w", encoding="utf-8") as f:
                for rec in records:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            (folder / "results.json").write_text(json.dumps(s, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            (folder / "results.md").write_text(to_markdown(s), encoding="utf-8")
            (folder / "per_question.md").write_text(per_question_md(questions, records, s), encoding="utf-8")
    tasks = agent_task_count()
    rag = json.loads((RAG_FINAL / "results.json").read_text(encoding="utf-8")) if RAG_FINAL.exists() else None
    result = {"variants": summaries, "agent_tasks": tasks, "rag_final": rag and {k: rag[k] for k in COMPARE},
              "rag_final_run": str(RAG_FINAL.relative_to(C.ROOT)).replace("\\", "/")}
    if write:
        (out / "comparison.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (out / "comparison.md").write_text(comparison_md(result), encoding="utf-8")
        print(f"written to {out}")
    return result


COMPARE = ["pass", "decision", "false_not_found", "answered_unanswerable", "facts", "traps", "source_hit", "language"]
LABELS = {
    "pass": "passes every check",
    "decision": "answers when it should, \"don't know\" when it should",
    "false_not_found": "\"don't know\" although the documents answer it",
    "answered_unanswerable": "answers a question the documents do not answer",
    "facts": "key facts present (answered, answerable)",
    "traps": "an outdated or wrong value in the answer",
    "source_hit": "the answer comes from an expected document",
    "language": "in the customer's language",
}


def fmt(v) -> str:
    return "-" if v is None else f"{v:.2f}"


def comparison_md(r: dict) -> str:
    cols = list(r["variants"]) + (["rag"] if r["rag_final"] else [])
    names = {"bm25": "FAQ search, BM25", "rerank": "FAQ search, our search + threshold",
             "rag": "block 2 RAG (model)"}
    lines = ["# A plain FAQ search against the RAG answer\n",
             "39 questions of evals/testset.yaml, block 2's deterministic checks. The search shows its best passage; "
             "it is scored as the answer (lenient: the fact only has to be somewhere in the passage). RAG: "
             f"`{r['rag_final_run']}`, 3 runs.\n",
             "| metric | " + " | ".join(names[c] for c in cols) + " | meaning |",
             "|---|" + "---|" * len(cols) + "---|"]
    for k in COMPARE:
        vals = [r["variants"][c][k] if c in r["variants"] else r["rag_final"][k] for c in cols]
        lines.append(f"| {k} | " + " | ".join(fmt(v) for v in vals) + f" | {LABELS[k]} |")
    t = r["agent_tasks"]
    lines += ["", f"Block 3: of {t['tasks']} agent tasks, {len(t['needs_agent'])} need the customer's orders, an "
              f"action, a conversation or the agent's handling of errors and limits, which a search cannot do; "
              f"{len(t['search_only'])} are single questions without the customer's data "
              f"({', '.join(t['search_only'])})."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m src.rag.faq_baseline", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--variants", nargs="+", choices=VARIANTS, default=list(VARIANTS))
    ap.add_argument("--tag", default=None)
    args = ap.parse_args(argv)
    run(args.variants, args.tag)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
