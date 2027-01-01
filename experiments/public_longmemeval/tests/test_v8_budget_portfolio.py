"""Controlled selection ablations; no QA labels or model calls."""
import unittest

from experiments.public_longmemeval.v8_budget_portfolio import choose


def row(key, text, start=0):
    return key, start, start + len(text), text


def greedy(options, measure, cap):
    """Reference first-fit in retrieval order, not a benchmark score."""
    out = []
    for key, a, b, _ in options:
        if len(out) == 8 or any(k == key for k, _, _ in out):
            continue
        if measure(out + [[key, a, b]]) <= cap:
            out.append([key, a, b])
    return out


class Portfolio(unittest.TestCase):
    def test_retry_shorter_window_for_complementary_source(self):
        opts = [row("a", "Orion airport. A lengthy paragraph on food."),
                row("a", "Orion airport."), row("b", "Oslo gate 19.", 5)]
        cap = 62

        def cost(spans):
            return 15 + sum(b - a + 3 for _, a, b in spans)

        self.assertEqual(len(greedy(opts, cost, cap)), 1)
        new = choose("Orion airport and Oslo gate?", opts, cost, cap)
        self.assertEqual(new, [["a", 0, 14], ["b", 5, 18]])
        self.assertLessEqual(cost(new), cap)

    def test_amendment_beats_repeated_source_and_unrelated_number(self):
        opts = [row("old", "Dock date April 12"), row("repeat", "Dock date April 12!"),
                row("noise", "Banana 213"), row("revision", "Dock date now April 15")]
        cost = lambda s: 90 + 70 * len(s)
        self.assertEqual([s[0] for s in greedy(opts, cost, 256)], ["old", "repeat"])
        new = choose("What is the dock date?", opts, cost)
        self.assertEqual([s[0] for s in new], ["old", "revision"])

    def test_real_combined_count_and_source_order(self):
        opts = [row(3, "party supplies"), row(2, "party supplies boxes"),
                row(5, "event location")]
        measured = []

        def count(spans):
            ids = tuple(k for k, _, _ in spans)
            measured.append(ids)
            return 256 if ids == (3, 5) else 270 if len(ids) > 1 else 128

        selected = choose("party supplies boxes and event location", opts, count)
        self.assertEqual([s[0] for s in selected], [3, 5])
        self.assertIn((3, 5), measured)

    def test_multiple_windows_under_one_key(self):
        opts = [row("same", "ticket gate " + "x" * k) for k in range(10, 0, -1)]
        go = lambda spans: 243 + sum(b - a for _, a, b in spans)
        self.assertEqual(choose("ticket gate", opts, go), [["same", 0, 13]])
        self.assertEqual(choose("ticket gate", opts, lambda _: 257), [])

    def test_caps_and_determinism(self):
        opts = [row(i, f"Cost {i} for event") for i in range(140)]
        calls = []

        def count(spans):
            calls.append(spans)
            return 30 + 20 * len(spans)

        first = choose("event cost", opts, count)
        self.assertTrue(1 <= len(calls) <= 300)
        self.assertEqual(len(first), 8)
        self.assertEqual(len({k for k, _, _ in first}), 8)
        self.assertIn(first, calls)
        self.assertEqual(first, choose("event cost", opts, count))

    def test_invalid_receipts_and_offsets(self):
        for invalid in (True, None, -1, 0.5):
            with self.assertRaises(ValueError):
                choose("cost", [row("key", "cost")], lambda _: invalid)
        with self.assertRaises(ValueError):
            choose("cost", [("key", 0, 9, "cost")], lambda _: 12)
        with self.assertRaises(ValueError):
            choose("cost", [], lambda _: 12, 257)

    def test_no_reverse_insertion_of_unrelated_numbers(self):
        opts = [row("junk", "banana 213"), row("ref", "Dock date April 12 at Pierce Point"),
                row("detail", "Pierce Point changed to April 15")]
        new = choose("Dock date?", opts, lambda s: 10 * len(s))
        self.assertEqual([s[0] for s in new], ["ref", "detail"])

    def test_nonlexical_retrieval_fallback_and_opposing_directions(self):
        opts = [row("a", "Oslo to London"), row("b", "London to Oslo")]
        self.assertEqual(len(choose("Oslo travel", opts, lambda s: 20 * len(s))), 2)
        self.assertTrue(choose("which city?", opts, lambda s: 20 * len(s)))

    def test_explicit_required_intervals_preserve_distinct_identical_events(self):
        opts = [row("first", "Dock opens Monday"), row("second", "Dock opens Monday")]
        required = (opts[0][:3], opts[1][:3])
        cost = lambda spans: 40 + 60 * len(spans)
        self.assertEqual(len(choose("Dock opens?", opts, cost)), 1)
        self.assertEqual(choose("Dock opens?", opts, cost, required_spans=required),
                         [list(x) for x in required])
        self.assertEqual(choose("Dock opens?", opts, cost, cap=159, required_spans=required), [])
        self.assertEqual(choose("Dock opens?", opts, cost, cap=160, required_spans=required),
                         [list(x) for x in required])

    def test_required_interval_is_not_source_key_presence(self):
        opts = [row("event", "Dock opens Monday"),
                row("event", "Correction: Friday", 100)]
        required = (opts[1][:3],)
        self.assertEqual(choose("Dock opens?", opts, lambda _: 50, required_spans=required),
                         [list(opts[1][:3])])
        # The existing one-window transport cannot satisfy these two ranges.
        self.assertEqual(choose("Dock opens?", opts, lambda _: 50,
                                required_spans=tuple(x[:3] for x in opts)), [])
        self.assertEqual(choose("Dock opens?", opts, lambda _: 50,
                                required_spans=(("event", 90, 110),)), [])

    def test_required_span_validation(self):
        with self.assertRaises(ValueError):
            choose("Dock?", [row("a", "Dock")], lambda _: 20,
                   required_spans=(("a", True, 4),))

    def test_explicit_nonlexical_interval_is_not_pruned(self):
        opts = [row("first", "Dock opens Monday"), row("second", "It was."),
                row("third", "It was.")]
        required = tuple(x[:3] for x in opts)
        self.assertEqual(choose("Dock opens?", opts, lambda s: 20 * len(s),
                                required_spans=required), [list(x) for x in required])
