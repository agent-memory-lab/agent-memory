import asyncio
import json
from experiments.public_longmemeval import v8_handoff_reader as h


def test_no_call_and_non_text_reference_are_not_exact():
    for reason in ("output_budget", "no_plan"):
        rec = dict(calls=0, status=reason)
        m = h.metrics(rec, {"a": (0, 2)}, None, 1)
        assert m["exact"] == m["raw_exact"] == m["read_complete"] == 0
        assert m["no_return_answerable"] == 1
        assert h.metrics(rec, {}, None, 0)["false_return"] == 0


def test_shared_template_unique_location_does_not_certify_support():
    adapter = h.LocatedSpan(lambda *_: None, count_output=len)
    packet = json.dumps(dict(question="When?", evidence=[{"text": "Monday"}, {"text": "Monday"}]))
    assert adapter.render(packet) == h.ExtractiveEvidenceReader.render(packet)
    assert adapter._parse_reply("Monday", packet)["evidence"] == []
    assert adapter._parse_reply("ABSTAIN", packet)["answer"] == ""
    assert adapter._parse_reply("1", packet.replace("Monday", "1.5"))["evidence"] == []


def test_real_guarded_dispatch_and_output_block(tmp_path):
    async def run():
        scope = h.src.MemoryScope("development", session_id="test")
        db = tmp_path / "test.db"
        question = "What color was the gate?"
        source = ["The gate was silver." + " The gate faces west." * 10,
                  "The window was blue." + " The window faces east." * 10]
        rows = [h.src.BlindSession(f"row-{i}", f"2025-01-0{i+1}T00:00:00+00:00", s)
                for i, s in enumerate(source)]
        pipe = h.plan.EnvelopePool(await h.src.seed(db, scope, question, rows))
        pipe.arm = "envelope"
        def count(text):
            return len(text.split())
        def predict(text):
            return h.ResearchModelReply("silver", count(text), 1)
        async with h.src.AgentMemory.local(db, scope=scope, recall_pipeline=pipe,
                                           limits=h.src.CANDIDATE_LIMITS) as memory:
            _, bundle, _ = await memory._evidence_candidates(question)
            refs = tuple(h.SourceEvidence.from_quote(r.source_id, r.text) for r in rows)
            packet = h.plan.minimum_evidence(h.plan.snapshot_delivery_bundle(bundle), question,
                ((refs,),), count_input=lambda p: count(h.LocatedSpan.render(p)),
                input_budget=256, item_limit=8)
            args = (memory, question, refs, packet.prompt, packet.input_tokens)
            block = await h.dispatch(*args, h.ExtractiveEvidenceReader, count, predict)
            assert block["status"] == "output_budget" and not block["calls"]
            out = await h.dispatch(*args, h.LocatedSpan, count, predict)
            assert out["status"] == "proposed" and out["calls"] == 1
            assert out["declared"] == h.src.coordinates(refs[:1])
            assert h.metrics(out, {}, None, 0)["false_return"] == 1
            await memory.forget(memory_ids=[rows[0].source_id], erase=True)
            gone = await memory.answer_from_evidence(
                question, ((refs,),), reader=h.plan.bind(type("Token", (), {
                    "__call__": lambda self, text, **kwargs: type("IDs", (), {"input_ids": text.split()})()
                })())[1])
            assert gone.status == "missing_premise" and gone.total_model_calls == 0
    asyncio.run(run())

def test_cls_null_and_cross_source_predictions_are_rejected():
    from experiments.public_longmemeval.v8_null_span_reader import best_context_span
    def best(starts, ends):
        return best_context_span(starts, ends, [(0, 0), (0, 2), (4, 6)], [None, 1, 1], [(0, 2), (4, 6)])
    assert best([2, 2, 0], [2, 2, 0]) is None
    assert best([3, 5, 0], [3, 0, 5]) is None
    assert best([1, 2, 0], [1, 3, 0]) == (1, 0, 2)
