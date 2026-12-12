"""Apply ONLY after the anchored research patch in an authorized cloud checkout.
Never writes GitHub. Fail on unexpected context; review diff and commit locally.
"""
from pathlib import Path
import argparse
import ast

CA = Path('experiments/public_longmemeval/candidate_attribution.py')
AB = Path('experiments/public_longmemeval/portfolio_ablation.py')
GATE = Path('experiments/public_longmemeval/portfolio_acceptance.py')

def replace_once(s, old, new):
    if s.count(old) != 1:
        raise ValueError(f'unexpected anchored patch context: {old[:100]!r}')
    return s.replace(old, new, 1)

def modify(ca, ab):
    ca = replace_once(ca,
        'async def retrieve_case(question, windows, db, *, experimental_rank_portfolio=False):',
        'async def retrieve_case(question, windows, db, *, experimental_rank_portfolio=False, portfolio_diagnostics=False):')
    ca = replace_once(ca,
        '**({"packing_strategy": bundle.retrieval_metadata.get("strategy", "unknown")}\n               if experimental_rank_portfolio else {})}',
        '**({"packing_strategy": bundle.retrieval_metadata.get("strategy", "unknown")}\n               if experimental_rank_portfolio else {}),\n            **({"guard": dict(bundle.retrieval_metadata["delivery_guard"])}\n               if portfolio_diagnostics else {})}')
    # Restrict exported guard metadata to schema/status/counts in portfolio runner.
    ab = replace_once(ab, 'from . import candidate_attribution as ca\n',
                           'from . import candidate_attribution as ca\nfrom . import portfolio_acceptance as gate\n')
    ab = replace_once(ab, "PROTOCOL='longmemeval-s-cleaned/development-rank-portfolio/1'", 'PROTOCOL=gate.PROTOCOL')
    ab = replace_once(ab, "'cases':len(selected),'dataset_revision':DATASET_REVISION,", "'cases':len(selected),'historical_checkpoint_sha256':gate.CHECKPOINT_SHA,'dataset_revision':DATASET_REVISION,")
    ab = replace_once(ab, 'async def retrieve(prepared,output):\n    selected,header=identity(prepared)',
                          'async def retrieve(prepared,output,checkpoint):\n    gate.read_controls(checkpoint)\n    selected,header=identity(prepared)')
    ab = replace_once(ab, 'experimental_rank_portfolio=flag)', 'experimental_rank_portfolio=flag, portfolio_diagnostics=True)')
    ab = replace_once(ab, "'packing_strategy':n.get('packing_strategy','original-v2')})",
                          "'packing_strategy':n.get('packing_strategy','original-v2'),\n                    'candidate_pool_sha256':gate.pool_hash(n['stages']),\n                    'guard':gate.guard_summary(n['guard'],n['delivery']['delivered_items'])})")
    ab = replace_once(ab, 'def score(prepared,results,data,output):', 'def score(prepared,results,data,output,checkpoint):')
    ab = replace_once(ab, "    gold=dev.read_selected(prepared/'gold.evaluator-only.jsonl',selected)",
                          "    acceptance=gate.verify_run(run,checkpoint)\n    if not acceptance['quality_scoring_permitted']:\n        raise ValueError('historical-control/guard acceptance failed; inspect with portfolio_acceptance CLI')\n    gold=dev.read_selected(prepared/'gold.evaluator-only.jsonl',selected)")
    ab = replace_once(ab, "'portfolio_selected_cases':sum(r.get('packing_strategy')=='rank-discounted-whole-portfolio/1'\n            for r in run['rows'] if r['arm']==ARMS[2]),'comparisons':reports,",
                          "'acceptance_gate':acceptance,'comparisons':reports,")
    ab = replace_once(ab, "a.add_argument('--output',type=Path,required=True)\n", "a.add_argument('--output',type=Path,required=True);a.add_argument('--checkpoint',type=Path,required=True)\n")
    ab = replace_once(ab, 'asyncio.run(retrieve(a.prepared,a.output))', 'asyncio.run(retrieve(a.prepared,a.output,a.checkpoint))')
    ab = replace_once(ab, 'score(a.prepared,a.results,a.data,a.output)', 'score(a.prepared,a.results,a.data,a.output,a.checkpoint)')
    ast.parse(ab)
    return ca, ab

def main():
    p=argparse.ArgumentParser();p.add_argument('checkout',type=Path);p.add_argument('--check',action='store_true');a=p.parse_args()
    root=a.checkout.resolve(); ca,ab,gate=(root/x for x in (CA,AB,GATE))
    if gate.exists(): raise FileExistsError(gate)
    cc,aa=modify(ca.read_text(),ab.read_text());ast.parse(cc)
    data=Path(__file__).with_name('portfolio_acceptance.py').read_text();ast.parse(data)
    if not a.check:
        ca.write_text(cc);ab.write_text(aa);gate.write_text(data)
    print('overlay context and Python syntax verified; ' + ('no writes' if a.check else 'local checkout updated'))
if __name__=='__main__':main()
