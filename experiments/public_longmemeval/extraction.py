import math
from copy import deepcopy

from experiments.public_longmemeval.provider_contract import strict_json_loads

SOURCE_BOUND_VERSION = "quoted-claim-literal/3"

CLAIM_SCHEMA = {"type": "object", "properties": {"claims": {"type": "array", "maxItems": 8,
    "items": {"type": "object", "properties": {**{name: {"type": "string", "minLength": 1} for name in ("key", "value", "text")},
                                               "confidence": {"type": "number", "minimum": 0, "maximum": 1}},
              "required": ["key", "value", "text", "confidence"], "additionalProperties": False}}},
    "required": ["claims"], "additionalProperties": False}

QUOTED_CLAIM_SCHEMA = deepcopy(CLAIM_SCHEMA)
_quoted = QUOTED_CLAIM_SCHEMA["properties"]["claims"]["items"]
_quoted["properties"]["modality"] = {"enum": ["asserted", "planned", "hypothetical", "inferred"]}
_quoted["required"].append("modality")


def validate_claims_output(raw: str, *, source_bound=False) -> list[dict]:
    """Validate every field of CLAIM_SCHEMA, including in provider JSON mode.

    Never repair, drop, or coerce malformed candidates: failure must be visible
    before ingestion and cannot silently become an empty successful extraction.
    """
    try:
        if source_bound:
            from agent_memory.claim_binding import parse_object
            result = parse_object(raw)
        else:
            result = strict_json_loads(raw)
    except (ValueError, TypeError, UnicodeError):
        raise ValueError("Malformed extraction JSON") from None
    if not isinstance(result, dict) or set(result) != {"claims"}:
        raise ValueError("Extraction must contain exactly the claims field")
    claims = result["claims"]
    if not isinstance(claims, list) or len(claims) > 8:
        raise ValueError("Malformed bounded extraction output")
    schema = QUOTED_CLAIM_SCHEMA if source_bound else CLAIM_SCHEMA
    fields = set(schema["properties"]["claims"]["items"]["required"])
    for claim in claims:
        if not isinstance(claim, dict) or set(claim) != fields:
            raise ValueError("Extracted claim fields do not match the schema")
        if source_bound and claim["modality"] not in _quoted["properties"]["modality"]["enum"]:
            raise ValueError("Invalid claim modality")
        confidence = claim["confidence"]
        if (type(confidence) not in (int, float) or not 0 <= confidence <= 1 or not math.isfinite(confidence)
                or any(not isinstance(claim[key], str) or not claim[key].strip()
                       for key in ("key", "value", "text"))):
            raise ValueError("Every extracted claim must explicitly supply valid model confidence and text")
    return claims


class ClaimGenerator:
    def __init__(self, client, *, source_bound=False):
        self.client = client
        self.source_bound = source_bound
        self.proposed = 0
        self.meeting_confidence_threshold = 0
    async def generate_claims(self, event):
        prompt = (
            "Extract at most eight concise facts useful to answer future questions from this conversation "
            "segment. Include user or assistant facts, named entities, dates, preferences, plans, and explicit "
            "corrections. Skip general advice and filler. Use stable keys for facts that may be corrected later. "
            "Each fact needs key, value, one short factual text, and confidence from 0 to 1 reflecting "
            "how strongly the conversation supports it. Return an empty claims array if there are "
            "no useful facts. Do not invent anything.")
        if self.source_bound:
            prompt += (
                " Copy each text verbatim from one supporting utterance, retaining its qualifiers. "
                "Copy value verbatim from that same text. Do not translate, normalize or infer it. "
                "Mark its modality as asserted, planned, hypothetical, or inferred. A plan to change "
                "a value does not assert the change happened. Keep subjects and historical statements separate."
            )
        prompt += "\n\nConversation segment:\n" + event.content
        schema = QUOTED_CLAIM_SCHEMA if self.source_bound else CLAIM_SCHEMA
        claims = validate_claims_output(await self.client.chat(prompt, "extraction", format=schema, limit=1536),
                                        source_bound=self.source_bound)
        self.proposed += len(claims)
        self.meeting_confidence_threshold += sum(claim["confidence"] >= .8 for claim in claims)
        return claims


def chunks(text, max_bytes=9000):
    current, length = [], 0
    for char in text:
        size = len(char.encode())
        if current and length + size > max_bytes:
            yield "".join(current)
            current, length = [], 0
        current.append(char)
        length += size
    if current:
        yield "".join(current)
