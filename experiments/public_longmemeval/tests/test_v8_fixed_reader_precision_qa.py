"""Token identity must be stronger than equal length or equal source count."""
from types import SimpleNamespace
from unittest import TestCase

from experiments.public_longmemeval import v8_active_qa as qa
from experiments.public_longmemeval import v8_fixed_reader_precision_qa as q8
from experiments.public_longmemeval import v8_fixed_reader_preflight as fixed


class PrecisionIdentityTests(TestCase):
    def packet(self, prompt="same prompt"):
        return {"case": (dict(original_prompt_sha256=fixed.digest(prompt),
                              original_input=3), prompt, 3)}

    def test_exact_token_sequences(self):
        old = q8.token_receipts(self.packet(), lambda _: [1, 2, 3])
        new = q8.token_receipts(self.packet(), lambda _: [1, 2, 3])
        q8.require_same(old, new)
        with self.assertRaises(ValueError):
            q8.require_same(old, q8.token_receipts(self.packet(), lambda _: [1, 3, 2]))

    def test_prompt_and_count_drift_fail(self):
        changed = self.packet()
        row, _, n = changed["case"]
        changed["case"] = (row, "different prompt", n)
        with self.assertRaises(ValueError):
            q8.token_receipts(changed, lambda _: [1, 2, 3])
        with self.assertRaises(ValueError):
            q8.token_receipts(self.packet(), lambda _: [1, 2])
        with self.assertRaises(ValueError):
            q8.token_receipts(self.packet(), lambda _: [1, True, 3])

    def test_exact_legacy_serialization(self):
        import json
        query = dict(question="When?", question_date="2024-03-01T10:00:00+00:00")
        row = SimpleNamespace(occurred_at=query["question_date"], text="user: Yesterday.")
        prompt = qa.prompt(qa.ANSWER, query, [row])
        body = json.dumps(dict(question=query["question"], date=query["question_date"],
                               evidence=[[1, row.occurred_at, row.text]]),
                          ensure_ascii=False, separators=(",", ":"))
        self.assertEqual(q8.render([dict(role="system", content=qa.ANSWER),
                                   dict(role="user", content=body)]), prompt)
