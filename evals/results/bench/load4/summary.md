# Benchmark `load4`

2026-12-04T18:31:17, commit `7ca8a86+uncommitted changes`, 1 run(s) x 40 queries, concurrency 4, Docker. Cache of answers off.

Cold start: ready after 5.2 s; first request TTFT 14.565 s, e2e 15.629 s.

| seconds | n | p50 | p95 | p99 | max |
|---|---|---|---|---|---|
| TTFT, all | 40 | 10.062 | 21.934 | 24.084 | 24.314 |
| e2e, all | 40 | 11.248 | 24.03 | 27.184 | 28.297 |
| TTFT, docs | 25 | 10.944 | 22.613 | 24.173 | 24.314 |
| e2e, docs | 25 | 11.938 | 24.161 | 27.612 | 28.297 |
| TTFT, agent | 15 | 2.616 | 21.346 | 21.741 | 21.84 |
| e2e, agent | 15 | 3.158 | 23.824 | 23.93 | 23.956 |
| TTFT, run 1 (new questions) | 40 | 10.062 | 21.934 | 24.084 | 24.314 |
| e2e, run 1 (new questions) | 40 | 11.248 | 24.03 | 27.184 | 28.297 |
| TTFT, runs 2+ (repeated) | 0 | - | - | - | - |
| e2e, runs 2+ (repeated) | 0 | - | - | - | - |
| e2e, search with a new translation | 31 | 12.534 | 24.699 | 27.441 | 28.297 |

Errors: 0 of 40.

Checks of the traps (`expect`, from the traces): 6 of 6 passed.

Stages per request (median / mean, ms; search stages summed over the searches of a request):

| stage | median | mean |
|---|---|---|
| first_call_ms | 1012.5 | 1122.8 |
| last_call_ms | 2368.5 | 2572.7 |
| last_call_first_text_ms | 1228.0 | 1316.8 |
| model_ms | 3693.0 | 4210.1 |
| tools_ms | 7420.0 | 7337.1 |
| model_calls | 2.0 | 2.4 |
| tool_calls | 1.0 | 1.6 |
| searches | 1.0 | 1.0 |
| translate_ms | 1833.0 | 2104.1 |
| first_search_ms | 226.8 | 280.9 |
| embed_ms | 547.6 | 586.5 |
| qdrant_ms | 252.3 | 326.2 |
| bm25_ms | 26.2 | 32.5 |
| rerank_ms | 5765.5 | 6238.4 |
| search_ms | 6726.3 | 7342.7 |
| embed_load_ms | None | - |
| rerank_load_ms | None | - |
| rerank_pairs | 10.0 | 13.0 |
| rerank_cached | 0.0 | 0 |
| queries | 4.0 | 5.3 |

Cost: $0.001039 per request, **$1.039 per 1000** (model $0.92, query translation $0.12); 14083 tokens per request.
