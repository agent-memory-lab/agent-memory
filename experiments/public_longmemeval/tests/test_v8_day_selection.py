from dataclasses import replace
import unittest

from experiments.public_longmemeval.v8_day_selection import (
    assess_day_join, replay, reserve_day_evidence, scenario,
)


class DaySelectionTests(unittest.TestCase):
    def test_conflicting_dates_cannot_disappear_when_the_budget_is_tight(self):
        plan, _, _, records, witnesses = scenario("conflict", limit=2)
        self.assertEqual(reserve_day_evidence(plan, tuple(records.values()), tuple(witnesses.values())),
                         ("conflict", ()))

    def test_corrected_and_original_snapshots_require_both_sources(self):
        for state, days in (("before", 2), ("after", 19)):
            plan, _, _, records, witnesses = scenario(state, limit=2, token_budget=910)
            bound = tuple(witnesses.values())
            status, selected = reserve_day_evidence(plan, tuple(reversed(records.values())), bound)
            self.assertEqual(status, "ready")
            self.assertEqual({r.source_id for r in selected}, set(witnesses))
            reply = assess_day_join(plan, plan.contract, selected, bound)
            self.assertTrue(reply.resolution.value.startswith(f"{days} calendar days "))
            self.assertEqual(reserve_day_evidence(plan, selected, bound[:1]), ("insufficient", ()))

    def test_no_partial_fallback_on_overflow_or_stale_revision(self):
        for limits in (dict(limit=1), dict(token_budget=909)):
            plan, _, _, records, witnesses = scenario("after", **limits)
            all_records = tuple(records.values())
            bound = tuple(witnesses.values())
            self.assertEqual(reserve_day_evidence(plan, all_records, bound), ("budget", ()))
            stale = (replace(bound[0], source_revision="old"), bound[1])
            self.assertEqual(reserve_day_evidence(plan, all_records, stale), ("invalid", ()))

    def test_full_pool_decision_independent_of_candidate_order(self):
        for state, counts in (("before", {"resolved": 120}), ("after", {"resolved": 120}),
                              ("conflict", {"conflict": 720})):
            self.assertEqual(replay(state)["candidates_first"], counts)
