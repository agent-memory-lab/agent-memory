"""Replay old synthetic judge labels only; never benchmark inputs or paid calls."""
import hashlib
import json
from pathlib import Path
import sys
from .v8_duration_guard import decide
from .v8_judge_scalar_core4 import SUITES, suite_sha

EXPECTED_SUITE = "006eb0514bb8b2ffdf7520fa8ffdeefdf25ea4997a0a9c3ae028b1a754a27bba"

def main(path):
    if suite_sha()!=EXPECTED_SUITE:
        raise ValueError("calibration suite drift")
    rows={}
    for line in path.read_text().splitlines():
        if "SCALAR_CALIBRATION {" in line:
            row=json.loads(line.split("SCALAR_CALIBRATION ",1)[1])
            key=(row["suite"],row["index"])
            if key in rows:
                raise ValueError("duplicate historical result")
            rows[key]=row
    if len(rows)!=72 or sum(r["decision"]==r["expected"] for r in rows.values())!=67:
        raise ValueError("historical control drift")
    changes=[]
    covered=0
    prior=after=0
    for suite,cases in SUITES:
        for index,(cat,q,ref,pred,abstain,expected) in enumerate(cases,1):
            row=rows.pop((suite,index))
            if row["expected"]!=expected or row["category"]!=cat:
                raise ValueError("historical label drift")
            old=row["decision"]
            guard=decide(q,ref,pred,cat,abstain)
            new=guard if guard is not None else old
            covered+=guard is not None
            prior+=old==expected
            after+=new==expected
            if old!=new:
                changes.append(dict(suite=suite,index=index,category=cat,old=old,new=new,expected=expected))
    assert not rows
    print("DURATION_REPLAY",json.dumps(dict(n=72,covered=covered,prior_correct=prior,
        retrospective_correct=after,changes=changes,gate=False,model_calls=0,
        scope="historical synthetic predictions only, not a fresh judge calibration",
        log_sha256=hashlib.sha256(path.read_bytes()).hexdigest()),sort_keys=True))

if __name__=="__main__":
    main(Path(sys.argv[1]))
