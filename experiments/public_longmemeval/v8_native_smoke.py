"""One-shot SQLite transport smoke on synthetic facts only. No benchmark claims."""
import asyncio
import hashlib
import json
import re
import sys
import subprocess
from collections import Counter
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from agent_memory import AgentMemory
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_research import (
    EvidenceResearchLoop,
    QueryContract,
    ResearchLimits,
)
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.evidence_research_reader import (
    BoundedJsonResearchReader,
    ResearchModelReply,
)
from agent_memory.retrieval.reviewed_qa import answer_reviewed_question

WEIGHTS = "cd76ec205963b3b33350093e6904d9de16c4e666fd104e1f632d25c7f15f2a13"
TEMPLATE = "a4aee8afcf2e0711942cf848899be66016f8d14a889ff9ede07bca099c28f715"
LIMITS = ResearchLimits(max_rounds=1, max_model_calls=2, max_elapsed_ms=300000,
                        reader_output_tokens=192)
INPUT = 1280
CASES = (
    ("The Lantern workshop is in Oslo.", "In which city is the Lantern workshop?", "oslo"),
    ("The Maple seminar is in Lima.", "In which city is the Maple seminar?", "lima"),
    ("The Cedar seminar starts at noon.", "In which city is the Cedar seminar?", None),
)


# A separate, fixed pilot. Each raw history contains exactly two relevant
# records. Giving both to both readers removes discovery as a confounder.
IMPLICIT = (
    (("The original Atlas booking cost 30 dollars.",
      "The corrected Atlas booking cost 42 dollars."),
     "How much did the Atlas booking cost increase after the correction?", "12"),
    (("The actual Harbor trip took 26 hours.",
      "The planned Harbor trip duration was 21 hours."),
     "By how many hours did the actual Harbor trip exceed the planned duration?", "5"),
)
PLAN_LIMITS = replace(LIMITS, max_model_calls=3, reader_output_tokens=384)

# Fixed, disjoint synthetic controls. The original two retain exact prompts.
CHALLENGE = (
    ("correction", *IMPLICIT[0], True, True),
    ("comparison", *IMPLICIT[1], True, True),
    ("counterevidence", ("The original Lumen ticket cost 30 dollars.",
                         "The corrected Lumen ticket cost 42 dollars. The previous estimate of 50 dollars was explicitly rejected."),
     "How much did the Lumen ticket cost increase after the correction?", "12", True, True),
    ("missing_operand", ("The corrected Nova ticket cost 42 dollars.",
                         "The original Nova ticket cost was never recorded."),
     "How much did the Nova ticket cost increase after the correction?", None, False, True),
    ("atomic", ("The actual Birch trip lasted 26 hours.",
                "The planned Birch trip duration was 21 hours."),
     "How many hours did the Birch trip actually last?", "26", False, False),
)


def require(ok):
    if not ok:
        raise ValueError("native_smoke_guard")


def load(path, *, implicit=False):
    import llama_cpp

    with path.open("rb") as f:
        require(hashlib.file_digest(f, "sha256").hexdigest() == WEIGHTS)
    require(llama_cpp.__version__ == "0.3.23")
    model = llama_cpp.Llama(model_path=str(path), n_ctx=2560 if implicit else 1536, n_batch=128, n_ubatch=128,
                            n_threads=4, n_threads_batch=4, n_gpu_layers=0,
                            seed=20261225, verbose=False)
    require(model.metadata.get("general.architecture") == "qwen35"
            and hashlib.sha256(model.metadata["tokenizer.chat_template"].encode()).hexdigest()
            == TEMPLATE)
    return model


def verifier_wire_schema():
    """Constrain wire shape only; the host still checks every citation and premise."""
    return {
        "type": "object",
        "properties": {"dispositions": {
            "type": "array", "minItems": 1, "maxItems": 16,
            "items": {
                "type": "object",
                "properties": {
                    "requirement_id": {"type": "string"},
                    "state": {"enum": ["supported", "missing", "conflict", "refuted", "unknown"]},
                    "evidence_keys": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["requirement_id", "state", "evidence_keys"],
                "additionalProperties": False,
            },
        }},
        "required": ["dispositions"], "additionalProperties": False,
    }


def planner_wire_schema(question):
    """Bounded synthetic experiment: every allowed quote is a literal question span.

    Word endpoints are independent of labels, expected answers and evidence.
    An empty plan and all existing roles remain available. Host validation and
    semantic review are unchanged; extractiveness alone proves no necessity.
    """
    words = tuple(re.finditer(r"\w+", question))
    require(0 < len(words) <= 32 and len(question) <= 512)
    spans = tuple(dict.fromkeys(
        question[first.start():last.end()]
        for i, first in enumerate(words) for last in words[i:]
        if last.end() - first.start() <= 128
    ))
    require(bool(spans))
    return {
        "type": "array", "minItems": 0, "maxItems": 4,
        "items": {
            "type": "object",
            "properties": {
                "role": {"enum": ["original", "current", "effective", "operand",
                                  "condition", "exception", "entity", "event"]},
                "quote": {"enum": list(spans)},
            },
            "required": ["role", "quote"], "additionalProperties": False,
        },
    }


class NativeCallGate:
    """A cancelled await is not proof that the native worker has stopped."""
    def __init__(self):
        self.poisoned = False
        self.pending = None

    def assert_idle(self):
        require(not self.poisoned and (self.pending is None or self.pending.done()))

    async def run(self, fn):
        self.assert_idle()
        self.pending = asyncio.create_task(asyncio.to_thread(fn))
        try:
            return await asyncio.shield(self.pending)
        except asyncio.CancelledError:
            # Never reset, tokenize or generate on this context again. The
            # isolated child exits after its worker finishes or is killed.
            self.poisoned = True
            self.pending.add_done_callback(
                lambda task: task.exception() if not task.cancelled() else None)
            raise


async def case(model, memory, fact, question, expected, *, verifier_grammar=None,
               diagnostic=False, both_sources=True, constrained_planner=False):
    implicit = isinstance(fact, tuple)
    limits, cap = (PLAN_LIMITS, 2048) if implicit else (LIMITS, INPUT)
    for text in fact if implicit else (fact,):
        await memory.remember(text)
    instruction = ((" Cite both sources. Answer with just the integer." if both_sources
                    else " Answer with just the integer.") if implicit
                   else " Answer with just the city name.")
    query = MemoryQuery(memory.scope, question + instruction, token_budget=cap,
                        include_current_state=False, request_id="native-smoke")
    cache, meter, receipts = {}, Counter(), []
    tags, packets = {}, {}
    arm = "direct"
    gate = NativeCallGate()

    def encode(prompt):
        gate.assert_idle()
        require("<|" not in prompt)
        system, body = prompt.split("INPUT_JSON=", 1)
        rendered = (f"<|im_start|>system\n{system}INPUT_JSON=<|im_end|>\n<|im_start|>user\n{body}"
                    "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n")
        return model.tokenize(rendered.encode(), add_bos=False, special=True)

    def count(prompt):
        return len(encode(prompt))

    def observe(*receipt):
        receipts.append(receipt)
        meter[arm + "_receipt_input"] += receipt[1]
        meter[arm + "_receipt_output"] += receipt[2]

    async def generate(stage, prompt, allowance):
        ids = encode(prompt)
        require(0 < len(ids) <= min(cap, allowance.input_tokens)
                and allowance.max_output_tokens == limits.reader_output_tokens
                and allowance.remaining_ms > 0 and allowance.max_model_calls == 1)
        key = arm, stage
        require(key not in tags)
        tags[key] = True
        if stage == "read":
            evidence = json.loads(prompt.split("INPUT_JSON=", 1)[1])["evidence"]
            packets[arm] = evidence
            if implicit:
                full = len(packets[arm]) == 2 and {r["text"] for r in packets[arm]} == set(fact)
                meter[arm + "_full_packet"] = int(full)
                if not diagnostic:
                    require(full)
        # Share a Reader output only on exactly identical token sequences.
        if stage in cache and cache[stage][0] == ids:
            require(stage == "read")
            meter["reused"] += 1
            return cache[stage][1]
        require(meter["calls"] < (4 if implicit else 2))
        meter["calls"] += 1
        start = monotonic()
        options = {}
        if stage == "plan" and constrained_planner:
            from llama_cpp import LlamaGrammar
            question_input = json.loads(prompt.split("INPUT_JSON=", 1)[1])["question"]
            schema = planner_wire_schema(question_input)
            options["grammar"] = LlamaGrammar.from_json_schema(json.dumps(schema), verbose=False)
            meter["reviewed_plan_grammar_calls"] += 1
            meter["reviewed_plan_allowed_spans"] = len(schema["items"]["properties"]["quote"]["enum"])
        if stage == "verify" and verifier_grammar is not None:
            options["grammar"] = verifier_grammar
            meter["reviewed_verify_grammar_calls"] += 1
        def complete():
            model.reset()
            return model.create_completion(
                prompt=ids, max_tokens=allowance.max_output_tokens,
                temperature=0, top_p=1.0, seed=20261225, **options)
        if diagnostic:
            print("CHALLENGE_STAGE", json.dumps(dict(arm=arm, stage=stage,
                  status="started", input_tokens=len(ids), remaining_ms=allowance.remaining_ms)),
                  flush=True)
        try:
            result = await gate.run(complete)
        except asyncio.CancelledError:
            if diagnostic:
                print("CHALLENGE_STAGE", json.dumps(dict(arm=arm, stage=stage,
                      status="cancelled_context_poisoned")), flush=True)
            raise
        used, item = result["usage"], result["choices"][0]
        inp, out = used["prompt_tokens"], used["completion_tokens"]
        require(inp == len(ids) and 0 < out <= allowance.max_output_tokens)
        meter.update(input=inp, output=out, elapsed_ms=int((monotonic() - start) * 1000))
        stage_tag = arm + "_" + stage
        meter[stage_tag + "_input"] += inp
        meter[stage_tag + "_output"] += out
        meter[stage_tag + "_hit_output_cap"] += int(out == allowance.max_output_tokens)
        meter[stage_tag + "_incomplete"] += int(item["finish_reason"] != "stop")
        reply = ResearchModelReply(item["text"], inp, out, item["finish_reason"])
        cache[stage] = (ids, reply)
        return reply

    async def read(prompt, allowance):
        return await generate("read", prompt, allowance)

    async def verify(prompt, allowance):
        return await generate("verify", prompt, allowance)

    async def plan(prompt, allowance):
        require(set(json.loads(prompt.split("INPUT_JSON=", 1)[1])) == {"question"})
        return await generate("plan", prompt, allowance)

    def score(name, result, raw):
        for event in result.events:
            if event.stage == "review_rejection":
                meter[name + "_rejected_" + event.outcome] += 1
            if diagnostic and event.stage in ("question_plan_rejection",
                                               "premise_review_disagreement"):
                meter[name + "_" + event.stage + "_" + event.outcome] += 1
            if diagnostic and event.stage == "premise_review_state":
                rid, state = event.outcome.split(":", 1)
                role = rid.rsplit("-", 1)[-1]
                if (role in ("fact", "original", "current", "effective", "operand",
                             "condition", "exception", "entity", "event")
                        and state in ("supported", "missing", "conflict", "refuted",
                                      "unknown", "unconfirmed")):
                    meter[name + "_premise_" + role + "_" + state] += 1
                else:
                    meter[name + "_premise_other"] += 1
            if event.outcome in ("failed", "timed_out"):
                meter[name + "_" + event.stage + "_failure"] += 1
        meter[name + "_logical_input"] = result.known_input_tokens
        meter[name + "_logical_output"] = result.known_output_tokens
        meter[name + "_unknown_usage"] = result.unknown_model_usage_calls
        meter[name + "_answered"] = int(result.status == "answered")
        if diagnostic:
            reason = result.reason if result.reason in (
                "invalid_question_plan", "round_budget_exhausted", "callback_failed",
                "deadline_exceeded", "empty_answer", "model_call_budget_exhausted",
                "evidence_budget_exhausted", "no_new_evidence", "call_budget_exhausted",
            ) else "other"
            meter[name + "_stop_" + reason] += 1
        meter[name + "_callback_failed"] = int(result.reason == "callback_failed")
        meter[name + "_deadline_exceeded"] = int(result.reason == "deadline_exceeded")
        if expected is None:
            meter[name + "_unsupported_answer"] = int(result.answer is not None)
            # Runtime errors are not successful abstentions.
            meter[name + "_refusal"] = int(result.answer is None and result.reason == "round_budget_exhausted")
        else:
            meter[name + "_exact"] = int(result.status == "answered"
                                         and result.answer.strip().casefold().rstrip(".") == expected)
        if implicit and result.answer is not None and expected is not None:
            uses = json.loads(raw)["supports"]
            cited = {k for row in uses for k in row["evidence_keys"]}
            meter[name + "_exact_with_both_keys"] = int(
                meter[name + "_exact"] and meter[name + "_full_packet"]
                and cited == {r["key"] for r in packets[name]}
            )

    # Same native raw-evidence retrieval and caps. Only the second arm verifies.
    reader = BoundedJsonResearchReader(read, count_prompt_tokens=count,
                                       strict_receipts=True, receipt_observer=observe,
                                       compact_references=implicit)
    baseline = EvidenceResearchLoop(SQLiteResearchBackend.from_memory(memory), reader)
    direct = await baseline.answer(replace(QueryContract.for_question(query), limits=limits))
    if not diagnostic:
        require("read" in cache and direct.reason != "deadline_exceeded")
    direct_raw = cache["read"][1].text if "read" in cache else ""
    # Freeze the completed control before any reviewed-arm failure can erase it.
    score("direct", direct, direct_raw)
    meter["direct_completed"] = 1
    arm = "reviewed"
    try:
        reviewed = await answer_reviewed_question(
            memory, query, reader_transport=read, verifier_transport=verify,
            count_prompt_tokens=count, receipt_observer=observe, limits=limits,
            planner_transport=plan if implicit else None, compact_references=implicit,
        )
    except Exception as exc:
        if not diagnostic:
            raise
        # The completed control remains valid; reviewed is a failed attempt.
        # Receipts already received are lower bounds, never a full cost.
        meter.update(execution_error=1, usage_incomplete=1, reviewed_execution_error=1,
                     reviewed_unknown_usage=1)
        meter["reviewed_logical_input"] = meter["reviewed_receipt_input"]
        meter["reviewed_logical_output"] = meter["reviewed_receipt_output"]
        meter["receipts"] = len(receipts)
        print("CHALLENGE_STAGE", json.dumps(dict(arm="reviewed",
              status="python_exception", exception_type=type(exc).__name__)), flush=True)
        return meter
    if not diagnostic:
        require(reviewed.reason != "deadline_exceeded")
    if implicit:
        meter["plans"] = int("plan" in cache)
        meter["nonempty_plans"] = int(any(e.stage == "question_plan_size" and e.outcome != "0"
                                            for e in reviewed.events))
        meter["matched_packets"] = int("direct" in packets and "reviewed" in packets
                                       and packets["direct"] == packets["reviewed"])
        meter["validated_plan_size"] = max((int(e.outcome) for e in reviewed.events
                                           if e.stage == "question_plan_size"), default=-1)
        meter["two_or_more_anchors"] = int(meter["validated_plan_size"] >= 2)
    else:
        require(meter["reused"] == 1)
    meter["verified_calls"] = int("verify" in cache)
    meter["review_completed"] = int(any(
        e.stage == "premise_review" and e.outcome == "completed" for e in reviewed.events
    ))
    meter["receipts"] = len(receipts)
    require(len(receipts) == meter["calls"] + meter["reused"])
    score("reviewed", reviewed, cache["read"][1].text if "read" in cache else "")
    if gate.poisoned:
        meter.update(execution_error=1, usage_incomplete=1, reviewed_execution_error=1)
    return meter


async def smoke(model, *, implicit=False, structured_verifier=False):
    grammar = None
    if structured_verifier:
        from llama_cpp import LlamaGrammar
        grammar = LlamaGrammar.from_json_schema(json.dumps(verifier_wire_schema()), verbose=False)
    cases = IMPLICIT if implicit else CASES
    totals = Counter()
    with TemporaryDirectory() as root:
        for i, args in enumerate(cases):
            async with AgentMemory.local(Path(root) / f"{i}.sqlite") as memory:
                totals.update(await case(model, memory, *args, verifier_grammar=grammar))
    print("NATIVE_SMOKE", json.dumps(dict(totals, cases=len(cases), implicit=implicit, structured_verifier=structured_verifier, formal_gate=False),
                                     sort_keys=True), flush=True)
    if structured_verifier:
        require(totals["reviewed_verify_grammar_calls"] == totals["verified_calls"] == len(cases))
    require(totals["review_completed"] > 0)
    if implicit:
        require(totals["matched_packets"] == totals["plans"] == len(cases))
        require(totals["review_completed"] == len(cases))
        require(totals["reviewed_callback_failed"] == totals["direct_callback_failed"] == 0)


async def challenge(model):
    from llama_cpp import LlamaGrammar
    grammar = LlamaGrammar.from_json_schema(json.dumps(verifier_wire_schema()), verbose=False)
    totals = Counter()
    with TemporaryDirectory() as root:
        for i, (name, facts, question, expected, both, should_plan) in enumerate(CHALLENGE):
            try:
                async with AgentMemory.local(Path(root) / f"{i}.sqlite") as memory:
                    row = await case(model, memory, facts, question, expected,
                                     verifier_grammar=grammar, diagnostic=True, both_sources=both)
                row["plan_expected_match"] = int(
                    row["validated_plan_size"] >= 2 if should_plan else row["validated_plan_size"] == 0)
                for arm in ("direct", "reviewed"):
                    row[arm + "_strict_correct"] = (
                        row[arm + "_refusal"] if expected is None else
                        row[arm + "_exact_with_both_keys"] if both else row[arm + "_exact"])
            except Exception:
                # The case remains in both denominators. Cost is unknown rather
                # than reported as zero if an exceptional call lost accounting.
                row = Counter(execution_error=1, usage_incomplete=1)
            totals.update(row)
            print("CHALLENGE_CASE", json.dumps(dict(row, name=name), sort_keys=True), flush=True)
    print("CHALLENGE_TOTAL", json.dumps(dict(totals, cases=len(CHALLENGE),
                                             formal_gate=False), sort_keys=True), flush=True)
    require(totals["execution_error"] == 0)

async def challenge_child(path, name):
    from llama_cpp import LlamaGrammar
    spec, = (entry for entry in CHALLENGE if entry[0] == name)
    _, facts, question, expected, both, should_plan = spec
    model = load(path, implicit=True)
    grammar = LlamaGrammar.from_json_schema(json.dumps(verifier_wire_schema()), verbose=False)
    try:
        with TemporaryDirectory() as root:
            async with AgentMemory.local(Path(root) / "case.sqlite") as memory:
                row = await case(model, memory, facts, question, expected,
                                 verifier_grammar=grammar, diagnostic=True, both_sources=both,
                                 constrained_planner=True)
        row["plan_expected_match"] = int(not row["reviewed_execution_error"] and (
            row["validated_plan_size"] >= 2 if should_plan else row["validated_plan_size"] == 0))
        for arm in ("direct", "reviewed"):
            row[arm + "_strict_correct"] = (
                row[arm + "_refusal"] if expected is None else
                row[arm + "_exact_with_both_keys"] if both else row[arm + "_exact"])
        if row["reviewed_execution_error"]:
            row["reviewed_strict_correct"] = 0
        row["usage_incomplete"] = int(bool(row["usage_incomplete"] or
                                         row["direct_unknown_usage"] or row["reviewed_unknown_usage"]))
    except Exception as exc:
        # A failed runtime case is never credited as an abstention.
        row = Counter(execution_error=1, usage_incomplete=1)
        print("CHALLENGE_STAGE", json.dumps(dict(status="python_exception",
              exception_type=type(exc).__name__)), flush=True)
    print("CHALLENGE_CASE", json.dumps(dict(row, name=name), sort_keys=True), flush=True)
    require(not row["execution_error"] and not row["usage_incomplete"])


def apply_isolated_exit(row, code):
    """Keep independently finished control scores; never credit failed review."""
    if code != 0:
        row["execution_error"] = 1
        row["usage_incomplete"] = 1
        row["reviewed_strict_correct"] = 0
        if row["direct_completed"] != 1:
            row["direct_strict_correct"] = 0
    return row


def challenge_isolated(path):
    # Target the two observed deadline failures; never combine with old scores.
    names = ("correction", "counterevidence")
    totals = Counter()
    for name in names:
        cmd = [sys.executable, "-B", "-m", __name__ if __name__ != "__main__"
               else "experiments.public_longmemeval.v8_native_smoke",
               str(path), "--challenge-child", name]
        try:
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  timeout=720, check=False)
            raw, code = proc.stdout, proc.returncode
        except subprocess.TimeoutExpired as exc:
            raw, code = exc.stdout or b"", 124
        rows = []
        for line in raw.decode("utf-8", errors="replace").splitlines():
            if line.startswith("CHALLENGE_STAGE "):
                print("ISOLATED_STAGE", name, line, flush=True)
            elif line.startswith("CHALLENGE_CASE "):
                rows.append(json.loads(line.removeprefix("CHALLENGE_CASE ")))
        if len(rows) == 1 and rows[0].pop("name", None) == name:
            row = Counter(rows[0])
        else:
            row = Counter(execution_error=1, usage_incomplete=1)
        row = apply_isolated_exit(row, code)
        totals.update(row)
        print("ISOLATED_CASE", json.dumps(dict(row, name=name, process_returncode=code),
                                          sort_keys=True), flush=True)
    print("ISOLATED_TOTAL", json.dumps(dict(totals, cases=len(names), formal_gate=False,
                                         historical_run=53198191755,
                                         verifier_prompt="compact_role_conditioned_historical",
                                         planner_wire="exact_question_spans"), sort_keys=True), flush=True)
    require(not totals["execution_error"] and not totals["usage_incomplete"])


if __name__ == "__main__":
    flags = sys.argv[2:]
    if flags == ["--challenge-isolated"]:
        challenge_isolated(Path(sys.argv[1]))
        sys.exit(0)
    if len(flags) == 2 and flags[0] == "--challenge-child":
        asyncio.run(challenge_child(Path(sys.argv[1]), flags[1]))
        sys.exit(0)
    if flags == ["--challenge"]:
        asyncio.run(challenge(load(Path(sys.argv[1]), implicit=True)))
        sys.exit(0)
    require(flags in ([], ["--implicit"], ["--implicit", "--structured-verifier"]))
    use_plan = "--implicit" in flags
    asyncio.run(smoke(load(Path(sys.argv[1]), implicit=use_plan), implicit=use_plan,
                      structured_verifier="--structured-verifier" in flags))
