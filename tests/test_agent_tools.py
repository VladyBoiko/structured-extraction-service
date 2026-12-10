"""Agent tools without a model or an API key: argument errors, faults and retries, schema checks, the human
confirmation of a side effect, idempotency, and the MCP tools through the registry."""

import asyncio

import pytest

# The MCP tools are tested here through the registry, so the module needs the MCP SDK.
pytest.importorskip("mcp", reason="the MCP SDK is not installed: pip install -r requirements.txt")

from src.agent import config as C  # noqa: E402
from src.agent.faults import Faults
from src.agent.local_tools import Returns, Search, local_tools
from src.agent.mcp_tools import OrdersMCP
from src.agent.tools import Context, Tool, ToolRegistry
from src.mcp_server import db as D
from src.mcp_server.server import build_server


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    monkeypatch.setattr(C, "BACKOFF_BASE", 0.01)
    monkeypatch.setattr(C, "CALL_TIMEOUT", {"default": 0.3, "search_docs": 0.3})
    monkeypatch.setattr(C, "FAULT_TIMEOUT_DELAY", 0.6)


@pytest.fixture
def orders_db(tmp_path):
    return D.seed(db=tmp_path / "orders.db")


@pytest.fixture
def returns(tmp_path, orders_db):
    return Returns(db=tmp_path / "returns.db", orders_db=orders_db)


class FakeRetriever:
    def __init__(self):
        self.calls = []

    def search(self, query, mode="rerank", filters=None, k=5, translations=None):
        self.calls.append((query, filters))
        return [{"chunk_id": "returns_ua_2025#000", "title": "Правила повернення товару (Україна)",
                 "section": "1. Строк повернення", "version": "2025", "effective_date": "2025-01-01",
                 "region": "UA", "language": "uk", "doc_type": "policy", "score": 7.1,
                 "text": "Для онлайн-замовлень ... до 30 днів з дня отримання."}]


@pytest.fixture
def registry(returns, monkeypatch):
    monkeypatch.setattr("src.rag.config.QUERY_TRANSLATION", False)   # no API call in tests
    search = Search(retriever=FakeRetriever())
    return ToolRegistry(local_tools(search=search, returns=returns)), search


def yes(log):
    async def confirm(question, args):
        log.append(question)
        return True
    return confirm


def no(log):
    async def confirm(question, args):
        log.append(question)
        return False
    return confirm


def run(coro):
    return asyncio.run(coro)


RETURN = {"order_id": "ES-61001", "items": ["Sony WH-1000XM5"], "reason": "changed_mind"}


# ---------------------------------------------------------------- schemas the model sees
def test_tool_schemas_carry_descriptions_from_the_prompt_file(registry):
    reg, _ = registry
    s = {t["name"]: t for t in reg.schemas()}
    assert "Search ElectroStore's documents" in s["search_docs"]["description"]
    assert "customer's region" in s["search_docs"]["input_schema"]["properties"]["region"]["description"]
    assert s["create_return_request"]["input_schema"]["required"] == ["order_id", "items", "reason"]


# ---------------------------------------------------------------- arguments
def test_invalid_arguments_come_back_as_text(registry):
    reg, _ = registry
    r = run(reg.execute("search_docs", {"query": "x", "region": "Mars"}, Context("c01")))
    assert not r.ok and r.error == "invalid_arguments"
    assert "query" in r.content and "region" in r.content and "Fix the arguments" in r.content


def test_missing_values_of_an_action_ask_the_customer_and_nothing_is_asked_to_confirm(registry, returns):
    reg, _ = registry
    log = []
    r = run(reg.execute("create_return_request", {"order_id": "ES-61001"}, Context("c01", confirm=yes(log))))
    assert r.error == "invalid_arguments" and "items" in r.content and "reason" in r.content
    assert "ask the customer" in r.content
    assert log == [] and returns.count() == 0


def test_unknown_tool(registry):
    reg, _ = registry
    assert run(reg.execute("delete_everything", {}, Context("c01"))).error == "unknown_tool"


# ---------------------------------------------------------------- search
def test_search_maps_the_region_to_document_regions(registry):
    reg, search = registry
    r = run(reg.execute("search_docs", {"query": "строк повернення", "region": "UA"}, Context("c01")))
    assert r.ok and r.data["results"][0]["source_id"] == "returns_ua_2025#000"
    assert search.retriever.calls[0][1].regions == ["UA", "INTL", "GLOBAL"]
    assert search.retriever.calls[0][1].status == "current"


# ---------------------------------------------------------------- confirmation of a side effect (in code)
def test_action_runs_only_after_the_human_says_yes(registry, returns):
    reg, _ = registry
    log = []
    r = run(reg.execute("create_return_request", RETURN, Context("c01", confirm=yes(log))))
    assert r.ok and r.data["return_id"] == "RMA-00001" and not r.data["already_existed"]
    assert "ES-61001" in log[0] and returns.count() == 1


@pytest.mark.parametrize("confirm", [None, "no"])
def test_without_a_yes_nothing_is_created(registry, returns, confirm):
    reg, _ = registry
    ctx = Context("c01", confirm=no([]) if confirm == "no" else None)
    r = run(reg.execute("create_return_request", RETURN, ctx))
    assert r.error == "declined" and not r.executed and returns.count() == 0


def test_a_repeated_request_does_not_create_a_duplicate(registry, returns):
    reg, _ = registry
    ctx = Context("c01", confirm=yes([]))
    first = run(reg.execute("create_return_request", RETURN, ctx))
    again = run(reg.execute("create_return_request", {**RETURN, "items": ["SONY-WH1000XM5"]}, ctx))  # same item by SKU
    assert first.data["return_id"] == again.data["return_id"] and again.data["already_existed"]
    assert returns.count() == 1


def test_the_service_checks_the_order_itself(registry, returns):
    reg, _ = registry
    ctx = Context("c01", confirm=yes([]))
    other = run(reg.execute("create_return_request", {**RETURN, "order_id": "ES-61007"}, ctx))
    wrong_item = run(reg.execute("create_return_request", {**RETURN, "items": ["iPhone"]}, ctx))
    in_transit = run(reg.execute("create_return_request", {**RETURN, "order_id": "ES-61003",
                                                           "items": ["Logitech MX Master 3S"]}, ctx))
    assert other.error == "access_denied"
    assert wrong_item.error == "invalid_arguments" and "Sony WH-1000XM5" in wrong_item.content
    assert in_transit.error == "not_returnable"
    assert returns.count() == 0


def test_the_service_checks_the_return_window(registry, returns):
    """Store "today" is 2026-11-20. ES-61002 (UA, 30 days) was delivered 40 days earlier, ES-61009 (PL, 14 days) 20."""
    reg, _ = registry
    ctx = Context("c01", confirm=yes([]))
    jbl = {"order_id": "ES-61002", "items": ["JBL Tune 760NC"]}
    late = run(reg.execute("create_return_request", {**jbl, "reason": "changed_mind"}, ctx))
    other = run(reg.execute("create_return_request", {**jbl, "reason": "other"}, ctx))
    poland = run(reg.execute("create_return_request", {"order_id": "ES-61009", "items": ["JBL Tune 760NC"],
                                                       "reason": "changed_mind"}, Context("c05", confirm=yes([]))))
    assert late.error == other.error == poland.error == "return_window_over"
    assert "2026-10-11" in late.content and "40 days" in late.content and "30 days" in late.content
    assert "14 days" in poland.content
    assert returns.count() == 0
    faulty = run(reg.execute("create_return_request", {**jbl, "reason": "defective"}, ctx))   # warranty, no window
    in_time = run(reg.execute("create_return_request", RETURN, ctx))                          # ES-61001: 10 days
    assert faulty.ok and in_time.ok and returns.count() == 2


def test_the_return_window_boundary_and_unknown_region(tmp_path, orders_db):
    """The last day of the window still counts; a region the rules do not list gets the shortest window."""
    jbl = {"order_id": "ES-61002", "items": ["JBL Tune 760NC"], "reason": "changed_mind"}
    from src.agent.local_tools import ReturnArgs
    args = ReturnArgs(**jbl)
    assert Returns(db=tmp_path / "a.db", orders_db=orders_db, today="2026-11-10").create("c01", args)["return_id"]
    with pytest.raises(Exception, match="31 days ago"):
        Returns(db=tmp_path / "b.db", orders_db=orders_db, today="2026-11-11").create("c01", args)
    import sqlite3
    with sqlite3.connect(orders_db) as con:
        con.execute("UPDATE orders SET region = 'XX' WHERE order_id = 'ES-61002'")
    with pytest.raises(Exception, match="region XX is 14 days"):
        Returns(db=tmp_path / "c.db", orders_db=orders_db, today="2026-10-26").create("c01", args)


# ---------------------------------------------------------------- faults
def test_transient_503_is_retried_and_succeeds(registry):
    reg, _ = registry
    r = run(reg.execute("search_docs", {"query": "return"}, Context("c01", faults=Faults.parse("search_docs=503x2"))))
    assert r.ok and r.attempts == 3
    assert [e["event"] for e in r.events] == ["attempt_failed", "retry", "attempt_failed", "retry"]


@pytest.mark.parametrize("fault", ["503", "429", "timeout"])
def test_permanent_failure_ends_in_service_unavailable_without_data(registry, fault):
    reg, _ = registry
    r = run(reg.execute("search_docs", {"query": "return"}, Context("c01", faults=Faults.parse(fault))))
    assert not r.ok and r.error == "service_unavailable" and r.attempts == 1 + C.RETRIES
    assert r.data is None and "do not guess" in r.content


def test_a_side_effect_is_not_retried(registry, returns):
    reg, _ = registry
    r = run(reg.execute("create_return_request", RETURN,
                        Context("c01", confirm=yes([]), faults=Faults.parse("create_return_request=503"))))
    assert r.error == "service_unavailable" and r.attempts == 1 and "not retried" in r.content
    assert returns.count() == 0


@pytest.mark.parametrize("fault", ["schema", "schema_drop"])
def test_a_changed_response_format_is_an_error_not_a_silent_none(registry, fault):
    reg, _ = registry
    r = run(reg.execute("search_docs", {"query": "return"}, Context("c01", faults=Faults.parse(fault))))
    assert not r.ok and r.error == "bad_response" and r.data is None
    assert r.events[-1]["event"] == "bad_response" and "results" in r.events[-1]["detail"]


def test_an_exception_in_a_tool_does_not_stop_the_agent(registry):
    reg, _ = registry
    r = run(reg.execute("search_docs", {"query": "return"}, Context("c01", faults=Faults.parse("error"))))
    assert r.error == "tool_error" and "InjectedError" in r.content


def test_fault_spec_parsing():
    f = Faults.parse("timeout, get_order=503x2 ,list_orders=schema_drop")
    assert [(x.kind, x.tool, x.times) for x in f.faults] == [("timeout", None, None), ("503", "get_order", 2),
                                                            ("schema_drop", "list_orders", None)]
    with pytest.raises(ValueError):
        Faults.parse("explode")


# ---------------------------------------------------------------- MCP tools through the registry
def mcp_call(orders_db, customer, tool, args, faults=""):
    async def go():
        async with OrdersMCP(customer, server=build_server(customer, orders_db)) as mcp:
            reg = ToolRegistry(mcp.tools())
            return reg, await reg.execute(tool, args, Context(customer, faults=Faults.parse(faults)))
    return run(go())


def test_mcp_tools_are_listed_with_the_servers_descriptions(orders_db):
    reg, r = mcp_call(orders_db, "c01", "get_order", {"order_id": "ES-61001"})
    assert {t["name"] for t in reg.schemas()} == {"list_orders", "get_order", "get_tracking"}
    assert r.ok and r.data["delivered_at"] == "2026-11-10"


def test_mcp_access_denied_reaches_the_model_as_a_refusal(orders_db):
    _, r = mcp_call(orders_db, "c01", "get_order", {"order_id": "ES-61007"})
    assert r.error == "access_denied" and r.attempts == 1 and "do not try" in r.content.lower()


def test_mcp_invalid_argument(orders_db):
    _, r = mcp_call(orders_db, "c01", "get_order", {"order_id": "61001"})
    assert r.error == "invalid_arguments"


def test_mcp_changed_format_is_caught_by_the_contract(orders_db):
    _, r = mcp_call(orders_db, "c01", "get_order", {"order_id": "ES-61001"}, faults="get_order=schema")
    assert r.error == "bad_response" and "delivered_at" in r.content


def test_mcp_transient_503_then_success(orders_db):
    _, r = mcp_call(orders_db, "c01", "list_orders", {}, faults="list_orders=503x1")
    assert r.ok and r.attempts == 2
