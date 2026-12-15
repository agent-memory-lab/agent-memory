"""After-freeze controls. Authored windows and deterministic vectors only."""

from copy import deepcopy
import json

import pytest

from experiments.public_longmemeval import v8_e5_score as scoring
from experiments.public_longmemeval.tests.test_v8_dense_replay import pair, response, run


def fixture(texts=None, targets=(0,)):
    texts = texts or ["My automobile is navy."] + ["A car manual."] * 10
    record, query = pair(*texts)
    trace, _ = run((record, query), document=lambda r: response(
        r, (1, 0) if "automobile" in r.text else (0, 1)))
    turns = {f"session-{i:04d}": [[6, 6 + len(texts[i])]] for i in targets}
    answer = dict(abstention=False, question_type="authored", answer_source_ids=list(turns))
    return {k: {"synthetic": v} for k, v in dict(
        traces=json.loads(json.dumps(trace)), records=record, queries=query,
        gold=answer, labels=(turns, 0), clusters=["hidden-cluster"]).items()}


def test_added_and_displaced_are_separate_from_actual_evidence():
    fixed = scoring.score_cases(**fixture())
    metrics = fixed["metrics"]
    assert fixed["cases"] == fixed["labelled_turns"] == 1
    assert metrics["bm25"]["candidate_full_turns"] == metrics["rerank"]["candidate_full_turns"] == 0
    assert metrics["dense"]["candidate_all_full_cases"] == 1
    assert metrics["fusion"]["all_full_cases"] == metrics["fusion"]["session_recall"] == 1
    assert metrics["fusion"]["added_windows"] == metrics["fusion"]["displaced_windows"] == 1
    vs = metrics["fusion"]["vs_bm25"]
    assert vs["fixed_cases"] == vs["improved"] == 1
    assert vs["95pct_paired_rate_difference"]["case_macro"] == [1.0, 1.0]
    lost = scoring.score_cases(**fixture(targets=(10,)))["metrics"]["fusion"]["vs_bm25"]
    assert lost["broken_cases"] == lost["regressed"] == 1
    for private in ("session-", "synthetic", "automobile", "hidden-cluster", "candidate_ids", "ranking"):
        assert private not in json.dumps(fixed)


def test_score_requires_whole_turn_even_when_session_is_present():
    report = scoring.score_cases(**fixture(["automobile car " * 750]))
    metrics = report["metrics"]["dense"]
    assert metrics["candidate_full_turns"] == metrics["session_recall"] == 1
    assert metrics["all_full_cases"] == metrics["case_macro"] == 0
    assert report["per_case"][0]["scores"]["dense"]["tokens"] <= 2048


def test_bm25_capped_pool_and_legacy_full_depth_can_differ():
    data = fixture(["car " * 450] * 60 + ["car"], targets=(60,))
    report = scoring.score_cases(**data)
    assert report["bm25_unlimited_delivery_differences"] == 1
    assert report["metrics"]["bm25"]["candidate_full_turns"] == 0


def test_pool_identity_replay_budget_and_digest_must_match():
    original = fixture()
    for mutate in (
        lambda t: t.update(pair_sha256="a"*64),
        lambda t: t.update(candidate_limit=61),
        lambda t: t["arms"]["bm25"]["candidate_ids"].reverse(),
        lambda t: t["arms"]["dense"]["candidate_ids"].append("foreign"),
        lambda t: t["arms"]["rerank"]["candidate_ids"].pop(),
        lambda t: t["arms"]["fusion"]["candidate_ids"].pop(),
        lambda t: t["arms"]["fusion"]["candidate_ids"].append("session-0000-part-0000"),
        lambda t: t["arms"]["dense"].update(reader_sha256="0"*64),
        lambda t: t["arms"]["dense"].update(estimated_content_tokens=0),
        lambda t: t["arms"]["dense"]["window_spans"]["session-0000-part-0000"][0].__setitem__(0, False),
        lambda t: t["arms"]["dense"].update(added_windows=[]),
    ):
        data = deepcopy(original)
        mutate(data["traces"]["synthetic"])
        with pytest.raises(ValueError):
            scoring.score_cases(**data)


def test_incomplete_or_abstention_only_cohort_rejected():
    data = fixture()
    with pytest.raises(ValueError, match="incomplete"):
        scoring.score_cases(**dict(data, clusters={}))
    data["gold"]["synthetic"]["abstention"] = True
    with pytest.raises(ValueError, match="no scoreable"):
        scoring.score_cases(**data)
