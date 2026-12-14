-- Only registered partitions participate, including empty inherited ranges.
CREATE TABLE IF NOT EXISTS agent_memory_census_epochs (
    partition_key text NOT NULL, event_type text NOT NULL,
    registration text NOT NULL DEFAULT gen_random_uuid()::text,
    epoch bigint NOT NULL DEFAULT 0 CHECK (epoch >= 0),
    PRIMARY KEY (partition_key, event_type)
);

CREATE TABLE IF NOT EXISTS agent_memory_census_revisions (
    partition_key text NOT NULL, event_type text NOT NULL, source_key text NOT NULL,
    revision bigint NOT NULL CHECK (revision > 0),
    event_id text NOT NULL UNIQUE REFERENCES agent_memory_events(id) ON DELETE CASCADE,
    is_current boolean NOT NULL,
    PRIMARY KEY (partition_key, event_type, source_key, revision)
);
CREATE UNIQUE INDEX IF NOT EXISTS agent_memory_census_one_current
    ON agent_memory_census_revisions(partition_key, event_type, source_key) WHERE is_current;
CREATE INDEX IF NOT EXISTS agent_memory_census_visible_events
    ON agent_memory_events(partition_key, event_type, occurred_at, id) WHERE archived_at IS NULL;

CREATE TABLE IF NOT EXISTS agent_memory_census_store (
    singleton integer PRIMARY KEY CHECK (singleton = 1),
    store_id text NOT NULL CHECK (store_id ~ '^[0-9a-f]{32}$')
);
INSERT INTO agent_memory_census_store VALUES (1, replace(gen_random_uuid()::text, '-', ''))
    ON CONFLICT (singleton) DO NOTHING;

CREATE TABLE IF NOT EXISTS agent_memory_census_access (
    access_key text PRIMARY KEY, policy_hash text NOT NULL, allowed boolean NOT NULL,
    generation bigint NOT NULL CHECK (generation > 0)
);
CREATE TABLE IF NOT EXISTS agent_memory_census_attempts (
    request_key text PRIMARY KEY, attempt_id text UNIQUE NOT NULL,
    binding text NOT NULL, result_sha256 text NOT NULL,
    issued_ns bigint NOT NULL, expires_ns bigint NOT NULL, registered_ns bigint
);

-- Address the table's own schema even for schema-qualified maintenance writes.
CREATE OR REPLACE FUNCTION agent_memory_advance_census_epoch() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        EXECUTE format('UPDATE %I.agent_memory_census_epochs SET epoch=epoch+1', TG_TABLE_SCHEMA);
    ELSE
        EXECUTE format(
            'UPDATE %I.agent_memory_census_epochs SET epoch=epoch+1
             WHERE (partition_key,event_type) IN (($1,$2),($3,$4))', TG_TABLE_SCHEMA)
            USING OLD.partition_key, OLD.event_type, NEW.partition_key, NEW.event_type;
    END IF;
    RETURN NULL;
END;
$$;

-- Check the same four hooks at initialization and before certifying a range.
CREATE OR REPLACE FUNCTION agent_memory_census_tracking_ready() RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT count(*) = 4 FROM pg_trigger
    WHERE tgrelid IN ('agent_memory_events'::regclass, 'agent_memory_census_revisions'::regclass)
      AND tgfoid = 'agent_memory_advance_census_epoch()'::regprocedure
      AND tgenabled IN ('O', 'A') AND tgqual IS NULL AND tgattr = ''::int2vector
      AND ((tgname = 'agent_memory_census_change' AND tgtype = 29)
        OR (tgname = 'agent_memory_census_truncate' AND tgtype = 32))
$$;

-- Repairing a lost trigger cannot certify changes made during the gap.
DO $tracking$
BEGIN
    IF NOT agent_memory_census_tracking_ready() THEN
        UPDATE agent_memory_census_epochs SET registration=gen_random_uuid()::text;
        CREATE OR REPLACE TRIGGER agent_memory_census_change
            AFTER INSERT OR UPDATE OR DELETE ON agent_memory_events
            FOR EACH ROW EXECUTE FUNCTION agent_memory_advance_census_epoch();
        CREATE OR REPLACE TRIGGER agent_memory_census_truncate
            AFTER TRUNCATE ON agent_memory_events
            FOR EACH STATEMENT EXECUTE FUNCTION agent_memory_advance_census_epoch();
        CREATE OR REPLACE TRIGGER agent_memory_census_change
            AFTER INSERT OR UPDATE OR DELETE ON agent_memory_census_revisions
            FOR EACH ROW EXECUTE FUNCTION agent_memory_advance_census_epoch();
        CREATE OR REPLACE TRIGGER agent_memory_census_truncate
            AFTER TRUNCATE ON agent_memory_census_revisions
            FOR EACH STATEMENT EXECUTE FUNCTION agent_memory_advance_census_epoch();
    END IF;
END
$tracking$;
