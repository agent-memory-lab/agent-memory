"""No answer, source IDs, labels or host offsets are supplied to automatic selection."""
import asyncio
import json

import pytest
from test_atom_admission import store as store
from test_v8_evidence_answer import bound, grant
from test_v8_minimum_evidence import fixture, solve, windows

from agent_memory import AgentMemory
from agent_memory.retrieval.evidence_research_reader import ExtractiveEvidenceReader, ResearchModelReply
from agent_memory.retrieval.premise_discovery import discover_premises


def discover(question, *texts, limit=8, budget=4096):
    bundle = fixture(*texts)
    result = discover_premises(question, bundle)
    if not result.premises:
        return result.status, ()
    packet = solve(bundle, result.premises, budget=budget, limit=limit)
    return packet.status, tuple(row["text"] for row in json.loads(packet.prompt)["evidence"]) if packet.prompt else ()


def test_required_events_are_not_interchangeable_and_disconnected_qualifiers_survive():
    question = "When does Atlas open?"
    first = "Atlas opens on Monday."
    update = "Correction: Atlas opens Friday."
    exception = "Except on public holidays."
    history = " The archivist filed a signed copy in the office." * 15
    texts = (first, update + history + " " + exception, "Beryl opens Tuesday.")
    assert discover(question, *texts) == ("covered", (first, update, exception))
    assert discover(question, *texts, limit=2, budget=600) == ("over_budget", ())
    assert discover(question, *texts, limit=1) == ("over_budget", ())
    assert discover(question, *texts, limit=2) == ("covered", texts[:2])


def test_chinese_negation_decimal_and_verbatim_offsets():
    history = "仓管员已存档。" * 55
    phrase = "云杉价格为12.50元。"
    restriction = "节假日不含运费。"
    text = "记录。" + phrase + history + restriction
    question = "云杉价格是多少？"
    assert discover(question, text) == ("covered", (phrase, restriction))
    bundle = fixture(text)
    packet = solve(bundle, discover_premises(question, bundle).premises)
    assert [ref.span.start for ref in packet.citations] == [text.index(phrase), text.index(restriction)]


def test_independent_subjects_must_both_be_found():
    question = "Compare Atlas and Birch"
    a, b = "Atlas opens Monday.", "Birch opens Friday."
    assert discover(question, a)[0] == "missing_premise"
    assert discover(question, a, b) == ("covered", (a, b))
    assert discover("Where does Iris live?", "Doris lives in London.")[0] == "missing_premise"
    assert discover("What color is the Atlas car?", "The Beryl car color is red.")[0] == "missing_premise"


@pytest.mark.parametrize("question", [
    "How many Atlas visits?", "List all Atlas visits", "Atlas 一共多少次？", "As of July, is Atlas open?",
    "Has Atlas ever opened?", "Atlas 从未开放过吗？", "Is there no Atlas record?", "???",
])
def test_unsupported_question_never_proves_absence_or_complete_history(question):
    assert discover(question, "Atlas visits July. Atlas open.")[0] == "needs_explicit_premises"


def test_no_cross_gap_guess_or_detached_correction():
    text = "Atlas opens Monday. Correction: Sunday."
    assert discover_premises("Atlas", windows(text, (0, 12), (14, len(text)))).status == "incomplete_source"
    assert discover("Atlas", "Atlas opens Monday.", "Correction: Friday only.")[0] == "ambiguous_context"


def test_live_auto_selection_rechecks_authority_and_never_weakens_explicit_mode(store):
    async def run():
        async with store() as (_, kernel, scope, _):
            memory = await AgentMemory(kernel, scope).initialize()
            first = "Atlas opens Monday."
            correction = "Correction: Atlas opens Friday except holidays."
            await memory.observe(first)
            key = (await memory.observe(correction)).event_id
            calls = []

            async def read(prompt, allowance):
                calls.append(prompt)
                assert first in prompt and correction in prompt
                return ResearchModelReply("Friday", input_tokens=len(prompt), output_tokens=1)

            adapter = ExtractiveEvidenceReader(read, count_output=lambda s: len(s.split()))
            runtime, reader = bound(adapter, grant, count=lambda s: len(adapter.render(s)))
            ask = memory.answer_from_evidence
            result = await ask("When does Atlas open?", reader=reader, discover=True)
            assert result.status == "proposed" and result.premise_source == "discovered"
            assert result.answer == first + "\n" + correction
            assert result.reader_answer == "Friday" and len(result.citations) == 2
            assert result.citations[1].source_id == key
            with pytest.raises(ValueError):
                await ask("Atlas", reader=reader)
            with pytest.raises(ValueError):
                await ask("Atlas", (), reader=reader, discover=True)
            denied = await ask("How many Atlas visits?", reader=reader, discover=True)
            assert denied.status == "needs_explicit_premises" and denied.model_calls == 0
            assert len(calls) == len(runtime.receipts) == 1

            async def erase(*_):
                await memory.forget(memory_ids=[key], erase=True)
                return True

            _, guarded = bound(adapter, erase, count=lambda s: len(adapter.render(s)))
            stale = await ask("Atlas", reader=guarded, discover=True)
            assert stale.status == "delivery_changed" and not stale.citations and not stale.answer
            assert len(calls) == 1

    asyncio.run(run())


def test_specific_attribute_filters_sibling_but_never_overwrites_a_correction_or_tie():
    question = "When did Sam book the train ticket?"
    coach = "Sam booked a coach ticket on Thursday."
    train = "Sam booked a train ticket on Friday."
    conflicting = "Sam booked a train ticket on Sunday."
    correction = "Correction: Sam booked on Saturday."
    assert discover(question, coach, train) == ("covered", (train,))
    assert discover(question, train, coach, correction) == ("covered", (train, correction))
    assert discover(question, train, conflicting) == ("covered", (train, conflicting))


def test_one_named_hop_only_and_dates_are_not_subjects():
    question = "What pet did Ada adopt and when is its medicine due?"
    pet = "Ada adopted a puppy called Pepper on Tuesday."
    detail = "Pepper needs medicine every morning."
    wrong = "Piper needs medicine on Tuesday."
    assert discover(question, pet, wrong)[0] == "missing_premise"
    assert discover(question, pet, wrong, detail) == ("covered", (pet, detail))
    assert discover(question, pet, "Pepper lives with Piper.", wrong)[0] == "missing_premise"
    assert discover("Cedar admission and Saturday reservation?",
                    "Cedar admission is free. A reservation is required on Saturday.",
                    "The Ash lecture moved to Saturday.")[1] == (
        "Cedar admission is free. A reservation is required on Saturday.",)


def test_two_versions_require_two_assertions_in_source_order():
    question = "Original and revised Cedar concert dates?"
    before = "The Cedar concert was set for Monday."
    after = "The Cedar concert has moved to Saturday."
    for texts in ((before,), (after,), (after, before)):
        assert discover(question, *texts)[0] == "missing_premise"
    assert discover(question, before, after) == ("covered", (before, after))
    assert discover(question, before + " Correction: now Friday.")[1] == (
        before + " Correction: now Friday.",)


def test_qualified_single_clause_survives_host_delivery_and_output_limit():
    sentence = "International travel is excluded."
    packet = json.dumps({"evidence": [{"text": sentence}]})
    reader = ExtractiveEvidenceReader(None, count_output=len)
    assert reader.complete_answer(packet, "travel", 64) == sentence
    assert reader.complete_answer(packet, "travel", 12) is None


@pytest.mark.parametrize(("question", "distractor", "statement"), [
    ("Train fare?", "The train fare chart is outdated.", "The train fare is 18 euros."),
    ("Puppy food ingredients?", "Puppy food prices rose.", "Puppy food ingredients: oats and beef."),
    ("Rover's name?", "Rover's name badge was lost.", "Rover's name is Rex."),
])
def test_terse_attribute_requires_an_asserted_value(question, distractor, statement):
    assert discover(question, distractor)[0] == "missing_premise"
    assert discover(question, statement) == ("covered", (statement,))
    assert discover(question, distractor, statement) == ("covered", (statement,))


def test_polar_question_asks_for_source_words_and_keeps_extraction_checks():
    packet = json.dumps({"question": "Can I return the ticket?", "evidence": [
        {"text": "Returns are prohibited."},
    ]})
    assert "Quote the sentence" in ExtractiveEvidenceReader.render(packet)
    assert not ExtractiveEvidenceReader._in_source("No", json.loads(packet)["evidence"])


def test_optional_selector_is_separately_budgeted_and_cannot_supply_citations(store):
    from dataclasses import replace
    from agent_memory.retrieval.evidence_research_contracts import ReaderAssessment

    class Pipeline:
        requires_delivery_guard = True

        async def retrieve(self, query, state):
            return self.bundle

    async def run():
        async with store() as (_, kernel, scope, _):
            pipeline = Pipeline()
            memory = await AgentMemory(kernel, scope, recall_pipeline=pipeline).initialize()
            texts = ("Our vehicle is painted blue.", "The vehicle belongs to Sam.")
            keys = [(await memory.observe(text)).event_id for text in texts]
            pool = fixture(*texts)
            items = tuple(replace(m, id=keys[i], metadata={
                "source_event_ids": (keys[i],), "retrieval_methods": (("semantic", i + 1),),
            }) for i, m in enumerate(pool.relevant_memories))
            citations = tuple(replace(c, memory_id=key, source_event_ids=(key,))
                              for c, key in zip(pool.citations, keys, strict=True))
            pipeline.bundle = replace(pool, relevant_memories=items, citations=citations,
                                      retrieval_metadata={"adaptive_primary": "hybrid", "degraded": False})
            question = "Auto color?"
            decision = "1"
            erase = False

            async def select(prompt, *_):
                assert [e["text"] for e in json.loads(prompt)["evidence"]] == list(texts)
                if erase:
                    await memory.forget(memory_ids=[keys[0]], erase=True)
                return ReaderAssessment(decision, model_calls=1, input_tokens=len(prompt), output_tokens=1)

            async def read(prompt, *_):
                assert [e["text"] for e in json.loads(prompt)["evidence"]] == [texts[0]]
                return ReaderAssessment("blue", model_calls=1, input_tokens=len(prompt), output_tokens=1)

            model, reader = bound(read, grant, budget=2048)
            selector_model, selector = bound(select, grant, budget=2048)
            _, tiny = bound(select, grant, budget=8)

            async def ask(port=None, text=question):
                return await memory.answer_from_evidence(text, reader=reader, discover=True, selector=port)

            assert (await ask()).status == "missing_premise"
            assert (await ask(tiny)).status == "over_budget"
            assert (await ask(selector, "How many vehicles?")).total_model_calls == 0
            assert not selector_model.receipts and not model.receipts
            result = await ask(selector)
            assert result.status == "proposed" and result.premise_source == "selector"
            assert result.answer == "blue" and result.citations[0].source_id == keys[0]
            assert result.selector_input_tokens == selector_model.receipts[0].counted_input
            assert result.total_model_calls == 2 and result.selector_calls == result.model_calls == 1
            # Exact shared boundary and one below it. Only the successful
            # selector call is charged when the final input cannot fit.
            total = result.selector_counted_input + result.counted_input
            for budget, status, calls in ((total, "proposed", 2), (total - 1, "over_budget", 1),
                                          (result.selector_counted_input, "over_budget", 0)):
                _, capped = bound(read, grant, budget=budget)
                limited = await memory.answer_from_evidence(question, reader=capped, discover=True,
                                                            selector=selector)
                assert (limited.status, limited.total_model_calls) == (status, calls)
                if calls < 2:
                    assert not limited.answer and not limited.citations
            for decision in ("0", "3", "01", keys[0], "1 extra"):
                invalid = await ask(selector)
                assert invalid.status == "invalid_selection" and not invalid.answer and not invalid.citations
            decision = ""
            assert (await ask(selector)).status == "abstained"
            decision, erase = "1", True
            stale = await ask(selector)
            assert stale.status == "delivery_changed" and not stale.answer and not stale.citations
            assert stale.selector_calls == 1 and stale.model_calls == 0
            assert len(model.receipts) == 1

    asyncio.run(run())


def test_disconnected_temporal_change_is_retained_even_without_repeated_subject():
    start = "Atlas is open now."
    change = "The next day it closed permanently."
    between = " The archivist filed a paper copy of the notice." * 18
    assert discover("When does Atlas open?", start + between + " " + change) == (
        "covered", (start, change))
    assert discover("云杉价格是多少？", "云杉价格18元。" + "已归档。" * 80 + "次日失效。") == (
        "covered", ("云杉价格18元。", "次日失效。"))


def test_semantic_fallback_requires_whole_unqualified_events_and_a_healthy_route():
    from dataclasses import replace

    def candidates(question, *texts, degraded=False):
        bundle = fixture(*texts)
        items = tuple(replace(m, metadata={**m.metadata, "retrieval_methods": (("semantic", i),)})
                      for i, m in enumerate(bundle.relevant_memories, 1))
        metadata = {**bundle.retrieval_metadata, "degraded": degraded, "adaptive_primary": "dense"}
        bundle = replace(bundle, relevant_memories=items, retrieval_metadata=metadata)
        assert not discover_premises(question, bundle).nominees
        return discover_premises(question, bundle, allow_semantic=True).nominees

    record = "Our bicycle was painted blue."
    question = "Bike color?"
    assert len(candidates(question, record)) == 1
    assert not candidates(question, record, degraded=True)
    assert not candidates(question, record, "Correction: red.")
    assert not candidates(question, record, "The bike is for weekends only.")
    assert not candidates(question, record + " It is red now.")
    assert not candidates("Bike Atlas color?", record)
    assert not candidates("Bike 42 color?", record)


def _semantic_options(question, *texts):
    from dataclasses import replace

    bundle = fixture(*texts)
    items = tuple(replace(m, metadata={**m.metadata, "retrieval_methods": (("semantic", i),)})
                  for i, m in enumerate(bundle.relevant_memories, 1))
    metadata = {**bundle.retrieval_metadata, "adaptive_primary": "hybrid", "degraded": False}
    result = discover_premises(question, replace(bundle, relevant_memories=items,
                                                 retrieval_metadata=metadata), allow_semantic=True)
    return tuple(ref.source_id for ref in result.nominees)


def test_independent_policy_is_never_an_answer_or_a_schedule_veto():
    visit = "The mechanic scheduled an inspection for Friday."
    warranty = "My vehicle warranty covers repairs only."
    assert _semantic_options("Vehicle inspection date?", visit, warranty) == ("0",)
    assert _semantic_options("Vehicle inspection date?", warranty) == ()
    assert _semantic_options("Vehicle warranty date?", visit, warranty) == ()
    assert _semantic_options("Vehicle inspection date?", visit, "Liam's lunch is ready.") == ("0",)
    assert _semantic_options("Vehicle inspection date?", visit, warranty, "Correction: Monday.") == ()


@pytest.mark.parametrize("restriction", [
    "My vehicle warranty covers inspections only.",
    "The vehicle plan covers holidays only.",
    "The vehicle policy covers Thursday only.",
    "The vehicle policy covers Mondays only.",
    "The vehicle policy covers Tuesdays only.",
    "The vehicle policy covers Sundays only.",
    "The vehicle policy covers mornings only.",
    "The vehicle policy covers afternoons only.",
    "The vehicle policy covers evenings only.",
    "The vehicle policy covers emergency visits only.",
    "My vehicle contract covers repairs only until July.",
    "My vehicle insurance covers repairs only. It expires Monday.",
    "My vehicle insurance covers not working hours only.",
    "The vehicle is available on weekends only.",
    "Except on holidays.",
])
def test_qualifications_that_could_change_a_schedule_still_block_selection(restriction):
    assert not _semantic_options("Vehicle inspection date?",
                                 "The mechanic scheduled a check for Friday.", restriction)


@pytest.mark.parametrize("text", [
    "The Cedar concert was set for Monday. The Birch concert moved to Friday.",
    "The Cedar concert was set for Monday. The Cedar train moved to Friday.",
    "The Cedar train was set for Monday. The Cedar concert moved to Friday.",
    "The Cedar concert was set for Monday. The train timetable was posted. Correction: now Friday.",
    "The Cedar concert was set for Monday. Correction: train moved Friday.",
])
def test_version_discovery_does_not_bind_an_unrelated_change(text):
    assert discover("Original and revised Cedar concert dates?", text)[0] == "missing_premise"


def test_version_discovery_keeps_matching_change_after_unrelated_change():
    first = "The Cedar concert was set for Monday."
    noise = "The Cedar train moved to Tuesday."
    update = "The Cedar concert moved to Friday."
    status, evidence = discover("Original and revised Cedar concert dates?", first + " " + noise + " " + update)
    assert status == "covered"
    assert first in " ".join(evidence) and update in " ".join(evidence)


@pytest.mark.parametrize("gap", [
    "",
    " The clerk archived a file. The archivist signed a copy.",
    " The archivist checked each page and filed a signed copy in the office." * 16,
])
def test_version_discovery_explicit_collective_date_correction(gap):
    question = "Aster deliveries original and corrected day?"
    first = "Aster deliveries are scheduled for Monday."
    change = "Correction: all moved to Friday."
    status, evidence = discover(question, first + gap + " " + change)
    assert status == "covered"
    assert first in " ".join(evidence) and change in " ".join(evidence)


@pytest.mark.parametrize("gap", [
    " The parcels arrived.",
    " The train timetable was posted.",
    " The Birch concert was set for Tuesday.",
    " The shipment arrives on Monday.",
    " Except on holidays.",
    " Aster deliveries were set for Tuesday.",
])
def test_version_discovery_collective_correction_rejects_competing_context(gap):
    text = "Aster deliveries are scheduled for Monday." + gap + " Correction: all moved to Friday."
    assert discover("Aster deliveries original and corrected day?", text)[0] == "missing_premise"


def test_version_discovery_collective_correction_never_crosses_source_boundary():
    assert discover("Aster deliveries original and corrected day?",
                    "Aster deliveries are scheduled for Monday.",
                    "Correction: all moved to Friday.")[0] != "covered"
