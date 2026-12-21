"""Blind personal-history recovery with abstention on possible counterevidence.

Only the original empty plans may change. Keep the earlier screens for
counterexamples, never pass their decisions alone to the Reader. No default policy or claim of entailment.
"""
import asyncio
from collections import Counter
from datetime import datetime
import json
from itertools import combinations
from math import ceil
from pathlib import Path
import re
import sys
import tempfile
from time import perf_counter

SELF = re.compile(r"\b(i|me|my|mine|we|our|ours)\b", re.I)
OTHER = re.compile(r"\b(you|your|assistant|recommend\w*|suggest\w*|advi[cs]\w*|should|could|would)\b", re.I)
ADVICE = re.compile(r"\b(you (?:can|could|may|might|should)|try|consider|for example|tips|recommend\w*|suggest\w*|make sure|avoid|do not|don't)\b", re.I)
STATE = re.compile(
    r"\b(?:correct\w*|actually|revis\w*|chang\w*|mov\w*|replac\w*|instead|reschedul\w*|"
    r"previous\w*|formerly|updated?|no longer|cancel\w*|unless|except\w*|never|"
    r"you (?:said|wrote|told|asked|mention\w*|were|are|had|have|did|do|don't|didn't)|"
    r"your \w+(?: \w+){0,3} (?:was|is|has|had|will|would|cannot|does))\b", re.I)
SCHEMA = "v8-personal-recovery/3"
DIAGNOSTICS = ("advice", "context", "veto")
ARMS = ("reminder",)
MAX_CALLS = 100


def advice_only(role, body):
    """A proposal heuristic, not a proof of independence. Assess omissions at scoring."""
    return (role == "assistant" and bool(ADVICE.match(body.strip())) and not STATE.search(body)
            and not re.search(r"[.!?;\n:](?=.)|\b(?:but|although|because|since|except|unless)\b",
                              body.strip(), re.I | re.S))


def host_roles(query, corpus, rows):
    """A speaker prefix inside free text never establishes role or identity."""
    if query["case_id"] != corpus["case_id"]:
        raise ValueError("wrong case")
    cutoff = datetime.fromisoformat(query["question_date"])
    if cutoff.utcoffset() is None:
        raise ValueError("missing timezone")
    authority = {}
    for session in corpus["sessions"]:
        for i, t in enumerate(session["turns"]):
            key = f"{session['source_id']}.t{i:04d}"
            if key in authority:
                raise ValueError("duplicate source")
            authority[key] = (t["role"], t["content"], datetime.fromisoformat(session["occurred_at"]))
    roles = {}
    for m in rows:
        role, body, when = authority[m.id]
        if (role not in ("assistant", "user") or m.id in roles or m.metadata.get("excerpt")
                or m.text != role + ": " + body or when.utcoffset() is None
                or m.occurred_at != when or when > cutoff):
            raise ValueError("guarded role, body or time drift")
        roles[m.id] = (role, body)
    return roles


def support_sets(keys, required, hits):
    """Only whole first-person candidates, at most 3 per trial plus protected updates."""
    if len(keys) > 8 or len(set(keys)) != len(keys) or set(keys) != set(hits):
        raise ValueError("invalid candidate identities")
    for n in range(1, min(len(keys), 3) + 1):
        for chosen in combinations(keys, n):
            # Adding a source must contribute an anchor, a repeated witness or a required expansion.
            if all(hits[k] for k in chosen):
                yield chosen, tuple(k for k in required if k not in chosen)


def exclusions(mode, roles, updates):
    if mode not in ("strict", "speaker", "author_probe"):
        raise ValueError("unknown policy")
    return {k for k in updates if roles[k][0] == "assistant" and (
        mode == "author_probe" or mode == "speaker" and advice_only(*roles[k]))}


# Abstain if an assistant turn could invalidate a personal statement. These
# lexical checks cannot prove independence. Test an advice allowlist separately
# from the looser counterevidence screen. Neither grants authority to a source.
REVISION = re.compile(
    r"\b(?:correction|corrected|incorrect|wrong|mistake|actually|revised|updated|"
    r"replaced|changed|cancelled|canceled|postponed|rescheduled|moved|withdrawn|"
    r"revoked|expired|invalid|superseded|no longer|previously|formerly|rather than|"
    r"you (?:said|wrote|told|asked|reported|mention\w*|noted|confirmed|stated|"
    r"indicated|described|explained)|according to|as of|turns out)\b"
    r"|更正|取消|禁止|撤销|除外|不再|改为|变更", re.I)
QUALIFIER = re.compile(
    r"\b(?:except|unless|never|instead|prohibited|denied|only if|not yet|not anymore|"
    r"not the case|not valid|not approved|not filed|not signed|not accepted|not available|"
    r"without|ineligible|no such|no record|failed to)\b", re.I)
NEGATIVE = re.compile(r"\b(?:not|no|cannot|neither|nor)\b|[’']t\b", re.I)
FACT = re.compile(
    r"\b(?:is|are|was|were|has|had|have|did|does|do|will|can|could|would)\s+"
    r"(?:\w+[ -]){0,2}(?:not|no)\b|\b(?:isn|aren|wasn|weren|hasn|hadn|haven|didn|"
    r"doesn|won|can|couldn|wouldn)[’']t\b|\bcannot\b|"
    r"\b(?:you|your)\b[^.!?\n]{0,80}(?:\bnot\b|[’']t\b)", re.I)
IMPERATIVE = re.compile(
    r"^(?:(?:please|also|just)\s+)?(?:do not|don't|don’t|try not to|avoid|"
    r"make sure (?:not to|you don't)|remember (?:not to|to)|be careful not to)\b", re.I)
GENERIC = re.compile(
    r"^(?:if |when |while |to |you (?:can|could|may|might|should) |"
    r"consider |try |feel free |here (?:are|is) |i (?:can|hope|suggest|recommend) )", re.I)
MIXED = re.compile(r"[,;:]|\b(?:but|although|because|since|however|unless|except|and|or)\b", re.I)


def scope_decision(mode, roles, updates):
    """Return a veto category without logging source text or identifiers."""
    if mode not in DIAGNOSTICS:
        raise ValueError("unknown gate")
    for k, (role, body) in roles.items():
        if role == "assistant" and REVISION.search(body):
            return "revision"
        if role == "user" and k not in updates and REVISION.search(body):
            return "unbound_user_revision"
    for k, u in updates.items():
        role, body = roles[k]
        if role != "assistant":
            continue
        if mode == "advice" and QUALIFIER.search(body):
            return "qualification"
        # Inspect the exact original update, not an arbitrary matching keyword.
        full = role + ": " + body
        if not 0 <= u.span.start < u.span.end <= len(full):
            raise ValueError("update bounds")
        span = full[u.span.start:u.span.end].removeprefix("assistant: ")
        if QUALIFIER.search(span):
            return "qualification"
        linked = False
        for line in re.split(r"(?<=[.!?])\s+|\n+", span):
            line = re.sub(r"^\s*(?:(?:[-*•]+|\d+[.)])\s*)?", "", line)
            if not NEGATIVE.search(line):
                continue
            linked = True
            if IMPERATIVE.match(line) and not MIXED.search(line) and len(NEGATIVE.findall(line)) == 1:
                continue
            if FACT.search(line) or IMPERATIVE.match(line):
                return "possible_fact"
            if mode == "advice":
                return "ambiguous"
            # Veto-only is a risk ablation. Unknown forms can conceal a conflicting fact.
            if mode == "context" and not GENERIC.match(line):
                return "ambiguous"
        if not linked:
            return "unclassified_change"
        # An instruction in one sentence cannot explain a second negation.
        check = NEGATIVE if mode == "advice" else FACT
        if check.search(full[:u.span.start]) or check.search(full[u.span.end:]):
            return "other_negation"
    return "propose"


# Intentionally much narrower than the diagnostic policies. Treat a full turn
# as optional only for a plain reminder of a topic repeated in the question.
# No "do not use ...", new value, extra sentence, new object or embedded date.
REMINDER = re.compile(
    r"(?:please )?(?:do not|don't|don’t) forget (?:the |your )?"
    r"(?P<topic>[a-z]+(?: [a-z]+){0,3})[.!]?", re.I | re.ASCII)


def reminder_gate(question, roles, updates):
    """Further restrict the advice arm. It cannot restore a vetoed packet."""
    verdict = scope_decision("advice", roles, updates)
    if verdict != "propose":
        return verdict
    for k in updates:
        role, body = roles[k]
        if role == "user":
            continue
        match = REMINDER.fullmatch(body.strip()) if role == "assistant" else None
        if not match:
            return "unresolved_directive"
        topic = match["topic"].casefold()
        if (re.search(r"\b(?:earlier|old|original|prior|new|previous|last|next|now|"
                      r"not|no|to|is|was|at|before|after|today|tomorrow|yesterday)\b", topic)
                or not re.search(r"\b" + re.escape(topic) + r"\b", question.casefold())):
            return "unbound_topic"
    return "propose"


def select(question, bundle, roles, diagnostics, count, mode):
    from agent_memory.retrieval.evidence import SourceEvidence
    from . import v8_qwen_native_budget as native
    plan = native.plan
    records = bundle.relevant_memories
    terms = {plan._term_key(t) for t in plan.query_content_anchors(question)}
    updates = {m.id: u for m in records if (u := plan._update_interval(m, terms))}
    if set(updates) != set(diagnostics["update_ids"]):
        raise ValueError("original update group drift")
    # Keep the entire turn for every retained update, including author and any
    # antecedent outside the matched interval. Never trim a correction to fit.
    if mode != "reminder":
        raise ValueError("the diagnostic screens cannot authorize a recovery")
    decision = reminder_gate(question, roles, updates)
    if decision != "propose":
        return None, [], 0, decision
    optional = exclusions("author_probe", roles, updates)
    protected = [k for k in updates if k not in optional]
    full = {m.id: SourceEvidence.from_quote(m.id, m.text) for m in records}
    hits = {}
    for m in records:
        role, body = roles[m.id]
        keys = terms.intersection(map(plan._term_key, plan.lexical_terms(body)))
        if role == "user" and keys:
            hits[m.id] = keys
    best, trials = None, 0
    for keys, reserved in support_sets(list(hits), protected, hits):
        if not any(SELF.search(roles[k][1]) for k in keys):
            continue
        refs = tuple(full[k] for k in (*keys, *reserved))
        packet = plan.minimum_evidence(bundle, question, ((refs,),), count_input=count,
                                      input_budget=native.CAP, item_limit=native.src.DEPTH)
        trials += 1
        if packet.status != "covered":
            continue
        if set(packet.citations) != set(refs) or not 0 < packet.input_tokens <= native.CAP:
            raise ValueError("partial or over-budget source group")
        covered = set().union(*(hits[k] for k in keys))
        # Prefer topic coverage, then complementary support and original ordering.
        score = (len(covered), sum(len(hits[k]) for k in keys),
                 sum(8 - i for i, m in enumerate(records) if m.id in keys), -packet.input_tokens)
        if best is None or score > best[0]:
            best = score, packet
    return (best[1] if best else None), sorted(optional), trials, decision


def eligible(q, diagnostics, packet):
    return (not packet.citations and not packet.prompt and packet.status == "over_budget"
            and diagnostics.get("branch") == "mandatory_update" and bool(diagnostics.get("update_ids"))
            and bool(SELF.search(q)) and not OTHER.search(q))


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
    count, predict, usage = multi.load(root / "qwen35")
    runtime, planner = native.bind(count)
    read = multi.runner(count, predict)
    rows = {}
    with tempfile.TemporaryDirectory() as tmp:
        for i, (raw, f) in enumerate(zip(json.loads(blind.read_bytes())["rows"], frozen["rows"], strict=True)):
            q, c = raw["query"], raw["corpus"]
            if set(q) != {"case_id", "question", "question_date"} or q["case_id"] != f["case_id"]:
                raise ValueError("invalid blind query")
            c = plan.visible(q, c, {s["source_id"]: s["occurred_at"] for s in c["sessions"]})
            async def observe(memory, question, plans, snap, diag, counter, bound, reader):
                old = plans["joint_rescue"]
                result = dict(branch=diag["branch"], spans=src.coordinates(old.citations),
                              tokens=old.input_tokens or 0, arms={})
                if not eligible(question, diag, old):
                    return result
                roles = host_roles(q, c, snap.relevant_memories)
                sent = {}
                for mode in ARMS:
                    started = perf_counter()
                    packet, omitted, trials, decision = select(question, snap, roles, diag, counter, mode)
                    result["arms"][mode] = item = dict(omitted=omitted, trials=trials, decision=decision,
                        selection_ms=round(1000 * (perf_counter()-started), 3))
                    if not packet:
                        continue
                    refs = packet.citations
                    actual = await memory.prepare_evidence(question, ((refs,),), reader=bound,
                                              input_budget=native.CAP, item_limit=src.DEPTH)
                    if actual != packet or count(multi.MultiReader.render(packet.prompt)) != packet.input_tokens:
                        raise ValueError("revalidated packet or token drift")
                    if packet.prompt not in sent:
                        if usage["calls"] >= MAX_CALLS:
                            raise ValueError("physical call limit exceeded")
                        rec = await reader(memory, question, refs, packet.prompt)
                        if rec["calls"] != 1 or rec["input"] != packet.input_tokens:
                            raise ValueError("dispatch drift")
                        sent[packet.prompt] = dict(**rec, spans=src.coordinates(refs), dispatch=usage["calls"])
                    item["rec"] = sent[packet.prompt]
                return result
            rows[q["case_id"]] = {}
            for rank in plan.RANKERS:
                x = await native.replan(Path(tmp)/f"{i}-{rank}.db", q, c, rank, f["rankers"][rank],
                                        planner, count, read, on_plans=observe)
                if "arms" not in x and x["joint_rescue"]["status"] == "unsafe_input":
                    x = dict(branch="unsafe_input", spans=[], tokens=0, arms={})
                if "arms" not in x or runtime.receipts:
                    raise ValueError("unexpected dispatch path")
                rows[q["case_id"]][rank] = x
            print("RESCUE_FREEZE", i+1, usage["calls"], flush=True)
    src.dev.write_new(root/"rescue.json", dict(schema=SCHEMA, trace=digest, model=multi.REV,
                                               rows=rows, physical=dict(usage)))


def score(root, digest, data):
    from . import v8_qwen_native_budget as native
    src, plan, multi = native.src, native.plan, native.multi
    path = root / "rescue.json"
    frozen = json.loads(path.read_bytes())
    expected = plan.development_ids()
    if (src.sha(path) != digest or frozen["trace"] != src.sha(root/"envelope-trace.json")
            or frozen["schema"] != SCHEMA or frozen["model"] != multi.REV
            or src.sha(data) != src.DATASET_SHA256 or set(frozen["rows"]) != expected):
        raise ValueError("scoring identity mismatch")
    truth = {key: r for r in json.loads(data.read_bytes())
             if (key := "case-"+src.stable(r["question_id"])[:24]) in expected}
    totals, physical, cohort, times, cases = {}, {}, Counter(), {}, []
    for key, ranks in frozen["rows"].items():
        raw = truth.pop(key)
        gold = {} if "_abs" in raw["question_id"] else src.labels(raw)
        ref = src.literal_digest(raw["answer"]) if gold else None
        dates = {f"session-{i:04d}": plan.timestamp(t) for i, t in enumerate(raw["haystack_dates"])}
        unavailable = any(dates[k.split(".")[0]] > plan.timestamp(raw["question_date"]) for k in gold)
        labels = dict(answerable=int(bool(gold)), comparable=int(bool(ref)), unavailable=int(unavailable))
        cohort.update(labels)
        per = {}
        if set(ranks) != set(plan.RANKERS):
            raise ValueError("missing ranker")
        for rank, old in ranks.items():
            spans = old["spans"]
            if (bool(spans) != bool(old["tokens"]) or not 0 <= old["tokens"] <= native.CAP
                    or old["arms"] and (spans or set(old["arms"]) != set(ARMS))):
                raise ValueError("existing packet modified or arm missing")
            before = src.coverage(spans, gold)["all_full"]
            for mode in ARMS:
                name = rank+"_"+mode
                item = old["arms"].get(mode, {})
                omitted = set(item.get("omitted", []))
                rec = item.get("rec")
                m = dict(eligible=int(bool(item)), empty=int(not spans), before=before, after=before,
                         recovered=int(bool(rec)), omitted=len(omitted), risk=int(bool(omitted & gold.keys())),
                         trials=item.get("trials", 0), unsafe=int(old["branch"] == "unsafe_input"),
                         selection_ms=item.get("selection_ms", 0), exact=0, gain=0)
                if item:
                    m["gate_"+item["decision"]] = 1
                if rec:
                    if item["decision"] != "propose":
                        raise ValueError("vetoed dispatch")
                    if (rec["calls"] != 1 or not 0 < rec["input"] <= native.CAP
                            or not 0 <= rec["output"] <= native.OUT or not rec["spans"]
                            or omitted.intersection(k for k, _, _ in rec["spans"])):
                        raise ValueError("invalid dispatch")
                    ident = rec["dispatch"]
                    if physical.setdefault(ident, (key, rank, rec)) != (key, rank, rec):
                        raise ValueError("physical call collision")
                    after = src.coverage(rec["spans"], gold)["all_full"]
                    cite = src.coverage(rec["declared"], gold)["all_full"]
                    read = native.h.metrics(rec, gold, ref, after)
                    m.update(after=after, gain=after-before, full_cite=cite,
                             exact_full_cite=cite*read["exact"], dropped_gold=m["risk"],
                             unavailable_return=int(unavailable)*read["returned"],
                             explicit_abstain=int(rec["status"] == "explicit_abstain"),
                             recovered_comparable=int(bool(ref)), **read)
                    times.setdefault(name, []).append(rec["ms"])
                per[name] = m
                totals.setdefault(name, Counter()).update(m)
        cases.append(dict(case_id=key, arms=per, **labels))
    used = Counter()
    for _, _, rec in physical.values():
        used.update(calls=1, input=rec["input"], output=rec["output"])
    if (truth or len(cases) != 50 or cohort != Counter(answerable=44, comparable=39, unavailable=3)
            or set(physical) != set(range(1, len(physical)+1)) or used != Counter(frozen["physical"])
            or len(physical) > MAX_CALLS):
        raise ValueError("cohort or usage drift")
    for name, counts in totals.items():
        for metric, subset in (("gain", "answerable"), ("exact", "comparable")):
            delta = [c["arms"][name][metric] for c in cases if c[subset]]
            counts[metric+"_delta_pp"] = 100 * sum(delta) / len(delta)
            counts[metric+"_ci95_pp"] = multi.interval(delta)
        if name in times:
            t = sorted(times[name])
            for q in (50, 95):
                counts[f"dispatch_p{q}_ms"] = t[ceil(q/100*len(t))-1]
    print("RESCUE_RESULT", json.dumps(dict(scope="50 development; inference only on changed empty plans",
          schema=SCHEMA, model=multi.REV, digest=digest, trace=frozen["trace"], physical=used,
          cohort=cohort, qa_accuracy=None, totals=totals)), flush=True)
    for c in cases:
        print("RESCUE_CASE", json.dumps(c, separators=(",", ":")))


if __name__ == "__main__":
    op, root, digest, *rest = sys.argv[1:]
    if op == "freeze":
        asyncio.run(freeze(Path(root), digest))
    elif op == "score":
        score(Path(root), digest, Path(rest[0]))
    else:
        raise ValueError("unknown command")
