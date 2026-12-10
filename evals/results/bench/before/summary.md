# Benchmark `before`

2026-12-04T16:20:59, commit `7ca8a86`, 3 run(s) x 40 queries, concurrency 1, Docker. Cache of answers off.

Cold start: ready after 6.2 s; first request TTFT 24.591 s, e2e 26.143 s.

| seconds | n | p50 | p95 | p99 | max |
|---|---|---|---|---|---|
| TTFT, all | 120 | 8.402 | 21.057 | 26.333 | 31.637 |
| e2e, all | 120 | 9.531 | 23.35 | 27.874 | 36.33 |
| TTFT, docs | 75 | 8.941 | 19.721 | 24.793 | 31.637 |
| e2e, docs | 75 | 10.057 | 20.306 | 28.929 | 36.33 |
| TTFT, agent | 45 | 2.376 | 24.603 | 26.192 | 26.44 |
| e2e, agent | 45 | 2.828 | 26.217 | 27.593 | 28.087 |
| TTFT, run 1 (new questions) | 40 | 9.802 | 20.195 | 24.228 | 25.403 |
| e2e, run 1 (new questions) | 40 | 10.921 | 20.93 | 26.716 | 26.964 |
| TTFT, runs 2+ (repeated) | 80 | 6.997 | 21.057 | 27.531 | 31.637 |
| e2e, runs 2+ (repeated) | 80 | 8.365 | 23.35 | 29.818 | 36.33 |
| e2e, search with a new translation | 50 | 12.987 | 25.509 | 31.741 | 36.33 |

Errors: 0 of 120.

Checks of the traps (`expect`, from the traces): 18 of 18 passed.

Stages per request (median / mean, ms; search stages summed over the searches of a request):

| stage | median | mean |
|---|---|---|
| first_call_ms | 997.0 | 1058.4 |
| last_call_ms | 2319.5 | 2521.8 |
| last_call_first_text_ms | 1098.0 | 1266.1 |
| model_ms | 3521.0 | 4127.3 |
| tools_ms | 5313.0 | 6045.6 |
| model_calls | 2.0 | 2.4 |
| tool_calls | 1.0 | 1.6 |
| searches | 1.0 | 1.0 |
| translate_ms | 1391.5 | 1361.2 |
| embed_ms | 315.0 | 384.5 |
| qdrant_ms | 154.4 | 183.6 |
| bm25_ms | 11.8 | 17.2 |
| rerank_ms | 5017.6 | 5759.6 |
| search_ms | 5373.9 | 6430.3 |
| embed_load_ms | None | - |
| rerank_load_ms | None | - |
| rerank_pairs | 20.0 | 24.7 |
| queries | 4.0 | 5.2 |

Cost: $0.001013 per request, **$1.013 per 1000** (model $0.902, query translation $0.111); 14008 tokens per request.
