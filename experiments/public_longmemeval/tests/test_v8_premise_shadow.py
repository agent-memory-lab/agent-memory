"""Offline structural tests for R12 shadow input and refusal diagnostics."""
from copy import deepcopy
from hashlib import sha256
import unittest

from experiments.public_longmemeval import v8_premise_shadow as shadow
from experiments.public_longmemeval import v8_active_qa as qa
from experiments.public_longmemeval import v8_matched_score as score
from experiments.public_longmemeval.public_retrieval import BlindSession
from experiments.public_longmemeval.tests.test_v8_matched_qa import seal_fixture


class TestShadow(unittest.TestCase):
    def setUp(self):
        seal, _, _ = seal_fixture()
        self.arm = seal["rows"][0]["arms"]["adaptive"]
        self.key = self.arm["sent"][0]
        self.query = dict(question="Where did Alice move?", question_date="2026-01-03T00:00:00+00:00")
        self.pool = {self.key: BlindSession(self.key, "2026-01-02T00:00:00+00:00",
                                          "user: Alice moved to Kyoto. Bob moved to Paris.")}
        self.arm["dispatches"][-1]["prompt_sha256"] = sha256(
            qa.prompt(qa.ANSWER, self.query, list(self.pool.values())).encode()).hexdigest()
        self.premises = [dict(id="p1", subject="Alice", attribute="destination",
                              qualifiers="move before question date")]
        self.frozen_plan = shadow.plan(self.query["question"], self.query["question_date"],
                                       lambda _: self.premises)

    def req(self):
        return shadow.request("adaptive", self.query, self.pool, self.arm, self.frozen_plan)

    def report(self, req, state="supported", relation="support"):
        s = req["sources"][0]
        q = "Alice moved to Kyoto."
        a = s["text"].index(q)
        return dict(request_sha256=shadow.fingerprint(req), premises=[
            dict(id="p1", state=state, spans=[dict(source=s["id"], revision=s["revision"],
                 start=a, end=a+len(q), quote=q, relation=relation)])])

    def test_question_only_planner(self):
        seen = []
        def planner(q):
            seen.append(q)
            return self.premises
        self.assertEqual(shadow.plan(self.query["question"], self.query["question_date"],
                                     planner), self.frozen_plan)
        self.assertEqual(seen, [dict(question=self.query["question"], date=self.query["question_date"])])

    def test_plan_rejects_cross_question_and_date(self):
        for field, value in (("question", "Where did Bob move?"),
                             ("question_date", "2026-01-04T00:00:00+00:00")):
            query = dict(self.query, **{field: value})
            with self.assertRaisesRegex(ValueError, "plan query mismatch"):
                shadow.request("adaptive", query, self.pool, self.arm, self.frozen_plan)

    def test_plan_rejects_post_freeze_changes(self):
        changed = deepcopy(self.frozen_plan)
        changed["premises"][0]["subject"] = "Bob"
        with self.assertRaisesRegex(ValueError, "plan digest mismatch"):
            shadow.request("adaptive", self.query, self.pool, self.arm, changed)
        with self.assertRaisesRegex(ValueError, "plan query mismatch"):
            shadow.request("adaptive", self.query, self.pool, self.arm, self.premises)
        self.assertEqual(self.req()["plan_sha256"], self.frozen_plan["plan_sha256"])

    def test_shadow_never_authorizes(self):
        before = deepcopy(self.arm)
        result = shadow.inspect_arm("adaptive", self.query, self.pool, self.arm,
                                    self.frozen_plan, self.report)
        self.assertTrue(result["all_planned_supported"])
        self.assertFalse(result["delivery_authorized"])
        self.assertFalse(result["entailment_verified"])
        self.assertEqual(before, self.arm)
        self.assertNotIn("policy", self.req())
        self.assertNotIn("stop", self.req())

    def test_stale_source_and_wrong_receipt(self):
        req = self.req()
        report = self.report(req)
        for key, value in (("revision", "0"*64), ("start", 0), ("source", "outside")):
            bad = deepcopy(report)
            bad["premises"][0]["spans"][0][key] = value
            with self.assertRaises(ValueError):
                shadow.validate_report(req, bad)
        bad = deepcopy(report)
        bad["request_sha256"] = "0"*64
        with self.assertRaises(ValueError):
            shadow.validate_report(req, bad)
        self.pool[self.key] = BlindSession(self.key, "2026-01-02T00:00:00+00:00",
                                          "user: Bob moved to Kyoto.")
        with self.assertRaisesRegex(ValueError, "shadow prompt drift"):
            self.req()

    def test_missing_premise_and_unresolved_conflict(self):
        req = self.req()
        report = self.report(req)
        report["premises"] = []
        with self.assertRaises(ValueError):
            shadow.validate_report(req, report)
        with self.assertRaises(ValueError):
            shadow.validate_report(req, self.report(req, relation="counter"))
        result = shadow.validate_report(req, self.report(req, "conflict", "counter"))
        self.assertEqual(result["counts"]["conflict"], 1)
        self.assertFalse(result["all_planned_supported"])

    def test_cross_subject_not_promoted_by_matching_span(self):
        req = self.req()
        report = self.report(req)
        s = req["sources"][0]
        q = "Bob moved to Paris."
        a = s["text"].index(q)
        row = report["premises"][0]
        # Independent verifier sees a matching destination attribute but wrong
        # subject and reports missing, rather than a support proof.
        row.update(state="missing", spans=[])
        result = shadow.validate_report(req, report)
        self.assertFalse(result["all_planned_supported"])
        self.assertFalse(result["delivery_authorized"])
        # Exact coordinates alone do not prove identity or entailment.
        row.update(state="supported", spans=[dict(source=s["id"], revision=s["revision"],
                   start=a, end=a+len(q), quote=q, relation="support")])
        result = shadow.validate_report(req, report)
        self.assertFalse(result["entailment_verified"])
        self.assertFalse(result["delivery_authorized"])

    def test_refusal_status_separate_from_judge(self):
        row = dict(abstain=True, arms={"adaptive": dict(delivery_status="hypothesis",
                                                        delivery_verdict="yes")})
        self.assertEqual(shadow.strict_diagnostic(row, "adaptive"), "no")
        row["arms"]["adaptive"]["delivery_status"] = "abstain"
        self.assertEqual(shadow.strict_diagnostic(row, "adaptive"), "yes")
        row["arms"]["adaptive"]["delivery_verdict"] = "unresolved"
        self.assertEqual(shadow.strict_diagnostic(row, "adaptive"), "unresolved")

    def test_shadow_strict_state_matches_matched_scoring(self):
        for abstain in (False, True):
            expected = "abstain" if abstain else "hypothesis"
            for channel in ("proposal", "delivery"):
                for status in ("hypothesis", "abstain", "partial", "absent"):
                    for verdict in ("yes", "no", "unresolved", "no_delivery"):
                        with self.subTest(abstain=abstain, channel=channel,
                                          status=status, verdict=verdict):
                            row = dict(abstain=abstain, arms={"adaptive": {
                                channel + "_status": status, channel + "_verdict": verdict}})
                            want = (verdict if verdict == "no_delivery" or status == expected
                                    else "no")
                            self.assertEqual(shadow.strict_diagnostic(row, "adaptive", channel), want)
                            self.assertEqual(score.strict_verdict(row, "adaptive", channel), want)

    def test_relation_review_retains_counter_with_support_and_uncertainty(self):
        req = self.req()
        first = self.report(req)["premises"][0]["spans"][0]
        text = req["sources"][0]["text"]
        start = text.index("Bob moved")
        counter = dict(first, start=start, end=len(text), quote=text[start:],
                       relation="counter")
        report = dict(request_sha256=shadow.fingerprint(req), premises=[
            dict(id="p1", relations=[first, counter])])
        result = shadow.validate_relations(req, report)
        self.assertEqual(result["counts"]["conflict"], 1)
        self.assertEqual(result["premises"][0]["relations"]["counter"], [self.key])
        self.assertEqual(result["premises"][0]["relations"]["support"], [self.key])
        self.assertFalse(result["delivery_authorized"])
        report["premises"][0]["relations"].append(
            dict(first, start=0, end=5, quote=text[:5], relation="uncertain"))
        self.assertEqual(shadow.validate_relations(req, report)["counts"]["conflict"], 1)

    def test_relation_review_missing_vs_unknown_and_incomplete(self):
        req = self.req()
        span = self.report(req)["premises"][0]["spans"][0]
        report = dict(request_sha256=shadow.fingerprint(req), premises=[
            dict(id="p1", relations=[dict(span, relation="irrelevant")])])
        self.assertEqual(shadow.validate_relations(req, report)["counts"]["missing"], 1)
        report["premises"][0]["relations"][0]["relation"] = "uncertain"
        self.assertEqual(shadow.validate_relations(req, report)["counts"]["unknown"], 1)
        report["premises"][0]["relations"] = []
        with self.assertRaisesRegex(ValueError, "unreviewed"):
            shadow.validate_relations(req, report)

    def test_relation_review_reuses_frozen_arm(self):
        before = deepcopy(self.arm)
        def verifier(req):
            report = self.report(req)
            row = report["premises"][0]
            return dict(request_sha256=report["request_sha256"], premises=[
                dict(id=row["id"], relations=row["spans"])])
        result = shadow.inspect_relations("adaptive", self.query, self.pool, self.arm,
                                          self.frozen_plan, verifier)
        self.assertTrue(result["all_planned_supported"])
        self.assertFalse(result["entailment_verified"])
        self.assertFalse(result["delivery_authorized"])
        self.assertEqual(self.arm, before)
