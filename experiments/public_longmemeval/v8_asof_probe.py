"""Separate causal sensitivity arm on the 50-case LongMemEval development slice.

The corpus supplies conversation times only. The caller must explicitly supply
the time of receipt for each occurrence. Simulated late arrivals test whether
invisible sessions can change document frequencies or displace evidence.
"""
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
import json
import sys

BASE = "762f76874af076a2b31bc13182a52f286204ac5c4492af3735930cb06d7ac02c"


def instant(value):
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None:
        raise ValueError("ambiguous timestamp")
    return dt


def visible(query, corpus, received):
    """Apply both inclusive cutoffs before scoring or building any index."""
    ids = [r["source_id"] for r in corpus["sessions"]]
    if (query["case_id"] != corpus["case_id"] or len(ids) != len(set(ids))
            or set(ids) != set(received)):
        raise ValueError("unbound source history")
    cutoff = instant(query["question_date"])
    selected = []
    for row in corpus["sessions"]:
        when, known = instant(row["occurred_at"]), instant(received[row["source_id"]])
        if when <= cutoff and known <= cutoff:
            selected.append(row)
    return dict(case_id=corpus["case_id"], sessions=selected)


def stress(query, corpus, received):
    t = instant(query["question_date"])
    before, after = [(t + timedelta(seconds=n)).isoformat() for n in (-1, 1)]
    inject = [dict(source_id=key, occurred_at=when,
                   turns=[dict(role="user", content=query["question"] + " Correction.")])
              for key, when in (("future", after), ("late", before))]
    return (dict(corpus, sessions=corpus["sessions"] + inject),
            dict(received, future=after, late=after))


def freeze(root):
    from . import v8_reader_delivery as src

    path = root / "native-plans.json"
    baseline = json.loads(path.read_bytes())
    if src.sha(path) != BASE or src.sha(root / "blind.json") != baseline["blind_sha256"]:
        raise ValueError("control drift")
    rows = json.loads((root / "blind.json").read_bytes())["rows"]
    output = []
    for r, ref in zip(rows, baseline["rows"], strict=True):
        q, corpus = r["query"], r["corpus"]
        if q["case_id"] != ref["case_id"]:
            raise ValueError("wrong case")
        received = {s["source_id"]: s["occurred_at"] for s in corpus["sessions"]}
        past = visible(q, corpus, received)
        injected, receipt = stress(q, corpus, received)
        if visible(q, injected, receipt) != past:
            raise ValueError("invisible sessions changed the corpus")
        allowed = src.turns(past)
        removed = sorted(src.turns(corpus).keys() - allowed.keys())
        arms = {}
        for name, old in ref["arms"].items():
            def rank(record):
                return [x.source_id for x in src.ranked(q["question"], record, role_aware=name == "role")]

            if rank(corpus) != old["ranking"]:
                raise ValueError("control ranking drift")
            ranked, contaminated = rank(past), rank(injected)
            if set(ranked) - allowed.keys():
                raise ValueError("future turn reached ranking")
            guarded = [k for k in ranked if len(allowed[k].text) <= src.MAX_SOURCE_WINDOW_CHARS]
            budget = old["decisions"]["adaptive384"]["plan"]
            sent = [k for k, _, _ in old["results"][budget]["sent"]]
            arms[name] = dict(original=old["pool"], asof=guarded,
                              rank_changed=int(old["ranking"] != ranked),
                              original_future=len(set(old["ranking"]) & set(removed)),
                              sent_future=len(set(sent) & set(removed)),
                              unfiltered_future=int("future.t0000" in contaminated),
                              unfiltered_late=int("late.t0000" in contaminated))
        output.append(dict(case_id=q["case_id"], removed=removed, arms=arms,
                           excluded_sessions=len(received) - len(past["sessions"])))
    if len(output) != 50:
        raise ValueError("expected development slice")
    src.dev.write_new(root / "asof.json", dict(rows=output, control=BASE,
                      real_receipt_assumption="session time", stress_per_case=2,
                      injected_corpora_equal=True, new_model_calls=0))


def score(root, data, digest):
    from . import v8_reader_delivery as src

    path = root / "asof.json"
    if src.sha(path) != digest or src.sha(data) != src.DATASET_SHA256:
        raise ValueError("score identity drift")
    rows = json.loads(path.read_bytes())["rows"]
    keys = {r["case_id"] for r in rows}
    truth = {key: r for r in json.loads(data.read_bytes())
             if (key := "case-" + src.stable(r["question_id"])[:24]) in keys}
    if set(truth) != keys or len(keys) != 50:
        raise ValueError("development IDs")
    totals, cases = Counter(), []
    for row in rows:
        item = truth[row["case_id"]]
        gold = set() if "_abs" in item["question_id"] else set(src.labels(item))
        m = dict(excluded_sessions=row["excluded_sessions"],
                 affected=int(bool(row["excluded_sessions"])),
                 excluded_gold=len(gold.intersection(row["removed"])))
        for name, arm in row["arms"].items():
            for k, v in arm.items():
                if k in ("asof", "original"):
                    m[name + "_" + k + "_complete"] = int(bool(gold) and gold.issubset(v))
                    m[name + "_" + k + "_turns"] = len(gold.intersection(v))
                else:
                    m[name + "_" + k] = v
        totals.update(m)
        cases.append(dict(case_id=row["case_id"], metrics=m))
    src.dev.write_new(root / "asof-score.json", dict(totals=totals, cases=cases, trace=digest))
    print(json.dumps(totals, sort_keys=True))


if __name__ == "__main__":
    if sys.argv[1] == "freeze":
        freeze(Path(sys.argv[2]))
    elif sys.argv[1] == "score":
        score(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
