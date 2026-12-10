# Reranker: candidates x pair length

16 retrieval questions (evals/retrieval_questions.yaml), structure-aware chunks, hybrid + bge-m3 with the cached query translations. ms = mean search time per question on the machine that ran it (relative numbers are what matter). Configuration in use: 10 candidates, no cut.

| candidates | max tokens | hit@1 | recall@5 | MRR@10 | ms | vs 20/8192 | misses@5 |
|---|---|---|---|---|---|---|---|
| 20 | 8192 | 0.750 | 1.000 | 0.875 | 4970 | 0% | - |
| 20 | 384 | 0.750 | 1.000 | 0.865 | 4626 | -7% | - |
| 20 | 256 | 0.750 | 1.000 | 0.875 | 2815 | -43% | - |
| 15 | 8192 | 0.812 | 1.000 | 0.906 | 3742 | -25% | - |
| 15 | 384 | 0.812 | 1.000 | 0.906 | 3202 | -36% | - |
| 15 | 256 | 0.750 | 1.000 | 0.875 | 1815 | -63% | - |
| 10 | 8192 | 0.812 | 1.000 | 0.906 | 2310 | -54% | - |
| 10 | 384 | 0.812 | 1.000 | 0.906 | 2083 | -58% | - |
| 10 | 256 | 0.688 | 1.000 | 0.844 | 1491 | -70% | - |
