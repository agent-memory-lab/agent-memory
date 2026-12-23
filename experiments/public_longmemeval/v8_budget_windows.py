"""Question-only proposals of contiguous original source spans, never a token gate."""
import re

# Do not split decimals, abbreviations, or a list index from its value.
_END = re.compile(r'''[。！？!?；;]+["'”’）)]*|\n+|\.["'”’)]*(?=\s|$)''')
_PART = re.compile(
    r",(?!(?<=\d,)\d)|[，、]|(?<=\s)[–—|•-](?=\s)|"
    r"(?<=\s)(?=\d{1,3}[.)]\s|(?:and|whereas|then)\s)", re.I,
)
_WORD = re.compile(r"[\u3400-\u9fff]+|[^\W_]+", re.UNICODE)
_STOP = set(("a an and are as at be by did do does for from had has have how i in is it "
             "me my of on or that the this to was were what when where which who why "
             "with would you your").split())
_CHANGE = re.compile(
    r"\b(?:actually|instead|correction|corrected|rather|but|however|except|updated?|"
    r"no longer|i meant|turns out|scratch that|sorry|changed to)\b|更正|改为|其实|不过|但是|而是|后来|不再"
    r"|^(?:only|not|unless|provided that|excluding|except)\b|^(?:仅|除非|并非|只限)",
    re.I,
)
_DETAIL = re.compile(
    r"\d|\b(?:not|never|only|unless|until|except|before|after|since|last|today|"
    r"yesterday|tomorrow|next|no|without|at least|at most)\b|n['’]t\b|仅|没有|之前|之后|昨天|不",
    re.I,
)


def _terms(value):
    out = set()
    for word in _WORD.findall(value.casefold()):
        if "\u3400" <= word[0] <= "\u9fff" and len(word) > 1:
            out.update(word[i:i + 2] for i in range(len(word) - 1))
        elif word not in _STOP:
            out.add(word)
    return out


def _pieces(text, start, end, pattern):
    left = start
    for match in pattern.finditer(text, start, end):
        right = match.end()
        if match.group() == ".":
            prefix = text[max(left, right - 9):right - 1]
            if re.search(r"(?:^|\s)(?:[A-Z]|Mr|Mrs|Ms|Dr|Prof|e\.g|i\.e)$", prefix):
                continue
            if (re.fullmatch(r"\s*\d{1,3}", text[left:right - 1])
                    or re.search(r"\s\d{1,3}$", prefix) and text[right:right + 2].islower()):
                continue
        yield left, right
        left = right
    yield left, end


def windows(question: str, text: str, *, required=()) -> list[tuple[int, int]]:
    """Rank up to seven half-open slices. Offsets index unmodified Python text.

    No token estimates, invented ellipses or mid-word cuts. A long indivisible
    unit may have no suitable window. The caller still meters the final prompt.
    """
    if not isinstance(question, str) or not isinstance(text, str):
        raise TypeError("question and text must be strings")
    required = tuple(required)
    for a, b in required:
        if type(a) is not int or type(b) is not int or not 0 <= a < b <= len(text):
            raise ValueError("required interval outside source")
    wanted = _terms(question)
    units = []
    for a, b in _pieces(text, 0, len(text), _END):
        parts = _pieces(text, a, b, _PART) if b - a > 320 else [(a, b)]
        for left, right in parts:
            while left < right and text[left].isspace():
                left += 1
            while right > left and text[right - 1].isspace():
                right -= 1
            value = text[left:right]
            if not _WORD.search(value):
                continue
            hits = wanted & _terms(value)
            score = len(hits) + 0.28 * bool(_DETAIL.search(value))
            if units and _CHANGE.search(value[:48]):
                # Collapse an adjacent qualification or correction chain once.
                # No candidate can end between a value and its correction.
                first, _, previous = units.pop()
                units.append((first, right, max(previous, score) + 0.25))
            else:
                units.append((left, right, score))
    if not units:
        return []

    candidates = {}
    for i, (_, _, relevance) in enumerate(units):
        for start, stop in ((i, i), (i - 1, i), (i, i + 1), (i - 1, i + 1)):
            if start < 0 or stop >= len(units):
                continue
            left, right = units[start][0], units[stop][1]
            if right - left > 900:
                continue
            context = sum(min(units[j][2], 2) for j in range(start, stop + 1) if j != i)
            score = relevance + 0.23 * (context - (stop - start)) - 0.0006 * (right - left)
            key = left, right
            candidates[key] = max(candidates.get(key, float("-inf")), score)

    whole = (0, len(text))
    if required:
        # Keep reviewed obligations visible before the seven-window lexical
        # cutoff. Only use existing unit boundaries, including merged correction
        # chains. A single-source envelope may cover several distant obligations.
        for group in (*((r,) for r in required), required):
            a = min(x[0] for x in group)
            b = max(x[1] for x in group)
            hits = [(left, right) for left, right, _ in units if left < b and right > a]
            if hits:
                left, right = hits[0][0], hits[-1][1]
                if left <= a and b <= right and right - left <= 900:
                    candidates.setdefault((left, right), 0.0)
        if len(text) <= 900:
            candidates.setdefault(whole, 0.0)
        return sorted(candidates, key=lambda k: (
            -sum(k[0] <= a and b <= k[1] for a, b in required),
            k[1] - k[0], -candidates[k], k[0]))[:7]
    ranked = sorted(candidates, key=lambda k: (-candidates[k], k[1] - k[0], k[0]))
    if len(text) <= 900 and whole not in ranked[:7]:
        return ranked[:6] + [whole]
    return ranked[:7]
