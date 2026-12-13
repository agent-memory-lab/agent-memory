"""Exercise the deployed CLI against a real pre-deletion SQLite backup."""

import asyncio
import io
import json
import os
import sqlite3
import sys
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

import pytest
from agent_memory_mcp import cli
from agent_memory_sdk import MCPMemoryClient, MemoryClientError
from mcp.server import MCPServer

from agent_memory.composition import build_local_kernel
from agent_memory.domain import ForgetMode, ForgetRequest, MemoryEvent, MemoryScope
from agent_memory.operations.purge_restore import PurgeRestore
from agent_memory.operations.restore_readiness import RestoreReadiness
from agent_memory.operations.retention import RetentionError
from agent_memory.operations.sqlite_restore_readiness import SQLiteRestoreReadiness
from agent_memory.sqlite import SQLiteMemoryRepository

SCOPE = MemoryScope("acme", session_id="one")
RECOVERY = ["--restore-recovery-id", "physical-restore-1"]


def operator(repository):
    return PurgeRestore(
        repository, SCOPE, authority_id="authority",
        secret=b"test-only-cli-journal-authentication-32-bytes", actor="operator",
    )


async def restore(directory, *, legacy=False, pending=False):
    path = directory / "restored.db"
    kernel = build_local_kernel(directory / "live.db")
    await kernel.initialize()
    try:
        for event_id in ("removed", "retained"):
            await kernel.ingest_event(
                MemoryEvent(SCOPE, "user.message", f"Orion {event_id}", id=event_id)
            )
        with closing(sqlite3.connect(directory / "live.db")) as source, closing(
            sqlite3.connect(path)
        ) as target:
            source.backup(target)
        await kernel.forget(ForgetRequest(SCOPE, memory_ids=("removed",), mode=ForgetMode.ERASE))
        journal = io.BytesIO()
        pin = await operator(kernel._repository).export_stream(journal)
    finally:
        await kernel.close()

    manifest = directory / "pins.json"
    entry = {"scope": asdict(SCOPE), "checkpoint": pin}
    manifest.write_text(json.dumps({"partitions": [entry]}), encoding="utf-8")
    repository = SQLiteMemoryRepository(path)
    await repository.initialize()
    if legacy:
        gate = RestoreReadiness(lambda: {SCOPE: pin})
    else:
        gate = SQLiteRestoreReadiness(lambda: {SCOPE: pin}, recovery_id=RECOVERY[1])
        await gate.begin(repository)
    journal.seek(0)
    await gate.replay(operator(repository), journal, reason="restore-test")
    if not legacy and not pending:
        await gate.complete(repository)
    return manifest


def arguments(directory):
    return [
        "--database", str(directory / "restored.db"),
        "--tenant-id", SCOPE.tenant_id, "--session-id", SCOPE.session_id,
    ]


def test_stdio_reopens_completed_recovery_and_rechecks_external_pins(tmp_path):
    async def scenario():
        manifest = await restore(tmp_path)
        root = Path(__file__).resolve().parents[3]
        client = MCPMemoryClient.from_stdio(
            sys.executable,
            args=[
                "-m", "agent_memory_mcp.cli", *arguments(tmp_path),
                "--restore-checkpoints", str(manifest), *RECOVERY,
            ],
            env={"PYTHONPATH": os.pathsep.join(
                str(root / path) for path in ("src", "packages/mcp-server/src")
            )},
        )
        async with client:
            bundle = await client.retrieve("Orion")
            assert {s for c in bundle["citations"] for s in c["source_event_ids"]} == {"retained"}
            manifest.unlink()
            with pytest.raises(MemoryClientError) as denied:
                await client.retrieve("Orion")
            assert denied.value.code == "purge_restore_pin_unavailable"
            with pytest.raises(MemoryClientError) as denied:
                await client.ingest("user.message", "must not be written")
            assert denied.value.code == "purge_restore_pin_unavailable"

    asyncio.run(scenario())


@pytest.mark.parametrize("legacy", [True, False])
def test_http_cli_accepts_matching_mode(tmp_path, monkeypatch, legacy):
    manifest = asyncio.run(restore(tmp_path, legacy=legacy))
    monkeypatch.setenv("AGENT_MEMORY_GATEWAY_SECRET", "a" * 64)
    monkeypatch.setattr(sys, "argv", [
        "agent-memory-mcp", "--transport", "streamable-http", *arguments(tmp_path),
        "--restore-checkpoints", str(manifest), *([] if legacy else RECOVERY),
    ])
    served = []
    monkeypatch.setattr(MCPServer, "run", lambda self, **kw: served.append(kw["transport"]))
    cli.main()
    assert served == ["streamable-http"]


def test_id_requires_manifest_before_opening_database(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["agent-memory-mcp", *arguments(tmp_path), *RECOVERY])
    with pytest.raises(SystemExit) as denied:
        cli.main()
    assert denied.value.code == 2
    assert "--restore-recovery-id requires --restore-checkpoints" in capsys.readouterr().err
    assert not (tmp_path / "restored.db").exists()


def test_recovery_rejects_pending_stale_missing_or_legacy_gate(tmp_path, monkeypatch):
    manifest = asyncio.run(restore(tmp_path, pending=True))
    pins = ["--restore-checkpoints", str(manifest)]
    monkeypatch.setattr(cli, "create_server", lambda *a, **kw: pytest.fail("unexpected listener"))

    def denied(flags, error):
        monkeypatch.setattr(sys, "argv", ["agent-memory-mcp", *arguments(tmp_path), *flags])
        with pytest.raises(RetentionError, match=error):
            cli.main()

    denied(pins + RECOVERY, "purge_restore_not_ready")
    gate = SQLiteRestoreReadiness(
        lambda: {SCOPE: json.loads(manifest.read_bytes())["partitions"][0]["checkpoint"]},
        recovery_id=RECOVERY[1],
    )
    asyncio.run(gate.complete(SQLiteMemoryRepository(tmp_path / "restored.db")))
    for flags in ([], pins, [*pins, "--restore-recovery-id", "earlier"]):
        denied(flags, "purge_restore_generation_mismatch")
    entry = json.loads(manifest.read_bytes())["partitions"][0]
    manifest.write_text(json.dumps({"partitions": [entry, entry]}), encoding="utf-8")
    denied(pins + RECOVERY, "purge_restore_pin_unavailable")


def test_explicit_id_cannot_fall_back_to_checkpoint_only(tmp_path, monkeypatch):
    manifest = asyncio.run(restore(tmp_path, legacy=True))
    args = ["agent-memory-mcp", *arguments(tmp_path), "--restore-checkpoints", str(manifest)]
    monkeypatch.setattr(cli, "create_server", lambda *a, **kw: pytest.fail("unexpected listener"))
    monkeypatch.setattr(sys, "argv", args + RECOVERY)
    with pytest.raises(RetentionError, match="purge_restore_not_started"):
        cli.main()
    monkeypatch.setattr(sys, "argv", [*args, "--restore-recovery-id", ""])
    with pytest.raises(SystemExit) as denied:
        cli.main()
    assert denied.value.code == 2
