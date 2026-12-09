# Comparing Agent Memory with other memory frameworks

[简体中文](FRAMEWORK_COMPARISON.zh-CN.md) · [README](../README.md)

**Agent Memory is strongest when an application needs to control which facts it may use as evidence changes.** It combines source-grounded admission, conditional and temporal state, correction, guarded delivery and deletion recovery. A Python + SQLite core makes those behaviors inspectable locally before adding models or services.

This compares documented architecture and supported behavior, checked on **2026-11-04**. Agent Memory's reviewed source is `0867f5d`, including upstream `5ce6734`. Other projects are described from the official sources linked below; their moving documentation is not a pinned or executed SDK comparison. Mem0 means **OSS**, and Graphiti means the **open-source engine**, not Mem0 Platform or Zep Cloud. Letta's current agent documentation and legacy v1 SDK are distinguished where relevant.

## Where each framework fits

The selection guidance is our assessment of these documented designs, not a measured ranking.

| Framework | Documented strengths | Agent Memory's advantage for a specific workload | When the other framework is a natural fit |
| --- | --- | --- | --- |
| **Mem0 OSS** | An embeddable memory API and self-hosted server, configurable LLM/embedding/storage components, and a history store. [Official overview](https://docs.mem0.ai/open-source/overview) | Explicit typed admission decisions and per-source correction/withdrawal rules when the application must inspect why a fact became usable. | An application primarily needs configurable memory ingestion and retrieval through the Mem0 ecosystem. |
| **Graphiti** | Entity/relationship graphs with episode provenance, bitemporal tracking, fact invalidation and semantic/keyword/graph retrieval. [Official repository](https://github.com/getzep/graphiti) | A basic Python + SQLite path with no graph backend, plus source-deletion replay into an offline backup. | Relationships, graph traversal and temporal graph construction are central to the application. |
| **Hindsight** | Retain builds contextual facts, records occurrence/learning time and consolidates observations with supporting evidence; Recall combines retrieval strategies. [Retain](https://hindsight.vectorize.io/developer/retain), [Recall](https://hindsight.vectorize.io/developer/retrieval) | Explicit host policies for supported conditions, authority and publication, with pending/contested/unknown outcomes that application code can inspect. | The application wants the retain/recall/reflect workflow and automatic observation consolidation. |
| **Letta** | Persistent agents own memory, tools and conversations; current documentation uses MemFS. The legacy v1 SDK also documents agent-editable or read-only memory blocks. [Stateful agents](https://docs.letta.com/concepts/stateful-agents), [v1 memory blocks](https://docs.letta.com/v1-sdk/memory/memory-blocks) | A memory library with a bounded evidence-bundle interface for a host that already owns agent execution and authorization. | Persistent agent identity, execution and memory should be managed together. |
| **LangMem** | Storage-independent extraction primitives, memory tools, background consolidation and prompt optimization; higher-level integration uses LangGraph stores and namespaces. [Overview](https://langchain-ai.github.io/langmem/), [Concepts](https://langchain-ai.github.io/langmem/concepts/conceptual_guide/) | Supplied SQLite/PostgreSQL implementations and explicit correction, final-delivery and restore contracts for applications that need those storage semantics. | An existing LangGraph application wants composable memory processing and prompt adaptation around its chosen store. |

Source tracking, time, structured memory and deletion APIs are shared concerns across this ecosystem. A capability absent from the cited page is not necessarily absent from the product. Equivalent end-to-end behavior needs testing through each supported API and configuration.

## Advantages you can inspect in this repository

| Advantage | What it gives an application | Implementation evidence and scope |
| --- | --- | --- |
| **Small local starting point** | Basic persistence and recall run without a model key, vector database or background service. | [Core dependencies](../pyproject.toml), [quickstart](../examples/quickstart.py). Zero third-party runtime dependencies applies to core; automatic extraction and integrations have their own requirements. |
| **Decisions before facts are used** | Distinguish accepted, pending and contested Atom candidates; inspect reasons and source evidence. | [Admission contract](ATOM_ADMISSION.md), [admission tests](../tests/test_atom_admission.py). Hosts provide predicates, policy and trusted source authority; stored confidence alone does not establish truth. |
| **Corrections preserve independent evidence** | Withdraw one contribution while retaining independent support. Losing evidence for a new value need not revive an old value whose termination has separate evidence. | [Contribution example](../examples/contribution_memory.py), [lifecycle tests](../tests/test_contribution_lifecycle.py). Uses the governed contribution path and explicit transition evidence. |
| **Conditions can remain unknown** | A preference with a project condition and exception is usable only when trusted context supports it. Missing context is visible to the caller. | [Conditional example](../examples/derived_contextual_observation.py), [condition tests](../tests/test_contextual_memory.py). Applies to supported operators and registered policies, not arbitrary natural-language rules. |
| **Time and current evidence both matter** | Query when a fact applied and what was known then; current erasure still constrains historical delivery. | [Dual-time contract](BITEMPORAL_MEMORY.md), [temporal tests](../tests/test_bitemporal_claims.py). Historical capability varies by object and entry point. |
| **Delivery rechecks current authority** | Evidence removed or made inaccessible during asynchronous retrieval is rejected at the final supported delivery boundary. | [Delivery guard tests](../tests/test_final_delivery_guard.py). A point-in-time check does not revoke an already delivered copy or govern an unregistered external cache. |
| **Deletion survives a supported recovery procedure** | Replay the complete deletion journal into an isolated old backup before serving it, while preserving unrelated sources. | [Restore example](../examples/purge_restore.py), [stream contract](PURGE_RESTORE_STREAMS.md), [failure and process-kill tests](../tests/test_purge_restore_stream.py). The host retains a current trusted checkpoint outside the backup and keeps recovery offline; this is not physical disk sanitization or automatic deletion of external copies. |

The value is having these rules work together on supported paths: a returned fact has usable evidence, a correction has a defined effect, and restoring content does not silently discard separately retained deletion decisions.

## Demonstrate the difference with behavior

After installing core, run:

```sh
python examples/contribution_memory.py
python examples/purge_restore.py
```

The contribution example prints `October 2: ['Hangzhou']` and `October 6: unknown`: it removes Shanghai's evidence while retaining independent evidence that the Hangzhou state ended. The restore example asserts that the erased source stays absent after journal replay and that an unrelated source survives.

With the Python SDK installed, also run:

```sh
python -m pip install -e packages/python-sdk
python examples/derived_contextual_observation.py
```

This exercises a host-specified project condition and holiday exception. These examples use synthetic input and deterministic adapters. They demonstrate semantics; model extraction quality must be evaluated separately.

For an actual comparison, freeze expected behavior first and give every framework the same inputs:

| Scenario | Observe in every arm |
| --- | --- |
| A new address loses its evidence, while independent evidence says the old address ended | Current answer, retained history, supporting source IDs and whether an unsupported address is returned |
| A project-specific preference has an exception and context is missing | Whether the result remains qualified or unknown, rather than becoming an unconditional preference |
| A source or permission changes while retrieval is in progress | Whether the completed response exposes the stale text or citations |
| An old content backup is restored after a deletion | Required control-plane data and operator steps; whether the erased source reappears |
| A background write is cancelled or the process stops | Atomicity, retry behavior, duplicate publication, recovery time and resource use |

Use each framework's recommended configuration and publish adapter code. Separate native behavior from additional host logic. Mark a missing adapter as untested, and declare out-of-scope scenarios before execution. These fixtures alone do not establish a competitor failure.

## What still needs a measured comparison

The local review of `0867f5d` recorded **5,735 passing tests, 2,156 skips and 3 explicitly deselected model tests**. Upstream `5ce6734` passed [CI including live PostgreSQL and package checks](https://github.com/agent-memory-lab/agent-memory/actions/runs/41797282621). These are engineering evidence for Agent Memory, not comparative recall accuracy or operational savings.

The repository provides [Agent Memory/Mem0 OSS/Graphiti comparison tooling](UNIFIED_LOCAL_BENCHMARK.md) and a [full LongMemEval-S protocol](FULL_LONGMEMEVAL_LOCAL_RUN.md). Older pilots used different commits and configurations; they do not establish a current-release lead. This page publishes no new cross-framework quality, latency or cost result.

Before publishing a quantitative advantage, record:

- The same held-out inputs, questions and answer evaluator; keep gold answers outside ingestion and retrieval.
- Pinned framework versions, model digests, hardware, storage, prompts and budgets; disclose unavoidable native differences. Use a shared answering stage when comparing retrieval, and report extra Reflect/reasoning calls separately.
- Every planned case, including failures and timeouts; report completion coverage alongside quality. Keep predeclared unsupported scenarios visible. See [denominator rules](EVALUATION_DENOMINATORS.md).
- Ingestion, retrieval, answering, retries, background work, setup and cleanup; report p50/p95 latency, actual model usage and peak resources. Zero model calls on a basic core path does not mean zero cost for model-assisted workloads.
- Repeated runs with rotated arm order, source/conversation grouping where needed, raw answers, evidence, manifests and uncertainty estimates.

Agent Memory remains **Alpha**. Its explicit rules require host configuration; derived and historical views have documented coverage limits. Generic relationship-graph exploration and a complete agent execution platform are different product requirements. Choose it for its inspectable memory lifecycle, and use the measured protocol to establish whether that design improves your workload.
