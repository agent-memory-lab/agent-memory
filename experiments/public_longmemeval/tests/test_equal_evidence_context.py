import unittest

from experiments.public_longmemeval.reader_context import (
    ReaderContextError, equal_evidence_context, legacy_reader_context,
    equal_budget_raw_chunks, EQUAL_RAW_CHUNK_TOKENS, source_labeled_context,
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

    def test_budget_chunks_preserve_long_mixed_transcript(self):
        prefix = '[2026-01-01T00:00:00+00:00] '
        for text in ('x' * 9000, '中文🙂abc' * 1600, 'abc', ''):
            with self.subTest(length=len(text)):
                windows = list(equal_budget_raw_chunks(text, prefix=prefix))
                self.assertEqual(''.join(w[len(prefix):] for w in windows), text)
                self.assertTrue(all(w.startswith(prefix) for w in windows))
                self.assertTrue(all(0 < token_estimate(w) <= EQUAL_RAW_CHUNK_TOKENS
                                    for w in windows))
                if text:
                    self.assertTrue(windows)
        windows = list(equal_budget_raw_chunks('x' * 9000, prefix=prefix))
        packed = equal_evidence_context([{'text': w} for w in windows])
        self.assertGreaterEqual(len(packed.delivered), 4)
        self.assertEqual(packed.diagnostics['partial_count'], 0)

    def test_budget_chunks_prefix_and_invalid_budget(self):
        self.assertEqual(list(equal_budget_raw_chunks('abcde', prefix='界',
                                                     token_budget=2)),
                         ['界abcd', '界e'])
        with self.assertRaises(ReaderContextError):
            list(equal_budget_raw_chunks('界', prefix='界', token_budget=1))
        with self.assertRaises(ReaderContextError):
            list(equal_budget_raw_chunks('abc', token_budget=True))

    def test_source_framing_keeps_equal_protocol_identity(self):
        row = {'id': 'chunk', 'text': 'Original evidence', 'kind': 'event',
               'source_ids': ['session']}
        packed = source_labeled_context(equal_evidence_context([row]))
        self.assertEqual(packed.diagnostics['mode'], 'raw-whole-selected-source-bound/v3')
        self.assertEqual(packed.diagnostics['base_selection_mode'], 'raw-whole-evidence/v1')
        self.assertEqual(packed.delivered[0]['text'], row['text'])
        self.assertTrue(packed.diagnostics['shared_estimated_evidence_cap'])

    def test_legacy_still_clips(self):
        result = legacy_reader_context([{'text': 'x' * 100}], byte_budget=32)
        self.assertTrue(result.delivered[0]['partial'])
        self.assertEqual(len(result.context.encode('utf-8')), 32)


if __name__ == '__main__':
    unittest.main()
