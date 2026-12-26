"""ADR 250: in a `short` round, a flare roll begun in a chase lets go at the operator's length.

What is pinned here:
- RollWait, the roll's wait moved out of Controller._run_flare_roll, ends as it did:
  flare_roll_after_s past the last flare and the last sight of the warning, and at the
  fault cap only with the warning gone too;
- the chase cap comes once, and the wait goes on after it;
- only a `short` round's roll begun with a target in view is capped; a `full` round,
  a roll with no target in view and a trial that is off hold as before;
- with a real Controller and roll thread: the key goes up at the cap, the later
  alerts of the same warning press nothing, and a warning after the wait rolls again;
- the round start draws, logs and tags the arm; the shutdown line counts the rolls;
- the defaults, and the shipped config at share 0.5.
"""

import logging
import queue
import random
import threading
import time
from pathlib import Path

import pytest
import yaml

import wingman.controller as controller_module
from wingman.analyzer import GameState
from wingman.controller import Controller
from wingman.controller_config import ControllerConfig
from wingman.flare_roll import FULL_ARM, SHORT_ARM, ChaseRollTrial, FlareRollTiming, RollWait

from tests.test_pursuit_recovery import _CLIMB, _Analyzer, _Capture, _wait

CONFIG = Path(__file__).resolve().parent.parent / "wingman" / "config.yaml"
_AFTER_S = 0.3
_CAP_S = 0.2


def _bursts(*events):
    q = queue.SimpleQueue()
    for event in events:
        q.put(event)
    return q


def _done():
    event = threading.Event()
    event.set()
    return event


# --- RollWait: the wait, as Controller._run_flare_roll kept it -------------------------

def test_the_wait_ends_after_s_past_the_last_flare():
    burst = threading.Event()
    wait, q = RollWait(100.0, 2.0, 15.0), _bursts(burst)
    assert wait.over(100.0, q, 0.0) is None
    burst.set()
    assert wait.over(101.0, q, 0.0) is None          # out at 101: the wait ends at 103
    assert wait.over(102.9, q, 0.0) is None
    assert wait.over(103.0, q, 0.0) == "flares done"


def test_the_warning_holds_the_wait_until_it_has_been_gone_after_s():
    wait, q = RollWait(100.0, 2.0, 15.0), _bursts(_done())
    assert wait.over(100.0, q, 101.5) is None        # seen at 101.5: the wait ends at 103.5
    assert wait.over(103.4, q, 101.5) is None
    assert wait.over(103.5, q, 101.5) == "flares done"


def test_a_burst_that_never_reports_ends_at_the_fault_cap_once_the_warning_is_gone():
    wait, q = RollWait(100.0, 2.0, 15.0), _bursts(threading.Event())
    assert wait.over(114.9, q, 0.0) is None
    assert wait.over(115.0, q, 113.5) is None        # the warning seen 1.5 s ago
    assert wait.over(115.5, q, 113.5) == "cap"


def test_the_chase_cap_comes_once():
    wait = RollWait(100.0, 2.0, 15.0, cap_at=101.5, chase_arm=SHORT_ARM)
    assert not wait.key_up_due(101.4) and not wait.key_up
    assert wait.key_up_due(101.5) and wait.key_up
    assert not wait.key_up_due(102.0)


def test_no_cap_no_key_up():
    wait = RollWait(100.0, 2.0, 15.0)
    assert not wait.key_up_due(1e9) and not wait.key_up


def test_after_the_cap_the_wait_goes_on_and_bursts_still_extend_it():
    wait, q = RollWait(100.0, 2.0, 15.0, cap_at=101.5, chase_arm=SHORT_ARM), _bursts(_done())
    assert wait.over(100.0, q, 100.0) is None
    assert wait.key_up_due(101.5)
    assert wait.over(103.0, q, 102.5) is None        # the warning still showed at 102.5
    later = threading.Event()
    q.put(later)                                     # a later alert's burst
    assert wait.over(104.6, q, 102.5) is None
    later.set()
    assert wait.over(105.0, q, 102.5) is None        # out at 105: the wait ends at 107
    assert wait.over(107.0, q, 102.5) == "flares done"


# --- FlareRollTiming: which roll is capped --------------------------------------------

def _timing(arm=SHORT_ARM, has_target=True, seen_ago=0.5, share=0.5, now=1000.0):
    timing = FlareRollTiming(2.0, 15.0, share, 1.5, 2.0, chase=lambda: (has_target, now - seen_ago))
    timing.trial.arm = arm
    return timing


def test_a_short_round_caps_a_roll_begun_in_a_chase(caplog):
    timing = _timing(SHORT_ARM)
    with caplog.at_level(logging.INFO, logger="wingman.flare_roll"):
        wait = timing.begin(1000.0)
    assert wait.cap_at == pytest.approx(1001.5) and wait.chase_arm == SHORT_ARM
    assert timing.wait is wait and (wait.after_s, wait.max_s) == (2.0, 15.0)
    assert ("CHASEROLL: a roll in a chase, short arm — the key goes up at 1.5s (ADR 250)"
            in caplog.text)


def test_a_full_round_holds_a_roll_in_a_chase_as_before(caplog):
    with caplog.at_level(logging.INFO, logger="wingman.flare_roll"):
        wait = _timing(FULL_ARM).begin(1000.0)
    assert wait.cap_at is None and wait.chase_arm == FULL_ARM
    assert "CHASEROLL: a roll in a chase, full arm — held as before (ADR 250)" in caplog.text


@pytest.mark.parametrize("has_target, seen_ago", [(False, 0.5), (True, 2.0), (True, 6.0)])
def test_a_roll_with_no_target_in_view_is_not_capped(caplog, has_target, seen_ago):
    with caplog.at_level(logging.INFO, logger="wingman.flare_roll"):
        wait = _timing(SHORT_ARM, has_target=has_target, seen_ago=seen_ago).begin(1000.0)
    assert wait.cap_at is None and wait.chase_arm is None
    assert "CHASEROLL" not in caplog.text


def test_a_trial_that_is_off_never_caps_and_never_reads_the_chase():
    asked = []
    timing = FlareRollTiming(2.0, 15.0, 0.0, 1.5, 2.0,
                             chase=lambda: asked.append(1) or (True, 1000.0))
    assert timing.trial.new_round() is None
    wait = timing.begin(1000.0)
    assert wait.cap_at is None and asked == [] and not timing.key_up


def test_a_failing_chase_reading_counts_as_no_chase():
    def broken():
        raise RuntimeError("no pursuit")
    timing = FlareRollTiming(2.0, 15.0, 0.5, 1.5, 2.0, chase=broken)
    timing.trial.arm = SHORT_ARM
    assert timing.begin(1000.0).cap_at is None


def test_key_up_follows_the_newest_roll():
    timing = _timing(SHORT_ARM)
    assert not timing.key_up
    wait = timing.begin(1000.0)
    assert wait.key_up_due(1001.5) and timing.key_up
    timing.begin(1010.0)
    assert not timing.key_up


# --- the round start, the end of a roll, the shutdown line ----------------------------

def test_the_arms_are_short_and_full():
    trial = ChaseRollTrial(0.5)
    assert (trial.first, trial.second) == (SHORT_ARM, FULL_ARM) == ("short", "full")


def test_the_round_start_draws_logs_and_tags_the_arm(caplog):
    timing = FlareRollTiming(2.0, 15.0, 0.5, 1.5, 2.0, chase=lambda: (False, 0.0),
                             rng=random.Random(1))
    notes = []
    with caplog.at_level(logging.INFO, logger="wingman.flare_roll"):
        timing.new_round(lambda event, ts: notes.append(event))
    assert notes == ["roll_arm_" + timing.trial.arm]
    assert (f"CHASEROLL TRIAL: round 1 — {timing.trial.arm} arm (ADR 250, share 0.50)"
            in caplog.text)


def test_a_failing_note_costs_the_draw_nothing():
    def broken(event, ts):
        raise RuntimeError("no stats")
    timing = FlareRollTiming(2.0, 15.0, 0.5, 1.5, 2.0, chase=lambda: (False, 0.0))
    timing.new_round(broken)
    assert timing.trial.arm in (SHORT_ARM, FULL_ARM) and timing.trial.rounds == 1


def test_the_end_logs_a_capped_wait_and_the_summary_counts_rolls_in_a_chase(caplog):
    timing = _timing(SHORT_ARM)
    timing.trial.rounds = 2
    capped = timing.begin(1000.0)
    assert capped.key_up_due(1001.5)
    with caplog.at_level(logging.INFO, logger="wingman.flare_roll"):
        timing.end(capped, "flares done", 1006.0)
    assert ("CHASEROLL: the warning's wait over (flares done, 6.0s), the key up since the "
            "chase cap" in caplog.text)
    timing.trial.arm = FULL_ARM
    timing._chase = lambda: (True, 1009.5)           # the target in view 0.5 s before
    timing.end(timing.begin(1010.0), "flares done", 1014.9)
    timing._chase = lambda: (False, 1019.5)          # a roll with no target in view
    timing.end(timing.begin(1020.0), "flares done", 1029.0)
    assert timing.summary_lines() == [
        "CHASEROLL: 2 rounds drawn; rolls begun in a chase: short arm 1 (key down median "
        "1.5s), full arm 1 (key down median 4.9s); cap 1.5s, chase window 2.0s"]


def test_no_rounds_no_summary():
    assert FlareRollTiming(2.0, 15.0, 0.5, 1.5, 2.0, chase=lambda: (False, 0.0)).summary_lines() == []


def test_the_defaults_and_the_shipped_config():
    timing = FlareRollTiming.from_config({}, chase=lambda: (False, 0.0))
    assert (timing.after_s, timing.max_s, timing.trial.share, timing.cap_s, timing.view_s) == (
        2.0, 15.0, 0.0, 1.5, 2.0)
    assert not timing.trial.enabled
    shipped = yaml.safe_load(CONFIG.read_text())["behavior_tree"]["missile_evade"]
    assert shipped["chase_roll"] == {"share": 0.5, "max_s": 1.5, "view_s": 2.0}
    timing = FlareRollTiming.from_config(shipped, chase=lambda: (False, 0.0))
    assert timing.trial.enabled and timing.trial.share == 0.5
    assert (timing.after_s, timing.max_s) == (shipped["flare_roll_after_s"],
                                              shipped["flare_roll_max_s"])


# --- a real Controller and roll thread ------------------------------------------------

def _ctrl(monkeypatch, arm):
    """A controller in battle whose analyzer reports when it last saw the warning,
    with this round's arm set."""
    monkeypatch.setattr(controller_module, "keyboard_module", None)
    ctrl = Controller(
        (0, 0, 1920, 1200),
        analyzer=_Analyzer(state=GameState.GAME_BATTLE),
        exit_event=threading.Event(),
        capture=_Capture(),
        config=ControllerConfig(
            simulate_os_input=True,
            disable_hotkeys=True,
            climb=_CLIMB,
            missile_evade={"flare_roll_after_s": _AFTER_S, "flare_roll_max_s": 5.0,
                           "chase_roll": {"share": 0.5, "max_s": _CAP_S, "view_s": 2.0}},
        ),
    )
    ctrl._roll_timing.trial.arm = arm
    ctrl._analyzer.seen_ts = 0.0
    ctrl._analyzer.incoming_last_seen_ts = lambda: ctrl._analyzer.seen_ts
    return ctrl


def _chasing(ctrl, kind="target", seen_ago=0.0):
    ctrl._pursuing.set()
    ctrl._pursuit_objective_kind = kind
    ctrl._pursuit_objective_ts = time.time() - seen_ago


def _warning_for(ctrl, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        ctrl._analyzer.seen_ts = time.time()
        time.sleep(0.05)


def _roll_intents(ctrl):
    return [(i["action_type"], i["timestamp"]) for i in ctrl.get_action_intents()
            if i.get("action") == "flare_roll"]


def _end(ctrl):
    ctrl._flare_roll.stop()
    assert _wait(lambda: not ctrl._flare_roll.is_running(), timeout=2.0)
    ctrl._pursuing.clear()


def test_a_short_round_lets_go_at_the_cap_and_rolls_once_per_warning(monkeypatch, caplog):
    ctrl = _ctrl(monkeypatch, SHORT_ARM)
    _chasing(ctrl)
    try:
        with caplog.at_level(logging.INFO):
            ctrl._analyzer.seen_ts = started = time.time()
            assert ctrl.flare_roll(_done()) is True
            _warning_for(ctrl, 0.5)                    # the warning outlasts the cap
            assert not ctrl.is_flare_rolling(), "the key is still down past the cap"
            assert ctrl._flare_roll.is_running(), "the wait ended with the warning up"
            assert ctrl.flare_roll(_done()) is False   # a later alert of the same warning
            _warning_for(ctrl, 0.3)
            assert _wait(lambda: not ctrl._flare_roll.is_running(), timeout=2.0)
        intents = _roll_intents(ctrl)
        assert [a for a, _ in intents] == ["key_press", "key_release"]
        assert _CAP_S - 0.02 <= intents[1][1] - started <= _CAP_S + 0.25
        assert "flare roll released (chase cap, " in caplog.text
        assert "CHASEROLL: the warning's wait over (flares done" in caplog.text
    finally:
        _end(ctrl)


def test_a_warning_after_the_wait_rolls_again_and_is_capped_again(monkeypatch):
    ctrl = _ctrl(monkeypatch, SHORT_ARM)
    try:
        for _ in range(2):
            _chasing(ctrl)
            ctrl._analyzer.seen_ts = time.time()
            assert ctrl.flare_roll(_done()) is True
            assert _wait(lambda: not ctrl._flare_roll.is_running(), timeout=2.0)
        assert [a for a, _ in _roll_intents(ctrl)] == ["key_press", "key_release"] * 2
        assert ctrl._roll_timing._held[SHORT_ARM] == [pytest.approx(_CAP_S, abs=0.01)] * 2
    finally:
        _end(ctrl)


@pytest.mark.parametrize("arm, kind, seen_ago", [
    (FULL_ARM, "target", 0.0),                  # a `full` round in a chase
    (SHORT_ARM, None, 0.0),                     # no pursuit
    (SHORT_ARM, "resupply marker", 0.0),        # the pursuit flies at a marker, not a target
    (SHORT_ARM, "target", 3.0),                 # the target gone longer than view_s
    (None, "target", 0.0),                      # the trial off
])
def test_every_other_roll_holds_while_the_warning_shows(monkeypatch, caplog, arm, kind, seen_ago):
    ctrl = _ctrl(monkeypatch, arm)
    if kind is not None:
        _chasing(ctrl, kind, seen_ago)
    try:
        with caplog.at_level(logging.INFO):
            ctrl._analyzer.seen_ts = time.time()
            assert ctrl.flare_roll(_done()) is True
            for _ in range(6):                          # 0.6 s, three times the cap
                ctrl._analyzer.seen_ts = time.time()
                time.sleep(0.1)
                assert ctrl.is_flare_rolling(), "released while the warning still showed"
            assert _wait(lambda: not ctrl._flare_roll.is_running(), timeout=2.0)
        assert [a for a, _ in _roll_intents(ctrl)] == ["key_press", "key_release"]
        assert "chase cap" not in caplog.text
    finally:
        _end(ctrl)


def test_the_controller_draws_and_tags_the_round(monkeypatch):
    ctrl = _ctrl(monkeypatch, None)
    notes = []
    ctrl.set_round_note(lambda event, ts: notes.append(event))
    ctrl.flare_roll_new_round()
    assert notes == ["roll_arm_" + ctrl._roll_timing.trial.arm]
