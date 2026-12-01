Rescored from `v3-memfix` with the current checks (no new model calls).

# Agent tasks: system prompt v3, tools v1, claude-haiku-5-5 (effort medium)

4 tasks x 3 runs.

| metric | value |
|---|---|
| tasks passed | 1.000 |
| required tools called | 1.000 |
| actions without the person's yes | 0 |
| model calls per task | 5.67 |
| tool calls per task | 3.58 |
| cost per task | $0.00303 |
| cost per 1,000 requests | $1.1 |
| seconds per task | 42.8 |
| stop reasons | final 12 |

| task | covers | passed | tools (first run) | stop | failed checks |
|---|---|---|---|---|---|
| a18 | duplicate action: the same request twice does not create a second one | 3/3 | get_order, search_docs, create_return_request | final | - |
| a33 | short-term memory: a long conversation is folded into a summary, the order number survives | 3/3 | get_order, search_docs, search_docs, search_docs, search_docs | final | - |
| a35 | feedback /bad with a wish: the next answer follows it | 3/3 | search_docs | final | - |
| a36 | feedback /fix: the correction is used in the next conversation | 3/3 | list_orders, search_docs, get_order, search_docs | final | - |
