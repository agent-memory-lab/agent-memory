"""Opt-in budget probe with immutable source intervals and stable ordinals.

Feed a current native selected packet or its *entire* blocked mandatory attempt,
never a guessed subset. This measures structural fit only. A host still needs
current authorization, review of semantic sufficiency and final citation checks.
"""
from dataclasses import dataclass
from datetime import datetime

from .v8_fragment_packet import Fragment, Source, _checked
from .v8_grouped_meter_replay import minute_packet


@dataclass(frozen=True)
class Plan:
    status: str
    tokens: int
    refs: tuple[Fragment, ...] = ()
    prompt: str | None = None
    blocked_text_tokens: int | None = None


def _basic(value):
    # Called after minute_packet's canonicalization. Keep fractional seconds,
    # timezone offsets and nonzero seconds exactly as received.
    if not value.endswith("Z"):
        return value
    compact = value.replace("-", "").replace(":", "")
    if datetime.fromisoformat(compact) != datetime.fromisoformat(value):
        raise ValueError("instant changed")
    return compact


def locked_refill(question, date, required, live, render, count, *, cap=256,
                  refill=True, novel_only=False, count_text=None):
    """Keep every original interval; at most one relevant whole turn may follow.

    With novel_only, an addition has to match a previously uncovered query anchor.
    The ordered live inventory is the authorized top eight. The trusted render
    callback supplies the full chat envelope, same system instruction throughout.
    Never remove a source in order to fit a more highly ranked alternative.
    """
    from agent_memory.retrieval.analyzer import lexical_terms, query_content_anchors

    if (type(cap) is not int or not 1 <= cap <= 256 or type(refill) is not bool
            or type(novel_only) is not bool
            or type(required) is not tuple or not 1 <= len(required) <= len(live) <= 8
            or any(type(src) is not Source for src in live.values())):
        raise ValueError("invalid plan or inventory")
    inventory = tuple(live.items())
    excerpts = [_checked(ref, live)[1] for ref in required]

    def measure(refs):
        spans = [(ref.source, ref.start, ref.end) for ref in refs]
        q, cutoff, rows = minute_packet(lambda *args: args, question, date, spans, live)
        basic = [[i, _basic(t), *rest] for i, t, *rest in rows]
        variants = (render(q, cutoff, rows), render(q, _basic(cutoff), basic))
        costs = tuple(count(wire) for wire in variants)
        if any(type(n) is not int or n < 1 for n in costs):
            raise ValueError("invalid token count")
        index = int(costs[1] < costs[0])
        return Plan("fit", costs[index], refs, variants[index])

    base = measure(required)
    if base.tokens > cap:
        # Diagnostic only. This is not a prompt or a tokenizer-independent
        # lower bound. Never expose fragments or use this count to admit a plan.
        text_tokens = count_text("\n".join(excerpts)) if count_text is not None else None
        if count_text is not None and (type(text_tokens) is not int or text_tokens < 1):
            raise ValueError("invalid text token count")
        return Plan("over_budget", base.tokens, blocked_text_tokens=text_tokens)
    chosen = base
    if refill and len(required) < len(live):
        keys = {ref.source for ref in required}
        wanted = set(query_content_anchors(question))
        covered = {word for text in excerpts for word in lexical_terms(text)}
        best = None
        for key, src in live.items():
            if key in keys:
                continue
            hits = wanted.intersection(lexical_terms(src.text))
            if not hits or (novel_only and not (hits - covered)):
                continue
            ref = Fragment(key, src.revision, 0, len(src.text))
            _checked(ref, live)
            proposal = measure((*required, ref))
            score = (len(hits - covered), len(hits), -proposal.tokens)
            if proposal.tokens <= cap and (best is None or score > best):
                best, chosen = score, proposal
    # The exact prompt sent for tokenization must still match this snapshot.
    if (measure(chosen.refs) != chosen or count(chosen.prompt) != chosen.tokens
            or tuple(live.items()) != inventory):
        raise ValueError("final input drift")
    return chosen


def observed_refs(query, live, packet, trace, attempts, *, mandatory_raw=None):
    """Convert a complete native attempt, rejecting missing or substituted inputs."""
    import json
    from .v8_grouped_meter_replay import choose_observed_plan, original_spans

    kind, raw, _ = choose_observed_plan(packet, trace, attempts)
    if raw is None:
        return ()

    def decode(wire):
        spans = original_spans(wire, query, live, live)
        rows = json.loads(wire)["evidence"]
        if any(row["revision"] != live[row["id"]].revision for row in rows):
            raise ValueError("observed revision drift")
        if len({k for k, _, _ in spans}) != len(spans):
            raise ValueError("duplicate observed source")
        return tuple(Fragment(k, live[k].revision, a, b) for k, a, b in spans)

    refs = decode(raw)
    mandatory = set(trace.get("mandatory_ids", ()))
    if kind == "mandatory_over_budget":
        if ({r.source for r in refs} != mandatory
                or (mandatory_raw is not None and raw != mandatory_raw)):
            raise ValueError("incomplete mandatory attempt")
    else:
        if refs != tuple(Fragment(c.source_id, c.revision, c.span.start, c.span.end)
                         for c in packet.citations):
            raise ValueError("observed citation drift")
        if mandatory:
            if (trace.get("mandatory_status") != "covered" or mandatory_raw not in attempts
                    or attempts[mandatory_raw] != trace.get("mandatory_tokens")):
                raise ValueError("missing mandatory attempt")
            required = decode(mandatory_raw)
            chosen = {r.source: r for r in refs}
            if {r.source for r in required} != mandatory or not mandatory <= chosen.keys():
                raise ValueError("missing mandatory source")
            if any(chosen[r.source].start > r.start or chosen[r.source].end < r.end
                   for r in required):
                raise ValueError("mandatory interval shrank")
    if not set(trace.get("update_ids", ())) <= {r.source for r in refs}:
        raise ValueError("missing update source")
    return refs


def reprice_native(question, date, bundle, live, render, count, *, novel_only=False, count_text=None):
    """Replay #71's selection once. Measure the same locked attempt with and without refill."""
    from .v8_grouped_meter_replay import original_spans
    from agent_memory.retrieval.premise_discovery import ranked_evidence
    from hashlib import sha256

    if (not 1 <= len(live) <= 8
            or {m.id: (m.text, m.occurred_at.isoformat()) for m in bundle.relevant_memories}
            != {k: (v.text, v.date) for k, v in live.items()}
            or any(v.revision != sha256(v.text.encode()).hexdigest() for v in live.values())):
        raise ValueError("native pool changed")
    attempts, trace = {}, {}
    query = {"question": question}

    mandatory_raw = None

    def measure(raw):
        nonlocal mandatory_raw
        # #71 announces the whole mandatory group before packing it. Capture
        # its wire here, never infer its identity from an equal token count.
        if trace.get("mandatory_ids") and trace.get("mandatory_status") is None:
            if mandatory_raw is not None and raw != mandatory_raw:
                raise ValueError("ambiguous mandatory attempt")
            mandatory_raw = raw
        spans = original_spans(raw, query, live, live)
        rows = [[i, live[k].date, live[k].text[a:b]]
                for i, (k, a, b) in enumerate(spans, 1)]
        n = count(render(question, date, rows))
        if type(n) is not int or n < 1 or attempts.pop(raw, n) != n:
            raise ValueError("native meter changed")
        attempts[raw] = n
        return n

    packet = ranked_evidence(question, bundle, count_input=measure,
                             input_budget=256, item_limit=8, diagnostics=trace)
    required = observed_refs(query, live, packet, trace, attempts, mandatory_raw=mandatory_raw)
    if not required:
        return None, None
    return tuple(locked_refill(question, date, required, live, render, count, refill=refill,
                               novel_only=novel_only, count_text=count_text)
                 for refill in (False, True))
