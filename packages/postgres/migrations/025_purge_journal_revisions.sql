CREATE TABLE IF NOT EXISTS agent_memory_retention_purge_revisions (
    partition_key TEXT PRIMARY KEY, revision UUID NOT NULL
);
INSERT INTO agent_memory_retention_purge_revisions
    SELECT partition_key, gen_random_uuid() FROM agent_memory_retention_purge_heads
    ON CONFLICT DO NOTHING;

-- One revision per affected partition and statement, including direct maintenance.
CREATE OR REPLACE FUNCTION agent_memory_invalidate_purge_revision() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    partitions TEXT;
BEGIN
    CASE TG_OP
        WHEN 'INSERT' THEN partitions := 'SELECT DISTINCT partition_key FROM new_entries';
        WHEN 'DELETE' THEN partitions := 'SELECT DISTINCT partition_key FROM old_entries';
        WHEN 'UPDATE' THEN partitions := 'SELECT partition_key FROM old_entries UNION SELECT partition_key FROM new_entries';
        WHEN 'TRUNCATE' THEN
            EXECUTE format('DELETE FROM %I.agent_memory_retention_purge_revisions', TG_TABLE_SCHEMA);
            RETURN NULL;
    END CASE;
    EXECUTE format(
        'INSERT INTO %I.agent_memory_retention_purge_revisions
         SELECT partition_key, gen_random_uuid() FROM (%s) p ORDER BY partition_key
         ON CONFLICT (partition_key) DO UPDATE SET revision=excluded.revision',
        TG_TABLE_SCHEMA, partitions);
    RETURN NULL;
END;
$$;
CREATE OR REPLACE TRIGGER purge_revision_insert AFTER INSERT ON agent_memory_retention_purges
    REFERENCING NEW TABLE AS new_entries FOR EACH STATEMENT
    EXECUTE FUNCTION agent_memory_invalidate_purge_revision();
CREATE OR REPLACE TRIGGER purge_revision_update AFTER UPDATE ON agent_memory_retention_purges
    REFERENCING OLD TABLE AS old_entries NEW TABLE AS new_entries FOR EACH STATEMENT
    EXECUTE FUNCTION agent_memory_invalidate_purge_revision();
CREATE OR REPLACE TRIGGER purge_revision_delete AFTER DELETE ON agent_memory_retention_purges
    REFERENCING OLD TABLE AS old_entries FOR EACH STATEMENT
    EXECUTE FUNCTION agent_memory_invalidate_purge_revision();
CREATE OR REPLACE TRIGGER purge_revision_truncate AFTER TRUNCATE ON agent_memory_retention_purges
    FOR EACH STATEMENT EXECUTE FUNCTION agent_memory_invalidate_purge_revision();
