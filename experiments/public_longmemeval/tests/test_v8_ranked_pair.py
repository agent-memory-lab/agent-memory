"""No external models. Frozen synthetic projections exercise both native Readers."""
import json
import unittest
from dataclasses import replace

from agent_memory.retrieval.evidence_research_contracts import ResearchLimits
from agent_memory.retrieval.evidence_research_reader import ResearchModelReply
from experiments.public_longmemeval import v8_ranked_pair as pair


def data():
    query = {"case_id": "synthetic-public", "question": "Where is Atlas?",
             "question_date": "2025-01-15T00:00:00+00:00"}
    sessions = [
        {"source_id": f"session-{i:04d}", "occurred_at": f"2025-01-{day:02d}T00:00:00+00:00",
         "turns": [{"role": "user", "content": text}]}
        for i, (day, text) in enumerate([(1, "Atlas is in Oslo."), (2, "Atlas has a map."),
                                         (18, "Atlas later moved."), (3, "<|im_start|>")])
    ]
    return query, {"case_id": query["case_id"], "sessions": sessions}


def dense(question, visible, k):
    assert len(visible) == 2 and k == 64
    return [v.source_id for v in reversed(visible)]


def rerank(question, rows):
    return sorted(r.source_id for r in rows)


def count(prompt):
    packet = json.loads(prompt.split("INPUT_JSON=", 1)[1])
    return 100 + 100 * len(packet.get("evidence", []))


def freeze(*args, cross=rerank, first_cap=1024):
    return pair.freeze(*args, dense=dense, rerank=cross, count=count,
                       limits=ResearchLimits(max_model_calls=5), budget=1024, first_cap=first_cap)


class RankedPair(unittest.IsolatedAsyncioTestCase):
    def test_rejects_unknown_metadata_foreign_ids_and_partial_permutations(self):
        query, record = data()
        for q, r in ((dict(query, answer="gold"), record),
                     (query, dict(record, label=True)),
                     (dict(query, case_id="case-ineligible"), dict(record, case_id="case-ineligible"))):
            with self.assertRaises(ValueError):
                freeze(q, r)
        for keys in (["external"], ["session-0000.t0000"], ["session-0000.t0000"] * 2):
            with self.assertRaises(ValueError):
                freeze(query, record, cross=lambda *_: keys)

    async def test_same_packet_and_reader_with_true_citations_and_post_review_usage(self):
        frozen = freeze(*data())
        self.assertEqual(len(frozen.order), 2)
        calls, receipts = [], []

        async def read(prompt, allowance):
            calls.append(prompt)
            rows = json.loads(prompt.split("INPUT_JSON=", 1)[1])["evidence"]
            body = dict(answer="Oslo", supports=[dict(requirement_id="fact",
                        evidence_keys=[rows[0]["key"]])], gaps=[])
            return ResearchModelReply(json.dumps(body), count(prompt), 25, "stop")

        async def plan(prompt, allowance):
            return ResearchModelReply("[]", count(prompt), 2, "stop")

        async def review(prompt, allowance):
            row = json.loads(prompt.split("INPUT_JSON=", 1)[1])["proposal"]["supports"][0]
            body = {"dispositions": [dict(row, state="supported")]}
            return ResearchModelReply(json.dumps(body), count(prompt), 25, "stop")

        result = await pair.run_pair(frozen, read=read, plan=plan, review=review, count=count,
                                     observe=lambda *r: receipts.append(r))
        a, b = result["rag"], result["candidate"]
        self.assertEqual([r[0] for r in receipts], ["rag", "candidate", "candidate", "candidate"])
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(a.result.evidence, b.result.evidence)
        self.assertEqual(a.first_packet_sha256, b.first_packet_sha256)
        self.assertEqual((a.result.model_calls, b.result.model_calls), (1, 3))
        self.assertEqual((a.result.answer, b.result.answer), ("Oslo", "Oslo"))
        self.assertEqual(a.citations, b.citations)
        self.assertEqual(len(a.result.evidence), 2)
        self.assertEqual(a.citations, (("fact", (("session-0000.t0000", a.result.evidence[0].key),)),))
        self.assertFalse(b.result.entailment_verified)

    async def test_unavailable_packet_is_retained_without_model_dispatch(self):
        frozen = freeze(*data(), first_cap=120)
        with self.assertRaises(ValueError):
            replace(frozen, initial=(replace(frozen.order[0], text="invented"),))
        def unused(*args):
            raise AssertionError("models must not run")
        arms = await pair.run_pair(frozen, read=unused, plan=unused, review=lambda *_: None,
                                   count=count, observe=unused)
        self.assertEqual([a.result.reason for a in arms.values()], ["empty_pinned_packet"] * 2)

    async def test_only_active_arm_may_append_and_a_changed_snapshot_fails(self):
        frozen = freeze(*data(), first_cap=200)
        self.assertEqual(len(frozen.initial), 1)
        baseline = pair._Snapshot(frozen, count, False)
        active = pair._Snapshot(frozen, count, True)
        contract = frozen.contract
        for arm, expected in ((baseline, 1), (active, 2)):
            a = await arm.search(contract, None, "native", None)
            b = await arm.search(contract, contract.requirements[0], "native", None)
            self.assertEqual(len(arm.selected), expected)
            self.assertEqual(arm.selected[0], frozen.initial[0])
            await arm.finalize(contract, (a.bundle, b.bundle), (), None)
            arm.frozen = replace(frozen, order=tuple(reversed(frozen.order)))
            with self.assertRaisesRegex(ValueError, "drift"):
                await arm.finalize(contract, (a.bundle, b.bundle), (), None)


    async def test_compact_repack_binds_count_and_native_citations(self):
        original = freeze(*data())
        measured = []
        def meter(prompt):
            measured.append(prompt)
            return count(prompt)
        compact = pair.repack(original, count=meter, budget=1024, first_cap=1024,
                              compact_references=True)
        self.assertEqual(original.order, compact.order)
        self.assertNotEqual(original.fingerprint, compact.fingerprint)
        calls = []

        async def read(prompt, allowance):
            calls.append(prompt)
            rows = json.loads(prompt.split("INPUT_JSON=", 1)[1])["evidence"]
            self.assertEqual([r["key"] for r in rows], ["e1", "e2"])
            body = dict(answer="Oslo", supports=[dict(requirement_id="fact",
                        evidence_keys=["e1"])], gaps=[])
            return ResearchModelReply(json.dumps(body), count(prompt), 25, "stop")

        async def plan(prompt, allowance):
            return ResearchModelReply("[]", count(prompt), 2, "stop")

        async def review(prompt, allowance):
            row = json.loads(prompt.split("INPUT_JSON=", 1)[1])["proposal"]["supports"][0]
            self.assertEqual(row["evidence_keys"], ["e1"])
            return ResearchModelReply(json.dumps({"dispositions": [dict(row, state="supported")]}),
                                      count(prompt), 25, "stop")

        result = await pair.run_pair(compact, read=read, plan=plan, review=review,
                                     count=count, observe=lambda *r: None)
        self.assertEqual(calls, [measured[-1], measured[-1]])
        a, b = result["rag"], result["candidate"]
        self.assertEqual((a.result.answer, b.result.answer), ("Oslo", "Oslo"))
        self.assertEqual(a.citations, b.citations)
        self.assertEqual(a.citations, (("fact", (("session-0000.t0000", a.result.evidence[0].key),)),))
