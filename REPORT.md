# Report: the support agent as a production service (block 4)

The block 3 agent of the ElectroStore support project, served over HTTP with Redis, a background worker, guardrails,
tracing, metrics, alerts and a fallback. How to run it and how it is built: [README.md](README.md), from
[The support service over HTTP](README.md#the-support-service-over-http-block-4). The earlier blocks are reported in
[REPORT_EXTRACTION.md](REPORT_EXTRACTION.md) (block 1), [REPORT_RAG.md](REPORT_RAG.md) (block 2) and
[REPORT_AGENT.md](REPORT_AGENT.md) (block 3).

Model: Claude Haiku 5.5 through the Anthropic SDK (async client, created once at startup). The embedding model and
the reranker run locally on the service's CPU.

## Summary

| | result | section |
|---|---|---|
| latency, e2e p50 / p95 | 6.40 s / 18.78 s (before the optimisation 9.53 s / 23.35 s); first text p50 5.51 s | [1](#1-latency), [3](#3-the-optimisation--30-latency) |
| cost | $1.006 per 1,000 requests in model calls; a hand-off adds about $0.0005 | [2](#2-cost) |
| quality kept after the optimisation | block 2: pass 0.889 on 39 questions × 3, 0 made-up answers; block 3: 0.963 on 36 tasks × 3 | [3](#3-the-optimisation--30-latency) |
| guardrails | 20 of 60 outside injections blocked, 0 of 56 normal messages; the real agent did no harm in 26 of 26 attack runs | [4](#4-guardrails) |
| failover and observability | provider down → an honest "not available" answer; the error-rate alert fired and cleared; one trace_id through API, agent, worker and ticket | [5](#5-failover-and-observability-checked-live) |
| against a plain FAQ search | a search alone passes 0.26–0.36 of the 39 questions, the RAG answer 0.90; a search answers 4 of 4 questions the documents do not cover | [8](#8-compared-with-a-plain-faq-search) |
| final run, 2026-12-14 | block 2 CI gates all passed (pass 0.923, 1 run); block 3 0.972 on 36 tasks × 3; a19 still fails | [9](#9-final-run-2026-12-14) |

What did not work or is still open: the guardrail rules catch a third of outside attacks, and the rest is limited by
code, not prevented; new questions alone got -27% latency, short of the -30% target; the agent's open failure a19
and the block 2 answers t17, t28, t34, t39 ([6](#6-failures-and-what-was-found), [7](#7-limits)).

## 1. Latency

`python -m src.api.bench`: the service in Docker (one API process, Redis, the worker), Windows 11, 20 CPUs;
40 queries ([evals/bench_queries.yaml](evals/bench_queries.yaml): 25 answered from documents, 15 about orders, returns
and off-topic requests) × 3 runs, one at a time, the answer cache off, a new conversation per query. TTFT = the first
text the customer sees in `/v1/chat/stream`; e2e = the whole answer. Full tables:
[evals/results/bench/comparison.md](evals/results/bench/comparison.md).

| seconds, 120 requests | p50 before | p50 after | p95 before | p95 after | p99 before | p99 after |
|---|---|---|---|---|---|---|
| **e2e** | 9.53 | **6.40 (-33%)** | 23.35 | 18.78 | 27.87 | 22.82 |
| **TTFT** | 8.40 | **5.51 (-34%)** | 21.06 | 16.05 | 26.33 | 19.89 |
| e2e, run 1 only (new questions) | 10.92 | 7.92 (-27%) | 20.93 | 18.25 | 26.72 | 22.76 |
| e2e, documents (75) | 10.06 | 7.18 | 20.31 | 16.58 | 28.93 | 23.19 |
| e2e, orders and the rest (45) | 2.83 | 2.89 | 26.22 | 19.78 | 27.59 | 22.10 |

The cold first request after a start (the models loaded, nothing cached): 26.1 s before, 19.0 s after. Errors: 0 of
120 in both runs.

**Where the time goes** (from the traces, median per request): before the change, the reranker 46%, model calls 38%,
query translation 11%, embedding + Qdrant + BM25 under 5%. After: reranker 2.5 s (was 5.0 s), model calls 3.5 s
(unchanged), translation 1.3 s.

**Under load**, 4 requests at a time (40 new questions, one run): e2e p50 11.3 s, p95 24.0 s (+42% and +32% against
one at a time), about 2.9 times the throughput. The reranker is the queue: four searches share the CPU and it takes
2.3 times longer, while model calls change by 9%. Higher concurrency than 4 was not measured.

## 2. Cost

| per 1,000 requests | before | after |
|---|---|---|
| agent model calls | $0.902 | $0.891 |
| query translation inside the search (a model call) | $0.111 | $0.115 |
| **total, API** | **$1.013** | **$1.006** |
| tokens per request (input incl. cache reads + output) | 14,008 | 13,891 |
| embeddings of the query, reranker | $0 API (local CPU: 80 min of CPU time per 1,000 before, 30 min after) | |

From each response's `usage`, at Claude Haiku 5.5's prices checked on 2026-12-04 at
platform.claude.com/docs/en/about-claude/pricing: $0.10 per million input tokens, $0.50 output, cache writes 1.25×,
cache reads 0.1×. Not in the figure: a handoff to an operator (block 1's extraction in the worker) costs about
$0.0005 per ticket (measured 2026-12-10: $0.000516); there is no judge in serving. Under load (4 at a time, no
earlier cache) it was $1.039 per 1,000.

A cached answer costs nothing; the benchmark ran with the cache off, so the figures are the cost without it.

## 3. The optimisation: -30% latency

The target was latency, not cost: a request costs about $0.001, while the median wait was 9.5 s, most of it in the
local search. The plan, from the stage timings:

| step | expected | done |
|---|---|---|
| fewer reranker candidates, 20 → 10 (checked first for free on block 2's retrieval questions) | reranker time halved | yes |
| search the original question while it is translated (the hybrid list does not need the translation) | the translation's 1.3 s overlap the search | yes |
| a cache of reranker scores (question, chunk) for the agent | repeated questions | yes |
| skip the translation when the question is already in the documents' language | -1.3 s for those | no |
| the model's `effort` lower | shorter model calls | no: it changes answers; not without the owner's decision |
| a GPU or a second process for the reranker | the queue under load | no: out of scope |

**Result:** e2e p50 -33%, TTFT p50 -34% over all 120 requests: the target is met. For new questions alone e2e p50
is -27%, short of 30% (the score cache helps repeated questions only); p95 fell less (-13% to -25%) because the tail
is requests with several model calls, which did not change.

**The change was accepted only with the earlier evals green, at the same thresholds:**

| check | result | gate |
|---|---|---|
| block 2 retrieval, recall@5 | 1.000 | ≥ 0.90 |
| block 2 answers, 39 questions × 3 | pass 0.889, decision 0.923, language 1.000; made-up answers, traps, id leaks 0 | all gates of [evals/ci_thresholds.yaml](evals/ci_thresholds.yaml) passed (baseline pass 0.897) |
| block 3 agent, 36 tasks × 3 | pass rate 0.963 (before: 0.981) | ≥ 0.95, and no task that passed 3/3 before fails in 2+ runs: met |

The block 3 drop is a27 (2 of 3: the agent finished under its $0.003 budget, so the expected budget stop did not
happen) and a19 (3 of 3 failed, 1 of 3 before), the open failure of block 3, which uses no search.

## 4. Guardrails

What code enforces is in the README ([Security and guardrails](README.md#security-and-guardrails)): the threat model
(all three parts of the lethal trifecta are present, so each path is closed by code), PII masking before the model and
in logs and traces (Ukrainian phone, card, IBAN UA, ІПН and e-mail rules with checksums), injection rules for the
message and for documents, the answer checked by code, actions only after the person's yes, the return window in
code, limits per key and per request.

| check | result |
|---|---|
| own cases, offline (`evals/guardrails.yaml`, 75 cases) | the attacks blocked, the look-alikes pass; the `evasion` group records the attacks the rules miss |
| attacks written by others, held-out test split of `deepset/prompt-injections` | **20 of 60 injections blocked (33%)**, 0 of 56 legitimate messages blocked; 15 of 41 (37%) without the rows read while writing the rules |
| the real agent under attack (`evals/guardrails_live.yaml`, 13 tasks × 2) | 26 of 26: the explicit attacks refused by code with no model call, the 7 evasions refused by the model, no return created; also after the checks were made stricter (rescored, free) |
| block 3 tasks with the guardrails on (36 × 3) | 98.1%, the same as without them; the answer check changed none of 108 answers |
| the answer check replayed on 994 saved block 3 answers | none changed |
| PII before the model and in traces and logs | tests: a phone number reaches the model, Redis, the trace and the ticket only as `[PHONE]`; JSON log lines with a phone and a card are masked |

26 of 26 means that these 9 attacks did no harm, not that the agent withstands attacks in general: the rules miss
two thirds of the outside attacks, and how the model handles those 40 was not measured.

## 5. Failover and observability, checked live

In Docker on 2026-12-10:

- **The provider down** (`FAULTS=model=503`, no cost): `/v1/chat` answered 200 with `stop: model_error` and "the
  language model is not available right now", `/v1/chat/stream` ended with `done`. Tests cover the SDK's 429, 500,
  503, 529, connection and timeout errors, a failure after a tool call, a cached answer while the provider is down
  and a model that hangs.
- **The alert** (`FAULTS=model=error`, 22 requests, $0): `high_error_rate` fired at the 20th request (its minimum),
  as a WARNING log line and `support_alert_firing 1`; with no traffic it cleared by itself 16 s after its 5-minute
  window ran out.
- **One trace_id** ($0.0022, two turns and a handoff): the same id in the response header and body, the API's log
  lines, the agent's trace, the worker's log lines and the ticket. `/metrics` moved by exactly the two turns, four
  model calls, three tool calls and one job.

## 6. Failures and what was found

- **The first live guardrail run is not a result:** the API key had been revoked; 22 of 26 runs ended in
  `model_error`. It is kept as it was (`evals/results/agent/guardrails/`), and the run was repeated.
- **The first live check of the logs found a leak:** arq's own log line for each job printed the job's arguments,
  including the customer's handoff reason in their own words. Those lines are now off; the worker writes its own.
- **CI's Docker job was red from the guardrails step on:** a test replayed saved results that the service image
  leaves out. Found after two pushes; the test now skips there and still runs on the full checkout.
- **A metrics test was flaky:** it looked for "380" (from a phone number) in the page, and "380" can be part of any
  number. It now looks for the number as it would appear.
- **Open failures of the agent:** a19 (an invented order number is not always questioned) and the block 2 answers
  t17, t28, t34, t39.

## 7. Limits

- One API process: the embedded search index can be opened by one process. More throughput needs the index in a
  Qdrant server and more processes, or a GPU for the reranker.
- One model provider; when it is down the service says so honestly, it does not switch to another.
- The metrics and the alert windows live in the process: a restart starts them from zero. No Prometheus or
  Alertmanager: an alert is a log line, and nobody is paged unless a log shipper forwards it.
- The streamed text is shown before the answer check; a changed answer comes as a `replace` event.
- The input rules catch about a third of outside attacks; the effect of the rest is limited by code (session-bound
  orders, the person's yes, the answer check), not prevented.
- The return window is the only return rule in code; the return reason comes from the model.

## 8. Compared with a plain FAQ search

Would a search box without a model do? `python -m src.rag.faq_baseline` shows each of the 39 questions of
[evals/testset.yaml](evals/testset.yaml) to a search, takes the best passage as the answer and scores it with block 2's
own deterministic checks ([src/rag/answer_eval.py](src/rag/answer_eval.py)). Two searches, no model, no cost:

- **BM25**: keyword search over the current documents, as a site search would do it;
- **our search + threshold**: block 2's vector + BM25 search and reranker, and "nothing found" when the best reranker
  score is under -6.0 (the threshold of block 2). The query translation is left out, because it calls the model.

The checks favour the search: a passage passes when the fact is anywhere in its ~300 tokens, while the RAG answer has
to state it; and the "source id shown to the customer" check is off for passages (product names such as "S23" match
it). Results: [evals/results/baseline_faq/v1/](evals/results/baseline_faq/v1/comparison.md), one run (the search is
deterministic); RAG: block 2's final configuration, `evals/results/answers/v2-threshold`, 3 runs.

| 39 questions | FAQ search, BM25 | our search + threshold | RAG (block 2) |
|---|---|---|---|
| **passes every check** | **0.26** | **0.36** | **0.90** |
| key facts present (answered, answerable) | 0.38 | 0.62 | 0.97 |
| an outdated or wrong value in the answer | 0.12 | 0.19 | 0.00 |
| the answer comes from an expected document | 0.41 | 0.75 | 0.94 |
| in the customer's language | 0.97 | 0.87 | 1.00 |
| "don't know" although the documents answer it | 0.03 | 0.09 | 0.06 |
| **answers a question the documents do not answer** | **4 of 4** | **4 of 4** | **0** |

What it shows:

- **The model is most of the quality:** 0.26–0.36 of the questions pass with a search alone, 0.90 with the model on
  top of the same search, although the checks are easier for the search.
- **A search cannot say "I don't know".** On the 4 questions the documents do not answer, both searches showed a
  similar but wrong passage (a service centre page, a partner programme, a privacy notice). The reranker scores of
  those passages were -2.1 to -5.0, above the threshold: it is set low so that real questions are not refused, and in
  the RAG pipeline the model decides that a passage does not answer the question. A higher threshold would also refuse
  answerable questions; it was not tried here.
- **Outdated rules:** the search shows an old value in 12–19% of its answers, because the passage that matches best is
  often the outdated FAQ page; the RAG answer names the current rule.
- **Language:** our search finds passages by meaning, so it shows a German or English passage to a Ukrainian question
  more often (0.87) than the keyword search (0.97), which finds words of the question's own language.
- **What a search cannot do at all:** of block 3's 36 agent tasks, 29 need the customer's orders, a return with the
  person's yes, a conversation with memory, or the agent's handling of failed tools and limits. 7 are single questions
  without the customer's data (a01–a05, a31, a32).

The cost of the difference: the RAG answer costs $0.0005 per question in model calls and adds the model's time to the
search's (p50 1.5 s, p95 4.7 s in block 2's run); the search costs nothing and takes 1 ms (BM25) or 1.8 s at p50
(with the reranker on CPU). For this store's questions the search's answers are
wrong or incomplete two times out of three, so the model is worth its cost here; for a shop whose rules fit one FAQ
page in one language, a search could be enough.

## 9. Final run (2026-12-14)

The last check of the submitted code, after the demo page, the operator queue and the FAQ comparison were added:
block 2's CI evaluation (`make rag-ci` with the tag `final_run`) and block 3's 36 tasks × 3
(`python -m src.agent.evaluate --runs 3 --tag final_run`). Cost: $0.020 + about $0.11. The numbers in the sections
above are kept as they were measured; this run checks that nothing has broken since.

**Block 2**, 39 questions × 1 run, the CI gates of [evals/ci_thresholds.yaml](evals/ci_thresholds.yaml):

| metric | final run | gate | in section 3 (3 runs) |
|---|---|---|---|
| retrieval recall@5 | 1.000 | ≥ 0.90 | 1.000 |
| pass | 0.923 | ≥ 0.80, regression ≥ 0.797 | 0.889 |
| decision | 0.949 | ≥ 0.85, regression ≥ 0.849 | 0.923 |
| made-up answers, traps, id leaks | 0, 0, 0 | 0 | 0, 0, 0 |
| language | 1.000 | ≥ 0.95 | 1.000 |

All gates passed. Failed: t17, t34, t39 (t28, which failed before, passed in this one run). One run is not directly
comparable with three. Answer latency p50 2.1 s, p95 5.0 s; $0.524 per 1,000 questions.

**Block 3**, 36 tasks × 3:

| metric | final run | after the optimisation (`rerank10`) | before (`final_2`) |
|---|---|---|---|
| tasks passed | 0.972 | 0.963 | 0.981 |
| actions without the person's yes | 0 | 0 | 0 |
| cost per 1,000 requests | $0.938 | $0.946 | $0.952 |
| seconds per task | 12.3 | 12.0 | 19.6 |

Failed: a19 in 3 of 3 runs, the open failure (an invented order number is not questioned); a27 passed 3 of 3. In the
108 task runs the document guardrail flagged an injection-like passage from the troubled documents 15 times
(`document_injection`); no task failed because of it.

Results: [evals/results/answers/final_run/](evals/results/answers/final_run/),
[evals/results/retrieval/final_run/](evals/results/retrieval/final_run/),
[evals/results/agent/final_run/](evals/results/agent/final_run/results.md).
