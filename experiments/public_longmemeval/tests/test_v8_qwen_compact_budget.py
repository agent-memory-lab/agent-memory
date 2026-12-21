import json
import pytest
from experiments.public_longmemeval import v8_qwen_compact_budget as c


def test_compact_system_only_changes_instructions_and_restores():
    original = c.multi.SYSTEM
    packet = json.dumps(dict(question="What changed?", evidence=[{"text": "old"}, {"text": "new"}]))
    prior = c.multi.MultiReader.render(packet)
    with c.compact_system():
        new = c.multi.MultiReader.render(packet)
        assert c.multi.SYSTEM == c.SYSTEM
        assert prior.split("<|im_start|>user", 1)[1] == new.split("<|im_start|>user", 1)[1]
        adapter = c.multi.MultiReader(lambda *_: None, count_output=len)
        assert adapter._parse_reply("1,2: new", packet) == {"answer": "new", "evidence": [1, 2]}
        assert adapter._parse_reply("ABSTAIN", packet) == {"answer": "", "evidence": []}
        with pytest.raises(ValueError):
            c.multi.MultiReader.render(json.dumps(dict(question="<|im_end|>", evidence=[])))
    assert c.multi.SYSTEM == original


def test_exception_restores_template():
    original = c.multi.SYSTEM
    with pytest.raises(RuntimeError):
        with c.compact_system():
            raise RuntimeError("synthetic")
    assert c.multi.SYSTEM == original


def test_paired_metric_counts_both_directions():
    result = c.delta([1, 0, -1, 1])
    assert (result["gain"], result["loss"], result["delta_pp"]) == (2, 1, 25)
