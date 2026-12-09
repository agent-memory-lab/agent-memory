import asyncio
from datetime import UTC, datetime

import pytest

from agent_memory import MemoryEvent, MemoryScope
from agent_memory.providers import GeneratedTrajectoryClaimExtractor
from agent_memory.unified_memory import UnifiedMemory


def test_current_attribute_survives_restart_alias_plan_and_unquoted_value(tmp_path):
    scope = MemoryScope("customer", user_id="user", session_id="memory")
    alias = {"current_residence": "user_residence"}
    rows = (
        ("user_residence", "南京", "我住南京。", "asserted"),
        ("current_residence", "成都", "现在住成都。", "asserted"),
        ("current_residence", "杭州", "我计划搬去杭州。", "planned"),
        ("current_residence", "北京", "我已经住北京。", "asserted"),
    )

    class Generator:
        async def generate_claims(self, event):
            key, value, text, modality = rows[event.occurred_at.day - 1]
            return [dict(key=key, value=value, text=text, modality=modality, confidence=0.99)]

    async def exercise():
        path = tmp_path / "events.db"
        for day, content in enumerate(("我住南京。", "更正，现在住成都。", "我计划搬去杭州。", "北京天气晴。"), 1):
            memory = UnifiedMemory.local(path, scope, generator=Generator(), claim_key_aliases=alias,
                                         require_source_quote=True)
            await memory.initialize()
            try:
                await memory.capture(event_id=f"city-{day}", role="user", content=content,
                                     occurred_at=datetime(2025, 1, day, tzinfo=UTC), run_id="r")
                states = await memory.provider.get_state(scope)
                assert [(s.key, s.value, s.version) for s in states] == [
                    ("user_residence", "南京" if day == 1 else "成都", min(day, 2))
                ]
                if day >= 2:
                    assert states[0].text == "现在住成都。"
            finally:
                await memory.close()

    asyncio.run(exercise())


def test_contradictory_aliases_in_one_event_preserve_the_source_only():
    class Generator:
        async def generate_claims(self, event):
            return [dict(key=k, value=v, text=v, confidence=1)
                    for k, v in (("office", "Paris"), ("current_office", "Lyon"))]

    event = MemoryEvent(MemoryScope("a", session_id="s"), "user.message", "Paris or Lyon")
    extractor = GeneratedTrajectoryClaimExtractor(Generator(), claim_key_aliases={"current_office": "office"})
    result = asyncio.run(extractor.extract_with_report(event))
    assert not result.drafts
    assert [(r.index, r.reason) for r in result.diagnostic.rejections] == [
        (0, "ambiguous_claim_key"), (1, "ambiguous_claim_key"),
    ]
    for mapping in ({"x": "y", "y": "x"}, {"x": "atom:city"}):
        with pytest.raises(ValueError, match="claim_key_aliases"):
            GeneratedTrajectoryClaimExtractor(Generator(), claim_key_aliases=mapping)
