"""Explicit SQLite recovery lifecycle using the existing deletion journal gate."""

from . import sqlite_restore_state as state
from .restore_readiness import NativeRestoreReadiness
from .retention import RetentionError


class SQLiteRestoreReadiness(NativeRestoreReadiness):
    """Keep a backup offline, replay every pin, complete, then explicitly regrant.

    ``recovery_id`` is a trusted, externally retained deployment identity. Use a
    new value for every physical restore, even for an unchanged/empty journal;
    reuse it for retries and normal process restarts. All serving processes must
    use this gate with a fresh external pin reader. It is not a send authorization.
    """

    _tag = "sqlite-recovery/1"
    _state = state

    @staticmethod
    def _repository(repository):
        from ..sqlite import SQLiteMemoryRepository

        if type(repository) is not SQLiteMemoryRepository:
            raise RetentionError("purge_restore_sqlite_required")

    @staticmethod
    def _maintenance(repository):
        return repository.unit_of_work()

    @staticmethod
    async def _run(uow, operation, *args, **kwargs):
        return await uow.run_sync(operation, *args, **kwargs)
