"""SQLite storage for one authorized local recipient per census decision."""

from dataclasses import asdict

from .census_handoff import CensusHandoff, CensusRoute, CensusSummary, summary_for, transition
from .evidence_research_contracts import digest
from .sqlite_census_delivery import SQLiteCensusDelivery

__all__ = ["CensusRoute", "CensusSummary", "SQLiteCensusHandoff"]


class SQLiteCensusHandoff(CensusHandoff):
    def __init__(self, ledger):
        if type(ledger) is not SQLiteCensusDelivery:
            raise ValueError("census_delivery_required")
        self._ledger = ledger

    async def _execute(self, *args):
        return await self._ledger._transaction(self._transition, *args)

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
        db.execute(
            "CREATE TABLE IF NOT EXISTS research_delivery_inbox ("
            "request_key TEXT PRIMARY KEY, binding TEXT NOT NULL, accepted_ns INTEGER)"
        )
        row = db.execute(
            "SELECT binding,accepted_ns FROM research_delivery_inbox WHERE request_key=?",
            (request,),
        ).fetchone()
        summary = summary_for(
            request, ticket, key, grant[0], req=req, window=policy.window, count=count,
        )
        result = transition(
            operation, summary, stored=row["binding"] if row else None,
            accepted=bool(row and row["accepted_ns"] is not None),
        )
        binding = summary.proof_sha256
        if result == "staged":
            db.execute("INSERT INTO research_delivery_inbox VALUES(?,?,NULL)", (request, binding))
        elif result == "accepted":
            updated = db.execute(
                "UPDATE research_delivery_inbox SET accepted_ns=? "
                "WHERE request_key=? AND binding=? AND accepted_ns IS NULL",
                (now, request, binding),
            )
            if updated.rowcount != 1:
                raise RuntimeError("census_inbox_not_written")
        return result
