"""Exercise source-only handoff separately from guarded model dispatch."""
import asyncio
import json

import pytest
from test_atom_admission import store as store
from test_v8_evidence_answer import bound, grant
from test_v8_minimum_evidence import fixture, solve, source, windows

from agent_memory import AgentMemory
from agent_memory.retrieval.evidence import SourceEvidence
from agent_memory.retrieval.evidence_research_reader import ExtractiveEvidenceReader, ResearchModelReply
from agent_memory.retrieval.premise_discovery import ranked_evidence


def test_output_constraint_can_change_the_minimum_or_prevent_any_dispatch():
    a = "Price: 14, excluding tax."
    b = "Total before tax is 14."
    bundle = fixture(a, b)
    requirements = (((source("0", a),), (source("1", b),)),)
    best = solve(bundle, requirements)
    short, = best.citations
    feasible = solve(bundle, requirements, fits_output=lambda p: json.loads(p)["evidence"][0]["id"] != short.source_id)
    assert feasible.status == "covered" and feasible.citations != best.citations
    assert solve(bundle, requirements, fits_output=lambda _: False).status == "output_budget"
    assert solve(bundle, requirements, budget=1, fits_output=lambda _: False).status == "over_budget"


def test_partial_material_never_hides_a_known_change_or_fills_a_gap():
    def material(bundle, slots=1):
        return ranked_evidence("When does Atlas open?", bundle, count_input=len,
                               input_budget=2048, item_limit=slots)
    for update in ("Correction: Friday.", "Except on holidays.", "Atlas now moved to Friday.",
                   "Atlas does not open on Monday."):
        bundle = fixture("Atlas opens Monday.", update)
        assert material(bundle).status == "over_budget" and not material(bundle).citations
        full = material(bundle, 2)
        assert full.status == "partial" and len(full.citations) == 2
    assert material(windows("Atlas opens Monday.", (0, 4), (6, 12))).status == "incomplete_source"


def test_budgeted_handoff_rechecks_current_sources_without_reader_or_permission_reuse(store, monkeypatch):
    async def run():
        async with store() as (_, kernel, scope, _):
            memory = await AgentMemory(kernel, scope).initialize()
            text = "Atlas opens Monday."
            key = (await memory.observe(text)).event_id

            async def forbidden(*_):
                pytest.fail("evidence preparation must not invoke an adapter or model authorization")

            runtime, reader = bound(forbidden, forbidden, budget=1024)
            request = memory.prepare_evidence
            question = "When does Atlas open?"
            partial = await request(question, reader=reader)
            assert partial.status == "partial" and partial.input_tokens == len(partial.prompt)
            assert partial.citations[0].source_id == key
            for bad in (False, 0, 1025):
                with pytest.raises(ValueError):
                    await request(question, reader=reader, input_budget=bad)
            below = await request(question, reader=reader, input_budget=partial.input_tokens - 1)
            assert below.status == "over_budget" and not below.prompt
            explicit = (((SourceEvidence.from_quote(key, text),),),)
            exact = await request(question, explicit, reader=reader, input_budget=partial.input_tokens)
            assert exact.status == "covered" and partial.citations == exact.citations

            original = kernel.guard_native_delivery

            async def erase(query, snapshot):
                await memory.forget(memory_ids=[key], erase=True)
                return await original(query, snapshot)

            monkeypatch.setattr(kernel, "guard_native_delivery", erase)
            changed = await request(question, reader=reader)
            assert changed.status == "delivery_changed" and not changed.citations and not changed.prompt
            assert not runtime.receipts

    asyncio.run(run())


def test_impossible_auto_answer_skips_reader_but_input_is_still_available(store):
    async def run():
        async with store() as (_, kernel, scope, _):
            memory = await AgentMemory(kernel, scope).initialize()
            await memory.observe("Atlas opens Friday except holidays.")
            calls = []

            async def transport(prompt, allowance):
                calls.append(prompt)
                return ResearchModelReply("Friday", input_tokens=len(prompt), output_tokens=1)

            adapter = ExtractiveEvidenceReader(transport, count_output=len)
            runtime, reader = bound(adapter, grant, budget=512, count=lambda p: len(adapter.render(p)))
            question = "When does Atlas open?"
            answer = await memory.answer_from_evidence(question, discover=True, reader=reader)
            assert answer.status == "output_budget" and answer.total_model_calls == 0
            assert answer.answer is None and not answer.citations and not calls and not runtime.receipts
            evidence = await memory.prepare_evidence(question, reader=reader)
            assert evidence.status == "partial" and "except holidays" in evidence.prompt

    asyncio.run(run())


def test_reserve_update_before_lower_priority_context_and_upgrade_only_if_it_fits():
    original = "Atlas opens Monday."
    distraction = "Atlas school has a library and a large parking lot."
    correction = "Atlas moved to Friday, except holidays."
    last = "The archive is tidy. " + correction + " Keep a copy."
    bundle = fixture(original, distraction, last)

    def size(prompt):
        return sum(len(item["text"]) for item in json.loads(prompt)["evidence"])

    def deliver(budget):
        return ranked_evidence("When does Atlas open?", bundle, count_input=size,
                               input_budget=budget, item_limit=2)

    budget = len(original) + len(correction)
    packet = deliver(budget)
    assert packet.status == "partial" and packet.input_tokens == budget
    assert [row["text"] for row in json.loads(packet.prompt)["evidence"]] == [original, correction]
    start = last.index(correction)
    assert packet.citations[1] == source("2", last, start, start + len(correction))
    assert deliver(budget - 1).status == "over_budget"
    assert deliver(len(original) + len(last)).citations == (source("0", original), source("2", last))


def test_research_focus_keeps_amendments_and_excludes_aggregate_claims():
    from agent_memory.retrieval.premise_discovery import focused_premises

    base = "Atlas opens Monday."
    changed = "Atlas doesn't open Monday. Atlas opens Friday instead."
    bundle = fixture(base, "Unrelated text.", changed)
    selected = focused_premises("When does Atlas open?", bundle)
    assert selected.status == "discovered"
    assert solve(bundle, selected.premises).citations == (source("0", base), source("2", changed))
    assert not focused_premises("How many times does Atlas open?", bundle).premises
    assert not focused_premises("When does Atlas open?", fixture(base, "Correction: Friday.")).premises


def test_short_budget_keeps_a_feasible_whole_plan_and_never_drops_an_attached_exception():
    def size(prompt):
        return sum(len(item["text"]) for item in json.loads(prompt)["evidence"])

    def deliver(bundle, budget):
        return ranked_evidence("When does Atlas open?", bundle, count_input=size,
                               input_budget=budget, item_limit=3)

    bulky = "Atlas hours are listed. " + "Very long file notes. " * 12
    original = "Atlas opens Monday."
    changed = "Atlas moved to Friday. Except during holidays."
    limit = len(original) + len(changed)
    plan = deliver(fixture(bulky, original, changed), limit)
    assert plan.citations == (source("1", original), source("2", changed))
    noise = "The records list 1990. "
    record = noise + changed + " Several stamps arrived in 2000."
    repaired = deliver(fixture(bulky, original, record), limit)
    assert repaired.status == "partial"
    assert [e["text"] for e in json.loads(repaired.prompt)["evidence"]] == [original, changed]
    assert deliver(fixture(bulky, original, record), limit - 1).status == "over_budget"
    prior = "The office moved in 1990. " + changed
    assert deliver(fixture(original, prior), limit).status == "over_budget"


def test_ranked_diagnostics_distinguish_dependent_pool_from_mandatory_update_without_changing_result():
    original = "Atlas opens Monday."
    correction = "Correction: Friday."
    q = "When does Atlas open?"

    def size(prompt):
        return sum(len(e["text"]) for e in json.loads(prompt)["evidence"])

    def check(bundle, budget, slots):
        trace = {}
        args = dict(count_input=size, input_budget=budget, item_limit=slots)
        packet = ranked_evidence(q, bundle, diagnostics=trace, **args)
        assert packet == ranked_evidence(q, bundle, **args)
        assert original not in json.dumps(trace) and correction not in json.dumps(trace)
        return packet, trace

    packet, trace = check(fixture(original, correction), len(original), 2)
    assert packet.status == "over_budget" and not packet.citations
    assert trace["branch"] == "dependent_all" and trace["dependent_ids"] == ["1"]
    assert trace["mandatory_ids"] == ["0", "1"]
    assert trace["mandatory_status"] == "over_budget"
    assert trace["mandatory_tokens"] == len(original) + len(correction)
    packet, trace = check(fixture(original, correction), 2048, 1)
    assert packet.status == "over_budget" and trace["mandatory_status"] == "item_limit"
    assert trace["mandatory_tokens"] is None

    change = "Atlas moved to Friday, except holidays."
    noise = "Atlas school has a library and a large parking lot."
    packet, trace = check(fixture(original, noise, change), len(original) + len(change) - 1, 2)
    assert packet.status == "over_budget" and trace["branch"] == "mandatory_update"
    assert trace["mandatory_ids"] == ["2", "0"] and trace["update_ids"] == ["2"]
    assert trace["mandatory_tokens"] == len(original) + len(change)
    packet, trace = check(fixture(original, noise), len(original), 2)
    assert packet.status == "partial" and trace["branch"] == "ordinary_fill"
    assert trace["mandatory_tokens"] is None
