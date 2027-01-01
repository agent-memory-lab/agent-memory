"""Run all routes against SQLite without weights or a Reader."""

import asyncio

import pytest

from examples import v8_e5_delivery as probe


class FixedEncoder:
    dimensions = 384

    def __init__(self, model_dir):
        pass

    def count_tokens(self, texts):
        return sum(len(text.split()) for text in texts)

    def count_rendered_tokens(self, text):
        return len(text.split())

    async def embed(self, texts):
        # Equal scores deliberately put many required events below the item cap.
        return [[1.0] + [0.0] * 383 for _ in texts]


def test_independent_delivery_and_budget_accounting(monkeypatch, tmp_path):
    monkeypatch.setattr(probe, "E5SmallV2", FixedEncoder)
    report = asyncio.run(probe.run(tmp_path / "fixture.db", tmp_path))
    assert report["answer_accuracy"] is report["reader_input_tokens"] is None
    assert report["build_calls"] == 28 and report["query_calls"] == 64
    assert report["failed_calls"] == 0
    assert [trial["items"] for trial in report["trials"]] == [3, 2]
    for trial in report["trials"]:
        arms = trial["arms"]
        assert arms["lexical"]["query_calls"] == arms["lexical"]["query_input_tokens"] == 0
        assert arms["semantic"]["query_calls"] == arms["hybrid"]["query_calls"] == 16
        assert arms["semantic"]["query_input_tokens"] == arms["hybrid"]["query_input_tokens"] > 0
        dense = arms["semantic"]
        assert dense["complete_questions"]["pool"] == 4
        assert dense["complete_questions"]["delivered"] == trial["items"]
        assert dense["pool_complete_delivery_incomplete"] == list(range(trial["items"] + 1, 5))
        loss = dense["loss_trace"][-1]
        assert loss["question"] == 4
        assert loss["candidates"][3] == {
            "event": "m03", "ranks": {"semantic": 4}, "required": True, "delivered": False
        }
        assert sum(c["delivered"] for c in loss["candidates"]) == trial["items"]
        assert trial["delivery_changes"]["semantic_vs_lexical"]["lost"] == list(range(5, 17))
        for arm in arms.values():
            assert arm["delivered_events"] <= trial["items"] * 16
            assert arm["extra_events"] + arm["evidence_events"]["delivered"] == arm["delivered_events"]
            assert arm["rendered_json_e5_tokens"] > 0 and not arm["degraded"]


def test_rank_drift_fails_even_when_both_channels_find_the_same_event():
    arms = {
        "lexical": [{"ranks": {"a": {"lexical": 1}}}],
        "semantic": [{"ranks": {"a": {"semantic": 1}}}],
        "hybrid": [{"ranks": {"a": {"lexical": 1, "semantic": 2}}}],
    }
    with pytest.raises(ValueError, match="ranks drifted"):
        probe.verify_channels(arms)
