"""Research-only recovery of empty mandatory-update plans.

Keep every originally mandatory source, with exact original spans. Lexical
protection is not semantic sufficiency. No change to production selection.
The baseline is independently checked against the completed 50-case projection.
Only newly renderable requests use the Reader; raw answers stay in a private
temporary trace until the separate scoring step, then are deleted.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
import os
from pathlib import Path
import re
from time import perf_counter
from unittest.mock import patch

from . import v8_native_e5_causal_qa as qa
from . import v8_bm25_packing_diagnostic as diagnostic
from .v8_reader_delivery import turns

MAX_RECOVERY_CALLS = 34
RESERVED = re.compile(r"<\|[^<>]+\|>|</?think>", re.I)
ROLE = re.compile(r"^(user|assistant): ")
DEPENDENCY = re.compile(r"^(?:user: |assistant: )?(?:it|this|that|these|those|they|he|she|then|also|but|however|instead|except|unless)\b", re.I)


def extract_intervals(text, question):
    """Offer one conservative disjoint extract, not a proof of relevance."""
    from agent_memory.retrieval.premise_discovery import (
        _BOUNDARY, _CHANGE, _QUALIFIED, _DATE_WORDS, _term_key,
        lexical_terms, query_content_anchors, requires_context,
    )
    if not text or not ROLE.match(text) or RESERVED.search(text):
        raise ValueError("unsafe or unattributed source")
    whole = ((0, len(text)),)
    # Lists, tables, code and multiline prose require a different parser.
    if "\n" in text or "\r" in text:
        return whole
    anchors = {_term_key(t) for t in query_content_anchors(question)}
    cuts = sorted({0, len(text), *(m.end() for m in _BOUNDARY.finditer(text))})
    parts = [text[a:b] for a, b in zip(cuts, cuts[1:])]
    hits, protected = set(), set()
    for i, part in enumerate(parts):
        words = lexical_terms(part)
        if anchors.intersection(map(_term_key, words)):
            hits.add(i)
        if (requires_context(part) or _CHANGE.search(part) or _QUALIFIED.search(part)
                or any(c.isdigit() for c in part) or set(words).intersection(_DATE_WORDS)):
            protected.add(i)
    if not hits or (requires_context(text) and not protected):
        return whole
    keep = hits | protected
    # Retain adjacent context for all qualified/date/number sentences; expand
    # backwards through recognized dependent openings. Do not join gaps.
    for i in protected:
        keep.update(j for j in (i - 1, i + 1) if 0 <= j < len(parts))
    pending = list(keep)
    while pending:
        i = pending.pop()
        if i and DEPENDENCY.match(parts[i].strip()) and i - 1 not in keep:
            keep.add(i - 1)
            pending.append(i - 1)
    spans = []
    for i in sorted(keep):
        a, b = cuts[i], cuts[i + 1]
        if spans and spans[-1][1] == a:
            spans[-1] = (spans[-1][0], b)
        else:
            spans.append((a, b))
    return tuple(spans) if 0 < len(spans) <= 8 else whole


def compiled_text(question, date, spans, source):
    """Group disjoint verbatim fragments by source; expose the original role."""
    grouped = {}
    last_key = None
    for key, start, end in spans:
        if key not in source:
            raise ValueError("unknown source")
        item = source[key]
        match = ROLE.match(item.text)
        if (not match or RESERVED.search(item.text) or type(start) is not int
                or type(end) is not int or not 0 <= start < end <= len(item.text)):
            raise ValueError("unsafe or invalid original span")
        if key in grouped and key != last_key:
            raise ValueError("noncontiguous source ordering")
        pieces = grouped.setdefault(key, [])
        if pieces and pieces[-1][1] >= start:
            raise ValueError("overlapping or unordered spans")
        pieces.append((start, end))
        last_key = key
    evidence = []
    for key, pieces in grouped.items():
        item = source[key]
        evidence.append([len(evidence) + 1, item.occurred_at, ROLE.match(item.text)[1],
                         [item.text[a:b] for a, b in pieces]])
    # Separate array entries mark gaps. No synthesized source text or role.
    return qa.render(question, date, evidence)


def recovery_packet(question, bundle, *, mandatory_ids, count_input, input_budget, item_limit):
    from dataclasses import replace
    from agent_memory.retrieval.minimum_evidence import minimum_evidence, EvidencePacket, _sources
    from agent_memory.retrieval.evidence import SourceEvidence, SourceSpan
    _sources(bundle)
    rows = {m.id: m for m in bundle.relevant_memories}
    if (not mandatory_ids or len(set(mandatory_ids)) != len(mandatory_ids)
            or len(mandatory_ids) > item_limit or not set(mandatory_ids) <= set(rows)
            or any(m.metadata.get("excerpt") for m in rows.values())):
        return EvidencePacket("over_budget")
    if any(RESERVED.search(rows[k].text) or not ROLE.match(rows[k].text) for k in mandatory_ids):
        return EvidencePacket("unsafe_input")
    premises = []
    for key in mandatory_ids:
        text = rows[key].text
        whole = SourceEvidence.from_quote(key, text)
        intervals = extract_intervals(text, question)
        compact = tuple(replace(whole, span=SourceSpan(a, b)) for a, b in intervals)
        alternatives = ((whole,),)
        if compact != (whole,):
            alternatives += (compact,)
        premises.append(alternatives)
    packet = minimum_evidence(bundle, question, tuple(premises), count_input=count_input,
                              input_budget=input_budget, item_limit=item_limit)
    if packet.status == "covered":
        if {c.source_id for c in packet.citations} != set(mandatory_ids):
            raise ValueError("mandatory source loss")
        return replace(packet, status="partial")
    return packet


async def plan(prepared, model_dir):
    from agent_memory.retrieval import premise_discovery
    pins, cases = qa.inputs(prepared)
    count, predict, usage = qa.load_reader(model_dir)
    original = premise_discovery.ranked_evidence
    rows = []
    for query, record in cases:
        ids = diagnostic.ids_for(query, record)
        observed = []
        def inspect(*args, **kwargs):
            info = {}
            packet = original(*args, **kwargs, diagnostics=info)
            observed.append(info)
            return packet
        with patch.object(premise_discovery, "ranked_evidence", inspect):
            spans, rendered, status = await qa.pack(query, record, ids, count)
        if len(observed) != int(bool(ids)):
            raise ValueError("unexpected packing call")
        info = observed[0] if observed else {}
        new = None
        if status == "over_budget" and info.get("branch") == "mandatory_update":
            mandatory = tuple(info["mandatory_ids"])
            def recover(*args, **kwargs):
                return recovery_packet(*args, **kwargs, mandatory_ids=mandatory)
            start = perf_counter()
            with (patch.object(premise_discovery, "ranked_evidence", recover),
                  patch.object(qa, "packet_text", compiled_text)):
                ns, prompt, st = await qa.pack(query, record, ids, count)
            plan_ms = round(1000 * (perf_counter() - start), 3)
            inp = out = calls = 0
            cited, answer = [], ""
            plan_status = st
            if prompt is not None:
                if usage["calls"] >= MAX_RECOVERY_CALLS:
                    raise ValueError("recovery call hard limit")
                keys = tuple(dict.fromkeys(k for k, _, _ in ns))
                if set(keys) != set(mandatory):
                    raise ValueError("recovered source group drift")
                raw, inp, out = await asyncio.to_thread(predict, prompt)
                calls = 1
                st, answer, refs = qa.parse(raw, len(keys))
                cited = [keys[i - 1] for i in refs]
            new = dict(mandatory=list(mandatory), spans=ns, plan_status=plan_status,
                       status=st, calls=calls, input=inp, output=out, cited=cited,
                       answer=answer, answer_digest=qa.digest_answer(answer),
                       plan_ms=plan_ms, path_ms=round(1000 * (perf_counter() - start), 3))
        rows.append(dict(case_id=query["case_id"], ids=ids, spans=spans, status=status,
                         input=count(rendered) if rendered is not None else 0,
                         diagnostics=dict(branch=info.get("branch", "empty_pool"),
                            mandatory_status=info.get("mandatory_status"),
                            mandatory_tokens=info.get("mandatory_tokens"),
                            dependent_count=len(info.get("dependent_ids", [])),
                            update_count=len(info.get("update_ids", [])),
                            mandatory_count=len(info.get("mandatory_ids", []))),
                         recovery=new))
        print("COMPILED_CASE", len(rows), flush=True)
    for k in ("calls", "input", "output"):
        if sum((row["recovery"] or {}).get(k, 0) for row in rows) != usage[k]:
            raise ValueError("recovery receipt drift")
    return dict(schema=diagnostic.SCHEMA, inputs=pins, reader_revision=qa.READER_REV,
                packer_sha=qa.PACKER_SHA, rows=rows, recovery_usage=dict(usage))


def score(prepared, frozen, digest, data, model_dir):
    # Reuse the original evaluator verbatim; it checks the completed baseline
    # projection before accepting any new comparisons.
    baseline = diagnostic.score(prepared, frozen, digest, data, model_dir)
    trace = json.loads(frozen.read_text())
    _, cases = qa.inputs(prepared)
    count, _, usage = qa.load_reader(model_dir)
    mapped = {q["case_id"]: (q, turns(record), row)
              for (q, record), row in zip(cases, trace["rows"], strict=True)}
    outcomes, rows = Counter(), []
    for raw in json.loads(data.read_text()):
        key = "case-" + qa.stable(raw["question_id"])[:24]
        if key not in mapped:
            continue
        q, source, row = mapped.pop(key)
        new = row["recovery"]
        if new is None:
            continue
        if row["status"] != "over_budget" or row["diagnostics"]["branch"] != "mandatory_update":
            raise ValueError("non-rescue plan changed")
        mandatory, spans = set(new["mandatory"]), new["spans"]
        if not mandatory or not mandatory <= set(row["ids"]):
            raise ValueError("mandatory group drift")
        if new["calls"]:
            if (new["calls"] != 1 or new["plan_status"] != "ready"
                    or {k for k, _, _ in spans} != mandatory
                    or not 0 < new["input"] == count(compiled_text(q["question"], q["question_date"], spans, source)) <= qa.INPUT
                    or not 0 <= new["output"] <= qa.OUTPUT
                    or not set(new["cited"]) <= mandatory):
                raise ValueError("invalid recovered delivery")
        elif spans or new["input"] or new["output"] or new["cited"] or new["answer"]:
            raise ValueError("empty rescue emitted content")
        if qa.digest_answer(new["answer"]) != new["answer_digest"] or bool(new["answer"]) != (new["status"] == "hypothesis"):
            raise ValueError("answer commitment drift")
        required, unusable = qa.labelled_turn_ids(raw)
        abstain = "_abs" in raw["question_id"]
        visible = bool(required) and required <= set(source) and not unusable
        sent = {k for k, _, _ in spans} if new["calls"] else set()
        full = {k for k, a, b in spans if a == 0 and b == len(source[k].text)} if new["calls"] else set()
        ref = raw["answer"]
        literal = (int(bool(new["answer_digest"]) and new["answer_digest"] == qa.digest_answer(ref))
                   if isinstance(ref, str) and not abstain else None)
        outcomes[new["status"]] += 1
        rows.append(dict(case_id=key, category=raw["question_type"], abstain=abstain,
            visible=visible, required=len(required), sent_hits=len(required & sent),
            sent_complete=int(bool(required) and required <= sent),
            full_hits=len(required & full), full_complete=int(bool(required) and required <= full),
            cited_complete=int(bool(required) and required <= set(new["cited"])),
            retained_sources=len(sent), mandatory_sources=len(mandatory),
            fragments=len(spans), status=new["status"], plan_status=new["plan_status"],
            literal=literal, calls=new["calls"], input=new["input"], output=new["output"],
            plan_ms=new["plan_ms"], path_ms=new["path_ms"]))
    if mapped or any(usage.values()):
        raise ValueError("cohort or scoring generation drift")
    for field in ("calls", "input", "output"):
        if sum(row[field] for row in rows) != trace["recovery_usage"].get(field, 0):
            raise ValueError("frozen recovery receipt drift")
    return dict(schema="v8-compiled-mandatory-recovery/1", baseline=baseline["outcomes"],
                baseline_projection=baseline["reproduced_projection_sha256"], trace_sha=digest,
                attempted=len(rows), recovery_usage=trace["recovery_usage"],
                outcomes=dict(outcomes), cases=sorted(rows, key=lambda x:x["case_id"]),
                qa_semantic_accuracy=None, scope="development rescue only; structural coverage and literal proxy")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "score"))
    for name in ("prepared", "model", "output", "data", "frozen"):
        parser.add_argument("--"+name, type=Path, required=name in ("prepared", "model", "output"))
    parser.add_argument("--digest")
    a = parser.parse_args()
    result = (asyncio.run(plan(a.prepared, a.model)) if a.command == "plan"
              else score(a.prepared, a.frozen, a.digest, a.data, a.model))
    fd = os.open(a.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(result, f, sort_keys=True, allow_nan=False)
        f.write("\n")
    print("COMPILED_TRACE_SHA", qa.sha(a.output), flush=True)


if __name__ == "__main__":
    main()
