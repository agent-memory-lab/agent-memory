"""R12-M0: isolate the Reader mode/budget contract before real development QA.

This is an opt-in capability probe, not LongMemEval or a production delivery.
Only authored examples are used here; no data downloads, labels, or API calls.
The existing closed-think Reader and its frozen experiments remain unchanged.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace

from . import v8_active_qa as qa
from . import v8_reader_diagnostic as diagnostic

CONTEXT = 2048
WIDE_OUTPUT = 512
ARMS = ("direct64", "direct512", "thinking512")
CLOSED = "<think>\n\n</think>\n\n"
OPEN = "<think>\n"
ASSISTANT = "<|im_end|>\n<|im_start|>assistant\n"
USER = "<|im_end|>\n<|im_start|>user\n"
SYSTEM = "<|im_start|>system\n"


@dataclass(frozen=True)
class Request:
    arm: str
    prompt: str
    input_tokens: int
    output_limit: int


def requests(query, rows, render, count):
    """Freeze the same serialized evidence and verify native template parity.

    A backend that ignores the mode flag, changes the question or system body,
    or inserts extra control tokens cannot silently enter the comparison.
    Both rendered prompts must fit before any model call is made.
    """
    legacy = qa.prompt(qa.ANSWER, query, rows)
    system, sep, body = legacy[len(SYSTEM):].partition(USER)
    body, end, suffix = body.partition(ASSISTANT)
    if not legacy.startswith(SYSTEM) or not sep or not end or suffix != CLOSED:
        raise ValueError("unexpected legacy prompt structure")
    messages = [dict(role="system", content=system), dict(role="user", content=body)]
    direct = render(messages, False)
    thinking = render(messages, True)
    if direct != legacy or thinking != legacy[:-len(CLOSED)] + OPEN:
        raise ValueError("native template mode or evidence drift")
    result = []
    for arm, prompt, output in ((ARMS[0], direct, qa.OUTPUT),
                                (ARMS[1], direct, WIDE_OUTPUT),
                                (ARMS[2], thinking, WIDE_OUTPUT)):
        n = count(prompt)
        if type(n) is not int or not 0 < n <= qa.INPUT or n + output > CONTEXT:
            raise ValueError("common prompt or context budget exceeded")
        result.append(Request(arm, prompt, n, output))
    return tuple(result)


def completion(request, result, keys):
    """Validate physical receipt and accept only a complete final answer.

    The opening think tag is already in the prompt. A missing, repeated,
    or nested closing marker fails closed, not as a correct abstention.
    All generated tokens (including thought) count against the same cap.
    """
    used = result["usage"]
    inp, out = used["prompt_tokens"], used["completion_tokens"]
    if (type(inp) is not int or inp != request.input_tokens
            or type(out) is not int or not 0 <= out <= request.output_limit):
        raise ValueError("physical completion receipt mismatch")
    item = result["choices"][0]
    raw, finish = item["text"], item["finish_reason"]
    if type(raw) is not str:
        raise ValueError("invalid completion type")
    reason, final = "complete", raw
    if finish != "stop":
        reason, final = ("length" if finish == "length" else "other"), ""
    elif request.arm == "thinking512":
        thought, close, final = raw.partition("</think>")
        if not close or qa.CONTROL.search(thought) or qa.CONTROL.search(final):
            reason, final = "thinking_boundary", ""
    elif qa.CONTROL.search(raw):
        reason, final = "direct_control", ""
    proposal = diagnostic.proposal(final, keys)
    if reason == "complete" and proposal["status"] == "invalid":
        reason = "answer_protocol"
    return dict(proposal=proposal, status=reason, input=inp, output=out,
                raw_sha256=sha256(raw.encode("utf-8")).hexdigest())


def native_renderer(model):
    """Render the pinned GGUF metadata itself, not a guessed server flag."""
    from jinja2 import Environment

    template = model.metadata.get("tokenizer.chat_template", "")
    if (model.metadata.get("general.architecture") != "qwen35"
            or sha256(template.encode("utf-8")).hexdigest() != qa.TEMPLATE):
        raise ValueError("Reader template mismatch")

    def fail(message):
        raise ValueError(message)

    env = Environment(autoescape=False)
    env.globals["raise_exception"] = fail
    compiled = env.from_string(template)
    return lambda messages, thinking: compiled.render(
        messages=messages, tools=None, add_generation_prompt=True,
        enable_thinking=thinking, add_vision_id=False)


def run_probe(path):
    import llama_cpp

    if (llama_cpp.__version__ != "0.3.23" or qa.sha(path) != qa.WEIGHTS
            or (path.parent / "revision").read_text(encoding="utf-8").strip() != qa.REVISION):
        raise ValueError("Reader pin mismatch")
    model = llama_cpp.Llama(model_path=str(path), n_ctx=CONTEXT, n_batch=128,
                            n_ubatch=128, n_threads=4, n_threads_batch=4,
                            n_gpu_layers=0, seed=20261225, verbose=False)
    try:
        if model.n_ctx() != CONTEXT:
            raise ValueError("context mismatch")
        render = native_renderer(model)

        def encode(s):
            return model.tokenize(s.encode("utf-8"), add_bos=False, special=True)

        def row(text):
            return SimpleNamespace(occurred_at="2026-01-10T00:00:00+00:00", text=text)

        cases = (
            ({"question": "How many days elapsed between the two visits?",
              "question_date": "2026-01-20T00:00:00+00:00"},
             [row("user: My first visit was on January 3, 2026."),
              row("user: My second visit was on January 8, 2026.")], ("a", "b")),
            ({"question": "What was my sister's appointment time?",
              "question_date": "2026-01-20T00:00:00+00:00"},
             [row("user: My own appointment is at 10 AM.")], ("c",)),
        )
        # Preflight both cases and all arms before any generation.
        plans = [requests(q, rows, render, lambda s: len(encode(s)))
                 for q, rows, _ in cases]
        print("MODE_PREFLIGHT", json.dumps({
            "schema": "v8-reader-mode-probe/1", "cases": len(cases),
            "context": CONTEXT, "input_limit": qa.INPUT,
            "output_limits": [64, WIDE_OUTPUT, WIDE_OUTPUT],
            "template_sha": qa.TEMPLATE, "weight_sha": qa.WEIGHTS,
            "max_calls": 6, "max_input": 6 * qa.INPUT,
            "max_output": 2 * (qa.OUTPUT + 2 * WIDE_OUTPUT),
            "formal_gate": False}, sort_keys=True), flush=True)
        totals = dict(calls=0, input=0, output=0)
        by_arm = {arm: 0 for arm in ARMS}
        for index, (plan, (_, _, keys)) in enumerate(zip(plans, cases, strict=True)):
            order = plan if index == 0 else tuple(reversed(plan))
            for request in order:
                model.reset()
                result = model.create_completion(
                    prompt=encode(request.prompt), max_tokens=request.output_limit,
                    temperature=0, top_p=1.0, seed=20261225)
                observed = completion(request, result, keys)
                totals["calls"] += 1
                totals["input"] += observed["input"]
                totals["output"] += observed["output"]
                if observed["status"] == "complete":
                    by_arm[request.arm] += 1
                # No raw thought, answer, prompt, or source text in logs.
                print("MODE_CASE", json.dumps({
                    "case": index + 1, "arm": request.arm,
                    "status": observed["status"],
                    "proposal_status": observed["proposal"]["status"],
                    "input": observed["input"], "output": observed["output"],
                    "raw_sha256": observed["raw_sha256"],
                    "prompt_sha256": sha256(request.prompt.encode("utf-8")).hexdigest(),
                }, sort_keys=True), flush=True)
        print("MODE_RESULT", json.dumps({
            "usage": totals, "protocol_complete": by_arm,
            "formal_gate": False, "qa_accuracy": None, "actual_cost": None,
        }, sort_keys=True), flush=True)
    finally:
        model.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m experiments.public_longmemeval.v8_reader_mode_probe PINNED_GGUF")
    run_probe(Path(sys.argv[1]))
