"""Explicit SQLite recovery lifecycle using the existing deletion journal gate."""

from contextlib import asynccontextmanager

from . import sqlite_restore_state as state
from .purge_restore import digest
from .restore_readiness import RestoreReadiness, native_restore_access
from .retention import RetentionError, _identity


class SQLiteRestoreReadiness(RestoreReadiness):
    """Keep a backup offline, replay every pin, complete, then explicitly regrant.

    ``recovery_id`` is a trusted, externally retained deployment identity. Use a
    new value for every physical restore, even for an unchanged/empty journal;
    reuse it for retries and normal process restarts. All serving processes must
    use this gate with a fresh external pin reader. It is not a send authorization.
    """

    def __init__(self, latest, *, recovery_id):
        super().__init__(latest)
        self._recovery_generation = digest(("sqlite-recovery/1", _identity(recovery_id)))

    @property
    def recovery_generation(self):
        return self._recovery_generation

    @staticmethod
    def _repository(repository):
        from ..sqlite import SQLiteMemoryRepository

        if type(repository) is not SQLiteMemoryRepository:
            raise RetentionError("purge_restore_sqlite_required")

    async def begin(self, repository):
        """Durably block V8 serving before any deletion stream is processed."""
        self._repository(repository)
        async with repository.unit_of_work() as uow:
            result = await uow.run_sync(state.begin, self.recovery_generation)
        self._verified = (None, {})
        if result == "ready":
            await self.verify(repository)
        return result

    async def verify(self, repository, scope=None):
        self._repository(repository)
        return await super().verify(repository, scope)

    async def complete(self, repository):
        """Verify all journals and promote in one native transaction. Grants stay off."""
        self._repository(repository)
        manifest = self._manifest()
        fingerprint = self._fingerprint(manifest)
        async with repository.unit_of_work() as uow:
            await uow.run_sync(state.require_generation, self.recovery_generation, ready=False)
            # Never use a cached history check for promotion. The same write lock
            # spans full journal verification, partition coverage and ready state.
            await self._verify_history(uow, manifest, {})
            await uow.run_sync(
                state.require_covered_partitions, {s.partition_key() for s in manifest},
            )
            self.confirm(fingerprint)
            result = await uow.run_sync(state.complete, self.recovery_generation)
            self.confirm(fingerprint)
        self.confirm(fingerprint)
        self._verified = (None, {})
        return result

    async def _verify_manifest(self, uow, manifest, previous):
        await uow.run_sync(state.require_generation, self.recovery_generation)
        await uow.run_sync(
            state.require_covered_partitions, {s.partition_key() for s in manifest},
        )
        return await self._verify_history(uow, manifest, previous)

    async def _verify_history(self, uow, manifest, previous):
        verified = await super()._verify_manifest(uow, manifest, previous)
        for scope in manifest:
            # Reuse only a fully verified native journal revision. Promotion
            # passes an empty cache, incremental and post-restart reads recheck.
            if scope not in verified or previous.get(scope) != verified[scope]:
                await uow.run_sync(state.require_purge_identities, scope.partition_key())
        return verified

    async def _check(self, repository, *, ready=True):
        self._repository(repository)
        async with repository.unit_of_work() as uow:
            return await uow.run_sync(
                state.require_generation, self.recovery_generation, ready=ready,
            )

    async def replay(self, operator, source, *, reason):
        await self._check(operator.repository, ready=False)
        receipt = await super().replay(operator, source, reason=reason)
        await self._check(operator.repository, ready=False)
        return receipt

    @asynccontextmanager
    async def access(self, repository, scope=None):
        self._repository(repository)
        async with native_restore_access(repository, self):
            async with super().access(repository, scope):
                yield

    def forwarding_read(self, repository, scope):
        return self.access(repository, scope)
