"""Opt-in prioritization of intact events after candidate governance.

A focus contains request-side search phrases, never event IDs or benchmark
labels. Text matches allocate space; they do not prove truth or absence.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from unicodedata import normalize

from ..domain import MemoryBundle, MemoryKind
from .analyzer import query_content_anchors
from .evidence import SourceEvidence
from .joint_selection import JointCandidate, select_joint


# Positive retention hints only. They never decide the truth of a statement.
_QUALIFIER = re.compile(
    r"\b(?:not|no|never|except|unless|correction|instead|formerly|previously|until|since|"
    r"before|after|moved|replaced|changed|cancelled|only)\b|更正|改为|取消|不再|除非|例外|此前|截至",
    re.IGNORECASE,
)


def has_qualifier(text: str) -> bool:
    """A retention hint only. Never establishes truth or complete coverage."""
    return bool(_QUALIFIER.search(text))


_CONTEXT = re.compile(
    r"\b(?:effective|starting|expire[sd]?|during|excluding|excluded|but|however|"
    r"exception|updated?|revised|rescheduled|now|otherwise|valid|corrected|"
    r"closed permanently|suspended|reopened|(?:next|following|previous) (?:day|week|month)|"
    r"cancel(?:ed|s)?|required|denied|prohibited|invalid)\b|[’']t\b|"
    r"除外|仅限|不含|不得|禁止|生效|有效期|过期|失效|次日|翌日|暂停|停用|但|调整|变更|修订|撤销|延期|未获|不允许|自.+起", re.I,
)


def requires_context(text: str) -> bool:
    """Preserve qualified extracts at both packing and answer delivery."""
    return has_qualifier(text) or bool(_CONTEXT.search(text))


def _phrase(text):
    term = normalize("NFC", text.strip().casefold())
    # Avoid matching e.g. "car" in "carpet". Do not require spaces around Han.
    left = r"(?<![a-z0-9])" if term[0].isascii() and term[0].isalnum() else ""
    right = r"(?![a-z0-9])" if term[-1].isascii() and term[-1].isalnum() else ""
    return left + re.escape(term) + right


@dataclass(frozen=True, slots=True)
class JointFocus:
    """All groups are wanted; any phrase within one group is an alternative."""

    groups: tuple[tuple[str, ...], ...]
    compact: bool = False
    automatic: bool = False
    _patterns: tuple[re.Pattern, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        if type(self.compact) is not bool or type(self.automatic) is not bool:
            raise TypeError("focus switches must be boolean")
        if self.automatic and not self.compact:
            raise ValueError("automatic focus requires compact mode")
        if type(self.groups) is not tuple or not 1 <= len(self.groups) <= 16:
            raise ValueError("joint focus requires 1 to 16 groups")
        patterns = []
        for group in self.groups:
            if type(group) is not tuple or not 1 <= len(group) <= 8 or any(
                type(v) is not str or not v.strip() or len(v) > 128 for v in group
            ):
                raise ValueError("each focus group requires 1 to 8 bounded phrases")
            patterns.append("|".join(sorted(set(map(_phrase, group)))))
        if len(set(patterns)) != len(patterns):
            raise ValueError("duplicate focus group")
        object.__setattr__(self, "_patterns", tuple(map(re.compile, patterns)))

    @classmethod
    def from_query(cls, text):
        """Conservative lexical hints. Unsupported queries retain regular packing."""
        terms = query_content_anchors(text)
        if not 1 <= len(terms) <= 12 or any(len(t) > 128 for t in terms):
            return None
        return cls(tuple((t,) for t in terms), compact=True, automatic=True)

    def _matches(self, item):
        if item.kind is not MemoryKind.EVENT or item.metadata.get("excerpt"):
            return ()
        if "source_chars" in item.metadata or "source_span" in item.metadata:
            source = SourceEvidence.from_item(item)
            if source is None or source.source_chars != len(item.text):
                return ()
        text = normalize("NFC", item.text.casefold())
        return tuple(str(i) for i, pat in enumerate(self._patterns) if pat.search(text))

    def missing_from(self, bundle: MemoryBundle) -> tuple[int, ...]:
        """Recompute lexical gaps from surviving events, including after erasure."""
        covered = {k for item in bundle.relevant_memories for k in self._matches(item)}
        return tuple(i for i in range(len(self.groups)) if str(i) not in covered)

    def prioritize(self, ranked, *, tokens, characters, slots, estimate):
        """Reserve a feasible subset, keeping the original ranking for spare room."""
        if not tokens or not characters or not slots:
            return ranked
        original = ranked
        if self.automatic:
            # A lexical match is a poor sufficiency test for semantic recall.
            # Keep the ordinary prefix for low pressure or mixed evidence.
            prefix = ranked[:slots]
            if (len(prefix) < 2 or any(c.item.kind is not MemoryKind.EVENT
                                      or c.item.metadata.get("excerpt") for c in prefix)):
                return original
            total = sum(estimate(c.item.text) for c in prefix)
            if (total <= tokens // 2 or total > tokens
                    or sum(len(c.item.text) for c in prefix) > characters):
                return original
            ranked = prefix
        candidates = []
        mandatory = set()
        if self.compact:
            # Keep the first hit of each method even for zero lexical overlap.
            # Whole-event retention keeps in-turn negation and qualifiers intact.
            for i, row in enumerate(ranked):
                if i == 0 or (self.automatic and estimate(row.item.text) <= tokens // (2 * slots)) or any(
                    rank == 1 for _, rank in row.method_ranks
                ):
                    mandatory.add(i)
                if self._matches(row.item) and has_qualifier(row.item.text):
                    mandatory.add(i)
            if len(mandatory) > slots or len(mandatory) + len(self.groups) > 16:
                return original
        required = tuple(map(str, range(len(self.groups))))
        pins = {i: f"pin-{i}" for i in sorted(mandatory)}
        for rank, candidate in enumerate(ranked):
            item = candidate.item
            covers = self._matches(item)
            if rank in pins:
                if item.kind is not MemoryKind.EVENT or item.metadata.get("excerpt"):
                    return original
                covers += (pins[rank],)
            if (candidate.source_event_ids != (item.id,) or len(item.text) > characters
                    or not covers):
                continue
            # Charge each item for its tighter resource. Conservative when
            # mixing scripts. The normal packer still enforces both hard caps.
            cost = max(estimate(item.text), (len(item.text) * tokens + characters - 1) // characters)
            if cost <= tokens:
                candidates.append(JointCandidate(str(rank), rank, cost, covers, rank=rank))
        if self.automatic:
            observed = {key for c in candidates for key in c.covers}
            required = tuple(key for key in required if key in observed)
            if not required:
                return original
        solution = select_joint(
            tuple(candidates), required + tuple(pins.values()),
            budget=tokens, item_limit=slots,
        )
        chosen = {int(key) for key in solution.keys}
        if self.compact:
            if not solution.complete or not solution.exact:
                return original
            if self.automatic and len(chosen) == len(ranked):
                return original
            return [ranked[i] for i in sorted(chosen)]
        return ([ranked[i] for i in sorted(chosen)]
                + [c for i, c in enumerate(ranked) if i not in chosen])
