# PgVector source-publication admission — independent research, 2026-12-12

Base main: `87154e98511c06a38b223b85f53365e6633f0983`. This bundle is not a complete checkout and has not been pushed, approved or deployed. It contains the previous content-binding research patch and a new overlay, in that order. Do not mix either patch into the frozen Rank Portfolio ablation.

## Newly reproduced failure mechanism

`PgVectorBlockMemory.index_block()` may wait for embedding while a concurrent caller completes `forget_block()`. The old embedding can then be inserted after the vector deletion. A stale snapshot passed to `reindex()` can have the same effect. The previous content binding gate rejects invalid reads but does not prevent publication of the derived vector or digest. In the exact-source deterministic tests, both the old and content-binding implementations leave an orphaned index row after this interleaving. The authoritative provider read still returns no visible block, so this is not evidence of unauthorized delivery. The tests use doubles; `archive` and `erase` exercise the same logical delete double, not physical database erasure.

## Narrow mitigation

In the existing `require_content_binding=True` opt-in, call the primary provider before embedding and again before index upsert. Require the same visible block id, scope, version and exact embedding input. Reject stale snapshots with `StaleIndexSourceError`, without including identity, body or digest in the exception. Default behavior is unchanged. A stale source aborts that call (including a reindex batch); callers must handle the error rather than count the stale item as success. A primary write can already have committed when indexing fails. Do not treat the source gate as an atomic write or erase protocol.

Six new independent test methods passed. They compare exact old, previous research and new source modules using the prior deterministic primary, embedding and index doubles. They cover late embedding after logical forget, stale reindex admission, an intervening version update, scope/version/body checks and valid reindex, default compatibility, and a deliberately reproduced residual race. The test log includes all six methods. The last test intentionally proves a remaining defect, **not** successful erasure certification. No actual model was invoked.

## Release blocker: a read-to-publish race remains

The final authoritative read and vector upsert are separate operations. Pausing the index before commit, then forgetting the block, still allows the late upsert in the new overlay. Existing retry cleanup removes the row once invoked but is not prevention. Do not merge or enable this overlay on the strength of these tests.

A durable solution must integrate generation fencing with lifecycle operations: a same-database transactionally checked primary generation or a cross-store durable outbox/index-side fence, with an acknowledgement before declaring derived cleanup complete. All participating writers must honor the fence, including retries, recovery and mixed versions (or prohibit incompatible writers). Validate restart/crash schedules, stale replay, restoration with a new generation, scope, and retention/erasure policy for any minimal fence metadata. Avoid indefinite retention of plaintext or sensitive identifiers. These are design requirements, not an implemented protocol.

## Reproduce independent tests in the authorized cloud sandbox

Extract this ZIP. The `check/` tree contains two exact main preimages, `base/` the previous content-binding postimages, and `gated/` the new postimages. `test_freshness.py` is reused as a fixture module; its old test suite was not rerun.

```
python -m unittest -v test_publication_gate
(cd check && git apply --check ../pgvector_content_binding_research.patch)
(cd base && git apply --check ../publish_gate_overlay.patch)
```

Sequential application of both patches to a temporary copy of the two main preimages and byte comparison of all four resulting files succeeded. This is **partial-tree** patch verification, not full-checkout CI. The two patch inputs must be applied once, in order, in a fresh authorized checkout. The previous package remains unchanged.

## Unexecuted live acceptance

The new `test_vector_publication_admission.py` parameterizes the real `ForgetMode`, uses the actual SQLite primary Kernel and real pgvector under an authorized disposable PostgreSQL DSN, and checks the narrow late-embedding interleaving. It does not cover the residual race or prove physical erasure. It was compiled, not run. No server or extension was provisioned. A complete release additionally requires a durable fencing design and real database regression for the read-to-publish interleaving (not an expected-failure waiver). Run in an authorized disposable cloud checkout only after checking both patches against the full source:

```
PYTHONPATH=src:packages/postgres/src python -m pytest -q packages/postgres/tests/test_vector_publication_admission.py packages/postgres/tests/test_vector_content_binding.py packages/postgres/tests/test_vector.py packages/postgres/tests/test_semantic_blocks.py
```

This is a secondary correctness research path. The primary quality path remains the anchored Rank Portfolio + acceptance overlay on its frozen developer data. The fixed raw data, independently networked executor, real PG and current paid-budget ledger remain unavailable. No new QA, recall, full-turn, latency, token or SOTA metrics are reported. No GitHub writes, holdout access, real model calls or paid API use.
