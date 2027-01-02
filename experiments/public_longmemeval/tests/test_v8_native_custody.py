"""The private custody boundary uses only synthetic prediction content."""
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from experiments.public_longmemeval import v8_native_custody as custody
from experiments.public_longmemeval import v8_paired_acceptance as audit


class NativeCustodyTest(unittest.TestCase):
    def setUp(self):
        self.ids = (Path(custody.__file__).parent / "protocol" /
                    "development.case-ids.json").read_bytes()
        ids = sorted(custody.development_ids(self.ids))
        self.scoring = dict(schema=audit.TERMINAL_SCHEMA, split="development",
                            limits=dict(calls=100, tokens=3000, input=20, output=5),
                            **{k: audit.digest(k) for k in audit.PINS},
                            cases=[dict(case_id=k, conversation_id=k, abstain=i < 6,
                                        rag_packet_sha256=audit.digest([k, "r"]),
                                        candidate_packet_sha256=audit.digest([k, "c"]))
                                   for i, k in enumerate(ids)])
        self.blind = custody.dispatch_contract(self.scoring, audit.digest(self.scoring), self.ids)
        self.pin = audit.digest(self.blind)
        self.seal = dict(schema=custody.SEAL, dispatch_sha256=self.pin,
                         arms={a: [] for a in custody.ARMS})
        for a in custody.ARMS:
            for case in self.blind["cases"]:
                k, packet = case["case_id"], case[a + "_packet_sha256"]
                reason = "empty_pinned_packet"
                row = dict(case_id=k, calls=[], proposal_status="invalid",
                           views=dict.fromkeys(audit.VIEWS),
                           terminal=dict(reason=reason, packet_sha256=packet,
                               receipt_sha256=audit._terminal_digest(
                                   k, self.pin, self.blind[a + "_sha256"], a, reason, packet)))
                self.seal["arms"][a].append(dict(receipt=row, answer=None, evidence=[], citations=[]))

    def test_blind_contains_no_scoring_metadata(self):
        encoded = json.dumps(self.blind)
        for key in ("abstain", "conversation_id", "judge_sha256"):
            self.assertNotIn(key, encoded)
        self.assertEqual(len(custody.validate_dispatch(self.blind, self.pin, self.ids)), 50)
        changed = copy.deepcopy(self.scoring)
        changed["cases"][0]["abstain"] = False
        self.assertEqual(custody.dispatch_contract(changed, audit.digest(changed), self.ids),
                         self.blind)
        changed["split"] = "holdout"
        with self.assertRaises(ValueError):
            custody.dispatch_contract(changed, audit.digest(changed), self.ids)

    def test_receipt_cohort_and_premature_judge(self):
        custody.validate_predictions(self.seal, self.blind, self.pin, self.ids)
        for edit in (lambda s: s["arms"]["rag"].pop(),
                     lambda s: s["arms"]["rag"].reverse(),
                     lambda s: s["arms"]["rag"][0]["receipt"]["views"].update(correctness="yes"),
                     lambda s: s["arms"]["rag"][0].update(answer="invented")):
            bad = copy.deepcopy(self.seal)
            edit(bad)
            with self.assertRaises(ValueError):
                custody.validate_predictions(bad, self.blind, self.pin, self.ids)

    def test_native_final_evidence_binding(self):
        a = "rag"
        item = self.seal["arms"][a][0]
        row = item["receipt"]
        packet = row.pop("terminal")["packet_sha256"]
        row.update(calls=[dict(role="reader", input=10, output=2,
                              prompt_sha256=audit.digest("input"),
                              response_sha256=audit.digest("output"))],
                   proposal_status="hypothesis")
        row["generation"] = dict(packet_sha256=packet, receipt_sha256=audit._generation_digest(
            row, self.pin, self.blind[a + "_sha256"], a, packet))
        text = "synthetic evidence"
        item.update(answer="synthetic", evidence=[dict(key="k", source_id="s", text=text,
                    text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                    occurred_at=None, source_revision=None)], citations=[["fact", [["s", "k"]]]])
        custody.validate_predictions(self.seal, self.blind, self.pin, self.ids)
        item["citations"][0][1][0][0] = "foreign"
        with self.assertRaises(ValueError):
            custody.validate_predictions(self.seal, self.blind, self.pin, self.ids)

    @unittest.skipUnless(os.name == "posix", "POSIX private storage")
    def test_no_overwrite_and_independent_digest(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(FileNotFoundError):
                custody.freeze(root, self.seal, self.blind, self.pin, self.ids)
            custody.reserve(root, self.blind, self.pin, self.ids)
            with self.assertRaises(FileExistsError):
                custody.reserve(root, self.blind, self.pin, self.ids)
            digest = custody.freeze(root, self.seal, self.blind, self.pin, self.ids)
            self.assertEqual(custody.read(root, digest, self.blind, self.pin, self.ids), self.seal)
            with self.assertRaises(FileExistsError):
                custody.freeze(root, self.seal, self.blind, self.pin, self.ids)
            with self.assertRaises(ValueError):
                custody.read(root, audit.digest("wrong"), self.blind, self.pin, self.ids)
            (Path(root) / "predictions.json").chmod(0o644)
            with self.assertRaises(ValueError):
                custody.read(root, digest, self.blind, self.pin, self.ids)


    @unittest.skipUnless(os.name == "posix", "POSIX private storage")
    def test_isolated_scoring_preserves_zero_call_failures(self):
        def forbidden(*args):
            raise AssertionError("a failed delivery must not invoke a judge")
        with tempfile.TemporaryDirectory() as root:
            custody.reserve(root, self.blind, self.pin, self.ids)
            digest = custody.freeze(root, self.seal, self.blind, self.pin, self.ids)
            report = custody.score_private(
                root, digest, self.blind, self.pin, self.ids, self.scoring,
                audit.digest(self.scoring), render_judge=forbidden, judge=forbidden, max_judge_calls=0)
            self.assertEqual(report["strict"]["n"], 50)
            self.assertEqual(report["supported_correct"]["n"], 44)
            self.assertEqual(report["strict"]["rag"], 0)
            self.assertEqual(report["logical_usage"]["candidate"]["calls"], 0)
            self.assertFalse(report["formal_gate"] or report["sota"])
            changed = copy.deepcopy(self.scoring)
            changed["limits"]["input"] += 1
            with self.assertRaises(ValueError):
                custody.score_private(root, digest, self.blind, self.pin, self.ids,
                    changed, audit.digest(changed), render_judge=forbidden, judge=forbidden, max_judge_calls=0)

    @unittest.skipUnless(os.name == "posix", "POSIX private storage")
    def test_independent_judge_receives_sealed_final_answer_and_views(self):
        a = "rag"
        item = self.seal["arms"][a][6]
        row = item["receipt"]
        packet = row.pop("terminal")["packet_sha256"]
        row.update(calls=[dict(role="reader", input=10, output=2,
                              prompt_sha256=audit.digest("input"),
                              response_sha256=audit.digest("output"))],
                   proposal_status="hypothesis")
        row["generation"] = dict(packet_sha256=packet, receipt_sha256=audit._generation_digest(
            row, self.pin, self.blind[a + "_sha256"], a, packet))
        def record(key, value):
            return dict(key=key, source_id="s", text=value,
                        text_sha256=hashlib.sha256(value.encode()).hexdigest(),
                        occurred_at=None, source_revision=None)
        item.update(answer="synthetic", evidence=[record("k", "cited"), record("x", "uncited")],
                    citations=[["fact", [["s", "k"]]]])
        observed = []
        def render(case, view, answer, evidence):
            observed.append((view, answer, [r["text"] for r in evidence]))
            return json.dumps([case, view, answer, evidence], sort_keys=True).encode()
        with tempfile.TemporaryDirectory() as root:
            custody.reserve(root, self.blind, self.pin, self.ids)
            digest = custody.freeze(root, self.seal, self.blind, self.pin, self.ids)
            def forbidden(_):
                raise AssertionError("overflow must block all judge calls")
            with self.assertRaisesRegex(ValueError, "judge call cap exceeded"):
                custody.score_private(root, digest, self.blind, self.pin, self.ids,
                    self.scoring, audit.digest(self.scoring), render_judge=render,
                    judge=forbidden, max_judge_calls=2)
            observed.clear()
            result = custody.score_private(root, digest, self.blind, self.pin, self.ids,
                self.scoring, audit.digest(self.scoring), render_judge=render, judge=lambda _: "yes", max_judge_calls=3)
        self.assertEqual(observed, [("correctness", "synthetic", []),
            ("full", "synthetic", ["cited", "uncited"]), ("cited", "synthetic", ["cited"])])
        self.assertEqual(result["strict"]["rag"], 1)
        self.assertEqual(result["supported_correct"]["rag"], 1)
        self.assertNotIn("synthetic", json.dumps(result))


class NativeCaptureTest(unittest.IsolatedAsyncioTestCase):
    async def test_native_transport_to_blind_capture(self):
        # Synthetic question/evidence and labels; development ID allowlist only.
        from agent_memory.retrieval.evidence_research_reader import ResearchModelReply
        from experiments.public_longmemeval import v8_ranked_pair as pair
        from experiments.public_longmemeval.tests.test_v8_ranked_pair import data, freeze, count

        ids_raw = (Path(custody.__file__).parent / "protocol" /
                   "development.case-ids.json").read_bytes()
        ids = sorted(custody.development_ids(ids_raw))
        case = ids[-1]
        q, records = data()
        frozen = freeze(dict(q, case_id=case), dict(records, case_id=case))
        scoring = dict(schema=audit.TERMINAL_SCHEMA, split="development",
                       limits=dict(calls=200, tokens=100000, input=1024, output=100),
                       **{k: audit.digest(k) for k in audit.PINS},
                       cases=[dict(case_id=k, conversation_id=k, abstain=i < 6,
                                   **{a + "_packet_sha256": frozen.fingerprint if k == case
                                      else audit.digest([k, a]) for a in custody.ARMS})
                              for i, k in enumerate(ids)])
        blind = custody.dispatch_contract(scoring, audit.digest(scoring), ids_raw)
        pin = audit.digest(blind)
        cases = custody.validate_dispatch(blind, pin, ids_raw)
        ledger = audit.NativeCallLedger(lambda prompt: "chat-template:" + prompt)

        async def read(prompt, allowance):
            rows = json.loads(prompt.split("INPUT_JSON=", 1)[1])["evidence"]
            body = dict(answer="Oslo", supports=[dict(requirement_id="fact",
                        evidence_keys=[rows[0]["key"]])], gaps=[])
            return ResearchModelReply(json.dumps(body), count(prompt), 25, "stop")

        async def plan(prompt, allowance):
            return ResearchModelReply("[]", count(prompt), 2, "stop")

        async def review(prompt, allowance):
            row = json.loads(prompt.split("INPUT_JSON=", 1)[1])["proposal"]["supports"][0]
            return ResearchModelReply(json.dumps({"dispositions": [dict(row, state="supported")]}),
                                      count(prompt), 25, "stop")

        native = await pair.run_pair(
            frozen, read=ledger.transport("reader", read),
            plan=ledger.transport("plan", plan), review=ledger.transport("review", review),
            count=count, observe=ledger.observe)
        for arm, expected_calls in (("rag", 1), ("candidate", 3)):
            item = custody.capture_native(blind, pin, ids_raw, arm, frozen, native[arm], ledger)
            self.assertEqual(item["answer"], "Oslo")
            self.assertEqual(len(item["evidence"]), 2)
            self.assertEqual(len(item["receipt"]["calls"]), expected_calls)
            self.assertEqual(item["receipt"]["views"], dict.fromkeys(audit.VIEWS))
            self.assertEqual(len(custody._private_row(item, blind, pin, arm, cases)), 1)
            bad = copy.deepcopy(item)
            bad["evidence"][0]["text"] = "altered"
            with self.assertRaisesRegex(ValueError, "evidence text binding"):
                custody._private_row(bad, blind, pin, arm, cases)
        with self.assertRaisesRegex(ValueError, "native call does not belong"):
            custody.capture_native(blind, pin, ids_raw, "rag", frozen, native["candidate"], ledger)
