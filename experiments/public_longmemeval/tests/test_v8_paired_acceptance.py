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


if __name__ == "__main__":
    unittest.main()
