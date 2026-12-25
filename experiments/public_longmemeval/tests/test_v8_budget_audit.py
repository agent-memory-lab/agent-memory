import contextlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from experiments.public_longmemeval import v8_budget_audit as audit


class AuditTest(unittest.TestCase):
    def setUp(self):
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name)
        self.ids = [f"case-{n:024x}" for n in range(50)]
        (self.root / audit.INPUTS[0]).write_text(json.dumps(self.ids), encoding="utf-8")
        self.queries = self.root / audit.INPUTS[1]
        self.queries.write_text("".join(json.dumps(dict(
            case_id=k, question="PRIVATE", question_date="2026-01-01")) + "\n" for k in self.ids), encoding="utf-8")
        (self.root / audit.INPUTS[2]).write_text("test corpus", encoding="utf-8")
        self.data = dict(inputs={n: audit.sha(self.root/n) for n in audit.INPUTS},
                         rows=[dict(case_id=k, arms={"8": {a: ["session-0001.t0002",
                               "session-0003.t0004"] for a in audit.ARMS}}) for k in self.ids])
        self.candidate = self.root / "candidates.json"
        self.candidate.write_text(json.dumps(self.data), encoding="utf-8")
        self.args = (self.root, self.candidate, audit.sha(self.candidate))
        self.pred = dict(retrieval_sha256=self.args[-1], usage=dict(calls=50, input=12800, output=2400),
            rows=[dict(case_id=k, arms={
                **{a: dict(status="no_plan", calls=0, input=0, output=0, spans=[], cited=[])
                   for a in audit.ARMS},
                "no_memory": dict(status="hypothesis", calls=1, input=256, output=48,
                                  spans=[], cited=[], private_answer="PRIVATE")}) for k in self.ids])

    def test_cli_before_after_exposes_only_same_digest(self):
        path = self.root / "pred.json"
        path.write_text(json.dumps(self.pred), encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            audit.main(*self.args)
            pin = buf.getvalue().strip()
            audit.main(*self.args, pin, path, audit.sha(path))
        self.assertRegex(pin, r"^[a-f0-9]{64}$")
        self.assertEqual(buf.getvalue(), (pin + "\n") * 2)
        with self.assertRaises(ValueError):
            audit.main(*self.args, "wrong", path, audit.sha(path))

    def test_order_matters_timing_does_not(self):
        pin = audit.pools(self.root, self.data)
        self.data["rows"][0]["search_ms"] = 300
        self.assertEqual(audit.pools(self.root, self.data), pin)
        self.data["rows"][0]["arms"]["8"]["dense"].reverse()
        self.assertNotEqual(audit.pools(self.root, self.data), pin)

    def test_split_and_gold_must_be_absent(self):
        for name in ("split.json", "gold.evaluator-only.jsonl"):
            path = self.root / name
            path.touch()
            with self.assertRaises(ValueError):
                audit.pools(self.root, self.data)
            path.unlink()

    def test_query_label_rejected_even_with_fresh_digest(self):
        self.queries.write_text(self.queries.read_text(encoding="utf-8").replace('"question":', '"answer":1,"question":'), encoding="utf-8")
        self.data["inputs"][self.queries.name] = audit.sha(self.queries)
        with self.assertRaises(ValueError):
            audit.pools(self.root, self.data)

    def test_budget_and_memory_isolation(self):
        arm = self.pred["rows"][0]["arms"]["no_memory"]
        for field, value in (("input", 257), ("output", 49), ("calls", True),
                             ("spans", [["session-0001.t0002", 0, 1]])):
            previous, arm[field] = arm[field], value
            with self.assertRaises(ValueError):
                audit.receipts(self.data, self.pred, self.args[-1])
            arm[field] = previous
