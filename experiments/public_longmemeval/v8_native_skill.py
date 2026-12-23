"""Offline SQLite follow-up trials on host-approved, single-field records.

Measure recovery of an unambiguous cited field after a second native search,
not truth or semantic QA. The host supplies cohort boundaries, explicit
training consent and a revocable revision covering the entire input snapshot.
No gold answers, record bodies or generated answers enter the skill. The
runtime always runs its normal policy; the learned action is shadow-only.
"""
from dataclasses import dataclass, replace

from agent_memory.domain import MemoryQuery
from agent_memory.evaluation.acceptance import _hash
from agent_memory.evaluation.evidence import _digest, _text
from agent_memory.retrieval.evidence_research import (
    EvidenceGap, EvidenceRequirement, EvidenceResearchLoop, EvidenceUse,
    QueryContract, ReaderAssessment, ResearchLimits, evidence_records,
)
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend

from .v8_policy_replay import Cohort
from .v8_skill_replay import Observation, Trial


@dataclass(frozen=True, slots=True)
class NativeTrace:
    observation: Observation
    trial: Trial | None
    searches: int
    recovered: bool


class _CaptureBackend(SQLiteResearchBackend):
    """Keep evidence only in this run so a negative trial can be rechecked."""

    async def search(self, *args, **kwargs):
        batch = await super().search(*args, **kwargs)
        self.bundles.append(batch.bundle)
        self.incomplete |= bool(batch.partial_reason)
        return batch


def _field_values(records, field):
    values = {}
    for record in records:
        key, sep, value = record.text.partition("=")
        if sep and key.strip() == field and value.strip() and "\n" not in record.text:
            values.setdefault(value.strip(), []).append(record.key)
    return values


async def capture_native(memory, cohort, case_id, *, query, field, training_revision=None):
    """Freeze the stop-after-one baseline before observing follow-up outcomes.

    A missing training pin selects evaluation only. Interrupted runs are not
    evidence of action failure. A fully executed but fruitless search is.
    """
    if type(cohort) is not Cohort or memory.scope.user_id != cohort.user_id:
        raise ValueError("cohort does not own the memory scope")
    _text(field, "field")
    if field.strip() != field or "=" in field or "\n" in field:
        raise ValueError("single canonical field required")
    if training_revision is not None:
        _hash(training_revision, "approved training revision")
    contract = QueryContract(
        MemoryQuery(memory.scope, query, limit=4, token_budget=256, include_current_state=False),
        (EvidenceRequirement("field", field),),
        limits=ResearchLimits(max_rounds=2, max_evidence_items=8, max_model_calls=0),
    )
    first = None
    scope = memory.scope

    async def read(c, records, allowance):
        nonlocal first
        values = _field_values(records, field)
        if first is None:
            # Exclude random request IDs and future evidence from the visible prefix.
            prefix = _digest((scope, query, field, tuple(r.key for r in records)))
            state = _digest(("field-gap/1", scope.tenant_id, scope.namespace, scope.workspace_id,
                             scope.agent_id, min(len(values), 2)))
            choices = ("stop", "followup") if not values else ("stop",)
            first = Observation(cohort, case_id, prefix, state, choices, "stop")
        if len(values) == 1:
            keys = next(iter(values.values()))
            return ReaderAssessment("field located", (EvidenceUse("field", tuple(keys)),))
        return ReaderAssessment(gaps=(EvidenceGap("field"),))

    backend = _CaptureBackend.from_memory(memory)
    backend.bundles, backend.incomplete = [], False
    result = await EvidenceResearchLoop(backend, read, reader_model_calls=0).answer(contract)
    searches = sum(e.stage == "retrieve_native" and e.outcome == "completed" for e in result.events)
    stopped = result.reason in ("no_new_evidence", "round_budget_exhausted")
    if first is None or result.model_calls or backend.incomplete or (
        result.status != "answered" and not stopped
    ):
        raise ValueError("incomplete native trace: " + result.reason)
    recovered = result.status == "answered" and len(_field_values(result.evidence, field)) == 1
    trial = None
    if training_revision is not None and searches == 2 and "followup" in first.allowed_actions:
        if not recovered:
            # Unsuccessful research skips the runtime delivery guard. Before
            # learning a veto, perform one separate offline SQLite audit.
            bundles = tuple(backend.bundles)
            checked = await backend.finalize(contract, bundles, (), None)
            if checked is None or evidence_records(checked.bundles) != evidence_records(bundles):
                raise ValueError("stale negative trial")
        trial = Trial(replace(first, baseline="followup"), training_revision, recovered,
                      _digest(("sqlite-field-followup/1", cohort.tool_version)))
    return NativeTrace(first, trial, searches, recovered)
