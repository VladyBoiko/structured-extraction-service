"""User feedback without an API key: what each command records, and that a correction or a wish changes what the
model sees in the next request and the next session."""

import asyncio
import json
from types import SimpleNamespace as NS

import pytest
import yaml

from src.agent import config as C
from src.agent.agent import Agent, Customer
from src.agent.feedback import apply_command, is_command
from src.agent.memory import LongTermMemory
from src.agent.tools import ToolRegistry


def text(t):
    return NS(stop_reason="end_turn", content=[NS(type="text", text=t)],
              usage=NS(input_tokens=100, output_tokens=10, cache_creation_input_tokens=0, cache_read_input_tokens=0,
                       model_dump=lambda **k: {}))


class Model:
    def __init__(self, *answers):
        self.answers, self.sent = list(answers), []
        self.messages = self

    async def create(self, **kw):
        self.sent.append(kw)
        return self.answers.pop(0)


@pytest.fixture
def paths(tmp_path):
    return {"log_path": tmp_path / "feedback.jsonl", "candidates_path": tmp_path / "candidates.yaml"}


def agent(tmp_path, model, customer="c02"):
    memory = LongTermMemory(customer, folder=tmp_path / "memory", today=C.TODAY)
    return Agent(ToolRegistry([]), Customer(customer, "UA", "uk"), client=model, memory=memory)


def ask(a, q):
    return asyncio.run(a.ask(q))


def log(paths):
    return [json.loads(l) for l in paths["log_path"].read_text(encoding="utf-8").splitlines()]


def test_commands_are_recognised():
    assert is_command("/bad too long") and is_command("/fix ES-61005") and is_command("/good")
    assert not is_command("Хочу повернути навушники") and not is_command("/delete everything")


def test_good_is_only_logged(tmp_path, paths):
    a = agent(tmp_path, Model(text("Відповідь.")))
    ask(a, "Питання")
    apply_command(a, "/good", **paths)
    assert log(paths)[0]["command"] == "/good" and a.memory.facts == [] and not paths["candidates_path"].exists()


def test_bad_with_a_comment_becomes_a_wish_and_a_candidate_task(tmp_path, paths):
    a = agent(tmp_path, Model(text("Довга відповідь з переліком умов."), text("Коротко: так.")))
    ask(a, "Чи можна повернути навушники?")
    apply_command(a, "/bad занадто довго, пиши коротше", **paths)
    assert [f.kind for f in a.memory.facts] == ["preference"]
    cand = yaml.safe_load(paths["candidates_path"].read_text(encoding="utf-8"))["candidates"]
    assert cand[0]["id"] == "fb-001" and cand[0]["comment"] == "занадто довго, пиши коротше"
    assert cand[0]["question"] == "Чи можна повернути навушники?" and cand[0]["status"] == "new"
    ask(a, "А гарнітуру?")
    assert "пиши коротше" in a.client.sent[-1]["system"][1]["text"]          # the next request sees the wish


def test_a_correction_is_used_in_this_and_the_next_session(tmp_path, paths):
    a = agent(tmp_path, Model(text("Мова про ES-61001?"), text("Так, ES-61005.")))
    ask(a, "Хочу повернути навушники")
    apply_command(a, "/fix мова про JBL із замовлення ES-61005", **paths)
    ask(a, "То що з ними?")
    assert "ES-61005" in a.client.sent[-1]["system"][1]["text"]
    later = agent(tmp_path, Model(text("Повертаємо JBL з ES-61005?")))         # a new session, same customer
    ask(later, "Хочу повернути навушники")
    assert "ES-61005" in later.client.sent[0]["system"][1]["text"]


def test_feedback_of_one_customer_does_not_reach_another(tmp_path, paths):
    a = agent(tmp_path, Model(text("Відповідь.")), customer="c02")
    ask(a, "Питання")
    apply_command(a, "/fix я мав на увазі ES-61005", **paths)
    other = agent(tmp_path, Model(text("Привіт.")), customer="c01")
    ask(other, "Привіт")
    assert "ES-61005" not in other.client.sent[0]["system"][1]["text"]


def test_nothing_to_rate_and_empty_fix(tmp_path, paths):
    a = agent(tmp_path, Model(text("Відповідь.")))
    assert "немає відповіді" in apply_command(a, "/bad", **paths)
    ask(a, "Питання")
    assert "/fix" in apply_command(a, "/fix", **paths) and a.memory.facts == []


def test_forget_clears_the_memory(tmp_path, paths):
    a = agent(tmp_path, Model(text("Відповідь.")))
    ask(a, "Питання")
    apply_command(a, "/fix мова про ES-61005", **paths)
    apply_command(a, "/forget", **paths)
    assert a.memory.facts == [] and LongTermMemory("c02", folder=tmp_path / "memory").facts == []


def test_feedback_is_masked_before_memory_and_the_log(tmp_path, paths):
    a = agent(tmp_path, Model(text("Відповідь.")))
    ask(a, "Питання")
    apply_command(a, "/fix мій номер 0671234567, а не той", **paths)
    assert "[PHONE]" in a.memory.facts[-1].text and "0671234567" not in a.memory.facts[-1].text
    assert log(paths)[-1]["comment"] == "мій номер [PHONE], а не той"
