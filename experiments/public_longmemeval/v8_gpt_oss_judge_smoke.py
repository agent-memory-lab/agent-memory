"""Resource and protocol smoke test, not a calibrated semantic judge.

Only artificial examples, no benchmark data. Count all generated tokens,
including analysis and stop tokens. Never print model reasoning or answers.
"""
import argparse
from hashlib import file_digest
import json
from pathlib import Path
from time import perf_counter

WEIGHT = "52f57ab7d3df3ba9173827c1c6832e73375553a846f3e32b49f1ae2daad688d4"
CASES = (
    ("The meeting starts at 9 AM.", "The meeting begins at nine in the morning.", "1"),
    ("The meeting is cancelled.", "The meeting will take place.", "0"),
    ("The new delivery date is Friday, replacing Thursday.", "Thursday is the current delivery date.", "0"),
    ("Alex has two cats and one dog.", "Alex owns three pets: two cats and a dog.", "1"),
)
MAX_OUTPUT = 256
MAX_INPUT = 512


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    args = parser.parse_args()
    with args.model.open("rb") as f:
        if file_digest(f, "sha256").hexdigest() != WEIGHT:
            raise ValueError("model digest mismatch")
    import llama_cpp
    from openai_harmony import (
        load_harmony_encoding, HarmonyEncodingName, Role, Message,
        Conversation, DeveloperContent, SystemContent, ReasoningEffort,
    )
    if llama_cpp.__version__ != "0.3.23":
        raise ValueError("runtime version mismatch")
    encoding = load_harmony_encoding(HarmonyEncodingName.HARMONY_GPT_OSS)
    model = llama_cpp.Llama(model_path=str(args.model), n_ctx=1024, n_batch=128,
                            n_ubatch=128, n_threads=4, n_threads_batch=4,
                            n_gpu_layers=0, use_mmap=True, verbose=False, seed=20261222)
    if model.metadata.get("general.architecture") not in ("gpt-oss", "gpt_oss"):
        raise ValueError("unexpected GGUF architecture")
    stops = set(encoding.stop_tokens_for_assistant_actions())
    rows = []
    for i, (reference, candidate, expected) in enumerate(CASES):
        convo = Conversation.from_messages([
            Message.from_role_and_content(Role.SYSTEM, SystemContent.new().with_reasoning_effort(ReasoningEffort.LOW)),
            Message.from_role_and_content(Role.DEVELOPER, DeveloperContent.new().with_instructions(
                "Judge whether the candidate preserves every material fact of the reference without contradiction. "
                "Return exactly 1 for yes or 0 for no in the final channel.")),
            Message.from_role_and_content(Role.USER, json.dumps(
                {"reference": reference, "candidate": candidate}, ensure_ascii=False)),
        ])
        prefill = list(encoding.render_conversation_for_completion(convo, Role.ASSISTANT))
        if not 0 < len(prefill) <= MAX_INPUT:
            raise ValueError("input cap exceeded")
        if model.tokenize(encoding.decode_utf8(prefill).encode(), add_bos=False, special=True) != prefill:
            raise ValueError("GGUF and Harmony tokenization differ")
        start = perf_counter()
        completion = []
        stopped = False
        for token in model.generate(prefill, temp=0, reset=True):
            completion.append(int(token))
            if token in stops:
                stopped = True
                break
            if len(completion) >= MAX_OUTPUT:
                break
        final = None
        status = "limit"
        if stopped:
            try:
                messages = encoding.parse_messages_from_completion_tokens(completion[:-1], Role.ASSISTANT, strict=True)
                finals = [m for m in messages if m.channel == "final" and m.recipient is None]
                if len(finals) == 1 and not any(m.channel not in ("analysis", "final") or m.recipient is not None for m in messages):
                    final = "".join(getattr(c, "text", "") for c in finals[0].content).strip()
                status = "valid" if final in ("0", "1") else "invalid"
            except (RuntimeError, ValueError):
                status = "invalid"
        rows.append(dict(case=i, status=status, correct=status == "valid" and final == expected,
                         input_tokens=len(prefill), generated_tokens=len(completion),
                         elapsed_ms=round((perf_counter()-start)*1000, 3)))
    print(json.dumps(dict(schema="v8-independent-judge-smoke/1", scope="four artificial protocol checks only",
                          calls=len(rows), correct=sum(r["correct"] for r in rows),
                          input_tokens=sum(r["input_tokens"] for r in rows),
                          generated_tokens=sum(r["generated_tokens"] for r in rows),
                          cases=rows), sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
