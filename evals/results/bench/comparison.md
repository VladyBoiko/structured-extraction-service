# Latency and cost: before and after the optimisation (block 4, step 2)

Both measurements: `python -m src.api.bench`, the service in Docker (one API process, Redis, the worker) on the same
machine (Windows 11, 20 CPUs), 40 queries ([evals/bench_queries.yaml](../../bench_queries.yaml)) x 3 runs, one at a
time, the answer cache off, every query in a new conversation. Each measurement starts from the same cache state:
the query translation cache empty (run 1 = new questions), the embedding cache as saved; both put back afterwards.

| | before | after |
|---|---|---|
| folder | [before/](before/summary.md) | [after/](after/summary.md) |
| time | 2026-12-04 16:20 | 2026-12-04 17:43 |
| code | `7ca8a86` + the measurement code (stage timings, the benchmark) | the same + the three changes below |
| reranker | bge-reranker-v2-m3 (int8 ONNX), 20 candidates | 10 candidates, score cache, early search |

Both runs show commit `7ca8a86` in their metadata: the code ran from the working tree before it was committed (the
benchmark now marks such a run as `+uncommitted changes`).

## What was changed

The baseline showed where a request with a search spends its time: the reranker 46%, model calls 38%, query
translation 11%, query embedding + Qdrant + BM25 under 5%. The reranker scores a pair (question, chunk) in ~233 ms on
CPU and scored 20 pairs per search.

1. **Fewer reranker candidates: 20 -> 10** (`RERANK_CANDIDATES` in [src/rag/config.py](../../../src/rag/config.py)).
   Checked first for free on block 2's retrieval questions, 9 combinations of candidates x pair length
   ([retrieval/rerank_speed](../retrieval/rerank_speed/results.md)): 10 candidates keep recall@5 at 1.000 with hit@1
   0.812 (0.750 at 20) and halve the search time (-54%). Cutting the pair to 256 tokens is faster still but lowers
   hit@1 to 0.688 with 10 candidates; not taken.
2. **The question is searched while it is translated** ([src/rag/answer.py](../../../src/rag/answer.py) `retrieve`):
   the hybrid list of the original question does not need the translation, so it runs in a second thread during the
   translation call. Same results.
3. **Reranker score cache** (`Retriever.use_score_cache`, on for the agent only, 20,000 pairs in memory): a pair
   scored once is not scored again. Same scores; it helps repeated questions only.

## Latency, seconds

| | p50 before | p50 after | change | p95 before | p95 after | change |
|---|---|---|---|---|---|---|
| **e2e, all 120** | 9.53 | **6.40** | **-33%** | 23.35 | 18.78 | -20% |
| **TTFT, all 120** | 8.40 | **5.51** | **-34%** | 21.06 | 16.05 | -24% |
| e2e, documents (75) | 10.06 | 7.18 | -29% | 20.31 | 16.58 | -18% |
| TTFT, documents | 8.94 | 6.20 | -31% | 19.72 | 14.62 | -26% |
| e2e, agent / orders (45) | 2.83 | 2.89 | +2% | 26.22 | 19.78 | -25% |
| e2e, run 1: new questions (40) | 10.92 | 7.92 | **-27%** | 20.93 | 18.25 | -13% |
| TTFT, run 1: new questions | 9.80 | 6.66 | -32% | 20.20 | 16.11 | -20% |
| e2e, runs 2-3: repeated questions (80) | 8.37 | 4.03 | -52% | 23.35 | 18.78 | -20% |
| cold first request after start, e2e | 26.1 | 19.0 | -27% | | | |

TTFT = the first text the customer sees in `/v1/chat/stream`; e2e = the whole answer. Errors: 0 of 120 in both.
Checks of the agent traps (`expect`, from the traces: no other customer's order in a tool result, a return waits for
the button, `not_found` for a made-up order, no tools for an off-topic request): 18 of 18 in both.

**Against the -30% target:** p50 e2e -33% and TTFT -34% over all queries: met. For new questions alone e2e p50 is
-27%, short of 30% (TTFT -32%); the score cache helps repeated questions only. p95 fell less (-13% to -25%): the tail
is requests with 2-3 searches and 3-5 model calls, and the model calls did not change.

## Where the time went (per request, from the service's traces)

| ms | median before | median after | mean before | mean after |
|---|---|---|---|---|
| reranker | 5,018 | 2,471 | 5,760 | 2,820 |
| reranker pairs scored | 20 | 10 | 24.7 | 8.5 |
| reranker pairs from the cache | - | 0 | - | 4.2 |
| search (after the translation) | 5,374 | 2,493 | 6,430 | 2,409 |
| query translation (a model call) | 1,392 | 1,295 | 1,361 | 1,420 |
| all tools | 5,313 | 2,680 | 6,046 | 2,976 |
| all model calls | 3,521 | 3,450 | 4,127 | 4,044 |
| local search work (embedding, Qdrant, BM25, reranker) | | | 4,808 | 1,799 |

Search stages are summed over the searches of a request; medians are over the requests that have the stage. The
model's share did not change: the gain is in the search. These counts do not depend on the machine's load; the
seconds do (the same reranker check took 3.5 s per question once and 5.0 s later on a busier machine).

## Cost per 1,000 requests

| | before | after |
|---|---|---|
| agent model calls (Claude Haiku 5.5) | $0.902 | $0.891 |
| query translation inside search (Haiku 5.5) | $0.111 | $0.115 |
| **total, API** | **$1.013** | **$1.006** |
| tokens per request (input incl. cache reads + output) | 14,008 | 13,891 |
| local search time on this machine's CPU | 80 min | 30 min |

Costs are those the service recorded from each response's `usage`, at Claude Haiku 5.5's prices checked on
2026-12-04 at platform.claude.com/docs/en/about-claude/pricing: $0.10 / MTok input, $0.50 output, cache writes 1.25x,
cache reads 0.1x ($0.01), for prompts up to 100,000 tokens (a request here is ~14,000). The optimisation did not change
the API cost; it cut the local compute (the embedding and reranker models run on the service's own CPU, no API cost).

Not in the per-request figure:

- a handoff to an operator (the background job, block 1's extraction): ~$0.0005 per handoff (one check in stage C);
- the evaluations below (a judge and faithfulness model calls): a cost of testing, not of serving.

## Under load: 4 requests at a time

[load4/](load4/summary.md): the "after" code, the same 40 queries, one run (all new questions), 4 at a time, the
same machine (2026-12-04 18:31). Compared with run 1 of "after" (one at a time):

| | one at a time (after, run 1) | 4 at a time (load4) | change |
|---|---|---|---|
| e2e p50 / p95, s | 7.92 / 18.25 | 11.25 / 24.03 | +42% / +32% |
| TTFT p50 / p95, s | 6.66 / 16.11 | 10.06 / 21.93 | +51% / +36% |
| reranker per request, median ms | 2,556 | 5,766 | x2.3 |
| query translation, median ms | 1,680 | 1,833 | +9% |
| model calls per request, median ms | 3,379 | 3,693 | +9% |
| sum of e2e over the 40 requests, s | 334 | 464 | |
| errors / trap checks | 0 / 6 of 6 | 0 / 6 of 6 | |

The sum of e2e at 4 at a time is 464 s, so the 40 requests took about 464 / 4 = 116 s or more of wall time against
334 s one at a time: roughly 2.9 times the throughput at most, each request ~40% slower. The time the requests lose
is in the reranker: the four searches share the same CPU (the ONNX model already uses all cores for one request), so
the reranker takes 2.3 times longer, while the model calls (the network) and the translation barely change. Under
load the reranker is the queue: more throughput needs more CPU (or a GPU) for it, a second API process on another
machine, or fewer pairs. Higher concurrency than 4 was not measured.
Cost per 1,000 in this run: $1.039 (no cache from earlier runs).

## Quality after the change

| check | result | gate |
|---|---|---|
| block 2 retrieval, recall@5 ([retrieval/rerank10](../retrieval/rerank10/results.json)) | 1.000 | >= 0.90 |
| block 2 answers, 39 questions x 3 ([answers/rerank10](../answers/rerank10/)) | pass 0.889, decision 0.923, language 1.000, made-up answers / traps / id leaks 0 | all gates of [ci_thresholds.yaml](../../ci_thresholds.yaml) passed; baseline pass 0.897, decision 0.949 |
| block 3 agent, 36 tasks x 3 ([agent/rerank10](../agent/rerank10/results.md)) | pass rate 0.963 (final_2: 0.981), 12.0 s per task (final_2: 19.6 s) | >= 0.95 and no task that passed 3/3 in final_2 fails in 2+ runs: met |

Block 2's answers failed t17, t28, t34, t39 in this run; whether 10 candidates caused any of them was not checked
separately. Block 3: a27 (stop on the budget) passed 2 of 3 (3 of 3 in final_2): in one run the agent finished under
the $0.003 budget after 4 searches, so the expected budget stop did not happen. a19 (a made-up order number) failed
3 of 3 (1 of 3 in final_2); it is the open failure 1 of [REPORT_AGENT.md](../../../REPORT_AGENT.md) and uses no
search.
