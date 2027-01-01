"""PostgreSQL physical-restore lifecycle and native serving barrier."""

from agent_memory.operations.restore_readiness import NativeRestoreReadiness
from agent_memory.operations.retention import RetentionError

from . import restore_state as state


class PostgresRestoreReadiness(NativeRestoreReadiness):
    """Declare a restore, replay all pinned journals, then promote atomically.

    The host retains ``recovery_id`` outside the backup: use a fresh ID for every
    physical restore and the same ID for retries/process restarts. All serving
    kernels and native MemoryHost workers need this gate and a fresh external pin
    reader. This is not an external authorization grant or a send receipt.
    """

    _tag = "postgres-recovery/1"
    _state = state

    @staticmethod
    def _repository(repository):
        from .repository import PostgresMemoryRepository

        if type(repository) is not PostgresMemoryRepository:
            raise RetentionError("purge_restore_postgres_required")

    @staticmethod
    def _maintenance(repository):
        return repository.unit_of_work(restore_exclusive=True)

    @staticmethod
    async def _run(uow, operation, *args, **kwargs):
        return await operation(uow.connection, *args, **kwargs)
