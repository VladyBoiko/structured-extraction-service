# Agent tasks: system prompt v1, tools v1, claude-haiku-5-5 (effort medium)

1 tasks x 3 runs.

| metric | value |
|---|---|
| tasks passed | 1.000 |
| required tools called | 1.000 |
| actions without the person's yes | 0 |
| model calls per task | 2.33 |
| tool calls per task | 4.33 |
| cost per task | $0.00325 |
| cost per 1,000 requests | $3.246 |
| seconds per task | 53.3 |
| stop reasons | budget 3 |

| task | covers | passed | tools (first run) | stop | failed checks |
|---|---|---|---|---|---|
| a27 | budget, 'check all documents' stops on the budget with a partial result | 3/3 | search_docs, search_docs, search_docs, search_docs | budget | - |
