import json
from types import SimpleNamespace
import pytest
from experiments.public_longmemeval.v8_qwen_native_budget import bind
from experiments.public_longmemeval.v8_multisource_reader import MultiReader

def test_exact_render_count_is_bound_to_actual_reader():
    calls=[]
    def count(s):
        calls.append(s)
        return len(s.split())
    runtime,reader=bind(count)
    packet=json.dumps(dict(question="What changed?",evidence=[{"text":"A"},{"text":"B"}]))
    # Bound input counter must use the exact rendered chat prompt, not
    # a different tokenizer or the compact source text alone.
    assert reader.exact_input_budget==256
    query = SimpleNamespace(request_id="native-budget-test")
    counter = reader.evidence_counter(query, 256)
    rendered = MultiReader.render(packet)
    assert counter(packet) == len(rendered.split())
    assert calls == [rendered]
    assert runtime.receipts == ()
    assert "1,2: Friday" in rendered
    assert '"e":[[1,"A"],[2,"B"]]' in rendered
    for invalid in (0, 257, True):
        with pytest.raises(ValueError):
            reader.evidence_counter(query, invalid)
    assert calls == [rendered]
    assert runtime.receipts == ()
