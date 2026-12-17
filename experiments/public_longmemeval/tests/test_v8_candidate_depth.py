import unittest

from experiments.public_longmemeval.v8_candidate_depth import (
    DEPTHS, MAX_CHARS, labelled_turn_ids, pools, ranked_turns, score_case, summarize,
)


class CandidateDepthTests(unittest.TestCase):
    def test_occurrence_identity_and_exclusion(self):
        record = {"case_id": "x", "sessions": [
            {"source_id": "session-0000", "occurred_at": "2025-01-01", "turns": [
                {"role": "user", "content": "same beta"},
                {"role": "assistant", "content": "same beta"}]},
        ]}
        ranking = ranked_turns("beta", record)
        self.assertEqual({key for key, _ in ranking},
                         {"session-0000.t0000", "session-0000.t0001"})
        record["sessions"][0]["turns"][0]["has_answer"] = True
        with self.assertRaises(ValueError):
            ranked_turns("beta", record)

    def test_depth_and_size_loss_are_distinct(self):
        ranking = [["long", MAX_CHARS + 1]] + [[str(i), 5] for i in range(1, 64)]
        result = score_case(ranking, {"long", "8", "20"}, 8)
        self.assertEqual((result["rank_missing"], result["strict_length_missing"],
                          result["refill_recovered"]), (2, 1, 1))
        self.assertEqual(result["refill_max_rank"], 9)
        self.assertEqual(score_case(ranking, {"long", "8", "20"}, 32)["rank_missing"], 0)

    def test_refill_never_exceeds_scan_or_depth(self):
        ranking = [[str(i), MAX_CHARS + 1 if i < 60 else 1] for i in range(64)]
        self.assertEqual(pools(ranking, 8)["refill"], ["60", "61", "62", "63"])
        for depth in DEPTHS:
            selected = pools(ranking, depth)
            self.assertLessEqual(len(selected["refill"]), depth)
            self.assertTrue(set(selected["strict"]) <= set(selected["refill"]))

    def test_role_offsets(self):
        raw = {"haystack_sessions": [[
            {"role": "system", "content": "hidden", "has_answer": True},
            {"role": "assistant", "content": "answer", "has_answer": True},
            {"role": "user", "content": " ", "has_answer": True},
            {"role": "user", "content": "answer", "has_answer": True}]]}
        self.assertEqual(labelled_turn_ids(raw),
                         ({"session-0000.t0000", "session-0000.t0002"}, 2))

    def test_empty_labels_not_scored(self):
        with self.assertRaises(ValueError):
            score_case([], set(), 8)

    def test_summary_complete_is_per_case(self):
        ranking = [[str(i), 1] for i in range(64)]
        rows = [{"depths": {str(d): score_case(ranking, required, d) for d in DEPTHS}}
                for required in ({"0"}, {"0", "9"})]
        self.assertEqual(summarize(rows)["8"]["strict_complete"], 1)
        self.assertEqual(summarize(rows)["16"]["strict_complete"], 2)
        self.assertEqual(summarize(rows)["8"]["strict"], 2)


if __name__ == "__main__":
    unittest.main()
