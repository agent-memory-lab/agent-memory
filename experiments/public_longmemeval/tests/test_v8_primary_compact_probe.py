"""Only compact a fixed non-update primary; never remove a detected update."""
import json

from test_v8_minimum_evidence import fixture
from agent_memory.retrieval.minimum_evidence import minimum_evidence
from agent_memory.retrieval.premise_discovery import ranked_evidence
from experiments.public_longmemeval.v8_envelope_development_probe import (
    primary_compact_plan, require_primary_and_updates,
)


def size(prompt):
    return sum(len(e["text"]) for e in json.loads(prompt)["evidence"])


def test_same_primary_compacts_only_non_update_gaps():
    question = "When does Atlas open?"
    base = "Atlas opens Monday." + " The archive is tidy." * 12 + " Atlas schedule Monday."
    update = "Atlas moved to Friday. Except during holidays."
    bundle = fixture(base, update)
    diagnostic = {}
    packet = ranked_evidence(question, bundle, count_input=size,
                             input_budget=len(base), item_limit=8, diagnostics=diagnostic)
    assert packet.status == "over_budget"
    premises, updates = primary_compact_plan(question, bundle, diagnostic, packet)
    assert premises and {r.source_id for r in updates} == {"1"}
    compact = minimum_evidence(bundle, question, premises, count_input=size,
                               input_budget=len(base), item_limit=8)
    assert compact.status == "covered"
    assert compact.input_tokens < len(base)
    assert {r.source_id for r in compact.citations} == {"0", "1"}
    require_primary_and_updates(compact, premises, updates)


def test_no_relaxation_of_dependent_all():
    question = "When does Atlas open?"
    bundle = fixture("Atlas opens Monday.", "Correction: Friday.")
    diagnostic = {}
    packet = ranked_evidence(question, bundle, count_input=size,
                             input_budget=5, item_limit=8, diagnostics=diagnostic)
    assert diagnostic["branch"] == "dependent_all"
    assert primary_compact_plan(question, bundle, diagnostic, packet) == (None, ())
