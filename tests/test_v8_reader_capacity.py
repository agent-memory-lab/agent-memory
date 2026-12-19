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


def test_native_repack_uses_target_render_and_bound_source_coordinates(tmp_path):
    import asyncio
    from experiments.public_longmemeval.v8_reader_capacity import (
        repack_native, native_text, check_native_plan,
    )
    from experiments.public_longmemeval.v8_reader_delivery import ranked, turns
    question = "When does Atlas open?"
    qdate = "2025-01-03T12:00:00+00:00"
    record = dict(case_id="case-native", sessions=[
        dict(source_id="session-0000", occurred_at="2025-01-01T10:00:00+00:00",
             turns=[dict(role="user", content="Atlas opens Monday.")]),
        dict(source_id="session-0001", occurred_at="2025-01-02T11:00:00+00:00",
             turns=[dict(role="user", content="Atlas hours and dates. " + "Other details. " * 40)]),
    ])
    pool = [r.source_id for r in ranked(question, record)]
    row = dict(case_id="case-native", pool=pool)

    def encode(text):
        return None, len(text)  # Deliberately charge date metadata and templates.

    plans = asyncio.run(repack_native(tmp_path / "case.db", row, question, qdate, record, encode))
    sources = turns(record)
    for name, plan in plans.items():
        assert plan["spans"] and 0 < plan["tokens"] <= 256
        date = qdate if name != "compact_native" else None
        assert plan["tokens"] == encode(native_text(question, plan["spans"], sources,
                                                     question_date=date,
                                                     indexed_dates=name == "indexed_native"))[1]
    assert plans["dated_native"]["tokens"] > plans["compact_native"]["tokens"]
    plan = plans["compact_native"]
    with pytest.raises(ValueError):
        check_native_plan({**plan, "tokens": 257}, sources, pool)
    with pytest.raises(ValueError):
        check_native_plan({**plan, "spans": [[pool[0], 0, 99999]]}, sources, pool)
    with pytest.raises(ValueError):
        check_native_plan({**plan, "spans": plan["spans"] * 2}, sources, pool)


def test_indexed_dates_preserve_exact_values_and_nonadjacent_source_order():
    qdate = "2025-01-03T12:00:00+00:00"
    # Same instant as the first, different local date and UTC offset.
    a = "2025-01-01T00:10:01.123456+00:00"
    b = "2024-12-31T19:10:01.123456-05:00"
    pieces = ("user: original", "assistant: update", "user: exception")
    result = compact_prompt("When?", pieces, question_date=qdate,
                            session_dates=(a, b, a), indexed_dates=True)
    assert result.count(a) == result.count(b) == 1
    assert f"T1={a}; T2={b}" in result
    assert "[T1] user: original\n\n[T2] assistant: update\n\n[T1] user: exception" in result
    assert result.endswith(f"Question: As of {qdate}: When?")
    empty = compact_prompt("When?", (), question_date=qdate, session_dates=())
    assert compact_prompt("When?", (), question_date=qdate, session_dates=(),
                          indexed_dates=True) == empty
    with pytest.raises(ValueError):
        compact_prompt("When?", pieces, indexed_dates=True)


def test_indexed_dates_charge_table_and_never_dispatch_over_budget():
    qdate = "2025-01-03T12:00:00+00:00"
    dates = ("2025-01-01T10:00:00+00:00",) * 6
    pieces = ("user: x",) * 6
    old = compact_prompt("When?", pieces, question_date=qdate, session_dates=dates)
    new = compact_prompt("When?", pieces, question_date=qdate, session_dates=dates,
                         indexed_dates=True)
    assert len(new) < len(old)  # Character-count fixture, not real token evidence.
    blocked = observe(old, lambda s: (s, len(s)), lambda _: pytest.fail("dispatched"))
    assert blocked["status"] == "over_budget"
    rec = observe(new, lambda s: (s, len(s)), lambda _: ("ABSTAIN", 1))
    assert rec["calls"] == 1 and rec["input"] == len(new) <= 256


def test_explicit_abstain_is_distinct_from_no_plan_in_paired_audit():
    explicit = observe("q", lambda _: (None, 12), lambda _: ("ABSTAIN", 1))
    blocked = no_plan()
    pair = compare_variants(blocked, explicit, None, False)
    assert pair["old_answerable_explicit_abstain"] == 0
    assert pair["new_answerable_explicit_abstain"] == 1
    assert compare_variants(blocked, explicit, None, True)["new_answerable_explicit_abstain"] == 0


def test_literal_witness_is_bound_to_sent_pieces_not_question_or_template():
    from experiments.public_longmemeval.v8_reader_capacity import check_literal_witnesses
    rec = observe("Question: Monday?", lambda _: (None, 12), lambda _: ("Monday", 2),
                  pieces=("user: Sunday",))
    assert rec["literal_chars"] == 6 and not check_literal_witnesses(rec, ("user: Sunday",))
    assert not rec["literal_witnesses"]
    with pytest.raises(ValueError, match="witness drift"):
        check_literal_witnesses({**rec, "literal_witnesses": [[0, 0, 6]]}, ("user: Sunday",))


def test_literal_witness_normalization_boundaries_and_replay():
    from experiments.public_longmemeval.v8_reader_capacity import check_literal_witnesses
    pieces = ("user: New   YORK.", "assistant: Newark", "user: yorkshire")
    rec = observe("q", lambda _: (None, 12), lambda _: ("new york", 2), pieces=pieces)
    assert rec["literal_witnesses"] == [[0, 6, 14]]
    assert check_literal_witnesses(rec, pieces)
    with pytest.raises(ValueError, match="witness drift"):
        check_literal_witnesses(rec, tuple(reversed(pieces)))
    short = observe("q", lambda _: (None, 12), lambda _: ("York", 1),
                    pieces=("Yorkshire", "NewYork", "New York"))
    assert short["literal_witnesses"] == [[2, 4, 8]]


def test_literal_witness_does_not_join_unrelated_pieces_or_claim_entailment():
    from experiments.public_longmemeval.v8_reader_capacity import check_literal_witnesses
    rec = observe("q", lambda _: (None, 12), lambda _: ("Monday Friday", 2),
                  pieces=("Monday", "Friday"))
    assert not check_literal_witnesses(rec, ("Monday", "Friday"))
    # A mention can be negated or outdated; this gate must never be treated as proof.
    rec = observe("q", lambda _: (None, 12), lambda _: ("Monday", 2),
                  pieces=("Not Monday; changed to Friday.",))
    assert rec["status"] == "hypothesis" and check_literal_witnesses(rec, ("Not Monday; changed to Friday.",))


def test_literal_witness_missing_and_tampered_receipts():
    from experiments.public_longmemeval.v8_reader_capacity import check_literal_witnesses
    rec = observe("q", lambda _: (None, 12), lambda _: ("ABSTAIN", 2),
                  pieces=("Monday",))
    assert not check_literal_witnesses(rec, ("Monday",))
    check_receipt(rec)
    with pytest.raises(ValueError):
        check_receipt({**rec, "literal_chars": 1})
    with pytest.raises(ValueError):
        check_receipt({**rec, "witness_ms": float("nan")})
    with pytest.raises(ValueError):
        check_literal_witnesses({**rec, "literal_witnesses": [[0, 0, 6]]}, ("Monday",))


def test_private_capture_is_in_process_only_and_not_dispatched_over_budget():
    private = []
    answer = "Exact Answer, including punctuation."
    rec = observe("q", lambda _: (None, 256), lambda _: (answer, 8), capture=private)
    assert private == [answer]
    assert answer not in str(rec) and rec["status"] == "hypothesis"
    blocked = observe("q", lambda _: (None, 257), lambda _: pytest.fail("dispatched"),
                      capture=private)
    assert blocked["calls"] == 0 and private == [answer]


def _private_fixture():
    from experiments.public_longmemeval import v8_reader_capacity as cap
    import json
    cases = tuple(sorted(json.loads((cap.PROTOCOL_DIR / "development.case-ids.json").read_bytes())))
    rows = []
    for cid in cases:
        rows.append(dict(case_id=cid, arms={name: no_plan() for name in cap.ARMS}))
    # Exercise both dispatched states and explicit empty output.
    rows[0]["arms"]["compact_native"] = observe("q", lambda _: (None, 12),
                                                 lambda _: ("Monday.", 2))
    rows[1]["arms"]["dated_native"] = observe("q", lambda _: (None, 12),
                                               lambda _: ("ABSTAIN", 2))
    rows[2]["arms"]["indexed_native"] = observe("q", lambda _: (None, 12),
                                                 lambda _: ("", 1))
    private = ((cases[0], "compact_native", "Monday."),
               (cases[1], "dated_native", "ABSTAIN"),
               (cases[2], "indexed_native", ""))
    trace = dict(schema=cap.SCHEMA, dataset=cap.DATASET_SHA256, reader=cap.REVISION,
                 input_cap=cap.INPUT, output_cap=cap.OUTPUT, rows=rows,
                 private_prediction_sha256=cap.private_prediction_digest(private))
    return trace, private, cases


def test_private_predictions_freeze_exact_text_and_all_dispatches():
    from experiments.public_longmemeval import v8_reader_capacity as cap
    trace, private, cases = _private_fixture()
    digest = cap.private_prediction_digest(private)
    result = cap.validate_private_predictions(trace, private, digest, cases)
    assert len(result) == 3
    assert result[cases[0], "compact_native"] == "Monday."
    changed = ((cases[0], "compact_native", "monday."), *private[1:])
    with pytest.raises(ValueError, match="digest mismatch"):
        cap.validate_private_predictions(trace, changed, digest, cases)


def test_private_predictions_reject_recommitted_normalization_equivalent_tampering():
    from experiments.public_longmemeval import v8_reader_capacity as cap
    trace, private, cases = _private_fixture()
    # Case changes have the same literal digest but a different exact digest.
    changed = ((cases[0], "compact_native", "monday."), *private[1:])
    assert cap.literal_digest(changed[0][2]) == cap.literal_digest(private[0][2])
    with pytest.raises(ValueError, match="trace commitment mismatch"):
        cap.validate_private_predictions(
            trace, changed, cap.private_prediction_digest(changed), cases)
    legacy = {k: v for k, v in trace.items() if k != "private_prediction_sha256"}
    with pytest.raises(ValueError, match="trace commitment mismatch"):
        cap.validate_private_predictions(
            legacy, private, cap.private_prediction_digest(private), cases)


def test_private_predictions_reject_missing_duplicate_extra_and_mismatched_receipts():
    from experiments.public_longmemeval import v8_reader_capacity as cap
    trace, private, cases = _private_fixture()
    variants = [private[:-1], (*private, private[0]),
                (*private, (cases[3], "compact_native", "extra")),
                ((cases[0], "compact_native", "Friday"), *private[1:])]
    for variant in variants:
        digest = cap.private_prediction_digest(variant)
        # Exercise the structural checks even when a malformed trace and its
        # private capture have matching commitments.
        committed = {**trace, "private_prediction_sha256": digest}
        with pytest.raises(ValueError):
            cap.validate_private_predictions(committed, variant, digest, cases)
    with pytest.raises(ValueError, match="cohort"):
        cap.validate_private_predictions(trace, private,
                                         cap.private_prediction_digest(private), cases[::-1])


def _semantic_fixture():
    import hashlib
    from experiments.public_longmemeval import v8_reader_capacity as cap
    trace, private, cases = _private_fixture()
    pred_sha = cap.private_prediction_digest(private)
    captured = cap.validate_private_predictions(trace, private, pred_sha, cases)
    obs_sha, judge_sha = "a" * 64, "b" * 64
    literal = dict(observation_sha=obs_sha, cases=[
        dict(case_id=cid, category="single-session-user", is_abstention=i == 1)
        for i, cid in enumerate(cases)])
    batch = dict(schema="v8-semantic-receipts/1", prediction_sha=pred_sha,
                 observation_sha=obs_sha, judge_config_sha=judge_sha, receipts=[
        dict(case_id=cid, arm=arm, answer_sha256=hashlib.sha256(answer.encode()).hexdigest(),
             decision="correct", calls=1, input=20, output=2, ms=1.0, cost_microusd=None)
        for cid, arm, answer in private if answer])
    kwargs = dict(prediction_sha=pred_sha, observation_sha=obs_sha, judge_config_sha=judge_sha)
    return cap, trace, literal, captured, batch, kwargs


def test_semantic_receipts_keep_full_denominator_and_failures():
    cap, trace, literal, captured, batch, kwargs = _semantic_fixture()
    report = cap.aggregate_semantic_receipts(trace, literal, captured, batch, **kwargs)
    compact = report["totals"]["compact_native"]
    assert compact["cases"] == 50 and compact["correct"] == 1
    assert compact["accuracy"] == 1 / 50
    assert compact["reader_tokens_per_correct_answerable"] == 14
    assert compact["judge_cost_microusd"] is None
    dated = report["totals"]["dated_native"]
    assert dated["correct_abstention"] == 1
    assert dated["reader_tokens_per_correct_answerable"] is None
    assert report["totals"]["indexed_native"]["unscored_execution_failure"] == 50
    assert "Monday." not in str(report)
    assert report["citation_entailment"] is None


def test_semantic_receipts_reject_missing_duplicate_or_wrong_answer():
    cap, trace, literal, captured, batch, kwargs = _semantic_fixture()
    rows = batch["receipts"]
    for bad in (rows[:-1], rows + rows[:1],
                [{**rows[0], "answer_sha256": "0" * 64}, rows[1]],
                [{**rows[0], "decision": "error"}, rows[1]],
                [{**rows[0], "ms": float("nan")}, rows[1]]):
        with pytest.raises(ValueError):
            cap.aggregate_semantic_receipts(trace, literal, captured,
                                            {**batch, "receipts": bad}, **kwargs)


def test_semantic_receipts_bind_trace_prediction_and_judge_config():
    cap, trace, literal, captured, batch, kwargs = _semantic_fixture()
    with pytest.raises(ValueError, match="trace commitment mismatch"):
        cap.aggregate_semantic_receipts(
            {**trace, "private_prediction_sha256": "0" * 64},
            literal, captured, batch, **kwargs)
    for field in ("observation_sha", "prediction_sha", "judge_config_sha"):
        with pytest.raises(ValueError):
            cap.aggregate_semantic_receipts(trace, literal, captured,
                                            {**batch, field: "0" * 64}, **kwargs)


def test_bm25_capacity_native_is_independent_and_uses_same_compact_budget(tmp_path):
    import asyncio
    from experiments.public_longmemeval.v8_reader_capacity import (
        bm25_capacity_pool, repack_native, native_date, native_text, COMPARISONS,
    )
    from experiments.public_longmemeval.v8_reader_delivery import ranked, turns
    question = "When does Atlas open?"
    qdate = "2025-01-03T12:00:00+00:00"
    record = dict(case_id="case-bm25", sessions=[
        dict(source_id="session-0000", occurred_at="2025-01-01T10:00:00+00:00",
             turns=[dict(role="user", content="Atlas opens Monday.")]),
        dict(source_id="session-0001", occurred_at="2025-01-02T11:00:00+00:00",
             turns=[dict(role="assistant", content="Atlas opens Friday.")]),
    ])
    lexical = [r.source_id for r in ranked(question, record, role_aware=False)]
    row = dict(case_id="case-bm25", bm25_native256=dict(ranking=lexical, pool=lexical))
    _, pool = bm25_capacity_pool(row, question, record)
    assert pool == set(lexical)
    encode = lambda text: (None, len(text))
    plans = asyncio.run(repack_native(tmp_path / "lexical.db", row, question, qdate,
                                      record, encode, role_aware=False))
    assert set(plans) == {"bm25_compact_native"}
    plan = plans["bm25_compact_native"]
    assert plan["spans"] and all(key in pool for key, _, _ in plan["spans"])
    assert native_date("bm25_compact_native", qdate) is None
    assert plan["tokens"] == encode(native_text(question, plan["spans"], turns(record)))[1]
    assert 0 < plan["tokens"] <= 256
    assert COMPARISONS["role_vs_bm25_compact"] == ("bm25_compact_native", "compact_native")
    for invalid in (dict(ranking=lexical[::-1], pool=lexical),
                    dict(ranking=lexical, pool=lexical + lexical[:1]),
                    dict(ranking=lexical, pool=lexical[:-1])):
        with pytest.raises(ValueError, match="BM25 capacity pool drift"):
            bm25_capacity_pool({**row, "bm25_native256": invalid}, question, record)


def test_labelled_turn_probe_preserves_source_order_role_and_text():
    from types import SimpleNamespace
    from experiments.public_longmemeval import v8_reader_capacity as cap
    sources = {
        "session-0001.t0000": SimpleNamespace(text="assistant: Friday."),
        "session-0000.t0001": SimpleNamespace(text="user: Not Monday."),
    }
    gold = {"session-0001.t0000": (11, 18), "session-0000.t0001": (6, 17)}
    seen = []
    def encode(text):
        seen.append(text)
        return None, 256
    rec = cap.labelled_turn_probe("When?", sources, gold, encode, lambda _: ("Friday.", 2))
    assert rec["input"] == 256 and rec["calls"] == 1
    assert seen == [cap.compact_prompt("When?", ["user: Not Monday.", "assistant: Friday."])]
    assert rec["literal"] == cap.literal_digest("Friday.")


def test_labelled_turn_probe_never_truncates_or_dispatches_over_budget():
    from types import SimpleNamespace
    from experiments.public_longmemeval import v8_reader_capacity as cap
    sources = {"session-0000.t0000": SimpleNamespace(text="user: Monday.")}
    gold = {"session-0000.t0000": (6, 13)}
    rec = cap.labelled_turn_probe("When?", sources, gold, lambda _: (None, 257),
                                  lambda _: pytest.fail("dispatched"))
    assert rec["status"] == "over_budget" and rec["calls"] == 0
    assert rec["planned_input"] == 257 and rec["input"] == 0


def test_labelled_turn_probe_rejects_partial_missing_or_empty_coordinates():
    from types import SimpleNamespace
    from experiments.public_longmemeval import v8_reader_capacity as cap
    sources = {"session-0000.t0000": SimpleNamespace(text="user: Monday.")}
    for gold in ({}, {"missing": (6, 13)}, {"session-0000.t0000": (7, 13)},
                 {"session-0000.t0000": (6, 12)}):
        with pytest.raises(ValueError):
            cap.labelled_turn_probe("When?", sources, gold, lambda _: pytest.fail("encoded"),
                                     lambda _: pytest.fail("dispatched"))


def test_lexical_anchor_preserves_prefix_and_bounds_pool():
    from experiments.public_longmemeval.v8_reader_capacity import lexical_anchor_candidates
    from experiments.public_longmemeval.public_retrieval import BlindSession
    rows = [BlindSession(str(i), "2025-01-01T00:00:00+00:00", "user: evidence")
            for i in range(12)]
    lexical, role = rows[:8], rows[4:12][::-1]
    anchored = lexical_anchor_candidates(lexical, role)
    assert [x.source_id for x in anchored] == ["0", "1", "2", "3", "11", "10", "9", "8"]
    assert lexical_anchor_candidates(lexical, lexical) == lexical
    assert lexical_anchor_candidates(lexical[:2], role[:2]) == lexical[:2] + role[:2]
    with pytest.raises(ValueError, match="duplicate anchor"):
        lexical_anchor_candidates(lexical + lexical[:1], role)


def test_anchored_native_reuses_reader_budget_and_rejects_frozen_rank_drift(tmp_path):
    import asyncio
    from experiments.public_longmemeval.v8_reader_capacity import (
        anchored_capacity_pool, native_date, native_text, repack_native, COMPARISONS,
    )
    from experiments.public_longmemeval.v8_reader_delivery import ranked, turns
    question = "What did you suggest about Atlas?"
    date = "2025-01-03T12:00:00+00:00"
    record = dict(case_id="case-anchor", sessions=[
        dict(source_id="session-0000", occurred_at="2025-01-01T10:00:00+00:00",
             turns=[dict(role="user", content="Atlas opens Monday."),
                    dict(role="assistant", content="Atlas opens Friday.")]),
    ])
    lexical = [r.source_id for r in ranked(question, record, role_aware=False)]
    role = [r.source_id for r in ranked(question, record)]
    row = dict(case_id="case-anchor", ranking=role, pool=role,
               bm25_native256=dict(ranking=lexical, pool=lexical))
    candidates, pool = anchored_capacity_pool(row, question, record)
    assert [r.source_id for r in candidates] == lexical
    encode = lambda text: (None, len(text))
    plans = asyncio.run(repack_native(tmp_path / "anchor.db", row, question, date,
                                      record, encode, anchored=True))
    assert set(plans) == {"anchored_compact_native"}
    plan = plans["anchored_compact_native"]
    assert plan["spans"] and all(k in pool for k, _, _ in plan["spans"])
    assert plan["tokens"] == encode(native_text(question, plan["spans"], turns(record)))[1]
    assert 0 < plan["tokens"] <= 256
    assert native_date("anchored_compact_native", date) is None
    assert COMPARISONS["anchored_vs_bm25"] == ("bm25_compact_native", "anchored_compact_native")
    with pytest.raises(ValueError, match="anchor role pool drift"):
        anchored_capacity_pool({**row, "ranking": role[::-1]}, question, record)


def test_anchor_delivery_audit_separates_retention_from_sent_full_turns():
    from experiments.public_longmemeval.public_retrieval import BlindSession
    from experiments.public_longmemeval.v8_reader_capacity import anchor_delivery_audit
    rows = [BlindSession(str(i), "2025-01-01T00:00:00+00:00", "user: evidence")
            for i in range(8)]
    n = len(rows[0].text)
    old = [("0", 0, n), ("1", 0, n), ("5", 0, n)]
    new = [("0", 1, n), ("2", 0, n), ("6", 0, n)]
    audit = anchor_delivery_audit(rows, {"0", "1", "2", "5", "6"}, old, new)
    assert audit == dict(prefix=4, eligible=3, ineligible=1,
                         bm25_sent=2, fused_sent=2, sent_shared=1,
                         sent_lost=1, sent_gained=1, bm25_full=2,
                         fused_full=1, full_lost=2, full_gained=1)
    blocked = anchor_delivery_audit(rows, {"0", "1", "2"}, old, [])
    assert blocked["fused_sent"] == 0 and blocked["sent_lost"] == 2


def test_labelled_recovery_is_separate_bounded_and_never_relaxes_blind_cap():
    from types import SimpleNamespace
    from experiments.public_longmemeval import v8_reader_capacity as cap
    sources = {"session-0000.t0000": SimpleNamespace(text="user: Monday.")}
    gold = {"session-0000.t0000": (6, 13)}
    calls = []
    def generate(ids):
        calls.append(ids)
        return "Monday.", 2
    for n in (257, 512):
        encode = lambda _: (n, n)
        assert cap.labelled_turn_probe("When?", sources, gold, encode, generate)["calls"] == 0
        assert cap.observe("blind", encode, generate)["calls"] == 0
        rec = cap.labelled_turn_probe("When?", sources, gold, encode, generate, recovery_only=True)
        assert rec["calls"] == 1 and rec["input"] == n
    rec = cap.labelled_turn_probe("When?", sources, gold, lambda _: (513, 513),
                                  generate, recovery_only=True)
    assert rec["status"] == "over_budget" and rec["calls"] == 0
    with pytest.raises(ValueError, match="previously over-budget"):
        cap.labelled_turn_probe("When?", sources, gold, lambda _: (256, 256),
                                generate, recovery_only=True)
    assert calls == [257, 512]

def test_local_semantic_judge_plan_blinds_treatment_and_preflights_all_budgets():
    cap, trace, literal, captured, _, _ = _semantic_fixture()
    ids = [r["case_id"] for r in trace["rows"]]
    questions = {cid: "Question?" for cid in ids}
    refs = {cid: "Reference" for cid in ids}
    limits = dict(max_calls=2, max_input_tokens=40, max_output_tokens=8,
                  max_input_per_request=20, max_output_per_request=4)
    plan = cap.plan_local_semantic_judge(
        trace, literal, captured, questions, refs, lambda _: 20, **limits)
    assert len(plan) == 2
    assert [row[3] for row in plan] == [20, 20]
    assert all(arm not in rendered and cid not in rendered
               for cid, arm, rendered, _ in plan)
    assert "Monday." in plan[0][2] and "Reference" in plan[0][2]
    for key, value in (("max_calls", 1), ("max_input_tokens", 39),
                       ("max_output_tokens", 7), ("max_input_per_request", 19),
                       ("max_calls", True)):
        with pytest.raises(ValueError):
            cap.plan_local_semantic_judge(
                trace, literal, captured, questions, refs, lambda _: 20,
                **{**limits, key: value})
    with pytest.raises(ValueError, match="cohort drift"):
        cap.plan_local_semantic_judge(
            trace, literal, captured, questions, {}, lambda _: 20, **limits)


def test_local_semantic_judge_dispatch_and_fail_closed(tmp_path, monkeypatch):
    import json
    cap, trace, literal, captured, _, kwargs = _semantic_fixture()
    ids = [r["case_id"] for r in trace["rows"]]
    data = tmp_path / "data.json"
    data.write_text(json.dumps([dict(question_id=cid, answer="Reference")
                                for cid in ids]), encoding="utf-8")
    monkeypatch.setattr(cap, "DATASET_SHA256", cap.sha(data))
    trace["dataset"] = cap.DATASET_SHA256
    observations = tmp_path / "observations.json"
    observations.write_text(json.dumps(trace), encoding="utf-8")
    obs_sha = cap.sha(observations)
    literal["observation_sha"] = obs_sha
    monkeypatch.setattr(cap, "score", lambda *a: literal)
    monkeypatch.setattr(cap, "frozen_inputs",
                        lambda *a: (None, {cid: dict(question="Question?") for cid in ids}, None))
    monkeypatch.setattr(cap, "stable", lambda cid: cid[5:])
    predictions = tuple((cid, arm, answer) for (cid, arm), answer in captured.items())
    calls = []

    def judge(prompt, limit):
        calls.append(limit)
        return "correct", 20, 2

    args = dict(predictions=predictions, prediction_sha=cap.private_prediction_digest(predictions),
                judge_config_sha=kwargs["judge_config_sha"], judge=judge, count_tokens=lambda _: 20,
                max_calls=2, max_input_tokens=40, max_output_tokens=8,
                max_input_per_request=20, max_output_per_request=4)

    def run(output, **overrides):
        return cap.judge_development_local(
            None, None, "frozen", observations, obs_sha, data, output, **{**args, **overrides})

    blocked = tmp_path / "blocked.json"
    with pytest.raises(ValueError, match="aggregate budget"):
        run(blocked, max_calls=1)
    assert not calls and not blocked.exists()
    bad = tmp_path / "bad.json"
    with pytest.raises(ValueError, match="execution receipt"):
        run(bad, judge=lambda *_: ("correct", 21, 2))
    assert not bad.exists()
    output = tmp_path / "score.json"
    report = run(output)
    assert calls == [4, 4]
    assert report["totals"]["compact_native"]["cases"] == 50
    assert report["totals"]["compact_native"]["correct"] == 1
    assert report["totals"]["dated_native"]["correct_abstention"] == 1
    assert report["totals"]["compact_native"]["judge_cost_microusd"] is None
    assert "Monday." not in output.read_text() and "Reference" not in output.read_text()



def test_core_judge_scope_keeps_cohort_and_rejects_other_arms():
    cap, trace, literal, captured, batch, kwargs = _semantic_fixture()
    core = cap.CORE_JUDGE_ARMS
    assert set(core) == {"compact_no_memory", "bm25_compact_native",
                         "compact_native", "anchored_compact_native"}
    selected = [r for r in batch["receipts"] if r["arm"] in core]
    scoped = {**batch, "arm_scope": "core4", "receipts": selected}
    report = cap.aggregate_semantic_receipts(
        trace, literal, captured, scoped, arm_scope="core4", **kwargs)
    assert set(report["totals"]) == set(core)
    assert set(report["out_of_scope_arms"]) == set(cap.ARMS) - set(core)
    assert len(report["cases"]) == 50
    assert all(t["cases"] == 50 for t in report["totals"].values())
    assert report["totals"]["compact_native"]["correct"] == 1
    assert all(set(c["arms"]) == set(core) for c in report["cases"])
    assert set(report["comparisons"]) == {
        name for name, pair in cap.COMPARISONS.items() if set(pair) <= set(core)}
    for bad in ({**scoped, "receipts": batch["receipts"]},
                {**scoped, "receipts": []},
                {**scoped, "arm_scope": "all"}):
        with pytest.raises(ValueError):
            cap.aggregate_semantic_receipts(
                trace, literal, captured, bad, arm_scope="core4", **kwargs)
    with pytest.raises(ValueError):
        cap.aggregate_semantic_receipts(trace, literal, captured, scoped, **kwargs)


def test_core_judge_preflight_counts_only_fixed_core_arms():
    cap, trace, literal, captured, _, _ = _semantic_fixture()
    ids = [row["case_id"] for row in trace["rows"]]
    questions = {cid: "Question?" for cid in ids}
    refs = {cid: "Reference" for cid in ids}
    limits = dict(max_calls=1, max_input_tokens=20, max_output_tokens=4,
                  max_input_per_request=20, max_output_per_request=4)
    plan = cap.plan_local_semantic_judge(
        trace, literal, captured, questions, refs, lambda _: 20,
        arm_scope="core4", **limits)
    assert len(plan) == 1 and plan[0][1] == "compact_native"
    with pytest.raises(ValueError, match="aggregate budget"):
        cap.plan_local_semantic_judge(
            trace, literal, captured, questions, refs, lambda _: 20, **limits)
    with pytest.raises(ValueError, match="arm scope"):
        cap.plan_local_semantic_judge(
            trace, literal, captured, questions, refs, lambda _: 20,
            arm_scope="choose_after_scoring", **limits)


def test_local_judge_rubric_handles_update_preference_and_abstention():
    from experiments.public_longmemeval import v8_reader_capacity as cap
    import json
    render = cap.render_semantic_prompt
    update = render("Current day?", "Tuesday", "Monday before; Tuesday now.",
                    "knowledge-update", False)
    pref = render("Meal?", "Vegetarian; mushrooms.", "Mushroom risotto.",
                  "single-session-preference", False)
    abst = render("Unknown code?", "No code.", "Not provided.",
                  "single-session-preference", True)
    assert "clearly identified as previous" in update
    assert "need not include every rubric point" in pref
    assert "asked information as unavailable" in abst
    assert "personalization rubric" not in abst
    data = json.loads(update.split("\n", 1)[1])
    assert data["prediction"] == "Monday before; Tuesday now."
    for category in cap.JUDGE_CATEGORIES:
        assert "Return exactly correct or incorrect." in render("q", "r", "p", category, False)
    with pytest.raises(ValueError, match="unknown local judge"):
        render("q", "r", "p", "unknown", False)
    with pytest.raises(ValueError, match="unknown local judge"):
        render("q", "r", "p", "single-session-user", 1)
