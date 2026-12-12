# V8 wave admission — 2026-12-12

Local research overlay only, on PR #49 commit db7ea6f5eeb4329ae65333cc1474fc37f0abdc10. Exact source blobs checked against GitHub, source-exact loop/contract execution with deterministic doubles; NOT real database, QA, model, or CI acceptance. No GitHub writes in this run.

Counterexamples: a full first search satisfies two requirements within four calls/one model reservation. V8 splits the first search in half and can exhaust the call or model reservation limit before a second reader. The proposed overlay disables waves unless there is room for a minimal second search, guard, reader and final guard; accounts conservatively for optional planner and temporal resolver. It preserves default behavior. It DOES NOT guarantee sufficient transport bytes, elapsed time, or capacity for arbitrary numbers of gaps. Duplicate targeted results still stop without progress, even where the legacy full search would answer. A large required item can also add rounds and costs. Do not enable by default on the basis of these tests.

Reproduce (Python standard library):

```sh
unzip original_v8_research.zip -d original
python probe.py original reproduced
```

`wave_admission.patch` applies only to the exact V8 modified loop, not main. `postimage.py` is the proposed local result. `git apply --check` passed against that single exact preimage; full checkout and native integration remain untested. `result.json` and `tests.txt` contain observed results. Test cases and acceptance checks are deliberately constructed, not a sample from the frozen public dev cohort. The original bundle SHA-256 is fc606c7ce37bd7e66fbffc41caf0d34a84d3603062da7ba1da937b352114d12d.

Next: wait for the already-running PR CI (read only); evaluate legacy vs V8 in a real native backend, include tight call/model budgets, duplicate target, long evidence, real time/transport cost, default compatibility, and final guard. Keep the anchored portfolio experiment isolated. No new paid requests. No holdout tuning.
