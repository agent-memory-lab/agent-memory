"""Blind matched-date intervention on authorized, otherwise identical V8 packets.

Only re-run original verbose-date fallbacks rescued by compact calendar stamps.
No date is interpreted as the event time. The observed dates describe speech.
No dropped source, changed ranking, new answer key or benchmark type as a feature.
"""
import asyncio
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
import re
import sys
import tempfile

from .v8_speaker_rescue import host_roles

TIME = re.compile(
    r"\b(?:when|date|year|years|month|months|days?|weeks?|weekends?|ago|since|between|"
    r"before|after|today|yesterday|tomorrow|recent\w*|currently|current|earliest|latest|"
    r"first|last|now|how long|what time|which time|earlier|later|chronolog\w*)\b", re.I)
SCHEMA = "v8-bound-session-dates/2"
LIMIT = 100


def dated_class(multi, query, corpus, records, packet, *, compact=False):
    """Use only the host date for each source and the actual packet's ordinals."""
    host_roles(query, corpus, records)
    lookup = {r.id: r for r in records}
    expected = packet.prompt
    payload = json.loads(expected)
    asked = datetime.fromisoformat(query["question_date"])
    if (set(payload) != {"question", "evidence"} or payload["question"] != query["question"]
            or not payload["evidence"] or multi.canonical_json(payload) != expected):
        raise ValueError("unbound question")
    days, sources = {}, []
    for i, (row, citation) in enumerate(zip(payload["evidence"], packet.citations, strict=True), 1):
        m = lookup[citation.source_id]
        a, b = citation.span.start, citation.span.end
        rev = sha256(m.text.encode()).hexdigest()
        if (not 0 <= a < b <= len(m.text) or rev != citation.revision
                or citation.source_chars != len(m.text)
                or row != dict(id=m.id, revision=rev, start=a, end=b, text=m.text[a:b])):
            raise ValueError("unbound source or span")
        days[str(i)] = m.occurred_at.date().isoformat()
        sources.append([i, row["text"]])
    data = dict(q=payload["question"], e=sources)
    if multi.MultiReader.render(expected) != multi.wrap(multi.SYSTEM, multi.canonical_json(data)):
        raise ValueError("baseline changed")
    if compact:
        # Keep the original question, ordinal and source string unchanged.
        # YYYYMMDD is the date the message was said, not an asserted event date.
        data["asked"] = asked.strftime("%Y%m%d")
        data["e"] = [[i, "said "+days[str(i)].replace("-", ""), text] for i, text in sources]
    else:
        data.update(question_date=asked.date().isoformat(), session_date_by_source=days)
    dated = multi.wrap(multi.SYSTEM, multi.canonical_json(data))

    class Bound(multi.MultiReader):
        @staticmethod
        def render(prompt):
            if prompt != expected:
                raise RuntimeError("packet drift")
            return dated
    return Bound


async def freeze(root, digest):
    from . import v8_qwen_native_budget as native
    src, plan, multi = native.src, native.plan, native.multi
    trace, blind = root / "envelope-trace.json", root / "blind.json"
    frozen = json.loads(trace.read_bytes())
    if (src.sha(trace) != digest or src.sha(blind) != frozen["blind_sha256"]
            or frozen["schema"] != plan.SCHEMA or frozen["data_sha256"] != src.DATASET_SHA256
            or frozen["budget"] != native.CAP or frozen["model_calls"] != 0
            or len(frozen["rows"]) != 50 or {x["case_id"] for x in frozen["rows"]} != plan.development_ids()):
        raise ValueError("frozen development pool drift")
    count, predict, usage = multi.load(root/"qwen35")
    runtime, planner = native.bind(count)
    original = multi.runner(count, predict)
    rows = {}
    with tempfile.TemporaryDirectory() as tmp:
        for i, (raw, f) in enumerate(zip(json.loads(blind.read_bytes())["rows"], frozen["rows"], strict=True)):
            q, c = raw["query"], raw["corpus"]
            cid = q["case_id"]
            if set(q) != {"case_id", "question", "question_date"} or cid != f["case_id"]:
                raise ValueError("blind query mismatch")
            c = plan.visible(q, c, {s["source_id"]: s["occurred_at"] for s in c["sessions"]})

            async def observe(memory, question, plans, snap, diag, counter, bound, reader):
                p = plans["joint_rescue"]
                result = dict(spans=src.coordinates(p.citations), tokens=p.input_tokens or 0)
                if not TIME.search(question):
                    return dict(result, status="other")
                if not p.citations:
                    return dict(result, status="empty")
                size = count(multi.MultiReader.render(p.prompt))
                if not 0 < size == p.input_tokens <= native.CAP:
                    raise ValueError("control token mismatch")
                cls = dated_class(multi, q, c, snap.relevant_memories, p)
                verbose = count(cls.render(p.prompt))
                if verbose <= native.CAP:
                    return dict(result, status="already_fits")
                cls = dated_class(multi, q, c, snap.relevant_memories, p, compact=True)
                size2 = count(cls.render(p.prompt))
                result["verbose_tokens"] = verbose
                if size2 > native.CAP:
                    return dict(result, status="fallback", dated_tokens=size2)
                if usage["calls"] + 2 > LIMIT:
                    raise ValueError("reader budget exceeded")
                dated = multi.runner(count, predict, reader_cls=cls)
                pair = [("native", reader, size), ("dated", dated, size2)]
                if int(cid[-1], 16) % 2:
                    pair.reverse()
                for arm, call, wanted in pair:
                    rec = await call(memory, question, p.citations, p.prompt)
                    if rec["calls"] != 1 or rec["input"] != wanted or not 0 <= rec["output"] <= native.OUT:
                        raise ValueError("SDK or token drift")
                    result[arm] = rec
                return dict(result, status="paired", dated_tokens=size2)

            rows[cid] = {}
            for rank in plan.RANKERS:
                result = await native.replan(Path(tmp)/f"{i}-{rank}.db", q, c, rank, f["rankers"][rank],
                                             planner, count, original, on_plans=observe)
                if "status" not in result and result["joint_rescue"]["status"] == "unsafe_input":
                    result = dict(spans=[], tokens=0, status="unsafe_input")
                if runtime.receipts or "status" not in result:
                    raise ValueError("unexpected planner dispatch")
                rows[cid][rank] = result
            print("DATE_FREEZE", i+1, usage["calls"], flush=True)
    src.dev.write_new(root/"dated.json", dict(schema=SCHEMA, trace=digest, model=multi.REV,
                                              rows=rows, physical=dict(usage)))


def score(root, digest, data):
    from . import v8_qwen_native_budget as native
    src, plan, multi = native.src, native.plan, native.multi
    path = root/"dated.json"
    frozen = json.loads(path.read_bytes())
    expected = plan.development_ids()
    if (src.sha(path) != digest or frozen["trace"] != src.sha(root/"envelope-trace.json")
            or frozen["schema"] != SCHEMA or frozen["model"] != multi.REV
            or src.sha(data) != src.DATASET_SHA256 or set(frozen["rows"]) != expected):
        raise ValueError("identity mismatch")
    truth = {key: r for r in json.loads(data.read_bytes())
             if (key := "case-"+src.stable(r["question_id"])[:24]) in expected}
    totals, times, cases, usage = {}, {}, [], Counter()
    for key, ranks in frozen["rows"].items():
        raw = truth.pop(key)
        gold = {} if "_abs" in raw["question_id"] else src.labels(raw)
        ref = src.literal_digest(raw["answer"]) if gold else None
        per = {}
        if set(ranks) != set(plan.RANKERS):
            raise ValueError("missing control")
        for rank, row in ranks.items():
            status = row["status"]
            summary = totals.setdefault(rank, Counter())
            summary[status] += 1
            full = src.coverage(row["spans"], gold)["all_full"]
            summary["all_complete"] += full
            case = per[rank] = dict(status=status, complete=full, exact_delta=0, cite_delta=0,
                                    false_return_delta=0, returned_delta=0)
            if status in ("paired", "fallback"):
                if not 0 < row["tokens"] <= native.CAP < row["verbose_tokens"]:
                    raise ValueError("not a previous fallback")
                case["full_tokens"] = row["verbose_tokens"]
                case["compact_tokens"] = row["dated_tokens"]
                case["original_tokens"] = row["tokens"]
                summary["verbose_tokens"] += row["verbose_tokens"]
                summary["compact_tokens"] += row["dated_tokens"]
            if status != "paired":
                if status == "fallback" and row["dated_tokens"] <= native.CAP:
                    raise ValueError("budget fallback drift")
                continue
            summary.update(comparable=int(bool(ref)), answerable=int(bool(gold)), complete=full)
            for name in ("native", "dated"):
                rec = row[name]
                if not 0 < rec["input"] <= native.CAP or rec["calls"] != 1:
                    raise ValueError("invalid dispatch")
                usage.update(calls=1, input=rec["input"], output=rec["output"])
                m = native.h.metrics(rec, gold, ref, full)
                cite = src.coverage(rec["declared"], gold)["all_full"]
                m.update(cite=cite, exact_cite=m["exact"]*cite,
                         abstain=int(rec["status"] == "explicit_abstain"))
                case[name] = m
                times.setdefault(rank+"_"+name, []).append(rec["ms"])
                summary.update({name+"_"+k: v for k, v in m.items()})
            for field in ("exact", "cite", "false_return", "returned"):
                case[field+"_delta"] = case["dated"][field] - case["native"][field]
            summary["answer_changed"] += row["native"]["final"] != row["dated"]["final"]
        cases.append(dict(case_id=key, answerable=bool(gold), comparable=bool(ref), arms=per))
    if (truth or len(cases) != 50 or sum(c["answerable"] for c in cases) != 44
            or sum(c["comparable"] for c in cases) != 39 or usage != Counter(frozen["physical"])
            or usage["calls"] > LIMIT):
        raise ValueError("cohort or usage drift")
    for rank in plan.RANKERS:
        for f, sub in (("exact", "comparable"), ("cite", "answerable"), ("false_return", "reject")):
            diff = [c["arms"][rank][f+"_delta"] for c in cases
                    if (not c["answerable"] if sub == "reject" else c[sub])]
            totals[rank][f+"_diff"] = dict(n=len(diff), gain=diff.count(1), loss=diff.count(-1),
                  pp=100*sum(diff)/len(diff), ci95_pp=multi.interval(diff))
    print("DATE_RESULT", json.dumps(dict(schema=SCHEMA, scope="new fits among previous overflows only; fixed 50 development questions",
          digest=digest, trace=frozen["trace"], physical=usage, model=multi.REV, qa_accuracy=None,
          totals=totals, reader_p95_ms={k: sorted(v)[ceil(.95*len(v))-1] for k, v in times.items()})), flush=True)
    for c in cases:
        print("DATE_CASE", json.dumps(c, separators=(",", ":")))


if __name__ == "__main__":
    op, root, digest, *rest = sys.argv[1:]
    if op == "freeze":
        asyncio.run(freeze(Path(root), digest))
    elif op == "score":
        score(Path(root), digest, Path(rest[0]))
    else:
        raise ValueError("unknown command")
