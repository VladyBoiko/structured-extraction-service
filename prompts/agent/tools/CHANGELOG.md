# Agent tool descriptions: changelog

Descriptions of the agent's local tools (`search_docs`, `create_return_request`). The version in use is
`TOOLS_VERSION` in `src/agent/config.py`. The MCP tools (`list_orders`, `get_order`, `get_tracking`) are described by
the server: `prompts/mcp/store_orders/`.

## v1

First version: when to call each tool and when not to, argument formats, what it returns. `search_docs` allows a
second or third search with other words when the first one does not answer, then "the documents do not cover it".
`create_return_request` says that the customer confirms it in a separate step and that missing values are asked
for, not guessed.
