"""Memory of the agent, without an API key: long-term facts (expiry, replacement, limit, forget, written by code only)
and the short-term history (plain turns, summary past the token limit, what the model sees)."""

import asyncio
import json
from types import SimpleNamespace as NS

import pytest

from src.agent import config as C
from src.agent.agent import Agent, Customer
from src.agent.local_tools import Returns, Search, local_tools
from src.agent.memory import History, LongTermMemory, Turn
from src.agent.tools import ToolRegistry
from src.mcp_server import db as D


# ---------------------------------------------------------------- long-term
def test_facts_are_saved_and_loaded(tmp_path):
    m = LongTermMemory("c01", folder=tmp_path, today="2026-11-20")
    m.add("return_request", "return request RMA-00001 for ES-61001", key="return:RMA-00001")
    again = LongTermMemory("c01", folder=tmp_path, today="2026-11-20")
    assert [f.key for f in again.facts] == ["return:RMA-00001"]
    assert again.facts[0].expires == "2026-12-20"                  # 30 days for a return request


def test_expired_facts_are_deleted_on_load(tmp_path):
    LongTermMemory("c01", folder=tmp_path, today="2026-11-20").add("return_request", "old request")
    later = LongTermMemory("c01", folder=tmp_path, today="2026-12-21")
    assert later.facts == [] and later.removed_on_load
    assert json.loads((tmp_path / "c01.json").read_text(encoding="utf-8"))["facts"] == []


def test_a_newer_fact_with_the_same_key_replaces_the_older_one(tmp_path):
    m = LongTermMemory("c01", folder=tmp_path, today="2026-11-20")
    m.add("preference", "answer in Ukrainian", key="preference:language")
    m.add("preference", "answer in English", key="preference:language")
    assert [f.text for f in m.facts] == ["answer in English"]


def test_at_most_max_facts_are_kept(tmp_path):
    m = LongTermMemory("c01", folder=tmp_path, today="2026-11-20")
    for i in range(C.MAX_FACTS + 5):
        m.add("correction", f"fact {i}")
    assert len(m.facts) == C.MAX_FACTS and m.facts[0].text == "fact 5"


def test_forget(tmp_path):
    m = LongTermMemory("c01", folder=tmp_path, today="2026-11-20")
    m.add("preference", "short answers", key="preference:style")
    m.forget()
    assert LongTermMemory("c01", folder=tmp_path).facts == [] and not (tmp_path / "c01.json").exists()


def test_customers_do_not_share_memory(tmp_path):
    LongTermMemory("c01", folder=tmp_path).add("correction", "c01's fact")
    assert LongTermMemory("c02", folder=tmp_path).facts == []


# ---------------------------------------------------------------- short-term
def test_history_needs_a_summary_past_the_token_limit():
    h = History()
    h.turns = [Turn("q" * 4000, "a" * 4000), Turn("q", "a")]
    assert h.tokens() > C.HISTORY_MAX_TOKENS
    assert not h.needs_summary()                       # only the turns kept word for word: nothing to fold
    h.turns.append(Turn("q", "a"))
    assert h.needs_summary()


# ---------------------------------------------------------------- the agent with memory (scripted model)
def usage(i=1000, o=100):
    return NS(input_tokens=i, output_tokens=o, cache_creation_input_tokens=0, cache_read_input_tokens=0,
              model_dump=lambda **k: {"input_tokens": i, "output_tokens": o})


def text(t):
    return NS(stop_reason="end_turn", content=[NS(type="text", text=t)], usage=usage())


def tool(name, args, uid="tu1"):
    return NS(stop_reason="tool_use", usage=usage(),
              content=[NS(type="thinking", thinking="", signature="sig"),
                       NS(type="tool_use", id=uid, name=name, input=args)])


class Model:
    def __init__(self, *responses, summary="- ES-61001: return discussed"):
        self.responses, self.summary, self.sent = list(responses), summary, []
        self.messages = self

    async def create(self, **kw):
        self.sent.append({**kw, "messages": list(kw["messages"])})   # a copy: the loop appends to its list
        if "tools" not in kw:                 # the summary call
            return text(self.summary)
        return self.responses.pop(0)


class FakeRetriever:
    def search(self, *a, **k):
        return [{"chunk_id": "returns_ua_2025#000", "title": "Правила повернення товару (Україна)",
                 "section": "1. Строк повернення", "version": "2025", "effective_date": "2025-01-01",
                 "region": "UA", "language": "uk", "doc_type": "policy", "score": 7.1, "text": "30 днів"}]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr("src.rag.config.QUERY_TRANSLATION", False)
    orders = D.seed(db=tmp_path / "orders.db")
    returns = Returns(db=tmp_path / "returns.db", orders_db=orders)
    registry = ToolRegistry(local_tools(search=Search(retriever=FakeRetriever()), returns=returns))
    memory = LongTermMemory("c01", folder=tmp_path / "memory", today=C.TODAY)
    return registry, memory


def agent(setup, model, confirm=None):
    registry, memory = setup
    return Agent(registry, Customer("c01", "UA", "uk"), client=model, confirm=confirm, memory=memory)


def run(a, q):
    return asyncio.run(a.ask(q))


def test_past_requests_are_kept_as_plain_turns(setup):
    m = Model(tool("search_docs", {"query": "строк", "region": "UA"}), text("30 днів."), text("Так."))
    a = agent(setup, m)
    run(a, "Скільки днів на повернення?")
    run(a, "А для навушників теж?")
    second = m.sent[-1]["messages"]
    assert [x["role"] for x in second] == ["user", "assistant", "user"]
    assert second[1]["content"] == "30 днів."                  # no tool calls, results or thinking from request 1


def test_older_turns_are_folded_into_a_summary(setup, monkeypatch):
    monkeypatch.setattr(C, "HISTORY_MAX_TOKENS", 50)
    m = Model(*[text("Відповідь " + "x" * 80) for _ in range(4)], summary="- клієнт питав про ES-61001")
    a = agent(setup, m)
    results = [run(a, f"Питання {i} про ES-61001") for i in range(4)]
    assert len(a.history.turns) == C.HISTORY_KEEP_TURNS and a.history.summary == "- клієнт питав про ES-61001"
    assert any(e.get("action") == "summarized" for r in results for e in r.trace["events"] if e["type"] == "memory")
    answer_calls = [kw for kw in m.sent if "tools" in kw]
    assert "клієнт питав про ES-61001" in answer_calls[-1]["system"][1]["text"]   # the 4th request saw the summary


def test_a_created_return_request_is_remembered_for_the_next_session(setup):
    registry, memory = setup

    async def yes(question, args):
        return True

    ret = {"order_id": "ES-61001", "items": ["Sony WH-1000XM5"], "reason": "changed_mind"}
    run(agent(setup, Model(tool("create_return_request", ret), text("Заявку створено.")), confirm=yes), "Поверни")
    assert [f.key for f in memory.facts] == ["return:RMA-00001"]
    # a new session of the same customer: the fact is in the session part of the system prompt
    fresh = LongTermMemory("c01", folder=memory.path.parent, today=C.TODAY)
    m2 = Model(text("Ваша заявка RMA-00001 створена."))
    run(Agent(registry, Customer("c01", "UA", "uk"), client=m2, memory=fresh), "Що з моєю заявкою?")
    assert "RMA-00001" in m2.sent[0]["system"][1]["text"]


def test_a_declined_request_is_not_remembered(setup):
    _, memory = setup

    async def no(question, args):
        return False

    ret = {"order_id": "ES-61001", "items": ["Sony WH-1000XM5"], "reason": "changed_mind"}
    run(agent(setup, Model(tool("create_return_request", ret), text("Не створено.")), confirm=no), "Поверни")
    assert memory.facts == []


def test_the_model_has_no_tool_to_write_memory(setup):
    registry, _ = setup
    assert not any("memory" in t["name"] or "remember" in t["name"] for t in registry.schemas())


def test_the_system_prompt_does_not_change_inside_a_request(setup):
    """A fact saved mid-request must wait for the next request: thinking blocks are bound to the system prompt, and
    the API rejects a request whose system prompt changed (this broke the first live run)."""
    async def yes(question, args):
        return True

    ret = {"order_id": "ES-61001", "items": ["Sony WH-1000XM5"], "reason": "changed_mind"}
    m = Model(tool("create_return_request", ret), text("Заявку створено."), text("Так, RMA-00001."))
    a = agent(setup, m, confirm=yes)
    run(a, "Поверни навушники")
    first, second = [kw["system"] for kw in m.sent[:2]]
    assert first == second and "RMA-00001" not in second[1]["text"]
    run(a, "Який номер заявки?")
    assert "RMA-00001" in m.sent[2]["system"][1]["text"]          # the next request sees the fact


def test_the_next_request_knows_what_earlier_answers_were_based_on(setup):
    """Without this the agent saw its old answer without the tool call behind it and 'corrected' itself (task a33)."""
    m = Model(tool("search_docs", {"query": "гарантія", "region": "UA"}), text("12 місяців."), text("Так."))
    a = agent(setup, m)
    run(a, "Яка гарантія?")
    run(a, "А на навушники?")
    session = m.sent[-1]["system"][1]["text"]
    assert "Your earlier answers in this conversation" in session and "do not correct or apologise" in session
    assert 'search_docs "гарантія" -> Правила повернення товару (Україна)' in session
