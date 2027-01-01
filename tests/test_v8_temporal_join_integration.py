"""Prepared real SQLite integration; requires the full repository checkout."""
import asyncio

import pytest

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_research import (
    EvidenceGap, EvidenceResearchLoop, EvidenceUse, ReaderAssessment,
)
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.temporal_join import DateWitness, DayJoinResolver, EventDateOperand, compile_day_join


@pytest.mark.parametrize("erase_during_reader", [False, True])
def test_exact_day_join_real_native_final_guard(tmp_path, erase_during_reader):
    async def run():
        scope=MemoryScope("v8-day-join",session_id="one")
        async with AgentMemory.local(tmp_path/"day-join.db",scope=scope) as memory:
            first=await memory.remember("Cobalt rehearsal occurred on 2024-02-28.")
            second=await memory.remember("Amber launch occurred on 2024-03-01.")
            plan=compile_day_join(MemoryQuery(scope,"Calendar days between cobalt rehearsal and amber launch",
                                  limit=8,token_budget=2048,include_current_state=False),
                                  EventDateOperand("project","rehearsal","cobalt rehearsal"),
                                  EventDateOperand("project","launch","amber launch"))
            # The test host knows these authored event identities/dates. This is
            # not a generic date extraction model or a trusted source timestamp.
            def witnesses(p,records):
                found=[]
                for idx,source,day in ((0,first.event_id,"2024-02-28"),
                                       (1,second.event_id,"2024-03-01")):
                    for record in records:
                        if record.source_id==source and day in record.text:
                            found.append(DateWitness.bind(p,p.operands[idx][0],record,
                                                         offset=record.text.index(day),day=day))
                return tuple(found)

            async def reader(c,records,allowance):
                found=witnesses(plan,records)
                supports,gaps=[],[]
                for rid,_ in plan.operands:
                    keys=tuple(dict.fromkeys(w.evidence_key for w in found if w.requirement_id==rid))
                    if keys: supports.append(EvidenceUse(rid,keys))
                    else: gaps.append(EvidenceGap(rid))
                if gaps:
                    gaps.append(EvidenceGap(plan.relation_id))
                else:
                    supports.append(EvidenceUse(plan.relation_id,
                                    tuple(dict.fromkeys(w.evidence_key for w in found))))
                    if erase_during_reader:
                        await memory.forget(memory_ids=(second.event_id,),erase=True)
                return ReaderAssessment("999999 fabricated days" if not gaps else "",tuple(supports),tuple(gaps))

            loop=EvidenceResearchLoop(SQLiteResearchBackend.from_memory(memory),reader,
                                      temporal_resolver=DayJoinResolver(plan,witnesses))
            result=await loop.answer(plan.contract)
            if erase_during_reader:
                assert result.status=="partial" and result.answer is None and result.evidence==()
                assert result.reason=="evidence_changed_before_delivery"
            else:
                assert result.status=="answered"
                assert "2 calendar days (2024-02-28 to 2024-03-01)" in result.answer
                assert "999999" not in result.answer
                assert {first.event_id,second.event_id}<={r.source_id for r in result.evidence}
                assert not result.entailment_verified
            assert result.model_calls==0
    asyncio.run(run())
