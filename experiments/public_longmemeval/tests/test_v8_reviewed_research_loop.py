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
