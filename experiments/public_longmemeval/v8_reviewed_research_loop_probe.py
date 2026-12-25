"""Cross-PR native integration: real guarded SQLite waves, deterministic fixture only."""
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence import SourceEvidence, SourceSpan
from agent_memory.retrieval.evidence_research import (
    EvidenceGap, EvidenceRequirement, EvidenceResearchLoop, EvidenceUse,
    FinalizedEvidence, QueryContract, ReaderAssessment, ResearchLimits,
    evidence_records,
)
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from experiments.public_longmemeval.v8_reviewed_amendments import (
    Claim, Field, Review, prepare_reviewed_research,
)


class ReviewedResearchLoop(IsolatedAsyncioTestCase):
    async def run_two_waves(self, erase):
        scope = MemoryScope("v8-reviewed-wave", session_id="one")
        at = datetime(2026, 12, 1, tzinfo=timezone.utc)
        fields = Field("deployment", "briefing"), Field("violet", "owner")
        texts = "Deployment briefing references violet.", "Violet specialist is Mei."
        with TemporaryDirectory() as tmp:
            async with AgentMemory.local(Path(tmp) / "native.db", scope=scope) as memory:
                rows = {}
                refs = []
                for field, text in zip(fields, texts, strict=True):
                    stored = await memory.remember(text)
                    source = SourceEvidence(
                        stored.event_id, sha256(text.encode()).hexdigest(),
                        len(text), SourceSpan(0, len(text)),
                    )
                    refs.append(source)
                    rows[stored.event_id] = (field, Review(scope, source, (Claim(field),)))
                contract = QueryContract(
                    MemoryQuery(scope, "deployment", limit=4, token_budget=256,
                                include_current_state=False),
                    (EvidenceRequirement("briefing", "deployment briefing"),
                     EvidenceRequirement("owner", "violet specialist")),
                    limits=ResearchLimits(max_evidence_items=4),
                )
                bindings = tuple((f, at, req.id)
                                 for f, req in zip(fields, contract.requirements, strict=True))
                ids = {f: req for f, _, req in bindings}
                backend = SQLiteResearchBackend.from_memory(memory)
                waves = []
                searches = []
                native_search = backend.search

                async def observe_search(c, requirement, route, allowance):
                    searches.append(c.fingerprint)
                    return await native_search(c, requirement, route, allowance)

                backend.search = observe_search

                async def host(c, records, allowance, *, finalized_evidence):
                    self.assertIs(type(finalized_evidence), FinalizedEvidence)
                    self.assertEqual(c.fingerprint, contract.fingerprint)
                    self.assertEqual(evidence_records(finalized_evidence.bundles), records)
                    self.assertEqual(finalized_evidence.valid_receipts, ())
                    self.assertTrue(all(record.source_id in rows for record in records))
                    reviews = tuple(rows[record.source_id][1] for record in records)
                    supports = tuple(EvidenceUse(ids[rows[record.source_id][0]], (record.key,))
                                     for record in records)
                    premises, partial = prepare_reviewed_research(
                        finalized_evidence, contract=c,
                        contract_fingerprint=contract.fingerprint,
                        bindings=bindings, fields=fields, at=at, reviews=reviews,
                        required=(refs[0],),
                        assessment=ReaderAssessment(supports=supports),
                    )
                    waves.append((premises, partial))
                    if partial is not None:
                        self.assertEqual(partial.gaps, (EvidenceGap("owner"),))
                        self.assertEqual(partial.supports, supports)
                        self.assertEqual(partial.answer, "")
                        return partial
                    self.assertEqual(set(premises[0][0]), set(refs))
                    if erase:
                        await memory.forget(memory_ids=(refs[1].source_id,), erase=True)
                    # Fixture response, NOT a model-generated semantic QA result.
                    return ReaderAssessment("Mei.", supports)

                result = await EvidenceResearchLoop(
                    backend, host, reserve_research_budget=True,
                    reader_model_calls=0, reader_accepts_finalized_evidence=True,
                ).answer(contract)
                self.assertEqual(len(searches), 2)
                self.assertEqual(len(waves), 2)
                self.assertIsNone(waves[0][0])
                self.assertIsNone(waves[1][1])
                self.assertEqual(result.model_calls, 0)
                if erase:
                    self.assertEqual(result.status, "partial")
                    self.assertEqual(result.reason, "evidence_changed_before_delivery")
                    self.assertIsNone(result.answer)
                    self.assertEqual(result.evidence, ())
                else:
                    self.assertEqual(result.status, "answered")
                    self.assertEqual(result.answer, "Mei.")
                    self.assertFalse(result.entailment_verified)

    async def test_real_two_wave_reviewed_bridge(self):
        await self.run_two_waves(False)

    async def test_real_two_wave_revocation_rejects_delivery(self):
        await self.run_two_waves(True)


class GuardedQwenResearch(IsolatedAsyncioTestCase):
    """Run only on the pinned combination, with an explicit local tokenizer."""

    @classmethod
    def setUpClass(cls):
        import os
        from unittest import SkipTest
        path = os.environ.get("V8_QWEN_TOKENIZER")
        if not path:
            raise SkipTest("set V8_QWEN_TOKENIZER for the pinned Qwen integration")
        from tokenizers import Tokenizer
        raw = Path(path).read_bytes()
        if sha256(raw).hexdigest() != "5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42":
            raise ValueError("unexpected Qwen tokenizer")
        cls.tokenizer = Tokenizer.from_str(raw.decode("utf-8"))

    def count(self, text):
        return len(self.tokenizer.encode(text, add_special_tokens=False).ids)

    async def run_case(self, case):
        scope = MemoryScope("v8-reviewed-guarded", session_id="one")
        with TemporaryDirectory() as tmp:
            async with AgentMemory.local(Path(tmp) / "native.db", scope=scope) as memory:
                await self.check_guarded(memory, SQLiteResearchBackend.from_memory(memory), case)

    async def check_guarded(self, memory, backend, case):
        import json
        from dataclasses import replace
        from datetime import timedelta

        from agent_memory.domain import MemoryEvent
        from agent_memory.retrieval.minimum_evidence import minimum_finalized_evidence
        from .v8_reviewed_amendments import assess_reviewed_research
        from .v8_source_bound_reader import QwenChatSourceBoundGroupedReader, SourceMeta

        scope = memory.scope
        start = datetime(2024, 12, 1, tzinfo=timezone.utc)
        at = start + timedelta(days=2)
        fields = Field("deployment", "briefing"), Field("violet", "owner")
        # Keep the observed timestamps and the two complete input lengths
        # reproducible. The irrelevant middle is larger than either margin.
        briefing = "Deployment briefing references violet." + " A" * (49 + (case == "257"))
        exception = "No weekend deployment."
        first = briefing + " x" * 100 + " " + exception
        second = "Violet specialist is Mei."
        refs = []
        for day, text in enumerate((first, second)):
            stored = await memory.provider.ingest_event(
                MemoryEvent(scope, "message", text, occurred_at=start + timedelta(days=day))
            )
            refs.append(SourceEvidence.from_quote(stored.event_id, text))
        main, lock = (SourceEvidence.from_quote(refs[0].source_id, first, part)
                      for part in (briefing, exception))
        reviews = (
            Review(scope, refs[0], (
                Claim(fields[0], fragments=(main,)),
                Claim(Field("deployment", "exception"), fragments=(lock,)),
            ), fragments=(main, lock)),
            Review(scope, refs[1], (Claim(fields[1]),)),
        )
        contract = QueryContract(
            MemoryQuery(scope, "deployment", limit=4, token_budget=256, include_current_state=False),
            (EvidenceRequirement("briefing", "deployment briefing"),
             EvidenceRequirement("owner", "violet specialist")),
            limits=ResearchLimits(max_rounds=2, max_evidence_items=4, max_model_calls=0),
        )
        bindings = tuple((f, at, req.id)
                         for f, req in zip(fields, contract.requirements, strict=True))
        waves, proposals, measurements, rejected = [], [], [], []

        async def unused(*args):
            raise AssertionError("model transport forbidden")

        def measure(text):
            tokens = self.count(text)
            if text.startswith("<|im_start|>system"):
                measurements.append(tokens)
            return tokens

        def propose(prompt):
            proposals.append(prompt)
            return {"missing": "1,3: Mei.", "duplicate": "1,1,3: Mei."}.get(
                case, "1,2,3: Mei. No weekend deployment.")

        async def host(c, records, allowance, *, finalized_evidence):
            waves.append(finalized_evidence)
            n = len(waves)
            self.assertEqual(len(finalized_evidence.bundles), n)
            self.assertEqual([r.source_id for r in records], [r.source_id for r in refs[:n]])
            self.assertEqual(allowance.max_model_calls, 0)
            reader = QwenChatSourceBoundGroupedReader(
                unused, count_output=self.count, question_time=at.isoformat(),
                metadata=tuple(SourceMeta(ref, "user", observed_at=r.occurred_at)
                               for ref, r in zip(refs[:n], records, strict=True)),
            )
            supports = tuple(EvidenceUse(req.id, (r.key,))
                             for req, r in zip(c.requirements[:n], records, strict=True))
            required = (lock,)
            if n == 2:
                if case == "stale":
                    required = (replace(lock, revision="0" * 64),)
                elif case == "absent":
                    required = (replace(lock, source_id="absent"),)
                elif case == "dropped":
                    supports = supports[1:]
                elif case == "prior":
                    finalized_evidence = waves[0]
                elif case == "256":
                    # Same guard and full envelope; whole turns do not fit.
                    whole = minimum_finalized_evidence(
                        finalized_evidence, c.query.text, ((tuple(refs),),),
                        count_input=lambda body: self.count(reader.render(body)),
                        input_budget=256, item_limit=c.limits.max_evidence_items,
                    )
                    self.assertEqual(whole.status, "over_budget")
            try:
                proposal = assess_reviewed_research(
                    finalized_evidence, records, contract=c,
                    contract_fingerprint=contract.fingerprint, bindings=bindings,
                    fields=fields, at=at, reviews=reviews[:n], required=required,
                    supports=supports, reader=reader, count_tokens=measure, propose=propose,
                )
            except ValueError as error:
                if n != 2 or case not in failures:
                    raise
                self.assertIn(failures[case], str(error))
                rejected.append(case)
                return ReaderAssessment()
            if n == 1:
                self.assertEqual(proposal, ReaderAssessment(supports=supports,
                                                           gaps=(EvidenceGap("owner"),)))
                self.assertEqual((measurements, proposals), ([], []))
                if case == "between":
                    await memory.forget(memory_ids=(refs[0].source_id,), erase=True)
            elif case == "erase":
                await memory.forget(memory_ids=(refs[0].source_id,), erase=True)
            return proposal

        failures = {"stale": "required interval", "absent": "required interval",
                    "dropped": "selected sources", "prior": "current guarded research records"}
        result = await EvidenceResearchLoop(
            backend, host, reserve_research_budget=True,
            reader_model_calls=0, reader_accepts_finalized_evidence=True,
        ).answer(contract)
        self.assertEqual(result.model_calls, 0)
        if case == "between":
            self.assertEqual(len(waves), 1)
            self.assertEqual((measurements, proposals), ([], []))
            self.assertEqual(result.reason, "evidence_changed_before_reader")
            self.assertEqual((result.status, result.answer, result.evidence), ("partial", None, ()))
            return
        self.assertEqual(len(waves), 2, result.reason)
        self.assertIsNot(waves[0], waves[1])
        self.assertNotEqual(result.reason, "callback_failed")
        if case in failures:
            self.assertEqual(rejected, [case])
            self.assertEqual((measurements, proposals), ([], []))
        elif case == "257":
            self.assertEqual(measurements, [257])
            self.assertEqual(proposals, [])
        else:
            self.assertEqual(measurements, [256, 256])
            self.assertEqual(len(proposals), 1)
            prompt = proposals[0]
            self.assertEqual(self.count(prompt), 256)
            self.assertTrue(prompt.endswith("<|im_start|>assistant\n<think>\n\n</think>\n\n"))
            wire = json.loads(prompt.split("<|im_start|>user\n")[1].split("<|im_end|>")[0])
            self.assertEqual([g[2] for g in wire["e"]],
                             [[[1, briefing], [2, exception]], [[3, second]]])
        if case == "256":
            self.assertEqual(result.status, "answered", result.reason)
            self.assertEqual(result.answer, "Mei. No weekend deployment.")
            self.assertEqual(result.evidence, evidence_records(waves[1].bundles))
            self.assertFalse(result.entailment_verified)
        else:
            self.assertEqual(result.status, "partial")
            self.assertIsNone(result.answer)
            self.assertEqual(result.evidence, ())
            if case == "erase":
                self.assertEqual(result.reason, "evidence_changed_before_delivery")

    async def test_complete_qwen_256(self):
        await self.run_case("256")

    async def test_complete_qwen_257_blocks_proposal(self):
        await self.run_case("257")

    async def test_omitted_same_source_exception(self):
        await self.run_case("missing")

    async def test_duplicate_citation_cannot_cover_exception(self):
        await self.run_case("duplicate")

    async def test_stale_required_revision(self):
        await self.run_case("stale")

    async def test_missing_required_source(self):
        await self.run_case("absent")

    async def test_prior_view_cannot_authorize_current_records(self):
        await self.run_case("prior")

    async def test_omitted_first_wave_support(self):
        await self.run_case("dropped")

    async def test_revoked_first_wave_before_followup(self):
        await self.run_case("between")

    async def test_revoked_first_wave_before_delivery(self):
        await self.run_case("erase")
