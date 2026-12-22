"""Development-only narrow lexical event/day binding and arithmetic diagnostic.

Not a DateWitness issuer, a semantic verifier, or a deployable reader. All
proposals use benchmark wall-clock assumptions and are frozen before labels.
"""
import argparse
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
import re
from collections import Counter

from .public_retrieval import DATASET_SHA256, blind_sessions, sha, stable, terms
from .v8_candidate_depth import MAX_CHARS, _read_selected, labelled_turn_ids, ranked_turns
from .v8_preflight import PROTOCOL_DIR, verify_protocol
from .v8_temporal_surface_audit import surfaces, propose_relative_day, ANCHOR_PROVENANCE

SCHEMA = "v8-shadow-day-binding/1"
STOP = set("a an the i me my we our you your he she they it its was were is are be been did do does had has have to of for in on at by with from as and or that this then after before when what how many days day".split())
RISK = re.compile(r"\b(?:not|never|no|didn['’]t|wasn['’]t|isn['’]t|don['’]t|would|could|might|may|will|shall|plan(?:ned|ning|s)?|hope(?:d|s)?|intend(?:ed|s)?|if|suppose|hypothetical|cancel(?:led|ed|s)?|postpone(?:d|s)?|reschedule(?:d|s)?|instead|actually|correction|said|told|asked|quoted|scheduled|expected)\b|[\"“”]", re.I)


def keywords(text):
    return set(terms(text)) - STOP


def endpoints(question):
    """Recognize only explicit two-event calendar-day questions."""
    q = question.strip().rstrip("?").strip()
    m = re.fullmatch(r"how many days (?:(?:passed|elapsed|were there) )?between (.+?) and (.+)", q, re.I)
    if m:
        a, b = m.groups()
        # Multiple conjunctions cannot be bound unambiguously by this grammar.
        if re.search(r"\band\b", b, re.I):
            return None
        mode = "absolute"
    else:
        m = re.fullmatch(r"how many days (after|before) (.+?) (?:did|was|were) (.+)", q, re.I)
        if not m:
            return None
        relation, a, b = m.groups()
        if relation.casefold() == "before":
            a, b = b, a
        mode = "ordered"
    ka, kb = keywords(a), keywords(b)
    if len(ka) < 2 or len(kb) < 2 or ka == kb or not (ka-kb) or not (kb-ka):
        return None
    return mode, ka, kb


def clauses(turn, source, anchor):
    # Sentence boundary requires whitespace/end, avoiding an ISO decimal split.
    # No clause is accepted as semantic truth; even positive clauses may be false.
    out = []
    text = turn["content"]
    for m in re.finditer(r"[^.!?\n]+(?:[.!?]+(?=\s|$)|$)|[^.!?\n]+", text):
        fragment = m.group()
        hits = surfaces(fragment)
        keys = keywords(fragment)
        blocked = turn["role"] != "user" or bool(RISK.search(fragment))
        day = None
        if len(hits) == 1:
            kind, a, b, day = hits[0]
            if kind == "relative":
                day = propose_relative_day(fragment[a:b], anchor)
            keys = keywords(fragment[:a] + " " + fragment[b:])
            if day is not None and date.fromisoformat(day) > anchor.date():
                blocked = True
        if len(hits) != 1 or day is None:
            blocked = True
        out.append({"source": source, "start": m.start(), "end": m.end(),
                    "text_sha256": sha256(text.encode()).hexdigest(),
                    "anchor": anchor.isoformat(), "anchor_provenance": ANCHOR_PROVENANCE,
                    "keys": sorted(keys), "day": day, "blocked": blocked,
                    "risk": bool(RISK.search(fragment)),
                    "has_surface": bool(hits)})
    return out


def match_endpoint(rows, endpoint, other):
    """Fail closed on multiple candidate clauses or competing risky claims."""
    candidates = []
    for row in rows:
        hit = endpoint.intersection(row["keys"])
        if len(hit) < 2 or 3*len(hit) < 2*len(endpoint) or not hit.intersection(endpoint-other):
            continue
        if row["blocked"]:
            if row["risk"] or row["has_surface"]:
                return None, "competing_or_unusable_claim"
            continue
        candidates.append(row)
    if len(candidates) != 1:
        return None, "missing_or_ambiguous_endpoint"
    return candidates[0], "unique_lexical_candidate"


def propose(question, rows):
    parsed = endpoints(question)
    if parsed is None:
        return {"status": "unsupported_question"}
    mode, a, b = parsed
    x, xr = match_endpoint(rows, a, b)
    y, yr = match_endpoint(rows, b, a)
    if x is None or y is None:
        return {"status": "unbound", "first": xr, "second": yr}
    if (x["source"], x["start"], x["end"]) == (y["source"], y["start"], y["end"]):
        return {"status": "same_clause"}
    delta = (date.fromisoformat(y["day"])-date.fromisoformat(x["day"])).days
    if mode == "ordered" and delta < 0:
        return {"status": "direction_conflict"}
    return {"status": "hypothesis", "days": abs(delta) if mode == "absolute" else delta,
            "bindings": [{k:r[k] for k in ("source","start","end","text_sha256","anchor","anchor_provenance","day")} for r in (x,y)]}


def freeze(prepared):
    pins = verify_protocol(PROTOCOL_DIR)["artifacts"]
    names = ("development.case-ids.json", "queries.jsonl", "corpus.jsonl")
    for name in names:
        if sha(prepared/name) != pins[name]:
            raise ValueError("input drift: "+name)
    selected = set(json.loads((prepared/names[0]).read_text()))
    if len(selected) != 50:
        raise ValueError("cohort drift")
    queries = _read_selected(prepared/names[1], selected)
    records = _read_selected(prepared/names[2], selected)
    results = []
    for key in sorted(selected):
        q, record = queries.pop(key), records.pop(key)
        if set(q) != {"case_id","question","question_date"}:
            raise ValueError("unexpected question metadata")
        blind_sessions(record)
        cutoff = datetime.fromisoformat(q["question_date"])
        if cutoff.utcoffset() is None:
            raise ValueError("missing cutoff offset")
        visible = []
        by_source = {}
        for session in record["sessions"]:
            anchor = datetime.fromisoformat(session["occurred_at"])
            if anchor.utcoffset() is None:
                raise ValueError("missing source offset")
            if anchor > cutoff:
                continue
            visible.append(session)
            for i, turn in enumerate(session["turns"]):
                source = f"{session['source_id']}.t{i:04d}"
                if source in by_source:
                    raise ValueError("duplicate source")
                by_source[source] = (turn, anchor)
        rank = ranked_turns(q["question"], {"case_id": key, "sessions": visible})
        arms = {}
        for depth in (8,64):
            rows = []
            for source, size in rank[:depth]:
                if size <= MAX_CHARS:
                    turn, anchor = by_source[source]
                    rows.extend(clauses(turn, source, anchor))
            arms[str(depth)] = propose(q["question"], rows)
        results.append({"case_id":key,"arms":arms})
    return {"schema":SCHEMA,"inputs":{n:pins[n] for n in names},"rows":results}


def exact_days(reference):
    # Do not silently coerce ranges, approximations, or other units.
    if type(reference) is int:
        return reference if reference >= 0 else None
    if type(reference) is not str:
        return None
    m = re.fullmatch(r"\s*(\d{1,6})(?:\s+days?)?\.?\s*", reference, re.I|re.ASCII)
    return int(m.group(1)) if m else None


def score(prepared, frozen, expected_sha, data):
    if sha(frozen) != expected_sha:
        raise ValueError("frozen digest drift")
    artifact = json.loads(frozen.read_text())
    if artifact != freeze(prepared):
        raise ValueError("independent blind replay drift")
    if sha(data) != DATASET_SHA256:
        raise ValueError("evaluator data drift")
    by_case = {r["case_id"]:r["arms"] for r in artifact["rows"]}
    report = []
    for raw in json.loads(data.read_text()):
        key = "case-" + stable(raw["question_id"])[:24]
        if key not in by_case:
            continue
        arms = by_case.pop(key)
        abstain = "_abs" in raw["question_id"]
        temporal = raw["question_type"] == "temporal-reasoning"
        required, unusable = labelled_turn_ids(raw)
        reference = exact_days(raw.get("answer")) if temporal and not abstain else None
        row = {"case_id": key,"temporal":temporal,"abstention":abstain,
               "reference_exact_days":reference is not None,"arms":{}}
        for depth, p in arms.items():
            item = {"status":p["status"],"labelled_sources":None,"exact_match":None}
            if p["status"] == "hypothesis":
                sources = {x["source"] for x in p["bindings"]}
                item["labelled_sources"] = bool(required) and not unusable and sources <= required
                item["exact_match"] = p["days"] == reference if reference is not None else None
            row["arms"][depth] = item
        report.append(row)
    if by_case or len(report) != 50:
        raise ValueError("incomplete evaluator cohort")
    summary = {}
    for depth in ("8","64"):
        emitted = [r for r in report if r["arms"][depth]["status"] == "hypothesis"]
        summary[depth] = {
            "status_counts":dict(Counter(r["arms"][depth]["status"] for r in report)),
            "emitted":len(emitted),
            "on_abstention":sum(r["abstention"] for r in emitted),
            "on_non_temporal":sum(not r["temporal"] for r in emitted),
            "labelled_sources":sum(r["arms"][depth]["labelled_sources"] is True for r in emitted),
            "scorable_exact_days":sum(r["arms"][depth]["exact_match"] is not None for r in emitted),
            "exact_matches":sum(r["arms"][depth]["exact_match"] is True for r in emitted),
        }
    return {"schema":SCHEMA,"frozen_sha256":expected_sha,"summary":summary,
            "cases":report,"model_calls":0,"formal_gate":False,"qa_accuracy":None,
            "scope":"shadow lexical day hypotheses, assumed benchmark calendar, exact numeric diagnostic only"}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=("freeze","score"))
    for name in ("prepared","frozen","data","output"):
        p.add_argument("--"+name,type=Path)
    p.add_argument("--frozen-sha256")
    a = p.parse_args()
    result = freeze(a.prepared) if a.command == "freeze" else score(a.prepared,a.frozen,a.frozen_sha256,a.data)
    with a.output.open("x",encoding="utf-8") as f:
        json.dump(result,f,ensure_ascii=False,allow_nan=False)
    print(sha(a.output))


if __name__ == "__main__":
    main()
