"""R12-J2 authored, non-benchmark Reader protocol probe; not a QA score."""
from collections import Counter
import json
from pathlib import Path
import sys
from time import perf_counter

from . import v8_active_qa as qa
from . import v8_matched_qa as matched
from . import v8_reader_notes as notes
from .public_retrieval import BlindSession

ARMS = ("quote", "span_ids")
CASES = (
    ("What size did I order?", ("user: I ordered a medium blue coat. It arrived on Monday.",)),
    ("What is the current pickup time?", ("user: Pickup was planned for 09:00.",
                                           "user: Correction: pickup moved to 11:30.")),
    ("When did Alice begin?", ("user: Alice began on 2026-02-01.",
                               "assistant: Bob began on 2026-02-07.")),
    ("How many days elapsed between the start and end of the course?",
     ("user: The course began on 2026-02-01.", "user: The same course ended on 2026-02-05.")),
    ("Which dessert would I prefer?", ("user: I avoid dairy. I enjoy lemon sorbet.",
                                       "assistant: The options are lemon sorbet and cheesecake.")),
    ("What was the name of my childhood school?", ("user: I bought two notebooks yesterday.",)),
)
LIMIT = len(CASES) * len(ARMS)


def run(count, predict, physical, receipts):
    """Match first-call budget only; no final answer generation or gold input."""
    need = matched.require
    need(not receipts and all(physical.get(k, 0) == 0 for k in matched.METERS))
    rows = []
    for index, (question, texts) in enumerate(CASES, 1):
        q = dict(case_id=f"authored-{index}", question=question,
                 question_date="2026-03-01T00:00:00+00:00")
        evidence = [BlindSession(str(i), f"2026-02-{i:02}T00:00:00+00:00", value)
                    for i, value in enumerate(texts, 1)]
        coords = notes.span_coordinates(evidence)
        need(coords is not None)
        first = {"quote": qa.prompt(notes.NOTE, q, evidence),
                 "span_ids": notes.span_note_prompt(q, evidence, coords)}
        sizes = {name: count(prompt) for name, prompt in first.items()}
        final_empty = count(notes.final_prompt(q, evidence, None))
        need(all(type(v) is int and v > 0 for v in (*sizes.values(), final_empty)))
        row = dict(index=index, feasible=max(*sizes.values(), final_empty) <= qa.INPUT, arms={})
        if row["feasible"]:
            for name in (ARMS if index % 2 else ARMS[::-1]):
                before = {k: physical.get(k, 0) for k in matched.METERS}
                need(before["calls"] < LIMIT)
                started = perf_counter()
                raw, inp, out = predict(first[name])
                ms = (perf_counter() - started) * 1000
                need(type(raw) is str and type(inp) is int and inp == sizes[name]
                     and type(out) is int and 0 <= out <= qa.OUTPUT
                     and {k: physical.get(k, 0) - before[k] for k in matched.METERS}
                     == dict(calls=1, input=inp, output=out))
                need(len(receipts) == physical["calls"])
                receipt = receipts[-1]
                need(receipt["call_index"] == physical["calls"]
                     and receipt["input"] == inp and receipt["output"] == out
                     and receipt["finish_reason"] in ("stop", "length", "other")
                     and receipt["adapter_discarded"] == (receipt["finish_reason"] != "stop"))
                data, reason = (notes.diagnose_notes(raw, evidence) if name == "quote"
                                else notes.bind_span_ids(raw, evidence, coords))
                bound = data["status"] == "bound"
                final_tokens = count(notes.final_prompt(q, evidence, data if bound else None))
                need(type(final_tokens) is int and final_tokens > 0)
                row["arms"][name] = dict(reason=reason, bound=bound,
                                         bound_fits_final=bound and final_tokens <= qa.INPUT,
                                         final_tokens=final_tokens, input=inp, output=out,
                                         ms=ms, finish=receipt["finish_reason"],
                                         discarded=receipt["adapter_discarded"])
        rows.append(row)
    totals = Counter()
    summary = {}
    for name in ARMS:
        arm = [row["arms"][name] for row in rows if row["feasible"]]
        summary[name] = dict(calls=len(arm), bound=sum(x["bound"] for x in arm),
                             bound_fits_final=sum(x["bound_fits_final"] for x in arm),
                             reasons=dict(Counter(x["reason"] for x in arm)),
                             finish=dict(Counter(x["finish"] for x in arm)),
                             input=sum(x["input"] for x in arm),
                             output=sum(x["output"] for x in arm))
        totals.update({k: summary[name][k] for k in matched.METERS})
    need(dict(totals) == {k: physical.get(k, 0) for k in matched.METERS}
         and totals["calls"] <= LIMIT)
    return dict(schema="v8-reader-span-probe/1", authored_cases=len(CASES),
                feasible=sum(row["feasible"] for row in rows), arms=summary,
                usage=dict(totals), rows=rows, formal_gate=False, qa_accuracy=None)


def main(weights):
    receipts = []
    count, predict, physical = qa.load_model(weights / qa.MODEL, max_calls=150,
                                            receipt_observer=receipts.append)
    result = run(count, predict, physical, receipts)
    for row in result.pop("rows"):
        print("SPAN_PROBE_CASE", json.dumps(row, allow_nan=False), flush=True)
    print("SPAN_PROBE_RESULT", json.dumps(result, allow_nan=False), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
