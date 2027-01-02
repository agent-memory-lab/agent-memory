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


def projected_counter(count):
    if not callable(count):
        raise ValueError("projected reader requires counter")

    def count_input(prompt):
        # The same counter is shared by the Reader, planner and verifier.
        return count(project(prompt) if prompt.startswith(PROMPT) else prompt)

    return count_input


def bind_reader(read, count):
    if not callable(read):
        raise ValueError("projected reader requires transport")

    async def transport(prompt, allowance):
        if not prompt.startswith(PROMPT):
            raise ValueError("unexpected projected reader prompt")
        return await read(project(prompt), allowance)

    return transport, projected_counter(count)


@dataclass(frozen=True)
class ProjectedPairResult:
    projection: str
    baseline_fingerprint: str
    projected_fingerprint: str
    arms: dict
    first_cap: int


def prepare_projected_pool(frozen, *, first_cap, count):
    """Freeze the actual projected packet before any model dispatch.

    Keep the returned pool private. The evaluator may pin its fingerprint
    before unblinding, and export the native ledger against this exact pool.
    """
    if (type(frozen) is not pair.FrozenPool or not frozen.compact_references
            or not callable(count)):
        raise ValueError("compact frozen baseline and counter required")
    if type(first_cap) is not int or frozen.first_cap != first_cap:
        raise ValueError("baseline first-cap drift or missing pin")
    total = frozen.contract.query.token_budget
    baseline = pair.repack(frozen, count=count, budget=total,
                           first_cap=first_cap, compact_references=True)
    if baseline.fingerprint != frozen.fingerprint:
        raise ValueError("baseline packet or first-cap drift")
    return pair.repack(frozen, count=projected_counter(count), budget=total,
                       first_cap=first_cap, compact_references=True)


async def run_projected_pair(frozen, *, first_cap, read, plan, review, count,
                             observe, active=False, expected_projected_fingerprint=None):
    """Run the actual paired loop; optionally enforce the pre-dispatch packet pin.

    A separate unprojected run is still needed for a causal QA comparison.
    Keep the two result sets private and policy-labelled.
    """
    if read is review or not all(callable(fn) for fn in (read, plan, review, count, observe)):
        raise ValueError("independent IO required")
    projected = prepare_projected_pool(frozen, first_cap=first_cap, count=count)
    if (expected_projected_fingerprint is not None
            and expected_projected_fingerprint != projected.fingerprint):
        raise ValueError("projected packet pin drift")
    transport, count_input = bind_reader(read, count)
    arms = await pair.run_pair(projected, read=transport, plan=plan,
                               review=review, count=count_input,
                               observe=observe, active=active)
    return ProjectedPairResult(PROJECTION, baseline.fingerprint,
                               projected.fingerprint, arms, first_cap)
