"""Opt-in native paired-QA bridge for the shadow host-digest projection.

The actual Reader transport and its complete-input counter see the same
projected bytes. Planner/verifier prompts and canonical evidence stay intact.
No model/provider, prediction store, judge, or default production policy is
enabled here; the caller must supply independently authorized metered IO.
"""
from dataclasses import dataclass

from agent_memory.retrieval.evidence_research_reader import PROMPT
from . import v8_ranked_pair as pair
from .v8_window_reader_projection import PROJECTION, project


def bind_reader(read, count):
    if not callable(read) or not callable(count):
        raise ValueError("projected reader requires transport and counter")

    def count_input(prompt):
        # The same counter is shared by the Reader, planner and verifier.
        # Only the native answer Reader's exact prompt format is projected.
        return count(project(prompt) if prompt.startswith(PROMPT) else prompt)

    async def transport(prompt, allowance):
        if not prompt.startswith(PROMPT):
            raise ValueError("unexpected projected reader prompt")
        return await read(project(prompt), allowance)

    return transport, count_input


@dataclass(frozen=True)
class ProjectedPairResult:
    projection: str
    baseline_fingerprint: str
    projected_fingerprint: str
    arms: dict
    first_cap: int


async def run_projected_pair(frozen, *, first_cap, read, plan, review, count,
                             observe, active=False):
    """Reuse the actual paired research loop, without changing its trust gates.

    The caller must have frozen a compact-reference baseline at the identical
    first/full input caps. A separate unprojected run is still needed for a
    causal QA comparison. Keep the two result sets private and policy-labelled.
    """
    if (type(frozen) is not pair.FrozenPool or not frozen.compact_references
            or read is review or not all(callable(fn) for fn in
                                         (read, plan, review, count, observe))):
        raise ValueError("compact frozen baseline and independent IO required")
    if type(first_cap) is not int or frozen.first_cap != first_cap:
        raise ValueError("baseline first-cap drift or missing pin")
    total = frozen.contract.query.token_budget
    baseline = pair.repack(frozen, count=count, budget=total,
                           first_cap=first_cap, compact_references=True)
    if baseline.fingerprint != frozen.fingerprint:
        raise ValueError("baseline packet or first-cap drift")
    transport, count_input = bind_reader(read, count)
    projected = pair.repack(frozen, count=count_input, budget=total,
                            first_cap=first_cap, compact_references=True)
    arms = await pair.run_pair(projected, read=transport, plan=plan,
                               review=review, count=count_input,
                               observe=observe, active=active)
    return ProjectedPairResult(PROJECTION, baseline.fingerprint,
                               projected.fingerprint, arms, first_cap)
