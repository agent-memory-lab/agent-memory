"""Controlled, text-free examples of the paired-acceptance interchange."""
import copy
import json
import unittest

from experiments.public_longmemeval import v8_paired_acceptance as audit


def record(case, arm, status="hypothesis", correct="yes", full="yes", cited="yes"):
    identity = [case, arm]
    views = dict.fromkeys(audit.VIEWS)
    for name, verdict in zip(audit.VIEWS, (correct, full, cited), strict=True):
        if status == "hypothesis" or (status == "abstain" and name == "correctness"):
            views[name] = dict(input_sha256=audit.digest([identity, name]), verdict=verdict)
    call = dict(role="reader", input=10, output=2, prompt_sha256=audit.digest([identity, "prompt"]),
                response_sha256=audit.digest([identity, "response"]))
    return dict(case_id=case, calls=[call], proposal_status=status, views=views)


class PairedAcceptanceTest(unittest.TestCase):
    def setUp(self):
        cases = [dict(case_id=i, conversation_id=g, abstain=i == "d")
                 for i, g in zip("abcd", "1123", strict=True)]
        self.protocol = dict(schema="v8-paired-acceptance/1", split="development", cases=cases,
                             limits=dict(calls=5, tokens=55, input=12, output=3),
                             **{key: audit.digest(key) for key in audit.PINS})
        self.freeze()
        self.a["rows"] = [record("a", 0, correct="no"), record("b", 0, "invalid"),
                          record("c", 0), record("d", 0)]
        self.b["rows"] = [record("d", 1, "abstain"), record("c", 1, full="no"),
                          record("b", 1), record("a", 1)]

    def freeze(self):
        self.pin = audit.digest(self.protocol)
        self.a = dict(contract_sha256=self.pin, policy_sha256=self.protocol["rag_sha256"])
        self.b = dict(contract_sha256=self.pin, policy_sha256=self.protocol["candidate_sha256"])

    def run_pair(self):
        return audit.evaluate(self.protocol, self.a, self.b, expected_sha256=self.pin)

    def test_cluster_bootstrap_and_refusal_denominators(self):
        result = self.run_pair()
        self.assertFalse(result["sota"] or result["formal_gate"])
        self.assertEqual(result["logical_usage"]["candidate"]["tokens"], 48)
        strict, supported = result["strict"], result["supported_correct"]
        self.assertEqual((strict["n"], strict["rag"], strict["candidate"]), (4, 1, 4))
        self.assertEqual((strict["repaired"], strict["regressed"], strict["delta_pp"]), (3, 0, 75))
        self.assertEqual((supported["n"], supported["clusters"]), (3, 2))
        self.assertEqual((supported["repaired"], supported["regressed"]), (2, 1))
        self.assertAlmostEqual(supported["delta_pp"], 100 / 3)
        self.assertEqual(supported["cluster_ci95_pp"], [-100, 100])
        self.b["rows"].reverse()
        self.assertEqual(self.run_pair(), result)

    def test_agreement_reuses_views_and_blocks_drift(self):
        self.b["rows"] = copy.deepcopy(self.a["rows"])
        self.assertEqual(self.run_pair()["unique_judge_inputs"], 9)
        view = self.b["rows"][0]["views"]["full"]
        view["verdict"] = "no"
        with self.assertRaisesRegex(ValueError, "conflicting verdict"):
            self.run_pair()
        view["input_sha256"] = audit.digest("changed")
        with self.assertRaisesRegex(ValueError, "inconsistent views"):
            self.run_pair()

    def test_bad_cohort_receipt_views_and_meters(self):
        pristine = copy.deepcopy(self.b)
        for edit in (
            lambda b: b["rows"].pop(),
            lambda b: b["rows"][1].update(case_id="d"),
            lambda b: b.update(policy_sha256=self.protocol["rag_sha256"]),
            lambda b: b.update(contract_sha256=audit.digest("other")),
            lambda b: b["rows"][0].update(proposal_status="other"),
            lambda b: b["rows"][0].update(proposal_status="hypothesis"),
            lambda b: b["rows"][1]["views"].pop("cited"),
            lambda b: b["rows"][1]["views"]["full"].update(verdict="unresolved"),
            lambda b: b["rows"][1]["views"]["cited"].update(input_sha256=""),
            lambda b: b["rows"][1].update(answer="unexpected"),
            lambda b: b["rows"][1]["calls"][0].update(output=True),
            lambda b: b["rows"][1]["calls"][0].update(output=0),
            lambda b: b["rows"][1]["calls"][0].update(input=13),
            lambda b: b["rows"][1]["calls"][0].update(output=4),
            lambda b: b["rows"][1]["calls"].clear(),
            lambda b: b["rows"][0]["calls"].insert(0, b["rows"][0]["calls"][0]),
            lambda b: b["rows"][0]["calls"].extend(
                [dict(b["rows"][0]["calls"][0], input=1, output=1)] * 2),
        ):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                self.b = copy.deepcopy(pristine)
                edit(self.b)
                self.run_pair()

    def test_charge_post_reader_review_without_replacing_reader_identity(self):
        self.b["rows"] = copy.deepcopy(self.a["rows"])
        row = self.b["rows"][0]
        row["calls"].append(dict(row["calls"][0], role="review", input=4, output=1,
                                 prompt_sha256=audit.digest("review")))
        self.assertEqual(self.run_pair()["logical_usage"]["candidate"]["tokens"], 53)
        row["views"]["full"]["input_sha256"] = audit.digest("changed")
        with self.assertRaisesRegex(ValueError, "inconsistent views"):
            self.run_pair()

    def test_contract_is_pinned_outside_arms(self):
        for name in audit.PINS:
            with self.subTest(pin=name), self.assertRaisesRegex(ValueError, "contract drift"):
                audit.evaluate(dict(self.protocol, **{name: audit.digest("other")}),
                               self.a, self.b, expected_sha256=self.pin)
        with self.assertRaises(ValueError):
            json.loads('{"x":1,"x":2}', object_pairs_hook=audit.unique)
        self.protocol["cases"][0]["conversation_id"] = "changed"
        with self.assertRaisesRegex(ValueError, "contract drift"):
            self.run_pair()

    def test_all_wins_are_diagnostic_only(self):
        for case in self.protocol["cases"]:
            case["conversation_id"] = case["case_id"]
        self.freeze()
        self.a["rows"] = [record(key, 0, correct="no") for key in "abcd"]
        self.b["rows"] = [record(key, 1) for key in "abc"] + [record("d", 1, "abstain")]
        report = self.run_pair()
        self.assertEqual(report["strict"]["cluster_ci95_pp"], [100, 100])
        self.assertEqual(report["supported_correct"]["cluster_ci95_pp"], [100, 100])
        self.assertFalse(report["sota"] or report["formal_gate"])

    def test_one_conversation_has_no_interval(self):
        for case in self.protocol["cases"]:
            case["conversation_id"] = "one"
        self.pin = audit.digest(self.protocol)
        self.a["contract_sha256"] = self.b["contract_sha256"] = self.pin
        report = self.run_pair()
        self.assertIsNone(report["strict"]["cluster_ci95_pp"])
        self.assertIsNone(report["supported_correct"]["cluster_ci95_pp"])


class HostTerminalReceiptTest(unittest.IsolatedAsyncioTestCase):
    async def test_native_empty_packet_and_no_fabricated_calls(self):
        from experiments.public_longmemeval import v8_ranked_pair as pair
        from experiments.public_longmemeval.tests.test_v8_ranked_pair import data, freeze, count

        def unused(*args):
            raise AssertionError("unexpected dispatch or receipt")
        frozen_by_case, native_by_case, cases = {}, {}, []
        for i, abstain in (("synthetic-a", False), ("synthetic-b", True)):
            q, record_data = data()
            frozen = freeze(dict(q, case_id=i), dict(record_data, case_id=i), first_cap=120)
            frozen_by_case[i] = frozen
            cases.append(dict(case_id=i, conversation_id=i, abstain=abstain,
                              rag_packet_sha256=frozen.fingerprint,
                              candidate_packet_sha256=frozen.fingerprint))
        protocol = dict(schema=audit.TERMINAL_SCHEMA, split="development", cases=cases,
                        limits=dict(calls=2, tokens=30, input=12, output=3),
                        **{key: audit.digest(key) for key in audit.PINS})
        pin = audit.digest(protocol)
        for i, frozen in frozen_by_case.items():
            native_by_case[i] = await pair.run_pair(
                frozen, read=unused, plan=unused, review=lambda *_: None,
                count=count, observe=unused)
        receipts = {}
        for arm in ("rag", "candidate"):
            policy = protocol[arm + "_sha256"]
            receipts[arm] = dict(contract_sha256=pin, policy_sha256=policy, rows=[
                audit.host_terminal_row(i, pin, policy, arm, frozen_by_case[i],
                                        native_by_case[i][arm], [])
                for i in frozen_by_case])
        a, b = receipts["rag"], receipts["candidate"]
        report = audit.evaluate(protocol, a, b, expected_sha256=pin)
        self.assertEqual(report["strict"]["n"], 2)
        self.assertEqual(report["supported_correct"]["n"], 1)
        self.assertEqual((report["strict"]["rag"], report["strict"]["candidate"]), (0, 0))
        self.assertEqual(report["logical_usage"]["rag"], dict(calls=0, tokens=0, input=0, output=0))
        self.assertEqual(report["host_terminals"]["candidate"], {"empty_pinned_packet": 2})
        for edit in (
            lambda row: row.pop("terminal"),
            lambda row: row.update(proposal_status="abstain"),
            lambda row: row["views"].update(correctness={"verdict": "yes"}),
            lambda row: row["terminal"].update(packet_sha256=audit.digest("other")),
            lambda row: row["terminal"].update(reason="host_day_join_required"),
            lambda row: row.update(calls=record("a", 0)["calls"]),
        ):
            bad = copy.deepcopy(a)
            edit(bad["rows"][0])
            with self.assertRaises(ValueError):
                audit.evaluate(protocol, bad, b, expected_sha256=pin)
        with self.assertRaises(ValueError):
            audit.host_terminal_row("synthetic-a", pin, a["policy_sha256"], "rag",
                                    frozen_by_case["synthetic-a"],
                                    native_by_case["synthetic-a"]["rag"], [1])
        with self.assertRaises(ValueError):
            audit.host_terminal_row("synthetic-b", pin, a["policy_sha256"], "rag",
                                    frozen_by_case["synthetic-a"],
                                    native_by_case["synthetic-a"]["rag"], [])
        old_cases = [dict(case_id=c["case_id"], conversation_id=c["conversation_id"],
                          abstain=c["abstain"]) for c in cases]
        old = dict(protocol, schema="v8-paired-acceptance/1", cases=old_cases)
        old_pin = audit.digest(old)
        with self.assertRaises(ValueError):
            audit.evaluate(old, dict(a, contract_sha256=old_pin),
                           dict(b, contract_sha256=old_pin), expected_sha256=old_pin)

    async def test_route_terminal_scope_and_binding(self):
        from agent_memory.retrieval.evidence_research_contracts import ResearchResult
        from experiments.public_longmemeval.v8_ranked_pair import Arm
        from experiments.public_longmemeval.tests.test_v8_ranked_pair import data, freeze

        q, record_data = data()
        q = dict(q, question="How many days elapsed between these events?")
        frozen = freeze(q, record_data)
        case, packet = q["case_id"], frozen.fingerprint
        pin, policy = map(audit.digest, ("contract", "policy"))
        native = Arm(ResearchResult("partial", None, "host_day_join_required"), (), packet)
        row = audit.host_terminal_row(case, pin, policy, "candidate", frozen, native, [])
        self.assertEqual(audit._validate_terminal(row, pin, policy, "candidate", packet),
                         "host_day_join_required")
        for changed in (dict(row, case_id="b"), dict(row, terminal=dict(
                row["terminal"], receipt_sha256=audit.digest("other")))):
            with self.assertRaises(ValueError):
                audit._validate_terminal(changed, pin, policy, "candidate", packet)
        with self.assertRaises(ValueError):
            audit.host_terminal_row(case, pin, policy, "rag", frozen, native, [])
        with self.assertRaises(ValueError):
            audit._validate_terminal(row, pin, audit.digest("other policy"), "candidate", packet)
        with self.assertRaises(ValueError):
            audit._validate_terminal(row, pin, policy, "candidate", audit.digest("other packet"))



class NativeGenerationReceiptTest(unittest.IsolatedAsyncioTestCase):
    def test_native_post_reader_rejection_preserves_both_outcomes(self):
        # The same Reader proposal can pass raw RAG and fail the later verifier.
        case = "synthetic-guard"
        packet = audit.digest("packet")
        protocol = dict(schema=audit.TERMINAL_SCHEMA, split="development",
                        cases=[dict(case_id=case, conversation_id=case, abstain=False,
                                    rag_packet_sha256=packet, candidate_packet_sha256=packet)],
                        limits=dict(calls=5, tokens=55, input=12, output=3),
                        **{key: audit.digest(key) for key in audit.PINS})
        pin = audit.digest(protocol)

        def receipt(arm, row):
            policy = protocol[arm + "_sha256"]
            row = copy.deepcopy(row)
            row["generation"] = dict(packet_sha256=packet,
                receipt_sha256=audit._generation_digest(row, pin, policy, arm, packet))
            return dict(contract_sha256=pin, policy_sha256=policy, rows=[row])

        good = record(case, 0)
        rejected = copy.deepcopy(good)
        rejected.update(proposal_status="invalid", views=dict.fromkeys(audit.VIEWS))
        rejected["calls"].append(dict(good["calls"][0], role="review", input=4, output=1,
                                      prompt_sha256=audit.digest("review")))
        for baseline, candidate, expected in ((good, rejected, (1, 0)),
                                               (rejected, good, (0, 1))):
            report = audit.evaluate(protocol, receipt("rag", baseline),
                                    receipt("candidate", candidate), expected_sha256=pin)
            self.assertEqual(report["strict"]["n"], 1)
            for metric in ("strict", "supported_correct"):
                self.assertEqual((report[metric]["rag"], report[metric]["candidate"]), expected)
            self.assertEqual(report["logical_usage"]["rag"]["calls"] +
                             report["logical_usage"]["candidate"]["calls"], 3)
        changed = copy.deepcopy(good)
        changed["views"]["full"]["input_sha256"] = audit.digest("drift")
        with self.assertRaisesRegex(ValueError, "inconsistent views"):
            audit.evaluate(protocol, receipt("rag", good), receipt("candidate", changed),
                           expected_sha256=pin)
        rejected["calls"][0]["input"] += 1
        with self.assertRaisesRegex(ValueError, "inconsistent meters"):
            audit.evaluate(protocol, receipt("rag", good), receipt("candidate", rejected),
                           expected_sha256=pin)

    async def test_real_native_pair_export_and_packet_binding(self):
        from agent_memory.retrieval.evidence_research_reader import ResearchModelReply
        from experiments.public_longmemeval import v8_ranked_pair as pair
        from experiments.public_longmemeval.tests.test_v8_ranked_pair import data, freeze, count

        frozen = freeze(*data())
        case = frozen.contract.query.request_id
        ledger = audit.NativeCallLedger(lambda prompt: "chat-template:" + prompt)
        actual_reads = []

        async def read(prompt, allowance):
            actual_reads.append(prompt)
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

        native = await pair.run_pair(
            frozen, read=ledger.transport("reader", read),
            plan=ledger.transport("plan", plan), review=ledger.transport("review", review),
            count=count, observe=ledger.observe)
        self.assertEqual([native[a].result.status for a in ("rag", "candidate")],
                         ["answered", "answered"])
        protocol = dict(schema=audit.TERMINAL_SCHEMA, split="development",
                        cases=[dict(case_id=case, conversation_id=case, abstain=False,
                                    rag_packet_sha256=frozen.fingerprint,
                                    candidate_packet_sha256=frozen.fingerprint)],
                        limits=dict(calls=5, tokens=4096, input=1024, output=100),
                        **{key: audit.digest(key) for key in audit.PINS})
        pin = audit.digest(protocol)
        views = record(case, 0)["views"]
        receipts = {}
        for arm in native:
            policy = protocol[arm + "_sha256"]
            row = ledger.export(case, pin, policy, arm, frozen, native[arm], views)
            receipts[arm] = dict(contract_sha256=pin, policy_sha256=policy, rows=[row])
        a, b = receipts["rag"], receipts["candidate"]
        report = audit.evaluate(protocol, a, b, expected_sha256=pin)
        self.assertEqual((report["strict"]["rag"], report["strict"]["candidate"]), (1, 1))
        self.assertEqual((report["logical_usage"]["rag"]["calls"],
                          report["logical_usage"]["candidate"]["calls"]), (1, 3))
        self.assertEqual([c["role"] for c in b["rows"][0]["calls"]], ["plan", "reader", "review"])
        reader_call = a["rows"][0]["calls"][0]
        self.assertEqual(reader_call["prompt_sha256"],
                         audit.hashlib.sha256(("chat-template:" + actual_reads[0]).encode()).hexdigest())

        bad = copy.deepcopy(b)
        row = bad["rows"][0]
        row["generation"]["packet_sha256"] = audit.digest("unrelated packet")
        row["generation"]["receipt_sha256"] = audit._generation_digest(
            row, pin, bad["policy_sha256"], "candidate", row["generation"]["packet_sha256"])
        with self.assertRaisesRegex(ValueError, "generation packet differs"):
            audit.evaluate(protocol, a, bad, expected_sha256=pin)
        bad = copy.deepcopy(b)
        bad["rows"][0]["calls"][0]["output"] += 1
        with self.assertRaisesRegex(ValueError, "generation receipt binding"):
            audit.evaluate(protocol, a, bad, expected_sha256=pin)
        with self.assertRaisesRegex(ValueError, "native call does not belong"):
            ledger.export(case, pin, a["policy_sha256"], "rag", frozen, native["candidate"], views)

    async def test_unknown_transport_usage_blocks_export(self):
        from agent_memory.retrieval.evidence_research_reader import ResearchModelReply
        from experiments.public_longmemeval import v8_ranked_pair as pair
        from experiments.public_longmemeval.tests.test_v8_ranked_pair import data, freeze, count

        frozen = freeze(*data())
        ledger = audit.NativeCallLedger(lambda prompt: prompt)

        async def unavailable(prompt, allowance):
            raise RuntimeError("transport failed before usage settlement")

        async def plan(prompt, allowance):
            return ResearchModelReply("[]", count(prompt), 2, "stop")

        native = await pair.run_pair(
            frozen, read=ledger.transport("reader", unavailable),
            plan=ledger.transport("plan", plan), review=ledger.transport("review", unavailable),
            count=count, observe=ledger.observe)
        self.assertTrue(ledger.pending)
        with self.assertRaisesRegex(ValueError, "unsettled native transport"):
            ledger.export(frozen.contract.query.request_id, audit.digest("contract"),
                          audit.digest("policy"), "rag", frozen, native["rag"],
                          dict.fromkeys(audit.VIEWS))

    async def test_projected_pair_freeze_before_dispatch_and_export_actual_packet(self):
        from experiments.public_longmemeval import v8_projected_pair as bridge
        from experiments.public_longmemeval import v8_ranked_pair as pair
        from experiments.public_longmemeval.tests.test_v8_ranked_pair import data, freeze
        from experiments.public_longmemeval.tests.test_v8_projected_pair import count
        from agent_memory.retrieval.evidence_research_reader import ResearchModelReply

        baseline = pair.repack(freeze(*data()), count=count, budget=1024, first_cap=300,
                               compact_references=True)
        projected = bridge.prepare_projected_pool(baseline, first_cap=300, count=count)
        self.assertNotEqual(baseline.fingerprint, projected.fingerprint)
        case = projected.contract.query.request_id
        ledger = audit.NativeCallLedger(lambda prompt: "chat-template:" + prompt)
        actual_reads = []

        async def read(prompt, allowance):
            actual_reads.append(prompt)
            rows = json.loads(prompt.split("INPUT_JSON=", 1)[1])["evidence"]
            self.assertTrue(all("text_sha256" not in row for row in rows))
            body = dict(answer="Oslo", supports=[dict(requirement_id="fact",
                        evidence_keys=[rows[0]["key"]])], gaps=[])
            return ResearchModelReply(json.dumps(body), count(prompt), 25, "stop")

        async def plan(prompt, allowance):
            return ResearchModelReply("[]", count(prompt), 2, "stop")

        async def review(prompt, allowance):
            row = json.loads(prompt.split("INPUT_JSON=", 1)[1])["proposal"]["supports"][0]
            body = {"dispositions": [dict(row, state="supported")]}
            return ResearchModelReply(json.dumps(body), count(prompt), 25, "stop")

        protocol = dict(schema=audit.TERMINAL_SCHEMA, split="development",
                        cases=[dict(case_id=case, conversation_id=case, abstain=False,
                                    rag_packet_sha256=projected.fingerprint,
                                    candidate_packet_sha256=projected.fingerprint)],
                        limits=dict(calls=5, tokens=4096, input=1024, output=100),
                        **{key: audit.digest(key) for key in audit.PINS})
        pin = audit.digest(protocol)
        args = dict(first_cap=300, read=ledger.transport("reader", read),
                    plan=ledger.transport("plan", plan), review=ledger.transport("review", review),
                    count=count, observe=ledger.observe)
        with self.assertRaisesRegex(ValueError, "projected packet pin drift"):
            await bridge.run_projected_pair(baseline, **args,
                                            expected_projected_fingerprint=baseline.fingerprint)
        self.assertFalse(ledger.seen)
        result = await bridge.run_projected_pair(baseline, **args,
                                                expected_projected_fingerprint=projected.fingerprint)
        self.assertEqual(result.projected_fingerprint, projected.fingerprint)
        views = record(case, 0)["views"]
        receipts = {}
        for arm, native in result.arms.items():
            policy = protocol[arm + "_sha256"]
            with self.assertRaisesRegex(ValueError, "generation differs"):
                ledger.export(case, pin, policy, arm, baseline, native, views)
            row = ledger.export(case, pin, policy, arm, projected, native, views)
            reader_call = next(c for c in row["calls"] if c["role"] == "reader")
            self.assertEqual(reader_call["prompt_sha256"],
                             audit.hashlib.sha256(("chat-template:" + actual_reads[0]).encode()).hexdigest())
            receipts[arm] = dict(contract_sha256=pin, policy_sha256=policy, rows=[row])
        report = audit.evaluate(protocol, receipts["rag"], receipts["candidate"],
                                expected_sha256=pin)
        self.assertEqual((report["strict"]["rag"], report["strict"]["candidate"]), (1, 1))
        self.assertFalse(report["formal_gate"])


if __name__ == "__main__":
    unittest.main()
