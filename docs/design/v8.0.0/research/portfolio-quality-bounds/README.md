# Archived portfolio quality-bounds audit — 2026-12-11

This is an evaluator-only audit, not a new retrieval experiment. No raw text, new
model call, repository write, production authorization, or holdout access.

Inputs: existing frozen 50-case development checkpoint and the previously
computed conservative whole-window cost report. 44 scored cases / 79 labelled
turns. The input checkpoint contains the original candidate attribution and
E5 ablation artifacts. Both archives, their ranking hashes, common dataset and
prepared manifest, candidate stage identity, baseline delivery, and budgets
are checked by the program. Base SHA: 87154e98511c06a38b223b85f53365e6633f0983.

## Reproduce (standard-library Python)

```
python -m unittest -v test_quality_bounds
python quality_bounds.py inputs/agent_memory_resume_checkpoint_20261211.zip inputs/budget_bounds_report.json reproduced.json
```

The original conservative upper-cost selections are frozen before the label
counts are consulted. The strict gate compares exact reciprocal-rank coverage
utility of the selected complete windows against the historical baseline. For
this audit the gate does not enforce a leading-match anchor: the archives do
not encode that eligibility/anchor condition. Thus the audit does NOT evaluate
the newer anchored adapter.

Each character interval is partitioned into membership patterns of the three
observed deliveries, the observed candidate set, and the proposed delivery.
For every possible nonempty set of membership cells, the union gives the
label's any-hit signature and the intersection gives its full-hit signature.
An integer DP finds the extrema of proposed full/any counts consistent with
all four observed count pairs. The abstraction allows arbitrary cell sets,
repeated membership patterns and outside-all cells, so it can overapproximate
possible original labelled turns. It does not infer actual label locations.
Bounds depend on the archived source partition and coverage contracts; they
are not confidence intervals, QA scores, or proof of achievable improvements.
The evaluator uses labels only after the proposed bundles are frozen. Do not
use the per-case bounds to select or tune retrieval bundles.

## Results

- All 6 tests passed, including 500 random independent exhaustive comparisons.
- All 176 observed-output identity control checks collapsed to their known
  historical counts.
- Always use the archived conservative alternative: full-turn macro logical
  interval [59.09%, 91.21%]; 28/44 individually identified; two cases must improve,
  14 cases may regress under the relaxation.
- Strict rank-utility gate with historical fallback: [65.91%, 90.08%];
  32/44 individually identified; one case must improve, 10 may regress. The
  alternative is selected for 31/50 cases (28/44 scored).
- Historical native reference: 79.9242%; BM25: 81.0606%. No new real score.
- One temporal-reasoning case has a logically identified 0/2 to 1/2 full-turn
  improvement for the alternative, yet the rank-utility gate rejects it. One
  preference case has an identified 0/1 to 1/1 gain and passes the gate.
  These are evaluator-only findings about frozen historical selections, not
  examples to tune a label-informed gate.

## Next gate

Obtain a disposable exact-main checkout and real frozen development inputs;
apply only the anchored patch, perform repository apply checks and run the
native/BM25/anchored three-arm experiment with the original governance and
budgets. Measure eligibility and fallback causes. Do not broaden the anchor or
scope logic, alter production defaults, or tune against holdout based on these
logical bounds. No new P50/P95 or accuracy measurement is available.
