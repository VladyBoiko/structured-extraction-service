"""store-orders: an MCP server with read-only access to the signed-in customer's orders.

    python -m src.mcp_server            run over stdio (the agent starts it this way)
    python -m src.mcp_server seed       rebuild data/agent/orders.db from data/agent/orders.yaml

Who the customer is comes from the session (`STORE_CUSTOMER_ID` set by the application that starts the server), never
from a tool argument: the model cannot ask for another customer's data by naming them. Restrictions:
- three tools, each a fixed parameterised query; no SQL, shell or file access is exposed;
- the database is opened read-only;
- arguments are validated (format and length) before any query;
- an order or parcel of another customer returns "access_denied".
"""

import os
import re
import sqlite3
from pathlib import Path
from typing import Annotated, Literal

import yaml
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field

from . import db as D

TOOLS_DIR = D.ROOT / "prompts" / "mcp" / "store_orders"
TOOLS_VERSION = "v1"

ORDER_ID = re.compile(r"^ES-\d{5}$")
TRACKING = re.compile(r"^[A-Z0-9]{10,22}$")
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


# ---------------------------------------------------------------- response schemas (the agent validates them too)
class Item(BaseModel):
    product: str
    sku: str
    category: str
    quantity: int
    price: float


class Shipment(BaseModel):
    tracking_number: str
    carrier: str
    status: Literal["in_transit", "delivered", "delivery_failed"]
    last_city: str | None


class Order(BaseModel):
    order_id: str
    status: Literal["processing", "shipped", "delivered", "cancelled"]
    region: str
    ordered_at: str
    delivered_at: str | None
    payment_method: Literal["card", "cash_on_delivery", "instalments", "gift_card"]
    total: float
    currency: Literal["UAH", "EUR"]
    items: list[Item]
    shipments: list[Shipment]


class OrderSummary(BaseModel):
    order_id: str
    status: str
    ordered_at: str
    delivered_at: str | None
    products: list[str]


class OrderList(BaseModel):
    orders: list[OrderSummary]


class Tracking(Shipment):
    order_id: str


# ---------------------------------------------------------------- argument checks
def clean_order_id(value: str) -> str:
    v = (value or "").strip().upper()
    if len(v) > 20 or not ORDER_ID.match(v):
        raise ToolError(f"invalid_argument: order_id must look like ES-12345, got {value[:30]!r}")
    return v


def clean_tracking(value: str) -> str:
    v = (value or "").strip().upper().replace(" ", "")
    if len(v) > 30 or not TRACKING.match(v):
        raise ToolError(f"invalid_argument: tracking_number must be 10-22 letters and digits, got {value[:40]!r}")
    return v


def load_descriptions(version: str = TOOLS_VERSION) -> dict:
    return yaml.safe_load((TOOLS_DIR / f"{version}.yaml").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- the server
def build_server(customer_id: str | None, db_path: Path = D.DB, version: str = TOOLS_VERSION,
                 log_level: str = "WARNING") -> MCPServer:
    """A server bound to one customer (one session). customer_id None: every call answers "not_authenticated"."""
    texts = load_descriptions(version)
    desc = {name: t["description"] for name, t in texts["tools"].items()}
    arg = {name: t["args"] for name, t in texts["tools"].items()}
    con = D.connect_readonly(db_path)
    server = MCPServer(name="store-orders", instructions=texts["server"], version=version, log_level=log_level)

    def customer() -> str:
        if not customer_id:
            raise ToolError("not_authenticated: no customer is signed in for this session")
        return customer_id

    def owner_check(owner_query: str, key: str, what: str) -> None:
        row = con.execute(owner_query, (key,)).fetchone()
        if row is None:
            raise ToolError(f"not_found: no {what} {key}")
        if row["customer_id"] != customer():
            raise ToolError(f"access_denied: {what} {key} belongs to another customer; it cannot be shown in this "
                            f"session")

    def order_of(row: sqlite3.Row) -> Order:
        items = [Item(**dict(r)) for r in con.execute(D.ORDER_ITEMS, (row["order_id"],))]
        ships = [Shipment(**dict(r)) for r in con.execute(D.ORDER_SHIPMENTS, (row["order_id"],))]
        fields = {k: row[k] for k in ("order_id", "status", "region", "ordered_at", "delivered_at",
                                      "payment_method", "total", "currency")}
        return Order(**fields, items=items, shipments=ships)

    @server.tool(description=desc["list_orders"], annotations=READ_ONLY)
    def list_orders() -> OrderList:
        rows = con.execute(D.ORDERS_OF_CUSTOMER, (customer(),)).fetchall()
        return OrderList(orders=[
            OrderSummary(order_id=r["order_id"], status=r["status"], ordered_at=r["ordered_at"],
                         delivered_at=r["delivered_at"],
                         products=[i["product"] for i in con.execute(D.ORDER_ITEMS, (r["order_id"],))])
            for r in rows])

    @server.tool(description=desc["get_order"], annotations=READ_ONLY)
    def get_order(order_id: Annotated[str, Field(description=arg["get_order"]["order_id"], max_length=40)]) -> Order:
        oid = clean_order_id(order_id)
        owner_check(D.OWNER_OF_ORDER, oid, "order")
        return order_of(con.execute(D.ORDER, (oid, customer())).fetchone())

    @server.tool(description=desc["get_tracking"], annotations=READ_ONLY)
    def get_tracking(tracking_number: Annotated[str, Field(description=arg["get_tracking"]["tracking_number"],
                                                           max_length=40)]) -> Tracking:
        tn = clean_tracking(tracking_number)
        owner_check(D.OWNER_OF_SHIPMENT, tn, "parcel")
        return Tracking(**dict(con.execute(D.SHIPMENT, (tn, customer())).fetchone()))

    return server


def main() -> None:
    server = build_server(os.environ.get("STORE_CUSTOMER_ID") or None,
                          Path(os.environ.get("STORE_DB") or D.DB),
                          os.environ.get("STORE_TOOLS_VERSION") or TOOLS_VERSION,
                          os.environ.get("STORE_LOG_LEVEL") or "WARNING")
    server.run("stdio")
