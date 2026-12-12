"""New exact-source interleaving tests. Primary/index/embedding are doubles.
No live database, real model, or benchmark labels are used.
"""
import asyncio
import importlib
import sys
import types
import unittest
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

# Reuse previous fixtures (do not rerun the previous test suite).
from test_freshness import OLD, NEW, Provider, IndexDouble, Embeddings, Block, Scope

ROOT = Path(__file__).resolve().parent
pkg = types.ModuleType('gated_am')
pkg.__path__ = [str(ROOT / 'gated/packages/postgres/src/agent_memory_postgres')]
sys.modules[pkg.__name__] = pkg
GATED = importlib.import_module('gated_am.semantic')


@dataclass(frozen=True)
class VersionedBlock(Block):
    version: int = 1


class Mode(Enum):
    ARCHIVE = 'archive'
    ERASE = 'erase'


class PausingIndex(IndexDouble):
    """Deterministic barrier between final provider read and index commit."""
    def __init__(self):
        super().__init__()
        self.pause = False
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def upsert(self, *args, **kwargs):
        if self.pause:
            self.entered.set()
            await self.release.wait()
        await super().upsert(*args, **kwargs)


class PublicationContracts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.scope = Scope()
        self.block = VersionedBlock('block', self.scope, 'Note', 'orchard')

    def sidecar(self, module, provider, index, embeddings, enable=True):
        kw = {} if module is OLD else {'require_content_binding': enable}
        return module.PgVectorBlockMemory(provider, index, embeddings, model='test-v1', **kw)

    async def test_late_embedding_after_forget_resurrects_derived_vector(self):
        # Each mode represents the same logical visibility/delete double; these
        # are NOT assertions about physical database erasure in either mode.
        for mode in Mode:
            for module in (OLD, NEW, GATED):
                with self.subTest(mode=mode.value, module=module.__name__):
                    provider, index, embeddings = Provider(), IndexDouble(), Embeddings()
                    writer = self.sidecar(module, provider, index, embeddings)
                    forgetter = self.sidecar(module, provider, index, Embeddings())
                    await writer.write_block(self.block)
                    embeddings.pause_text = 'Note\norchard'
                    task = asyncio.create_task(writer.index_block(self.block))
                    await asyncio.wait_for(embeddings.entered.wait(), 1)
                    self.assertEqual((await forgetter.forget_block(self.scope, self.block.id, mode=mode)).affected_artifacts, 1)
                    self.assertNotIn(self.block.id, index.rows)
                    embeddings.release.set()
                    if module is GATED:
                        with self.assertRaises(GATED.StaleIndexSourceError):
                            await asyncio.wait_for(task, 1)
                        self.assertNotIn(self.block.id, index.rows)
                    else:
                        await asyncio.wait_for(task, 1)
                        self.assertIn(self.block.id, index.rows)
                    # Primary visibility prevents delivery even for an orphan.
                    self.assertIsNone(await provider.read_block(self.scope, self.block.id))
                    self.assertEqual(await forgetter.search(self.scope, 'orchard'), ())

    async def test_stale_reindex_snapshot_is_rejected_before_embedding(self):
        for module in (OLD, NEW, GATED):
            with self.subTest(module=module.__name__):
                provider, index, embeddings = Provider(), IndexDouble(), Embeddings()
                sidecar = self.sidecar(module, provider, index, embeddings)
                await sidecar.write_block(self.block)
                await sidecar.forget_block(self.scope, self.block.id, mode=Mode.ERASE)
                calls = embeddings.calls
                if module is GATED:
                    with self.assertRaises(GATED.StaleIndexSourceError):
                        await sidecar.reindex([self.block])
                    self.assertEqual(embeddings.calls, calls)
                    self.assertNotIn(self.block.id, index.rows)
                else:
                    self.assertEqual(await sidecar.reindex([self.block]), 1)
                    self.assertEqual(embeddings.calls, calls+1)
                    self.assertIn(self.block.id, index.rows)

    async def test_intervening_update_does_not_displace_correct_new_index(self):
        for module in (NEW, GATED):
            with self.subTest(module=module.__name__):
                provider, index, embeddings = Provider(), IndexDouble(), Embeddings()
                old_writer = self.sidecar(module, provider, index, embeddings)
                new_writer = self.sidecar(module, provider, index, Embeddings())
                await old_writer.write_block(self.block)
                embeddings.pause_text = 'Note\norchard'
                task = asyncio.create_task(old_writer.index_block(self.block))
                await asyncio.wait_for(embeddings.entered.wait(), 1)
                changed = replace(self.block, content='ocean', version=2)
                await new_writer.write_block(changed, expected_version=1)
                new_row = index.rows[self.block.id]
                embeddings.release.set()
                if module is GATED:
                    with self.assertRaises(GATED.StaleIndexSourceError):
                        await asyncio.wait_for(task, 1)
                    self.assertEqual(index.rows[self.block.id], new_row)
                    self.assertEqual(await new_writer.search(self.scope, 'ocean'), (changed,))
                else:
                    await asyncio.wait_for(task, 1)
                    self.assertNotEqual(index.rows[self.block.id], new_row)
                    self.assertEqual(await new_writer.search(self.scope, 'ocean'), ())

    async def test_scope_version_and_body_checks_and_valid_reindex(self):
        provider, index, embeddings = Provider(), IndexDouble(), Embeddings()
        sidecar = self.sidecar(GATED, provider, index, embeddings)
        await sidecar.write_block(self.block)
        for invalid in (replace(self.block, scope=replace(self.scope, tenant_id='other')),
                        replace(self.block, version=2), replace(self.block, content='ocean')):
            before = dict(index.rows), embeddings.calls
            with self.assertRaises(GATED.StaleIndexSourceError):
                await sidecar.index_block(invalid)
            self.assertEqual((index.rows, embeddings.calls), before)
        self.assertEqual(await sidecar.reindex([self.block]), 1)
        self.assertEqual(await sidecar.search(self.scope, 'orchard'), (self.block,))

    async def test_default_mode_is_unchanged(self):
        provider, index, embeddings = Provider(), IndexDouble(), Embeddings()
        sidecar = self.sidecar(GATED, provider, index, embeddings, enable=False)
        # The gate is deliberately limited to the existing research opt-in.
        await sidecar.index_block(self.block)
        self.assertIn(self.block.id, index.rows)
        self.assertEqual(embeddings.calls, 1)
        self.assertEqual(await sidecar.search(self.scope, 'orchard'), ())

    async def test_residual_read_to_publish_race_is_not_fixed(self):
        provider, index, embeddings = Provider(), PausingIndex(), Embeddings()
        writer = self.sidecar(GATED, provider, index, embeddings)
        forgetter = self.sidecar(GATED, provider, index, Embeddings())
        await writer.write_block(self.block)
        index.pause = True
        task = asyncio.create_task(writer.index_block(self.block))
        await asyncio.wait_for(index.entered.wait(), 1)  # both reads already passed
        await forgetter.forget_block(self.scope, self.block.id, mode=Mode.ERASE)
        self.assertNotIn(self.block.id, index.rows)
        index.release.set()
        await asyncio.wait_for(task, 1)
        # This is the limitation, not a passing erasure certification.
        self.assertIn(self.block.id, index.rows)
        self.assertEqual(await forgetter.search(self.scope, 'orchard'), ())
        # Existing retry can delete the orphan once it is known, not prevent it.
        self.assertEqual((await forgetter.forget_block(self.scope, self.block.id, mode=Mode.ERASE)).affected_artifacts, 0)
        self.assertNotIn(self.block.id, index.rows)


if __name__ == '__main__':
    unittest.main(verbosity=2)
