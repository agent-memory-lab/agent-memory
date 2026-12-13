"""Explicit, same-store role handoff for registered closed-census conclusions.

The trusted host supplies the authenticated route and keeps the request and
ticket private. Only the summary may cross the role boundary. Acceptance is a
durable local inbox transition, never permission to send to a remote service.
"""

from copy import deepcopy
from dataclasses import asdict, dataclass

from .evidence_research_contracts import bounded_text, digest
from .sqlite_census_delivery import SQLiteCensusDelivery, _set_access, _valid_ticket
from .sqlite_census_revisions import SQLiteCensusWindow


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
    window: SQLiteCensusWindow | None
    proof_sha256: str


def _route_key(scope, route):
    if type(route) is not CensusRoute:
        raise ValueError("invalid_census_route")
    return digest(("census-route/1", scope.partition_key(), asdict(route)))


class SQLiteCensusHandoff:
    """One destination per request. Neither a ticket nor a receipt grants access."""

    def __init__(self, ledger):
        if type(ledger) is not SQLiteCensusDelivery:
            raise ValueError("census_delivery_required")
        self._ledger = ledger

    async def set_route(self, route, *, allowed):
        """Host-only grant for this direction and aggregate, never raw evidence."""
        key = _route_key(self._ledger.scope, route)
        policy = self._ledger.backend.policies.get(route.domain)
        if type(allowed) is not bool or (allowed and (policy is None or not policy.restricted)):
            raise ValueError("invalid_census_route_grant")
        spec = digest(asdict(policy)) if policy is not None else ""
        # Share the grant table so recovery rotates both ends of the route.
        await self._ledger._transaction(_set_access, key, spec, allowed)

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
        if not _valid_ticket(ticket):
            raise ValueError("invalid_ticket")
        contract = deepcopy(contract)
        request, access = self._ledger._context(contract, route.sender, route.purpose)
        if contract.requirements[0].coverage_domain != route.domain:
            raise PermissionError("census_handoff_unavailable")
        return await self._ledger._transaction(
            self._transition, operation, ticket, contract, request, access, key,
        )

    def _transition(self, db, operation, ticket, contract, request, access, key):
        req = contract.requirements[0]
        policy = self._ledger.backend.policies[req.coverage_domain]
        # The same validation as commit, without implicitly registering a prepared ticket.
        status, count, now = self._ledger._validate(db, ticket, contract, request, access)
        if status != "already_registered":
            raise PermissionError("census_handoff_unavailable")
        grant = db.execute(
            "SELECT generation FROM research_delivery_access WHERE access_key=? "
            "AND policy_hash=? AND allowed=1", (key, digest(asdict(policy))),
        ).fetchone()
        if grant is None or self._ledger.backend.policies.get(req.coverage_domain) != policy:
            raise PermissionError("census_handoff_unavailable")
        binding = digest(("census-handoff/1", request, asdict(ticket), key, grant[0]))
        db.execute(
            "CREATE TABLE IF NOT EXISTS research_delivery_inbox ("
            "request_key TEXT PRIMARY KEY, binding TEXT NOT NULL, accepted_ns INTEGER)"
        )
        row = db.execute(
            "SELECT binding,accepted_ns FROM research_delivery_inbox WHERE request_key=?",
            (request,),
        ).fetchone()
        if row is None:
            if operation != "stage":
                raise PermissionError("census_handoff_unavailable")
            db.execute("INSERT INTO research_delivery_inbox VALUES(?,?,NULL)", (request, binding))
            return "staged"
        if row[0] != binding:
            raise PermissionError("census_handoff_unavailable")
        if operation == "stage":
            return "already_staged"
        if operation == "accept":
            if row[1] is not None:
                return "already_accepted"
            updated = db.execute(
                "UPDATE research_delivery_inbox SET accepted_ns=? "
                "WHERE request_key=? AND binding=? AND accepted_ns IS NULL",
                (now, request, binding),
            )
            if updated.rowcount != 1:
                raise RuntimeError("census_inbox_not_written")
            return "accepted"
        if operation != "read" or row[1] is None:
            raise PermissionError("census_handoff_unavailable")
        return CensusSummary(req.coverage_domain, req.kind, count, policy.window, binding)
