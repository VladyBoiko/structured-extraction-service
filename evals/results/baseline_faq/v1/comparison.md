# A plain FAQ search against the RAG answer

39 questions of evals/testset.yaml, block 2's deterministic checks. The search shows its best passage; it is scored as the answer (lenient: the fact only has to be somewhere in the passage). RAG: `evals/results/answers/v2-threshold`, 3 runs.

| metric | FAQ search, BM25 | FAQ search, our search + threshold | block 2 RAG (model) | meaning |
|---|---|---|---|---|
| pass | 0.26 | 0.36 | 0.90 | passes every check |
| decision | 0.87 | 0.82 | 0.95 | answers when it should, "don't know" when it should |
| false_not_found | 0.03 | 0.09 | 0.06 | "don't know" although the documents answer it |
| answered_unanswerable | 1.00 | 1.00 | 0.00 | answers a question the documents do not answer |
| facts | 0.38 | 0.62 | 0.97 | key facts present (answered, answerable) |
| traps | 0.12 | 0.19 | 0.00 | an outdated or wrong value in the answer |
| source_hit | 0.41 | 0.75 | 0.94 | the answer comes from an expected document |
| language | 0.97 | 0.87 | 1.00 | in the customer's language |

Block 3: of 36 agent tasks, 29 need the customer's orders, an action, a conversation or the agent's handling of errors and limits, which a search cannot do; 7 are single questions without the customer's data (a01, a02, a03, a04, a05, a31, a32).
