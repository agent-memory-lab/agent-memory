"""Serving barrier backed by the externally pinned deletion journals of a backup."""

from asyncio import current_task
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar

from ..domain import MemoryScope
from .purge_restore import digest, scheduler_clock_floor
from .purge_restore_stream import CHECKPOINT_SCHEMA, JournalCheck, copy_checkpoint, journal_pages
from .retention import DurableReceiver, RetentionError


class RestoreReadiness:
    """The host supplies all writer partitions, including inherited evidence sources.

    The pin reader must return a fresh atomic manifest from outside the restored
    content store. Replay and readiness use the same checkpoint-derived restore ID.
    """

    def __init__(self, latest: Callable[[], Mapping[MemoryScope, dict]]):
        if not callable(latest):
            raise ValueError("restore readiness requires a trusted checkpoint reader")
        self._latest = latest
        self._verified = (None, {})
        self._active = ContextVar("restore_readiness_access", default=None)

    @staticmethod
    def restore_id(checkpoint):
        return "serve-" + digest(checkpoint)

    def _manifest(self):
        try:
            manifest = {scope: copy_checkpoint(pin) for scope, pin in self._latest().items()}
            if not manifest or any(
                not isinstance(scope, MemoryScope)
                or not isinstance(pin, dict)
                or pin.get("scope_key") != scope.partition_key()
                or pin.get("schema") != CHECKPOINT_SCHEMA
                for scope, pin in manifest.items()
            ):
                raise ValueError("invalid checkpoint manifest")
            return manifest
        except Exception as error:
            raise RetentionError("purge_restore_pin_unavailable") from error

    @staticmethod
    def _fingerprint(manifest):
        return digest({scope.partition_key(): pin for scope, pin in manifest.items()})

    def confirm(self, fingerprint):
        if self._fingerprint(self._manifest()) != fingerprint:
            raise RetentionError("purge_restore_pin_changed")

    async def verify(self, repository, scope=None):
        manifest = self._manifest()
        if scope is not None and scope not in manifest:
            raise RetentionError("purge_restore_scope_not_served")
        fingerprint = self._fingerprint(manifest)
        active = self._active.get()
        if active and active[:2] == (current_task(), repository) and active[2] != fingerprint:
            raise RetentionError("purge_restore_pin_changed")
        verified_repository, previous = self._verified
        if verified_repository is not repository:
            previous = {}
        verified = {}
        async with repository.unit_of_work() as uow:
            # Fixed lock order when different readers cover overlapping partitions.
            for owner, pin in sorted(manifest.items(), key=lambda item: item[0].partition_key()):
                await DurableReceiver._check_support(uow, owner)
                operation = "purge-restore:" + digest([owner.partition_key(), self.restore_id(pin)])
                receipt = await uow.purge_restore_get(owner, operation)
                if (
                    not receipt
                    or receipt.get("schema") != "purge-restore-receipt/1"
                    or receipt.get("state") != "replayed"
                    or receipt.get("checkpoint") != pin
                    or receipt.get("id") != operation
                ):
                    raise RetentionError("purge_restore_not_ready")
                head, epoch = await uow.purge_head(owner), await uow.retention_epoch(owner)
                if (head, epoch) != (pin["head"], pin["scope_epoch"]):
                    raise RetentionError("purge_restore_position_changed")
                read_revision = getattr(uow, "purge_journal_revision", None)
                revision = await read_revision(owner) if read_revision else None
                signature = (revision, pin["entries_sha256"], head, epoch)
                if revision is None or previous.get(owner) != signature:
                    check = JournalCheck()
                    async for _ in journal_pages(uow, owner, head, epoch, check=check):
                        pass
                    if check.finish(head, epoch) != pin["entries_sha256"]:
                        raise RetentionError("purge_restore_history_conflict")
                    if revision is not None and await read_revision(owner) != revision:
                        raise RetentionError("purge_restore_position_changed")
                if revision is not None:
                    verified[owner] = signature
                floor = pin["scheduler_clock_floor"]
                if floor and (await scheduler_clock_floor(uow, owner) or "") < floor:
                    raise RetentionError("purge_restore_clock_regressed")
        self.confirm(fingerprint)
        self._verified = (repository, verified)
        return fingerprint

    @contextmanager
    def delivery_pin(self, repository, fingerprint):
        active = self._active.get()
        owner = (current_task(), repository)
        if active and active[:2] == owner and active[2] != fingerprint:
            raise RetentionError("purge_restore_pin_changed")
        token = self._active.set((*owner, fingerprint))
        try:
            yield
            self.confirm(fingerprint)
        finally:
            self._active.reset(token)

    @asynccontextmanager
    async def forwarding_read(self, repository, scope):
        # The native kernel read inside this transport envelope checks local authority.
        manifest = self._manifest()
        if scope not in manifest:
            raise RetentionError("purge_restore_scope_not_served")
        with self.delivery_pin(repository, self._fingerprint(manifest)):
            yield

    @asynccontextmanager
    async def access(self, repository, scope=None):
        fingerprint = await self.verify(repository, scope)
        with self.delivery_pin(repository, fingerprint):
            yield

    async def replay(self, operator, source, *, reason):
        manifest = self._manifest()
        pin = manifest.get(operator.scope)
        if pin is None:
            raise RetentionError("purge_restore_scope_not_served")
        receipt = await operator.replay_stream(
            source, expected_checkpoint=pin, restore_id=self.restore_id(pin), reason=reason
        )
        self.confirm(self._fingerprint(manifest))
        return receipt
