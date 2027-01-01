"""Experimental reviewed-span transport, not discovery or a production reader.

The host supplies a fresh scoped snapshot and reviewed all-of obligations.
The counter measures the complete Reader input, including its template.
A covered packet establishes interval coverage only, never semantic truth.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import re

_CONTROL = re.compile(r"<\|[^<>]+\|>|</?think>", re.I)


@dataclass(frozen=True)
class Source:
    revision: str
    date: str
    role: str
    text: str


@dataclass(frozen=True)
class WindowedSource:
    """Host-authorized sparse source snapshot, using original character offsets.

    Never reconstruct the full source or fill gaps. Contiguous windows may be
    merged only when overlapping text agrees. The host owns the delivery guard.
    """
    revision: str
    date: str
    role: str
    source_chars: int
    windows: tuple[tuple[int, str], ...]

    def __post_init__(self):
        if (type(self.source_chars) is not int or self.source_chars <= 0
                or type(self.windows) is not tuple or not 1 <= len(self.windows) <= 256):
            raise ValueError("invalid source windows")
        for window in self.windows:
            if type(window) is not tuple or len(window) != 2:
                raise ValueError("invalid source window")
            start, text = window
            if (type(start) is not int or type(text) is not str or not text
                    or not 0 <= start < start + len(text) <= self.source_chars):
                raise ValueError("invalid source window")
        runs = []
        for start, text in sorted(self.windows):
            if not runs or start > runs[-1][0] + len(runs[-1][1]):
                runs.append((start, text))
                continue
            left, prior = runs[-1]
            overlap = prior[start - left:start - left + len(text)]
            if not text.startswith(overlap):
                raise ValueError("conflicting source windows")
            runs[-1] = left, prior + text[len(overlap):]
        object.__setattr__(self, "windows", tuple(runs))


def _source_size(src):
    if type(src) is Source and type(src.text) is str:
        return len(src.text)
    if type(src) is WindowedSource:
        return src.source_chars
    raise ValueError("invalid source snapshot")


@dataclass(frozen=True)
class Fragment:
    source: str
    revision: str
    start: int
    end: int


@dataclass(frozen=True)
class Citation:
    fragment: Fragment
    date: str
    role: str
    digest: str
    source_chars: int


@dataclass(frozen=True)
class Packet:
    status: str
    prompt: str | None = None
    tokens: int | None = None
    citations: tuple[Citation, ...] = ()


def _checked(ref, live):
    if type(ref) is not Fragment:
        raise ValueError("invalid fragment")
    src = live.get(ref.source)
    if (type(src) not in (Source, WindowedSource) or not src.revision
            or src.revision != ref.revision or type(src.date) is not str or not src.date
            or src.role not in ("user", "assistant", "system", "tool")
            or type(ref.start) is not int or type(ref.end) is not int
            or not 0 <= ref.start < ref.end <= _source_size(src)):
        raise ValueError("invalid or stale fragment")
    if type(src) is Source:
        return src, src.text[ref.start:ref.end]
    for start, text in src.windows:
        if start <= ref.start and ref.end <= start + len(text):
            return src, text[ref.start - start:ref.end - start]
    raise ValueError("fragment outside authorized windows")


def build_packet(question, date, selected, required, live, count, *, cap=256):
    """Use distinct integer fragment handles even for identical repeated text.

    Cross-source order is the supplied selection order; within each source
    order by original coordinates. Date and role are carried once per source.
    No search is performed; use the existing exact selector to find alternatives.
    """
    if type(cap) is not int or not 1 <= cap <= 256:
        raise ValueError("invalid cap")
    if not isinstance(question, str) or not question or not isinstance(date, str) or not date:
        raise ValueError("invalid question/date")
    selected, required = tuple(selected), tuple(required)
    if len(selected) > 16 or len(required) > 16:
        raise ValueError("unbounded fragments")
    if not required:
        return Packet("unreviewed")
    for ref in (*selected, *required):
        _checked(ref, live)
    if any(not any(s.source == r.source and s.revision == r.revision
                   and s.start <= r.start and r.end <= s.end for s in selected)
           for r in required):
        return Packet("missing_premise")
    return _render_packet(question, date, _groups(selected), live, count, cap)


def _groups(selected):
    groups = {}
    for ref in selected:
        groups.setdefault(ref.source, []).append(ref)
    for refs in groups.values():
        refs.sort(key=lambda r: (r.start, r.end))
        if any(a.end > b.start for a, b in zip(refs, refs[1:])):
            raise ValueError("overlapping or duplicate fragments")
    return tuple(groups.values())


def _render_packet(question, date, groups, live, count, cap):
    evidence, citations = [], []
    for refs in groups:
        fragments = []
        for ref in refs:
            src, text = _checked(ref, live)
            if _CONTROL.search(text):
                return Packet("unsafe_input")
            citations.append(Citation(ref, src.date, src.role, sha256(text.encode()).hexdigest(),
                                      _source_size(src)))
            fragments.append([len(citations), text])
        evidence.append([src.date, src.role, fragments])
    prompt = json.dumps({"q": question, "date": date, "e": evidence}, ensure_ascii=False,
                        separators=(",", ":"))
    if _CONTROL.search(prompt):
        return Packet("unsafe_input")
    tokens = count(prompt)
    if type(tokens) is not int or tokens <= 0:
        raise ValueError("invalid full-input count")
    if tokens > cap:
        return Packet("over_budget", tokens=tokens)
    return Packet("covered", prompt, tokens, tuple(citations))



def append_reviewed(question, date, base, additions, live, count, *, cap=256,
                    prior_batch_sizes=None):
    """Opt-in append of an entire host-reviewed fragment bundle.

    A canonical covered base retains every citation handle and exact row.
    The added groups can revisit earlier sources without renumbering them.
    Repeated source metadata is deliberately retained; meter the final wire.
    For subsequent waves the host supplies the exact prior batch sizes (in
    fragment counts). Replay each batch rather than regrouping across waves.
    No discovery, semantic approval or authority is inferred from this packet.
    """
    if type(cap) is not int or not 1 <= cap <= 256:
        raise ValueError("invalid cap")
    if not isinstance(question, str) or not question or not isinstance(date, str) or not date:
        raise ValueError("invalid question/date")
    if (type(base) is not Packet or base.status != "covered" or not base.citations
            or any(type(c) is not Citation for c in base.citations)
            or type(additions) is not tuple or not additions
            or len(base.citations) + len(additions) > 16):
        raise ValueError("invalid reviewed append")
    inventory = tuple(live.items())
    old = tuple(c.fragment for c in base.citations)
    if prior_batch_sizes is None:
        prior_batch_sizes = (len(old),)
    if (type(prior_batch_sizes) is not tuple or not 1 <= len(prior_batch_sizes) <= 16
            or any(type(n) is not int or n <= 0 for n in prior_batch_sizes)
            or sum(prior_batch_sizes) != len(old)):
        raise ValueError("invalid prior batch sizes")
    for ref in old:
        _checked(ref, live)
    _groups(old)  # Reject duplicates or overlap across every prior wave.
    groups, offset = [], 0
    for n in prior_batch_sizes:
        groups.extend(_groups(old[offset:offset + n]))
        offset += n
    if _render_packet(question, date, groups, live, count, cap) != base:
        raise ValueError("base packet drift")
    for ref in additions:
        _checked(ref, live)
    _groups((*old, *additions))  # Reject overlap across every wave.
    result = _render_packet(question, date, (*groups, *_groups(additions)),
                            live, count, cap)
    if tuple(live.items()) != inventory:
        raise ValueError("append snapshot drift")
    if result.status == "covered":
        if result.citations[:len(old)] != base.citations or count(result.prompt) != result.tokens:
            raise ValueError("append packet drift")
        if tuple(live.items()) != inventory:
            raise ValueError("append snapshot drift")
    return result

def resolve_citations(packet, handles, live):
    """Resolve only the cited fragments, against a refreshed host snapshot.

    This is not a guard against a newly inserted counterclaim: the caller must
    revalidate the candidate snapshot and authorization around Reader I/O.
    """
    if packet.status != "covered":
        raise ValueError("packet not covered")
    for c in packet.citations:
        src, text = _checked(c.fragment, live)
        if (src.date, src.role, sha256(text.encode()).hexdigest(), _source_size(src)) != (
                c.date, c.role, c.digest, c.source_chars):
            raise ValueError("changed source metadata or text")
    seen, out = set(), []
    for handle in handles:
        if type(handle) is not int or not 1 <= handle <= len(packet.citations) or handle in seen:
            raise ValueError("invalid citation handle")
        seen.add(handle)
        out.append(packet.citations[handle - 1].fragment)
    return tuple(out)
