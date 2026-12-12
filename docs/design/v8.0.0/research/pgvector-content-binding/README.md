# PgVector embedding-input freshness — independent research, 2026-12-12

Base main: `87154e98511c06a38b223b85f53365e6633f0983` (read-only GitHub check).
Original vector.py Git blob: `893624e33b8e9bbc916b2c83f1f8c466afe81326`.
Original semantic.py Git blob: `dfca40af8bd849adde18fb5de8283f78a4239234`.
The exact preimages in `check/` were reconstructed from the connector and their Git blob hashes matched. `base/` contains the research postimages and one proposed live integration test. This is not a complete checkout. The patch is not pushed, approved, or deployed.

## Newly reproduced failure mechanism

In the original `PgVectorBlockMemory`, `write_block` commits the primary provider write before `index_block`. Indexing may fail or race an older asynchronous indexing operation. A direct primary update may also bypass the optional sidecar. `search` fetches a vector hit by block ID, then rereads a visible block. It never checks that the ranked vector was made from that block's current embedding input (title + newline + content). Consequently, ranking based on an outdated representation can deliver the new, authorized body. This is a relevance/freshness problem, not evidence of unauthorized body disclosure. The old model-space mixing issue is separate.

The tests execute the exact original and modified Python sidecar methods with provider, embedding and index doubles, using deterministic 8D vectors and a controlled async ordering. They are not new public benchmark samples, not real embeddings, and not real pgvector execution. Three paired scenarios reproduced the stale-hit behavior (direct primary update, interrupted indexing with restarted sidecar, delayed old write). The research gate rejected the stale hit in all three, and reindex restored delivery in all three. A separate legacy-writer contract demonstrated why a content hash alone is insufficient when the old SQL leaves newly added columns untouched. Another contract establishes the remaining top-3x underfill risk. A model-mixing contract explicitly asserts that the separate defect remains. No real model was called.

## Research change

Opt-in `require_content_binding=True` checks SHA256 of the exact embedding input against the proof returned with the indexed vector, after the usual authoritative provider read. The optional index proof consists of two nullable columns; the input digest is bound to a digest of the model label, stored vector text representation and input digest using a PostgreSQL-side expression. The intent is that an old writer changing the vector or model while retaining the new columns cannot leave a matching binding. A caller supplying an arbitrary vector and digest is still trusted by the index; this is not an attestation of embedding computation, cryptographic authorization or a complete content/freshness certificate.

Default sidecar mode remains disabled. The old query projection and provider visibility check are kept in that mode. **The schema initialization and upsert SQL are still changed even when the option is off.** Existing installations must initialize the additive schema before using the new writer. Legacy rows have no proof; opt-in reads reject them until an authorized reindex. Old writers may continue changing vectors, but must not be treated as proof-generating writers. Exact PostgreSQL JSONB/vector serialization, SQL parsing, mixed writer behavior, upgrade/rollback, privilege changes and query plans have not been validated; the fake proof serialization is not PostgreSQL's serialization. Retain the additive columns if testing a rollback; never infer successful physical erasure from logical filtering. The raw content digest may be sensitive derived data, especially for low-entropy inputs, and must be covered by retention/erasure/backup policies. Do not log it or enable by default before these concerns are resolved.

The gate only rejects stale/unproven hits. It does not make the primary store and index atomic; an older write may still displace a valid index entry, and stale hits may consume the existing 3×limit candidate pool. It does not fix model label isolation, same-label revision identity, approximate HNSW recall, proof-only maintenance, or cross-database transaction guarantees. The earlier model-filter patch must be independently integrated and reconciled before relying on this route. No new QA, recall, P50/P95, real token or Pareto result is reported.

## Reproduce independent tests in the authorized cloud sandbox

From the extracted bundle:

```
git hash-object check/packages/postgres/src/agent_memory_postgres/semantic.py
git hash-object check/packages/postgres/src/agent_memory_postgres/vector.py
(cd check && git apply --check ../pgvector_content_binding_research.patch)
python -m unittest -v test_freshness
python -m compileall -q base/packages
```

`git apply --check` checks only the two exact source preimages and new-file patch, not the complete repository. Ten tests pass; some intentionally prove remaining limitations, not acceptance. `tests.txt` is the actual log.

## Unexecuted acceptance in a future authorized disposable cloud environment

Keep the current `Anchored Portfolio + acceptance overlay` experiment separate: its frozen core/manifest must not be contaminated by this patch. Once an authorized full checkout and real PG/pgvector are available, verify base SHA, check the patch against the full checkout, and run the proposed regression with the existing disposable-test database protocol:

```
PYTHONPATH=src:packages/postgres/src python -m pytest -q packages/postgres/tests/test_vector_content_binding.py packages/postgres/tests/test_vector.py packages/postgres/tests/test_semantic_blocks.py
```

The existing `AGENT_MEMORY_TEST_POSTGRES_DSN` must identify an authorized disposable DB. No new database was provisioned or paid service accessed. Validate real SQL hash round trips, migration with preexisting legacy rows, concurrent stale/new writers and actual rollback binary, backfill and underfill, authorization/erasure/restoration, model identity isolation, query plans and P50/P95; reject on regression. Do not enable default or merge until necessary tests and quality checks pass, and never write to GitHub without explicit reauthorization.

## Prioritized next step

Primary effect-validation blocker remains unchanged: fixed LongMemEval-S data, an authorized independently networked executor, and current paid-budget ledger are unavailable. Main CI #226 previously had 24/24 successful jobs and the current read-only workflow query again reports completed/success; this is not new-patch CI. Direct sandbox GitHub/HF/Drive DNS resolution and git ls-remote failed, Drive metadata read requires interactive authorization. Restore the already prepared 22:50 acceptance bundle (SHA256 9878b16056e29587d2d35903444fac3356fecb972ada1d1980dd862c3de21d15) for the true frozen developer-set ablation; do not repeat proxy optimization or this isolated proof test without a reason. No writes to GitHub, no real model invocations or paid calls, no holdout access.
