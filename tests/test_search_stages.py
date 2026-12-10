"""Per-stage timings of a search (block 4 traces): collected only inside collect(), carried into a thread, and
reported by the agent's search tool."""

import asyncio

import pytest

from src.rag.stages import collect, note, stage


def test_outside_a_collection_nothing_is_recorded():
    with stage("x_ms"):
        pass
    note("n", 1)          # no error, no state


def test_stages_add_up_and_counts_accumulate():
    with collect() as s:
        for _ in range(2):
            with stage("rerank_ms"):
                pass
            note("rerank_pairs", 10, add=True)
        note("translation_cached", True)
    assert set(s) == {"rerank_ms", "rerank_pairs", "translation_cached"}
    assert s["rerank_pairs"] == 20 and s["rerank_ms"] >= 0 and s["translation_cached"] is True


def test_the_collection_follows_into_a_thread_and_does_not_mix():
    def work(name):
        with stage(name):
            pass
        return name

    async def one(name):
        with collect() as s:
            await asyncio.to_thread(work, name)
        return s

    async def both():
        return await asyncio.gather(one("a_ms"), one("b_ms"))

    a, b = asyncio.run(both())
    assert set(a) == {"a_ms"} and set(b) == {"b_ms"}


def test_the_search_tool_reports_its_stages(monkeypatch):
    pytest.importorskip("mcp")
    from src.agent.local_tools import Search, local_tools
    from src.agent.tools import Context, ToolRegistry

    class Retriever:
        def search(self, query, mode="rerank", filters=None, k=5, translations=None):
            with stage("rerank_ms"):
                note("rerank_pairs", 20, add=True)
            return [{"chunk_id": "a#0", "title": "T", "section": "S", "version": None, "effective_date": None,
                     "region": "UA", "language": "uk", "doc_type": "policy", "score": 1.0, "text": "x"}]

    monkeypatch.setattr("src.rag.config.QUERY_TRANSLATION", False)
    reg = ToolRegistry(local_tools(search=Search(retriever=Retriever())))
    r = asyncio.run(reg.execute("search_docs", {"query": "строк повернення"}, Context("c01")))
    assert r.ok and r.stages["rerank_pairs"] == 20 and r.stages["queries"] == 1
    assert {"search_ms", "rerank_ms"} <= set(r.stages) and "stages" in r.to_trace()


# ---------------------------------------------------------------- block 4 latency: same results, less waiting
def bare_retriever(hybrid_lists=None, chunks=None):
    """A Retriever without an index or models: hybrid() and the reranker are faked."""
    from src.rag.retrieve import Retriever
    r = Retriever.__new__(Retriever)
    r.chunks = chunks or [{"language": "uk", "text": f"chunk {i}", "section": "", "title": "", "chunk_id": f"d#{i}"}
                          for i in range(40)]
    r.rerank_key, r.score_cache, r._score_cache_size = "bge-m3", None, 0
    import threading
    r._score_lock = threading.Lock()
    r.calls = []

    class Reranker:
        def rerank(self, query, texts):
            r.calls.append(len(texts))
            return [float(len(t) + len(query)) - int(t.split()[-1]) / 100 for t in texts]
    r._reranker = Reranker()
    r.hybrid = lambda q, f, k: [(i, 1 / (i + 1)) for i in range(30)][:k]
    return r


def test_rerank_with_the_already_searched_list_is_the_same():
    from src.rag import config as C
    from src.rag.retrieve import Filters
    r = bare_retriever()
    first = r.hybrid("q", Filters(), C.CANDIDATES)
    assert r.rerank("q", Filters(), 5, first=first) == r.rerank("q", Filters(), 5)
    tr = {"en": "q en", "de": "q de"}
    assert r.rerank_translated("q", tr, Filters(), 5, first=first) == r.rerank_translated("q", tr, Filters(), 5)


def test_score_cache_gives_the_same_scores_and_skips_known_pairs():
    r = bare_retriever()
    texts = [f"chunk {i}" for i in range(10)]
    plain = r._rerank_scores("q", texts)
    r.use_score_cache(12)
    with collect() as s1:
        first = r._rerank_scores("q", texts)
    with collect() as s2:
        again = r._rerank_scores("q", texts[:5] + ["chunk 11"])
    assert first == plain and again == plain[:5] + [r._rerank_scores("q", ["chunk 11"])[0]]
    assert s1["rerank_pairs"] == 10 and s1["rerank_cached"] == 0
    assert s2["rerank_pairs"] == 1 and s2["rerank_cached"] == 5
    assert len(r.score_cache) <= 12                  # least recently used pairs leave
    r._rerank_scores("other question", texts)
    assert len(r.score_cache) == 12


def test_the_question_is_searched_while_it_is_translated(monkeypatch):
    import threading
    import time
    from src.rag import answer as A
    from src.rag import config as C
    seen = {}

    class R:
        def hybrid(self, q, f, k):
            seen["thread"] = threading.current_thread().name
            with stage("qdrant_ms"):
                time.sleep(0.05)
            return [(1, 0.5)]

        def search(self, q, mode="rerank", filters=None, k=5, translations=None, first=None):
            seen["first"], seen["translations"] = first, translations
            return []

    def translate(client, q):
        time.sleep(0.05)
        return {"en": "q en"}, 0.001
    monkeypatch.setattr(C, "QUERY_TRANSLATION", True)
    monkeypatch.setattr(A, "translate", translate)
    with collect() as s:
        got = A.retrieve("питання", R())
    assert seen["first"] == [(1, 0.5)] and seen["translations"] == {"en": "q en"}
    assert seen["thread"] != threading.current_thread().name and got["cost_usd"] == 0.001
    assert {"translate_ms", "first_search_ms", "qdrant_ms"} <= set(s)


def test_a_failed_early_search_is_simply_not_used(monkeypatch):
    from src.rag import answer as A
    from src.rag import config as C
    seen = {}

    class R:
        def hybrid(self, q, f, k):
            raise RuntimeError("index busy")

        def search(self, q, mode="rerank", filters=None, k=5, translations=None, **kw):
            seen.update(kw)
            return []
    monkeypatch.setattr(C, "QUERY_TRANSLATION", True)
    monkeypatch.setattr(A, "translate", lambda client, q: ({}, 0.0))
    A.retrieve("питання", R())
    assert "first" not in seen


def test_the_answer_cache_key_changes_with_the_reranker_settings(monkeypatch):
    from src.api.cache import cache_key
    from src.rag import config as C
    before = cache_key("Скільки днів на повернення?", "UA", "uk", "v1")
    monkeypatch.setattr(C, "RERANK_CANDIDATES", C.RERANK_CANDIDATES + 5)
    assert cache_key("Скільки днів на повернення?", "UA", "uk", "v1") != before
