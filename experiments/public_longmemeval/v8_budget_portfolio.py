"""Bounded source-window selection. Only the renderer determines feasibility."""
from dataclasses import dataclass
import re


_STOP = frozenset("""
a an and are as at be been by can could did do does for from get had has have how i in is it
me my of on or our s so that the their them there they this to was we were what when where
which who why will with would you your many much tell about please
""".split())
_CHANGE = frozenset("actually instead changed corrected now previously formerly no not never updated".split())
_MONTHS = frozenset("""
january february march april may june july august september october november december
jan feb mar apr jun jul aug sep sept oct nov dec yesterday today tomorrow
""".split())
_TOKEN = re.compile(r"\d+(?:[./:-]\d+)*|[\u3400-\u9fff]|[^\W\d_\u3400-\u9fff]+")
_LIMITS = (84, 60, 44, 36, 28, 20, 16, 10)  # 298 full packet counts


def _terms(text):
    return frozenset(_TOKEN.findall(text.casefold())) - _STOP


@dataclass(frozen=True)
class _Window:
    span: tuple
    sequence: tuple
    words: frozenset
    hits: frozenset
    values: frozenset
    changed: bool
    prior: float
    size: int


def _window(item, query, order):
    key, start, end, text = item
    if (type(start) is not int or type(end) is not int or not 0 <= start < end
            or type(text) is not str or len(text) != end - start):
        raise ValueError("expected an unmodified source window")
    sequence = tuple(_TOKEN.findall(text.casefold()))
    words = frozenset(sequence) - _STOP
    values = frozenset(w for w in words if w[0].isdigit() or w in _MONTHS)
    return _Window((key, start, end), sequence, words, words & query, values, bool(words & _CHANGE),
                   1 / (1 + order / 6), len(text))


def _gain(w, selected, covered):
    """Value new question terms and preserve competing versions of the same fact."""
    overlap = 0.0
    contrast = bridge = False
    for old in selected:
        if w.span[0] == old.span[0] or w.sequence == old.sequence:
            return 0
        common = w.words & old.words
        similarity = len(common) / len(w.words | old.words)
        overlap = max(overlap, similarity)
        if old.hits and len(common - w.values - _CHANGE) >= 2:
            bridge = True
        shared = (old.hits & w.hits) - w.values - _CHANGE
        if shared and ((old.values and w.values and old.values != w.values)
                       or old.changed != w.changed
                       or (old.words == w.words and old.sequence != w.sequence)):
            contrast = True
    new = len(w.hits - covered)
    if selected and not w.hits and covered and not bridge:
        return 0
    if not new and not contrast and overlap >= 0.72:
        return 0
    support = (w.prior + 0.18 * len(w.hits) + 0.025 * min(len(w.words), 12))
    if w.hits:
        support += 0.45 * bool(w.values) + 0.32 * w.changed
    return 3 * new + 1.7 * contrast + support * (1 - overlap)


def _requirements(spans):
    """Trusted, half-open source intervals; never infer obligations from labels."""
    result = []
    for span in spans:
        if not isinstance(span, (list, tuple)) or len(span) != 3:
            raise ValueError("invalid required span")
        key, start, end = span
        if type(start) is not int or type(end) is not int or not 0 <= start < end:
            raise ValueError("invalid required span")
        result.append((key, start, end))
    return tuple(dict.fromkeys(result))


def _coverage(span, required):
    key, start, end = span
    return frozenset(i for i, (k, a, b) in enumerate(required)
                     if k == key and start <= a and b <= end)


def choose(question, options, measure, cap=256, *, required_spans=()):
    """Return original spans in retrieval order. No answer, labels or token estimates.

    Keep both high-utility and cheap prefixes, so a failed expansion can be
    retried with shorter windows from the same sources. Pruning is heuristic.
    An explicit required interval must be contained in a selected window;
    source-key presence alone does not count. An empty strict result is not
    proof of infeasibility: the bounded search may miss a feasible packet.
    """
    if type(cap) is not int or not 1 <= cap <= 256:
        raise ValueError("invalid input cap")
    required = _requirements(required_spans)
    target = frozenset(range(len(required)))
    query = _terms(question)
    ranks, windows, seen = {}, [], set()
    for item in options:
        rank = ranks.setdefault(item[0], len(ranks))
        w = _window(item, query, rank)
        if w.span not in seen and (w.words or _coverage(w.span, required)):
            seen.add(w.span)
            windows.append(w)

    coverage = [_coverage(w.span, required) for w in windows]
    if not target <= frozenset().union(*coverage):
        return []

    def satisfied(ids):
        return frozenset().union(*(coverage[i] for i in ids))

    def spans(ids):
        return [list(windows[i].span) for i in ids]

    # Reserve opportunities for both detailed and compact windows of one key.
    beam = [((), 0.0, 0)]
    best = (0.0, 0, ())
    for depth, limit in enumerate(_LIMITS):
        candidates = {}
        for ids, score, _ in beam:
            selected = [windows[i] for i in ids]
            covered = frozenset().union(*(w.hits for w in selected))
            choices = []
            met = satisfied(ids)
            for i, w in enumerate(windows):
                gain = _gain(w, selected, covered) if w.words else 0
                # Mandatory intervals may be lexically identical or unrelated
                # to the question wording. Retain the legacy one-window per
                # key transport restriction until the grouped reader is used.
                needed = coverage[i] - met
                if needed and not any(w.span[0] == old.span[0] for old in selected):
                    gain = max(gain, 0.01)
                if gain:
                    choices.append((i, gain))
            ranked = sorted(choices, key=lambda p: (-len(coverage[p[0]] - met), -p[1]))
            compact = sorted(choices, key=lambda p: (-len(coverage[p[0]] - met),
                                                     -p[1] / (40 + windows[p[0]].size)))
            offered = set()
            for pair in zip(ranked, compact):
                for i, gain in pair:
                    if i in offered:
                        continue
                    offered.add(i)
                    key = tuple(sorted((*ids, i)))
                    # Interleave beam parents and compact alternatives. Size
                    # only schedules probes, never authorizes a packet.
                    priority = (-len(met | coverage[i]), len(offered), -score - gain, key)
                    if key not in candidates or priority < candidates[key][0]:
                        candidates[key] = (priority, score + gain)
        feasible = []
        for ids in sorted(candidates, key=lambda k: candidates[k][0])[:limit]:
            cost = measure(spans(ids))
            if type(cost) is not int or cost < 0:
                raise ValueError("invalid rendered token count")
            if cost > cap:
                continue
            score = candidates[ids][1]
            feasible.append((ids, score, cost))
        # A zero-hit parent could sneak unrelated facts in before the first
        # direct match. Start from a measured match if one fits, then allow
        # indirect support only through shared nonnumeric content.
        if depth == 0 and not required:
            direct = [p for p in feasible if windows[p[0][0]].hits]
            feasible = direct or feasible
        for ids, score, cost in feasible:
            if target <= satisfied(ids) and (score, -cost) > best[:2]:
                best = (score, -cost, ids)
        if not feasible:
            break
        quality = sorted(feasible, key=lambda p: (-len(satisfied(p[0])), -p[1], p[2]))
        density = sorted(feasible, key=lambda p: (-len(satisfied(p[0])), -p[1] / (1 + p[2])))
        beam = list(dict.fromkeys(p for pair in zip(quality, density) for p in pair))[:4]
    return spans(best[2])
