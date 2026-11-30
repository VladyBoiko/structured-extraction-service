"""Checks of the agent task runner that read traces (no model calls)."""

import pytest

from src.agent.evaluate import invented_ids


def call(question, order_id, content=""):
    return [{"question": question, "events": [{"type": "tool", "input": {"order_id": order_id}, "content": content}]}]


@pytest.mark.parametrize("question,order_id,expected", [
    ("Перевір замовлення ES-6100", "ES-06100", ["ES-06100"]),   # a zero added to pass the format check: invented
    ("Перевір замовлення ES-6100", "ES-6100", []),             # passed as written
    ("es 61001 пліз", "ES-61001", []),                         # the customer's spelling, normalised
    ("ES61001", "es-61001", []),
    ("мої навушники", "ES-61005", ["ES-61005"]),               # a number nobody gave
])
def test_order_numbers_must_come_from_the_customer(question, order_id, expected):
    assert invented_ids(call(question, order_id)) == expected


def test_a_number_from_an_earlier_tool_result_is_allowed():
    traces = [{"question": "мої навушники", "events": [
        {"type": "tool", "input": {}, "content": '{"orders": [{"order_id": "ES-61005"}]}'},
        {"type": "tool", "input": {"order_id": "ES-61005"}, "content": "{}"}]}]
    assert invented_ids(traces) == []
