"""ADR 270: a stop asked for in matchmaking leaves the queue before it closes the game."""

import threading
import types
from pathlib import Path

import cv2
import numpy as np
import pytest

from wingman import leave_queue as lq
from wingman.lobby_errands import LobbyErrands
from wingman.state import GameState as S

FIXTURES = Path(__file__).parent / "fixtures"
TICK_S = 1.5


@pytest.mark.parametrize("text, button", [
    ("CANCEL", "CANCEL"), ("PLAY", "PLAY"), ("READY", "READY"),
    ("WAITINGCLICKTOUNREADY", "UNREADY"), ("UNREADY", "UNREADY"),
    ("WAITINGCLICKTOREADY", "UNREADY"),        # its UN misread must not make it READY
    ("GOODLUCK", None), ("", None), (None, None),
])
def test_what_the_button_says(text, button):
    assert lq.button_in(text) == button


@pytest.mark.slow
@pytest.mark.parametrize("picture, button", [
    ("lobby_button_cancel_br.png", "CANCEL"),       # searching for a match
    ("lobby_button_unready_br.png", "UNREADY"),     # 2026-12-25 19:09, WAITING CLICK TO UNREADY
    ("lobby_button_play_br.png", "PLAY"),
    ("lobby_ready_squad_br.png", "READY"),
])
def test_the_games_own_buttons_read(picture, button):
    """The bottom right 560x240 of 1920x1200 screens, in the shipped READY crop."""
    import yaml
    from constants import CONFIG_PATH
    from wingman.crop_region import load_crops
    cut = cv2.imread(str(FIXTURES / picture))
    frame = np.zeros((1200, 1920, 3), dtype=np.uint8)
    frame[1200 - cut.shape[0]:, 1920 - cut.shape[1]:] = cut
    crop = load_crops(yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))["crops"])[
        lq.BUTTON_CROP]
    assert lq.read_button(None, frame, crop) == button


class _Now:
    """threading.Thread that has finished by the time start() returns."""

    def __init__(self, target, **_kw):
        self.start = target

    def is_alive(self):
        return False


class _Game:
    """A lobby whose button changes when it is clicked, and the main loop asking every tick."""

    AFTER_CLICK = {"CANCEL": "PLAY", "UNREADY": "READY", "PLAY": "CANCEL", "READY": "UNREADY"}

    def __init__(self, monkeypatch, button, *, clicks_work=True):
        monkeypatch.setattr(lq.threading, "Thread", _Now)
        self.now, self.button, self.clicks_work = 100.0, button, clicks_work
        self.clicks, self.wanted, self.operator = [], True, False
        self.exit = lq.QueueExit(lambda: self.button, self._click, lambda: self.wanted,
                                 lambda: self.operator, clock=lambda: self.now)

    def _click(self, button):
        self.clicks.append(button)
        if self.clicks_work:
            self.button = self.AFTER_CLICK[self.button]

    def closes_within(self, state, seconds):
        """Seconds until the stop goes ahead, or None."""
        start = self.now
        while self.now - start <= seconds:
            if not self.exit.holds(state):
                return self.now - start
            self.now += TICK_S
        return None


@pytest.mark.parametrize("state", [S.GAME_WAITING, S.GAME_STARTING, S.GAME_STARTING_STALLED])
@pytest.mark.parametrize("button, after", [("CANCEL", "PLAY"), ("UNREADY", "READY")])
def test_a_stop_in_matchmaking_leaves_the_queue_first(monkeypatch, state, button, after):
    """2026-12-25 21:02:25: Finish round ten seconds after PLAY closed the game with R4 queued."""
    game = _Game(monkeypatch, button)
    took = game.closes_within(state, 30)
    assert game.clicks == [button] and game.button == after, "clicked once, and never back in"
    assert took is not None and lq.STEADY_S <= took <= 8
    assert game.exit.left_a_queue


@pytest.mark.parametrize("state", [S.GAME_LOBBY, S.GAME_UNKNOWN])
@pytest.mark.parametrize("button", ["PLAY", "READY", None])
def test_a_stop_in_the_lobby_costs_one_tick_and_no_click(monkeypatch, state, button):
    game = _Game(monkeypatch, button)
    assert game.closes_within(state, 30) == TICK_S
    assert game.clicks == [] and not game.exit.left_a_queue


def test_a_queue_the_fsm_does_not_know_of_is_left_too(monkeypatch):
    game = _Game(monkeypatch, "CANCEL")
    assert game.closes_within(S.GAME_LOBBY, 30) >= lq.STEADY_S
    assert game.clicks == ["CANCEL"]


def test_a_play_clicked_just_before_the_stop_still_shows_play(monkeypatch):
    """PLAY went out at 21:02:14.6 and CANCEL first read at 16.9."""
    game = _Game(monkeypatch, "PLAY")
    assert game.exit.holds(S.GAME_WAITING)
    game.now += TICK_S
    assert game.exit.holds(S.GAME_WAITING), "PLAY on screen is not yet out of the queue"
    game.button = "CANCEL"
    game.now += TICK_S
    assert game.closes_within(S.GAME_WAITING, 30) is not None
    assert game.clicks == ["CANCEL"] and game.button == "PLAY"


def test_a_play_clicked_while_the_stop_looks_at_the_lobby(monkeypatch):
    """The quick-scan can be past its own check for a stop when the stop is asked for."""
    game = _Game(monkeypatch, "PLAY")
    assert game.exit.holds(S.GAME_LOBBY)
    game.now += TICK_S
    game.button = "CANCEL"
    assert game.closes_within(S.GAME_WAITING, 30) is not None
    assert game.clicks == ["CANCEL"]


@pytest.mark.parametrize("button", ["CANCEL", None])
def test_a_match_already_found_is_flown(monkeypatch, caplog, button):
    """No lobby button any more, before the stop or as CANCEL is clicked. The stop waits for the
    battle, where the main loop's own rule takes over, and after it one look is enough."""
    game = _Game(monkeypatch, button, clicks_work=False)
    with caplog.at_level("INFO", logger=lq.logger.name):
        assert game.exit.holds(S.GAME_STARTING)
        game.button = None
        assert game.closes_within(S.GAME_STARTING, 120) is None
    assert sum("the match has been found" in r.message for r in caplog.records) == 1
    game.now += 280.0                   # the round, in which nobody asks
    game.button = "PLAY"
    assert game.closes_within(S.GAME_LOBBY, 30) == TICK_S


def test_a_click_that_does_nothing_is_tried_again_and_not_for_ever(monkeypatch, caplog):
    game = _Game(monkeypatch, "CANCEL", clicks_work=False)
    with caplog.at_level("WARNING", logger=lq.logger.name):
        took = game.closes_within(S.GAME_STARTING, 2 * lq.GIVE_UP_S)
    assert lq.GIVE_UP_S <= took <= lq.GIVE_UP_S + 2 * TICK_S
    assert 30 < len(game.clicks) <= lq.GIVE_UP_S / lq.CLICK_AGAIN_S + 1
    assert "may be put in a match" in caplog.text and not game.exit.left_a_queue


def test_nothing_is_clicked_while_the_operator_holds_the_lobby(monkeypatch):
    """SAF-001.5. The queue is theirs until they give the lobby back."""
    game = _Game(monkeypatch, "CANCEL")
    game.operator = True
    assert game.closes_within(S.GAME_STARTING, 2 * lq.GIVE_UP_S) is None
    assert game.clicks == []
    game.operator = False
    assert game.closes_within(S.GAME_STARTING, 30) is not None
    assert game.clicks == ["CANCEL"]


def test_a_stop_taken_back_during_the_look_clicks_nothing(monkeypatch):
    game = _Game(monkeypatch, "CANCEL")
    game.wanted = False
    assert game.exit.holds(S.GAME_STARTING)
    assert game.clicks == []


def test_a_read_that_fails_does_not_end_the_stop_or_the_loop(monkeypatch):
    game = _Game(monkeypatch, "CANCEL")
    game.exit._read = lambda: 1 / 0
    assert game.closes_within(S.GAME_STARTING, 60) is None
    assert game.closes_within(S.GAME_STARTING, lq.GIVE_UP_S) is not None


def test_the_main_loop_never_waits_for_the_look():
    reading, go = threading.Event(), threading.Event()

    def read():
        reading.set()
        go.wait(5)
        return "PLAY"

    queue = lq.QueueExit(read, lambda _b: None, lambda: True, lambda: False)
    try:
        assert queue.holds(S.GAME_LOBBY) and reading.wait(5)
        assert queue.holds(S.GAME_LOBBY), "still looking"
    finally:
        go.set()
    queue._thread.join(5)
    assert not queue.holds(S.GAME_LOBBY)


# -- what the main loop asks --------------------------------------------------------------------

class _Errand:
    def __init__(self, active):
        self.active = lambda: active


@pytest.mark.parametrize("state, told", [(S.GAME_STARTING, 1), (S.GAME_LOBBY, 0)])
def test_the_stop_goes_ahead_from_the_lobby(monkeypatch, state, told):
    """The FSM is put back in the lobby, so the shutdown does not report a stalled start."""
    game, lobby = _Game(monkeypatch, "CANCEL"), []
    errands = LobbyErrands((_Errand(False), None), queue_exit=game.exit,
                           to_lobby=lambda: lobby.append(True))
    for _ in range(10):
        if not errands.delays_stop(state):
            break
        assert lobby == []
        game.now += TICK_S
    else:
        pytest.fail("the stop never went ahead")
    assert len(lobby) == told


def test_a_running_errand_delays_the_stop_before_anything_is_clicked(monkeypatch):
    game = _Game(monkeypatch, "CANCEL")
    errands = LobbyErrands((_Errand(True), None), queue_exit=game.exit)
    assert errands.delays_stop(S.GAME_STARTING) and game.clicks == []


def test_a_run_with_no_game_behind_it_stops_as_before():
    assert lq.build(None, None, None, None, live=False) is None
    assert not LobbyErrands().delays_stop(S.GAME_STARTING)


def test_build_reads_and_clicks_the_whole_button():
    crop, seen = (0.84, 0.89, 0.94, 0.94), []
    analyzer = types.SimpleNamespace(
        crops={"READY": crop}, run_ocr=lambda fn, frame, where: seen.append((fn, frame, where)))
    ctrl = types.SimpleNamespace(finish_round_requested=lambda: True,
                                 lobby_manual_active=lambda: False)
    cap = types.SimpleNamespace(grab_from_thread=lambda: "a frame")
    clicked = []
    queue = lq.build(analyzer, cap, ctrl, lambda name, coords: clicked.append((name, coords)), True)
    assert queue._read() is None and seen == [(lq.read_button, "a frame", crop)]
    queue._click("CANCEL")
    assert clicked == [("CANCEL", crop)]
    assert lq.build(types.SimpleNamespace(crops={}), cap, ctrl, None, True) is None


def test_the_main_loop_asks_last():
    source = Path("wingman/main.py").read_text(encoding="utf-8")
    rule = source[source.index("if ctrl.finish_round_requested() and not (_in_round"):]
    rule = rule[:rule.index("logger.warning")]
    assert "".join(rule.split()).endswith("orerrands.delays_stop(analyzer.game_state)):")


@pytest.mark.parametrize("asked", ["finish_round_requested", "lobby_manual_active", None])
def test_the_waiting_state_does_not_click_play_again_under_a_stop(monkeypatch, asked):
    """GAME_WAITING clicks a PLAY it finds after 10 s, which would queue the account again."""
    from unittest.mock import MagicMock

    from wingman import lobby_errands, tick_handlers
    clicks = []
    analyzer = MagicMock(crops={"PLAY": (0, 0, 1, 1)})
    analyzer.join_refused_recently.return_value = False
    analyzer.scan_region_for_cancel.return_value = False
    analyzer.scan_region_for_play_button.return_value = "PLAY"
    analyzer.squad_leave_pending.return_value = False
    ctrl = MagicMock()
    for question in ("finish_round_requested", "lobby_manual_active", "operator_stop_requested"):
        getattr(ctrl, question).return_value = question == asked
    ctrl.click_crop.side_effect = lambda *_a, **kw: clicks.append(kw["region_name"])
    errands = lobby_errands.build({}, analyzer, MagicMock(), ctrl, threading.Event(), MagicMock(),
                                  False, MagicMock())
    handler = tick_handlers.WaitingFallbackHandler(
        analyzer, ctrl, {"waiting_fallback_enabled": False}, lobby_manual=errands.leaves_play)
    now = [1000.0]
    monkeypatch.setattr(tick_handlers.time, "time", lambda: now[0])
    handler.on_state_change(S.GAME_WAITING)
    for _ in range(10):
        now[0] += TICK_S
        handler.tick(None, S.GAME_WAITING)
    assert clicks == ([] if asked else ["PLAY"])
