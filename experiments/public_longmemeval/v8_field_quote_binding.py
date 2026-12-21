"""Experimental quote-only binding for write-time atom proposals.

No semantic verification, publication, correction, authorization, or Reader
packing is performed here. Reuse the native field-evidence types rather than
introducing a new memory representation. All coordinates come from the host.
"""
from dataclasses import replace
from agent_memory.domain import AtomDraft, MemoryEvent
from agent_memory.fact_qualification import FieldEvidence, SourceSpan


def bind_primary_quotes(event, draft, quotes):
    """Bind all asserted supported fields, or reject the entire proposal.

    quotes: field -> OR list of AND lists of exact, unique primary-source
    quotations. Repeated quotes are ambiguous; never select the first hit.
    Existing evidence must not be silently overwritten. A caller must still
    review the entire source, including modality and omitted qualifiers.
    """
    if not isinstance(event, MemoryEvent) or not isinstance(draft, AtomDraft):
        raise TypeError("typed primary event and draft required")
    if draft.field_evidence:
        raise ValueError("existing field evidence")
    if len(event.content) > 32000:
        raise ValueError("source capacity")
    required = {"subject_id", "predicate", "value"}
    for field in ("valid_from", "valid_to", "conditions", "exceptions", "negated"):
        if getattr(draft, field):
            required.add(field)
    if type(quotes) is not dict or set(quotes) != required:
        raise ValueError("field proof set mismatch")
    evidence = []
    for field in sorted(required):
        alternatives = quotes[field]
        if type(alternatives) is not list or not 1 <= len(alternatives) <= 8:
            raise ValueError("alternative capacity")
        groups = []
        for group in alternatives:
            if type(group) is not list or not 1 <= len(group) <= 8:
                raise ValueError("group capacity")
            spans = []
            for quote in group:
                if type(quote) is not str or not quote.strip() or len(quote) > 16384:
                    raise ValueError("invalid quote")
                start = event.content.find(quote)
                if start < 0 or event.content.find(quote, start + 1) != -1:
                    raise ValueError("missing or ambiguous quote")
                span = SourceSpan(event.id, start, start + len(quote), quote)
                if span in spans:
                    raise ValueError("duplicate span")
                spans.append(span)
            if tuple(spans) in groups:
                raise ValueError("duplicate group")
            groups.append(tuple(spans))
        proof = FieldEvidence(field, tuple(groups))
        if not proof.supported_by(event):
            raise ValueError("field evidence mismatch")
        evidence.append(proof)
    return replace(draft, field_evidence=tuple(evidence))
