"""Budgeted joint selection over opaque, host-authorized evidence units.

The host binds each key to a whole source unit and supplies its additive cost,
coverage hints and incompatibilities. No text, labels or provider calls enter
this search. A structural cover cannot establish a fact or certify absence.
"""

from dataclasses import dataclass

from .evidence_research_contracts import bounded_text, bounded_tuple

_MAX_CANDIDATES = 256
_MAX_REQUIREMENTS = 16


def _integer(value, name, minimum=0, maximum=(1 << 63) - 1):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"invalid_joint_{name}")


def _ids(values, maximum, name):
    bounded_tuple(values, str, maximum, name)
    for key in values:
        bounded_text(key, name, 128)
    if len(values) != len(set(values)):
        raise ValueError(f"duplicate_joint_{name}")


@dataclass(frozen=True, slots=True)
class JointCandidate:
    """Lower rank wins ties. Order controls delivery, independently of rank."""

    key: str
    order: int
    cost: int
    covers: tuple[str, ...]
    excludes: tuple[str, ...] = ()
    rank: int = 0

    def __post_init__(self):
        bounded_text(self.key, "joint_key", 128)
        _integer(self.order, "order")
        _integer(self.cost, "cost", 1)
        _integer(self.rank, "rank")
        _ids(self.covers, _MAX_REQUIREMENTS, "covers")
        _ids(self.excludes, _MAX_CANDIDATES - 1, "excludes")
        if self.key in self.excludes:
            raise ValueError("self_excluding_joint_candidate")


@dataclass(frozen=True, slots=True)
class JointSelection:
    keys: tuple[str, ...]
    covered: tuple[str, ...]
    missing: tuple[str, ...]
    cost: int
    exact: bool

    @property
    def complete(self) -> bool:
        return not self.missing


def _masks(rows, requirements):
    positions = {row.key: i for i, row in enumerate(rows)}
    if len(positions) != len(rows):
        raise ValueError("duplicate_joint_candidate")
    bits = {key: 1 << i for i, key in enumerate(requirements)}
    coverage, conflicts = [], [0] * len(rows)
    for i, row in enumerate(rows):
        if any(key not in bits for key in row.covers):
            raise ValueError("unknown_joint_requirement")
        coverage.append(sum(bits[key] for key in row.covers))
        for other in row.excludes:
            if other not in positions:
                raise ValueError("unknown_joint_exclusion")
            # An edge in either direction blocks the later decision.
            j = positions[other]
            conflicts[min(i, j)] |= 1 << max(i, j)
    return coverage, conflicts


def _objective(entry):
    (covered, _, _), plan = entry
    return -covered.bit_count(), plan


def select_joint(
    candidates: tuple[JointCandidate, ...],
    requirements: tuple[str, ...],
    *,
    budget: int,
    item_limit: int = _MAX_CANDIDATES,
    state_limit: int = 1024,
) -> JointSelection:
    """Maximize covered IDs, then minimize cost, item count and ranked key order.

    Retain the best prefix per (coverage, future conflicts, slots used).
    Each step expands at most twice state_limit states. If a beam cut occurs,
    exact=False, so a remaining gap does not establish infeasibility. Even an
    exact result concerns only this pool, the declared costs and constraints.
    """
    bounded_tuple(candidates, JointCandidate, _MAX_CANDIDATES, "joint_candidates")
    _ids(requirements, _MAX_REQUIREMENTS, "requirements")
    _integer(budget, "budget")
    _integer(item_limit, "item_limit", 0, _MAX_CANDIDATES)
    _integer(state_limit, "state_limit", 1, 4096)
    rows = sorted(candidates, key=lambda row: (row.rank, row.order, row.key))
    coverage, conflicts = _masks(rows, requirements)
    # A positive-cost item that adds no new coverage can only hurt. Thus at
    # most len(requirements) items can be needed, even with exclusions.
    track_slots = item_limit < len(requirements)
    states = {(0, 0, 0): (0, 0, ())}
    exact = True
    for i, row in enumerate(rows):
        updated = {}
        bit = 1 << i
        for (mask, blocked, slots), plan in states.items():
            # Forget past conflicts on the skip branch. Distinct prefixes can
            # become equivalent here, so compare them before overwriting.
            skip = (mask, blocked & ~bit, slots)
            if skip not in updated or plan < updated[skip]:
                updated[skip] = plan
            cost, count, path = plan
            if (blocked & bit or not coverage[i] & ~mask
                    or cost + row.cost > budget or count == item_limit):
                continue
            take = (mask | coverage[i], blocked | conflicts[i], count + 1 if track_slots else 0)
            added = (cost + row.cost, count + 1, path + (i,))
            if take not in updated or added < updated[take]:
                updated[take] = added
        if len(updated) > state_limit:
            exact = False
            updated = dict(sorted(updated.items(), key=_objective)[:state_limit])
        states = updated
    (mask, _, _), (cost, _, path) = min(states.items(), key=_objective)
    selected = sorted((rows[i] for i in path), key=lambda row: (row.order, row.key))
    return JointSelection(
        tuple(row.key for row in selected),
        tuple(key for i, key in enumerate(requirements) if mask & (1 << i)),
        tuple(key for i, key in enumerate(requirements) if not mask & (1 << i)),
        cost,
        exact,
    )
