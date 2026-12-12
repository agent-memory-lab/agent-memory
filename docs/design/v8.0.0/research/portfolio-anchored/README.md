# Anchored rank portfolio: research-only revision (2026-12-11)

Base: `87154e98511c06a38b223b85f53365e6633f0983`. GitHub read-only; no Actions, branch, PR or repository write. This patch supersedes `rank_portfolio_local.patch` from the previous iteration. Four original-file blob IDs and all seven old-side hunk contexts were compared against read-only pinned GitHub source; they matched. Full checkout and real `git apply --check` remain unavailable. `git apply --stat` and `--numstat` only checked patch structure.

## Change
The previous portfolio solved an unconstrained whole-window knapsack, then rejected the whole alternative if its leading matched evidence was absent. This can miss a strictly higher-utility feasible solution containing that evidence. Seed the exact DP with the required position, cost and integer rank utility instead. Retain the baseline if the required complete parent exceeds the cap or the constrained optimum does not strictly improve the fixed utility. Preserve existing source/rank identity checks and scope restrictions. No new model, query expansion, retrieval, score weights, or budget.

Constructed counterexample: costs `[80,30,30,30]`, cap 100, 3 items. Unconstrained optimum ranks 2/3/4, utility 13/12, loses the leading evidence. Baseline delivers a 40-character excerpt of a 320-character parent, utility 1/8. Constrained optimum rank 1, cost 80, utility 1; prior adapter falls back to baseline, revised adapter returns the complete first parent. This is a functional proof, not real retrieval or answer accuracy.

## Reproduction in an authorized independent cloud workspace

```
python -m unittest -v test_anchor_optimizer
PYTHONPATH=contract_src:. python -m unittest -v test_adapter_anchor
python -m unittest -v test_original_solver
```

Actual results: 5 new optimizer tests, 6 isolated adapter tests, 7 prior solver regressions all pass. New seeded exhaustive comparison covers 500 anchored random cases. Old regression includes its original 500 exhaustive and 100 monotonic cases. `contract_src` contains source evidence and candidate identity modules byte-identical to pinned GitHub blobs e95b52140349b7a2154a57e992c270261f02c2c0 and e25e68014859d9ab7791d01170ddaa8011aa80c1; packing is a copied subset, domain/query are shims, not the full Kernel. No actual database authority/guard test, QA, or real new P50/P95 was performed. The adapter's real proof checks remain mandatory.

Next: use disposable exact-main checkout, apply **rank_portfolio_anchored_local.patch** (not both patches); follow the previous portfolio package README for full repo tests, pinned dataset and real 3-arm dev ablation. The patch includes a repo-side regression for this counterexample. Record branch eligibility and fallback reasons before interpreting negative results: the real kernel excludes requirements-driven, historical, current-state, added context and reader-budget paths; this narrow arm may not activate on some questions. Do not tune holdout or broaden the eligibility gate without independent safety checks.

Historical reference only: aligned RRF full-turn 79.9242%, BM25 81.0606%, old portfolio replay 83.3333%; none is the new strategy's real score. Dataset revision 98d7416c24c778c2fee6e6f3006e7a073259d48f. New model calls/tokens/API USD = 0. Current corpus/independent connected executor/current paid ledger unavailable. All four final QA and comparable SOTA/Pareto gates remain unverified.
