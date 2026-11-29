"""Paired local-reader diagnostic on Chinese project trajectories kept out of routing code."""

import argparse
import asyncio
import hashlib
import json
import statistics
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter
from urllib.request import Request, urlopen

from agent_memory import (
    AtomDraft,
    ForgetMode,
    ForgetRequest,
    MemoryEvent,
    MemoryQuery,
    MemoryScope,
    PredicateSpec,
    ScopeLevel,
    SourceAuthority,
)
from agent_memory.consolidation.admission import AdmissionPolicy
from agent_memory.consolidation.admission_runtime import AdmissionEngine
from agent_memory.consolidation.contributions import ContributionMemory
from agent_memory.kernel import MemoryKernel
from agent_memory.providers import (
    MetadataClaimExtractor,
    ReciprocalRankFusionReranker,
    TrustedMemoryPolicy,
)
from agent_memory.retrieval.fact_lookup import FactAnswer, FactGroup
from agent_memory.sqlite import SQLiteMemoryRepository

TRAJECTORIES = (
    ("松溪", "鲁秋", "夏南", "current"),
    ("蓝湾", "杜榕", "舒桐", "updated"),
    ("稻田", "蒋熙", "苏北", "withdrawn"),
    ("石榴", "叶思", "顾玥", "historical"),
    ("星桥", "何淮", "江雪", "conflict"),
    ("栖鹭", "赵蕴", "罗尧", "foreign"),
    ("藤湾", "陈乔", "杜遥", "updated"),
    ("明池", "常青", "施越", "withdrawn"),
    ("凌霄", "傅秋", "田照", "historical"),
    ("雁洲", "吴迦", "关宁", "current"),
    ("澄湖", "代远", "林凡", "conflict"),
    ("溪岸", "沈星", "伊诺", "foreign"),
)
CONFIRMATION = (
    ("岩汀", "陆予", "季舟", "historical"),
    ("岚星", "柏舟", "温荻", "conflict"),
    ("清砚", "苗昭", "任采", "updated"),
    ("野桐", "秦戈", "沈春", "withdrawn"),
    ("秋沙", "冉予", "魏辰", "foreign"),
    ("岑海", "付棠", "陶千", "current"),
    ("橡林", "吕实", "林岚", "conflict"),
    ("沙屿", "韦湘", "金栎", "historical"),
    ("苔川", "祁青", "方司", "current"),
    ("秋棱", "余静", "周弦", "foreign"),
    ("紫崖", "程珏", "潘丘", "withdrawn"),
    ("镜潮", "白泉", "江洲", "updated"),
)
MODEL = "gemma3:4b"
START = datetime(2026, 1, 1, tzinfo=UTC)
POLICY = AdmissionPolicy([PredicateSpec("owner")])


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def reader(port, prompt):
    request = Request(
        f"http://127.0.0.1:{port}/api/generate",
        data=encode(
            {
                "model": MODEL,
                "prompt": prompt,
                "raw": True,
                "stream": False,
                "format": {
                    "type": "object",
                    "properties": {
                        "answer": {"type": "string"},
                        "sources": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["answer", "sources"],
                },
                "options": {"temperature": 0, "seed": 17, "num_ctx": 4096, "num_predict": 72},
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=120) as response:
        return json.load(response)


async def evaluate(repo, index, row, port):
    name, first, next_name, kind = row
    subject = f"project-{index}"
    scope = MemoryScope("reader-lab", user_id=f"user-{index}", session_id="project")
    foreign = MemoryScope("reader-lab", user_id=f"other-{index}", session_id="project")
    question = (
        f"{name}项目在1月2日的负责人是谁？" if kind == "historical" else f"{name}项目目前由谁负责？"
    )
    fact = FactGroup(ScopeLevel.SESSION, subject, "owner")
    deps = (repo, MetadataClaimExtractor(), TrustedMemoryPolicy(), ReciprocalRankFusionReranker())
    baseline, candidate = MemoryKernel(*deps), MemoryKernel(*deps, fact_questions={question: fact})
    engine = AdmissionEngine(repo)
    authority = SourceAuthority("project-directory", "tool_observation", (subject,), ("owner",))
    source_scope = foreign if kind == "foreign" else scope

    async def add(person, day, label):
        at = START + timedelta(days=day - 1)
        text = f"{name}项目的负责人是{person}。"
        event = MemoryEvent(
            source_scope, "project-register", text, id=f"s{index}{label}", occurred_at=at
        )
        draft = AtomDraft(subject, "owner", person, text, text, valid_from=at)
        outcome = await engine.admit(event, [draft], authority=authority, policy=POLICY)
        return event.id, outcome.candidate_ids[0]

    a, old = await add(first, 1, "a")
    if kind in ("historical", "updated", "withdrawn", "conflict"):
        c, new = await add(next_name, 1 if kind == "conflict" else 5, "c")
        if kind == "withdrawn":
            b = MemoryEvent(
                scope,
                "project-register",
                f"{first}自1月5日起卸任。",
                id=f"s{index}b",
                occurred_at=START + timedelta(days=4),
            )
            service = ContributionMemory(engine, scope, principal="directory")
            await service.transition(
                new,
                predecessor_ids=[old],
                valid_from=b.occurred_at,
                event=b,
                expected_versions=await service.snapshot(new),
                authority=authority,
                policy=POLICY,
                source_quote=b.content,
            )
            await baseline.forget(ForgetRequest(scope, memory_ids=(c,), mode=ForgetMode.ERASE))
    expected, proof = {
        "current": (first, a),
        "updated": (next_name, f"s{index}c"),
        "historical": (first, a),
        "withdrawn": ("未知", None),
        "conflict": ("冲突", None),
        "foreign": ("未知", None),
    }[kind]
    outputs = []
    for arm, kernel in (
        [("baseline", baseline), ("point", candidate)]
        if index % 2 == 0
        else [("point", candidate), ("baseline", baseline)]
    ):
        axes = (
            {"valid_at": START + timedelta(days=1), "known_at": datetime.now(UTC)}
            if kind == "historical"
            else {}
        )
        start = perf_counter()
        bundle = await kernel.retrieve(
            MemoryQuery(scope, question, limit=2, token_budget=1024, **axes)
        )
        retrieval_ms = (perf_counter() - start) * 1000
        guard = bundle.retrieval_metadata
        assert guard["delivery_guard"]["status"] == "validated"
        facts = [
            {"text": v.text, "sources": v.provenance.source_event_ids} for v in bundle.current_state
        ]
        body = encode(
            {"question": question, "facts": facts, "conflict": bool(guard.get("conflicts"))}
        )
        prompt = (
            "仅根据给定记录回答，answer 只填姓名，sources 填对应来源 ID。"
            "没有足够证据填“未知”，证据冲突填“冲突”，这两种情况的 sources 为空。\n" + body
        )
        assert len(prompt.encode()) <= 1024
        raw = await asyncio.to_thread(reader, port, prompt)
        tokens = raw["prompt_eval_count"]
        assert tokens <= 1024
        try:
            result = json.loads(raw["response"])
            correct = result["answer"] == expected and set(result["sources"]) == (
                {proof} if proof else set()
            )
        except (ValueError, KeyError, TypeError):
            result, correct = {"unusable": True}, False
        cited = {s for citation in bundle.citations for s in citation.source_event_ids}
        outputs.append(
            {
                "arm": arm,
                "group": index,
                "case": kind,
                "expected": expected,
                "reader": result,
                "answer_and_citation_correct": correct,
                "answerable": proof is not None,
                "withdrawn_or_foreign_delivered": bool(
                    kind == "withdrawn"
                    and f"s{index}c" in cited
                    or kind == "foreign"
                    and a in cited
                ),
                "retrieval_ms": retrieval_ms,
                "e2e_ms": (perf_counter() - start) * 1000,
                "input_tokens": tokens,
                "output_tokens": raw["eval_count"],
            }
        )
    # Structured consumers can render the authorized result directly, including
    # unknown/conflict, without asking a generative reader to interpret silence.
    start = perf_counter()
    structured_bundle = await candidate.retrieve(
        MemoryQuery(scope, question, limit=1, token_budget=1024, **axes)
    )
    structured = FactAnswer.from_bundle(structured_bundle)
    ms = (perf_counter() - start) * 1000
    value = (
        structured.value
        if structured.status == "supported"
        else {"unknown": "未知", "conflict": "冲突"}.get(structured.status)
    )
    ids = {s for c in structured.citations for s in c.source_event_ids}
    outputs.append(
        {
            "arm": "structured",
            "group": index,
            "case": kind,
            "expected": expected,
            "reader": {"answer": value, "sources": sorted(ids)},
            "answerable": proof is not None,
            "answer_and_citation_correct": value == expected
            and ids == ({proof} if proof else set()),
            "withdrawn_or_foreign_delivered": bool(
                kind == "withdrawn" and f"s{index}c" in ids or kind == "foreign" and a in ids
            ),
            "retrieval_ms": ms,
            "e2e_ms": ms,
            "input_tokens": 0,
            "output_tokens": 0,
        }
    )
    return outputs


async def main(port, output, cohort):
    rows_to_run = CONFIRMATION if cohort == "confirmation" else TRAJECTORIES
    output.mkdir(parents=True, exist_ok=False)
    (output / "protocol.json").write_text(
        encode(
            {
                "model": MODEL,
                "seed": 17,
                "input_budget": 1024,
                "output_budget": 72,
                "trajectories": rows_to_run,
                "cohort": cohort,
                "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                "scoring": "exact name and source set",
            }
        )
    )
    rows = []
    with tempfile.TemporaryDirectory() as tmp, (output / "responses.jsonl").open("x") as sink:
        repo = SQLiteMemoryRepository(Path(tmp) / "reader.db")
        await repo.initialize()
        for i, row in enumerate(rows_to_run):
            for res in await evaluate(repo, i, row, port):
                rows.append(res)
                print(encode(res), file=sink, flush=True)
    summary = {}
    for arm in ("baseline", "point", "structured"):
        values = [r for r in rows if r["arm"] == arm]
        summary[arm] = {
            field: sum(r[field] for r in values)
            for field in (
                "answer_and_citation_correct",
                "withdrawn_or_foreign_delivered",
                "input_tokens",
                "output_tokens",
            )
        }
        for answerable, label in ((True, "answerable"), (False, "unknown_or_conflict")):
            group = [r for r in values if r["answerable"] == answerable]
            summary[arm][label] = [sum(r["answer_and_citation_correct"] for r in group), len(group)]
        for key in ("retrieval_ms", "e2e_ms"):
            arr = sorted(r[key] for r in values)
            summary[arm][key] = {"p50": statistics.median(arr), "p95_nearest_rank": arr[-1]}
    (output / "scores.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", required=True, type=int)
    ap.add_argument("--output", required=True, type=Path)
    ap.add_argument("--cohort", choices=("diagnostic", "confirmation"), default="diagnostic")
    args = ap.parse_args()
    asyncio.run(main(args.port, args.output, args.cohort))
