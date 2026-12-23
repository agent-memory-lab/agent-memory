"""An opt-in, contiguous session window for implicit corrections.

Native SQLite or the host supplies ordered event IDs for one conversation, never
links or answer labels. Missing, displaced and extra events block dispatch.
Surface cues expand native retrieval only. Never append them to the question.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import uuid4
import re

from agent_memory.domain import MemoryScope


@dataclass(frozen=True, slots=True)
class DialogueWindow:
    scope: MemoryScope
    event_ids: tuple[str, ...]
    speakers: tuple[str, ...] = ()

    def __post_init__(self):
        ids = self.event_ids
        if self.speakers != () and (type(self.speakers) is not tuple or len(self.speakers) != len(ids)
                                   or any(type(a) is not str or not a.strip() for a in self.speakers)):
            raise ValueError("invalid speaker inventory")
        if (type(self.scope) is not MemoryScope or not self.scope.session_id
                or type(ids) is not tuple or not 2 <= len(ids) <= 8
                or any(type(i) is not str or not i.strip() for i in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("complete scoped dialogue window required")

    def validate(self, scope, items):
        if (scope != self.scope or tuple(m.id for m in items) != self.event_ids
                or any(a.occurred_at >= b.occurred_at for a, b in zip(items, items[1:]))):
            raise ValueError("dialogue window changed or incomplete")

    def expand(self, query):
        if query.scope != self.scope or len(self.event_ids) > query.limit:
            raise ValueError("incompatible dialogue scope or recall limit")
        cues = ' actually instead make that sorry meant rather former latter 前者 后者 "not" "no" 还是 不对 说错了 换成 定在 不是'
        return replace(query, text=query.text + cues, request_id=str(uuid4()))


_EN = r"[A-Za-z0-9][A-Za-z0-9-]{0,39}"
_ZH = r"[\u4e00-\u9fffA-Za-z0-9]{1,16}"
_ENGLISH = re.compile(
    rf"(?:(?:actually|no|sorry),? +)?(?:make (?:that|it) |I meant |it(?:['’]s| is) )"
    rf"({_EN})(?: instead)?|(?:actually,? +)?({_EN}) instead", re.I | re.ASCII,
)
_CHINESE = re.compile(
    rf"(?:(?:不对|说错了)[，, ]*是|还是(?:选|用|定在)|那就换成)({_ZH}?)吧?"
)
_PAIR = re.compile(rf"not ({_EN}), *({_EN})|不是({_ZH})[，,]是({_ZH})", re.I | re.ASCII)


def implicit(text, history):
    """Allow ellipsis only with one compatible antecedent, never nearest by rank."""
    from .v8_explicit_changes import _UNSAFE
    if len(text) > 160 or "\n" in text or "\r" in text:
        return None
    body = text.strip().removesuffix(".").removesuffix("。")
    if re.match(r"it(?:['’]s| is) ", body, re.I) and not body.lower().endswith(" instead"):
        return None
    pair = _PAIR.fullmatch(body)
    if pair:
        old, value = [v for v in pair.groups() if v]
    else:
        match = _CHINESE.fullmatch(body) or _ENGLISH.fullmatch(body)
        if not match:
            return None
        old, value = None, next(v for v in match.groups() if v)
    if (_UNSAFE.search(value) or re.search("或者|也许|可以|应该|再说|待定|暂时|大概|算了|的话|吗|呢|试试", value)
            or value.lower() in {"not", "maybe", "unknown", "pending", "cancelled", "it", "that", "none"}):
        return None
    fields = [f for f, (_, last, _) in history.items() if old is None or old == last]
    if len(fields) != 1:
        raise ValueError("ambiguous dialogue antecedent")
    return fields[0], value, True, old


def _session_inventory(repository, scope, speaker_local=False):
    """Read only membership under a single SQLite snapshot; never hydrate text."""
    from contextlib import closing

    key = scope.partition_key()
    with closing(repository._connect()) as db:
        db.execute("BEGIN")
        gap = db.execute("SELECT 1 FROM memory_tombstones WHERE partition_key=? "
                         "AND memory_table='events' LIMIT 1", (key,)).fetchone()
        rows = db.execute("SELECT id,actor,occurred_at,archived_at,event_type FROM events "
                          "WHERE partition_key=? ORDER BY occurred_at DESC,id DESC LIMIT 9", (key,)).fetchall()
    # Inspect the ninth event as a boundary witness. Never cut to fit the cap.
    # An earlier matching retrieval hit still blocks dispatch at validate().
    for i in range(1, len(rows)):
        newer, older = (datetime.fromisoformat(r[2]) for r in rows[i-1:i+1])
        if newer.utcoffset() is None or older.utcoffset() is None or newer <= older:
            raise ValueError("ambiguous turn timing")
        if newer - older >= timedelta(minutes=30):
            rows = rows[:i]
            break
    rows.reverse()
    mixed = len({r[1] for r in rows}) > 1
    if (gap or not 2 <= len(rows) <= 8 or (mixed and not speaker_local)
            or any(not r[1] or r[3] is not None or r[4] != "agent.memory" for r in rows)
            or len({r[2] for r in rows}) != len(rows)):
        raise ValueError("incomplete or ambiguous conversation")
    return DialogueWindow(scope, tuple(r[0] for r in rows),
                          tuple(r[1] for r in rows) if mixed else ())


async def _discover_window(memory, *, speaker_local=False):
    """Exact session, latest bounded segment. Internal IDs still require native authorization."""
    import asyncio
    from agent_memory.sqlite import SQLiteMemoryRepository

    kernel, scope = memory.provider, memory.scope
    repository = getattr(kernel, "_repository", None)
    if type(repository) is not SQLiteMemoryRepository or not scope.session_id:
        raise ValueError("native SQLite session required")
    async with kernel.serving_access(scope):
        return await asyncio.to_thread(_session_inventory, repository, scope, speaker_local)


_ORDINAL = re.compile(
    rf"(?:actually,? )?(?:make )?the (former|latter)(?: one)?(?: is| should be)? ({_EN})(?: instead)?"
    rf"|(前者|后者)(?:改为|换成|还是选|定在)({_ZH}?)吧?", re.I | re.ASCII,
)


def ordinal_change(text, history):
    """Only a pair of distinct subjects sharing a field, or two fields of one subject."""
    from .v8_explicit_changes import _UNSAFE
    if len(text) > 160:
        return None
    match = _ORDINAL.fullmatch(text.strip().removesuffix(".").removesuffix("。"))
    if not match:
        return None
    ordinal, value = [v for v in match.groups() if v]
    if (len(history) != 2 or _UNSAFE.search(value) or value.lower() in
            {"not", "unknown", "cancelled", "maybe", "pending", "it", "that", "none"}
            or re.search("吗|呢|或者|的话|待定|也许|可能|试试", value)):
        raise ValueError("ambiguous paired correction")
    left, right = history
    if left.subject != right.subject and left.attribute != right.attribute:
        raise ValueError("incomparable dialogue referents")
    selected = left if ordinal.lower() in ("former", "前者") else right
    return selected, value, True, None


def personal_change(text, history, speaker):
    """Only explicit first-person repair in a mixed, authenticated conversation."""
    match = re.fullmatch(
        rf"(?:(?:actually,? )?I meant ({_EN})|(?:我说的是|我的改为)({_ZH}))[.。]?",
        text.strip(), re.I | re.ASCII,
    )
    if not match or len(history) != 1:
        raise ValueError("ambiguous speaker correction")
    field = next(iter(history))
    if field.subject != speaker:
        raise ValueError("unbound speaker")
    value = next(v for v in match.groups() if v)
    parsed = implicit("I meant " + value if match[1] else "不对，是" + value, history)
    if parsed is None:
        raise ValueError("unresolved speaker correction")
    return parsed
