"""ADR 256 D11: a team's seats take only their own team's invite. Operator, 2026-12-23:
"if either team member gets an invite it auto accepts and causing the team to break up".

The leader rejects every invite. The member reads the sender off the INVITED dialog by
the squares of its boxed name: it accepts its leader's and rejects anyone else's, and
rejects one it cannot read once its team is formed."""

import logging
import os
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
import pytest
import yaml

from wingman import teams as ta
from wingman.crop_region import CropCoords
from wingman.teams import PartnerName

MAIN_SRC = Path("wingman/main.py").read_text(encoding="utf-8")
_NAMES = {"main": "🄼🄾🄱🄸🅄🅂1", "acct1": "🄼🄾🄱🄸🅄🅂0", "acct2": "🄼🄾🄱🄸🅄🅂2",
          "acct3": "🄼🄾🄱🄸🅄🅂3"}
_ROSTER = {"alpha": {"leader": "acct1", "member": "acct3"},
           "bravo": {"leader": "main", "member": "acct2"}}
LEADER = PartnerName.parse("🄼🄾🄱🄸🅄🅂0")
FIXTURE = Path(__file__).parent / "fixtures" / "teams" / "invited_by_mobius0.png"


def _cfg(accept_invite=False, names=None, enabled=True):
    return {"accept_invite": accept_invite,
            "teams": {"enabled": enabled, "names": _NAMES if names is None else names,
                      "roster": _ROSTER}}


def _inviter_crop():
    crops = yaml.safe_load(Path("wingman/config.yaml").read_text(encoding="utf-8"))["crops"]
    (x1, y1), (x2, y2) = crops[ta.INVITER]["coords"]
    return CropCoords(x1, y1, x2, y2)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Analyzer:
    """The analyzer members the policy reads: its crops, the OCR pool and the PLAY clock."""

    def __init__(self, inviter=None, crops=None):
        self.crops = {ta.INVITER: _inviter_crop()} if crops is None else crops
        self.inviter, self.reads, self.play_at = inviter, [], None
        self.clock = None

    def run_ocr(self, fn, *args):
        self.reads.append((fn, args))
        return self.inviter

    def play_seen_within(self, seconds):
        return self.play_at is not None and self.clock() - self.play_at <= seconds


# The team each account is started for here, as `make alpha` and `make bravo` do (D13).
_STARTED_FOR = {"acct1": "alpha", "acct3": "alpha", "main": "bravo", "acct2": "bravo"}


def _invite_policy(cfg, account, live=True):
    with patch.dict(os.environ, {"WINGMAN_TEAM": _STARTED_FOR.get(account, "")}):
        return ta.invite_policy(cfg, live, account)


def _policy(account, clock=None, **cfg):
    policy = _invite_policy(_cfg(**cfg), account)
    if clock is not None:
        policy.clock = clock
    return policy


def _frame():
    return np.zeros((1200, 1920, 3), np.uint8)


# -- who accepts what ---------------------------------------------------------------------------

@pytest.mark.parametrize("account, configured, says", [
    ("acct4", True, "Party invites: ACCEPT"),                 # no seat: accept_invite
    ("acct4", False, "Party invites: DECLINE"),
    ("acct1", True, "REJECT all — team alpha's leader"),      # make r, with accept_invite on
    ("main", False, "REJECT all — team bravo's leader"),
    ("acct3", False, "team alpha's member accepts only its leader 🄼🄾🄱🄸🅄🅂0's"),
    ("acct2", True, "team bravo's member accepts only its leader 🄼🄾🄱🄸🅄🅂1's")])
def test_each_session_says_which_invites_it_takes(caplog, account, configured, says):
    with caplog.at_level(logging.INFO, logger="wingman.teams"):
        _invite_policy(_cfg(accept_invite=configured), account)
    assert says in caplog.text


def test_outside_a_team_accept_invite_decides_every_invite():
    for configured in (True, False):
        for cfg in (_cfg(accept_invite=configured), _cfg(accept_invite=configured, enabled=False)):
            analyzer = Analyzer()
            assert _invite_policy(cfg, "acct4").accept(analyzer, _frame) is configured
            assert analyzer.reads == []                         # nothing is read
        # A replay or capture run takes no seat.
        policy = _invite_policy(_cfg(accept_invite=configured), "acct3", live=False)
        assert policy.accept(Analyzer(), _frame) is configured


def test_a_leader_rejects_every_invite_even_with_accept_invite_on(caplog):
    """VEDA's overlay sets accept_invite; on 2026-12-23 22:00 acct1 led alpha logging
    `Party invites: ACCEPT`, so any squadron member's invite would have taken it out."""
    policy = _policy("acct1", accept_invite=True)
    analyzer = Analyzer(inviter=(6, "3"))
    with caplog.at_level(logging.INFO, logger="wingman.teams"):
        assert policy.accept(analyzer, _frame) is False
    assert analyzer.reads == []                                 # no sender is read
    assert "TEAM ALPHA: party invite REJECTED — a team's leader takes no invite" in caplog.text


@pytest.mark.parametrize("inviter, formed, accepts, why", [
    ((6, "0"), False, True, "its leader 🄼🄾🄱🄸🅄🅂0's invite"),
    ((6, "0"), True, True, "its leader"),          # the party broke and the leader invites again
    ((6, "1"), False, False, "sent by 6 squares then 1, not its leader"),   # bravo's leader
    ((0, "ISAFMOBIUS7"), False, False, "sent by ISAFMOBIUS7, not its leader"),
    ((0, "ISAFMOBIUS7"), True, False, "not its leader"),
    (None, False, True, "sender unread, and its team is not formed yet"),
    (None, True, False, "sender unread, and its team is formed"),
    ((6, ""), True, False, "sender 6 squares then nothing, and its team is formed"),
    ((6, ""), False, True, "not formed yet")])
def test_a_member_takes_its_leaders_invite_and_no_one_elses(inviter, formed, accepts, why):
    policy = _policy("acct3")
    accept, reason = policy.decide(inviter, formed)
    assert accept is accepts and why in reason


def test_a_plain_named_leader_is_matched_by_its_whole_name():
    """Team charlie's leader is acct4, whose name is plain. Matched as part of the sender's
    name, any Jordan or Danger7 of the squadron took the member out of its party."""
    leader = PartnerName.parse("Dan")
    assert ta.is_sender((0, "DAN"), leader) is True
    for other in ("MOBIUS7", "JORDAN", "DANGER7", "AIDAN"):
        assert ta.is_sender((0, other), leader) is False
    assert ta.is_sender((6, "0"), leader) is False
    assert ta.is_sender((0, ""), leader) is None and ta.is_sender(None, leader) is None


def test_the_member_reads_the_sender_off_a_frame_of_its_own_with_its_leaders_tail():
    policy, analyzer, frame = _policy("acct3"), Analyzer(inviter=(6, "0")), _frame()
    assert policy.accept(analyzer, lambda: frame) is True
    (fn, args), = analyzer.reads
    assert fn is ta.read_inviter
    assert args[0] is frame and args[1] == _inviter_crop() and args[2] == "0"


def test_a_member_with_no_inviter_crop_or_frame_decides_unread():
    for analyzer, grab in ((Analyzer(crops={}), _frame), (Analyzer(), lambda: None)):
        policy = _policy("acct3")
        assert policy.accept(analyzer, grab) is True                # not formed yet
        assert analyzer.reads == []
        assert policy.accept(analyzer, grab) is False               # formed now


# -- formed, and broken up -----------------------------------------------------------------------

def test_once_formed_an_unread_invite_is_rejected_until_play_shows_again(caplog):
    clock = Clock()
    policy, analyzer = _policy("acct3", clock), Analyzer()
    analyzer.clock = clock
    analyzer.inviter = (6, "0")
    assert policy.accept(analyzer, _frame) is True                  # the leader's: joined
    analyzer.play_at = clock.now + 2.0                              # a frame from before the party
    clock.now += 60
    analyzer.inviter = None
    with caplog.at_level(logging.INFO, logger="wingman.teams"):
        assert policy.accept(analyzer, _frame) is False             # formed: rejected
    assert "TEAM ALPHA: party invite REJECTED — sender unread, and its team is formed" in caplog.text
    analyzer.play_at = clock.now                                    # alone again: the party broke
    clock.now += 5
    assert policy.accept(analyzer, _frame) is True


def test_play_read_within_the_grace_of_a_join_is_not_the_party_breaking():
    clock = Clock()
    policy, analyzer = _policy("acct3", clock), Analyzer(inviter=(6, "0"))
    analyzer.clock = clock
    policy.accept(analyzer, _frame)
    analyzer.play_at = clock.now + ta.JOIN_GRACE_S - 1
    for later in (1.0, ta.JOIN_GRACE_S + 1, 600.0):
        clock.now = policy.joined_at + later
        assert policy.formed(analyzer.play_seen_within) is True
    analyzer.play_at = policy.joined_at + ta.JOIN_GRACE_S + 2
    assert policy.formed(analyzer.play_seen_within) is False


def test_a_rejected_invite_forms_nothing():
    policy = _policy("acct3", Clock())
    analyzer = Analyzer(inviter=(0, "ISAFMOBIUS7"))
    assert policy.accept(analyzer, _frame) is False
    assert policy.joined_at is None


def test_a_member_whose_leader_has_no_name_takes_the_first_invite_and_then_none(caplog):
    with caplog.at_level(logging.WARNING, logger="wingman.teams"):
        policy = _policy("acct3", Clock(), names={k: v for k, v in _NAMES.items()
                                                  if k != "acct1"})
    assert "leader acct1 has no name in teams.names" in caplog.text
    analyzer = Analyzer(inviter=(6, "0"))
    analyzer.clock = policy.clock
    assert policy.accept(analyzer, _frame) is True
    assert analyzer.reads == []                                     # nothing to match against
    assert policy.accept(analyzer, _frame) is False


# -- the dialog ------------------------------------------------------------------------------------

def test_charlies_member_takes_dans_invite_and_alphas_leaders_is_someone_elses(monkeypatch):
    """acct3 is the member of alpha and charlie (operator, 2026-12-24): the leader it answers
    to is the one of the team it was started for."""
    cfg = _cfg(names={**_NAMES, "acct4": "Dan"})
    cfg["teams"]["roster"] = {**_ROSTER, "charlie": {"leader": "acct4", "member": "acct3"}}
    dan, mobius0 = (0, "DAN"), (6, "0")
    for team, takes, refuses in (("charlie", dan, mobius0), ("alpha", mobius0, dan)):
        monkeypatch.setenv("WINGMAN_TEAM", team)
        policy = ta.invite_policy(cfg, True, "acct3")
        assert policy.seat.team == team
        assert policy.decide(takes, True)[0] is True
        assert policy.decide(refuses, False)[0] is False


# -- the dialog, a plain name ----------------------------------------------------------------------

@pytest.mark.parametrize("read, name", [
    (["[ISAF] Dan"], "DAN"), (["[ISAF]", "Dan"], "DAN"), (["Dan"], "DAN"),
    (["(ISAF) Dan"], "DAN"), (["[ISAFJ Dan"], "DAN"), (["ISAF] Dan"], "DAN"),   # a bracket misread
    (["[ISAF] Jordan"], "JORDAN"), (["[ISAF] Wing Two"], "WINGTWO")])
def test_the_senders_squadron_tag_is_dropped(read, name):
    class Text:
        def readtext(self, *a, **k):
            return read

    blank = np.zeros((1200, 1920, 3), np.uint8)
    assert ta.read_inviter(Text(), blank, _inviter_crop(), "DAN") == (0, name)


def test_a_plain_sender_is_read_as_its_letters_and_digits():
    """No squares in the crop: the sender's whole line, read as text."""
    frame = np.full((1200, 1920, 3), 40, np.uint8)
    cv2.putText(frame, "[ISAF] Mobius7", (700, 420), cv2.FONT_HERSHEY_SIMPLEX, 2, (80, 180, 240), 4)

    class Plain:
        def readtext(self, img, detail=1, paragraph=False, workers=0, allowlist=None):
            return ["[ISAF] Mobius7"]

    inviter = ta.read_inviter(Plain(), frame, _inviter_crop(), "0")
    assert inviter == (0, "MOBIUS7")
    assert ta.is_sender(inviter, LEADER) is False


def test_an_empty_dialog_reads_no_sender():
    class Blank:
        def readtext(self, *a, **k):
            return []

    assert ta.read_inviter(Blank(), np.zeros((1200, 1920, 3), np.uint8), _inviter_crop(), "0") is None


def _fixture():
    if not FIXTURE.exists():
        pytest.skip(f"{FIXTURE} not present")
    return cv2.imread(str(FIXTURE))


@pytest.mark.parametrize("width", [1920, 1600, 1280])
def test_the_inviter_crop_holds_the_senders_six_squares_at_any_width(width):
    """No OCR. The dialog's sender line, 🄼🄾🄱🄸🅄🅂0 in 59 px squares at 1920 px."""
    frame = _fixture()
    if width != 1920:
        frame = cv2.resize(frame, (width, width * 1200 // 1920), interpolation=cv2.INTER_AREA)
    run = ta.boxed_run(ta._crop(frame, _inviter_crop()))
    assert len(run) == 6


def test_the_inviter_crop_is_not_one_a_team_needs_to_fly():
    """Without it the member decides as if the sender were unread; the team still flies."""
    assert ta.INVITER not in ta.CROPS


@pytest.fixture(scope="module")
def reader():
    easyocr = pytest.importorskip("easyocr")
    return easyocr.Reader(["en"], gpu=False, verbose=False)


@pytest.mark.slow
def test_the_member_reads_its_leaders_name_off_the_real_dialog(reader):
    inviter = ta.read_inviter(reader, _fixture(), _inviter_crop(), "0")
    assert inviter == (6, "0")
    assert ta.is_sender(inviter, LEADER) is True
    assert ta.is_sender(inviter, PartnerName.parse("🄼🄾🄱🄸🅄🅂1")) is False      # not bravo's


@pytest.mark.slow
def test_the_visit_knows_the_real_dialog_and_no_page_of_its_own_for_it(reader):
    """Anomaly 033: what ends a member's visit. INVITE PLAYERS and the lobbies are not it."""
    crops = yaml.safe_load(Path("wingman/config.yaml").read_text(encoding="utf-8"))["crops"]
    (x1, y1), (x2, y2) = crops[ta.INVITE_DIALOG]["coords"]
    crop = CropCoords(x1, y1, x2, y2)
    assert ta.shows(reader, _fixture(), crop, "ACCEPT")
    pages = [p for p in sorted(FIXTURE.parent.glob("*.png")) if p != FIXTURE]
    assert len(pages) >= 6
    for page in pages:
        assert not ta.shows(reader, cv2.imread(str(page)), crop, "ACCEPT"), page.name


# -- main ------------------------------------------------------------------------------------------

def test_main_asks_the_policy_at_each_invite_and_rejects_what_it_refuses():
    body = MAIN_SRC.split("def main(", 1)[1]
    assert "invite_policy = teams.invite_policy(cfg, not replay_mode and not capture_mode)" in body
    handler = body[body.index("def _handle_lobby_popup"):]
    handler = handler[:handler.index("analyzer.subscribe(GameEvent.LOBBY_POPUP_CLICK")]
    asked = handler.index("accept = invite_policy.accept(analyzer, cap.grab_from_thread)")
    assert asked < handler.index("click_target = _invite_click_target(accept, analyzer.crops)")
    assert "if not accept:" in handler
    assert "accept_invite" not in handler                  # no answer fixed at startup
