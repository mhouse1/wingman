"""ADR 245: `1`, the game's "Moving to" emote, when the chase takes a target.

The decision on the real MovingToEmote; the press on a real Controller with a
recording keyboard, through the real Actuator and its takeover veto.
"""

import threading
import time
from pathlib import Path

import cv2
import numpy as np

import pytest
import yaml

from wingman import controller as controller_module
from wingman.controller import INJECTABLE_KEYS, Controller
from wingman.controller_config import ControllerConfig
from wingman.keybindings import MOVING_TO_EMOTE_KEY
from wingman.moving_to_emote import MovingToEmote, hold_and_check


def _emote(**kw):
    args = dict(enabled=True, gap_s=10.0, cooldown_s=30.0)
    args.update(kw)
    return MovingToEmote(**args)


# -- the decision ---------------------------------------------------------------

def test_the_first_target_emotes_once_and_a_held_target_does_not_repeat():
    e = _emote()
    assert e.note(True, 100.0) is True
    assert [e.note(True, 100.0 + 0.2 * i) for i in range(1, 50)] == [False] * 49
    assert e.count == 1


def test_no_target_never_emotes():
    e = _emote()
    assert not any(e.note(False, t) for t in range(0, 100))
    assert e.count == 0


def test_a_lock_that_flickers_is_the_same_engagement():
    e = _emote()
    assert e.note(True, 100.0)
    # lost for 9 s, under gap_s, many times over: never a new engagement
    t = 100.0
    for _ in range(10):
        t += 9.0
        assert not e.note(True, t)
    assert e.count == 1


def test_a_new_target_after_the_gap_emotes_again_once_the_cooldown_is_out():
    e = _emote(gap_s=10.0, cooldown_s=30.0)
    assert e.note(True, 100.0)
    assert not e.note(True, 115.0)      # a new engagement inside the cooldown
    assert not e.note(True, 120.0)      # the same engagement: a 5 s gap
    assert e.note(True, 160.0)          # a 40 s gap, 60 s since the last emote
    assert e.count == 2


def test_a_fresh_lock_after_the_tracker_forgot_is_a_new_target():
    """Operator, 2026-12-20: the next target in a pursuit got no emote. The
    tracker forgetting its target (ACQUIRING) and locking again is a new one,
    however short the gap."""
    e = _emote(gap_s=10.0, cooldown_s=10.0)
    assert e.note(True, 100.0)
    assert not e.note(False, 112.0, forgot=True)    # the tracker forgot it
    assert e.note(True, 114.0)                      # locked 2 s later: new
    assert e.count == 2


def test_a_lock_kept_through_the_grace_is_the_same_target():
    e = _emote(gap_s=10.0, cooldown_s=10.0)
    assert e.note(True, 100.0)
    assert not e.note(False, 101.0)                 # missed, still remembered
    assert not e.note(True, 102.5)                  # a 2.5 s gap: the same target


def test_a_forgotten_target_waits_for_the_chase_to_steer_at_the_next():
    """A resupply run can have the steering when the fresh lock comes; the emote
    goes when the chase turns to the target."""
    e = _emote(gap_s=10.0, cooldown_s=10.0)
    assert e.note(True, 100.0)
    e.note(False, 111.0, forgot=True)
    e.note(False, 112.0)                            # locked, resupply steering
    assert e.note(True, 115.0)


def test_a_new_target_inside_the_cooldown_waits_it_out():
    e = _emote(gap_s=10.0, cooldown_s=10.0)
    assert e.note(True, 100.0)
    e.note(False, 103.0, forgot=True)
    assert not e.note(True, 105.0)                  # 5 s after the last emote: pending
    assert e.note(True, 110.0)                      # the cooldown is out
    assert not e.note(True, 111.0)                  # the same target


def test_the_range_reader_seeing_another_aircraft_is_a_new_target():
    """Operator, 2026-12-20 23:30:46: "it switched to new target but didnt
    emote". The target went at 23:30:40 and the tracker kept the nameplate
    nearest it, so the lock never dropped; the range jumped 5.7 -> 9.8 km
    (D15). A new switch count is a new target, as a fresh lock is."""
    e = _emote(gap_s=10.0, cooldown_s=10.0)
    assert e.note(True, 100.0, switches=3)          # the count so far is no switch
    assert not e.note(True, 105.0, switches=3)
    assert not e.note(True, 108.0, switches=4)      # switched: pending, cooldown
    assert not e.switched
    assert e.note(True, 110.0, switches=4)          # the cooldown is out
    assert e.switched
    assert not e.note(True, 112.0, switches=4)      # the same aircraft again


def test_a_switch_while_another_goal_steers_waits_for_the_target():
    e = _emote(gap_s=10.0, cooldown_s=10.0)
    assert e.note(True, 100.0, switches=0)
    e.note(None, 104.0, switches=1)                 # nothing steered at
    assert e.note(True, 111.0, switches=1)


def test_no_range_reader_leaves_the_rules_as_they_were():
    e = _emote(gap_s=10.0, cooldown_s=10.0)
    assert e.note(True, 100.0, switches=None)
    assert not any(e.note(True, 100.0 + 0.5 * i, switches=None) for i in range(1, 30))


# -- other objectives, the dwell and the refresh ------------------------------------

def test_taking_the_resupply_marker_is_a_new_objective():
    """Operator, 2026-12-20 17:18: no emote while the chase flew at the resupply
    marker."""
    e = _emote(cooldown_s=2.0)
    assert e.note("target", 100.0)
    assert e.note("resupply", 103.0)                # a new goal, 3 s on
    assert not e.note("resupply", 104.0)            # the same run
    e.note(None, 104.5)                             # no goal a moment
    assert not e.note("resupply", 105.0)            # still the same run
    assert e.count == 2


def test_a_marked_objective_after_a_target_is_new_and_waits_the_cooldown():
    e = _emote(cooldown_s=10.0)
    assert e.note("target", 100.0)
    assert not e.note("priority", 103.0)            # pending
    assert e.note("priority", 110.0)


def test_the_trackers_forgetting_does_not_renew_a_resupply_run():
    e = _emote()
    assert e.note("resupply", 100.0)
    assert not e.note("resupply", 101.0, forgot=True)


def test_a_goal_that_flips_waits_until_one_holds():
    """17:19:14-17:19:23: the goal flipped between resupply and target 8 times
    in 9 s. Only a goal held dwell_s gets its emote."""
    e = _emote(dwell_s=1.0, cooldown_s=0.0)
    assert e.note("target", 100.0) is False         # new, not yet held
    t = 100.0
    for goal in ("resupply", "target") * 4:         # a flip every 0.5 s
        t += 0.5
        assert not e.note(goal, t)
    for _ in range(3):
        t += 0.4
        e.note("target", t)
    assert e.count == 1 and e._last_kind == "target"


def test_a_short_spell_on_a_target_does_not_mark_the_resupply_again():
    """18:22:03-18:22:14: resupply marked, then target 0.7 s, resupply, target
    1 s, resupply; the resupply was marked again 11 s after the first. A goal is
    new against the one last marked, so the refresh is what marks it again."""
    e = _emote(dwell_s=1.0, cooldown_s=10.0, refresh_s=20.0)
    assert not e.note("resupply", 100.0)
    assert e.note("resupply", 101.2)                 # held 1 s: marked
    t, marks = 101.2, []
    for goal, held in (("resupply", 7.0), ("target", 0.7), ("resupply", 1.0),
                       ("target", 1.0), ("resupply", 21.0)):
        end = t + held
        while t < end - 1e-9:
            t = round(t + 0.2, 1)
            if e.note(goal, t):
                marks.append((goal, t))
    assert marks == [("resupply", 122.2)]            # only the 20 s refresh, held 1 s


def test_a_target_held_past_the_dwell_is_still_marked_after_a_resupply():
    e = _emote(dwell_s=1.0, cooldown_s=10.0)
    assert not e.note("resupply", 100.0)
    assert e.note("resupply", 101.0)
    t = 101.0
    for _ in range(60):                              # 12 s on the target
        t = round(t + 0.2, 1)
        if e.note("target", t):
            break
    assert e.count == 2 and t == 111.0               # held 1 s, then the 10 s cooldown


def test_a_held_objective_is_marked_again_every_refresh():
    """17:19:08: one emote at 17:18:43, then 31 s on the same target with none."""
    e = _emote(refresh_s=20.0, cooldown_s=10.0)
    assert e.note("target", 100.0)
    marks = [t for t in range(101, 150) if e.note("target", float(t))]
    assert marks == [120, 140]


def test_no_refresh_when_it_is_off():
    e = _emote(refresh_s=0.0)
    assert e.note("target", 100.0)
    assert not any(e.note("target", float(t)) for t in range(101, 200))


# -- the aim gate ------------------------------------------------------------------

def test_a_new_target_waits_for_the_crosshair():
    """2026-12-20: the 4 presses whose bubble missed wingman's target all came
    with the target at the bottom edge, over 490 px below the crosshair."""
    e = _emote(aim_err=0.2)
    assert not e.note(True, 100.0, aim=0.9)         # at the bottom edge
    assert not e.note(True, 100.3, aim=0.45)
    assert e.note(True, 100.6, aim=0.15)            # on the crosshair: now
    assert e.last_aim == 0.15
    assert not e.note(True, 100.9, aim=0.1)         # once per target


def test_no_aim_reading_is_no_emote_while_the_gate_is_on():
    e = _emote(aim_err=0.2)
    assert not e.note(True, 100.0, aim=None)
    assert e.note(True, 100.2, aim=0.1)


def test_the_gate_off_presses_wherever_the_target_is():
    assert _emote(aim_err=0.0).note(True, 100.0, aim=0.9)


def test_a_pending_emote_carries_to_the_next_target():
    """Lost before it reached the crosshair: the next target is new anyway."""
    e = _emote(aim_err=0.2)
    assert not e.note(True, 100.0, aim=0.8)
    e.note(False, 101.0, forgot=True)
    assert e.note(True, 103.0, aim=0.1)
    assert e.count == 1


def test_disabled_never_emotes():
    e = _emote(enabled=False)
    assert not e.note(True, 100.0) and not e.note(True, 500.0)


def test_negative_times_are_refused():
    with pytest.raises(ValueError):
        MovingToEmote(True, -1.0, 30.0)


# -- the config -----------------------------------------------------------------

def test_shipped_config_turns_it_on():
    cfg = yaml.safe_load(Path("wingman/config.yaml").read_text())
    block = cfg["pursuit_mode"]["moving_to_emote"]
    assert block["enabled"] is True and block["gap_s"] > 0 and block["cooldown_s"] > 0


def test_a_switch_6_s_after_an_emote_is_marked_with_the_shipped_config():
    """D16: with the 10 s cooldown a switch inside it waited, a median 4 s,
    and 43 of 131 switches of 2026-12-21 00:42-03:03 got no emote at all
    (replayed: 28 at 5 s). A switch 6 s after an emote is marked at once."""
    cfg = yaml.safe_load(Path("wingman/config.yaml").read_text())
    e = MovingToEmote.from_pursuit_mode(cfg["pursuit_mode"])
    assert e.cooldown_s <= 5.0
    t = 100.0
    while not e.note(True, t, aim=0.05, switches=0):
        t += 0.2
    first = t
    while t < first + 6.0:
        assert not e.note(True, t, aim=0.05, switches=0)
        t += 0.2
    marked = None
    while marked is None and t < first + 8.0:
        if e.note(True, t, aim=0.05, switches=1):
            marked = t
        t += 0.2
    assert marked is not None and marked - first <= 7.3 and e.switched


def test_the_key_is_the_top_row_one_and_injectable():
    """The top-row 1 showed the emote in the game; an injected numpad 1, the key
    the saved bindings name, did not (operator, 2026-12-20). SAF-007: every
    injected key is released when the process dies."""
    assert MOVING_TO_EMOTE_KEY == "1"
    assert MOVING_TO_EMOTE_KEY in INJECTABLE_KEYS


# -- the press ------------------------------------------------------------------

class _RecordingKeyboard:
    """Key events in order, from whichever thread sends them."""

    def __init__(self):
        self.events = []
        self._lock = threading.Lock()

    def _note(self, what, key):
        with self._lock:
            self.events.append((what, key, time.monotonic()))

    def press_and_release(self, key):
        self._note("tap", key)

    def press(self, key):
        self._note("press", key)

    def release(self, key):
        self._note("release", key)

    def kinds(self):
        with self._lock:
            return [(what, key) for what, key, _ in self.events]


def _wait(pred, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(controller_module.time, "time", lambda: now[0])
    return now


class _Tracker:
    """The two members the hook reads, with the real TrackMode and the real
    observation keys."""

    def __init__(self, mode=None, err=(0.05, 0.05)):
        from wingman.tracker import TrackMode
        self.mode = mode or TrackMode.TRACKING
        self.err = err

    def last_observation(self):
        return {"mode": self.mode.name, "error_norm": self.err[0],
                "error_norm_y": self.err[1]}


def _ctrl(monkeypatch, kb):
    monkeypatch.setattr(controller_module, "keyboard_module", kb)
    ctrl = Controller((0, 0, 1920, 1200), exit_event=threading.Event(),
                      config=ControllerConfig(disable_hotkeys=True))
    ctrl._target_tracker = _Tracker()
    return ctrl


def _goal(ctrl, clock, goal, point=None, seconds=1.2, step=0.2):
    """The pursuit loop's goal for ``seconds`` of cycles: past the shipped dwell."""
    end = clock[0] + seconds
    while clock[0] < end:
        controller_module._emote_tick(ctrl, goal, *((point, None) if goal == "resupply"
                                                     else (None, point)))
        clock[0] += step


def test_the_chase_taking_a_target_holds_one(monkeypatch, clock, caplog):
    """Held for hold_s on a thread of its own, not tapped (2026-12-20)."""
    kb = _RecordingKeyboard()
    ctrl = _ctrl(monkeypatch, kb)
    with caplog.at_level("INFO", logger="wingman.moving_to_emote"):
        _goal(ctrl, clock, "search")
        _goal(ctrl, clock, "follow")
        _goal(ctrl, clock, "target")
    assert _wait(lambda: len(kb.events) == 2)
    assert kb.kinds() == [("press", "1"), ("release", "1")]
    held = kb.events[1][2] - kb.events[0][2]
    assert held >= ctrl._moving_to_emote.hold_s - 0.01
    assert any(r.getMessage().startswith("EMOTE: 'Moving to' — the chase took the target")
               for r in caplog.records)


def test_the_trackers_forgetting_reaches_the_emote(monkeypatch, clock):
    """ACQUIRING, then the target goal 2 s later, is a new target."""
    from wingman.tracker import TrackMode
    kb = _RecordingKeyboard()
    ctrl = _ctrl(monkeypatch, kb)
    tracker = ctrl._target_tracker
    _goal(ctrl, clock, "target")
    assert _wait(lambda: len(kb.events) == 2)
    clock[0] += 12.0
    tracker.mode = TrackMode.ACQUIRING
    _goal(ctrl, clock, "search", seconds=2.0)
    tracker.mode = TrackMode.TRACKING
    _goal(ctrl, clock, "target")
    assert _wait(lambda: len(kb.events) == 4)
    assert kb.kinds() == [("press", "1"), ("release", "1")] * 2


def test_the_range_readers_switch_reaches_the_emote(monkeypatch, clock, caplog):
    """The hook reads the range reader's switch count (D15)."""
    from wingman.target_range import RangeIdentity
    kb = _RecordingKeyboard()
    ctrl = _ctrl(monkeypatch, kb)
    ctrl._target_range = type("R", (), {"identity": RangeIdentity()})()
    with caplog.at_level("INFO", logger="wingman.moving_to_emote"):
        _goal(ctrl, clock, "target")
        _goal(ctrl, clock, "target", seconds=9.0)
        assert ctrl._moving_to_emote.count == 1
        ctrl._target_range.identity.switches += 1
        _goal(ctrl, clock, "target", seconds=2.0)
    assert ctrl._moving_to_emote.count == 2
    assert _wait(lambda: len(kb.events) == 4)
    assert any("the chase switched to another target" in r.getMessage()
               for r in caplog.records)


def test_the_hook_waits_for_the_target_on_the_crosshair(monkeypatch, clock):
    """The shipped aim_err (0.2): a target at the bottom edge presses nothing
    until the chase brings it in."""
    kb = _RecordingKeyboard()
    ctrl = _ctrl(monkeypatch, kb)
    ctrl._target_tracker.err = (0.1, 0.95)
    _goal(ctrl, clock, "target", seconds=2.0)
    time.sleep(0.3)
    assert kb.kinds() == []
    ctrl._target_tracker.err = (0.08, 0.12)
    _goal(ctrl, clock, "target", seconds=0.4)
    assert _wait(lambda: kb.kinds() == [("press", "1"), ("release", "1")])


def test_the_resupply_goal_is_aimed_by_its_own_marker(monkeypatch, clock, caplog):
    """Not the tracker's marker: the resupply marker the loop passes, in frame
    pixels, against the capture region's size."""
    from wingman.resupply import ResupplyMarker
    kb = _RecordingKeyboard()
    ctrl = _ctrl(monkeypatch, kb)
    ctrl._target_tracker.err = (0.9, 0.9)          # the tracker's enemy is far off
    far = ResupplyMarker(x=1700, y=1100, width=40, height=40, area=1200, angle_deg=0)
    _goal(ctrl, clock, "resupply", far, seconds=2.0)
    time.sleep(0.3)
    assert kb.kinds() == []
    near = ResupplyMarker(x=1000, y=640, width=40, height=40, area=1200, angle_deg=0)
    with caplog.at_level("INFO", logger="wingman.moving_to_emote"):
        _goal(ctrl, clock, "resupply", near, seconds=0.4)
    assert _wait(lambda: kb.kinds() == [("press", "1"), ("release", "1")])
    assert any("took the resupply" in r.getMessage() for r in caplog.records)


def test_goals_with_nothing_to_mark_press_nothing(monkeypatch, clock):
    kb = _RecordingKeyboard()
    ctrl = _ctrl(monkeypatch, kb)
    for goal in ("follow", "climb_out", "search", "none"):
        _goal(ctrl, clock, goal, seconds=2.0)
    time.sleep(0.3)
    assert kb.kinds() == []


def test_a_takeover_refuses_the_emote(monkeypatch, clock):
    kb = _RecordingKeyboard()
    ctrl = _ctrl(monkeypatch, kb)
    monkeypatch.setattr(ctrl, "_manual_takeover_active", lambda: True)
    _goal(ctrl, clock, "target")
    time.sleep(0.3)
    assert kb.kinds() == []


def test_a_failing_keyboard_does_not_cost_the_steering_tick(monkeypatch, clock):
    class _Broken(_RecordingKeyboard):
        def press(self, key):
            raise OSError("display gone")
    kb = _Broken()
    ctrl = _ctrl(monkeypatch, kb)
    _goal(ctrl, clock, "target")    # must not raise
    assert _wait(lambda: kb.kinds() == [("release", "1")])


def test_simulated_input_records_the_intent_and_presses_nothing(monkeypatch, clock):
    kb = _RecordingKeyboard()
    monkeypatch.setattr(controller_module, "keyboard_module", kb)
    ctrl = Controller((0, 0, 1920, 1200), exit_event=threading.Event(),
                      config=ControllerConfig(disable_hotkeys=True, simulate_os_input=True))
    ctrl._target_tracker = _Tracker()
    _goal(ctrl, clock, "target")
    time.sleep(0.3)
    assert kb.kinds() == []
    assert [i["action"] for i in ctrl.get_action_intents()
            if i.get("key") == MOVING_TO_EMOTE_KEY] == ["moving_to_emote"]


# -- the hold, the check and the second press -----------------------------------------

_FIX = Path("tests/fixtures/emote")


def _frame(name):
    """A fixture crop on a 1920 x 1200 frame of sky, so the detector's own
    scale applies."""
    crop = cv2.imread(str(_FIX / name))
    frame = np.full((1200, 1920, 3), (200, 160, 110), dtype=np.uint8)
    frame[100:100 + crop.shape[0], 100:100 + crop.shape[1]] = crop
    return frame


def _run(grab_frames, retries=1, press_ok=True, out_dir=None):
    calls = []
    frames = iter(grab_frames)

    def press():
        calls.append("press")
        return press_ok

    def grab():
        calls.append("grab")
        return next(frames)
    hold_and_check(press, lambda: calls.append("release"), 0.01, grab, 0.05, retries,
                   out_dir=out_dir)
    return calls


def test_a_bubble_on_screen_ends_it_after_one_press(tmp_path, caplog):
    with caplog.at_level("INFO", logger="wingman.moving_to_emote"):
        calls = _run([_frame("bubble_off_target_170214.png")], out_dir=tmp_path)
    assert calls == ["press", "release", "grab"]
    assert any("EMOTE: bubble at" in r.getMessage() for r in caplog.records)
    assert not list(tmp_path.iterdir())


def test_no_bubble_presses_again_and_keeps_the_picture(tmp_path, caplog):
    """Operator, 2026-12-20: "if no moving to alert was detected issue it again"."""
    with caplog.at_level("INFO", logger="wingman.moving_to_emote"):
        calls = _run([_frame("none_yellow_icon_164528.png"),
                      _frame("bubble_low_fill_170742.png")], out_dir=tmp_path)
    assert calls == ["press", "release", "grab"] * 2
    assert len(list(tmp_path.glob("emote_none_*.png"))) == 1
    assert any("pressing again" in r.getMessage() for r in caplog.records)


def test_it_gives_up_after_the_retries(tmp_path, caplog):
    none = _frame("none_minimap_line_170214.png")
    with caplog.at_level("INFO", logger="wingman.moving_to_emote"):
        calls = _run([none, none, none], retries=1, out_dir=tmp_path)
    assert calls.count("press") == 2
    assert any("giving up" in r.getMessage() for r in caplog.records)


def test_a_refused_press_releases_nothing_and_checks_nothing(tmp_path):
    assert _run([], press_ok=False, out_dir=tmp_path) == ["press"]


def test_a_press_that_raises_is_released_all_the_same(tmp_path):
    calls = []

    def press():
        raise OSError("display gone")
    hold_and_check(press, lambda: calls.append("release"), 0.01,
                   lambda: calls.append("grab"), 0.05, 1, out_dir=tmp_path)   # must not raise
    assert calls == ["release"]


def test_the_key_is_held_for_hold_s():
    times = []
    hold_and_check(lambda: times.append(time.monotonic()) or True,
                   lambda: times.append(time.monotonic()), 0.05)
    assert times[1] - times[0] >= 0.045


def test_no_check_without_a_delay_or_a_grab():
    calls = []
    hold_and_check(lambda: True, lambda: calls.append("release"), 0.01, None, 1.0, 1)
    hold_and_check(lambda: True, lambda: calls.append("release"), 0.01,
                   lambda: calls.append("grab"), 0.0, 1)
    assert calls == ["release", "release"]


def test_the_shipped_config_holds_checks_and_aims():
    cfg = yaml.safe_load(Path("wingman/config.yaml").read_text())
    emote = MovingToEmote.from_pursuit_mode(cfg["pursuit_mode"])
    assert emote.hold_s >= 0.1 and emote.check_after_s > 0 and emote.retries >= 1
    assert 0 < emote.aim_err < 0.5
    assert emote.dwell_s > 0 and emote.refresh_s > emote.cooldown_s
