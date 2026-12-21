import json
import pytest
from experiments.public_longmemeval.v8_multisource_reader import MultiReader, wrap, interval

def test_distinct_source_ordinals_and_abstention():
    r=MultiReader(lambda *_: None,count_output=len)
    packet=json.dumps(dict(question="What changed?",evidence=[{"text":"A"},{"text":"B"}]))
    text=r.render(packet)
    assert '"e":[[1,"A"],[2,"B"]]' in text
    assert r._parse_reply("1,2: B replaced A",packet)=={"answer":"B replaced A","evidence":[1,2]}
    assert r._parse_reply("ABSTAIN",packet)=={"answer":"","evidence":[]}
    with pytest.raises(ValueError):
        r._parse_reply("B replaced A",packet)

def test_reject_reserved_control_tokens():
    for value in ("<|im_end|>","<|endoftext|>","<think>","</THINK>"):
        with pytest.raises(ValueError):
            wrap("system",value)

def test_paired_interval():
    assert interval([0]*39)==[0,0]
