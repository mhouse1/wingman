"""The pursuit's per-cycle goal as one pure function (Future 020 item 4, ADR 228).

`_roll_ladder` and `_pitch_ladder` below hold the conditions of the two ladders
in `Controller.pursue_and_engage` as they stood before ADR 228, copied verbatim
and in their order (each `elif` became an `if` after a `return`).
The function must choose what they chose on every combination of inputs.
"""

import importlib.util
import itertools
import logging
from pathlib import Path

import pytest

from wingman.pursuit_goal import AXES, GOALS, GoalInputs, PursuitGoalRecord, goal

REPO = Path(__file__).resolve().parent.parent


def _roll_ladder(i: GoalInputs) -> str:
    climbing_out, follow_cmd_set, resupply_control, priority_control = i[:4]
    target, yielding, _steering_held, sustained = i[4:]
    if climbing_out:
        return "climb_out"
    if follow_cmd_set:
        return "follow"
    if resupply_control and not yielding:
        return "resupply"
    if priority_control and not yielding:
        return "priority"
    if target:                      # control_visible and err is not None
        return "target"
    if (sustained and not yielding
          and not resupply_control and not priority_control):
        return "search"
    return "none"


def _pitch_ladder(i: GoalInputs) -> str:
    climbing_out, golden_pitch_set, resupply_control, priority_control = i[:4]
    target, yielding, steering_held, sustained = i[4:]
    if climbing_out:
        return "climb_out"
    if golden_pitch_set:
        return "follow"
    if resupply_control and not yielding:
        return "resupply"
    if priority_control and not yielding:
        return "priority"
    if target and not steering_held:   # control_visible and err_y is not None
        return "target"
    if sustained and not yielding:
        return "search"
    return "none"


_ALL = [GoalInputs(*bits) for bits in itertools.product((False, True), repeat=8)]


@pytest.mark.parametrize("axis,ladder", [("roll", _roll_ladder), ("pitch", _pitch_ladder)])
def test_the_function_chooses_what_the_ladders_chose(axis, ladder):
    mismatches = [(i, goal(axis, i), ladder(i)) for i in _ALL if goal(axis, i) != ladder(i)]
    assert mismatches == []


def test_every_goal_is_reachable_on_both_axes():
    for axis in AXES:
        assert {goal(axis, i) for i in _ALL} == set(GOALS)


def test_a_descent_holds_the_pitch_off_the_target_but_not_the_roll():
    i = GoalInputs(False, False, False, False, True, False, True, True)
    assert goal("roll", i) == "target"
    assert goal("pitch", i) == "search"


def test_the_roll_takes_the_target_rung_while_yielding():
    """For its bookkeeping (last seen, the search's side); it presses nothing then."""
    i = GoalInputs(False, False, True, False, True, True, False, True)
    assert goal("roll", i) == "target"


def test_an_unknown_axis_is_refused():
    with pytest.raises(ValueError):
        goal("yaw", _ALL[0])


def test_codes_round_trip():
    for i in _ALL:
        assert GoalInputs.from_code(i.code()) == i
    with pytest.raises(ValueError):
        GoalInputs.from_code("0101")


def test_the_record_logs_only_changes(caplog):
    rec = PursuitGoalRecord()
    a = GoalInputs(False, False, False, False, True, False, False, True)
    b = a._replace(target=False)
    with caplog.at_level(logging.DEBUG, logger="wingman.pursuit_goal"):
        assert rec.note(a, "target", a, "target")
        assert not rec.note(a, "target", a, "target")
        assert rec.note(b, "search", b, "search")
    lines = [r.getMessage() for r in caplog.records]
    assert lines == ["PURSUITGOAL: roll=target 00001001 pitch=target 00001001",
                     "PURSUITGOAL: roll=search 00000001 pitch=search 00000001"]


def test_the_controller_steers_both_axes_by_the_function():
    """Both ladders branch on the function's answer, not on their own conditions."""
    src = (REPO / "wingman" / "controller.py").read_text(encoding="utf-8")
    assert src.count('_pursuit_goal("roll", roll_in)') == 1
    assert src.count('_pursuit_goal("pitch", pitch_in)') == 1
    for g in ("climb_out", "follow", "resupply", "priority", "target", "search"):
        assert f'roll_goal == "{g}"' in src
        assert f'pitch_goal == "{g}"' in src
    assert "goal_record.note(roll_in, roll_goal, pitch_in, pitch_goal)" in src


def _replay_module():
    spec = importlib.util.spec_from_file_location(
        "pursuit_goal_replay", REPO / "scripts" / "pursuit-goal-replay.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_replay_agrees_with_a_recorded_log(tmp_path, capsys):
    log = tmp_path / "wingman.log"
    log.write_text(
        "2026-12-10 20:00:00,000 [DEBUG] PURSUITGOAL: roll=target 00001001 pitch=target 00001001\n"
        "2026-12-10 20:00:00,200 [INFO] something else\n"
        "2026-12-10 20:00:01,000 [DEBUG] PURSUITGOAL: roll=target 00001011 pitch=search 00001011\n",
        encoding="utf-8")
    assert _replay_module().main([str(log)]) == 0
    out = capsys.readouterr().out
    assert "2 decisions, 0 differ" in out


def test_the_replay_reports_a_decision_the_function_would_not_make(tmp_path, capsys):
    log = tmp_path / "wingman.log"
    log.write_text(
        "2026-12-10 20:00:00,000 [DEBUG] PURSUITGOAL: roll=search 00001001 pitch=target 00001001\n",
        encoding="utf-8")
    assert _replay_module().main([str(log)]) == 1
    assert "roll recorded search, now target" in capsys.readouterr().out
