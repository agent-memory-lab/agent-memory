"""Experimental 01I receiver-side receipt store, not a remote delivery protocol.

The authenticated host binds a single authority, scope and recipient and supplies
a LIVE read of the already accepted sender handoff. No result or ticket is stored
at the receiver. A receipt is not an authorization or permission to act.
"""
from asyncio import to_thread
from contextlib import ExitStack, closing, contextmanager
from itertools import combinations
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import re
from secrets import token_hex
import sqlite3
from threading import Lock
from typing import Protocol

from .census_handoff import CensusRoute, CensusSummary
from .evidence_research_contracts import bounded_text, digest


_SCHEMAS = ("main", "witness", "anchor")


class SQLiteCensusReceiptInbox:
    """Independent SQLite receipt store; caller must provision its trusted path.

    The authority must be a live authenticated lookup, never a cached summary.
    Sender and receiver transactions are deliberately separate. Lost ACKs may
    leave a receipt committed, but retries cannot create a second receipt.
    The host must pin anchor_path outside the receiver/checkpoint restore
    set. All three paths require durable DELETE journals on the same local
    SQLite VFS. The anchor holds only a commit header and opaque request pins.
    Restoring the receiver and checkpoint together cannot roll back the anchor
    under this custody assumption. A live instance remembers its last observed
    commit. A fresh instance cannot detect a coordinated rollback of all three
    stores. A higher sequence does not prove ancestry. No remote effects or
    distributed snapshot are covered.
    First use audits all receipt tables. The host must quiesce serving and
    discard existing instances (or explicitly audit again) after recovery.
    Never provision as a repair or while restoring.
    """

    def __init__(self, path, *, checkpoint_path, anchor_path, authority_id, scope, recipient,
                 generation, live_read):
        bounded_text(authority_id, "authority_id", 128)
        bounded_text(recipient, "recipient", 128)
        bounded_text(generation, "receiver_generation", 128)
        if not callable(live_read):
            raise ValueError("live_authority_required")
        self._paths = tuple(Path(p).resolve() for p in (path, checkpoint_path, anchor_path))
        if len(set(self._paths)) != len(_SCHEMAS):
            raise ValueError("independent_checkpoint_required")
        self._authority_id = authority_id
        self._scope = scope
        self._recipient = recipient
        self._live_read = live_read
        self._startup_verified = False
        self._last_commit = None
        self._local_lock = Lock()
        # Earlier stores lack a host anchor. Never rebuild it from a restore.
        self._store_binding = digest(("census-receiver-store/4", authority_id,
                                      scope.partition_key(), recipient, generation))

    def provision_new(self):
        """Explicit first-use provisioning; never call this to repair a store.

        Exclusive file creation prevents accidental reinitialization. A crash
        during provisioning leaves a store which is rejected, not silently rebuilt.
        """
        with ExitStack() as stack:
            # Reserve the host path first. Never repopulate missing local
            # stores when an existing anchor signals a prior installation.
            for path in reversed(self._paths):
                stack.enter_context(path.open("xb"))
        with self._connect_existing("rw") as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._require_journals(db)
                nonce = self._provision_nonce()
                for schema in _SCHEMAS:
                    db.execute(f"CREATE TABLE {schema}.census_receiver_store ("
                               "singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
                               "binding TEXT NOT NULL, sequence INTEGER NOT NULL, "
                               "nonce TEXT NOT NULL)")
                    db.execute(f"INSERT INTO {schema}.census_receiver_store VALUES(1,?,0,?)",
                               (self._store_binding, nonce))
                db.execute("CREATE TABLE main.census_receiver_receipts ("
                           "request_key TEXT PRIMARY KEY, binding TEXT NOT NULL)")
                for schema in _SCHEMAS[1:]:
                    db.execute(f"CREATE TABLE {schema}.census_receiver_pins ("
                               "request_key TEXT PRIMARY KEY, binding TEXT NOT NULL)")
                db.commit()
            except BaseException:
                db.rollback()
                raise

    @contextmanager
    def _connect_existing(self, mode):
        # Neither the main database nor ATTACH may create a missing store.
        try:
            if any(a.samefile(b) for a, b in combinations(self._paths, 2)):
                raise PermissionError("census_receipt_unavailable")
            uris = [path.as_uri() + "?mode=" + mode for path in self._paths]
            # Serialize the local observation with COMMIT, never the live
            # authority callback. Other instances still use SQLite locks.
            with self._local_lock, closing(sqlite3.connect(
                    uris[0], uri=True, isolation_level=None)) as db:
                for schema, uri in zip(_SCHEMAS[1:], uris[1:], strict=True):
                    db.execute(f"ATTACH DATABASE ? AS {schema}", (uri,))
                if mode == "rw":
                    for schema in _SCHEMAS:
                        db.execute(f"PRAGMA {schema}.synchronous=FULL")
                yield db
        except (sqlite3.Error, OSError) as exc:
            raise PermissionError("census_receipt_unavailable") from exc

    @staticmethod
    def _require_journals(db):
        # WAL lacks SQLite's multi-file atomic commit. Never change a host's mode.
        for schema in _SCHEMAS:
            if db.execute(f"PRAGMA {schema}.journal_mode").fetchone() != ("delete",):
                raise PermissionError("census_receipt_unavailable")

    def _verify_store(self, db):
        self._require_journals(db)
        rows = [db.execute(f"SELECT binding, sequence, nonce FROM {schema}.census_receiver_store "
                           "WHERE singleton=1").fetchone() for schema in _SCHEMAS]
        row = rows[0]
        if (not row or any(other != row for other in rows[1:]) or row[0] != self._store_binding
                or type(row[1]) is not int or not 0 <= row[1] < 2**63 - 1
                or type(row[2]) is not str or not re.fullmatch(r"[0-9a-f]{64}", row[2])):
            raise PermissionError("census_receipt_unavailable")
        stamp = row[1:]
        prior = self._last_commit
        if prior and stamp != prior and stamp[0] <= prior[0]:
            raise PermissionError("census_receipt_unavailable")
        return stamp

    @staticmethod
    def _audit_snapshot(db, sequence):
        # A restore of all receipt tables can preserve matching headers.
        # Counts must agree with the append-only commit sequence, and every
        # key and binding must match the independently retained copies.
        tables = ("main.census_receiver_receipts", "witness.census_receiver_pins",
                  "anchor.census_receiver_pins")
        for table in tables:
            # A table-only import can lose its primary key. Counts and a
            # one-way join imply equality only for unique, non-null keys.
            schema, name = table.split(".")
            columns = db.execute(f"PRAGMA {schema}.table_info({name})")
            if ([column[1] for column in columns if column[5]] != ["request_key"]
                    or db.execute(f"SELECT count(*) FROM {table}").fetchone() != (sequence,)):
                raise PermissionError("census_receipt_unavailable")
        # SQLite text length and GLOB stop at NUL. Check byte lengths too.
        if db.execute(
            "SELECT 1 FROM main.census_receiver_receipts r "
            "LEFT JOIN witness.census_receiver_pins w ON w.request_key COLLATE BINARY=r.request_key "
            "LEFT JOIN anchor.census_receiver_pins a ON a.request_key COLLATE BINARY=r.request_key "
            "WHERE w.binding COLLATE BINARY IS NOT r.binding "
            "OR a.binding COLLATE BINARY IS NOT r.binding "
            "OR typeof(r.request_key)!='text' OR length(r.request_key)!=64 "
            "OR length(CAST(r.request_key AS BLOB))!=64 OR r.request_key GLOB '*[^a-f0-9]*' "
            "OR typeof(r.binding)!='text' OR length(r.binding)!=64 "
            "OR length(CAST(r.binding AS BLOB))!=64 OR r.binding GLOB '*[^a-f0-9]*' LIMIT 1"
        ).fetchone() is not None:
            raise PermissionError("census_receipt_unavailable")

    def _verify_startup(self, db, *, force=False):
        stamp = self._verify_store(db)
        if force or not self._startup_verified:
            self._audit_snapshot(db, stamp[0])
        self._last_commit = stamp

    def audit_recovery(self):
        """Audit a quiescent restore before serving, without repairing any store.

        This is a linear integrity check, not an external monotonic authority.
        A failed audit preserves the instance's last known commit. An equal
        header cannot reveal a coordinated same-size rewrite of all tables.
        Stop serving during restore. A failed audit requires re-audit.
        """
        self._startup_verified = False
        with self._connect_existing("ro") as db:
            db.execute("BEGIN")
            self._verify_startup(db, force=True)
            self._startup_verified = True
            return self._last_commit[0]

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
        # A table-only restore can leave store headers current. Check
        # the independent request pin even for a purported first acceptance.
        row = db.execute("SELECT binding FROM main.census_receiver_receipts "
                         "WHERE request_key=?", (key,)).fetchone()
        for schema in _SCHEMAS[1:]:
            pin = db.execute(f"SELECT binding FROM {schema}.census_receiver_pins "
                             "WHERE request_key=?", (key,)).fetchone()
            if row != pin:
                raise PermissionError("census_receipt_unavailable")
        return row

    def _provision_nonce(self):
        return token_hex(32)

    def _next_nonce(self, key, proof):
        return token_hex(32)

    def _check_authority_receipt(self, db, key, row):
        """Legacy local mode has no external authority."""

    def _record(self, key, proof):
        # A fresh connection per operation also supports independent processes.
        with self._connect_existing("rw") as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._verify_startup(db)
                row = self._checked_receipt(db, key)
                self._check_authority_receipt(db, key, row)
                if row is not None and row[0] != proof:
                    raise PermissionError("census_receipt_unavailable")
                status = "already_accepted"
                if row is None:
                    db.execute("INSERT INTO main.census_receiver_receipts VALUES(?,?)", (key, proof))
                    for schema in _SCHEMAS[1:]:
                        db.execute(f"INSERT INTO {schema}.census_receiver_pins VALUES(?,?)",
                                   (key, proof))
                    nonce = self._next_nonce(key, proof)
                    for schema in _SCHEMAS:
                        updated = db.execute(f"UPDATE {schema}.census_receiver_store "
                                             "SET sequence=sequence+1, nonce=? WHERE singleton=1",
                                             (nonce,))
                        if updated.rowcount != 1:
                            raise PermissionError("census_receipt_unavailable")
                    stamp = self._verify_store(db)
                    if (stamp != (self._last_commit[0] + 1, nonce)
                            or self._checked_receipt(db, key) != (proof,)):
                        raise PermissionError("census_receipt_unavailable")
                    self._check_authority_receipt(db, key, (proof,))
                    status = "accepted"
                db.commit()
                if row is None:
                    self._last_commit = stamp
                self._startup_verified = True
                return status
            except BaseException:
                db.rollback()
                raise

    def _binding(self, key):
        # A read must not create or recreate a missing receiver database.
        with self._connect_existing("ro") as db:
            db.execute("BEGIN")
            self._verify_startup(db)
            row = self._checked_receipt(db, key)
            self._check_authority_receipt(db, key, row)
            self._startup_verified = True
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


@dataclass(frozen=True, slots=True)
class ReceiptAuthorityEntry:
    nonce: str
    request_key: str
    proof: str


@dataclass(frozen=True, slots=True)
class ReceiptAuthoritySnapshot:
    genesis: str
    entries: tuple[ReceiptAuthorityEntry, ...]


class ReceiptAuthority(Protocol):
    """Trusted host port, outside *all* receiver restore domains.

    Bind every operation to the supplied store binding. initialize is
    exclusive, read returns a consistent (head, optional request proof),
    append is a durable linearizable compare-and-append with unique request
    keys, and snapshot returns one immutable, complete ordered history.
    Never reset, truncate, fork or reuse a generation. The host must provide
    authenticated, bounded-time calls. This interface is not such a service.
    """

    def initialize(self, binding: str, genesis: str) -> None: ...
    def read(self, binding: str, key: str | None) -> tuple[tuple[int, str], str | None]: ...
    def append(self, binding: str, expected: tuple[int, str],
               entry: ReceiptAuthorityEntry) -> tuple[int, str]: ...
    def snapshot(self, binding: str) -> ReceiptAuthoritySnapshot: ...


def _hex_digest(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _valid_stamp(stamp):
    return (type(stamp) is tuple and len(stamp) == 2 and type(stamp[0]) is int
            and 0 <= stamp[0] < 2**63 - 1 and _hex_digest(stamp[1]))


def _snapshot_head(snapshot, sequence):
    return sequence, snapshot.genesis if sequence == 0 else snapshot.entries[sequence - 1].nonce


class ExternallyAnchoredCensusReceiptInbox(SQLiteCensusReceiptInbox):
    """Opt-in 01I prototype with a separate, host-pinned recovery authority.

    The authority commits first. A local failure after that commit is not
    repairable by accepting again: explicitly quiesce and audit/replay an
    authenticated prefix. Opaque receipts never substitute for the sender's
    live authorization. Legacy instances cannot open this store binding.
    No bundled remote service or guarantee if the authority also rolls back.
    """

    def __init__(self, path, *, recovery_authority: ReceiptAuthority,
                 recovery_authority_id, **kwargs):
        super().__init__(path, **kwargs)
        bounded_text(recovery_authority_id, "recovery_authority_id", 128)
        if any(not callable(getattr(recovery_authority, name, None))
               for name in ("initialize", "read", "append", "snapshot")):
            raise ValueError("external_receipt_authority_required")
        self._recovery_authority = recovery_authority
        self._exported_prefix = None
        self._store_binding = digest(("census-receiver-store/5-external", self._store_binding,
                                      recovery_authority_id))

    def _read_authority(self, key=None):
        response = self._recovery_authority.read(self._store_binding, key)
        if (type(response) is not tuple or len(response) != 2 or not _valid_stamp(response[0])
                or (response[1] is not None and (key is None or not _hex_digest(response[1])))):
            raise PermissionError("census_receipt_unavailable")
        return response

    def _snapshot(self):
        snapshot = self._recovery_authority.snapshot(self._store_binding)
        if (type(snapshot) is not ReceiptAuthoritySnapshot or not _hex_digest(snapshot.genesis)
                or type(snapshot.entries) is not tuple or len(snapshot.entries) >= 2**63 - 1):
            raise PermissionError("census_receipt_unavailable")
        nonces, keys = {snapshot.genesis}, set()
        for entry in snapshot.entries:
            if (type(entry) is not ReceiptAuthorityEntry or not _hex_digest(entry.nonce)
                    or not _hex_digest(entry.request_key) or not _hex_digest(entry.proof)
                    or entry.nonce in nonces or entry.request_key in keys):
                raise PermissionError("census_receipt_unavailable")
            nonces.add(entry.nonce)
            keys.add(entry.request_key)
        # A durable append with a lost acknowledgement need not be in any
        # local store yet. This instance must still respect its previous export.
        if self._exported_prefix is not None:
            size, expected = self._exported_prefix
            prefix = ReceiptAuthoritySnapshot(snapshot.genesis, snapshot.entries[:size])
            if len(snapshot.entries) < size or self._checkpoint(prefix) != expected:
                raise PermissionError("census_receipt_unavailable")
        return snapshot

    def _verify_prefix(self, db, stamp, snapshot):
        sequence = stamp[0]
        if sequence > len(snapshot.entries) or stamp != _snapshot_head(snapshot, sequence):
            raise PermissionError("census_receipt_unavailable")
        rows = dict(db.execute("SELECT request_key, binding FROM main.census_receiver_receipts"))
        expected = {entry.request_key: entry.proof for entry in snapshot.entries[:sequence]}
        if rows != expected:
            raise PermissionError("census_receipt_unavailable")

    def _provision_nonce(self):
        nonce = token_hex(32)
        self._recovery_authority.initialize(self._store_binding, nonce)
        if self._read_authority() != ((0, nonce), None):
            raise PermissionError("census_receipt_unavailable")
        return nonce

    def _verify_startup(self, db, *, force=False):
        stamp = self._verify_store(db)
        if force or not self._startup_verified:
            self._audit_snapshot(db, stamp[0])
            snapshot = self._snapshot()
            self._verify_prefix(db, stamp, snapshot)
            if stamp != _snapshot_head(snapshot, len(snapshot.entries)):
                raise PermissionError("census_receipt_unavailable")
        if self._read_authority() != (stamp, None):
            raise PermissionError("census_receipt_unavailable")
        self._last_commit = stamp

    def _check_authority_receipt(self, db, key, row):
        stamp = self._verify_store(db)
        if self._read_authority(key) != (stamp, row[0] if row is not None else None):
            raise PermissionError("census_receipt_unavailable")

    def _next_nonce(self, key, proof):
        expected = self._last_commit
        if not _valid_stamp(expected):
            raise PermissionError("census_receipt_unavailable")
        entry = ReceiptAuthorityEntry(token_hex(32), key, proof)
        head = self._recovery_authority.append(self._store_binding, expected, entry)
        if not _valid_stamp(head) or head != (expected[0] + 1, entry.nonce):
            raise PermissionError("census_receipt_unavailable")
        return entry.nonce

    def _checkpoint(self, snapshot):
        return digest(("receipt-cutover/1", self._store_binding, snapshot.genesis,
                       tuple((e.nonce, e.request_key, e.proof) for e in snapshot.entries)))

    @classmethod
    def at_authority_floor(cls, path, *, floor, **kwargs):
        """Require an independently retained prefix on startup and recovery.

        The host supplies its latest trusted export, never a value loaded
        from the restored stores. Construction does not provision or replay.
        Use open_after_cutover for an exact match, not an extending prefix.
        """
        if not _valid_stamp(floor):
            raise ValueError("invalid_authority_floor")
        receiver = cls(path, **kwargs)
        receiver._exported_prefix = floor
        return receiver

    def provision_new(self):
        if self._exported_prefix is not None:
            raise PermissionError("census_receipt_unavailable")
        super().provision_new()

    def cutover_checkpoint(self) -> str:
        """Return the exact checkpoint, preserving the original host contract."""
        return self.cutover_floor()[1]

    def cutover_floor(self) -> tuple[int, str]:
        """Pin length and ordered authority history once the host has stopped writers.

        Check the source before designating its history as the recovery
        baseline. A lost acknowledgement may leave the authority ahead of
        the receiver. Never pin an authority behind or divergent from it.
        Keep the result independently of both stores. It neither authenticates
        an authority endpoint nor fences writers on the old primary.
        """
        with self._connect_existing("ro") as db:
            db.execute("BEGIN")
            self._startup_verified = False
            stamp = self._verify_store(db)
            self._audit_snapshot(db, stamp[0])
            snapshot = self._snapshot()
            self._verify_prefix(db, stamp, snapshot)
            checkpoint = self._checkpoint(snapshot)
            if self._read_authority() != (_snapshot_head(snapshot, len(snapshot.entries)), None):
                raise PermissionError("census_receipt_unavailable")
            self._last_commit = stamp
            self._exported_prefix = len(snapshot.entries), checkpoint
            return self._exported_prefix

    @classmethod
    def open_after_cutover(cls, path, *, checkpoint: str, **kwargs):
        """Only expose a restored receiver at the exact host-pinned cutover."""
        if not _hex_digest(checkpoint):
            raise PermissionError("census_receipt_unavailable")
        receiver = cls(path, **kwargs)
        receiver._recover(checkpoint)
        return receiver

    def audit_recovery(self):
        """Explicitly reconcile a quiescent, intact local prefix, never a fork.

        A missing/invalid store still fails. Use a fresh instance after
        restore. Authority loss or advancement during replay fails closed.
        Use open_after_cutover if the authority itself was restored.
        """
        return self._recover(None)

    def _recover(self, checkpoint):
        self._startup_verified = False
        with self._connect_existing("rw") as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                stamp = self._verify_store(db)
                self._audit_snapshot(db, stamp[0])
                snapshot = self._snapshot()
                if checkpoint is not None and self._checkpoint(snapshot) != checkpoint:
                    raise PermissionError("census_receipt_unavailable")
                self._verify_prefix(db, stamp, snapshot)
                final = _snapshot_head(snapshot, len(snapshot.entries))
                suffix = snapshot.entries[stamp[0]:]
                for entry in suffix:
                    row = entry.request_key, entry.proof
                    db.execute("INSERT INTO main.census_receiver_receipts VALUES(?,?)", row)
                    for schema in _SCHEMAS[1:]:
                        db.execute(f"INSERT INTO {schema}.census_receiver_pins VALUES(?,?)", row)
                if suffix:
                    for schema in _SCHEMAS:
                        changed = db.execute(f"UPDATE {schema}.census_receiver_store "
                                             "SET sequence=?, nonce=? WHERE singleton=1", final)
                        if changed.rowcount != 1:
                            raise PermissionError("census_receipt_unavailable")
                self._audit_snapshot(db, final[0])
                if suffix:
                    # Agreement between the replicas does not prove the restored
                    # rows match the authority snapshot we just replayed.
                    self._verify_prefix(db, final, snapshot)
                if (self._verify_store(db) != final
                        or self._read_authority() != (final, None)):
                    raise PermissionError("census_receipt_unavailable")
                db.commit()
                self._last_commit = final
                self._startup_verified = True
                return final[0]
            except BaseException:
                db.rollback()
                raise
