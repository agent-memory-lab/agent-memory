"""Experimental 01I receiver-side receipt store, not a remote delivery protocol.

The authenticated host binds a single authority, scope and recipient and supplies
a LIVE read of the already accepted sender handoff. No result or ticket is stored
at the receiver. A receipt is not an authorization or permission to act.
"""
from asyncio import to_thread
from contextlib import closing
from copy import deepcopy
from pathlib import Path
import re
import sqlite3

from .census_handoff import CensusRoute, CensusSummary
from .evidence_research_contracts import bounded_text, digest


class SQLiteCensusReceiptInbox:
    """Independent SQLite receipt store; caller must provision its trusted path.

    The authority must be a live authenticated lookup, never a cached summary.
    Sender and receiver transactions are deliberately separate. Lost ACKs may
    leave a receipt committed, but retries cannot create a second receipt.
    No remote side effect, receiver restore, or distributed snapshot is promised.
    """

    def __init__(self, path, *, authority_id, scope, recipient, live_read):
        bounded_text(authority_id, "authority_id", 128)
        bounded_text(recipient, "recipient", 128)
        if not callable(live_read):
            raise ValueError("live_authority_required")
        self._path = Path(path)
        self._authority_id = authority_id
        self._scope = scope
        self._recipient = recipient
        self._live_read = live_read

    def _key(self, contract, route):
        if (type(route) is not CensusRoute or route.recipient != self._recipient
                or contract.query.scope != self._scope):
            raise PermissionError("census_receipt_unavailable")
        request_id = contract.query.request_id
        bounded_text(request_id, "request_id", 128)
        # Exclude sender store generation, route, ticket, and proof. Replaying a
        # business request after restoring its sender must not mint another key.
        return digest(("census-receiver-request/1", self._authority_id,
                       self._scope.partition_key(), request_id))

    async def _current(self, ticket, contract, route):
        value = await self._live_read(ticket, deepcopy(contract), route)
        if (type(value) is not CensusSummary or value.domain != route.domain
                or not re.fullmatch(r"[0-9a-f]{64}", value.proof_sha256)):
            raise PermissionError("census_receipt_unavailable")
        return value

    def _record(self, key, proof):
        # A fresh connection per operation also supports independent processes.
        with closing(sqlite3.connect(self._path, isolation_level=None)) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS census_receiver_receipts ("
                    "request_key TEXT PRIMARY KEY, binding TEXT NOT NULL)"
                )
                row = db.execute(
                    "SELECT binding FROM census_receiver_receipts WHERE request_key=?",
                    (key,),
                ).fetchone()
                if row is not None and row[0] != proof:
                    raise PermissionError("census_receipt_unavailable")
                status = "already_accepted"
                if row is None:
                    db.execute("INSERT INTO census_receiver_receipts VALUES(?,?)",
                               (key, proof))
                    status = "accepted"
                db.commit()
                return status
            except BaseException:
                db.rollback()
                raise

    def _binding(self, key):
        # A read must not create or recreate a missing receiver database.
        if not self._path.is_file():
            raise PermissionError("census_receipt_unavailable")
        with closing(sqlite3.connect(self._path.resolve().as_uri() + "?mode=ro",
                                     uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                              "AND name='census_receiver_receipts'").fetchone():
                raise PermissionError("census_receipt_unavailable")
            row = db.execute("SELECT binding FROM census_receiver_receipts "
                             "WHERE request_key=?", (key,)).fetchone()
        if row is None:
            raise PermissionError("census_receipt_unavailable")
        return row[0]

    async def accept(self, ticket, contract, route):
        contract = deepcopy(contract)
        key = self._key(contract, route)
        value = await self._current(ticket, contract, route)
        status = await to_thread(self._record, key, value.proof_sha256)
        # Recheck after the separate receiver commit, including retry ACKs.
        # If revoked, the opaque receipt remains but no valid ACK is returned.
        current = await self._current(ticket, contract, route)
        if current != value:
            raise PermissionError("census_receipt_unavailable")
        return status

    async def read(self, ticket, contract, route):
        contract = deepcopy(contract)
        key = self._key(contract, route)
        proof = await to_thread(self._binding, key)
        value = await self._current(ticket, contract, route)
        if proof != value.proof_sha256:
            raise PermissionError("census_receipt_unavailable")
        return value
