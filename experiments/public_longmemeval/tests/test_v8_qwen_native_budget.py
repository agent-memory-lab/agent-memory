import json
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
    assert runtime.receipts==[]
    assert "1,2: Friday" in MultiReader.render(packet)
    assert '"e":[[1,"A"],[2,"B"]]' in MultiReader.render(packet)
