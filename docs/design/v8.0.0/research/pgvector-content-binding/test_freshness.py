"""Exact-source sidecar contracts with deterministic doubles; not a live PG test."""
from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import math
import sys
import types
import unittest
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SUB = Path('packages/postgres/src/agent_memory_postgres')


@dataclass(frozen=True)
class Scope:
    tenant_id: str = 'tenant'
    namespace: str = 'default'
    user_id: str | None = None
    agent_id: str | None = None
    workspace_id: str | None = None
    session_id: str | None = None

    def partition_key(self):
        return repr(self)


@dataclass(frozen=True)
class Block:
    id: str
    scope: Scope
    title: str
    content: str


class ForgetMode(Enum):
    ARCHIVE = 'archive'


@dataclass
class ForgetResult:
    affected_artifacts: int


def load_modules():
    stub = types.ModuleType('agent_memory')
    stub.ForgetMode, stub.ForgetResult = ForgetMode, ForgetResult
    stub.MemoryBlock, stub.MemoryScope = Block, Scope
    ports = types.ModuleType('agent_memory.ports')
    ports.EmbeddingProvider = ports.MemoryProvider = object
    sys.modules['agent_memory'] = stub
    sys.modules['agent_memory.ports'] = ports
    result = []
    for label, tree in [('original_am', 'check'), ('research_am', 'base')]:
        package = types.ModuleType(label)
        package.__path__ = [str(ROOT / tree / SUB)]
        sys.modules[label] = package
        result.append((importlib.import_module(label + '.semantic'),
                       importlib.import_module(label + '.vector')))
    return result


(OLD, OLD_VEC), (NEW, NEW_VEC) = load_modules()


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def binding(model, vector, input_digest):
    # A deterministic model of the proposed binding rule, NOT PG's JSONB/pgvector
    # serialization. Real SQL round trips and extension upgrades remain untested.
    if input_digest is None:
        return None
    return digest(json.dumps([model, list(vector), input_digest], separators=(',', ':')))


class Provider:
    def __init__(self):
        self.rows = {}

    async def write_block(self, block, *, expected_version=0):
        self.rows[block.id] = block
        return block

    async def read_block(self, scope, block_id):
        row = self.rows.get(block_id)
        return row if row is not None and row.scope == scope else None

    async def forget_block(self, scope, block_id, *, mode):
        if await self.read_block(scope, block_id) is None:
            return ForgetResult(0)
        self.rows.pop(block_id)
        return ForgetResult(1)


class Embeddings:
    dimensions = 8

    def __init__(self):
        self.fail_next = False
        self.pause_text = None
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0

    async def embed(self, texts):
        self.calls += 1
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError('interrupted embedding')
        if texts == (self.pause_text,):
            self.entered.set()
            await self.release.wait()
        return tuple((1., 0., 0., 0., 0., 0., 0., 0.) if 'orchard' in t else
                     (0., 1., 0., 0., 0., 0., 0., 0.) for t in texts)


class IndexDouble:
    dimensions = 8

    def __init__(self, *, legacy_write=False):
        self.rows = {}
        self.legacy_write = legacy_write

    async def upsert(self, memory_id, scope, embedding, *, model, embedding_input_sha256=None):
        previous = self.rows.get(memory_id)
        if previous and previous[0] != scope:
            raise ValueError('scope')
        if self.legacy_write and previous:
            # The original SQL updates embedding/model/created_at but has no
            # knowledge of columns introduced by a newer writer.
            proof, seal = previous[3:]
        else:
            proof = embedding_input_sha256
            seal = binding(model, embedding, proof)
        self.rows[memory_id] = (scope, tuple(embedding), model, proof, seal)

    async def search(self, scope, embedding, *, limit, include_content_binding=False):
        def distance(v):
            return 1 - sum(x*y for x,y in zip(v, embedding)) / math.sqrt(
                sum(x*x for x in v) * sum(y*y for y in embedding))
        hits = []
        for id_, (s,v,m,p,b) in self.rows.items():
            if s == scope:
                validated = p if include_content_binding and p and b == binding(m, v, p) else None
                hits.append(NEW_VEC.VectorHit(id_, distance(v), validated))
        return tuple(sorted(hits, key=lambda h: (h.distance,h.memory_id))[:limit])

    async def delete(self, memory_id, *, scope):
        row = self.rows.get(memory_id)
        if row is not None and row[0] == scope:
            self.rows.pop(memory_id)


class SidecarContracts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.scope = Scope()
        self.old = Block('a', self.scope, 'Note', 'orchard')
        self.changed = replace(self.old, content='ocean')

    def sidecar(self, module, provider, index, embeddings, *, enable=False, model='test-v1'):
        kw = {'require_content_binding': enable} if module is NEW else {}
        return module.PgVectorBlockMemory(provider, index, embeddings, model=model, **kw)

    async def pair(self, scenario):
        for module, enable in ((OLD, False),(NEW, True)):
            with self.subTest(module=module.__name__):
                provider, index, embeddings = Provider(), IndexDouble(), Embeddings()
                sidecar = self.sidecar(module, provider, index, embeddings, enable=enable)
                await sidecar.write_block(self.old)
                self.assertEqual(await sidecar.search(self.scope,'orchard'), (self.old,))
                await scenario(module, enable, provider, index, embeddings, sidecar)

    async def test_primary_changed_without_reindex(self):
        async def scenario(module, enable, provider, index, embeddings, sidecar):
            await provider.write_block(self.changed, expected_version=1)
            self.assertEqual(await sidecar.search(self.scope, 'orchard'),
                             () if enable else (self.changed,))
            self.assertEqual(await sidecar.reindex([self.changed]),1)
            self.assertEqual(await sidecar.search(self.scope,'ocean'), (self.changed,))
        await self.pair(scenario)

    async def test_interrupted_write_and_sidecar_restart(self):
        async def scenario(module, enable, provider, index, embeddings, sidecar):
            embeddings.fail_next = True
            with self.assertRaisesRegex(RuntimeError,'interrupted embedding'):
                await sidecar.write_block(self.changed, expected_version=1)
            self.assertEqual(await provider.read_block(self.scope,'a'),self.changed)
            restarted = self.sidecar(module, provider, index, embeddings, enable=enable)
            self.assertEqual(await restarted.search(self.scope,'orchard'),
                             () if enable else (self.changed,))
            await restarted.reindex([self.changed])
            self.assertEqual(await restarted.search(self.scope,'ocean'), (self.changed,))
        await self.pair(scenario)

    async def test_delayed_old_index_write(self):
        async def scenario(module, enable, provider, index, embeddings, sidecar):
            embeddings.pause_text = 'Note\norchard'
            old_task = asyncio.create_task(sidecar.index_block(self.old))
            await asyncio.wait_for(embeddings.entered.wait(), 1)
            await sidecar.write_block(self.changed, expected_version=1)
            embeddings.release.set()
            await asyncio.wait_for(old_task, 1)
            self.assertEqual(await sidecar.search(self.scope,'orchard'),
                             () if enable else (self.changed,))
            await sidecar.reindex([self.changed])
            self.assertEqual(await sidecar.search(self.scope,'ocean'),(self.changed,))
        await self.pair(scenario)

    async def test_legacy_writer_leaves_digest_but_binding_rejects_changed_vector(self):
        provider, index, embeddings = Provider(), IndexDouble(), Embeddings()
        guarded = self.sidecar(NEW, provider, index, embeddings, enable=True)
        await guarded.write_block(self.changed)
        self.assertEqual(await guarded.search(self.scope,'ocean'),(self.changed,))
        old_proof = index.rows['a'][3]
        index.legacy_write = True
        old = self.sidecar(OLD, provider, index, embeddings)
        await old.index_block(self.old)
        self.assertEqual(index.rows['a'][3],old_proof)
        self.assertEqual(old_proof,digest('Note\nocean'))
        self.assertEqual(await guarded.search(self.scope,'orchard'),())
        self.assertEqual(await old.search(self.scope,'orchard'),(self.changed,))
        index.legacy_write = False
        await guarded.reindex([self.changed])
        self.assertEqual(await guarded.search(self.scope,'ocean'),(self.changed,))

    async def test_legacy_unproven_rows_require_reindex_opt_in(self):
        provider, index, embeddings = Provider(), IndexDouble(), Embeddings()
        legacy = self.sidecar(OLD, provider, index, embeddings)
        await legacy.write_block(self.old)
        guarded = self.sidecar(NEW, provider, index, embeddings, enable=True)
        default = self.sidecar(NEW, provider, index, embeddings)
        self.assertEqual(await default.search(self.scope,'orchard'),(self.old,))
        self.assertEqual(await guarded.search(self.scope,'orchard'),())
        await guarded.reindex([self.old])
        self.assertEqual(await guarded.search(self.scope,'orchard'),(self.old,))

    async def test_stale_hits_can_still_exhaust_top_3_before_guard(self):
        provider, index, embeddings = Provider(), IndexDouble(), Embeddings()
        guarded = self.sidecar(NEW, provider, index, embeddings, enable=True)
        for id_ in ('a','b','c'):
            old = replace(self.old,id=id_)
            await guarded.write_block(old)
            await provider.write_block(replace(old,content='ocean'))
        fresh = replace(self.old,id='z')
        await guarded.write_block(fresh)
        self.assertEqual(await guarded.search(self.scope,'orchard',limit=1),())
        self.assertIn(fresh,await guarded.search(self.scope,'orchard',limit=2))

    async def test_provider_visibility_and_cleanup_remain_authoritative(self):
        provider, index, embeddings = Provider(), IndexDouble(), Embeddings()
        guarded = self.sidecar(NEW, provider, index, embeddings, enable=True)
        await guarded.write_block(self.old)
        other = replace(self.scope, tenant_id='other')
        self.assertEqual(await guarded.search(other,'orchard'),())
        self.assertEqual((await guarded.forget_block(other,'a')).affected_artifacts,0)
        self.assertIn('a',index.rows)
        # Simulate an interrupted primary deletion (index cleanup not yet run).
        await provider.forget_block(self.scope,'a',mode=ForgetMode.ARCHIVE)
        self.assertEqual(await guarded.search(self.scope,'orchard'),())
        self.assertEqual((await guarded.forget_block(self.scope,'a')).affected_artifacts,0)
        self.assertNotIn('a',index.rows)

    async def test_model_isolation_is_not_fixed_by_content_binding(self):
        provider, index, embeddings = Provider(), IndexDouble(), Embeddings()
        a = self.sidecar(NEW, provider, index, embeddings, enable=True,model='old-model')
        b = self.sidecar(NEW, provider, index, embeddings, enable=True,model='new-model')
        await a.write_block(self.old)
        # The separate known model filtering issue is intentionally not changed.
        self.assertEqual(await b.search(self.scope,'orchard'),(self.old,))


class RecordingConnection:
    def __init__(self):
        self.calls = []
        self.rows = []
        self.rowcount = 1
    @asynccontextmanager
    async def transaction(self):
        yield self
    async def execute(self, statement, params=()):
        self.calls.append((statement,params))
        return self
    async def fetchall(self):
        return self.rows


class Pool:
    def __init__(self):
        self.conn = RecordingConnection()
    @asynccontextmanager
    async def connection(self):
        yield self.conn


class SQLContracts(unittest.IsolatedAsyncioTestCase):
    async def test_sql_parameters_and_optional_digest(self):
        pool = Pool(); index = NEW_VEC.PgVectorIndex(pool,8); scope = Scope()
        vector = (1.,)*8
        proof = digest('Note\norchard')
        await index.upsert('a',scope,vector,model='model',embedding_input_sha256=proof)
        sql, params = pool.conn.calls[-1]
        self.assertEqual(sql.count('%s'), len(params))
        self.assertEqual(params[-2:],('model',proof))
        self.assertIn('embedding_binding_sha256 = excluded.embedding_binding_sha256',sql)
        self.assertIn('WHERE agent_memory_vectors.partition_key = excluded.partition_key',sql)
        await index.upsert('a',scope,vector,model='model')
        self.assertIsNone(pool.conn.calls[-1][1][-1])
        before = len(pool.conn.calls)
        with self.assertRaisesRegex(ValueError,'invalid embedding input digest'):
            await index.upsert('a',scope,vector,model='model',embedding_input_sha256='bad')
        self.assertEqual(len(pool.conn.calls),before)
        pool.conn.rows = [{'memory_id':'a','distance':0.,'embedding_input_sha256':proof}]
        hits = await index.search(scope,vector,limit=3,include_content_binding=True)
        self.assertEqual(hits,(NEW_VEC.VectorHit('a',0.,proof),))
        sql,params = pool.conn.calls[-1]
        self.assertEqual(sql.count('%s'),len(params))
        self.assertIn('jsonb_build_array(model, embedding::text,',sql)
        self.assertIn('THEN embedding_input_sha256 ELSE NULL',sql)
        pool.conn.rows = [{'memory_id':'a','distance':0.}]
        self.assertEqual(await index.search(scope,vector,limit=3),(NEW_VEC.VectorHit('a',0.),))
        self.assertNotIn('sha256',pool.conn.calls[-1][0])

    async def test_migration_columns_under_existing_schema_lock_contract(self):
        # Exercise actual initialize() control flow with a stub migration module;
        # no database executes these statements in this test.
        migration = types.ModuleType('research_am.migration')
        migration.SCHEMA_LOCK_SQL = 'test-lock'
        migration.SCHEMA_LOCK_PARAMS = ('test',)
        sys.modules[migration.__name__] = migration
        pool=Pool(); index=NEW_VEC.PgVectorIndex(pool,8)
        await index.initialize()
        self.assertEqual(pool.conn.calls[0],('test-lock',('test',)))
        self.assertIn('ADD COLUMN IF NOT EXISTS embedding_input_sha256 text',pool.conn.calls[2][0])
        self.assertIn('ADD COLUMN IF NOT EXISTS embedding_binding_sha256 text',pool.conn.calls[2][0])


if __name__ == '__main__':
    unittest.main(verbosity=2)
