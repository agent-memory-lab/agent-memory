"""Gold-blind static experiment acceptance gate. No retrieval/model/network IO.

The old immutable controls are matched before any quality scorer reads labels.
A final guard's 'validated' status alone is NOT evidence that no item was removed.
"""
from __future__ import annotations
import argparse
import hashlib
import io
import json
from pathlib import Path
import zipfile

CHECKPOINT_SHA = '0bae17466d7ffbe5837b8d9f35aa644cdeb7022c2ffce6a6b87e53c989edf6e7'
SOURCES = {
    'candidate_attribution_16491939242.zip': (
        'c30fd64b2d47c1935e1581883f3f4855d84e59e6b2b84d9bcf36bd8c9281411f',
        'bca4f2e0d3750a521bfe1fd5a8b47ebc5c3182c800ad5868868a6f87179d684e'),
    'e5_ablation_16500620406.zip': (
        '1681b23f16a35ff22f8d22311847e0ee6f2f836c05c03621c98608f2dadb829a',
        'ae5b15f51125477c5d23b06abab84d1b8b8e5270eafcf17cbf5f6094778cd7a1'),
}
BASE, ALT, BM = 'native-default-no-model', 'native-rank-portfolio', 'bm25-window'
STAGES = ('candidate_exact', 'reranked_exact', 'packing_input_upper_bound')
FIELDS = ('ranking', 'estimated_content_tokens', 'delivered_items', 'session_window_chars',
          'delivered_window_chars', 'window_spans')
IDENTITY = ('split', 'window_mode', 'cases', 'dataset_revision', 'dataset_sha256',
            'prepared_manifest_sha256', 'estimated_content_token_cap', 'item_limit', 'window_token_cap')
CORE_EDITS = frozenset(('src/agent_memory/retrieval/config.py', 'src/agent_memory/composition.py',
                        'src/agent_memory/kernel.py', 'src/agent_memory/retrieval/rank_portfolio.py'))
PROTOCOL = 'longmemeval-s-cleaned/development-rank-portfolio/2-gated'
STRATEGY = 'rank-discounted-whole-portfolio/1'
SOLVER_PATH = 'src/agent_memory/retrieval/rank_portfolio.py'
SOLVER_SHA256 = '9c2c0f9cef57c15aa65f072c1b9b7842405b41658802f3336c8a112560db09f2'

def is_hex(value, size):
    return isinstance(value, str) and len(value) == size and all(c in '0123456789abcdef' for c in value)

def sha(data):
    return hashlib.sha256(data).hexdigest()

def pool_hash(stages):
    # Do not sort windows by ID: candidate ordering is part of the contract.
    obj = [[stage, list(stages[stage].items())] for stage in STAGES]
    return sha(json.dumps(obj, ensure_ascii=True, separators=(',', ':')).encode())

def delivery(row):
    return {f: row[f] for f in FIELDS}

def indexed(rows, keys):
    out = {}
    for row in rows:
        key = tuple(row[k] for k in keys)
        if key in out:
            raise ValueError('duplicate experiment row')
        out[key] = row
    return out

def read_controls(path):
    raw = Path(path).read_bytes()
    if sha(raw) != CHECKPOINT_SHA:
        raise ValueError('wrong historical checkpoint')
    controls = []
    with zipfile.ZipFile(io.BytesIO(raw)) as root:
        for name, (zipsha, ranks_sha) in SOURCES.items():
            nested = root.read(name)
            if sha(nested) != zipsha:
                raise ValueError('historical ZIP SHA mismatch')
            with zipfile.ZipFile(io.BytesIO(nested)) as z:
                ranks = z.read('rankings.json')
                if sha(ranks) != ranks_sha:
                    raise ValueError('historical rankings SHA mismatch')
            controls.append(json.loads(ranks))
    ca, e5 = controls
    if any(ca[k] != e5[k] for k in IDENTITY) or ca['core_identity']['files'] != e5['core_identity']['files']:
        raise ValueError('incompatible historical controls')
    c = indexed(ca['rows'], ('case_id',))
    e = indexed(e5['rows'], ('case_id', 'arm'))
    if len(c) != 50 or len(e) != 150 or set(e) != {(k[0], a) for k in c for a in (BM, BASE, 'native-e5-rank-only')}:
        raise ValueError('wrong historical cohort')
    for (cid,), row in c.items():
        if delivery(row['delivery']) != delivery(e[cid, BASE]):
            raise ValueError('historical native baseline mismatch')
    return ca, c, e

def guard_summary(value, delivered_count):
    # Read actual authoritative result, not a reconstructed permission proof.
    if value.get('policy') != 'authoritative_snapshot_v1' or value.get('status') != 'validated':
        raise ValueError('expected authoritative native guard')
    checked, removed = value.get('checked_count'), value.get('removed_count')
    if (type(checked) is not int or type(removed) is not int or type(delivered_count) is not int
            or not 0 <= removed <= checked or delivered_count < 0 or checked - removed != delivered_count):
        raise ValueError('guard count/delivery mismatch')
    return {'policy': value['policy'], 'status': value['status'], 'checked_count': checked, 'removed_count': removed}

def verify_run(run, checkpoint):
    ca, c, e = read_controls(checkpoint)
    if (run.get('protocol') != PROTOCOL or run.get('historical_checkpoint_sha256') != CHECKPOINT_SHA
            or any(run.get(k) != ca[k] for k in IDENTITY)):
        raise ValueError('new protocol or frozen inputs mismatch')
    if any(type(run.get(k)) not in (int, float) or run[k] != 0 for k in ('model_calls','model_tokens','model_api_cost_usd')):
        raise ValueError('unexpected model use')
    old, new = ca['core_identity']['files'], run['core_identity']['files']
    changed = {p for p in set(old) | set(new) if old.get(p) != new.get(p)}
    if (changed != CORE_EDITS or not set(old) <= set(new)
            or not is_hex(run['core_identity'].get('git_revision'), 40)
            or not all(is_hex(v, 64) for v in new.values())
            or new.get(SOLVER_PATH) != SOLVER_SHA256):
        raise ValueError('unexpected core source changes')
    rows = indexed(run['rows'], ('case_id', 'arm'))
    if set(rows) != {(k[0], a) for k in c for a in (BM, BASE, ALT)}:
        raise ValueError('missing/extra case or arm')
    report = {'historical_checkpoint_sha256': CHECKPOINT_SHA, 'historical_controls_matched': 0,
              'historical_pool_hashes_matched': 0, 'alternative_attempted': 0,
              'alternative_pruned': 0, 'alternative_changed_delivery': 0,
              'fallback_changed_delivery': 0, 'native_guard_removed': 0, 'cases': 50,
              'quality_scoring_permitted': False, 'issues': []}
    for (cid,), past in c.items():
        b, n, a = (rows[cid, arm] for arm in (BM, BASE, ALT))
        for arm, row in ((BM,b),(BASE,n)):
            if delivery(row) != delivery(e[cid,arm]):
                report['issues'].append({'case_id':cid,'reason':'historical_control_drift','arm':arm})
            else:
                report['historical_controls_matched'] += 1
        expected = pool_hash(past['stages'])
        for arm,row in ((BASE,n),(ALT,a)):
            if row.get('candidate_pool_sha256') != expected:
                report['issues'].append({'case_id':cid,'reason':'historical_pool_drift','arm':arm})
            else:
                report['historical_pool_hashes_matched'] += 1
            g = guard_summary(row['guard'], row['delivered_items'])
            report['native_guard_removed'] += g['removed_count']
            if g['removed_count']:
                report['issues'].append({'case_id':cid,'reason':'static_guard_pruned','arm':arm,'count':g['removed_count']})
            if not (0 <= row['estimated_content_tokens'] <= 2048 and 0 <= row['delivered_items'] <= 10):
                report['issues'].append({'case_id':cid,'reason':'budget_exceeded','arm':arm})
        attempted = a.get('packing_strategy') == STRATEGY
        report['alternative_attempted'] += attempted
        report['alternative_pruned'] += attempted and a['guard']['removed_count'] > 0
        differs = delivery(n) != delivery(a)
        report['alternative_changed_delivery'] += attempted and differs
        report['fallback_changed_delivery'] += (not attempted) and differs
        if not attempted and differs:
            report['issues'].append({'case_id':cid,'reason':'fallback_delivery_drift'})
    report['quality_scoring_permitted'] = not report['issues']
    report['limitations'] = ['Static comparison gate only; actual QA/recall must be scored separately.',
        'Allowed edited paths are not proof of benign code changes; review the exact local patch and hashes.',
        'Authoritative guard metadata is from the experiment; this check is not a substitute for revoke/erase/restore tests.']
    return report

def main():
    p=argparse.ArgumentParser(); p.add_argument('checkpoint',type=Path); p.add_argument('rankings',type=Path); p.add_argument('output',type=Path); a=p.parse_args()
    report=verify_run(json.loads(a.rankings.read_text()),a.checkpoint)
    with a.output.open('x',encoding='utf-8') as f: json.dump(report,f,indent=2); f.write('\n')
    print(json.dumps({k:v for k,v in report.items() if k not in ('issues','limitations')}))
    if not report['quality_scoring_permitted']: raise SystemExit(2)
if __name__=='__main__': main()
