"""The HTTP API without a network, an API key or models: the model client and the retriever are fakes, given to the
app through dependency_overrides. Input errors are 422, the key decides the customer, an action is done only by the
confirm request, and the stream carries the answer as it is written."""

import json
from types import SimpleNamespace as NS

import pytest

pytest.importorskip("fastapi", reason="pip install -r requirements.txt")
pytest.importorskip("fakeredis", reason="pip install -r requirements.txt")
pytest.importorskip("mcp", reason="the agent's orders tools need the MCP SDK: pip install -r requirements.txt")
pytest.importorskip("arq", reason="pip install -r requirements.txt")
from arq.connections import ArqRedis  # noqa: E402
from fakeredis import FakeAsyncRedis, FakeServer  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from src.agent import config as AC  # noqa: E402
from src.agent.local_tools import Returns, Search  # noqa: E402
from src.api.app import create_app, get_runtime  # noqa: E402
from src.api.state import Limits, Runtime  # noqa: E402
from src.api.store import Store, key_id  # noqa: E402
from src.mcp_server import db as D  # noqa: E402

KEY_C01, KEY_C02 = "test-key-c01-0123456789", "test-key-c02-0123456789"
H1, H2 = {"X-API-Key": KEY_C01}, {"X-API-Key": KEY_C02}


# ---------------------------------------------------------------- a scripted model: create() and stream()
def usage(i=1000, o=100):
    return NS(input_tokens=i, output_tokens=o, cache_creation_input_tokens=0, cache_read_input_tokens=0,
              model_dump=lambda **k: {"input_tokens": i, "output_tokens": o})


def text(t):
    return NS(stop_reason="end_turn", content=[NS(type="text", text=t)], usage=usage())


def tool(name, args):
    return NS(stop_reason="tool_use", usage=usage(), content=[NS(type="tool_use", id=f"tu_{name}", name=name,
                                                                  input=args)])


class Stream:
    def __init__(self, resp):
        self.resp = resp

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        async def gen():
            for b in self.resp.content:
                if b.type == "text":
                    for i in range(0, len(b.text), 5):        # the text arrives in pieces
                        yield NS(type="text", text=b.text[i:i + 5])
        return gen()

    async def get_final_message(self):
        return self.resp


class Model:
    def __init__(self, *responses, fail=None):
        self.responses, self.fail, self.sent = list(responses), fail, []
        self.messages = self

    def _next(self, kw):
        self.sent.append(kw)
        if self.fail:
            raise self.fail
        return self.responses.pop(0)

    async def create(self, **kw):
        return self._next(kw)

    def stream(self, **kw):
        return Stream(self._next(kw))


class FakeRetriever:
    def search(self, query, mode="rerank", filters=None, k=5, translations=None):
        return [{"chunk_id": "returns_ua_2025#000", "title": "Правила повернення товару (Україна)",
                 "section": "1. Строк повернення", "version": "2025", "effective_date": "2025-01-01",
                 "region": "UA", "language": "uk", "doc_type": "policy", "score": 7.1, "text": "30 днів"}]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr("src.rag.config.QUERY_TRANSLATION", False)
    monkeypatch.setattr(AC, "BACKOFF_BASE", 0.01)
    orders = D.seed(db=tmp_path / "orders.db")
    model = Model()
    server = FakeServer()                # one Redis for the store and the job queue, as in compose.yaml
    rt = Runtime(client=model, search=Search(retriever=FakeRetriever()),
                 returns=Returns(db=tmp_path / "returns.db", orders_db=orders),
                 store=Store(FakeAsyncRedis(server=server, decode_responses=True)), orders_db=orders,
                 jobs=ArqRedis(connection_pool=FakeAsyncRedis(server=server).connection_pool),
                 memory_dir=tmp_path / "memory", traces_dir=tmp_path / "traces", corpus_version="test",
                 limits=Limits(rate_per_min=100, daily_usd=1.0, daily_tokens=10**6, cache_ttl_s=60))
    with TestClient(make_app(rt)) as client:
        yield NS(client=client, rt=rt, model=model, tmp=tmp_path, server=server)


def restarted_runtime(env):
    """A new process: new connections to the same Redis server; nothing is carried over in memory."""
    import dataclasses
    return dataclasses.replace(env.rt, store=Store(FakeAsyncRedis(server=env.server, decode_responses=True)),
                               jobs=ArqRedis(connection_pool=FakeAsyncRedis(server=env.server).connection_pool))


def make_app(rt):
    app = create_app(load_runtime=False, api_keys={KEY_C01: "c01", KEY_C02: "c02"})
    app.dependency_overrides[get_runtime] = lambda: rt
    return app


def script(env, *responses):
    env.model.responses[:] = list(responses)


RETURN = {"order_id": "ES-61001", "items": ["Sony WH-1000XM5"], "reason": "changed_mind"}


# ---------------------------------------------------------------- health, keys, input errors
def test_health(env):
    assert env.client.get("/health").json() == {"status": "ok"}


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong-key-0000000000000"}])
def test_without_a_valid_key_nothing_runs(env, headers):
    r = env.client.post("/v1/chat", json={"message": "Привіт"}, headers=headers)
    assert r.status_code == 401 and r.json()["error"] == "unauthorized"
    assert env.model.sent == []


@pytest.mark.parametrize("body", [{}, {"message": ""}, {"message": "   "}, {"message": "x" * 2001},
                                  {"message": "hi", "session_id": "../../etc"}, {"message": "hi", "customer": "c02"},
                                  {"message": 5}])
def test_invalid_input_is_422_not_500(env, body):
    r = env.client.post("/v1/chat", json=body, headers=H1)
    assert r.status_code == 422
    assert env.model.sent == []


def test_broken_json_is_422(env):
    r = env.client.post("/v1/chat", content="{not json", headers={**H1, "Content-Type": "application/json"})
    assert r.status_code == 422


# ---------------------------------------------------------------- chat (JSON)
def test_chat_answers_and_continues_the_conversation(env):
    script(env, text("Привіт! Чим допомогти?"), text("Строк повернення 30 днів."))
    r = env.client.post("/v1/chat", json={"message": "Привіт"}, headers=H1)
    assert r.status_code == 200
    body = r.json()
    assert body["answer"] == "Привіт! Чим допомогти?" and body["stop"] == "final" and len(body["trace_id"]) == 16
    r2 = env.client.post("/v1/chat", json={"message": "А строк повернення?", "session_id": body["session_id"]},
                         headers=H1)
    assert r2.json()["session_id"] == body["session_id"]
    second = env.model.sent[1]["messages"]
    assert second[0] == {"role": "user", "content": "Привіт"}          # the history went with the second message
    assert "c01" in env.model.sent[0]["system"][1]["text"]            # the customer comes from the key


def test_the_trace_is_written_with_the_trace_id(env):
    script(env, text("Привіт!"))
    tid = env.client.post("/v1/chat", json={"message": "Привіт"}, headers=H1).json()["trace_id"]
    lines = [json.loads(x) for f in (env.tmp / "traces").glob("*.jsonl") for x in f.read_text("utf-8").splitlines()]
    assert [t["trace_id"] for t in lines] == [tid]


def test_another_customers_conversation_is_not_found(env):
    script(env, text("Привіт!"))
    sid = env.client.post("/v1/chat", json={"message": "Привіт"}, headers=H1).json()["session_id"]
    r = env.client.post("/v1/chat", json={"message": "Що я замовляв?", "session_id": sid}, headers=H2)
    assert r.status_code == 404 and r.json()["error"] == "session_not_found"
    assert len(env.model.sent) == 1


def test_unknown_session(env):
    r = env.client.post("/v1/chat", json={"message": "hi", "session_id": "0123456789ab"}, headers=H1)
    assert r.status_code == 404


def test_a_busy_conversation_is_409(env):
    script(env, text("Привіт!"))
    sid = env.client.post("/v1/chat", json={"message": "Привіт"}, headers=H1).json()["session_id"]
    assert env.client.portal.call(env.rt.store.lock_session, sid)     # a message of it is being answered
    r = env.client.post("/v1/chat", json={"message": "ще", "session_id": sid}, headers=H1)
    assert r.status_code == 409 and r.json()["error"] == "session_busy"


def test_the_orders_tool_sees_only_the_customer_of_the_key(env):
    script(env, tool("get_order", {"order_id": "ES-61007"}), text("Не можу показати це замовлення."))
    body = env.client.post("/v1/chat", json={"message": "Покажи ES-61007"}, headers=H1).json()
    assert body["tool_calls"] == [{"name": "get_order", "ok": False, "error": "access_denied"}]


def test_a_model_error_is_an_honest_answer_not_a_500(env):
    env.model.fail = RuntimeError("overloaded")
    r = env.client.post("/v1/chat", json={"message": "Привіт"}, headers=H1)
    assert r.status_code == 200
    assert r.json()["stop"] == "model_error" and "недоступна" in r.json()["answer"]


# ---------------------------------------------------------------- an action is done only by the confirm request
def ask_for_return(env):
    script(env, tool("create_return_request", RETURN), text("Підтвердіть, будь ласка, заявку в застосунку."))
    return env.client.post("/v1/chat", json={"message": "Хочу повернути навушники"}, headers=H1).json()


def test_the_chat_request_only_prepares_the_action(env):
    body = ask_for_return(env)
    assert env.rt.returns.count() == 0
    [action] = body["pending_actions"]
    assert action["tool"] == "create_return_request" and "ES-61001" in action["question"]
    assert body["tool_calls"] == [{"name": "create_return_request", "ok": False, "error": "awaiting_confirmation"}]
    told = next(b["content"] for m in env.model.sent[1]["messages"] if isinstance(m["content"], list)
                for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result")
    assert "Nothing has been created yet" in told                        # the model may not say it is done


def test_confirm_creates_the_request_once_and_remembers_it(env):
    action = ask_for_return(env)["pending_actions"][0]["action_id"]
    other = env.client.post(f"/v1/actions/{action}/confirm", headers=H2)
    assert other.status_code == 404 and env.rt.returns.count() == 0     # another customer's key cannot confirm it
    r = env.client.post(f"/v1/actions/{action}/confirm", headers=H1)
    assert r.status_code == 200
    assert r.json()["status"] == "done" and r.json()["result"]["return_id"] == "RMA-00001"
    assert env.rt.returns.count() == 1
    assert env.client.post(f"/v1/actions/{action}/confirm", headers=H1).status_code == 404   # used once
    memory = json.loads((env.tmp / "memory" / "c01.json").read_text("utf-8"))
    assert [f["key"] for f in memory["facts"]] == ["return:RMA-00001"]


def test_decline_creates_nothing(env):
    action = ask_for_return(env)["pending_actions"][0]["action_id"]
    r = env.client.post(f"/v1/actions/{action}/decline", headers=H1)
    assert r.json()["status"] == "declined" and env.rt.returns.count() == 0
    assert env.client.post(f"/v1/actions/{action}/confirm", headers=H1).status_code == 404


@pytest.mark.parametrize("action_id", ["act_0123456789abcdef", "../../x", "1; DROP"])
def test_unknown_or_malformed_action(env, action_id):
    r = env.client.post(f"/v1/actions/{action_id}/confirm", headers=H1)
    assert r.status_code in (404, 422) and env.rt.returns.count() == 0


# ---------------------------------------------------------------- the stream (SSE)
def events(r):
    out = []
    for block in r.text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


def test_the_stream_sends_the_answer_in_pieces_then_done(env):
    script(env, tool("search_docs", {"query": "строк повернення", "region": "UA"}),
           text("Строк повернення 30 днів [Правила повернення товару (Україна)]."))
    with env.client.stream("POST", "/v1/chat/stream", json={"message": "Строк повернення?"}, headers=H1) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        r.read()
    ev = events(r)
    kinds = [k for k, _ in ev]
    assert kinds[0] == "start" and kinds[-1] == "done"
    assert kinds.index("tool_call") < kinds.index("tool_result") < kinds.index("text")
    pieces = "".join(d["text"] for k, d in ev if k == "text")
    done = ev[-1][1]
    assert pieces == done["answer"] and done["stop"] == "final" and kinds.count("text") > 1


def test_the_stream_announces_a_pending_action(env):
    script(env, tool("create_return_request", RETURN), text("Підтвердіть заявку в застосунку."))
    with env.client.stream("POST", "/v1/chat/stream", json={"message": "Поверну навушники"}, headers=H1) as r:
        r.read()
    ev = dict(events(r))
    assert ev["pending_action"]["action_id"] == ev["done"]["pending_actions"][0]["action_id"]
    assert env.rt.returns.count() == 0


def test_stream_input_errors_are_422_before_the_stream(env):
    r = env.client.post("/v1/chat/stream", json={"message": ""}, headers=H1)
    assert r.status_code == 422


# ---------------------------------------------------------------- Redis: the conversation survives a restart
def test_a_restart_keeps_the_conversation_and_the_pending_action(env):
    body = ask_for_return(env)
    with TestClient(make_app(restarted_runtime(env))) as restarted:          # a new app (process) over the same Redis
        script(env, text("Так, це ваше замовлення ES-61001."))
        r = restarted.post("/v1/chat", json={"message": "Це про яке замовлення?", "session_id": body["session_id"]},
                           headers=H1)
        assert r.status_code == 200
        assert env.model.sent[-1]["messages"][0] == {"role": "user", "content": "Хочу повернути навушники"}
        action = body["pending_actions"][0]["action_id"]
        assert restarted.post(f"/v1/actions/{action}/confirm", headers=H1).json()["status"] == "done"


def test_redis_down_is_503_not_500(env):
    from redis.exceptions import ConnectionError as RedisConnectionError

    async def down(*a, **k):
        raise RedisConnectionError("connection refused")
    env.rt.store.hit_rate = down
    r = env.client.post("/v1/chat", json={"message": "Привіт"}, headers=H1)
    assert r.status_code == 503 and r.json()["error"] == "storage_unavailable" and "Retry-After" in r.headers
    assert env.model.sent == []


# ---------------------------------------------------------------- limits per API key
def test_rate_limit_per_key_is_429_with_retry_after(env):
    env.rt.limits.rate_per_min = 2
    script(env, text("1"), text("2"), text("3"))
    codes = [env.client.post("/v1/chat", json={"message": "Привіт"}, headers=H1).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    r = env.client.post("/v1/chat", json={"message": "Привіт"}, headers=H1)
    assert r.json()["error"] == "rate_limited" and 1 <= int(r.headers["Retry-After"]) <= 60
    assert env.client.post("/v1/chat", json={"message": "Привіт"}, headers=H2).status_code == 200   # another key
    assert len(env.model.sent) == 3


def test_the_rate_counter_has_a_ttl(env):
    allowed, retry = env.client.portal.call(env.rt.store.hit_rate, "k" * 16, 5)
    keys = env.client.portal.call(env.rt.store.r.keys, "es:rate:*")
    ttl = env.client.portal.call(env.rt.store.r.ttl, keys[0])
    assert allowed and 1 <= retry <= 60 and 0 < ttl <= 61


def test_api_keys_are_not_stored_in_redis(env):
    script(env, text("Привіт!"))
    env.client.post("/v1/chat", json={"message": "Привіт"}, headers=H1)
    keys = env.client.portal.call(env.rt.store.r.keys, "*")
    assert keys and not any(KEY_C01 in k for k in keys)


@pytest.mark.parametrize("limit", ["daily_usd", "daily_tokens"])
def test_the_daily_budget_stops_the_key(env, limit):
    setattr(env.rt.limits, limit, 0.00015 if limit == "daily_usd" else 1500)
    script(env, text("1"), text("2"))
    first = env.client.post("/v1/chat", json={"message": "Привіт"}, headers=H1).json()
    assert first["input_tokens"] + first["output_tokens"] == 1100 and first["cost_usd"] == pytest.approx(0.00015)
    second = env.client.post("/v1/chat", json={"message": "Привіт"}, headers=H1)
    third = env.client.post("/v1/chat", json={"message": "Привіт"}, headers=H1)
    if limit == "daily_usd":       # spent 0.00015 >= 0.00015 after the first request
        assert second.status_code == 429
    else:                          # 1100 tokens < 1500 after the first, 2200 after the second
        assert second.status_code == 200 and third.status_code == 429
    r = second if limit == "daily_usd" else third
    assert r.json()["error"] == "budget_exceeded" and int(r.headers["Retry-After"]) > 0


# ---------------------------------------------------------------- the cache
DOC_ANSWER = "Строк повернення 30 днів [Правила повернення товару (Україна)]."
SEARCH_UA = {"query": "строк повернення", "region": "UA"}


def ask_docs(env, q="Скільки днів на повернення?", headers=H1):
    return env.client.post("/v1/chat", json={"message": q}, headers=headers).json()


def cache_keys(env):
    return env.client.portal.call(env.rt.store.r.keys, "es:cache:*")


def test_a_document_answer_is_cached_for_the_same_question(env):
    script(env, tool("search_docs", SEARCH_UA), text(DOC_ANSWER))
    first = ask_docs(env)
    again = ask_docs(env, "  скільки днів на ПОВЕРНЕННЯ ")          # the same after normalisation
    assert not first["cached"] and again["cached"] and again["answer"] == DOC_ANSWER
    assert again["cost_usd"] == 0 and len(env.model.sent) == 2      # no model call for the second one
    assert again["trace_id"] != first["trace_id"] and again["session_id"] != first["session_id"]


def test_another_customer_of_the_same_region_gets_the_cached_document_answer(env):
    script(env, tool("search_docs", SEARCH_UA), text(DOC_ANSWER))
    ask_docs(env)
    assert ask_docs(env, headers=H2)["cached"]                       # c01 and c02 are both UA, uk


def test_a_cached_answer_starts_a_conversation_that_goes_on(env):
    script(env, tool("search_docs", SEARCH_UA), text(DOC_ANSWER))
    ask_docs(env)
    sid = ask_docs(env)["session_id"]
    script(env, text("Так."))
    env.client.post("/v1/chat", json={"message": "А для Німеччини?", "session_id": sid}, headers=H1)
    assert env.model.sent[-1]["messages"][1] == {"role": "assistant", "content": DOC_ANSWER}


@pytest.mark.parametrize("q", ["Чи можна повернути замовлення ES-61001?", "Мій телефон +380 67 123 45 67",
                               "Пишіть на ivan@example.com", "Посилка 20450123456781 де?"])
def test_personal_questions_are_never_cached(env, q):
    for _ in range(2):
        script(env, tool("search_docs", SEARCH_UA), text(DOC_ANSWER))
        assert not ask_docs(env, q)["cached"]
    assert cache_keys(env) == []


def test_answers_from_orders_without_search_or_after_errors_are_not_cached(env):
    script(env, tool("list_orders", {}), text("У вас три замовлення."))
    ask_docs(env, "Що я замовляв?")
    script(env, text("Привіт!"))                                     # no search: not a document answer
    ask_docs(env, "Привіт")
    script(env, tool("search_docs", {"query": "x"}), text("Не вдалося перевірити."))   # invalid argument
    ask_docs(env, "Які умови гарантії?")
    env.model.fail = RuntimeError("overloaded")
    ask_docs(env, "Скільки днів на повернення?")
    assert cache_keys(env) == []


def test_a_message_inside_a_conversation_is_not_served_from_the_cache(env):
    script(env, tool("search_docs", SEARCH_UA), text(DOC_ANSWER))
    ask_docs(env)                                                    # cached now
    script(env, text("Привіт!"))
    sid = ask_docs(env, "Привіт")["session_id"]
    script(env, tool("search_docs", SEARCH_UA), text("30 днів, як я казав."))
    r = env.client.post("/v1/chat", json={"message": "Скільки днів на повернення?", "session_id": sid},
                        headers=H1).json()
    assert not r["cached"] and r["answer"] == "30 днів, як я казав."


def test_memory_facts_turn_the_cache_off(env):
    action = ask_for_return(env)["pending_actions"][0]["action_id"]
    env.client.post(f"/v1/actions/{action}/confirm", headers=H1)    # c01 now has a fact in long-term memory
    for _ in range(2):
        script(env, tool("search_docs", SEARCH_UA), text(DOC_ANSWER))
        assert not ask_docs(env)["cached"]


def test_a_cache_hit_streams_the_answer(env):
    script(env, tool("search_docs", SEARCH_UA), text(DOC_ANSWER))
    ask_docs(env)
    with env.client.stream("POST", "/v1/chat/stream", json={"message": "Скільки днів на повернення?"},
                           headers=H1) as r:
        r.read()
    ev = events(r)
    assert [k for k, _ in ev] == ["start", "text", "done"] and ev[-1][1]["cached"]


def test_the_cache_key_changes_with_the_region_prompt_corpus_and_model(monkeypatch):
    from src.api.cache import cache_key
    base = cache_key("Скільки днів?", "UA", "uk", "c1")
    assert cache_key("скільки   днів", "UA", "uk", "c1") == base
    assert cache_key("Скільки днів?", "UA", "uk", "c2") != base
    assert cache_key("Скільки днів?", "DACH", "uk", "c1") != base
    assert cache_key("Скільки днів?", "UA", "en", "c1") != base
    monkeypatch.setattr(AC, "SYSTEM_VERSION", "v9")
    assert cache_key("Скільки днів?", "UA", "uk", "c1") != base
    monkeypatch.setattr(AC, "MODEL", "another-model")
    assert cache_key("Скільки днів?", "UA", "uk", "c1") != base


# ---------------------------------------------------------------- background job: handoff to an operator
TICKET = {"category": "order_change", "priority": "medium", "sentiment": "neutral", "language": "uk",
          "requested_action": "refund", "needs_human": True, "escalation_threat": False, "repeat_contact": False,
          "deadline": None, "tracking_number": None, "order_id": "ES-61001",
          "summary": "Customer wants to return headphones and asks for a person.",
          "products": [{"name": "Sony WH-1000XM5", "category": "headphones"}]}


class Extractor:
    """Block 1's model in the worker: answers with a save_ticket tool call."""

    def __init__(self, *inputs, fail=None):
        self.inputs, self.fail, self.sent = list(inputs), fail, []
        self.messages = self

    async def create(self, **kw):
        self.sent.append(kw)
        if self.fail:
            raise self.fail
        return NS(stop_reason="tool_use", usage=usage(3000, 200),
                  content=[NS(type="tool_use", id="tu_1", name="save_ticket", input=self.inputs.pop(0))])


def run_worker(env, extractor):
    """The worker process, in burst mode: runs the queued jobs and stops."""
    import arq.worker as AW

    from src.api import worker as W

    async def go():
        async def startup(ctx):
            ctx["store"], ctx["client"] = env.rt.store, extractor

        async def no_info(*a, **k):        # fakeredis has no INFO, which arq logs at start
            return None
        AW.log_redis_info, original = no_info, AW.log_redis_info
        try:
            w = AW.Worker(functions=[W.handoff], redis_pool=env.rt.jobs, burst=True, handle_signals=False,
                          on_startup=startup, poll_delay=0.01, max_tries=3, keep_result=3600)
            await w.main()
        finally:
            AW.log_redis_info = original
    env.client.portal.call(go)


def conversation(env, headers=H1):
    script(env, text("Підтвердіть заявку в застосунку."))
    sid = env.client.post("/v1/chat", json={"message": "Хочу повернути навушники з ES-61001"},
                          headers=headers).json()["session_id"]
    script(env, text("Зараз передам вас оператору."))
    env.client.post("/v1/chat", json={"message": "Покличте людину, будь ласка", "session_id": sid}, headers=headers)
    return sid


def test_handoff_answers_202_at_once_and_the_worker_makes_the_ticket(env):
    sid = conversation(env)
    r = env.client.post(f"/v1/sessions/{sid}/handoff", json={"reason": "asked for a person"}, headers=H1)
    assert r.status_code == 202
    job = r.json()
    assert job["status"] == "queued" and job["status_url"] == f"/v1/jobs/{job['job_id']}"
    assert env.client.get(job["status_url"], headers=H1).json()["status"] == "queued"   # nothing has run yet

    ex = Extractor(TICKET)
    run_worker(env, ex)
    done = env.client.get(job["status_url"], headers=H1).json()
    assert done["status"] == "complete"
    ticket = done["result"]
    assert ticket["extraction"]["order_id"] == "ES-61001" and ticket["extraction"]["needs_human"]
    assert [t["customer"] for t in ticket["conversation"]] == ["Хочу повернути навушники з ES-61001",
                                                               "Покличте людину, будь ласка"]
    # block 1's prompt and schema; the model reads the customer's messages, not the agent's answers
    sent = ex.sent[0]
    assert sent["system"] == (AC.ROOT / "prompts" / "v2.md").read_text(encoding="utf-8")
    assert sent["tool_choice"] == {"type": "tool", "name": "save_ticket"}
    user = sent["messages"][0]["content"]
    assert "Покличте людину" in user and "asked for a person" in user and "Зараз передам" not in user
    queue = env.client.portal.call(env.rt.store.r.lrange, "es:operator_queue", 0, -1)
    assert queue == [job["job_id"]]
    usd, tokens = env.client.portal.call(env.rt.store.spent_today, key_id(KEY_C01))
    assert tokens == 2 * 1100 + 3200                                 # two chat turns + the extraction


def test_the_same_handoff_twice_is_one_job_and_one_ticket(env):
    sid = conversation(env)
    first = env.client.post(f"/v1/sessions/{sid}/handoff", headers=H1).json()
    again = env.client.post(f"/v1/sessions/{sid}/handoff", headers=H1).json()
    assert first["job_id"] == again["job_id"]
    ex = Extractor(TICKET, TICKET)
    run_worker(env, ex)
    assert len(ex.sent) == 1
    assert env.client.portal.call(env.rt.store.r.llen, "es:operator_queue") == 1


def test_a_job_run_again_after_a_crash_does_not_queue_a_second_ticket(env):
    from src.api.handoff import run_handoff
    sid = conversation(env)
    ex = Extractor(TICKET, TICKET)
    for _ in range(2):                    # arq runs the job again when its worker died before finishing
        env.client.portal.call(run_handoff, env.rt.store, ex, "handoff-x", sid, "c01", "k" * 16, None)
    assert len(ex.sent) == 1
    assert env.client.portal.call(env.rt.store.r.llen, "es:operator_queue") == 1


def test_an_invalid_ticket_is_repaired_once(env):
    sid = conversation(env)
    job = env.client.post(f"/v1/sessions/{sid}/handoff", headers=H1).json()
    ex = Extractor({**TICKET, "priority": "whenever"}, TICKET)
    run_worker(env, ex)
    assert env.client.get(job["status_url"], headers=H1).json()["status"] == "complete"
    assert "previous answer was invalid" in ex.sent[1]["messages"][0]["content"]


def test_a_failed_job_reports_failed_not_complete(env):
    sid = conversation(env)
    job = env.client.post(f"/v1/sessions/{sid}/handoff", headers=H1).json()
    run_worker(env, Extractor({**TICKET, "priority": "x"}, {**TICKET, "priority": "y"}))
    out = env.client.get(job["status_url"], headers=H1).json()
    assert out["status"] == "failed" and "ValidationError" in out["error"]
    assert env.client.portal.call(env.rt.store.r.llen, "es:operator_queue") == 0


def test_another_customer_cannot_hand_off_or_read_the_job(env):
    sid = conversation(env)
    assert env.client.post(f"/v1/sessions/{sid}/handoff", headers=H2).status_code == 404
    job = env.client.post(f"/v1/sessions/{sid}/handoff", headers=H1).json()
    assert env.client.get(job["status_url"], headers=H2).status_code == 404


@pytest.mark.parametrize("path,code", [("/v1/sessions/0123456789ab/handoff", 404),
                                       ("/v1/sessions/../../x/handoff", 404),
                                       ("/v1/sessions/ZZZ/handoff", 422)])
def test_handoff_of_a_missing_or_malformed_conversation(env, path, code):
    assert env.client.post(path, headers=H1).status_code == code


@pytest.mark.parametrize("job_id,code", [("handoff-0123456789ab-1", 404), ("anything", 422)])
def test_unknown_or_malformed_job(env, job_id, code):
    assert env.client.get(f"/v1/jobs/{job_id}", headers=H1).status_code == code


def test_a_job_survives_a_restart_of_the_api(env):
    sid = conversation(env)
    job = env.client.post(f"/v1/sessions/{sid}/handoff", headers=H1).json()
    rt2 = restarted_runtime(env)
    with TestClient(make_app(rt2)) as restarted:
        env2 = NS(client=restarted, rt=rt2)
        run_worker(env2, Extractor(TICKET))
        assert restarted.get(job["status_url"], headers=H1).json()["status"] == "complete"


# ---------------------------------------------------------------- personal data (block 4, step 3)
def test_personal_data_never_reaches_redis_the_trace_or_the_ticket(env):
    script(env, text("Передам оператору."))
    r = env.client.post("/v1/chat", json={"message": "Передзвоніть мені на +380671234567"}, headers=H1).json()
    sid = r["session_id"]
    assert env.model.sent[0]["messages"][0]["content"] == "Передзвоніть мені на [PHONE]"   # the list grows later
    stored = env.client.portal.call(env.rt.store.load_session, "c01", sid)
    assert stored.turns[0].user == "Передзвоніть мені на [PHONE]"
    traces = "".join(f.read_text("utf-8") for f in (env.tmp / "traces").glob("*.jsonl"))
    assert "671234567" not in traces

    job = env.client.post(f"/v1/sessions/{sid}/handoff", json={"reason": "мій email olena@example.com"},
                          headers=H1).json()
    job_keys = [k for k in env.client.portal.call(env.rt.store.r.keys, "*") if job["job_id"] in k]
    assert job_keys                                     # the queued job's arguments, as arq keeps them
    for k in job_keys:
        value = env.client.portal.call(env.rt.store.r.dump, k)
        assert b"olena@example.com" not in (value.encode() if isinstance(value, str) else value)
    ex = Extractor(TICKET)
    run_worker(env, ex)
    ticket = env.client.get(job["status_url"], headers=H1).json()["result"]
    assert ticket["reason"] == "мій email [EMAIL]"
    assert "olena@example.com" not in ex.sent[0]["messages"][0]["content"]
    assert "+380671234567" not in json.dumps(ticket, ensure_ascii=False)


def test_the_log_filter_masks_messages_arguments_and_exceptions():
    import io
    import logging

    from src.guardrails.logs import MaskPersonalData, mask_logs
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    logger = logging.getLogger("test_masking")
    logger.addHandler(handler)
    logger.propagate = False
    try:
        assert mask_logs("test_masking") >= 1 and mask_logs("test_masking") >= 1
        assert sum(isinstance(f, MaskPersonalData) for f in handler.filters) == 1        # once, not twice
        logger.warning("job handoff(%r)", "call me on 0671234567")
        try:
            raise ValueError("bad input: olena@example.com")
        except ValueError:
            logger.exception("failed")
    finally:
        logger.removeHandler(handler)
    out = stream.getvalue()
    assert "0671234567" not in out and "olena@example.com" not in out
    assert "[PHONE]" in out and "[EMAIL]" in out


def test_the_worker_does_not_log_the_ticket():
    from src.api.worker import WorkerSettings
    assert WorkerSettings.log_results is False
