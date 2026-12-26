"""ADR 262: a team's seat that has waited alone too long says so, and goes on waiting."""

import logging
import threading
import unittest.mock as mock

import pytest

from wingman import lobby_errands, teams
from wingman.lobby_errands import LobbyErrands
from wingman.state import BATTLE_STATES, GameState
from wingman.team_wait import SAME_WAIT_GAP_S, TeamWaitAlarm
from wingman.teams import FAILED, JOINED, LEADER, MAX_FAILURES, MEMBER, NOT_JOINED, Team

LOBBY = GameState.GAME_LOBBY
AFTER_S = 900.0                             # teams.alone_alarm_s
TICK_S = 5.0


class Seat:
    """A real Team seat in its lobby, and the alarm main feeds, on one clock."""

    def __init__(self, role=MEMBER, after_s=AFTER_S):
        self.now = 1000.0
        self.team = Team(role, "alpha", clock=lambda: self.now)
        self.cues, self.alarms = [], []
        self.alarm = TeamWaitAlarm("TEAM ALPHA", self.team.holds_lobby, after_s,
                                   lambda: self.cues.append(self.now), self.alarms,
                                   clock=lambda: self.now)

    def lobby(self, seconds, play=True, state=LOBBY):
        """Time in the lobby. `play`: PLAY is on screen, so the quick-scan asks about it."""
        for _ in range(int(seconds / TICK_S)):
            self.now += TICK_S
            if play:
                self.team.holds_play()
            self.alarm.tick(state)

    def leaders_try(self, seconds, outcome=NOT_JOINED):
        """INVITE PLAYERS covers the lobby while a try runs, so PLAY is not read."""
        self.team._active.set()
        self.lobby(seconds, play=False)
        self.team._active.clear()
        self.team._book(outcome)


def test_a_partner_that_never_comes_is_reported_once_and_the_seat_still_waits(caplog):
    """CR-024-02: its lobby counts as progress for the liveness guard and is left out of the
    startup stall, so two machines could stand still all night with nothing said."""
    caplog.set_level(logging.INFO)
    seat = Seat()
    seat.lobby(AFTER_S - 60)
    assert not seat.alarms and not seat.cues
    seat.lobby(3 * 3600)
    assert len(seat.cues) == 1
    assert [r.levelno for r in caplog.records if "ADR 262" in r.getMessage()] == [logging.ERROR]
    (alarm,) = seat.alarms
    assert alarm["kind"] == "team_wait" and alarm["team"] == "TEAM ALPHA"
    assert alarm["at"] == pytest.approx(1000.0 + AFTER_S, abs=2 * TICK_S)
    assert alarm["waited_s"] == pytest.approx(seat.now - 1000.0, abs=2 * TICK_S)   # still counting
    assert seat.team.holds_play(), "no seat of a team flies alone (ADR 256 D9)"


def test_a_leaders_tries_are_part_of_the_same_wait():
    """A try can run for longer than the 120 s that tell two lobbies apart, and after it PLAY
    has to be read again before the seat holds it: neither starts the count again."""
    seat = Seat(LEADER)
    seat.lobby(20)
    while seat.now < 1000.0 + AFTER_S + 300:
        seat.leaders_try(180)
        assert not seat.team.holds_lobby(), "the gap this test is about"
        seat.lobby(15, play=False)
        seat.lobby(45)
    (alarm,) = seat.alarms
    assert alarm["at"] - 1000.0 < AFTER_S + 240


def test_a_covered_lobby_is_part_of_the_same_wait():
    seat = Seat()
    for _ in range(6):
        seat.lobby(100)
        seat.lobby(150, play=False, state=GameState.GAME_UNKNOWN)
    assert len(seat.alarms) == 1


def test_a_party_that_forms_ends_the_wait(caplog):
    """The lobby then shows READY and not PLAY, and the match follows."""
    caplog.set_level(logging.INFO)
    seat = Seat(LEADER)
    seat.lobby(AFTER_S + 60)
    seat.leaders_try(30, JOINED)
    seat.lobby(20, play=False)
    waited = seat.now - 1000.0
    seat.lobby(10, play=False, state=GameState.GAME_WAITING)
    assert "the wait for the partner is over after 17 min" in caplog.text
    assert seat.alarms[0]["waited_s"] == pytest.approx(waited, abs=2 * TICK_S)


@pytest.mark.parametrize("state", [GameState.GAME_WAITING, GameState.GAME_STARTING,
                                   *sorted(BATTLE_STATES, key=lambda s: s.name)])
def test_a_match_starts_the_count_again(state):
    seat = Seat()
    for _ in range(4):                      # four short waits, an hour in all
        seat.lobby(AFTER_S - 60)
        seat.lobby(400, play=False, state=state)
    assert not seat.alarms and not seat.cues


def test_each_long_wait_is_reported():
    seat = Seat()
    for _ in range(2):
        seat.lobby(AFTER_S + 60)
        seat.lobby(400, play=False, state=GameState.GAME_BATTLE)
    assert len(seat.alarms) == len(seat.cues) == 2


def test_a_seat_that_lets_play_go_is_not_waiting():
    """After five failed tries PLAY is no longer held: that session flies (ADR 256 D2)."""
    seat = Seat(LEADER)
    seat.lobby(60)
    for _ in range(MAX_FAILURES):
        seat.leaders_try(60, FAILED)
    assert not seat.team.holds_play()
    seat.lobby(3 * 3600)
    assert not seat.alarms


def test_a_party_that_waits_in_the_lobby_is_not_alone():
    """READY on screen: PLAY is not asked about, so nothing is held past the gap."""
    seat = Seat()
    seat.lobby(AFTER_S - SAME_WAIT_GAP_S - 60)
    seat.lobby(3600, play=False)
    assert not seat.alarms


def test_zero_turns_it_off():
    seat = Seat(after_s=0.0)
    seat.lobby(3 * 3600)
    assert not seat.alarms and not seat.cues


# --- the wiring ------------------------------------------------------------------------

def _build(monkeypatch, account="acct3", team="alpha", live=True, alarms=None, ctrl=None,
           **section):
    cfg = {"teams": {"enabled": True, "names": {"acct1": "One", "acct3": "Three"},
                     "roster": {"alpha": {"leader": "acct1", "member": "acct3"}}, **section},
           "sound": {"manual_cue": "a.mp3"}}
    monkeypatch.setenv("WINGMAN_ACCOUNT", account)
    monkeypatch.setenv("WINGMAN_TEAM", team)
    analyzer = mock.MagicMock()
    analyzer.crops = {name: mock.sentinel.crop for name in teams.CROPS}
    return lobby_errands.build(cfg, analyzer, mock.MagicMock(), ctrl or mock.MagicMock(),
                               threading.Event(), mock.MagicMock(), live,
                               logging.getLogger("test"), alarms=alarms)


def test_a_seated_session_rings_the_operators_cue_and_notes_it(monkeypatch):
    played, alarms = [], []
    monkeypatch.setattr(lobby_errands, "play_cue", lambda path, why: played.append((path, why)))
    errands = _build(monkeypatch, alarms=alarms, alone_alarm_s=0.001)
    errands.holds_play()
    errands.watch(LOBBY)
    threading.Event().wait(0.01)
    errands.watch(LOBBY)
    assert played == [("a.mp3", "a team seat waiting alone")]
    assert [a["team"] for a in alarms] == ["TEAM ALPHA"]


@pytest.mark.parametrize("over", [
    {"team": ""}, {"account": "acct4"}, {"live": False}, {"enabled": False}],
    ids=["a plain make r3 (ADR 256 D13)", "not in the team", "a replay", "teams off"])
def test_a_session_with_no_seat_has_no_alarm(monkeypatch, over):
    errands = _build(monkeypatch, **over)
    assert errands._wait_alarm is None
    errands.watch(LOBBY)


def test_errands_without_an_alarm_are_watched_for_nothing():
    LobbyErrands().watch(LOBBY)


def test_enter_ends_an_errand_under_way_where_it_is(monkeypatch):
    """SAF-001.5: the operator has the lobby, on whatever page the errand was. Both errands
    ask `stop` before every frame, and so before every click."""
    given, build = [], teams.build
    monkeypatch.setattr(teams, "build", lambda *args: (given.append(args[5]), build(*args))[1])
    ctrl = mock.MagicMock()
    for question in ("operator_stop_requested", "finish_round_requested", "lobby_manual_active"):
        getattr(ctrl, question).return_value = False
    errands = _build(monkeypatch, ctrl=ctrl)
    stop, = given
    assert not stop() and not errands.holds_lobby()
    ctrl.lobby_manual_active.return_value = True
    assert stop() and errands.holds_lobby()
