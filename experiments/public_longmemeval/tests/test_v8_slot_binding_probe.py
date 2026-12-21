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


def test_joint_witness_uses_complementary_sources_and_keeps_update():
    from test_v8_minimum_evidence import fixture
    from agent_memory.retrieval.minimum_evidence import EvidencePacket, minimum_evidence
    from agent_memory.retrieval.premise_discovery import _update_interval
    from experiments.public_longmemeval import v8_slot_binding_probe as probe
    from agent_memory.retrieval.analyzer import query_content_anchors
    from agent_memory.retrieval.coverage_plan import _term_key
    q = "Compare Atlas opening and Beacon closing?"
    bundle = fixture("Atlas opening Monday.", "Beacon closing Friday.",
                     "Atlas opening changed to Tuesday.")
    terms = {_term_key(t) for t in query_content_anchors(q)}
    ids = [m.id for m in bundle.relevant_memories if _update_interval(m, terms)]
    d = {"branch": "mandatory_update", "update_ids": ids}
    needs, updates = probe.joint_witness_plan(q, bundle, d, EvidencePacket("over_budget"),
                                             len, budget=2000)
    assert needs and updates and d["joint_feasible"] > 0
    result = minimum_evidence(bundle, q, needs, count_input=len, input_budget=2000, item_limit=8)
    assert result.status == "covered"
    assert {r.source_id for r in result.citations} == {"0", "1", "2"}
    probe.require_primary_and_updates(result, needs, updates)
    # Strictly identical quality must not replace the baseline.
    d2 = {"branch": "mandatory_update", "update_ids": ids}
    assert probe.joint_witness_plan(q, bundle, d2, result, len, budget=2000) == (None, ())


def test_joint_witness_preserves_failed_update_and_dependent_group():
    from test_v8_minimum_evidence import fixture
    from agent_memory.retrieval.minimum_evidence import EvidencePacket
    from experiments.public_longmemeval import v8_slot_binding_probe as probe
    q = "Atlas opening?"
    bundle = fixture("Atlas opening Monday.", "Atlas opening changed to Tuesday.")
    d = {"branch": "mandatory_update", "update_ids": ["1"]}
    assert probe.joint_witness_plan(q, bundle, d, EvidencePacket("over_budget"),
                                    len, budget=1) == (None, ())
    d = {"branch": "dependent_all", "update_ids": []}
    assert probe.joint_witness_plan(q, bundle, d, EvidencePacket("over_budget"),
                                    len, budget=2000) == (None, ())


def test_monotone_joint_retains_original_even_when_ranking_would_replace():
    from test_v8_minimum_evidence import fixture
    from agent_memory.retrieval.minimum_evidence import minimum_evidence
    from agent_memory.retrieval.evidence import SourceEvidence
    from experiments.public_longmemeval import v8_slot_binding_probe as probe
    q = "Compare Atlas opening and Beacon closing?"
    bundle = fixture("Atlas opening Monday.", "Beacon closing Friday.")
    row = bundle.relevant_memories[0]
    ref = SourceEvidence.from_quote(row.id, row.text)
    base = minimum_evidence(bundle, q, (((ref,),),), count_input=len,
                            input_budget=2000, item_limit=8)
    d = {"branch": "ordinary_fill", "update_ids": []}
    needs, updates = probe.joint_witness_plan(q, bundle, d, base, len,
                                             budget=2000, preserve_baseline=True)
    assert needs and not updates and d["joint_trials"] == 1
    trial = minimum_evidence(bundle, q, needs, count_input=len, input_budget=2000, item_limit=8)
    assert len(trial.citations) == 2
    assert probe.preserves_spans(probe.coordinates(base.citations),
                                probe.coordinates(trial.citations))
    d = {"branch": "ordinary_fill", "update_ids": []}
    assert probe.joint_witness_plan(q, bundle, d, base, len, budget=base.input_tokens,
                                    preserve_baseline=True) == (None, ())


def test_monotone_span_check_rejects_split_gaps_and_other_sources():
    from experiments.public_longmemeval.v8_slot_binding_probe import preserves_spans
    assert preserves_spans([["a", 1, 3]], [["a", 0, 4], ["b", 1, 3]])
    assert not preserves_spans([["a", 1, 3]], [["a", 1, 2], ["b", 1, 3]])
    assert not preserves_spans([["a", 1, 4]], [["a", 1, 2], ["a", 3, 4]])


def test_rescue_is_single_anchor_only_and_skips_nonempty_baseline():
    from test_v8_minimum_evidence import fixture
    from agent_memory.retrieval.minimum_evidence import EvidencePacket, minimum_evidence
    from agent_memory.retrieval.premise_discovery import _update_interval
    from agent_memory.retrieval.analyzer import query_content_anchors
    from agent_memory.retrieval.coverage_plan import _term_key
    from experiments.public_longmemeval import v8_slot_binding_probe as probe
    q = "Atlas opening?"
    bundle = fixture("Atlas opening Monday.", "Atlas opening changed to Tuesday.",
                     "Atlas opening hours are listed.")
    terms = {_term_key(t) for t in query_content_anchors(q)}
    ids = [m.id for m in bundle.relevant_memories if _update_interval(m, terms)]
    d = {"branch": "mandatory_update", "update_ids": ids}
    needs, updates = probe.joint_witness_plan(q, bundle, d, EvidencePacket("over_budget"),
                                              len, budget=2000, preserve_baseline=True, rescue_only=True)
    assert needs and updates and 0 < d["joint_trials"] <= len(bundle.relevant_memories)
    result = minimum_evidence(bundle, q, needs, count_input=len, input_budget=2000, item_limit=8)
    probe.require_primary_and_updates(result, needs, updates)
    assert probe.joint_witness_plan(q, bundle, d, result, len, budget=2000,
                                     preserve_baseline=True, rescue_only=True) == (None, ())
    assert d["joint_trials"] == 0
    d = {"branch": "ordinary_fill", "update_ids": ids}
    assert probe.joint_witness_plan(q, bundle, d, EvidencePacket("over_budget"), len, budget=2000,
                                     preserve_baseline=True, rescue_only=True) == (None, ())
    assert d["joint_trials"] == 0
