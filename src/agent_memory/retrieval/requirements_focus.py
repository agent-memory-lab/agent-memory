"""Optional query decomposition before retrieval. The model sees no memories."""
import json

from .evidence_research_contracts import CallAllowance, ReaderAssessment
from .joint_packing import JointFocus


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


async def decompose_query(question, reader, allowance):
    """Use a host-bound ModelRuntime reader and its explicit one-call budget.

    The reader adapter implements the question-only extraction instruction.
    Require a verbatim question anchor in each proposed group. Aliases are
    retrieval hints only. Rejections never confer permission for another call.
    """
    if type(question) is not str or not question.strip() or len(question) > 4096:
        raise ValueError("expected bounded question")
    if type(allowance) is not CallAllowance or allowance.max_model_calls != 1:
        raise ValueError("one reader call required")
    proposal = await reader(question, (), allowance)
    if type(proposal) is not ReaderAssessment or proposal.model_calls != 1:
        raise ValueError("invalid reader receipt")
    try:
        data = json.loads(proposal.answer, object_pairs_hook=_unique)
        if type(data) is not list or not 1 <= len(data) <= 12:
            raise ValueError
        groups = []
        for entry in data:
            if (type(entry) is not dict or set(entry) != {"quote", "aliases"}
                    or type(entry["quote"]) is not str or entry["quote"] not in question
                    or type(entry["aliases"]) is not list):
                raise ValueError
            groups.append((entry["quote"], *entry["aliases"]))
        return JointFocus(tuple(groups), compact=True)
    except (ValueError, RecursionError):
        return JointFocus.from_query(question)
