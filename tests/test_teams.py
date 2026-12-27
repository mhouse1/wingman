"""ADR 256: teams of wingmen in one party. A team's leader invites its member
from INVITE PLAYERS; the member waits in its lobby for that invite. Team alpha is
`make r` (acct1) and `make r3` (acct3), team bravo `make r1` (main) and `make r2`
(acct2), as the operator set them on 2026-12-23. A team of three or more (ADR 267) is in
tests/test_teams_of_three.py."""

import inspect
import logging
import os
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
import pytest
import yaml

from wingman import teams as ta
from wingman.config_schema import schema_default, validate_config
from wingman.crop_region import CropCoords
from wingman.lobby_errands import LobbyErrands
from wingman.teams import (InviteNavigation, InviteRow, PartnerName, Seat, Team, boxed_run,
                           matches)

MAIN_SRC = Path("wingman/main.py").read_text(encoding="utf-8")


# -- the partner's name --------------------------------------------------------------

@pytest.mark.parametrize("name, boxed, tail", [
    ("🄼🄾🄱🄸🅄🅂3", 6, "3"),
    ("[ISAF] 🄼🄾🄱🄸🅄🅂3", 6, "3"),         # the squadron tag is dropped
    ("  🄼🄾🄱🄸🅄🅂12 ", 6, "12"),
    ("PlainPilot", 0, "PLAINPILOT"),
    ("[ISAF] Wing_Two", 0, "WINGTWO"),
])
def test_the_partner_is_spelled_as_the_game_spells_it(name, boxed, tail):
    partner = PartnerName.parse(name)
    assert (partner.boxed, partner.tail) == (boxed, tail)


@pytest.mark.parametrize("name", ["", "   ", "[ISAF]", "[ISAF] ---"])
def test_no_name_is_no_partner(name):
    assert PartnerName.parse(name) is None


def test_a_row_matches_by_its_squares_and_tail_or_by_its_plain_name():
    row = InviteRow(0.14, True, "In Match", ta.INVITE, CropCoords(0.88, 0.13, 0.94, 0.16),
                    6, "3")
    assert matches(row, PartnerName.parse("🄼🄾🄱🄸🅄🅂3"))
    assert not matches(row, PartnerName.parse("🄼🄾🄱🄸🅄🅂2"))
    assert not matches(row, PartnerName.parse("🄼🄾🄱3"))            # three squares, not six
    assert not matches(row, PartnerName.parse("3"))                   # a plain name
    plain = row._replace(boxed=0, name="PLAINPILOT")
    assert matches(plain, PartnerName.parse("PlainPilot"))
    assert not matches(plain, PartnerName.parse("🄼🄾🄱🄸🅄🅂3"))
    # A player whose plain name reads as an account's is not that account.
    assert not matches(row._replace(boxed=0, name="MOBIUS3"), PartnerName.parse("🄼🄾🄱🄸🅄🅂3"))
    # Team epsilon invites "Dan": nobody whose name only holds his (D12's rule for a sender).
    for other in ("JORDAN", "DANGER7", "DANTEJR", ""):
        assert not matches(row._replace(boxed=0, name=other), PartnerName.parse("[ISAF] Dan"))


# -- a boxed name, by its shape ------------------------------------------------------

def _boxed_line(letters="MOBIUS", tail="3", box=18, gap=3, x0=10, y0=10):
    """A name drawn as the game draws an account's: each letter white inside a thin
    square outline, the tail plain after the last square."""
    img = np.full((box + 2 * y0, x0 + (box + gap) * len(letters) + 40), 70, np.uint8)
    x = x0
    for letter in letters:
        cv2.rectangle(img, (x, y0), (x + box - 1, y0 + box - 1), 230, 1)
        cv2.putText(img, letter, (x + 4, y0 + box - 4), cv2.FONT_HERSHEY_PLAIN, 0.9, 230, 1)
        x += box + gap
    cv2.putText(img, tail, (x + 1, y0 + box - 3), cv2.FONT_HERSHEY_PLAIN, 1.1, 230, 1)
    return img


def test_the_squares_of_a_boxed_name_are_found_in_order():
    """The O's own hole reads as a small square inside the second one: skipped,
    not a break in the run."""
    run = boxed_run(_boxed_line())
    assert len(run) == 6
    assert [b.x for b in run] == sorted(b.x for b in run)
    assert all(abs(b.h - 18) <= 1 for b in run)


def test_a_plain_name_has_no_squares():
    img = np.full((40, 260), 70, np.uint8)
    cv2.putText(img, "[ISAF] PlainPilot", (5, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.7, 230, 2)
    assert len(boxed_run(img)) < ta.MIN_BOXES


def test_filled_squares_and_squares_apart_are_no_name():
    img = np.full((40, 300), 70, np.uint8)
    for i in range(6):
        cv2.rectangle(img, (10 + 21 * i, 10), (27 + 21 * i, 27), 230, -1)     # filled
    assert boxed_run(img) == []
    spaced = np.full((40, 700), 70, np.uint8)
    for i in range(6):
        cv2.rectangle(spaced, (10 + 100 * i, 10), (27 + 100 * i, 27), 230, 1)  # far apart
    assert len(boxed_run(spaced)) == 1


class _Reader:
    """EasyOCR stand-in: `answers` lists the boxes each successive read returns, each
    (text, x1, y1, x2, y2) in the image read; it keeps what it was asked."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.images, self.allowlists = [], []

    def readtext(self, img, detail=1, paragraph=False, workers=0, allowlist=None):
        self.images.append(img)
        self.allowlists.append(allowlist)
        boxes = self.answers.pop(0) if self.answers else []
        return [([[x1, y1], [x2, y1], [x2, y2], [x1, y2]], text, 0.9)
                for text, x1, y1, x2, y2 in boxes]


def test_the_tail_is_read_alone_right_of_the_last_square_digits_only():
    line = _boxed_line()
    run = boxed_run(line)
    reader = _Reader([("3", 5, 5, 20, 40)])
    assert ta.read_after(reader, line, run, "3") == "3"
    assert reader.allowlists == ["0123456789"]
    # Four times the glyph's own crop, with a border: one square's width or so.
    assert reader.images[0].shape[1] <= 4 * int(1.1 * run[-1].h) + 32
    letter = _Reader([("x", 0, 0, 1, 1)])
    assert ta.read_after(letter, line, run, "X") == "X"
    assert letter.allowlists == [None]                                 # a letter tail


def test_the_party_header_gives_the_party_size_and_invite_to_party_does_not():
    frame = np.zeros((1200, 1920, 3), np.uint8)
    crop = CropCoords(0.82, 0.06, 0.995, 0.45)
    assert ta.party_size(_Reader([("PARTY (2/5)", 20, 20, 110, 40)]), frame, crop) == 2
    assert ta.party_size(_Reader([("PARTY", 20, 20, 70, 40), ("(1/5)", 75, 21, 110, 41)]),
                         frame, crop) == 1
    assert ta.party_size(_Reader([("INVITE TO PARTY", 60, 120, 220, 140),
                                  ("1/5", 230, 120, 260, 140)]), frame, crop) is None
    assert ta.party_size(_Reader([]), frame, crop) is None


def _crops():
    crops = yaml.safe_load(Path("wingman/config.yaml").read_text(encoding="utf-8"))["crops"]
    return {name: CropCoords(*crops[name]["coords"][0], *crops[name]["coords"][1])
            for name in (*ta.CROPS, ta.INVITE_DIALOG)}


def test_the_rows_are_read_by_their_buttons_with_status_section_and_name():
    """The 2026-10-11 screen's layout (STALL_INVITE_PLAYERS.png), in its own pixels."""
    crops = _crops()
    frame = np.full((1200, 1920, 3), 60, np.uint8)
    frame[140:176, 770:945] = cv2.cvtColor(_boxed_line(tail="2")[:36, :175], cv2.COLOR_GRAY2BGR)
    left, top = int(crops[ta.INVITE_LIST].x1 * 1920), int(crops[ta.INVITE_LIST].y1 * 1200)

    def at(text, x1, y1, x2, y2):          # the list's words, in the crop's own pixels
        return (text, x1 - left, y1 - top, x2 - left, y2 - top)

    words = [at("Online Squadron Members", 1082, 75, 1344, 105),
             at("[ISAF]", 774, 120, 836, 146), at("In Match", 1111, 134, 1246, 170),
             at("INVITE", 1691, 155, 1811, 191), at("0/0 Closed", 1111, 176, 1271, 213),
             at("Offline Squadron Members", 1082, 324, 1346, 352),
             at("[ISAF]", 774, 486, 842, 514), at("PlainPilot", 774, 512, 924, 538),
             at("Offline", 1110, 519, 1221, 559), at("INVITE", 1691, 521, 1811, 557),
             at("INVITE SQUADRON", 116, 420, 380, 455)]             # the left panel's
    rows = ta.read_rows(_Reader(words, [("2", 0, 0, 30, 60)]), frame, crops, "3")
    assert [(r.online, r.button, r.boxed, r.name) for r in rows] == [
        (True, ta.INVITE, 6, "2"), (False, ta.INVITE, 0, "PLAINPILOT")]
    assert rows[0].status == "In Match 0/0 Closed" and rows[1].status == "Offline"
    assert rows[0].button_box.x1 == pytest.approx(1691 / 1920)


@pytest.mark.parametrize("pieces, name", [
    ([("[ISAF]", 774, 836), ("Dan", 846, 900)], "DAN"),
    ([("Dan", 846, 900), ("[ISAF]", 774, 836)], "DAN"),              # in whichever order found
    ([("[ISAF Dan", 774, 900)], "DAN"), ([("ISAF] Dan", 774, 900)], "DAN"),
    ([("[ISAF]", 774, 836), ("KC_", 846, 880), ("Kingdom", 882, 960)], "KCKINGDOM"),
    ([("Dan", 774, 830)], "DAN"),                                    # a friend in no squadron
])
def test_a_plain_rows_name_is_read_without_its_squadron_tag(pieces, name):
    crops = _crops()
    left, top = int(crops[ta.INVITE_LIST].x1 * 1920), int(crops[ta.INVITE_LIST].y1 * 1200)
    words = [(text, x1 - left, 120 - top, x2 - left, 146 - top) for text, x1, x2 in pieces]
    words.append(("INVITE", 1691 - left, 121 - top, 1811 - left, 157 - top))
    frame = np.full((1200, 1920, 3), 60, np.uint8)
    (row,) = ta.read_rows(_Reader(words, []), frame, crops, "3")
    assert (row.boxed, row.name) == (0, name)


# -- one of the leader's tries -------------------------------------------------------

_ONLINE = InviteRow(0.144, True, "Online", ta.INVITE, CropCoords(0.88, 0.129, 0.944, 0.159),
                    6, "3")
_PARTNER = PartnerName.parse("🄼🄾🄱🄸🅄🅂3")
_DONT = "DON'T ALLOW INVITES"
_NEXT = CropCoords(0.139, 0.1375, 0.158, 0.165)         # the setting's arrows, as read
_PREVIOUS = CropCoords(0.024, 0.1375, 0.043, 0.165)


class _Game:
    """The lobby and INVITE PLAYERS as a try sees them: frames are the screen's name,
    OCR answers from the game's state and clicks move it on. ALLOW PARTY INVITES FROM
    shows `choices[choice]`; its arrows step through them, round or to an end. The leader's
    invite covers the screen at the `invite_at`th grab, until it is answered."""

    def __init__(self, rows=(_ONLINE,), party=1, opens=True, back_works=True,
                 joins_after=2, confirms=True, screen="lobby", play_in_party=False,
                 choices=(ta.ALL_PLAYERS, _DONT), choice=0, wraps=True, setting_reads=True,
                 joins_to=2, here=(), invite_at=None, withdraws=True):
        self.screen, self.party, self.rows = screen, party, list(rows)
        self.started_with = party           # heads there from the start; the rest are members
        self.invite_at, self.grabs = invite_at, 0
        self.withdraws = withdraws          # CANCEL INVITE takes the invite back
        self.play_in_party = play_in_party
        self.opens, self.back_works, self.confirms = opens, back_works, confirms
        self.joins_after, self.join_polls, self.invited = joins_after, 0, False
        self.choices, self.choice, self.wraps = list(choices), choice, wraps
        self.setting_reads = setting_reads
        self.joins_to, self.here = joins_to, list(here)     # the party once joined; its members
        self.clicks = []
        self.timeouts = []
        self.stop = False

    @property
    def setting(self):
        return self.choices[self.choice]

    def grab(self):
        self.grabs += 1
        if self.invite_at is not None and self.grabs >= self.invite_at:
            self.screen = "invited"
        return self.screen

    def ocr(self, fn, frame, *args, timeout=None):
        if timeout is not None:
            self.timeouts.append((fn.__name__, timeout))
        if fn is ta.shows:
            word = args[1]
            return {"PLAY": frame == "lobby" and (self.party == 1 or self.play_in_party),
                    "READY": frame == "lobby" and self.party > 1 and not self.play_in_party,
                    "INVITE PLAYERS": frame == "invite",
                    "ACCEPT": frame == "invited",
                    "CANCEL INVITE": frame == "invite" and self.invited and self.confirms}[word]
        if fn is ta.party_size:
            if frame != "lobby":
                return None
            if self.invited and self.joins_after is not None:
                self.join_polls += 1
                if self.join_polls > self.joins_after:
                    self.party = self.joins_to
            return self.party
        if fn is ta.read_party:
            size = self.ocr(ta.party_size, frame, *args)
            partners = args[1]
            there = max(self.started_with, 1 + len(self.here))      # and the heads since: members
            joined = [p for p in partners if p not in self.here][:max(0, (size or 0) - there)]
            return ta.PartyReading(size, tuple(p for p in partners
                                               if p in self.here or p in joined))
        if fn is ta.word_box:
            return CropCoords(0.849, 0.155, 0.915, 0.175) if frame == "lobby" else None
        if fn is ta.read_rows:
            if frame != "invite":
                return []
            return [row._replace(button=ta.CANCEL_INVITE) if self.invited and matches(row, _PARTNER)
                    else row for row in self.rows]
        if fn is ta.read_invites_setting:
            if frame != "invite" or not self.setting_reads:
                return None
            return ta.InvitesSetting(self.setting, _NEXT, _PREVIOUS)
        raise AssertionError(f"unexpected OCR {fn}")

    def click(self, name, coords=None):
        self.clicks.append(name)
        if self.screen == "invited":
            return                              # the dialog takes the click
        if name == ta.PARTY_PANEL and self.opens:
            self.screen = "invite"
        elif name == ta.INVITE_LIST:
            self.invited = not (self.invited and self.withdraws)
        elif name == ta.BACK and self.back_works:
            self.screen = "lobby"
        elif name == ta.SETTING:
            assert coords in (_NEXT, _PREVIOUS), coords
            step = self.choice + (1 if coords == _NEXT else -1)
            last = len(self.choices) - 1
            self.choice = step % len(self.choices) if self.wraps else min(max(step, 0), last)


class _Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


def _try(game, join_wait_s=30.0, partners=(_PARTNER,), unanswered=None):
    clock = _Clock()
    navigation = InviteNavigation(_crops(), game.grab, game.ocr, game.click, lambda: game.stop,
                                  partners, join_wait_s, step_timeout_s=4.0,
                                  sleep_fn=clock.sleep, clock=clock, unanswered=unanswered)
    return navigation.run(), navigation


def test_an_online_partner_is_invited_and_joins():
    game = _Game()
    (outcome, why), navigation = _try(game)
    assert outcome == ta.JOINED, why
    assert game.clicks == [ta.PARTY_PANEL, ta.INVITE_LIST, ta.BACK]
    assert "invite sent" in why and navigation.joined_after is not None


def test_the_rows_get_longer_than_a_read_of_the_whole_list_takes():
    """The whole list's read took 10.4 to 12.6 s on VEDA with a battle running
    (2026-12-23); at run_ocr's 10 s a try under load read no rows three times."""
    game = _Game()
    _try(game)
    assert game.timeouts == [("read_rows", ta.READ_ROWS_TIMEOUT_S)]
    assert ta.READ_ROWS_TIMEOUT_S >= 2 * 12.6


def test_the_errands_ocr_passes_a_timeout_to_run_ocr():
    source = Path("wingman/lobby_errands.py").read_text(encoding="utf-8")
    assert "def ocr(fn, *args, **kwargs):\n        return analyzer.run_ocr(fn, *args, **kwargs)" \
        in source


def test_a_partner_that_never_joins_is_reported_after_the_wait():
    game = _Game(joins_after=None)
    (outcome, why), _nav = _try(game, join_wait_s=20.0)
    assert outcome == ta.NOT_JOINED and "not joined in 20s" in why
    assert game.screen == "lobby"


@pytest.mark.parametrize("status, online", [("Offline", False), ("Offline", True)])
def test_a_partner_offline_is_not_invited(status, online):
    game = _Game(rows=[_ONLINE._replace(status=status, online=online)])
    (got, why), _nav = _try(game)
    assert got == ta.OFFLINE, why
    assert ta.INVITE_LIST not in game.clicks and game.clicks[-1] == ta.BACK


def test_a_partner_read_in_a_match_is_invited_all_the_same():
    """2026-12-23 18:17:29: its row said In Match three minutes after the member was back
    in its lobby holding PLAY, and no invite went. The operator: invite it anyway."""
    game = _Game(rows=[_ONLINE._replace(status="In Match 1/5 Closed")])
    (outcome, why), _nav = _try(game)
    assert outcome == ta.JOINED, why
    assert game.clicks == [ta.PARTY_PANEL, ta.INVITE_LIST, ta.BACK]


def test_the_leader_turns_its_own_setting_to_all_players_before_it_invites():
    game = _Game(choice=1)
    (outcome, why), _nav = _try(game)
    assert outcome == ta.JOINED, why
    assert game.clicks == [ta.PARTY_PANEL, ta.SETTING, ta.INVITE_LIST, ta.BACK]
    assert game.setting == ta.ALL_PLAYERS
    assert why.startswith(f"invites from {_DONT} > ALL PLAYERS in 1 arrow click; invite sent")


def test_a_leader_whose_setting_does_not_read_clicks_no_arrow_and_invites():
    game = _Game(choice=1, setting_reads=False)
    (outcome, why), _nav = _try(game)
    assert outcome == ta.JOINED and "ALLOW PARTY INVITES FROM not read" in why
    assert game.clicks == [ta.PARTY_PANEL, ta.INVITE_LIST, ta.BACK]


def test_an_invite_still_out_is_not_withdrawn_and_is_waited_for():
    """Its row reads CANCEL INVITE: a click there would take the invite back."""
    game = _Game(rows=[_ONLINE._replace(button=ta.CANCEL_INVITE)])
    game.invited = True
    (outcome, why), _nav = _try(game)
    assert outcome == ta.JOINED and "still out" in why
    assert ta.INVITE_LIST not in game.clicks


def test_an_invite_a_whole_wait_left_unanswered_is_withdrawn_and_sent_again():
    """Team delta, 2026-12-26 (Anomaly 033): the member lost the invite of 04:23:41, its row
    read CANCEL INVITE from then on, and every later try waited for that invite."""
    game, unanswered = _Game(joins_after=None), set()
    (outcome, _why), _nav = _try(game, unanswered=unanswered)
    assert outcome == ta.NOT_JOINED and unanswered == {_PARTNER.name}
    game.clicks.clear()
    game.joins_after = 2                                # the member gets the next one
    (outcome, why), _nav = _try(game, unanswered=unanswered)
    assert outcome == ta.JOINED, why
    assert game.clicks == [ta.PARTY_PANEL, ta.INVITE_LIST, ta.INVITE_LIST, ta.BACK]
    assert "the invite that went unanswered withdrawn; invite sent" in why
    assert unanswered == set()                          # the new one has its own wait


def test_an_invite_out_from_a_try_that_was_stopped_is_waited_for_first():
    """The operator took the lobby during the wait: the member has not had its time."""
    game, unanswered = _Game(joins_after=None), set()
    clock = _Clock()

    def sleep(seconds):
        clock.sleep(seconds)
        game.stop = clock.t > 10.0
    navigation = InviteNavigation(_crops(), game.grab, game.ocr, game.click, lambda: game.stop,
                                  (_PARTNER,), 30.0, 4.0, sleep, clock, unanswered=unanswered)
    assert navigation.run()[0] == ta.STOPPED and game.invited
    assert unanswered == set()


def test_an_unanswered_invite_to_a_member_now_offline_is_left_alone():
    game = _Game(rows=[_ONLINE._replace(status="Offline")])
    game.invited = True
    (outcome, _why), _nav = _try(game, unanswered={_PARTNER.name})
    assert outcome == ta.OFFLINE and ta.INVITE_LIST not in game.clicks


def test_a_cancel_invite_that_does_not_take_is_said_and_never_clicked_twice():
    game, unanswered = _Game(joins_after=None, withdraws=False), {_PARTNER.name}
    game.invited = True
    (outcome, why), _nav = _try(game, unanswered=unanswered)
    assert outcome == ta.NOT_JOINED and "INVITE did not come back" in why
    assert game.clicks.count(ta.INVITE_LIST) == 1
    assert unanswered == {_PARTNER.name}                # the next try has another go


def test_one_session_s_tries_share_what_went_unanswered():
    """Each try is a navigation of its own, so the session keeps the names."""
    game = _Game(joins_after=None)
    with patch.dict(os.environ, {"WINGMAN_TEAM": "alpha"}):
        _team, start = ta.build(
            {"teams": _teams(capture=False, join_wait_s=0.01, step_timeout_s=1.0)}, _crops(),
            game.grab, game.ocr, game.click, lambda: False, True, "acct1")
    start().join(timeout=20)
    assert game.clicks.count(ta.INVITE_LIST) == 1
    start().join(timeout=20)
    assert game.clicks.count(ta.INVITE_LIST) == 3       # CANCEL INVITE, then INVITE


def test_a_partner_not_listed_is_read_three_frames_and_left():
    game = _Game(rows=[_ONLINE._replace(name="2")])
    (outcome, why), _nav = _try(game)
    assert outcome == ta.NOT_LISTED and "1 rows read" in why
    assert game.clicks == [ta.PARTY_PANEL, ta.BACK]


def test_two_online_rows_for_the_partner_invite_neither():
    game = _Game(rows=[_ONLINE, _ONLINE._replace(y=0.3)])
    (outcome, why), _nav = _try(game)
    assert outcome == ta.FAILED and "2 online rows" in why
    assert ta.INVITE_LIST not in game.clicks


@pytest.mark.parametrize("play_in_party, outcome", [
    (False, ta.FAILED),                 # READY, not the solo lobby's PLAY
    (True, ta.IN_PARTY)])               # PLAY, if a leader's lobby keeps it in a party
def test_a_party_already_formed_is_left_alone(play_in_party, outcome):
    game = _Game(party=2, play_in_party=play_in_party)
    (got, why), _nav = _try(game)
    assert got == outcome, why
    assert game.clicks == []


def test_nothing_is_clicked_away_from_the_solo_lobby():
    game = _Game(screen="end screen")
    (outcome, why), _nav = _try(game)
    assert outcome == ta.FAILED and "not on screen" in why and game.clicks == []


def test_invite_players_that_does_not_open_is_reported_from_the_lobby():
    game = _Game(opens=False)
    (outcome, why), _nav = _try(game)
    assert outcome == ta.FAILED and "did not open" in why
    assert game.clicks == [ta.PARTY_PANEL]


def test_a_back_arrow_that_does_nothing_is_reported():
    game = _Game(rows=[_ONLINE._replace(status="Offline")], back_works=False)
    (outcome, why), _nav = _try(game)
    assert outcome == ta.FAILED and "NOT back in the lobby" in why
    assert game.clicks.count(ta.BACK) == 3


def test_an_invite_whose_button_never_turns_still_waits_for_the_join():
    game = _Game(confirms=False)
    (outcome, why), _nav = _try(game)
    assert outcome == ta.JOINED and "CANCEL INVITE never read" in why


def test_a_stop_ends_the_try_at_once():
    game = _Game()
    game.stop = True
    (outcome, _why), _nav = _try(game)
    assert outcome == ta.STOPPED and game.clicks == []


def test_the_try_has_no_way_to_press_escape():
    """ESC on the lobby opens Exit to Desktop (ADR 166): the way back is the page's arrow."""
    source = inspect.getsource(ta)
    assert "press_escape" not in source and "keyboard" not in source
    for trip in (InviteNavigation, ta.AllowInvitesNavigation):
        assert list(inspect.signature(trip).parameters)[:5] == [
            "crops", "grab_frame", "ocr", "click", "stop"]


# -- the member's visit to ALLOW PARTY INVITES FROM ---------------------------------

def _visit(game):
    clock = _Clock()
    navigation = ta.AllowInvitesNavigation(_crops(), game.grab, game.ocr, game.click,
                                           lambda: game.stop, step_timeout_s=4.0,
                                           sleep_fn=clock.sleep, clock=clock)
    return navigation.run(), navigation


def test_the_member_turns_dont_allow_invites_to_all_players_and_goes_back():
    """2026-12-23 18:18:49: the leader's INVITE went to a member set to DON'T ALLOW
    INVITES; CANCEL INVITE never read and the member never joined."""
    game = _Game(choice=1)
    (outcome, why), navigation = _visit(game)
    assert outcome == ta.ALLOWED, why
    assert game.clicks == [ta.PARTY_PANEL, ta.SETTING, ta.BACK]
    assert game.setting == ta.ALL_PLAYERS and game.screen == "lobby"
    assert why == f"invites from {_DONT} > ALL PLAYERS in 1 arrow click"
    assert navigation.setting_frame == "invite"


def test_a_member_that_allows_all_players_clicks_no_arrow():
    game = _Game()
    (outcome, why), _nav = _visit(game)
    assert (outcome, why) == (ta.ALLOWED, "invites from ALL PLAYERS")
    assert game.clicks == [ta.PARTY_PANEL, ta.BACK]


def test_a_list_that_does_not_wrap_is_walked_back_by_the_left_arrow():
    game = _Game(choices=(ta.ALL_PLAYERS, "FRIENDS ONLY", _DONT), choice=2, wraps=False)
    (outcome, why), _nav = _visit(game)
    assert outcome == ta.ALLOWED, why
    assert game.clicks.count(ta.SETTING) == 3           # the right arrow did nothing
    assert game.setting == ta.ALL_PLAYERS
    assert why == f"invites from {_DONT} > FRIENDS ONLY > ALL PLAYERS in 3 arrow clicks"


def test_the_right_arrow_goes_round_a_list_that_wraps():
    game = _Game(choices=(ta.ALL_PLAYERS, "FRIENDS ONLY", "SQUADRON ONLY", _DONT), choice=1)
    (outcome, _why), _nav = _visit(game)
    assert outcome == ta.ALLOWED and game.clicks.count(ta.SETTING) == 3


def test_a_setting_that_never_reads_all_players_stops_and_goes_back():
    game = _Game(choices=("FRIENDS ONLY", _DONT), choice=1)
    (outcome, why), _nav = _visit(game)
    assert outcome == ta.FAILED and why.endswith(", not ALL PLAYERS")
    assert game.clicks.count(ta.SETTING) == ta.SETTING_CLICKS
    assert game.clicks[-1] == ta.BACK and game.screen == "lobby"


def test_a_setting_that_does_not_read_is_never_clicked():
    game = _Game(choice=1, setting_reads=False)
    (outcome, why), _nav = _visit(game)
    assert (outcome, why) == (ta.FAILED, "ALLOW PARTY INVITES FROM not read")
    assert game.clicks == [ta.PARTY_PANEL, ta.BACK]


@pytest.mark.parametrize("invite_at, clicks", [
    (1, []),                                            # before the visit's first look
    (2, [ta.PARTY_PANEL]),                              # as INVITE PLAYERS was to open
    (3, [ta.PARTY_PANEL]),                              # on the page, before its setting reads
    (4, [ta.PARTY_PANEL])])                             # after the setting, before the way back
def test_an_invite_during_the_visit_ends_it_for_the_quick_scan(invite_at, clicks):
    """2026-12-26 04:23:44 (Anomaly 033): the dialog covered the third machine's visit for
    35 s. The quick-scan, which accepts it, waits while a visit runs, and an ESC took it."""
    game = _Game(choice=1, invite_at=invite_at)
    clock = _Clock()
    navigation = ta.AllowInvitesNavigation(_crops(), game.grab, game.ocr, game.click,
                                           lambda: False, 4.0, clock.sleep, clock)
    outcome, why = navigation.run()
    assert outcome == ta.INVITE_SHOWN and "the lobby scan answers it" in why
    assert clock.t < 1.0 and game.screen == "invited"
    assert [c for c in game.clicks if c != ta.SETTING] == clicks


def test_a_visit_without_the_dialog_s_crop_reads_as_before():
    game = _Game(invite_at=2)
    crops = _crops()
    del crops[ta.INVITE_DIALOG]
    clock = _Clock()
    outcome, why = ta.AllowInvitesNavigation(crops, game.grab, game.ocr, game.click,
                                             lambda: False, 4.0, clock.sleep, clock).run()
    assert outcome == ta.FAILED and "NOT back in the lobby" in why
    assert ta.INVITE_DIALOG not in ta.CROPS             # the team flies without it


def test_the_leader_s_try_does_not_look_for_an_invite():
    """It accepts none (D11), and the quick-scan rejects one once the try is over."""
    (outcome, why), _nav = _try(_Game(invite_at=2))
    assert outcome == ta.FAILED and "INVITE PLAYERS did not open" in why


def test_the_visit_starts_only_from_the_solo_lobby_and_ends_at_a_stop():
    game = _Game(screen="end screen", choice=1)
    (outcome, why), _nav = _visit(game)
    assert outcome == ta.FAILED and "not on screen" in why and game.clicks == []
    stopped = _Game(choice=1)
    stopped.stop = True
    assert _visit(stopped)[0][0] == ta.STOPPED and stopped.clicks == []


@pytest.mark.parametrize("read, allows", [
    ("ALL PLAYERS", True), ("ALL PLAYER5", True), ("AlL PLAYERS", True),
    (_DONT, False), ("FRIENDS ONLY", False), ("ALL", False)])
def test_all_players_is_known_through_a_misread_letter(read, allows):
    assert ta.same_words(read, ta.ALL_PLAYERS) is allows


# -- the schedule --------------------------------------------------------------------

class _Answer:
    """A try that comes to `outcome` at once."""

    def __init__(self, outcome):
        self.outcome = outcome

    def run(self):
        return self.outcome, "why"


def test_the_leader_is_due_at_once_and_again_after_the_retry():
    clock = _Clock()
    alpha = Team(ta.LEADER, "alpha", retry_after_s=60.0, clock=clock)
    assert alpha.due() and alpha.holds_play() and not alpha.active()
    done = []
    alpha.start(_Answer(ta.NOT_JOINED), lambda *a: done.append(a)).join(timeout=5)
    assert done and not alpha.active() and not alpha.due()
    assert alpha.holds_play()                           # not joined: PLAY stays held
    clock.t += 60.0
    assert alpha.due()


def test_play_stays_held_from_due_through_the_try():
    alpha = Team(ta.LEADER, "alpha")
    assert alpha.holds_play()
    alpha._active.set()                              # what start() sets first
    assert alpha.holds_play() and alpha.holds_lobby() and not alpha.due()


def test_the_leader_stops_after_five_failed_tries_in_a_row(caplog):
    clock = _Clock()
    alpha = Team(ta.LEADER, "alpha", retry_after_s=0.0, clock=clock)
    for outcome in (ta.FAILED, ta.FAILED, ta.OFFLINE, ta.FAILED, ta.FAILED, ta.FAILED, ta.FAILED):
        assert alpha.due()
        alpha.start(_Answer(outcome), lambda *a: None).join(timeout=5)
    assert alpha.failures == 4 and alpha.due()          # the offline try reset the count
    with caplog.at_level(logging.WARNING, logger="wingman.teams"):
        alpha.start(_Answer(ta.FAILED), lambda *a: None).join(timeout=5)
    assert not alpha.due() and "no more invites" in caplog.text
    assert "PLAY is no longer held" in caplog.text
    assert not alpha.holds_play() and not alpha.holds_lobby()   # a page it cannot work: flies


def test_a_stopped_try_books_nothing():
    clock = _Clock()
    alpha = Team(ta.LEADER, "alpha", retry_after_s=60.0, clock=clock)
    alpha.start(_Answer(ta.STOPPED), lambda *a: None).join(timeout=5)
    assert alpha.due()


def test_a_try_that_raises_still_ends_and_reports():
    class _Raises:
        def run(self):
            raise RuntimeError("boom")
    alpha = Team(ta.LEADER, "alpha")
    done = []
    alpha.start(_Raises(), lambda *a: done.append(a)).join(timeout=5)
    assert done[0][0] == ta.FAILED and not alpha.active()


def _waiting_member(clock, **kwargs):
    """A member whose setting has read ALL PLAYERS this session: its wait alone holds PLAY."""
    member = Team(ta.MEMBER, "alpha", clock=clock, **kwargs)
    member.invites_allowed = True
    return member


def test_the_member_visits_its_setting_until_it_reads_all_players_once_a_session():
    clock = _Clock()
    alpha = Team(ta.MEMBER, "alpha", retry_after_s=60.0, clock=clock)
    assert alpha.due() and alpha.holds_play()
    alpha.start(_Answer(ta.FAILED), lambda *a: None).join(timeout=5)
    assert not alpha.due() and not alpha.invites_allowed
    clock.t += 60.0
    assert alpha.due()
    alpha.start(_Answer(ta.ALLOWED), lambda *a: None).join(timeout=5)
    clock.t += 3600.0
    assert alpha.invites_allowed and not alpha.due() and alpha.failures == 0


def test_a_member_already_in_a_party_needs_no_visit():
    alpha = Team(ta.MEMBER, "alpha", retry_after_s=0.0)
    alpha.start(_Answer(ta.IN_PARTY), lambda *a: None).join(timeout=5)
    assert alpha.invites_allowed and not alpha.due()


def test_the_member_stops_visiting_after_five_failed_visits(caplog):
    alpha = Team(ta.MEMBER, "alpha", retry_after_s=0.0)
    with caplog.at_level(logging.WARNING, logger="wingman.teams"):
        for _ in range(ta.MAX_FAILURES):
            assert alpha.due()
            alpha.start(_Answer(ta.FAILED), lambda *a: None).join(timeout=5)
    assert not alpha.due() and "no more visits to INVITE PLAYERS" in caplog.text
    assert not alpha.holds_play()


def test_the_member_holds_play_and_the_lobby_through_its_visit_and_after_it():
    clock = _Clock()
    alpha = Team(ta.MEMBER, "alpha", clock=clock)
    assert alpha.holds_play()                        # alone, and the visit due
    alpha._active.set()                              # what start() sets first
    clock.t += 100.0
    assert alpha.holds_play() and alpha.holds_lobby() and not alpha.due()
    alpha._active.clear()
    alpha.invites_allowed = True
    assert alpha.holds_play() and alpha.holds_lobby()  # still alone: the leader's invite next


@pytest.mark.parametrize("outcome", [ta.INVITE_SHOWN, ta.ALLOWED, ta.FAILED])
def test_a_visit_that_began_before_the_first_ask_leaves_the_lobby_held(outcome):
    """2026-12-26 (Anomaly 033): main started the visit off the first PLAY, before the
    quick-scan had asked. At its end nothing held the lobby, and the escape loop's ESC
    closed the leader's invite a second later (04:24:20)."""
    clock = _Clock()
    delta = Team(ta.MEMBER, "delta", clock=clock, size=3)
    assert not delta.holds_lobby()                      # no ask yet
    delta.start(_Answer(outcome), lambda *a: None).join(timeout=5)
    clock.t += 45.0
    assert delta.holds_lobby() and delta.holds_play()


def test_an_invite_shown_keeps_the_lobby_while_it_is_answered_and_is_no_failed_visit():
    clock = _Clock()

    class _Slow(_Answer):
        def run(self):
            clock.t += ta.NEW_LOBBY_GAP_S - 1           # the hold from the start, nearly over
            return super().run()

    alpha = Team(ta.MEMBER, "alpha", retry_after_s=60.0, clock=clock)
    alpha.failures = 2
    alpha.start(_Slow(ta.INVITE_SHOWN), lambda *a: None).join(timeout=5)
    clock.t += 59.0
    assert alpha.holds_lobby() and alpha.failures == 0 and not alpha.due()
    clock.t += 1.0
    assert alpha.due()                                  # its setting has not read yet


def test_a_leader_s_try_from_the_partys_lobby_is_no_ask_about_play(caplog):
    clock = _Clock()
    delta = Team(ta.LEADER, "delta", clock=clock, size=3, count_party=lambda: 2)
    assert delta.holds_ready()
    with caplog.at_level(logging.INFO, logger="wingman.teams"):
        delta.start(_Answer(ta.NOT_JOINED), lambda *a: None).join(timeout=5)
    assert "PLAY held" not in caplog.text


@pytest.mark.parametrize("role", [ta.LEADER, ta.MEMBER])
def test_a_seat_alone_never_clicks_play_however_long_its_partner_takes(role, caplog):
    """Operator, 2026-12-23: "do not click play if in team mode until team member joins".
    At 19:21:42 the leader flew alone after its join wait, and the member was due to after
    480 s. Two hours of the quick-scan's asks, about one every 13 s: never let go."""
    clock = _Clock()
    alpha = _waiting_member(clock) if role == ta.MEMBER else Team(role, "alpha", clock=clock)
    alpha._next_try = float("inf")                   # no try or visit due: the hold alone
    with caplog.at_level(logging.INFO, logger="wingman.teams"):
        while clock.t < 7200.0:
            assert alpha.holds_play()
            clock.t += 12.9
            assert alpha.holds_lobby()               # between asks: no ESC, no liveness stop
            clock.t += 0.1
    assert caplog.text.count("PLAY held in this lobby until") == 1
    assert "flying this round alone" not in caplog.text


def test_each_new_lobby_is_logged_once():
    clock = _Clock()
    alpha = _waiting_member(clock)
    alpha.holds_play()
    clock.t += ta.NEW_LOBBY_GAP_S - 1                   # a popup over PLAY a while
    alpha.holds_play()
    clock.t += 2 * ta.NEW_LOBBY_GAP_S                  # PLAY gone: a round flown
    assert not alpha.holds_lobby()                      # and nothing kept on purpose meanwhile
    with pytest.MonkeyPatch.context() as mp:
        said = []
        mp.setattr(ta.logger, "info", lambda msg, *a: said.append(msg % a))
        assert alpha.holds_play()
    assert said == ["TEAM ALPHA: PLAY held in this lobby until the leader's invite is "
                    "accepted (ADR 256)"]


def test_a_slow_quick_scan_keeps_the_lobby_held_between_asks():
    """Impulse, 2026-12-23: the quick-scan asked every 12 to 28 s. Between asks the lobby
    must stay held, or the escape loop presses ESC into Exit to Desktop (17:19:29)."""
    clock = _Clock()
    alpha = _waiting_member(clock)
    for _ in range(40):
        assert alpha.holds_play()
        clock.t += 27.9
        assert alpha.holds_lobby()
        clock.t += 0.1


@pytest.mark.parametrize("role, outcome", [(ta.LEADER, ta.JOINED), (ta.LEADER, ta.IN_PARTY),
                                           (ta.MEMBER, ta.IN_PARTY)])
def test_a_seat_found_in_its_party_lets_go_of_play_in_that_lobby_only(role, outcome):
    """A party's lobby shows READY (19:26:13, 19:26:22). Should it show PLAY, the try that
    found the party lets PLAY go, so a party is never kept waiting on its own hold."""
    clock = _Clock()
    alpha = Team(role, "alpha", retry_after_s=60.0, clock=clock)
    assert alpha.holds_play()
    alpha.start(_Answer(outcome), lambda *a: None).join(timeout=5)
    assert not alpha.holds_play() and not alpha.holds_lobby()
    clock.t += ta.NEW_LOBBY_GAP_S + 1                   # a round later, PLAY again: alone
    alpha._next_try = float("inf")
    assert alpha.holds_play() and alpha.holds_lobby()


def test_asking_whether_the_lobby_is_held_starts_no_wait():
    clock = _Clock()
    alpha = Team(ta.MEMBER, "alpha", clock=clock)
    for _ in range(3):
        assert not alpha.holds_lobby()
        clock.t += 30.0
    assert alpha.holds_play()                           # the quick-scan's own ask starts it


def test_no_seat_never_holds():
    nobody = Team()
    assert not (nobody.due() or nobody.active() or nobody.holds_play() or nobody.holds_lobby())


# -- the lobby's errands, as one -----------------------------------------------------

class _Errand:
    def __init__(self, due=False, active=False, holds=False, lobby=False, ready=False,
                 due_in_party=False):
        self._due, self._active, self._holds, self._lobby = due, active, holds, lobby
        self._ready, self._due_in_party = ready, due_in_party
        self.asked = 0
        self.started = 0

    def due(self):
        return self._due

    def active(self):
        return self._active

    def holds_play(self):
        self.asked += 1
        return self._holds

    def holds_lobby(self):
        return self._lobby

    def holds_ready(self):
        return self._ready

    def due_in_party(self):
        return self._due_in_party

    def holds_unready(self):
        return False

    def start(self):
        self.started += 1


def test_the_startup_watchdog_does_not_count_a_lobby_kept_on_purpose():
    """Anomaly 031: the member waited 480 s, began matchmaking at 18:06:31, and the
    watchdog's 600 s from startup (17:57:38) ended the session in GAME_STARTING at
    18:07:40. The server formed the match anyway, and the relaunch dropped into it."""
    clock = _Clock()
    member = _Errand(lobby=True)
    errands = LobbyErrands((member, member.start), clock=clock)
    startup = clock.t
    clock.t += 20.0                                     # the game up, the lobby read
    for _ in range(48):                                 # the wait, asked every 10 s
        clock.t += 10.0
        assert errands.unheld_for(startup) == 0.0
    member._lobby = False                               # no invite: PLAY clicked
    clock.t += 72.0
    assert errands.unheld_for(startup) == pytest.approx(72.0)
    nobody = LobbyErrands((_Errand(), None), clock=clock)
    assert nobody.unheld_for(startup) == pytest.approx(clock.t - startup)  # from startup


def test_no_watchdog_counts_a_lobby_the_operator_holds():
    """SAF-001.5. The startup watchdog ends wingman 600 s after launch without a battle, and
    an operator chatting in lobby manual since then would come back to a dead session."""
    clock, held = _Clock(), [True]
    errands = LobbyErrands((_Errand(), None), clock=clock, operator_holds=lambda: held[0])
    startup = clock.t
    clock.t += 900.0
    assert errands.holds_lobby() and errands.unheld_for(startup) == 0.0
    assert not errands.holds_play() and not errands.active(), "wingman has no errand of its own"
    held[0] = False
    clock.t += 5.0
    assert not errands.holds_lobby() and errands.unheld_for(startup) == pytest.approx(5.0)


def test_main_s_startup_watchdog_asks_the_errands():
    assert "and errands.unheld_for(startup_time) > startup_stall_exit_after_s):" in MAIN_SRC


def test_every_errand_is_asked_about_play():
    first, second = _Errand(holds=True), _Errand()
    errands = LobbyErrands((first, first.start), (second, second.start))
    assert errands.holds_play() and first.asked == 1 and second.asked == 1


def test_one_errand_at_a_time_and_the_first_due_goes_first():
    first, second = _Errand(due=True), _Errand(due=True)
    errands = LobbyErrands((first, first.start), (second, second.start))
    errands.start_due()
    assert (first.started, second.started) == (1, 0)
    first._due, first._active = False, True
    assert not errands.due() and errands.active()
    errands.start_due()
    assert second.started == 0
    assert LobbyErrands((_Errand(lobby=True), None)).holds_lobby()


# -- this session's seat ------------------------------------------------------------

_NAMES = {"main": "🄼🄾🄱🄸🅄🅂1", "acct1": "🄼🄾🄱🄸🅄🅂0", "acct2": "🄼🄾🄱🄸🅄🅂2",
          "acct3": "🄼🄾🄱🄸🅄🅂3"}
_ROSTER = {"alpha": {"leader": "acct1", "member": "acct3"},
           "bravo": {"leader": "main", "member": "acct2"}}


def _teams(**over):
    return {"enabled": True, "names": dict(_NAMES), "roster": dict(_ROSTER), **over}


@pytest.mark.parametrize("environ, account", [
    ({}, "main"), ({"WINGMAN_ACCOUNT": ""}, "main"),          # make r1 sets none
    ({"WINGMAN_ACCOUNT": "acct1"}, "acct1"), ({"WINGMAN_ACCOUNT": "acct2"}, "acct2")])
def test_the_session_is_named_by_its_account_and_make_r1s_is_main(environ, account):
    assert ta.session_account(environ) == account


@pytest.mark.parametrize("account, team, seat", [
    ("acct1", "alpha", Seat("alpha", ta.LEADER, (PartnerName.parse("🄼🄾🄱🄸🅄🅂3"),))),   # make r
    ("acct3", "alpha", Seat("alpha", ta.MEMBER)),                                       # make r3
    ("main", "bravo", Seat("bravo", ta.LEADER, (PartnerName.parse("🄼🄾🄱🄸🅄🅂2"),))),    # make r1
    ("acct2", "bravo", Seat("bravo", ta.MEMBER)),                                       # make r2
    ("acct4", "alpha", None)])                                                       # make r4
def test_each_account_takes_its_seat_in_the_roster(account, team, seat):
    assert ta.find_seat(_teams(), account, team) == seat


def test_an_account_seated_twice_in_a_team_or_a_member_with_no_name_takes_no_seat(caplog):
    twice = _teams(roster={**_ROSTER, "bravo": {"leader": "acct2", "member": "acct2"}})
    with caplog.at_level(logging.WARNING, logger="wingman.teams"):
        assert ta.find_seat(twice, "acct2", "bravo") is None
        assert ta.find_seat(_teams(names={"acct3": "🄼🄾🄱🄸🅄🅂3"}), "main", "bravo") is None
    assert "acct2 has two seats in one team: bravo's leader, bravo's member" in caplog.text
    assert "team bravo's member acct2 has no name in teams.names" in caplog.text
    assert ta.find_seat(twice, "acct1", "alpha").team == "alpha"    # the others keep theirs
    assert ta.find_seat({}, "acct1", "alpha") is None


# Team charlie, `make r4` with `make r3` (operator, 2026-12-24): acct3 is alpha's member too.
_CHARLIE = {**_ROSTER, "charlie": {"leader": "acct4", "member": "acct3"}}


@pytest.mark.parametrize("environ, name", [
    ({}, None), ({"WINGMAN_TEAM": ""}, None), ({"WINGMAN_TEAM": "charlie"}, "charlie")])
def test_the_session_is_told_its_team_by_wingman_team(environ, name):
    assert ta.session_team(environ) == name


@pytest.mark.parametrize("account, wingman_team, seat", [
    ("acct4", "charlie", Seat("charlie", ta.LEADER, (PartnerName.parse("🄼🄾🄱🄸🅄🅂3"),))),
    ("acct3", "charlie", Seat("charlie", ta.MEMBER)),
    ("acct3", "alpha", Seat("alpha", ta.MEMBER)),
    ("acct4", None, None), ("acct3", None, None),           # a plain `make rN`: solo (D13)
    ("acct1", None, None), ("acct1", "", None)])
def test_a_session_takes_the_seat_of_the_team_it_was_started_for_and_no_other(
        monkeypatch, account, wingman_team, seat):
    if wingman_team is None:
        monkeypatch.delenv("WINGMAN_TEAM", raising=False)
    else:
        monkeypatch.setenv("WINGMAN_TEAM", wingman_team)
    assert ta.session_seat({"teams": _teams(roster=_CHARLIE)}, True, account) == seat


def test_a_plain_make_rn_invites_nobody_and_says_it_flies_solo(monkeypatch, caplog):
    """Operator, 2026-12-24: "normal 'make r4' should run without inviting others". Started
    from its icon at 01:23, acct4 led charlie and invited acct3."""
    monkeypatch.delenv("WINGMAN_TEAM", raising=False)
    with caplog.at_level(logging.INFO, logger="wingman.teams"):
        team = _build(_teams(roster=_CHARLIE), "acct4", team=None)[0]
        policy = ta.invite_policy({"teams": _teams(roster=_CHARLIE), "accept_invite": True},
                                  True, "acct4")
    assert team.role is None and not team.due()
    assert not team.holds_play() and not team.holds_lobby()     # PLAY is clicked at once
    assert policy.seat is None                                  # accept_invite decides
    assert "TEAMS: acct4 flies solo" in caplog.text and "leads" not in caplog.text


def test_a_seat_refused_says_why(caplog):
    with caplog.at_level(logging.INFO, logger="wingman.teams"):
        assert ta.find_seat(_teams(roster=_CHARLIE), "acct1", "charlie") is None
    assert ("WINGMAN_TEAM is charlie, and teams.roster gives acct1 no seat in it (its seats: "
            "alpha's leader)") in caplog.text
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="wingman.teams"):
        ta.find_seat(_teams(roster=_CHARLIE), "acct3", "charlie")
    assert caplog.text == ""                                # its team was named: nothing to say


def test_a_seat_is_taken_only_live_and_once_teams_are_enabled(monkeypatch, caplog):
    monkeypatch.setenv("WINGMAN_TEAM", "bravo")
    assert ta.session_seat({"teams": _teams()}, True, "main").team == "bravo"
    assert ta.session_seat({"teams": _teams()}, False, "main") is None
    with caplog.at_level(logging.INFO, logger="wingman.teams"):
        assert ta.session_seat({"teams": _teams(enabled=False)}, True, "main") is None
    assert ("teams.enabled is false; this session (main) would be team bravo's leader"
            in caplog.text)
    assert ta.session_seat({}, True, "main") is None


def _build(teams, account="acct1", live=True, crops=None, team="alpha"):
    """The errand of a session started for `team`; None is a plain `make rN`."""
    with patch.dict(os.environ, {"WINGMAN_TEAM": team or ""}):
        return ta.build({"teams": teams}, _crops() if crops is None else crops,
                        lambda: None, lambda *a: None, lambda *a, **k: None, lambda: False,
                        live, account)


def test_each_session_builds_its_own_teams_errand(caplog):
    with caplog.at_level(logging.INFO, logger="wingman.teams"):
        leader = _build(_teams(), "main", team="bravo")[0]
        member = _build(_teams(), "acct3")[0]
    assert (leader.role, leader.name, leader.tag) == (ta.LEADER, "bravo", "TEAM BRAVO")
    assert (member.role, member.name) == (ta.MEMBER, "alpha")
    assert "TEAM BRAVO: main leads — invites 🄼🄾🄱🄸🅄🅂2 from each solo lobby" in caplog.text
    assert ("TEAM ALPHA: acct3 is the member — allows party invites from ALL PLAYERS, and "
            "never clicks PLAY alone") in caplog.text
    assert "every 60s until it joins, and never clicks PLAY alone" in caplog.text
    assert _build(_teams(), "acct4")[0].role is None


def test_no_seat_without_a_live_run_teams_enabled_or_the_crops():
    assert _build(_teams(), live=False)[0].role is None
    assert _build(_teams(enabled=False))[0].role is None
    crops = _crops()
    del crops[ta.BACK]
    assert _build(_teams(), crops=crops)[0].role is None
    assert _build({})[0].role is None


def test_a_leaders_try_starts_reports_and_frees_the_lobby(caplog):
    alpha, start = _build(_teams(capture=False))
    with caplog.at_level(logging.INFO, logger="wingman.teams"):
        start().join(timeout=5)
    assert not alpha.active()
    assert "TEAM ALPHA: opening INVITE PLAYERS to invite 🄼🄾🄱🄸🅄🅂3" in caplog.text
    assert "TEAM ALPHA: failed — the solo lobby is not on screen" in caplog.text


def test_a_members_visit_starts_reports_and_frees_the_lobby(caplog):
    alpha, start = _build(_teams(capture=False), "acct3")
    assert alpha.due()
    with caplog.at_level(logging.INFO, logger="wingman.teams"):
        start().join(timeout=5)
    assert not alpha.active() and not alpha.invites_allowed and alpha.failures == 1
    assert ("TEAM ALPHA: opening INVITE PLAYERS to allow party invites from ALL PLAYERS"
            in caplog.text)
    assert "TEAM ALPHA: failed — the solo lobby is not on screen (ADR 256)" in caplog.text


def test_a_visit_is_logged_and_the_frame_its_setting_read_on_kept(caplog):
    class _Nav:
        setting_frame = np.zeros((4, 4, 3), np.uint8)
        last_frame = None
    saved = []
    why = f"invites from {_DONT} > ALL PLAYERS in 1 arrow click"
    with caplog.at_level(logging.INFO, logger="wingman.teams"):
        ta.note_visit("TEAM ALPHA", ta.ALLOWED, why, _Nav(), lambda f, n: saved.append(n),
                      stamp="20261223_190000")
    assert saved == ["20261223_190000_alpha_setting-invites-allowed"]
    assert f"TEAM ALPHA: invites allowed — {why} (ADR 256)" in caplog.text


def test_a_try_is_logged_with_its_rows_and_its_frame_kept(caplog):
    class _Nav:
        rows = [_ONLINE._replace(status="Offline", online=False)]
        rows_frame = np.zeros((4, 4, 3), np.uint8)
        last_frame = None
    saved = []
    with caplog.at_level(logging.INFO, logger="wingman.teams"):
        ta.note_try("TEAM BRAVO", ta.OFFLINE, "🄼🄾🄱🄸🅄🅂2 is offline", _Nav(),
                    lambda f, n: saved.append(n), stamp="20261223_160000")
    assert saved == ["20261223_160000_bravo_offline"]
    assert ("TEAM BRAVO: offline — 🄼🄾🄱🄸🅄🅂2 is offline. Rows: 6 boxed + '3' offline"
            in caplog.text)


# -- the config ----------------------------------------------------------------------

def test_the_shipped_config_seats_nobody_and_declares_each_default_once():
    cfg = yaml.safe_load(Path("wingman/config.yaml").read_text(encoding="utf-8"))
    section = cfg["teams"]
    assert section["enabled"] is False and section["names"] == {} and section["roster"] == {}
    for key, value in section.items():
        if key not in ("names", "roster"):           # keyed by the operator's own names
            assert schema_default(f"teams.{key}") == value, key
    assert validate_config(cfg) == []


def test_a_roster_entry_needs_its_leader_and_takes_one_member_or_several():
    def problems(teams):
        return [p for p in validate_config({"teams": teams}) if p.startswith("teams")]
    assert problems(_teams()) == []
    assert problems({"roster": {"alpha": {"member": "acct3"}}}) == [
        "teams.roster.alpha.leader: required key is missing"]
    assert problems({"roster": {"delta": {"leader": "acct1", "members": {
        "acct2": "peer", "acct3": "other"}}}}) == []                 # ADR 267
    assert problems({"roster": {"delta": {"leader": "acct1", "members": ["acct2"]}}}) != []
    assert problems({"roster": {"alpha": {"leader": "acct1", "member": "acct3",
                                          "partner": "x"}}})[0].startswith(
        "teams.roster.alpha.partner: unknown key")
    assert problems({"names": {"acct1": 0}}) != []


def test_main_runs_both_errands_through_one_and_asks_teams_about_invites():
    assert "errands = lobby_errands.build(" in MAIN_SRC
    assert "errands.start_due(solo)" in MAIN_SRC
    assert "squadron.active()" not in MAIN_SRC.split("def main(")[1]
    # D11: which invites each seat takes (tests/test_team_invites.py).
    assert ("invite_policy = teams.invite_policy(cfg, not replay_mode and not capture_mode)"
            in MAIN_SRC)
    # A member's wait is not a stall to the liveness guard (2026-12-23: ERROR at 300 s).
    assert "LivenessGuard(cfg.get(\"liveness_guard\", {}), holds=errands.holds_lobby)" in MAIN_SRC
    # Each session takes the seat of its own account, in the team it was started for.
    source = Path("wingman/lobby_errands.py").read_text(encoding="utf-8")
    assert "teams.session_account()" in source


# -- real OCR on the archived screens ------------------------------------------------

_CORPUS = Path(__file__).parent / "fixtures" / "teams"


def _load(name):
    path = _CORPUS / name
    if not path.exists():
        pytest.skip(f"{path} not present")
    return cv2.imread(str(path))


@pytest.mark.parametrize("name, middles", [
    ("invite_players_mobius2_online_mobius1_offline.png", (172, 420)),
    ("invite_players_live_layout_mobius3_online_mobius1_offline.png", (139, 581))])
def test_the_names_column_holds_our_squares_at_both_scales(name, middles):
    """No OCR: our rows' six squares lie in TEAM_INVITE_NAMES at the page's two scales.
    On 2026-12-23 the column (0.395 to 0.505) missed the live page's names (545 to
    770 px), and the leader read 12 rows with no name in any (17:17:48)."""
    frame, crops = _load(name), _crops()
    reader = _Reader(*[[("0", 0, 0, 1, 1)]] * len(middles))
    assert [ta._row_name(reader, frame, crops[ta.INVITE_NAMES], [], middle, "3")[0]
            for middle in middles] == [6, 6]


@pytest.mark.parametrize("name, bar", [
    ("invite_players_setting_all_players.png", (46, 165, 257, 33)),
    ("invite_players_setting_dont_allow_right_arrow_hovered.png", (46, 165, 257, 33)),
    ("invite_players_mobius2_online_mobius1_offline.png", (65, 209, 367, 47))])
def test_the_settings_bar_is_found_at_both_scales_and_under_the_pointer(name, bar):
    """No OCR. The operator's 2026-12-23 screens: the arrow under the pointer is grey
    (113, 115, 115), and the bar counted in black alone ended 31 px short of it, so
    the right arrow would have been looked for on the words."""
    assert tuple(ta.setting_bar(_load(name), _crops()[ta.SETTING])) == bar


@pytest.mark.parametrize("name", ["lobby_party_1_of_5.png", "lobby_party_2_of_5.png"])
def test_the_lobby_has_no_settings_bar(name):
    assert ta.setting_bar(_load(name), _crops()[ta.SETTING]) is None


def test_the_setting_reads_between_its_arrows_and_clicks_inside_them():
    frame, crops = _load("invite_players_setting_all_players.png"), _crops()
    reader = _Reader([("ALL PLAYERS", 30, 5, 170, 28)])
    setting = ta.read_invites_setting(reader, frame, crops[ta.SETTING])
    assert setting.value == "ALL PLAYERS"
    assert abs(reader.images[0].shape[1] - (257 - 2 * 36)) <= 2      # the words, no arrow

    def middle(box):
        return ((box.x1 + box.x2) / 2 * 1920, (box.y1 + box.y2) / 2 * 1200)

    assert middle(setting.next) == pytest.approx((285, 181.5), abs=2)
    assert middle(setting.previous) == pytest.approx((64, 181.5), abs=2)
    assert ta.read_invites_setting(_Reader([]), frame, crops[ta.SETTING]) is None


def test_the_settings_crop_stops_above_invite_squadron_at_both_scales():
    """INVITE SQUADRON, under the setting, messages the whole squadron: 295 px down at
    the live scale and 395 at the other. No bar, so no arrow, is sought down there."""
    crop = _crops()[ta.SETTING]
    assert crop.y2 * 1200 < 295
    assert crop.y1 * 1200 <= 165 and crop.y2 * 1200 >= 256          # both scales' bars
    assert crop.x1 * 1920 <= 46 and crop.x2 * 1920 >= 432


@pytest.fixture(scope="module")
def reader():
    easyocr = pytest.importorskip("easyocr")
    return easyocr.Reader(["en"], gpu=False, verbose=False)


@pytest.mark.slow
@pytest.mark.parametrize("name, value", [
    ("invite_players_setting_all_players.png", "ALLPLAYERS"),
    ("invite_players_setting_dont_allow_right_arrow_hovered.png", "DONTALLOWINVITES"),
    ("invite_players_mobius2_online_mobius1_offline.png", "ALLPLAYERS")])
def test_the_setting_reads_all_players_or_dont_allow_invites(reader, name, value):
    setting = ta.read_invites_setting(reader, _load(name), _crops()[ta.SETTING])
    assert setting is not None and ta.letters(setting.value) == value
    assert ta.same_words(setting.value, ta.ALL_PLAYERS) is (value == "ALLPLAYERS")


@pytest.mark.slow
def test_invite_players_reads_our_accounts_rows_on_the_live_page(reader):
    """2026-12-23 17:17:48, the leader's first try: 🄼🄾🄱🄸🅄🅂3 online on its own,
    three friends' rows (blacked out in the fixture), 🄼🄾🄱🄸🅄🅂1 offline."""
    frame = _load("invite_players_live_layout_mobius3_online_mobius1_offline.png")
    crops = _crops()
    assert ta.shows(reader, frame, crops[ta.TITLE], "INVITE PLAYERS")
    rows = ta.read_rows(reader, frame, crops, "3")
    assert len(rows) == 5
    assert [(r.online, r.boxed, r.name, r.button) for r in rows if r.boxed] == [
        (True, 6, "3", ta.INVITE), (False, 6, "1", ta.INVITE)]
    member = [r for r in rows if matches(r, PartnerName.parse("🄼🄾🄱🄸🅄🅂3"))]
    assert len(member) == 1 and "ONLINE" in ta.letters(member[0].status)
    assert "MATCH" not in ta.letters(member[0].status)


@pytest.mark.slow
def test_invite_players_reads_our_accounts_rows(reader):
    """2026-10-11 (STALL_INVITE_PLAYERS.png): 🄼🄾🄱🄸🅄🅂2 online in a match, 🄼🄾🄱🄸🅄🅂1
    offline. OCR alone read their names as `MMpo]p]Q@]ls]2` and `MpoJ][ J@u]lsh`."""
    frame, crops = _load("invite_players_mobius2_online_mobius1_offline.png"), _crops()
    assert ta.shows(reader, frame, crops[ta.TITLE], "INVITE PLAYERS")
    rows = ta.read_rows(reader, frame, crops, "3")
    assert [(r.online, r.boxed, r.name, r.button) for r in rows] == [
        (True, 6, "2", ta.INVITE), (False, 6, "1", ta.INVITE)]
    assert "MATCH" in ta.letters(rows[0].status) and "OFFLINE" in ta.letters(rows[1].status)
    assert [matches(r, PartnerName.parse("🄼🄾🄱🄸🅄🅂2")) for r in rows] == [True, False]
    assert not any(matches(r, PartnerName.parse("🄼🄾🄱🄸🅄🅂3")) for r in rows)


@pytest.mark.slow
@pytest.mark.parametrize("name, size, play, ready, invite_y", [
    ("lobby_party_1_of_5.png", 1, True, False, (0.155, 0.175)),
    ("lobby_party_2_of_5.png", 2, False, True, (0.199, 0.216))])
def test_the_party_panel_reads_its_size_and_where_to_invite(reader, name, size, play, ready,
                                                            invite_y):
    frame, crops = _load(name), _crops()
    assert ta.party_size(reader, frame, crops[ta.PARTY_PANEL]) == size
    box = ta.word_box(reader, frame, crops[ta.PARTY_PANEL], "INVITE TO PARTY")
    assert box is not None
    assert box.y1 == pytest.approx(invite_y[0], abs=0.01)
    assert box.y2 == pytest.approx(invite_y[1], abs=0.01)
    assert ta.shows(reader, frame, crops[ta.PLAY], "PLAY") == play
    assert ta.shows(reader, frame, crops[ta.READY], "READY") == ready
