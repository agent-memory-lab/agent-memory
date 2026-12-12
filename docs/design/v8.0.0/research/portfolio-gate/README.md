# Rank Portfolio — static development acceptance gate (2026-12-11)

This package complements, **not replaces**, `rank_portfolio_anchored_local.patch` in `anchored.zip`. It does not change its objective, candidate selection, thresholds, default policy, or runtime governance. GitHub remains read-only. All actual tests in this run used this cloud sandbox, no user-local device.

## Why the gate is necessary

Pinned main: `87154e98511c06a38b223b85f53365e6633f0983`. In `src/agent_memory/retrieval/delivery_guard.py` (blob `c3ff7b3d36cb966bc3e9d501258e79bd0e6735d7`), `metadata = dict(bundle.retrieval_metadata)` retains the pre-guard strategy label; authoritative delivery can still report `status=validated` after removing evidence. A count of strategy labels is therefore a count of chosen pre-guard alternatives, not of intact final alternatives. This is an experiment observability issue, **not** a demonstrated vulnerability in the final guard. Also, the earlier ablation compared candidate pools within its new run, but did not enforce equality to the immutable historical control before scoring.

The overlay adds an order-preserving SHA256 over the three candidate-stage span maps, the native guard's actual policy/status/checked/removed counts, and a pre-label gate. It requires the 50 baseline BM25 and 50 baseline Native delivery records to reproduce archived #48, and 100 Native arm pool digests (both arms) to reproduce archived #47. It distinguishes alternative attempted, pruned and changed final delivery; rejects any static guard pruning or changed fallback delivery. Pinned input manifest/data revision, exact anchored solver hash and expected changed core paths are checked; same-run core/experiment source identity remains checked by the existing runner. An allowlist of modified paths alone does not prove the other modified files are correct; review the exact patch and actual source hashes in the authorized checkout. The guard contract checks do not replace real revoke/erase/restore tests. An unexpectedly strict gate failure is an investigation result, not an invitation to relax the protocol silently.

## Verified here

- Embedded checkpoint bytes, both original ZIP digests and both rankings hashes matched their pinned values. Historical Native delivery matched 50/50 across the two real archived runs. There were 2,568 candidate windows and 270 core files.
- Ten unit/contract tests pass. The proposed-run rows in the tests are deliberately fabricated fixture rows based on historical outputs and simulated guard counts, **not** real new retrieval, real new guard results, or QA. Mutation tests reject drift, reordered candidate pools, validated-but-pruned guard, fallback drift, unexpected core files, solver hash mismatch, wrong model usage, holdout and missing arm.
- Exact overlay replacement contexts were checked against the postimage snippets and full ablation runner contained in the authentic prior anchored patch; Python syntax checks passed. No full checkout, `git apply --check` against it, or integration run is claimed.
- No new corpus/model requests. Current QA/recall/full-turn/P50/P95 for this new algorithm remain unmeasured. Main CI #226 completed/success (24/24) applies only to unchanged main.

## Reproduce

In the cloud sandbox:

```
python -m unittest -v test_portfolio_acceptance
```

When an authorized, isolated checkout and original fixed raw dataset become available (never push to GitHub; never run on the user's device):

```
unzip anchored.zip -d anchored
cd /path/to/disposable/exact-main-checkout
# Ensure HEAD is the pinned main SHA and worktree is clean.
git apply --check /path/to/anchored/rank_portfolio_anchored_local.patch
git apply /path/to/anchored/rank_portfolio_anchored_local.patch
python /path/to/this-package/install_acceptance_overlay.py . --check
python /path/to/this-package/install_acceptance_overlay.py .
git diff --check
# Review all changes including new files. Commit only in the temporary local checkout.
# Run the existing native integration and real guard/revoke/erase/restore contracts first.
PYTHONPATH=src:. python -m unittest -v experiments.public_longmemeval.tests.test_native_rank_portfolio experiments.public_longmemeval.tests.test_rank_portfolio
```

Follow the original pinned downloader/preparer and whole-window evaluator-only oracle. For the matched three-arm run after local commit (the existing runner requires a clean source tree):

```
PYTHONPATH=src:. python -m experiments.public_longmemeval.portfolio_ablation retrieve --checkpoint /path/to/this-package/checkpoint.zip --prepared /path/to/prepared --output rankings.json
python /path/to/this-package/portfolio_acceptance.py /path/to/this-package/checkpoint.zip rankings.json acceptance.json
PYTHONPATH=src:. python -m experiments.public_longmemeval.portfolio_ablation score --checkpoint /path/to/this-package/checkpoint.zip --prepared /path/to/prepared --results rankings.json --data /path/to/pinned/longmemeval_s_cleaned.json --output summary.json
```

The CLI returns nonzero on a static comparison failure. The scoring entry point also refuses quality scoring when the gate fails. Keep results for root-cause analysis; do not report a new score or benchmark gain without actual data. Do not adjust thresholds using holdout. Acceptance requires original full-turn macro +3pp and superiority to matched BM25, unchanged or improved session recall and all-full, explicit by-type degradation, P50/P95, and governance review. The four final QA SOTA criteria are still outstanding.

## Data blocker

Hugging Face official cleaned revision `98d7416c24c778c2fee6e6f3006e7a073259d48f`, raw size 277383467 bytes and SHA256 `d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442`. The authors also link `longmemeval-data-cleaned.tar.gz` on Google Drive from their official README: https://drive.google.com/file/d/1zo5C2sKsN3-2TUZt7kiRd2wsZLmyd-4y/view?usp=sharing . This new path could not be accessed in this round (connector metadata read required authentication; cloud DNS also failed). Do not treat that archive as verified data before verifying the extracted JSON size/hash. No authorized independent network executor/current budget ledger confirmed. Future evaluation remains blocked; do not add more rank-utility proxy tuning while waiting for actual data. No GitHub or user device writes. Prior package SHA verification: `anchored.zip` 9f690b7e921a03c5150d13ea5407ae4d41fc1fe308155f270daab7f4cf13c0a8; `checkpoint.zip` 0bae17466d7ffbe5837b8d9f35aa644cdeb7022c2ffce6a6b87e53c989edf6e7.
