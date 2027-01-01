"""Authored blind transcripts and explicit vectors only. No model or corpus access."""

import json
import unittest
from dataclasses import replace
from hashlib import sha256
from unittest.mock import Mock

from experiments.public_longmemeval import v8_dense_replay as replay

SPEC = replay.SemanticVectorSpec("fixture", "typed", 2, "none", "query-passage/1")
DATE = "2026-01-01T00:00:00+00:00"


def pair(*texts, question="car"):
    sessions = [dict(source_id=f"session-{i:04d}", occurred_at=DATE,
                     turns=[dict(role="user", content=text)]) for i, text in enumerate(texts)]
    return (dict(case_id="synthetic", sessions=sessions),
            dict(case_id="synthetic", question=question, question_date=DATE))


def response(request, values=(1, 0)):
    return replay.EmbeddingResponse(request.space_id, request.key, values)


def run(inputs, *, query=response, document=response, **settings):
    return replay.compare(*inputs, spec=SPEC, query_lookup=query, document_lookup=document, **settings)


class DenseReplayTests(unittest.TestCase):
    def test_reject_nested_evaluator_fields_before_lookup(self):
        for at_turn in (True, False):
            inputs = pair("car")
            source = inputs[0]["sessions"][0]
            row = source["turns"][0] if at_turn else source
            row["answer"] = "must not cross into retrieval"
            lookup = Mock()
            with self.assertRaisesRegex(ValueError, "invalid blind"):
                run(inputs, query=lookup, document=lookup)
            lookup.assert_not_called()

    def test_independent_recall_can_add_and_displace_windows(self):
        trace, contexts = replay.example()
        arms = trace["arms"]
        hit = "session-0000-part-0000"
        for arm in ("bm25", "rerank"):
            self.assertNotIn(hit, arms[arm]["candidate_ids"])
        for arm in ("dense", "fusion"):
            self.assertEqual(arms[arm]["added_windows"], [hit])
            self.assertIn("automobile", contexts[arm].context)
        self.assertEqual(arms["fusion"]["displaced_windows"], ["session-0010-part-0000"])
        self.assertNotIn("automobile", json.dumps(trace))
        self.assertNotIn("car color", json.dumps(trace))
        self.assertEqual(trace, replay.example()[0])

    def test_asymmetric_inputs_original_bm25_order_and_partial_overlap(self):
        inputs = pair("car car car", "car manual", "automobile")
        windows = replay.dev.make_windows(inputs[0], window_mode="turn-aligned")
        a, b, c = windows
        query = Mock(side_effect=response)
        document = Mock(side_effect=lambda r: response(r, {a: (0, 1), b: (1, 1), c: (1, 0)}[r.source_id]))
        result, _ = run(inputs, query=query, document=document)
        self.assertEqual(query.call_count, 1)
        self.assertEqual(query.call_args.args[0].role, "query")
        self.assertEqual(query.call_args.args[0].text, "car")
        self.assertEqual([(r.role, r.source_id, r.text) for (r,), _ in document.call_args_list],
                         [("document", k, v["text"]) for k, v in windows.items()])
        arms = result["arms"]
        self.assertEqual(arms["bm25"]["window_spans"], replay.dev.bm25_arm("car", windows)["window_spans"])
        self.assertEqual(arms["bm25"]["candidate_ids"], [a, b])
        self.assertEqual(arms["rerank"]["candidate_ids"], [b, a])
        self.assertEqual(arms["dense"]["candidate_ids"], [c, b])
        self.assertEqual(arms["fusion"]["candidate_ids"], [b, a, c])

    def test_fusion_weights_change_order_with_empty_intersection(self):
        inputs = pair("car", "bicycle")
        def document(req):
            return response(req, (-1, 0) if "car" in req.text else (1, 0))
        for weight, expected in ((0.25, "bm25"), (0.75, "dense")):
            arms = run(inputs, document=document, dense_weight=weight)[0]["arms"]
            self.assertEqual(arms["fusion"]["candidate_ids"][0], arms[expected]["candidate_ids"][0])
        for weight in (0, 1, True, None, float("nan"), float("inf")):
            with self.subTest(weight=weight), self.assertRaises(ValueError):
                run(inputs, dense_weight=weight)

    def test_empty_lexical_lane_and_no_positive_cosine(self):
        inputs = pair("vehicle", question="汽车")
        arms = run(inputs)[0]["arms"]
        self.assertEqual(arms["bm25"]["candidate_ids"], [])
        self.assertEqual(arms["rerank"]["candidate_ids"], [])
        self.assertEqual(arms["fusion"]["delivered_items"], 1)
        result, _ = run(inputs, document=lambda r: response(r, (0, 1)))
        self.assertTrue(all(not a["window_spans"] for a in result["arms"].values()))

    def test_same_caps_spans_and_reader_serialization(self):
        inputs = pair(*["car " + "绿" * 480] * 67)
        result, contexts = run(inputs)
        self.assertEqual(result["vector_count"], 68)
        for name, arm in result["arms"].items():
            self.assertEqual(len(set(arm["candidate_ids"])), 60)
            self.assertEqual(arm["delivered_items"], 4)
            self.assertLessEqual(arm["estimated_content_tokens"], 2048)
            packed = contexts[name]
            self.assertEqual(arm["reader_sha256"], sha256(packed.context.encode()).hexdigest())
            self.assertEqual(packed.diagnostics["partial_count"], 0)
            for item in packed.delivered:
                self.assertEqual(arm["window_spans"][item["id"]], [(0, len(item["text"]))])

    def test_stale_wrong_space_role_identity_and_malformed_vectors_fail_closed(self):
        inputs = pair("car")
        invalid = [
            lambda r: None,
            lambda r: replace(response(r), configuration_sha256="0"*64),
            *(lambda r, kw=kw: response(replace(r, **kw)) for kw in (
                dict(role="other"), dict(source_id="other"), dict(case_id="other"), dict(text="old"))),
            *(lambda r, v=v: response(r, v) for v in (
                (), (0, 0), (True, 0), (1, 2, 3), (10**500, 0), (float("nan"), 0), (1, float("inf")))),
        ]
        for lookup in invalid:
            for lane in ("query", "document"):
                with self.subTest(lane=lane), self.assertRaises(ValueError):
                    run(inputs, **{lane: lookup})
        with self.assertRaisesRegex(ValueError, "^document vector lookup failed$"):
            run(inputs, document=Mock(side_effect=RuntimeError("private content")))

    def test_only_valid_blind_pairs_reach_lookup(self):
        record, query = pair("car")
        invalid = [
            (record, dict(query, answer="label")),
            (dict(record, original_id="label"), query),
            (dict(record, sessions=record["sessions"] * 2), query),
            (dict(record, sessions=[]), query),
            (dict(record, case_id="other"), query),
            (dict(record, case_id="other"), dict(query, case_id="other")),
            (record, dict(query, question=" ")),
            (record, dict(query, question_date="not a timestamp")),
            (dict(record, sessions=[dict(record["sessions"][0], source_id="label")]), query),
            (dict(record, sessions=[dict(record["sessions"][0], occurred_at="label")]), query),
        ]
        nested, q = pair("car")
        nested["sessions"][0]["turns"][0]["has_answer"] = True
        invalid.append((nested, q))
        lookup = Mock(side_effect=AssertionError)
        for inputs in invalid:
            with self.assertRaises(ValueError):
                run(inputs, query=lookup)
        with self.assertRaisesRegex(ValueError, "budget"):
            replay.compare(*pair(*["x"] * 17), spec=replace(SPEC, dimension=65536),
                           query_lookup=lookup, document_lookup=lookup)
        lookup.assert_not_called()
