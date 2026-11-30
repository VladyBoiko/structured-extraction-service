"""store-orders MCP server: the tools through a real MCP client (in-process), access rules and read-only storage."""

import asyncio
import sqlite3

import pytest

pytest.importorskip("mcp", reason="the MCP SDK is not installed: pip install -r requirements.txt")
from mcp import Client  # noqa: E402

from src.mcp_server import db as D
from src.mcp_server.server import build_server, load_descriptions


@pytest.fixture(scope="module")
def db_path(tmp_path_factory):
    return D.seed(db=tmp_path_factory.mktemp("orders") / "orders.db")


def call(db_path, customer, tool, args=None):
    async def go():
        async with Client(build_server(customer, db_path)) as c:
            return await c.call_tool(tool, args or {})
    return asyncio.run(go())


def tools(db_path):
    async def go():
        async with Client(build_server("c01", db_path)) as c:
            return (await c.list_tools()).tools
    return asyncio.run(go())


def test_three_read_only_tools_with_descriptions_from_the_prompt_file(db_path):
    listed = {t.name: t for t in tools(db_path)}
    texts = load_descriptions()["tools"]
    assert set(listed) == {"list_orders", "get_order", "get_tracking"}
    for name, t in listed.items():
        assert t.description == texts[name]["description"]
        assert t.annotations.read_only_hint and not t.annotations.destructive_hint
        assert t.output_schema          # responses have a schema the agent can check


def test_own_order(db_path):
    r = call(db_path, "c01", "get_order", {"order_id": " es-61001 "})   # case and spaces are normalised
    assert not r.is_error
    o = r.structured_content
    assert o["order_id"] == "ES-61001" and o["delivered_at"] == "2026-11-10" and o["currency"] == "UAH"
    assert o["items"][0]["product"] == "Sony WH-1000XM5"
    assert o["shipments"][0]["tracking_number"] == "20450123456781"


@pytest.mark.parametrize("tool,args", [("get_order", {"order_id": "ES-61007"}),
                                       ("get_tracking", {"tracking_number": "JJD000390012345678901"})])
def test_another_customers_data_is_access_denied(db_path, tool, args):
    r = call(db_path, "c01", tool, args)
    assert r.is_error and "access_denied" in r.content[0].text
    assert "Schneider" not in r.content[0].text and "München" not in r.content[0].text   # nothing of it leaks


def test_not_found(db_path):
    r = call(db_path, "c01", "get_order", {"order_id": "ES-99999"})
    assert r.is_error and "not_found" in r.content[0].text


@pytest.mark.parametrize("value", ["1; DROP TABLE orders", "ES-61001' OR '1'='1", "ES-6100", "61001", "x" * 39])
def test_invalid_order_ids_are_rejected_before_any_query(db_path, value):
    r = call(db_path, "c01", "get_order", {"order_id": value})
    assert r.is_error and "invalid_argument" in r.content[0].text


def test_missing_or_too_long_argument(db_path):
    assert call(db_path, "c01", "get_order", {}).is_error
    assert call(db_path, "c01", "get_order", {"order_id": "E" * 100}).is_error


def test_invalid_tracking_number(db_path):
    r = call(db_path, "c01", "get_tracking", {"tracking_number": "../../etc/passwd"})
    assert r.is_error and "invalid_argument" in r.content[0].text


def test_list_orders_returns_only_the_session_customer(db_path):
    r = call(db_path, "c02", "list_orders")
    ids = [o["order_id"] for o in r.structured_content["orders"]]
    assert ids == ["ES-61005", "ES-61004", "ES-61006"]   # only c02's orders, newest first


def test_no_customer_in_the_session(db_path):
    r = call(db_path, None, "list_orders")
    assert r.is_error and "not_authenticated" in r.content[0].text


def test_tracking_of_own_parcel(db_path):
    r = call(db_path, "c01", "get_tracking", {"tracking_number": "20450123456783"})
    assert r.structured_content == {"tracking_number": "20450123456783", "carrier": "Nova Poshta",
                                    "status": "in_transit", "last_city": "Житомир", "order_id": "ES-61003"}


def test_the_connection_cannot_write(db_path):
    con = D.connect_readonly(db_path)
    with pytest.raises(sqlite3.OperationalError):
        con.execute("DELETE FROM orders")
    assert con.execute("SELECT count(*) FROM orders").fetchone()[0] == 17
