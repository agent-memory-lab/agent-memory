"""Native SQLite, typed model transport fixtures. These are not benchmark scores."""
import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_memory import AgentMemory
from agent_memory.domain import MemoryQuery, MemoryScope
from agent_memory.retrieval.evidence_research import QueryContract, ResearchLimits
from agent_memory.retrieval.evidence_research_reader import ResearchModelReply
from agent_memory.retrieval.reviewed_qa import answer_reviewed_question, decompose_question
from agent_memory.retrieval.temporal_join import (
    DateWitness, DayJoinResolver, EventDateOperand, ReviewedLocalDay, compile_day_join,
)


def proposal(answer, uses, gaps=()):
    return {
        "answer": answer,
        "supports": [{"requirement_id": rid, "evidence_keys": keys} for rid, keys in uses.items()],
        "gaps": [{"requirement_id": rid, "route": "native"} for rid in gaps],
    }


def verify(packet):
    uses = {row["requirement_id"]: row["evidence_keys"] for row in packet["proposal"]["supports"]}
    return {"dispositions": [
        {"requirement_id": rid, "state": "supported" if rid in uses else "missing",
         "evidence_keys": uses.get(rid, [])}
        for rid in (req["id"] for req in packet["contract"]["requirements"])
    ]}


class PlannerWireSchema(unittest.TestCase):
    def test_exact_spans_preserve_host_contract_and_empty_plan(self):
        from experiments.public_longmemeval.v8_native_smoke import planner_wire_schema
        from agent_memory.retrieval.evidence_research_reader import BoundedJsonQuestionPlanner
        for question in ("How much did the fee increase?", "更正后费用是多少？", "A-B trip, actual vs planned?"):
            schema = planner_wire_schema(question)
            self.assertEqual((schema["minItems"], schema["maxItems"]), (0, 4))
            roles = schema["items"]["properties"]["role"]["enum"]
            spans = schema["items"]["properties"]["quote"]["enum"]
            self.assertEqual(len(roles), 8)
            self.assertEqual(len(spans), len(set(spans)))
            self.assertTrue(all(0 < len(span) <= 128 and span in question for span in spans))
            self.assertNotIn("invented answer 999", spans)
            self.assertEqual(BoundedJsonQuestionPlanner.requirements(question, "[]"), ())
            for span in spans:
                requirements = BoundedJsonQuestionPlanner.requirements(
                    question, json.dumps([{"role": "current", "quote": span}]))
                self.assertEqual(requirements[0].search_text, span)
        self.assertIn("fee", planner_wire_schema("How much did the fee increase?")["items"]["properties"]["quote"]["enum"])
        with self.assertRaises(ValueError):
            planner_wire_schema("word " * 33)


class IsolatedSmokeAccounting(unittest.TestCase):
    def test_review_failure_cannot_erase_completed_control_or_count_as_refusal(self):
        from collections import Counter
        from experiments.public_longmemeval.v8_native_smoke import apply_isolated_exit
        row = Counter(direct_completed=1, direct_strict_correct=1,
                      reviewed_strict_correct=1, direct_logical_input=100)
        result = apply_isolated_exit(row, 1)
        self.assertEqual(result["direct_strict_correct"], 1)
        self.assertEqual(result["direct_logical_input"], 100)
        self.assertEqual(result["reviewed_strict_correct"], 0)
        self.assertEqual(result["execution_error"], 1)
        self.assertEqual(result["usage_incomplete"], 1)
        unknown = apply_isolated_exit(Counter(direct_strict_correct=1), 139)
        self.assertEqual(unknown["direct_strict_correct"], 0)
        self.assertEqual(unknown["usage_incomplete"], 1)


class Decomposition(unittest.TestCase):
    def test_explicit_questions_only(self):
        for text in (
            "我原来将订单发往哪里，更正后最终发往哪里，何时生效？",
            "Where did I first ship the order, where was it redirected, and when did it change?",
        ):
            query = MemoryQuery(MemoryScope("test"), text)
            self.assertEqual(len(QueryContract.for_question(query).requirements), 1)
            contract = decompose_question(query)
            self.assertEqual(contract.query, query)
            self.assertEqual(len(contract.requirements), 3)
            self.assertTrue(all(r.search_text in text for r in contract.requirements))
        for text in ('Who wrote “Where and when?” (what, who)?', "Who ordered tea and coffee?"):
            query = MemoryQuery(MemoryScope("test"), text)
            self.assertEqual(decompose_question(query), QueryContract.for_question(query))
        with self.assertRaises(ValueError):
            decompose_question(MemoryQuery(MemoryScope("test"), "Who? " * 17))


class ReviewedQA(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "memory.db"
        self.memory = await self.enterAsyncContext(AgentMemory.local(path))
        self.receipts = []

    async def ask(self, query, read, check=verify, **kwargs):
        def transport(fn):
            async def call(prompt, allowance):
                packet = json.loads(prompt.split("INPUT_JSON=", 1)[1])
                output = fn(packet)
                body = output if isinstance(output, str) else json.dumps(output)
                return ResearchModelReply(body, 120, 30, "stop")
            return call
        if "plan" in kwargs:
            kwargs["planner_transport"] = transport(kwargs.pop("plan"))
        return await answer_reviewed_question(
            self.memory, query, reader_transport=transport(read),
            verifier_transport=transport(check), count_prompt_tokens=lambda prompt: 120,
            receipt_observer=lambda *args: self.receipts.append(args), **kwargs,
        )

    async def test_implicit_needs_are_extractive_and_share_the_delivery_budget(self):
        await self.memory.remember("Atlas original booking sent to Oslo.")
        await self.memory.remember("Atlas corrected booking sent to Lima.")
        query = MemoryQuery(self.memory.scope, "How did the original booking change under "
                            "the Atlas corrected booking?", limit=1)
        plans, widths = [], []

        def plan(packet):
            plans.append(packet)
            return [{"role": "original", "quote": "original booking"},
                    {"role": "current", "quote": "corrected booking"}]

        def read(packet):
            ids = [r["id"] for r in packet["contract"]["requirements"]]
            widths.append((ids, len(packet["evidence"])))
            uses = {}
            for row in packet["evidence"]:
                rid = ids[1] if "Oslo" in row["text"] else ids[2]
                uses[rid] = [row["key"]]
            if len(uses) == 2:
                uses["fact"] = [r["key"] for r in packet["evidence"]]
            return proposal("Oslo to Lima" if "fact" in uses else "", uses)

        result = await self.ask(query, read, plan=plan, limits=ResearchLimits(max_model_calls=5))
        self.assertEqual(plans, [{"question": query.text}])
        self.assertEqual([count for _, count in widths], [1, 2], result)
        self.assertEqual(widths[0][0], ["fact", "need-1-original", "need-2-current"])
        self.assertEqual(result.answer, "Oslo to Lima")
        self.assertEqual((result.model_calls, result.known_input_tokens), (5, 600))
        self.assertEqual(len(self.receipts), 5)

    async def test_bad_plan_cannot_change_scope_invent_values_or_skip_metering(self):
        query = MemoryQuery(self.memory.scope, "What did the Atlas booking cost?")
        for category, rows in (
            ("nonextractive", [{"role": "current", "quote": "PRIVATE_CONTENT"}]),
            ("schema", [{"role": "entity", "quote": "Atlas", "scope": "other"}]),
            ("duplicate", [{"role": "current", "quote": "booking"}] * 2),
            ("role", [{"role": "authorized", "quote": "Atlas"}]),
            ("anchor", [{"role": "current", "quote": " "}]),
            ("json", "invalid PRIVATE_CONTENT"),
            ("schema", {"quote": "PRIVATE_CONTENT"}),
        ):
            with self.subTest(category=category):
                self.receipts.clear()
                result = await self.ask(query, None, plan=lambda packet: rows)
                self.assertEqual(result.reason, "invalid_question_plan")
                self.assertEqual(result.model_calls, 1)
                self.assertEqual(result.known_input_tokens, 120)
                self.assertEqual(len(self.receipts), 1)
                self.assertIsNone(result.answer)
                self.assertFalse(any(e.stage.startswith("retrieve") for e in result.events))
                self.assertEqual([e.outcome for e in result.events
                                  if e.stage == "question_plan_rejection"], [category])
                self.assertNotIn("PRIVATE_CONTENT", repr(result))
        self.receipts.clear()
        result = await self.ask(query, None, plan=lambda packet: [],
                                limits=ResearchLimits(max_model_calls=2))
        self.assertEqual(result.reason, "model_call_budget_exhausted")
        self.assertEqual(self.receipts, [])

    async def test_punctuation_prefix_and_shared_question_preserve_missing_parts(self):
        await self.memory.observe("原始订单发往成都。")
        q = "我原来将订单发往哪里，更正后最终发往哪里，何时生效？"
        for text in ("请帮我查一下，" + q, q.replace("，", "、"), q.replace("，", "。"),
                     "订单原来发到哪，后来改到哪，哪天生效？",
                     "订单原地址、新地址和生效时间分别是什么？"):
            with self.subTest(text=text):
                query = MemoryQuery(self.memory.scope, text)
                self.assertEqual(len(decompose_question(query).requirements), 3)
                result = await self.ask(query, lambda p: proposal(
                    "原来发往成都", {"part-1": [p["evidence"][0]["key"]]},
                ))
                self.assertIsNone(result.answer)
                self.assertEqual(result.missing_requirements, ("part-2", "part-3"))

    async def test_duration_and_mixed_requests_do_not_downgrade_to_prose(self):
        for text in ("How long between Atlas packing and Atlas delivery?",
                     "从 Atlas packing 到 Atlas delivery 相隔多久？",
                     "How many calendar days from Atlas packing to Atlas delivery?"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "host_day_join_required"):
                await self.ask(MemoryQuery(self.memory.scope, text), None)
        query = MemoryQuery(self.memory.scope,
                            "Who packed Atlas, and how many days between packing and delivery?")
        plan = compile_day_join(query, EventDateOperand("atlas", "pack", "Atlas packing"),
                                EventDateOperand("atlas", "deliver", "Atlas delivery"))
        with self.assertRaisesRegex(ValueError, "mixed_day_join_requires_explicit_contract"):
            await self.ask(query, None, day_join=DayJoinResolver(plan, lambda p, r: ()))
        self.assertEqual(self.receipts, [])

    async def test_missing_clause_drives_a_real_second_native_search(self):
        await self.memory.remember("Atlas owner is Mira.")
        await self.memory.remember("Beacon location is Chengdu.")
        query = MemoryQuery(self.memory.scope, "Who is the Atlas owner and where is Beacon?", limit=1)
        waves = []

        def read(packet):
            rows = packet["evidence"]
            waves.append(len(rows))
            uses = {}
            for row in rows:
                rid = "part-1" if "Mira" in row["text"] else "part-2"
                uses[rid] = [row["key"]]
            return proposal("Mira, Chengdu" if len(uses) == 2 else "", uses)

        result = await self.ask(query, read)
        self.assertEqual(waves, [1, 2], result)
        self.assertEqual(result.answer, "Mira, Chengdu")
        self.assertEqual(result.model_calls, 4)
        self.assertEqual(len(set(r[0] for r in self.receipts)), 4)
        self.assertEqual(result.known_input_tokens, 480)
        self.assertFalse(result.entailment_verified)

    async def test_refuted_or_extra_uncited_evidence_cannot_pass(self):
        await self.memory.remember("Atlas booking was cancelled.")
        await self.memory.remember("Atlas booking was proposed.")
        query = MemoryQuery(self.memory.scope, "What is the Atlas booking status?")

        def read(packet):
            return proposal("Confirmed", {"fact": [packet["evidence"][0]["key"]]})

        for state in ("refuted", "supported"):
            def check(packet):
                return {"dispositions": [{
                    "requirement_id": "fact", "state": state,
                    "evidence_keys": [r["key"] for r in packet["evidence"]],
                }]}
            result = await self.ask(query, read, check, limits=ResearchLimits(max_rounds=1))
            self.assertIsNone(result.answer)
            self.assertEqual(result.missing_requirements, ("fact",))
            outcome = "refuted" if state == "refuted" else "unconfirmed"
            self.assertIn("fact:" + outcome, [e.outcome for e in result.events])
            self.assertEqual([e.outcome for e in result.events
                              if e.stage == "premise_review_disagreement"],
                             [] if state == "refuted" else ["citation_set_mismatch"])

    async def test_unlisted_missing_premises_and_budget(self):
        await self.memory.remember("Atlas shipment notice.")
        query = MemoryQuery(self.memory.scope, "Who shipped Atlas, where did it go, when was it sent?")
        read = lambda p: proposal("", {}, ["part-3"])
        for limits, expected in (
            (ResearchLimits(max_model_calls=3), "model_call_budget_exhausted"),
            (ResearchLimits(max_calls=10), "call_budget_exhausted"),
            (ResearchLimits(), "no_new_evidence"),
        ):
            result = await self.ask(query, read, limits=limits)
            self.assertEqual(result.reason, expected, result)
            self.assertEqual(result.missing_requirements, ("part-1", "part-2", "part-3"))
            self.assertEqual(sum(e.stage == "retrieve_native" and e.outcome == "completed"
                                 for e in result.events), 4 if expected == "no_new_evidence" else 1)

    async def test_parse_error_keeps_receipt_and_withholds_answer(self):
        await self.memory.remember("Atlas owner is Mira.")
        query = MemoryQuery(self.memory.scope, "Who owns Atlas?")
        result = await self.ask(query, lambda p: proposal("", {}), lambda p: "malformed")
        self.assertEqual(len(self.receipts), 2)
        self.assertEqual(result.unknown_model_usage_calls, 1)
        self.assertIsNone(result.answer)

    async def test_day_join_recomputed_after_review(self):
        await self.memory.remember("Atlas packing yesterday.")
        await self.memory.remember("Atlas delivery 2024-03-02.")
        query = MemoryQuery(self.memory.scope, "How many days between Atlas packing and delivery?")
        with self.assertRaisesRegex(ValueError, "host_day_join_required"):
            await self.ask(query, None)
        plan = compile_day_join(query, EventDateOperand("atlas", "pack", "Atlas packing"),
                                EventDateOperand("atlas", "deliver", "Atlas delivery"))
        left, right = (rid for rid, _ in plan.operands)

        def witnesses(plan, records):
            a = next(r for r in records if "packing" in r.text)
            b = next(r for r in records if "delivery" in r.text)
            return (
                DateWitness.bind_relative(
                    plan, left, a, offset=a.text.index("yesterday"), phrase="yesterday",
                    anchor=ReviewedLocalDay(a.key, "2024-03-01", "reviewed-session:17"),
                ),
                DateWitness.bind(plan, right, b, offset=b.text.index("2024"), day="2024-03-02"),
            )

        def read(packet):
            rows = packet["evidence"]
            a = next(r["key"] for r in rows if "packing" in r["text"])
            b = next(r["key"] for r in rows if "delivery" in r["text"])
            return proposal("999 days", {left: [a], right: [b], plan.relation_id: [a, b]})

        resolver = DayJoinResolver(plan, witnesses)
        with self.assertRaisesRegex(ValueError, "mismatch"):
            await self.ask(replace(query, limit=1), read, day_join=resolver)
        self.assertEqual(self.receipts, [])
        result = await self.ask(query, read, day_join=resolver)
        self.assertEqual(result.status, "answered", result)
        self.assertIn("2 calendar days (2024-02-29 to 2024-03-02)", result.answer)
        self.assertNotIn("999 days", result.answer)

    async def test_alias_round_trip_still_binds_the_complete_record(self):
        await self.memory.remember("Atlas parcel was returned.")
        query = MemoryQuery(self.memory.scope, "What happened to the Atlas parcel?")
        seen = []

        def read(packet):
            key = packet["evidence"][0]["key"]
            seen.append(key)
            return proposal("returned", {"fact": [key]})

        def check(packet):
            seen.extend(packet["proposal"]["supports"][0]["evidence_keys"])
            seen.append(packet["evidence"][0]["key"])
            return verify(packet)

        result = await self.ask(query, read, check, compact_references=True)
        self.assertEqual(seen, ["e1", "e1", "e1"])
        self.assertEqual(result.answer, "returned")
        key = result.evidence[0].key
        self.assertEqual(len(key), 64)
        reviewed = [e for e in result.events if e.stage == "premise_review_state"]
        self.assertEqual(reviewed[0].evidence_keys, (key,))
        original = await self.ask(query, read, check)
        self.assertEqual(original.evidence, result.evidence)
        self.assertEqual(seen[-3:], [key, key, key])

    async def test_unseen_or_persistent_keys_cannot_replace_local_aliases(self):
        await self.memory.remember("Atlas parcel was returned.")
        query = MemoryQuery(self.memory.scope, "What happened to the Atlas parcel?")
        for bad in ("e0", "e2", "e01", "0" * 64, 1):
            with self.subTest(bad=bad):
                def read(packet):
                    return proposal("unconfirmed", {"fact": [bad]})

                result = await self.ask(query, read, compact_references=True)
                self.assertEqual(result.reason, "callback_failed")
                self.assertIsNone(result.answer)
                self.assertFalse(any(e.stage == "premise_review" for e in result.events))

        def unbound(packet):
            row = verify(packet)
            row["dispositions"][0]["evidence_keys"] = ["e2"]
            return row

        result = await self.ask(query, lambda p: proposal("returned", {"fact": ["e1"]}),
                                unbound, compact_references=True)
        self.assertEqual(result.reason, "callback_failed")
        self.assertIsNone(result.answer)

    async def test_review_failures_are_classified_without_text_or_retries(self):
        await self.memory.remember("Atlas parcel was returned.")
        query = MemoryQuery(self.memory.scope, "What happened to the Atlas parcel?")

        def row(rid="fact", state="supported", keys=("e1",)):
            return {"requirement_id": rid, "state": state, "evidence_keys": list(keys)}

        def adapter_error(packet):
            raise ValueError("PRIVATE_CONTENT")

        for category, body in (
            ("json", "PRIVATE_CONTENT"),
            ("schema", {"unexpected": "PRIVATE_CONTENT"}),
            ("requirement", {"dispositions": [row("PRIVATE_CONTENT")]}),
            ("requirement", {"dispositions": [row(), row()]}),
            ("citation", {"dispositions": [row(keys=("PRIVATE_CONTENT",))]}),
            ("state_or_witness", {"dispositions": [row(state="unknown")]}),
            ("adapter", adapter_error),
        ):
            with self.subTest(category=category):
                self.receipts.clear()
                result = await self.ask(
                    query, lambda p: proposal("returned", {"fact": ["e1"]}),
                    body if callable(body) else lambda p: body, compact_references=True,
                )
                self.assertIsNone(result.answer)
                self.assertEqual(result.reason, "callback_failed")
                self.assertEqual(result.model_call_reservations, 2)
                self.assertEqual(result.unknown_model_usage_calls, 1)
                rejected = [e for e in result.events if e.stage == "review_rejection"]
                self.assertEqual([e.outcome for e in rejected], [category])
                failed = [e for e in result.events
                          if e.stage == "premise_review" and e.outcome == "failed"]
                self.assertEqual([e.call_id for e in failed], [rejected[0].call_id])
                if category == "adapter":
                    self.assertEqual(len(self.receipts), 1)  # no provider reply
                else:
                    self.assertEqual(len(self.receipts), 2)
                    self.assertEqual(rejected[0].call_id, self.receipts[1][0])
                self.assertNotIn("PRIVATE_CONTENT", repr(result))
