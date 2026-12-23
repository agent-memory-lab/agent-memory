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
