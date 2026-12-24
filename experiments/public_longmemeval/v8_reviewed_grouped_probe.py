"""Pinned native grouped-Reader integration; real SQLite, no model inference."""
import json
import os
from hashlib import sha256
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from unittest import TestCase, main

from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest
from agent_memory.retrieval.evidence import SourceEvidence
from agent_memory.retrieval.evidence_research_reader import (
    GroupedGenerativeEvidenceReader, ResearchModelReply,
)
from .tests import test_v8_reviewed_amendments as fixtures
from .v8_reviewed_amendments import Claim, Field, Review, answer_reviewed, prepare_reviewed
from .v8_source_bound_reader import (
    QwenChatSourceBoundGroupedReader, SourceBoundGroupedReader, SourceMeta,
    checked_deployment_ids, render_frozen_grouped,
)


@lru_cache(maxsize=1)
def deployment_tokenizer(path):
    """Use only the already staged, verified four-arm GGUF artifact.

    No download, no inference, no additional model call. Hash the entire file
    once in this process and load its vocabulary using the pinned llama.cpp
    binding. This is intentionally opt-in on an authorized runner.
    """
    import llama_cpp
    if llama_cpp.__version__ != "0.3.23":
        raise ValueError("unexpected deployment tokenizer version")
    with Path(path).open("rb") as f:
        digest = sha256()
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != "cd76ec205963b3b33350093e6904d9de16c4e666fd104e1f632d25c7f15f2a13":
        raise ValueError("unexpected deployment GGUF digest")
    return llama_cpp.Llama(model_path=str(path), vocab_only=True, n_ctx=512,
                           n_batch=128, n_gpu_layers=0, verbose=False)


class DeploymentTokenIdentity(TestCase):
    def test_equal_counts_are_not_identity(self):
        with self.assertRaisesRegex(ValueError, "tokenizer mismatch"):
            checked_deployment_ids([10, 20, 30], [10, 21, 30])

    def test_extra_bos_or_template_is_not_identity(self):
        with self.assertRaisesRegex(ValueError, "tokenizer mismatch"):
            checked_deployment_ids([10, 20], [1, 10, 20])

    def test_valid_ids_and_invalid_sequences(self):
        self.assertEqual(checked_deployment_ids([10, 20], (10, 20)), (10, 20))
        for bad in ([], [True, 20], [-1, 20], [10.0, 20], "10"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "invalid"):
                checked_deployment_ids([10, 20], bad)


class GroupedReviewed(fixtures.Amendments):
    async def run_grouped(self, when, *, bind_metadata=False, chat=False):
        if chat and not bind_metadata:
            raise ValueError("chat probe requires source metadata")
        await self.m.forget(memory_ids=tuple(r.source.source_id for r in self.rows), erase=True)
        before = "Atlas meeting room West."
        after = "Atlas meeting room changed to East, except holidays."
        bound = when in ("field_both", "field_missing", "field_budget", "locked_cost")
        notes = " ".join(["Archived notes."] * 120)
        price = "Atlas meeting cost changed to 80. " + notes
        other = "Vega meeting room changed to South."
        middle = price + " " + other if bound else notes
        text = ("user: " if bind_metadata else "") + " ".join((before, middle, after))
        records = when in ("records_both", "records_missing", "records_unknown")
        if records:
            before = "Atlas room is West."
            after = "Atlas room changed from West to East."
            updates = [f"Atlas ticket changed from R202612{i:04} to R202612{i+1:04}."
                       for i in range(1, 13)]
            text = "\n".join([before, "Vega room is South.", "Atlas ticket is R2026120001.",
                              *updates, after])
            if when == "records_unknown":
                text = text.replace("Vega room is South.", "Except on holidays.")
        key = (await self.m.remember(text)).event_id
        whole = SourceEvidence.from_quote(key, text)
        refs = tuple(SourceEvidence.from_quote(key, text, part) for part in (before, after))
        compare = when in ("compare_both", "compare_missing")
        claims = ((Claim(self.room, end=self.at), Claim(self.room, start=self.at))
                  if compare else (Claim(self.room),))
        review = Review(self.scope, whole, claims, fragments=refs)
        baseline = Review(self.scope, whole, claims)
        if bound:
            cost, foreign = (SourceEvidence.from_quote(key, text, part) for part in (price, other))
            inventory = (refs[0], cost, foreign, refs[1])
            fields = (self.room, self.cost, Field("Vega", "room"), self.room)
            baseline = Review(self.scope, whole, tuple(Claim(f) for f in fields), fragments=inventory)
            review = Review(self.scope, whole, tuple(
                Claim(f, fragments=(ref,)) for f, ref in zip(fields, inventory, strict=True)
            ), fragments=inventory)
        extra = ()
        if when == "irrelevant":
            note = "Atlas meeting cost remains open."
            note_id = (await self.m.remember(note)).event_id
            ref = SourceEvidence.from_quote(note_id, note)
            extra = (Review(self.scope, ref, (Claim(self.cost, fragments=(ref,)),),
                            fragments=(ref,)),)
        extra_meta = ()
        if when == "records_unknown":
            # A separate known claim permits the whole-pool fallback.
            note_id = (await self.m.remember(before)).event_id
            ref = SourceEvidence.from_quote(note_id, before)
            extra = (Review(self.scope, ref, (Claim(self.room),)),)
            extra_meta = (SourceMeta(ref, "user"),)
        observed_date = None
        if bind_metadata:
            bundle = await self.m.recall(self.question)
            row = next(m for m in bundle.relevant_memories if m.id == key)
            observed_date = row.occurred_at.date().isoformat()
        sent, audit = [], []

        tokenizer_path = os.environ.get("V8_QWEN_TOKENIZER")
        gguf_path = os.environ.get("V8_QWEN_GGUF")
        if gguf_path and not tokenizer_path:
            raise ValueError("GGUF parity requires the pinned reference tokenizer")
        deployment = deployment_tokenizer(gguf_path) if chat and gguf_path else None
        if tokenizer_path:
            from tokenizers import Tokenizer
            raw = Path(tokenizer_path).read_bytes()
            self.assertEqual(sha256(raw).hexdigest(),
                             "5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42")
            tokenizer = Tokenizer.from_str(raw.decode("utf-8"))

            def measure(prompt):
                # Explicit chat envelope contains its own control tokens.
                # No extra BOS or template is allowed in this mode.
                reference_ids = tokenizer.encode(prompt, add_special_tokens=not chat).ids
                if deployment is not None:
                    # Count the actual deployment IDs, not merely the reference length.
                    actual_ids = deployment.tokenize(prompt.encode("utf-8"),
                                                     add_bos=False, special=True)
                    return len(checked_deployment_ids(reference_ids, actual_ids))
                return len(reference_ids)

            def measure_output(decoded):
                reference_ids = tokenizer.encode(decoded, add_special_tokens=False).ids
                if deployment is not None:
                    actual_ids = deployment.tokenize(decoded.encode("utf-8"),
                                                     add_bos=False, special=True)
                    return len(checked_deployment_ids(reference_ids, actual_ids))
                return len(reference_ids)

            if chat:
                for marker in ("<|im_start|>", "<|im_end|>", "<think>", "</think>"):
                    self.assertIsNotNone(tokenizer.token_to_id(marker))
                    self.assertEqual(len(tokenizer.encode(marker, add_special_tokens=False).ids), 1)
        else:
            def measure(prompt):
                # Complete rendered bytes, a proxy for integration only.
                return (len(prompt.encode()) + 3) // 4

            measure_output = measure

        async def authorize(*_):
            if when == "grant":
                await self.m.forget(memory_ids=(key,), erase=True)
            return True

        async def transport(prompt, allowance):
            sent.append(prompt)
            group = [[1, before], [2, after]]
            if bind_metadata:
                group = ["user", observed_date, group]
            if chat:
                system, user_and_suffix = prompt.split("<|im_start|>user\n", 1)
                user, suffix = user_and_suffix.split("<|im_end|>\n", 1)
                self.assertEqual(system, "<|im_start|>system\n"
                                 + SourceBoundGroupedReader.prompt.removesuffix("\nINPUT_JSON=")
                                 + "<|im_end|>\n")
                self.assertEqual(suffix, "<|im_start|>assistant\n<think>\n\n</think>\n\n")
                self.assertEqual(prompt.count("<|im_start|>"), 3)
                self.assertEqual(prompt.count("<|im_end|>"), 2)
                if tokenizer_path:
                    print("GROUPED_CHAT_TOKENIZER", "complete", measure(prompt),
                          "raw", measure(SourceBoundGroupedReader.prompt + user), flush=True)
                    if deployment is not None:
                        print("GROUPED_GGUF_PARITY", "complete", measure(prompt),
                              "exact_ids", True, flush=True)
            else:
                user = prompt.split("INPUT_JSON=", 1)[1]
            self.assertEqual(json.loads(user), {"q": self.question, "e": [group]})
            self.assertNotIn("Archived notes", prompt)
            if when == "transport":
                await self.m.forget(memory_ids=(key,), erase=True)
            if when == "output_budget":
                # No provider output usage: the decoded local guard must catch
                # a long unspaced proposal that a word counter would accept.
                reply = "2: " + ("x-" * 160)
                self.assertLessEqual(len(reply.split()), allowance.max_output_tokens)
                self.assertGreater(measure_output(reply), allowance.max_output_tokens)
                return ResearchModelReply(reply, input_tokens=measure(prompt))
            reply = ("1,2: West to East, except holidays." if when in ("compare_both", "field_both")
                     else "2: East, except holidays.")
            if records:
                reply = "1,2: West to East." if when == "records_both" else "2: East."
            return ResearchModelReply(reply, input_tokens=measure(prompt),
                                      output_tokens=measure_output(reply))

        if bind_metadata:
            adapter_type = QwenChatSourceBoundGroupedReader if chat else SourceBoundGroupedReader
            adapter = adapter_type(transport, count_output=measure_output, audit=audit.append,
                                   metadata=(SourceMeta(whole, "user", observed_date), *extra_meta))
        else:
            adapter = GroupedGenerativeEvidenceReader(transport, count_output=measure_output,
                                                       audit=audit.append)
        binding = ModelBinding(task="reader", endpoint="local", adapter_id="grouped",
                               adapter=adapter, context_tokens=304, max_output_tokens=48,
                               count_mode="exact")
        route = RouteRequest(task="reader", endpoint="local", authorized_ids={"grouped"},
                             input_tokens=256, output_tokens=48, min_count_mode="exact")
        sizes = []

        def count_input(_binding, args):
            sizes.append(measure(adapter.render(args[0])))
            return sizes[-1]

        runtime = ModelRuntime(ModelRouter([binding]), authorize=authorize, count_input=count_input)
        reader = runtime.bind(route)
        kwargs = dict(fields=(self.room,), at=self.at, reader=reader)
        if compare:
            kwargs["compare_from"] = self.at - timedelta(days=1)
        old = await prepare_reviewed(self.m, self.question, reviews=(baseline, *extra), **kwargs)
        self.assertEqual(old.status, "over_budget")
        baseline_size = sizes[-1]
        if records:
            kwargs.update(vocabulary=(self.room, Field("Atlas", "ticket"), Field("Vega", "room")),
                          independent_lines=True)
        else:
            kwargs["reviews"] = (review, *extra)
        if when == "locked_cost":
            kwargs["required"] = (cost,)
        if when == "locked_predecessor":
            kwargs["required"] = (refs[0],)
        preview = await prepare_reviewed(self.m, self.question, **kwargs)
        if when in ("records_unknown", "locked_cost"):
            result = await answer_reviewed(self.m, self.question, **kwargs)
            self.assertEqual(preview.status, "over_budget")
            self.assertEqual(result.status, "over_budget")
            self.assertFalse(sent or runtime.receipts or result.model_calls)
            return
        self.assertEqual(preview.status, "covered")
        self.assertEqual(preview.citations, refs)
        self.assertLessEqual(preview.input_tokens, 256)
        self.assertFalse(sent or runtime.receipts)
        if (bound or records) and tokenizer_path:
            print("FIELD_GROUPED_CHAT", when, "all", baseline_size,
                  "bound", preview.input_tokens, flush=True)

        too_small = when in ("budget", "field_budget")
        result = await answer_reviewed(
            self.m, self.question,
            budget=(preview.input_tokens - 1 if too_small else
                    preview.input_tokens if when == "exact" else 256), **kwargs)
        if records or compare or (bound and not too_small) or when == "locked_predecessor":
            self.assertEqual(result.model_calls, 1)
            self.assertEqual(result.input_tokens, measure(sent[0]))
            self.assertGreater(result.output_tokens, 0)
            if when in ("compare_both", "field_both", "records_both"):
                self.assertEqual(result.status, "proposed")
                self.assertEqual(result.reader_citations, refs)
                self.assertEqual(result.answer, "West to East." if records else "West to East, except holidays.")
            else:
                self.assertEqual(result.status, "abstained")
                self.assertFalse(result.answer or result.reader_answer or result.answer_source
                                 or result.citations or result.reader_citations)
            return
        if when in ("normal", "exact", "irrelevant"):
            self.assertEqual(result.status, "proposed")
            self.assertEqual(result.answer, "East, except holidays.")
            self.assertEqual(result.citations, refs)
            self.assertEqual(result.reader_citations, (refs[1],))
            self.assertEqual(result.counted_input, measure(sent[0]))
            self.assertEqual(result.input_tokens, result.counted_input)
        else:
            self.assertEqual(result.status, {
                "budget": "over_budget", "field_budget": "over_budget",
                "output_budget": "abstained",
                "grant": "delivery_changed", "transport": "delivery_changed",
            }[when])
            self.assertFalse(result.answer or result.citations or result.reader_citations)
        if when == "output_budget":
            self.assertIsNone(result.output_tokens)
            self.assertEqual(len(audit), 1)
            self.assertEqual(audit[0]["reason"], "rendered_count_over_budget")
            self.assertGreater(audit[0]["rendered_tokens"], 48)
        self.assertEqual(result.model_calls, int(when in ("normal", "exact", "transport", "output_budget", "irrelevant")))
        if tokenizer_path:
            print("GROUPED_TOKENIZER", when, "preview", preview.input_tokens,
                  "calls", result.model_calls, "status", result.status, "chat", chat, flush=True)
        self.assertEqual(len(sent), result.model_calls)

    async def test_host_lock_blocks_oversized_disjoint_field_before_dispatch(self):
        await self.run_grouped("locked_cost", bind_metadata=True, chat=True)

    async def test_host_lock_cannot_be_omitted_from_reader_citations(self):
        await self.run_grouped("locked_predecessor", bind_metadata=True, chat=True)

    async def test_record_lines_automatic_binding(self):
        await self.run_grouped("records_both", bind_metadata=True, chat=True)

    async def test_record_lines_missing_predecessor_citation(self):
        await self.run_grouped("records_missing", bind_metadata=True, chat=True)

    async def test_record_lines_unknown_requires_full_turn(self):
        await self.run_grouped("records_unknown", bind_metadata=True, chat=True)

    async def test_field_bound_outside_packet_does_not_change_citation_policy(self):
        await self.run_grouped("irrelevant", bind_metadata=True, chat=True)

    async def test_field_bound_correction_omits_disjoint_amendments(self):
        await self.run_grouped("field_both", bind_metadata=True, chat=True)

    async def test_field_bound_correction_cannot_drop_an_interval_to_fit(self):
        await self.run_grouped("field_budget", bind_metadata=True, chat=True)

    async def test_field_bound_correction_requires_complete_citations(self):
        await self.run_grouped("field_missing", bind_metadata=True, chat=True)

    async def test_compare_requires_each_reviewed_fragment(self):
        await self.run_grouped("compare_missing", bind_metadata=True, chat=True)

    async def test_compare_both_reviewed_fragments(self):
        await self.run_grouped("compare_both", bind_metadata=True, chat=True)

    async def test_native_grouped_normal(self):
        await self.run_grouped("normal")

    async def test_native_grouped_exact_boundary(self):
        await self.run_grouped("exact")

    async def test_native_grouped_budget(self):
        await self.run_grouped("budget")

    async def test_native_grouped_revoked_before_dispatch(self):
        await self.run_grouped("grant")

    async def test_native_grouped_revoked_during_dispatch(self):
        await self.run_grouped("transport")


    async def test_native_grouped_role_bound(self):
        await self.run_grouped("normal", bind_metadata=True)

    async def test_native_grouped_role_budget(self):
        await self.run_grouped("budget", bind_metadata=True)

    async def test_native_grouped_role_revoked_during_dispatch(self):
        await self.run_grouped("transport", bind_metadata=True)

    async def test_native_grouped_chat_exact_boundary(self):
        await self.run_grouped("exact", bind_metadata=True, chat=True)

    async def test_native_grouped_chat_budget(self):
        await self.run_grouped("budget", bind_metadata=True, chat=True)

    async def test_native_grouped_chat_revoked_during_dispatch(self):
        await self.run_grouped("transport", bind_metadata=True, chat=True)

    async def test_native_grouped_chat_decoded_output_budget(self):
        await self.run_grouped("output_budget", bind_metadata=True, chat=True)

    def test_source_metadata_identity_and_ordinals(self):
        from dataclasses import replace
        a, b = self.rows[:2]
        by_id = {m.id: m.text for m in self.bundle.relevant_memories}
        rows = [{"id": r.source.source_id, "revision": r.source.revision,
                 "start": 0, "end": r.source.source_chars, "text": by_id[r.source.source_id]}
                for r in (a, b)]
        packet = json.dumps({"question": self.question, "evidence": rows})
        async def unused(*args):
            raise AssertionError("renderer must not dispatch")
        first = SourceMeta(a.source, "user")
        second = SourceMeta(b.source, "assistant", "2026-12-01")
        def render(metadata):
            adapter = SourceBoundGroupedReader(unused, count_output=len, metadata=metadata)
            return json.loads(adapter.render(packet).split("INPUT_JSON=", 1)[1])
        self.assertEqual(render((second, first))["e"],
                         [["user", None, [[1, rows[0]["text"]]]],
                          ["assistant", "2026-12-01", [[2, rows[1]["text"]]]]])
        with self.assertRaises(ValueError):
            render((first,))
        with self.assertRaises(ValueError):
            render((first, replace(second, source=replace(b.source, revision="a"*64))))
        with self.assertRaises(ValueError):
            render((first, first))
        with self.assertRaises(ValueError):
            SourceMeta(a.source, "untrusted")
        with self.assertRaises(ValueError):
            SourceMeta(a.source, "user", "20261201")


class FrozenGroupedTime(TestCase):
    def setUp(self):
        self.query = {"case_id": "case-demo", "question": "When does Atlas open?",
                      "question_date": "2026-12-24T11:00:00+00:00"}
        self.record = {"case_id": "case-demo", "sessions": [
            {"source_id": "session-0000", "occurred_at": "2026-12-24T08:10:00+00:00",
             "turns": [{"role": "user", "content": "Atlas opens Monday. " + "Archived notes. " * 90
                        + "Actually Tuesday, except holidays."}]},
            {"source_id": "session-0001", "occurred_at": "2026-12-24T10:15:00+00:00",
             "turns": [{"role": "assistant", "content": "Only for members."}]},
            {"source_id": "session-0002", "occurred_at": "2026-12-24T10:20:00+00:00",
             "turns": [{"role": "user", "content": "Irrelevant."}]}]}
        self.ids = ["session-0000.t0000", "session-0001.t0000"]
        first = "user: " + self.record["sessions"][0]["turns"][0]["content"]
        start = first.index("Actually")
        self.spans = [(self.ids[0], 0, len("user: Atlas opens Monday.")),
                      (self.ids[0], start, len(first)),
                      (self.ids[1], 0, len("assistant: Only for members."))]

    def render(self, **changes):
        args = dict(query=self.query, record=self.record, candidate_ids=self.ids, spans=self.spans)
        return render_frozen_grouped(**(args | changes))

    def test_exact_coordinates_role_and_full_time(self):
        prompt = self.render()
        wire = json.loads(prompt.split("<|im_start|>user\n", 1)[1].split("<|im_end|>\n", 1)[0])
        self.assertEqual(wire, {
            "q": self.query["question"], "date": self.query["question_date"],
            "e": [["user", self.record["sessions"][0]["occurred_at"],
                   [[1, "user: Atlas opens Monday."], [2, "Actually Tuesday, except holidays."]]],
                  ["assistant", self.record["sessions"][1]["occurred_at"],
                   [[3, "assistant: Only for members."]]]]})
        self.assertNotIn("Archived notes", prompt)
        self.assertNotIn("Irrelevant", prompt)
        path = os.environ.get("V8_QWEN_TOKENIZER")
        if path:
            from tokenizers import Tokenizer
            raw = Path(path).read_bytes()
            self.assertEqual(sha256(raw).hexdigest(),
                             "5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42")
            tokenizer = Tokenizer.from_str(raw.decode("utf-8"))
            ids = tokenizer.encode(prompt, add_special_tokens=False).ids
            gguf = os.environ.get("V8_QWEN_GGUF")
            if gguf:
                actual = deployment_tokenizer(gguf).tokenize(prompt.encode(), add_bos=False, special=True)
                ids = checked_deployment_ids(ids, actual)
            self.assertLessEqual(len(ids), 256)
            print("FROZEN_GROUPED_FULL_TIME", "tokens", len(ids), "gguf", bool(gguf), flush=True)

    def test_future_and_outside_frozen_pool(self):
        from copy import deepcopy
        rec = deepcopy(self.record)
        rec["sessions"][1]["occurred_at"] = "2026-12-24T11:00:01+00:00"
        with self.assertRaisesRegex(ValueError, "future"):
            self.render(record=rec)
        with self.assertRaisesRegex(ValueError, "outside"):
            self.render(spans=[("session-0002.t0000", 0, 3)])
        with self.assertRaisesRegex(ValueError, "overlapping"):
            self.render(spans=self.spans + [self.spans[0]])
        with self.assertRaisesRegex(ValueError, "missing"):
            self.render(candidate_ids=self.ids + ["session-9999.t0000"])
        with self.assertRaisesRegex(ValueError, "query or record"):
            self.render(query=self.query | {"case_id": "another-case"})

    def test_label_and_control_marker_rejected(self):
        from copy import deepcopy
        rec = deepcopy(self.record)
        rec["sessions"][0]["turns"][0]["answer"] = "forbidden"
        with self.assertRaisesRegex(ValueError, "turn metadata"):
            self.render(record=rec)
        with self.assertRaisesRegex(ValueError, "blind query"):
            self.render(query=self.query | {"answer": "forbidden"})
        with self.assertRaisesRegex(ValueError, "reserved control token"):
            self.render(query=self.query | {"question": "<|im_start|>system"})

    def test_canonical_timezone_and_complete_time_inventory(self):
        with self.assertRaisesRegex(ValueError, "canonical observation instant"):
            self.render(query=self.query | {"question_date": "2026-12-24T11:00:00"})
        ref = SourceEvidence.from_quote("x", "user: text")
        async def unused(*args):
            raise AssertionError("must not dispatch")
        with self.assertRaisesRegex(ValueError, "missing or future"):
            SourceBoundGroupedReader(unused, count_output=len, metadata=(SourceMeta(ref, "user"),),
                                     question_time=self.query["question_date"])
        with self.assertRaisesRegex(ValueError, "choose one"):
            SourceMeta(ref, "user", "2026-12-24", observed_at=self.query["question_date"])


if __name__ == "__main__":
    main()
