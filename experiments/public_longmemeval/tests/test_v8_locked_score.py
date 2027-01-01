"""Private-coordinate scoring must not promote blocked plans or drop sources."""
from pathlib import Path
import tempfile
import unittest

from experiments.public_longmemeval.v8_locked_score import inspect_arm, score


class LockedScoring(unittest.TestCase):
    def test_budget_before_scoring_and_complete_turn_only(self):
        base = [["a", 0, 3, 4], ["b", 0, 4, 4]]
        added = base + [["c", 0, 8, 8]]
        record = dict(costs=[300, 256, 245, 256], fixed=base, refill=added)
        old, minute, fixed, refill = inspect_arm(record)
        self.assertEqual(old, (300, set(), set()))
        self.assertEqual(minute, (256, {"a", "b"}, {"b"}))
        self.assertEqual(fixed[1:], minute[1:])
        self.assertEqual(refill, (256, {"a", "b", "c"}, {"b", "c"}))
        blocked = dict(costs=[400, 380, 360, 360], fixed=base, refill=base)
        self.assertTrue(all(not (sources or whole) for _, sources, whole in inspect_arm(blocked)))

    def test_replacement_partial_addition_duplicates_and_cost_regressions_rejected(self):
        base = [["a", 0, 4, 4]]
        for added in ([], [["c", 0, 4, 4]], base * 2, base + [["c", 1, 3, 3]]):
            with self.assertRaises(ValueError):
                inspect_arm(dict(costs=[230, 215, 205, 240], fixed=base, refill=added))
        for costs in ([225, 210, 230, 230], [240, 210, 205, 257], [True, 2, 1, 1]):
            with self.assertRaises(ValueError):
                inspect_arm(dict(costs=costs, fixed=base, refill=base))

    def test_unmeasured_and_no_memory_are_different(self):
        missing = inspect_arm({})
        control = inspect_arm(dict(costs=[85] * 4, fixed=[], refill=[]), empty=True)
        self.assertEqual([x[0] for x in missing], [None] * 4)
        self.assertEqual([x[0] for x in control], [85] * 4)
        with self.assertRaises(ValueError):
            inspect_arm({}, empty=True)

    def test_hash_checked_before_access_to_raw_dataset(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "frozen.json"
            path.write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "changed frozen"):
                score(path, "f" * 64, "absent.json")
