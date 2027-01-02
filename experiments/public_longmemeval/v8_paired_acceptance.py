"""Offline paired diagnostics for two independently exported, text-free receipts.

Freeze the evaluator contract and its canonical SHA-256 before unblinding. Its
cases bind the split, conversation clusters and expected refusal states. Policy
digests cover the strong raw-RAG configuration and the challenger respectively.
Protocol /2 binds both normal generation and host termination to each pinned packet.
Each arm must attest to that contract and emit all logical generation calls
(including planning/retries) in order, with an explicit role for each call. Count complete rendered
inputs. The judge input digest covers the actual rendered request for that view.

This checks consistency of trusted receipts. It cannot attest to omitted work,
calibrate a judge, measure indexing cost or establish SOTA. Never infer missing
judge hashes from old logs. The unit tests include a minimal receipt example.
"""
import argparse
import hashlib
import json
import random
import re
from collections import Counter, defaultdict
from pathlib import Path

DRAWS = 10_000
SEED = 20261229
PINS = ("dataset_sha256", "reader_sha256", "template_sha256", "judge_sha256",
        "environment_sha256", "rag_sha256", "candidate_sha256")
VIEWS = ("correctness", "full", "cited")
TERMINAL_SCHEMA = "v8-paired-acceptance/2"
HOST_REASONS = ("empty_pinned_packet", "host_day_join_required",
                "mixed_day_join_requires_explicit_contract")


def require(ok, why):
    if not ok:
        raise ValueError(why)


def fields(obj, *keys):
    require(type(obj) is dict and obj.keys() == set(keys), "missing or unexpected fields")


def digest(obj):
    data = json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def check_sha(value):
    require(type(value) is str and re.fullmatch("[0-9a-f]{64}", value), "bad SHA-256")


def positive(n):
    return type(n) is int and n > 0


def validate(contract, expected):
    fields(contract, "schema", "split", "cases", "limits", *PINS)
    require(contract["schema"] in ("v8-paired-acceptance/1", TERMINAL_SCHEMA)
            and contract["split"] in ("development", "holdout"), "unknown protocol")
    require(digest(contract) == expected, "contract drift")
    for name in PINS:
        check_sha(contract[name])
    require(contract["rag_sha256"] != contract["candidate_sha256"], "identical policies")
    limits = contract["limits"]
    fields(limits, "calls", "tokens", "input", "output")
    require(all(map(positive, limits.values())), "invalid shared caps")
    require(type(contract["cases"]) is list, "missing cohort")
    cases = {}
    for row in contract["cases"]:
        packet_pins = ("rag_packet_sha256", "candidate_packet_sha256") if (
            contract["schema"] == TERMINAL_SCHEMA) else ()
        fields(row, "case_id", "conversation_id", "abstain", *packet_pins)
        for pin in packet_pins:
            check_sha(row[pin])
        for key in ("case_id", "conversation_id"):
            value = row[key]
            require(type(value) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value),
                    "invalid opaque ID")
        require(row["case_id"] not in cases and type(row["abstain"]) is bool,
                "duplicate case or bad refusal label")
        cases[row["case_id"]] = row
    require(any(not c["abstain"] for c in cases.values()), "no answerable cases")
    return cases


def score(row, abstain, judges, answers, *, native=False):
    state, views = row["proposal_status"], row["views"]
    require(state in ("hypothesis", "abstain", "invalid"), "missing or unknown delivery")
    fields(views, *VIEWS)
    readers = [call for call in row["calls"] if call["role"] == "reader"]
    require(readers or state == "invalid", "missing final Reader")
    last = readers[-1] if readers else row["calls"][-1]
    require(state == "invalid" or last["output"] > 0, "empty Reader output")
    identity = (row["case_id"], last["prompt_sha256"], last["response_sha256"])
    votes = {}
    for name in VIEWS:
        view = views[name]
        if state == "invalid" or (state == "abstain" and name != "correctness"):
            require(view is None, "unexpected judge view")
            continue
        fields(view, "input_sha256", "verdict")
        key, vote = view["input_sha256"], view["verdict"]
        check_sha(key)
        require(vote in ("yes", "no", "unresolved"), "unknown verdict")
        require(judges.setdefault(key, vote) == vote, "conflicting verdict for identical input")
        votes[name] = vote
    signature = (state, views, last["input"], last["output"])
    if native and readers:
        # A later host/verifier decision may reject an otherwise identical proposal.
        # Its Reader usage must still agree with an identical Reader call.
        meters = (last["input"], last["output"])
        require(answers.setdefault(("native-reader-meter", *identity), meters) == meters,
                "inconsistent meters on identical Reader input and output")
    if not (native and state == "invalid"):
        require(answers.setdefault(identity, signature) == signature,
                "inconsistent views or status on identical Reader input and output")
    expected = "abstain" if abstain else "hypothesis"
    strict = state == expected and votes["correctness"] == "yes"
    supported = strict and not abstain and votes["full"] == votes["cited"] == "yes"
    return strict, supported


def _terminal_digest(case, expected, policy, arm, reason, packet):
    return digest(("native-no-dispatch/1", case, expected, policy, arm, reason, packet))


def _terminal_reason(arm, reason):
    require(arm in ("rag", "candidate") and reason in HOST_REASONS
            and (arm == "candidate" or reason == "empty_pinned_packet"),
            "unknown host termination")


def host_terminal_row(case, expected, policy, arm, frozen, native, observed_calls):
    """Export a native pre-dispatch failure from a trusted host, not a judge.

    The caller must supply its complete observed call ledger. The digest binds
    this receipt to the evaluation and packet; it does not authenticate the host
    or prove that an external exporter has not omitted calls.
    """
    from agent_memory.retrieval.evidence_research_contracts import ResearchResult
    from agent_memory.retrieval.reviewed_qa import decompose_question
    from .v8_ranked_pair import Arm, FrozenPool

    require(type(frozen) is FrozenPool and frozen.contract.query.request_id == case,
            "terminal case differs from frozen request")
    require(type(native) is Arm and type(observed_calls) is list
            and not observed_calls, "not a native zero-call termination")
    reason = native.result.reason
    _terminal_reason(arm, reason)
    require(native.result == ResearchResult("partial", None, reason)
            and native.citations == (), "not a native pre-dispatch result")
    packet = native.first_packet_sha256
    require(packet == frozen.fingerprint, "terminal packet differs from frozen request")
    if reason == "empty_pinned_packet":
        require(not frozen.initial, "nonempty packet cannot report empty termination")
    else:
        require(bool(frozen.initial), "route termination requires a nonempty packet")
        try:
            decompose_question(frozen.contract.query, limits=frozen.contract.limits)
        except ValueError as exc:
            require(str(exc) == reason, "host route reason differs from frozen request")
        else:
            raise ValueError("frozen request has a supported route")
    for pin in (expected, policy, packet):
        check_sha(pin)
    return dict(case_id=case, calls=[], proposal_status="invalid",
                views=dict.fromkeys(VIEWS), terminal=dict(
                    reason=reason, packet_sha256=packet,
                    receipt_sha256=_terminal_digest(case, expected, policy, arm, reason, packet)))


def _validate_terminal(row, expected, policy, arm, expected_packet):
    require(type(row["calls"]) is list and not row["calls"]
            and row["proposal_status"] == "invalid", "invalid host termination state")
    fields(row["views"], *VIEWS)
    require(all(v is None for v in row["views"].values()), "host termination has judge views")
    terminal = row["terminal"]
    fields(terminal, "reason", "packet_sha256", "receipt_sha256")
    reason, packet = terminal["reason"], terminal["packet_sha256"]
    _terminal_reason(arm, reason)
    check_sha(packet)
    require(packet == expected_packet, "terminal packet differs from evaluation pin")
    check_sha(terminal["receipt_sha256"])
    require(terminal["receipt_sha256"] ==
            _terminal_digest(row["case_id"], expected, policy, arm, reason, packet),
            "host termination binding mismatch")
    return reason



def _generation_digest(row, expected, policy, arm, packet):
    return digest(("native-generation/1", row["case_id"], expected, policy, arm,
                   packet, row["calls"], row["proposal_status"], row["views"]))


def _validate_generation(row, expected, policy, arm, expected_packet):
    generation = row["generation"]
    fields(generation, "packet_sha256", "receipt_sha256")
    packet = generation["packet_sha256"]
    check_sha(packet)
    check_sha(generation["receipt_sha256"])
    require(packet == expected_packet, "generation packet differs from evaluation pin")
    require(generation["receipt_sha256"] ==
            _generation_digest(row, expected, policy, arm, packet),
            "generation receipt binding mismatch")


class NativeCallLedger:
    """One native pair's trusted host transport boundary, not a provider audit.

    Supply the exact input renderer used by the transport (including its chat
    template). Store hashes and meters only. The caller still needs independently
    settled provider usage, pricing and private prediction custody. An unmatched
    or unknown transport outcome blocks export, rather than inventing zero cost.
    """
    STAGES = {"reader": "reader", "plan": "question_plan", "review": "premise_review"}

    def __init__(self, render):
        require(callable(render), "exact transport renderer required")
        self.render = render
        self.pending = {}
        self.seen = set()
        self.by_arm = {"rag": [], "candidate": []}

    def transport(self, role, send):
        require(role in self.STAGES and callable(send), "invalid native transport")

        async def dispatch(prompt, allowance):
            from agent_memory.retrieval.evidence_research_reader import ResearchModelReply

            call_id = allowance.call_id
            check_sha(call_id)
            require(call_id not in self.seen, "duplicate native dispatch")
            self.seen.add(call_id)
            self.pending[call_id] = None
            rendered = self.render(prompt)
            require(type(rendered) in (str, bytes) and bool(rendered),
                    "invalid exact rendered input")
            if type(rendered) is str:
                rendered = rendered.encode()
            reply = await send(prompt, allowance)
            require(type(reply) is ResearchModelReply and positive(reply.input_tokens)
                    and type(reply.output_tokens) is int and reply.output_tokens >= 0,
                    "unknown native transport usage")
            row = dict(role=role, input=reply.input_tokens, output=reply.output_tokens,
                       prompt_sha256=hashlib.sha256(rendered).hexdigest(),
                       response_sha256=hashlib.sha256(reply.text.encode()).hexdigest())
            self.pending[call_id] = (row, reply.finish_reason)
            return reply

        return dispatch

    def observe(self, arm, call_id, inp, out, finish):
        require(arm in self.by_arm and self.pending.get(call_id) is not None,
                "unmatched native observation")
        row, expected_finish = self.pending[call_id]
        require((inp, out, finish) == (row["input"], row["output"], expected_finish),
                "native observer meter differs from transport")
        self.by_arm[arm].append((call_id, row))
        del self.pending[call_id]

    def export(self, case, expected, policy, arm, frozen, native, views):
        """Export a native outcome; never turn a partial result into abstention."""
        from .v8_ranked_pair import Arm, FrozenPool

        require(not self.pending and arm in self.by_arm, "unsettled native transport")
        require(type(frozen) is FrozenPool and frozen.contract.query.request_id == case
                and type(native) is Arm and native.first_packet_sha256 == frozen.fingerprint,
                "generation differs from frozen request")
        for pin in (expected, policy, frozen.fingerprint):
            check_sha(pin)
        fields(views, *VIEWS)
        entries = self.by_arm[arm]
        if not entries:
            require(all(v is None for v in views.values()), "terminal has judge views")
            return host_terminal_row(case, expected, policy, arm, frozen, native, [])
        reserved = {e.call_id: e.stage for e in native.result.events if e.outcome == "reserved"}
        require(all(reserved.get(call_id) == self.STAGES[row["role"]]
                    for call_id, row in entries), "native call does not belong to outcome")
        calls = [dict(row) for _, row in entries]
        inp, out = sum(c["input"] for c in calls), sum(c["output"] for c in calls)
        result = native.result
        require(result.model_calls <= len(calls) <= result.model_call_reservations
                and result.known_input_tokens <= inp and result.known_output_tokens <= out,
                "native accounting differs from dispatch")
        if result.status == "answered":
            require(result.model_calls == len(calls) and not result.unknown_model_usage_calls
                    and (result.known_input_tokens, result.known_output_tokens) == (inp, out)
                    and native.citations and result.answer, "unsettled successful answer")
            status = "hypothesis"
        else:
            require(result.status == "partial" and all(v is None for v in views.values()),
                    "unsupported native delivery or judge views")
            status = "invalid"
        # Deep copy the small, text-free verdicts so later caller mutations cannot
        # silently alter the receipt that was just exported.
        row = dict(case_id=case, calls=calls, proposal_status=status,
                   views=json.loads(json.dumps(views, allow_nan=False)))
        packet = frozen.fingerprint
        row["generation"] = dict(packet_sha256=packet,
                                 receipt_sha256=_generation_digest(row, expected, policy, arm, packet))
        return row


def read_arm(receipt, expected, policy, limits, cases, judges, answers,
             *, arm, terminal_enabled):
    fields(receipt, "contract_sha256", "policy_sha256", "rows")
    require(receipt["contract_sha256"] == expected and receipt["policy_sha256"] == policy,
            "arm protocol or policy mismatch")
    require(type(receipt["rows"]) is list, "bad ledger")
    scores, usage, terminals = {}, Counter(calls=0, tokens=0, input=0, output=0), Counter()
    for row in receipt["rows"]:
        terminal = terminal_enabled and type(row) is dict and "terminal" in row
        fields(row, "case_id", "calls", "proposal_status", "views",
               *(("terminal",) if terminal else (("generation",) if terminal_enabled else ())))
        key = row["case_id"]
        require(type(key) is str and key in cases and key not in scores,
                "unexpected or duplicate case")
        if terminal:
            terminals[_validate_terminal(row, expected, policy, arm,
                                         cases[key][arm + "_packet_sha256"])] += 1
            scores[key] = (False, False)
            continue
        if terminal_enabled:
            _validate_generation(row, expected, policy, arm, cases[key][arm + "_packet_sha256"])
        require(type(row["calls"]) is list and row["calls"], "missing generation receipt")
        for call in row["calls"]:
            fields(call, "role", "input", "output", "prompt_sha256", "response_sha256")
            require(call["role"] in ("plan", "retrieve", "reader", "review"), "bad role")
            check_sha(call["prompt_sha256"])
            check_sha(call["response_sha256"])
            inp, out = call["input"], call["output"]
            require(positive(inp) and inp <= limits["input"] and type(out) is int
                    and 0 <= out <= limits["output"], "bad call meter or per-call overflow")
            usage.update(calls=1, tokens=inp + out, input=inp, output=out)
            require(usage["calls"] <= limits["calls"] and usage["tokens"] <= limits["tokens"],
                    "arm over budget")
        scores[key] = score(row, cases[key]["abstain"], judges, answers, native=terminal_enabled)
    require(scores.keys() == cases.keys(), "incomplete cohort")
    return scores, dict(usage), dict(terminals)


def paired(cases, baseline, candidate, index):
    """Resample whole conversations, keeping the estimand question-weighted."""
    groups = defaultdict(list)
    totals = Counter()
    for key, row in sorted(cases.items()):
        if index and row["abstain"]:
            continue
        a, b = baseline[key][index], candidate[key][index]
        groups[row["conversation_id"]].append(b - a)
        totals.update(n=1, rag=int(a), candidate=int(b),
                      repaired=int(b and not a), regressed=int(a and not b))
    clusters = [(sum(g), len(g)) for g in groups.values()]
    ci = None
    if len(clusters) >= 2:
        rng = random.Random(SEED)
        samples = []
        for _ in range(DRAWS):
            diffs, sizes = zip(*rng.choices(clusters, k=len(clusters)), strict=True)
            samples.append(100 * sum(diffs) / sum(sizes))
        samples.sort()
        ci = [samples[DRAWS // 40], samples[-1 - DRAWS // 40]]
    delta = 100 * (totals["repaired"] - totals["regressed"]) / totals["n"]
    return dict(totals, clusters=len(clusters), delta_pp=delta, cluster_ci95_pp=ci)


def evaluate(contract, rag, candidate, *, expected_sha256):
    cases = validate(contract, expected_sha256)
    judges, answers = {}, {}
    args = (contract["limits"], cases, judges, answers)
    terminal_enabled = contract["schema"] == TERMINAL_SCHEMA
    a, cost_a, terminal_a = read_arm(rag, expected_sha256, contract["rag_sha256"], *args,
                                      arm="rag", terminal_enabled=terminal_enabled)
    b, cost_b, terminal_b = read_arm(candidate, expected_sha256, contract["candidate_sha256"], *args,
                                      arm="candidate", terminal_enabled=terminal_enabled)
    require("unresolved" not in judges.values(), "unresolved judge input blocks comparison")
    report = dict(contract_sha256=expected_sha256, split=contract["split"], formal_gate=False,
                  sota=False, unique_judge_inputs=len(judges), draws=DRAWS, seed=SEED,
                  logical_usage=dict(rag=cost_a, candidate=cost_b),
                  strict=paired(cases, a, b, 0), supported_correct=paired(cases, a, b, 1))
    if terminal_enabled:
        report["host_terminals"] = dict(rag=terminal_a, candidate=terminal_b)
    return report


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate JSON key")
    return obj


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("contract", "rag", "candidate"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--contract-sha256", required=True)
    args = parser.parse_args()
    docs = (json.loads(p.read_bytes(), object_pairs_hook=unique)
            for p in (args.contract, args.rag, args.candidate))
    print(json.dumps(evaluate(*docs, expected_sha256=args.contract_sha256), sort_keys=True))


if __name__ == "__main__":
    main()
