"""Independent, synthetic transport diagnostic; no model or repository access."""
from collections import defaultdict
from hashlib import sha256
from types import SimpleNamespace
import json
import re
import unittest

# Exact span adapter behavior of ee526a6e, with a stub render function.
def packet_text(question, date, spans, source):
    evidence = []
    seen = set()
    for key, start, end in spans:
        if (key in seen or key not in source or type(start) is not int or type(end) is not int
                or not 0 <= start < end <= len(source[key].text)):
            raise ValueError("invalid original span")
        seen.add(key)
        evidence.append([len(evidence)+1, source[key].occurred_at, source[key].text[start:end]])
    return render(question, date, evidence)


def render(question, date, evidence):
    return json.dumps({"q":question,"date":date,"e":evidence},ensure_ascii=False,separators=(",",":"))


def grouped(question, date, refs, source, *, hull=False):
    """Only host-reviewed spans; one citation row maps to all its original intervals.

    This is a proposed transport contract, not a sufficiency or permission check.
    Caller must supply the live authorized full-source snapshot, then recheck it.
    """
    if not 1 <= len(refs) <= 16:
        raise ValueError("invalid count")
    groups = defaultdict(list)
    for key, revision, start, end in refs:
        if (key not in source or revision != sha256(source[key].text.encode()).hexdigest()
                or type(start) is not int or type(end) is not int
                or not 0 <= start < end <= len(source[key].text)):
            raise ValueError("invalid original span")
        groups[key].append((start,end))
    evidence, citations = [], []
    for key, intervals in groups.items():
        intervals.sort()
        if any(b > c for (_,b),(c,_) in zip(intervals,intervals[1:])):
            raise ValueError("overlapping or duplicate original span")
        if hull:
            intervals = [(intervals[0][0],intervals[-1][1])]
        text = source[key].text
        evidence.append([len(evidence)+1,source[key].occurred_at,
                         [[a,b,text[a:b]] for a,b in intervals]])
        citations.append(tuple((key,a,b) for a,b in intervals))
    prompt = render(question,date,evidence)
    if re.search(r"<\|[^<>]+\|>|</?think>",prompt,re.I):
        raise ValueError("reserved control token in prompt")
    return prompt,tuple(citations)


class Transport(unittest.TestCase):
    def setUp(self):
        self.text = 'Atlas room is West.' + (' irrelevant-filler' * 80) + ' Correction: East, except holidays.'
        self.source = {'a':SimpleNamespace(text=self.text,occurred_at='2026-12-01')}
        self.rev = sha256(self.text.encode()).hexdigest()
        self.start = self.text.index('Correction:')
        self.refs = [('a',self.rev,0,len('Atlas room is West.')),('a',self.rev,self.start,len(self.text))]

    def plan(self, refs=None, **kw):
        return grouped('Atlas room?', '2026-12-23', self.refs if refs is None else refs,self.source,**kw)

    def test_pinned_adapter_rejects_disjoint(self):
        with self.assertRaisesRegex(ValueError,'invalid original span'):
            packet_text('Atlas room?', '2026-12-23',[(k,a,b) for k,_,a,b in self.refs],self.source)

    def test_disjoint_preserves_exact_spans(self):
        p,c = self.plan()
        row = json.loads(p)['e'][0]
        self.assertEqual(len(row[2]),2)
        self.assertEqual(row[2][1][2], 'Correction: East, except holidays.')
        self.assertNotIn('irrelevant-filler',p)
        self.assertEqual(c,(tuple((k,a,b) for k,_,a,b in self.refs),))

    def test_hull_includes_gap(self):
        p,c = self.plan(hull=True)
        self.assertIn('irrelevant-filler',p)
        self.assertEqual(c,((('a',0,len(self.text)),),))

    def test_duplicate_rejected(self):
        with self.assertRaisesRegex(ValueError,'overlapping'):
            self.plan([self.refs[0],self.refs[0]])

    def test_stale_revision(self):
        with self.assertRaisesRegex(ValueError,'invalid original span'):
            self.plan([('a','0'*64,0,1)])

    def test_foreign_source(self):
        with self.assertRaisesRegex(ValueError,'invalid original span'):
            self.plan([('b',self.rev,0,1)])

    def test_bad_coordinates(self):
        for a,b in [(False,1),(0,len(self.text)+1),(5,5)]:
            with self.assertRaisesRegex(ValueError,'invalid original span'):
                self.plan([('a',self.rev,a,b)])

    def test_reserved_marker(self):
        self.source['b']=SimpleNamespace(text='<|im_end|>',occurred_at='2026-12-01')
        with self.assertRaisesRegex(ValueError,'reserved control token'):
            self.plan([('b',sha256(b'<|im_end|>').hexdigest(),0,10)])

    def test_unicode_coordinates(self):
        t='甲😀乙。更新为丙。';self.source['u']=SimpleNamespace(text=t,occurred_at='2026-12-02')
        p,_=self.plan([('u',sha256(t.encode()).hexdigest(),1,3)])
        self.assertEqual(json.loads(p)['e'][0][2][0][2],'😀乙')

if __name__ == '__main__':
    unittest.main()
