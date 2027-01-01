"""Host-only replay of an independently pinned deletion journal into an offline backup."""

import hmac
from contextlib import asynccontextmanager
from hashlib import sha256

from ..domain import ForgetMode, ForgetRequest, MemoryScope, canonical_json, utc_now
from .refresh_schedule_contract import CONTRACT as SCHEDULER_CONTRACT
from .refresh_schedule_contract import stamp
from .retention import DurableReceiver, RetentionError, _identity, _time

MAX_ENTRIES = 4096
MAX_BYTES = 2_000_000


def digest(value):
    return sha256(canonical_json(value).encode()).hexdigest()


def checked_entries(entries, head, epoch):
    if (
        type(head) is not int or not 0 <= head <= MAX_ENTRIES
        or type(epoch) is not int or epoch < 0
        or not isinstance(entries, list) or len(entries) != head
    ):
        raise RetentionError("purge_restore_history_unavailable")
    generation = 0
    for cursor, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or set(entry) != {
            "cursor", "source_event_id", "epoch", "all_in_scope", "mode"
        }:
            raise RetentionError("purge_restore_history_unavailable")
        if entry["all_in_scope"] is True:
            generation += 1
        if (
            type(entry["cursor"]) is not int or entry["cursor"] != cursor
            or type(entry["epoch"]) is not int or entry["epoch"] != generation
            or type(entry["all_in_scope"]) is not bool
            or not isinstance(entry["mode"], str)
            or entry["mode"] not in {ForgetMode.ERASE.value, ForgetMode.ARCHIVE.value}
            or not isinstance(entry["source_event_id"], str)
            or (entry["all_in_scope"] and entry["source_event_id"] != "")
        ):
            raise RetentionError("purge_restore_history_unavailable")
        if not entry["all_in_scope"]:
            _identity(entry["source_event_id"])
    if epoch != generation:
        raise RetentionError("purge_restore_history_unavailable")
    return entries


async def read_journal(uow, scope):
    head, epoch = await uow.purge_head(scope), await uow.retention_epoch(scope)
    if type(head) is not int or not 0 <= head <= MAX_ENTRIES:
        raise RetentionError("purge_restore_capacity")
    entries = []
    while len(entries) < head:
        page = await uow.purge_page(scope, len(entries), min(128, head - len(entries)))
        if len(page) != min(128, head - len(entries)):
            raise RetentionError("purge_restore_history_unavailable")
        entries.extend(page)
    return checked_entries(entries, head, epoch), epoch


async def scheduler_clock_floor(uow, scope):
    contract = getattr(uow, "refresh_scheduler_contract", None)
    if contract is None:
        return None
    if contract != SCHEDULER_CONTRACT or any(not callable(getattr(uow, name, None)) for name in (
        "refresh_scheduler_clock", "refresh_scheduler_observe_clock",
    )):
        raise RetentionError("purge_restore_scheduler_unsupported")
    return await uow.refresh_scheduler_clock(scope)


async def restore_clock_floor(uow, scope, checkpoint):
    current = await scheduler_clock_floor(uow, scope)
    floor = checkpoint.get("scheduler_clock_floor")
    if floor is None:
        if current is not None:
            raise RetentionError("purge_restore_scheduler_clock_missing")
        return
    if getattr(uow, "refresh_scheduler_contract", None) != SCHEDULER_CONTRACT:
        raise RetentionError("purge_restore_scheduler_unsupported")
    # The independently pinned, signed checkpoint is the authority. A newer
    # local floor is retained; a content backup can never lower it through replay.
    await uow.refresh_scheduler_observe_clock(scope, now=floor)


class PurgeRestore:
    """Caller keeps the restored database offline until replay commits and is verified.

    The latest checkpoint must come from trusted storage outside the content backup.
    HMAC proves provenance/integrity, while that independent pin proves freshness.
    A configured scheduler adds a content-free UTC clock floor to the signed /2
    checkpoint. Restore must pin the latest checkpoint independently, including
    when upgrading an old backup without scheduler tables. Legacy /1 journals
    remain usable only when no scheduler clock has yet been observed locally.
    For growing journals, export_stream/replay_stream use bounded JSONL pages
    and a signed /3 checkpoint without the legacy aggregate capacity limits.
    RestoreReadiness binds a replay receipt to the serving and worker entry points.
    """

    def __init__(self, repository, scope, *, authority_id, secret, actor, clock=utc_now):
        if not isinstance(scope, MemoryScope):
            raise TypeError("expected exact MemoryScope")
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("journal integrity key must contain at least 32 bytes")
        self.repository, self.scope = repository, scope
        self.authority_id, self.actor = _identity(authority_id), _identity(actor)
        self.secret, self.clock = secret, clock

    async def _open(self, uow):
        await DurableReceiver._check_support(uow, self.scope)
        if any(not callable(getattr(uow, name, None)) for name in (
            "purge_head", "purge_page", "purge_import", "purge_restore_get",
            "purge_restore_put", "purge_restore_count", "forget_for_restore",
        )):
            raise RetentionError("purge_restore_unsupported")

    def _sign(self, body):
        return hmac.new(self.secret, canonical_json(body).encode(), sha256).hexdigest()

    async def export(self):
        """Export legacy /1-/2 JSON (4,096 entries); use export_stream for growth."""
        async with self.repository.unit_of_work() as uow:
            await self._open(uow)
            entries, epoch = await read_journal(uow, self.scope)
            checkpoint = {
                "schema": "purge-restore-checkpoint/1",
                "authority_id": self.authority_id,
                "scope_key": self.scope.partition_key(),
                "head": len(entries), "scope_epoch": epoch,
                "entries_sha256": digest(entries),
            }
            floor = await scheduler_clock_floor(uow, self.scope)
            version = 2 if floor is not None else 1
            if floor is not None:
                checkpoint.update(
                    schema="purge-restore-checkpoint/2", scheduler_clock_floor=floor
                )
            body = {"schema": f"purge-restore-journal/{version}", "checkpoint": checkpoint,
                    "entries": entries}
            snapshot = {**body, "signature": self._sign(body)}
            if len(canonical_json(snapshot).encode()) > MAX_BYTES:
                raise RetentionError("purge_restore_capacity")
            return snapshot

    async def export_stream(self, destination):
        """Write a complete binary JSONL journal with bounded memory, returning its pin.

        The host must finish durable storage of the output before publishing the
        returned checkpoint outside the content backup. Output is not complete
        on an exception. Keep this offline maintenance stream on trusted storage.
        """
        from .purge_restore_stream import (
            CHECKPOINT_SCHEMA,
            STREAM_SCHEMA,
            JournalCheck,
            journal_pages,
            write_frame,
        )

        async with self.repository.unit_of_work() as uow:
            await self._open(uow)
            head, epoch = await uow.purge_head(self.scope), await uow.retention_epoch(self.scope)
            check = JournalCheck()
            async for page in journal_pages(uow, self.scope, head, epoch):
                check.page(page, len(page))
            checkpoint = {
                "schema": CHECKPOINT_SCHEMA, "authority_id": self.authority_id,
                "scope_key": self.scope.partition_key(), "head": head, "scope_epoch": epoch,
                "entries_sha256": check.finish(head, epoch),
                "scheduler_clock_floor": await scheduler_clock_floor(uow, self.scope),
            }
            body = {"schema": STREAM_SCHEMA, "checkpoint": checkpoint}
            write_frame(destination, {**body, "signature": self._sign(body)})
            # The scope lock spans both passes, so the manifest and every page
            # refer to the same journal. Verify again for custom backend faults.
            check = JournalCheck()
            async for page in journal_pages(uow, self.scope, head, epoch):
                check.page(page, len(page))
                write_frame(destination, page)
            if (await uow.purge_head(self.scope) != head
                    or await uow.retention_epoch(self.scope) != epoch
                    or check.finish(head, epoch) != checkpoint["entries_sha256"]):
                raise RetentionError("purge_restore_history_conflict")
            destination.flush()
            return checkpoint

    def _verify_stream_manifest(self, manifest, expected_checkpoint):
        from .purge_restore_stream import CHECKPOINT_SCHEMA, STREAM_SCHEMA, check_position

        if (not isinstance(manifest, dict)
                or set(manifest) != {"schema", "checkpoint", "signature"}
                or manifest["schema"] != STREAM_SCHEMA):
            raise RetentionError("purge_restore_snapshot_invalid")
        checkpoint = manifest["checkpoint"]
        if (not isinstance(checkpoint, dict) or set(checkpoint) != {
            "schema", "authority_id", "scope_key", "head", "scope_epoch",
            "entries_sha256", "scheduler_clock_floor",
        } or checkpoint["schema"] != CHECKPOINT_SCHEMA):
            raise RetentionError("purge_restore_snapshot_invalid")
        check_position(checkpoint["head"], checkpoint["scope_epoch"])
        floor = checkpoint["scheduler_clock_floor"]
        if floor is not None:
            try:
                if not isinstance(floor, str) or stamp(floor) != floor:
                    raise ValueError("invalid scheduler clock floor")
            except (TypeError, ValueError) as error:
                raise RetentionError("purge_restore_snapshot_invalid") from error
        if (checkpoint["authority_id"] != self.authority_id
                or checkpoint["scope_key"] != self.scope.partition_key()):
            raise RetentionError("purge_restore_authority_mismatch")
        if checkpoint != expected_checkpoint:
            raise RetentionError("purge_restore_checkpoint_mismatch")
        body = {key: manifest[key] for key in ("schema", "checkpoint")}
        signature = manifest["signature"]
        if (not isinstance(signature, str) or len(signature) != 64
                or any(c not in "0123456789abcdef" for c in signature)
                or not hmac.compare_digest(signature, self._sign(body))):
            raise RetentionError("purge_restore_integrity_unavailable")
        return checkpoint

    async def replay_stream(
        self, source, *, expected_checkpoint, restore_id, reason, transaction_guard=None,
    ):
        """Verify the *whole* stream, then replay atomically into an offline backup.

        Only bounded frames enter memory. A private temporary file isolates the
        verified input from caller mutation. Temporary disk and transaction/WAL
        space grow with history; failures leave the backup unpromoted and roll
        back any replay. Even an idempotent receipt requires full verification.
        """
        import asyncio
        from tempfile import TemporaryFile

        from .purge_restore_stream import (
            PAGE_ENTRIES,
            JournalCheck,
            copy_checkpoint,
            read_frame,
            write_frame,
        )

        _identity(restore_id)
        _identity(reason)
        pinned = copy_checkpoint(expected_checkpoint)
        checkpoint = self._verify_stream_manifest(read_frame(source), pinned)
        head, epoch = checkpoint["head"], checkpoint["scope_epoch"]
        with TemporaryFile(mode="w+b") as verified:
            check = JournalCheck()
            while check.cursor < head:
                page = read_frame(source)
                check.page(page, min(PAGE_ENTRIES, head - check.cursor))
                write_frame(verified, page)
                await asyncio.sleep(0)
            if (source.read(1) != b""
                    or check.finish(head, epoch) != checkpoint["entries_sha256"]):
                raise RetentionError("purge_restore_integrity_unavailable")
            verified.seek(0)
            return await self._replay_verified_stream(
                verified, checkpoint, restore_id, reason, transaction_guard,
            )

    @asynccontextmanager
    async def _replay_transaction(self, guard):
        async with self.repository.unit_of_work() as uow:
            if guard is not None:
                await guard(uow)
            yield uow
            # Generation and external pins are rechecked while an early return
            # (including a duplicate receipt) can still be rolled back.
            if guard is not None:
                await guard(uow)

    async def _replay_verified_stream(
        self, verified, checkpoint, restore_id, reason, transaction_guard=None,
    ):
        from .purge_restore_stream import JournalCheck, check_position, journal_pages, read_frame

        operation = "purge-restore:" + digest([self.scope.partition_key(), restore_id])
        contract = digest([checkpoint, self.actor, reason])
        head, epoch = checkpoint["head"], checkpoint["scope_epoch"]
        async with self._replay_transaction(transaction_guard) as uow:
            await self._open(uow)
            local_head = await uow.purge_head(self.scope)
            local_epoch = await uow.retention_epoch(self.scope)
            check_position(local_head, local_epoch)
            if local_head > head or local_epoch > epoch:
                raise RetentionError("purge_restore_history_conflict")
            local = JournalCheck()
            async for page in journal_pages(uow, self.scope, local_head, local_epoch):
                local.page(page, len(page))
            local_hash = local.finish(local_head, local_epoch)
            existing = await uow.purge_restore_get(self.scope, operation)
            if existing is not None:
                if existing["contract_sha256"] != contract:
                    raise RetentionError("purge_restore_idempotency_conflict")
                if (local_head != head or local_epoch != epoch
                        or local_hash != checkpoint["entries_sha256"]):
                    raise RetentionError("purge_restore_history_conflict")
                await restore_clock_floor(uow, self.scope, checkpoint)
                return existing
            if await uow.purge_restore_count(self.scope) >= 1000:
                raise RetentionError("purge_restore_capacity")
            prefix = JournalCheck()
            counts = {"events": 0, "claims": 0, "artifacts": 0}
            cursor = 0
            while cursor < head:
                for entry in read_frame(verified):
                    cursor = entry["cursor"]
                    if cursor <= local_head:
                        prefix.page([entry], 1)
                        continue
                    if cursor == local_head + 1:
                        if prefix.finish(local_head, local_epoch) != local_hash:
                            raise RetentionError("purge_restore_history_conflict")
                    result = await uow.forget_for_restore(ForgetRequest(
                        self.scope,
                        memory_ids=() if entry["all_in_scope"] else (entry["source_event_id"],),
                        all_in_scope=entry["all_in_scope"], mode=ForgetMode(entry["mode"]),
                    ))
                    if await uow.retention_epoch(self.scope) != entry["epoch"]:
                        raise RetentionError("purge_restore_history_conflict")
                    await uow.purge_import(self.scope, entry)
                    for name in counts:
                        counts[name] += getattr(result, "affected_" + name)
            if prefix.finish(local_head, local_epoch) != local_hash:
                raise RetentionError("purge_restore_history_conflict")
            await restore_clock_floor(uow, self.scope, checkpoint)
            final = JournalCheck()
            async for page in journal_pages(uow, self.scope, head, epoch):
                final.page(page, len(page))
            if (await uow.purge_head(self.scope) != head
                    or await uow.retention_epoch(self.scope) != epoch
                    or final.finish(head, epoch) != checkpoint["entries_sha256"]):
                raise RetentionError("purge_restore_history_conflict")
            receipt = {
                "schema": "purge-restore-receipt/1", "id": operation,
                "checkpoint": checkpoint, "contract_sha256": contract,
                "actor": self.actor, "reason": reason, "from_cursor": local_head,
                "replayed_entries": head - local_head, "affected": counts,
                "committed_at": _time(self.clock()).isoformat(), "state": "replayed",
            }
            await uow.purge_restore_put(self.scope, operation, receipt)
            return receipt

    def _verify(self, snapshot, expected_checkpoint):
        # Copy JSON before awaiting: caller-owned mutable input cannot change the checked contract.
        import json

        try:
            raw = canonical_json(snapshot).encode()
            if len(raw) > MAX_BYTES:
                raise RetentionError("purge_restore_capacity")
            snapshot = json.loads(raw)
        except (TypeError, ValueError) as error:
            raise RetentionError("purge_restore_snapshot_invalid") from error
        if not isinstance(snapshot, dict) or set(snapshot) != {
            "schema", "checkpoint", "entries", "signature"
        } or snapshot["schema"] not in {"purge-restore-journal/1", "purge-restore-journal/2"}:
            raise RetentionError("purge_restore_snapshot_invalid")
        checkpoint = snapshot["checkpoint"]
        version = 2 if snapshot["schema"] == "purge-restore-journal/2" else 1
        fields = {"schema", "authority_id", "scope_key", "head", "scope_epoch", "entries_sha256"}
        if version == 2:
            fields.add("scheduler_clock_floor")
        if not isinstance(checkpoint, dict) or set(checkpoint) != fields or (
            checkpoint["schema"] != f"purge-restore-checkpoint/{version}"
        ):
            raise RetentionError("purge_restore_snapshot_invalid")
        if version == 2:
            try:
                floor = checkpoint["scheduler_clock_floor"]
                if not isinstance(floor, str) or stamp(floor) != floor:
                    raise ValueError("invalid scheduler clock floor")
            except (TypeError, ValueError) as error:
                raise RetentionError("purge_restore_snapshot_invalid") from error
        if (checkpoint["authority_id"] != self.authority_id
                or checkpoint["scope_key"] != self.scope.partition_key()):
            raise RetentionError("purge_restore_authority_mismatch")
        if expected_checkpoint != checkpoint:
            raise RetentionError("purge_restore_checkpoint_mismatch")
        body = {k: snapshot[k] for k in ("schema", "checkpoint", "entries")}
        if (
            not isinstance(snapshot["signature"], str)
            or len(snapshot["signature"]) != 64
            or any(c not in "0123456789abcdef" for c in snapshot["signature"])
        ) or not hmac.compare_digest(
            snapshot["signature"], self._sign(body)
        ):
            raise RetentionError("purge_restore_integrity_unavailable")
        checked_entries(snapshot["entries"], checkpoint["head"], checkpoint["scope_epoch"])
        if digest(snapshot["entries"]) != checkpoint["entries_sha256"]:
            raise RetentionError("purge_restore_integrity_unavailable")
        return snapshot

    async def replay(self, snapshot, *, expected_checkpoint, restore_id, reason):
        _identity(restore_id)
        _identity(reason)
        snapshot = self._verify(snapshot, expected_checkpoint)
        checkpoint, entries = snapshot["checkpoint"], snapshot["entries"]
        operation = "purge-restore:" + digest([self.scope.partition_key(), restore_id])
        contract = digest([checkpoint, self.actor, reason])
        async with self.repository.unit_of_work() as uow:
            await self._open(uow)
            local, epoch = await read_journal(uow, self.scope)
            if (len(local) > len(entries) or epoch > checkpoint["scope_epoch"]
                    or local != entries[:len(local)]):
                raise RetentionError("purge_restore_history_conflict")
            await restore_clock_floor(uow, self.scope, checkpoint)
            existing = await uow.purge_restore_get(self.scope, operation)
            if existing is not None:
                if existing["contract_sha256"] != contract:
                    raise RetentionError("purge_restore_idempotency_conflict")
                if local != entries or epoch != checkpoint["scope_epoch"]:
                    raise RetentionError("purge_restore_history_conflict")
                return existing
            if await uow.purge_restore_count(self.scope) >= 1000:
                raise RetentionError("purge_restore_capacity")
            counts = {"events": 0, "claims": 0, "artifacts": 0}
            for entry in entries[len(local):]:
                request = ForgetRequest(
                    self.scope,
                    memory_ids=() if entry["all_in_scope"] else (entry["source_event_id"],),
                    all_in_scope=entry["all_in_scope"], mode=ForgetMode(entry["mode"]),
                )
                result = await uow.forget_for_restore(request)
                if await uow.retention_epoch(self.scope) != entry["epoch"]:
                    raise RetentionError("purge_restore_history_conflict")
                await uow.purge_import(self.scope, entry)
                for name in counts:
                    counts[name] += getattr(result, "affected_" + name)
            final, epoch = await read_journal(uow, self.scope)
            if final != entries or epoch != checkpoint["scope_epoch"]:
                raise RetentionError("purge_restore_history_conflict")
            receipt = {
                "schema": "purge-restore-receipt/1", "id": operation,
                "checkpoint": checkpoint, "contract_sha256": contract,
                "actor": self.actor, "reason": reason,
                "from_cursor": len(local), "replayed_entries": len(entries) - len(local),
                "affected": counts, "committed_at": _time(self.clock()).isoformat(),
                "state": "replayed",
            }
            await uow.purge_restore_put(self.scope, operation, receipt)
            return receipt
