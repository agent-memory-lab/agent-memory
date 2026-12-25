from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from experiments.public_longmemeval import v8_budget_delivery as delivery


class Delivery(TestCase):
    def run_case(self, cost=len, trace=None):
        text = "Background. " * 40 + "Atlas opens June 2. Actually Atlas opens June 3."
        pool = {"x": SimpleNamespace(text=text), "excluded": None}

        def render(question, date, spans, source):
            return question + date + "".join(source[k].text[a:b] for k, a, b in spans)

        return delivery.rescue("When does Atlas open?", "2026", ["x"], pool, cost,
                               render, {} if trace is None else trace)

    def test_compact(self):
        trace = {}
        spans, rendered, status = self.run_case(trace=trace)
        self.assertEqual(status, "ready")
        self.assertEqual(spans[0][0], "x")
        self.assertIn("June 2. Actually Atlas opens June 3", rendered)
        self.assertGreater(trace["min_whole"], 256)
        self.assertEqual(trace["tokens"], len(rendered))

    def test_guard(self):
        self.assertEqual(self.run_case(lambda _: 257)[2], "over_budget")
        self.assertEqual(self.run_case(lambda _: 256)[2], "ready")
        self.assertEqual(self.run_case(trace={"dependent_ids": ["x"]})[2], "over_budget")
        with patch.object(delivery, "choose", return_value=[["excluded", 1, 3]]):
            with self.assertRaises(ValueError):
                self.run_case()

    def test_frozen(self):
        with self.assertRaises(ValueError):
            delivery.install("changed")

    def test_strict_delivery_requires_original_interval_not_just_key(self):
        pool = {"a": SimpleNamespace(text="Dock opens Monday"),
                "b": SimpleNamespace(text="Dock opens Monday")}
        required = tuple((k, 0, len(v.text)) for k, v in pool.items())
        render = lambda q, date, spans, source: q + date + "".join(
            source[k].text[a:b] for k, a, b in spans)
        trace = {}
        spans, packet, status = delivery.rescue(
            "Dock opens?", "2026", ["a", "b"], pool, len, render, trace,
            required_spans=required)
        self.assertEqual(status, "ready")
        self.assertEqual(spans, [list(x) for x in required])
        self.assertEqual(trace["required_span_covered"], 2)
        self.assertEqual(trace["tokens"], len(packet))
        # Verify the delivery boundary independently of the selector.
        with patch.object(delivery, "choose", return_value=[list(required[0])]):
            spans, packet, status = delivery.rescue(
                "Dock opens?", "2026", ["a", "b"], pool, len, render, {},
                required_spans=required)
        self.assertEqual((spans, packet, status), ([], None, "over_budget"))

    def test_reviewed_window_not_dropped_before_selection(self):
        text = "Atlas opens Monday. " * 60 + "It was Friday. Actually, Saturday. Only for members."
        a = text.index("Saturday")
        required = (("x", a, a + len("Saturday")),)
        pool = {"x": SimpleNamespace(text=text)}
        render = lambda q, date, spans, source: q + date + "".join(
            source[k].text[l:r] for k, l, r in spans)
        trace = {}
        spans, packet, status = delivery.rescue("Atlas opens?", "2026", ["x"],
            pool, len, render, trace, required_spans=required)
        self.assertEqual(status, "ready")
        self.assertIn("It was Friday. Actually, Saturday. Only for members.", packet)
        self.assertEqual(trace["required_span_covered"], 1)
        self.assertEqual(len(spans), 1)
        # A requirement outside the frozen pool must not cause an extra read.
        trace = {}
        self.assertEqual(delivery.rescue("Atlas opens?", "2026", ["x"],
            pool, len, render, trace, required_spans=(("missing", 0, 1),)),
            ([], None, "over_budget"))
        self.assertEqual(trace["required_span_failure"], "outside_pool")
