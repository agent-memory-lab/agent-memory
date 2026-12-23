"""Experimental bridge to #71 minimum_evidence; no Reader or discovery call."""
import json

from .v8_fragment_packet import Fragment, Packet, build_packet


def select_compact(selector, bundle, question, date, premises, live, count, *,
                   cap=256, item_limit=16, search_limit=1024, fits_output=None):
    """Score every exact-selector plan using its final compact representation.

    The caller must pass #71's guarded inputs and perform its delivery guard
    around Reader I/O. `live` is a request-local snapshot, not an authority.
    `covered` only certifies the supplied premises, not semantic sufficiency.
    """
    if type(cap) is not int or not 1 <= cap <= 256:
        raise ValueError("invalid cap")
    if type(item_limit) is not int or not 1 <= item_limit <= 16:
        raise ValueError("invalid item limit")

    def render(raw):
        data = json.loads(raw)
        if data["question"] != question or not data["evidence"]:
            raise ValueError("invalid selector prompt")
        refs = []
        for row in data["evidence"]:
            ref = Fragment(row["id"], row["revision"], row["start"], row["end"])
            src = live.get(ref.source)
            if src is None or src.text[ref.start:ref.end] != row["text"]:
                raise ValueError("selector source mismatch")
            refs.append(ref)
        return build_packet(question, date, refs, refs, live, count, cap=cap)

    def measure(raw):
        packet = render(raw)
        # Unsafe plans are infeasible, but other alternatives may be usable.
        return packet.tokens if packet.tokens is not None else cap + 1

    def output_ok(raw):
        packet = render(raw)
        return packet.status == "covered" and fits_output(packet.prompt) is True

    choice = selector(bundle, question, premises, count_input=measure,
                      input_budget=cap, item_limit=item_limit,
                      search_limit=search_limit,
                      fits_output=output_ok if fits_output is not None else None)
    if choice.status != "covered":
        return Packet(choice.status)
    packet = render(choice.prompt)
    if packet.status != "covered" or packet.tokens != choice.input_tokens:
        raise ValueError("selector/render count drift")
    refs = {Fragment(c.source_id, c.revision, c.span.start, c.span.end)
            for c in choice.citations}
    if (len(refs) != len(choice.citations) or
            refs != {c.fragment for c in packet.citations} or
            any(c.source_chars != len(live[c.source_id].text) for c in choice.citations)):
        raise ValueError("selector/render citation drift")
    if fits_output is not None and fits_output(packet.prompt) is not True:
        return Packet("output_budget")
    return packet
