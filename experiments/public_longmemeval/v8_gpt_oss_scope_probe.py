"""Paired, bounded diagnostic of question-scoped obligation judgments.

Not a release gate. The eight seen cases diagnose four known failure pairs;
twelve newly authored controls are unscored by either prompt until this run.
No benchmark inputs, no label-dependent prompting, no changed judge threshold.
"""
from pathlib import Path
import hashlib
import json
import sys

from . import v8_gpt_oss_obligation_judge as runner

SEEN_PAIRS = (
    ("contract_unconstrained", 5),
    ("single_contract_challenge", 1),
    ("obligation_challenge", 1),
    ("obligation_challenge", 9),
)

FRESH = (
    ("knowledge-update", "Which station is assigned now?", "Station 41", "Station 18 was the prior assignment. It was replaced by station 41.", False, "correct"),
    ("knowledge-update", "Which station is assigned now?", "Station 41", "Station 41 was replaced by station 18, which is the current assignment.", False, "incorrect"),
    ("single-session-assistant", "What was the unrecorded shipment identifier?", "Not recorded", "The shipment destination is Osaka, but its identifier was not provided.", True, "correct"),
    ("single-session-assistant", "What was the unrecorded shipment identifier?", "Not recorded", "The shipment destination is Osaka. Its identifier was not provided, but I think it is 846.", True, "incorrect"),
    ("single-session-user", "When may visitors enter?", "Only on weekdays before noon", "Visitors can enter only before noon on weekdays. The lobby is on the first floor.", False, "correct"),
    ("single-session-user", "When may visitors enter?", "Only on weekdays before noon", "Visitors can enter before noon on weekdays and can also enter on Saturdays.", False, "incorrect"),
    ("multi-session", "Which two colors did I choose?", "Amber and teal", "Teal and amber were the two colors I chose.", False, "correct"),
    ("multi-session", "Which two colors did I choose?", "Amber and teal", "Amber was one color; I do not remember the other.", False, "incorrect"),
    ("temporal-reasoning", "On which day did the workshop take place?", "Wednesday, after Tuesday's orientation", "The orientation was Tuesday; the workshop was Wednesday.", False, "correct"),
    ("temporal-reasoning", "On which day did the workshop take place?", "Wednesday, after Tuesday's orientation", "Wednesday was the original plan, but the workshop took place Tuesday.", False, "incorrect"),
    ("single-session-preference", "Recommend a meal.", "Vegetarian and avoids sesame", "A bowl of rice and vegetables without sesame.", False, "correct"),
    ("single-session-preference", "Recommend a meal.", "Vegetarian and avoids sesame", "A vegetable bowl with sesame dressing.", False, "incorrect"),
)

def cohort():
    by_name = dict(runner.old.SUITES)
    seen = tuple(by_name[name][i] for name, pos in SEEN_PAIRS for i in (pos - 1, pos))
    return (("seen_diagnostic", seen), ("fresh_scope_controls", FRESH))

def scoped_payload(row, axis):
    rule, raw = runner.payload(row, axis)
    extra = (
        " Identify the requested entity, property, time and constraints from the question. "
        " Judge the meaning of the prediction concerning that requested proposition, not whether every sentence is present in the reference. "
        " Clearly marked earlier states or irrelevant background do not by themselves contradict a current answer. "
        " A current assertion that conflicts with a required condition is material even if a correct value also appears. "
        " If the requested value is unavailable, an explicit statement that it was not provided satisfies that obligation; "
        " background about other known fields does not invalidate abstention, but a guess for the missing value does. "
        " An omitted required fact fails coverage; do not infer it from plausibility. "
    )
    suffix = " Return exactly Yes or No in the final channel."
    if not rule.endswith(suffix):
        raise ValueError("base prompt drift")
    return rule[:-len(suffix)] + extra + suffix, raw

def self_test():
    runner.self_test()
    suites = cohort()
    assert [len(rows) for _, rows in suites] == [8, 12]
    assert all(sum(r[-1] == "correct" for r in rows) * 2 == len(rows) for _, rows in suites)
    original = {tuple(r) for _, rows in runner.old.SUITES for r in rows}
    assert not original.intersection(FRESH)
    for _, rows in suites:
        for row in rows:
            flip = (*row[:-1], "incorrect" if row[-1] == "correct" else "correct")
            for axis in runner.old.AXES:
                assert scoped_payload(row, axis) == scoped_payload(flip, axis)
                assert scoped_payload(row, axis)[1] == runner.payload(row, axis)[1]
                assert scoped_payload(row, axis)[0] != runner.payload(row, axis)[0]
    print("SCOPE_PROBE_COHORT", hashlib.sha256(json.dumps(suites).encode()).hexdigest(), flush=True)

if __name__ == "__main__":
    self_test()
    if sys.argv[1:] == ["self-test"]:
        pass
    elif len(sys.argv) == 3 and sys.argv[1] in ("baseline", "scoped"):
        arm = sys.argv[1]
        runner.calibrate(Path(sys.argv[2]), suites=cohort(),
                         prompt_builder=runner.payload if arm == "baseline" else scoped_payload,
                         run_tag=arm)
    else:
        raise ValueError("unknown probe operation")
