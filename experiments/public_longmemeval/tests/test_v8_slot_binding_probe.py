from experiments.public_longmemeval.v8_slot_binding_probe import relation, slot, _QUESTION


def test_same_slot_remains_mandatory():
    assert relation("What is my shoe size?", "user: My shoe size is 8.",
                    "user: My shoe size changed from 8 to 9.") == "same_slot"


def test_explicit_different_surface_field():
    assert relation("What is my shoe size?", "user: My shoe size is 8.",
                    "user: My shoe color changed from red to blue.") == "different_surface_field"


def test_ambiguous_alias_and_related_property_are_unresolved():
    for text in ("user: Alice's shoe size changed from 8 to 9.",
                 "user: My boot size changed from 8 to 9.",
                 "user: My shoe size changed from 8 to 9 if running.",
                 "user: Correction: it is 9.",
                 "user: My shoe color changed from red to blue. My shoe size is 9.",
                 "assistant: My shoe color changed from red to blue."):
        assert relation("What is my shoe size?", "user: My shoe size is 8.", text) == "unresolved"


def test_history_and_primary_mismatch_are_unresolved():
    assert slot("What was my shoe size?", _QUESTION) is None
    assert relation("What is my shoe size?", "user: My boot size is 8.",
                    "user: My shoe color changed from red to blue.") == "unresolved"


def test_counterfactual_metrics_never_credit_abstention_as_complete(monkeypatch):
    from experiments.public_longmemeval import v8_slot_binding_probe as probe
    monkeypatch.setattr(probe, "measure", lambda pool, arm, gold: {
        "full_turns": int(bool(arm.get("spans")) and bool(gold)),
        "all_full": True,
    })
    base = {"guarded": ["a", "b"], "spans": []}
    alt = {"loo_feasible": 1, "loo_skipped_primary_update": False, "loo_trials": [
        {"omitted": "b", "spans": [["a", 0, 3]], "tokens": 7, "status": "covered"}]}
    assert probe.counterfactual_metrics({}, base, alt, {})["all_gold_full_cases"] == 0
    score = probe.counterfactual_metrics({}, base, alt, {"a": [(0, 3)]})
    assert score["all_gold_full_without_gold_omission_cases"] == 1
    assert score["full_turn_gain_cases"] == 1


def test_counterfactual_rejects_reintroduced_omitted_source():
    import pytest
    from experiments.public_longmemeval import v8_slot_binding_probe as probe
    base = {"guarded": ["a"], "packed": ["a"], "spans": [], "tokens": 0}
    alt = {"loo_feasible": 1, "loo_skipped_primary_update": False, "loo_trials": [
        {"omitted": "a", "spans": [["a", 0, 3]], "tokens": 7, "status": "covered"}]}
    pool = {"ranking": [["a", 3]], "eligible": ["a"]}
    with pytest.raises(ValueError, match="invalid counterfactual"):
        probe.counterfactual_metrics(pool, base, alt, {})


def test_canonical_family_counts_all_variants_and_shared_prompt():
    from experiments.public_longmemeval.v8_slot_binding_probe import canonical_gold_family
    # Character count is a deterministic stand-in only; real evaluation uses the tokenizer.
    texts = {"a": "user: apple", "b": "assistant: orange"}
    gold = {"a": (6, 11), "b": (11, 17)}
    ans = canonical_gold_family("q", texts, gold, ["a", "b"], len, budget=200)
    assert ans["family_plans"] == 8
    assert ans["family_max_turns"] == 2
    exact = ans["family_min_all_tokens"]
    assert canonical_gold_family("q", texts, gold, ["a", "b"], len, budget=exact-1)["family_max_turns"] == 1
    assert canonical_gold_family("q", texts, gold, ["a", "b"], len, budget=exact)["family_max_turns"] == 2


def test_canonical_family_missing_source_never_counts_as_complete():
    from experiments.public_longmemeval.v8_slot_binding_probe import canonical_gold_family
    ans = canonical_gold_family("q", {"a":"user: apple"}, {"a":(6,11), "b":(0,2)}, ["a"], len, budget=1000)
    assert ans["family_max_turns"] == 1
    assert ans["family_min_all_tokens"] is None
