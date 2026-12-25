"""01I prototype: two real SQLite stores and native sender guards."""
import asyncio
import io
import multiprocessing
import os
import sqlite3
from contextlib import AsyncExitStack, closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryQuery, ForgetRequest, ForgetMode
from agent_memory.operations.purge_restore import PurgeRestore
from agent_memory.operations.sqlite_restore_readiness import SQLiteRestoreReadiness
from agent_memory.retrieval.evidence_research import EvidenceRequirement, QueryContract
from agent_memory.retrieval.evidence_research_adapters import (
    SQLiteCensusPolicy, SQLiteCensusWindow, SQLiteResearchBackend,
)
from agent_memory.retrieval.sqlite_census_delivery import SQLiteCensusDelivery
from agent_memory.retrieval.sqlite_census_handoff import CensusRoute, SQLiteCensusHandoff
from agent_memory.retrieval.sqlite_census_receipt_inbox import (
    SQLiteCensusReceiptInbox, ExternallyAnchoredCensusReceiptInbox,
    ReceiptAuthorityEntry, ReceiptAuthoritySnapshot,
)

START = datetime(2025, 8, 1, tzinfo=UTC)
END = datetime(2025, 9, 1, tzinfo=UTC)
POLICY = SQLiteCensusPolicy("aug", "project",
    window=SQLiteCensusWindow(START, END), current_revisions=True)
ROUTE = CensusRoute("sender", "recipient", "auditor", "audit", "aug")


def _crash_receiver(home, ticket, contract, before_commit):
    class CrashInbox(SQLiteCensusReceiptInbox):
        @staticmethod
        def _checked_receipt(db, key):
            row = SQLiteCensusReceiptInbox._checked_receipt(db, key)
            if before_commit and row and db.in_transaction:
                # Receipt rows and commit headers have been written.
                os._exit(41)
            return row

        def _record(self, key, proof):
            if super()._record(key, proof) == "accepted":
                # Real commit completed. No ACK has reached the host.
                os._exit(42)
            raise AssertionError("expected first acceptance")

    asyncio.run(_receive(home, ticket, contract, CrashInbox))


async def _receive(home, ticket, contract, inbox_type, *, race=None):
    scope = contract.query.scope
    async with AgentMemory.local(home / "sender.db", scope=scope) as memory:
        backend = SQLiteResearchBackend.from_memory(memory, census_policies=(POLICY,))
        await backend.enable_census_epochs(scope)
        sender = SQLiteCensusHandoff(SQLiteCensusDelivery(backend))
        inbox = inbox_type(home / "receiver.db", checkpoint_path=home / "host-checkpoint.db",
                           anchor_path=home / "host" / "anchor.db",
                           authority_id="trusted-sender", scope=scope, recipient=ROUTE.recipient,
                           generation="receiver-generation-1", live_read=sender.read)
        args = ticket, contract, ROUTE
        return await inbox.accept(*args) if race is None else await _contend(inbox, args, race)


def _other_receiver(home, ticket, contract, race, result):
    with result:
        result.send(asyncio.run(_receive(home, ticket, contract, SQLiteCensusReceiptInbox, race=race)))


async def _contend(inbox, args, race, admin=None):
    original = inbox._record

    def compete(*params):
        # Both processes have passed the sender guard before either can insert.
        race.wait()
        return original(*params)

    with patch.object(inbox, "_record", compete):
        status = await inbox.accept(*args)
    live = inbox._live_read
    calls = 0

    async def revoke_before_retry_ack(*params):
        nonlocal calls
        calls += 1
        if calls == 2:
            # Both retries have committed. Rotate the grant before either ACK.
            await asyncio.to_thread(race.wait)
            if admin is not None:
                await admin.set_route(ROUTE, allowed=False)
                await admin.set_route(ROUTE, allowed=True)
            await asyncio.to_thread(race.wait)
        return await live(*params)

    with patch.object(inbox, "_live_read", revoke_before_retry_ack):
        try:
            await inbox.accept(*args)
        except PermissionError as exc:
            if calls != 2 or str(exc) != "census_handoff_unavailable":
                raise
            return status
        raise AssertionError("retry returned ACK after concurrent revocation")



class _TestReceiptAuthority:
    """Independent SQLite test double, not a production authority service."""
    def __init__(self, path):
        self.path = path

    def _connect(self):
        return sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True)

    def initialize(self, binding, genesis):
        with self.path.open("xb"):
            pass
        with closing(self._connect()) as db, db:
            db.execute("CREATE TABLE authority (binding TEXT PRIMARY KEY, genesis TEXT NOT NULL)")
            db.execute("CREATE TABLE log (seq INTEGER PRIMARY KEY, nonce TEXT UNIQUE NOT NULL, "
                       "request_key TEXT UNIQUE NOT NULL, proof TEXT NOT NULL)")
            db.execute("INSERT INTO authority VALUES(?,?)", (binding, genesis))

    @staticmethod
    def _head(db, binding):
        row = db.execute("SELECT genesis FROM authority WHERE binding=?", (binding,)).fetchone()
        if row is None:
            raise PermissionError("unknown authority binding")
        return db.execute("SELECT seq, nonce FROM log ORDER BY seq DESC LIMIT 1").fetchone() or (0, row[0])

    def read(self, binding, key):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN")
            stamp = self._head(db, binding)
            row = db.execute("SELECT proof FROM log WHERE request_key=?", (key,)).fetchone()
            return stamp, row[0] if row else None

    def append(self, binding, expected, entry):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if self._head(db, binding) != expected:
                raise PermissionError("external head changed")
            head = expected[0] + 1, entry.nonce
            db.execute("INSERT INTO log VALUES(?,?,?,?)", (*head, entry.request_key, entry.proof))
            return head

    def snapshot(self, binding):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN")
            self._head(db, binding)
            genesis = db.execute("SELECT genesis FROM authority").fetchone()[0]
            entries = tuple(ReceiptAuthorityEntry(*row) for row in db.execute(
                "SELECT nonce, request_key, proof FROM log ORDER BY seq"))
            return ReceiptAuthoritySnapshot(genesis, entries)


class IndependentReceiptTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.handles = await self.enterAsyncContext(AsyncExitStack())
        self.scope = MemoryScope("independent", user_id="test-user")
        self.backend, self.ledger, self.sender = await self._open("sender.db")
        await self._grant(self.ledger, self.sender)
        self.event = await self.backend.observe_census_revision(
            ROUTE.domain, source_id="private-source", revision=1,
            content="Private project", occurred_at=START, actor="host")
        self.contract = QueryContract(
            MemoryQuery(self.scope, "Private query", request_id="business-1"),
            (EvidenceRequirement("rows", "project", "enumeration",
                                 ("census",), ROUTE.domain),), actor=ROUTE.sender)
        # Snapshot before the sender registers or accepts the business request.
        with closing(self.backend.repository._connect()) as db, closing(
            sqlite3.connect(self.home / "backup.db")) as target:
            db.backup(target)
        self.ticket = await self._accept_sender(self.ledger, self.sender)
        self.args = (self.ticket, self.contract, ROUTE)
        (self.home / "host").mkdir()
        self.inbox = self._inbox()
        self.inbox.provision_new()

    async def _open(self, name):
        memory = await self.handles.enter_async_context(
            AgentMemory.local(self.home / name, scope=self.scope))
        backend = SQLiteResearchBackend.from_memory(memory, census_policies=(POLICY,))
        await backend.enable_census_epochs(self.scope)
        ledger = SQLiteCensusDelivery(backend)
        return backend, ledger, SQLiteCensusHandoff(ledger)

    async def _grant(self, ledger, sender):
        await ledger.set_access(actor=ROUTE.sender, purpose=ROUTE.purpose,
                                domain=ROUTE.domain, allowed=True)
        await sender.set_route(ROUTE, allowed=True)

    async def _accept_sender(self, ledger, sender):
        actor = dict(actor=ROUTE.sender, purpose=ROUTE.purpose)
        ticket = await ledger.prepare(self.contract, **actor)
        self.assertEqual(await ledger.commit(ticket, self.contract, **actor), "accepted")
        self.assertEqual(await sender.stage(ticket, self.contract, ROUTE), "staged")
        self.assertEqual(await sender.accept(ticket, self.contract, ROUTE), "accepted")
        return ticket

    def _inbox(self, live_read=None, generation="receiver-generation-1"):
        return SQLiteCensusReceiptInbox(self.home / "receiver.db",
            checkpoint_path=self.home / "host-checkpoint.db",
            anchor_path=self.home / "host" / "anchor.db",
            authority_id="trusted-sender", scope=self.scope,
            recipient=ROUTE.recipient, generation=generation,
            live_read=live_read or self.sender.read)

    def _rows(self):
        with closing(sqlite3.connect(self.home / "receiver.db")) as db:
            cols = db.execute("PRAGMA table_info(census_receiver_receipts)").fetchall()
            self.assertEqual([x[1] for x in cols], ["request_key", "binding"])
            return db.execute("SELECT * FROM census_receiver_receipts").fetchall()

    async def test_no_read_before_receipt(self):
        with self.assertRaises(PermissionError):
            await self.inbox.read(*self.args)
        self.assertEqual(self._rows(), [])
        self.assertEqual(await self.inbox.accept(*self.args), "accepted")
        result = await self.inbox.read(*self.args)
        self.assertEqual(result.count, 1)
        [(key, binding)] = self._rows()
        self.assertRegex(key, r"^[0-9a-f]{64}$")
        self.assertEqual(binding, result.proof_sha256)

    async def test_missing_receiver_after_accept_never_recreated(self):
        await self.inbox.accept(*self.args)
        path = self.home / "receiver.db"
        path.unlink()
        for method in (self.inbox.accept, self.inbox.read):
            with self.assertRaises(PermissionError):
                await method(*self.args)
        self.assertFalse(path.exists())

    async def test_explicit_provision_cannot_overwrite_existing_store(self):
        await self.inbox.accept(*self.args)
        original = self._rows()
        with self.assertRaises(FileExistsError):
            self._inbox().provision_new()
        self.assertEqual(self._rows(), original)

    async def test_wrong_generation_and_incomplete_store_fail_closed(self):
        await self.inbox.accept(*self.args)
        original = self._rows()
        different = self._inbox(generation="replacement-generation")
        for method in (different.accept, different.read):
            with self.assertRaises(PermissionError):
                await method(*self.args)
        self.assertEqual(self._rows(), original)
        with closing(sqlite3.connect(self.home / "receiver.db")) as db:
            db.execute("DROP TABLE census_receiver_store")
            db.commit()
        for method in (self.inbox.accept, self.inbox.read):
            with self.assertRaises(PermissionError):
                await method(*self.args)
        with closing(sqlite3.connect(self.home / "receiver.db")) as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master "
                "WHERE name='census_receiver_store'").fetchone())

    async def test_lost_ack_and_concurrent_retry_only_one_receipt(self):
        original = self.inbox._record
        def lose_ack(*args):
            original(*args)
            raise ConnectionError("simulated receiver ACK loss after commit")
        with patch.object(self.inbox, "_record", lose_ack):
            with self.assertRaises(ConnectionError):
                await self.inbox.accept(*self.args)
        reopened = self._inbox()
        result = await asyncio.gather(reopened.accept(*self.args),
                                     self._inbox().accept(*self.args))
        self.assertEqual(result, ["already_accepted", "already_accepted"])
        self.assertEqual(len(self._rows()), 1)
        self.assertEqual((await reopened.read(*self.args)).count, 1)

    async def test_cross_process_first_accept_and_revoked_retry(self):
        ctx = multiprocessing.get_context("spawn")
        race = ctx.Barrier(2, timeout=20)
        reader, writer = ctx.Pipe(duplex=False)
        with reader, writer:
            worker = ctx.Process(target=_other_receiver,
                                 args=(self.home, self.ticket, self.contract, race, writer))
            worker.start()
            try:
                local = await _contend(self.inbox, self.args, race, self.sender)
                await asyncio.to_thread(worker.join, 30)
                self.assertEqual(worker.exitcode, 0)
                self.assertTrue(reader.poll())
                self.assertCountEqual([local, reader.recv()], ["accepted", "already_accepted"])
            finally:
                self._close_worker(worker)
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        with closing(sqlite3.connect(self.home / "host-checkpoint.db")) as db:
            self.assertEqual(db.execute("SELECT * FROM census_receiver_pins").fetchall(), rows)
            self.assertEqual(db.execute("SELECT sequence FROM census_receiver_store").fetchone(), (1,))
        with self.assertRaisesRegex(PermissionError, "census_handoff_unavailable"):
            await self._inbox().read(*self.args)

    async def test_live_revocation_erasure_and_unavailable_authority(self):
        await self.inbox.accept(*self.args)
        async def unavailable(*args):
            raise ConnectionError("authority unavailable")
        offline = self._inbox(unavailable)
        for method in (offline.accept, offline.read):
            with self.assertRaises(ConnectionError):
                await method(*self.args)
        await self.sender.set_route(ROUTE, allowed=False)
        await self.sender.set_route(ROUTE, allowed=True)
        for method in (self.inbox.accept, self.inbox.read):
            with self.assertRaises((PermissionError, ValueError)):
                await method(*self.args)
        await self.backend.kernel.forget(ForgetRequest(
            self.scope, memory_ids=(self.event.event_id,), mode=ForgetMode.ERASE))
        with self.assertRaises((PermissionError, ValueError)):
            await self.inbox.read(*self.args)
        self.assertEqual(len(self._rows()), 1)

    async def test_revoke_between_receiver_commit_and_ack(self):
        calls = 0
        async def live(*args):
            nonlocal calls
            calls += 1
            if calls == 2:
                await self.sender.set_route(ROUTE, allowed=False)
            return await self.sender.read(*args)
        inbox = self._inbox(live)
        with self.assertRaises((PermissionError, ValueError)):
            await inbox.accept(*self.args)
        self.assertEqual(len(self._rows()), 1)
        with self.assertRaises((PermissionError, ValueError)):
            await self.inbox.read(*self.args)

    async def test_wrong_recipient_is_denied_before_live_lookup(self):
        async def never(*args):
            self.fail("untrusted route should not reach authority")
        inbox = self._inbox(never)
        with self.assertRaises(PermissionError):
            await inbox.accept(self.ticket, self.contract, replace(ROUTE, recipient="other"))

    async def test_sender_restore_reissue_cannot_create_second_business_receipt(self):
        await self.inbox.accept(*self.args)
        original = self._rows()
        restored, ledger, sender = await self._open("backup.db")
        pins, streams = {}, {}
        options = dict(authority_id="host", secret=b"x"*32, actor="operator")
        for scope in (self.scope, MemoryScope(self.scope.tenant_id)):
            stream = io.BytesIO()
            pins[scope] = await PurgeRestore(
                self.backend.repository, scope, **options).export_stream(stream)
            streams[scope] = stream.getvalue()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="receiver-test-restore")
        await gate.begin(restored.repository)
        restored.kernel.restore_readiness = gate
        for scope, body in streams.items():
            await gate.replay(PurgeRestore(restored.repository, scope, **options),
                              io.BytesIO(body), reason="receipt test restore")
        await gate.complete(restored.repository)
        await self._grant(ledger, sender)
        fresh_ticket = await self._accept_sender(ledger, sender)
        fresh = (fresh_ticket, self.contract, ROUTE)
        self.assertNotEqual((await sender.read(*fresh)).proof_sha256, original[0][1])
        receiver = self._inbox(sender.read)
        for method in (receiver.accept, receiver.read):
            with self.assertRaises((PermissionError, ValueError)):
                await method(*self.args)
            with self.assertRaises(PermissionError):
                await method(*fresh)
        self.assertEqual(self._rows(), original)

    def _backup(self, source, target):
        with closing(sqlite3.connect(self.home / source)) as src, closing(
                sqlite3.connect(self.home / target)) as dst:
            src.backup(dst)

    async def test_receiver_rollback_blocks_fresh_accept_and_read_until_recovered(self):
        self._backup("receiver.db", "empty.db")
        await self.inbox.accept(*self.args)
        self._backup("receiver.db", "current.db")
        self._backup("empty.db", "receiver.db")
        reopened = self._inbox()
        for method in (reopened.accept, reopened.read):
            with self.assertRaises(PermissionError):
                await method(*self.args)
        self.assertEqual(self._rows(), [])
        self._backup("current.db", "receiver.db")
        self.assertEqual(await reopened.accept(*self.args), "already_accepted")
        self.assertEqual((await reopened.read(*self.args)).count, 1)

    async def test_stale_or_missing_checkpoint_never_recreated(self):
        self._backup("host-checkpoint.db", "old-pin.db")
        await self.inbox.accept(*self.args)
        self._backup("old-pin.db", "host-checkpoint.db")
        for missing in (False, True):
            if missing:
                (self.home / "host-checkpoint.db").unlink()
            for method in (self.inbox.accept, self.inbox.read):
                with self.assertRaises(PermissionError):
                    await method(*self.args)
        self.assertFalse((self.home / "host-checkpoint.db").exists())
        self.assertEqual(len(self._rows()), 1)

    async def test_checkpoint_write_failure_rolls_back_receipt(self):
        with closing(sqlite3.connect(self.home / "host-checkpoint.db")) as db:
            db.execute("CREATE TRIGGER fail BEFORE UPDATE ON census_receiver_store "
                       "BEGIN SELECT RAISE(ABORT, 'checkpoint unavailable'); END")
        with self.assertRaises(PermissionError):
            await self.inbox.accept(*self.args)
        self.assertEqual(self._rows(), [])
        with closing(sqlite3.connect(self.home / "host-checkpoint.db")) as db:
            db.execute("DROP TRIGGER fail")
        self.assertEqual(await self.inbox.accept(*self.args), "accepted")

    async def test_wal_not_silently_enabled_for_multi_file_commit(self):
        with closing(sqlite3.connect(self.home / "host-checkpoint.db")) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
        with self.assertRaises(PermissionError):
            await self.inbox.accept(*self.args)
        self.assertEqual(self._rows(), [])

    async def test_receiver_restore_during_live_lookup_blocks_ack_and_read(self):
        self._backup("receiver.db", "empty.db")
        await self.inbox.accept(*self.args)
        self._backup("receiver.db", "current.db")
        calls = 0

        async def restore_during_live(*args):
            nonlocal calls
            calls += 1
            summary = await self.sender.read(*args)
            if calls >= 2:
                self._backup("empty.db", "receiver.db")
            return summary

        inbox = self._inbox(restore_during_live)
        with self.assertRaises(PermissionError):
            await inbox.accept(*self.args)
        self._backup("current.db", "receiver.db")
        with self.assertRaises(PermissionError):
            await inbox.read(*self.args)

    async def test_independent_generation_reuse_cannot_swap_equal_height_checkpoint(self):
        await self.inbox.accept(*self.args)
        other = SQLiteCensusReceiptInbox(
            self.home / "other.db", checkpoint_path=self.home / "other-pin.db",
            anchor_path=self.home / "host" / "other.db",
            authority_id="trusted-sender", scope=self.scope,
            recipient=ROUTE.recipient, generation="receiver-generation-1",
            live_read=self.sender.read)
        other.provision_new()
        await other.accept(*self.args)
        self._backup("other-pin.db", "host-checkpoint.db")
        for method in (self.inbox.accept, self.inbox.read):
            with self.assertRaises(PermissionError):
                await method(*self.args)

    async def test_partial_receiver_restore_cannot_remint_business_receipt(self):
        await self.inbox.accept(*self.args)
        # Restore just the older receipt table, leaving the generation intact.
        with closing(sqlite3.connect(self.home / "receiver.db")) as db:
            db.execute("DELETE FROM census_receiver_receipts")
            db.commit()
        reopened = self._inbox()
        with self.assertRaises(PermissionError):
            await reopened.accept(*self.args)
        self.assertEqual(self._rows(), [])

    async def test_changed_request_key_cannot_escape_checkpoint(self):
        await self.inbox.accept(*self.args)
        with closing(sqlite3.connect(self.home / "receiver.db")) as db:
            db.execute("UPDATE census_receiver_receipts SET request_key=?", ("a"*64,))
            db.commit()
        with self.assertRaises(PermissionError):
            await self._inbox().accept(*self.args)
        self.assertEqual(len(self._rows()), 1)

    async def test_missing_host_pin_blocks_read_and_retry(self):
        await self.inbox.accept(*self.args)
        with closing(sqlite3.connect(self.home / "host-checkpoint.db")) as db:
            db.execute("DELETE FROM census_receiver_pins")
            db.commit()
        reopened = self._inbox()
        for method in (reopened.read, reopened.accept):
            with self.assertRaises(PermissionError):
                await method(*self.args)
        self.assertEqual(len(self._rows()), 1)

    async def test_silently_skipped_anchor_pin_rolls_back_headers_and_receipt(self):
        with closing(sqlite3.connect(self.home / "host" / "anchor.db")) as db:
            db.execute("CREATE TRIGGER skip BEFORE INSERT ON census_receiver_pins "
                       "BEGIN SELECT RAISE(IGNORE); END")
        with self.assertRaises(PermissionError):
            await self.inbox.accept(*self.args)
        self.assertEqual(self._rows(), [])
        for name in ("host-checkpoint.db", "receiver.db", "host/anchor.db"):
            with closing(sqlite3.connect(self.home / name)) as db:
                self.assertEqual(db.execute("SELECT sequence FROM census_receiver_store").fetchall(),
                                 [(0,)])
        with closing(sqlite3.connect(self.home / "host" / "anchor.db")) as db:
            db.execute("DROP TRIGGER skip")
        self.assertEqual(await self.inbox.accept(*self.args), "accepted")

    async def _run_crash(self, *, before_commit):
        worker = multiprocessing.get_context("spawn").Process(
            target=_crash_receiver, args=(self.home, self.ticket, self.contract, before_commit))
        worker.start()
        try:
            await asyncio.to_thread(worker.join, 30)
            self.assertEqual(worker.exitcode, 41 if before_commit else 42)
        finally:
            self._close_worker(worker)

    def _close_worker(self, worker):
        if worker.is_alive():
            worker.terminate()
            worker.join()
        worker.close()

    async def test_process_exit_before_commit_leaves_no_half_receipt(self):
        await self._run_crash(before_commit=True)
        reopened = self._inbox()
        with self.assertRaises(PermissionError):
            await reopened.read(*self.args)
        self.assertEqual(await reopened.accept(*self.args), "accepted")
        self.assertEqual((await reopened.read(*self.args)).count, 1)

    async def test_process_exit_after_commit_deduplicates_retry(self):
        await self._run_crash(before_commit=False)
        reopened = self._inbox()
        self.assertEqual(await reopened.accept(*self.args), "already_accepted")
        self.assertEqual((await reopened.read(*self.args)).count, 1)
        self.assertEqual(len(self._rows()), 1)

    async def test_revoke_after_process_exit_blocks_lost_ack_retry(self):
        await self._run_crash(before_commit=False)
        await self.sender.set_route(ROUTE, allowed=False)
        await self.sender.set_route(ROUTE, allowed=True)
        reopened = self._inbox()
        for method in (reopened.accept, reopened.read):
            with self.assertRaises((PermissionError, ValueError)):
                await method(*self.args)
        self.assertEqual(len(self._rows()), 1)

    async def test_erase_alone_after_process_exit_blocks_lost_ack_retry(self):
        await self._run_crash(before_commit=False)
        self.assertEqual((await self._inbox().read(*self.args)).count, 1)
        # Keep the role grant unchanged to isolate the source-erasure guard.
        await self.backend.kernel.forget(ForgetRequest(
            self.scope, memory_ids=(self.event.event_id,), mode=ForgetMode.ERASE))
        reopened = self._inbox()
        for method in (reopened.accept, reopened.read):
            with self.assertRaises((PermissionError, ValueError)):
                await method(*self.args)
        self.assertEqual(len(self._rows()), 1)

    async def test_pair_restore_after_lost_ack_cannot_restart_request(self):
        files = ("receiver.db", "host-checkpoint.db")
        for name in files:
            self._backup(name, "old-" + name)
        await self._run_crash(before_commit=False)
        for name in files:
            self._backup(name, "current-" + name)
            self._backup("old-" + name, name)
        reopened = self._inbox()
        for method in (reopened.accept, reopened.read):
            with self.assertRaises(PermissionError):
                await method(*self.args)
        self.assertEqual(self._rows(), [])
        for name in files:
            self._backup("current-" + name, name)
        self.assertEqual(await reopened.accept(*self.args), "already_accepted")
        self.assertEqual((await reopened.read(*self.args)).count, 1)

    async def test_pair_table_restore_cannot_bypass_current_headers(self):
        await self.inbox.accept(*self.args)
        for path, table in (("receiver.db", "census_receiver_receipts"),
                            ("host-checkpoint.db", "census_receiver_pins")):
            with closing(sqlite3.connect(self.home / path)) as db:
                db.execute(f"DELETE FROM {table}")
                db.commit()
        with self.assertRaises(PermissionError):
            await self._inbox().accept(*self.args)
        self.assertEqual(self._rows(), [])

    async def test_missing_anchor_is_not_reconstructed_from_matching_pair(self):
        await self.inbox.accept(*self.args)
        anchor = self.home / "host" / "anchor.db"
        anchor.unlink()
        reopened = self._inbox()
        for operation in (reopened.accept, reopened.read):
            with self.assertRaises(PermissionError):
                await operation(*self.args)
        self.assertFalse(anchor.exists())
        self.assertEqual(len(self._rows()), 1)

    async def test_three_table_partial_restore_rejects_reopened_accept(self):
        await self.inbox.accept(*self.args)
        for path, table in (("receiver.db", "census_receiver_receipts"),
                            ("host-checkpoint.db", "census_receiver_pins"),
                            ("host/anchor.db", "census_receiver_pins")):
            with closing(sqlite3.connect(self.home / path)) as db:
                db.execute(f"DELETE FROM {table}")
                db.commit()
        reopened = self._inbox()
        for method in (reopened.accept, reopened.read):
            with self.assertRaises(PermissionError):
                await method(*self.args)
        self.assertEqual(self._rows(), [])
        with self.assertRaises(PermissionError):
            self.inbox.audit_recovery()
        with self.assertRaises(PermissionError):
            await self.inbox.accept(*self.args)

    async def test_recovery_audit_checks_unrelated_key_not_just_requested_receipt(self):
        await self.inbox.accept(*self.args)
        self.assertEqual(self.inbox.audit_recovery(), 1)
        with closing(sqlite3.connect(self.home / "host-checkpoint.db")) as db:
            db.execute("UPDATE census_receiver_pins SET request_key=?", ("f"*64,))
            db.commit()
        with self.assertRaises(PermissionError):
            self.inbox.audit_recovery()
        with self.assertRaises(PermissionError):
            await self._inbox().accept(*self.args)

    async def test_recovery_audit_rechecks_after_restoring_consistent_tables(self):
        self.assertEqual(self.inbox.audit_recovery(), 0)
        await self.inbox.accept(*self.args)
        self._backup("receiver.db", "current.db")
        with closing(sqlite3.connect(self.home / "receiver.db")) as db:
            db.execute("DELETE FROM census_receiver_receipts")
            db.commit()
        with self.assertRaises(PermissionError):
            self.inbox.audit_recovery()
        self._backup("current.db", "receiver.db")
        self.assertEqual(self.inbox.audit_recovery(), 1)
        self.assertEqual(await self.inbox.accept(*self.args), "already_accepted")

    async def test_restore_with_duplicate_rows_cannot_hide_an_unrelated_missing_key(self):
        await self.inbox.accept(*self.args)
        self.contract = replace(self.contract, query=replace(
            self.contract.query, request_id="business-2"))
        ticket = await self._accept_sender(self.ledger, self.sender)
        await self.inbox.accept(ticket, self.contract, ROUTE)
        self.assertEqual(self.inbox.audit_recovery(), 2)
        # A table-only export/import dropped the primary key and duplicated
        # the first row. The total and every surviving binding still match.
        with closing(sqlite3.connect(self.home / "receiver.db")) as db:
            db.execute("ALTER TABLE census_receiver_receipts RENAME TO old_receipts")
            db.execute("CREATE TABLE census_receiver_receipts AS "
                       "SELECT * FROM old_receipts ORDER BY rowid LIMIT 1")
            db.execute("INSERT INTO census_receiver_receipts SELECT * FROM census_receiver_receipts")
            db.commit()
        with self.assertRaises(PermissionError):
            self.inbox.audit_recovery()
        with self.assertRaises(PermissionError):
            await self._inbox().read(*self.args)

    async def test_restore_rejects_trailing_data_after_nul_in_digest(self):
        await self.inbox.accept(*self.args)
        for path, table in (("receiver.db", "census_receiver_receipts"),
                            ("host-checkpoint.db", "census_receiver_pins"),
                            ("host/anchor.db", "census_receiver_pins")):
            with closing(sqlite3.connect(self.home / path)) as db:
                db.execute(f"UPDATE {table} SET request_key=request_key || ?", ("\0suffix",))
                db.commit()
        with self.assertRaises(PermissionError):
            self.inbox.audit_recovery()
        with self.assertRaises(PermissionError):
            await self._inbox().accept(*self.args)

    async def test_live_inbox_rejects_all_files_rolled_back_after_lost_ack(self):
        files = ("receiver.db", "host-checkpoint.db", "host/anchor.db")
        for i, name in enumerate(files):
            self._backup(name, f"before-{i}")
        record = self.inbox._record

        def lose_ack(*args):
            record(*args)
            raise ConnectionError("ACK unavailable")

        with patch.object(self.inbox, "_record", lose_ack):
            with self.assertRaises(ConnectionError):
                await self.inbox.accept(*self.args)
        for i, name in enumerate(files):
            self._backup(name, f"after-{i}")
            self._backup(f"before-{i}", name)
        with self.assertRaises(PermissionError):
            self.inbox.audit_recovery()
        with self.assertRaises(PermissionError):
            await self.inbox.accept(*self.args)
        self.assertEqual(self._rows(), [])
        for i, name in enumerate(files):
            self._backup(f"after-{i}", name)
        self.assertEqual(self.inbox.audit_recovery(), 1)
        self.assertEqual(await self.inbox.accept(*self.args), "already_accepted")

    async def test_audited_inbox_rejects_same_height_replacement(self):
        await self.inbox.accept(*self.args)
        observer = self._inbox()
        self.assertEqual(observer.audit_recovery(), 1)
        other = SQLiteCensusReceiptInbox(
            self.home / "other.db", checkpoint_path=self.home / "other-pin.db",
            anchor_path=self.home / "host" / "other.db", authority_id="trusted-sender",
            scope=self.scope, recipient=ROUTE.recipient, generation="receiver-generation-1",
            live_read=self.sender.read)
        other.provision_new()
        await other.accept(*self.args)
        for src, dst in zip(other._paths, observer._paths, strict=True):
            self._backup(src, dst)
        with self.assertRaises(PermissionError):
            observer.audit_recovery()
        with self.assertRaises(PermissionError):
            await observer.read(*self.args)

    async def test_concurrent_distinct_requests_advance_live_commit_twice(self):
        self.contract = replace(self.contract, query=replace(
            self.contract.query, request_id="business-2"))
        ticket = await self._accept_sender(self.ledger, self.sender)
        other = (ticket, self.contract, ROUTE)
        results = await asyncio.gather(self.inbox.accept(*self.args), self.inbox.accept(*other))
        self.assertEqual(results, ["accepted", "accepted"])
        self.assertEqual(self.inbox.audit_recovery(), 2)
        self.assertEqual(await self.inbox.accept(*self.args), "already_accepted")
        self.assertEqual(await self.inbox.accept(*other), "already_accepted")


    def _external_inbox(self, live_read=None, *, factory=ExternallyAnchoredCensusReceiptInbox):
        return factory(
            self.home / "external-receiver.db",
            checkpoint_path=self.home / "external-checkpoint.db",
            anchor_path=self.home / "host" / "external-anchor.db",
            authority_id="trusted-sender", scope=self.scope, recipient=ROUTE.recipient,
            generation="external-generation-1", live_read=live_read or self.sender.read,
            recovery_authority_id="independent-host",
            recovery_authority=_TestReceiptAuthority(self.home / "authority.db"))

    async def test_cutover_rejects_stale_source_authority_before_export(self):
        receiver = self._external_inbox()
        receiver.provision_new()
        self._backup("authority.db", "before-accept")
        self.assertEqual(await receiver.accept(*self.args), "accepted")
        self._backup("authority.db", "after-accept")

        # Even a fresh operator process can see that the active receiver
        # acknowledged a request missing on the proposed source primary.
        self._backup("before-accept", "authority.db")
        with self.assertRaises(PermissionError):
            self._external_inbox().cutover_checkpoint()
        self._backup("after-accept", "authority.db")
        self.assertEqual(receiver.cutover_checkpoint(), self._external_inbox().cutover_checkpoint())
        self.assertEqual(await receiver.accept(*self.args), "already_accepted")

    async def test_cutover_rejects_source_history_mismatch_at_equal_head(self):
        inbox = self._external_inbox()
        inbox.provision_new()
        await inbox.accept(*self.args)
        entry, = inbox._snapshot().entries
        changed = "f" * 64 if entry.proof != "f" * 64 else "e" * 64
        with closing(sqlite3.connect(self.home / "authority.db")) as db, db:
            db.execute("UPDATE log SET proof=?", (changed,))
        with self.assertRaises(PermissionError):
            inbox.cutover_checkpoint()

    async def test_cutover_export_requires_intact_local_pins(self):
        inbox = self._external_inbox()
        inbox.provision_new()
        await inbox.accept(*self.args)
        with closing(sqlite3.connect(inbox._paths[1])) as db, db:
            db.execute("DELETE FROM census_receiver_pins")
        with self.assertRaises(PermissionError):
            inbox.cutover_checkpoint()
        with closing(sqlite3.connect(inbox._paths[1])) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM census_receiver_pins").fetchone(), (0,))

    async def test_cutover_observer_remembers_the_exported_receiver_head(self):
        inbox = self._external_inbox()
        inbox.provision_new()
        paths = (*inbox._paths, self.home / "authority.db")
        for i, path in enumerate(paths):
            self._backup(path, f"old-{i}")
        await self._external_inbox().accept(*self.args)
        inbox.cutover_checkpoint()
        for i, path in enumerate(paths):
            self._backup(f"old-{i}", path)
        with self.assertRaises(PermissionError):
            inbox.cutover_checkpoint()

    async def test_cutover_keeps_authority_only_suffix_after_lost_ack(self):
        receiver = self._external_inbox()
        receiver.provision_new()
        self._backup("authority.db", "old")
        authority = receiver._recovery_authority
        append = authority.append

        def lost_ack(*args):
            append(*args)
            raise PermissionError("lost authority acknowledgement")

        with patch.object(authority, "append", lost_ack):
            with self.assertRaises(PermissionError):
                await receiver.accept(*self.args)
        current = receiver.cutover_checkpoint()
        self._backup("authority.db", "current")
        # No local receipt yet. Only the previous export observed this suffix.
        self._backup("old", "authority.db")
        with self.assertRaises(PermissionError):
            receiver.cutover_checkpoint()
        with self.assertRaises(PermissionError):
            await receiver.accept(*self.args)
        self._backup("current", "authority.db")
        self.assertEqual(receiver.audit_recovery(), 1)
        self.assertEqual(receiver.cutover_checkpoint(), current)
        self.assertEqual(await receiver.accept(*self.args), "already_accepted")

    async def test_restart_floor_requires_ancestry_but_allows_advancement(self):
        from functools import partial

        receiver = self._external_inbox()
        receiver.provision_new()
        initial = receiver.cutover_floor()
        self.assertEqual(initial, (0, receiver.cutover_checkpoint()))
        await receiver.accept(*self.args)
        latest = receiver.cutover_floor()
        self.assertEqual(latest, (1, receiver.cutover_checkpoint()))

        def reopen(pin):
            return self._external_inbox(factory=partial(
                ExternallyAnchoredCensusReceiptInbox.at_authority_floor, floor=pin))

        self.assertEqual(reopen(initial).cutover_floor(), latest)
        self.assertEqual(await reopen(latest).accept(*self.args), "already_accepted")
        for invalid in (None, [1, latest[1]], (True, latest[1]), (-1, latest[1]), (1, "bad")):
            with self.assertRaises(ValueError):
                reopen(invalid)
        for wrong in ((1, initial[1]), (0, latest[1]), (2, latest[1])):
            with self.assertRaises(PermissionError):
                reopen(wrong).audit_recovery()
        with self.assertRaises(PermissionError):
            reopen(initial).provision_new()

    async def test_restart_floor_rejects_coordinated_restore_before_serving(self):
        from functools import partial

        receiver = self._external_inbox()
        receiver.provision_new()
        paths = (*receiver._paths, self.home / "authority.db")
        for i, path in enumerate(paths):
            self._backup(path, f"before-{i}")
        await receiver.accept(*self.args)
        floor = receiver.cutover_floor()
        self._backup("authority.db", "current-authority")
        for i, path in enumerate(paths):
            self._backup(f"before-{i}", path)
        open_pinned = partial(ExternallyAnchoredCensusReceiptInbox.at_authority_floor, floor=floor)
        fresh = self._external_inbox(factory=open_pinned)
        for operation in (fresh.cutover_floor, fresh.audit_recovery):
            with self.assertRaises(PermissionError):
                operation()
        for operation in (fresh.read, fresh.accept):
            with self.assertRaises(PermissionError):
                await operation(*self.args)
        self._backup("current-authority", "authority.db")
        self.assertEqual(fresh.audit_recovery(), 1)
        self.assertEqual(await fresh.accept(*self.args), "already_accepted")

    async def test_cutover_checks_host_checkpoint_even_when_all_backups_agree(self):
        from functools import partial

        original = self._external_inbox()
        original.provision_new()
        before = original.cutover_checkpoint()
        paths = (*original._paths, self.home / "authority.db")
        for i, path in enumerate(paths):
            self._backup(path, f"before-{i}")
        self.assertEqual(await original.accept(*self.args), "accepted")
        checkpoint = original.cutover_checkpoint()
        self.assertNotEqual(before, checkpoint)
        self._backup(paths[-1], "latest-authority")
        for i, path in enumerate(paths):
            self._backup(f"before-{i}", path)

        open_restored = ExternallyAnchoredCensusReceiptInbox.open_after_cutover
        for expected in (None, "", checkpoint):
            with self.assertRaises(PermissionError):
                self._external_inbox(factory=partial(open_restored, checkpoint=expected))
        self._backup("latest-authority", paths[-1])
        with self.assertRaises(PermissionError):
            self._external_inbox(factory=partial(open_restored, checkpoint=before))
        with closing(sqlite3.connect(paths[0])) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM census_receiver_receipts").fetchone(), (0,))
        fresh = self._external_inbox(factory=partial(open_restored, checkpoint=checkpoint))
        self.assertEqual(await fresh.accept(*self.args), "already_accepted")
        self.assertEqual((await fresh.read(*self.args)).count, 1)
        await self.sender.set_route(ROUTE, allowed=False)
        with self.assertRaises((PermissionError, ValueError)):
            await fresh.read(*self.args)

    async def test_external_authority_replays_all_three_rolled_back_stores(self):
        inbox = self._external_inbox()
        inbox.provision_new()
        for i, path in enumerate(inbox._paths):
            self._backup(path, f"external-before-{i}")
        self.assertEqual(await inbox.accept(*self.args), "accepted")
        for i, path in enumerate(inbox._paths):
            self._backup(f"external-before-{i}", path)
        fresh = self._external_inbox()
        for operation in (fresh.accept, fresh.read):
            with self.assertRaises(PermissionError):
                await operation(*self.args)
        self.assertEqual(fresh.audit_recovery(), 1)
        self.assertEqual(await fresh.accept(*self.args), "already_accepted")
        self.assertEqual((await fresh.read(*self.args)).count, 1)
        await self.sender.set_route(ROUTE, allowed=False)
        with self.assertRaises((PermissionError, ValueError)):
            await fresh.read(*self.args)

    async def test_external_commit_local_failure_is_recovered_not_accepted_twice(self):
        inbox = self._external_inbox()
        inbox.provision_new()
        with closing(sqlite3.connect(inbox._paths[1])) as db, db:
            db.execute("CREATE TRIGGER fail BEFORE UPDATE ON census_receiver_store "
                       "BEGIN SELECT RAISE(ABORT, 'local failure after authority commit'); END")
        with self.assertRaises(PermissionError):
            await inbox.accept(*self.args)
        self.assertEqual(inbox._read_authority()[0][0], 1)
        # A durable authority-only suffix must be pinned without local replay.
        checkpoint = inbox.cutover_checkpoint()
        with closing(sqlite3.connect(inbox._paths[0])) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM census_receiver_receipts").fetchone(), (0,))
        with closing(sqlite3.connect(inbox._paths[1])) as db, db:
            db.execute("DROP TRIGGER fail")
        fresh = self._external_inbox()
        with self.assertRaises(PermissionError):
            await fresh.accept(*self.args)
        self.assertEqual(fresh.audit_recovery(), 1)
        self.assertEqual(fresh.cutover_checkpoint(), checkpoint)
        self.assertEqual(await fresh.accept(*self.args), "already_accepted")

    async def test_external_replay_verifies_written_proofs_before_commit(self):
        inbox = self._external_inbox()
        inbox.provision_new()
        for i, path in enumerate(inbox._paths):
            self._backup(path, f"prefix-{i}")
        self.assertEqual(await inbox.accept(*self.args), "accepted")
        entry, = inbox._snapshot().entries
        wrong = "b" * 64 if entry.proof == "a" * 64 else "a" * 64
        # A common restore transformation can leave all three local copies
        # equal, well-formed and at the right height, with the wrong proof.
        tables = ("census_receiver_receipts", "census_receiver_pins", "census_receiver_pins")
        for i, (path, table) in enumerate(zip(inbox._paths, tables, strict=True)):
            self._backup(f"prefix-{i}", path)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(f"CREATE TRIGGER rewrite AFTER INSERT ON {table} BEGIN "
                           f"UPDATE {table} SET binding='{wrong}' WHERE request_key=NEW.request_key; END")
        fresh = self._external_inbox()
        with self.assertRaises(PermissionError):
            fresh.audit_recovery()
        for path, table in zip(fresh._paths, tables, strict=True):
            with closing(sqlite3.connect(path)) as db, db:
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone(), (0,))
                self.assertEqual(db.execute("SELECT sequence FROM census_receiver_store").fetchone(), (0,))
                db.execute("DROP TRIGGER rewrite")
        self.assertEqual(fresh.audit_recovery(), 1)
        self.assertEqual(await fresh.accept(*self.args), "already_accepted")
        self.assertEqual((await fresh.read(*self.args)).proof_sha256, entry.proof)


    async def test_external_same_header_rewrite_is_not_a_valid_prefix(self):
        inbox = self._external_inbox()
        inbox.provision_new()
        await inbox.accept(*self.args)
        for i, path in enumerate(inbox._paths):
            table = "census_receiver_pins" if i else "census_receiver_receipts"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(f"UPDATE {table} SET binding=?", ("f" * 64,))
        fresh = self._external_inbox()
        for method in (fresh.accept, fresh.read):
            with self.assertRaises(PermissionError):
                await method(*self.args)
        with self.assertRaises(PermissionError):
            fresh.audit_recovery()

    async def test_external_higher_unrelated_head_is_not_a_valid_prefix(self):
        inbox = self._external_inbox()
        inbox.provision_new()
        await inbox.accept(*self.args)
        for i, path in enumerate(inbox._paths):
            table = "census_receiver_pins" if i else "census_receiver_receipts"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(f"INSERT INTO {table} VALUES(?,?)", ("a" * 64, "b" * 64))
                db.execute("UPDATE census_receiver_store SET sequence=2, nonce=?", ("c" * 64,))
        fresh = self._external_inbox()
        with self.assertRaises(PermissionError):
            fresh.audit_recovery()
        with self.assertRaises(PermissionError):
            await fresh.read(*self.args)

    async def test_missing_external_authority_and_legacy_bypass_fail_closed(self):
        inbox = self._external_inbox()
        inbox.provision_new()
        await inbox.accept(*self.args)
        legacy = SQLiteCensusReceiptInbox(inbox._paths[0], checkpoint_path=inbox._paths[1],
            anchor_path=inbox._paths[2], authority_id="trusted-sender", scope=self.scope,
            recipient=ROUTE.recipient, generation="external-generation-1", live_read=self.sender.read)
        with self.assertRaises(PermissionError):
            await legacy.read(*self.args)
        (self.home / "authority.db").unlink()
        fresh = self._external_inbox()
        for operation in (fresh.accept, fresh.read):
            with self.assertRaises(PermissionError):
                await operation(*self.args)
        with self.assertRaises(PermissionError):
            fresh.audit_recovery()
        self.assertFalse((self.home / "authority.db").exists())

    def _postgres_receipt_authority(self):
        # The PG service is outside all three SQLite files. Never test against
        # a non-test database or remove a schema supplied by the environment.
        from urllib.parse import urlsplit, unquote
        from uuid import uuid4

        dsn = os.getenv("AGENT_MEMORY_TEST_POSTGRES_DSN", "").strip()
        if not dsn:
            self.skipTest("AGENT_MEMORY_TEST_POSTGRES_DSN is not configured")
        parsed = urlsplit(dsn)
        self.assertIn(parsed.scheme, ("postgres", "postgresql"))
        self.assertIn("test", unquote(parsed.path.lstrip("/")).casefold())
        import psycopg
        from psycopg import sql
        from agent_memory_postgres.receipt_authority import PostgresReceiptAuthority

        schema = "receipt_test_" + uuid4().hex
        with psycopg.connect(dsn) as db:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))

        def cleanup():
            with psycopg.connect(dsn) as db:
                db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

        self.addCleanup(cleanup)
        authority = PostgresReceiptAuthority(dsn, schema=schema)
        authority.install()
        return authority

    async def test_postgres_authority_cas_race_binding_and_unique_key(self):
        authority = self._postgres_receipt_authority()
        binding, genesis = "a"*64, "b"*64
        authority.initialize(binding, genesis)
        with self.assertRaises(PermissionError):
            authority.initialize(binding, genesis)
        with self.assertRaises(PermissionError):
            authority.read("f"*64, None)
        first = ReceiptAuthorityEntry("c"*64, "1"*64, "2"*64)
        second = ReceiptAuthorityEntry("d"*64, "3"*64, "4"*64)

        async def attempt(entry):
            try:
                return await asyncio.to_thread(authority.append, binding, (0, genesis), entry)
            except PermissionError:
                return None

        results = await asyncio.gather(attempt(first), attempt(second))
        self.assertEqual(sum(result is not None for result in results), 1)
        winner, loser = (first, second) if results[0] is not None else (second, first)
        head = (1, winner.nonce)
        self.assertEqual(authority.read(binding, winner.request_key), (head, winner.proof))
        with self.assertRaises(PermissionError):
            authority.append(binding, head, replace(loser, request_key=winner.request_key))
        self.assertEqual(authority.read(binding, loser.request_key), (head, None))
        self.assertEqual(authority.append(binding, head, loser), (2, loser.nonce))
        self.assertEqual(authority.snapshot(binding),
                         ReceiptAuthoritySnapshot(genesis, (winner, loser)))

    async def test_postgres_authority_lost_ack_rollback_replay_and_revocation(self):
        authority = self._postgres_receipt_authority()

        from functools import partial

        def receiver(factory=ExternallyAnchoredCensusReceiptInbox, *, primary=authority):
            return factory(
                self.home / "pg-receiver.db",
                checkpoint_path=self.home / "pg-checkpoint.db",
                anchor_path=self.home / "host" / "pg-anchor.db",
                authority_id="trusted-sender", scope=self.scope, recipient=ROUTE.recipient,
                generation="pg-generation-1", live_read=self.sender.read,
                recovery_authority_id="independent-pg-host", recovery_authority=primary)

        inbox = receiver()
        inbox.provision_new()
        empty = inbox.cutover_checkpoint()
        # Model a separately restored initial backup with the very same
        # binding and genesis. Never modify the active primary to simulate lag.
        lagging = self._postgres_receipt_authority()
        lagging.initialize(inbox._store_binding, inbox._snapshot().genesis)
        self.assertEqual(receiver(primary=lagging).cutover_checkpoint(), empty)
        for i, path in enumerate(inbox._paths):
            self._backup(path, f"pg-before-{i}")
        append = authority.append

        def lost_ack(*args):
            append(*args)
            raise PermissionError("simulated lost authority commit acknowledgement")

        with patch.object(authority, "append", lost_ack):
            with self.assertRaises(PermissionError):
                await inbox.accept(*self.args)
        self.assertEqual(inbox._read_authority()[0][0], 1)
        current = inbox.cutover_checkpoint()
        floor = inbox.cutover_floor()
        self.assertEqual(floor, (1, current))
        reopen = partial(ExternallyAnchoredCensusReceiptInbox.at_authority_floor, floor=floor)
        # Local copies and lagging PG still agree after the acknowledgement loss.
        with self.assertRaises(PermissionError):
            receiver(reopen, primary=lagging).cutover_checkpoint()
        self.assertEqual(receiver(reopen).audit_recovery(), 1)
        self.assertEqual(inbox.cutover_checkpoint(), current)
        with self.assertRaises(PermissionError):
            receiver(primary=lagging).cutover_checkpoint()
        for i, path in enumerate(inbox._paths):
            self._backup(f"pg-before-{i}", path)
        fresh = receiver()
        with self.assertRaises(PermissionError):
            await fresh.accept(*self.args)
        resume = ExternallyAnchoredCensusReceiptInbox.open_after_cutover
        with self.assertRaises(PermissionError):
            receiver(partial(resume, checkpoint=empty))
        fresh = receiver(partial(resume, checkpoint=current))
        self.assertEqual(fresh.audit_recovery(), 1)
        self.assertEqual(await fresh.accept(*self.args), "already_accepted")
        await self.sender.set_route(ROUTE, allowed=False)
        with self.assertRaises((PermissionError, ValueError)):
            await fresh.read(*self.args)


    async def test_postgres_authority_terminated_session_fails_closed(self):
        # Terminate only this test's own PG backend, not the shared CI service.
        # This is real server-side connection loss before commit, not a mocked
        # psycopg exception or a claim about a network partition after commit.
        from contextlib import contextmanager
        import psycopg

        authority = self._postgres_receipt_authority()

        def receiver():
            return ExternallyAnchoredCensusReceiptInbox(
                self.home / "pg-kill-receiver.db",
                checkpoint_path=self.home / "pg-kill-checkpoint.db",
                anchor_path=self.home / "host" / "pg-kill-anchor.db",
                authority_id="trusted-sender", scope=self.scope, recipient=ROUTE.recipient,
                generation="pg-kill-generation-1", live_read=self.sender.read,
                recovery_authority_id="independent-pg-host", recovery_authority=authority)

        inbox = receiver()
        inbox.provision_new()
        transaction = authority._transaction

        @contextmanager
        def terminated_transaction():
            with transaction() as db:
                yield db
                # A separate authenticated connection terminates the current
                # transaction's actual backend after its SQL has executed.
                with psycopg.connect(authority._dsn) as control:
                    self.assertTrue(control.execute(
                        "SELECT pg_terminate_backend(%s, 5000)",
                        (db.info.backend_pid,)).fetchone()[0])
                # Observe the real connection failure before the transaction
                # manager can commit or return a successful acknowledgement.
                db.execute("SELECT 1")

        append = authority.append

        def interrupted_append(*args):
            with patch.object(authority, "_transaction", terminated_transaction):
                return append(*args)

        with patch.object(authority, "append", interrupted_append):
            with self.assertRaises(PermissionError):
                await inbox.accept(*self.args)
        self.assertEqual(inbox._read_authority()[0][0], 0)
        with closing(sqlite3.connect(inbox._paths[0])) as db:
            self.assertEqual(db.execute(
                "SELECT count(*) FROM census_receiver_receipts").fetchone(), (0,))

        fresh = receiver()
        self.assertEqual(fresh.audit_recovery(), 0)
        self.assertEqual(await fresh.accept(*self.args), "accepted")
        self.assertEqual(await fresh.accept(*self.args), "already_accepted")
        self.assertEqual(fresh._read_authority()[0][0], 1)
        # A previously accepted request cannot be confirmed using local
        # state when the current authority read loses its connection.
        with patch.object(authority, "_transaction", terminated_transaction):
            for operation in (fresh.read, fresh.accept):
                with self.assertRaises(PermissionError):
                    await operation(*self.args)
        self.assertEqual((await fresh.read(*self.args)).count, 1)
        await self.sender.set_route(ROUTE, allowed=False)
        with self.assertRaises((PermissionError, ValueError)):
            await fresh.read(*self.args)

    async def test_postgres_authority_authenticated_runtime_role_and_restore(self):
        # The isolated CI test database is the only place this fixture creates
        # a random login role. No real deployment credentials or grants change.
        from secrets import token_urlsafe
        from uuid import uuid4
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import make_conninfo
        from agent_memory_postgres.receipt_authority import PostgresReceiptAuthority

        admin = self._postgres_receipt_authority()
        role = "receipt_runtime_test_" + uuid4().hex
        # Both values are generated at runtime, never embedded credentials.
        nonce = token_urlsafe(32)
        wrong_nonce = token_urlsafe(32)
        user = sql.Identifier(role)
        schema = sql.Identifier(admin._schema)
        head_table = admin._head_table
        log_table = admin._log_table
        with psycopg.connect(admin._dsn) as db:
            db.execute(sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB "
                "NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS"
            ).format(user, sql.Literal(nonce)))
            db.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(schema, user))
            db.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(head_table, user))
            db.execute(sql.SQL("GRANT UPDATE(sequence, nonce) ON {} TO {}").format(head_table, user))
            db.execute(sql.SQL("GRANT SELECT, INSERT ON {} TO {}").format(log_table, user))

        def cleanup_role():
            with psycopg.connect(admin._dsn) as db:
                # The role is randomly named, created above, and exists only
                # for this fixture. Remove its grants in this test database.
                db.execute(sql.SQL("DROP OWNED BY {}").format(user))
                db.execute(sql.SQL("DROP ROLE {}").format(user))

        self.addCleanup(cleanup_role)
        runtime_dsn = make_conninfo(admin._dsn, user=role, password=nonce)
        runtime = PostgresReceiptAuthority(runtime_dsn, schema=admin._schema)
        with psycopg.connect(runtime_dsn) as db:
            self.assertEqual(db.execute("SELECT current_user").fetchone(), (role,))
            self.assertEqual(db.execute(
                "SELECT rolsuper, rolcreaterole, rolcreatedb, rolreplication "
                "FROM pg_roles WHERE rolname=current_user").fetchone(),
                (False, False, False, False))

        def receiver(authority):
            return ExternallyAnchoredCensusReceiptInbox(
                self.home / "pg-role-receiver.db",
                checkpoint_path=self.home / "pg-role-checkpoint.db",
                anchor_path=self.home / "host" / "pg-role-anchor.db",
                authority_id="trusted-sender", scope=self.scope, recipient=ROUTE.recipient,
                generation="pg-role-generation-1", live_read=self.sender.read,
                recovery_authority_id="independent-pg-host", recovery_authority=authority)

        # Only the installer provisions the genesis. Every following normal
        # request and recovery reads the actual database as the runtime role.
        installer = receiver(admin)
        installer.provision_new()
        inbox = receiver(runtime)
        self.assertEqual(inbox.audit_recovery(), 0)
        for i, path in enumerate(inbox._paths):
            self._backup(path, f"pg-role-before-{i}")
        self.assertEqual(await inbox.accept(*self.args), "accepted")
        self.assertEqual(await inbox.accept(*self.args), "already_accepted")

        for statement in (
            sql.SQL("DELETE FROM {}").format(log_table),
            sql.SQL("TRUNCATE TABLE {}").format(log_table),
            sql.SQL("UPDATE {} SET proof=proof").format(log_table),
            sql.SQL("UPDATE {} SET binding=binding").format(head_table),
            sql.SQL("INSERT INTO {} SELECT * FROM {}").format(head_table, head_table),
            sql.SQL("DROP TABLE {}").format(log_table),
            sql.SQL("CREATE TABLE {}.forbidden_table(id integer)").format(schema),
        ):
            with psycopg.connect(runtime_dsn) as db:
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    with db.transaction():
                        db.execute(statement)
                        # Even a misconfigured role must not commit a change.
                        raise AssertionError("unexpected runtime authority privilege")

        wrong_dsn = make_conninfo(runtime_dsn, password=wrong_nonce)
        wrong = receiver(PostgresReceiptAuthority(wrong_dsn, schema=admin._schema))
        for operation in (wrong.accept, wrong.read):
            with self.assertRaises(PermissionError):
                await operation(*self.args)

        # Restore the receiver's three local files without touching PG.
        for i, path in enumerate(inbox._paths):
            self._backup(f"pg-role-before-{i}", path)
        fresh = receiver(runtime)
        with self.assertRaises(PermissionError):
            await fresh.accept(*self.args)
        self.assertEqual(fresh.audit_recovery(), 1)
        self.assertEqual(await fresh.accept(*self.args), "already_accepted")
        self.assertEqual((await fresh.read(*self.args)).count, 1)
        await self.sender.set_route(ROUTE, allowed=False)
        with self.assertRaises((PermissionError, ValueError)):
            await fresh.read(*self.args)

    async def test_postgres_authority_tcp_relay_cut_restore_fails_closed(self):
        # Exercise the actual TCP path to the isolated PG service, not a
        # mocked psycopg error. The relay never inspects credentials or SQL.
        # Include a silent startup stall and a lost actual COMMIT reply.
        # Neither is an established-query blackhole deadline or HA drill.
        from contextlib import contextmanager
        from select import select
        from socket import create_connection
        from socketserver import BaseRequestHandler, ThreadingTCPServer
        from threading import Event, Thread
        from time import monotonic
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from agent_memory_postgres.receipt_authority import PostgresReceiptAuthority

        admin = self._postgres_receipt_authority()
        info = conninfo_to_dict(admin._dsn)
        host = info.get("hostaddr") or info.get("host")
        self.assertTrue(host and "," not in host and not host.startswith("/"))
        port = int(info.get("port") or 5432)
        reachable = Event()
        reachable.set()
        silent = Event()
        startup_seen, peer_closed, watchdog = Event(), Event(), Event()
        drop_commit_reply, commit_reply_seen = Event(), Event()

        class Handler(BaseRequestHandler):
            def handle(self):
                if not reachable.is_set():
                    return
                if silent.is_set():
                    # Accept TCP but deliberately return no PostgreSQL startup
                    # bytes. Never forward, parse or record the client's bytes.
                    startup_seen.set()
                    deadline = monotonic() + 8
                    try:
                        while silent.is_set():
                            if monotonic() >= deadline:
                                watchdog.set()
                                return
                            ready, _, _ = select((self.request,), (), (), 0.05)
                            if ready and not self.request.recv(65536):
                                peer_closed.set()
                                return
                    except ConnectionResetError:
                        peer_closed.set()
                    except OSError:
                        return
                    return
                try:
                    with create_connection((host, port), timeout=2) as server:
                        self.request.settimeout(2)
                        while reachable.is_set():
                            ready, _, _ = select((self.request, server), (), (), 0.05)
                            for source in ready:
                                data = source.recv(65536)
                                if not data or not reachable.is_set():
                                    return
                                if source is server and drop_commit_reply.is_set():
                                    # Armed only after append SQL completes. Drop opaque
                                    # server bytes and close both sockets before ACK.
                                    commit_reply_seen.set()
                                    return
                                destination = server if source is self.request else self.request
                                destination.sendall(data)
                except OSError:
                    # A cut or reset closes only this fixture's TCP stream.
                    return

        class Relay(ThreadingTCPServer):
            daemon_threads = True

        with Relay(("127.0.0.1", 0), Handler) as relay:
            worker = Thread(target=relay.serve_forever,
                            kwargs={"poll_interval": 0.05}, daemon=True)
            worker.start()
            try:
                # Keep the original host for certificate checks. Route every
                # connection to the relay through its explicit local hostaddr.
                dsn = make_conninfo(admin._dsn, hostaddr="127.0.0.1",
                                    port=str(relay.server_address[1]))
                runtime = PostgresReceiptAuthority(dsn, schema=admin._schema,
                                                   timeout_seconds=2)

                def receiver():
                    return ExternallyAnchoredCensusReceiptInbox(
                        self.home / "pg-relay-receiver.db",
                        checkpoint_path=self.home / "pg-relay-checkpoint.db",
                        anchor_path=self.home / "host" / "pg-relay-anchor.db",
                        authority_id="trusted-sender", scope=self.scope,
                        recipient=ROUTE.recipient, generation="pg-relay-generation-1",
                        live_read=self.sender.read, recovery_authority_id="independent-pg-host",
                        recovery_authority=runtime)

                inbox = receiver()
                inbox.provision_new()
                for i, path in enumerate(inbox._paths):
                    self._backup(path, f"pg-relay-before-{i}")
                async def expect_startup_timeout(operation):
                    startup_seen.clear()
                    peer_closed.clear()
                    watchdog.clear()
                    silent.set()
                    try:
                        with self.assertRaises(PermissionError):
                            await operation()
                        self.assertTrue(startup_seen.wait(2))
                        self.assertTrue(peer_closed.wait(2))
                        # The client, not the fixture's emergency watchdog,
                        # must terminate a silently stalled startup.
                        self.assertFalse(watchdog.is_set())
                    finally:
                        silent.clear()

                async def audit():
                    return inbox.audit_recovery()

                # A reachable TCP endpoint that never replies to startup
                # cannot grant or create a receipt. The direct authority
                # remains available throughout.
                await expect_startup_timeout(lambda: inbox.accept(*self.args))
                self.assertEqual(admin.read(inbox._store_binding, None)[0][0], 0)
                with closing(sqlite3.connect(inbox._paths[0])) as db:
                    self.assertEqual(db.execute(
                        "SELECT count(*) FROM census_receiver_receipts").fetchone(), (0,))
                transaction = runtime._transaction
                append = runtime.append

                @contextmanager
                def lose_commit_reply():
                    with transaction() as db:
                        yield db
                        # All INSERT/UPDATE responses have arrived. Allow the
                        # real transaction manager to send COMMIT, but do not
                        # deliver the next server response to this connection.
                        drop_commit_reply.set()

                def append_with_lost_reply(*args):
                    try:
                        with patch.object(runtime, "_transaction", lose_commit_reply):
                            return append(*args)
                    finally:
                        drop_commit_reply.clear()

                with patch.object(runtime, "append", append_with_lost_reply):
                    with self.assertRaises(PermissionError):
                        await inbox.accept(*self.args)
                self.assertTrue(commit_reply_seen.wait(2))
                # Independent authenticated direct read must prove that the
                # actual append committed, not merely that the relay cut TCP.
                head = admin.read(inbox._store_binding, None)[0]
                self.assertEqual(head[0], 1)
                self.assertEqual(inbox.audit_recovery(), 1)
                self.assertEqual(await inbox.accept(*self.args), "already_accepted")
                self.assertEqual((await inbox.read(*self.args)).count, 1)
                self.assertEqual(admin.read(inbox._store_binding, None)[0], head)
                await expect_startup_timeout(lambda: inbox.read(*self.args))
                await expect_startup_timeout(audit)
                self.assertEqual(admin.read(inbox._store_binding, None)[0], head)
                self.assertEqual((await inbox.read(*self.args)).count, 1)
                self.assertEqual(head[0], 1)

                # Only the receiver's connection path is severed. The direct
                # admin path proves the authority is still reachable and intact.
                reachable.clear()
                for operation in (inbox.accept, inbox.read):
                    with self.assertRaises(PermissionError):
                        await operation(*self.args)
                with self.assertRaises(PermissionError):
                    inbox.audit_recovery()
                self.assertEqual(admin.read(inbox._store_binding, None)[0], head)

                # Restore all three local files while the authority is cut.
                for i, path in enumerate(inbox._paths):
                    self._backup(f"pg-relay-before-{i}", path)
                fresh = receiver()
                for operation in (fresh.accept, fresh.read):
                    with self.assertRaises(PermissionError):
                        await operation(*self.args)
                with self.assertRaises(PermissionError):
                    fresh.audit_recovery()
                with closing(sqlite3.connect(fresh._paths[0])) as db:
                    self.assertEqual(db.execute(
                        "SELECT count(*) FROM census_receiver_receipts").fetchone(), (0,))
                self.assertEqual(admin.read(fresh._store_binding, None)[0], head)

                # Reopen the same endpoint, explicitly audit and replay the
                # authenticated suffix, without inserting a second receipt.
                reachable.set()
                self.assertEqual(fresh.audit_recovery(), 1)
                self.assertEqual(await fresh.accept(*self.args), "already_accepted")
                self.assertEqual((await fresh.read(*self.args)).count, 1)
                self.assertEqual(admin.read(fresh._store_binding, None)[0], head)
                await self.sender.set_route(ROUTE, allowed=False)
                with self.assertRaises((PermissionError, ValueError)):
                    await fresh.read(*self.args)
            finally:
                drop_commit_reply.clear()
                silent.clear()
                reachable.clear()
                relay.shutdown()
                worker.join(timeout=3)
