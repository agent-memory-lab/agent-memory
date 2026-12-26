"""Opt-in, current-event QA on an initialized AgentMemory.local instance.

Use the same review and generation prompts as the public snapshot experiment.
Only use trusted, metered local model adapters. No external data transfer here.
This route deliberately cannot answer a registered or historical query.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from inspect import isawaitable
from time import monotonic

from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_research import EvidenceResearchLoop
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.evidence_research_contracts import (
    EvidenceGap, EvidenceRequirement, EvidenceUse, QueryContract, ReaderAssessment,
    ResearchLimits,
)

from .v8_active_qa import (
    ANSWER, CONTROL, INPUT, OUTPUT, REVIEW, Belief, belief, bind_gap, prompt, refs,
)


@dataclass(frozen=True)
class NativeProposal:
    state: str
    reason: str
    calls: int
    input_tokens: int
    output_tokens: int
    unknown_usage: int
    probes: int
    answer: str | None = None
    # Per citation: stable source ID and request-local version/occurrence binding.
    citations: tuple[tuple[str, str], ...] = ()
    entailment_verified: bool = False


async def answer_current(memory, question, count, predict, *, max_tokens=2 * (INPUT + OUTPUT),
                         timeout_ms=240000):
    """Return only a validated proposal, never a draft or an unverified read set.

    count() must use the Reader tokenizer. predict() takes one full prompt and
    returns (text, input_tokens, output_tokens), synchronously or asynchronously.
    Its own generation limit must be OUTPUT. Caller supplies a plain event question.
    """
    memory._require_initialized()
    if (type(max_tokens) is not int or max_tokens < 0
            or type(timeout_ms) is not int or not 1 <= timeout_ms <= 240000):
        raise ValueError("invalid native budget")
    backend = SQLiteResearchBackend.from_memory(memory)
    registered = getattr(memory.provider, "handles_fact_question", None)
    if (memory._recall_pipeline is not None or callable(registered) and registered(question)):
        raise ValueError("use the configured recall or registered fact route")
    query = MemoryQuery(memory.scope, question, include_current_state=False,
                        limit=memory.limits.max_recall_items,
                        token_budget=min(memory.limits.max_context_tokens, 32768))
    meta = dict(question=question, question_date=datetime.now(UTC).isoformat())
    deadline = monotonic() + timeout_ms / 1000
    reviewed = ()
    state = Belief("unknown")
    calls = inp = out = unknown = probes = 0
    stop = ""

    def end(reason, answer=None, citations=()):
        return NativeProposal(state.state, reason, calls, inp, out, unknown, probes,
                              answer, citations)

    async def stage(review):
        nonlocal calls, inp, out, unknown, probes
        remaining = int((deadline - monotonic()) * 1000)
        if remaining <= 0:
            return None
        follow = not review and bool(state.gap)
        # The internal obligation is revalidation of the complete read set.
        # Actual answer citations are parsed separately after the final guard.
        obligation = EvidenceRequirement("read-set", state.gap or question)
        limits = ResearchLimits(max_rounds=2 if follow else 1, max_calls=7,
                                max_model_calls=2 if follow else 1, max_elapsed_ms=remaining,
                                max_reserved_tokens=262144, reader_output_tokens=1024,
                                max_evidence_items=query.limit)
        contract = QueryContract(query, (obligation,), limits=limits)

        attempts = 0
        wave = 0

        async def reader(c, rows, allowance):
            nonlocal stop, attempts, wave
            wave += 1
            keys = tuple(r.key for r in rows)
            if (not rows or reviewed and (keys[:len(reviewed)] != reviewed
                                         or wave == 1 and keys != reviewed)):
                stop = "source_changed" if reviewed else "no_evidence"
                raise ValueError(stop)
            if follow and len(rows) == len(reviewed):
                if len(rows) >= query.limit:
                    stop = "context_full"
                    raise ValueError(stop)
                return ReaderAssessment(gaps=(EvidenceGap(obligation.id),))
            text = prompt(REVIEW if review else ANSWER, meta, rows)
            n = count(text)
            if (type(n) is not int or not 0 < n <= min(INPUT, allowance.input_tokens)
                    or allowance.max_model_calls != 1 or allowance.max_output_tokens < OUTPUT
                    or inp + out + n + OUTPUT > max_tokens or calls >= 2
                    or monotonic() >= deadline):
                stop = "budget"
                raise ValueError(stop)
            attempts += 1
            value = predict(text)
            raw, used, generated = await value if isawaitable(value) else value
            if (type(raw) is not str or type(used) is not int or used != n
                    or type(generated) is not int or not 0 <= generated <= OUTPUT):
                stop = "invalid_receipt"
                raise ValueError(stop)
            return ReaderAssessment(raw.strip() or "INVALID",
                                    (EvidenceUse(obligation.id, keys),),
                                    model_calls=1, input_tokens=used, output_tokens=generated)

        result = await EvidenceResearchLoop(backend, reader).answer(contract)
        calls += attempts
        inp += result.known_input_tokens
        out += result.known_output_tokens
        # A guard/budget rejection before dispatch incurs no unknown model call.
        unknown += max(0, attempts - result.model_calls)
        if follow:
            probes += int(sum(e.stage == "retrieve_native" and e.outcome == "reserved"
                              for e in result.events) == 2)
        return result

    review = await stage(True)
    if review is None or monotonic() >= deadline:
        return end("deadline")
    if review.status != "answered":
        return end(stop or review.reason)
    pool = {r.key: r for r in review.evidence}
    reviewed = tuple(pool)
    state = bind_gap(belief(review.answer, reviewed), meta, pool)
    if state.state == "unknown":
        return end("review_invalid")
    if callable(registered) and state.gap and registered(state.gap):
        return end("registered_gap")
    # The second prompt must retain the inspected evidence even before refill.
    minimum = count(prompt(ANSWER, meta, review.evidence))
    if (type(minimum) is not int or not 0 < minimum <= INPUT
            or inp + out + minimum + OUTPUT > max_tokens):
        return end("budget")
    result = await stage(False)
    if result is None or monotonic() >= deadline:
        return end("deadline")
    if result.status != "answered":
        return end(stop or result.reason)
    if result.answer.casefold() == "abstain":
        return end("abstain")
    label, sep, answer = result.answer.partition(":")
    answer = answer.strip()
    by_key = {r.key: r.source_id for r in result.evidence}
    try:
        cited = refs(label.strip(), tuple(by_key))
    except ValueError:
        return end("invalid_citation")
    if not sep or not answer or answer.casefold() == "abstain" or CONTROL.search(answer):
        return end("invalid_answer")
    if not set(state.anchors) <= set(cited):
        return end("missing_anchor")
    if state.gap and not set(cited).difference(reviewed):
        return end("missing_new_support")
    return end("hypothesis", answer, tuple((by_key[k], k) for k in cited))
