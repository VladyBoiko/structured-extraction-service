# Answer evaluation: prompt faq search (bm25), no model

39 questions x 1 runs, none (effort -). Deterministic scorers only; per question details: [per_question.md](per_question.md).

Pipeline: `-`

| metric | value | meaning |
|---|---|---|
| pass | 0.26 [0.13–0.41] | answer passes all deterministic checks |
| decision | 0.87 [0.77–0.97] | answered when it should, said "I don't know" when it should |
| false_not_found | 0.03 [0.00–0.09] | "I don't know" although the documents answer it (of answerable questions) |
| answered_unanswerable | 1.00 | answered a question the documents do not answer |
| facts | 0.38 | all key facts present (of answered, answerable questions) |
| traps | 0.12 | a trap value in the answer |
| source_hit | 0.41 | at least one citation from an expected document |
| source_precision | 0.41 | share of citations from expected documents |
| retrieval_hit | 0.40 | an expected document is in the context |
| language | 0.97 | answer in the language of the question |
| id_leak | 0.00 | a source id like S1 shown to the customer |

[a–b]: 95% interval, bootstrap over questions.

| type | questions | pass |
|---|---|---|
| answerable | 11 | 0.18 |
| partial | 3 | 0.33 |
| trap | 21 | 0.33 |
| unanswerable | 4 | 0.00 |

| language | questions | pass |
|---|---|---|
| de | 8 | 0.12 |
| en | 11 | 0.27 |
| mixed | 1 | 1.00 |
| uk | 19 | 0.26 |

## Stability across runs

- passed in every run: 10 of 39
- unstable (passed in some runs): -
- failed in every run: t02, t03, t04, t05, t06, t07, t08, t09, t11, t13, t16, t18, t19, t21, t22, t24, t25, t26, t27, t28, t29, t30, t31, t32, t34, t35, t36, t37, t39
- statuses: {'answered': 38, 'not_found': 1}; claims dropped by the citation check: 0

## Cost and latency

- $0.0 per 1,000 questions ($0.0 per 1,000 that reach the model; the others stop at the retrieval threshold and cost nothing)
- tokens per model call: 0 in, 0 out (thinking included)
- latency per question that reaches the model: p50 0 ms, p95 0 ms
- this evaluation: $0.0, 0 s
