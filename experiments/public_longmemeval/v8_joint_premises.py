"""Development-only joint lexical premise coverage, not semantic proof."""
import re
from collections import Counter
from . import v8_asof_quote_packing as quotes
from . import v8_asof_reader_capacity as base

WIDTH, DEPTH, CAP = 4, 3, 256
SPLIT = re.compile(r"\b(?:and|or|before|after|versus|compared to|as well as)\b|[;?]", re.I)


def joint_plan(query, sources, old, encoders):
    ranking, pool = old["ranking"], old["pool"]
    allowed = set(pool)
    if (len(ranking) != len(set(ranking)) or len(pool) != len(allowed)
            or not allowed <= set(ranking) <= sources.keys()
            or len(pool) > 64 or set(encoders) != set(base.MODELS)):
        raise ValueError("invalid frozen pool/tokenizers")
    fs = tuple(dict.fromkeys(frozenset(quotes.terms(s))
               for s in SPLIT.split(query["question"]) if quotes.terms(s)))
    terms = set().union(*fs)
    df = Counter(t for k in pool for t in quotes.terms(sources[k][1]) & terms)
    weights = {t: 1+4*(len(pool)-df[t])//max(1,len(pool)) for t in terms}
    options = []
    for rank,k in enumerate(ranking):
        if k not in allowed:
            continue
        when,text = sources[k]
        local = []
        for a,b,quote in quotes.quote_options(text,dependency_closure=True):
            hit = frozenset(quotes.terms(text[a:b]) & terms)
            if hit:
                local.append((rank,k,a,b,when,quote,hit))
        full = [x for x in local if x[2] == 0]
        short = sorted((x for x in local if x[2] != 0),
                       key=lambda x:(-sum(weights[t] for t in x[6]),
                                     x[3]-x[2],x[2],x[3]))
        options.extend(full+short[:2])

    def render(items):
        ordered = sorted(items,key=lambda x:(x[0],x[2],x[3]))
        plan = dict(spans=[[x[1],x[2],x[3]] for x in ordered],
                    pieces=[[x[4],x[5]] for x in ordered])
        prompt = base.render(dict(query,arms={"x":plan}),"x")
        ns = {k:f(prompt)[1] for k,f in encoders.items()}
        if any(type(n) is not int or n <= 0 for n in ns.values()):
            raise ValueError("invalid tokenizer count")
        return plan,prompt,ns

    def support(items):
        # Credit each question facet by its strongest individual span, then
        # complementary union coverage. This is not semantic entailment.
        scores = [max((1000*sum(weights[t] for t in f & x[6])//
                           max(1,sum(weights[t] for t in f)) for x in items),
                      default=0) for f in fs]
        union = set().union(*(x[6] for x in items))
        return (sum(scores),sum(weights[t] for t in union))

    def signature(items):
        return tuple(sorted((x[0],x[2],x[3]) for x in items))

    def objective(items,ns):
        return (*support(items),sum(x[2]==0 for x in items),
                -sum(x[0] for x in items),-max(ns.values()))

    empty = render([])
    best = (objective([],empty[2]),(),empty)
    beam,seen = [()],{()}
    for _ in range(DEPTH):
        proposals = []
        for items in beam:
            used = {x[1] for x in items}
            for opt in options:
                if opt[1] in used:
                    continue
                new = items+(opt,)
                sig = signature(new)
                if sig in seen:
                    continue
                seen.add(sig)
                # Do not fill unused space with lexically redundant records.
                if support(new) <= support(items):
                    continue
                result = render(new)
                if max(result[2].values()) > CAP:
                    continue
                score = objective(new,result[2])
                proposals.append((score,new,result))
                if score > best[0]:
                    best = (score,new,result)
        if not proposals:
            break
        proposals.sort(key=lambda x:(x[0],tuple((-a,-b,-c) for a,b,c in signature(x[1]))),reverse=True)
        beam = [x[1] for x in proposals[:WIDTH]]
    plan,prompt,ns = best[2]
    if plan["spans"] and max(ns.values()) > CAP:
        raise ValueError("dispatch over cap")
    return plan,prompt,ns


def self_test():
    dt="2026-01-01T00:00:00+00:00"
    q=dict(case_id="test",question="Paris and Rome?",question_date=dt)
    sources={"a":(dt,"user: Paris."),"b":(dt,"user: Rome."),
             "c":(dt,"user: Paris. Paris."),"d":(dt,"user: unrelated.")}
    old=dict(ranking=list(sources),pool=list(sources))
    enc={k:lambda p:(None,200+25*p.count("user:")) for k in base.MODELS}
    plan,_,ns=joint_plan(q,sources,old,enc)
    assert {s[0] for s in plan["spans"]}=={"a","b"} and max(ns.values())<=CAP
    try:
        joint_plan(q,sources,dict(old,pool=["future"]),enc)
    except ValueError:
        pass
    else:
        raise AssertionError("out-of-pool accepted")
    assert not joint_plan(dict(q,question="unmentioned topic"),sources,old,enc)[0]["spans"]
    corrected="user: Paris. However, actually Rome."
    assert not any(corrected[a:b]=="Paris." for a,b,_ in
                   quotes.quote_options(corrected,dependency_closure=True))
