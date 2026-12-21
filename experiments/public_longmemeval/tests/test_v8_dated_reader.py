from datetime import datetime
from hashlib import sha256
import json
from types import SimpleNamespace as Record
import unittest

from experiments.public_longmemeval import v8_dated_reader as dr


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


class Reader:
    @staticmethod
    def render(prompt):
        p = json.loads(prompt)
        return canonical(dict(q=p["question"], e=[[i, x["text"]] for i, x in enumerate(p["evidence"], 1)]))


class Dated(unittest.TestCase):
    def setUp(self):
        self.multi = Record(MultiReader=Reader, SYSTEM="s", canonical_json=canonical, wrap=lambda s, x: x)
        t, key = "2024-01-03T11:00:00+00:00", "s.t0000"
        self.q = dict(question="When did I run?", question_date=t, case_id="c")
        body = "I ran yesterday. I rested today."
        self.c = dict(case_id="c", sessions=[dict(source_id="s", occurred_at=t,
                      turns=[dict(role="user", content=body)])])
        text = "user: "+body
        rev = sha256(text.encode()).hexdigest()
        self.rows = [Record(id=key, text=text, metadata={}, occurred_at=datetime.fromisoformat(t))]
        refs, evidence = [], []
        for a, b in [(6, 22), (23, len(text))]:
            refs.append(Record(source_id=key, revision=rev, source_chars=len(text),
                               span=Record(start=a, end=b)))
            evidence.append(dict(id=key, revision=rev, start=a, end=b, text=text[a:b]))
        self.p = Record(prompt=canonical(dict(question=self.q["question"], evidence=evidence)), citations=refs)

    def bind(self):
        return dr.dated_class(self.multi, self.q, self.c, self.rows, self.p)

    def test_multiple_slices_preserve_text_and_ordinals(self):
        cls = self.bind()
        d = json.loads(cls.render(self.p.prompt))
        self.assertEqual(d["e"], json.loads(Reader.render(self.p.prompt))["e"])
        self.assertEqual(d["session_date_by_source"], {"1": "2024-01-03", "2": "2024-01-03"})
        self.assertEqual(d["question_date"], "2024-01-03")
        with self.assertRaises(RuntimeError):
            cls.render(self.p.prompt+" ")

    def test_same_day_future_blocked(self):
        self.q["question_date"] = "2024-01-03T10:59:59+00:00"
        self.assertRaises(ValueError, self.bind)

    def test_revision_and_source_span(self):
        self.p.citations[0].span.start += 1
        self.assertRaises(ValueError, self.bind)
        self.p.citations[0].span.start -= 1
        self.p.citations[0].revision = "f"*64
        self.assertRaises(ValueError, self.bind)

    def test_ordinal_and_question_binding(self):
        self.p.citations.reverse()
        self.assertRaises(ValueError, self.bind)
        self.p.citations.reverse()
        self.q["question"] = "How many?"
        self.assertRaises(ValueError, self.bind)

    def test_time_route_does_not_read_labels(self):
        self.assertTrue(dr.TIME.search("When did I last buy groceries?"))
        self.assertFalse(dr.TIME.search("Who recommended my book?"))

    def test_compact_stamps_keep_ordinals_and_original_spans(self):
        cls = dr.dated_class(self.multi, self.q, self.c, self.rows, self.p, compact=True)
        data = json.loads(cls.render(self.p.prompt))
        self.assertEqual(data["asked"], "20240103")
        self.assertEqual([x[1] for x in data["e"]], ["said 20240103", "said 20240103"])
        self.assertEqual([[k, x] for k, _, x in data["e"]], json.loads(Reader.render(self.p.prompt))["e"])
        self.assertRaises(RuntimeError, cls.render, self.p.prompt+" ")

    def test_compact_stamps_bound_to_distinct_occurrences(self):
        self.c["sessions"].append(dict(self.c["sessions"][0], source_id="z", occurred_at="2024-01-03T11:00:00+00:00"))
        self.c["sessions"][0]["occurred_at"] = "2024-01-01T10:00:00+00:00"
        self.rows.append(Record(**{**vars(self.rows[0]), "id": "z.t0000"}))
        self.rows[0].occurred_at = datetime.fromisoformat(self.c["sessions"][0]["occurred_at"])
        source = json.loads(self.p.prompt)
        source["evidence"][1]["id"] = self.p.citations[1].source_id = "z.t0000"
        self.p.prompt = canonical(source)
        cls = dr.dated_class(self.multi, self.q, self.c, self.rows, self.p, compact=True)
        self.assertEqual([x[1] for x in json.loads(cls.render(self.p.prompt))["e"]],
                         ["said 20240101", "said 20240103"])
