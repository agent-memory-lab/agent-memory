"""Offline transport contracts; no generation, labels or paid calls."""
import json
import unittest

from agent_memory.retrieval.evidence_research_reader import PROMPT, ResearchModelReply
from experiments.public_longmemeval import v8_projected_pair as bridge
from experiments.public_longmemeval import v8_ranked_pair as pair
from experiments.public_longmemeval.tests.test_v8_ranked_pair import data, freeze


def count(prompt):
    body = json.loads(prompt.split("INPUT_JSON=", 1)[1])
    rows = body.get("evidence", [])
    return 100 + 100 * len(rows) + 50 * sum("text_sha256" in r for r in rows)


class ProjectedNativePair(unittest.IsolatedAsyncioTestCase):
    async def test_native_dispatch_receipts_and_canonical_citations(self):
        original = freeze(*data())
        baseline = pair.repack(original, count=count, budget=1024, first_cap=300,
                               compact_references=True)
        self.assertEqual(len(baseline.initial), 1)
        reader_calls, planner_calls, verifier_calls, receipts = [], [], [], []

        async def read(prompt, allowance):
            reader_calls.append(prompt)
            rows = json.loads(prompt.split("INPUT_JSON=", 1)[1])["evidence"]
            self.assertEqual([r["key"] for r in rows], ["e1", "e2"])
            self.assertTrue(all(set(r) == {"key", "source_id", "text", "occurred_at"}
                                for r in rows))
            body = {"answer": "Oslo", "supports": [
                {"requirement_id": "fact", "evidence_keys": ["e1"]}], "gaps": []}
            return ResearchModelReply(json.dumps(body), count(prompt), 25, "stop")

        async def plan(prompt, allowance):
            planner_calls.append(prompt)
            return ResearchModelReply("[]", count(prompt), 2, "stop")

        async def review(prompt, allowance):
            verifier_calls.append(prompt)
            body = json.loads(prompt.split("INPUT_JSON=", 1)[1])
            row = body["proposal"]["supports"][0]
            self.assertEqual(row["evidence_keys"], ["e1"])
            reply = {"dispositions": [dict(row, state="supported")]}
            return ResearchModelReply(json.dumps(reply), count(prompt), 25, "stop")

        result = await bridge.run_projected_pair(
            baseline, first_cap=300, read=read, plan=plan, review=review,
            count=count, observe=lambda *r: receipts.append(r))
        self.assertEqual(result.first_cap, 300)
        self.assertEqual(result.baseline_fingerprint, baseline.fingerprint)
        self.assertNotEqual(result.projected_fingerprint, result.baseline_fingerprint)
        self.assertEqual(len(reader_calls), 2)
        self.assertEqual(reader_calls[0], reader_calls[1])
        self.assertEqual((len(planner_calls), len(verifier_calls)), (1, 1))
        self.assertTrue(all(not p.startswith(PROMPT)
                            for p in planner_calls + verifier_calls))
        self.assertEqual([r[0] for r in receipts],
                         ["rag", "candidate", "candidate", "candidate"])
        a, b = result.arms["rag"], result.arms["candidate"]
        self.assertEqual((a.result.answer, b.result.answer), ("Oslo", "Oslo"))
        self.assertEqual(a.result.evidence, b.result.evidence)
        self.assertEqual(len(a.result.evidence), 2)
        self.assertEqual(a.citations, b.citations)
        self.assertEqual(a.citations,
                         (("fact", (("session-0000.t0000", a.result.evidence[0].key),)),))
        self.assertTrue(all(r.text_sha256 and r.source_revision for r in a.result.evidence))

    async def test_wrong_format_and_drift_do_not_dispatch(self):
        calls = []
        async def read(prompt, allowance):
            calls.append(prompt)
            raise AssertionError("unexpected model dispatch")
        transport, count_input = bridge.bind_reader(read, count)
        with self.assertRaisesRegex(ValueError, "unexpected projected reader"):
            await transport('other INPUT_JSON={}', None)
        self.assertEqual(count_input('other INPUT_JSON={}'), 100)
        with self.assertRaises(ValueError):
            count_input(PROMPT + "{}")
        original = freeze(*data())
        baseline = pair.repack(original, count=count, budget=1024, first_cap=300,
                               compact_references=True)
        # Different caps can produce an identical packet and legacy fingerprint.
        changed = pair.repack(baseline, count=count, budget=1024, first_cap=301,
                              compact_references=True)
        self.assertEqual(changed.fingerprint, baseline.fingerprint)
        self.assertNotEqual(changed.first_cap, baseline.first_cap)
        for cap in (301, 1024, True):
            with self.subTest(cap=cap), self.assertRaisesRegex(ValueError, "drift"):
                await bridge.run_projected_pair(
                    baseline, first_cap=cap, read=read, plan=lambda *_: None,
                    review=lambda *_: None, count=count, observe=lambda *_: None)
        legacy = pair.FrozenPool(baseline.contract, baseline.order, baseline.initial,
                                 baseline.ranking_ms, baseline.compact_references)
        with self.assertRaisesRegex(ValueError, "missing pin"):
            await bridge.run_projected_pair(
                legacy, first_cap=300, read=read, plan=lambda *_: None,
                review=lambda *_: None, count=count, observe=lambda *_: None)
        self.assertEqual(calls, [])
