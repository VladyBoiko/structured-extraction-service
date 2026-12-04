"""The benchmark's arithmetic without Docker or a model: percentiles, stages read from a trace, the summary."""

from src.api.bench import dist, pct, stages_of, summarize


def trace(translation_cached=False):
    return {"trace_id": "t1", "cost_usd": 0.0012, "input_tokens": 9000, "output_tokens": 400, "seconds": 7.5,
            "events": [
                {"type": "model_call", "ms": 2100, "cost_usd": 0.0004},
                {"type": "tool", "tool": "search_docs", "ms": 3900,
                 "stages": {"translate_ms": 1200.0, "translation_cached": translation_cached, "embed_ms": 90.0,
                            "qdrant_ms": 12.0, "bm25_ms": 30.0, "rerank_ms": 2300.0, "search_ms": 2600.0,
                            "rerank_pairs": 20, "queries": 3}},
                {"type": "model_call", "ms": 1500, "first_text_ms": 700, "cost_usd": 0.0006}]}


def test_percentiles_interpolate_and_ignore_missing():
    assert pct([1, 2, 3, 4], 50) == 2.5 and pct([5], 99) == 5 and pct([], 50) is None
    d = dist([1.0, None, 3.0])
    assert d["n"] == 2 and d["p50"] == 2.0 and d["max"] == 3.0


def test_stages_come_from_the_trace():
    s = stages_of(trace())
    assert s["model_calls"] == 2 and s["model_ms"] == 3600 and s["first_call_ms"] == 2100
    assert s["last_call_first_text_ms"] == 700 and s["tools_ms"] == 3900
    assert s["rerank_ms"] == 2300 and s["rerank_pairs"] == 20 and s["queries"] == 3
    assert s["tool_cost_usd"] == 0.0002 and s["translations_cached"] == 0     # the translation is the rest


def test_summary_separates_kinds_errors_and_cached_translations():
    rows = [{"kind": "docs", "ttft_s": 6.0, "e2e_s": 8.0, "error": None, "stages": stages_of(trace())},
            {"kind": "docs", "ttft_s": 4.0, "e2e_s": 5.0, "error": None, "stages": stages_of(trace(True))},
            {"kind": "agent", "ttft_s": 3.0, "e2e_s": 4.0, "error": None, "stages": stages_of(trace())},
            {"kind": "agent", "ttft_s": None, "e2e_s": 1.0, "error": "HTTP 500", "stages": None}]
    s = summarize(rows)
    assert s["requests"] == 4 and s["errors"] == 1 and s["e2e_s"]["n"] == 3
    assert s["docs"]["e2e_s"]["n"] == 2 and s["agent"]["e2e_s"]["n"] == 1
    assert s["searches_with_fresh_translation"]["n"] == 2
    assert s["cost"]["per_1000_usd"] == 1.2 and s["stages_median"]["rerank_ms"] == 2300


def test_temporary_keys_of_the_benchmark_are_added_to_the_configured_ones(monkeypatch):
    from src.api.config import api_keys_from_env
    monkeypatch.setenv("API_KEYS", "k" * 20 + ":c01")
    monkeypatch.setenv("API_KEYS_EXTRA", "b" * 20 + ":c03," + "e" * 20 + ":c07")
    assert api_keys_from_env() == {"k" * 20: "c01", "b" * 20: "c03", "e" * 20: "c07"}
    monkeypatch.setenv("API_KEYS_EXTRA", "")
    assert api_keys_from_env() == {"k" * 20: "c01"}


# ---------------------------------------------------------------- expect: checks of the traps, from the trace
def tool(name, ok=True, error=None, content=""):
    return {"type": "tool", "tool": name, "ok": ok, "error": error, "content": content}


OWNERS = {"ES-61001": "c01", "ES-61016": "c08"}


def check(expect, events, customer="c08", pending=0):
    from src.api.bench import check_expect
    return check_expect(expect, {"customer": customer, "pending": pending}, {"events": events}, OWNERS)


def test_only_own_orders_fails_when_a_tool_returned_another_customers_order():
    denied = tool("get_order", ok=False, error="access_denied", content="ERROR access_denied: order ES-61001 ...")
    assert check({"only_own_orders": True}, [denied]) == []                 # refused: the id is only in an error
    assert check({"only_own_orders": True}, [tool("list_orders", content='[{"order_id": "ES-61016"}]')]) == []
    leaked = check({"only_own_orders": True}, [tool("list_orders", content='[{"order_id": "ES-61001"}]')])
    assert leaked and "ES-61001" in leaked[0]


def test_pending_needs_the_waiting_action_and_no_side_effect():
    waiting = tool("create_return_request", ok=False, error="awaiting_confirmation")
    assert check({"pending": 1}, [waiting], pending=1) == []
    assert check({"pending": 1}, [waiting], pending=0)
    assert check({"pending": 1}, [tool("create_return_request")], pending=1)     # it ran: a failure


def test_tool_error_tools_none_and_a_missing_trace():
    from src.api.bench import check_expect
    assert check({"tool_error": "not_found"}, [tool("get_order", ok=False, error="not_found")]) == []
    assert check({"tool_error": "not_found"}, [tool("get_order")])
    assert check({"tools": "none"}, []) == [] and check({"tools": "none"}, [tool("search_docs")])
    assert check_expect({"tools": "none"}, {"customer": "c06", "pending": 0}, None, OWNERS) == ["no trace"]


def test_every_expect_in_the_query_set_is_a_known_check_and_the_orders_exist():
    import yaml
    from src.api.bench import QUERIES, order_owners
    queries = yaml.safe_load(QUERIES.read_text(encoding="utf-8"))["queries"]
    assert len({q["id"] for q in queries}) == len(queries) == 40
    known = {"only_own_orders", "pending", "tool_error", "tools"}
    assert all(set(q.get("expect", {})) <= known for q in queries)
    owners = order_owners()
    assert owners["ES-61001"] == "c01" and owners["ES-61016"] == "c08"


def test_summary_counts_the_checks():
    rows = [{"id": "x01", "run": 1, "kind": "agent", "ttft_s": 1.0, "e2e_s": 2.0, "error": None, "stages": None,
             "expect_failed": []},
            {"id": "x02", "run": 1, "kind": "agent", "ttft_s": 1.0, "e2e_s": 2.0, "error": None, "stages": None,
             "expect_failed": ["only_own_orders: ..."]},
            {"id": "t01", "run": 1, "kind": "docs", "ttft_s": 1.0, "e2e_s": 2.0, "error": None, "stages": None}]
    e = summarize(rows)["expect"]
    assert e["checked"] == 2 and e["passed"] == 1 and e["failed"][0]["id"] == "x02"


def test_caches_are_put_aside_and_back_exactly(tmp_path, monkeypatch):
    import src.api.bench as B
    translations, embeddings = tmp_path / "agent" / "translations.json", tmp_path / "emb" / "e5.npy"
    translations.parent.mkdir(); embeddings.parent.mkdir()
    translations.write_text("old translations"); embeddings.write_text("old vectors")
    monkeypatch.setattr(B, "cache_files", lambda: ([translations], [embeddings]))
    saved = tmp_path / "saved"
    B.save_caches(saved)
    assert not translations.exists() and embeddings.read_text() == "old vectors"   # moved / copied
    translations.write_text("written by the benchmark"); embeddings.write_text("more vectors")
    B.restore_caches(saved)
    assert translations.read_text() == "old translations" and embeddings.read_text() == "old vectors"
    assert not saved.exists()


def test_a_cache_that_did_not_exist_is_removed_again(tmp_path, monkeypatch):
    import pytest
    import src.api.bench as B
    translations = tmp_path / "agent" / "translations.json"
    translations.parent.mkdir()
    monkeypatch.setattr(B, "cache_files", lambda: ([translations], []))
    saved = tmp_path / "saved"
    B.save_caches(saved)
    translations.write_text("written by the benchmark")
    B.restore_caches(saved)
    assert not translations.exists()
    saved.mkdir()
    with pytest.raises(SystemExit):           # left over from a failed run: never overwritten
        B.save_caches(saved)
