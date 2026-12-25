import logging
import threading
from types import SimpleNamespace

import pytest

from wingman.main import (FINAL_CONTINUE_MAX_CLICKS, FINAL_CONTINUE_RECLICK_S,
                          GAME_END_B_HARD_LIMIT_S, GAME_END_B_STALL_S, GAME_END_MAX_CLICKS,
                          LOBBY_WAIT_S, PROMPT_RECLICK_MAX, PROMPT_RECLICK_S,
                          REVEAL_ALL_MAX_CLICKS, REVEAL_SECOND_CLICK_S, SUMMARY_EMPTY_READS,
                          TAP_HERE_MAX_CLICKS, _click_through_game_end, _game_end_b_overdue,
                          _OneAtATime)
from wingman.round_performance import MAX_READS, PanelRead, RoundPerformance


class _FakeController:
    """Records each click, with the time on `clock` when it went out."""

    def __init__(self, clock=None):
        self.calls = []
        self.second_click = threading.Event()
        self.clock = clock
        self.held = lambda: False       # lobby manual (SAF-001.5)

    def lobby_manual_active(self):
        return self.held()

    def click_crop(self, coords, block=False, count=1, region_name=None,
                   detach_pointer=False):
        if len(self.calls) == 1:
            self.second_click.set()
        self.calls.append(
            {
                "coords": coords,
                "block": block,
                "count": count,
                "region_name": region_name,
                "detach_pointer": detach_pointer,
                "t": None if self.clock is None else self.clock.now,
            }
        )


def _analyzer(prompt_reads=(), continue_showing=False, events=None, after=None):
    """An analyzer whose prompt re-reads return `prompt_reads` in order, then
    False. After the pages each frame shows CONTINUE while `continue_showing`
    says so (True: one frame; a list: its reads in order), then the lobby.
    `after` instead lists what each read after the pages shows, then the lobby;
    None is a read that failed. `events` collects FSM triggers; `offered` the
    frames handed to the lobby scan, each with the triggers fired by then."""
    reads = list(prompt_reads)
    if after is None:
        shows = [True] if continue_showing is True else list(continue_showing or [])
        after = [{"FINAL_CONTINUE"} if shown else {"PLAY"} for shown in shows]
    after = [None if a is None else frozenset(a) for a in after]
    events = [] if events is None else events
    offered = []
    return SimpleNamespace(
        crops={"click_to": object(), "FINAL_CONTINUE": object(), "PLAY": object(),
               "REVEAL_ALL": object(), "TAP_HERE_TO_CONTINUE": object()},
        trigger_event=lambda name: events.append(name),
        scan_region_for_click_to=lambda _frame: reads.pop(0) if reads else False,
        read_after_round=lambda _frame: after.pop(0) if after else frozenset({"PLAY"}),
        lobby_button_lit=lambda _frame, _crop: True,
        offer_lobby_frame=lambda frame: offered.append((frame, list(events))),
        events=events,
        offered=offered,
    )


class _Clock:
    """A sleep that moves a clock on instead of waiting."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def __call__(self):
        return self.now


def _page_frames(ctrl):
    """A grab whose frame is the number of clicks sent when it was grabbed: the
    page it shows."""
    return lambda: len(ctrl.calls)


def _run(ctrl, analyzer, grab_frame=lambda: object(), clock=None, **kw):
    clock = _Clock() if clock is None else clock
    _click_through_game_end(
        ctrl=ctrl, analyzer=analyzer, logger=logging.getLogger("test"),
        settle_seconds=0.0, sleep_fn=clock.sleep, clock=clock, grab_frame=grab_frame, **kw)


def _regions(ctrl):
    return [c["region_name"] for c in ctrl.calls]


def test_click_through_game_end_transitions_to_lobby():
    """A prompt that stays up takes the full count, one blocking click at a
    time, then the CONTINUE button it leaves behind."""
    ctrl = _FakeController()
    analyzer = _analyzer(prompt_reads=[True] * GAME_END_MAX_CLICKS, continue_showing=True)

    _run(ctrl, analyzer)

    assert _regions(ctrl) == ["click_to_continue"] * GAME_END_MAX_CLICKS + ["FINAL_CONTINUE"]
    assert all(c["count"] == 1 and c["block"] is True for c in ctrl.calls)
    assert analyzer.events == ["continue_clicked"]


def test_the_clicking_stops_when_the_prompt_is_gone():
    """2026-10-11 10:19: the lobby came up partway through a 7-click burst.
    There the same point is a party slot's "+", which opens INVITE PLAYERS."""
    ctrl = _FakeController()
    analyzer = _analyzer(prompt_reads=[True, False])

    _run(ctrl, analyzer)

    assert _regions(ctrl) == ["click_to_continue"] * 2
    assert analyzer.events == ["continue_clicked"]


def test_nothing_is_clicked_at_the_play_position():
    """The old final click went to the PLAY position unseen. On INVITE PLAYERS
    that is the bottom row's INVITE button, and it invited NatetheGreat."""
    ctrl = _FakeController()
    _run(ctrl, _analyzer(prompt_reads=[True] * GAME_END_MAX_CLICKS, continue_showing=True))
    _run(ctrl, _analyzer())
    assert "PLAY" not in _regions(ctrl)


def test_continue_is_clicked_only_when_a_frame_shows_it():
    ctrl = _FakeController()
    analyzer = _analyzer(continue_showing=False)

    _run(ctrl, analyzer)

    assert _regions(ctrl) == ["click_to_continue"]
    assert analyzer.events == ["continue_clicked"], \
        "the FSM must still leave GAME_END_B; the lobby scan takes it from there"


def test_every_read_is_of_a_fresh_frame():
    ctrl = _FakeController()
    seen = []
    frames = iter(range(100))
    analyzer = _analyzer()
    analyzer.scan_region_for_click_to = \
        lambda frame, _reads=[True, True, False, False]: (seen.append(frame), _reads.pop(0))[1]
    analyzer.read_after_round = \
        lambda frame, _reads=[{"FINAL_CONTINUE"}, {"PLAY"}]: (
            seen.append(frame), frozenset(_reads.pop(0)))[1]

    _run(ctrl, analyzer, grab_frame=lambda: next(frames))

    # Three prompt re-reads and the miss read again, then CONTINUE and the lobby.
    assert seen == [0, 1, 2, 3, 4, 5]
    assert _regions(ctrl) == ["click_to_continue"] * 3 + ["FINAL_CONTINUE"]


def test_without_a_frame_only_the_first_click_goes_out():
    """Nothing can be re-read, so nothing more is clicked on trust."""
    for grab_frame in (None, lambda: None):
        ctrl = _FakeController()
        analyzer = _analyzer(prompt_reads=[True] * GAME_END_MAX_CLICKS, continue_showing=True)

        _run(ctrl, analyzer, grab_frame=grab_frame)

        assert _regions(ctrl) == ["click_to_continue"]
        assert analyzer.events == ["continue_clicked"]


def test_startup_stall_never_shuts_down_the_host():
    """The startup-stall watchdog exits WINGMAN, never the machine.

    It previously ran `shutdown -h now` (`shutdown /s /t 0` on Windows), taking
    the whole host down on any long stall — a game stuck on a login screen, an
    unfilled matchmaking queue — and destroying the session under investigation
    along with everything else on the box. Source-level assertion: the main loop
    must contain no host-shutdown invocation, and must not import subprocess for
    one. A behavioural test would need the full 10-minute loop.
    """
    import inspect
    import wingman.main as main_module

    source = inspect.getsource(main_module)
    code = "\n".join(
        line for line in source.splitlines() if not line.lstrip().startswith("#")
    )

    for forbidden in ('"/s"', '"-h"', "poweroff", "systemctl"):
        assert forbidden not in code, (
            f"host-shutdown token {forbidden!r} is back in wingman/main.py — "
            "a stall must exit wingman only"
        )
    assert not hasattr(main_module, "subprocess"), (
        "wingman.main imports subprocess again — it was only ever used to power "
        "off the host on a stall"
    )


def test_on_complete_fires_after_the_final_click():
    """ADR 094: the deferred 'z' exit times its settle from this callback, so it
    must fire after the last click has gone out — not on entry, and not merely
    when the state flips."""
    ctrl = _FakeController()
    fired = []
    analyzer = _analyzer(prompt_reads=[True], continue_showing=True)

    _run(ctrl, analyzer, on_complete=lambda: fired.append(("complete", len(ctrl.calls))))

    assert fired == [("complete", 3)], "must fire only after all three clicks"


def test_on_complete_fires_when_continue_was_not_showing():
    """The settle is then timed from the last prompt click. Not firing would
    leave no settle at all, and 'z' would exit the instant the state flipped."""
    ctrl = _FakeController()
    fired = []

    _run(ctrl, _analyzer(), on_complete=lambda: fired.append(("complete", len(ctrl.calls))))

    assert fired == [("complete", 1)]


def test_a_raising_on_complete_does_not_lose_the_lobby_transition():
    """The callback is operator-supplied bookkeeping. If it throws, the state
    change it is observing must still stand."""
    ctrl = _FakeController()
    analyzer = _analyzer()

    def _boom():
        raise RuntimeError("bookkeeping blew up")

    _run(ctrl, analyzer, on_complete=_boom)

    assert "continue_clicked" in analyzer.events


# -- the PERFORMANCE panel (operator, 2026-10-26) ------------------------------------

def test_the_panel_is_read_after_the_first_click_and_handed_on():
    """The first click brings the panel up; its frames are grabbed before the second."""
    ctrl = _FakeController()
    analyzer = _analyzer(prompt_reads=[True, False])
    reading = RoundPerformance(163, 1, 2, 0)
    reads, handed = [], []

    def _read(frame):
        reads.append(frame)
        return PanelRead(reading, "1/2/0", "163")

    _run(ctrl, analyzer, grab_frame=_page_frames(ctrl), read_performance=_read,
         on_performance=handed.append)

    assert reads == [1, 1], "two frames read alike, both grabbed between the first two clicks"
    assert handed == [reading]
    assert _regions(ctrl) == ["click_to_continue"] * 2


def test_the_second_click_does_not_wait_for_the_reads():
    """ADR 208: the clicking waits for the reader's frames, not for its OCR. The
    spare frame's read here waits for the second click; were the clicking waiting
    on the read, the second click would never come."""
    ctrl = _FakeController()
    reading = RoundPerformance(163, 1, 2, 0)
    seen_second_click = []

    calls = []

    def _read(_frame):
        calls.append(_frame)
        if len(calls) == 2:            # the spare: read only once the second click is out
            seen_second_click.append(ctrl.second_click.wait(timeout=5.0))
        return PanelRead(reading, "1/2/0", "163")

    handed = []
    _run(ctrl, _analyzer(prompt_reads=[True, False]), grab_frame=_page_frames(ctrl),
         read_performance=_read, on_performance=handed.append)

    assert seen_second_click == [True]
    assert handed == [reading]


def test_the_reading_is_booked_before_the_lobby():
    """MissionStatsTracker books it against the round the lobby closes."""
    ctrl = _FakeController()
    events = []
    reading = RoundPerformance(163, 1, 2, 0)

    _run(ctrl, _analyzer(prompt_reads=[True, False], events=events),
         read_performance=lambda _f: PanelRead(reading, "1/2/0", "163"),
         on_performance=lambda r: events.append(("booked", r)))

    assert events == [("booked", reading), "continue_clicked"]


def test_a_panel_not_read_is_handed_on_as_none():
    ctrl = _FakeController()
    handed = []

    _run(ctrl, _analyzer(prompt_reads=[True, False]),
         read_performance=lambda _frame: None, on_performance=handed.append)

    assert handed == [None]
    assert _regions(ctrl) == ["click_to_continue"] * 2


def test_without_a_reader_nothing_is_read():
    ctrl = _FakeController()
    handed = []

    _run(ctrl, _analyzer(), on_performance=handed.append)

    assert handed == []


def test_a_failing_read_does_not_stop_the_clicking():
    ctrl = _FakeController()
    analyzer = _analyzer(prompt_reads=[True, False])
    handed = []

    def _boom(_frame):
        raise RuntimeError("OCR pool gone")

    _run(ctrl, analyzer, read_performance=_boom, on_performance=handed.append)

    assert handed == [None]
    assert _regions(ctrl) == ["click_to_continue"] * 2
    assert analyzer.events == ["continue_clicked"]


# -- AI-005-1: an unread panel, looked for on later pages and kept ---------------------

_READ = PanelRead(RoundPerformance(163, 1, 2, 0), "1/2/0", "163")
_NO_KDA = PanelRead(None, "")


def _reader(first, later):
    """Answers `first` for the first click's frames and `later` after it, noting
    the page of each frame read (frames from `_page_frames`)."""
    at = []

    def _read(frame):
        at.append(frame)
        return first if frame == 1 else later
    return _read, at


def test_an_unread_panel_is_looked_for_on_each_later_page_in_shadow(caplog):
    ctrl = _FakeController()
    read, at = _reader(first=_NO_KDA, later=_READ)
    handed = []

    with caplog.at_level(logging.INFO):
        _run(ctrl, _analyzer(prompt_reads=[True, True, False]), grab_frame=_page_frames(ctrl),
             read_performance=read, on_performance=handed.append)

    assert at == [1] * MAX_READS + [2, 3], "every frame after click 1, then pages 2 and 3"
    assert handed == [None], "shadow: a later page is never booked"
    assert f"ROUND PERFORMANCE: not read — no KDA on any of {MAX_READS} frames" in caplog.text
    assert "ROUND PERFORMANCE: shadow — page 2 shows a KDA: kda '1/2/0' score '163'" \
        in caplog.text
    assert _regions(ctrl) == ["click_to_continue"] * 3


def test_a_read_panel_is_not_looked_for_again():
    ctrl = _FakeController()
    read, at = _reader(first=_READ, later=_READ)

    _run(ctrl, _analyzer(prompt_reads=[True, True, False]), grab_frame=_page_frames(ctrl),
         read_performance=read)

    assert at == [1, 1]


def test_the_frames_read_are_kept_with_what_was_read():
    """A read round keeps its first frame; an unread one every frame of the
    first page and each later page it was looked for on."""
    names = []

    def keep(frame, name):
        names.append(name)

    ctrl = _FakeController()
    read, _ = _reader(first=_READ, later=_READ)
    _run(ctrl, _analyzer(prompt_reads=[True, False]), grab_frame=_page_frames(ctrl),
         read_performance=read, save_frame=keep)
    assert [n.split("_", 2)[2] for n in names] == ["p1_f1_read-163-1-2-0"]

    names.clear()
    ctrl = _FakeController()
    read, _ = _reader(first=_NO_KDA, later=_NO_KDA)
    _run(ctrl, _analyzer(prompt_reads=[True, True, False]), grab_frame=_page_frames(ctrl),
         read_performance=read, save_frame=keep)
    assert [n.split("_", 2)[2] for n in names] == [
        f"p1_f{k}_nokda" for k in range(1, MAX_READS + 1)] + ["p2_nokda", "p3_nokda"]
    assert len({n.split("_p")[0] for n in names}) == 1, "one stamp for the round"


# -- AI-005-3: one reading per round -----------------------------------------------

def test_no_round_waiting_reads_nothing(caplog):
    """A second click-through of the same end screens, started by ADR 087's lobby
    scan: nothing is read, booked or saved, and no ROUND PERFORMANCE line goes out."""
    ctrl = _FakeController()
    read, at = _reader(first=_NO_KDA, later=_READ)
    handed, names = [], []

    with caplog.at_level(logging.INFO):
        _run(ctrl, _analyzer(prompt_reads=[True, True, False]), grab_frame=_page_frames(ctrl),
             read_performance=read,
             on_performance=handed.append, save_frame=lambda _f, n: names.append(n),
             round_awaits=lambda: False)

    assert (at, handed, names) == ([], [], [])
    assert "ROUND PERFORMANCE" not in caplog.text
    assert "no round waits for its PERFORMANCE panel" in caplog.text
    assert _regions(ctrl) == ["click_to_continue"] * 3, "the clicking is unchanged"


def test_a_round_waiting_is_read():
    ctrl = _FakeController()
    read, at = _reader(first=_READ, later=_READ)
    handed = []

    _run(ctrl, _analyzer(prompt_reads=[True, False]), grab_frame=_page_frames(ctrl),
         read_performance=read, on_performance=handed.append, round_awaits=lambda: True)

    assert (at, handed) == ([1, 1], [_READ.reading])


def test_a_read_round_keeps_the_frame_it_was_read_on():
    """2026-10-29: frame 1 was still the podium page in 5 of 10 rounds, so
    keeping frame 1 kept no check on half the readings."""
    ctrl = _FakeController()
    answers = iter([_NO_KDA, _READ, _READ])
    names = []

    _run(ctrl, _analyzer(prompt_reads=[True, False]), read_performance=lambda _f: next(answers),
         save_frame=lambda _f, n: names.append(n))

    assert [n.split("_", 2)[2] for n in names] == ["p1_f2_read-163-1-2-0"]


def test_a_podium_that_outlasts_three_frames_still_leaves_the_panel_to_read():
    """2026-10-29 10:59: the MVP page was up for frames 1 to 3 and the panel came
    on frame 4, the last of four; with no second panel frame the round went unread."""
    ctrl = _FakeController()
    answers = iter([_NO_KDA, _NO_KDA, _NO_KDA, _READ, _READ])
    handed, names = [], []

    _run(ctrl, _analyzer(prompt_reads=[True, False]), read_performance=lambda _f: next(answers),
         on_performance=handed.append, save_frame=lambda _f, n: names.append(n))

    assert handed == [_READ.reading]
    assert [n.split("_", 2)[2] for n in names] == ["p1_f4_read-163-1-2-0"]


# -- ADR 209: GAME_END_B ends when the lobby is seen ---------------------------------

def test_the_frame_that_shows_the_lobby_goes_to_the_lobby_scan_after_the_transition():
    ctrl = _FakeController()
    frames = iter(range(100))
    analyzer = _analyzer(after=[{"FINAL_CONTINUE"}, set(), set(), {"READY"}])

    _run(ctrl, analyzer, grab_frame=lambda: next(frames))

    # Frames 0 and 1: the prompt's miss and its re-read; 2 to 5 after the pages.
    assert analyzer.offered == [(5, ["continue_clicked"])], \
        "frame 5 read READY; the lobby scan gets it once the FSM is in GAME_LOBBY"
    assert _regions(ctrl) == ["click_to_continue", "FINAL_CONTINUE"]


def test_the_state_stays_until_the_lobby_shows():
    """The FSM said GAME_LOBBY while the end screens were still up whenever a
    click-through ended early, and only ADR 087's 5 s rescue noticed."""
    ctrl = _FakeController()
    events = []
    analyzer = _analyzer(events=events,
                         after=[{"FINAL_CONTINUE"}] + [set()] * 10 + [{"PLAY"}])
    reads_left = []
    original = analyzer.read_after_round

    def _read(frame):
        reads_left.append(list(events))
        return original(frame)
    analyzer.read_after_round = _read

    _run(ctrl, analyzer)

    assert all(seen == [] for seen in reads_left), "no transition while watching"
    assert events == ["continue_clicked"]


def test_continue_is_clicked_again_only_after_the_recheck():
    """2026-12-05/06: the frames ADR 208 saved a second after each click all
    showed the scoreboard fading out, and PLAY came no sooner for the re-click."""
    ctrl = _FakeController()
    kept = []
    analyzer = _analyzer(after=[{"FINAL_CONTINUE"}] * 12)

    _run(ctrl, analyzer, save_end_screen=lambda _f, name: kept.append(name))

    assert _regions(ctrl) == ["click_to_continue", "FINAL_CONTINUE", "FINAL_CONTINUE"], \
        f"12 reads 0.3 s apart: a second click {FINAL_CONTINUE_RECLICK_S} s after the first"
    assert [n.split("_", 2)[2] for n in kept if "continue" in n] == ["continue_after_1"]
    assert analyzer.events == ["continue_clicked"]


def test_the_lobby_frames_are_kept_around_the_play_click():
    """2026-12-06: two of the first 11 first PLAY clicks did not take."""
    ctrl = _FakeController()
    frames = iter(range(100))
    kept = []

    _run(ctrl, _analyzer(), grab_frame=lambda: next(frames),
         save_end_screen=lambda frame, name: kept.append((frame, name.split("_", 2)[2])))

    # Frames 0 and 1: the prompt's miss and its re-read; 2 shows the lobby, lit.
    assert kept == [(2, "lobby_first_seen"), (2, "lobby_seen"), (3, "lobby_seen_plus03"),
                    (4, "lobby_seen_plus06"), (5, "lobby_seen_plus09")]


def test_a_greyed_lobby_button_is_not_handed_over():
    """2026-12-06: 3 of the first 12 first PLAY/READY clicks, 0.3 s after the
    lobby first showed, did not take; the frames show the button greyed while
    the lobby loads (p90 grey 188, lit 255)."""
    ctrl = _FakeController()
    frames = iter(range(100))
    analyzer = _analyzer(after=[{"READY"}] * 5)
    lit = {2: False, 3: False, 4: False, 5: True}
    analyzer.lobby_button_lit = lambda frame, crop: lit.get(frame, True)
    kept = []

    _run(ctrl, analyzer, grab_frame=lambda: next(frames),
         save_end_screen=lambda frame, name: kept.append((frame, name.split("_", 2)[2])))

    assert analyzer.offered == [(5, ["continue_clicked"])], "handed over once lit"
    assert kept[:2] == [(2, "lobby_first_seen"), (5, "lobby_seen")]
    assert _regions(ctrl) == ["click_to_continue"]


def test_unready_is_handed_over_at_once():
    """Already ready in a squad lobby: nothing to click, nothing to wait for."""
    ctrl = _FakeController()
    analyzer = _analyzer(after=[{"UNREADY"}])
    analyzer.lobby_button_lit = lambda _frame, _crop: False

    _run(ctrl, analyzer)

    assert len(analyzer.offered) == 1


def test_nothing_is_clicked_on_a_greyed_lobby():
    """CONTINUE's click point lies inside the PLAY crop, greyed or lit."""
    ctrl = _FakeController()
    analyzer = _analyzer(after=[{"FINAL_CONTINUE", "PLAY"}] * 3 + [{"PLAY"}])
    seen = []
    analyzer.lobby_button_lit = lambda _frame, _crop: (seen.append(1), len(seen) > 3)[1]

    _run(ctrl, analyzer)

    assert _regions(ctrl) == ["click_to_continue"]
    assert len(analyzer.offered) == 1


def test_a_lobby_that_never_lights_is_left_to_the_lobby_scan(caplog):
    ctrl = _FakeController()
    analyzer = _analyzer(after=[{"PLAY"}] * 200)
    analyzer.lobby_button_lit = lambda _frame, _crop: False

    with caplog.at_level(logging.WARNING):
        _run(ctrl, analyzer)

    assert analyzer.offered == []
    assert analyzer.events == ["continue_clicked"]
    assert "the lobby scan takes it from here" in caplog.text


def test_no_lobby_frames_are_kept_when_no_lobby_was_seen():
    ctrl = _FakeController()
    kept = []

    _run(ctrl, _analyzer(after=[set()] * 100),
         save_end_screen=lambda _frame, name: kept.append(name))

    assert kept == []


def test_with_no_lobby_in_time_the_lobby_scan_takes_over(caplog):
    """A popup over the lobby (PILOT LEVEL UP, a quest reward) is the lobby
    scan's popup batch's to clear, as it was before ADR 209."""
    ctrl = _FakeController()
    clock = _Clock()
    analyzer = _analyzer(after=[{"FINAL_CONTINUE"}] * 200)

    with caplog.at_level(logging.WARNING):
        _run(ctrl, analyzer, clock=clock)

    assert _regions(ctrl).count("FINAL_CONTINUE") == FINAL_CONTINUE_MAX_CLICKS
    assert f"no lobby {LOBBY_WAIT_S:.0f}s after the pages" in caplog.text
    assert LOBBY_WAIT_S <= clock.now < LOBBY_WAIT_S + 1.0
    assert analyzer.events == ["continue_clicked"]
    assert analyzer.offered == []


def test_a_prompt_read_once_missing_is_read_again():
    """2026-12-05/06: one missed read ended the pages in 3 of 57 rounds with the
    end screens still up; they took 26 to 81 s from the prompt to PLAY, against a
    median of 16 s."""
    ctrl = _FakeController()
    analyzer = _analyzer(prompt_reads=[True, False, True, False, False])

    _run(ctrl, analyzer)

    assert _regions(ctrl) == ["click_to_continue"] * 3


def test_a_prompt_that_comes_back_after_the_pages_is_clicked():
    ctrl = _FakeController()
    analyzer = _analyzer(after=[{"click_to"}, {"FINAL_CONTINUE"}, {"PLAY"}])

    _run(ctrl, analyzer)

    assert _regions(ctrl) == ["click_to_continue", "click_to_continue", "FINAL_CONTINUE"]


def test_the_plain_prompt_clicks_stay_within_the_cap():
    """Past the cap a prompt still showing is clicked only the ADR 213 way."""
    ctrl = _FakeController()
    analyzer = _analyzer(prompt_reads=[True] * GAME_END_MAX_CLICKS,
                         after=[{"click_to"}] * 5)

    _run(ctrl, analyzer)

    plain = [c for c in ctrl.calls if not c["detach_pointer"]]
    assert [c["region_name"] for c in plain] == ["click_to_continue"] * GAME_END_MAX_CLICKS


def test_a_prompt_still_up_after_the_pages_is_clicked_again_detached(caplog):
    """ADR 213, 2026-12-08 17:02: the click-through's seven clicks did not move
    the podium page. The watcher then waited out LOBBY_WAIT_S with the prompt on
    screen, and the FSM said GAME_LOBBY over it. Twenty seconds later the same
    prompt took clicks sent with the host pointer detached."""
    clock = _Clock()
    ctrl = _FakeController(clock)
    kept = []
    analyzer = _analyzer(prompt_reads=[True] * GAME_END_MAX_CLICKS,
                         after=[{"click_to"}] * 5)

    with caplog.at_level(logging.WARNING):
        _run(ctrl, analyzer, clock=clock,
             save_end_screen=lambda _frame, name: kept.append(name.split("_", 2)[2]))

    plain, again = ctrl.calls[:GAME_END_MAX_CLICKS], ctrl.calls[GAME_END_MAX_CLICKS:]
    assert not any(c["detach_pointer"] for c in plain)
    assert [c["region_name"] for c in again] == ["click_to_continue"] * 2
    assert all(c["detach_pointer"] for c in again)
    assert again[1]["t"] - again[0]["t"] >= PROMPT_RECLICK_S
    assert "still up after the page clicks" in caplog.text
    # CR-020-08: the detach is asked for; `_linux_click` logs at DEBUG whether it happened.
    assert "asking to detach the host pointer" in caplog.text
    assert [name for name in kept if name.startswith("prompt")] == ["prompt_still_up"]
    assert len(analyzer.offered) == 1


def test_the_detached_reclicks_stay_within_their_cap(caplog):
    clock = _Clock()
    ctrl = _FakeController(clock)
    analyzer = _analyzer(prompt_reads=[True] * GAME_END_MAX_CLICKS,
                         after=[{"click_to"}] * 400)

    with caplog.at_level(logging.WARNING):
        _run(ctrl, analyzer, clock=clock)

    again = ctrl.calls[GAME_END_MAX_CLICKS:]
    assert len(again) == PROMPT_RECLICK_MAX
    assert all(c["detach_pointer"] for c in again)
    assert min(b["t"] - a["t"] for a, b in zip(again, again[1:], strict=False)) >= PROMPT_RECLICK_S
    assert f"no lobby {LOBBY_WAIT_S:.0f}s after the last click" in caplog.text
    last = again[-1]["t"]
    assert last + LOBBY_WAIT_S <= clock.now < last + LOBBY_WAIT_S + 1.0
    assert analyzer.offered == []
    assert analyzer.events == ["continue_clicked"]


def test_reveal_all_is_clicked_and_its_summary_takes_a_second_click():
    """ADR 213: 13 of the 20 waits that ran out on 2026-12-08 were REVEAL ALL
    after CONTINUE. The lobby scan clicked it once the watcher handed over, 12 s
    later (15:41:48: PLAY 28 s after the prompt, against a mean of 15 s)."""
    clock = _Clock()
    ctrl = _FakeController(clock)
    analyzer = _analyzer(after=[{"FINAL_CONTINUE"}, {"REVEAL_ALL"}] + [set()] * 12 + [{"PLAY"}])

    _run(ctrl, analyzer, clock=clock)

    assert _regions(ctrl) == ["click_to_continue", "FINAL_CONTINUE", "REVEAL_ALL", "REVEAL_ALL"]
    assert ctrl.calls[3]["t"] - ctrl.calls[2]["t"] >= REVEAL_SECOND_CLICK_S
    assert len(analyzer.offered) == 1


def test_a_reveal_all_click_that_did_not_take_still_leaves_the_summary_its_click():
    """The button still shows after the first click: it is clicked again, and the
    summary it then brings up still gets its own click."""
    ctrl = _FakeController()
    analyzer = _analyzer(after=[{"REVEAL_ALL"}] * 12 + [set()] * 12 + [{"PLAY"}])

    _run(ctrl, analyzer)

    assert _regions(ctrl) == ["click_to_continue"] + ["REVEAL_ALL"] * 3
    assert len(analyzer.offered) == 1


def test_the_reveal_all_clicks_stay_within_their_cap():
    ctrl = _FakeController()
    analyzer = _analyzer(after=[{"REVEAL_ALL"}] * 200)

    _run(ctrl, analyzer)

    assert _regions(ctrl).count("REVEAL_ALL") == REVEAL_ALL_MAX_CLICKS


def test_the_summary_click_is_never_made_on_a_frame_that_shows_the_lobby():
    """2026-12-04 15:57: the lobby scan's blind second click, 3 s after REVEAL
    ALL, landed on the lobby's mode tile above PLAY and opened SELECT GAME MODE."""
    ctrl = _FakeController()
    analyzer = _analyzer(after=[{"REVEAL_ALL"}] + [{"PLAY"}] * 25)
    lit = iter([False] * 15 + [True] * 10)
    analyzer.lobby_button_lit = lambda _frame, _crop: next(lit)

    _run(ctrl, analyzer)

    assert _regions(ctrl) == ["click_to_continue", "REVEAL_ALL"]
    assert len(analyzer.offered) == 1


def test_tap_here_to_continue_is_clicked_when_seen():
    ctrl = _FakeController()
    analyzer = _analyzer(after=[{"TAP_HERE_TO_CONTINUE"}, set(), {"PLAY"}])

    _run(ctrl, analyzer)

    assert _regions(ctrl) == ["click_to_continue", "TAP_HERE_TO_CONTINUE"]
    assert len(analyzer.offered) == 1


def test_the_tap_here_clicks_stay_within_their_cap():
    ctrl = _FakeController()
    analyzer = _analyzer(after=[{"TAP_HERE_TO_CONTINUE"}] * 200)

    _run(ctrl, analyzer)

    assert _regions(ctrl).count("TAP_HERE_TO_CONTINUE") == TAP_HERE_MAX_CLICKS


def test_the_wait_for_the_lobby_runs_from_the_last_new_click(caplog):
    """A REVEAL ALL that comes up late is not handed to the lobby scan halfway
    through its two clicks."""
    clock = _Clock()
    ctrl = _FakeController(clock)
    analyzer = _analyzer(after=[set()] * 37 + [{"REVEAL_ALL"}] + [set()] * 15 + [{"PLAY"}])

    with caplog.at_level(logging.WARNING):
        _run(ctrl, analyzer, clock=clock)

    assert _regions(ctrl) == ["click_to_continue", "REVEAL_ALL", "REVEAL_ALL"]
    assert len(analyzer.offered) == 1
    assert "no lobby" not in caplog.text



# -- ADR 217 (CR-020-03): the reward summary's click needs reads that succeeded --

def test_a_failed_read_clicks_nothing_on_the_summary_spot():
    """A failed read returned an empty set, the summary's own evidence, so a run
    of them after REVEAL ALL clicked the summary spot whatever was on screen. On
    the lobby that spot is the mode tile above PLAY (2026-12-04 15:57)."""
    ctrl = _FakeController()
    analyzer = _analyzer(after=[{"REVEAL_ALL"}] + [None] * 20 + [{"PLAY"}])

    _run(ctrl, analyzer)

    assert _regions(ctrl) == ["click_to_continue", "REVEAL_ALL"]
    assert len(analyzer.offered) == 1


def test_failed_reads_between_empty_ones_break_the_run():
    ctrl = _FakeController()
    analyzer = _analyzer(after=[{"REVEAL_ALL"}] + [None, set()] * 20 + [{"PLAY"}])

    _run(ctrl, analyzer)

    assert _regions(ctrl) == ["click_to_continue", "REVEAL_ALL"]


@pytest.mark.parametrize("run, clicked", [(SUMMARY_EMPTY_READS - 1, False),
                                          (SUMMARY_EMPTY_READS, True)])
def test_the_summary_click_waits_for_its_run_of_empty_reads(run, clicked):
    """Past REVEAL_SECOND_CLICK_S, failed reads, then `run` empty reads in a row."""
    ctrl = _FakeController()
    failed = int(REVEAL_SECOND_CLICK_S / 0.3) + 2
    analyzer = _analyzer(after=[{"REVEAL_ALL"}] + [None] * failed + [set()] * run
                         + [None] * 5 + [{"PLAY"}])

    _run(ctrl, analyzer)

    assert _regions(ctrl).count("REVEAL_ALL") == (2 if clicked else 1)


def test_the_summary_click_keeps_its_frame(caplog):
    kept = []
    ctrl = _FakeController()
    analyzer = _analyzer(after=[{"REVEAL_ALL"}] + [set()] * 12 + [{"PLAY"}])

    with caplog.at_level(logging.INFO):
        _run(ctrl, analyzer,
             save_end_screen=lambda _frame, name: kept.append(name.split("_", 2)[2]))

    assert "reward_summary" in kept
    assert "empty reads in a row" in caplog.text


class _EndScreens:
    """The end screens as the game showed them on 2026-12-08 at 17:02. A prompt
    click sent with the pointer attached does not take; any other click does
    and brings up the next screen: `pages` prompt pages, CONTINUE, REVEAL ALL,
    the reward summary, then the lobby."""

    def __init__(self, ctrl, pages=4):
        self.ctrl = ctrl
        self.order = [{"click_to"}] * pages + [{"FINAL_CONTINUE"}, {"REVEAL_ALL"}, set(), {"PLAY"}]

    def read(self, _frame):
        taken = sum(1 for c in self.ctrl.calls
                    if c["detach_pointer"] or c["region_name"] != "click_to_continue")
        return frozenset(self.order[min(taken, len(self.order) - 1)])


def test_the_1702_end_screens_reach_the_lobby_without_the_lobby_scan(caplog):
    """2026-12-08 17:02 took 47 s from the prompt to PLAY, through a forced
    GAME_LOBBY and ADR 087's rescue, against a mean of 15 s."""
    clock = _Clock()
    ctrl = _FakeController(clock)
    analyzer = _analyzer(prompt_reads=[True] * GAME_END_MAX_CLICKS)
    analyzer.read_after_round = _EndScreens(ctrl).read

    with caplog.at_level(logging.WARNING):
        _run(ctrl, analyzer, clock=clock)

    assert _regions(ctrl) == (["click_to_continue"] * (GAME_END_MAX_CLICKS + 4)
                              + ["FINAL_CONTINUE", "REVEAL_ALL", "REVEAL_ALL"])
    assert len(analyzer.offered) == 1
    assert "no lobby" not in caplog.text
    watcher_start = ctrl.calls[GAME_END_MAX_CLICKS]["t"]
    assert clock.now - watcher_start < LOBBY_WAIT_S


def test_nothing_is_clicked_on_a_frame_that_shows_the_lobby():
    """CONTINUE's click point lies inside the PLAY and READY crops."""
    ctrl = _FakeController()
    analyzer = _analyzer(after=[{"FINAL_CONTINUE", "PLAY"}])

    _run(ctrl, analyzer)

    assert _regions(ctrl) == ["click_to_continue"]


def test_one_click_through_at_a_time():
    """2026-12-05/06: ADR 087's rescue started a second click-through over a
    running one, and CONTINUE was clicked twice 15 ms apart."""
    release = threading.Event()
    ran = []
    runner = _OneAtATime("click-through")

    def _target(tag):
        ran.append(tag)
        release.wait(timeout=5.0)

    assert runner.start(_target, args=("first",))
    assert not runner.start(_target, args=("second",))
    release.set()
    runner._thread.join(timeout=5.0)
    assert runner.start(_target, args=("third",))
    runner._thread.join(timeout=5.0)
    assert ran == ["first", "third"]


def test_the_runner_says_whether_its_target_still_runs():
    release = threading.Event()
    runner = _OneAtATime("click-through")
    assert not runner.alive(), "nothing started yet"

    runner.start(lambda: release.wait(timeout=5.0))
    assert runner.alive()
    release.set()
    runner._thread.join(timeout=5.0)
    assert not runner.alive()


# -- ADR 217 (CR-020-02): the stall guard waits for a running click-through ----

@pytest.mark.parametrize("waited, alive, overdue", [
    (GAME_END_B_STALL_S, False, False),             # not yet past the stall limit
    (GAME_END_B_STALL_S + 0.1, False, True),        # past it, nothing running
    (GAME_END_B_STALL_S + 0.1, True, False),        # past it, the click-through runs
    (GAME_END_B_HARD_LIMIT_S, True, False),
    (GAME_END_B_HARD_LIMIT_S + 0.1, True, True),    # a click-through that hangs
])
def test_the_game_end_b_guard_waits_for_the_click_through(waited, alive, overdue):
    """2026-12-08 07:11 and 17:52: the guard forced GAME_LOBBY at 30 s while the
    watcher, its wait restarted by each new click, still ran, and the lobby scan
    clicked beside it."""
    assert _game_end_b_overdue(waited, alive) is overdue


def test_the_main_loop_guard_asks_whether_the_click_through_runs():
    """The guard in `main()` uses the rule tested above, with the runner that starts the
    click-through."""
    import inspect

    from wingman import main as main_module
    src = inspect.getsource(main_module.main)
    guard = src[src.index("GAME_END_B stall guard"):]
    guard = guard[:guard.index("GAME_STARTING_STALLED guard")]
    assert "watching = click_through.alive()" in guard
    assert "_game_end_b_overdue(waited, watching)" in guard
    assert 'analyzer.trigger_event("manual_reset")' in guard


# -- the operator takes the end-of-round screens (SAF-001.5) -------------------------------

@pytest.mark.parametrize("clicks_before", [1, 3])
def test_enter_stops_the_page_clicks_and_the_state_goes_to_the_lobby(clicks_before):
    """Enter did nothing on these screens (ignored all three times from 2026-12-17 to 12-25),
    and in that time five Backspaces ended wingman there, 8 to 12 s after a round flown by
    hand, with wingman clicking on. The state goes to GAME_LOBBY, where lobby manual already
    reads the screen for a match the operator starts and clicks nothing."""
    ctrl = _FakeController()
    ctrl.held = lambda: len(ctrl.calls) >= clicks_before
    analyzer = _analyzer(prompt_reads=[True] * GAME_END_MAX_CLICKS, continue_showing=True)

    _run(ctrl, analyzer)

    assert _regions(ctrl) == ["click_to_continue"] * clicks_before
    assert analyzer.events == ["continue_clicked"]
    assert analyzer.offered == [], "no lobby was seen, so none is handed on"


def test_enter_stops_the_wait_for_the_lobby():
    """The pages are done and CONTINUE has been clicked once: it still shows, and the
    second click would come FINAL_CONTINUE_RECLICK_S later."""
    ctrl = _FakeController()
    ctrl.held = lambda: "FINAL_CONTINUE" in _regions(ctrl)
    analyzer = _analyzer(prompt_reads=[False], continue_showing=[True] * 20)

    _run(ctrl, analyzer)

    assert _regions(ctrl) == ["click_to_continue", "FINAL_CONTINUE"]
    assert analyzer.events == ["continue_clicked"]


def test_enter_after_the_first_click_still_books_the_rounds_score():
    """The first click brings up the PERFORMANCE panel, which is read off frames of its
    own: the read clicks nothing."""
    ctrl = _FakeController()
    ctrl.held = lambda: bool(ctrl.calls)
    booked = []
    score = RoundPerformance(score=700, kills=2, deaths=1, assists=3)

    _run(ctrl, _analyzer(prompt_reads=[True] * 3),
         read_performance=lambda _frame: PanelRead(score, "2/1/3"), on_performance=booked.append)

    assert _regions(ctrl) == ["click_to_continue"]
    assert booked == [score]
