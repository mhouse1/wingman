"""ADR 269: a solo session leaves the party its account is still in from a team's session.

2026-12-25 19:09: a plain `make r3` found acct3 in team alpha's party, its leader's game closed.
READY never led to a match. The fixture is that lobby's PARTY panel (x 1500 to 1920, y 60 to
335 px of screenshot_20261225_190940)."""

import logging
import re
from pathlib import Path

import cv2
import numpy as np
import pytest

from tests.test_teams import _Clock, _crops
from wingman import old_party as op, teams as ta
from wingman.crop_region import CropCoords
from wingman.lobby_errands import LobbyErrands
from wingman.teams import PartnerName

NAMES = {"main": "🄼🄾🄱🄸🅄🅂1", "acct1": "🄼🄾🄱🄸🅄🅂0", "acct2": "🄼🄾🄱🄸🅄🅂2",
         "acct3": "🄼🄾🄱🄸🅄🅂3", "acct4": "Dan"}
LEADER = PartnerName.parse(NAMES["acct1"])
CROPS = {name: CropCoords(0.1, 0.1, 0.2, 0.2) for name in op.CROPS}
X = CropCoords(0.8867, 0.238, 0.9169, 0.263)


class _Game:
    """The lobby as a trip sees it: `party` of ours, PLAY once it is left."""

    def __init__(self, party=(LEADER,), asks=False, x=X, works=True):
        self.party, self.asks, self.x, self.works = list(party), asks, x, works
        self.dialog, self.clicks, self.bands, self.stop = False, [], [], False

    def ocr(self, fn, frame, *args, timeout=None):
        if fn is op.in_party:
            return self.party
        if fn is op.party_size:
            return 1 + len(self.party)
        if fn is op.word_box:
            return CropCoords(0.85, 0.20, 0.91, 0.216)
        assert fn is ta.shows
        return {"PLAY": not self.party and not self.dialog, "LEAVE": self.dialog}[args[1]]

    def find_x(self, frame, band):
        self.bands.append(band)
        return self.x

    def click(self, name, coords=None):
        self.clicks.append((name, coords))
        if name == op.RED_X and self.works:
            self.dialog = self.asks
            if not self.asks:
                self.party = []
        if name == op.LEAVE:
            self.dialog, self.party = False, []

    def trip(self):
        clock = _Clock()
        return op.LeaveParty(CROPS, lambda: "frame", self.ocr, self.click, lambda: self.stop,
                             (LEADER,), self.find_x, sleep_fn=clock.sleep, clock=clock)


# -- the trip ---------------------------------------------------------------------------

def test_the_red_x_under_invite_to_party_leaves():
    game = _Game()
    outcome, why = game.trip().run()
    assert outcome == op.LEFT and LEADER.name in why
    assert game.clicks == [(op.RED_X, X)]
    assert game.bands == [(0.216, pytest.approx(0.286))]


def test_a_leave_dialog_is_confirmed_once():
    game = _Game(asks=True)
    assert game.trip().run()[0] == op.LEFT
    assert [name for name, _ in game.clicks] == [op.RED_X, op.LEAVE]


@pytest.mark.parametrize("game, outcome, says", [
    (_Game(party=()), op.SOLO, "PLAY is on screen"),
    (_Game(x=None), ta.FAILED, "no red X"),
    (_Game(works=False), ta.FAILED, "still in the party"),
])
def test_a_trip_that_leaves_nothing_says_why(game, outcome, says):
    got, why = game.trip().run()
    assert got == outcome and says in why


def test_a_party_with_none_of_ours_is_never_clicked():
    game = _Game()
    real = game.ocr
    game.ocr = lambda fn, *a, **k: [] if fn is op.in_party else real(fn, *a, **k)
    assert game.trip().run()[0] == ta.FAILED and game.clicks == []


def test_a_stop_clicks_nothing():
    game = _Game()
    game.stop = True
    assert game.trip().run()[0] == ta.STOPPED and game.clicks == []


# -- the errand -------------------------------------------------------------------------

def _errand(*reads, enabled=True):
    clock, reads = _Clock(), list(reads)
    errand = op.OldParty(enabled, lambda: reads.pop(0) if len(reads) > 1 else reads[0], clock)
    return errand, clock


@pytest.mark.parametrize("button", ["READY", "UNREADY"])
def test_a_party_of_ours_holds_the_lobby_and_is_due_to_be_left(button, caplog):
    errand, _ = _errand([LEADER])
    errands = LobbyErrands((errand, lambda: None))
    assert not errands.due(False)                           # nothing read yet
    with caplog.at_level(logging.WARNING, logger="wingman.old_party"):
        assert errands.holds(button) and errands.holds(button)
    assert errands.due(False) and not errands.due(True) and errands.holds_lobby()
    assert caplog.text.count("still in a party with") == 1


def test_play_on_screen_ends_the_look_for_the_session():
    """A party joined later, by an invite accepted or by hand, is wanted."""
    errand, _ = _errand([LEADER])
    assert not errand.holds_play()
    assert not errand.holds_ready() and not errand.due_in_party()


def test_a_friends_party_is_kept_after_three_reads():
    errand, _ = _errand([])
    assert [errand.holds_ready() for _ in range(5)] == [True, True, False, False, False]
    assert not errand.due_in_party() and not errand.holds_lobby()


def test_one_misread_name_does_not_keep_us_in():
    errand, _ = _errand([], [LEADER])
    assert errand.holds_ready() and not errand.due_in_party()
    assert errand.holds_ready() and errand.due_in_party()


def test_a_panel_that_never_reads_lets_ready_go():
    errand, _ = _errand(None)
    held = [errand.holds_ready() for _ in range(ta.MAX_UNREAD + 2)]
    assert held == [True] * (ta.MAX_UNREAD - 1) + [False] * 3


def _run(errand, *outcomes):
    class _Trip:
        def run(self):
            return outcomes[0], "why"
    errand.start(_Trip()).join(5)


def test_a_failed_trip_is_tried_again_and_not_for_ever():
    errand, clock = _errand([LEADER])
    for left in (2, 1, 0):
        assert errand.holds_ready() and errand.due_in_party()
        _run(errand, ta.FAILED)
        assert not errand.due_in_party()
        clock.t += op.RETRY_AFTER_S
        assert errand.due_in_party() == bool(left)
    assert not errand.holds_ready() and not errand.holds_lobby()


@pytest.mark.parametrize("outcome", [op.LEFT, op.SOLO, ta.STOPPED])
def test_a_trip_that_ends_ends_the_look(outcome):
    errand, _ = _errand([LEADER])
    errand.holds_ready()
    _run(errand, outcome)
    assert not errand.holds_ready() and not errand.active()


# -- which sessions ---------------------------------------------------------------------

def _build(monkeypatch, team=None, live=True, names=NAMES, crops=CROPS, game=None):
    monkeypatch.delenv("WINGMAN_TEAM", raising=False)
    if team:
        monkeypatch.setenv("WINGMAN_TEAM", team)
    game = game or _Game()
    return op.build({"teams": {"names": names}}, crops, lambda: "frame", game.ocr, game.click,
                    lambda: False, game.find_x, live, "acct3")


def test_a_solo_session_leaves_and_flies(monkeypatch):
    game = _Game()
    errand, start = _build(monkeypatch, game=game)
    assert errand.holds_ready() and errand.due_in_party()
    start().join(10)
    assert game.clicks == [(op.RED_X, X)] and not errand.holds_ready()


@pytest.mark.parametrize("kw", [{"team": "alpha"}, {"live": False}, {"names": {}},
                                {"names": {"acct3": NAMES["acct3"]}}, {"crops": {}}])
def test_a_team_a_replay_and_a_config_without_our_names_leave_nothing(monkeypatch, kw):
    errand, _ = _build(monkeypatch, **kw)
    assert not errand.holds_ready() and not errand.due_in_party()


def test_our_own_name_is_not_one_to_leave():
    others = op.our_others({"teams": {"names": NAMES}}, "acct3")
    assert {p.name for p in others} == {n for a, n in NAMES.items() if a != "acct3"}


# -- the quick-scan ---------------------------------------------------------------------

def test_a_waiting_lobby_is_held_and_not_taken_for_matchmaking():
    from wingman.analyzer import GameStateAnalyzer

    class _Stub:
        _ask = staticmethod(GameStateAnalyzer._ask)

        def __init__(self, held):
            self.asked, self.events = [], []
            self._lobby_errand_pending = lambda button: self.asked.append(button) or held
            self._last_lobby_play_click_ts = 0.0

        def _note_lobby_button(self, verdict):
            pass

        def _trigger(self, event):
            self.events.append(event)
    for held, events in ((True, []), (False, ["play_clicked"])):
        stub = _Stub(held)
        GameStateAnalyzer._squad_not_ready(stub, "READY", "WAITINGCLICKTOUNREADY")
        assert stub.asked == ["UNREADY"] and stub.events == events
    source = Path("wingman/analyzer.py").read_text(encoding="utf-8")
    assert len(re.findall(r"self\._squad_not_ready\(crop, text\)", source)) == 2


# -- the lobby of 2026-12-25 ------------------------------------------------------------

def _lobby():
    panel = cv2.imread("tests/fixtures/lobby_old_party_panel.png")
    if panel is None:
        pytest.skip("tests/fixtures/lobby_old_party_panel.png not present")
    frame = np.full((1200, 1920, 3), 60, np.uint8)
    frame[60:60 + panel.shape[0], 1500:1920] = panel
    return frame


def test_the_red_x_is_found_in_the_band_under_the_entry():
    from wingman.analyzer import locate_red_x
    x = locate_red_x(_lobby(), X, (0.2158, 0.2158 + op.X_BELOW))
    assert (x.y1 + x.y2) / 2 * 1200 == pytest.approx(300, abs=3)
    solo = np.full((1200, 1920, 3), 60, np.uint8)
    assert locate_red_x(solo, X, (0.2158, 0.2158 + op.X_BELOW)) is None


@pytest.mark.slow
def test_the_old_party_is_read_off_the_real_panel():
    easyocr = pytest.importorskip("easyocr")
    reader, frame = easyocr.Reader(["en"], gpu=False, verbose=False), _lobby()
    panel = _crops()[ta.PARTY_PANEL]
    ours = op.our_others({"teams": {"names": NAMES}}, "acct3")
    assert op.in_party(reader, frame, panel, ours) == [LEADER]
    entry = op.word_box(reader, frame, panel, "INVITE TO PARTY")
    assert entry.y2 * 1200 == pytest.approx(259, abs=4)
