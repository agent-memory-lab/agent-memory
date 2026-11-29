"""Reproducible native fact-read capacity probe on isolated throwaway databases."""

import argparse
import asyncio
import json
import math
import statistics
import tempfile
from dataclasses import replace
from pathlib import Path
from time import perf_counter
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import uuid4

from agent_memory import MemoryEvent, MemoryQuery, MemoryScope, ScopeLevel
from agent_memory.kernel import MemoryKernel
from agent_memory.providers import (
    MetadataClaimExtractor,
    ReciprocalRankFusionReranker,
    TrustedMemoryPolicy,
)
from agent_memory.retrieval.fact_lookup import FactGroup
from agent_memory.sqlite import SQLiteMemoryRepository

SCOPE = MemoryScope("point-capacity", session_id="work")
QUESTION = "此项目目前由谁负责？"
GROUP = FactGroup(ScopeLevel.SESSION, claim_key="project.lead", value_template="负责人是{value}")


def inserts(pg, lo, hi):
    prefix = "agent_memory_" if pg else ""
    source = f"generate_series({lo}, {hi}) AS numbers(n)" if pg else "numbers"
    name = "'other-' || CAST(n AS TEXT)"
    seed = "'project.lead'"
    claim_columns = (
        "id partition_key tenant_id namespace user_id agent_id workspace_id session_id "
        "claim_key value_json text confidence importance status provenance_json "
        "valid_from valid_to "
        "created_at version supersedes superseded_by archived_at"
    ).split()
    payload = (
        f"v.payload_json || jsonb_build_object('id', {name}, 'key', {name})"
        if pg
        else f"json_set(v.payload_json, '$.id', {name}, '$.key', {name})"
    )
    tables = [
        ("claims", claim_columns, {"id": name, "claim_key": name}),
        (
            "claim_observations",
            "claim_id partition_key claim_key observed_at payload_json retracted legacy".split(),
            {"claim_id": name, "claim_key": name, "payload_json": payload},
        ),
        (
            "claim_versions",
            (
                "revision_id claim_id partition_key claim_key valid_from valid_to "
                "system_from system_to payload_json"
            ).split(),
            {"revision_id": name, "claim_id": name, "claim_key": name, "payload_json": payload},
        ),
    ]
    for table, columns, changes in tables:
        values = ", ".join(changes.get(col, "v." + col) for col in columns)
        yield (
            f"INSERT INTO {prefix}{table} ({', '.join(columns)}) SELECT {values} "
            f"FROM {prefix}{table} v CROSS JOIN {source} WHERE v.claim_key={seed}"
        )
    if not pg:
        yield (
            f"INSERT INTO claim_sources (claim_id,event_id) SELECT {name},'owner-source' "
            f"FROM {source}"
        )


async def seed_rows(repo, lo, hi):
    if hasattr(repo, "pool"):
        async with repo.pool.connection() as conn, conn.transaction():
            for sql in inserts(True, lo, hi):
                await conn.execute(sql)
        async with repo.pool.connection() as conn:
            for table in ("claims", "claim_observations", "claim_versions"):
                await conn.execute(f"ANALYZE agent_memory_{table}")
    else:
        with repo._connection() as conn:
            conn.execute("BEGIN")
            conn.execute("CREATE TEMP TABLE numbers(n INTEGER PRIMARY KEY)")
            conn.executemany("INSERT INTO numbers VALUES (?)", ((i,) for i in range(lo, hi + 1)))
            for sql in inserts(False, lo, hi):
                conn.execute(sql)
            conn.execute("ANALYZE")
            conn.commit()


def quantiles(samples):
    return {
        "n": len(samples),
        "p50_ms": statistics.median(samples),
        "p95_ms": sorted(samples)[math.ceil(len(samples) * 0.95) - 1],
    }


async def measure(repo, fresh_repo):
    kernel_args = (MetadataClaimExtractor(), TrustedMemoryPolicy(), ReciprocalRankFusionReranker())
    kernel = MemoryKernel(repo, *kernel_args, fact_questions={QUESTION: GROUP})
    await kernel.initialize()
    await kernel.ingest_event(
        MemoryEvent(
            SCOPE,
            "fact",
            "负责人是李珂",
            id="owner-source",
            metadata={"claims": [{"key": "project.lead", "value": "李珂", "text": "负责人是李珂"}]},
        )
    )
    result, last = [], 0
    for size in (1000, 10000, 100000):
        await seed_rows(repo, last + 1, size)
        last = size
        peer = fresh_repo()
        if hasattr(peer, "pool"):
            await peer.pool.open(wait=True)
        reader = MemoryKernel(peer, *kernel_args, fact_questions={QUESTION: GROUP})
        q = MemoryQuery(SCOPE, QUESTION, limit=1, token_budget=128, trace_enabled=False)

        async def once(reader=reader, q=q):
            start = perf_counter()
            bundle = await reader.retrieve(replace(q, request_id=uuid4().hex))
            ms = (perf_counter() - start) * 1000
            stats = bundle.retrieval_metadata["fact_lookup"]
            assert stats["final_records"] == 1 and stats["status"] == "supported"
            return ms, bundle

        try:
            first, bundle = await once()
            warm = [(await once())[0] for _ in range(25)]
            parallel = []
            for _ in range(5):
                parallel.extend(ms for ms, _ in await asyncio.gather(*(once() for _ in range(4))))
            start = perf_counter()
            broad = await repo.current_claims(SCOPE)
            broad_ms = (perf_counter() - start) * 1000
            assert len(broad) == size + 1 and [
                c for c in broad if c.key == GROUP.claim_key
            ] == list(bundle.current_state)
            assert bundle.citations[0].source_event_ids == ("owner-source",)
            result.append(
                {
                    "unrelated": size,
                    "first_connection_ms": first,
                    "warm": quantiles(warm),
                    "concurrency_4": quantiles(parallel),
                    "point_claim_objects": 1,
                    "full_state_claim_objects": len(broad),
                    "full_state_ms": broad_ms,
                }
            )
            del broad
        finally:
            await reader.close()
    return result


async def run(dsn, output):
    report = {
        "scope": "ordinary claims sharing one source; first connection, OS cache uncontrolled",
        "query": {"limit": 1, "token_budget": 128, "trace_enabled": False},
        "adapters": {},
    }
    with tempfile.TemporaryDirectory(prefix="fact-capacity-") as tmp:

        def local():
            return SQLiteMemoryRepository(Path(tmp) / "data.db")

        report["adapters"]["sqlite"] = await measure(local(), local)
    if dsn:
        import psycopg
        from agent_memory_postgres.repository import PostgresMemoryRepository
        from psycopg import sql

        schema = "fact_capacity_" + uuid4().hex
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as admin:
            await admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            url = urlsplit(dsn)
            opts = dict(parse_qsl(url.query), options=f"-csearch_path={schema}")

            def postgres():
                return PostgresMemoryRepository.from_dsn(
                    url._replace(query=urlencode(opts)).geturl(), max_size=6
                )

            repo = postgres()
            try:
                report["adapters"]["postgres"] = await measure(repo, postgres)
            finally:
                await repo.close()
                await admin.execute(
                    sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema))
                )
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres-dsn")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(run(args.postgres_dsn, args.output))
