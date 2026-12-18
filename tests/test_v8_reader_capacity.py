import pytest

from experiments.public_longmemeval.v8_reader_capacity import (
    check_receipt, no_plan, observe, prompt,
)


def test_capacity_no_truncation_or_over_budget_dispatch():
    def unexpected(_):
        raise AssertionError("must not dispatch")
    rec = observe("q", lambda _: (None, 257), unexpected)
    assert rec["status"] == "over_budget" and rec["calls"] == 0
    check_receipt(rec)
    with pytest.raises(ValueError):
        check_receipt({**rec, "input": 256})


def test_capacity_boundary_and_unverified_hypothesis():
    rec = observe("q", lambda _: ("ids", 256), lambda _: ("Monday and Friday", 48))
    assert rec["input"] == 256 and rec["output"] == 48 and rec["literal"]
    assert rec["status"] == "hypothesis" and "Monday" not in str(rec)
    check_receipt(rec)
    with pytest.raises(ValueError):
        check_receipt({**rec, "input": 257})


def test_capacity_abstention_and_no_plan_are_distinct():
    rec = observe("q", lambda _: (None, 4), lambda _: ("ABSTAIN", 2))
    assert rec["status"] == "abstain" and rec["calls"] == 1 and rec["literal"] is None
    check_receipt(rec)
    check_receipt(no_plan(), missing=True)
    with pytest.raises(ValueError):
        check_receipt(rec, missing=True)


def test_capacity_same_question_and_context_order():
    empty = prompt("When?", ())
    filled = prompt("When?", ("Monday", "Friday"))
    assert empty.endswith("Question: When?")
    assert filled.endswith("Monday\n\nFriday\nQuestion: When?")
    assert empty.replace("Context:\n", "Context:\nMonday\n\nFriday") == filled
