"""R12-J evidence notes and matched-call contract; no real inference."""
from collections import Counter
import json
import unittest

from experiments.public_longmemeval import v8_reader_notes as j
from experiments.public_longmemeval.public_retrieval import BlindSession


class TestReaderNotes(unittest.TestCase):
    def setUp(self):
        self.q = dict(case_id="test", question="How many days?",
                      question_date="2026-03-01T00:00:00+00:00")
        self.pool = {
            "a": BlindSession("a", "2026-02-01T00:00:00+00:00",
                              "user: Alice began on 2026-01-03."),
            "b": BlindSession("b", "2026-02-02T00:00:00+00:00",
                              "user: Bob ended on 2026-01-07."),
        }
        self.rows = list(self.pool.values())
        self.keys = tuple(self.pool)
        self.physical = Counter()
        self.prompts = []

    def count(self, prompt):
        return len(prompt) // 3 + 1

    def predict(self, prompt):
        self.prompts.append(prompt)
        raw = ('[[1,"2026-01-03"],[2,"2026-01-07"],["days",1,2]]'
               if j.NOTE in prompt else "1,2: four days")
        n = self.count(prompt)
        self.physical.update(calls=1, input=n, output=15)
        return raw, n, 15

    def test_exact_quote_arithmetic_is_not_semantic_support(self):
        raw = '[[1,"2026-01-03"],[2,"2026-01-07"],["days",1,2]]'
        result = j.parse_notes(raw, self.rows, calculate=True)
        self.assertEqual(result["status"], "bound")
        self.assertEqual(result["calculation"]["days"], 4)
        self.assertEqual(result["calculation"]["semantic_support"], "unverified")
        self.assertIsNone(j.parse_notes(raw, self.rows)["calculation"])
        self.assertEqual(j.parse_notes(raw.replace('1,2]]','2,1]]'), self.rows,
                                       calculate=True)["calculation"]["days"], -4)
        for quote in result["quotes"]:
            self.assertEqual(self.rows[quote["source"]-1].text[quote["start"]:quote["end"]],
                             quote["quote"])

    def test_invalid_fabricated_ambiguous_or_malformed_notes(self):
        bad = ('[[1,"2026-01-04"]]', '[[3,"Bob"]]', '[[true,"Alice"]]',
               '[[1,"Alice"],["days",1,1]]', '[[1,"Alice"],[2,"Bob"],["days",1,2]]',
               '[[1,"Alice"],[1,"Alice"]]', '[[1,"2026-01-03"],["days",1,2]]',
               '{"quote":"Alice"}', '<|im_end|>', 'null')
        for raw in bad:
            with self.subTest(raw=raw):
                self.assertEqual(j.parse_notes(raw, self.rows)["status"], "invalid")
        ambiguous = [BlindSession("a", self.rows[0].occurred_at, "user: Alice Alice")]
        self.assertEqual(j.parse_notes('[[1,"Alice"]]', ambiguous)["status"], "invalid")
        self.assertEqual(j.parse_notes("[]", self.rows)["status"], "empty")

    def test_pair_keeps_sources_and_actual_receipts(self):
        result = j.run_pair(self.q, self.pool, self.keys, self.count,
                            self.predict, self.physical, calculate=True, reverse=True)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["delivery_status"], "partial")
        self.assertEqual(self.physical["calls"], 4)
        self.assertEqual(result["arms"]["notes"]["calls"], 2)
        self.assertEqual(result["arms"]["repeat"]["calls"], 2)
        self.assertEqual(result["arms"]["notes"]["intermediate_status"], "bound")
        payloads = [json.loads(p.split("<|im_start|>user\n")[1].split("<|im_end|>")[0])
                    for p in self.prompts]
        self.assertTrue(all(x["evidence"] == payloads[0]["evidence"] for x in payloads))
        self.assertEqual(payloads[1]["intermediate"]["calculation"]["days"], 4)
        self.assertEqual(payloads[3]["intermediate"]["prior_answer"], "four days")
        self.assertTrue(all(v["status"] == "hypothesis" for v in result["arms"].values()))
        self.assertEqual(sum(v["input"] for v in result["arms"].values()), self.physical["input"])

    def test_budget_fallback_and_invalid_receipt(self):
        def count(prompt):
            return j.qa.INPUT + 1 if '"semantic_support"' in prompt else self.count(prompt)
        def predict(prompt):
            raw, _, out = self.predict(prompt)
            return raw, count(prompt), out
        result = j.run_pair(self.q, self.pool, self.keys, count, predict,
                            self.physical, calculate=True)
        self.assertEqual(result["arms"]["notes"]["intermediate_status"], "budget_fallback")
        self.assertEqual(self.physical["calls"], 4)
        self.assertTrue(all('"semantic_support"' not in p for p in self.prompts))
        with self.assertRaises(ValueError):
            j.run_pair(self.q, self.pool, self.keys, self.count,
                       lambda p: ("ABSTAIN", self.count(p), 2), Counter())

    def test_invisible_and_over_budget_zero_calls(self):
        result = j.run_pair(self.q, self.pool, ("a", "missing"), self.count,
                            self.predict, self.physical)
        self.assertEqual(result["status"], "not_visible")
        result = j.run_pair(self.q, self.pool, self.keys, lambda _: 1025,
                            self.predict, self.physical)
        self.assertEqual(result["status"], "over_budget")
        self.assertEqual(self.physical["calls"], 0)

    def test_diagnostics_preserve_fail_closed_contract(self):
        cases = [
            ("", "blank_output"), ("[]", "empty"), ("[[1,", "json_decode"),
            ('{"secret":"not a list"}', "list_shape"),
            ('[[9,"Alice"]]', "source_reference"),
            ('[[1,"secret absent"]]', "quote_absent"),
            ('[[1,"Alice"],[1,"Alice"]]', "duplicate_quote"),
            ('[[1,"Alice"],["days",1,2]]', "calculation_reference"),
            ('[[1,"Alice"]]', "bound"),
        ]
        for raw, reason in cases:
            with self.subTest(reason=reason):
                data, actual = j.diagnose_notes(raw, self.rows)
                self.assertEqual(actual, reason)
                self.assertEqual(data, j.parse_notes(raw, self.rows))
                if reason not in ("bound", "empty"):
                    self.assertEqual(data, dict(status="invalid", quotes=[], calculation=None))
        ambiguous = [BlindSession("a", self.rows[0].occurred_at, "Alice Alice")]
        self.assertEqual(j.diagnose_notes('[[1,"Alice"]]', ambiguous)[1], "quote_ambiguous")

    def test_note_observer_reports_cap_without_raw_text(self):
        observed = []
        def predict(prompt):
            raw = '[[1,"private absent"]]' if j.NOTE in prompt else "1: Alice"
            n = self.count(prompt)
            out = j.qa.OUTPUT if j.NOTE in prompt else 2
            self.physical.update(calls=1, input=n, output=out)
            return raw, n, out
        result = j.run_pair(self.q, self.pool, self.keys, self.count, predict,
                            self.physical, note_observer=observed.append)
        self.assertEqual(observed, [dict(reason="quote_absent", output_tokens=j.qa.OUTPUT,
                                         at_output_cap=True, bound_in_final=False)])
        self.assertEqual(result["arms"]["notes"]["intermediate_status"], "invalid")
        self.assertEqual(self.physical["calls"], 4)
        self.assertNotIn("private absent", repr(observed))

    def test_note_observer_distinguishes_bound_from_budget_fallback(self):
        observed = []
        def count(prompt):
            return j.qa.INPUT + 1 if '"semantic_support"' in prompt else self.count(prompt)
        def predict(prompt):
            raw, _, out = self.predict(prompt)
            return raw, count(prompt), out
        j.run_pair(self.q, self.pool, self.keys, count, predict, self.physical,
                   calculate=True, note_observer=observed.append)
        self.assertEqual(observed, [dict(reason="bound", output_tokens=15,
                                         at_output_cap=False, bound_in_final=False)])


    def test_span_partition_and_repeated_text_coordinates(self):
        text = "Alice left. Alice left." + " x" * 170 + "\n后续更正。"
        rows = [BlindSession("a", self.rows[0].occurred_at, text)]
        spans = j.span_coordinates(rows)
        prompt = j.span_note_prompt(self.q, rows, spans)
        payload = json.loads(prompt.split("<|im_start|>user\n")[1].split("<|im_end|>")[0])
        self.assertEqual("".join(s[1] for s in payload["evidence"][0][2]), text)
        self.assertTrue(all(b - a <= j.SPAN_CHARS for _, a, b in spans))
        data, reason = j.bind_span_ids("1,2", rows, spans)
        self.assertEqual(reason, "bound")
        self.assertEqual(data["semantic_support"], "unverified")
        self.assertNotEqual(data["quotes"][0]["start"], data["quotes"][1]["start"])
        for entry in data["quotes"]:
            self.assertEqual(text[entry["start"]:entry["end"]], entry["quote"])

    def test_span_ids_reject_unknown_duplicate_and_non_protocol_outputs(self):
        spans = j.span_coordinates(self.rows)
        for raw in ("", "0", "99", "1,1", "1: Alice", "[1]", "1\n,2",
                    "<|im_end|>", None):
            with self.subTest(raw=raw):
                data, reason = j.bind_span_ids(raw, self.rows, spans)
                self.assertEqual(data["status"], "invalid")
                self.assertEqual(data["quotes"], [])
                self.assertNotEqual(reason, "bound")
        self.assertEqual(j.bind_span_ids("NONE", self.rows, spans)[0]["status"], "empty")

    def test_span_mode_pair_preserves_final_evidence_and_limits(self):
        observed = []
        def predict(prompt):
            self.prompts.append(prompt)
            n = self.count(prompt)
            raw = "1,2" if j.SPAN_NOTE in prompt else "1,2: four days"
            self.physical.update(calls=1, input=n, output=5)
            return raw, n, 5
        result = j.run_pair(self.q, self.pool, self.keys, self.count,
                            predict, self.physical, span_mode=True,
                            reverse=True, note_observer=observed.append)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(self.physical["calls"], 4)
        self.assertEqual(observed[0]["reason"], "bound")
        self.assertTrue(observed[0]["bound_in_final"])
        payloads = [json.loads(p.split("<|im_start|>user\n")[1].split("<|im_end|>")[0])
                    for p in self.prompts]
        self.assertEqual(payloads[1]["evidence"], payloads[3]["evidence"])
        self.assertEqual(payloads[1]["intermediate"]["semantic_support"], "unverified")
        self.assertIsNone(payloads[1]["intermediate"]["calculation"])
        self.assertEqual(["".join(s[1] for s in row[2]) for row in payloads[0]["evidence"]],
                         [r.text for r in self.rows])
        with self.assertRaises(ValueError):
            j.run_pair(self.q, self.pool, self.keys, self.count,
                       predict, self.physical, span_mode=True, calculate=True)
        self.assertEqual(self.physical["calls"], 4)

    def test_span_capacity_and_template_preflight_zero_calls(self):
        rows = [BlindSession("a", self.rows[0].occurred_at, "x. " * (j.SPAN_LIMIT + 1))]
        result = j.run_pair(self.q, {"a": rows[0]}, ("a",), self.count,
                            self.predict, self.physical, span_mode=True)
        self.assertEqual(result["status"], "span_capacity")
        result = j.run_pair(self.q, self.pool, self.keys,
                            lambda p: 1025 if j.SPAN_NOTE in p else self.count(p),
                            self.predict, self.physical, span_mode=True)
        self.assertEqual(result["status"], "over_budget")
        self.assertEqual(self.physical["calls"], 0)
