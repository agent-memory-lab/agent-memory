"""Use real event storage, native guards, model routing and one controlled adapter."""
import asyncio
import json

import pytest
import test_atom_admission as base

from agent_memory import AgentMemory, MemoryScope
from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest
from agent_memory.retrieval.evidence import SourceEvidence
from agent_memory.retrieval.evidence_research_contracts import ReaderAssessment

store = base.store
SCOPE = MemoryScope("test", session_id="evidence")
QUESTION = "When is Atlas open?"
PHRASE = "Atlas opens Friday, except holidays."


def bound(read, authorize, budget=256, count=len):
    binding = ModelBinding(task="reader", endpoint="local", adapter_id="one", adapter=read,
                           context_tokens=4096, max_output_tokens=64, count_mode="exact")
    route = RouteRequest(task="reader", endpoint="local", authorized_ids={"one"},
                         input_tokens=budget, output_tokens=32, min_count_mode="exact")
    runtime = ModelRuntime(ModelRouter([binding]), authorize=authorize,
                           count_input=lambda b, args: count(args[0]))
    return runtime, runtime.bind(route)


async def grant(*_):
    return True


async def notes(memory):
    text = "Filing and notes. " * 40 + PHRASE
    key = (await memory.observe(text)).event_id
    ref = SourceEvidence.from_quote(key, text, PHRASE)
    return SourceEvidence.from_quote(key, text), ref


def test_one_call_uses_selected_json_and_host_citations(store):
    sent = []

    async def read(prompt, records, allowance):
        assert not records and allowance.max_output_tokens == 32
        sent.append(prompt)
        return ReaderAssessment("Friday, except holidays.", model_calls=1,
                                input_tokens=len(prompt), output_tokens=5)

    async def run():
        async with store() as (_, kernel, scope, _):
            memory = await AgentMemory(kernel, scope).initialize()
            whole, short = await notes(memory)
            rt, reader = bound(read, grant)
            ask = memory.answer_from_evidence
            denied = await ask(QUESTION, (((whole,),),), reader=reader)
            assert denied.status == "over_budget" and not sent and not rt.receipts
            result = await ask(QUESTION, (((whole,), (short,)),), reader=reader)
            assert result.status == "answered" and result.answer == "Friday, except holidays."
            assert result.citations == (short,) and result.model_calls == 1
            assert result.input_tokens == result.counted_input == len(sent[0])
            assert result.output_tokens == 5 and len(sent) == 1
            assert rt.receipts[0].counted_input == len(sent[0])
            data = json.loads(sent[0])
            assert data["question"] == QUESTION and data["evidence"][0]["text"] == PHRASE
            assert "Filing" not in sent[0]
            await memory.forget(memory_ids=[short.source_id], erase=True)
            lost = await ask(QUESTION, (((short,),),), reader=reader)
            assert lost.status == "missing_premise" and lost.model_calls == 0 and len(sent) == 1

    asyncio.run(run())


@pytest.mark.parametrize("when", ["grant", "in_flight"])
def test_erase_during_reader_authorization_or_execution(store, when):
    async def run():
        async with store() as (_, kernel, scope, _):
            memory = await AgentMemory(kernel, scope).initialize()
            _, ref = await notes(memory)
            calls = []

            async def authorize(*_):
                if when == "grant":
                    await memory.forget(memory_ids=[ref.source_id], erase=True)
                return True

            async def read(*_):
                calls.append(1)
                await memory.forget(memory_ids=[ref.source_id], erase=True)
                return ReaderAssessment("stale", model_calls=1, output_tokens=1)

            rt, reader = bound(read, authorize)
            result = await memory.answer_from_evidence(QUESTION, (((ref,),),), reader=reader)
            assert result.status == "delivery_changed" and not result.answer and not result.citations
            assert len(calls) == result.model_calls == int(when == "in_flight")
            assert rt.receipts[-1].outcome == ("rejected" if when == "grant" else "completed")
            assert "stale" not in repr(result)

    asyncio.run(run())


def test_dispatch_denial_recount_and_no_partial_reply(tmp_path):
    async def run():
        async with AgentMemory.local(tmp_path / "guards.db", scope=SCOPE) as memory:
            _, ref = await notes(memory)
            calls = []

            async def deny(*_):
                return False

            async def read(*_):
                calls.append(1)
                return ReaderAssessment(" ", model_calls=1)

            async def ask(reader):
                return await memory.answer_from_evidence(QUESTION, (((ref,),),), reader=reader)

            with pytest.raises(TypeError, match="ModelRuntime"):
                await ask(read)
            with pytest.raises(PermissionError):
                await ask(bound(read, deny)[1])
            seq = iter((12, 13))
            with pytest.raises(ValueError, match="count"):
                await ask(bound(read, grant, count=lambda _: next(seq))[1])
            assert not calls
            result = await ask(bound(read, grant)[1])
            assert result.status == "abstained" and not result.answer and not result.citations
            assert result.model_calls == 1 and result.input_tokens is None and len(calls) == 1

    asyncio.run(run())


@pytest.mark.parametrize("quote", ["", "absent", "aba"])
def test_ambiguous_even_overlapping_or_missing_quote_rejected(quote):
    with pytest.raises(ValueError):
        SourceEvidence.from_quote("id", "ababa", quote)


def test_cross_event_all_or_nothing_with_corrected_answer(tmp_path):
    async def run():
        async with AgentMemory.local(tmp_path / "updates.db", scope=SCOPE) as memory:
            refs = []
            for text in ("Atlas opens Monday.", "Atlas correction: Friday, except holidays."):
                ref = SourceEvidence.from_quote((await memory.observe(text)).event_id, text)
                refs.append(ref)
            premises = ((tuple(refs),),)

            async def read(prompt, records, allowance):
                assert [q["id"] for q in json.loads(prompt)["evidence"]] == [r.source_id for r in refs]
                return ReaderAssessment("Friday, except holidays.", model_calls=1)

            rt, reader = bound(read, grant, budget=512)
            ask = memory.answer_from_evidence
            assert (await ask(QUESTION, premises, reader=reader, item_limit=1)).status == "over_budget"
            result = await ask(QUESTION, premises, reader=reader)
            assert result.citations == tuple(refs)
            await memory.forget(memory_ids=[refs[1].source_id], erase=True)
            assert (await ask(QUESTION, premises, reader=reader)).status == "missing_premise"
            assert len(rt.receipts) == 1

    asyncio.run(run())


def test_governed_candidates_and_reader_caps_are_independent(tmp_path):
    from test_governed_recall_integration import TrustedResolver

    from agent_memory import PluginContext, PluginKind, PluginLoader, PluginResourceLimits
    from agent_memory.retrieval.adaptive import AdaptiveRetriever, RetrievalNeeds
    from agent_memory.retrieval.retriever_plugin import register_sqlite_lexical_retriever
    from agent_memory.sqlite import SQLiteMemoryRepository

    async def run():
        path = tmp_path / "pipeline.db"
        loader = PluginLoader(core_version="0.1.0")
        register_sqlite_lexical_retriever(loader, SQLiteMemoryRepository(path))
        searches, sent = [], []

        def select(query):
            searches.append((query.limit, query.token_budget))
            return RetrievalNeeds(primary="lexical")

        async def read(prompt, *_):
            sent.append(prompt)
            return ReaderAssessment("Friday, except holidays.", model_calls=1)

        try:
            await loader.load("scoped-lexical", PluginKind.RETRIEVER, PluginContext(
                scope=SCOPE, resource_limits=PluginResourceLimits(), request_id="reader",
            ))
            router = AdaptiveRetriever(loader.loaded, TrustedResolver())
            pipeline = router.as_recall_pipeline(select_needs=select)
            async with AgentMemory.local(path, scope=SCOPE, recall_pipeline=pipeline) as memory:
                whole, short = await notes(memory)
                for budget in (256, 2048):
                    _, reader = bound(read, grant, budget=budget)
                    result = await memory.answer_from_evidence(
                        QUESTION, (((whole,), (short,)),), reader=reader)
                    assert result.status == "answered" and result.citations == (short,)
                assert len(sent) == 2 and sent[0] == sent[1]
                assert len(searches) == 2 and searches[0] == searches[1]
        finally:
            await loader.close()

    asyncio.run(run())


def test_empty_search_bounded_anchor_retry_never_uses_host_evidence_ids():
    from agent_memory.domain import MemoryQuery
    from agent_memory.retrieval.question_packing import search_event_anchors

    class RecordingStore:
        def __init__(self):
            self.queries = []

        async def search(self, query, limit):
            self.queries.append((query.text, query.scope, limit))
            return ()

    async def run():
        store = RecordingStore()
        query = MemoryQuery(SCOPE, "When did Atlas open branches near North Bay station?", limit=2)
        assert await search_event_anchors(store, query) == ()
        assert store.queries == [(term, SCOPE, 2) for term in ("atlas", "open", "branches", "near")]
        assert await search_event_anchors(store, MemoryQuery(SCOPE, "When?")) == ()
        assert len(store.queries) == 4

    asyncio.run(run())


@pytest.mark.parametrize(("proposal", "status"), [
    ("Friday.", "answered"), ("[]", "abstained"), ("Sunday", "abstained"),
    ("", "abstained"), ("  \n ", "abstained"),
    ("day", "abstained"), ("12", "abstained"), ("Friday holidays", "abstained"),
])
def test_extractive_reader_keeps_provenance_local_and_only_returns_quotes(tmp_path, proposal, status):
    from agent_memory.retrieval.evidence_research_reader import (
        ExtractiveEvidenceReader, ResearchModelReply,
    )

    async def run():
        async with AgentMemory.local(tmp_path / "text.db", scope=SCOPE) as memory:
            statement = PHRASE + " Ticket number 123."
            key = (await memory.observe(statement)).event_id
            reference = SourceEvidence.from_quote(key, statement)
            sent = []

            async def transport(prompt, allowance):
                assert key not in prompt and reference.revision not in prompt
                assert QUESTION in prompt and statement in prompt
                sent.append(prompt)
                return ResearchModelReply(proposal, input_tokens=len(prompt), output_tokens=3)

            adapter = ExtractiveEvidenceReader(transport, count_output=lambda s: len(s.split()))
            rt, reader = bound(adapter, grant, budget=180, count=lambda p: len(adapter.render(p)))
            answer = await memory.answer_from_evidence(QUESTION, (((reference,),),), reader=reader)
            assert answer.status == status and len(sent) == 1
            assert answer.input_tokens == rt.receipts[0].counted_input == len(sent[0])
            if status == "answered":
                assert answer.citations == (reference,) and answer.answer == statement
                assert answer.reader_answer == proposal and answer.answer_source == "evidence"
            else:
                assert not answer.answer and not answer.citations and answer.model_calls == 1

    asyncio.run(run())


@pytest.mark.parametrize(("texts", "proposal", "cap_cost", "expected"), [
    (("Aster opens Friday, except holidays.",), "Friday", 32, "Aster opens Friday, except holidays."),
    (("周五开放，节假日除外。",), "周五", 8, "周五开放，节假日除外。"),
    (("It is not open on Monday.",), "open", 9, "It is not open on Monday."),
    (("Atlas is green.",), "green", 10, "green"),
    (("Monday.", "Moved to Friday."), "Monday", 5, "Monday.\nMoved to Friday."),
    (("Except holidays.",), "holidays", 33, None),
])
def test_required_quote_retention_never_truncates(texts, proposal, cap_cost, expected):
    from agent_memory.retrieval.evidence_research_reader import ExtractiveEvidenceReader

    packet = json.dumps({"evidence": [{"text": t} for t in texts]})
    reader = ExtractiveEvidenceReader(None, count_output=lambda _: cap_cost)
    assert reader.complete_answer(packet, proposal, 32) == expected


def test_qualified_output_overflow_has_no_partial_answer(tmp_path):
    from agent_memory.retrieval.evidence_research_reader import (
        ExtractiveEvidenceReader, ResearchModelReply,
    )

    async def run():
        async def transport(*_):
            return ResearchModelReply("Friday", output_tokens=1)

        async with AgentMemory.local(tmp_path / "output.db", scope=SCOPE) as memory:
            _, short = await notes(memory)
            adapter = ExtractiveEvidenceReader(transport, count_output=len)
            rt, reader = bound(adapter, grant, count=lambda p: len(adapter.render(p)))
            blocked = await memory.answer_from_evidence(QUESTION, (((short,),),), reader=reader)
            assert blocked.status == "output_budget" and not blocked.answer and not blocked.citations
            assert not rt.receipts and blocked.model_calls == 0
            # Simulate a changed counter after dispatch. Final validation still applies.
            counts = iter((1, len(PHRASE)))
            adapter.count_output = lambda _: next(counts)
            result = await memory.answer_from_evidence(QUESTION, (((short,),),), reader=reader)
            assert result.status == "incomplete_answer" and result.output_tokens == 1
            assert result.answer is result.reader_answer is None and not result.citations
            assert len(rt.receipts) == result.model_calls == 1

    asyncio.run(run())


@pytest.mark.parametrize(("proposal", "source", "expected"), [
    ("12", "12.5", False), ("12", "-12", False),
    ("3", "1e-3", False), ("25", "25%", False),
    ("3", "3:30", False), ("50", "50/100", False),
    ("234", "1,234", False), ("12", "读数为12.5。", False),
    ("１２", "１２．５", False), ("12", "−12", False),
    ("2026-12", "2026-12-17", False), ("12", "€12", False),
    ("25", "25 %", False), ("5", ".5", False),
    ("234", "1 234", False), ("٢٥", "٢٥٪", False),
    ("12", "12kg", False), ("12.5", "Atlas is 12.5.", True),
    ("-12", "Atlas is -12.", True), ("1e-3", "Atlas is 1e-3.", True),
    ("25%", "Atlas is 25%.", True), ("3:30", "Atlas opens at 3:30.", True),
    ("12.", "Atlas is 12.", True), ("Friday.", "Atlas opens Friday.", True),
    ("周五", "周五开放。", True), ("day", "Friday", False),
    ("12", "12.5 or 12.", True), ("2026-12-17", "2026-12-17.", True),
    ("12 kg", "12 kg", True), ("12", "12, 13", True),
    ("٢٥٪", "٢٥٪", True), ("12 kg", "12 kg or 12.5 kg", True),
])
def test_extractive_numeric_literal_boundaries(proposal, source, expected):
    from agent_memory.retrieval.evidence_research_reader import ExtractiveEvidenceReader

    assert ExtractiveEvidenceReader._in_source(proposal, [{"text": source}]) is expected


@pytest.mark.parametrize(("source", "proposal", "cost", "expected"), [
    ("Atlas value is 12.5.", "12", 1, "abstained"),
    ("Atlas value is 12.5.", "12.5", 3, "answered"),
    ("Atlas value is -12.", "12", 1, "abstained"),
    ("Atlas value is 25%.", "25", 1, "abstained"),
    ("Atlas value is green.", "green", 32, "answered"),
    ("Atlas value is green.", "green", 33, "incomplete_answer"),
])
def test_extractive_numeric_and_final_output_budget_on_real_store(
    store, source, proposal, cost, expected,
):
    from agent_memory.retrieval.evidence_research_reader import (
        ExtractiveEvidenceReader, ResearchModelReply,
    )

    async def run():
        async with store() as (_, kernel, scope, _):
            memory = await AgentMemory(kernel, scope).initialize()
            key = (await memory.observe(source)).event_id
            ref = SourceEvidence.from_quote(key, source)

            async def transport(prompt, allowance):
                assert source in prompt and allowance.max_output_tokens == 32
                # Unknown provider usage must not bypass the local output cap.
                return ResearchModelReply(proposal, input_tokens=len(prompt))

            adapter = ExtractiveEvidenceReader(transport, count_output=lambda _: cost)
            rt, reader = bound(adapter, grant, count=lambda p: len(adapter.render(p)))
            result = await memory.answer_from_evidence("Atlas", (((ref,),),), reader=reader)
            assert result.status == expected
            assert result.model_calls == len(rt.receipts) == 1
            assert result.output_tokens is None
            if expected == "answered":
                assert result.answer == proposal and result.citations == (ref,)
            else:
                assert result.answer is result.reader_answer is None and not result.citations

    asyncio.run(run())


@pytest.mark.parametrize("reply_mode", ["valid", "unknown", "duplicate", "bool", "malformed",
                                        "duplicate_key", "empty_support", "abstain", "empty", "blank"])
def test_generative_proposal_keeps_host_provenance_and_unverified_support(store, reply_mode):
    from agent_memory.retrieval.evidence_research_reader import (
        GenerativeEvidenceReader, ResearchModelReply,
    )

    async def run():
        async with store() as (_, kernel, scope, _):
            memory = await AgentMemory(kernel, scope).initialize()
            texts = ("Atlas opens Monday.", "Atlas correction: Friday, except holidays.")
            items = []
            for t in texts:
                items.append(SourceEvidence.from_quote((await memory.observe(t)).event_id, t))
            refs = tuple(items)
            sent = []
            answer = "Friday, but closed on holidays."

            async def transport(prompt, allowance):
                sent.append(prompt)
                data = json.loads(prompt.split("INPUT_JSON=", 1)[1])
                assert {r["text"] for r in data["evidence"]} == set(texts)
                ordinal = next(r["number"] for r in data["evidence"] if r["text"] == texts[1])
                replies = {
                    "valid": json.dumps({"answer": answer, "evidence": [ordinal]}),
                    "unknown": json.dumps({"answer": answer, "evidence": [999]}),
                    "duplicate": json.dumps({"answer": answer, "evidence": [ordinal, ordinal]}),
                    "bool": json.dumps({"answer": answer, "evidence": [True]}),
                    "malformed": "not JSON",
                    "empty": "",
                    "blank": "  \n ",
                    "duplicate_key": '{"answer":"Friday","answer":"Monday","evidence":[1]}',
                    "empty_support": json.dumps({"answer": answer, "evidence": []}),
                    "abstain": '{"answer":"","evidence":[]}',
                }
                raw = replies[reply_mode]
                # EOS/whitespace-only decoding still consumed generated tokens.
                return ResearchModelReply(raw, input_tokens=len(prompt.split()),
                                          output_tokens=max(1, len(raw.split())))

            audit = []
            adapter = GenerativeEvidenceReader(transport, count_output=lambda s: len(s.split()),
                                               audit=audit.append)
            rt, reader = bound(adapter, grant, budget=512,
                               count=lambda s: len(adapter.render(s).split()))
            result = await memory.answer_from_evidence(QUESTION, ((refs,),), reader=reader)
            assert result.model_calls == 1 and len(sent) == 1
            assert result.input_tokens == result.counted_input == len(sent[0].split())
            assert rt.receipts[-1].outcome == "completed"
            reasons = {
                "valid": "accepted", "unknown": "ordinal_invalid",
                "duplicate": "ordinal_duplicate", "bool": "ordinal_invalid",
                "malformed": "invalid_json", "duplicate_key": "invalid_json",
                "empty": "empty_decoded", "blank": "empty_decoded",
                "empty_support": "ordinal_missing", "abstain": "explicit_abstain",
            }
            assert len(audit) == 1 and audit[0]["reason"] == reasons[reply_mode]
            assert set(audit[0]) == {"reason", "rendered_tokens", "output_cap_reached"}
            assert not audit[0]["output_cap_reached"]
            if reply_mode in ("empty", "blank"):
                assert audit[0]["rendered_tokens"] is None
                assert result.output_tokens == 1
            if reply_mode == "valid":
                assert result.status == "proposed" and result.answer == answer
                assert set(result.citations) == set(refs)
                assert result.reader_citations == (refs[1],)
            else:
                assert result.status == "abstained" and result.answer is None
                assert not result.citations and not result.reader_citations

    asyncio.run(run())


@pytest.mark.parametrize("erase_at", ["grant", "transport"])
def test_generative_proposal_cannot_escape_source_revocation(tmp_path, erase_at):
    from agent_memory.retrieval.evidence_research_reader import (
        GenerativeEvidenceReader, ResearchModelReply,
    )

    async def run():
        async with AgentMemory.local(tmp_path / "generative.db", scope=SCOPE) as memory:
            _, ref = await notes(memory)
            calls = []

            async def authorize(*_):
                if erase_at == "grant":
                    await memory.forget(memory_ids=[ref.source_id], erase=True)
                return True

            async def transport(prompt, allowance):
                calls.append(prompt)
                await memory.forget(memory_ids=[ref.source_id], erase=True)
                raw = '{"answer":"Friday, excluding holidays.","evidence":[1]}'
                return ResearchModelReply(raw, input_tokens=len(prompt.split()),
                                          output_tokens=len(raw.split()))

            adapter = GenerativeEvidenceReader(transport, count_output=lambda s: len(s.split()))
            _, reader = bound(adapter, authorize, budget=512,
                              count=lambda s: len(adapter.render(s).split()))
            result = await memory.answer_from_evidence(QUESTION, (((ref,),),), reader=reader)
            assert result.status == "delivery_changed" and not result.answer
            assert not result.citations and not result.reader_citations
            assert len(calls) == result.model_calls == int(erase_at == "transport")

    asyncio.run(run())


@pytest.mark.parametrize("raw,reason", [
    ("1: Friday", "accepted"), ("1,1: Friday", "ordinal_duplicate"),
    ("999: Friday", "ordinal_invalid"), ("0: Friday", "ordinal_invalid"),
    ("Friday", "invalid_format"), ("1: Friday\n2: Monday", "invalid_format"),
    ("ABSTAIN", "explicit_abstain"), (" ", "empty_decoded"),
])
def test_compact_generation_reuses_native_provenance(store, raw, reason):
    from agent_memory.retrieval.evidence_research_reader import (
        CompactGenerativeEvidenceReader, ResearchModelReply,
    )

    async def run():
        async with store() as (_, kernel, scope, _):
            memory = await AgentMemory(kernel, scope).initialize()
            text = "Atlas correction: Friday, except holidays."
            ref = SourceEvidence.from_quote((await memory.observe(text)).event_id, text)
            audit = []

            async def transport(prompt, allowance):
                assert json.loads(prompt.split("INPUT_JSON=", 1)[1])["evidence"] == [
                    {"number": 1, "text": text}
                ]
                return ResearchModelReply(raw, input_tokens=len(prompt.split()), output_tokens=3)

            adapter = CompactGenerativeEvidenceReader(transport, count_output=lambda s: len(s.split()),
                                                      audit=audit.append)
            _, reader = bound(adapter, grant, budget=512,
                              count=lambda s: len(adapter.render(s).split()))
            refs = (ref,)
            result = await memory.answer_from_evidence(QUESTION, ((refs,),), reader=reader)
            assert result.model_calls == 1 and result.output_tokens == 3
            assert len(audit) == 1 and audit[0]["reason"] == reason
            if reason == "accepted":
                assert result.status == "proposed" and result.answer == "Friday"
                assert result.reader_citations == result.citations == (ref,)
            else:
                assert result.status == "abstained" and result.answer is None
                assert not result.citations and not result.reader_citations

    asyncio.run(run())


@pytest.mark.parametrize("when", ["normal", "grant", "transport", "budget"])
def test_grouped_reader_native_fragment_dispatch(store, when):
    from agent_memory.retrieval.evidence_research_reader import (
        GroupedGenerativeEvidenceReader, ResearchModelReply,
    )

    async def run():
        async with store() as (_, kernel, scope, _):
            memory = await AgentMemory(kernel, scope).initialize()
            before = "Atlas opens Monday."
            after = "Atlas correction: Friday except holidays."
            text = before + " Archived notes." * 35 + " " + after
            key = (await memory.observe(text)).event_id
            refs = tuple(SourceEvidence.from_quote(key, text, part) for part in (before, after))
            sent = []

            # Proxy counter only; the native path must count the complete
            # rendered template, not the raw packet or each excerpt separately.
            def measure(rendered):
                return (len(rendered.encode()) + 3) // 4

            async def authorize(*_):
                if when == "grant":
                    await memory.forget(memory_ids=[key], erase=True)
                return True

            async def transport(prompt, allowance):
                sent.append(prompt)
                data = json.loads(prompt.split("INPUT_JSON=", 1)[1])
                assert data == {"q": QUESTION, "e": [[[1, before], [2, after]]]}
                assert key not in prompt and "Archived notes" not in prompt
                if when == "transport":
                    await memory.forget(memory_ids=[key], erase=True)
                return ResearchModelReply("2: Friday except holidays.",
                                          input_tokens=measure(prompt), output_tokens=4)

            adapter = GroupedGenerativeEvidenceReader(transport, count_output=lambda s: len(s.split()))
            count = lambda packet: measure(adapter.render(packet))
            rt, reader = bound(adapter, authorize, budget=256, count=count)
            premises = ((refs,),)
            if when == "budget":
                preview = await memory.prepare_evidence(QUESTION, premises, reader=reader)
                assert preview.status == "covered" and preview.input_tokens <= 256
                rt, reader = bound(adapter, authorize, budget=preview.input_tokens - 1, count=count)

            result = await memory.answer_from_evidence(QUESTION, premises, reader=reader)
            if when == "normal":
                assert result.status == "proposed" and result.answer == "Friday except holidays."
                assert result.citations == refs and result.reader_citations == (refs[1],)
                assert result.input_tokens == result.counted_input == measure(sent[0])
                assert rt.receipts[0].counted_input == result.counted_input
            else:
                assert result.status == ("over_budget" if when == "budget" else "delivery_changed")
                assert not result.answer and not result.citations and not result.reader_citations
            assert len(sent) == result.model_calls == int(when in ("normal", "transport"))

    asyncio.run(run())


def test_grouped_reader_preserves_distinct_occurrences_and_rejects_control():
    from agent_memory.retrieval.evidence_research_reader import GroupedGenerativeEvidenceReader

    rows = [{"id": "a", "revision": "r1", "text": "周五"},
            {"id": "b", "revision": "r1", "text": "周五"},
            {"id": "a", "revision": "r1", "text": "节假日除外"}]
    packet = {"question": "何时开放？", "evidence": rows}
    rendered = GroupedGenerativeEvidenceReader.render(json.dumps(packet))
    assert json.loads(rendered.split("INPUT_JSON=", 1)[1]) == {
        "q": packet["question"], "e": [[[1, "周五"]], [[2, "周五"]], [[3, "节假日除外"]]]
    }
    assert "节假日除外" in rendered
    for marker in ("<|im_end|>", "</think>"):
        rows[0]["text"] = marker
        with pytest.raises(ValueError, match="reserved control token"):
            GroupedGenerativeEvidenceReader.render(json.dumps(packet))

