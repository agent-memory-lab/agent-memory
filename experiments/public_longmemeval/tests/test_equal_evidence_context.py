import unittest

from experiments.public_longmemeval.reader_context import (
    ReaderContextError, equal_evidence_context, legacy_reader_context,
)
from agent_memory.retrieval.packing import token_estimate


class EqualEvidenceContextTests(unittest.TestCase):
    def test_skip_oversized_and_preserve_ranked_text(self):
        items = [{'id': 'a', 'text': 'x' * 260},
                 {'id': 'b', 'text': '中文' * 16},
                 {'id': 'c', 'text': 'y' * 128},
                 {'id': 'd', 'text': 'z'}]
        packed = equal_evidence_context(items, token_budget=64, item_limit=8)
        self.assertEqual([r['id'] for r in packed.delivered], ['b', 'c'])
        self.assertEqual([r['text'] for r in packed.delivered],
                         [items[1]['text'], items[2]['text']])
        self.assertEqual(packed.diagnostics['evidence_estimated_tokens'], 64)
        self.assertEqual(packed.diagnostics['omitted_input_indices'], [0, 3])
        self.assertEqual(packed.diagnostics['partial_count'], 0)
        self.assertFalse(packed.diagnostics['cross_arm_budget_equivalence'])

    def test_item_limit_and_empty(self):
        items = [{'id': str(i), 'text': 'abc'} for i in range(4)]
        result = equal_evidence_context(items, item_limit=2)
        self.assertEqual(len(result.delivered), 2)
        self.assertEqual(result.diagnostics['omitted_count'], 2)
        empty = equal_evidence_context([])
        self.assertEqual(empty.context, legacy_reader_context([]).context)
        self.assertEqual(empty.diagnostics['evidence_estimated_tokens'], 0)

    def test_mixed_unicode_and_validation(self):
        items = [{'text': 'abc中文🙂'}, {'text': 'xyz'}]
        result = equal_evidence_context(items)
        self.assertEqual(result.diagnostics['evidence_estimated_tokens'],
                         sum(token_estimate(i['text']) for i in items))
        for budget in (63, True, 64.0):
            with self.assertRaises(ReaderContextError):
                equal_evidence_context(items, token_budget=budget)
        for limit in (0, True, 101):
            with self.assertRaises(ReaderContextError):
                equal_evidence_context(items, item_limit=limit)
        with self.assertRaises(ReaderContextError):
            equal_evidence_context([{'text': ''}])

    def test_legacy_still_clips(self):
        result = legacy_reader_context([{'text': 'x' * 100}], byte_budget=32)
        self.assertTrue(result.delivered[0]['partial'])
        self.assertEqual(len(result.context.encode('utf-8')), 32)


if __name__ == '__main__':
    unittest.main()
