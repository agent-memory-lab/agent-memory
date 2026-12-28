"""Test honest canonical-fit reporting and frozen selection replay."""
from copy import deepcopy
import unittest

from experiments.public_longmemeval import v8_active_qa as qa
from experiments.public_longmemeval import v8_joint_packing_preflight as p


class TestJointPackingPreflight(unittest.TestCase):
    def setUp(self):
        self.q=dict(case_id="case",question="Compare alpha and beta",
                    question_date="2024-06-02T00:00:00+00:00")
        self.rec=dict(case_id="case",sessions=[
            dict(source_id="s1",occurred_at="2024-05-01T00:00:00+00:00",
                 turns=[dict(role="user",content="alpha beta"),
                        dict(role="user",content="alpha corrected to green")])])
        self.pool=qa.projection(self.rec,self.q["question_date"])
        self.rank=list(self.pool)

    def test_fit_does_not_claim_impossibility(self):
        r=p.required_fit(self.q,self.pool,self.rank,set(self.rank),lambda _: 900)
        self.assertEqual(r["status"],"canonical_measured")
        self.assertEqual(r["fit"],[1024,2048])
        self.assertEqual(r["required_tokens"],900)

    def test_missing_and_refusal_distinct(self):
        self.assertEqual(p.required_fit(self.q,self.pool,self.rank,{"absent"},len)["status"],"not_visible")
        self.assertEqual(p.required_fit(self.q,self.pool,[],{self.rank[0]},len)["status"],"not_in_pool")
        self.assertEqual(p.required_fit(self.q,self.pool,self.rank,None,len)["status"],"refusal")

    def test_replay_rejects_tampering(self):
        count=lambda s: len(s)//3+1
        row=p.case_selection(self.q,self.rec,count)
        self.assertEqual(p.validate_selection(row,self.q,self.rec,count),row)
        bad=deepcopy(row)
        bad["budgets"]["512"]["joint_sha"]="0"*64
        with self.assertRaises(ValueError):
            p.validate_selection(bad,self.q,self.rec,count)

    def test_zero_generation_reader_allowance(self):
        # Exercise the actual pinned loader boundary with a fake backend. No weights
        # or real generation are needed; even an accidental predict must fail closed.
        from hashlib import sha256
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        model = Mock()
        template = "test-template"
        model.metadata = {"general.architecture": "qwen35",
                          "tokenizer.chat_template": template}
        model.tokenize.return_value = [1, 2, 3]
        fake = SimpleNamespace(__version__="0.3.23", Llama=Mock(return_value=model))
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "model.gguf"
            (path.parent / "revision").write_text(qa.REVISION, encoding="utf-8")
            with patch.dict("sys.modules", {"llama_cpp": fake}), \
                 patch.object(qa, "sha", return_value=qa.WEIGHTS), \
                 patch.object(qa, "TEMPLATE", sha256(template.encode()).hexdigest()):
                count, predict, meter = qa.load_model(path, max_calls=0)
                self.assertEqual(count("probe"), 3)
                with self.assertRaisesRegex(ValueError, "Reader allowance exceeded"):
                    predict("probe")
                self.assertFalse(any(meter.values()))
                model.reset.assert_not_called()
                model.create_completion.assert_not_called()
