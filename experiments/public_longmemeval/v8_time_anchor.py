"""Synthetic temporal identifiability probe. No benchmark inputs or SDK claims."""
from collections import Counter
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from time import perf_counter

CAP, OUT, LIMIT = 256, 48, 32


@dataclass(frozen=True)
class Host:
    question: str
    asked: str
    sources: tuple  # immutable fixture authority: (occurrence ID, session date, verbatim text)


def fixture(q, asked, *sources):
    return Host(q, asked, tuple((f"s{i}", d, t) for i, (d, t) in enumerate(sources, 1)))


def cases():
    """Each inner pair changes just one host date, never the source text."""
    q = "How many days ago did I submit the report? Answer in whole days."
    t = "user: I submitted the report yesterday."
    for d, n in (("2026-09-09", 2), ("2026-09-01", 10)):
        yield "session", fixture(q, "2026-09-10", (d, t)), (n, (1,))
    for d, n in (("2026-09-10", 2), ("2026-09-20", 12)):
        yield "question", fixture("How many days ago did I file my claim? Answer in whole days.", d, ("2026-09-09", "user: I filed my claim yesterday.")), (n, (1,))
    for d, n in (("2026-09-04", 3), ("2026-09-08", 7)):
        yield "interval", fixture("How many days elapsed between dispatch and arrival?",
            "2026-09-10", ("2026-09-01", "user: I dispatched the package today."),
            (d, "user: The package arrived today.")), (n, (1, 2))
    for d in ("2026-09-04", "2026-09-08"):
        yield "explicit", fixture(q, "2026-09-10",
            (d, "user: I submitted the report on 2026-09-02. I checked the receipt today.")), (8, (1,))
        yield "distractor", fixture(q, "2026-09-10",
            ("2026-09-03", "user: I submitted the report today."),
            (d, "user: I submitted the budget yesterday.")), (7, (1,))
        yield "unknown", fixture(q, "2026-09-10",
            (d, "user: I submitted the budget today. The report submission date is unknown.")), (None, ())
    for d, n in (("2026-09-06", 5), ("2026-09-09", 2)):
        yield "correction", fixture(q, "2026-09-10",
            ("2026-09-01", "user: I submitted the report today."),
            (d, "user: Correction: I submitted the report yesterday, not on September 1.")), (n, (2,))


def packet(host):
    return dict(question=host.question, evidence=[
        dict(id=k, revision=sha256(t.encode()).hexdigest(), start=0, end=len(t), text=t)
        for k, _, t in host.sources])


def prompts(host, supplied, multi):
    # Dates come exclusively from the frozen host fixture, never from supplied metadata.
    expected = packet(host)
    if multi.canonical_json(supplied) != multi.canonical_json(expected):
        raise ValueError("question, source identity, order, revision or text drift")
    ids = [k for k, _, _ in host.sources]
    days = [d for _, d, _ in host.sources]
    if (not ids or len(ids) != len(set(ids)) or days != sorted(days)
            or any(date.fromisoformat(d).isoformat() != d for d in [host.asked, *days])
            or days[-1] > host.asked):
        raise ValueError("ambiguous, noncanonical or future source")
    raw = multi.MultiReader.render(multi.canonical_json(supplied))
    data = dict(q=host.question, e=[[i, x["text"]] for i, x in enumerate(supplied["evidence"], 1)])
    if raw != multi.wrap(multi.SYSTEM, multi.canonical_json(data)):
        raise ValueError("pinned Reader rendering drift")
    data.update(question_date=host.asked, session_date_by_source={str(i): d for i, d in enumerate(days, 1)})
    return raw, multi.wrap(multi.SYSTEM, multi.canonical_json(data))


def assess(text, size, target):
    """Strict diagnostic: number of days plus requested supporting ordinals, or explicit refusal."""
    n, required = target
    if text.strip() == "ABSTAIN":
        return dict(pass_both=int(n is None), abstain=1, false_reject=int(n is not None))
    m = re.fullmatch(r"([1-9]\d*(?:,[1-9]\d*)*):[ \t]*([^\r\n]+)", text.strip())
    indices = m[1].split(",") if m else []
    if not indices or len(set(indices)) != len(indices) or not set(indices) <= set(map(str, range(1, size+1))):
        return dict(pass_both=0, invalid=1)
    # Corrections can cite the old assertion too, but must cite the correction.
    cited = set(map(int, indices))
    support = n is not None and (cited == set(required) or required == (2,) and cited == {1, 2})
    value = re.fullmatch(r"([0-9]{1,3})(?:\s+days?(?:\s+ago)?)?\.?", m[2].strip(), re.I)
    hit = bool(value and int(value[1]) == n)
    return dict(pass_both=int(hit and support), value=int(hit), citations=int(support),
                false_return=int(n is None), proposed=1)


def run(root, multi):
    if (multi.CAP, multi.OUT) != (CAP, OUT):
        raise ValueError("Reader limits changed")
    count, predict, usage = multi.load(root)
    work, pairs = [], {}
    for family, host, target in cases():
        a, b = prompts(host, packet(host), multi)
        pairs.setdefault(family, []).append((a, b))
        work.append((family, len(host.sources), target, a, b))
    if len(work) * 2 > LIMIT or any(not 0 < count(p) <= CAP for *_, a, b in work for p in (a, b)):
        raise ValueError("preflight exceeds physical call or exact token budget")
    if len(pairs) != 7 or any(len(v) != 2 or v[0][0] != v[1][0] or v[0][1] == v[1][1] for v in pairs.values()):
        raise ValueError("counterfactual isolation failure")
    cache, totals, delta = {}, [Counter(), Counter()], Counter()
    for i, (family, size, target, a, b) in enumerate(work):
        result = []
        for j, p in enumerate((a, b)):
            if p not in cache:
                if len(cache) >= LIMIT:
                    raise ValueError("call cap")
                start = perf_counter()
                reply = predict(p)
                if reply.input_tokens != count(p) or not 0 <= reply.output_tokens <= OUT:
                    raise ValueError("model usage drift")
                cache[p] = reply, round(1000 * (perf_counter() - start), 2)
            reply, ms = cache[p]
            rec = assess(reply.text, size, target)
            rec.update(input=reply.input_tokens, output=reply.output_tokens)
            totals[j].update(rec)
            result.append(rec)
        change = result[1]["pass_both"] - result[0]["pass_both"]
        delta.update(gain=int(change > 0), loss=int(change < 0))
        print("ANCHOR_CASE", json.dumps(dict(i=i, family=family, native=result[0], dated=result[1])), flush=True)
    physical = dict(calls=len(cache), input=sum(r.input_tokens for r, _ in cache.values()),
                    output=sum(r.output_tokens for r, _ in cache.values()))
    if dict(usage) != physical:
        raise ValueError("physical usage drift")
    print("ANCHOR_RESULT", json.dumps(dict(scope="synthetic paired date intervention only",
          model=multi.REV, qa_accuracy=None, pairs=len(pairs), cases=len(work), native=totals[0],
          dated=totals[1], paired=delta, physical=physical,
          physical_inference_ms=sum(t for _, t in cache.values()))), flush=True)


if __name__ == "__main__":
    from . import v8_multisource_reader
    run(Path(sys.argv[1]), v8_multisource_reader)
