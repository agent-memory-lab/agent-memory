"""Offline accounting regressions; no model downloads, inference, or labels from holdout."""
import pytest

from examples.v8_reader_probe import diagnose, summarize


NEEDED = {"m01"}
GROUPS = ("green/emerald",)


def row(pool, delivered):
    return {"pool": set(pool), "delivered": set(delivered)}


def test_overflow_does_not_hide_candidate_and_delivery_loss():
    observed = diagnose(None, GROUPS, NEEDED, row([], []), 513)
    assert observed["missing_candidate"]
    assert observed["missing_delivery"]
    assert observed["input_overflow"]
    assert observed["anchor_hit"] is None
    assert observed["first_observed_outcome"] == "missing_candidate"
    assert observed["legacy_outcome"] == "input_overflow"


def test_overflow_does_not_hide_delivery_loss_with_present_candidate():
    observed = diagnose(None, GROUPS, NEEDED, row(NEEDED, []), 513)
    assert not observed["missing_candidate"]
    assert observed["candidate_present_delivery_missing"]
    assert observed["first_observed_outcome"] == "missing_delivery"


def test_literal_hit_does_not_rescue_unsupported_delivery():
    observed = diagnose("emerald", GROUPS, NEEDED, row(NEEDED, []), 512)
    assert observed["anchor_hit"] is True
    assert observed["reader_called"]
    assert observed["first_observed_outcome"] == "missing_delivery"


def test_summary_keeps_denominators_and_actual_input_separate():
    rows = [
        diagnose(None, GROUPS, NEEDED, row([], []), 513),
        diagnose(None, GROUPS, NEEDED, row(NEEDED, []), 600),
        diagnose("blue", GROUPS, NEEDED, row(NEEDED, NEEDED), 200),
        diagnose("green", GROUPS, NEEDED, row(NEEDED, NEEDED), 512),
    ]
    result = summarize(rows, 712, 2)
    assert result["questions"] == sum(result["first_observed_outcome"].values()) == 4
    assert result["input_overflow"] == 2  # legacy counts remain comparable
    assert result["observations"] == {
        "missing_candidate": 1, "missing_delivery": 2,
        "candidate_present_delivery_missing": 1, "input_overflow": 2,
        "reader_called": 2, "anchor_hit": 1, "anchor_miss": 1,
    }
    assert result["first_observed_outcome"]["missing_candidate"] == 1
    assert result["first_observed_outcome"]["missing_delivery"] == 1
    assert result["attempted_prompt_tokens"] == 1825
    assert result["input_tokens"] == 712


@pytest.mark.parametrize("answer,tokens", [(None, 512), ("green", 513)])
def test_mismatched_execution_rejected(answer, tokens):
    with pytest.raises(ValueError, match="budget disagree"):
        diagnose(answer, GROUPS, NEEDED, row(NEEDED, NEEDED), tokens)
