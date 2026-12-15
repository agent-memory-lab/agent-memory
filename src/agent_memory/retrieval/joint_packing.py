"""Opt-in prioritization of intact events after candidate governance.

A focus contains request-side search phrases, never event IDs or benchmark
labels. Text matches allocate space; they do not prove truth or absence.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from unicodedata import normalize

from ..domain import MemoryBundle, MemoryKind
from .evidence import SourceEvidence
from .joint_selection import JointCandidate, select_joint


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
    _patterns: tuple[re.Pattern, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self):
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
        candidates = []
        for rank, candidate in enumerate(ranked):
            item = candidate.item
            if (candidate.source_event_ids != (item.id,) or len(item.text) > characters
                    or not (covers := self._matches(item))):
                continue
            # Charge each item for its tighter resource. Conservative when
            # mixing scripts. The normal packer still enforces both hard caps.
            cost = max(estimate(item.text), (len(item.text) * tokens + characters - 1) // characters)
            if cost <= tokens:
                candidates.append(JointCandidate(str(rank), rank, cost, covers, rank=rank))
        solution = select_joint(
            tuple(candidates), tuple(map(str, range(len(self.groups)))),
            budget=tokens, item_limit=slots,
        )
        chosen = {int(key) for key in solution.keys}
        return ([ranked[i] for i in sorted(chosen)]
                + [c for i, c in enumerate(ranked) if i not in chosen])
