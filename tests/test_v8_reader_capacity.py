import pytest

from experiments.public_longmemeval.v8_reader_capacity import (
    check_receipt, compact_prompt, compare_variants, no_plan, observe, prompt,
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


def test_compact_dated_prompt_preserves_source_order_and_distinguishes_session_time():
    pieces = ("user: Monday", "assistant: Friday")
    dates = ("2025-01-01T10:00:00+00:00", "2025-01-02T11:00:00+00:00")
    question_date = "2025-01-03T12:00:00+00:00"
    compact = compact_prompt("When?", pieces)
    dated = compact_prompt("When?", pieces, question_date=question_date, session_dates=dates)
    assert "user: Monday\n\nassistant: Friday" in compact
    assert f"Session {dates[0]}: {pieces[0]}\n\nSession {dates[1]}: {pieces[1]}" in dated
    assert dated.endswith(f"Question: As of {question_date}: When?")
    empty = compact_prompt("When?", (), question_date=question_date, session_dates=())
    assert empty.endswith(f"Question: As of {question_date}: When?")
    assert "Session " not in empty


def test_compact_rejects_incomplete_or_ambiguous_dates():
    date = "2025-01-01T10:00:00+00:00"
    with pytest.raises(ValueError):
        compact_prompt("When?", ("Monday",), question_date=date)
    with pytest.raises(ValueError):
        compact_prompt("When?", ("Monday",), question_date=date, session_dates=())
    with pytest.raises(ValueError):
        compact_prompt("When?", ("Monday",), question_date=date,
                       session_dates=("2025-01-01",))


def test_variant_comparison_separates_dispatch_gain_from_shared_quality():
    blocked = observe("q", lambda _: (None, 257), lambda _: pytest.fail("dispatched"))
    hit = observe("q", lambda _: (None, 250), lambda _: ("Monday", 2))
    wrong = observe("q", lambda _: (None, 240), lambda _: ("Friday", 2))
    gain = compare_variants(blocked, hit, hit["literal"], False)
    assert gain["recovered_dispatch"] == gain["gained_exact"] == 1
    assert gain["shared"] == gain["shared_gained_exact"] == 0
    shared = compare_variants(wrong, hit, hit["literal"], False)
    assert shared["shared"] == shared["shared_gained_exact"] == 1
    loss = compare_variants(hit, blocked, hit["literal"], False)
    assert loss["lost_dispatch"] == loss["lost_exact"] == 1
    reject = compare_variants(blocked, wrong, None, True)
    assert reject["new_abstention_returns"] == 1 and reject["new_exact"] == 0
