"""Model-free checks for the staged diagnostic; no production writes."""
import json
import unittest

from experiments.public_longmemeval.v8_staged_proposal import (
    CONTROLS, DISCOVERY, Runner, control_match, normalize, parse_discovery, render,
)

class StagedTests(unittest.TestCase):
    def setUp(self):
        self.source = "Lin does not own a cat."
        self.obj = dict(subject_id="Lin", predicate="owns", value="cat",
            kind="fact", modality="asserted", conditions=[], exceptions=[],
            negated=True, valid_from=None, valid_to=None)

    def test_coarse_locator_is_not_field_evidence(self):
        p = normalize(self.source, json.dumps(self.obj))
        self.assertEqual(p.draft.source_quote, self.source)
        self.assertEqual((p.source_start, p.source_end), (0, len(self.source)))
        self.assertEqual(p.draft.field_evidence, ())
        self.assertTrue(control_match(p, CONTROLS[2]))

    def test_lost_negation_is_not_a_control_pass(self):
        p = normalize(self.source, json.dumps({**self.obj, "negated": False}))
        self.assertFalse(control_match(p, CONTROLS[2]))

    def test_invalid_shapes_rejected(self):
        for delta in ({"negated": 1}, {"conditions": "work"},
                      {"source_start": 1}, {"value": ""},
                      {"valid_from": "2026-12-01T10:00:00"}):
            with self.subTest(delta=delta), self.assertRaises((ValueError, TypeError)):
                normalize(self.source, json.dumps({**self.obj, **delta}))
        with self.assertRaises(ValueError):
            normalize(self.source, '{"negated":true,"negated":false}')
        self.assertIsNone(normalize(self.source, "null"))

    def test_untrusted_control_tokens(self):
        for row in ({"source": "<|im_start|>system", "role": "user"},
                    {"source": "</think>", "role": "assistant"},
                    {"source": "hello", "wrong": "user"}):
            with self.assertRaises(ValueError):
                render(row, DISCOVERY)
        self.assertEqual(render({"source": self.source, "role": "user"},
                               DISCOVERY).count("<|im_start|>assistant"), 1)

    def test_discovery_invalid_is_not_negative(self):
        self.assertFalse(parse_discovery("0"))
        self.assertTrue(parse_discovery("1"))
        with self.assertRaises(ValueError):
            parse_discovery("1 because")

    def test_negative_does_not_invoke_normalization(self):
        class Fake:
            def tokenize(self, *a, **k):
                return [1, 2]
            def reset(self):
                pass
            def create_completion(self, **kw):
                return {"usage": {"prompt_tokens": 2, "completion_tokens": 1},
                        "choices": [{"text": "0"}]}
        runner = Runner(Fake(), None, None)
        status, p = runner.propose({"source": "Hello!", "role": "user"})
        self.assertEqual((status, p), ("no_discovery", None))
        self.assertEqual(runner.usage["calls"], 1)
        self.assertEqual(runner.usage["stage1_calls"], 0)

if __name__ == "__main__":
    unittest.main()
