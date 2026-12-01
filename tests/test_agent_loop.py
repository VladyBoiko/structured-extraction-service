"""The agent loop with a scripted model (no API key): limits and stop reasons, partial results, tool errors passed
back as is_error, the human confirmation of an action, and the trace."""

import asyncio
import json
from types import SimpleNamespace as NS

import pytest

from src.agent import config as C
from src.agent.agent import Agent, Customer
from src.agent.faults import Faults
from src.agent.local_tools import Returns, Search, local_tools
from src.agent.tools import ToolRegistry
from src.mcp_server import db as D


def usage(i=1000, o=100):
    return NS(input_tokens=i, output_tokens=o, cache_creation_input_tokens=0, cache_read_input_tokens=0,
              model_dump=lambda **k: {"input_tokens": i, "output_tokens": o})


def text(t, i=1000, o=100):
    return NS(stop_reason="end_turn", content=[NS(type="text", text=t)], usage=usage(i, o))


def tool(name, args, i=1000, o=100, uid=None):
    return NS(stop_reason="tool_use", usage=usage(i, o),
              content=[NS(type="tool_use", id=uid or f"tu_{name}", name=name, input=args)])


class Model:
    """Returns the scripted responses in order; records what it was sent."""

    def __init__(self, *responses, delay=0.0):
        self.responses, self.delay, self.sent = list(responses), delay, []
        self.messages = self

    async def create(self, **kw):
        offered = kw.get("tool_choice") != {"type": "none"}
        assert "tools" in kw                     # always sent: thinking blocks are bound to the tool list
        self.sent.append({"tools": offered, "messages": list(kw["messages"])})
        if self.delay:
            await asyncio.sleep(self.delay)
        if not offered:                  # like the real API: with tool_choice none the model can only answer
            return self.responses.pop()
        return self.responses.pop(0)


class FakeRetriever:
    def search(self, query, mode="rerank", filters=None, k=5, translations=None):
        return [{"chunk_id": "returns_ua_2025#000", "title": "Правила повернення товару (Україна)",
                 "section": "1. Строк повернення", "version": "2025", "effective_date": "2025-01-01",
                 "region": "UA", "language": "uk", "doc_type": "policy", "score": 7.1, "text": "30 днів"}]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr("src.rag.config.QUERY_TRANSLATION", False)
    monkeypatch.setattr(C, "BACKOFF_BASE", 0.01)
    orders = D.seed(db=tmp_path / "orders.db")
    returns = Returns(db=tmp_path / "returns.db", orders_db=orders)
    registry = ToolRegistry(local_tools(search=Search(retriever=FakeRetriever()), returns=returns))
    return registry, returns, tmp_path


def agent(setup, model, confirm=None, faults=None, **limits):
    registry, _, tmp = setup
    return Agent(registry, Customer("c01", "UA", "uk"), client=model, confirm=confirm, faults=faults,
                 limits=limits or None, trace_file=tmp / "trace.jsonl")


def run(a, q="питання"):
    return asyncio.run(a.ask(q))


SEARCH = {"query": "строк повернення", "region": "UA"}


def test_answer_without_tools(setup):
    m = Model(text("Привіт! Я допомагаю з замовленнями і правилами магазину."))
    r = run(agent(setup, m), "Привіт")
    assert r.stop == "final" and r.steps == 1 and r.tool_calls == [] and "Привіт" in r.text
    assert m.sent[0]["tools"]


def test_tool_then_answer_and_the_trace(setup):
    m = Model(tool("search_docs", SEARCH), text("30 днів [Правила повернення товару (Україна), 1. Строк повернення]"))
    a = agent(setup, m)
    r = run(a)
    assert r.stop == "final" and [c["name"] for c in r.tool_calls] == ["search_docs"]
    result_msg = m.sent[1]["messages"][-1]["content"][0]
    assert result_msg["type"] == "tool_result" and "returns_ua_2025" in result_msg["content"]
    trace = json.loads((setup[2] / "trace.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert trace["stop"] == "final" and [e["type"] for e in trace["events"]] == ["model_call", "tool", "model_call"]
    assert trace["system_version"] == C.SYSTEM_VERSION and trace["cost_usd"] > 0


def test_step_limit_ends_with_a_call_without_tools(setup):
    m = Model(*[tool("search_docs", {**SEARCH, "query": f"q{i}"}, uid=f"t{i}") for i in range(3)],
              text("Частково: знайшов строк 30 днів, решту не перевірив."))
    r = run(agent(setup, m, max_steps=4))
    assert r.stop == "max_steps" and r.steps == 4 and "Частково" in r.text
    assert [s["tools"] for s in m.sent] == [True, True, True, False]
    assert m.sent[-1]["messages"][-1]["role"] == "system"     # the instruction to answer with what it has


def test_budget_stops_the_search_and_returns_a_partial_answer(setup):
    expensive = 40_000      # input tokens per call: $0.004 each
    m = Model(*[tool("search_docs", {**SEARCH, "query": f"doc {i}"}, i=expensive, uid=f"t{i}") for i in range(10)],
              text("Перевірив частину документів; решту не встиг.", i=expensive))
    r = run(agent(setup, m, budget_usd=0.02, max_steps=50), "Перевір усі документи")
    assert r.stop == "budget" and r.text.startswith("Перевірив частину")
    assert r.cost_usd < 0.02 + 0.005                       # it stopped near the budget, not after 10 searches
    assert m.sent[-1]["tools"] is False


def test_past_the_hard_budget_only_the_answer_call_is_made(setup):
    m = Model(tool("search_docs", SEARCH, i=300_000), text("Встиг перевірити лише строк: 30 днів."))  # $0.03 > budget
    r = run(agent(setup, m, budget_usd=0.02))
    assert r.stop == "budget" and r.steps == 2 and r.text.startswith("Встиг")
    assert [s["tools"] for s in m.sent] == [True, False]


def test_many_tools_in_one_step_stop_at_the_soft_budget(setup):
    calls = [NS(type="tool_use", id=f"t{i}", name="search_docs", input={**SEARCH, "query": f"q{i}"}) for i in range(5)]
    m = Model(NS(stop_reason="tool_use", usage=usage(170_000), content=calls), text("Частковий результат."))
    r = run(agent(setup, m, budget_usd=0.02))            # the first call alone uses 85% of the budget
    sent = m.sent[1]["messages"][-2]["content"]          # tool results (the system note is after them)
    assert all(x["is_error"] and "Not run" in x["content"] for x in sent)
    assert r.tool_calls == [] and r.stop == "budget" and r.text == "Частковий результат."


def test_request_timeout(setup, monkeypatch):
    monkeypatch.setattr(C, "FINAL_CALL_RESERVE", 0.0)
    m = Model(text("late"), delay=3)
    r = run(agent(setup, m, timeout=1.0))
    assert r.stop == "timeout" and "Не вдалося завершити" in r.text


def test_tool_errors_go_back_to_the_model_as_is_error(setup):
    m = Model(tool("search_docs", {"query": "x", "region": "Mars"}), text("Уточніть, будь ласка."))
    r = run(agent(setup, m))
    sent = m.sent[1]["messages"][-1]["content"][0]
    assert sent["is_error"] is True and "invalid_arguments" in sent["content"]
    assert r.stop == "final" and r.tool_calls[0]["error"] == "invalid_arguments"


def test_unavailable_service_is_reported_not_invented(setup):
    m = Model(tool("search_docs", SEARCH), text("Сервіс зараз недоступний."))
    a = agent(setup, m, faults=Faults.parse("search_docs=503"))
    r = run(a)
    sent = m.sent[1]["messages"][-1]["content"][0]
    assert sent["is_error"] and "service_unavailable" in sent["content"]
    assert r.tool_calls[0]["error"] == "service_unavailable"


def test_action_needs_the_persons_yes(setup):
    _, returns, _ = setup
    ret = {"order_id": "ES-61001", "items": ["Sony WH-1000XM5"], "reason": "changed_mind"}
    asked = []

    async def no(question, args):
        asked.append(question)
        return False

    m = Model(tool("create_return_request", ret), text("Добре, заявку не створено."))
    r = run(agent(setup, m, confirm=no))
    assert asked and returns.count() == 0 and r.tool_calls[0]["error"] == "declined"
    assert not r.tool_calls[0]["executed"]


def test_the_conversation_keeps_its_history(setup):
    m = Model(text("Вітаю!"), text("Ви питали про повернення."))
    a = agent(setup, m)
    run(a, "Привіт")
    run(a, "Про що я питав?")
    roles = [x["role"] for x in m.sent[1]["messages"]]
    assert roles == ["user", "assistant", "user"]


def test_the_budget_counts_the_next_call_that_reads_the_tool_results(setup):
    # step 1 is cheap ($0.0003), but its 3 results will make step 2 read a lot: the agent must not offer tools again
    calls = [NS(type="tool_use", id=f"t{i}", name="search_docs", input={**SEARCH, "query": f"q{i}"}) for i in range(3)]
    m = Model(NS(stop_reason="tool_use", usage=usage(3000), content=calls), text("Частково."))
    import src.agent.local_tools as LT
    big = [{"chunk_id": f"d#{i:03d}", "title": "T", "section": "S", "version": None, "effective_date": None,
            "region": "UA", "language": "uk", "doc_type": "policy", "score": 1.0, "text": "x" * 1500}
           for i in range(5)]
    a = agent(setup, m, budget_usd=0.0015)   # spent $0.00035; with the next call ~$0.0015 > 80% of the budget
    a.registry.tools["search_docs"].handler.__self__._retriever.search = lambda *x, **k: big
    r = run(a)
    assert [s["tools"] for s in m.sent] == [True, False] and r.stop == "budget"
