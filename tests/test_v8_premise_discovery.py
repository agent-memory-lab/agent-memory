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
