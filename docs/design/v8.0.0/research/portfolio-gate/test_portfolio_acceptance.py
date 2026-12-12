import copy, json, unittest, zipfile, io
from pathlib import Path
import portfolio_acceptance as g
from install_acceptance_overlay import modify

ROOT=Path(__file__).resolve().parent
CHECK=ROOT/'checkpoint.zip'

class GateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ca,cls.c,cls.e=g.read_controls(CHECK)
        # Contract fixture ONLY. Historic outputs reused, guard values fabricated
        # for testing the gate. Not an actual new query or guard result.
        cls.mock={k:cls.ca[k] for k in g.IDENTITY}
        cls.mock.update(protocol=g.PROTOCOL,historical_checkpoint_sha256=g.CHECKPOINT_SHA,
            model_calls=0,model_tokens=0,model_api_cost_usd=0,
            core_identity=copy.deepcopy(cls.ca['core_identity']),rows=[])
        for p in g.CORE_EDITS:cls.mock['core_identity']['files'][p]='a'*64
        cls.mock['core_identity']['files'][g.SOLVER_PATH]=g.SOLVER_SHA256
        cls.mock['core_identity']['git_revision']='a'*40  # mock only
        for (cid,),r in cls.c.items():
            for arm in (g.BM,g.BASE,g.ALT):
                row={'case_id':cid,'arm':arm,**copy.deepcopy(g.delivery(cls.e[cid,g.BM if arm==g.BM else g.BASE]))}
                if arm!=g.BM:
                    row.update(candidate_pool_sha256=g.pool_hash(r['stages']),packing_strategy='original-v2',guard={
                        'policy':'authoritative_snapshot_v1','status':'validated',
                        'checked_count':row['delivered_items'],'removed_count':0})
                cls.mock['rows'].append(row)
    def row(self, data, arm):return next(r for r in data['rows'] if r['arm']==arm)
    def test_real_archived_controls_and_contract(self):
        self.assertEqual(len(self.c),50)
        report=g.verify_run(self.mock,CHECK)
        self.assertEqual(report['historical_controls_matched'],100)
        self.assertEqual(report['historical_pool_hashes_matched'],100)
        self.assertTrue(report['quality_scoring_permitted'])
    def test_control_drift_rejected(self):
        r=copy.deepcopy(self.mock);self.row(r,g.BM)['estimated_content_tokens']-=1
        self.assertFalse(g.verify_run(r,CHECK)['quality_scoring_permitted'])
    def test_order_drift_rejected(self):
        r=copy.deepcopy(self.mock);n=self.row(r,g.ALT);s=copy.deepcopy(self.c[n['case_id'],]['stages']);s['reranked_exact']=dict(reversed(list(s['reranked_exact'].items())))
        self.assertNotEqual(g.pool_hash(s),n['candidate_pool_sha256']);n['candidate_pool_sha256']=g.pool_hash(s)
        self.assertFalse(g.verify_run(r,CHECK)['quality_scoring_permitted'])
    def test_validated_but_pruned_rejected(self):
        r=copy.deepcopy(self.mock);n=self.row(r,g.ALT);n['packing_strategy']=g.STRATEGY;n['guard']['removed_count']=1;n['guard']['checked_count']+=1
        report=g.verify_run(r,CHECK);self.assertEqual(report['alternative_pruned'],1);self.assertFalse(report['quality_scoring_permitted'])
    def test_fallback_changed_rejected(self):
        r=copy.deepcopy(self.mock);n=self.row(r,g.ALT);n['estimated_content_tokens']-=1
        self.assertEqual(g.verify_run(r,CHECK)['fallback_changed_delivery'],1)
    def test_bad_guard_count_rejected(self):
        r=copy.deepcopy(self.mock);self.row(r,g.ALT)['guard']['checked_count']+=1
        with self.assertRaises(ValueError):g.verify_run(r,CHECK)
    def test_unexpected_source_or_missing_arm_rejected(self):
        r=copy.deepcopy(self.mock);r['core_identity']['files']['unexpected.py']='x'
        with self.assertRaises(ValueError):g.verify_run(r,CHECK)
        r=copy.deepcopy(self.mock);r['rows'].pop()
        with self.assertRaises(ValueError):g.verify_run(r,CHECK)
    def test_solver_identity_pinned(self):
        r=copy.deepcopy(self.mock);r['core_identity']['files'][g.SOLVER_PATH]='b'*64
        with self.assertRaises(ValueError):g.verify_run(r,CHECK)
    def test_no_paid_model_and_no_holdout(self):
        r=copy.deepcopy(self.mock);r['model_calls']=1
        with self.assertRaises(ValueError):g.verify_run(r,CHECK)
        r=copy.deepcopy(self.mock);r['split']='holdout'
        with self.assertRaises(ValueError):g.verify_run(r,CHECK)
    def test_overlay_matches_anchored_patch_postimages(self):
        # Extract the full added ablation file and two postimage snippets from
        # the authentic anchored patch; no full candidate_attribution checkout.
        patch=zipfile.ZipFile(ROOT/'anchored.zip').read('rank_portfolio_anchored_local.patch').decode()
        sections=patch.split('diff --git ')
        def post(path):
            sec=next(x for x in sections if x.startswith('a/'+path+' '))
            return '\n'.join(x[1:] for x in sec.splitlines() if x.startswith((' ','+')) and not x.startswith('+++'))+'\n'
        ca,ab=modify(post('experiments/public_longmemeval/candidate_attribution.py'),post('experiments/public_longmemeval/portfolio_ablation.py'))
        self.assertIn('portfolio_diagnostics=False',ca)
        self.assertIn('gate.verify_run(run,checkpoint)',ab)
        self.assertLess(ab.index('gate.verify_run(run,checkpoint)'),ab.index("gold=dev.read_selected"))
if __name__=='__main__':unittest.main()
