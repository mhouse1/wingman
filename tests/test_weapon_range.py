"""ADR 246: the long-range weapon switch.

Operator, 2026-12-20: "wingman should track if its using short or long range
weapons and auto switch to long range weapon if target is more than 2km away".

The loadouts are those of the session logs to 2026-12-20: most jets carry the
long-range radar missile on the primary rack (SU-30 R-77 Adder, F-22 AIM-120,
Typhoon Meteor, Mirage F1 R.530) and a heat-seeker on the secondary (R-73
Archer, AIM-9X, IRIS-T, R.550 Magic).
"""

import logging
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from tests.test_pursuit_mode import (
    _AnalyzerStub as _PursuitAnalyzer, _CaptureStub, _make_ctrl, _keys, _pursue_until,
    _SequenceAnalyzer, _switch_presses, _TrackerStub,
)
from wingman.config_schema import validate_config
from wingman.controller import FIRE_ACTIVE_WEAPON, SWITCH_WEAPON
from wingman.resupply import MissilePriority
from wingman.target_range import RangeReading
from wingman.weapon_name import SelectedWeapon, WeaponNameReader, classify
from wingman.weapon_range import (
    PRIMARY, SECONDARY, LongRangeConfig, WeaponRangeSwitch,
)

_CFG = yaml.safe_load((Path(__file__).parents[1] / "wingman" / "config.yaml").read_text())
_CLASSES = _CFG["weapon"]["classes"]
_JET = "SU-30 STRIKE FLANKER"
_QUIET = MissilePriority(0, False)
_REARMED = MissilePriority(0, False, rearmed=True)


def _adder(ts):
    return SelectedWeapon("R-77 Adder", "radar", "tap", "long", ts)


def _archer(ts):
    return SelectedWeapon("R-73 Archer", "heat_seeking", "tap", "short", ts)


def _reading(km, ts):
    return RangeReading(km=km, text="%.1fkm" % km, cluster=(900.0, 500.0), ts=ts, cost_ms=40.0)


def _switch(**overrides):
    cfg = dict(enabled=True, min_km=2.0, confirm_reads=2, settle_s=3.0, empty_reads=3)
    cfg.update(overrides)
    return WeaponRangeSwitch(LongRangeConfig(**cfg))


class _Flight:
    """Drives one pursuit's engage cycles at a fixed step, like the loop does."""

    def __init__(self, switch, pursuit=1, rack=PRIMARY, jet=_JET, t=100.0):
        self.switch, self.pursuit, self.rack, self.jet, self.t = switch, pursuit, rack, jet, t
        self.presses = []

    def cycle(self, weapon_fn=None, km=None, ammo=4, priority=_QUIET, emptied=False, dt=0.3):
        self.t += dt
        weapon = weapon_fn(self.t - 0.1) if weapon_fn is not None else None
        reading = _reading(km, self.t - 0.05) if km is not None else None
        why = self.switch.step(pursuit=self.pursuit, jet=self.jet, rack=self.rack,
                               weapon=weapon, reading=reading, ammo=ammo,
                               priority=priority, emptied=emptied, now=self.t)
        if emptied or why:
            self.presses.append(why or "empty")
            self.rack = 1 - self.rack
        return why

    def fly(self, seconds, **kw):
        out = []
        for _ in range(int(round(seconds / 0.3))):
            why = self.cycle(**kw)
            if why:
                out.append(why)
        return out


def _primary_ran_out_then_rearmed(flight):
    """The usual life: the long-range primary is read, runs out, the pursuit
    switches to the short-range secondary, and a rearm refills both racks."""
    flight.fly(4.0, weapon_fn=_adder, km=1.0)
    flight.cycle(weapon_fn=_adder, ammo=0, emptied=True)
    assert flight.rack == SECONDARY
    flight.fly(4.0, weapon_fn=_archer, km=1.0, ammo=2)
    flight.cycle(weapon_fn=_archer, km=1.0, ammo=2, priority=_REARMED)


# -- the switch ---------------------------------------------------------------------

def test_a_far_target_on_the_short_range_rack_switches_to_the_long_range_one(caplog):
    caplog.set_level(logging.INFO, logger="wingman.weapon_range")
    flight = _Flight(_switch())
    _primary_ran_out_then_rearmed(flight)
    presses_before = len(flight.presses)

    whys = flight.fly(1.0, weapon_fn=_archer, km=3.4, ammo=2)

    assert len(whys) == 1 and len(flight.presses) == presses_before + 1
    assert flight.rack == PRIMARY
    assert "target at 3.4 km on the short-range R-73 Archer" in whys[0]
    assert "the primary rack holds the long-range R-77 Adder" in whys[0]
    text = caplog.text
    assert "WEAPONRANGE: using the long-range R-77 Adder (primary rack, %s)" % _JET in text
    assert "WEAPONRANGE: using the short-range R-73 Archer (secondary rack" in text
    assert "WEAPONRANGE: the primary rack is empty (it ran out) until a rearm" in text
    assert "WEAPONRANGE: rearm confirmed" in text


def test_one_reading_is_not_enough_and_the_same_reading_counts_once():
    switch = _switch()
    flight = _Flight(switch)
    _primary_ran_out_then_rearmed(flight)
    t = flight.t + 0.3
    one = _reading(3.0, t - 0.05)
    for k in range(5):                     # the same reading, asked for five times
        why = switch.step(pursuit=1, jet=_JET, rack=SECONDARY, weapon=_archer(t - 0.1),
                          reading=one, ammo=2, priority=_QUIET, emptied=False, now=t + 0.3 * k)
        assert why is None


def test_a_near_reading_or_no_reading_starts_the_count_again():
    flight = _Flight(_switch())
    _primary_ran_out_then_rearmed(flight)
    for km in (3.0, 1.5, 3.0, None, 3.0, 1.9):
        assert flight.cycle(weapon_fn=_archer, km=km, ammo=2) is None
    assert flight.cycle(weapon_fn=_archer, km=2.0, ammo=2) is None
    assert flight.cycle(weapon_fn=_archer, km=2.1, ammo=2), "2.0 km is far enough"


def test_a_long_range_weapon_selected_is_kept_at_any_range():
    flight = _Flight(_switch())
    assert flight.fly(6.0, weapon_fn=_adder, km=8.0) == []
    assert flight.fly(6.0, weapon_fn=_adder, km=0.5) == [], (
        "nothing switches to the short-range rack when the target closes")
    assert flight.presses == []


def test_no_switch_while_the_other_rack_is_unread(caplog):
    """Spawned on the secondary of a jet never seen on its primary: nothing
    says the primary is long range."""
    caplog.set_level(logging.INFO, logger="wingman.weapon_range")
    switch = _switch()
    flight = _Flight(switch, rack=PRIMARY, jet="TYPHOON FGR4")
    flight.fly(4.0, weapon_fn=lambda ts: SelectedWeapon("IRIS-T", "heat_seeking", "tap",
                                                        "short", ts), km=4.0)
    assert flight.presses == []
    assert "the secondary rack is not read yet on this jet" in caplog.text


def test_no_switch_when_the_other_rack_is_short_range_too():
    """The A-4: Sidewinders and a Zuni rocket pod."""
    def aim9(ts):
        return SelectedWeapon("AIM-9M Sidewinder", "heat_seeking", "tap", "short", ts)

    def zuni(ts):
        return SelectedWeapon("LAU-10 Zuni Rocket Pod", "rocket", "hold_on_lead", "short", ts)
    flight = _Flight(_switch(), jet="A-4 SKYHAWK")
    flight.fly(4.0, weapon_fn=aim9, km=1.0)
    flight.cycle(weapon_fn=aim9, ammo=0, emptied=True)
    assert flight.fly(6.0, weapon_fn=zuni, km=5.0, ammo=19) == []


def test_a_rack_that_ran_out_is_not_switched_back_to_until_a_rearm():
    flight = _Flight(_switch())
    flight.fly(4.0, weapon_fn=_adder, km=1.0)
    flight.cycle(weapon_fn=_adder, ammo=0, emptied=True)
    assert flight.fly(6.0, weapon_fn=_archer, km=4.0, ammo=2) == []
    assert flight.cycle(weapon_fn=_archer, km=4.0, ammo=2, priority=_REARMED), (
        "the target was far all along: the switch comes with the rearm")
    assert flight.rack == PRIMARY


def test_a_pursuit_that_starts_on_the_secondary_takes_the_primary_as_empty():
    """Whatever selected the secondary did so because the primary ran out (the
    missiles-empty pursuit presses it at its start)."""
    switch = _switch()
    first = _Flight(switch)
    first.fly(4.0, weapon_fn=_adder, km=1.0)          # the primary is read once
    second = _Flight(switch, pursuit=2, rack=SECONDARY, t=first.t)
    assert second.fly(6.0, weapon_fn=_archer, km=4.0, ammo=2) == []
    assert PRIMARY in switch.empty_racks()
    assert second.cycle(weapon_fn=_archer, km=4.0, ammo=2, priority=_REARMED)
    assert second.rack == PRIMARY


def test_an_empty_short_rack_is_left_to_the_empty_rule():
    flight = _Flight(_switch())
    _primary_ran_out_then_rearmed(flight)
    assert flight.fly(3.0, weapon_fn=_archer, km=4.0, ammo=0) == []
    assert flight.fly(3.0, weapon_fn=_archer, km=4.0, ammo=None) == []


def test_a_name_read_before_settle_s_is_not_the_selected_rack():
    """After a switch the panel may still name the rack before it: the
    secondary's first read, taken under settle_s after the switch, is the
    primary's name and must not be learnt as the secondary's."""
    switch = _switch()
    flight = _Flight(switch)
    flight.fly(4.0, weapon_fn=_adder, km=1.0)
    flight.cycle(weapon_fn=_adder, ammo=0, emptied=True)
    flight.fly(2.4, weapon_fn=_adder, km=1.0, ammo=2)  # stale reads of the primary
    assert switch.rack(_JET, SECONDARY) is None
    flight.fly(1.5, weapon_fn=_archer, km=1.0, ammo=2)
    assert switch.rack(_JET, SECONDARY).reach == "short"


def test_a_range_switch_onto_an_empty_rack_switches_straight_back(caplog):
    """A rearm read wrong: the long-range rack shows 0 and never a count."""
    caplog.set_level(logging.INFO, logger="wingman.weapon_range")
    flight = _Flight(_switch())
    _primary_ran_out_then_rearmed(flight)
    assert flight.fly(0.6, weapon_fn=_archer, km=4.0, ammo=2)    # the second reading
    assert flight.rack == PRIMARY
    whys = flight.fly(1.5, weapon_fn=_adder, km=4.0, ammo=0)
    assert len(whys) == 1 and "read 0 after the range switch" in whys[0]
    assert flight.rack == SECONDARY
    assert flight.fly(6.0, weapon_fn=_archer, km=4.0, ammo=2) == [], "and stays back"
    assert "the primary rack is empty (it read 0 after the range switch)" in caplog.text


def test_a_count_after_the_range_switch_keeps_the_rack():
    flight = _Flight(_switch())
    _primary_ran_out_then_rearmed(flight)
    flight.fly(1.0, weapon_fn=_archer, km=4.0, ammo=2)
    assert flight.fly(0.6, weapon_fn=_adder, km=4.0, ammo=4) == []
    assert flight.fly(3.0, weapon_fn=_adder, km=4.0, ammo=0) == [], (
        "a rack that showed a count running out is the pursuit's empty rule")


def test_a_range_switch_that_lands_on_a_short_range_weapon_stops_range_switching(caplog):
    caplog.set_level(logging.INFO, logger="wingman.weapon_range")
    switch = _switch()
    flight = _Flight(switch)
    _primary_ran_out_then_rearmed(flight)
    flight.fly(1.0, weapon_fn=_archer, km=4.0, ammo=2)
    # The racks were not what the memory said (a loadout changed in the hangar).
    flight.fly(4.0, weapon_fn=_archer, km=4.0, ammo=2)
    assert "no more range switches in this pursuit" in caplog.text
    flight.cycle(weapon_fn=_archer, ammo=0, emptied=True)
    assert flight.fly(6.0, weapon_fn=_archer, km=4.0, ammo=2) == []


def test_the_loadout_is_kept_per_jet():
    switch = _switch()
    _Flight(switch).fly(4.0, weapon_fn=_adder, km=1.0)
    assert switch.rack(_JET, PRIMARY).name == "R-77 Adder"
    assert switch.rack("F-22 RAPTOR", PRIMARY) is None


def test_switched_off_it_presses_nothing():
    flight = _Flight(_switch(enabled=False))
    ctrl = SimpleNamespace(_analyzer=None, _target_range=None)
    assert flight.switch.tick(ctrl, 1, SECONDARY, 2, _REARMED, False) is None


def test_its_failure_presses_nothing():
    class _Broken:
        def selected_weapon(self):
            raise RuntimeError("no panel")
    ctrl = SimpleNamespace(_analyzer=_Broken(), _target_range=None, _gun_cluster=None,
                           _gun_range_max_age_s=1.5, _jet_on_record=lambda: _JET)
    assert _switch().tick(ctrl, 1, SECONDARY, 2, _QUIET, False) is None


def test_tick_reads_the_weapon_the_range_and_the_jet_off_the_controller():
    clock = [100.0]
    switch = WeaponRangeSwitch(LongRangeConfig(True, 2.0, 1, 3.0, 3), clock=lambda: clock[0])
    weapon = [None]
    reading = [None]

    class _Analyzer:
        def selected_weapon(self):
            return weapon[0]

    class _Range:
        def latest(self, cluster, max_age_s):
            assert cluster == (900.0, 500.0) and max_age_s == 1.5
            return reading[0]
    ctrl = SimpleNamespace(_analyzer=_Analyzer(), _target_range=_Range(),
                           _gun_cluster=(900.0, 500.0), _gun_range_max_age_s=1.5,
                           _jet_on_record=lambda: _JET)
    switch.tick(ctrl, "p", PRIMARY, 4, _QUIET, False)
    clock[0] = 104.0
    weapon[0] = _adder(103.9)
    switch.tick(ctrl, "p", PRIMARY, 4, _QUIET, False)
    assert switch.tick(ctrl, "p", PRIMARY, 0, _QUIET, True) is None
    clock[0] = 108.0
    weapon[0] = _archer(107.9)
    assert switch.tick(ctrl, "p", SECONDARY, 2, _REARMED, False) is None
    clock[0] = 108.3
    reading[0] = _reading(5.0, 108.25)
    assert "the primary rack holds the long-range R-77 Adder" in switch.tick(
        ctrl, "p", SECONDARY, 2, _QUIET, False)


# -- the config ---------------------------------------------------------------------

def test_the_config_defaults_and_weapon_enabled_false():
    cfg = LongRangeConfig.from_weapon(_CFG["weapon"])
    assert cfg == LongRangeConfig(True, 2.0, 2, 3.0, 3)
    assert LongRangeConfig.from_weapon({}) == cfg, "the schema's defaults are the shipped ones"
    assert not LongRangeConfig.from_weapon({"enabled": False}).enabled
    assert not LongRangeConfig.from_weapon({"long_range_switch": {"enabled": False}}).enabled


def test_the_schema_checks_the_range_of_a_class():
    bad = {"weapon": {"classes": {"radar": {"fire": "tap", "range": "far", "names": ["X"]}}}}
    assert validate_config(bad)


@pytest.mark.parametrize("name,cls,reach", [
    ("R-77 Adder", "radar", "long"),
    ("AIM-120 AMRAAM", "radar", "long"),
    ("AIM-54 Phoenix", "radar", "long"),
    ("AIM-54 Phwenix", "radar", "long"),
    ("Meteor", "radar", "long"),
    ("Metedr", "radar", "long"),
    ("AIM-7 Sparrow", "radar", "long"),
    ("Super 530D", "radar", "long"),
    ("R.530", "radar", "long"),
    ("Skyflash", "radar", "long"),
    ("PL-15", "radar", "long"),
    ("SD-10", "radar", "long"),
    ("R-27R Alamo", "radar", "long"),
    ("R-24R Apex", "radar", "long"),
    ("AIM-4 SAR Falcon", "radar", "long"),
    ("AIM-9M Sidewinder", "heat_seeking", "short"),
    ("R-73 Archer", "heat_seeking", "short"),
    ("R-74 Archer", "heat_seeking", "short"),
    ("IRIS-T", "heat_seeking", "short"),
    ("R.550 Magic", "heat_seeking", "short"),
    ("R,55O Mugic", "heat_seeking", "short"),
    ("AIM-132 ASRAAM", "heat_seeking", "short"),
    # Before ADR 246 these misreads were radar: 0.83 like "AMRAAM".
    ("AlM-132 ASRAAM", "heat_seeking", "short"),
    ("AIM-182 ASRAAM", "heat_seeking", "short"),
    ("R-60 Aphid", "heat_seeking", "short"),
    ("Red Top", "heat_seeking", "short"),
    ("PL-8", "heat_seeking", "short"),
    ("LAU-10 Zuni Rocket Pod", "rocket", "short"),
])
def test_the_shipped_classes_give_each_weapon_seen_its_range(name, cls, reach):
    assert classify(name, _CLASSES)[0] == cls
    assert _CLASSES[cls]["range"] == reach


def test_the_name_reader_carries_the_range_and_the_read_time(caplog):
    caplog.set_level(logging.INFO, logger="wingman.weapon_name")
    clock = [50.0]
    reader = WeaponNameReader(_CLASSES, clock=lambda: clock[0])
    weapon = reader.note_text("R-77 Adder")
    assert (weapon.reach, weapon.ts) == ("long", 50.0)
    clock[0] = 51.5
    assert reader.selected().ts == 50.0
    assert reader.note_text("R-77 Adder").ts == 51.5
    assert "Weapon selected: 'R-77 Adder' -> radar (tap, long range)" in caplog.text
    unranged = WeaponNameReader({"x": {"fire": "tap", "names": ["Gun"]}}).note_text("Gun Pod")
    assert unranged.reach is None
    assert unranged == SelectedWeapon("Gun Pod", "x", "tap", None, time.monotonic() + 99), (
        "the read time is not compared")


# -- in the pursuit loop ------------------------------------------------------------

class _RackAnalyzer(_PursuitAnalyzer):
    """A panel that names the selected rack at once: a short-range AIM-9M on the
    primary (2 left) and a long-range AIM-120 on the secondary (4)."""

    ctrl = None

    def get_ammo_missiles(self):
        return 4 if self.ctrl._eject_weapon_switched else 2

    def selected_weapon(self):
        if self.ctrl._eject_weapon_switched:
            return SelectedWeapon("AIM-120 AMRAAM", "radar", "tap", "long", time.monotonic())
        return SelectedWeapon("AIM-9M Sidewinder", "heat_seeking", "tap", "short",
                              time.monotonic())


class _FarTarget:
    """The nameplate reads 4.2 km, a new reading each time it is asked."""

    def latest(self, cluster, max_age_s, **_kw):
        return _reading(4.2, time.monotonic())

    def submit(self, *a, **kw):
        pass

    def submit_damage(self, *a, **kw):
        pass

    def stop(self, *a, **kw):
        pass


def _pursuit_ctrl(monkeypatch, analyzer):
    ctrl = _make_ctrl(monkeypatch, analyzer=analyzer, capture=_CaptureStub(),
                      pursuit_enabled=True, pursuit_max_duration_s=0.0,
                      ammo_zero_grace_s=30.0, empty_confirm_reads=2)
    ctrl.set_target_tracker(_TrackerStub(visible=True))
    return ctrl


def test_the_pursuit_presses_the_switch_once_for_a_far_target(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    analyzer = _RackAnalyzer()
    ctrl = _pursuit_ctrl(monkeypatch, analyzer)
    analyzer.ctrl = ctrl
    ctrl._target_range = _FarTarget()
    ctrl._weapon_range = switch = WeaponRangeSwitch(LongRangeConfig(True, 2.0, 2, 0.2, 3))
    # An earlier pursuit on this jet read the secondary.
    switch.step(pursuit="earlier", jet=None, rack=SECONDARY,
                weapon=SelectedWeapon("AIM-120 AMRAAM", "radar", "tap", "long", 10.0),
                reading=None, ammo=4, priority=None, emptied=False, now=0.0)

    def _secondary_fired():
        keys = _keys(ctrl)
        presses = [i for i, k in enumerate(keys) if k == ("key_press", SWITCH_WEAPON)]
        return bool(presses) and ("key_press", FIRE_ACTIVE_WEAPON) in keys[presses[0]:]

    assert _pursue_until(ctrl, _secondary_fired, timeout=6.0, defer_switch_until_empty=True)
    time.sleep(0.5)                    # a few more cycles at 4.2 km on the AIM-120
    assert len(_switch_presses(_keys(ctrl))) == 1
    assert ctrl.is_secondary_weapon_active()
    assert ("Controller: pursue_and_engage \u2014 target at 4.2 km on the short-range "
            "AIM-9M Sidewinder; the secondary rack holds the long-range AIM-120 AMRAAM, "
            "switching to the secondary") in caplog.text


def test_the_empty_rack_line_is_unchanged(monkeypatch, caplog):
    """Log tools read this line (tests/test_session_report.py, the rearm audits)."""
    caplog.set_level(logging.INFO, logger="wingman.controller")
    ctrl = _pursuit_ctrl(monkeypatch, _SequenceAnalyzer([2, 0, 0, 0]))
    assert _pursue_until(ctrl, lambda: len(_switch_presses(_keys(ctrl))) >= 1,
                         defer_switch_until_empty=True)
    assert ("Controller: pursue_and_engage \u2014 selected weapon empty (2 consecutive "
            "zero reads), switching to the secondary") in caplog.text
