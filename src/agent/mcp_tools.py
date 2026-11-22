"""The agent as an MCP client: the store-orders server's tools become agent tools.

The agent starts the server over stdio and tells it who the customer is through the server's environment
(STORE_CUSTOMER_ID): the session decides it, not the model. Tool names, descriptions and argument schemas come from
the server (tools/list). Responses are checked against the contract the agent was built against (the server's
response models): if the server starts answering in another format, the call fails with "bad_response" instead of
passing a broken answer on.
"""

import re
import sys
from contextlib import AsyncExitStack

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from src.mcp_server.server import Order, OrderList, Tracking

from . import config as C
from .faults import ServiceUnavailable
from .tools import Context, Tool, ToolArgumentError, ToolFailure

CONTRACT = {"get_order": Order, "list_orders": OrderList, "get_tracking": Tracking}
ERROR = re.compile(r"^(?:Error executing tool \S+: )?([a-z_]+): (.*)$", re.S)


def failure_from(text: str) -> ToolFailure:
    m = ERROR.match(text.strip())
    if m and m.group(1) in ("invalid_argument", "invalid_arguments"):
        return ToolArgumentError(m.group(2))
    if m:
        return ToolFailure(m.group(1), m.group(2))
    if "validation error" in text:     # the server's own schema check (a missing or wrong-type argument)
        return ToolArgumentError(text.split("\n", 1)[-1][:500])
    return ToolFailure("tool_error", text[:500])


class OrdersMCP:
    """async with OrdersMCP("c01") as mcp: mcp.tools() -> agent tools backed by the MCP server."""

    def __init__(self, customer_id: str | None, server=None):
        self.customer_id = customer_id
        self.server = server            # an MCPServer instance (tests: in-process); None: start the real one
        self._stack = AsyncExitStack()
        self.client: Client | None = None
        self.listed = []

    async def __aenter__(self) -> "OrdersMCP":
        target = self.server or StdioServerParameters(
            command=sys.executable, args=["-m", "src.mcp_server"], cwd=str(C.ROOT),
            env={"STORE_CUSTOMER_ID": self.customer_id or "", "STORE_DB": str(C.ORDERS_DB),
                 "PYTHONIOENCODING": "utf-8", "STORE_LOG_LEVEL": "ERROR"})   # refusals are in the trace
        self.client = await self._stack.enter_async_context(Client(target))
        self.listed = (await self.client.list_tools()).tools
        return self

    async def __aexit__(self, *exc) -> None:
        await self._stack.aclose()

    def _handler(self, name: str):
        async def call(args: dict, ctx: Context):
            try:
                result = await self.client.call_tool(name, args)
            except (ConnectionError, OSError) as e:      # the server went away: like a 503
                raise ServiceUnavailable(503) from e
            if result.is_error:
                raise failure_from(result.content[0].text if result.content else "")
            return result.structured_content
        return call

    def tools(self) -> list[Tool]:
        return [Tool(t.name, t.description or "", self._handler(t.name), input_schema=t.input_schema,
                     output_model=CONTRACT.get(t.name), safe=True) for t in self.listed]
