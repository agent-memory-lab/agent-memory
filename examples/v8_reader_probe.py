"""Offline, English development diagnostic. Literal answer anchors are not a QA judge."""
import asyncio
import re
from pathlib import Path

from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest
from agent_memory.retrieval.evidence_research_contracts import CallAllowance, ReaderAssessment

# Each group is required, slash separates acceptable surface variants.
ANCHORS = (
    ("green/emerald",), ("tuesday",), ("salmon", "rice"), ("sweater",),
    ("may",), ("chair/chairs", "red"), ("weekdays/weekday",), ("seven/7",),
    ("free", "reservation/reservations"), ("no/excluded",), ("monday", "friday"),
    ("no/not",), ("noon", "courtyard"), ("kitten/cat", "dusk"),
    ("sunday", "saturday"), ("brighton", "express"),
)


def classify(answer, groups, needed, row):
    words = set(re.findall(r"[a-z0-9]+", answer.lower()))
    if not needed <= row["pool"]:
        return "missing_candidate"
    if not needed <= row["delivered"]:
        return "missing_delivery"
    if not all(words.intersection(group.split("/")) for group in groups):
        return "reader_anchor_miss"
    return "supported_anchor_hit"


def diagnose(answer, groups, needed, row, prompt_tokens, cap=512):
    """Independent observations, not an oracle for feasibility or QA correctness."""
    overflow = prompt_tokens > cap
    if overflow != (answer is None):
        raise ValueError("reader execution and input budget disagree")
    missing_candidate = not needed <= row["pool"]
    missing_delivery = not needed <= row["delivered"]
    anchor_hit = None if answer is None else all(
        set(re.findall(r"[a-z0-9]+", answer.lower())).intersection(group.split("/"))
        for group in groups
    )
    legacy = "input_overflow" if overflow else classify(answer, groups, needed, row)
    first = (
        "missing_candidate" if missing_candidate else
        "missing_delivery" if missing_delivery else
        "input_overflow" if overflow else
        "reader_anchor_miss" if not anchor_hit else
        "supported_anchor_hit"
    )
    return {
        "missing_candidate": missing_candidate,
        "missing_delivery": missing_delivery,
        "candidate_present_delivery_missing": not missing_candidate and missing_delivery,
        "input_overflow": overflow,
        "reader_called": answer is not None,
        "anchor_hit": anchor_hit,
        "prompt_tokens": prompt_tokens,
        "first_observed_outcome": first,
        "legacy_outcome": legacy,
    }


def summarize(rows, inputs, outputs):
    # Preserve the old mutually exclusive counters for existing report readers.
    outcomes = ("missing_candidate", "missing_delivery", "reader_anchor_miss",
                "supported_anchor_hit", "input_overflow")
    counts = {k: sum(r["legacy_outcome"] == k for r in rows) for k in outcomes}
    first = {k: sum(r["first_observed_outcome"] == k for r in rows) for k in outcomes}
    observed = {k: sum(r[k] for r in rows) for k in (
        "missing_candidate", "missing_delivery", "candidate_present_delivery_missing",
        "input_overflow", "reader_called",
    )}
    observed["anchor_hit"] = sum(r["anchor_hit"] is True for r in rows)
    observed["anchor_miss"] = sum(r["anchor_hit"] is False for r in rows)
    return dict(counts, questions=len(rows), input_tokens=inputs, output_tokens=outputs,
                attempted_prompt_tokens=sum(r["prompt_tokens"] for r in rows),
                first_observed_outcome=first, observations=observed,
                per_question=rows)


async def evaluate(path, questions, required, arms):
    import torch
    from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

    torch.set_num_threads(2)
    tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True)
    model = AutoModelForSeq2SeqLM.from_pretrained(
        path, use_safetensors=True, local_files_only=True
    ).eval()

    def encode(question, texts):
        prompt = "Answer from the notes.\n" + "\n".join(texts) + "\nQuestion: " + question
        return tokenizer(prompt, return_tensors="pt", truncation=False).input_ids

    def generate(ids, cap):
        with torch.inference_mode():
            return model.generate(ids, max_new_tokens=cap, do_sample=False, num_beams=1)[0, 1:]

    async def read(question, texts, allowance):
        ids = encode(question, texts)
        tokens = await asyncio.to_thread(generate, ids, allowance.max_output_tokens)
        return ReaderAssessment(answer=tokenizer.decode(tokens, skip_special_tokens=True),
                                model_calls=1, input_tokens=ids.shape[1], output_tokens=len(tokens))

    binding = ModelBinding(task="reader", endpoint="local", adapter_id="flan", adapter=read,
                           context_tokens=560, max_output_tokens=48, count_mode="exact")
    request = RouteRequest(task="reader", endpoint="local", authorized_ids={"flan"},
                           input_tokens=512, output_tokens=48, min_count_mode="exact")

    async def authorize(selected, route, args):
        return selected is binding and route == request

    runtime = ModelRuntime(ModelRouter([binding]), authorize=authorize,
                           count_input=lambda b, a: encode(*a[:2]).shape[1])
    reader = runtime.bind(request)
    results = {}
    for mode, rows in arms.items():
        diagnostics = []
        inputs = outputs = 0
        for i, (q, row) in enumerate(zip(questions, rows, strict=True)):
            prompt_tokens = encode(q, row["texts"]).shape[1]
            needed = {f"m{v:02}" for v in required[i]}
            answer = None
            if prompt_tokens <= 512:
                assessment = await reader(q, row["texts"], CallAllowance(f"{mode}-{i}",512,48,1,60000))
                inputs += assessment.input_tokens
                outputs += assessment.output_tokens
                answer = assessment.answer
            diagnostics.append(dict(question=i, **diagnose(
                answer, ANCHORS[i], needed, row, prompt_tokens
            )))
        results[mode] = summarize(diagnostics, inputs, outputs)
    return {"protocol": "reader-probe/2", "revision": (Path(path) / "revision").read_text(encoding="utf-8").strip(),
            "unobserved": ["storage_fidelity", "budget_feasibility", "semantic_qa_accuracy"],
            "arms": results}
