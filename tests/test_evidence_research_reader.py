"""Bounded real reader transport adapter, with an offline fake provider only."""

import asyncio
import json

import pytest

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_research import EvidenceRequirement, QueryContract
from agent_memory.retrieval.evidence_research_adapters import sqlite_research
from agent_memory.retrieval.evidence_research_reader import (
    BoundedJsonResearchReader,
    BoundedJsonPremiseVerifier,
    ResearchModelReply,
)


def test_json_adapter_calls_once_with_reserved_prompt_and_reports_host_usage(tmp_path):
    async def run():
        scope, path = MemoryScope("reader", session_id="a"), tmp_path / "memory.db"
        async with AgentMemory.local(path, scope=scope) as memory:
            await memory.remember("Orchid owner is Lina.")
        seen = []

        async def transport(prompt, allowance):
            seen.append(allowance)
            payload = json.loads(prompt.split("INPUT_JSON=", 1)[1])
            key = payload["evidence"][0]["key"]
            return ResearchModelReply(
                json.dumps(
                    {
                        "answer": "Lina",
                        "supports": [{"requirement_id": "owner", "evidence_keys": [key]}],
                        "gaps": [],
                    }
                ),
                150,
                50,
            )

        reader = BoundedJsonResearchReader(transport)
        async with sqlite_research(path, reader) as loop:
            result = await loop.answer(
                QueryContract(
                    MemoryQuery(scope, "orchid"), (EvidenceRequirement("owner", "orchid"),)
                )
            )
        assert result.status == "answered" and len(seen) == 1
        assert result.model_calls == 1 and result.unknown_model_usage_calls == 0
        assert result.known_input_tokens == 150 and result.known_output_tokens == 50
        assert result.reservation_basis == "utf8_input_bytes_plus_output_token_cap"

    asyncio.run(run())


@pytest.mark.parametrize("attack", ["scope", "duplicate", "output_tokens", "body", "failure", "empty"])
def test_bad_model_response_or_provider_failure_never_retries_and_retains_reservation(
    tmp_path, attack
):
    async def run():
        seen = []

        async def transport(prompt, allowance):
            seen.append(allowance)
            if attack == "failure":
                raise RuntimeError("provider rejected")
            if attack == "empty":
                return ResearchModelReply("", 1, 1)
            if attack == "duplicate":
                return ResearchModelReply('{"answer":"","answer":"x","supports":[],"gaps":[]}')
            if attack == "output_tokens":
                return ResearchModelReply(
                    '{"answer":"","supports":[],"gaps":[]}', 1, allowance.max_output_tokens + 1
                )
            if attack == "body":
                return ResearchModelReply("x" * (allowance.max_output_tokens * 4 + 1))
            return ResearchModelReply('{"answer":"","supports":[],"gaps":[],"scope":"foreign"}')

        async with sqlite_research(
            tmp_path / "memory.db", BoundedJsonResearchReader(transport)
        ) as loop:
            result = await loop.answer(
                QueryContract(
                    MemoryQuery(MemoryScope("reader"), "empty"),
                    (EvidenceRequirement("fact", "empty"),),
                )
            )
        assert result.status == "partial" and result.answer is None
        assert result.reason == "callback_failed" and len(seen) == 1
        assert result.model_call_reservations == 1 and result.unknown_model_usage_calls == 1
        assert result.reserved_tokens > 0

    asyncio.run(run())


@pytest.mark.parametrize("state", ["supported", "conflict"])
def test_premise_model_adapter_in_native_loop(tmp_path, state):
    async def run():
        scope, path = MemoryScope("premise", session_id="a"), tmp_path / "memory.db"
        async with AgentMemory.local(path, scope=scope) as memory:
            await memory.remember("Orchid owner is Lina.")
        seen = []

        async def read_transport(prompt, allowance):
            payload = json.loads(prompt.split("INPUT_JSON=", 1)[1])
            return ResearchModelReply(json.dumps({
                "answer": "Lina" if state == "supported" else "Bob",
                "supports": [{"requirement_id": "owner",
                              "evidence_keys": [payload["evidence"][0]["key"]]}],
                "gaps": [],
            }), 150, 50)

        async def verify_transport(prompt, allowance):
            seen.append(allowance)
            payload = json.loads(prompt.split("INPUT_JSON=", 1)[1])
            assert payload["proposal"]["answer"] == ("Lina" if state == "supported" else "Bob")
            assert "Lina" in payload["evidence"][0]["text"]
            return ResearchModelReply(json.dumps({"dispositions": [{
                "requirement_id": "owner", "state": state,
                "evidence_keys": [payload["evidence"][0]["key"]],
            }]}), 180, 60, "stop")

        verifier = BoundedJsonPremiseVerifier(verify_transport, count_prompt_tokens=lambda _: 180)
        async with sqlite_research(path, BoundedJsonResearchReader(read_transport),
                                   premise_verifier=verifier) as loop:
            from agent_memory.retrieval.evidence_research import ResearchLimits
            result = await loop.answer(QueryContract(
                MemoryQuery(scope, "orchid"),
                (EvidenceRequirement("owner", "orchid"),),
                limits=ResearchLimits(max_rounds=1),
            ))
        assert len(seen) == 1
        assert result.model_calls == 2 and result.model_call_reservations == 2
        assert result.known_input_tokens == 330 and result.known_output_tokens == 110
        assert result.entailment_verified is False
        if state == "supported":
            assert result.status == "answered" and result.answer == "Lina"
        else:
            assert result.status == "partial" and result.answer is None

    asyncio.run(run())


@pytest.mark.parametrize("failure", [
    "length", "missing_finish", "receipt", "duplicate", "foreign", "incomplete", "preflight",
])
def test_premise_model_adapter_fails_closed(tmp_path, failure):
    async def run():
        from agent_memory.retrieval.evidence_research import EvidenceUse, ReaderAssessment

        scope, path = MemoryScope("premise", session_id="a"), tmp_path / "memory.db"
        async with AgentMemory.local(path, scope=scope) as memory:
            await memory.remember("Orchid owner is Lina.")
        seen = []

        async def reader(c, records, allowance):
            return ReaderAssessment("Lina", (EvidenceUse("owner", (records[0].key,)),))

        async def transport(prompt, allowance):
            seen.append(allowance)
            payload = json.loads(prompt.split("INPUT_JSON=", 1)[1])
            row = {"requirement_id": "owner", "state": "supported",
                   "evidence_keys": [payload["evidence"][0]["key"]]}
            if failure == "foreign":
                row["evidence_keys"] = ["not-delivered"]
            rows = [] if failure == "incomplete" else [row, row] if failure == "duplicate" else [row]
            return ResearchModelReply(
                json.dumps({"dispositions": rows}),
                179 if failure == "receipt" else 180, 60,
                "length" if failure == "length" else None if failure == "missing_finish" else "stop",
            )

        verifier = BoundedJsonPremiseVerifier(
            transport, count_prompt_tokens=lambda _: 10**6 if failure == "preflight" else 180,
        )
        async with sqlite_research(path, reader, premise_verifier=verifier) as loop:
            result = await loop.answer(QueryContract(
                MemoryQuery(scope, "orchid"),
                (EvidenceRequirement("owner", "orchid"),),
            ))
        assert result.status == "partial" and result.answer is None and result.evidence == ()
        assert result.reason == "callback_failed"
        assert len(seen) == (0 if failure == "preflight" else 1)

    asyncio.run(run())


@pytest.mark.parametrize("case", [
    "stop", "length", "missing_finish", "input_mismatch", "missing_input",
    "missing_output", "zero_output", "invalid_json", "preflight",
])
def test_strict_reader_receipts_in_native_loop(tmp_path, case):
    async def run():
        scope, path = MemoryScope("reader", session_id="a"), tmp_path / "memory.db"
        async with AgentMemory.local(path, scope=scope) as memory:
            await memory.remember("Orchid owner is Lina.")
        calls, receipts = [], []

        async def transport(prompt, allowance):
            calls.append(allowance.call_id)
            payload = json.loads(prompt.split("INPUT_JSON=", 1)[1])
            answer = json.dumps({
                "answer": "Lina",
                "supports": [{"requirement_id": "owner",
                              "evidence_keys": [payload["evidence"][0]["key"]]}],
                "gaps": [],
            })
            if case == "invalid_json":
                answer = "not-json"
            return ResearchModelReply(
                answer,
                None if case == "missing_input" else 149 if case == "input_mismatch" else 150,
                None if case == "missing_output" else 0 if case == "zero_output" else 50,
                "length" if case == "length" else None if case == "missing_finish" else "stop",
            )

        reader = BoundedJsonResearchReader(
            transport, strict_receipts=True,
            count_prompt_tokens=lambda _: 10**6 if case == "preflight" else 150,
            receipt_observer=lambda *receipt: receipts.append(receipt),
        )
        async with sqlite_research(path, reader) as loop:
            result = await loop.answer(QueryContract(
                MemoryQuery(scope, "orchid"),
                (EvidenceRequirement("owner", "orchid"),),
            ))
        if case == "preflight":
            assert not calls and not receipts
        else:
            assert len(calls) == len(receipts) == 1
            assert receipts[0] == (
                calls[0],
                None if case == "missing_input" else 149 if case == "input_mismatch" else 150,
                None if case == "missing_output" else 0 if case == "zero_output" else 50,
                "length" if case == "length" else None if case == "missing_finish" else "stop",
            )
        if case == "stop":
            assert result.status == "answered" and result.answer == "Lina"
            assert result.known_input_tokens == 150 and result.known_output_tokens == 50
        else:
            assert result.status == "partial" and result.answer is None
            assert result.reason == "callback_failed"
            assert result.model_call_reservations == 1
            assert result.unknown_model_usage_calls == 1

    asyncio.run(run())


def test_strict_reader_requires_counter_and_observer():
    async def transport(prompt, allowance):
        raise AssertionError("constructor must not dispatch")

    with pytest.raises(ValueError, match="strict_reader_requires_counter_and_observer"):
        BoundedJsonResearchReader(transport, strict_receipts=True)
    with pytest.raises(ValueError, match="strict_reader_requires_counter_and_observer"):
        BoundedJsonResearchReader(
            transport, strict_receipts=True, count_prompt_tokens=lambda _: 150,
        )
