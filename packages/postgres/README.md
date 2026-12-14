# Agent Memory PostgreSQL Provider

Production persistence provider for `agent-memory`. The package is optional: the core
kernel and SQLite provider do not import PostgreSQL or pgvector dependencies.

## Capabilities

- Atomic event, claim, state-delta, proposal, and evolution-record transactions
- PostgreSQL JSONB and generated full-text search documents
- Optimistic claim supersession
- Provider-scoped schema migrations
- Leased consolidation jobs with `FOR UPDATE SKIP LOCKED`
- Retry backoff and dead-letter handling
- Optional pgvector artifact index with configurable dimensions

## Usage

```python
from agent_memory_postgres import build_postgres_kernel

memory = build_postgres_kernel("postgresql://memory@localhost:5432/agent_memory")
await memory.initialize()
```

The database role must own its schema. pgvector is not enabled by the base migration;
call `PgVectorIndex.initialize()` only when the database has the `vector` extension or
the deployment role is authorized to install it.

## Physical restore and serving readiness

`PostgresRestoreReadiness` adds a persistent physical-restore barrier to the native
kernel and the `MemoryHost` paths using its native transaction fences. Keep an old
backup offline, apply the current package migrations, then declare recovery with
an ID retained outside the content backup. Use a **new ID for each physical
restore** and the **same ID for retries and process restarts**. Independently
retained deletion checkpoints are also required; a checkpoint hash is not a
replacement for the physical recovery ID.

```python
from agent_memory.operations.purge_restore import PurgeRestore
from agent_memory_postgres import (
    PostgresMemoryRepository, PostgresRestoreReadiness, build_postgres_kernel,
)

repository = PostgresMemoryRepository.from_dsn(dsn)
await repository.initialize()
gate = PostgresRestoreReadiness(read_current_external_pins, recovery_id=recovery_id)
try:
    await gate.begin(repository)  # durable pending; ordinary serving is blocked
    for scope, signed_stream in pinned_streams:
        operator = PurgeRestore(
            repository, scope, authority_id=authority_id,
            secret=journal_integrity_key, actor="recovery-host",
        )
        await gate.replay(operator, signed_stream, reason="physical-backup-restore")
    await gate.complete(repository)  # full journal, identities and partitions
finally:
    await repository.close()

memory = build_postgres_kernel(dsn, restore_readiness=gate)
await memory.initialize()
```

The callback must return a fresh, atomic manifest covering every core persisted
partition, including registrations with no events. Keep the replay actor and
reason stable across retries of the same checkpoint. A fresh gate with the same
external ID can reopen the ready database. Missing, legacy, wrong or superseded
gates fail closed. Interrupted replay remains pending; stale replay is checked
inside its actual transaction, before mutations and before commit. A targeted
deletion whose revision is absent from the backup requires trustworthy recovery
material: its journal cursor alone cannot promote that backup.

Migration `026_restore_barrier.sql` is additive. It writes an unmanaged sentinel
only when creating the state table; ordinary reinitialization cannot repair a
deleted marker by silently returning to unmanaged mode. Native UoWs use explicit
READ COMMITTED transactions and acquire the shared recovery advisory lock before
namespace locks. `begin` and `complete` start with its exclusive form. Verification
prelocks all namespaces before reading the global scheduler clock. No connection
is held across model generation, and the transaction fence reuses the caller's
connection.

The host must stop legacy programs and optional raw adapters during recovery.
Direct repository/UoW operations remain trusted maintenance interfaces; standalone
`PostgresConsolidationQueue`, pgvector and ontology operations have separate
lifecycles. Keep external authorization and recovery declarations under host control.
Stop the host before rollback and use a compatible gate. Keep the barrier metadata intact.
See [V8 phase 01](../../docs/design/v8.0.0/phase-01.md) for executed evidence and
remaining acceptance work. Throughput, lock contention and P95 remain unmeasured.

## Closed census registration

After kernel initialization, migration `027_census.sql` tracks mutations for
registered ranges. Supply only approved content that can also be visible in
ordinary recall. A trusted host authenticates the actor and grants access to
one current-revision collection. A window is optional for that collection.

For the [registered fact MVP](../../examples/v8_mvp.py), use
`CensusPolicy("audit", group.correction_event_type(memory.scope), window=window)`
and `PostgresCensusDelivery(memory, policy)`. Call `register()` and grant access.
Use `memory.remember_fact` alone to write a correction. This policy counts
retained correction events written through that method in the recording
window. It excludes ordinary claim writes. Keep the database and the host's
memory handle private to the trusted host. See the [dual-backend test](../../tests/test_v8_mvp.py).

```python
from datetime import UTC, datetime
from agent_memory import AgentMemory
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.census import CensusPolicy, CensusWindow
from agent_memory.retrieval.evidence_research import EvidenceRequirement, QueryContract
from agent_memory_postgres.census import PostgresCensusDelivery

start = datetime(2026, 8, 1, tzinfo=UTC)
window = CensusWindow(start, datetime(2026, 9, 1, tzinfo=UTC))
policy = CensusPolicy("aug", "project", current_revisions=True, window=window)
ledger = PostgresCensusDelivery(AgentMemory(memory, scope), policy)
await ledger.register()
await ledger.observe(source_id="job", revision=1, actor="host",
                     occurred_at=start, content="project")
auth = dict(actor="Lin", purpose="audit")
await ledger.set_access(domain="aug", allowed=True, **auth)
contract = QueryContract(
    MemoryQuery(scope, "projects", request_id="report-1"),
    (EvidenceRequirement("rows", "project", "enumeration", ("census",), "aug"),),
    actor="Lin",
)
ticket = await ledger.prepare(contract, **auth)
status = await ledger.commit(ticket, contract, **auth)
```

Retry an uncertain commit with the original ticket. A successful retry returns
`already_registered` while its lease, permissions and inputs remain valid.
New recovery IDs rotate the store ID and revoke all grants, preserving request
history. Reauthorize explicitly after replay. Pin all inherited partitions,
including empty ones. A ticket conveys no authority to send data elsewhere.

The event header limit includes prior revisions and events outside the window.
An incomplete collection cannot prove absence. The source protection check
also traverses visible admission dependencies, independently of that limit.
See the [PG contracts](../../tests/test_v8_postgres_census.py) for live tests.

### Single recipient handoff

Migration `028_census_recipient.sql` adds the recipient binding and acceptance
time to the existing request. The trusted host verifies both identities and
owns the route grant. After a successful registration it can run the following
operations in the same store.

```python
from agent_memory.retrieval.census_handoff import CensusRoute
from agent_memory_postgres.census import PostgresCensusHandoff

link = PostgresCensusHandoff(ledger)
route = CensusRoute("Lin", "Kai", "reviewer", "audit", "aug")
await link.set_route(route, allowed=True)
await link.stage(ticket, contract, route)
await link.accept(ticket, contract, route)
summary = await link.read(ticket, contract, route)
```

Only the returned summary may cross the role boundary. A request binds at most
one recipient. Every retry and read checks both grants, the original expiry
and the current sources. Recovery requires fresh grants and a new request.
This API performs no network delivery.

## Durable semantic MemoryBlock search

`PgVectorBlockMemory` is an optional sidecar for semantic MemoryBlock retrieval. Each vector
records its owner, block ID, model, block version, and a SHA-256 digest binding those fields
to the exact title and content. The index stores no block text or evidence. Search filters
by model and visible scope before applying the result limit. Each hit must still match a
visible block, its version, and its digest in the selected `MemoryProvider`.

```python
from agent_memory_postgres import PgVectorBlockMemory, PgVectorIndex

semantic_blocks = PgVectorBlockMemory(
    provider=memory,
    index=PgVectorIndex(postgres_pool, dimensions=768),
    embedding_provider=embeddings,
    model="text-embedding-3-small",
)
await semantic_blocks.initialize()
await semantic_blocks.write_block(block)
relevant_blocks = await semantic_blocks.search(scope, "deployment preferences")
```

For an upgrade, stop older vector writers and run `initialize()` with the table owner or a
role allowed to alter the table. Under the shared migration lock it adds two nullable columns,
`block_version` and `block_sha256`. Existing vectors remain searchable through the low-level
index. The sidecar skips them until an operator calls `reindex(blocks)` with current blocks.
Use a stable, versioned model identifier. Omitting `model` on low-level `search` searches all
models. Low-level writes without a binding can update only other unbound rows.

There is one vector per block ID. A bound write can replace an unbound row, advance the
block version, or retry the same version and digest. To rotate models on an unchanged
block, stop old writers, delete its vector in the exact owning scope, then reindex.
The sidecar checks the primary before and after embedding. A stale block or conflicting
index write raises `ValueError`. Primary writes and vector updates are separate commits.
A concurrent deletion can still leave an orphan if it lands after the final check and
before insertion. Provider checks keep absent blocks out of results. Monitor orphan counts
and retry exact-scope cleanup. The sidecar retains no vectors in the agent process.

Direct index deletion requires `await index.delete(block_id, scope=scope)` with the exact
owning scope. Upsert rejects an existing block id owned by another scope; it never moves
that vector. `PgVectorBlockMemory.forget_block` removes the sidecar after the primary
provider confirms an affected artifact, or confirms the block is absent on an idempotent
retry. A still-visible block or primary-store exception preserves its vector. Exact-scope
cleanup also works after a sidecar restart. Erasure fencing adds a separate typed
identity-only table at initialization.

## Controlled background consolidation

The PostgreSQL queue is intentionally separate from the request path. Start a worker explicitly;
the default `TrajectoryBlockConsolidator` creates an evidence-backed block only when an event
produced at least two claims that are still current. It does not call a model or promote a learned
procedure.

```python
from agent_memory_postgres import (
    ConsolidationWorker,
    PostgresConsolidationQueue,
    TrajectoryBlockConsolidator,
)

queue = memory.consolidation_scheduler
assert isinstance(queue, PostgresConsolidationQueue)
worker = ConsolidationWorker(
    queue,
    {"memory.consolidate": TrajectoryBlockConsolidator(memory).as_handler()},
    worker_id="memory-worker-1",
)
await worker.run_once()
```

Run `worker.run_forever(stop_event)` in a separate worker process for production. The queue
provides leases, exponential retry, and dead-letter state; request-time ingestion is unaffected.

For a standalone process, the package also installs a worker command:

```bash
export AGENT_MEMORY_POSTGRES_DSN='postgresql://memory@localhost:5432/agent_memory'
agent-memory-consolidate
```

Use `agent-memory-consolidate --once` for a single-job health check or a scheduled worker. The
command uses the same conservative block policy as the in-process example and does not require
an embedding model.

## Live contract tests

The live suite refuses ordinary database names. Create an isolated database whose name contains
`test`, then run:

```bash
export AGENT_MEMORY_TEST_POSTGRES_DSN='postgresql://memory@localhost:5432/agent_memory_test'
python -m pytest -q packages/postgres/tests/test_live_contract.py
```

The suite applies packaged migrations and verifies feedback idempotency, restart persistence,
pagination, and erase propagation. Never point this variable at a business database. A skipped
live test is not PostgreSQL certification.

## Release-ready health scan for capacity governance

Use `agent-memory-health` to run a release-oriented, read-only scan before deployment.
It reports:

- event/claim/artifact cardinality in visible scope
- consolidation queue pressure (`pending`, `running`, `completed`, `dead`)
- lease expiry and dead-job sample
- vector/index integrity (`orphan vectors`, `vectors for archived blocks`)

```bash
agent-memory-health --all-scopes \
  --max-active-claims 1200 \
  --max-active-blocks 800 \
  --max-orphan-vectors 0 \
  --max-dead-jobs 5 \
  --fail-on-violation
```

By default the command exits `2` when `--fail-on-violation` is set and any capacity rule
is exceeded. It prints JSON when `--json` is passed for CI integration.

## Sensitive information scan for release readiness

Use `agent-memory-sensitive-scan` to scan persisted events/claims/artifacts for likely secrets
before publishing.

```bash
export AGENT_MEMORY_POSTGRES_DSN='postgresql://memory@localhost:5432/agent_memory'
agent-memory-sensitive-scan --all-scopes \
  --max-critical 0 \
  --max-high 0 \
  --max-per-pattern 25 \
  --fail-on-violation
```

The scanner checks the main text and JSON fields in memory tables:

- `agent_memory_events.content` / `agent_memory_events.metadata_json`
- `agent_memory_claims.text` / `agent_memory_claims.value_json`
- `agent_memory_artifacts.text` / `agent_memory_artifacts.payload_json`

By default it checks active rows only (`--include-archived` is off). Set `--all-scopes` for a full
database-wide scan.

## One-command release preflight

Use `agent-memory-preflight` to run health scan, sensitive scan, and build packaging in one run.

```bash
agent-memory-preflight \
  --all-scopes \
  --build-path packages/postgres \
  --max-active-claims 1200 \
  --max-orphan-vectors 0 \
  --max-critical 0 \
  --max-high 0 \
  --max-per-pattern 25
```

`agent-memory-preflight` prints a human summary by default and can emit JSON using `--json`.

The preflight also scans source files plus generated wheel/sdist archives for embedded secrets.
Matches are always redacted. Use `--release-scan-path` more than once to scan additional paths,
or run the standalone scanner:

```bash
pip install -e "packages/postgres[release]"
agent-memory-release-scan . --fail-on-violation
```
It exits with code `2` on violations or build failures unless `--no-fail-on-violation` is set.
