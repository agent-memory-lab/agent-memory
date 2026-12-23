"""Experimental 01I receiver-side receipt store, not a remote delivery protocol.

The authenticated host binds a single authority, scope and recipient and supplies
a LIVE read of the already accepted sender handoff. No result or ticket is stored
at the receiver. A receipt is not an authorization or permission to act.
"""
from asyncio import to_thread
from contextlib import closing, contextmanager
from copy import deepcopy
from pathlib import Path
import re
from secrets import token_hex
import sqlite3

from .census_handoff import CensusRoute, CensusSummary
from .evidence_research_contracts import bounded_text, digest


class SQLiteCensusReceiptInbox:
    """Independent SQLite receipt store; caller must provision its trusted path.

    The authority must be a live authenticated lookup, never a cached summary.
    Sender and receiver transactions are deliberately separate. Lost ACKs may
    leave a receipt committed, but retries cannot create a second receipt.
    The host pins a separate checkpoint file outside the receiver restore set.
    Both files require local durable rollback journals on the same SQLite VFS.
    Restoring either file alone to an earlier commit blocks all use. Restoring
    both together defeats this check; no remote effects or distributed snapshot
    are covered. Never provision as a repair or while restoring.
    """

    def __init__(self, path, *, checkpoint_path, authority_id, scope, recipient,
                 generation, live_read):
        bounded_text(authority_id, "authority_id", 128)
        bounded_text(recipient, "recipient", 128)
        bounded_text(generation, "receiver_generation", 128)
        if not callable(live_read):
            raise ValueError("live_authority_required")
        self._path = Path(path).resolve()
        self._checkpoint = Path(checkpoint_path).resolve()
        if self._checkpoint == self._path:
            raise ValueError("independent_checkpoint_required")
        self._authority_id = authority_id
        self._scope = scope
        self._recipient = recipient
        self._live_read = live_read
        # Earlier stores have no per-request witness. Never rebuild it from a restore.
        self._store_binding = digest(("census-receiver-store/3", authority_id,
                                      scope.partition_key(), recipient, generation))

    def provision_new(self):
        """Explicit first-use provisioning; never call this to repair a store.

        Exclusive file creation prevents accidental reinitialization. A crash
        during provisioning leaves a store which is rejected, not silently rebuilt.
        """
        with self._path.open("xb"), self._checkpoint.open("xb"):
            pass
        with self._connect_existing("rw") as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._require_journals(db)
                nonce = token_hex(32)
                for schema in ("main", "witness"):
                    db.execute(f"CREATE TABLE {schema}.census_receiver_store ("
                               "singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
                               "binding TEXT NOT NULL, sequence INTEGER NOT NULL, "
                               "nonce TEXT NOT NULL)")
                    db.execute(f"INSERT INTO {schema}.census_receiver_store VALUES(1,?,0,?)",
                               (self._store_binding, nonce))
                db.execute("CREATE TABLE main.census_receiver_receipts ("
                           "request_key TEXT PRIMARY KEY, binding TEXT NOT NULL)")
                db.execute("CREATE TABLE witness.census_receiver_pins ("
                           "request_key TEXT PRIMARY KEY, binding TEXT NOT NULL)")
                db.commit()
            except BaseException:
                db.rollback()
                raise

    @contextmanager
    def _connect_existing(self, mode):
        # Neither the main database nor ATTACH may create a missing store.
        try:
            if self._path.samefile(self._checkpoint):
                raise PermissionError("census_receipt_unavailable")
            uri = self._path.as_uri() + "?mode=" + mode
            with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as db:
                db.execute("ATTACH DATABASE ? AS witness",
                           (self._checkpoint.as_uri() + "?mode=" + mode,))
                if mode == "rw":
                    db.execute("PRAGMA main.synchronous=FULL")
                    db.execute("PRAGMA witness.synchronous=FULL")
                yield db
        except (sqlite3.Error, OSError) as exc:
            raise PermissionError("census_receipt_unavailable") from exc

    @staticmethod
    def _require_journals(db):
        # WAL lacks SQLite's multi-file atomic commit. Never change a host's mode.
        for schema in ("main", "witness"):
            if db.execute(f"PRAGMA {schema}.journal_mode").fetchone() != ("delete",):
                raise PermissionError("census_receipt_unavailable")

    def _verify_store(self, db):
        self._require_journals(db)
        rows = [db.execute(f"SELECT binding, sequence, nonce FROM {schema}.census_receiver_store "
                           "WHERE singleton=1").fetchone() for schema in ("main", "witness")]
        row = rows[0]
        if (not row or row != rows[1] or row[0] != self._store_binding
                or type(row[1]) is not int or not 0 <= row[1] < 2**63 - 1
                or type(row[2]) is not str or not re.fullmatch(r"[0-9a-f]{64}", row[2])):
            raise PermissionError("census_receipt_unavailable")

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

    @staticmethod
    def _checked_receipt(db, key):
        # A table-only restore can leave both store headers current. Check
        # the independent request pin even for a purported first acceptance.
        row = db.execute("SELECT binding FROM main.census_receiver_receipts "
                         "WHERE request_key=?", (key,)).fetchone()
        pin = db.execute("SELECT binding FROM witness.census_receiver_pins "
                         "WHERE request_key=?", (key,)).fetchone()
        if row != pin:
            raise PermissionError("census_receipt_unavailable")
        return row

    def _record(self, key, proof):
        # A fresh connection per operation also supports independent processes.
        with self._connect_existing("rw") as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._verify_store(db)
                row = self._checked_receipt(db, key)
                if row is not None and row[0] != proof:
                    raise PermissionError("census_receipt_unavailable")
                status = "already_accepted"
                if row is None:
                    db.execute("INSERT INTO main.census_receiver_receipts VALUES(?,?)", (key, proof))
                    db.execute("INSERT INTO witness.census_receiver_pins VALUES(?,?)", (key, proof))
                    nonce = token_hex(32)
                    for schema in ("main", "witness"):
                        updated = db.execute(f"UPDATE {schema}.census_receiver_store "
                                             "SET sequence=sequence+1, nonce=? WHERE singleton=1",
                                             (nonce,))
                        if updated.rowcount != 1:
                            raise PermissionError("census_receipt_unavailable")
                    self._verify_store(db)
                    if self._checked_receipt(db, key) != (proof,):
                        raise PermissionError("census_receipt_unavailable")
                    status = "accepted"
                db.commit()
                return status
            except BaseException:
                db.rollback()
                raise

    def _binding(self, key):
        # A read must not create or recreate a missing receiver database.
        with self._connect_existing("ro") as db:
            db.execute("BEGIN")
            self._verify_store(db)
            row = self._checked_receipt(db, key)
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
        # The host callback can overlap a receiver restore. Reopen and check
        # the persisted binding before returning the acknowledgement.
        if current != value or await to_thread(self._binding, key) != value.proof_sha256:
            raise PermissionError("census_receipt_unavailable")
        return status

    async def read(self, ticket, contract, route):
        contract = deepcopy(contract)
        key = self._key(contract, route)
        proof = await to_thread(self._binding, key)
        value = await self._current(ticket, contract, route)
        if proof != value.proof_sha256 or await to_thread(self._binding, key) != proof:
            raise PermissionError("census_receipt_unavailable")
        return value
