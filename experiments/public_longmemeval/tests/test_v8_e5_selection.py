"""Synthetic, label-free controls for matching two candidate pools by selector."""

from copy import deepcopy
from hashlib import sha256
import json

import pytest

from experiments.public_longmemeval import v8_e5_selection as selection
from experiments.public_longmemeval.tests.test_v8_dense_replay import pair, response, run


def inputs(*texts):
    record, query = pair(*texts)
    windows = selection.dev.make_windows(record, window_mode="turn-aligned")
    return record, query, windows


def pools(left, right):
    return dict(bm25=dict(candidate_ids=left), fusion=dict(candidate_ids=right))


def test_disjoint_pools_promote_only_their_own_late_turn_and_preserve_rank_order():
    # In both pools the concise turn would be beyond the ten-item rank cutoff.
    record, query, windows = inputs(*(["car"] + ["car " + "manual " * 10] * 11) * 2)
    ids = list(reversed(windows))
    arms = pools(ids[:12], ids[12:])
    before = deepcopy(arms)
    result = selection.select(record, query, windows, arms)
    assert arms == before and set(result) == {"bm25_turn", "fusion_turn"}
    for name, pool in (("bm25_turn", ids[:12]), ("fusion_turn", ids[12:])):
        row = result[name]
        assert row["candidate_ids"] == pool
        assert list(row["window_spans"])[:2] == [pool[0], pool[-1]]
        assert row["window_spans"].keys() <= set(pool)
        assert row["delivered_items"] == len(row["window_spans"]) == 10
    assert "manual" not in json.dumps(result)


@pytest.mark.parametrize("positive", [True, False])
def test_real_rank_trace_with_empty_lexical_pool(positive):
    record, query, windows = inputs("automobile")
    vector = (1, 0) if positive else (0, 1)
    trace, contexts = run((record, query), document=lambda req: response(req, vector))
    original = deepcopy(trace)
    result = selection.select(record, query, windows, trace["arms"])
    assert trace == original
    assert not result["bm25_turn"]["window_spans"]
    assert result["fusion_turn"]["delivered_items"] == int(positive)
    for name in ("bm25", "fusion"):
        assert result[name + "_turn"]["reader_sha256"] == sha256(
            contexts[name].context.encode()
        ).hexdigest()


def test_same_candidates_same_whole_windows_and_shared_budget_despite_prior_delivery():
    record, query, windows = inputs(*(["绿" * 480] * 6 + ["short"]))
    ids = list(windows)
    arms = pools(ids, ids)
    arms["bm25"]["window_spans"] = {ids[-2]: [(0, 5)]}
    result = selection.select(record, query, windows, arms)
    row = result["bm25_turn"]
    assert row == result["fusion_turn"]
    selected = ids[:4] + ids[-1:]
    assert row["window_spans"] == {k: [(0, len(windows[k]["text"]))] for k in selected}
    assert row["ranking"] == [windows[k]["session_id"] for k in selected]
    texts = [windows[k]["text"] for k in selected]
    assert row["estimated_content_tokens"] == sum(map(selection.token_estimate, texts)) <= 2048
    rendered = "".join("- " + body + "\n" for body in texts)
    assert row["reader_sha256"] == sha256(rendered.encode()).hexdigest()


def test_cannot_extend_a_turn_into_a_missing_window():
    record, query, windows = inputs("绿" * 550 + " car")
    first, second = windows
    row = selection.select(record, query, windows, pools([second], [first]))
    assert list(row["bm25_turn"]["window_spans"]) == [second]
    assert list(row["fusion_turn"]["window_spans"]) == [first]


def test_reject_malformed_candidates_instead_of_deduplicating_or_filling():
    record, query, windows = inputs(*(["car"] * 61))
    ids = list(windows)
    for bad in (ids, ids[:1] * 2, ["other"], [True], ids[0], None):
        with pytest.raises(ValueError, match="candidate pool"):
            selection.select(record, query, windows, pools([], bad))
    with pytest.raises(ValueError, match="missing"):
        selection.select(record, query, windows, {})


def test_reject_stale_windows_and_evaluator_metadata_even_outside_pool():
    record, query, windows = inputs("car", "other")
    one = list(windows)[:1]
    arms = pools(one, one)
    changed = deepcopy(windows)
    changed[one[0]]["text"] += "!"
    with pytest.raises(ValueError, match="windows changed"):
        selection.select(record, query, changed, arms)
    with pytest.raises(ValueError, match="blind"):
        selection.select(record, dict(query, answer="extra"), windows, arms)
    record["sessions"][-1]["turns"][0]["has_answer"] = True
    with pytest.raises(ValueError, match="blind"):
        selection.select(record, query, windows, arms)


def test_complete_turn_arms_keep_pools_frozen_and_restore_split_order():
    record, query, windows = inputs("绿" * 550 + " car")
    first, second = windows
    arms = pools([second], [second, first])
    old = selection.select(record, query, windows, arms)
    rows = selection.select(record, query, windows, arms, include_groups=True)
    assert {name: rows[name] for name in old} == old
    for mode in ("complete_turn", "complete_turn_first"):
        assert list(rows["bm25_" + mode]["window_spans"]) == [second]
        row = rows["fusion_" + mode]
        assert row["candidate_ids"] == [second, first]
        assert list(row["window_spans"]) == [first, second]
        rendered = "".join("- " + windows[k]["text"] + "\n" for k in (first, second))
        assert row["reader_sha256"] == sha256(rendered.encode()).hexdigest()
    with pytest.raises(ValueError, match="group ablation"):
        selection.select(record, query, windows, arms, include_groups=1)
