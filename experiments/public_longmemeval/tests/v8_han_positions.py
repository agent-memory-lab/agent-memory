"""Offline sensitivity to target rank. Each family supplies 11 correlated placements."""
from collections import Counter
import json
from pathlib import Path

from .test_v8_turn_order import run


def evaluate(families):
    names = ("turn", "turn_han", "turn_han_ordered")
    total, cases = Counter(), []
    for question, target, noise in families:
        if len(noise) != 10 or target in noise:
            raise ValueError("expected ten non-target windows")
        counts = Counter()
        for i in range(11):
            texts = noise.copy()
            texts.insert(i, target)
            ids, rows = run(texts, question, han_turns=True, ordered_turns=True)
            if len(ids) != 11:
                raise ValueError("expected one window per session")
            hits = {}
            if rows["turn"] != rows["turn_ordered"] or sorted(rows["turn_han"]) != sorted(rows["turn_han_ordered"]):
                raise ValueError("single-window control or selected set changed")
            for arm in names:
                if len(rows[arm]) != 10:
                    raise ValueError("unexpected item count")
                selected = [w for w, _, _ in rows[arm]]
                hits[arm] = ids[i] in selected
                if hits[arm]:
                    counts[arm + "_at_" + str(selected.index(ids[i]) + 1)] += 1
            before, after = hits["turn"], hits["turn_han"]
            counts.update(placements=1, before=before, after=after,
                          repaired=after and not before, regressed=before and not after)
        total.update(counts)
        cases.append(dict(question=question, **counts))
    curve = {name: [sum(total[name + "_at_" + str(i)] for i in range(1, k + 1))
                    for k in range(1, 11)] for name in names}
    return dict(families=len(cases), cumulative_hits=curve, totals=dict(total), per_question=cases)


if __name__ == "__main__":
    path = Path(__file__).with_name("v8_han_positions.json")
    print(json.dumps(evaluate(json.loads(path.read_bytes())), ensure_ascii=False, indent=2))
