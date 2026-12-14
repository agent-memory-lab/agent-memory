"""Serving barrier backed by the externally pinned deletion journals of a backup."""

from asyncio import current_task
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager, contextmanager, nullcontext
from contextvars import ContextVar
from typing import NamedTuple

from ..domain import MemoryScope
from .purge_restore import digest, scheduler_clock_floor
from .purge_restore_stream import CHECKPOINT_SCHEMA, JournalCheck, copy_checkpoint, journal_pages
from .retention import DurableReceiver, RetentionError, _identity


class _Access(NamedTuple):
    repository: object
    generation: str | None
    state: object
    gate: object


_native_access = ContextVar("native_restore_access", default=())


# Core tables whose partition remains authoritative even when events are empty.
# Backend-specific registrations are added by the respective storage module.
PARTITION_TABLES = (
    "events", "claims", "state_deltas", "artifacts", "evolution_records", "proposals",
    "claim_observations", "claim_versions", "admission_records",
    "admission_versions", "admission_tombstones", "retention_epochs", "retention_entries",
    "retention_producers", "retention_heads", "retention_purge_heads", "retention_purges",
    "retention_delivery", "index_jobs", "index_documents", "resource_refresh", "index_recovery",
    "retention_purge_restores", "derived_entries", "derived_dependencies", "derived_atom_headers",
    "memory_tombstones", "refresh_schedule_due", "refresh_schedule_reservations",
    "derived_project_routes", "consolidation_outbox", "retention_purge_revisions",
)


def validate_generation(state, generation, *, ready=True):
    if state is None:
        if generation is not None:
            raise RetentionError("purge_restore_not_started")
        return None
    if generation is None or state[0] != generation:
        raise RetentionError("purge_restore_generation_mismatch")
    if ready and state[1] != "ready":
        raise RetentionError("purge_restore_not_ready")
    return state


def _frame(repository):
    return next((f for f in reversed(_native_access.get()) if f.repository is repository), None)


async def native_restore_fence(repository, uow):
    """Recheck the captured generation inside the caller's native write transaction."""
    if getattr(repository, "guard_restore_state", None) is None:
        return
    frame = _frame(repository)
    fence = getattr(repository, "fence_restore_state", None)
    if fence is None:
        raise RetentionError("purge_restore_native_contract_missing")
    await fence(uow, frame.generation if frame else None)


@asynccontextmanager
async def serving_write(repository):
    """Pin the generation under the write lock and the external manifest before commit."""
    frame = _frame(repository)
    async with repository.unit_of_work() as uow:
        await native_restore_fence(repository, uow)
        yield uow
        if frame and isinstance(frame.gate, RestoreReadiness):
            frame.gate.confirm_active(repository)


@asynccontextmanager
async def native_restore_access(repository, gate):
    """A persisted native restore barrier cannot be disabled by omitting the gate."""
    guard = getattr(repository, "guard_restore_state", None)
    if guard is None:
        yield
        return
    resolve = getattr(repository, "restore_generation", None)
    if resolve is None:
        raise RetentionError("purge_restore_native_contract_missing")
    generation = resolve(gate)
    active = _native_access.get()
    previous = _frame(repository)
    if previous is not None and previous.generation != generation:
        raise RetentionError("purge_restore_generation_mismatch")
    before = await guard(generation)
    if previous is not None and previous.state != before:
        raise RetentionError("purge_restore_generation_mismatch")
    token = _native_access.set((*active, _Access(repository, generation, before, gate)))
    try:
        yield
        if await guard(generation) != before:
            raise RetentionError("purge_restore_generation_mismatch")
    finally:
        _native_access.reset(token)


@asynccontextmanager
async def serving_access(repository, gate, scope=None, *, forwarding=False):
    """Open one native boundary, including for an absent or checkpoint-only gate."""
    # Physical recovery gates guard their own direct callers as well.
    if isinstance(gate, NativeRestoreReadiness):
        async with gate.access(repository, scope):
            yield gate
        return
    async with native_restore_access(repository, gate):
        access = nullcontext()
        if gate is not None:
            access = (gate.forwarding_read if forwarding else gate.access)(repository, scope)
        async with access:
            yield gate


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

    def require_partitions(self, keys):
        """Validate inherited ranges before materializing new empty partitions."""
        if not set(keys).issubset(s.partition_key() for s in self._manifest()):
            raise RetentionError("purge_restore_partition_not_pinned")

    def confirm_active(self, repository):
        """Recheck the original external pin while a serving transaction can roll back."""
        active = self._active.get()
        if not active or active[:2] != (current_task(), repository):
            raise RetentionError("purge_restore_pin_unavailable")
        self.confirm(active[2])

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
        async with repository.unit_of_work() as uow:
            await self._generation(repository, uow, ready=True)
            verified = await self._verify_manifest(uow, manifest, previous)
        self.confirm(fingerprint)
        self._verified = (repository, verified)
        return fingerprint

    async def _verify_manifest(self, uow, manifest, previous):
        """Verify in the caller's transaction, also used by native restore promotion."""
        verified = {}
        # PostgreSQL fences admissions by namespace, not by the hashed partition
        # key. Order namespaces first so overlapping manifests cannot invert
        # their locks through different partitions of the same namespace.
        ordered = sorted(manifest.items(), key=lambda item: (
            item[0].tenant_id, item[0].namespace, item[0].partition_key(),
        ))
        # Take every namespace before touching the shared scheduler clock. A
        # scheduler in a different namespace must never wait behind our clock
        # lock while we are still waiting for its namespace.
        for owner, _ in ordered:
            await DurableReceiver._check_support(uow, owner)
        read_clock = getattr(uow, "purge_restore_clock", None)
        common_clock = None
        if callable(read_clock) and any(pin["scheduler_clock_floor"] for _, pin in ordered):
            common_clock = await read_clock(tuple(owner for owner, _ in ordered))
        for owner, pin in ordered:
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
            if floor:
                current = common_clock if callable(read_clock) else await scheduler_clock_floor(
                    uow, owner,
                )
                if (current or "") < floor:
                    raise RetentionError("purge_restore_clock_regressed")
        return verified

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
        fingerprint = self._fingerprint(manifest)
        pin = manifest.get(operator.scope)
        if pin is None:
            raise RetentionError("purge_restore_scope_not_served")

        async def guard(uow):
            await self._generation(operator.repository, uow, ready=False)
            self.confirm(fingerprint)

        receipt = await operator.replay_stream(
            source, expected_checkpoint=pin, restore_id=self.restore_id(pin), reason=reason,
            transaction_guard=guard,
        )
        self.confirm(fingerprint)
        return receipt

    async def _generation(self, repository, uow, *, ready):
        # A legacy checkpoint alone cannot authorize a managed physical restore.
        fence = getattr(repository, "fence_restore_state", None)
        if fence is not None:
            await fence(uow, None)


class NativeRestoreReadiness(RestoreReadiness):
    """Physical recovery lifecycle. Adapters supply only storage operations and locks."""

    def __init__(self, latest, *, recovery_id):
        super().__init__(latest)
        self._recovery_generation = digest((self._tag, _identity(recovery_id)))

    @property
    def recovery_generation(self):
        return self._recovery_generation

    async def begin(self, repository):
        self._repository(repository)
        async with self._maintenance(repository) as uow:
            result = await self._run(uow, self._state.begin, self.recovery_generation)
        self._verified = (None, {})
        if result == "ready":
            await self.verify(repository)
        return result

    async def _generation(self, repository, uow, *, ready):
        self._repository(repository)
        await self._run(uow, self._state.require_generation, self.recovery_generation, ready=ready)

    async def _verify_manifest(self, uow, manifest, previous):
        await self._run(
            uow, self._state.require_covered_partitions, {s.partition_key() for s in manifest},
        )
        verified = await super()._verify_manifest(uow, manifest, previous)
        for scope in manifest:
            if scope not in verified or previous.get(scope) != verified[scope]:
                await self._run(uow, self._state.require_purge_identities, scope.partition_key())
        return verified

    async def complete(self, repository):
        self._repository(repository)
        manifest = self._manifest()
        fingerprint = self._fingerprint(manifest)
        # No cached verification during promotion. Keep the exclusive recovery
        # lock from before the namespace locks until the ready marker commits.
        async with self._maintenance(repository) as uow:
            await self._generation(repository, uow, ready=False)
            await self._verify_manifest(uow, manifest, {})
            self.confirm(fingerprint)
            result = await self._run(uow, self._state.complete, self.recovery_generation)
            self.confirm(fingerprint)
        self.confirm(fingerprint)
        self._verified = (None, {})
        return result

    @asynccontextmanager
    async def access(self, repository, scope=None):
        self._repository(repository)
        async with native_restore_access(repository, self), super().access(repository, scope):
            yield

    def forwarding_read(self, repository, scope):
        return self.access(repository, scope)
