"""Explicit, same-store role handoff for registered closed-census conclusions.

The trusted host supplies the authenticated route and keeps the request and
ticket private. Only the summary may cross the role boundary. Acceptance is a
durable local inbox transition, never permission to send to a remote service.
"""

from copy import deepcopy
from dataclasses import asdict, dataclass

from .census import CensusWindow, valid_ticket
from .evidence_research_contracts import bounded_text, digest


@dataclass(frozen=True, slots=True)
class CensusRoute:
    sender: str
    recipient: str
    role: str
    purpose: str
    domain: str

    def __post_init__(self):
        for field, value in asdict(self).items():
            bounded_text(value, field, 128)
        if self.sender == self.recipient:
            raise ValueError("distinct_recipient_required")


@dataclass(frozen=True, slots=True)
class CensusSummary:
    domain: str
    kind: str
    count: int
    window: CensusWindow | None
    proof_sha256: str


def _route_key(scope, route):
    if type(route) is not CensusRoute:
        raise ValueError("invalid_census_route")
    return digest(("census-route/1", scope.partition_key(), asdict(route)))


def summary_for(request, ticket, key, generation, *, req, window, count):
    binding = digest(("census-handoff/1", request, asdict(ticket), key, generation))
    return CensusSummary(req.coverage_domain, req.kind, count, window, binding)


def transition(operation, summary, *, stored, accepted):
    """Decide the only permitted local transition under the adapter's write lock."""
    if stored is None and operation == "stage":
        return "staged"
    if stored != summary.proof_sha256:
        raise PermissionError("census_handoff_unavailable")
    if operation == "stage":
        return "already_staged"
    if operation == "accept":
        return "already_accepted" if accepted else "accepted"
    if operation != "read" or not accepted:
        raise PermissionError("census_handoff_unavailable")
    return summary


class CensusHandoff:
    """Adapters supply a ledger and execute the transition in its native transaction."""

    async def set_route(self, route, *, allowed):
        key = _route_key(self._ledger.scope, route)
        await self._ledger._grant(key, route.domain, allowed)

    async def stage(self, ticket, contract, route):
        """Bind a registered decision to a single recipient and grant generation."""
        return await self._run("stage", ticket, contract, route)

    async def accept(self, ticket, contract, route):
        """Reauthorize and mark the recipient's local inbox atomically, including retries."""
        return await self._run("accept", ticket, contract, route)

    async def read(self, ticket, contract, route) -> CensusSummary:
        """Recompute on each read. No private query, source text or IDs are returned."""
        return await self._run("read", ticket, contract, route)

    async def _run(self, operation, ticket, contract, route):
        key = _route_key(self._ledger.scope, route)
        if not valid_ticket(ticket):
            raise ValueError("invalid_ticket")
        contract = deepcopy(contract)
        request, access = self._ledger._context(contract, route.sender, route.purpose)
        if contract.requirements[0].coverage_domain != route.domain:
            raise PermissionError("census_handoff_unavailable")
        return await self._execute(operation, ticket, contract, request, access, key)
