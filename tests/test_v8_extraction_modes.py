"""Exercise opt-in proposal modes through the normal storage transaction."""

import asyncio
from dataclasses import replace

import pytest
import test_atom_admission as admission
from test_atom_extraction import Generator, Reviewer

from agent_memory import PredicateSpec, SourceAuthority
from agent_memory.consolidation.extraction_modes import ExtractionPolicy

store = admission.store
COLOR = PredicateSpec("ink_color")
HOST = SourceAuthority("login", subjects=("alice",), predicates=("ink_color", "paper"))


def proposal(value="蓝色", predicate="ink_color", **extra):
    return dict(subject_id="alice", predicate=predicate, value=value, kind="preference",
                modality="asserted", source_quote=value, **extra)


class HintedGenerator(Generator):
    def with_schema(self, specs, *, strict):
        self.hint = (specs, strict)
        return Generator(self.result)


async def extract(kernel, event, policy, generator, authority=HOST):
    return await kernel.extract_event(
        event, pipeline=policy.pipeline(generator, Reviewer()), policy=policy, authority=authority
    )


@pytest.mark.parametrize("mode", ["schema-free", "guided", "strict"])
def test_hints_and_publication_are_separate(store, mode):
    async def run():
        async with store() as (engine, kernel, scope, _):
            event = admission.source(scope, "我用蓝色墨水和彩纸。", idempotency="colors")
            policy = ExtractionPolicy([COLOR], mode=mode)
            generator = HintedGenerator([proposal(), proposal("彩纸", "paper")])
            result = await extract(kernel, event, policy, generator)
            if mode == "schema-free":
                assert not hasattr(generator, "hint")
            else:
                assert generator.hint == ((COLOR,), mode == "strict")
                assert generator.calls == 0  # The returned adapter generated the batch.
            known, unknown = result.decisions
            assert (known.action, known.source_start, known.source_end) == ("ACCEPT", 2, 4)
            assert unknown.action == ("REJECT" if mode == "strict" else "PENDING_VERIFICATION")
            assert "predicate_not_registered" in unknown.reasons
            assert (unknown.candidate_id in result.admission.pending_ids) == (mode != "strict")
            claims, _ = await admission.state(engine, scope)
            assert [c.value for c in claims] == ["蓝色"]
            assert claims[0].provenance.source_event_ids == (event.id,)

    asyncio.run(run())


def test_empty_registry_keeps_proposals_and_binds_replays(store):
    async def run():
        async with store() as (engine, kernel, scope, _):
            event = admission.source(scope, "蓝色", idempotency="proposal")
            generator = Generator([proposal()])
            free = ExtractionPolicy(mode="schema-free")
            first = await extract(kernel, event, free, generator)
            assert first.admission.pending_ids == first.admission.candidate_ids
            assert first.decisions[0].action == "PENDING_VERIFICATION"
            again = await extract(kernel, replace(event, id="retry"), free, generator)
            assert again.admission.duplicate
            assert again.decisions == first.decisions
            changed = ExtractionPolicy([COLOR], mode="schema-free")
            with pytest.raises(ValueError, match="different extraction input"):
                await extract(kernel, event, changed, generator)
            assert generator.calls == 1
            assert (await admission.state(engine, scope))[0] == ()

    asyncio.run(run())


def test_strict_preserves_existing_review_authority_and_conflict_checks(store):
    async def run():
        async with store() as (engine, kernel, scope, _):
            policy = ExtractionPolicy([COLOR], mode="strict")
            event = admission.source(scope, "蓝色、蓝色、红色、黑色")
            generator = Generator([
                proposal(), proposal("红色"), proposal("黑色"), proposal(scope_level="tenant"),
                {**proposal("红色"), "value": True}, {**proposal("红色"), "subject_id": "bob"},
            ])
            result = await extract(kernel, event, policy, generator)
            ambiguous, red, black, promoted, bad_type, unauthorized = result.decisions
            assert ambiguous.action == "PENDING_VERIFICATION"
            assert "source_span_missing_ambiguous_or_mismatched" in ambiguous.reasons
            assert red.action == black.action == "CONTESTED"
            assert promoted.action == bad_type.action == "REJECT"
            assert "generated_scope_override" in promoted.reasons
            assert "value_type_mismatch" in bad_type.reasons
            assert unauthorized.action == "PENDING_VERIFICATION"
            assert "subject_not_authorized" in unauthorized.reasons
            assert (await admission.state(engine, scope))[0] == ()

    asyncio.run(run())


def test_mode_changes_cannot_reuse_cached_results_or_pipeline(store):
    async def run():
        async with store() as (_, kernel, scope, _):
            event = admission.source(scope, "蓝色", idempotency="stable")
            generator = Generator([proposal()])
            strict = ExtractionPolicy([COLOR], mode="strict")
            guided = ExtractionPolicy([COLOR], mode="guided")
            await extract(kernel, event, guided, generator)
            with pytest.raises(ValueError, match="different extraction input"):
                await extract(kernel, event, strict, generator)
            with pytest.raises(ValueError, match="differs from generator binding"):
                await kernel.extract_event(
                    event, pipeline=strict.pipeline(generator, Reviewer()),
                    policy=guided, authority=HOST,
                )
            assert generator.calls == 1

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["guided", "strict", "unsupported"])
def test_invalid_or_missing_schema_fails_before_generation(mode):
    with pytest.raises(ValueError):
        ExtractionPolicy(mode=mode)


def test_open_proposals_require_an_explicit_generator():
    with pytest.raises(TypeError, match="host-provided"):
        ExtractionPolicy(mode="schema-free").pipeline(None, Reviewer())


def test_schema_binding_must_preserve_model_guards():
    class Guarded(HintedGenerator):
        async def processing_snapshot(self, event):
            raise AssertionError("must not dispatch")

    policy = ExtractionPolicy([COLOR], mode="guided")
    with pytest.raises(ValueError, match="dropped a processing guard"):
        policy.pipeline(Guarded(), Reviewer())
