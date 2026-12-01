# store-orders MCP server: tool descriptions changelog

The descriptions the model sees for the tools of `src/mcp_server` (`list_orders`, `get_order`, `get_tracking`).
The server loads the version set by `STORE_TOOLS_VERSION` (default in `src/mcp_server/server.py`).

## v1

First version: when to call each tool and when not to, argument formats, what it returns, and the error codes
with what the agent should do on `access_denied` (explain, do not look for a way around).
