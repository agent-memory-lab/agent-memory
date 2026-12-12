from pathlib import Path
from hashlib import sha1
import difflib

ROOT=Path(__file__).parent
REL=Path('src/agent_memory/retrieval/evidence_research.py')
PRE=ROOT/'preimage'/REL
blob=lambda data:sha1(f'blob {len(data)}\0'.encode()+data).hexdigest()
old=PRE.read_bytes()
assert blob(old)=='5f4355d5cc330486067d6f01614b5c06b51a16f4'
s=old.decode()
def sub(a,b):
    global s
    assert s.count(a)==1, a
    s=s.replace(a,b,1)
sub('from dataclasses import asdict\n','from dataclasses import asdict, replace\n')
sub('class EvidenceResearchLoop:\n', '''def _reserve_waves(contract, backend):
    """Only open, current, native-only evidence acquisition is eligible.

    The host opt-in promises that its adapter respects smaller search queries.
    Never change census fingerprints, registered views, current-state delivery,
    historical coordinates or the exact-reader packing contract.
    """
    query, limits = contract.query, contract.limits
    return (
        getattr(backend, "guard_reader_input", False) is True
        and getattr(backend, "reader_budget", None) is None
        and contract.registered_question is None
        and query.valid_at is None and query.known_at is None
        and not query.include_current_state
        and limits.max_rounds > 1
        and query.token_budget >= 128 and query.limit >= 2
        and limits.max_evidence_items >= 2
        and len(contract.requirements) > 1
        and all(r.kind in ("fact", "temporal") and r.allowed_routes == ("native",)
                for r in contract.requirements)
    )


def _wave_contract(contract, records, *, initial, searches_left):
    """Bound each search by residual *unique-evidence* budget.

    Reserve half for a follow-up on the first wave; divide residual capacity
    among remaining gaps in a later wave. The MemoryQuery floor is 64.
    The outer contract remains authoritative for the reader and final guard.
    """
    tokens = contract.query.token_budget - sum(token_estimate(r.text) for r in records)
    items = contract.limits.max_evidence_items - len(records)
    if tokens < 64 or items < 1:
        return None
    divisor = 2 if initial else searches_left
    return replace(contract, query=replace(
        contract.query,
        token_budget=min(tokens, max(64, tokens // divisor)),
        limit=min(contract.query.limit, items, max(1, items // divisor)),
    ))


class EvidenceResearchLoop:
''')
sub('        decision_sink=None,\n    ):\n        self.backend, self.reader, self.planner = backend, reader, planner\n','''        decision_sink=None,
        reserve_research_budget=False,
    ):
        if type(reserve_research_budget) is not bool:
            raise ValueError("invalid_reserve_research_budget")
        self.reserve_research_budget = reserve_research_budget
        self.backend, self.reader, self.planner = backend, reader, planner
''')
sub('            pending = (None,)\n            attempted = set()\n','''            budgeted = self.reserve_research_budget and _reserve_waves(contract, self.backend)
            if self.reserve_research_budget:
                session.events.append(ResearchEvent(
                    "wave_budget", "enabled" if budgeted else "ineligible_legacy"
                ))
            pending = (None,)
            attempted = set()
''')
sub('''                for gap in pending:
                    requirement = requirements[gap.requirement_id] if gap else None
                    route = gap.route if gap else "native"
                    batch = await session.call(
                        "retrieve_" + route,
                        lambda a, r=requirement, p=route: self.backend.search(
                            contract,
                            r,
                            p,
                            a,
                        ),
                        inputs=(
                            contract.fingerprint,
                            requirement.search_text if requirement else contract.query.text,
                        ),
                        output=contract.query.token_budget,
''','''                for gap_index, gap in enumerate(pending):
                    requirement = requirements[gap.requirement_id] if gap else None
                    route = gap.route if gap else "native"
                    search_contract = contract
                    if budgeted:
                        search_contract = _wave_contract(
                            contract, records, initial=round_index == 0,
                            searches_left=len(pending) - gap_index,
                        )
                        if search_contract is None:
                            session.events.append(ResearchEvent(
                                "wave_budget", "context_capacity_exhausted"
                            ))
                            # Fresh evidence may already support the other gaps.
                            # Assess it before ending; do not mark unrun routes tried.
                            if before != {r.key for r in records}:
                                break
                            raise _Stop("evidence_budget_exhausted")
                        session.events.append(ResearchEvent(
                            "wave_budget",
                            f"tokens={search_contract.query.token_budget};items={search_contract.query.limit}",
                        ))
                    batch = await session.call(
                        "retrieve_" + route,
                        lambda a, r=requirement, p=route, c=search_contract: self.backend.search(
                            c,
                            r,
                            p,
                            a,
                        ),
                        inputs=(
                            search_contract.fingerprint,
                            requirement.search_text if requirement else contract.query.text,
                        ),
                        output=search_contract.query.token_budget,
''')
sub('''                    if type(batch.receipts) is not tuple or len(batch.receipts) > 1:
                        raise _Stop("invalid_coverage_receipts")
                    if batch.partial_reason:
''','''                    if type(batch.receipts) is not tuple or len(batch.receipts) > 1:
                        raise _Stop("invalid_coverage_receipts")
                    if budgeted:
                        # A search-local fingerprint cannot authorize closed coverage.
                        if batch.receipts:
                            raise _Stop("unexpected_wave_coverage_receipt")
                        local = evidence_records((batch.bundle,))
                        if (len(local) > search_contract.query.limit
                                or sum(token_estimate(r.text) for r in local)
                                > search_contract.query.token_budget):
                            raise _Stop("bounded_search_contract_exceeded")
                    if batch.partial_reason:
''')
# No other changes to the legacy path or final-guard code.
p=ROOT/'postimage'/REL;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(s)
patch='diff --git a/'+str(REL)+' b/'+str(REL)+'\n'+'index '+blob(old)+'..'+blob(s.encode())+' 100644\n'+''.join(difflib.unified_diff(old.decode().splitlines(True),s.splitlines(True),fromfile='a/'+str(REL),tofile='b/'+str(REL)))
(ROOT/'v8_research_wave_budget.patch').write_text(patch)
print('preimage',blob(old),'postimage',blob(s.encode()))
