"""Stall prevention: release AIRBRAKE, hold AFTERBURNER below a speed floor (ADR 141 D4).

Phase 1 (operator directive, verbatim): "if speed below 300KPH it should
deactivate break and activate afterburner, during evade manuvers and
mission_j20 if altitude below 3000 it should automatically fly up" (the
altitude-floor half lives in behavior_tree.py's ClimbCondition; this file
covers the speed half only).

Deliberately mirrors tests/test_afterburner_cruise.py's shape (same
tree-independent, every-tick note_X() pattern, ADR 134 D9's precedent):
this is the same kind of watchdog, just keyed on speed instead of fuel, and
overriding rather than deferring for the same reason: a near-stall is a
physical fact about the aircraft's energy state, not a tactical decision,
so it must win regardless of what else currently holds the airframe —
including Climb's own emergency airbrake hold, which is deliberately NOT
one of the exceptions here (unlike cruise-afterburner's climb-emergency
exception): the whole point is catching the case where an emergency climb's
own airbrake-and-suppressed-afterburner posture bleeds the aircraft's speed
down to a near-stall (live-observed the same night this shipped).

Since ADR 264 the guard is `wingman.stall_guard.StallGuard`. It counts separate
readings, not ticks, and keeps each round's record of its slow spells.
"""

import threading
import types
import unittest.mock as mock

import pytest

import wingman.controller as controller_module
from test_speed_fall_adr264 import MISREAD, NEAR_STALL, SHIPPED
from wingman.analyzer import GameState
from wingman.controller import Controller
from wingman.controller_config import ControllerConfig
from wingman.keybindings import AFTERBURNER_KEY, AIRBRAKE_KEY
from wingman.stall_guard import StallGuard
from wingman.telemetry import TelemetryProcessor

BATTLE = GameState.GAME_BATTLE


class Rig:
    """A guard, its keys, and a HUD that is read every 1.5 s."""

    def __init__(self, takeover=False, **cfg):
        self.inputs = mock.MagicMock()
        self.inputs.takeover_active.return_value = takeover
        self.inputs.may_hold_key.return_value = True
        self.reading = (None, None)
        self.at = 100.0
        self.guard = StallGuard({"enabled": True, "min_speed_kph": 300.0, "confirm_reads": 2, **cfg},
                                inputs=self.inputs, read_speed=lambda: self.reading)

    def tick(self, state=BATTLE):
        self.guard.tick(state)
        return self

    def fly(self, *speeds, state=BATTLE):
        """One new reading and one tick for each speed; None is a HUD that cannot be read."""
        for speed in speeds:
            self.at += 1.5
            self.reading = (None, None) if speed is None else (float(speed), self.at)
            self.tick(state)
        return self

    def _keys(self, key, press):
        return [c for c in self.inputs.climb_key.call_args_list
                if c.args[0] == key and c.kwargs["press"] is press]

    @property
    def burner_presses(self):
        return len(self._keys(AFTERBURNER_KEY, True))

    @property
    def burner_releases(self):
        return len(self._keys(AFTERBURNER_KEY, False))

    @property
    def brake_releases(self):
        return len(self._keys(AIRBRAKE_KEY, False))


# --- the guard ------------------------------------------------------------------------

def test_speed_above_the_floor_does_nothing():
    rig = Rig().fly(450)
    assert not rig.guard.active
    assert not rig.inputs.climb_key.called


def test_a_single_low_reading_does_not_engage():
    assert not Rig().fly(250).guard.active, "engaged on a single low reading"


def test_one_reading_seen_by_many_ticks_counts_once():
    """2026-12-25 05:58:57: 163 KPH, the only wrong reading, was still in the filter at the
    next tick, and the guard engaged on it (ADR 264)."""
    rig = Rig().fly(163).tick().tick().tick()
    assert not rig.guard.active


def test_confirm_reads_consecutive_low_readings_engage():
    rig = Rig().fly(250, 240)
    assert rig.guard.active
    assert rig.brake_releases and rig.burner_presses


def test_the_exact_live_27_kph_shape():
    """Live incident this shipped from: MissileEvade held the airframe ~6s
    while speed bled to 27 KPH and altitude then collapsed ~745m in under a
    second — the near-stall the ttg trigger's rate requirement cannot see."""
    assert Rig().fly(27, 27).guard.active


def test_recovery_releases_the_afterburner_immediately():
    """Asymmetric on purpose: engaging needs confirm_reads consecutive low
    readings (don't react to one bad read), but recovering releases on the
    very first reading back above the floor — the same asymmetry ADR 086
    d3 already uses for the ttg trigger's bypass window."""
    rig = Rig().fly(250, 250)
    assert rig.guard.active
    rig.fly(320)
    assert not rig.guard.active
    assert rig.burner_releases == 1


def test_stale_reading_reasserts_but_does_not_release():
    rig = Rig().fly(250, 250)
    assert rig.guard.active
    rig.fly(None)
    assert rig.guard.active, "a stale read released the hold"
    assert rig.burner_presses == 2, "should still re-assert on a stale read"


def test_a_gap_with_no_speed_starts_the_count_again():
    """Two low readings with an unreadable HUD between them are mostly misreads: 19 of the
    alarms this gives up over 90 h of battle, against about 5 real ones (Performance 020)."""
    rig = Rig().fly(4, None, 1)
    assert not rig.guard.active
    assert rig.fly(120).guard.active


def test_manual_takeover_blocks_engagement():
    rig = Rig(takeover=True, confirm_reads=1).fly(250)
    assert not rig.guard.active
    assert not rig.inputs.climb_key.called


def test_outside_battle_states_does_nothing():
    rig = Rig(confirm_reads=1).fly(250, state=GameState.GAME_LOBBY)
    assert not rig.guard.active
    assert not rig.inputs.climb_key.called


def test_leaving_battle_releases_an_active_hold():
    """2026-12-21 03:29:51: engaged on a "7 KPH" read 0.8 s before GAME_END_B,
    the hold was never released and 'e' auto-repeated through the lobby."""
    rig = Rig(confirm_reads=1).fly(7)
    assert rig.guard.active
    rig.tick(GameState.GAME_END_B)
    assert not rig.guard.active
    assert rig.burner_releases == 1
    rig.tick(GameState.GAME_LOBBY)   # released once, not every tick
    assert rig.burner_releases == 1


def test_game_battle_eject_still_applies():
    """A real stall can happen mid-eject too, independent of the intentional
    descent eject_and_dive itself controls (Non-Goal: this never touches
    eject_and_dive's own nose-down/afterburner sequencing directly — it only
    ever touches AIRBRAKE_KEY, which eject_and_dive does not use)."""
    assert Rig(confirm_reads=1).fly(250, state=GameState.GAME_BATTLE_EJECT).guard.active


def test_disabled_does_nothing():
    rig = Rig(enabled=False, confirm_reads=1).fly(250)
    assert not rig.guard.active
    assert not rig.inputs.climb_key.called


def test_active_every_tick_reasserts_the_hold():
    """Same D9-precedent reasoning as cruise-afterburner: a harmless repeat
    press each tick it holds, so another subsystem dropping the same key
    behind stall-prevention's back gets undone within one tick."""
    rig = Rig(confirm_reads=1).fly(250).tick().tick()
    assert rig.burner_presses == 3, "must re-press every tick while holding, not just once"


# --- with the real filter, on the live readings ---------------------------------------

def _fly_through_the_filter(readings, ticks=3) -> Rig:
    """Every logged reading into the shipped filter, and `ticks` ticks on each."""
    proc, rig = TelemetryProcessor(SHIPPED), Rig()
    rig.record = rig.guard.spells.new_round()
    for at, speed in readings:
        proc.update(speed, None, at)
        signal = proc.snapshot(at).speed
        rig.reading = (None, None) if signal.value is None else (float(signal.value), signal.ts)
        for _ in range(ticks):
            rig.tick()
    return rig


def test_the_misread_speed_of_2026_12_25_raises_no_alarm():
    rig = _fly_through_the_filter(MISREAD)
    assert not rig.inputs.climb_key.called
    assert rig.record == {"count": 0, "seconds": 0.0}


def test_a_real_near_stall_still_engages_and_is_counted():
    """907 to 192 KPH in one reading. The filter takes it on the second, 120, so the spell
    runs from there to the 362 KPH that ends it."""
    rig = _fly_through_the_filter(NEAR_STALL)
    assert (rig.brake_releases, rig.burner_releases) == (rig.burner_presses, 1)
    assert rig.burner_presses > 1
    assert not rig.guard.active
    assert rig.record == {"count": 1, "seconds": 9.0}


# --- the round's record ---------------------------------------------------------------

def test_a_spell_runs_from_its_first_low_reading_to_the_first_one_back():
    rig = Rig()
    record = rig.guard.spells.new_round()
    rig.fly(500, 280, 250, 260, 310, 700)
    assert record == {"count": 1, "seconds": 4.5}


def test_one_low_reading_is_no_spell():
    rig = Rig()
    record = rig.guard.spells.new_round()
    rig.fly(500, 280, 310, 290, 500)
    assert record == {"count": 0, "seconds": 0.0}


def test_two_spells_add_up():
    rig = Rig()
    record = rig.guard.spells.new_round()
    rig.fly(280, 250, 310, 500, 200, 190, 180, 400)
    assert record == {"count": 2, "seconds": 3.0 + 4.5}


@pytest.mark.parametrize("cut", ["death", "takeover", "round end"])
def test_a_spell_cut_short_ends_at_its_last_low_reading(cut):
    rig = Rig()
    record = rig.guard.spells.new_round()
    rig.fly(280, 250, 240)
    if cut == "death":
        rig.fly(None, None)
    elif cut == "takeover":
        rig.inputs.takeover_active.return_value = True
        rig.fly(200, 180, state=GameState.GAME_BATTLE_MANUAL)
    else:
        rig.fly(200, state=GameState.GAME_END_B)
    assert record == {"count": 1, "seconds": 3.0}


def test_the_operators_flying_is_not_counted():
    rig = Rig(takeover=True)
    record = rig.guard.spells.new_round()
    rig.fly(280, 250, 240, 310, state=GameState.GAME_BATTLE_MANUAL)
    assert record == {"count": 0, "seconds": 0.0}


def test_each_round_starts_at_zero_and_keeps_its_own_record():
    rig = Rig()
    first = rig.guard.spells.new_round()
    rig.fly(280, 250, 310)
    second = rig.guard.spells.new_round()
    rig.fly(500, 600)
    assert first == {"count": 1, "seconds": 3.0}
    assert second == {"count": 0, "seconds": 0.0}


def test_the_record_does_not_need_the_guard():
    """So a trial that switches the guard off is still measured."""
    rig = Rig(enabled=False)
    record = rig.guard.spells.new_round()
    rig.fly(280, 250, 310)
    assert record["count"] == 1
    assert not rig.inputs.climb_key.called


# --- wired into the controller --------------------------------------------------------

def test_the_controllers_tick_reaches_the_guard(monkeypatch):
    monkeypatch.setattr(controller_module, "keyboard_module", None)
    proc = TelemetryProcessor(SHIPPED)
    clock = {"now": 0.0}
    analyzer = types.SimpleNamespace(game_state=BATTLE, get_telemetry=lambda: proc.snapshot(clock["now"]))
    ctrl = Controller((0, 0, 1920, 1200), analyzer=analyzer, exit_event=threading.Event(),
                      config=ControllerConfig(simulate_os_input=True, stall_prevention={
                          "enabled": True, "min_speed_kph": 300, "confirm_reads": 2}))
    for at, speed in ((0.0, 400), (1.5, 280), (3.0, 250)):
        clock["now"] = at
        proc.update(speed, None, at)
        ctrl.note_stall_prevention(BATTLE)
    mine = [(i["action_type"], i["key"]) for i in ctrl.get_action_intents()
            if i.get("action") == "stall_prevention"]
    assert mine == [("key_release", AIRBRAKE_KEY), ("key_press", AFTERBURNER_KEY)]
    assert ctrl.stall_guard.active
