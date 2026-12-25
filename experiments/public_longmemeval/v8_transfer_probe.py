"""Two-process fixture: pipe 'freeze' on dev/v8 into 'verify' on #71.

Use the same experiment files on both sides with separate PYTHONPATH src
trees. No pickle, user records, gold labels, or target-side training.
"""
import asyncio
from dataclasses import asdict
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from agent_memory import kernel
from agent_memory.retrieval import question_packing

from .tests.test_v8_native_skill import pin, trace, verify_transfer
from .v8_native_skill import CONTRACT
from .v8_policy_replay import Cohort
from .v8_skill_replay import Skill, distill


_KERNELS = {
    "freeze": ("61e4642c3dcabd171ec734f33fae7c694f85544bd1e2be65e1cd2e95671dca46",
               "bf2ee65cf3b909804c25c243058657763234c19445fcb55c6745fd8775a27ac1"),
    "verify": ("d40c5c7634810dc1b27066ee38bc207b36ce8649a0c2a61e1a1bcb2b28094168",
               "5701107a6d21252a81cd8fd22b7a9280fc7241845e27369d80f28b58a6cbf33e"),
}


async def run(mode, root):
    if not __debug__ or tuple(sha256(Path(m.__file__).read_bytes()).hexdigest()
                              for m in (kernel, question_packing)) != _KERNELS[mode]:
        raise ValueError("require pinned kernel and packing code with assertions enabled")
    pins = frozenset((pin("booking"), pin("archive")))
    if mode == "freeze":
        a = await trace(root, "booking", "itinerary", "platform", "platform = Alpha", train=True)
        b = await trace(root, "archive", "checkout", "shelf", "shelf = North", train=True)
        skill = distill((a.trial, b.trial), target_tool=CONTRACT, authorized=pins)
        print(json.dumps([skill.fingerprint, asdict(skill)], default=datetime.isoformat))
        return
    # A local test fixture only. Integrity here is not an authorization mechanism.
    fingerprint, data = json.loads(sys.stdin.buffer.read(16384))
    exposures = tuple(Cohort(**{**c, "at": datetime.fromisoformat(c["at"])}) for c in data["exposures"])
    rules = tuple(((state, tuple(actions)), action) for (state, actions), action in data["rules"])
    skill = Skill(data["trials_sha256"], tuple(data["revisions"]), exposures, tuple(data["prefixes"]),
                  tuple(data["training_ids"]), rules, data["target_tool"])
    if skill.fingerprint != fingerprint or frozenset(skill.revisions) != pins:
        raise ValueError("frozen policy mismatch")
    await verify_transfer(root, skill, pins)
    print("verified frozen policy", fingerprint)


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        asyncio.run(run(sys.argv[1], Path(tmp)))
