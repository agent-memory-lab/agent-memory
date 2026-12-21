from types import SimpleNamespace
import pytest
from experiments.public_longmemeval import v8_context_key as k


def record():
    return {"case_id":"test", "sessions":[
        {"source_id":"s0","occurred_at":"2025-01-01T00:00:00+00:00","turns":[
            {"role":"user","content":"Which venue hosts the Atlas conference?"},
            {"role":"assistant","content":"The Blue Hall."},
            {"role":"user","content":"Thank you."},
            {"role":"user","content":"My breakfast was oatmeal."}]},
        {"source_id":"s1","occurred_at":"2025-01-02T00:00:00+00:00","turns":[
            {"role":"assistant","content":"Independent note."}]}]}


def test_key_is_not_source_value_and_no_cross_session_context():
    originals,keys,deps = k.context_keys(record())
    by_id = {r.source_id:r for r in keys}
    assert "Atlas conference" in by_id["s0.t0001"].text
    assert originals["s0.t0001"].text == "assistant: The Blue Hall."
    assert deps["s0.t0001"] == ("s0.t0001","s0.t0000")
    assert by_id["s0.t0003"] == originals["s0.t0003"]
    assert by_id["s1.t0000"] == originals["s1.t0000"]
    assert "Blue Hall" not in by_id["s0.t0000"].text
    arms,_ = k.ranked("Which venue hosts the Atlas conference?",record())
    for arm,rows in arms.items():
        assert len(rows)<=k.src.DEPTH
        assert len({r.source_id for r in rows})==len(rows)
        assert all(r == originals[r.source_id] for r in rows)
    assert any(r.source_id=="s0.t0001" for r in arms["context_key"])


def test_labels_rejected_before_key_construction():
    row=record()
    row["sessions"][0]["turns"][0]["has_answer"]=True
    with pytest.raises(ValueError):
        k.context_keys(row)


def test_time_filter_is_before_keys_and_rank():
    row=record()
    q={"case_id":"test","question":"Atlas conference","question_date":"2025-01-01T12:00:00+00:00"}
    receipts={s["source_id"]:s["occurred_at"] for s in row["sessions"]}
    before=k.visible(q,row,receipts)
    injected,new=k.stress(q,row,receipts)
    assert k.visible(q,injected,new)==before
    _,keys,deps=k.context_keys(before)
    assert all(r.source_id.startswith("s0.") for r in keys)
    assert all(x.startswith("s0.") for d in deps.values() for x in d)


def test_previous_key_is_bounded():
    row=record()
    row["sessions"][0]["turns"][0]["content"]=" ".join(["term"]*200+["tailmarker"])
    originals,keys,_=k.context_keys(row)
    by_id={r.source_id:r for r in keys}
    assert "tailmarker" in originals["s0.t0000"].text
    assert "tailmarker" not in by_id["s0.t0001"].text
    assert len(by_id["s0.t0001"].text.split())-len(originals["s0.t0001"].text.split())==96
