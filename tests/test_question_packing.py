import asyncio
from dataclasses import replace

import pytest
import test_atom_admission as admission_tests
from test_atom_admission import at, source

from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_research_contracts import EvidenceRequirement, QueryContract
from agent_memory.retrieval.lossless_packing import LosslessBudget

store = admission_tests.store


def test_fact_packing_uses_space_between_failed_and_successful_allowances():
    from agent_memory.domain import MemoryItem, MemoryKind, MemoryScope
    from agent_memory.retrieval.question_packing import QuestionPacking, pack_for_question

    query = MemoryQuery(MemoryScope("packing"), "record", token_budget=128, limit=8)
    items = tuple(
        MemoryItem(str(i), MemoryKind.CLAIM, f"record {i} " + "x" * 55, 1, at(1),
                   {"source_event_ids": [str(i)]})
        for i in range(8)
    )
    budget = LosslessBudget(lambda state, rows: 20 + 20 * len(rows), "framed-records")
    result = pack_for_question(query, (), items, QuestionPacking("fact", "v2"), budget)
    assert len(result.items) == 5
    assert result.tokens == budget.measure((), result.items) == 120


@pytest.mark.parametrize("missing", [False, True])
def test_interval_searches_only_the_missing_endpoint_in_the_same_scope(store, monkeypatch, missing):
    async def run():
        async with store() as (_, kernel, scope, _):
            for event in ("The cobalt inspection happened on Monday.", "The amber delivery was on Friday."):
                await kernel.ingest_event(source(scope, event))
            query = MemoryQuery(scope, "How long from the cobalt inspection to the amber delivery?",
                                include_current_state=False)
            contract = QueryContract.for_question(query)
            endpoints = [r.search_text for r in contract.requirements]
            assert endpoints == ["the cobalt inspection", "the amber delivery"]
            calls = []
            search = kernel._repository.search
            primary_text = endpoints[0] if missing else query.text
            primary = await search(replace(query, text=primary_text), query.limit * 6)
            expected_missing = [term for term, color in zip(endpoints, ("cobalt", "amber"), strict=True)
                                if not any(color in hit.text for hit in primary)]

            async def record(q, limit):
                assert q.scope == scope and q.channels == query.channels
                calls.append((q.text, limit))
                return primary if q.text == query.text else await search(q, limit)

            monkeypatch.setattr(kernel._repository, "search", record)
            result = await kernel.retrieve_for_contract(contract, reader_budget=LosslessBudget(
                lambda state, items: 16 + sum(len(i.text) for i in items), "test",
            ))
            assert [text for text, _ in calls] == [query.text, *expected_missing]
            if missing:
                assert expected_missing == [endpoints[1]]
            coverage = result.retrieval_metadata["packing_coverage_plan"]
            assert coverage["covered_groups"] == 2 and not coverage["answer_completeness_verified"]
            assert [g["id"] for g in coverage["groups"]] == [r.id for r in contract.requirements]
            proofs = result.retrieval_metadata["citation_spans"]
            assert all(g["evidence"] and all(p in proofs for p in g["evidence"]) for g in coverage["groups"])
            assert {i.text for i in result.relevant_memories} == {
                "The cobalt inspection happened on Monday.", "The amber delivery was on Friday.",
            }
            calls.clear()
            await kernel.retrieve_for_contract(
                replace(contract, query=replace(query, valid_at=at(2), known_at=at(2), request_id="historical")),
                reader_budget=LosslessBudget(lambda *_: 32, "test"),
            )
            assert not calls

    asyncio.run(run())


@pytest.mark.parametrize("text", [
    'What is in the book "Between Winter and Spring"?',
    "What is in the book 'Between Winter and Spring'?",
    "How long between the inspection and its review?",
    "Which train goes from the station to the airport?",
    "How many times did I visit from March to June?",
    "How many years older am I than when I attended college?",
    'How long is the book "Maps Before the First Voyage"?',
])
def test_ambiguous_or_quoted_endpoints_keep_the_fact_contract(text):
    from agent_memory import MemoryScope

    contract = QueryContract.for_question(MemoryQuery(MemoryScope("q"), text))
    assert len(contract.requirements) == 1


@pytest.mark.parametrize(("text", "parts"), [
    ("How many days ago did I open the kiln when I signed the lease?", ("open the kiln", "signed the lease")),
    ("How long after I opened the kiln did I sign the lease?", ("opened the kiln", "sign the lease")),
    ("我签下租约时，距离窑炉启用过去了多少天？", ("签下租约", "窑炉启用")),
    ("从窑炉启用到签下租约相隔多久？", ("窑炉启用", "签下租约")),
])
def test_relative_event_requirements_preserve_both_subjects(text, parts):
    from agent_memory import MemoryScope

    contract = QueryContract.for_question(MemoryQuery(MemoryScope("events"), text))
    assert tuple(r.search_text for r in contract.requirements) == parts


@pytest.mark.parametrize(("question", "reference"), [
    ("How long had I operated the kiln when I signed the lease?", "signed the lease"),
    ("When I signed the lease, how long had I operated the kiln?", "signed the lease"),
    ("我签下租约时，距离窑炉启用过去了多少天？", "签下租约"),
    ("How long between the kiln opening and signing the lease?", None),
    ("How many days ago did I sign the lease?", None),
])
def test_reader_uses_the_reference_event_only_when_the_question_names_one(question, reference):
    import json
    from agent_memory import MemoryScope
    from experiments.public_longmemeval.question_packing_replay import render

    contract = QueryContract.for_question(MemoryQuery(MemoryScope("relative"), question))
    reader = contract.reader_view().get("time_reference")
    assert json.loads(render(question, ())).get("time_reference") == reader
    assert (reader["reference_event"] if reader else None) == reference


def test_requirement_proof_cannot_join_words_from_unrelated_records():
    from agent_memory.domain import MemoryItem, MemoryKind
    from agent_memory.retrieval.coverage_plan import coverage_plan, refresh_coverage_metadata

    needs = (EvidenceRequirement("launch-date", "launch website"), EvidenceRequirement("contract-date", "sign lease"))
    def event(id_, text):
        return MemoryItem(id_, MemoryKind.EVENT, text, 1, at(1), {"source_event_ids": (id_,)})
    items = (event("rocket", "The rocket launched."), event("web", "The website is green."),
             event("lease", "I signed the lease."))
    receipt = coverage_plan("elapsed days", items, needs).metadata(items)
    first, second = receipt["groups"]
    assert not first["covered"] and first["evidence"] == ()
    assert [p["memory_id"] for p in second["evidence"]] == ["lease"]
    refreshed = refresh_coverage_metadata(receipt, items[:2])
    assert refreshed["covered_groups"] == 0 and not refreshed["groups"][1]["evidence"]


def test_reader_overhead_leaves_both_declared_requirements_uncovered():
    from test_indexed_event_packing import SCOPE, indexed_item
    from agent_memory.retrieval.question_packing import QuestionPacking, pack_for_question

    q = MemoryQuery(SCOPE, "elapsed days", token_budget=64)
    requirements = (EvidenceRequirement("start", "kiln opened"), EvidenceRequirement("end", "lease signed"))
    texts = ("Kiln opened.", "Lease signed.")
    items = [indexed_item(t, 0, len(t), identity=str(i)) for i, t in enumerate(texts)]
    budget = LosslessBudget(lambda _, selected: 64 + len(selected), "headers")
    packed = pack_for_question(q, (), items, QuestionPacking.for_contract(QueryContract(q, requirements)), budget)
    assert not packed.items and packed.tokens == 64
    groups = packed.metadata["packing_coverage_plan"]["groups"]
    assert [(g["id"], g["covered"]) for g in groups] == [("start", False), ("end", False)]


def test_public_recall_exposes_two_citations_with_and_without_a_reader_counter(tmp_path):
    from agent_memory import MemoryScope
    from agent_memory.unified_memory import UnifiedMemory

    async def run():
        memory = UnifiedMemory.local(tmp_path / "memory.sqlite", MemoryScope("public-recall"))
        await memory.initialize()
        try:
            source_ids = []
            for i, (text, day) in enumerate((("I opened the kiln.", 1), ("We signed the lease.", 8))):
                receipt = await memory.capture(event_id=f"event-{i}", role="user", content=text,
                                               run_id="run", occurred_at=at(day))
                source_ids.append(receipt.provider_event_id)
            for budget in (None, LosslessBudget(lambda _, rows: 12 + sum(len(r.text) for r in rows), "chars")):
                result = await memory.recall("How many days ago did I open the kiln when we signed the lease?",
                                             reader_budget=budget, include_current_state=False)
                groups = result.retrieval_metadata["packing_coverage_plan"]["groups"]
                assert result.retrieval_metadata["time_reference"]["reference_event"] == "signed the lease"
                assert len(groups) == 2 and all(g["covered"] for g in groups)
                for group, event_id in zip(groups, source_ids, strict=True):
                    assert any(p["memory_id"] == event_id and p["source_span"]["end"] > p["source_span"]["start"]
                               for p in group["evidence"])
        finally:
            await memory.close()
    asyncio.run(run())


def test_scored_substrings_survive_packing_under_one_reader_budget():
    from test_indexed_event_packing import SCOPE, assert_source_lineage, indexed_item
    from agent_memory.retrieval.question_packing import QuestionPacking, pack_for_question

    parents, originals, sentences = [], [], ("Kiln opened on Monday.", "Lease signed on Friday.")
    for index, sentence in enumerate(sentences):
        lead = "Archived paperwork. " * 50
        text = lead + sentence + " Other notes." * 50
        item = indexed_item(text, 0, len(text), identity=f"record-{index}")
        parents.append(replace(item, metadata={**item.metadata, "context_reason": "matched",
            "lexical_ranker": "scoped-bm25/1", "matched_source_span": {
                "start": len(lead), "end": len(lead) + len(sentence), "unit": "characters"}}))
        originals.append(text)
    q = MemoryQuery(SCOPE, "kiln lease", token_budget=128, limit=2)
    budget = LosslessBudget(lambda state, items: 24 + sum(len(v.text) + 6 for v in items), "characters")
    packed = pack_for_question(q, (), parents, QuestionPacking("fact", "v2"), budget)
    assert packed.tokens <= 128 and packed.metadata["packing_matched_windows"] == 2
    assert len(packed.items) == 2
    for item in packed.items:
        i = int(item.id[-1])
        assert sentences[i] in item.text
        assert_source_lineage(item, parents[i], originals[i])


def test_present_query_keeps_a_short_ranked_revision_under_pressure():
    from agent_memory.domain import MemoryItem, MemoryKind, MemoryScope
    from agent_memory.retrieval.packing import pack_native_evidence

    query = MemoryQuery(MemoryScope("revision"), "Where is the router currently?", token_budget=64, limit=2)
    long = MemoryItem("history", MemoryKind.EVENT, "Router history. " + "x" * 235, 1, at(1),
                      {"source_event_ids": ["history"]})
    new = MemoryItem("now", MemoryKind.CLAIM, "Router in cupboard.", 0.9, at(2),
                     {"version": 2, "source_event_ids": ["moved"]})
    assert pack_native_evidence(query, (), (long, new)).items[0] == new
    for other in (replace(query, text="Where was the router?"),
                  replace(query, valid_at=at(1), known_at=at(1))):
        assert pack_native_evidence(other, (), (long, new)).items[0] == long


@pytest.mark.parametrize("kind", ["enumeration", "absence"])
def test_mixed_temporal_collection_requires_both_axes_and_keeps_historical_state(store, kind):
    async def run():
        async with store() as (_, kernel, scope, clock):
            for day, value in ((1, "Ada"), (3, "Eve")):
                clock[0] = at(day)
                await kernel.ingest_event(
                    replace(
                        source(scope, value, day=day),
                        metadata={"claims": [{"key": "owner", "value": value, "text": value}]},
                    )
                )
            reqs = (
                EvidenceRequirement("when", "last month", "temporal", precision="day"),
                EvidenceRequirement("set", "owners", kind, ("native", "census"), "projects"),
            )
            query = MemoryQuery(scope, "owners last month", trace_enabled=False)
            budget = LosslessBudget(lambda *_: 32, "test")
            for coords in ({}, {"valid_at": at(2)}, {"known_at": at(2)}):
                with pytest.raises(ValueError, match="both time coordinates"):
                    await kernel.retrieve_for_contract(
                        QueryContract(replace(query, **coords), reqs), reader_budget=budget
                    )
            history = replace(query, valid_at=at(2), known_at=at(2))
            bundle = await kernel.retrieve_for_contract(
                QueryContract(history, reqs), reader_budget=budget
            )
            assert [c.value for c in bundle.current_state] == ["Ada"]
            assert bundle.retrieval_metadata["question_packing"]["coverage"] == "partial"
            assert (await kernel.retrieve(replace(query, known_at=at(2)))).current_state

    asyncio.run(run())


def test_runtime_question_policy_measures_final_reader_and_retains_authority(store):
    async def run():
        async with store() as (_, kernel, scope, _):
            for value in (
                "Compare Alpha and Beta. Alpha needs maintenance.",
                "Compare Alpha and Beta. Beta costs less.",
            ):
                await kernel.ingest_event(source(scope, value))
            q = MemoryQuery(scope, "Compare Alpha and Beta", token_budget=128)
            terms = tuple(EvidenceRequirement(t, t) for t in ("Alpha", "Beta"))
            budget = LosslessBudget(
                lambda state, items: 32 + sum(5 + len(v.text) for v in (*state, *items)),
                "test-reader-characters",
            )
            contract = QueryContract(q, terms)
            result = await kernel.retrieve_for_contract(contract, reader_budget=budget)
            assert result.retrieval_metadata["question_packing"]["version"] == "v5"
            assert result.retrieval_metadata["delivery_guard"]["status"] == "validated"
            assert result.token_estimate == budget.measure(
                result.current_state, result.relevant_memories
            )
            assert 32 < result.token_estimate <= q.token_budget, result.retrieval_metadata

            def count_wire_bundle(bundle):
                marked = bundle.retrieval_metadata.get("packing_final_delivery_recounted")
                marker_cost = 100 if marked else 0
                return 10 + marker_cost + len(str(bundle.token_estimate))

            wire_budget = LosslessBudget(budget.count, "framed-test-reader", count_wire_bundle)
            second = QueryContract(MemoryQuery(scope, q.text, token_budget=128), terms)
            framed = await kernel.retrieve_for_contract(second, reader_budget=wire_budget)
            assert framed.token_estimate == wire_budget.measure_bundle(framed) == 113
            alternating = LosslessBudget(
                budget.count, "test", lambda bundle: 21 if bundle.token_estimate == 20 else 20
            )
            with pytest.raises(ValueError, match="did not stabilize"):
                alternating.finalize_bundle(framed, 128)
            collection = QueryContract(
                MemoryQuery(scope, "List all projects"),
                (
                    EvidenceRequirement(
                        "all", "projects", "enumeration", ("native", "census"), "projects"
                    ),
                ),
            )
            subset = await kernel.retrieve_for_contract(collection, reader_budget=budget)
            assert subset.retrieval_metadata["question_packing"]["coverage"] == "partial"
            with pytest.raises(ValueError, match="authoritative research view"):
                await kernel.retrieve_for_contract(
                    QueryContract(q, terms, registered_question="project:lead"),
                    reader_budget=budget,
                )
            with pytest.raises(ValueError, match="overhead"):
                await kernel.retrieve_for_contract(
                    contract, reader_budget=LosslessBudget(lambda *_: 1000, "test")
                )

    asyncio.run(run())


@pytest.mark.parametrize("wire_budget", [False, True])
def test_research_rechecks_accumulated_evidence_before_reader(tmp_path, wire_budget):
    from agent_memory import AgentMemory, MemoryScope
    from agent_memory.retrieval.evidence_research_adapters import sqlite_research

    async def run():
        path, scope = tmp_path / "research.db", MemoryScope("held", session_id="a")
        async with AgentMemory.local(path, scope=scope) as memory:
            event = await memory.remember("Orchid lead is Eve.")
            called = []

            async def reader(*args):
                called.append(True)
                raise AssertionError("withdrawn source reached reader")

            async def sink(entry):
                if entry.action == "research_evidence":
                    await memory.forget(memory_ids=(event.event_id,), erase=True)

            async with sqlite_research(
                path,
                reader,
                reader_budget=LosslessBudget(
                    lambda state, items: 10 + sum(len(i.text) for i in (*state, *items)), "test"
                )
                if wire_budget
                else None,
                decision_sink=sink,
            ) as loop:
                result = await loop.answer(
                    QueryContract(
                        MemoryQuery(scope, "orchid"), (EvidenceRequirement("lead", "orchid"),)
                    )
                )
            assert result.status == "partial" and result.reason == "evidence_changed_before_reader"
            assert not called

    asyncio.run(run())


def test_json_research_reader_counts_actual_serialized_prompt(tmp_path):
    from agent_memory import AgentMemory, MemoryScope
    from agent_memory.retrieval.evidence_research_adapters import sqlite_research
    from agent_memory.retrieval.evidence_research_reader import BoundedJsonResearchReader

    async def run():
        path, scope = tmp_path / "count.db", MemoryScope("framing", session_id="x")
        async with AgentMemory.local(path, scope=scope) as memory:
            await memory.remember("Orchid lead is Eve.")
        calls, prompts = [], []

        async def transport(*args):
            calls.append(True)

        def counter(prompt):
            prompts.append(prompt)
            return 1025

        async with sqlite_research(
            path, BoundedJsonResearchReader(transport, count_prompt_tokens=counter)
        ) as loop:
            result = await loop.answer(
                QueryContract(
                    MemoryQuery(scope, "orchid", token_budget=1024),
                    (EvidenceRequirement("lead", "orchid"),),
                )
            )
        assert result.status == "partial" and not calls
        assert (
            len(prompts) == 1
            and "Orchid lead is Eve." in prompts[0]
            and "INPUT_JSON=" in prompts[0]
        )

    asyncio.run(run())
