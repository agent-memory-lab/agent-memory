"""Upper bound before tokenization: does any guarded pool permit the omission?

Run on blind inputs only, even before checking for an empty baseline. Passing
the screen is not sufficiency. A negative result rules out this particular
assistant-omission strategy without re-running the Reader.
"""
import asyncio
from collections import Counter
import json
from pathlib import Path
import sys
import tempfile

from . import v8_speaker_rescue as rescue
from . import v8_slot_binding_probe as plan
from . import v8_reader_delivery as src


async def screen(path, digest):
    cases = json.loads(path.read_bytes())["rows"]
    if (src.sha(path) != digest or len(cases) != 50
            or {r["query"]["case_id"] for r in cases} != plan.development_ids()):
        raise ValueError("unverified development inputs")
    results = {r: Counter() for r in plan.RANKERS}
    with tempfile.TemporaryDirectory() as tmp:
        for i, raw in enumerate(cases):
            q, c = raw["query"], raw["corpus"]
            if set(q) != {"case_id", "question", "question_date"}:
                raise ValueError("unexpected features")
            c = plan.visible(q, c, {s["source_id"]: s["occurred_at"] for s in c["sessions"]})
            question = q["question"]
            terms = {plan._term_key(t) for t in plan.query_content_anchors(question)}
            scope = src.MemoryScope("development", session_id=q["case_id"])
            per = {}
            for rank in plan.RANKERS:
                db = Path(tmp)/f"{i}-{rank}.db"
                rows = src.ranked(question, c, role_aware=rank=="role_aware")
                pipe = plan.EnvelopePool(await src.seed(db, scope, question, rows))
                pipe.arm = "envelope"
                async with src.AgentMemory.local(db, scope=scope, recall_pipeline=pipe,
                                                limits=src.CANDIDATE_LIMITS) as memory:
                    _, bundle, _ = await memory._evidence_candidates(question)
                    plan.require_validated_delivery(bundle)
                    events = plan.snapshot_delivery_bundle(bundle).relevant_memories
                    roles = rescue.host_roles(q, c, events)
                    updates = {m.id: u for m in events if (u := plan._update_interval(m, terms))}
                    if not rescue.SELF.search(question) or rescue.OTHER.search(question):
                        status = "outside_scope"
                    elif not any(roles[k][0] == "assistant" for k in updates):
                        status = "no_assistant_update"
                    else:
                        status = rescue.reminder_gate(question, roles, updates)
                    per[rank] = status
                    results[rank][status] += 1
            print("REMINDER_CASE", json.dumps(dict(case_id=q["case_id"], arms=per)), flush=True)
    print("REMINDER_RESULT", json.dumps(dict(arms=results, model_calls=0, qa_accuracy=None,
                                              blind_sha256=digest, schema=rescue.SCHEMA)))


if __name__ == "__main__":
    asyncio.run(screen(Path(sys.argv[1]), sys.argv[2]))
