"""Resolve exact aliases from current, host-approved, scope-bound evidence."""
import re
from collections import defaultdict
from dataclasses import dataclass
from unicodedata import normalize

from ..domain import MemoryScope
from ..retrieval.entity import EntityReference


@dataclass(frozen=True, slots=True)
class AliasEvidence:
    scope: MemoryScope
    source_id: str
    entity: EntityReference
    alias: str

    def __post_init__(self):
        if (not isinstance(self.scope, MemoryScope) or not isinstance(self.entity, EntityReference)
                or type(self.source_id) is not str or not self.source_id.strip()
                or type(self.alias) is not str or not self.alias.strip() or len(self.alias) > 128):
            raise ValueError("invalid scoped alias")


def _key(text):
    return normalize("NFC", text.strip().casefold())


class LiveAliasResolver:
    """Use with EntityRetrieverPlugin. Never retain names across requests.

    The trusted lookup returns a complete tuple of current authorized mentions
    for this query, including all competing identities, updates and removals.
    An incomplete lookup must raise. No model output is promoted to fact.
    """

    def __init__(self, scope, lookup):
        if not isinstance(scope, MemoryScope) or not callable(lookup):
            raise TypeError("scope and authorized lookup required")
        self.scope, self.lookup = scope, lookup

    async def resolve(self, text, scope):
        if scope != self.scope or type(text) is not str or len(text) > 4096:
            raise ValueError("invalid scoped alias query")
        records = await self.lookup(text, scope)
        if type(records) is not tuple or len(records) > 512:
            raise ValueError("expected bounded complete alias evidence")
        names = defaultdict(set)
        for record in records:
            if type(record) is not AliasEvidence or record.scope != scope:
                raise ValueError("invalid alias scope")
            names[_key(record.alias)].add(record.entity)
        query = _key(text)
        found = []
        for name in sorted(names, key=lambda n: (-len(n), n)):
            left = r"(?<![\w])" if name[0].isascii() and name[0].isalnum() else ""
            right = r"(?![\w])" if name[-1].isascii() and name[-1].isalnum() else ""
            for match in re.finditer(left + re.escape(name) + right, query):
                start, end = match.span()
                if any(start < b and end > a for a, b, _ in found):
                    continue
                found.append((start, end, name))
                if len(found) > 64:
                    raise ValueError("too many mentions")
        result = {}
        for _, _, name in sorted(found):
            if len(names[name]) == 1:
                entity, = names[name]
                result[entity] = None
        if len(result) > 16:
            raise ValueError("too many resolved entities")
        return tuple(result)
