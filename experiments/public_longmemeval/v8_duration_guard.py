"""Conservative exact duration normalization, isolated from the QA evaluator."""
from fractions import Fraction
import re

UNITS = {}
for value, names in (
    (1,"second seconds sec secs"),
    (60,"minute minutes min mins"),
    (3600,"hour hours hr hrs"),
    (86400,"day days"),
    (604800,"week weeks wk wks"),
):
    for name in names.split():
        UNITS[name]=value

SMALL = {w:i for i,w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split())}
TENS = {w:i*10 for i,w in enumerate("zero ten twenty thirty forty fifty sixty seventy eighty ninety".split()) if i>=2}
FRAC = {"a half":Fraction(1,2), "one half":Fraction(1,2), "half":Fraction(1,2),
        "a quarter":Fraction(1,4), "one quarter":Fraction(1,4), "three quarters":Fraction(3,4)}
UNIT_RE = "|".join(sorted(UNITS,key=len,reverse=True))
UNIT = re.compile(r"\b("+UNIT_RE+r")\b")
GATE = re.compile(r"\b(?:how long|how much time|how many (?:seconds?|minutes?|hours?|days?|weeks?))\b",re.I)

def number(s):
    if re.fullmatch(r"\d{1,12}(?:\.\d{1,8})?",s):
        return Fraction(s)
    if s in ("a","an"):
        return Fraction(1)
    if s in FRAC:
        return FRAC[s]
    if " and " in s:
        left,right=s.split(" and ",1)
        n=number(left)
        if n is not None and n.denominator==1 and right in FRAC:
            return n+FRAC[right]
        return None
    words=re.split("[- ]",s)
    if len(words)==1:
        return Fraction(SMALL[s]) if s in SMALL else Fraction(TENS[s]) if s in TENS else None
    if len(words)==2 and words[0] in TENS and 0<SMALL.get(words[1],0)<10:
        return Fraction(TENS[words[0]]+SMALL[words[1]])
    return None

def duration(text):
    if not isinstance(text,str) or len(text)>120:
        return None
    s=" ".join(text.strip().casefold().split()).removesuffix(".")
    if not s:
        return None
    total=Fraction(0)
    offset=0
    last_unit=None
    last_number=None
    for hit in UNIT.finditer(s):
        term=s[offset:hit.start()].strip()
        if offset and term.startswith("and "):
            term=term[4:]
        if term.endswith(" of an") and term[:-6] in FRAC:
            term=term[:-6]
        elif term.endswith(" an") and term[:-3] in FRAC:
            term=term[:-3]
        n=number(term)
        scale=UNITS[hit[0]]
        if n is None or n<0 or (last_unit is not None and scale>=last_unit):
            return None
        total+=n*scale
        last_unit=scale
        last_number=n
        offset=hit.end()
    if last_unit is None:
        return None
    tail=s[offset:].strip()
    if tail:
        if not tail.startswith("and ") or tail[4:] not in FRAC or last_number.denominator!=1:
            return None
        total+=FRAC[tail[4:]]*last_unit
    return total

def decide(question, reference, prediction, category, requires_abstention):
    if (category!="temporal-reasoning" or requires_abstention is not False
            or not isinstance(question,str) or not GATE.search(question)):
        return None
    a,b=duration(reference),duration(prediction)
    if a is None or b is None:
        return None
    return "correct" if a==b else "incorrect"
