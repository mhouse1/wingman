"""ADR 206, offline: the follower replayed over recorded resupply runs (scripts/airspace-follow.py)."""

import collections
import importlib.util
import math
import sys
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location("airspace_follow", Path("scripts/airspace-follow.py"))
af = importlib.util.module_from_spec(_SPEC)
sys.modules["airspace_follow"] = af
_SPEC.loader.exec_module(af)


def test_the_rules_are_adr_205s_and_adr_206s_at_each_detour():
    r = af.rules([250.0, 500.0])
    assert list(r) == ["ADR 205", "ADR 206, detour 250 m", "ADR 206, detour 500 m",
                       "ADR 206 D5, detour 500 m", "ADR 206 D7, closest path, detour 500 m"]
    assert r["ADR 205"] == {"max_detour_m": math.inf, "rearm_handback_m": 0.0, "behind_deg": 360.0}
    # The detour rules hold D5 off, so the D5 row is the only difference between the last two.
    assert r["ADR 206, detour 500 m"] == {"max_detour_m": 500.0, "capture_between_fixes": False}
    assert r["ADR 206 D5, detour 500 m"] == {"capture_between_fixes": True}
    # D7 is the shipped rule; every other row takes the best path only (the schema default).
    assert r["ADR 206 D7, closest path, detour 500 m"] == {"capture_between_fixes": True,
                                                           "closest_path": True}
    assert not af.GoldenFollower(r["ADR 206 D5, detour 500 m"]).closest_path


def _rec(arm, rearmed, logged, per_rule):
    rules = {n: {"engaged": e, "detour": d, "path_leg": p, "behind": b,
                 "ends": collections.Counter(ends)} for n, (e, d, p, b, ends) in per_rule.items()}
    return {"arm": arm, "rearmed": rearmed, "outcome": "clean" if rearmed else "killed",
            "logged_engage": logged, "readings": 3, "rules": rules}


def test_the_summary_counts_each_rule_and_checks_the_replay_against_the_log():
    names = ["ADR 205", "ADR 206, detour 500 m"]
    recs = [
        _rec("control", True, True, {"ADR 205": (True, 1200.0, True, 1, {"handback": 1}),
                                     "ADR 206, detour 500 m": (False, None, False, 0, {})}),
        _rec("follow", False, True, {"ADR 205": (True, 300.0, False, 0, {"run_over": 1}),
                                     "ADR 206, detour 500 m": (True, 300.0, True, 0, {"handback": 1})}),
        _rec("control", False, False, {"ADR 205": (False, None, False, 0, {}),
                                       "ADR 206, detour 500 m": (False, None, False, 0, {})}),
    ]
    s = af.summarise(recs, names)
    assert (s["ADR 205"]["engaged"], s["ADR 205"]["behind"], s["ADR 205"]["control_rearmed"]) == (2, 1, 1)
    assert s["ADR 206, detour 500 m"]["engaged"] == 1 and s["ADR 206, detour 500 m"]["ends"] == {"handback": 1}
    assert s["check"] == {"logged": 2, "replayed": 2, "both": 2}
    text = af.report(s, names)
    assert "| ADR 205 | 2 of 3 | 300 / 1200 | 1 | 1 | 1 | 1 of 1 |" in text
    assert "2 runs engaged in the replay, 2 logged at the time, 2 in both" in text
