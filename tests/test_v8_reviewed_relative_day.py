"""Only host-reviewed record-local anchors may resolve relative calendar days."""

import asyncio
from dataclasses import replace
from hashlib import sha256

import pytest

from agent_memory.domain import MemoryQuery, MemoryScope
from agent_memory.retrieval.evidence_research_contracts import CallAllowance, EvidenceRecord
from agent_memory.retrieval.temporal_join import (
    DateWitness,
    DayJoinResolver,
    EventDateOperand,
    ReviewedLocalDay,
    assess_day_join,
    compile_day_join,
)


def record(source, text):
    body = sha256(text.encode()).hexdigest()
    key = sha256((source + body).encode()).hexdigest()
    # Deliberately unrelated storage time; the host reviewed the local day separately.
    return EvidenceRecord(key, source, text, body, "v1", "2030-06-01T12:00:00Z")


@pytest.fixture
def plan():
    return compile_day_join(
        MemoryQuery(MemoryScope("calendar"), "Days from packing to delivery?"),
        EventDateOperand("order", "pack", "packing"),
        EventDateOperand("order", "deliver", "delivery"),
    )


def relative(plan, row, phrase, *, index=0, local_day="2024-03-01"):
    return DateWitness.bind_relative(
        plan, plan.operands[index][0], row, offset=row.text.index(phrase), phrase=phrase,
        anchor=ReviewedLocalDay(row.key, local_day, "reviewed-session-calendar:17"),
    )


@pytest.mark.parametrize(
    ("phrase", "day", "elapsed"),
    [
        ("today", "2024-03-01", 1),
        ("今天", "2024-03-01", 1),
        ("Yesterday", "2024-02-29", 2),
        ("昨天", "2024-02-29", 2),
        ("1 day ago", "2024-02-29", 2),
        ("2 days ago", "2024-02-28", 3),
        ("2天前", "2024-02-28", 3),
        ("61 天前", "2023-12-31", 62),
    ],
)
def test_relative_and_iso_use_the_same_resolver(plan, phrase, day, elapsed):
    left = record("pack", f"Packing {phrase}.")
    right = record("deliver", "Delivery 2024-03-02.")
    first, second = (rid for rid, _ in plan.operands)
    witnesses = (
        relative(plan, left, phrase),
        DateWitness.bind(plan, second, right, offset=9, day="2024-03-02"),
    )
    resolver = DayJoinResolver(plan, lambda p, records: witnesses)
    allowance = CallAllowance("verify", 0, 0, 0, 1000)
    records = (left, right)
    (resolved,) = asyncio.run(resolver(plan.contract, records, allowance))
    assert resolved.value == f"{elapsed} calendar days ({day} to 2024-03-02)"
    assert set(resolved.evidence_keys) == {left.key, right.key}
    support = {
        first: (left.key,), second: (right.key,), plan.relation_id: (left.key, right.key),
    }
    for proposal, expected in [(resolved, True), (replace(resolved, value="999 days"), False)]:
        assert asyncio.run(resolver.verify(
            plan.contract, records, support, {plan.relation_id: proposal}, allowance
        )) is expected


def test_anchor_is_mandatory_and_scoped_to_the_delivered_record(plan):
    row = record("pack", "昨天打包")
    other = record("other", row.text)
    for anchor in (None, row.occurred_at, ReviewedLocalDay(other.key, "2024-03-01", "session")):
        with pytest.raises(ValueError, match="reviewed_local_day_required"):
            DateWitness.bind_relative(
                plan, plan.operands[0][0], row, offset=0, phrase="昨天", anchor=anchor
            )
    for day, source in [("2024-03", "session"), ("2024-02-30", "session"), ("2024-03-01", " ")]:
        with pytest.raises(ValueError):
            ReviewedLocalDay(row.key, day, source)
    with pytest.raises(ValueError):
        relative(plan, row, "昨天", local_day="0001-01-01")


@pytest.mark.parametrize(
    ("text", "phrase"),
    [
        ("12 days ago", "2 days ago"),
        ("12天前", "2天前"),
        ("0.5 days ago", "5 days ago"),
        ("1,234 days ago", "234 days ago"),
        ("-2 days ago", "2 days ago"),
        ("2-5 days ago", "5 days ago"),
        ("notyesterday", "yesterday"),
        ("the day before yesterday", "yesterday"),
        ("todayish", "today"),
        ("2024-03", "2024-03"),
        ("上个月", "上个月"),
        ("9999999 days ago", "9999999 days ago"),
    ],
)
def test_refuse_partial_phrases_and_out_of_range_dates(plan, text, phrase):
    with pytest.raises(ValueError):
        relative(plan, record("pack", text), phrase)


def test_recompute_each_binding_and_reject_conflicting_local_days(plan):
    row = record("both", "昨天打包，今天送达。")
    left = relative(plan, row, "昨天")
    right = relative(plan, row, "今天", index=1)
    def check(first):
        return assess_day_join(plan, plan.contract, (row,), (first, right))

    assert check(left).resolution.value == "1 calendar days (2024-02-29 to 2024-03-01)"
    for forged in (
        replace(left, offset=1),
        replace(left, day="2024-02-28"),
        replace(left, anchor=replace(left.anchor, local_day="2024-03-02")),
        replace(left, anchor=replace(left.anchor, evidence_key="0" * 64)),
        replace(left, source_revision="v2"),
    ):
        assert check(forged).status == "invalid"
    assert check(relative(plan, row, "昨天", local_day="2024-02-29")).status == "conflict"
    for offset in (-1, True, 1, len(row.text)):
        with pytest.raises(ValueError):
            DateWitness.bind_relative(
                plan, left.requirement_id, row, offset=offset, phrase="昨天", anchor=left.anchor
            )
