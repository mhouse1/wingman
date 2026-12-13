"""ADR 139 D4: the shared AFTERBURNER_KEY/AIRBRAKE_KEY arbitration point.

A consolidation, not a fix — each requester's condition here reproduces
what its own call site did before D4, not a normalized policy. See
docs/adr/139-behavior-tree-slot-composition-and-wiring.md D4.
"""

import unittest.mock as mock

import pytest

from wingman.controller import Controller
from wingman.keybindings import AFTERBURNER_KEY


def _ctrl(manual_takeover=False, climb_emergency=False):
    c = Controller.__new__(Controller)
    c._manual_takeover_active = mock.MagicMock(return_value=manual_takeover)
    c._climb_emergency_active = climb_emergency
    return c


def test_cruise_yields_to_manual_takeover():
    assert _ctrl(manual_takeover=True)._may_hold_key(
        AFTERBURNER_KEY, requester="cruise") is False


def test_cruise_yields_to_climb_emergency():
    assert _ctrl(climb_emergency=True)._may_hold_key(
        AFTERBURNER_KEY, requester="cruise") is False


def test_cruise_may_hold_absent_both():
    assert _ctrl()._may_hold_key(AFTERBURNER_KEY, requester="cruise") is True


def test_afterburner_evade_yields_to_manual_takeover():
    """CR-018-07 (SAF-001): the first requester changed after D4. Background
    OCR keeps reporting incoming while the operator flies, so an unconditional
    evade re-pressed the throttle over the operator's release."""
    assert _ctrl(manual_takeover=True)._may_hold_key(
        AFTERBURNER_KEY, requester="afterburner_evade") is False


def test_afterburner_evade_yields_to_climb_emergency():
    """CR-018-08: ADR 137 holds the airbrake through an emergency climb and keeps
    the afterburner off "regardless of fuel or an incoming missile". The evade
    re-pressed the throttle over it: 2 presses in 1.5 s in the review's probe."""
    assert _ctrl(climb_emergency=True)._may_hold_key(
        AFTERBURNER_KEY, requester="afterburner_evade") is False


def test_afterburner_evade_may_hold_absent_both():
    assert _ctrl()._may_hold_key(AFTERBURNER_KEY, requester="afterburner_evade") is True


@pytest.mark.parametrize("requester", ["climb", "missile_evade", "eject"])
def test_other_requesters_are_unconditional_today(requester):
    """Direct audit found none of these three check manual takeover or climb
    emergency — this pins that as the current, replicated behavior, not an
    oversight introduced by the consolidation."""
    c = _ctrl(manual_takeover=True, climb_emergency=True)
    assert c._may_hold_key(AFTERBURNER_KEY, requester=requester) is True


def test_unknown_requester_raises():
    with pytest.raises(ValueError):
        _ctrl()._may_hold_key(AFTERBURNER_KEY, requester="not_a_real_tactic")


def test_afterburner_evade_yields_to_the_rearm_dive_brake():
    """CR-022-01, ADR 128 D9: the rearm climb-out brakes the dive the emergency
    climb would brake, and the evade's burner cancelled it (64 times in 98
    sessions, 2026-12-03 to 12-11, with no emergency climb to settle it)."""
    c = _ctrl()
    c._rearm_brake_held = True
    assert c._may_hold_key(AFTERBURNER_KEY, requester="afterburner_evade") is False
