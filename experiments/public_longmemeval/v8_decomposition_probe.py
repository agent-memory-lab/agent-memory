"""Measure contract routing on pinned development questions, without generation.

The upstream release is one JSON array. Verify its bytes and the existing split,
then decode question text only for the 50 allowed IDs. No answer, label or
history field is selected. This field scanner is specific to the pinned bytes.
"""
import hashlib
import json
import re
import sys
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from agent_memory import MemoryScope
from agent_memory.domain import MemoryQuery, canonical_json
from agent_memory.retrieval.evidence_research import QueryContract, ReaderAssessment
from agent_memory.retrieval.evidence_research_reader import PREMISE_PROMPT, PROMPT
from agent_memory.retrieval.reviewed_qa import decompose_question

from .public_retrieval import stable
from .v8_preflight import PROTOCOL_DIR, _pinned_json, verify_protocol

FIELD = re.compile(rb'(?<!\\)"(question_id|question)"\s*:\s*("(?:[^"\\]|\\.)*+")')
HOST = ("host_day_join_required", "mixed_day_join_requires_explicit_contract")


def project(raw, allowed, total):
    fields = list(FIELD.finditer(raw))
    if len(fields) != 2 * total:
        raise ValueError("unexpected pinned layout")
    selected = {}
    for left, right in zip(fields[::2], fields[1::2], strict=True):
        if left[1] == right[1]:
            raise ValueError("invalid question field pair")
        key, value = (left, right) if left[1] == b"question_id" else (right, left)
        if key[2] in allowed:
            case = allowed[key[2]]
            question = json.loads(value[2])
            if case in selected or type(question) is not str or not question.strip():
                raise ValueError("invalid development question")
            selected[case] = question
    if set(selected) != set(allowed.values()):
        raise ValueError("incomplete development cohort")
    return [selected[k] for k in sorted(selected)]


def development(path):
    manifest = verify_protocol(PROTOCOL_DIR)
    pins = manifest["artifacts"]
    split = _pinned_json(PROTOCOL_DIR / "split.json", pins["split.json"])
    allowed = {json.dumps(qid).encode(): "case-" + stable(qid)[:24]
               for qid in split["development"]}
    raw = path.read_bytes()
    if (len(allowed) != 50 or len(raw) != manifest["dataset_bytes"]
            or hashlib.sha256(raw).hexdigest() != manifest["dataset_sha256"]):
        raise ValueError("dataset or split drift")
    return project(raw, allowed, manifest["cases"])


def classify(fn, query):
    try:
        contract = fn(query)
    except ValueError as exc:
        return (str(exc) if str(exc) in HOST else "other_error"), None
    reqs = contract.requirements
    if len(reqs) == 1:
        return "single", contract
    if all(r.id.startswith("part-") for r in reqs):
        return "explicit_multi", contract
    return "endpoint_multi", contract


def overhead(contract, review):
    # Same wrapper as v8_native_smoke. Empty evidence and an empty placeholder
    # proposal measure fixed overhead only, never actual token fit or quality.
    system = PREMISE_PROMPT if review else PROMPT
    payload = dict(contract=contract.reader_view(), evidence=())
    if review:
        payload["proposal"] = asdict(ReaderAssessment())
    body = canonical_json(payload)
    prompt = (f"<|im_start|>system\n{system}<|im_end|>\n<|im_start|>user\n{body}"
              "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n")
    return len(prompt.encode())


def summarize(questions, budget):
    rows = []
    for question in questions:
        query = MemoryQuery(MemoryScope("development"), question, token_budget=budget,
                            request_id="decomposition-probe", include_current_state=False)
        rows.append((classify(QueryContract.for_question, query),
                     classify(decompose_question, query)))
    result = dict(transitions=Counter(a[0] + "_to_" + b[0] for a, b in rows))
    for i, name in enumerate(("prior", "reviewed")):
        types = Counter(dict.fromkeys(("single", "endpoint_multi", "explicit_multi", *HOST,
                                       "other_error"), 0))
        types.update(pair[i][0] for pair in rows)
        valid = [pair[i][1] for pair in rows if pair[i][1] is not None]
        sizes = {}
        for review, label in ((False, "reader"), (True, "verifier")):
            values = sorted(overhead(contract, review) for contract in valid)
            if values:
                sizes[label] = dict(p50=values[(len(values) - 1) // 2],
                                    p95=values[(95 * len(values) - 1) // 100], max=max(values))
        result[name] = dict(counts=types, requirements=sum(len(c.requirements) for c in valid),
                            empty_template_utf8_bytes=sizes)
    return result


def main():
    questions = development(Path(sys.argv[1]))
    for budget in (1024, 2048):
        result = summarize(questions, budget)
        result.update(development=len(questions), input_cap=budget, model_calls=0,
                      holdout_probed=0, token_fit=None, qa_accuracy=None, formal_gate=False)
        print("DECOMPOSITION_PROBE", json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
