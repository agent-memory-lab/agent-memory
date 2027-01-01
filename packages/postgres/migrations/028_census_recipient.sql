-- One local recipient per registered request. No copy of the query or result.
ALTER TABLE agent_memory_census_attempts
    ADD COLUMN IF NOT EXISTS recipient_binding text,
    ADD COLUMN IF NOT EXISTS accepted_ns bigint;
