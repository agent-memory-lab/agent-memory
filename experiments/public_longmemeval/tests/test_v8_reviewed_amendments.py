from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from agent_memory import AgentMemory, MemoryScope
from agent_memory.retrieval.evidence import SourceEvidence, SourceSpan
from experiments.public_longmemeval.v8_reviewed_amendments import (
    Claim, Field, MissingReviewedField, Review, compile_premises, prepare_reviewed_research,
)


class Amendments(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.scope = MemoryScope("customer", session_id="one")
        self.at = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.room = Field("Atlas", "room")
        self.cost = Field("Atlas", "cost")
        self.question = "Atlas meeting"
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.m = await self.enterAsyncContext(AgentMemory.local(Path(tmp.name)/"a.db", scope=self.scope))
        texts = ["Atlas meeting room West.", "Atlas meeting room changed to East.",
                 "Atlas meeting cost is not final.", "Atlas meeting notes for project Vega."]
        self.rows = []
        for text, field in zip(texts, (self.room, self.room, self.cost, Field("Vega", "room")), strict=True):
            result = await self.m.remember(text)
            ref = SourceEvidence(result.event_id, sha256(text.encode()).hexdigest(), len(text),
                                 SourceSpan(0, len(text)))
            self.rows.append(Review(self.scope, ref, (Claim(field),)))
        self.bundle = await self.m.recall(self.question)
        self.assertEqual(len(self.bundle.relevant_memories), 4)

    def selected(self, *rows):
        return set(compile_premises(self.bundle, scope=self.scope, fields=(self.room,),
                                    at=self.at, reviews=rows)[0][0])

    def test_preserve_contradiction_drop_only_disjoint(self):
        a,b,c,d = self.rows
        self.assertEqual(self.selected(a,b,c,d), {a.source,b.source})
        self.assertEqual(self.selected(a,b,c,replace(d,claims=d.claims+b.claims)),
                         {a.source,b.source,d.source})

    def test_unknown_keeps_whole_pool(self):
        self.assertEqual(len(self.selected(*self.rows[:2])), 4)

    def test_transitive_predecessors_and_validity_boundary(self):
        a,b,c,d = self.rows
        expired = replace(a, claims=(Claim(self.room, end=self.at),))
        future = replace(d, claims=(Claim(self.room, start=self.at+timedelta(seconds=1)),))
        self.assertEqual(self.selected(expired,b,c,future), {b.source})
        self.assertEqual(self.selected(expired,replace(b,dependencies=(a.source,)),c,future),
                         {a.source,b.source})
        self.assertEqual(len(self.selected(replace(expired,dependencies=(c.source,)),
                                           replace(b,dependencies=(a.source,)),c,future)), 3)

    def test_stale_or_mixed_inventory_rejected(self):
        a,b,c,d = self.rows
        for wrong in (replace(a,scope=MemoryScope("different")),
                      replace(a,source=replace(a.source,revision="a"*64)),
                      replace(a,dependencies=(replace(c.source,revision="a"*64),))):
            self.assertRaises(ValueError,self.selected,wrong,b,c,d)
        self.assertRaises(ValueError,self.selected,a,a,b,c,d)
        self.assertRaises(ValueError,self.selected,c,d)
        self.assertRaises(ValueError, Claim,self.room,self.at,self.at)
        self.assertRaises(ValueError, Claim,self.room,self.at.replace(tzinfo=None))

    async def test_erased_correction_cannot_be_replayed(self):
        await self.m.forget(memory_ids=(self.rows[1].source.source_id,),erase=True)
        self.bundle = await self.m.recall(self.question)
        self.assertRaises(ValueError,self.selected,*self.rows)

    def test_reviewed_fragments_keep_both_versions_and_unknown_restores_whole(self):
        a,b,c,d = self.rows
        first = replace(a.source, span=SourceSpan(0, 5))
        last = replace(a.source, span=SourceSpan(19, a.source.source_chars))
        sliced = replace(a, fragments=(first, last))
        self.assertEqual(self.selected(sliced,b,c,d), {first,last,b.source})
        # Unknown dependencies require every full turn, even reviewed sources.
        self.assertEqual(self.selected(sliced,b,c), {r.source for r in self.rows})

    def test_reviewed_fragments_reject_wrong_identity_and_overlap(self):
        a,b,_,_ = self.rows
        first = replace(a.source, span=SourceSpan(0, 5))
        overlap = replace(a.source, span=SourceSpan(4, 8))
        for fragments in ((b.source,), (replace(first, revision="a"*64),),
                          (first, overlap), (first, first)):
            with self.assertRaises(ValueError):
                replace(a, fragments=fragments)

    def compare(self, rows, start, *, fields=None):
        return set(compile_premises(
            self.bundle, scope=self.scope, fields=fields or (self.room,),
            at=self.at, compare_from=start, reviews=tuple(rows),
        )[0][0])

    def test_compare_keeps_both_endpoints_and_counterevidence(self):
        a, b, c, d = self.rows
        early = self.at - timedelta(days=1)
        prior = replace(a, claims=(Claim(self.room, end=self.at),))
        current = replace(b, claims=(Claim(self.room, start=self.at),))
        opposition = replace(d, claims=(Claim(self.room, start=early),),
                             dependencies=(c.source,))
        self.assertEqual(self.compare((prior, current, c, d), early), {a.source, b.source})
        self.assertEqual(self.compare((prior, current, c, opposition), early),
                         {r.source for r in self.rows})
        # The second attribute has no evidence at the earlier endpoint.
        new_cost = replace(c, claims=(Claim(self.cost, start=self.at),))
        with self.assertRaisesRegex(ValueError, "missing reviewed"):
            self.compare((prior, current, new_cost, d), early, fields=(self.room, self.cost))

    def test_validated_gap_is_typed_but_invalid_inventory_is_not(self):
        a, b, c, d = self.rows
        early = self.at - timedelta(days=1)
        prior = replace(a, claims=(Claim(self.room, end=self.at),))
        current = replace(b, claims=(Claim(self.room, start=self.at),))
        new_cost = replace(c, claims=(Claim(self.cost, start=self.at),))
        with self.assertRaises(MissingReviewedField) as gap:
            self.compare((prior, current, new_cost, d), early, fields=(self.room, self.cost))
        self.assertEqual(gap.exception.gaps, ((self.cost, early),))
        self.assertIsInstance(gap.exception, ValueError)
        for invalid in (replace(prior, scope=MemoryScope("foreign")),
                        replace(prior, source=replace(prior.source, revision="0" * 64))):
            with self.assertRaises(ValueError) as error:
                self.compare((invalid, current, new_cost, d), early, fields=(self.room, self.cost))
            self.assertNotIsInstance(error.exception, MissingReviewedField)


    def test_research_bridge_keeps_independent_support_and_usage(self):
        from agent_memory.domain import MemoryQuery
        from agent_memory.retrieval.evidence_research import evidence_records
        from agent_memory.retrieval.evidence_research_contracts import (
            EvidenceGap, EvidenceRequirement, EvidenceUse, QueryContract, ReaderAssessment,
        )
        a, b, c, d = self.rows
        early = self.at - timedelta(days=1)
        reviews = (replace(a, claims=(Claim(self.room, end=self.at),)),
                   replace(b, claims=(Claim(self.room, start=self.at),)),
                   replace(c, claims=(Claim(self.cost, start=self.at),)), d)
        bindings = ((self.room, early, "old-room"), (self.room, self.at, "new-room"),
                    (self.cost, early, "old-cost"), (self.cost, self.at, "new-cost"))
        contract = QueryContract(MemoryQuery(self.scope, self.question), tuple(
            EvidenceRequirement(req_id, req_id, allowed_routes=("semantic", "native"))
            for _, _, req_id in bindings))
        keys = {r.source_id: r.key for r in evidence_records((self.bundle,))}
        assessed = ReaderAssessment(
            answer="incomplete", supports=tuple(
                EvidenceUse(req, (keys[row.source.source_id],))
                for req, row in (("old-room", a), ("new-room", b), ("new-cost", c))),
            model_calls=1, input_tokens=17, output_tokens=3)
        kwargs = dict(contract=contract, contract_fingerprint=contract.fingerprint,
                      bindings=bindings, fields=(self.room, self.cost), at=self.at,
                      compare_from=early, reviews=reviews, assessment=assessed)
        def prepare(**changes):
            return prepare_reviewed_research(self.bundle, **(kwargs | changes))
        premises, partial = prepare()
        self.assertIsNone(premises)
        self.assertEqual(partial, replace(assessed, answer="", gaps=(EvidenceGap("old-cost", "semantic"),)))
        for changes in (
            dict(contract_fingerprint="0" * 64),
            dict(bindings=bindings[:-1]),
            dict(bindings=bindings[:-1] + ((self.cost, self.at, "old-room"),)),
            dict(assessment=replace(assessed, supports=assessed.supports[:-1])),
            dict(assessment=replace(assessed, supports=assessed.supports + (
                EvidenceUse("old-cost", (keys[c.source.source_id],)),))),
            dict(assessment=replace(assessed, supports=(
                EvidenceUse("old-room", ("unknown-key",)),) + assessed.supports[1:])),
            dict(reviews=(replace(reviews[0], scope=MemoryScope("foreign")),) + reviews[1:]),
        ):
            with self.assertRaises(ValueError) as error:
                prepare(**changes)
            self.assertNotIsInstance(error.exception, MissingReviewedField)
        complete_reviews = reviews[:2] + (
            replace(c, claims=(Claim(self.cost, start=early),)), d)
        complete, partial = prepare(reviews=complete_reviews, assessment=None)
        self.assertIsNotNone(complete)
        self.assertIsNone(partial)
        # A complete review must validate the same host contract as a gap.
        for invalid in (bindings[:-1], bindings[:-1] + ((self.cost, self.at, "old-room"),),
                        bindings[:-1] + ((self.cost, self.at, "unmapped"),)):
            with self.assertRaisesRegex(ValueError, "endpoint binding"):
                prepare(reviews=complete_reviews, assessment=None, bindings=invalid)

    async def test_research_bridge_recompiles_with_new_authorized_source(self):
        from agent_memory.domain import MemoryQuery
        from agent_memory.retrieval.evidence_research import evidence_records
        from agent_memory.retrieval.evidence_research_contracts import (
            EvidenceGap, EvidenceRequirement, EvidenceUse, QueryContract, ReaderAssessment,
        )
        a, b, c, d = self.rows
        early = self.at - timedelta(days=1)
        reviews = (replace(a, claims=(Claim(self.room, end=self.at),)),
                   replace(b, claims=(Claim(self.room, start=self.at),)),
                   replace(c, claims=(Claim(self.cost, start=self.at),)), d)
        bindings = ((self.room, early, "old-room"), (self.room, self.at, "new-room"),
                    (self.cost, early, "old-cost"), (self.cost, self.at, "new-cost"))
        contract = QueryContract(MemoryQuery(self.scope, self.question), tuple(
            EvidenceRequirement(req_id, req_id, allowed_routes=("semantic", "native"))
            for _, _, req_id in bindings))
        keys = {r.source_id: r.key for r in evidence_records((self.bundle,))}
        assessed = ReaderAssessment(supports=tuple(
            EvidenceUse(req, (keys[row.source.source_id],))
            for req, row in (("old-room", a), ("new-room", b), ("new-cost", c))))
        kwargs = dict(contract=contract, contract_fingerprint=contract.fingerprint,
                      bindings=bindings, fields=(self.room, self.cost), at=self.at,
                      compare_from=early, required=(d.source,))
        premises, partial = prepare_reviewed_research(
            self.bundle, **kwargs, reviews=reviews, assessment=assessed)
        self.assertIsNone(premises)
        self.assertEqual(partial.gaps, (EvidenceGap("old-cost", "semantic"),))
        # A genuinely new source, not a changed review of the old text.
        text = "Atlas meeting cost was 20 before December 1."
        result = await self.m.remember(text)
        ref = SourceEvidence(result.event_id, sha256(text.encode()).hexdigest(), len(text),
                             SourceSpan(0, len(text)))
        current = await self.m.recall(self.question)
        review = Review(self.scope, ref, (Claim(self.cost, start=early, end=self.at),))
        complete, partial = prepare_reviewed_research(
            current, **kwargs, reviews=(*reviews, review))
        self.assertIsNone(partial)
        self.assertEqual(set(complete[0][0]), {a.source, b.source, c.source, d.source, ref})

        # Use the actual backend's one-snapshot revalidation of both waves;
        # the overlapping sources must be deduplicated without minting a bundle.
        from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
        backend = SQLiteResearchBackend.from_memory(self.m)
        checked = await backend.finalize(contract, (self.bundle, current), (), None)
        combined, partial = prepare_reviewed_research(
            checked, **kwargs, reviews=(*reviews, review))
        self.assertIsNone(partial)
        self.assertEqual(set(combined[0][0]), {a.source, b.source, c.source, d.source, ref})
        self.assertEqual(len(combined[0][0]), 5)
        # Repeated source IDs with different occurrence coordinates must fail.
        old = checked.bundles[0]
        changed = replace(old.relevant_memories[0],
                          occurred_at=old.relevant_memories[0].occurred_at + timedelta(days=1))
        inconsistent = replace(old, relevant_memories=(changed,) + old.relevant_memories[1:])
        with self.assertRaisesRegex(ValueError, "conflicting repeated"):
            prepare_reviewed_research(
                replace(checked, bundles=(inconsistent, checked.bundles[1])),
                **kwargs, reviews=(*reviews, review))
        # The old inventory cannot be used with the new source's review.
        with self.assertRaisesRegex(ValueError, "missing, changed or duplicate"):
            prepare_reviewed_research(self.bundle, **kwargs, reviews=(*reviews, review))

    def test_compare_rejects_undated_only_missing_and_reversed_times(self):
        early = self.at - timedelta(hours=1)
        with self.assertRaisesRegex(ValueError, "missing reviewed"):
            self.compare(self.rows, early)
        rows = list(self.rows)
        rows[0] = replace(rows[0], claims=(Claim(self.room, end=self.at),))
        with self.assertRaisesRegex(ValueError, "missing reviewed"):
            self.compare(rows, early)
        for bad in (self.at, self.at + timedelta(days=1), early.replace(tzinfo=None)):
            with self.assertRaises(ValueError):
                self.compare(rows, bad)

    def test_compare_daylight_saving_fold_uses_actual_instants(self):
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            zone = ZoneInfo("America/New_York")
        except ZoneInfoNotFoundError:
            self.skipTest("system time zone data unavailable")
        early = datetime(2026, 11, 1, 1, 45, tzinfo=zone, fold=0)
        self.at = datetime(2026, 11, 1, 1, 15, tzinfo=zone, fold=1)
        a, b, c, d = self.rows
        prior = replace(a, claims=(Claim(self.room, start=early, end=self.at),))
        current = replace(b, claims=(Claim(self.room, start=self.at),))
        self.assertEqual(self.compare((prior, current, c, d), early), {a.source, b.source})
        self.assertEqual(self.selected(prior, current, c, d), {b.source})

    def test_field_fragments_keep_same_field_history_and_shared_qualification(self):
        a, b, c, d = self.rows
        one, two, three = (replace(a.source, span=SourceSpan(i, i+4)) for i in (0, 5, 10))
        old = Claim(self.room, end=self.at, fragments=(one,))
        current = Claim(self.room, start=self.at, fragments=(two,))
        price = Claim(self.cost, fragments=(two, three))
        reviewed = replace(a, claims=(old, current, price), fragments=(one, two, three))
        # The historical correction and shared qualifier stay. The unrelated
        # cost fragment can be omitted only with a complete review.
        self.assertEqual(self.selected(reviewed,b,c,d), {one,two,b.source})
        self.assertEqual(self.selected(reviewed,replace(b,dependencies=(a.source,)),c,d),
                         {one,two,three,b.source})
        self.assertEqual(self.selected(reviewed,b,c), {r.source for r in self.rows})
        self.assertEqual(self.compare((reviewed,b,c,d), self.at - timedelta(days=1),
                                      fields=(self.room,)), {one,two,b.source})

    def test_field_fragments_require_exact_review_inventory(self):
        a, b, _, _ = self.rows
        first, last = (replace(a.source, span=SourceSpan(i, i+4)) for i in (0, 5))
        good = Claim(self.room, fragments=(first,))
        for claims in ((good,), (good, Claim(self.cost)),
                       (good, Claim(self.cost, fragments=(last, b.source)))):
            with self.assertRaises(ValueError):
                replace(a, claims=claims, fragments=(first, last))
        with self.assertRaises(ValueError):
            Claim(self.room, fragments=(first, first))
        with self.assertRaises(ValueError):
            replace(a, claims=(good,))

    def test_pinned_counterclaim_cannot_be_filtered_and_brings_predecessor(self):
        a, b, c, d = self.rows
        c = replace(c, dependencies=(d.source,))

        def select(required):
            return compile_premises(
                self.bundle, scope=self.scope, fields=(self.room,), at=self.at,
                reviews=(a, b, c, d), required=required,
            )[0][0]

        self.assertEqual(set(select((c.source,))), {a.source, b.source, c.source, d.source})
        for bad in ([c.source], (c.source, c.source), (replace(c.source, revision="0"*64),),
                    (replace(c.source, source_chars=c.source.source_chars+1),)):
            with self.assertRaisesRegex(ValueError, "required"):
                select(bad)

    def test_locked_slice_preserves_sibling_qualifier_and_omits_unrelated_field(self):
        a, b, c, d = self.rows
        first, condition, unrelated = (
            replace(c.source, span=SourceSpan(left, right))
            for left, right in ((0, 5), (6, 10), (11, 16))
        )
        review = replace(
            c, claims=(Claim(self.cost, fragments=(first, condition)),
                       Claim(Field("Vega", "other"), fragments=(unrelated,))),
            fragments=(first, condition, unrelated),
        )

        def select(lock):
            return set(compile_premises(
                self.bundle, scope=self.scope, fields=(self.room,), at=self.at,
                reviews=(a, b, review, d), required=(lock,),
            )[0][0])

        self.assertEqual(select(first), {a.source, b.source, first, condition})
        # A lock spanning an unreviewed gap cannot be approximated with excerpts.
        gap = replace(c.source, span=SourceSpan(3, 8))
        self.assertEqual(select(gap), {a.source, b.source, c.source})
        self.assertEqual(select(c.source), {a.source, b.source, c.source})
