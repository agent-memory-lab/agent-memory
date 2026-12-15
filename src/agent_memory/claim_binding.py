"""Bind ordinary generated values to exact source text, without model calls.

Literal presence is a minimum check, not entailment. A host can restrict an
extractor to whole-event templates for known keys. More general interpretation
of polarity, units or time belongs in a reviewed admission policy.
"""

import json
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from math import isfinite


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("ambiguous JSON field")
    return fields


def _reject_constant(value):
    raise ValueError("non-finite JSON number")


def _finite_float(text):
    number = float(text)
    if not isfinite(number):
        raise ValueError("non-finite JSON number")
    # JSON persistence uses the shortest round-tripping decimal. Require
    # the same decimal value on either side of that conversion. Ordinary
    # values like 0.1 and 1e-1 survive, unlike underflow or rounded digits.
    try:
        original = Decimal(text)
    except InvalidOperation:
        raise ValueError("invalid JSON decimal") from None
    if not original.is_finite() or original != Decimal(str(number)):
        raise ValueError("lossy JSON decimal")
    return number


def parse_object(text):
    return json.loads(
        text, object_pairs_hook=_unique_fields, parse_constant=_reject_constant,
        parse_float=_finite_float,
    )


def matches_field(text, key, value):
    try:
        fields = parse_object(text)
        if not isinstance(fields, dict) or key not in fields:
            return False
        return json.dumps(fields[key], sort_keys=True, allow_nan=False) == json.dumps(
            value, sort_keys=True, allow_nan=False,
        )
    except (TypeError, ValueError, RecursionError, OverflowError):
        return False


def source_templates(templates, require_quote):
    if templates is None:
        return None
    if not require_quote or not isinstance(templates, Mapping) or not templates:
        raise ValueError("claim_value_templates requires source quotes and a nonempty mapping")
    result = dict(templates)
    for key, template in result.items():
        if (type(key) is not str or not key.strip() or key.startswith("atom:")
                or type(template) is not str or template.count("{value}") != 1):
            raise ValueError("expected a canonical claim key and one {value} field")
    return result


def _word(char):
    # Han values in running text typically have no whitespace boundaries.
    return char == "_" or (char.isalnum() and not "\u3400" <= char <= "\u9fff")


def _literal_in_quote(content, quote, literal):
    # Check boundaries against the original event, including characters that
    # the generator might have trimmed off either end of its quotation.
    offset = content.find(quote)
    pos = quote.find(literal)
    while pos >= 0:
        start = offset + pos
        end = start + len(literal)
        left, right = content[max(0, start - 2):start], content[end:end + 2]
        if not (
            _word(literal[0]) and _word(left[-1:])
            or _word(literal[-1]) and _word(right[:1])
            or literal[0].isdigit() and (
                left.endswith(("-", "+", "−", ".")) or left.endswith(",") and left[:1].isdigit()
            )
            or literal[-1].isdigit() and right.startswith((".", ",")) and right[1:].isdigit()
        ):
            return True
        pos = quote.find(literal, pos + 1)
    return False


def supports_value(content, draft, templates):
    """Called after quote, modality, scope and alias ambiguity checks."""
    value, quote = draft.value, draft.text
    if type(value) not in (str, bool, int, float):
        return False
    if type(value) is str and (not value or value.strip() != value):
        return False
    if type(value) is float and not isfinite(value):
        return False
    if templates is not None:
        template = templates.get(draft.key)
        return (template is not None and type(value) is str
                and content == quote == template.replace("{value}", value))
    stripped = content.strip()
    if stripped.startswith("{"):
        return quote == content and matches_field(quote, draft.key, value)
    if stripped.startswith("[") and stripped.endswith("]"):
        # Multiple records have no unique top-level field binding.
        return False
    if type(value) is bool:
        return False
    try:
        return _literal_in_quote(content, quote, str(value))
    except ValueError:  # An integer outside Python's decimal conversion limit.
        return False
