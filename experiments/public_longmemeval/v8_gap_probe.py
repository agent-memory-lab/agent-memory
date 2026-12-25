"""Blind development ablation before source approval. No claims about sufficiency.

Compare a small extractive plan within the same pool with a separate second
lookup over the authorized blind history. Never unlock a committed packet.
The host must independently validate the new source domain, contradictions,
prerequisites and current revisions before any answer could be delivered.
"""

import re
from datetime import datetime
from hashlib import sha256
from itertools import combinations, groupby

from .v8_firsthand_plan import _CHANGE
from .v8_fragment_packet import Fragment, Source
from .v8_locked_refill import locked_refill

_COMPARE = re.compile(r"\b(?:faster|slower|between|compared|first|after|before|difference)\b", re.I)
_FACT = re.compile(r"\b(?:\d+(?:[./:]\d+)*|ago|last|yesterday|recently)\b", re.I)
_REVISION = re.compile(
    r"\b(?:correction|corrected|wrong|no longer|except(?:ion)?|unless|retract\w*|"
    r"cancel\w*|replac(?:ed|ement)|revis\w*|reschedul\w*|"
    r"you (?:never|did not|didn't))\b|更正|撤回|改为|例外",
    re.I,
)
_CHOICE = re.compile(r"\b(?:decided|agreed|settled|chose|picked)\b", re.I)


def _terms(text):
    from agent_memory.retrieval.analyzer import lexical_terms
    from agent_memory.retrieval.coverage_plan import _term_key

    forms = {
        "met": "meet",
        "took": "take",
        "saw": "see",
        "loved": "love",
        "bought": "buy",
        "ran": "run",
        "found": "find",
        "went": "go",
    }
    return {_term_key(forms.get(word, word)) for word in lexical_terms(text)}


def _scope(question):
    if re.search(r"\b(?:how many times|total number|every time|all of)\b", question, re.I):
        return None  # Needs a closed inventory, not a handful of turns.
    if _CHOICE.search(question):
        return "decision"
    if re.search(r"\b(?:recommend|suggest)\w*\b", question, re.I):
        return "preference"
    if re.search(r"\b(?:we|our|you (?:said|told|mentioned))\b", question, re.I):
        return None
    if re.search(r"\b(?:remind|summari[sz]e|report|paper|study)\b", question, re.I):
        return "document"
    if re.search(r"\b(?:i|my|me|mine)\b", question, re.I):
        return "personal"
    return None


def _features(text, anchors):
    hits = _terms(text) & anchors
    fact = int(bool(_FACT.search(text)))
    return hits, fact


def _followup(scope, ids, sources, anchors):
    """One bounded lookup. No answer labels, task identifiers or assistant guesses."""
    from .v8_candidate_depth import MAX_CHARS

    if scope == "document" or not ids:
        return []
    session = ids[0].split(".")[0]
    scores = {}
    for key, src in sources.items():
        if (
            key in ids
            or len(src.text) > MAX_CHARS
            or re.search(r"<\|[^<>]+\|>|</?think>", src.text, re.I)
        ):
            continue
        if scope == "decision":
            if key.split(".")[0] == session:
                scores[key] = (-int(key.rsplit(".t", 1)[1]),)
            continue
        if not src.text.startswith("user: "):
            continue
        hits, fact = _features(src.text, anchors)
        if len(hits) >= min(2, len(anchors)) or any(t in hits for t in anchors if len(t) > 6):
            nearby = scope == "preference" and key.split(".")[0] == session
            scores[key] = (
                nearby,
                len(hits) + fact,
                len(hits),
                int(bool(_REVISION.search(src.text))),
            )
    return sorted(scores, key=scores.get, reverse=True)[:8]


def _decision_pairs(ids, live):
    """Require a proposal and immediate user uptake with a shared proper name."""
    for k in ids:
        prefix, index = k.rsplit(".t", 1)
        if prefix != ids[0].rsplit(".t", 1)[0]:
            continue
        nxt = f"{prefix}.t{int(index) + 1:04d}"
        if live[k].role != "assistant" or nxt not in live or live[nxt].role != "user":
            continue
        text = live[nxt].text[6:]
        if "?" in re.split(r"[.!]", text, maxsplit=1)[0] or _REVISION.search(text):
            continue
        names = set(re.findall(r"\b[A-Z][a-z]{3,}\b", live[k].text[11:]))
        if names.intersection(re.findall(r"\b[A-Z][a-z]{3,}\b", text)):
            if not re.search(
                r"\b(?:name|names|call|option|choose|choose from)\b", live[k].text, re.I
            ):
                continue
            yield k, nxt


def _grouped_rows(rows):
    """Only share adjacent identical observation stamps; keep every ordinal and field."""
    groups = [
        [stamp, [[i, *body] for i, _, *body in entries]]
        for stamp, entries in groupby(rows, key=lambda x: x[1])
    ]
    if [[i, stamp, *body] for stamp, batch in groups for i, *body in batch] != rows:
        raise ValueError("observation drift")
    return groups


def _select(
    question, date, scope, anchors, ids, live, render, count, *,
    audit=None, grouped_render=None,
):
    """Maximize complementary coverage, then prefer fewer original tokens.

    The optional audit is label-free and contains counts and reason codes only.
    It cannot change a proposal or authorize dropping an obligation.
    """
    if audit is not None:
        audit.update(attempts=0, budget_rejections=0, required=0, candidates=0)

    def rejected(reason):
        if audit is not None:
            audit["reason"] = reason
        return None

    def measure(refs):
        inventory = {r.source: live[r.source] for r in refs}
        plan = locked_refill(question, date, refs, inventory, render, count, refill=False)
        if audit is not None:
            audit["attempts"] += 1
            if not plan.refs and plan.tokens > 256:
                audit["budget_rejections"] += 1
        if not plan.refs and grouped_render is not None and len(refs) > 1:
            def grouped(question, cutoff, rows):
                groups = _grouped_rows(rows)
                if len(groups) == len(rows):
                    return render(question, cutoff, rows)
                return grouped_render(question, cutoff, groups)

            alternative = locked_refill(
                question, date, refs, inventory, grouped, count, refill=False
            )
            if alternative.refs:
                if alternative.refs != refs:
                    raise ValueError("grouped evidence drift")
                return alternative
        return plan

    def whole(k):
        return Fragment(k, live[k].revision, 0, len(live[k].text))

    def emit(plan):
        if plan.tokens != count(plan.prompt) or plan.tokens > 256:
            raise ValueError("full input drift")
        if audit is not None:
            audit["reason"] = "fit"
        return dict(
            coords=[[r.source, r.start, r.end, len(live[r.source].text)] for r in plan.refs],
            tokens=plan.tokens,
            fit=True,
        )

    if scope == "decision":
        pairs = list(_decision_pairs(ids, live))
        if not pairs:
            return rejected("decision_pair_missing")
        if any(
            _REVISION.search(live[k].text) for k in ids if k.split(".")[0] == ids[0].split(".")[0]
        ):
            return rejected("decision_revision_unresolved")
        origin, uptake = max(pairs)
        plan = measure((whole(origin), whole(uptake)))
        if plan.refs:
            return emit(plan)
        # Keep the user turn whole and the complete matched proposal line.
        for line in re.finditer(r"[^\n]+", live[origin].text):
            names = set(re.findall(r"\b[A-Z][a-z]{3,}\b", line.group()))
            if names.intersection(re.findall(r"\b[A-Z][a-z]{3,}\b", live[uptake].text)):
                part = Fragment(origin, live[origin].revision, line.start(), line.end())
                plan = measure((part, whole(uptake)))
                return emit(plan) if plan.refs else rejected("budget_blocked")
        return rejected("decision_excerpt_missing")

    role = "assistant" if scope == "document" else "user"
    hits = {k: _features(s.text, anchors) for k, s in live.items()}
    must = {
        k
        for k, s in live.items()
        if _REVISION.search(s.text) or (s.role == "user" and _CHANGE.search(s.text))
    }
    candidates = [k for k in ids if live[k].role == role and (hits[k][0] or k in must)]
    if audit is not None:
        audit.update(required=len(must), candidates=len(candidates))
    if not must.issubset(candidates):
        return rejected("required_role_or_scope_conflict")
    if scope == "document":
        # Never slice an exception. A numerical sentence must itself cite
        # query terms. Mid-source intervals retain speaker and date.
        if must:
            return rejected("document_revision_unresolved")
        if not candidates:
            return rejected("no_structural_plan")
        k = candidates[0]
        plan = measure((whole(k),))
        if plan.refs:
            return emit(plan)
        text = live[k].text
        sentences = []
        for m in re.finditer(r"\S.*?[.!?](?=\s|$)", text, re.S):
            terms, fact = _features(m.group(), anchors)
            if fact and len(terms) >= 2:
                sentences.append((len(terms), m.start(), m.end()))
        for _, start, end in sorted(sentences, reverse=True):
            plan = measure((Fragment(k, live[k].revision, start, end),))
            if plan.refs:
                return emit(plan)
        return rejected("document_excerpt_missing" if not sentences else "budget_blocked")

    compare = bool(_COMPARE.search(question))
    best = winner = None
    for size in range(1, 4):
        for keys in combinations(candidates, size):
            if not must.issubset(keys):
                continue
            covered = set().union(*(hits[k][0] for k in keys))
            if len(covered) < min(2, len(anchors)):
                continue
            facts = sum(hits[k][1] for k in keys)
            # A second dated observation can support the same attribute.
            evidence = min(facts, 2 if compare else 1) if scope == "personal" else 0
            if any(k not in must and len(hits[k][0]) < min(2, len(anchors)) for k in keys):
                continue
            repeated = len(set.intersection(*(hits[k][0] for k in keys))) if size > 1 else 0
            if scope == "preference":
                linked = int(size > 1 and len({k.split(".")[0] for k in keys}) == 1)
                score = (repeated, linked, len(covered), -size)
            elif not compare:
                # One observation with a value is preferable to several
                # individually weaker topical matches.
                score = (max(len(hits[k][0]) + hits[k][1] for k in keys), -size, evidence)
            else:
                dates = sum(bool(re.search(r"\b\d{1,2}[-/]\d{1,2}\b", live[k].text)) for k in keys)
                score = (len(covered) + evidence, dates if compare else 0, evidence, -size)
            if best and score < best[:-1]:
                continue
            plan = measure(tuple(map(whole, keys)))
            if plan.refs and (not best or (*score, -plan.tokens) > best):
                best, winner = (*score, -plan.tokens), plan
    if winner:
        return emit(winner)
    if len(must) > 3:
        return rejected("required_count_limit")
    return rejected(
        "budget_blocked" if audit is not None and audit["budget_rejections"]
        else "no_structural_plan"
    )


def propose(
    query, record, ids, guarded, render, count, *,
    exploratory=False, audit=None, grouped_render=None,
):
    """No input for host locks. Only create alternatives for unapproved failures."""
    from agent_memory.retrieval.analyzer import query_content_anchors

    same = dict(scope=guarded, wave=guarded, packed=guarded)
    if grouped_render is not None:
        same["lossless_wave"] = guarded
    if (
        exploratory is not True
        or guarded["fit"]
        or guarded["coords"]
        or guarded["tokens"] is None
        or guarded["tokens"] <= 256
    ):
        if audit is not None:
            audit["status"] = "guarded_or_not_enabled"
        return same
    q, date = query["question"], query["question_date"]
    anchors = _terms(" ".join(query_content_anchors(q)))
    scope = _scope(q)
    if not scope or not anchors or not ids:
        if audit is not None:
            audit["status"] = "scope_or_anchors_missing"
        return same
    if query["case_id"] != record["case_id"] or not len(set(ids)) == len(ids) <= 8:
        raise ValueError("invalid scope")
    from .v8_reader_delivery import turns

    return _plans(
        q, date, scope, anchors, ids, turns(record), guarded, render, count,
        audit=audit, grouped_render=grouped_render,
    )


def _plans(
    q, date, scope, anchors, ids, sources, guarded, render, count, *,
    audit=None, grouped_render=None,
):
    if any(
        source.text.split(": ", 1)[0] not in ("user", "assistant") for source in sources.values()
    ):
        raise ValueError("unsupported source role")
    first = list(ids)
    extra = _followup(scope, first, sources, anchors)

    def run(keys, trace, alternate=None):
        live = {}
        for k in keys:
            src = sources[k]
            if datetime.fromisoformat(src.occurred_at) > datetime.fromisoformat(date):
                raise ValueError("future source")
            role = src.text.split(": ", 1)[0]
            live[k] = Source(sha256(src.text.encode()).hexdigest(), src.occurred_at, role, src.text)
        return (
            _select(
                q, date, scope, anchors, keys, live, render, count,
                audit=trace, grouped_render=alternate,
            ) or guarded,
            live,
        )

    fixed_trace = {} if audit is not None else None
    wave_trace = {} if audit is not None else None
    fixed, live = run(first, fixed_trace)
    wave, inventory = run(first + extra, wave_trace) if extra else (fixed, live)
    if audit is not None:
        audit.update(
            status="measured", extra=len(extra), scope=fixed_trace,
            wave=wave_trace if extra else dict(fixed_trace),
        )
    packed = (
        _extend(q, date, wave, inventory, anchors, render, count) if scope == "preference" else wave
    )
    result = dict(scope=fixed, wave=wave, packed=packed)
    if grouped_render is not None:
        # A separate pre-lock arm. Never alter the historical wave or an
        # admitted packet; the identical mandatory set is solved again.
        result["lossless_wave"] = wave
        if not wave["fit"]:
            result["lossless_wave"], _ = run(first + extra, None, grouped_render)
    return result


def _extend(q, date, wave, live, anchors, render, count):
    """Add one complementary preference to a repeated-time conversational group.

    Serialize a shared timestamp once. Every original ordinal, interval, role
    and timestamp must round trip. A different wire format is a separate arm.
    """
    if not wave["fit"]:
        return wave
    keys = [k for k, a, b, n in wave["coords"] if a == 0 and b == n]
    if len(keys) != len(wave["coords"]) or len(keys) < 2:
        return wave
    prefix = keys[0].rsplit(".t", 1)[0]
    if any(k.rsplit(".t", 1)[0] != prefix for k in keys):
        return wave

    def grouped(question, cutoff, rows):
        return render(question, cutoff, _grouped_rows(rows))

    covered = set().union(*(_terms(live[k].text) for k in keys))
    # Prefer explicit preferences which bridge the query to contextual
    # terms already mentioned by the user, not more generic keyword matches.
    contextual = {t for t in covered - anchors if len(t) >= 5}
    # Distinctive proper names outweigh generic activity words. For
    # repeated mentions in one session use the earliest supporting turn.
    named = (
        _terms(" ".join(w for k in keys for w in re.findall(r"\b[A-Z][a-z]{3,}\b", live[k].text)))
        & contextual
    )
    best = winner = None
    for k, src in live.items():
        if k in keys or src.role != "user" or k.rsplit(".t", 1)[0] != prefix:
            continue
        words = _terms(src.text)
        novel = (anchors & words) - covered
        shared = contextual & words
        if not novel or not shared or _REVISION.search(src.text):
            continue
        refs = tuple(Fragment(t, live[t].revision, 0, len(live[t].text)) for t in (*keys, k))
        plan = locked_refill(
            q, date, refs, {r.source: live[r.source] for r in refs}, grouped, count, refill=False
        )
        score = (len(named & shared), len(novel), len(shared), -int(k.rsplit(".t", 1)[1]))
        if plan.refs and (not best or score > best):
            best = score
            if count(plan.prompt) != plan.tokens:
                raise ValueError("token count drift")
            n = len(src.text)
            winner = dict(coords=[*wave["coords"], [k, 0, n, n]], tokens=plan.tokens, fit=True)
    return winner or wave
