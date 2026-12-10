# Benchmark `smoke`

2026-12-04T15:59:46, commit `7ca8a86`, 1 run(s) x 5 queries, concurrency 1, Docker. Cache of answers off.

Cold start: ready after 9.3 s; first request TTFT 24.79 s, e2e 26.152 s.

| seconds | n | p50 | p95 | p99 | max |
|---|---|---|---|---|---|
| TTFT, all | 5 | 9.568 | 12.645 | 12.858 | 12.911 |
| e2e, all | 5 | 11.126 | 15.212 | 15.314 | 15.339 |
| TTFT, docs | 1 | 9.568 | 9.568 | 9.568 | 9.568 |
| e2e, docs | 1 | 11.126 | 11.126 | 11.126 | 11.126 |
| TTFT, agent | 4 | 6.891 | 12.711 | 12.871 | 12.911 |
| e2e, agent | 4 | 8.877 | 15.244 | 15.32 | 15.339 |
| TTFT, run 1 (new questions) | 5 | 9.568 | 12.645 | 12.858 | 12.911 |
| e2e, run 1 (new questions) | 5 | 11.126 | 15.212 | 15.314 | 15.339 |
| TTFT, runs 2+ (repeated) | 0 | - | - | - | - |
| e2e, runs 2+ (repeated) | 0 | - | - | - | - |
| e2e, search with a new translation | 3 | 14.706 | 15.276 | 15.326 | 15.339 |

Errors: 0 of 5.

Checks of the traps (`expect`, from the traces): 3 of 3 passed.

Stages per request (median / mean, ms; search stages summed over the searches of a request):

| stage | median | mean |
|---|---|---|
| first_call_ms | 1227.0 | 1529.8 |
| last_call_ms | 3583.0 | 3168 |
| last_call_first_text_ms | 1309.0 | 1517.6 |
| model_ms | 5203.0 | 5205 |
| tools_ms | 5897.0 | 3910 |
| model_calls | 2.0 | 2.2 |
| tool_calls | 1.0 | 1.6 |
| searches | 1.0 | 0.6 |
| translate_ms | 1183.6 | 1298.6 |
| embed_ms | 311.3 | 250.7 |
| qdrant_ms | 169.8 | 173.2 |
| bm25_ms | 12.1 | 15.8 |
| rerank_ms | 4514.6 | 4506.8 |
| search_ms | 5290.4 | 5187.1 |
| embed_load_ms | None | - |
| rerank_load_ms | None | - |
| rerank_pairs | 20.0 | 20 |
| queries | 4.0 | 4 |

Cost: $0.000904 per request, **$0.904 per 1000** (model $0.845, query translation $0.059); 12197 tokens per request.
