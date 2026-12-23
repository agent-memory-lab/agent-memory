"""Opt-in PostgreSQL receipt authority for an independently managed restore domain.

The host provisions a dedicated schema and authenticates a read-write primary.
This adapter is not a consensus service: restoring or forking that primary
together with the receiver violates the authority contract. No automatic
provisioning, reconnect/retry after an uncertain commit, or default activation.
"""
from contextlib import contextmanager
import re

import psycopg
from psycopg import sql

from agent_memory.retrieval.sqlite_census_receipt_inbox import (
    ReceiptAuthorityEntry, ReceiptAuthoritySnapshot,
)


def _digest(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _stamp(value):
    return (type(value) is tuple and len(value) == 2 and type(value[0]) is int
            and 0 <= value[0] < 2**63 - 1 and _digest(value[1]))


def _entry(value):
    return (type(value) is ReceiptAuthorityEntry
            and all(_digest(x) for x in (value.nonce, value.request_key, value.proof)))


def _unavailable():
    return PermissionError("census_receipt_unavailable")


class PostgresReceiptAuthority:
    """One host-pinned binding per dedicated schema; all calls are synchronous.

    Use a separately authenticated primary, independent backups and a runtime
    role without schema ownership, DROP, TRUNCATE or log UPDATE/DELETE. The host
    must pin the authority identity/endpoint (e.g. verified TLS) and enforce
    network deadlines and failover durability; SQL timeouts alone do not bound
    a stalled network. No secrets or receipt values are included in errors.
    """

    def __init__(self, dsn, *, schema, timeout_seconds=5):
        if (type(schema) is not str or not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", schema)
                or type(dsn) is not str or not dsn.strip()
                or type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 60):
            raise ValueError("invalid receipt authority configuration")
        self._dsn = dsn
        self._schema = schema
        self._timeout = timeout_seconds
        self._head_table = sql.Identifier(schema, "receipt_authority_head")
        self._log_table = sql.Identifier(schema, "receipt_authority_log")

    @contextmanager
    def _transaction(self):
        try:
            with psycopg.connect(self._dsn, connect_timeout=self._timeout,
                                 target_session_attrs="read-write") as db:
                db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ WRITE")
                for name in ("statement_timeout", "lock_timeout"):
                    db.execute("SELECT set_config(%s,%s,true)",
                               (name, str(self._timeout * 1000)))
                db.execute("SET LOCAL synchronous_commit = on")
                yield db
        except psycopg.Error:
            # Commit errors are ambiguous. Never retry an append here.
            raise _unavailable() from None

    def install(self):
        """Explicit admin operation on an existing, empty dedicated schema.

        Not called by initialize or any runtime operation. A second install
        fails rather than repairing or overwriting an existing authority.
        """
        with self._transaction() as db:
            db.execute(sql.SQL("""
                CREATE TABLE {} (
                    singleton integer PRIMARY KEY CHECK (singleton=1),
                    binding text NOT NULL CHECK (binding ~ '^[0-9a-f]{{64}}$'),
                    genesis text NOT NULL CHECK (genesis ~ '^[0-9a-f]{{64}}$'),
                    sequence bigint NOT NULL CHECK (sequence>=0),
                    nonce text NOT NULL CHECK (nonce ~ '^[0-9a-f]{{64}}$')
                )
            """).format(self._head_table))
            db.execute(sql.SQL("""
                CREATE TABLE {} (
                    sequence bigint PRIMARY KEY CHECK (sequence>0),
                    nonce text UNIQUE NOT NULL CHECK (nonce ~ '^[0-9a-f]{{64}}$'),
                    request_key text UNIQUE NOT NULL CHECK (request_key ~ '^[0-9a-f]{{64}}$'),
                    proof text NOT NULL CHECK (proof ~ '^[0-9a-f]{{64}}$')
                )
            """).format(self._log_table))

    def initialize(self, binding, genesis):
        if not _digest(binding) or not _digest(genesis):
            raise _unavailable()
        with self._transaction() as db:
            # Exclusive genesis. A populated log without its head is not empty.
            db.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(self._head_table))
            if db.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(self._log_table)).fetchone():
                raise _unavailable()
            db.execute(sql.SQL("INSERT INTO {} VALUES(1,%s,%s,0,%s)").format(self._head_table),
                       (binding, genesis, genesis))

    def _head(self, db, binding, *, write=False):
        if not _digest(binding):
            raise _unavailable()
        lock = sql.SQL("FOR UPDATE" if write else "FOR SHARE")
        row = db.execute(sql.SQL(
            "SELECT genesis,sequence,nonce FROM {} WHERE singleton=1 AND binding=%s {}"
        ).format(self._head_table, lock), (binding,)).fetchone()
        if row is None:
            raise _unavailable()
        genesis, seq, nonce = row
        head = (seq, nonce)
        if not _digest(genesis) or not _stamp(head) or (seq == 0) != (nonce == genesis):
            raise _unavailable()
        # Point-read the tail; the full history is checked at the recovery boundary.
        tail = db.execute(sql.SQL("SELECT sequence,nonce FROM {} ORDER BY sequence DESC LIMIT 1"
                                  ).format(self._log_table)).fetchone()
        if (tail if tail is not None else (0, genesis)) != head:
            raise _unavailable()
        return genesis, head

    def read(self, binding, key):
        if key is not None and not _digest(key):
            raise _unavailable()
        with self._transaction() as db:
            _, head = self._head(db, binding)
            row = (None if key is None else db.execute(sql.SQL(
                "SELECT proof FROM {} WHERE request_key=%s"
            ).format(self._log_table), (key,)).fetchone())
            if row is not None and not _digest(row[0]):
                raise _unavailable()
            return head, row[0] if row is not None else None

    def append(self, binding, expected, entry):
        if not _stamp(expected) or not _entry(entry) or expected[0] >= 2**63 - 2:
            raise _unavailable()
        with self._transaction() as db:
            genesis, head = self._head(db, binding, write=True)
            if head != expected or entry.nonce == genesis:
                raise _unavailable()
            new = (head[0] + 1, entry.nonce)
            db.execute(sql.SQL("INSERT INTO {} VALUES(%s,%s,%s,%s)").format(self._log_table),
                       (*new, entry.request_key, entry.proof))
            result = db.execute(sql.SQL(
                "UPDATE {} SET sequence=%s,nonce=%s WHERE singleton=1 AND binding=%s"
            ).format(self._head_table), (*new, binding))
            if result.rowcount != 1:
                raise _unavailable()
            return new

    def snapshot(self, binding):
        with self._transaction() as db:
            genesis, head = self._head(db, binding)
            rows = db.execute(sql.SQL(
                "SELECT sequence,nonce,request_key,proof FROM {} ORDER BY sequence"
            ).format(self._log_table)).fetchall()
            if len(rows) != head[0]:
                raise _unavailable()
            entries = []
            seen_nonces, seen_keys = {genesis}, set()
            for index, (seq, nonce, key, proof) in enumerate(rows, 1):
                entry = ReceiptAuthorityEntry(nonce, key, proof)
                if (seq != index or not _entry(entry)
                        or nonce in seen_nonces or key in seen_keys):
                    raise _unavailable()
                entries.append(entry)
                seen_nonces.add(nonce)
                seen_keys.add(key)
            return ReceiptAuthoritySnapshot(genesis, tuple(entries))
