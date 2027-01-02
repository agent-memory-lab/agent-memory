"""Development-only private native QA predictions, separated from scoring.

The custodian must provide the blind contract and its digest on a runner with
no scoring labels, and retain the full contract and prediction digest outside
that runner. Local POSIX permissions are not cross-runner custody or encryption.
Never upload prediction files as public Actions artifacts.
"""
import json
import hashlib
import os
import stat
from dataclasses import asdict
from pathlib import Path

from . import v8_paired_acceptance as audit
from .v8_blind_projection import DEVELOPMENT_IDS_SHA256

ARMS = ("rag", "candidate")
PINS = tuple(k for k in audit.PINS if k != "judge_sha256")
SCHEMA = "v8-native-blind-dispatch/1"
SEAL = "v8-native-private-predictions/1"


def development_ids(raw):
    audit.require(hashlib.sha256(raw).hexdigest() == DEVELOPMENT_IDS_SHA256,
                  "development cohort drift")
    ids = json.loads(raw, object_pairs_hook=audit.unique)
    audit.require(type(ids) is list and len(ids) == len(set(ids)) == 50,
                  "invalid development cohort")
    return set(ids)


def dispatch_contract(scoring, expected, ids_raw):
    """Custodian only: project a separately pinned scoring contract."""
    cases = audit.validate(scoring, expected)
    audit.require(scoring["schema"] == audit.TERMINAL_SCHEMA
                  and scoring["split"] == "development"
                  and cases.keys() == development_ids(ids_raw),
                  "only the frozen development cohort is authorized")
    return dict(schema=SCHEMA, limits=dict(scoring["limits"]),
                **{k: scoring[k] for k in PINS},
                cases=[dict(case_id=k, **{a + "_packet_sha256":
                         cases[k][a + "_packet_sha256"] for a in ARMS})
                       for k in sorted(cases)])


def validate_dispatch(blind, expected, ids_raw):
    audit.fields(blind, "schema", "limits", "cases", *PINS)
    audit.require(blind["schema"] == SCHEMA and audit.digest(blind) == expected,
                  "blind dispatch drift")
    for k in PINS:
        audit.check_sha(blind[k])
    audit.require(blind["rag_sha256"] != blind["candidate_sha256"],
                  "identical policies")
    audit.fields(blind["limits"], "calls", "tokens", "input", "output")
    audit.require(all(map(audit.positive, blind["limits"].values())),
                  "invalid blind limits")
    ids = development_ids(ids_raw)
    audit.require(type(blind["cases"]) is list, "missing blind cases")
    for row in blind["cases"]:
        audit.fields(row, "case_id", *(a + "_packet_sha256" for a in ARMS))
        for a in ARMS:
            audit.check_sha(row[a + "_packet_sha256"])
    audit.require([r["case_id"] for r in blind["cases"]] == sorted(ids),
                  "blind cohort drift")
    return {r["case_id"]: r for r in blind["cases"]}


def capture_native(blind, expected, ids_raw, arm, frozen, native, ledger):
    """Predictor only: native ledger export with no judge inputs or labels."""
    cases = validate_dispatch(blind, expected, ids_raw)
    case = frozen.contract.query.request_id
    audit.require(arm in ARMS and case in cases
                  and frozen.fingerprint == cases[case][arm + "_packet_sha256"],
                  "prediction outside blind pin")
    audit.require(type(ledger) is audit.NativeCallLedger, "native ledger required")
    row = ledger.export(case, expected, blind[arm + "_sha256"], arm,
                        frozen, native, dict.fromkeys(audit.VIEWS))
    answered = row["proposal_status"] == "hypothesis"
    return dict(receipt=row, answer=native.result.answer if answered else None,
                evidence=[asdict(r) for r in native.result.evidence] if answered else [],
                citations=json.loads(json.dumps(native.citations)) if answered else [])


def _private_row(item, blind, expected, arm, cases):
    audit.fields(item, "receipt", "answer", "evidence", "citations")
    row = item["receipt"]
    terminal = "terminal" in row
    audit.fields(row, "case_id", "calls", "proposal_status", "views",
                 "terminal" if terminal else "generation")
    case = row["case_id"]
    audit.require(case in cases and row["views"] == dict.fromkeys(audit.VIEWS),
                  "foreign prediction or premature judge input")
    packet = cases[case][arm + "_packet_sha256"]
    policy = blind[arm + "_sha256"]
    if terminal:
        audit._validate_terminal(row, expected, policy, arm, packet)
    else:
        audit._validate_generation(row, expected, policy, arm, packet)
        audit.require(type(row["calls"]) is list and bool(row["calls"]),
                      "missing native calls")
    if row["proposal_status"] == "invalid":
        audit.require(item["answer"] is None and item["evidence"] == item["citations"] == [],
                      "failed delivery contains a private answer")
        return []
    audit.require(row["proposal_status"] == "hypothesis"
                  and type(item["answer"]) is str and bool(item["answer"])
                  and type(item["evidence"]) is list and type(item["citations"]) is list,
                  "invalid native delivery")
    records = {}
    for rec in item["evidence"]:
        audit.fields(rec, "key", "source_id", "text", "text_sha256",
                     "source_revision", "occurred_at")
        audit.require(type(rec["key"]) is str and rec["key"] not in records
                      and type(rec["text"]) is str
                      and hashlib.sha256(rec["text"].encode()).hexdigest() == rec["text_sha256"],
                      "invalid evidence text binding")
        records[rec["key"]] = rec
    cited = set()
    for obligation, refs in item["citations"]:
        audit.require(type(obligation) is str and bool(refs), "empty obligation citations")
        for source, key in refs:
            audit.require(key in records and source == records[key]["source_id"],
                          "citation outside final evidence")
            cited.add(key)
    audit.require(bool(cited), "missing final citations")
    return [rec for key, rec in records.items() if key in cited]


def validate_predictions(seal, blind, expected, ids_raw):
    cases = validate_dispatch(blind, expected, ids_raw)
    audit.fields(seal, "schema", "dispatch_sha256", "arms")
    audit.require(seal["schema"] == SEAL and seal["dispatch_sha256"] == expected,
                  "prediction seal drift")
    audit.fields(seal["arms"], *ARMS)
    for arm in ARMS:
        rows = seal["arms"][arm]
        audit.require(type(rows) is list and len(rows) == len(cases),
                      "incomplete prediction arm")
        calls = tokens = 0
        limits = blind["limits"]
        for item in rows:
            _private_row(item, blind, expected, arm, cases)
            for call in item["receipt"]["calls"]:
                audit.fields(call, "role", "input", "output", "prompt_sha256", "response_sha256")
                audit.check_sha(call["prompt_sha256"])
                audit.check_sha(call["response_sha256"])
                inp, out = call["input"], call["output"]
                audit.require(call["role"] in ("reader", "plan", "review", "retrieve")
                              and audit.positive(inp) and inp <= limits["input"]
                              and type(out) is int and 0 <= out <= limits["output"],
                              "invalid sealed call meter")
                calls += 1
                tokens += inp + out
                audit.require(calls <= limits["calls"] and tokens <= limits["tokens"],
                              "sealed arm over budget")
        audit.require([r["receipt"]["case_id"] for r in rows] == sorted(cases),
                      "missing, duplicate or reordered predictions")
    return cases


def private_dir(root):
    # Fail closed on platforms without POSIX owner-only access checks.
    if os.name != "posix":
        raise RuntimeError("private prediction custody requires POSIX")
    fd = os.open(Path(root), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        os.close(fd)
        raise ValueError("private directory must be owned and owner-only")
    return fd


def reserve(root, blind, expected, ids_raw):
    """Claim one attempt before model dispatch; retain marker even on failure."""
    validate_dispatch(blind, expected, ids_raw)
    fd = private_dir(root)
    try:
        with os.fdopen(os.open("attempted", os.O_WRONLY | os.O_CREAT |
                             os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd), "wb") as out:
            out.write(expected.encode())
            out.flush()
            os.fsync(out.fileno())
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_private(fd, name):
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW |
                         os.O_NONBLOCK, dir_fd=fd), "rb") as stream:
        info = os.fstat(stream.fileno())
        audit.require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                      and not info.st_mode & 0o077 and info.st_nlink == 1,
                      "invalid private file")
        return stream.read()


def freeze(root, seal, blind, expected, ids_raw):
    validate_predictions(seal, blind, expected, ids_raw)
    raw = json.dumps(seal, sort_keys=True, ensure_ascii=False,
                     allow_nan=False).encode()
    fd = private_dir(root)
    try:
        audit.require(_read_private(fd, "attempted") == expected.encode(),
                      "unreserved prediction dispatch")
        with os.fdopen(os.open("predictions.json", os.O_WRONLY | os.O_CREAT |
                             os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd), "wb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        os.fsync(fd)
    finally:
        os.close(fd)
    return hashlib.sha256(raw).hexdigest()


def read(root, expected_seal, blind, expected, ids_raw):
    audit.check_sha(expected_seal)
    fd = private_dir(root)
    try:
        audit.require(_read_private(fd, "attempted") == expected.encode(),
                      "attempt drift")
        raw = _read_private(fd, "predictions.json")
    finally:
        os.close(fd)
    audit.require(hashlib.sha256(raw).hexdigest() == expected_seal,
                  "private prediction digest drift")
    seal = json.loads(raw, object_pairs_hook=audit.unique)
    validate_predictions(seal, blind, expected, ids_raw)
    return seal


def score_private(root, seal_sha256, blind, blind_sha256, ids_raw, scoring,
                  scoring_sha256, *, render_judge, judge, max_judge_calls):
    """Evaluator only: rebind verified private predictions to frozen scoring.

    The isolated evaluator supplies the independently pinned renderer and judge.
    Render the actual judge request, hash those bytes, then pass the same bytes
    to the judge. Neither this adapter nor local file mode establishes judge
    calibration, provider billing, or externally trusted custody.
    """
    audit.require(dispatch_contract(scoring, scoring_sha256, ids_raw) == blind,
                  "scoring and blind dispatch contracts differ")
    seal = read(root, seal_sha256, blind, blind_sha256, ids_raw)
    cases = validate_dispatch(blind, blind_sha256, ids_raw)
    audit.require(callable(render_judge) and callable(judge), "independent judge required")
    audit.require(type(max_judge_calls) is int and max_judge_calls >= 0,
                  "explicit judge call cap required")
    receipts, requests, pending = {}, {}, []
    for arm in ARMS:
        policy = blind[arm + "_sha256"]
        rows = []
        for item in seal["arms"][arm]:
            cited = _private_row(item, blind, blind_sha256, arm, cases)
            row = json.loads(json.dumps(item["receipt"], allow_nan=False))
            case = row["case_id"]
            packet = cases[case][arm + "_packet_sha256"]
            if "terminal" in row:
                terminal = row["terminal"]
                terminal["receipt_sha256"] = audit._terminal_digest(
                    case, scoring_sha256, policy, arm, terminal["reason"], packet)
            else:
                if row["proposal_status"] == "hypothesis":
                    for view, evidence in (("correctness", []), ("full", item["evidence"]),
                                           ("cited", cited)):
                        rendered = render_judge(case, view, item["answer"],
                                                json.loads(json.dumps(evidence)))
                        audit.require(type(rendered) is bytes and bool(rendered),
                                      "judge renderer must return exact request bytes")
                        key = hashlib.sha256(rendered).hexdigest()
                        requests.setdefault(key, rendered)
                        pending.append((row, view, key))
            rows.append(row)
        receipts[arm] = dict(contract_sha256=scoring_sha256, policy_sha256=policy, rows=rows)
    # Resolve all requests before the first judge call, so an overflow does not
    # consume a prefix of the caller's authorized budget.
    audit.require(len(requests) <= max_judge_calls, "judge call cap exceeded")
    votes = {}
    for key, rendered in requests.items():
        vote = judge(rendered)
        audit.require(vote in ("yes", "no", "unresolved"), "invalid independent verdict")
        votes[key] = vote
    for row, view, key in pending:
        row["views"][view] = dict(input_sha256=key, verdict=votes[key])
    for arm, receipt in receipts.items():
        for row in receipt["rows"]:
            if "generation" in row:
                packet = cases[row["case_id"]][arm + "_packet_sha256"]
                row["generation"]["receipt_sha256"] = audit._generation_digest(
                    row, scoring_sha256, receipt["policy_sha256"], arm, packet)
    return audit.evaluate(scoring, receipts["rag"], receipts["candidate"],
                          expected_sha256=scoring_sha256)
