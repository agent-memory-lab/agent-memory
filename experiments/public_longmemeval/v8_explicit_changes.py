"""Opt-in relation extraction for a closed vocabulary of event fields.

Link explicit changes in occurrence order, never discard the superseded turn.
Unknown prose stays unreviewed. No semantic guesses or historical time claims.
"""
from dataclasses import replace
import re

from agent_memory.domain import MemoryScope
from agent_memory.retrieval.delivery_guard import require_validated_delivery
from agent_memory.retrieval.evidence import SourceSpan

from .v8_reviewed_amendments import Claim, Field, Review, _instant, _whole_source


# One atomic identifier per value. Avoid matching a clause or a question.
_VALUE = r"[A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff-]{0,47}"
_CHANGE = re.compile(
    rf"(?:changed|moved|corrected|updated)(?: from ({_VALUE}))? to ({_VALUE})"
    rf"|(?:[从由]({_VALUE}))?(?:改为|更正为|变更为)({_VALUE})", re.ASCII | re.I,
)
_BASE = re.compile(rf"(?:(?:is|was) |[=:：] *|是|为)?({_VALUE})", re.ASCII | re.I)
_UNSAFE = re.compile(r"未|否|不|别|若|如|可能|计划|假设|除非|取消|拟|将|听说|(?:改|更正|变更)为")


def _parse(text, prefixes):
    if len(text) > 512 or '\n' in text or '\r' in text:
        return None
    text = text.strip().removesuffix(".").removesuffix("。")
    hits = []
    for field, prefix in prefixes:
        match = prefix.match(text)
        if not match:
            continue
        body = text[match.end():].strip()
        change = _CHANGE.fullmatch(body)
        if change:
            old, new, prior, current = change.groups()
            value, previous = new or current, old or prior
        else:
            if re.search("[一-鿿]", field.attribute) and not body.startswith(("是", "为", ":", "：", "=")):
                continue
            base = _BASE.fullmatch(body)
            if not base:
                continue
            value, previous = base[1], None
        if any(_UNSAFE.search(word) or word.lower() in {"not", "none", "unknown", "pending", "cancelled",
                                                        "changed", "moved", "corrected", "updated"}
               for word in (value, previous) if word):
            continue
        hits.append((field, value, bool(change), previous))
    return hits[0] if len(hits) == 1 else None


def _predecessor(parsed, prior, when, ref):
    _, value, changed, old = parsed
    if prior and prior[0] == when and prior[2] != ref:
        raise ValueError("ambiguous event order")
    if changed:
        if not prior or (old is not None and old != prior[1]) or value == prior[1]:
            raise ValueError("missing or conflicting predecessor")
        return prior[2]
    if prior and value != prior[1]:
        raise ValueError("conflicting assertions require review")
    return None


def _record(line, prefixes, chinese_values):
    """Require the exact declared field and value syntax, not a matching prefix."""
    parsed = _parse(line, prefixes)
    if parsed is None:
        return None
    field, value, changed, old = parsed
    if changed and old is None:
        return None
    names = (field.subject, field.attribute)
    values = (old, value) if changed else (value,)
    if all(re.fullmatch(r"\w+", atom, re.ASCII) for atom in names + values):
        if any(v.lower() in {"it", "that", "maybe", "except", "if"} for v in values):
            return None
        body = f"changed from {old} to {value}" if changed else f"is {value}"
        expected = f"{field.subject} {field.attribute} {body}."
    elif (all(re.fullmatch("[一-鿿]+", atom) for atom in names)
          and all(v in chinese_values for v in values)):
        # Unsegmented qualifiers could otherwise be swallowed as part of a value.
        body = f"从{old}改为{value}" if changed else f"是{value}"
        expected = f"{field.subject}的{field.attribute}{body}。"
    else:
        return None
    return parsed if line == expected else None


def _records(items, scope, prefixes, chinese_values):
    """Host declares independent records, ordered within each event by LF."""
    history, reviews = {}, []
    for item in items:
        source = _whole_source(item)
        lines = item.text.split("\n", 16)
        if len(lines) > 16:
            continue
        parsed = [_record(line, prefixes, chinese_values) for line in lines]
        if None in parsed:
            # Commit no partial claims or history for an unknown turn.
            continue
        claims, fragments, dependencies = [], [], []
        when = _instant(item.occurred_at)
        start = 0
        for line, record in zip(lines, parsed, strict=True):
            field, value, _, _ = record
            prior = _predecessor(record, history.get(field), when, source)
            # Same-source versions are all retained for the requested field.
            # For earlier events preserve the original source-level edge.
            if prior and prior != source and prior not in dependencies:
                dependencies.append(prior)
            fragment = replace(source, span=SourceSpan(start, start + len(line)))
            fragments.append(fragment)
            claims.append(Claim(field, fragments=(fragment,)))
            history[field] = (when, value, source)
            start = fragment.span.end + 1
        reviews.append(Review(scope, source, tuple(claims), tuple(dependencies), tuple(fragments)))
    return tuple(reviews)


def infer_changes(bundle, *, scope, vocabulary, dialogue=None, independent_lines=False,
                  chinese_values=()):
    """Return source-pinned annotations, never a determination of truth."""
    require_validated_delivery(bundle)
    if (type(scope) is not MemoryScope or type(vocabulary) is not tuple
            or not 1 <= len(vocabulary) <= 32 or any(type(f) is not Field for f in vocabulary)
            or len(set(vocabulary)) != len(vocabulary)):
        raise ValueError("bounded canonical field vocabulary required")
    items = bundle.relevant_memories
    if not 1 <= len(items) <= 16 or len({m.id for m in items}) != len(items):
        raise ValueError("bounded independent events required")
    prefixes = []
    for field in vocabulary:
        subject, attribute = map(re.escape, (field.subject, field.attribute))
        sep = r"(?:的| *)" if re.search("[一-鿿]", field.attribute) else r"(?:'s)? +"
        boundary = "" if re.search("[一-鿿]", field.attribute) else r"(?= |:|=)"
        prefixes.append((field, re.compile(subject + sep + attribute + boundary)))
    for item in items:
        _instant(item.occurred_at)
    if type(independent_lines) is not bool or (independent_lines and dialogue is not None):
        raise ValueError("independent records cannot use dialogue")
    if (type(chinese_values) is not tuple or len(chinese_values) > 128
            or (chinese_values and not independent_lines)
            or any(type(v) is not str or not re.fullmatch("[一-鿿]{1,48}", v) for v in chinese_values)):
        raise ValueError("bounded Chinese record values required")
    if independent_lines:
        ordered = sorted(items, key=lambda m: (_instant(m.occurred_at), m.id))
        return _records(ordered, scope, prefixes, chinese_values)
    items = sorted(items, key=lambda m: (m.occurred_at, m.id))
    if dialogue is not None:
        from .v8_dialogue_changes import DialogueWindow, implicit, ordinal_change, personal_change
        if type(dialogue) is not DialogueWindow:
            raise ValueError("typed dialogue window required")
        dialogue.validate(scope, items)
    history = {}
    reviews = []
    for index, item in enumerate(items):
        ref = _whole_source(item)
        parsed = _parse(item.text, prefixes)
        paired = None
        if dialogue is not None and dialogue.speakers:
            actor = dialogue.speakers[index]
            if parsed is None:
                owned = {f: v for f, v in history.items() if f.subject == actor}
                parsed = personal_change(item.text, owned, actor)
            if parsed[0].subject != actor:
                raise ValueError("cross-speaker assertion requires review")
        elif parsed is None and dialogue is not None:
            paired = ordinal_change(item.text, history)
            if paired and len(reviews) != 2:
                raise ValueError("ambiguous dialogue sequence")
            parsed = paired or implicit(item.text, history)
            if parsed is None:
                raise ValueError("unresolved dialogue turn")
        if parsed is None:
            continue
        field, value, _, _ = parsed
        prior = _predecessor(parsed, history.get(field), item.occurred_at, ref)
        dependencies = ()
        if prior:
            dependencies = tuple(r.source for r in reviews) if paired else (prior,)
        reviews.append(Review(scope, ref, (Claim(field),), dependencies))
        history[field] = (item.occurred_at, value, ref)
    return tuple(reviews)
