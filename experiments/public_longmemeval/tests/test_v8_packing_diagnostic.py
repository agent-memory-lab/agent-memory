import asyncio
import json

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
    (tmp_path / diagnostic.PACKET).write_text("{}", encoding="utf-8")
    def forbidden(*args):
        pytest.fail("must not load labels or projection before frozen hash verification")
    monkeypatch.setattr(diagnostic, "load_blind", forbidden)
    monkeypatch.setattr(diagnostic.runner, "records", forbidden)
    with pytest.raises(ValueError):
        diagnostic.score(tmp_path, "0" * 64)


def test_distinct_projection_and_protocol_digests_through_freeze_and_score(tmp_path, monkeypatch):
    # Exercise the real historical-control validator, without public labels or model calls.
    dev, ca, selection, runner = (diagnostic.dev, diagnostic.ca,
                                  diagnostic.selection, diagnostic.runner)
    prepared = runner.MANIFEST_SHA256
    blind = "b" * 64
    assert blind != prepared
    queries = {f"case-{i:024x}": {"question": "one"} for i in range(50)}
    identity = {"git_revision": "synthetic-test"}
    common = dict(split="development", window_mode="turn-aligned", cases=50,
                  prepared_manifest_sha256=prepared, dataset_revision=selection.DATASET_REVISION,
                  dataset_sha256=selection.DATASET_SHA256,
                  estimated_content_token_cap=dev.TOKEN_BUDGET, item_limit=dev.ITEM_LIMIT,
                  window_token_cap=dev.CHUNK_BUDGET, model_calls=0, model_tokens=0,
                  model_api_cost_usd=0, core_identity=identity)
    delivery = dict(ranking=[], estimated_content_tokens=0, delivered_items=0,
                    session_window_chars={}, delivered_window_chars={}, window_spans={})
    trace = dict(common, protocol=ca.PROTOCOL, runner_sha256=runner.public.sha(ca.__file__),
                 rows=[dict(case_id=cid, stages={s: {} for s in ca.STAGES},
                            delivery=delivery) for cid in queries])
    matched = dict(common, protocol=dev.ALIGNED_PROTOCOL,
                   runner_sha256=runner.public.sha(dev.__file__),
                   rows=[dict(case_id=cid, arm=arm, **delivery)
                         for cid in queries for arm in dev.ARMS])
    with pytest.raises(selection.ControlDrift) as rejected:
        selection.controls(trace, matched, set(queries), prepared)
    monkeypatch.setattr(diagnostic, "REJECTED_V2", rejected.value.report["actual"])
    monkeypatch.setattr(diagnostic, "core_identity", lambda: identity)
    monkeypatch.setattr(diagnostic, "route", lambda question: "v2")
    manifest = {"prepared_manifest_sha256": prepared}
    monkeypatch.setattr(diagnostic, "load_blind", lambda root: (blind, manifest, queries, {}))
    dev.write_new(tmp_path / "candidates.json", trace)
    dev.write_new(tmp_path / "matched.json", matched)
    dev.write_new(tmp_path / "control-drift.json", rejected.value.report)

    asyncio.run(diagnostic.freeze(tmp_path))
    packet = tmp_path / diagnostic.PACKET
    frozen = json.loads(packet.read_bytes())
    assert frozen["blind_sha256"] == blind
    assert not frozen["historical_match"]
    assert frozen["quality_acceptance"] is False

    class LabelsBoundary(Exception):
        pass

    def stop_at_labels(root):
        raise LabelsBoundary()

    monkeypatch.setattr(runner, "records", stop_at_labels)
    with pytest.raises(LabelsBoundary):
        diagnostic.score(tmp_path, runner.public.sha(packet))
    manifest["prepared_manifest_sha256"] = blind
    with pytest.raises(ValueError, match="prepared protocol digest mismatch"):
        diagnostic.score(tmp_path, runner.public.sha(packet))
