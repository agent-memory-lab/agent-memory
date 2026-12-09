# Registered fact reads

A host can bind a literal question to one single-valued property in SQLite or PostgreSQL. Match the scope level and identity used at write time. Ordinary Claims use their stored key. Admitted Atoms use their subject and predicate. Each registration has one authority. Project questions that require membership, grants or business qualification belong in their existing registered QuestionService view.

```python
from agent_memory import AgentMemory, MemoryScope, ScopeLevel
from agent_memory.retrieval.fact_lookup import FactGroup

question = "和平项目目前由谁负责？"
scope = MemoryScope("company", user_id="alice", session_id="planning")
routes = {question: FactGroup(ScopeLevel.SESSION, subject_id="project:peace", predicate="owner")}

async with AgentMemory.local("memory.db", scope=scope, fact_questions=routes,
                             require_delivery_guard=True) as memory:
    answer = await memory.recall_fact(question)
    if answer.status == "supported":
        display(answer.value, answer.citations)
    else:
        display_status(answer.status, answer.reason)
```

The host supplies the `display` functions. Use `FactGroup(ScopeLevel.SESSION, claim_key="project.peace.owner")` for an ordinary Claim. The two native kernel factories and the SQLite plugin accept the same `fact_questions` argument. The Python SDK and MCP return the status under `retrieval_metadata.fact_lookup` on normal retrieval. Supply both `valid_at` and `known_at` for an as-of question. Whitespace around an alias is ignored. A missing registration on `recall_fact` raises a configuration error.

| Status | Meaning for the consumer |
| --- | --- |
| `supported` | The complete group produced a deliverable assertion and a current citation. The structured API returns the value. |
| `conflict` | The group contains an unresolved dispute. The structured API returns an empty value. |
| `unknown` | The current authorization and time coordinates yield no deliverable assertion. |
| `context_required` | The admitted property has qualifications that require context. |
| `partial` | The group exceeds the 1,024-record ceiling, historical coverage is missing, only continuity is assumed, an ordinary Claim lacks a verbatim quote in a visible source, or the required evidence did not fit or survive final authorization. The reason identifies which occurred. |

For ordinary Claims the receipt includes the matched source event, its content hash, character offsets and `value_binding`. To support a structured value, the quoted assertion must match the whole visible source. A literal string value can match that source directly. A JSON object can supply the field named by `claim_key` with the matching JSON type and value. For a string inside a sentence, register a literal template such as `FactGroup(ScopeLevel.SESSION, claim_key="owner", value_template="负责人是{value}。")`. The host defines the position and surrounding assertion. A name elsewhere in a sentence cannot fill that field. Ambiguous JSON with duplicate keys cannot establish a binding.

The evidence bundle can still carry an authorized ordinary Claim with `partial/source_quote_unavailable` or `partial/source_value_unverified`. In both cases `recall_fact` withholds the value and citations. Existing stored Claims use the same checks when read.

Both storage adapters check the whole target group before applying the output budget. Point reads follow ordinary evidence dependencies back to governed sources. SQLite maintains the source-reference index in the same transaction as admission updates and backfills existing records on upgrade. PostgreSQL indexes the corresponding JSON expression. Admitted facts share the standard two-axis projection, including withdrawal barriers, conflict and evidence quotes. A reader keeps its current authorization even when requesting historical values.

A traced point read records its preliminary selection, then checks the group in a fresh database snapshot. The delivery guard can discard a selection that lost support while the trace was being saved. `initial_records` and `final_records` count group records materialized per snapshot. `initial_versions` and `final_versions` count historical version rows fetched in addition to current records. `read_snapshots` gives the number of native reads. SQLite can answer a point read and persist its trace while unrelated lexical work is pending.

Native retrieval retries with the same scoped request ID recompute the live result and reuse the trace for an identical preliminary selection. A different selection receives its own trace and preserves earlier decision links. Changing the question or query parameters requires a fresh request ID. A trace written by an older version lacks a verifiable request identity and also requires a fresh ID on retry.

## Host-declared evidence needs

`MemoryKernel.retrieve_for_contract(contract, reader_budget=budget)` accepts an existing `QueryContract`. `LosslessBudget.count` measures the application's rendered question, instructions, dates, citations and selected evidence with its reader tokenizer. Supply `count_bundle` as well when the reader renders final metadata such as admission quotes or fact status. The last check runs after authorization and includes the recount marker. If the reader serializes the token estimate itself, delivery requires that the reported count matches the final rendered size. The host must repeat authorization and counting if it changes the input or queues it for later dispatch.

A single fact uses v2 or its registered fact group. A temporal contract requires both time coordinates, including when it also requests enumeration or absence. Multiple fact requirements use v5 coverage selection. A collection uses v4 and carries partial coverage. Use the evidence research loop with a registered census for a current enumeration or absence claim that needs completeness. SQLite raw-event research reports historical research as unsupported. A registered project question goes through its authoritative view. SQLiteResearchBackend accepts `reader_budget` to opt the native research route into this selection. With either budget setting the research loop validates all accumulated evidence and census receipts before each reader or planner call. Each validation consumes one call from the research limit. Configure `BoundedJsonResearchReader(transport, count_prompt_tokens=...)` with the transport's tokenizer and framing to check the actual multi-round prompt immediately before dispatch. Free-text recall recognizes independently named events in interval and comparison questions. With the default v2 policy it uses v5 for those questions. Applications can also supply named `EvidenceRequirement` objects directly.

For a multi-fact query, `packing_coverage_plan.groups` associates each native requirement ID with citations to the actual selected evidence. Indexed event citations carry the source revision and character interval. Lexical support must occur within a single delivered item. A missing requirement can trigger one supplementary search wave restricted to the original query scope. Final authorization recomputes those citations from the surviving text. Answer sufficiency remains a reader judgment.

For ordinary raw-event questions, the SQLite index supplies the scored passage inside each larger context window. If packing loses the leading scored passage, the packer tries reserving the matches before adding context. It adopts the alternative when the complete leading match reaches the reader within the same budget. The question reader measures the complete rendered input.

For durations phrased relative to a named event, the bundle and `QueryContract.reader_view()` expose `time_reference`. This field identifies the two descriptions from the question and designates the reference event. The reader still needs source evidence for each event date. The JSON research reader includes the field in both its reservation and its rendered prompt.

## Reproduction

`experiments/fact_lookup_capacity.py` compares a point read with complete current state at 1,000, 10,000 and 100,000 unrelated ordinary facts. It creates disposable databases and reports the first connection, warm reads and four concurrent readers. The synthetic background uses a shared source. First-connection timing leaves the operating system page cache uncontrolled.

`experiments/public_longmemeval/question_packing_replay.py` exposes separate `freeze` and `score` commands for the archived 2026-10-28 candidates and the pre-existing LongMemEval holdout. Both arms use the same candidates, full reader framing and tokenizer. The scores measure source and annotated-turn retention.

`experiments/registered_owner_reader.py` compares the two retrieval paths under a local Gemma reader and the structured result across Chinese project trajectories. The confirmation cohort uses distinct project identities. It is a synthetic engineering evaluation.
