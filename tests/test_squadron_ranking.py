"""ADR 166: the squadron leaderboard, read in the lobby between rounds."""

import logging
import threading
from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
import yaml

from wingman import squadron_ranking as sr
from wingman.config_schema import schema_default, validate_config
from wingman.crop_region import CropCoords
from wingman.lobby_errands import LobbyErrands
from wingman.squadron_ranking import (Navigation, RowRead, SquadronRanking, SquadronReading,
                                      parse_count, read_row)

MAIN_SRC = Path("wingman/main.py").read_text(encoding="utf-8")
ANALYZER_SRC = Path("wingman/analyzer.py").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def last_read(tmp_path, monkeypatch):
    """Where the day of the last reading is kept: never the operator's own file."""
    path = tmp_path / "squadron_ranking.json"
    monkeypatch.setattr(sr, "LAST_READ_FILE", str(path))
    return path


# -- parsing ----------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("659", 659), ("358,032", 358032), ("358,,032", 358032), ("358.032", 358032),
    ("17,366", 17366), ("1,295,121", 1295121), ("0", 0), ("6O9", 609),
    ("358,32", None),       # a group of two: a box lost
    ("35,8,032", None),     # a stray box between the groups
    ("659,", None), (",659", None), ("", None), ("30/30", None)])
def test_a_count_is_a_number_with_whole_groups(text, expected):
    assert parse_count(text) == expected


# -- one frame's read, on a stand-in reader ----------------------------------------

def _crops():
    """Each crop names itself in its text field, so a stand-in can tell them apart."""
    return {name: CropCoords(0.0, 0.0, 1.0, 1.0, [name]) for name in sr.CROPS}


class _Reader:
    """EasyOCR stand-in: `answers` lists the boxes each successive read returns,
    each (text, left edge)."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.allowlists = []

    def readtext(self, img, detail=1, paragraph=False, workers=0, allowlist=None):
        self.allowlists.append(allowlist)
        boxes = self.answers.pop(0)
        return [([[x, 0], [x + 50, 0], [x + 50, 20], [x, 20]], text, 0.9) for text, x in boxes]


_FRAME = np.zeros((1200, 1920, 3), np.uint8)


def test_the_squadrons_tab_reads_our_row():
    reader = _Reader([("CURRENT TOP SQUADRONS", 0), ("MEMBERS", 400)], [("Mobius Squadron", 0)],
                     [("659", 0)], [("032", 60), ("358,", 0)])
    row = read_row(reader, _FRAME, _crops(), "Mobius Squadron")
    assert row == RowRead(SquadronReading(659, 358032),
                          "CURRENT TOP SQUADRONS MEMBERS", "Mobius Squadron", "659", "358,,032")
    assert reader.allowlists[2:] == ["0123456789,.", "0123456789,."], "digits only for the counts"


def test_the_first_tab_pins_our_player_in_the_same_place_and_does_not_read():
    """TOTAL TROPHIES: our own player's row (17,366, 20,094) sits where the
    squadron's will, with the squadron's name under the player's."""
    reader = _Reader([("CURRENT TOP PLAYERS", 0)])
    assert read_row(reader, _FRAME, _crops(), "Mobius Squadron") == RowRead(
        None, "CURRENT TOP PLAYERS")


def test_another_squadrons_row_does_not_read():
    reader = _Reader([("CURRENT TOP SQUADRONS", 0)], [("Korea Top Gun", 0)])
    assert read_row(reader, _FRAME, _crops(), "Mobius Squadron").reading is None


def test_a_rank_of_zero_is_no_reading():
    reader = _Reader([("CURRENT TOP SQUADRONS", 0)], [("Mobius Squadron", 0)],
                     [("0", 0)], [("358,032", 0)])
    assert read_row(reader, _FRAME, _crops(), "Mobius Squadron").reading is None


# -- the navigation, against a model of the game's screens --------------------------

class _Game:
    """The game's screens and what each click does to them. `ignore` lists
    clicks the game drops; `slow` holds a screen back for that many frames."""

    # (screen, crop clicked) -> next screen
    MOVES = {("lobby", sr.MENU): "menu",
             ("menu", sr.MENU_LEADERBOARDS): "players",
             ("menu", sr.MENU): "lobby",
             ("players", sr.TAB_SQUADRONS): "squadrons",
             ("players", sr.BACK): "lobby",
             ("squadrons", sr.BACK): "lobby"}
    # What each screen shows, crop by crop.
    SHOWS = {"lobby": {sr.PLAY: "PLAY"},
             "menu": {sr.PLAY: "PLAY", sr.MENU_LEADERBOARDS: "LEADERBOARDS"},
             "players": {sr.BOARD_TITLE: "LEADERBOARDS"},
             "squadrons": {sr.BOARD_TITLE: "LEADERBOARDS"},
             "other": {}}
    # Where the open menu shows LEADERBOARDS: the 2026-11-06 layout's box.
    ENTRY = CropCoords(0.823, 0.188, 0.926, 0.213)

    def __init__(self, screen="lobby", ignore=(), slow=None, row=SquadronReading(659, 358032),
                 tab_lag=0):
        self.screen = screen
        self.ignore = set(ignore)
        self.slow = dict(slow or {})
        self.row = row
        self.tab_lag = tab_lag      # frames the old tab's rows stay up after the click
        self.clicks = []
        self.coords = []
        self.pending = None

    def click(self, name, coords=None):
        self.clicks.append(name)
        self.coords.append(coords)
        if name in self.ignore:
            return
        nxt = self.MOVES.get((self.screen, name))
        if nxt is None:
            return
        if self.slow.get(nxt):
            self.pending = [nxt, self.slow[nxt]]
        else:
            self.screen = nxt

    def grab(self):
        if self.pending is not None:
            self.pending[1] -= 1
            if self.pending[1] < 0:
                self.screen, self.pending = self.pending[0], None
        return self.screen

    def ocr(self, fn, frame, *args):
        if fn is sr.shows:
            crop, word = args
            return word in self.SHOWS[frame].get(crop.text[0], "")
        if fn is sr.word_box:
            crop, word = args
            return self.ENTRY if word in self.SHOWS[frame].get(crop.text[0], "") else None
        if fn is sr.read_row:
            if frame == "squadrons" and self.tab_lag <= 0:
                return RowRead(self.row, "CURRENT TOP SQUADRONS")
            self.tab_lag -= 1
            return RowRead(None, "CURRENT TOP PLAYERS")
        raise AssertionError(fn)


def _navigate(game, stop=lambda: False):
    nav = Navigation(_crops(), game.grab, game.ocr, game.click, stop, "Mobius Squadron",
                     step_timeout_s=2.0, sleep_fn=lambda s: None, clock=_Clock())
    return nav.run(), nav


class _Clock:
    """Each call is one poll later: 0.4 s, as POLL_S."""

    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += sr.POLL_S
        return self.t


def test_the_leaderboard_is_read_and_left_by_its_own_back_arrow():
    game = _Game()
    (reading, why), _nav = _navigate(game)
    assert (reading, why) == (SquadronReading(659, 358032), "read")
    assert game.clicks == [sr.MENU, sr.MENU_LEADERBOARDS, sr.TAB_SQUADRONS, sr.BACK]
    assert game.screen == "lobby"


def test_the_menu_entry_is_clicked_where_ocr_found_it():
    """2026-11-06: the menu came up smaller and LEADERBOARDS left the crop's
    middle; a click on the crop's middle would miss it. Only that click moves."""
    game = _Game()
    _navigate(game)
    assert game.coords == [None, _Game.ENTRY, None, None]


def test_a_slow_page_is_waited_for():
    game = _Game(slow={"players": 3})
    (reading, _why), _nav = _navigate(game)
    assert reading == SquadronReading(659, 358032)


def test_the_first_tabs_rows_left_up_after_the_click_are_not_read():
    game = _Game(tab_lag=2)
    (reading, _why), nav = _navigate(game)
    assert reading == SquadronReading(659, 358032)
    assert [row.reading for _f, row in nav.reads][:2] == [None, None]


@pytest.mark.parametrize("screen", ["menu", "other", "players"])
def test_nothing_is_clicked_away_from_the_lobby(screen):
    """The open menu leaves PLAY in view: the lobby check must not take it."""
    game = _Game(screen=screen)
    (reading, why), _nav = _navigate(game)
    assert (reading, why) == (None, "the lobby is not on screen")
    assert game.clicks == []


def test_a_menu_that_does_not_open_is_reported_from_the_lobby():
    game = _Game(ignore={sr.MENU})
    (reading, why), _nav = _navigate(game)
    assert (reading, why) == (None, "the menu did not open")
    assert game.screen == "lobby"


def test_an_open_menu_is_shut_by_its_own_button():
    game = _Game(ignore={sr.MENU_LEADERBOARDS})
    (reading, why), _nav = _navigate(game)
    assert (reading, why) == (None, "the leaderboards did not open")
    assert game.clicks[-1] == sr.MENU and game.screen == "lobby"


def test_rows_that_never_read_alike_are_reported_and_left():
    game = _Game(row=None)
    (reading, why), nav = _navigate(game)
    assert reading is None
    assert why == f"no two of {sr.MAX_READS} frames read alike"
    assert len(nav.reads) == sr.MAX_READS and game.screen == "lobby"


def test_a_back_arrow_that_does_nothing_is_reported():
    game = _Game(ignore={sr.BACK})
    (reading, why), _nav = _navigate(game)
    assert reading == SquadronReading(659, 358032)
    assert why == "read; NOT back in the lobby"
    assert game.clicks.count(sr.BACK) == 3


def test_a_stop_ends_the_navigation_at_once():
    game = _Game()
    stop = threading.Event()
    original = game.click

    def click(name, coords=None):
        original(name, coords)
        if name == sr.MENU_LEADERBOARDS:
            stop.set()
    game.click = click
    (reading, why), _nav = _navigate(game, stop.is_set)
    assert (reading, why) == (None, "stopped before it was done")
    assert game.clicks == [sr.MENU, sr.MENU_LEADERBOARDS]


def test_the_navigation_has_no_way_to_press_escape():
    """ESC on the lobby opens Exit to Desktop: the navigation is given clicks only."""
    src = Path("wingman/squadron_ranking.py").read_text(encoding="utf-8")
    assert "press_escape" not in src and "press(" not in src and "keyboard" not in src


# -- the schedule ------------------------------------------------------------------

QUEUE_AT = "09:38:30"


def _morning(hour, minute, second=0, day=31):
    return datetime(2026, 10, day, hour, minute, second)


def _next_morning(hour, minute, second=0):
    return datetime(2026, 11, 1, hour, minute, second)


class _Steps:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class _Read:
    def run(self):
        return SquadronReading(659, 358046), "read"


class _GaveUp:
    def run(self):
        return None, "the menu did not open"


def test_the_reading_queues_at_the_time_of_day_and_waits_for_a_lobby():
    clock = _Steps(_morning(4, 39))
    schedule = SquadronRanking(True, QUEUE_AT, clock)
    assert not schedule.due() and not schedule.holds_play(), "a new session does not read"
    clock.t = _morning(9, 38, 29)
    assert not schedule.due()
    clock.t = _morning(9, 38, 30)
    assert schedule.due() and schedule.holds_play()
    clock.t = _morning(9, 44, 10)
    assert schedule.due(), "it stays queued while the round in progress ends"


def test_one_reading_a_day():
    """2026-10-31 also read back to back in one lobby, and no round would
    have started: PLAY must go ahead after a reading."""
    clock = _Steps(_morning(9, 38, 30))
    schedule = SquadronRanking(True, QUEUE_AT, _Steps(_morning(4, 39)))
    schedule.now = clock
    schedule.start(_Read(), lambda *a: None).join(5)
    assert not schedule.due() and not schedule.holds_play()
    for later in (_morning(9, 38, 31), _morning(23, 59, 59), _next_morning(9, 38, 29)):
        clock.t = later
        assert not schedule.due()
    clock.t = _next_morning(9, 38, 30)
    assert schedule.due()


def test_a_session_flying_through_the_time_for_days_reads_once_each_day():
    clock = _Steps(_morning(8, 0))
    schedule = SquadronRanking(True, QUEUE_AT, clock)
    reads = []
    for moment in (_morning(9, 0), _morning(9, 40), _morning(9, 50), _next_morning(9, 0),
                   _next_morning(9, 45), _next_morning(9, 55)):
        clock.t = moment
        if schedule.due():
            schedule.start(_Read(), lambda *a: None).join(5)
            reads.append(moment)
    assert reads == [_morning(9, 40), _next_morning(9, 45)]


def test_the_schedule_while_a_navigation_runs():
    schedule = SquadronRanking(True, QUEUE_AT, _Steps(_morning(9, 0)))
    schedule.now = _Steps(_morning(9, 40))
    assert schedule.due() and schedule.holds_play()
    done = threading.Event()

    class _Nav:
        def run(self):
            assert schedule.active() and not schedule.due() and schedule.holds_play()
            return None, "the lobby is not on screen"
    schedule.start(_Nav(), lambda *a: done.set()).join(5)
    assert done.is_set() and not schedule.active()


def test_play_stays_held_from_due_through_the_start_of_the_navigation():
    """2026-10-31: the quick-scan clicked PLAY while a navigation was
    starting. The hold must not drop between due and active."""
    seen = []

    class _Clock:
        """The next day's reading is booked only once the navigation counts as active."""
        armed = False

        def __call__(self):
            if self.armed:
                seen.append(schedule.active())
            return _morning(9, 40)
    clock = _Clock()
    schedule = SquadronRanking(True, QUEUE_AT, _Steps(_morning(9, 0)))
    schedule.now = clock
    release = threading.Event()

    class _Nav:
        def run(self):
            release.wait(5)
            return None, "x"
    assert schedule.holds_play()
    clock.armed = True
    thread = schedule.start(_Nav(), lambda *a: None)
    assert schedule.holds_play()
    release.set()
    thread.join(5)
    assert seen and all(seen), "active before the attempt is booked"


def test_off_is_never_due():
    schedule = SquadronRanking(False, QUEUE_AT, _Steps(_morning(9, 0)))
    schedule.now = _Steps(_morning(9, 40))
    assert not schedule.due() and not schedule.holds_play()


def test_a_navigation_that_raises_still_ends_and_reports():
    schedule = SquadronRanking(True, QUEUE_AT, _Steps(_morning(9, 0)))
    answers = []

    class _Nav:
        def run(self):
            raise RuntimeError("boom")
    schedule.start(_Nav(), lambda reading, why, nav: answers.append((reading, why))).join(5)
    assert answers == [(None, "the navigation failed")] and not schedule.active()


# -- a day's reading, carried between sessions (ADR 170) ---------------------------

class _Left:
    def run(self):
        return None, "stopped before it was done"


class _Raises:
    def run(self):
        raise RuntimeError("boom")


def _session(started, path):
    return SquadronRanking(True, QUEUE_AT, _Steps(started), last_read_file=str(path))


@pytest.mark.parametrize("started", [_morning(9, 38, 30), _morning(9, 42, 57), _morning(23, 59, 59)])
def test_a_session_started_after_the_time_owes_the_day_its_reading(last_read, started):
    """2026-11-01: no session ran at the queue time, the next began 4.5 min later and
    booked the next day's, and the day had no reading."""
    sr.save_last_read(str(last_read), date(2026, 10, 30))
    assert _session(started, last_read).due()


def test_with_no_reading_on_record_the_day_is_owed(last_read):
    assert not last_read.exists()
    assert _session(_morning(20, 0), last_read).due()


def test_a_session_stopped_with_the_reading_queued_leaves_it_to_the_next(last_read):
    stopped = _session(_morning(9, 7, 2), last_read)
    stopped.now = _Steps(_morning(9, 40))
    assert stopped.due()
    assert _session(_morning(9, 41, 14), last_read).due()


def test_a_session_before_the_time_waits_for_it_whatever_was_missed(last_read):
    """A day is a calendar day: yesterday's miss is not read this morning ahead
    of today's time, or today would read twice."""
    sr.save_last_read(str(last_read), date(2026, 10, 20))
    schedule = _session(_morning(5, 31), last_read)
    assert not schedule.due()
    schedule.now = _Steps(_morning(9, 38, 29))
    assert not schedule.due()
    schedule.now = _Steps(_morning(9, 38, 30))
    assert schedule.due()


def test_a_reading_is_saved_so_a_restart_that_day_does_not_read_again(last_read):
    schedule = _session(_morning(9, 40), last_read)
    schedule.start(_Read(), lambda *a: None).join(5)
    assert sr.load_last_read(str(last_read)) == date(2026, 10, 31)
    for restarted in (_morning(9, 41), _morning(23, 59, 59)):
        assert not _session(restarted, last_read).due()
    restart = _session(_next_morning(5, 0), last_read)
    assert not restart.due()
    restart.now = _Steps(_next_morning(9, 38, 30))
    assert restart.due(), "the next day has a reading of its own"


@pytest.mark.parametrize("navigation", [_GaveUp(), _Left(), _Raises()],
                         ids=["gave up", "stopped", "raised"])
def test_a_navigation_that_read_nothing_leaves_the_day_to_the_next_session(last_read, navigation):
    schedule = _session(_morning(9, 40), last_read)
    schedule.start(navigation, lambda *a: None).join(5)
    assert not last_read.exists()
    assert _session(_morning(11, 0), last_read).due()


def test_a_navigation_over_midnight_counts_for_the_day_it_started(last_read):
    clock = _Steps(_morning(23, 59, 58))
    schedule = SquadronRanking(True, QUEUE_AT, clock, last_read_file=str(last_read))

    class _Nav:
        def run(self):
            clock.t = _next_morning(0, 0, 5)
            return SquadronReading(659, 358046), "read"
    schedule.start(_Nav(), lambda *a: None).join(5)
    assert sr.load_last_read(str(last_read)) == date(2026, 10, 31)
    assert _session(_next_morning(9, 38, 30), last_read).due()


def test_the_reading_is_booked_before_its_day_is_saved(last_read):
    """The other way round, a session killed between the two would lose the
    reading and stop the next session from taking it."""
    saved_when_booked = []
    schedule = _session(_morning(9, 40), last_read)
    schedule.start(_Read(), lambda *a: saved_when_booked.append(last_read.exists())).join(5)
    assert saved_when_booked == [False] and last_read.exists()


@pytest.mark.parametrize("text", ["", "not json", "[]", "{}", '{"last_read": 5}',
                                  '{"last_read": "yesterday"}'])
def test_a_damaged_file_reads_as_no_reading(last_read, text, caplog):
    last_read.write_text(text, encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert sr.load_last_read(str(last_read)) is None
    assert "could not read" in caplog.text


def test_a_file_that_cannot_be_saved_does_not_lose_the_reading(tmp_path, caplog):
    blocked = tmp_path / "a_file"
    blocked.write_text("", encoding="utf-8")
    answers = []
    schedule = _session(_morning(9, 40), blocked / "squadron_ranking.json")
    with caplog.at_level(logging.WARNING):
        schedule.start(_Read(), lambda reading, why, nav: answers.append(reading)).join(5)
    assert answers == [SquadronReading(659, 358046)]
    assert "could not save" in caplog.text


# -- trying again after a navigation that read nothing (ADR 170) -------------------

def _fail(schedule, tries):
    for _ in range(tries):
        assert schedule.due()
        schedule.start(_GaveUp(), lambda *a: None).join(5)


def test_a_failed_navigation_is_tried_again_in_the_same_lobby_with_play_held(caplog):
    schedule = SquadronRanking(True, QUEUE_AT, _Steps(_morning(9, 40)))
    with caplog.at_level(logging.INFO):
        _fail(schedule, 1)
    assert schedule.due() and schedule.holds_play()
    assert f"try 1 of {sr.MAX_TRIES} did not read; due again now" in caplog.text


def test_a_click_the_game_dropped_is_made_good_by_the_next_try(last_read):
    """2026-11-01: the click on LEADERBOARDS did nothing, the navigation
    shut the menu and gave up, and PLAY went a second later. The same account
    read 82 s later."""
    game = _Game(ignore={sr.MENU_LEADERBOARDS})
    answers = []
    schedule = _session(_morning(11, 2, 55), last_read)

    def _try():
        navigation = Navigation(_crops(), game.grab, game.ocr, game.click, lambda: False,
                                "Mobius Squadron", step_timeout_s=2.0,
                                sleep_fn=lambda s: None, clock=_Clock())
        schedule.start(navigation, lambda reading, why, nav: answers.append(
            (reading, why))).join(5)
    _try()
    assert answers == [(None, "the leaderboards did not open")]
    assert game.screen == "lobby" and schedule.due() and not last_read.exists()
    game.ignore.clear()
    _try()
    assert answers[-1] == (SquadronReading(659, 358032), "read")
    assert not schedule.due() and last_read.exists()


def test_a_finished_navigation_never_looks_due():
    """The next queue is set before the navigation stops counting as active. The
    other way round, the main loop could find a reading already taken still due
    in the gap, and start a second navigation."""
    schedule = SquadronRanking(True, QUEUE_AT, _Steps(_morning(9, 40)))
    due_when_cleared = []

    class _Active(threading.Event):
        def clear(self):
            due_when_cleared.append(schedule.now() >= schedule.next_queue)
            super().clear()
    schedule._active = _Active()
    schedule.start(_Read(), lambda *a: None).join(5)
    assert due_when_cleared == [False]


def test_after_a_lobbys_tries_play_goes_ahead_and_a_later_lobby_tries_again():
    clock = _Steps(_morning(9, 40))
    schedule = SquadronRanking(True, QUEUE_AT, clock)
    _fail(schedule, sr.TRIES_PER_LOBBY)
    assert not schedule.due() and not schedule.holds_play(), "the round is not held up"
    clock.t += timedelta(seconds=sr.RETRY_AFTER_S - 1)
    assert not schedule.due()
    clock.t += timedelta(seconds=1)
    assert schedule.due()


def test_a_try_that_reads_ends_the_day():
    clock = _Steps(_morning(9, 40))
    schedule = SquadronRanking(True, QUEUE_AT, clock)
    _fail(schedule, 2)
    schedule.start(_Read(), lambda *a: None).join(5)
    assert not schedule.due()
    clock.t = _next_morning(9, 38, 30)
    assert schedule.due()


def test_a_session_stops_at_the_last_try_and_the_day_stays_owed(last_read, caplog):
    """A route a game update broke must not cost every round of a long session."""
    clock = _Steps(_morning(9, 40))
    schedule = SquadronRanking(True, QUEUE_AT, clock, last_read_file=str(last_read))
    with caplog.at_level(logging.INFO):
        for _ in range(sr.MAX_TRIES):
            _fail(schedule, 1)
            clock.t += timedelta(seconds=sr.RETRY_AFTER_S)
    assert f"try {sr.MAX_TRIES} of {sr.MAX_TRIES} did not read; next at" in caplog.text
    clock.t = _morning(23, 59, 59)
    assert not schedule.due() and not schedule.holds_play()
    assert _session(_morning(11, 0), last_read).due(), "a new session starts its count again"
    clock.t = _next_morning(9, 38, 30)
    _fail(schedule, 1)
    assert schedule.due(), "the next day has its own tries"


# -- the analyzer's holds ----------------------------------------------------------

class _FakeAnalyzer:
    def __init__(self):
        from wingman.analyzer import GameStateAnalyzer
        self._lobby_errand_active = None
        self._lobby_errand_pending = None
        self._play_seen_ts = 0.0
        for name in ("set_lobby_errand", "lobby_errand_active", "play_seen_within"):
            setattr(self, name, getattr(GameStateAnalyzer, name).__get__(self))
        self._ask = GameStateAnalyzer._ask


def test_the_errand_predicates_fail_open():
    a = _FakeAnalyzer()
    assert a.lobby_errand_active() is False

    def boom():
        raise RuntimeError("predicate exploded")
    a.set_lobby_errand(boom, boom)
    assert a.lobby_errand_active() is False
    a.set_lobby_errand(lambda: True, lambda: False)
    assert a.lobby_errand_active() is True


def test_the_quick_scan_holds_its_whole_lobby_cycle_while_the_errand_runs():
    """No click, dismissal or stall count while wingman is on the leaderboard: the
    hold sits before the lobby crops are even submitted."""
    hold = ANALYZER_SRC.index("if state == GameState.GAME_LOBBY and self.lobby_errand_active():")
    assert hold < ANALYZER_SRC.index("lobby_futures[crop] = executor.submit(", hold - 20000)
    branch = ANALYZER_SRC[hold:ANALYZER_SRC.index("continue", hold)]
    assert "lobby_stall_since = 0.0" in branch


def test_a_due_reading_holds_play_but_not_ready(tmp_path):
    schedule = _session(_morning(9, 40), tmp_path / "last_read")
    errands = LobbyErrands((schedule, None))
    assert errands.holds("PLAY") and not errands.holds("READY")
    guard = ANALYZER_SRC.index('elif self._ask(self._lobby_errand_pending, "lobby errand", crop):')
    branch = ANALYZER_SRC[guard:ANALYZER_SRC.index("\n                        elif", guard + 10)]
    assert "handled = True" in branch
    assert "LOBBY_PLAY_CLICK" not in branch and "play_clicked" not in branch
    # ADR 267: a READY held for a missing seat is no squad to leave by the red X.
    assert "self._squad_lobby_since = 0.0" in branch


def test_the_errand_hold_is_told_which_button_shows():
    a, asked = _FakeAnalyzer(), []
    a.set_lobby_errand(lambda: False, lambda button: asked.append(button) or button == "READY")
    assert a._ask(a._lobby_errand_pending, "lobby errand", "READY")
    assert not a._ask(a._lobby_errand_pending, "lobby errand", "PLAY")
    assert asked == ["READY", "PLAY"]


def test_play_and_ready_are_not_clicked_once_a_navigation_runs():
    """The hold at the top of the cycle is not enough: a navigation can start
    while the cycle's OCR is out (2026-10-31)."""
    guard = ANALYZER_SRC.index("                        elif self.lobby_errand_active():")
    click = ANALYZER_SRC.index("self.emit(GameEvent.LOBBY_PLAY_CLICK, crop, frame)", guard)
    branch = ANALYZER_SRC[guard:ANALYZER_SRC.index("\n                        elif", guard + 10)]
    assert guard < click and "handled = True" in branch


def test_main_holds_play_while_due_or_running():
    assert "pending=lambda button: (errands.holds(button) and" in MAIN_SRC


def test_the_escape_loop_and_the_deferred_exit_wait_for_the_errand():
    loop = MAIN_SRC.index("def _lobby_escape_loop(")
    assert MAIN_SRC.index("if errands.holds_lobby():", loop) < MAIN_SRC.index(
        "ctrl.press_escape(", loop)
    assert "or _settling or errands.delays_stop(" in MAIN_SRC       # ADR 270
    safe = MAIN_SRC.index("_safe = (analyzer.game_state == GameState.GAME_LOBBY")
    assert "and not errands.active()" in MAIN_SRC[safe:safe + 300]   # the guards' safe point


# -- booking a navigation's answer -------------------------------------------------

class _Nav:
    def __init__(self, reads, last_frame="last"):
        self.reads = reads
        self.last_frame = last_frame


def test_a_reading_is_logged_booked_and_its_frame_kept(caplog):
    from wingman.lobby_errands import note_squadron_ranking as _note_squadron_ranking
    booked, saved = [], []
    nav = _Nav([("f1", RowRead(SquadronReading(659, 358032), "h")),
                ("f2", RowRead(SquadronReading(659, 358032), "h"))])
    with caplog.at_level(logging.INFO):
        _note_squadron_ranking(SquadronReading(659, 358032), "read", nav, logging.getLogger("t"),
                               lambda r, ts: booked.append(r),
                               lambda f, n: saved.append((f, n)), stamp="S")
    assert "SQUADRON RANKING: rank 659, trophies 358,032" in caplog.text
    assert booked == [SquadronReading(659, 358032)]
    assert saved == [("f2", "S_read-659-358032")]


def test_a_navigation_that_gave_up_says_why_and_keeps_its_last_frame(caplog):
    from wingman.lobby_errands import note_squadron_ranking as _note_squadron_ranking
    booked, saved = [], []
    with caplog.at_level(logging.INFO):
        _note_squadron_ranking(None, "the menu did not open; NOT back in the lobby", _Nav([]),
                               logging.getLogger("t"), lambda r, ts: booked.append(r),
                               lambda f, n: saved.append((f, n)), stamp="S")
    assert "SQUADRON RANKING: not read — the menu did not open" in caplog.text
    assert "not back in the lobby after the leaderboard" in caplog.text
    assert booked == [] and saved == [("last", "S_unread")]


def test_the_stats_file_keeps_each_reading_and_the_summary_the_last(tmp_path):
    from wingman.mission_stats import MissionStatsTracker, squadron_ranking_lines
    tracker = MissionStatsTracker(version="t", output_dir=str(tmp_path))
    tracker.record_squadron_ranking(SquadronReading(660, 357000), 100.0)
    tracker.record_squadron_ranking(SquadronReading(659, 358032), 200.0)
    summary = tracker.finalize(run_id="20261031_020000_acct1")
    assert summary["squadron_rankings"] == [{"ts": 100.0, "rank": 660, "trophies": 357000},
                                            {"ts": 200.0, "rank": 659, "trophies": 358032}]
    assert squadron_ranking_lines(summary["squadron_rankings"]) == [
        "Squadron ranking  : rank 659, trophies 358,032  (last of 2 reading(s); ADR 166)"]
    assert squadron_ranking_lines([]) == []


# -- the shipped config --------------------------------------------------------------

def test_every_crop_the_navigation_uses_is_calibrated_and_it_ships_off():
    cfg = yaml.safe_load(Path("wingman/config.yaml").read_text(encoding="utf-8"))
    assert set(sr.CROPS) <= set(cfg["crops"])
    assert cfg["squadron_ranking"]["enabled"] is False


def _schedule_from(section, live=True):
    from wingman.lobby_errands import squadron_schedule as _squadron_ranking
    analyzer = SimpleNamespace(crops=dict.fromkeys(sr.CROPS))
    return _squadron_ranking({"squadron_ranking": section}, analyzer, live, logging.getLogger("t"))


def test_the_queue_time_ships_at_the_operators_time_and_is_a_string():
    """Unquoted, YAML takes a time from 10:00:00 up for a number, and the schema
    then refuses it."""
    cfg = yaml.safe_load(Path("wingman/config.yaml").read_text(encoding="utf-8"))
    assert cfg["squadron_ranking"]["queue_at"] == "09:38:30"
    assert validate_config(cfg) == []
    assert schema_default("squadron_ranking.queue_at") == "09:38:30"
    assert _schedule_from({"enabled": True}).queue_at == time(9, 38, 30)


def test_the_schedule_takes_its_time_from_the_config_and_runs_live_only():
    assert _schedule_from({"enabled": True, "queue_at": "10:05:00"}).queue_at == time(10, 5)
    assert _schedule_from({"enabled": True}).enabled is True
    assert _schedule_from({"enabled": True}, live=False).enabled is False
    assert _schedule_from({"enabled": False}).enabled is False


def test_main_keeps_the_day_in_the_file_and_says_when_it_is_owed(last_read, caplog):
    with caplog.at_level(logging.INFO):
        schedule = _schedule_from({"enabled": True, "queue_at": "00:00:00"})
    assert schedule.last_read_file == str(last_read) and schedule.due()
    assert "today's reading is still owed" in caplog.text
    assert "next reading queues at" not in caplog.text


def test_main_says_when_the_next_one_queues_once_today_is_read(last_read, caplog):
    sr.save_last_read(str(last_read), date.today())
    with caplog.at_level(logging.INFO):
        schedule = _schedule_from({"enabled": True, "queue_at": "00:00:00"})
    assert not schedule.due()
    assert "next reading queues at" in caplog.text


def test_a_queue_time_that_is_no_time_of_day_stops_the_start():
    with pytest.raises(ValueError):
        _schedule_from({"enabled": True, "queue_at": "9:99"})


def test_every_min_is_gone_so_a_stale_override_is_refused():
    assert any("every_min" in problem
               for problem in validate_config({"squadron_ranking": {"every_min": 0}}))


# -- real OCR on the operator's screenshots (2026-10-31) -----------------------------

_CORPUS = Path(__file__).parent / "fixtures" / "squadron_ranking"


def _config_crops():
    crops = yaml.safe_load(Path("wingman/config.yaml").read_text(encoding="utf-8"))["crops"]
    return {name: CropCoords(*crops[name]["coords"][0], *crops[name]["coords"][1])
            for name in sr.CROPS}


def _load(name, size=(1200, 1920)):
    path = _CORPUS / name
    if not path.exists():
        pytest.skip(f"{path} not present")
    frame = cv2.imread(str(path))
    h, w = size
    return frame if w == frame.shape[1] else cv2.resize(frame, (w, h), interpolation=cv2.INTER_AREA)


@pytest.fixture(scope="module")
def reader():
    easyocr = pytest.importorskip("easyocr")
    return easyocr.Reader(["en"], gpu=False, verbose=False)


# Enumerated, not globbed: each screen and what the navigation must make of it.
_SCREENS = [
    # (file, in the lobby, the menu open, the leaderboard up, the reading)
    ("lobby.png", True, False, False, None),
    ("menu.png", False, True, False, None),
    # 2026-11-06: the menu drawn smaller, on another account; every reading failed.
    ("lobby_2026-11-06.png", True, False, False, None),
    ("menu_2026-11-06.png", False, True, False, None),
    ("total_trophies.png", False, False, True, None),
    ("squadrons_659_358032.png", False, False, True, SquadronReading(659, 358032)),
]


@pytest.mark.slow
@pytest.mark.parametrize("name, lobby, menu, board, reading", _SCREENS)
def test_the_screens_read_as_labelled(reader, name, lobby, menu, board, reading):
    crops, frame = _config_crops(), _load(name)
    on = {crop: sr.shows(reader, frame, crops[crop], word) for crop, word in (
        (sr.PLAY, "PLAY"), (sr.MENU_LEADERBOARDS, "LEADERBOARDS"),
        (sr.BOARD_TITLE, "LEADERBOARDS"))}
    assert (on[sr.PLAY] and not on[sr.MENU_LEADERBOARDS]) == lobby
    assert on[sr.MENU_LEADERBOARDS] == menu
    assert on[sr.BOARD_TITLE] == board
    assert read_row(reader, frame, crops, "Mobius Squadron").reading == reading


@pytest.mark.slow
@pytest.mark.parametrize("name, word_px", [
    # LEADERBOARDS in the menu, in pixels of the 1920x1200 frame, read by eye.
    ("menu.png", (1448, 320, 1720, 355)),
    ("menu_2026-11-06.png", (1583, 228, 1773, 252))])
def test_the_menu_entry_box_lands_on_the_word(reader, name, word_px):
    box = sr.word_box(reader, _load(name), _config_crops()[sr.MENU_LEADERBOARDS], "LEADERBOARDS")
    assert box is not None
    cx, cy = (box.x1 + box.x2) / 2 * 1920, (box.y1 + box.y2) / 2 * 1200
    x1, y1, x2, y2 = word_px
    assert x1 < cx < x2 and y1 < cy < y2


@pytest.mark.slow
def test_a_half_size_frame_reads_too(reader):
    frame = _load("squadrons_659_358032.png", (600, 960))
    assert read_row(reader, frame, _config_crops(), "Mobius Squadron").reading == \
        SquadronReading(659, 358032)
