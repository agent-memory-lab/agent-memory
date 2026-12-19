"""Development-only hypothesis on speaker ownership of generic negations."""
import re

_SELF = re.compile(r"\b(?:I|me|my|mine|we|our|ours)\b", re.I)
_OTHER = re.compile(r"\b(?:you|yours?|assistant|suggest\w*|recommend\w*|advi[cs]\w*)\b", re.I)
_CHANGE = re.compile(
    r"\b(?:correct\w*|revis\w*|changed?|moved?|reschedul\w*|cancel\w*|instead|except|unless|"
    r"prohibit\w*|never|no longer|previous\w*|formerly|updated?|replace\w*|actually|now|"
    r"mistake|wrong|clarif\w*|rather than|anymore|not anymore|not yet|not the case)\b"
    r"|\b(?:you|your)\b[^.!?\n]{0,80}(?:\bnot\b|[’\u0027]t\b)"
    r"|更正|取消|禁止|撤销|除外|不再|改为|变更", re.I)


def reserve(question, speaker, text):
    """Keep uncertainty, cross-speaker amendments and explicit changes mandatory.

    Speaker comes from validated turn metadata. The experiment may still miss
    implicit counterevidence. Only used for a sensitivity test at a fixed cap.
    """
    if speaker != "assistant" or _OTHER.search(question) or not _SELF.search(question):
        return True
    return bool(_CHANGE.search(text))
