import unittest
from unittest.mock import Mock, patch

from agent_memory.retrieval.packing import token_estimate
from experiments.public_longmemeval import v8_turn_groups as groups
from experiments.public_longmemeval import v8_window_oracle as oracle


def session(sid, *bodies):
    return dict(source_id=sid, occurred_at="2025-01-01",
                turns=[dict(role="user", content=body) for body in bodies])


def fixture():
    sessions = [session("target", "formal switch", "acceptance"),
                session("noise", "unrelated"), session("other", "formal switch")]
    windows = {
        "a": dict(session_id="target", body_start=6, text="T:formal ", prefix_chars=2),
        "b": dict(session_id="target", body_start=13, text="T:switch\nuser: acceptance", prefix_chars=2),
        "n": dict(session_id="noise", body_start=6, text="T:unrelated", prefix_chars=2),
        "x": dict(session_id="other", body_start=6, text="T:formal switch", prefix_chars=2),
    }
    for row in windows.values():
        row["occurred_at"] = "2025-01-01"
    return sessions, windows


def pool(windows, *ids):
    return {wid: [[0, len(windows[wid]["text"])]] for wid in ids}


class TurnGroupTests(unittest.TestCase):
    def test_reconstruct_split_turn_in_source_order_and_keep_occurrence_identity(self):
        sessions, windows = fixture()
        turns, units = groups.complete_turns(sessions, windows, pool(windows, "b", "x", "a"))
        matches = [units[t.source_id] for t in turns if t.text == "formal switch"]
        self.assertCountEqual(matches, [("a", "b"), ("x",)])
        self.assertIn(("b",), units.values())  # second turn shares a window

    def test_missing_first_middle_or_last_never_admitted_as_complete(self):
        sessions = [session("s", "alpha beta gamma")]
        windows = {}
        for wid, start, text in (("a", 6, "alpha "), ("b", 12, "beta "), ("c", 17, "gamma")):
            windows[wid] = dict(session_id="s", body_start=start, text="T:" + text,
                                prefix_chars=2, occurred_at="2025-01-01")
        for missing in windows:
            with self.subTest(missing=missing):
                ids = [wid for wid in windows if wid != missing]
                self.assertEqual(groups.complete_turns(sessions, windows, pool(windows, *ids)), ([], {}))
        turns, _ = groups.complete_turns(sessions, windows, pool(windows, "c", "a", "b"))
        self.assertEqual(turns[0].text, "alpha beta gamma")

    def test_no_candidate_outside_pool_and_no_speaker_header_scoring(self):
        sessions, windows = fixture()
        turns, _ = groups.complete_turns(sessions, windows, pool(windows, "b"))
        self.assertEqual([t.text for t in turns], ["acceptance"])
        with self.assertRaises(ValueError):
            groups.complete_turns(sessions, windows, {"a": [[1, 3]]})

    def test_overlap_rejected(self):
        sessions, windows = fixture()
        windows["overlap"] = dict(windows["a"])
        with self.assertRaisesRegex(ValueError, "overlapping"):
            groups.complete_turns(sessions, windows, pool(windows, "a", "b", "overlap"))

    def test_group_first_prevents_anchor_starvation(self):
        sessions, windows = fixture()
        candidates = pool(windows, "n", "b", "a")
        cap = sum(token_estimate(windows[wid]["text"]) for wid in ("a", "b"))
        arms = groups.select("formal switch", sessions, windows, candidates, budget=cap, limit=2)
        self.assertEqual([r[0] for r in arms["complete_turn_first"]], ["a", "b"])
        self.assertNotEqual({r[0] for r in arms["complete_turn"]}, {"a", "b"})

    def test_shared_window_charged_once_and_item_cap(self):
        sessions, windows = fixture()
        candidates = pool(windows, "b", "a", "n")
        cap = sum(token_estimate(windows[wid]["text"]) for wid in ("a", "b"))
        for spans in groups.select("formal switch acceptance", sessions, windows, candidates,
                                   budget=cap, limit=2).values():
            ids = [r[0] for r in spans]
            self.assertEqual(set(ids), {"a", "b"})
            self.assertEqual(len(ids), len(set(ids)))
            self.assertLessEqual(sum(token_estimate(windows[i]["text"]) for i in ids), cap)
        spans = groups.select("formal switch", sessions, windows, candidates, limit=1)
        self.assertTrue(all(len(s) <= 1 for s in spans.values()))

    def test_no_match_preserves_pool_order_and_bounds(self):
        sessions, windows = fixture()
        candidates = pool(windows, "n", "b", "x", "a")
        arms = groups.select("missing-token", sessions, windows, candidates)
        for spans in arms.values():
            self.assertEqual([r[0] for r in spans], list(candidates))
        self.assertEqual(groups.select("switch", sessions, windows, candidates, budget=0),
                         {"complete_turn": [], "complete_turn_first": []})
        with self.assertRaises(ValueError):
            groups.select("switch", sessions, windows, candidates, budget=2049)

    def test_completed_turn_delivered_in_source_order_after_suffix_anchor(self):
        sessions, windows = fixture()
        candidates = pool(windows, "b", "a", "n")
        cap = sum(token_estimate(windows[wid]["text"]) for wid in ("a", "b"))
        arms = groups.select("formal switch", sessions, windows, candidates, budget=cap, limit=2)
        for name, spans in arms.items():
            with self.subTest(arm=name):
                self.assertEqual([span[0] for span in spans], ["a", "b"])

    def test_overlapping_admitted_groups_share_ordered_component(self):
        windows = {
            "a": dict(session_id="s", body_start=0, text="T:alpha", prefix_chars=2),
            "b": dict(session_id="s", body_start=5, text="T:beta", prefix_chars=2),
            "c": dict(session_id="s", body_start=9, text="T:gamma", prefix_chars=2),
            "n": dict(session_id="other", body_start=0, text="T:noise", prefix_chars=2),
        }
        candidates = pool(windows, "c", "n", "b", "a")
        cap = sum(token_estimate(row["text"]) for row in windows.values())
        spans = groups._pack(windows, candidates, (("b", "c"), ("a", "b")),
                             group_first=False, budget=cap, limit=4)
        self.assertEqual([span[0] for span in spans], ["a", "b", "c", "n"])
        self.assertEqual(sum(token_estimate(windows[span[0]]["text"]) for span in spans), cap)

    def test_overlap_after_missing_prefix_is_rejected(self):
        sessions = [session("s", "alpha beta gamma")]
        windows = {
            "a": dict(session_id="s", body_start=12, text="T:beta ", prefix_chars=2,
                      occurred_at="2025-01-01"),
            "b": dict(session_id="s", body_start=14, text="T:ta gamma", prefix_chars=2,
                      occurred_at="2025-01-01"),
        }
        with self.assertRaisesRegex(ValueError, "overlapping"):
            groups.complete_turns(sessions, windows, pool(windows, "a", "b"))

    def test_new_audit_freeze_must_match_before_gold(self):
        frozen = Mock()
        frozen.read_bytes.return_value = b'{"rows":{"case":[]}}'
        replay = Mock(return_value=({"rows": {}}, {}, {}))
        with patch.object(oracle.dev, "pinned_inputs") as gold:
            with self.assertRaisesRegex(ValueError, "selection or input changed"):
                oracle.audit(None, None, None, None, frozen, freeze_selections=replay)
            gold.assert_not_called()
