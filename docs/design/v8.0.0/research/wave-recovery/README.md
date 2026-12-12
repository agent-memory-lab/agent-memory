# V8.0.0 — one-shot no-progress recovery research overlay

2026-12-12; separate from frozen Anchored Portfolio. GitHub PR #49 head `db7ea6f5eeb4329ae65333cc1474fc37f0abdc10`, main `87154e98511c06a38b223b85f53365e6633f0983`. Exact PR source and contract blob identities verified via read-only GitHub. The previous wave-admission overlay is not on PR #49. This research overlay applies **only after** that earlier overlay, not directly to main or PR #49.

## Hypothesis and algorithm

A targeted second wave may return only prior records, or an empty batch, while a larger original-query search could recover needed evidence. On an enabled, open current native-only fact query, schedule at most one recovery in the next already-allowed round; use the original query and original caps, retain all acquired bundles and actual input lineage. Only admit when a minimal search + input guard + reader + final guard (plus two optional journal calls) fits the remaining call count, a reader reservation remains, the minimum known transport reservation fits, and evidence capacity remains. The existing session limits, deadline, aggregate unique-evidence budget, original contract, and final guard remain binding. No eviction, no new route, no change to closed-world/temporal contracts, no extra maximum rounds, no repeated recovery, default disabled.

This is not a monotonic quality guarantee. If full-cap results are incompatible with already acquired records, the union may exceed budget and is rejected. If retry still adds nothing, stop; the extra retrieval is wasted. A low-call or low-round budget may preclude recovery and earlier V7 could still answer. Reader transport cost after recovery cannot be known before receiving the actual records. Do not use a test-double success as proof of native guard behavior or real accuracy.

## Verification

11 deliberately constructed paired scenarios (legacy, admission overlay, recovery overlay), default-disabled matches legacy in each; 120 resource admission combinations. Executed actual Python loop and contracts with deterministic backend/domain/reader/guard and canonical JSON doubles; not actual SQLite/PG, benchmark or real model. In duplicate/empty target scenarios: V7 answered in 4 calls; admission overlay stopped after 4 calls; recovery answered in 8 calls with 192 estimated content tokens / 3 evidence items under the same 256/4 cap. Reservations: 3129/2726/5855 conservative transport units respectively, not true model tokens. If the recovered union overflows or evidence is revoked in the test double, no answer/body is returned. No new paid model calls or API expenditure, no holdout change, no GitHub writes/triggers. No new QA/full-turn/recall/P50/P95 measurements.

## Reproduce

From the extracted package, run `python build_and_test.py` in an independent cloud workspace. It verifies the embedded previous archive and source hashes, reconstructs the local postimage, executes the three-arm paired tests and produces result.json. The overlay applies on top of the previous wave-admission postimage; `git apply --check` and applied-byte equality verified only on that one exact file. Complete checkout, real native integration, final authorization and frozen dev evaluation remain pending. Do not apply this to the Anchored Portfolio trial. Research artifacts are private to the conversation until explicitly authorized for upload.
