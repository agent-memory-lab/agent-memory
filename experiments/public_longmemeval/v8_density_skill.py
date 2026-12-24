"""Offline density ablation for consented SQLite event-only fixture scopes.

Only the host may observe whether a fifth live event exists in these fixtures.
This cost signal cannot authorize access, prove coverage, or replace a guard.
"""

import asyncio
from dataclasses import replace

from agent_memory.evaluation.acceptance import _hash
from agent_memory.evaluation.evidence import _digest
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.fact_lookup import visible_partitions

from .v8_native_skill import FRAMED, SEGMENTED, _timing_observation, capture_native, timing_trial
from .v8_policy_replay import Cohort
from .v8_skill_replay import Skill


async def _over_limit(memory, cohort):
    if type(cohort) is not Cohort or memory.scope.user_id != cohort.user_id:
        raise ValueError("cohort does not own the scope")
    backend = SQLiteResearchBackend.from_memory(memory)
    keys = visible_partitions(memory.scope)
    marks = ",".join("(?)" for _ in keys)

    def read():
        with backend.repository._connection() as connection:
            return bool(
                connection.execute(
                    f"WITH visible(k) AS (VALUES {marks}) "
                    "SELECT EXISTS(SELECT 1 FROM events WHERE partition_key IN visible "
                    "AND archived_at IS NULL LIMIT 1 OFFSET 4)",
                    keys,
                ).fetchone()[0]
            )

    async with backend.serving_access(memory.scope):
        return await asyncio.to_thread(read)


def _density_observation(obs, scope, over_limit):
    # Do not use field names, task names or outcomes to predict coverage.
    state = _digest(
        (
            "joint-density/1",
            scope.tenant_id,
            scope.namespace,
            scope.workspace_id,
            scope.agent_id,
            over_limit,
        )
    )
    return replace(obs, memory_sha256=state)


async def paired_density_trial(memory, cohort, case_id, *, query, field, alias, revision):
    """Share one pre-action bit and the two real calls between training ablations."""
    if type(cohort) is not Cohort or cohort.tool_version != FRAMED:
        raise ValueError("framed source required")
    _hash(revision, "training revision")
    over_limit = await _over_limit(memory, cohort)
    schema = await timing_trial(
        memory, cohort, case_id, query=query, field=field, alias=alias, revision=revision
    )
    obs = _density_observation(schema.observation, memory.scope, over_limit)
    density = replace(
        schema,
        observation=obs,
        behavior_sha256=_digest(("joint-density/1", schema.behavior_sha256, over_limit)),
    )
    return schema, density


async def density_action(
    memory,
    cohort,
    case_id,
    *,
    query,
    field,
    alias,
    fixed=False,
    skill=None,
    enabled_sha256=None,
    authorized=None,
):
    """Charge one preflight SQL when needed. Disabled and withdrawn routes skip it."""
    if type(cohort) is not Cohort or cohort.tool_version != SEGMENTED or type(fixed) is not bool:
        raise ValueError("segmented target required")
    if fixed:
        if skill is not None or enabled_sha256 is not None or authorized is not None:
            raise ValueError("fixed control cannot consume a learned policy")
        routes = ("expand", "defer")
    else:
        if (
            type(skill) is not Skill
            or skill.target_tool != SEGMENTED
            or not skill.exposures
            or any(c.tool_version != FRAMED for c in skill.exposures)
        ):
            raise ValueError("framed to segmented transfer required")
        obs = _timing_observation(memory, cohort, case_id, query, field, alias, "defer")
        routes = tuple(
            skill.choose(
                _density_observation(obs, memory.scope, over_limit),
                enabled_sha256=enabled_sha256,
                authorized=authorized,
            )
            for over_limit in (False, True)
        )
    preflight = routes[0] != routes[1]
    action = routes[await _over_limit(memory, cohort)] if preflight else routes[0]
    result = await capture_native(
        memory,
        cohort,
        case_id,
        query=query,
        field=field,
        alias=alias,
        joint_lookup=True,
        verify_full_scope=True,
        expand_query=action == "expand",
        recheck_query=action == "expand",
    )
    return action, replace(result, scope_checks=result.scope_checks + int(preflight))
