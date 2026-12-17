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
