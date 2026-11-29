CREATE INDEX IF NOT EXISTS agent_memory_claim_versions_fact_idx
ON agent_memory_claim_versions(partition_key, claim_key, system_from, valid_from);
CREATE INDEX IF NOT EXISTS agent_memory_claims_fact_idx
ON agent_memory_claims(partition_key, claim_key, id);
CREATE INDEX IF NOT EXISTS agent_memory_admission_source_refs_idx
ON agent_memory_admission_records USING gin (
    (jsonb_path_query_array(payload_json, '$.**.source_event_id') ||
     jsonb_path_query_array(payload_json, '$.**.source_event_ids[*]'))
);
