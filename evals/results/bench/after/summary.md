# Benchmark `after`

2026-12-04T17:43:19, commit `7ca8a86`, 3 run(s) x 40 queries, concurrency 1, Docker. Cache of answers off.

Cold start: ready after 6.2 s; first request TTFT 17.261 s, e2e 18.988 s.

| seconds | n | p50 | p95 | p99 | max |
|---|---|---|---|---|---|
| TTFT, all | 120 | 5.508 | 16.046 | 19.891 | 21.283 |
| e2e, all | 120 | 6.399 | 18.775 | 22.823 | 24.926 |
| TTFT, docs | 75 | 6.203 | 14.617 | 18.369 | 19.998 |
| e2e, docs | 75 | 7.184 | 16.579 | 23.186 | 24.926 |
| TTFT, agent | 45 | 2.416 | 15.151 | 20.47 | 21.283 |
| e2e, agent | 45 | 2.892 | 19.775 | 22.096 | 22.882 |
| TTFT, run 1 (new questions) | 40 | 6.656 | 16.114 | 19.923 | 21.283 |
| e2e, run 1 (new questions) | 40 | 7.921 | 18.248 | 22.762 | 22.882 |
| TTFT, runs 2+ (repeated) | 80 | 2.772 | 13.961 | 19.553 | 19.998 |
| e2e, runs 2+ (repeated) | 80 | 4.026 | 18.775 | 21.921 | 24.926 |
| e2e, search with a new translation | 56 | 9.579 | 21.485 | 23.802 | 24.926 |

Errors: 0 of 120.

Checks of the traps (`expect`, from the traces): 18 of 18 passed.

Stages per request (median / mean, ms; search stages summed over the searches of a request):

| stage | median | mean |
|---|---|---|
| first_call_ms | 1028.0 | 1091.9 |
| last_call_ms | 2043.5 | 2455.8 |
| last_call_first_text_ms | 1010.5 | 1198.2 |
| model_ms | 3449.5 | 4043.7 |
| tools_ms | 2679.5 | 2975.8 |
| model_calls | 2.0 | 2.4 |
| tool_calls | 1.0 | 1.6 |
| searches | 1.0 | 1.0 |
| translate_ms | 1295.2 | 1419.7 |
| first_search_ms | 147.3 | 148.5 |
| embed_ms | 278.6 | 326.0 |
| qdrant_ms | 145.6 | 181.2 |
| bm25_ms | 12.9 | 16.0 |
| rerank_ms | 2470.6 | 2819.7 |
| search_ms | 2492.7 | 2409.0 |
| embed_load_ms | None | - |
| rerank_load_ms | None | - |
| rerank_pairs | 10.0 | 8.5 |
| rerank_cached | 0.0 | 4.2 |
| queries | 4.0 | 5.2 |

Cost: $0.001006 per request, **$1.006 per 1000** (model $0.891, query translation $0.115); 13891 tokens per request.
