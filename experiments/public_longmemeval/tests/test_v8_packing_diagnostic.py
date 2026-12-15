import pytest

from experiments.public_longmemeval import v8_packing_diagnostic as diagnostic


def test_upstream_order_and_json_container_contract():
    stages = diagnostic.ca.STAGES[:-1]
    first = {"stages": {s: {"a": [(0, 5)], "b": [(0, 5)]} for s in stages}}
    same = {"stages": {s: {"a": [[0, 5]], "b": [[0, 5]]} for s in stages}}
    assert not diagnostic.changed_stages(first, same)
    same["stages"][stages[0]] = {"b": [[0, 5]], "a": [[0, 5]]}
    assert diagnostic.changed_stages(first, same) == [stages[0]]


def test_route_uses_only_question_requirements(monkeypatch):
    from agent_memory.retrieval.evidence_research_contracts import QueryContract

    seen = []
    def requirements(query):
        seen.append(query.text)
        return ("endpoint",) if query.text == "two" else ()

    monkeypatch.setattr(QueryContract, "independent_requirements", staticmethod(requirements))
    assert diagnostic.route("one") == "v2"
    assert diagnostic.route("two") == "v5"
    assert seen == ["one", "two"]


def test_score_rejects_unbound_packet_before_labels(tmp_path, monkeypatch):
    (tmp_path / diagnostic.PACKET).write_text("{}")
    def forbidden(*args):
        pytest.fail("must not load labels or projection before frozen hash verification")
    monkeypatch.setattr(diagnostic, "load_blind", forbidden)
    monkeypatch.setattr(diagnostic.runner, "records", forbidden)
    with pytest.raises(ValueError):
        diagnostic.score(tmp_path, "0" * 64)
