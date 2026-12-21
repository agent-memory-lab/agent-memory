import json
import pytest
from experiments.public_longmemeval import v8_qwen_oracle as o

def test_family_uses_actual_rendered_order_and_nonmonotone_cost():
    texts={"a":"user: alpha", "b":"assistant: beta"}
    gold={"a":(6,11),"b":(11,15)}
    def count(s):
        data=json.loads(s.split("<|im_start|>user\n",1)[1].split("<|im_end|>",1)[0])
        vals=[x[1] for x in data["e"]]
        if len(vals)==1:
            return 100
        assert vals[0].endswith("beta") and vals[1].endswith("alpha")
        return 250 if vals==["assistant: beta","user: alpha"] else 270
    out=o.family("question",["b","a"],texts,gold,count)
    assert out==dict(min_all=250,max_turns={256:2,384:2,512:2},trials=8)

def test_missing_source_not_counted_as_feasible():
    out=o.family("question",["a"],{"a":"user: alpha"},{"a":(6,11),"b":(0,1)},lambda _:100)
    assert out["min_all"] is None
    assert out["max_turns"][256]==1

def test_bad_order_or_bounds_rejected():
    with pytest.raises(ValueError):
        o.family("q",["a","a"],{"a":"x"},{"a":(0,1)},lambda _:1)
    with pytest.raises(ValueError):
        o.family("q",["a"],{"a":"x"},{"a":(0,2)},lambda _:1)
