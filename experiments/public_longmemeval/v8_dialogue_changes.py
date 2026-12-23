"""An opt-in, contiguous single-speaker window for implicit corrections.

The host supplies the complete ordered event IDs for one conversation, never
links or answer labels. Missing, displaced and extra events block dispatch.
Surface cues expand native retrieval only. Never append them to the question.
"""
from dataclasses import dataclass, replace
from uuid import uuid4
import re

from agent_memory.domain import MemoryScope


@dataclass(frozen=True, slots=True)
class DialogueWindow:
    scope: MemoryScope
    event_ids: tuple[str, ...]

    def __post_init__(self):
        ids = self.event_ids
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
        cues = ' actually instead make that sorry meant rather "not" "no" 还是 不对 说错了 换成 定在 不是'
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
