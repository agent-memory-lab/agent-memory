"""Counterfactual feasibility does not authorize semantic substitution."""
import json

from test_v8_minimum_evidence import fixture
from experiments.public_longmemeval.v8_mandatory_plan_audit import compare, fixed_plans


def size(prompt):
    return sum(len(e["text"]) for e in json.loads(prompt)["evidence"])


def test_fixed_primary_plan_feasibility_is_monotone():
    question = "When does Atlas open?"
    bulky = "Atlas " + "archived " * 15 + "opens Monday."
    concise = "Atlas opens Monday."
    change = "Atlas moved to Friday."
    update = "The archive is tidy. " + change + " Notes." * 45
    bundle = fixture(bulky, concise, update)
    low = len(concise) + len(change)
    high = len(bulky)
    assert low < high
    result = compare(question, bundle, size, budgets=(low, high), item_limit=3)
    small, large = (result["budgets"][str(x)] for x in (low, high))
    assert small["status"] == "partial"
    assert large["status"] == "over_budget"
    assert large["primary"] == "0"
    assert "1" in small["feasible_distinct_primary"]
    assert set(small["feasible_distinct_primary"]) <= set(large["feasible_distinct_primary"])
    assert result["updates"] == ["2"]
    assert any(p["primary_is_update"] for p in result["plans"])


def test_every_fixed_plan_preserves_update_and_no_dependent_all_relaxation():
    base = "Atlas opens Monday."
    change = "Atlas moved to Friday. Except during holidays."
    text = "The archive is tidy. " + change + " A copy was filed."
    result = fixed_plans("When does Atlas open?", fixture(base, text), size, 2)
    assert result["updates"] == ["1"]
    start = text.index(change)
    for plan in result["plans"]:
        assert plan["status"] == "covered"
        assert any(key == "1" and lo <= start and hi >= start + len(change)
                   for key, lo, hi in plan["spans"])
    assert fixed_plans("When does Atlas open?", fixture(base, "Correction: Friday."),
                       size, 2) == {"dependent": True, "updates": [], "plans": []}


def test_split_update_audit_keeps_markers_and_primary_without_claiming_equivalence():
    question = "When does Atlas open?"
    base = "Atlas opens Monday."
    first = "Atlas moved to Friday."
    last = "Atlas cancelled Friday."
    update = first + " The archive is tidy." * 20 + " " + last
    result = fixed_plans(question, fixture(base, update), size, 3)
    plan = next(p for p in result["plans"] if p["primary"] == "0")
    split = plan["split_update_plan"]
    assert split["status"] == "covered"
    assert split["tokens"] < plan["tokens"]
    assert split["removed_chars"] > 0
    assert ["0", 0, len(base)] in split["spans"]
    for phrase in (first, last):
        start = update.index(phrase)
        assert any(k == "1" and lo <= start and hi >= start + len(phrase)
                   for k, lo, hi in split["spans"])
    assert next(p for p in result["plans"] if p["primary"] == "1")["split_update_plan"] is None


def test_split_update_audit_respects_span_limit():
    result = fixed_plans("When does Atlas open?", fixture(
        "Atlas opens Monday.",
        "Atlas moved to Friday." + " The archive is tidy." * 20 + " Atlas cancelled Friday."),
        size, 2)
    split = next(p for p in result["plans"] if p["primary"] == "0")["split_update_plan"]
    assert split["status"] == "over_budget"
    assert split["spans"] == []


def test_whole_turn_oracle_separates_missing_selection_and_budget():
    from experiments.public_longmemeval.v8_turn_budget_oracle import classify, costs

    texts = ("Atlas opens Monday.", "Atlas moved to Friday.", "Other note.")
    row = costs("When does Atlas open?", fixture(*texts), size)
    assert len(row["costs"]) == 7
    gold = {"0": (0, len(texts[0])), "1": (0, len(texts[1]))}
    assert classify(row, gold)["all_gold_whole_turn_min_tokens"] == len(texts[0]) + len(texts[1])
    row["selected"] = [["0", 0, len(texts[0])]]
    row["input"] = len(texts[0])
    assert classify(row, gold)["category"] == "whole_turn_feasible_not_selected"
    assert classify(row, {"missing": (0, 1)})["category"] == "candidate_missing"
    row["costs"] = [300] * 7
    assert classify(row, gold)["category"] == "whole_turn_infeasible"
    assert classify(row, {})["category"] == "unscored"


def test_whole_turn_oracle_does_not_assume_monotone_token_cost():
    from experiments.public_longmemeval.v8_turn_budget_oracle import classify

    row = dict(pool=[["a", 10], ["b", 10]], costs=[300, 300, 250],
               selected=[], input=0)
    result = classify(row, {"a": (0, 10)})
    assert result["category"] == "whole_turn_feasible_not_selected"
    assert result["all_gold_whole_turn_min_tokens"] == 250


def test_mandatory_joint_keeps_primary_and_update_and_measures_gold_after_freeze(monkeypatch):
    from experiments.public_longmemeval import v8_turn_budget_oracle as oracle
    from agent_memory.retrieval.premise_discovery import ranked_evidence
    monkeypatch.setattr(oracle, "BUDGET", 100)
    question = "When does Atlas open?"
    base = "Atlas opens Monday."
    update = "The archive is tidy. " * 10 + "Atlas moved to Friday."
    bundle = fixture(base, update, "Atlas open date Friday.")
    diagnostic = {}
    baseline = ranked_evidence(question, bundle, count_input=size,
                              input_budget=100, item_limit=3, diagnostics=diagnostic)
    assert diagnostic["branch"] == "mandatory_update"
    row = oracle.costs(question, bundle, size)
    joint = row["mandatory_joint"]
    assert len(joint["costs"]) == 8
    assert joint["primary"] == "0"
    assert {r[0] for r in joint["required"]} == {"0", "1"}
    gold = {"0": (0, len(base)), "2": (0, len("Atlas open date Friday."))}
    result = oracle.score_mandatory_joint(row, gold)
    assert result["constrained_feasible"]
    for key, a, b in joint["required"]:
        assert any(k == key and i <= a and j >= b for k, i, j in joint["selected"])


def test_constrained_oracle_can_distinguish_optimistic_feasibility():
    from experiments.public_longmemeval.v8_turn_budget_oracle import score_mandatory_joint
    row = dict(pool=[["a", 10], ["b", 10]], selected=[], input=0,
               mandatory_joint=dict(primary="a", required=[["a", 0, 10]],
                                    costs=[200, 200, 300, 300], selected=[], input=0,
                                    base_anchors=0, selected_anchors=0, selected_mask=None))
    assert not score_mandatory_joint(row, {"b": (0, 10)})["constrained_feasible"]
    row["mandatory_joint"]["costs"][2] = 250
    assert score_mandatory_joint(row, {"b": (0, 10)})["constrained_feasible"]


def test_omission_feasibility_never_counts_omitted_gold_or_empty_packets():
    from copy import deepcopy
    import pytest
    from experiments.public_longmemeval.v8_turn_budget_oracle import omission_feasibility

    row = dict(pool=[["p", 10], ["u", 10], ["g", 10]],
               mandatory_joint=dict(primary="p", required=[["p", 0, 10], ["u", 0, 10]],
                                    omissions=[
                                        dict(source="p", kind="primary",
                                             costs=[100, None, 100, None, 230, None, 230, None]),
                                        dict(source="u", kind="update",
                                             costs=[100, 100, None, None, 300, 300, None, None]),
                                    ]))
    assert omission_feasibility(row, {"g": (0, 10)}) == dict(
        any=True, primary=True, primary_update=False, update=False)
    assert not omission_feasibility(row, {"p": (0, 10), "g": (0, 10)})["any"]
    assert not omission_feasibility(row, {"missing": (0, 10)})["any"]
    bad = deepcopy(row)
    bad["mandatory_joint"]["omissions"][0]["costs"][1] = 10
    with pytest.raises(ValueError):
        omission_feasibility(bad, {"g": (0, 10)})


def test_omission_counterfactual_preserves_all_other_required_intervals(monkeypatch):
    from experiments.public_longmemeval import v8_turn_budget_oracle as oracle

    monkeypatch.setattr(oracle, "BUDGET", 100)
    question = "When does Atlas open?"
    base = "Atlas opens Monday."
    update = "The archive is tidy. " * 10 + "Atlas moved to Friday."
    row = oracle.costs(question, fixture(base, update, "Atlas open date Friday."), size)
    joint = row["mandatory_joint"]
    entries = {x["source"]: x for x in joint["omissions"]}
    assert set(entries) == {k for k, _, _ in joint["required"]}
    for key, entry in entries.items():
        bit = 1 << [k for k, _ in row["pool"]].index(key)
        remaining_chars = sum(b-a for k, a, b in joint["required"] if k != key)
        assert entry["costs"][0] == remaining_chars
        assert all(cost is None for mask, cost in enumerate(entry["costs"]) if mask & bit)
    assert oracle.omission_feasibility(row, {"2": (0, len("Atlas open date Friday."))})["any"]
