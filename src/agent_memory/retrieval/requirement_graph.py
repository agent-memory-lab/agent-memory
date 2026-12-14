"""Opt-in, host-declared temporal dependency graph over an existing QueryContract.

Edges constrain readiness and search, not truth or authorization. Only temporal
results are derived here; their actual computation stays in the trusted temporal
resolver. No inference of edges from model text, closed-world or persistence.
"""
from dataclasses import dataclass

from .evidence_research_contracts import EvidenceGap, QueryContract, bounded_text, digest


@dataclass(frozen=True, slots=True)
class EvidenceRequirementGraph:
    contract_fingerprint: str
    dependencies: tuple[tuple[str, tuple[str, ...]], ...]

    def __post_init__(self):
        fp = self.contract_fingerprint
        if type(fp) is not str or len(fp) != 64 or any(c not in '0123456789abcdef' for c in fp):
            raise ValueError('invalid_requirement_graph_fingerprint')
        if type(self.dependencies) is not tuple or not 1 <= len(self.dependencies) <= 16:
            raise ValueError('bounded_requirement_graph_required')
        edges = {}
        for row in self.dependencies:
            if type(row) is not tuple or len(row) != 2:
                raise ValueError('invalid_dependency_row')
            node, parents = row
            bounded_text(node, 'dependency_node', 128)
            if (node in edges or type(parents) is not tuple
                    or not 1 <= len(parents) <= 15):
                raise ValueError('invalid_dependency_node')
            for parent in parents:
                bounded_text(parent, 'dependency_parent', 128)
            if node in parents or len(set(parents)) != len(parents):
                raise ValueError('invalid_dependency_parent')
            edges[node] = tuple(sorted(parents))
        if len(set(edges) | {p for parents in edges.values() for p in parents}) > 16:
            raise ValueError('requirement_graph_node_limit')
        object.__setattr__(self, 'dependencies', tuple(sorted(edges.items())))
        self._order()  # Reject cycles even before binding to the query.

    @classmethod
    def for_contract(cls, contract, dependencies):
        if type(contract) is not QueryContract:
            raise ValueError('host_query_contract_required')
        graph = cls(contract.fingerprint, dependencies)
        graph.validate_contract(contract)
        return graph

    @property
    def fingerprint(self):
        return digest(('requirement-graph/1', self.contract_fingerprint, self.dependencies))

    def _order(self):
        edges = dict(self.dependencies)
        visited, visiting, order = set(), set(), []

        def visit(node):
            if node in visiting:
                raise ValueError('cyclic_requirement_graph')
            if node in visited:
                return
            visiting.add(node)
            for parent in edges.get(node, ()):
                visit(parent)
            visiting.remove(node)
            visited.add(node)
            if node in edges:
                order.append(node)

        for node in edges:
            visit(node)
        return tuple(order)

    def validate_contract(self, contract):
        if (type(contract) is not QueryContract
                or contract.fingerprint != self.contract_fingerprint
                or contract.registered_question is not None):
            raise ValueError('requirement_graph_contract_mismatch')
        reqs = {r.id: r for r in contract.requirements}
        if any(r.kind not in ('fact', 'temporal') for r in reqs.values()):
            raise ValueError('requirement_graph_closed_world_unsupported')
        for node, parents in self.dependencies:
            if node not in reqs or any(p not in reqs for p in parents):
                raise ValueError('unknown_dependency_requirement')
            if reqs[node].kind != 'temporal':
                raise ValueError('derived_temporal_requirement_required')

    def ready_support(self, contract, support):
        """Filter structurally premature derived support before temporal callbacks.

        Parent computations may still be unresolved. Actual temporal values and
        transitive evidence keys are checked again after the trusted resolver.
        """
        self.validate_contract(contract)
        ready = dict(support)
        edges = dict(self.dependencies)
        for node in self._order():
            parents = edges[node]
            if (any(not ready.get(parent) for parent in parents)
                    or not {key for parent in parents for key in ready[parent]} <= set(ready.get(node, ()))):
                ready.pop(node, None)
        return ready

    def propagate_missing(self, contract, missing, support, temporal):
        """Revoke readiness when a prerequisite or its evidence lineage is absent.

        Inputs are the loop's already type/identity-checked support references
        and temporal results. A derived result must cite every prerequisite key,
        recursively, not just a convenient subset. This is not semantic proof.
        """
        self.validate_contract(contract)
        unresolved = set(missing)
        edges = dict(self.dependencies)
        for node in self._order():
            parents = edges[node]
            if any(parent in unresolved or not support.get(parent) for parent in parents):
                unresolved.add(node)
                continue
            required = {key for parent in parents for key in support[parent]}
            resolution = temporal.get(node)
            if (not required <= set(support.get(node, ())) or resolution is None
                    or not required <= set(resolution.evidence_keys)):
                unresolved.add(node)
        return tuple(r.id for r in contract.requirements if r.id in unresolved)

    def next_gaps(self, contract, missing, attempted):
        """Search only unresolved leaf requirements; host route order is authoritative.

        No repeated (requirement, route) pair. A computed node with no searchable
        missing prerequisite is deliberately not turned into a text search.
        """
        self.validate_contract(contract)
        unresolved, derived = set(missing), dict(self.dependencies)
        gaps = []
        for r in contract.requirements:
            if r.id not in unresolved or r.id in derived:
                continue
            route = next((route for route in r.allowed_routes if (r.id, route) not in attempted), None)
            if route is not None:
                gaps.append(EvidenceGap(r.id, route))
        return tuple(gaps)
