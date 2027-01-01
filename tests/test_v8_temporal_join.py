"""Pure host day-join contract tests, runnable with the installed real package."""
import asyncio
import random
import unittest
from dataclasses import replace
from datetime import UTC, date, datetime
from hashlib import sha256

from agent_memory.domain import MemoryQuery, MemoryScope
from agent_memory.retrieval.evidence_research_contracts import CallAllowance, EvidenceRecord
from agent_memory.retrieval.temporal_join import (
    DateWitness, DayJoinResolver, EventDateOperand, assess_day_join, compile_day_join,
)


def record(name, text, *, revision="v1", occurred_at="2026-12-12T08:00:00+00:00"):
    body = sha256(text.encode()).hexdigest()
    key = sha256(f"{name}:{revision}:{body}:{occurred_at}".encode()).hexdigest()
    return EvidenceRecord(key, name, text, body, revision, occurred_at)


def plan(operation="elapsed_days"):
    q = MemoryQuery(MemoryScope("date-join", session_id="one"),
                    "How many calendar days between cobalt rehearsal and amber launch?",
                    limit=8, token_budget=2048, include_current_state=False,
                    request_id="fixed-day-join")
    return compile_day_join(q, EventDateOperand("project-cobalt", "rehearsal-1", "cobalt rehearsal"),
                           EventDateOperand("project-amber", "launch-1", "amber launch"),
                           operation=operation)


def witness(p, endpoint, r, day):
    return DateWitness.bind(p, p.operands[endpoint][0], r, offset=r.text.index(day), day=day)


def fixture(p, a="2024-02-28", b="2024-03-01"):
    records = (record("a", "彩排发生于 " + a), record("b", "上线发生于 " + b))
    return records, (witness(p, 0, records[0], a), witness(p, 1, records[1], b))


class TemporalJoinTests(unittest.TestCase):
    def test_compiler_preserves_query_and_binds_order_identity_operation(self):
        p = plan()
        self.assertEqual([r.kind for r in p.contract.requirements], ["fact", "fact", "temporal"])
        self.assertEqual(p.contract.requirements[-1].precision, "day")
        self.assertFalse(p.contract.allow_approximate)
        self.assertEqual([r.search_text for r in p.contract.requirements[:2]],
                         ["cobalt rehearsal", "amber launch"])
        self.assertNotEqual(p.relation_id, plan("event_order").relation_id)
        reversed_plan = compile_day_join(p.contract.query, p.second, p.first)
        self.assertNotEqual(p.relation_id, reversed_plan.relation_id)
        self.assertNotEqual(p.contract.fingerprint, reversed_plan.contract.fingerprint)
        with self.assertRaises(ValueError):
            replace(p, operation="day_delta")
        with self.assertRaises(ValueError):
            replace(p, contract=replace(p.contract, allow_approximate=True))
        with self.assertRaises(ValueError):
            replace(p, contract=replace(p.contract, registered_question="other"))

    def test_valid_and_known_at_are_not_reinterpreted(self):
        p = plan()
        query = replace(p.contract.query, valid_at=datetime(2024, 2, 28, tzinfo=UTC),
                        known_at=datetime(2025, 1, 1, tzinfo=UTC))
        compiled = compile_day_join(query, p.first, p.second)
        self.assertEqual(compiled.contract.query, query)
        self.assertNotEqual(compiled.contract.fingerprint, p.contract.fingerprint)

    def test_compiler_refuses_ambiguous_or_invalid_operands(self):
        p = plan()
        with self.assertRaises(ValueError):
            compile_day_join(p.contract.query, p.first, p.first)
        with self.assertRaises(ValueError):
            compile_day_join(p.contract.query, p.first, replace(p.second, search_text=" Cobalt Rehearsal "))
        with self.assertRaises(ValueError):
            compile_day_join(p.contract.query, p.first, p.second, operation="duration_hours")
        with self.assertRaises(ValueError):
            EventDateOperand("", "event", "query")

    def test_calendar_days_leap_year_and_original_provenance(self):
        p = plan(); records, witnesses = fixture(p)
        a = assess_day_join(p, p.contract, records, witnesses)
        self.assertEqual(a.status, "resolved")
        self.assertEqual(a.resolution.value, "2 calendar days (2024-02-28 to 2024-03-01)")
        self.assertEqual(set(a.resolution.evidence_keys), {r.key for r in records})
        self.assertEqual(a.resolution.requirement_id, p.relation_id)
        self.assertEqual(a.resolution.precision, "day")
        self.assertFalse(a.resolution.approximate)

    def test_signed_delta_and_reversed_elapsed(self):
        for op, status, expected in [("day_delta", "resolved", "-2 calendar days"),
                                     ("elapsed_days", "conflict", None)]:
            p = plan(op); records, witnesses = fixture(p, "2024-03-01", "2024-02-28")
            result = assess_day_join(p, p.contract, records, witnesses)
            self.assertEqual(result.status, status)
            if expected:
                self.assertTrue(result.resolution.value.startswith(expected))
            else:
                self.assertIsNone(result.resolution)
                self.assertEqual(result.reason, "end_before_start")

    def test_event_order_all_three_relations(self):
        for a, b, label in [("2024-02-28", "2024-03-01", "first event before second"),
                            ("2024-03-01", "2024-02-28", "first event after second"),
                            ("2024-03-01", "2024-03-01", "same calendar day")]:
            p = plan("event_order"); records, witnesses = fixture(p,a,b)
            result = assess_day_join(p,p.contract,records,witnesses)
            self.assertTrue(result.resolution.value.startswith(label))

    def test_same_record_can_support_both_distinct_event_spans(self):
        p = plan(); r = record("both", "rehearsal:2024-02-28;launch:2024-03-01")
        result = assess_day_join(p, p.contract, (r,), (witness(p,0,r,"2024-02-28"),
                                                       witness(p,1,r,"2024-03-01")))
        self.assertEqual(result.status,"resolved")
        self.assertEqual(result.resolution.evidence_keys,(r.key,))

    def test_missing_event_even_with_source_timestamp(self):
        p = plan(); records,witnesses = fixture(p)
        result = assess_day_join(p,p.contract,records,witnesses[:1])
        self.assertEqual((result.status,result.reason),("insufficient","missing_event_day"))
        self.assertIsNone(result.resolution)

    def test_contradictory_date_is_not_voted_away(self):
        p=plan(); records, witnesses=fixture(p)
        conflict=record("a2","rehearsal 2024-02-27")
        for values in (witnesses+(witness(p,0,conflict,"2024-02-27"),),
                       (witness(p,0,conflict,"2024-02-27"),)+witnesses*3):
            result=assess_day_join(p,p.contract,records+(conflict,),values)
            self.assertEqual((result.status,result.reason),("conflict","conflicting_event_days"))
            self.assertIsNone(result.resolution)

    def test_duplicate_and_order_invariance_keeps_all_witness_sources(self):
        p=plan(); records,witnesses=fixture(p)
        corroboration=record("a2","rehearsal 2024-02-28")
        all_records=records+(corroboration,)
        all_witnesses=witnesses+(witness(p,0,corroboration,"2024-02-28"),)
        a=assess_day_join(p,p.contract,all_records,all_witnesses)
        b=assess_day_join(p,p.contract,tuple(reversed(all_records)),tuple(reversed(all_witnesses))*2)
        self.assertEqual(a,b)
        self.assertEqual(set(a.resolution.evidence_keys),{r.key for r in all_records})

    def test_contract_cross_scope_time_and_request_replay(self):
        p=plan(); records,witnesses=fixture(p)
        for q in (replace(p.contract.query,scope=MemoryScope("foreign")),
                  replace(p.contract.query,request_id="other"),
                  replace(p.contract.query,known_at=datetime(2025,1,1,tzinfo=UTC))):
            foreign=compile_day_join(q,p.first,p.second)
            result=assess_day_join(foreign,foreign.contract,records,witnesses)
            self.assertEqual(result.status,"invalid")
            self.assertIsNone(result.resolution)
            self.assertEqual(assess_day_join(p,foreign.contract,records,witnesses).reason,
                             "contract_binding_mismatch")

    def test_forged_or_stale_witness_rejected_not_silently_dropped(self):
        p=plan(); records,witnesses=fixture(p); w=witnesses[0]
        for changes in ({"entity_id":"foreign"},{"event_id":"other"},
                        {"requirement_id":"unknown"},{"source_revision":"v2"},
                        {"source_id":"other"},{"evidence_key":"0"*64},
                        {"text_sha256":"f"*64},{"contract_fingerprint":"0"*64},
                        {"offset":w.offset+1},{"day":"2024-02-29"}):
            result=assess_day_join(p,p.contract,records,witnesses+(replace(w,**changes),))
            self.assertEqual(result.status,"invalid",changes)
            self.assertIsNone(result.resolution)
        stale=replace(records[0],text=records[0].text+" changed")
        self.assertEqual(assess_day_join(p,p.contract,(stale,records[1]),witnesses).reason,
                         "record_content_digest_mismatch")

    def test_iso_dates_and_bounds(self):
        p=plan(); records,witnesses=fixture(p)
        for invalid in ("2024-02-30","2024-2-28","20240228","2024-02","yesterday"):
            with self.assertRaises(ValueError):
                replace(witnesses[0],day=invalid)
        with self.assertRaises(ValueError):
            replace(witnesses[0],offset=True)
        r=record("fake","12024-02-28")
        self.assertEqual(assess_day_join(p,p.contract,(r,records[1]),
                         (witness(p,0,r,"2024-02-28"),witnesses[1])).reason,"date_span_mismatch")
        self.assertEqual(assess_day_join(p,p.contract,records,witnesses*17).reason,
                         "invalid_date_witnesses")
        self.assertEqual(assess_day_join(p,p.contract,(records[0],records[0]),witnesses).reason,
                         "invalid_evidence_records")

    def test_resolver_binding_and_no_model_allowance(self):
        p=plan(); records,witnesses=fixture(p); seen=[]
        def provider(plan, evidence):
            seen.append((plan,evidence)); return witnesses
        resolver=DayJoinResolver(p,provider)
        allowance=CallAllowance("test",0,0,0,1000)
        result=asyncio.run(resolver(p.contract,records,allowance))
        self.assertEqual(len(result),1)
        foreign=replace(p.contract,query=replace(p.contract.query,request_id="foreign"))
        self.assertEqual(asyncio.run(resolver(foreign,records,allowance)),())
        with self.assertRaises(ValueError):
            asyncio.run(resolver(p.contract,records,replace(allowance,max_model_calls=1)))
        self.assertEqual(len(seen),1)

    def test_random_exact_days_match_independent_ordinal_arithmetic(self):
        rng=random.Random(42); p=plan("day_delta")
        for _ in range(300):
            a=rng.randint(1,date.max.toordinal()); b=rng.randint(1,date.max.toordinal())
            records,witnesses=fixture(p,date.fromordinal(a).isoformat(),date.fromordinal(b).isoformat())
            result=assess_day_join(p,p.contract,records,witnesses)
            self.assertEqual(result.status,"resolved")
            self.assertEqual(int(result.resolution.value.split()[0]),b-a)


if __name__ == "__main__":
    unittest.main()
