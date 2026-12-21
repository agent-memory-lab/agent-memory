"""No inference or benchmark access."""
from dataclasses import replace
import json
from types import SimpleNamespace
import pytest

from experiments.public_longmemeval import v8_time_anchor as a
from experiments.public_longmemeval import v8_multisource_reader as multi


def test_controlled_pairs_no_source_rewrite():
    rows = sorted(a.cases(), key=lambda row: row[0])
    assert len(rows) == 14
    for i in range(0, len(rows), 2):
        group = rows[i:i+2]
        assert group[0][0] == group[1][0]
        left, right = (r[1] for r in group)
        assert a.packet(left) == a.packet(right)
        assert int(left.asked != right.asked) + sum(x != y for x, y in zip(left.sources, right.sources)) == 1
        raw, dated = a.prompts(left, a.packet(left), multi)
        other, changed = a.prompts(right, a.packet(right), multi)
        assert raw == other and dated != changed
        assert left.asked in dated
        assert all(t in dated and d in dated for _, d, t in left.sources)


@pytest.mark.parametrize("key,value", [("id", "other"), ("revision", "xxxx"), ("text", "new"),
                                       ("start", 1), ("end", 1), ("occurred_at", "2026-09-10")])
def test_untrusted_fields(key, value):
    host = next(a.cases())[1]
    packet = a.packet(host)
    packet["evidence"][0][key] = value
    with pytest.raises(ValueError):
        a.prompts(host, packet, multi)


def test_date_and_occurrence_integrity():
    h = next(a.cases())[1]
    for wrong in (replace(h, asked="2026-01-01"), replace(h, asked="2026-02-31"),
                  replace(h, sources=h.sources*2), replace(h, sources=())):
        with pytest.raises(ValueError):
            a.prompts(wrong, a.packet(wrong), multi)
    for field in ("evidence", "question"):
        p = a.packet(h)
        p[field] = None
        with pytest.raises(ValueError):
            a.prompts(h, p, multi)


def test_attribution_and_abstention():
    assert a.assess("2,1: 5 days.", 2, (5, (1, 2)))["pass_both"]
    assert a.assess("ABSTAIN", 1, (None, ()))["pass_both"]
    assert a.assess("1: 2", 1, (None, ()))["false_return"]
    assert a.assess("ABSTAIN", 1, (2, (1,)))["false_reject"]
    assert not a.assess("1: 5", 2, (5, (2,)))["pass_both"]
    for s in ("0: 5", "1: 5", "1,1: 5", "1,2: 5\n2: 6", "3,2: 5", "1,2: 15", "1,2: 5 or 6"):
        assert not a.assess(s, 2, (5, (1, 2)))["pass_both"]


def test_exact_preflight_and_cache(monkeypatch, capsys):
    usage = a.Counter()
    def predict(p):
        usage.update(calls=1, input=256, output=3)
        return SimpleNamespace(text="ABSTAIN", input_tokens=256, output_tokens=3)
    monkeypatch.setattr(multi, "load", lambda _: (lambda p: 257, predict, usage))
    with pytest.raises(ValueError):
        a.run(None, multi)
    assert not usage
    monkeypatch.setattr(multi, "load", lambda _: (lambda p: 256, predict, usage))
    a.run(None, multi)
    report = json.loads(capsys.readouterr().out.split("ANCHOR_RESULT ")[1])
    assert report["native"]["pass_both"] == report["dated"]["pass_both"] == 2
    assert report["native"]["input"] == 14 * 256
    assert 0 < report["physical"]["calls"] <= 21
