"""Blind delivery experiments. Fixtures use real turn-aligned window geometry."""
from collections import Counter
from itertools import permutations
import json
from unittest.mock import patch

import pytest

from experiments.public_longmemeval import v8_selection as selection
from experiments.public_longmemeval import v8_window_oracle as oracle
from experiments.public_longmemeval.tests.test_v8_window_oracle import fixture, whole


def run(messages, question, **options):
    sessions, windows, ids = fixture(*[("user", text) for text in messages])
    return ids, selection.select(question, sessions, windows, whole(windows), {}, **options)


@pytest.mark.parametrize("question,answer", [
    ("预算什么时候提交？", "预算下周提交"),
    ("预算Q3", "Q3 的预算下周提交"),
    ("猫", "猫在门外"),
])
def test_han_mode_rescues_last_window_without_changing_controls(question, answer):
    messages = ["无关项目"] * 10 + [answer]
    ids, original = run(messages, question)
    _, variants = run(messages, question, han_turns=True, ordered_turns=True)
    assert {k: variants[k] for k in original} == original
    assert set(variants) - set(original) == {"turn_han", "turn_ordered", "turn_han_ordered"}
    assert len(variants["turn_han"]) == len(variants["turn_han_ordered"]) == 10
    assert variants["turn_han"][1][0] == ids[-1]
    if "Q3" in question:
        assert variants["turn_han_ordered"] == original["turn"]
    else:
        assert all(ids[-1] not in {s[0] for s in spans} for spans in original.values())
        assert variants["turn_han_ordered"][:-1] == original["turn"][:-1]
        assert variants["turn_han_ordered"][-1][0] == ids[-1]


@pytest.mark.parametrize("question", ["Orion", "", "？", "2048"])
def test_non_han_query_preserves_mixed_document_lengths(question):
    _, rows = run(["other", "Orion 预算批准了", "Orion report"], question, han_turns=True)
    assert rows["turn_han"] == rows["turn"]
    assert "turn_ordered" not in rows


def test_order_repair_is_a_permutation_even_when_lexical_matching_misses():
    sessions, windows, (a, b, n) = fixture(("user", "正式切换记录" * 100), ("assistant", "unrelated"))
    labels = {"s0": [(6, 606)]}
    for order in permutations((b, n, a)):
        pool = {k: whole(windows)[k] for k in order}
        rows = selection.select("missing", sessions, windows, pool, {}, ordered_turns=True)
        original, repaired = rows["turn"], rows["turn_ordered"]
        assert [s[0] for s in original] == list(order)
        assert Counter(map(tuple, original)) == Counter(map(tuple, repaired))
        assert [s[0] for s in repaired] == ([n, a, b] if order[0] == n else [a, b, n])
        assert oracle.delivery(original, windows)["estimated_content_tokens"] == oracle.delivery(
            repaired, windows)["estimated_content_tokens"]
        assert oracle.ca.original_turn_hits(oracle.delivery(original, windows)["window_spans"],
                                            windows, labels) == [(600, 600)]
        stats = oracle.order_diagnostics(rows, windows, labels)
        assert stats["turn_ordered"]["strict_full"] == 1
        assert stats["turn"]["strict_full"] == int(original == repaired)
        assert stats["turn"]["reversed"] == int(order.index(b) < order.index(a))
        assert stats["turn"]["interleaved"] == int(order[1] == n)
        assert stats["native"] is None and stats["bm25"] is None


def test_tight_cap_keeps_partial_and_does_not_read_outside_pool():
    sessions, windows, (a, b, n) = fixture(("user", "正式切换记录" * 100), ("user", "unrelated"))
    pool = {k: whole(windows)[k] for k in (b, n)}
    with patch.object(selection.dev, "ITEM_LIMIT", 1):
        rows = selection.select("正式切换", sessions, windows, pool, {},
                                han_turns=True, ordered_turns=True)
    assert rows["turn_han_ordered"] == rows["turn"] == [[b, 0, len(windows[b]["text"])]]
    stats = oracle.order_diagnostics(rows, windows, {"s0": [(6, 606)], "s1": [(6, 15)]})
    assert stats["turn_han_ordered"]["partial"] == 1
    assert stats["turn_han_ordered"]["missing"] == 1
    assert stats["turn_han_ordered"]["strict_full"] == 0


def test_item_positions_survive_same_window_splits_prefix_and_overlap():
    _, windows, (a, b) = fixture(("user", "中文🙂测试"), ("user", "中文🙂测试"))
    start = windows[a]["prefix_chars"] + 6
    first, last = [a, start, start + 2], [a, start + 2, start + 5]
    rows = {"good": [first, last], "interleaved": [first, [b, 0, 2], last],
            "overlap": [first, [a, start + 1, start + 5]], "repeated": [first, first, last],
            "wrong_session": [[b, 0, len(windows[b]["text"])]]}
    stats = oracle.order_diagnostics(rows, windows, {"s0": [(6, 11)]})
    assert stats["good"]["strict_full"] == 1
    assert stats["interleaved"]["interleaved"] == 1
    assert stats["wrong_session"]["missing"] == 1
    for arm in ("overlap", "repeated"):
        assert stats[arm]["overlap"] == 1
        assert stats[arm]["strict_full"] == 0
        assert stats[arm]["full"] == 1


def test_rejects_invalid_selection_mode():
    with pytest.raises(ValueError):
        run(["预算"], "预算", han_turns=1)


@pytest.mark.parametrize("raw", [b'{"x":{"turn":[],"turn":[]}}', b'{"x":NaN}', b'{"x":1e999}'])
def test_ambiguous_json_rejected_before_replay(tmp_path, raw):
    path = tmp_path / "frozen"
    path.write_bytes(raw)
    with patch.object(oracle, "freeze") as replay, pytest.raises(ValueError):
        oracle.audit(None, None, None, None, path)
    replay.assert_not_called()


def test_freeze_replay_and_evaluator_separation(tmp_path, monkeypatch):
    # Synthetic controls replace only the external pins and retrieval. Exercise
    # real selection, re-freeze, window scoring, diagnostics and aggregation.
    cid = "case-" + oracle.stable("synthetic")[:24]
    bodies = ["正式切换记录" * 100] + ["无关"] * 8 + ["预算下周提交"]
    sessions = [dict(source_id=f"session-{i:04d}", occurred_at="2025-01-01",
                     turns=[dict(role="user", content=body)]) for i, body in enumerate(bodies)]
    record = dict(case_id=cid, sessions=sessions)
    windows = selection.dev.make_windows(record, window_mode="turn-aligned")
    a, b, n, *rest = windows
    pool = {k: whole(windows)[k] for k in [b, n, a, *rest]}
    base = selection.select("预算", sessions, windows, pool, {})["turn"]
    delivery = oracle.delivery(base, windows)
    trace = {cid: dict(stages=dict(reranked_exact=pool, delivered_exact=delivery["window_spans"]))}
    paired = {(cid, arm): delivery for arm in selection.dev.ARMS}
    monkeypatch.setattr(selection, "controls", lambda *args: (trace, paired))
    monkeypatch.setattr(selection.dev, "pinned_inputs", lambda *a, **kw: ({cid}, "fake"))

    def write(name, data):
        path = tmp_path / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    write("corpus.jsonl", record)
    write("queries.jsonl", dict(case_id=cid, question="预算", question_date="2025-01-02"))
    candidates = write("candidates", dict(runner_sha256=selection.sha(selection.ca.__file__),
                                          core_identity=dict(git_revision="fixture")))
    matched = write("matched", dict(runner_sha256=selection.sha(selection.dev.__file__)))
    args = (tmp_path, candidates, matched)
    modes = dict(han_turns=True, ordered_turns=True)
    frozen = selection.freeze(*args, **modes)[0]
    assert frozen["schema"] == "v8-blind-turn-delivery/1"
    assert frozen["ordering_sha256"] and frozen["analyzer_sha256"]
    selected = write("selected", frozen)
    with pytest.raises(ValueError, match="selection or input changed"):
        oracle.audit(*args, None, selected, ordered_turns=True)
    for key, value in (("ordering_sha256", "x"), ("han_turns", 1), ("analyzer_sha256", "x")):
        with pytest.raises(ValueError, match="selection or input changed"):
            oracle.audit(*args, None, write("changed", {**frozen, key: value}), **modes)
    # Add evaluator inputs after the selection and all negative checks.
    ids = ["session-0000", "session-0009"]
    write("gold.evaluator-only.jsonl", dict(case_id=cid, question_type="synthetic", abstention=False,
                                          split="development", answer_source_ids=ids,
                                          original_source_map={"source": ids}))
    raw = write("raw", [dict(question_id="synthetic", haystack_sessions=[
        [dict(role="user", content=body, has_answer=i in (0, 9))] for i, body in enumerate(bodies)])])
    monkeypatch.setattr(oracle, "DATASET_SHA256", selection.sha(raw))
    result = oracle.audit(*args, raw, selected, **modes)
    metrics = result["metrics"]
    assert result["model_calls"] == 0 and result["answer_accuracy"] is None
    assert result["quality_acceptance"] is False
    assert metrics["native"]["order"] is None and metrics["bm25"]["order"] is None
    assert metrics["turn"]["turns"] == 1 and metrics["turn"]["order"]["strict_full"] == 0
    assert metrics["turn_ordered"]["order"]["strict_full"] == 1
    assert metrics["turn_han"]["turns"] == 2 and metrics["turn_han"]["order"]["strict_full"] == 1
    assert metrics["turn_han_ordered"]["order"]["all_strict_cases"] == 1


@pytest.mark.parametrize("question,noise,target,position", [
    ("Orion 验收日期", [f"{p} 验收日期" for p in ("Atlas", "Beta", "Gamma", "Alpha", "Delta")],
     "Orion 已通过，十二月三日。", 10),
    ("谁养了猫？", [f"{p}养了熊猫。" for p in ("小张", "小李", "小吴", "小王", "小林")],
     "猫的主人是妮妮。", 8),
])
def test_repeated_han_matches_do_not_evict_named_or_ranked_evidence(question, noise, target, position):
    texts = ["其他会议记录。"] * 5 + noise
    texts.insert(position, target)
    ids, rows = run(texts, question, han_turns=True)
    for name in ("turn", "turn_han"):
        assert ids[position] in {s[0] for s in rows[name]}


def test_different_han_terms_can_recover_two_sessions():
    texts = ["无关记录"] * 10 + ["开始办理", "已经验收"]
    ids, rows = run(texts, "开始和验收相隔多久？", han_turns=True)
    assert set(ids[-2:]) <= {s[0] for s in rows["turn_han"]}


def test_question_echo_does_not_displace_shorter_status_update():
    texts = ["厨房储物柜"] * 8 + ["会议议程调整", "会议改到明天。", "会议改到几号待确认"]
    ids, rows = run(texts, "会议改到几号？", han_turns=True)
    assert set(ids[-2:]) <= {s[0] for s in rows["turn_han"]}


def test_han_promotions_are_bounded_when_many_distractors_share_query_terms():
    texts = ["无关"] * 8 + ["项目正式启动", "开始验收", "进展顺利", "评审会议", "签字确认"]
    ids, rows = run(texts, "项目启动、验收、评审和签字进展", han_turns=True)
    ordered = [s[0] for s in rows["turn_han"]]
    assert len(ordered) == 10 and ordered[0] == ids[0]
    assert set(ids[:8]) <= set(ordered)


def test_shared_windows_keep_baseline_priority_before_new_han_matches():
    # A strong literal match may be a distractor. Keep the reference sequence
    # for existing windows and append only genuinely new ones before grouping.
    ids, rows = run(["重要记录", "周五交付", "等待确认"] + ["其他"] * 7 + ["正式交付时间"],
                    "正式交付时间", han_turns=True, ordered_turns=True)
    before, promoted = rows["turn"], rows["turn_han"]
    assert ids[-1] in {s[0] for s in promoted} - {s[0] for s in before}
    common = [row for row in before if row in promoted]
    extra = [row for row in promoted if row not in before]
    assert rows["turn_han_ordered"] == common + extra

    _, unchanged = run(["重要记录", "周五交付", "交付日期"], "交付日期", han_turns=True, ordered_turns=True)
    assert unchanged["turn_han"] != unchanged["turn"]
    assert unchanged["turn_han_ordered"] == unchanged["turn"]
