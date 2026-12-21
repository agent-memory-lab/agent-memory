"""Exercise the experimental quote binder through native extraction/admission.

The generator and reviewer are controlled test doubles, not real model quality
evidence. The normal store, policy, source lifecycle and transactions are real.
"""
import asyncio
from dataclasses import replace

import pytest
import test_atom_admission as admission
from test_atom_extraction import Generator, Reviewer

from agent_memory import AtomExtractionPipeline, ForgetMode, ForgetRequest, PredicateSpec, SourceAuthority
from agent_memory.consolidation.admission import AdmissionPolicy, draft_to_payload
from agent_memory.domain import AtomDraft
from experiments.public_longmemeval.v8_field_quote_binding import bind_primary_quotes

store = admission.store


@pytest.mark.parametrize("mode", ["bound", "missing", "qualified", "uncertain"])
def test_field_binding_reaches_native_extraction_without_bypassing_policy(store, mode):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            content = "Alice uses blue ink"
            if mode == "qualified":
                content += " only at work"
            event = admission.source(scope, content, idempotency="field-binding")
            draft = AtomDraft("alice", "ink_color", "blue", "Alice uses blue ink", content)
            quotes = {"subject_id": [["Alice"]], "predicate": [["uses", "ink"]], "value": [["blue"]]}
            if mode == "qualified":
                draft = replace(draft, conditions=("at work",))
                quotes["conditions"] = [["only at work"]]
            if mode != "missing":
                draft = bind_primary_quotes(event, draft, quotes)
            policy = AdmissionPolicy([PredicateSpec(
                "ink_color", required_evidence_fields=("subject_id", "predicate", "value")
            )])
            authority = SourceAuthority("host", subjects=("alice",), predicates=("ink_color",))
            generator = Generator([draft_to_payload(draft)])
            reviewer = Reviewer(faithfulness="uncertain" if mode == "uncertain" else "supported")
            pipeline = AtomExtractionPipeline(generator, reviewer)
            result = await kernel.extract_event(event, pipeline=pipeline, policy=policy, authority=authority)
            decision = result.decisions[0]
            claims, _ = await admission.state(engine, scope)
            if mode == "bound":
                assert decision.action == "ACCEPT"
                assert [claim.value for claim in claims] == ["blue"]
                assert claims[0].provenance.source_event_ids == (event.id,)
                again = await kernel.extract_event(event, pipeline=pipeline, policy=policy, authority=authority)
                assert again.admission.duplicate
                assert generator.calls == 1
                clock[0] = admission.at(2)
                await kernel.forget(ForgetRequest(
                    scope, memory_ids=(event.id,), mode=ForgetMode.ERASE
                ))
                assert (await admission.state(engine, scope))[0] == ()
                with pytest.raises(ValueError, match="forgotten|deleted"):
                    await kernel.extract_event(event, pipeline=pipeline, policy=policy, authority=authority)
            else:
                assert decision.action == "PENDING_VERIFICATION"
                assert not claims
                reason = {"missing": "required_field_evidence_missing",
                          "qualified": "qualified_fact_requires_contextual_projection",
                          "uncertain": "source_semantics_uncertain"}[mode]
                assert reason in decision.reasons

    asyncio.run(run())
