"""Correct a registered fact and share only the correction count with a reviewer."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_memory import AgentMemory
from agent_memory.domain import MemoryQuery, MemoryScope, ScopeLevel
from agent_memory.retrieval.census import CensusPolicy, CensusWindow
from agent_memory.retrieval.census_handoff import CensusRoute
from agent_memory.retrieval.evidence_research import EvidenceRequirement, QueryContract
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.fact_lookup import FactGroup
from agent_memory.retrieval.sqlite_census_delivery import SQLiteCensusDelivery
from agent_memory.retrieval.sqlite_census_handoff import SQLiteCensusHandoff


async def run(path: Path) -> dict:
    scope = MemoryScope("demo", session_id="planning")
    question = "Which pool serves Orion?"
    group = FactGroup(ScopeLevel.SESSION, claim_key="orion.pool")
    async with AgentMemory.local(
        path, scope=scope, fact_questions={question: group}, require_delivery_guard=True,
    ) as memory:
        first = await memory.remember_fact(
            question, "A", valid_from=datetime(2025, 7, 1, tzinfo=UTC), idempotency_key="start",
        )
        switch = await memory.remember_fact(
            question, "B", valid_from=datetime(2025, 9, 1, tzinfo=UTC), idempotency_key="switch",
        )
        before = datetime.now(UTC)

        # Audit by recording time. Only the host configures the collection and grants.
        window = CensusWindow(before - timedelta(minutes=1), before + timedelta(hours=1))
        policy = CensusPolicy("audit", group.correction_event_type(scope), window=window)
        backend = SQLiteResearchBackend.from_memory(memory, census_policies=(policy,))
        await backend.enable_census_epochs(scope)
        ledger = SQLiteCensusDelivery(backend)
        link = SQLiteCensusHandoff(ledger)
        auth = dict(actor="Lin", purpose="review")
        route = CensusRoute("Lin", "Kai", "reviewer", "review", "audit")
        await ledger.set_access(**auth, domain="audit", allowed=True)
        await link.set_route(route, allowed=True)

        # The switch actually took place on August 15. Retrying uses the same key.
        correction = dict(
            corrects_id=switch.claim_ids[0], valid_from=datetime(2025, 8, 15, tzinfo=UTC),
            idempotency_key="correct-switch",
        )
        saved = await memory.remember_fact(question, "B", **correction)
        retry = await memory.remember_fact(question, "B", **correction)
        day = datetime(2025, 8, 20, tzinfo=UTC)
        then = await memory.recall_fact(question, valid_at=day, known_at=before)
        now = await memory.recall_fact(question, valid_at=day)
        cited = all(
            answer.status == "supported" and len(answer.citations) == 1
            and answer.citations[0].source_event_ids == (receipt.event_id,)
            for answer, receipt in ((then, first), (now, saved))
        )

        query = MemoryQuery(scope, "corrections", request_id="review-1")
        req = EvidenceRequirement("rows", "changes", "enumeration", ("census",), "audit")
        contract = QueryContract(query, (req,), actor="Lin")
        ticket = await ledger.prepare(contract, **auth)
        await ledger.commit(ticket, contract, **auth)
        await link.stage(ticket, contract, route)
        await link.accept(ticket, contract, route)
        review = await link.read(ticket, contract, route)
        await link.set_route(route, allowed=False)
        try:
            await link.read(ticket, contract, route)
        except PermissionError:
            pass
        else:
            raise RuntimeError("review remained readable after revocation")

        await memory.forget(memory_ids=(saved.event_id,), erase=True)
        erased = await memory.recall_fact(question, valid_at=day)
        return {
            "host": {"then": then.value, "now": now.value, "cited": cited,
                     "duplicate": retry.duplicate, "after_erasure": erased.status},
            "reviewer": {"corrections": review.count, "after_revocation": "denied"},
        }


if __name__ == "__main__":
    with TemporaryDirectory() as root:
        print(json.dumps(asyncio.run(run(Path(root) / "orion.db")), indent=2))
