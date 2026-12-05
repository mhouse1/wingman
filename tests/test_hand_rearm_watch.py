"""Re-arms flown by hand, confirmed live as wingman confirms its own (Design 017, 2026-12-01).

Wingman logs `RESUPPLY: confirmed ammo` only from its own pursuit, where it knows the rack because
it presses the switch. In GAME_BATTLE_MANUAL the operator does, so HandRearmWatch takes the rack
from the weapon panel's name. 2026-12-01 03:46 and 03:47 the operator re-armed twice by hand at a
Crimson Canyon ring wingman had confirmed once, and the record never learned it.
"""

from __future__ import annotations

import importlib.util
import logging
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from wingman.resupply import HandRearm, HandRearmWatch
from wingman.state import GameState
from wingman.tick_handlers import BehaviorTreeHandler

SPARROW, POD = "AIM-7E Sparrow", "LAU-3 Hydra Rocket Pod"


def _feed(watch, reads):
    """[(ammo, name)] one read each, read ids 1, 2, ...; the re-arms confirmed, with their read index."""
    out = []
    for k, (ammo, name) in enumerate(reads):
        got = watch.observe(ammo, name, read_id=k + 1, at=float(k))
        if got is not None:
            out.append((k, got))
    return out


def test_a_rise_on_one_rack_confirmed_three_reads_running_is_a_rearm():
    got = _feed(HandRearmWatch(), [(3, SPARROW)] * 3 + [(6, SPARROW)] * 3)
    assert got == [(5, HandRearm(3, 6, SPARROW, 3.0))]


def test_a_fall_and_the_first_count_on_a_rack_are_not_rearms():
    assert _feed(HandRearmWatch(), [(6, SPARROW)] * 3 + [(5, SPARROW)] * 3 + [(2, SPARROW)] * 3) == []


def test_one_ocr_read_polled_on_three_ticks_does_not_confirm():
    """MissileUrgency's read-id rule (ADR 152 D2): the tick outruns the OCR pass."""
    watch = HandRearmWatch()
    for k in range(3):
        watch.observe(3, SPARROW, read_id=k + 1)
    assert all(watch.observe(6, SPARROW, read_id=4) is None for _ in range(3))
    assert watch.observe(6, SPARROW, read_id=5) is None
    assert watch.observe(6, SPARROW, read_id=6) == HandRearm(3, 6, SPARROW, None)


def test_another_racks_count_is_not_a_rearm_even_when_the_name_lands_a_tick_late():
    """The count changes a tick before the name (2026-12-01 06:57:01, the Sparrow's 5 under the pod's
    name); two reads of the new name make a new rack, which starts with no count."""
    reads = [(2, "AIM-54 Phoenix")] * 3 + [(6, "AIM-54 Phoenix")] + [(6, "R-60 Aphid")] * 5
    assert _feed(HandRearmWatch(), reads) == []


def test_one_misread_name_skips_its_read_and_an_ocr_slip_is_the_same_rack():
    reads = ([(4, SPARROW)] * 3 + [(6, "KIM-ZE spew")] + [(6, "AIM-ZE Sparrow"), (6, SPARROW),
                                                         (6, "AIM-7E_Spurrow")])
    (k, got), = _feed(HandRearmWatch(), reads)
    assert (k, got.was, got.now) == (6, 4, 6)


def test_an_unread_count_forgets_the_rack_so_a_respawns_full_racks_are_not_a_rearm():
    """2026-12-01 06:56:28: 3 Sparrows, a death, and the next life's 6."""
    assert _feed(HandRearmWatch(), [(3, SPARROW)] * 3 + [(None, None)] + [(6, SPARROW)] * 4) == []


def test_rocket_pod_counts_are_no_read_as_in_missile_urgency():
    """2026-12-01 06:57:45: the pod's count fell 40, 30, 19 to 11 as it fired."""
    reads = [(6, SPARROW)] * 3 + [(40, POD), (30, POD), (19, POD)] + [(11, POD)] * 4 + [(76, POD)] * 3
    assert _feed(HandRearmWatch(), reads) == []


def test_a_rearm_fired_at_once_is_dated_by_its_first_read_above_the_old_count():
    """2026-12-01 07:10:39: 1 rose to 6 and was fired to 5 before three reads agreed."""
    reads = [(1, SPARROW)] * 3 + [(6, SPARROW)] * 2 + [(5, SPARROW)] * 3
    (k, got), = _feed(HandRearmWatch(), reads)
    assert (k, got.was, got.now, got.rose_at) == (7, 1, 5, 3.0)


def test_a_misread_back_to_the_old_count_restarts_the_rise():
    reads = [(2, SPARROW)] * 3 + [(6, SPARROW), (2, SPARROW)] + [(6, SPARROW)] * 3
    (_, got), = _feed(HandRearmWatch(), reads)
    assert got.rose_at == 5.0


def test_reset_forgets_the_rack():
    watch = HandRearmWatch()
    _feed(watch, [(2, SPARROW)] * 3)
    watch.reset()
    assert _feed(watch, [(6, SPARROW)] * 3) == []


# --- live, in the BT tick ---------------------------------------------------------------------

def _handler(caplog):
    with caplog.at_level(logging.INFO, logger="wingman.tick_handlers"):
        handler = BehaviorTreeHandler(None, MagicMock(), {})
    assert any("RESUPPLY: hand re-arm watch on" in r.getMessage() for r in caplog.records)
    reads = iter(range(1, 1000))
    handler._analyzer = SimpleNamespace(get_ammo_missiles=lambda: handler.ammo,
                                        get_ammo_missiles_read_seq=lambda: next(reads))
    return handler


def _ticks(handler, caplog, counts, state=GameState.GAME_BATTLE_MANUAL, respawning=False,
           name=SPARROW):
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="wingman.tick_handlers"):
        for n in counts:
            handler.ammo = n
            handler._watch_hand_rearm(state, respawning, name)
    return [r.getMessage() for r in caplog.records if "confirmed by hand" in r.getMessage()]


def _record_module():
    path = os.path.join(os.path.dirname(__file__), "..", "scripts", "airspace-record.py")
    spec = importlib.util.spec_from_file_location("airspace_record_hand", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_in_manual_flight_a_rearm_is_logged_in_the_line_the_record_reads(caplog):
    handler = _handler(caplog)
    _ticks(handler, caplog, [3, 3, 3])
    line, = _ticks(handler, caplog, [6, 6, 6])
    assert line.startswith("RESUPPLY: confirmed by hand ammo=6 was=3 wpn=AIM-7E_Sparrow rose=")
    rec = _record_module()
    assert rec._RE_HAND.search(line) is not None
    assert "RESUPPLY: confirmed ammo" not in line      # not counted as wingman's own


@pytest.mark.parametrize("state, respawning", [
    (GameState.GAME_BATTLE, False),           # wingman's own pursuit confirms its own
    (GameState.GAME_BATTLE_MANUAL, True),     # the respawn screen
])
def test_outside_manual_flight_or_on_the_respawn_screen_the_watch_starts_over(caplog, state, respawning):
    handler = _handler(caplog)
    _ticks(handler, caplog, [3, 3, 3])
    assert _ticks(handler, caplog, [3], state=state, respawning=respawning) == []
    assert _ticks(handler, caplog, [6, 6, 6]) == []
