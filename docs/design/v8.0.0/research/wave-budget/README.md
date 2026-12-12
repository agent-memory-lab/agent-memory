# Agent Memory V8 — budget-aware evidence research waves (research patch)

2026-12-12. Base: `87154e98511c06a38b223b85f53365e6633f0983`.

## Why this change

The existing `EvidenceResearchLoop.answer` requests the entire query token budget for every retrieval batch. It accumulates exact evidence records across waves and stops as soon as the union exceeds the original budget. Thus a valid second-wave source may be rejected simply because the first wave filled the context. This is a source-level control-flow issue, distinct from the earlier fixed-candidate portfolio experiments. Its importance on the real benchmark is still unknown.

## Minimal opt-in policy

`EvidenceResearchLoop(backend, reader, reserve_research_budget=True)` enables the experiment only for current open multi-requirement, native-only queries with current-state delivery off, no exact-reader budget, a guarded backend and sufficient budget for a follow-up. Initial retrieval receives half the original estimated content-token budget; later searches share remaining unique-record budget and item capacity across pending gaps. The query token floor is 64. If a wave adds new evidence but lacks room for another planned search, it lets the reader assess the new evidence before stopping. Unrun searches are not marked attempted. Default and ineligible paths retain original behavior. The opt-in host must provide an adapter that honors smaller search contracts. The original contract remains authoritative at the reader, planner, all guard calls and final delivery. No new coverage receipts are allowed in the split path. Unexpected over-budget responses are rejected, not trimmed. Scope, time, requirements, evidence identities, model reservations and final guard remain intact. This policy is not a proof of semantic entailment.

## Actual evidence

- Exact original loop and contracts Git blob hashes verified against the read-only GitHub results. The patch changes only the loop (85 additions, 6 deletions).
- `git apply --check` passed against the exact single-file preimage; Python compile passed. Full checkout was not available.
- 13/13 isolated unit tests passed, including 250 fixed-seed allocator cases. The actual original and modified loop and actual contracts executed, while domain, retrieval, guard and reader were deterministic test doubles. One constructed case shows original union overflow versus a successful two-wave response at the same total 256 estimated content tokens and 4 unique items. This is not real retrieval, QA accuracy, or a real permission enforcement test.
- The included native SQLite integration test was prepared and compiled but NOT run.
- No new model calls, paid API requests, GitHub writes or Actions triggers. No new benchmark or latency measurements. Live budget ledger unknown.

## Reproduction in the isolated workspace

```
python build_patch.py
python -m unittest -v test_wave_budget
```

## Real acceptance (only in an authorized independent cloud checkout)

```
# Confirm the exact base before use. Do not push or trigger Actions.
git rev-parse HEAD
git apply --check /path/to/v8_research_wave_budget.patch
git apply /path/to/v8_research_wave_budget.patch
cp /path/to/test_v8_wave_budget_integration.py tests/
PYTHONPATH=src python -m pytest -q tests/test_evidence_research.py tests/test_evidence_research_integration.py tests/test_v8_wave_budget_integration.py
```

The pytest test uses the actual native SQLite backend and final guard, including an erase during the reader. It is intentionally a gate, not claimed passing. Verify kernel packing compatibility and all relevant revoke/erase/restore tests. Use fixed `ResearchLimits.max_evidence_items=10` and `MemoryQuery.limit=10` when comparing the established 2048/10 global delivery budget; the former is the global union cap, the latter per-search. Measure actual token/reader calls, cost, P50/P95, task-level QA, evidence completeness, and abstention. The research policy may lose evidence when a smaller initial context or limit changes candidate generation, and extra waves may increase total latency. Keep matched reader/model/guard/budget and evaluate on the frozen 50 dev only; no holdout tuning. Do NOT mix this patch into the already frozen anchored Portfolio experiment, which tests a different mechanism with fixed candidate pool. The Portfolio oracle and three-arm evaluation still take precedence once the raw pinned dataset is recovered. Gold evidence only in evaluation, never query planning or selection.

No GitHub upload, PR, merge or CI changes. The attached ZIP is a conversation artifact, not a confirmed persistent external library save.
