"""Source-bound generated claims may not silently replace supported state."""

import asyncio

import pytest

from agent_memory import MemoryEvent, MemoryQuery, MemoryScope, build_local_kernel
from agent_memory.kernel import MemoryKernel
from agent_memory.providers import (
    GeneratedTrajectoryClaimExtractor, ReciprocalRankFusionReranker, TrustedMemoryPolicy,
)
from agent_memory.unified_memory import UnifiedMemory
from test_atom_admission import at, store  # noqa: F401
from test_extraction_diagnostics import Generator, claim

SCOPE = MemoryScope("source-binding", session_id="one")


def row(value, text, **kw):
    return claim(value=value, text=text, modality="asserted", **kw)


def extract(content, *rows, **options):
    extractor = GeneratedTrajectoryClaimExtractor(
        Generator(rows), require_source_quote=True, fail_open=False, **options,
    )
    return asyncio.run(extractor.extract_with_report(MemoryEvent(SCOPE, "user.message", content)))


def test_unsupported_value_never_replaces_state_or_consumes_a_version(store):
    async def run():
        async with store() as (engine, _, scope, clock):
            generator = Generator([])
            kernel = MemoryKernel(
                engine.repository,
                GeneratedTrajectoryClaimExtractor(generator, require_source_quote=True, fail_open=False),
                TrustedMemoryPolicy(), ReciprocalRankFusionReranker(), require_delivery_guard=True,
            )

            async def write(day, text, value):
                generator.output = [row(value, text)]
                clock[0] = at(day)
                event = MemoryEvent(scope, "user.message", text, occurred_at=at(day),
                                    idempotency_key=f"drink-{day}")
                result = await kernel.ingest_event(event)
                return event, result

            _, first = await write(1, "I prefer tea.", "tea")
            event, bad = await write(2, "I still prefer tea.", "coffee")
            assert bad.extraction.status == "rejected"
            assert bad.extraction.rejections[0].reason == "source_value_unverified"
            assert not (bad.claim_ids or bad.state_delta_ids or bad.superseded_claim_ids)
            retry = await kernel.ingest_event(event)
            assert retry.duplicate and retry.event_id == bad.event_id and not retry.claim_ids
            current = await kernel.get_state(scope)
            assert [(c.id, c.value, c.version) for c in current] == [(first.claim_ids[0], "tea", 1)]
            assert current[0].provenance.source_event_ids == (first.event_id,)
            _, good = await write(3, "I now prefer coffee.", "coffee")
            assert good.superseded_claim_ids == first.claim_ids
            for day, expected in ((2, "tea"), (3, "coffee")):
                result = await kernel.retrieve(MemoryQuery(
                    scope, "drink", include_current_state=True, valid_at=at(day), known_at=at(day),
                ))
                assert [c.value for c in result.current_state] == [expected]
            assert (await kernel.get_state(scope))[0].version == 2

    asyncio.run(run())


def test_reopening_sqlite_preserves_correct_claim_and_rejected_raw_event(tmp_path):
    async def run():
        path = tmp_path / "memory.db"
        generator = Generator([row("tea", "I prefer tea.")])
        kernel = build_local_kernel(path, extractor=GeneratedTrajectoryClaimExtractor(
            generator, require_source_quote=True))
        await kernel.initialize()
        try:
            await kernel.ingest_event(MemoryEvent(SCOPE, "user.message", "I prefer tea."))
            generator.output = [row("coffee", "I still prefer tea.")]
            saved = await kernel.ingest_event(MemoryEvent(SCOPE, "user.message", "I still prefer tea."))
        finally:
            await kernel.close()
        reader = build_local_kernel(path, require_delivery_guard=True)
        await reader.initialize()
        try:
            bundle = await reader.retrieve(MemoryQuery(SCOPE, "still", include_current_state=True))
            assert [(c.value, c.version) for c in bundle.current_state] == [("tea", 1)]
            assert any(m.id == saved.event_id and m.text == "I still prefer tea."
                       for m in bundle.relevant_memories)
        finally:
            await reader.close()

    asyncio.run(run())


@pytest.mark.parametrize("content,quote,value", [
    ("I prefer tea. Coffee shop.", "I prefer tea.", "coffee"),
    ("coffee? I prefer tea.", "I prefer tea.", "coffee"),
    ("steamboat", "tea", "tea"),
    ("steam", "steam", "tea"),
    ("80 kg", "8", "8"),
    ("8.5 kg", "8.5 kg", 8),
    ("-8 kg", "8 kg", "8"),
    ("1,000 km", "1,000 km", "000"),
    ("Dose 8e3", "Dose 8e3", "8"),
    ("1", "1", True),
    ("tea", "tea", ["tea"]),
    ("tea", "tea", None),
    ("tea", "tea", " "),
    ("inf", "inf", float("inf")),
    ('[{"drink":"tea","other":"coffee"}]', 'coffee', 'coffee'),
    ('{"drink":"tea","n":1e999}', '{"drink":"tea","n":1e999}', 'tea'),
    ('{"drink":"tea","other":"coffee"}', 'coffee', 'coffee'),
    ('{"drink":"tea","other":"coffee"}', '{"drink":"tea","other":"coffee"}', 'coffee'),
    ('{"drink":false}', '{"drink":false}', 0),
    ('{"drink":"tea","drink":"coffee"}', '{"drink":"tea","drink":"coffee"}', 'coffee'),
])
def test_only_the_quoted_value_can_support_a_draft(content, quote, value):
    result = extract(content, row(value, quote))
    assert result.drafts == () and result.diagnostic.status == "rejected"
    assert result.diagnostic.rejections[0].reason == "source_value_unverified"


@pytest.mark.parametrize("content,quote,value", [
    ("I prefer tea.", "I prefer tea.", "tea"),
    ("更正，现在住成都。", "现在住成都。", "成都"),
    ("我选 A12。", "我选 A12。", "A12"),
    ("-8 kg", "-8 kg", -8),
    ("容量 80Wh", "容量 80Wh", "80Wh"),
    ('{"drink":false}', '{"drink":false}', False),
    ('{"drink":"tea"}', '{"drink":"tea"}', "tea"),
])
def test_literal_and_exact_json_values_survive(content, quote, value):
    (draft,) = extract(content, row(value, quote)).drafts
    assert type(draft.value) is type(value) and draft.value == value


def test_alias_conflict_precedes_literal_filter_and_indices_survive():
    result = extract(
        "I prefer tea.", row("tea", "I prefer tea."), row("coffee", "I prefer tea.", key="beverage"),
        row("soda", "I prefer tea.", key="other"), row("tea", "I prefer tea.", key="backup"),
        claim_key_aliases={"beverage": "drink"},
    )
    assert [(d.key, d.value) for d in result.drafts] == [("backup", "tea")]
    assert sorted((r.index, r.reason) for r in result.diagnostic.rejections) == [
        (0, "ambiguous_claim_key"), (1, "ambiguous_claim_key"), (2, "source_value_unverified"),
    ]


def test_host_template_binds_whole_event_and_canonical_key():
    options = dict(claim_key_aliases={"beverage": "drink"},
                   claim_value_templates={"drink": "I prefer {value}."})
    quote = "I prefer tea."
    assert extract(quote, row("tea", quote, key="beverage"), **options).drafts[0].key == "drink"
    for content, item in (
        ("They said I prefer tea.", row("tea", quote)),
        ("I do not prefer tea.", row("tea", "I do not prefer tea.")),
        (quote, row("tea", quote, key="someone_else")),
        ("I prefer tea, not coffee.", row("coffee", "I prefer tea, not coffee.")),
    ):
        assert not extract(content, item, **options).drafts
    with pytest.raises(ValueError):
        GeneratedTrajectoryClaimExtractor(Generator([]), claim_value_templates={"drink": "{value}"})
    for templates in ({}, {"drink": "fixed"}, {"drink": "{value}{value}"}):
        with pytest.raises(ValueError):
            extract(quote, row("tea", quote), claim_value_templates=templates)


@pytest.mark.parametrize("values", [("tea", "coffee"), ("coffee", "tea")])
def test_contradictory_quoted_values_are_not_resolved_by_row_order(values):
    text = "I used to drink tea. Now I drink coffee."
    result = extract(text, *(row(value, text) for value in values))
    assert result.drafts == ()
    assert [(r.index, r.reason) for r in result.diagnostic.rejections] == [
        (0, "ambiguous_claim_key"), (1, "ambiguous_claim_key"),
    ]


def test_unified_capture_uses_the_configured_template_snapshot(tmp_path):
    async def run():
        templates = {"drink": "I prefer {value}."}
        generator = Generator([])
        memory = UnifiedMemory.local(
            tmp_path / "unified.db", SCOPE, generator=generator,
            require_source_quote=True, claim_value_templates=templates,
        )
        templates["drink"] = "I do not prefer {value}."
        await memory.initialize()
        try:
            for day, (text, value) in enumerate((
                ("I prefer tea.", "tea"), ("I do not prefer coffee.", "coffee"),
            ), 1):
                generator.output = [row(value, text)]
                receipt = await memory.capture(
                    event_id=f"drink-{day}", role="user", content=text, occurred_at=at(day), run_id="r",
                )
                assert receipt.provider_event_id
                assert receipt.extraction.accepted_count == (1 if day == 1 else 0)
                state = await memory.provider.get_state(SCOPE)
                assert [(c.key, c.value, c.version) for c in state] == [("drink", "tea", 1)]
        finally:
            await memory.close()

    asyncio.run(run())


@pytest.mark.parametrize("number, rounded", [
    ("9007199254740993.0", 9007199254740992.0),
    ("1e-400", 0.0),
    ("0.10000000000000001", 0.1),
])
def test_numeric_source_rounding_cannot_replace_verified_state(store, number, rounded):
    async def run():
        async with store() as (engine, _, scope, clock):
            generator = Generator([])
            kernel = MemoryKernel(
                engine.repository,
                GeneratedTrajectoryClaimExtractor(generator, require_source_quote=True, fail_open=False),
                TrustedMemoryPolicy(), ReciprocalRankFusionReranker(), require_delivery_guard=True,
            )

            async def write(day, literal, proposed):
                clock[0] = at(day)
                content = '{"count":' + literal + '}'
                generator.output = [row(proposed, content, key="count")]
                event = MemoryEvent(scope, "user.message", content, occurred_at=at(day),
                                    idempotency_key=f"qty-{day}")
                return event, await kernel.ingest_event(event)

            _, first = await write(1, "2.50", 2.5)
            event, rejected = await write(2, number, rounded)
            assert rejected.extraction.status == "rejected"
            assert rejected.extraction.rejections[0].reason == "source_value_unverified"
            assert not (rejected.claim_ids or rejected.superseded_claim_ids or rejected.state_delta_ids)
            assert (await kernel.ingest_event(event)).duplicate
            async with engine.repository.unit_of_work() as uow:
                assert (await uow.get_source_event(scope, event.id)).content == event.content
            current, = await kernel.get_state(scope)
            assert (current.id, current.value, current.version) == (first.claim_ids[0], 2.5, 1)
            _, next_write = await write(3, "1e-1", 0.1)
            assert next_write.superseded_claim_ids == first.claim_ids
            assert (await kernel.get_state(scope))[0].version == 2

    asyncio.run(run())


@pytest.mark.parametrize("number, value, expected", [
    ("9007199254740993", 9007199254740993, True),
    ("1.000", 1.0, True), ("-0.0", -0.0, True), ("-0.0", 0.0, False),
    ("0.1", 0.1, True), ("1e0", 1, False), ("1", True, False),
    ("1e-9999999999999999999999", 0.0, False),
])
def test_json_numeric_binding_preserves_decimal_value_and_type(number, value, expected):
    from agent_memory.claim_binding import matches_field
    assert matches_field('{"count":' + number + '}', "count", value) is expected
