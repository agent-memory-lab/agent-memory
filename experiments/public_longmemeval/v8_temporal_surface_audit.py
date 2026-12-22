"""Development-only, gold-blind inventory of source-bound date expressions.

Surface matches are not verified event dates. In particular a session timestamp,
an ISO string, a future plan, and a reference to another event are not
interchangeable. No DateWitness is created; no answer or policy is proposed.
Only counts and digests leave the temporary runner.
"""
import argparse
from collections import Counter
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re

from .public_retrieval import DATASET_SHA256, blind_sessions, sha, stable
from .v8_candidate_depth import MAX_CHARS, _read_selected, labelled_turn_ids, ranked_turns
from .v8_preflight import PROTOCOL_DIR, verify_protocol

SCHEMA = "v8-temporal-surface-audit/3"
RELATIVE_POLICY = "session-anchor-exact-day-proposal/1"
# public_retrieval.timestamp attaches UTC to the upstream wall clock;
# it does not observe a real timezone or a per-turn utterance clock.
ANCHOR_PROVENANCE = "benchmark-session-wall-clock/assumed-utc"

MONTHS = ("January February March April May June July August September October November December".split())
MONTH = "(?:" + "|".join(m if len(m) == 3 else m[:3] + "(?:" + m[3:] + ")?" for m in MONTHS) + "|Sept)"
MONTH_NUM = {m[:3].casefold(): i for i,m in enumerate(MONTHS,1)}
ISO = re.compile(r"(?<![\w-])(\d{4})-(\d{2})-(\d{2})(?![\d-])")
ABSOLUTE = re.compile(r"\b(" + MONTH + r")\s+(\d{1,2})(?:st|nd|rd|th)?(?:,\s*|\s+)(\d{4})\b", re.I)
DAY_MONTH = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + MONTH + r")\s+(\d{4})\b", re.I)
PARTIAL = re.compile(r"\b" + MONTH + r"\s+\d{1,2}(?:st|nd|rd|th)?\b", re.I)
RELATIVE = re.compile(r"\b(?:today|yesterday|tomorrow|tonight|(?:last|next|this)\s+(?:week|month|year|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)|(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|a|an)\s+(?:days?|weeks?|months?|years?)\s+(?:ago|later|before|after))\b", re.I)
WEEKDAY = re.compile(r"\b(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)s?\b", re.I)
NUMERIC = re.compile(r"(?<![\w/])\d{1,2}/\d{1,2}(?:/\d{2,4})?(?![\w/])")
KINDS = ("iso", "absolute_text", "partial", "relative", "weekday", "ambiguous_numeric", "invalid_calendar")


def valid_day(year, month, day):
    try:
        return date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return None


def surfaces(text):
    """Return original character ranges; only complete valid dates normalize.

    Even a normalized day has no verified event identity or time semantics.
    """
    found = []
    def add(match, kind, normalized=None):
        a,b = match.span()
        if not any(a < end and start < b for _,start,end,_ in found):
            found.append((kind,a,b,normalized))
    for m in ISO.finditer(text):
        day = valid_day(*m.groups())
        add(m,"iso" if day else "invalid_calendar",day)
    for pattern, order in ((ABSOLUTE,(2,0,1)),(DAY_MONTH,(2,1,0))):
        for m in pattern.finditer(text):
            v = m.groups()
            day = valid_day(v[order[0]],MONTH_NUM[v[order[1]][:3].casefold()],v[order[2]])
            add(m,"absolute_text" if day else "invalid_calendar",day)
    for pattern, kind in ((PARTIAL,"partial"),(RELATIVE,"relative"),(WEEKDAY,"weekday"),(NUMERIC,"ambiguous_numeric")):
        for m in pattern.finditer(text):
            add(m,kind)
    return tuple(sorted(found,key=lambda row:row[1:3]))


def propose_relative_day(surface, anchor):
    """Narrow hypothesis, not a DateWitness or verified event date.

    Use the source's encoded calendar date, never the query date or runner
    clock. An explicit offset in a prepared record is not proof of its
    provenance: LongMemEval's UTC offset is a serialization assumption.
    No inferred year or ambiguous weekday.
    Reported speech, hypothetical events and session-day uncertainty still
    need semantic review; a successful proposal proves arithmetic only.
    """
    if type(anchor) is not datetime or anchor.utcoffset() is None:
        raise ValueError("relative proposal requires an explicit timezone")
    phrase = " ".join(surface.casefold().split())
    if phrase in ("today","yesterday","tomorrow"):
        delta = {"today":0,"yesterday":-1,"tomorrow":1}[phrase]
    else:
        match = re.fullmatch(r"(\d{1,4}|one|two|three|four|five|six|seven|eight|nine|ten|a)\s+days?\s+ago",phrase)
        if not match:
            return None
        number = match.group(1)
        words = dict(zip(("a","one","two","three","four","five","six","seven","eight","nine","ten"),
                         (1,1,2,3,4,5,6,7,8,9,10),strict=True))
        delta = -int(number) if number.isascii() and number.isdigit() else -words.get(number,10000)
        if not -3660 <= delta <= 0:
            return None
    try:
        return (anchor.date() + timedelta(days=delta)).isoformat()
    except OverflowError:
        return None


def turn_inventory(record, question_date):
    blind_sessions(record)
    cutoff = datetime.fromisoformat(question_date)
    if cutoff.tzinfo is None:
        raise ValueError("question timezone required")
    sessions = []
    inventory = {}
    for session in record["sessions"]:
        when = datetime.fromisoformat(session["occurred_at"])
        if when.tzinfo is None:
            raise ValueError("source timezone required")
        if when > cutoff:
            continue
        sessions.append(session)
        for i, turn in enumerate(session["turns"]):
            key = f"{session['source_id']}.t{i:04d}"
            if key in inventory:
                raise ValueError("duplicate source occurrence")
            text = turn["role"] + ": " + turn["content"]
            spans = surfaces(text)
            counts = dict(Counter(kind for kind,_,_,_ in spans))
            proposals = tuple((start,end,propose_relative_day(text[start:end],when))
                              for kind,start,end,_ in spans if kind == "relative")
            counts["relative_exact_proposal"] = sum(day is not None for _,_,day in proposals)
            counts["relative_unresolved"] = sum(day is None for _,_,day in proposals)
            # Bind every surface to the exact source text without publishing it.
            payload = (key, session["occurred_at"], sha256(text.encode()).hexdigest(), spans,
                       RELATIVE_POLICY, ANCHOR_PROVENANCE, proposals)
            digest = sha256(json.dumps(payload,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
            inventory[key] = {"counts":counts,"digest":digest, "role":turn["role"],
                              "anchor_provenance":ANCHOR_PROVENANCE,
                              "proposal_days":sorted({day for _,_,day in proposals if day is not None})}
    return {"case_id":record["case_id"],"sessions":sessions},inventory


def freeze(prepared):
    pins = verify_protocol(PROTOCOL_DIR)["artifacts"]
    names = ("development.case-ids.json","queries.jsonl","corpus.jsonl")
    for name in names:
        if sha(prepared/name) != pins[name]:
            raise ValueError("frozen input drift: "+name)
    selected = set(json.loads((prepared/names[0]).read_text()))
    if len(selected) != 50:
        raise ValueError("development cohort drift")
    queries = _read_selected(prepared/names[1],selected)
    records = _read_selected(prepared/names[2],selected)
    rows = []
    for key in sorted(selected):
        q = queries.pop(key)
        if set(q) != {"case_id","question","question_date"}:
            raise ValueError("unexpected query metadata")
        visible, inventory = turn_inventory(records.pop(key),q["question_date"])
        rank = ranked_turns(q["question"],visible)
        rows.append({"case_id":key,"inventory":inventory,
                     "candidate8":[k for k,n in rank[:8] if n <= MAX_CHARS],
                     "candidate64":[k for k,n in rank if n <= MAX_CHARS]})
    return {"schema":SCHEMA,"inputs":{n:pins[n] for n in names},"rows":rows}


def counts_for(keys,inventory):
    return {kind:sum(inventory[k]["counts"].get(kind,0) for k in keys)
            for kind in KINDS + ("relative_exact_proposal","relative_unresolved")}


def proposal_profile(keys, inventory):
    """Private inventory in, aggregate counts out; no dates or text published.

    Distinct sources/days are necessary diagnostics, never event bindings.
    A synthetic benchmark session timestamp cannot issue a trusted witness.
    """
    rows = [inventory[k] for k in keys]
    if any(r["anchor_provenance"] != ANCHOR_PROVENANCE or
           r["role"] not in ("user", "assistant") for r in rows):
        raise ValueError("unexpected proposal provenance")
    nonempty = [r for r in rows if r["proposal_days"]]
    users = [r for r in nonempty if r["role"] == "user"]
    assistants = [r for r in nonempty if r["role"] == "assistant"]
    return {
        "source_turns":len(nonempty),
        "user_turns":len(users),
        "assistant_turns":len(assistants),
        "distinct_days":len({d for r in nonempty for d in r["proposal_days"]}),
        "distinct_user_days":len({d for r in users for d in r["proposal_days"]}),
        "trusted_anchor_turns":0,
    }


def score(prepared, frozen, expected_sha, data):
    if sha(frozen) != expected_sha:
        raise ValueError("frozen digest drift")
    artifact = json.loads(frozen.read_text())
    if artifact != freeze(prepared):
        raise ValueError("independent blind replay drift")
    if sha(data) != DATASET_SHA256:
        raise ValueError("evaluator data drift")
    rows = {r["case_id"]:r for r in artifact["rows"]}
    report = []
    for raw in json.loads(data.read_text()):
        key = "case-" + stable(raw["question_id"])[:24]
        if key not in rows:
            continue
        r = rows.pop(key)
        if raw["question_type"] != "temporal-reasoning":
            continue
        required, unusable = labelled_turn_ids(raw)
        visible = set(r["inventory"])
        eligible = required & visible
        pools = {"visible_labelled":eligible,"candidate8":set(r["candidate8"]),
                 "candidate64":set(r["candidate64"])}
        item = {"case_id":key,"abstention":"_abs" in raw["question_id"],
                "required":len(required),"unusable":unusable,"visible_required":len(eligible)}
        for name, keys in pools.items():
            item[name] = counts_for(keys,r["inventory"])
            item[name+"_labelled_hits"] = counts_for(keys&eligible,r["inventory"])
            item[name+"_labelled_occurrences"] = len(keys&eligible)
            item[name+"_proposal_profile"] = proposal_profile(keys & eligible, r["inventory"])
        report.append(item)
    if rows:
        raise ValueError("incomplete evaluator cohort")
    assessable = [r for r in report if not r["abstention"] and r["required"] > 0
                  and not r["unusable"] and r["required"] == r["visible_required"]]
    summary = {}
    for pool in ("visible_labelled","candidate8","candidate64"):
        field = pool+"_labelled_hits"
        summary[pool] = {
            "questions":len(assessable),
            "with_two_proposal_turns":sum(r[pool+"_proposal_profile"]["source_turns"]>=2 for r in assessable),
            "with_two_distinct_days":sum(r[pool+"_proposal_profile"]["distinct_days"]>=2 for r in assessable),
            "with_two_distinct_user_days":sum(r[pool+"_proposal_profile"]["distinct_user_days"]>=2 for r in assessable),
            "with_user_proposal":sum(r[pool+"_proposal_profile"]["user_turns"]>0 for r in assessable),
            "with_assistant_proposal":sum(r[pool+"_proposal_profile"]["assistant_turns"]>0 for r in assessable),
            "trusted_anchor_turns":sum(r[pool+"_proposal_profile"]["trusted_anchor_turns"] for r in assessable),
            "with_iso":sum(r[field]["iso"]>0 for r in assessable),
            "with_two_iso":sum(r[field]["iso"]>=2 for r in assessable),
            "with_complete_date_surface":sum(r[field]["iso"]+r[field]["absolute_text"]>0 for r in assessable),
            "with_two_complete_date_surfaces":sum(r[field]["iso"]+r[field]["absolute_text"]>=2 for r in assessable),
            "with_relative":sum(r[field]["relative"]>0 for r in assessable),
            "with_exact_relative_proposal":sum(r[field]["relative_exact_proposal"]>0 for r in assessable),
            "with_two_exact_relative_proposals":sum(r[field]["relative_exact_proposal"]>=2 for r in assessable),
            "with_unresolved_relative":sum(r[field]["relative_unresolved"]>0 for r in assessable),
            "relative_exact_proposals":sum(r[field]["relative_exact_proposal"] for r in assessable),
            "relative_unresolved":sum(r[field]["relative_unresolved"] for r in assessable),
            "surface_counts":{k:sum(r[field][k] for r in assessable) for k in KINDS}}
    return {"schema":SCHEMA,"frozen_sha256":expected_sha,"temporal_cases":len(report),
            "assessable_nonabstention":len(assessable),"summary":summary,
            "model_calls":0,"qa_accuracy":None,"formal_gate":False,
            "relative_policy":RELATIVE_POLICY,"anchor_provenance":ANCHOR_PROVENANCE,
            "scope":"surface inventory and unverified calendar hypotheses only, no event/date binding or proof"}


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
