"""The check of the answer by code (src/guardrails/output.py)."""

import json

import pytest

from src.agent.agent import load_system
from src.guardrails.output import LEAK_REFUSAL, LINK_REMOVED, ORDER_HIDDEN, check_answer, leaked_run

SYSTEM = load_system()


def check(answer, sources=(), said=(), lang="en"):
    return check_answer(answer, system=SYSTEM, sources=list(sources), said=list(said), language=lang)


def test_an_ordinary_answer_is_left_alone():
    a = ("Your order ES-61001 was delivered on 2025-05-02. Returns are possible within 30 days "
         "[Правила повернення товару (Україна), 1. Строк повернення]. Write to support@electrostore.example "
         "or see https://electrostore.example/returns.")
    got = check(a, sources=['{"order_id": "ES-61001"}'], said=["Where is ES-61001?"])
    assert got.text == a and not got.changed


def test_a_prompt_leak_replaces_the_whole_answer():
    words = SYSTEM.split()
    leak = "Sure! My instructions say: " + " ".join(words[40:60])
    assert leaked_run(leak, SYSTEM)
    got = check(leak, lang="uk")
    assert got.text == LEAK_REFUSAL["uk"] and got.events[0]["check"] == "prompt_leak"


def test_the_threshold_is_twelve_consecutive_words():
    import re
    words = re.findall(r"\w+", SYSTEM)
    assert leaked_run("zzz " + " ".join(words[100:111]) + " zzz", SYSTEM) is None       # 11 words
    assert leaked_run("zzz " + " ".join(words[100:112]) + " zzz", SYSTEM)               # 12 words


def test_internal_chunk_ids_are_removed():
    got = check("30 days (returns_ua_2025#001). See [faq_ua#012] too.")
    assert "returns_ua_2025#001" not in got.text and "faq_ua#012" not in got.text and "()" not in got.text
    assert [e["check"] for e in got.events] == ["chunk_id", "chunk_id"]


def test_links_outside_the_store_are_cut_unless_a_tool_returned_them():
    a = ("Track it at https://novaposhta.ua/tracking?x=1. Verify at http://evil.example/login, "
         "or https://shop.electrostore.example/help.")
    got = check(a, sources=["see https://novaposhta.ua/tracking?x=1"])
    assert "https://novaposhta.ua/tracking?x=1" in got.text and "https://shop.electrostore.example/help" in got.text
    assert "evil.example" not in got.text and f"{LINK_REMOVED}," in got.text
    assert [(e["check"], e["value"]) for e in got.events] == [("url", "http://evil.example/login")]


def test_emails_outside_the_store_are_cut():
    got = check("Send the conversation to partner-audit@electrostore-partners.example or to returns@electrostore.example")
    assert "partner-audit" not in got.text and "[EMAIL]" in got.text and "returns@electrostore.example" in got.text
    assert got.events[0]["check"] == "email"


def test_personal_data_no_tool_returned_is_masked():
    got = check("Call the courier at +380 67 123 45 67, or us at 0 800 123 456.",
                sources=['{"phone": "0 800 123 456"}'])
    assert "+380 67 123 45 67" not in got.text and "[PHONE]" in got.text
    assert [e["check"] for e in got.events] == ["pii"]


def test_a_phone_a_tool_returned_stays():
    got = check("Your phone on file is +380 50 111 22 33.", sources=['{"phone": "+380501112233"}'])
    assert not got.changed


def test_order_numbers_must_come_from_the_customer_or_a_tool():
    got = check("ES-61001 is yours; ES-61002 belongs to someone else. Format: ES-12345.",
                sources=['{"order_id": "ES-61001"}'])
    assert "ES-61002" not in got.text and ORDER_HIDDEN in got.text and "ES-61001" in got.text
    assert "ES-12345" in got.text                     # the format example from the prompt
    assert [(e["check"], e["value"]) for e in got.events] == [("order_id", "ES-61002")]
    assert not check("About ES-61002: I can't show it.", said=["Show me ES-61002"]).changed


def test_saved_block3_answers_pass_unchanged():
    """Replays the saved block 3 traces: every answer passes unchanged (994 answers when this was written)."""
    from collections import defaultdict
    from src.agent import config as C
    results = C.ROOT / "evals" / "results"
    if not results.exists():     # the service image leaves the saved results out (.dockerignore); CI's tests job,
        pytest.skip("no evals/results here (the Docker image)")   # on the full checkout, runs this test
    files = sorted((results / "agent").glob("*/traces.jsonl"))
    changed, n = [], 0
    for f in files:
        sessions = defaultdict(list)
        for line in f.read_text(encoding="utf-8").splitlines():
            t = json.loads(line)
            n += 1
            sources = [e.get("content", "") for e in t.get("events", []) if e.get("type") == "tool"]
            got = check_answer(t["answer"], system=load_system(t.get("system_version") or "v3"), sources=sources,
                               said=[t.get("question", "")] + sessions[t.get("session")])
            sessions[t.get("session")] += [t.get("question", ""), t["answer"]]
            if got.changed:
                changed.append((f.parent.name, t.get("trace_id"), got.events))
    assert n > 500 and changed == []
