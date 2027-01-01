"""No external data or weights required for the paired delivery checks."""
import asyncio
import json
from copy import deepcopy

import pytest
from test_v8_evidence_answer import bound, grant

from agent_memory.retrieval.evidence_research_reader import ExtractiveEvidenceReader, ResearchModelReply
from experiments.public_longmemeval.v8_reader_delivery import coverage, labels, literal_digest, replay, turns


def session(name, *texts):
    return dict(source_id=name, occurred_at="2025-02-01T00:00:00+00:00",
                turns=[dict(role="user", content=s) for s in texts])


def test_occurrence_not_content_and_partial_not_full():
    raw = {"haystack_sessions": [[{"role": "system", "content": "x"},
                                 {"role": "user", "content": "same"},
                                 {"role": "user", "content": "same", "has_answer": True}]]}
    gold = labels(raw)
    assert gold == {"session-0000.t0001": (6, 10)}
    assert coverage([("session-0000.t0000", 0, 10)], gold)["any_turns"] == 0
    assert coverage([("session-0000.t0001", 2, 8)], gold) == dict(any_turns=1, full_turns=0, all_full=0)
    assert coverage([("session-0000.t0001", 6, 9), ("session-0000.t0001", 7, 10)], gold)["all_full"] == 1
    assert not coverage([], {})["all_full"]


def test_blind_inputs_reject_duplicate_occurrences_and_embedded_gold():
    s = session("session-0000", "Atlas opens Monday.")
    bad = deepcopy(s)
    bad["turns"][0]["has_answer"] = True
    for group in [[s, s], [bad]]:
        with pytest.raises(ValueError):
            turns(dict(case_id="case-a", sessions=group))


def test_sqlite_replay_freezes_coordinates_and_never_exports_text(tmp_path):
    sent = []

    class Recorder(ExtractiveEvidenceReader):
        async def __call__(self, packet, records, allowance):
            sent.append(json.loads(packet))
            return await super().__call__(packet, records, allowance)

    async def read(prompt, allowance):
        return ResearchModelReply("Monday", input_tokens=len(prompt.split()), output_tokens=1)

    adapter = Recorder(read, count_output=lambda s: len(s.split()))

    def count(prompt):
        return len(adapter.render(prompt).split())

    _, reader = bound(adapter, grant, budget=512, count=count)
    query = dict(case_id="case-a", question="When does Atlas open?", question_date="2025-03-01")
    record = dict(case_id="case-a", sessions=[
        session("session-0000", "Atlas opens Monday. " + "The office mailed a copy. " * 32),
        session("session-0001", "Atlas " * 850),
    ])
    result = asyncio.run(replay(tmp_path / "case.db", query, record, reader, sent, count))
    assert result["oversized"] == 1 and result["pool"] == ["session-0000.t0000"]
    whole, auto = (result["arms"][k] for k in ("whole", "discover"))
    assert auto["status"] == "proposed" and auto["sent"] == auto["delivered"]
    assert whole["calls"] == auto["calls"] == 1
    assert whole["input"] > auto["input"] > 0
    assert "Monday" not in json.dumps(result) and "Atlas" not in json.dumps(result)
    assert result["handoff"]["128"]["status"] == "over_budget"
    assert result["handoff"]["256"]["spans"] == whole["sent"]
    assert result["handoff"]["512"]["rendered_tokens"] == whole["input"]
    proposal = result["arms"]["focused"]
    assert proposal["status"] == "proposed"
    assert proposal["input"] == auto["input"] and proposal["delivered"] == auto["delivered"]
    assert proposal["literal"] == proposal["reader_literal"] == literal_digest("  MONDAY  ")
    assert literal_digest("1.5") != literal_digest("15")
    assert literal_digest(None) is None


def test_candidate_pool_not_prepacked_by_reader_limit(tmp_path):
    from agent_memory import AgentMemory, MemoryScope
    from experiments.public_longmemeval.v8_reader_delivery import CANDIDATE_LIMITS, ranked, seed

    async def check():
        question = "Atlas"
        record = dict(case_id="case-a", sessions=[session("session-0000", *[
            "Atlas " + "padding " * 120 + str(i) for i in range(8)])])
        rows = ranked(question, record)
        scope = MemoryScope("development", session_id="case-a")
        db = tmp_path / "wide.db"
        pipeline = await seed(db, scope, question, rows)
        async with AgentMemory.local(db, scope=scope, recall_pipeline=pipeline,
                                     limits=CANDIDATE_LIMITS) as memory:
            bundle = await memory.recall(question)
            assert len(bundle.relevant_memories) == 8
            assert bundle.token_estimate > 1200
            assert {m.id: m.text for m in bundle.relevant_memories} == {r.source_id: r.text for r in rows}
    asyncio.run(check())


def test_paired_reader_same_plan_and_separate_model_citations(tmp_path):
    from agent_memory.retrieval.evidence_research_reader import CompactGenerativeEvidenceReader, GenerativeEvidenceReader, SpanProposalReader

    sent = []

    class Extractive(ExtractiveEvidenceReader):
        async def __call__(self, packet, records, allowance):
            sent.append(json.loads(packet))
            return await super().__call__(packet, records, allowance)

    class Generative(GenerativeEvidenceReader):
        async def __call__(self, packet, records, allowance):
            sent.append(json.loads(packet))
            return await super().__call__(packet, records, allowance)

    class Compact(CompactGenerativeEvidenceReader):
        async def __call__(self, packet, records, allowance):
            sent.append(json.loads(packet))
            return await super().__call__(packet, records, allowance)

    class Span(SpanProposalReader):
        async def __call__(self, packet, records, allowance):
            sent.append(json.loads(packet))
            return await super().__call__(packet, records, allowance)

    async def compact_generate(prompt, allowance):
        assert json.loads(prompt.split("INPUT_JSON=", 1)[1])["evidence"]
        return ResearchModelReply("1: Monday", input_tokens=len(prompt.split()), output_tokens=2)

    async def extract(prompt, allowance):
        return ResearchModelReply("Monday", input_tokens=len(prompt.split()), output_tokens=1)

    async def generate(prompt, allowance):
        data = json.loads(prompt.split("INPUT_JSON=", 1)[1])
        assert data["evidence"]
        raw = '{"answer":"Monday","evidence":[1]}'
        return ResearchModelReply(raw, input_tokens=len(prompt.split()), output_tokens=1)

    extractive = Extractive(extract, count_output=lambda s: len(s.split()))
    audit = []
    generative = Generative(generate, count_output=lambda s: len(s.split()), audit=audit.append)
    span = Span(extract, count_output=lambda s: len(s.split()), audit=audit.append)
    _, span_reader = bound(span, grant, budget=512, count=lambda s: len(span.render(s).split()))
    from examples.v8_span_selector import SpanQAReader

    async def discriminate(packet, allowance):
        sent.append(json.loads(packet))
        return 1, "Monday", len(packet.split())

    qa = SpanQAReader(discriminate, count_output=lambda s: len(s.split()), audit=audit.append)
    _, qa_reader = bound(qa, grant, budget=512, count=lambda s: len(s.split()))
    compact = Compact(compact_generate, count_output=lambda s: len(s.split()), audit=audit.append)
    _, compact_reader = bound(compact, grant, budget=512,
                              count=lambda s: len(compact.render(s).split()))
    count = lambda s: len(extractive.render(s).split())
    _, reader = bound(extractive, grant, budget=512, count=count)
    _, generator = bound(generative, grant, budget=512,
                         count=lambda s: len(generative.render(s).split()))
    query = dict(case_id="case-paired", question="When does Atlas open?", question_date="2025-03-01")
    record = dict(case_id="case-paired", sessions=[
        session("session-0000", "Atlas opens Monday."),
    ])
    result = asyncio.run(replay(tmp_path / "paired.db", query, record, reader, sent,
                                count, generative=generator, generative_audit=audit, compact=compact_reader, span=span_reader, spanqa=qa_reader))
    pair = result["paired"]
    assert pair["planned"] == result["handoff"]["256"]["spans"]
    for arm in pair["arms"].values():
        assert arm["calls"] == 1 and arm["sent"] == pair["planned"] == arm["delivered"]
    assert pair["arms"]["span"]["declared"] == pair["planned"]
    assert pair["arms"]["spanqa"]["declared"] == pair["planned"]
    assert pair["arms"]["spanqa"]["output"] == 0
    assert pair["native_plan"]["spans"] == pair["arms"]["native256"]["sent"]
    assert 0 < pair["native_plan"]["tokens"] == pair["arms"]["native256"]["input"] <= 256
    assert pair["arms"]["native256"]["output"] == 0
    assert pair["rescue_plan"] == pair["native_plan"]
    assert pair["arms"]["native256_rescue"]["output"] == 0
    assert pair["arms"]["extractive"]["declared"] == []
    assert pair["arms"]["generative"]["declared"] == pair["planned"]
    assert pair["arms"]["generative"]["status"] == "proposed"
    assert pair["arms"]["generative"]["generation_audit"]["reason"] == "accepted"
    assert pair["arms"]["compact"]["declared"] == pair["planned"]
    assert pair["arms"]["compact"]["status"] == "proposed"
    assert pair["arms"]["compact"]["generation_audit"]["reason"] == "accepted"
    assert pair["arms"]["extractive"]["generation_audit"] is None
    assert "Monday" not in json.dumps(result)


def test_generation_audit_cap_is_not_a_failure_class():
    from experiments.public_longmemeval.v8_reader_delivery import validate_generation_audit

    record = dict(reason="accepted", rendered_tokens=47, output_cap_reached=True)
    validate_generation_audit(record, 1, 48, [[1, 2, 3]])
    with pytest.raises(ValueError):
        validate_generation_audit(record, 1, 47, [])
    with pytest.raises(ValueError):
        validate_generation_audit(record, 0, 0, [])
    with pytest.raises(ValueError):
        validate_generation_audit({**record, "text": "private"}, 1, 48, [])
    validate_generation_audit(dict(reason="empty_decoded", rendered_tokens=None,
                                   output_cap_reached=False), 1, 1, [])


def test_host_span_requires_one_source_and_complete_numeric_literal():
    from agent_memory.retrieval.evidence_research_reader import SpanProposalReader

    reader = SpanProposalReader(lambda: None, count_output=len)
    packet = json.dumps({"evidence": [{"text": "Atlas 12.5%"}, {"text": "Atlas opens Monday."}]})
    for answer, expected in (("Atlas", []), ("12", []), ("12.5%", [1]), ("Tuesday", []),
                             ("Monday", [2]), ("ABSTAIN", [])):
        assert reader._parse_reply(answer, packet)["evidence"] == expected


def test_span_shadow_requires_question_anchors_and_new_answer():
    from experiments.public_longmemeval.v8_reader_delivery import span_supported

    assert span_supported("When does Atlas open?", "Monday", "Atlas will open Monday.")
    assert not span_supported("When does Atlas open?", "Monday", "Orion will open Monday.")
    assert not span_supported("When does Atlas open?", "Atlas", "Atlas will open Monday.")
    assert not span_supported("When?", "Monday", "Monday.")


def test_speaker_order_preserves_alternate_sources_and_neutral_queries():
    from experiments.public_longmemeval.v8_reader_delivery import speaker_order

    s = session("s", *["Atlas"] * 16)
    for turn in s["turns"][:8]:
        turn["role"] = "assistant"
    rows = list(turns(dict(case_id="case-a", sessions=[s])).values())
    assert speaker_order("Where is Atlas?", rows) == rows[:8]
    assert speaker_order("What did I say?", rows) == rows[8:14] + rows[:2]
    assert speaker_order("What did you tell me?", rows) == rows[:8]
    assert speaker_order("Can you recall my plans?", rows) == rows[8:14] + rows[:2]


def test_spanqa_legal_context_and_null():
    from examples.v8_span_selector import best_context_span

    offsets = [(0, 0), (0, 1), (0, 0), (0, 3), (4, 7), (9, 12)]
    sequence = [None, 0, None, 1, 1, 1]
    regions = [(0, 7), (9, 12)]
    # Highest start/end are on different sources. Neither may cross a boundary.
    start = [0, 99, 0, 9, 1, 0]
    end = [0, 99, 0, 1, 6, 10]
    assert best_context_span(start, end, offsets, sequence, regions) == (1, 0, 7)
    assert best_context_span(start, end, offsets, sequence, regions, max_span=1) is None
    assert best_context_span([20] + start[1:], end, offsets, sequence, regions) is None
    with pytest.raises(ValueError):
        best_context_span([float("nan")] + start[1:], end, offsets, sequence, regions)


def test_rescue_ordinary_keeps_baseline_and_qualified_turns(tmp_path):
    from agent_memory import AgentMemory, MemoryScope
    from experiments.public_longmemeval.v8_reader_delivery import (
        CANDIDATE_LIMITS, ranked, seed, rescue_ordinary,
    )
    from agent_memory.retrieval.premise_discovery import ranked_evidence

    async def check():
        question = "Where is Atlas?"
        scope = MemoryScope("development", session_id="case-rescue")
        record = dict(case_id="case-rescue", sessions=[session(
            "session-0000", "Atlas is in Paris. " + "The office filed paperwork. " * 58,
            "Atlas is near Lyon. " + "The archive closed. " * 55,
        )])
        rows = ranked(question, record)
        db = tmp_path / "rescue.db"
        pipeline = await seed(db, scope, question, rows)
        async with AgentMemory.local(db, scope=scope, recall_pipeline=pipeline,
                                     limits=CANDIDATE_LIMITS) as memory:
            bundle = await memory.recall(question)
            count = lambda p: sum(len(e["text"].split()) for e in json.loads(p)["evidence"]) + 8
            baseline = ranked_evidence(question, bundle, count_input=count, input_budget=256, item_limit=8)
            result = rescue_ordinary(question, bundle, baseline, count)
            assert len(baseline.citations) == 1 and len(result.citations) == 2
            assert {r.source_id for r in baseline.citations} <= {r.source_id for r in result.citations}
            assert result.input_tokens <= 256
            assert result.status == "partial"
            for ref in result.citations:
                text = next(m.text for m in bundle.relevant_memories if m.id == ref.source_id)
                assert ref.span.start == 0 and "Atlas" in text[:ref.span.end]
    asyncio.run(check())


def test_bm25_native_control_independent_rank_and_frozen_receipt(tmp_path, monkeypatch):
    from copy import deepcopy
    from examples.v8_span_selector import SpanQAReader
    from experiments.public_longmemeval import v8_reader_delivery as delivery

    sent, audit = [], []
    s = session("session-0000", *["Atlas opens Monday."] * 16)
    for turn in s["turns"][:8]:
        turn["role"] = "assistant"
    record = dict(case_id="case-bm25", sessions=[s])
    query = dict(case_id="case-bm25", question="What did I say about Atlas?", question_date="2025-03-01")
    monkeypatch.setattr(delivery, "bm25", lambda question, rows, depth: [r.source_id for r in rows[:depth]])
    raw = delivery.ranked(query["question"], record, role_aware=False)
    promoted = delivery.ranked(query["question"], record)
    assert raw != promoted and all(r.text.startswith("assistant: ") for r in raw)

    async def discriminate(packet, allowance):
        sent.append(json.loads(packet))
        return 1, "Monday", len(packet.split())

    qa = SpanQAReader(discriminate, count_output=lambda s: len(s.split()), audit=audit.append)
    _, bound_qa = bound(qa, grant, budget=512, count=lambda s: len(s.split()))
    trace = asyncio.run(delivery.bm25_native_control(
        tmp_path / "bm25.db", query, record, bound_qa, sent, audit))
    assert trace["ranking"] == [r.source_id for r in raw]
    assert trace["reader"]["calls"] == 1
    assert trace["reader"]["input"] == trace["plan"]["tokens"] <= 256
    assert trace["reader"]["output"] == 0
    assert "Monday" not in json.dumps(trace)
    first = raw[0]
    gold = {first.source_id: (len("assistant: "), len(first.text))}
    scored = delivery.score_bm25_native(trace, raw, gold, literal_digest("Monday"), False)
    assert scored["exact"] == 1 and scored["pool_all"] == 1
    for field in ("ranking", "count", "citation"):
        altered = deepcopy(trace)
        if field == "ranking":
            altered["ranking"].reverse()
        elif field == "count":
            altered["reader"]["input"] += 1
        else:
            altered["reader"]["declared"] = [["foreign", 0, 1]]
        with pytest.raises(ValueError):
            delivery.score_bm25_native(altered, raw, gold, literal_digest("Monday"), False)
