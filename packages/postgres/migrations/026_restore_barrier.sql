-- A physical restore must be declared using an ID retained outside the backup.
-- The unmanaged sentinel preserves normal operation until recovery is enabled.
-- Reinitialization must never recreate a deleted marker in an existing table.
DO $restore$
BEGIN
    IF to_regclass('agent_memory_retention_restore_state') IS NULL THEN
        CREATE TABLE agent_memory_retention_restore_state (
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
            recovery_id TEXT,
            state TEXT NOT NULL CHECK (state IN ('unmanaged', 'pending', 'ready')),
            CHECK ((state = 'unmanaged' AND recovery_id IS NULL)
                OR (state IN ('pending', 'ready') AND recovery_id IS NOT NULL))
        );
        INSERT INTO agent_memory_retention_restore_state VALUES (1, NULL, 'unmanaged');
    END IF;
END
$restore$;

CREATE TABLE IF NOT EXISTS agent_memory_retention_restore_attempts (
    recovery_id TEXT PRIMARY KEY
);
