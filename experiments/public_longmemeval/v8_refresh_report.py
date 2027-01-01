"""Print paired #80 batch timing and logical publication costs from pytest XML."""
import json
import random
from math import ceil
from pathlib import Path
from statistics import median
import sys
from xml.etree import ElementTree
from zipfile import ZipFile


def summarize(path):
    if path.suffix == ".zip":
        with ZipFile(path) as z:
            data = z.read("full-dual.xml")
    else:
        data = path.read_bytes()
    for case in ElementTree.fromstring(data).iter("testcase"):
        if not case.get("name").startswith("test_source_batch_end_to_end["):
            continue
        key = case.get("name").split("[")[1].rstrip("]")
        payload = case.find("./properties/property[@name='batch_refresh']")
        if payload is None:
            raise ValueError(f"{key} missing successful trial data")
        entries = json.loads(payload.attrib["value"])
        n = len(entries["trials"])
        assert n > 0 and key.endswith("-" + str(entries["groups"]))
        times = {k: [] for k in ("batch", "batch_full")}
        writes = {k: [] for k in times}
        for trial in entries["trials"]:
            for arm in times:
                m = trial[arm]
                assert m["batch"] > 0 and not m["single"]
                assert m["groups_evaluated"] == (entries["groups"] if arm == "batch_full" else 0)
                assert m["question_content_puts"] == int(arm == "batch_full")
                assert m["question_certificate_puts"] == 1
                times[arm].append(m["total_ns"] / 1e6)
                writes[arm].append(sum(m["question_" + kind + "_logical_put_bytes"]
                                       for kind in ("content", "certificate")))
        diff = [a - b for a, b in zip(*times.values(), strict=True)]
        fields = {
            "case": key, "paired_trials": n, "incremental_wins": sum(x < 0 for x in diff),
            "median_ms": {k: round(median(v), 2) for k, v in times.items()},
            "median_incremental_minus_full_ms": round(median(diff), 2),
            "logical_put_bytes_sum": {k: sum(v) for k, v in writes.items()},
            "logical_saving_percent": round(100 * (1 - sum(writes["batch"]) /
                                                    sum(writes["batch_full"])), 2),
        }
        if n >= 8:
            rng = random.Random(20261229)
            boot = sorted(median(rng.choices(diff, k=n)) for _ in range(10000))
            fields["paired_bootstrap_95_ms"] = [round(boot[ceil(p*len(boot))-1], 2)
                                                  for p in (.025, .975)]
        yield fields


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("python v8_refresh_report.py <pytest-xml-or-dual-ci-zip>")
    rows = list(summarize(Path(sys.argv[1])))
    if not rows:
        raise SystemExit("No batch refresh results found")
    print(json.dumps(rows, indent=2))
