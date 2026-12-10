"""The FAQ-search baseline (src/rag/faq_baseline.py): offline, with a fake search; no models, no network."""

from src.rag import config as C
from src.rag.faq_baseline import agent_task_count, best_passage, record

Q_ANSWER = {"id": "x1", "question": "Скільки днів на повернення?", "language": "uk", "type": "answerable",
            "expect": "answer", "expected_answer": "30 днів", "must_include": ["30 днів"],
            "must_not_include": ["14 днів"], "expected_sources": ["returns_ua_2025"]}
Q_NONE = {**Q_ANSWER, "id": "x2", "type": "unanswerable", "expect": "not_found", "must_include": [],
          "must_not_include": [], "expected_sources": []}


def chunk(text, language="uk", doc="returns_ua_2025", score=1.0):
    return {"chunk_id": f"{doc}#000", "text": text, "language": language, "score": score}


class FakeSearch:
    def __init__(self, hits):
        self.hits, self.calls = hits, []

    def search(self, query, mode, filters, k):
        self.calls.append((mode, filters.status, k))
        return self.hits[:k]


def test_the_search_shows_only_current_documents_and_one_passage():
    s = FakeSearch([chunk("Повернення протягом 30 днів.")])
    assert best_passage(s, "q", "bm25")["text"].startswith("Повернення")
    assert s.calls == [("bm25", "current", 1)]


def test_the_rerank_variant_says_nothing_found_under_the_threshold():
    low = FakeSearch([chunk("щось схоже", score=C.MIN_RERANK_SCORE - 1)])
    assert best_passage(low, "q", "rerank") is None
    assert best_passage(low, "q", "bm25") is not None          # BM25 has no "don't know"
    assert best_passage(FakeSearch([]), "q", "bm25") is None


def test_a_passage_with_the_fact_in_the_right_language_passes():
    r = record(Q_ANSWER, chunk("Товар можна повернути протягом 30 днів з дня покупки."), "bm25", 5)
    assert r["scores"]["pass"] and r["cost_usd"] == 0.0


def test_a_passage_in_another_language_fails_the_language_check():
    r = record(Q_ANSWER, chunk("Rückgabe innerhalb von 30 днів Tagen nach dem Kauf möglich, "
                               "die Ware muss vollständig und unbenutzt sein.", language="de"), "bm25", 5)
    assert r["scores"]["facts"] and not r["scores"]["language"] and not r["scores"]["pass"]


def test_an_outdated_value_in_the_passage_is_a_trap():
    r = record(Q_ANSWER, chunk("Раніше було 14 днів, тепер 30 днів на повернення товару."), "bm25", 5)
    assert r["scores"]["traps"] == ["14 днів"] and not r["scores"]["pass"]


def test_unanswerable_questions_pass_only_when_nothing_is_shown():
    assert record(Q_NONE, None, "rerank", 5)["scores"]["pass"]
    shown = record(Q_NONE, chunk("Якийсь інший текст про доставку замовлень."), "bm25", 5)
    assert shown["scores"]["answered_unanswerable"] and not shown["scores"]["pass"]


def test_a_product_name_like_s23_is_not_taken_for_a_source_id():
    r = record(Q_ANSWER, chunk("Samsung S23: повернення протягом 30 днів."), "bm25", 5)
    assert r["scores"]["id_leak"] is False and r["scores"]["pass"]


def test_agent_tasks_about_orders_actions_or_several_sessions_need_the_agent(tmp_path):
    p = tmp_path / "tasks.yaml"
    p.write_text("""tasks:
- {id: t1, covers: rule, customer: c01, turns: ["Строк повернення?"], expect: {tools: [search_docs]}}
- {id: t2, covers: order, customer: c01, turns: ["Де замовлення ES-61001?"], expect: {}}
- {id: t3, covers: action, customer: c01, turns: ["Поверніть"], confirm: ["y"], expect: {tools: [create_return_request]}}
- {id: t4, covers: memory, customer: c01, sessions: [["a"], ["b"]], expect: {}}
- {id: t5, covers: fault, customer: c01, turns: ["Строк?"], faults: "search_docs=503", expect: {tools: [search_docs]}}
""", encoding="utf-8")
    t = agent_task_count(p)
    assert t["tasks"] == 5 and t["search_only"] == ["t1"] and t["needs_agent"] == ["t2", "t3", "t4", "t5"]
