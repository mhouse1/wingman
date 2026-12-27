"""ADR 267: a team of three or more. READY shows once the first member has joined, so every
seat holds it until they are all in the party, and the leader invites whoever is missing from the
party's own lobby. They are counted by name (ADR 275): a guest takes no seat. A team of two is in
tests/test_teams.py."""

import logging
from pathlib import Path

import pytest

from tests.test_teams import (_ONLINE, _Clock, _crops, _Errand, _Game, _load,
                              _PARTNER, _Reader, _build, _try)
from wingman import teams as ta
from wingman.crop_region import CropCoords
from wingman.lobby_errands import LobbyErrands
from wingman.teams import PartnerName, Seat, Team

_NAMES = {"acct1": "🄼🄾🄱🄸🅄🅂0", "acct2": "🄼🄾🄱🄸🅄🅂2", "acct3": "🄼🄾🄱🄸🅄🅂3"}
_DELTA = {"delta": {"leader": "acct1", "members": {"acct2": "impulse", "acct3": "third"}}}
_TWO = PartnerName.parse("🄼🄾🄱🄸🅄🅂2")
_THREE = _PARTNER
_BOTH = (_TWO, _THREE)
_ROW_2 = _ONLINE._replace(y=0.21, name="2", button_box=CropCoords(0.88, 0.195, 0.944, 0.225))


def _teams(**over):
    return {"enabled": True, "names": dict(_NAMES), "roster": dict(_DELTA), **over}


# -- the roster ----------------------------------------------------------------------

def test_a_roster_names_one_member_or_several_with_their_machines():
    assert ta.members_of({"leader": "acct1", "member": "acct3"}) == {"acct3": None}
    assert ta.members_of(_DELTA["delta"]) == {"acct2": "impulse", "acct3": "third"}
    assert ta.members_of(None) == ta.members_of({"leader": "acct1"}) == {}


def test_each_of_the_three_takes_its_seat_and_knows_the_size():
    assert ta.find_seat(_teams(), "acct1", "delta") == Seat("delta", ta.LEADER, _BOTH, 3)
    for member in ("acct2", "acct3"):
        assert ta.find_seat(_teams(), member, "delta") == Seat("delta", ta.MEMBER, size=3)
    assert ta.find_seat(_teams(), "acct4", "delta") is None


def test_a_leader_with_one_nameless_member_takes_no_seat(caplog):
    names = {"acct2": _NAMES["acct2"]}
    with caplog.at_level(logging.WARNING, logger="wingman.teams"):
        assert ta.find_seat(_teams(names=names), "acct1", "delta") is None
    assert "team delta's member acct3 has no name in teams.names" in caplog.text


def test_the_session_says_it_holds_ready_for_a_team_of_three(caplog):
    with caplog.at_level(logging.INFO, logger="wingman.teams"):
        leader = _build(_teams(), "acct1", team="delta")[0]
        member = _build(_teams(), "acct3", team="delta")[0]
    assert (leader.role, leader.size, member.role, member.size) == (ta.LEADER, 3, ta.MEMBER, 3)
    assert "TEAM DELTA: acct1 leads — invites 🄼🄾🄱🄸🅄🅂2 and 🄼🄾🄱🄸🅄🅂3" in caplog.text
    assert caplog.text.count("TEAM DELTA: a team of 3 — READY is held") == 2


# -- the leader's trip ---------------------------------------------------------------

class _Trio(_Game):
    """INVITE PLAYERS with both members' rows. The lobby is a party's once one is in."""

    def __init__(self, rows=(_ONLINE, _ROW_2), moved=False, **kw):
        kw.setdefault("joins_to", 3)
        super().__init__(rows=rows, **kw)
        self.moved = moved              # the list shifts after the first INVITE
        self.sent = []

    def ocr(self, fn, frame, *args, timeout=None):
        if fn is ta.read_rows and frame == "invite":
            rows = [row._replace(button=ta.CANCEL_INVITE) if row.name in self.sent else row
                    for row in self.rows]
            band = args[0][ta.INVITE_LIST]
            if self.sent and self.moved:
                rows = [row._replace(y=row.y + 0.06) for row in rows]
            return [row for row in rows if band.y1 <= row.y <= band.y2]
        return super().ocr(fn, frame, *args, timeout=timeout)

    def click(self, name, coords=None):
        super().click(name, coords)
        if name == ta.INVITE_LIST:
            for row in self.rows:
                if row.button_box == coords and row.name in self.sent:
                    self.sent.remove(row.name)          # CANCEL INVITE
                elif row.button_box == coords:
                    self.sent.append(row.name)
            self.invited = bool(self.sent)


def test_the_leader_invites_both_in_one_trip_and_waits_for_both():
    game = _Trio()
    (outcome, why), navigation = _try(game, partners=_BOTH)
    assert outcome == ta.JOINED, why
    assert game.sent == ["2", "3"]
    assert game.clicks == [ta.PARTY_PANEL, ta.INVITE_LIST, ta.INVITE_LIST, ta.BACK]
    assert "🄼🄾🄱🄸🅄🅂2: invite sent; 🄼🄾🄱🄸🅄🅂3: invite sent; joined after" in why
    assert navigation.joined_after is not None


def test_one_of_two_joining_is_not_joined():
    """2 of 3 shows READY: the try must not pass for the whole team's."""
    (outcome, why), _nav = _try(_Trio(joins_to=2), partners=_BOTH, join_wait_s=20.0)
    assert outcome == ta.NOT_JOINED and "not joined in 20s, the party has 2 of 3" in why


def test_from_the_partys_lobby_only_the_missing_member_is_invited():
    game = _Trio(party=2, here=(_TWO,))
    (outcome, why), _nav = _try(game, partners=_BOTH)
    assert outcome == ta.JOINED, why
    assert game.sent == ["3"]


def test_a_member_offline_does_not_keep_the_other_from_its_invite():
    game = _Trio(rows=(_ONLINE, _ROW_2._replace(online=False, status="Offline")), joins_to=2)
    (outcome, why), _nav = _try(game, partners=_BOTH, join_wait_s=20.0)
    assert game.sent == ["3"] and outcome == ta.NOT_JOINED
    assert "🄼🄾🄱🄸🅄🅂2 is offline" in why and "the party has 2 of 3" in why


def test_neither_online_ends_the_trip_without_a_wait():
    rows = [row._replace(online=False, status="Offline") for row in (_ONLINE, _ROW_2)]
    (outcome, _why), navigation = _try(_Trio(rows=rows), partners=_BOTH)
    assert outcome == ta.OFFLINE and navigation.joined_after is None


def test_a_list_that_moved_after_the_first_invite_invites_no_stranger():
    """The rows were read once. A friend coming online between the two INVITEs puts someone
    else under the second one's button."""
    game = _Trio(moved=True, joins_to=2)
    (outcome, why), _nav = _try(game, partners=_BOTH, join_wait_s=20.0)
    assert game.sent == ["2"] and outcome == ta.NOT_JOINED
    assert "🄼🄾🄱🄸🅄🅂3's row moved before its INVITE" in why


def test_delta_s_lost_invite_is_sent_again_and_the_party_fills():
    """2026-12-26 04:23 to 04:31 (Anomaly 033): 🄼🄾🄱🄸🅄🅂2 joined, 🄼🄾🄱🄸🅄🅂3 lost its invite,
    and four tries in a row waited for the lost one."""
    game, unanswered = _Trio(joins_to=2), set()
    (outcome, why), _nav = _try(game, partners=_BOTH, unanswered=unanswered)
    assert outcome == ta.NOT_JOINED and "the party has 2 of 3" in why
    game.here, game.sent = [_TWO], ["3"]                # its invite reads still out
    game.joins_to, game.join_polls = 3, 0
    game.clicks.clear()
    (outcome, why), _nav = _try(game, partners=_BOTH, unanswered=unanswered)
    assert outcome == ta.JOINED, why
    assert game.clicks == [ta.PARTY_PANEL, ta.INVITE_LIST, ta.INVITE_LIST, ta.BACK]
    assert "🄼🄾🄱🄸🅄🅂3: the invite that went unanswered withdrawn; invite sent" in why


@pytest.mark.parametrize("change", [
    {"y": _ONLINE.y + 0.06},                            # a friend came online above it
    {"button": ta.INVITE}])                             # the invite ran out: a click sends one
def test_a_row_that_changed_since_it_was_read_has_no_button_clicked_to_withdraw(change):
    class _Changes(_Trio):
        reads = 0

        def ocr(self, fn, frame, *args, timeout=None):
            answer = super().ocr(fn, frame, *args, timeout=timeout)
            self.reads += fn is ta.read_rows
            if fn is ta.read_rows and self.reads > 1:
                return [row._replace(**change) for row in answer]
            return answer

    game = _Changes(party=2, here=(_TWO,), joins_after=None)
    game.sent, game.invited = ["3"], True
    (outcome, why), _nav = _try(game, partners=_BOTH, unanswered={_THREE.name})
    assert outcome == ta.NOT_LISTED and "row moved before its CANCEL INVITE" in why
    assert ta.INVITE_LIST not in game.clicks


@pytest.mark.parametrize("party, here", [(3, (_TWO,)), (4, (_TWO,)), (3, ())])
def test_a_guest_in_the_party_does_not_fill_a_members_seat(party, here):
    """2026-12-26 18:05 to 18:31 (Anomaly 034): Dan and 🄼🄾🄱🄸🅄🅂1 were in delta's party, the
    header counted three and more, and the leader never invited 🄼🄾🄱🄸🅄🅂3 again."""
    joining = len(_BOTH) - len(here)
    game = _Trio(party=party, here=here, joins_to=party + joining)
    (outcome, why), _nav = _try(game, partners=_BOTH)
    assert outcome == ta.JOINED, why
    assert game.sent == ["2", "3"][-joining:]


def test_a_guest_who_joins_during_the_wait_is_not_the_member():
    class _Guest(_Trio):
        def ocr(self, fn, frame, *args, timeout=None):
            answer = super().ocr(fn, frame, *args, timeout=timeout)
            return answer._replace(here=(_TWO,)) if fn is ta.read_party else answer

    game = _Guest(party=2, here=(_TWO,), joins_to=3)
    (outcome, why), _nav = _try(game, partners=_BOTH, join_wait_s=20.0)
    assert outcome == ta.NOT_JOINED and "not joined in 20s, the party has 2 of 3" in why


def test_a_whole_party_needs_no_trip():
    game = _Trio(party=3, here=_BOTH)
    (outcome, why), _nav = _try(game, partners=_BOTH)
    assert outcome == ta.IN_PARTY and game.clicks == [] and "already has 3" in why


def test_the_leader_of_two_still_leaves_from_the_solo_lobby_alone():
    (outcome, why), _nav = _try(_Game(party=2))
    assert outcome == ta.FAILED and "solo lobby is not on screen" in why


# -- holding READY -------------------------------------------------------------------

class _Lobby:
    """A seat of delta in its party's lobby, `party` as the header reads."""

    def __init__(self, role=ta.LEADER, party=2, size=3):
        self.clock, self.party, self.counts = _Clock(), party, 0
        self.team = Team(role, "delta", 60.0, clock=self.clock, size=size, count_party=self._count)

    def _count(self):
        self.counts += 1
        return self.party


@pytest.mark.parametrize("role", [ta.LEADER, ta.MEMBER])
def test_every_seat_holds_ready_until_the_party_is_whole(role, caplog):
    lobby = _Lobby(role)
    with caplog.at_level(logging.INFO, logger="wingman.teams"):
        for _ in range(3):
            assert lobby.team.holds_ready() and lobby.team.holds_lobby()
            lobby.clock.t += 5.0
    assert caplog.text.count("TEAM DELTA: READY held — the party has 2 of 3") == 1
    lobby.party = 3
    assert not lobby.team.holds_ready() and not lobby.team.holds_lobby()


def test_a_team_of_two_reads_no_header_and_holds_no_ready():
    lobby = _Lobby(size=2)
    assert not lobby.team.holds_ready() and lobby.counts == 0
    assert not Team().holds_ready() and not Team().due_in_party()


def test_a_seat_that_leaves_after_a_round_is_waited_for_again():
    lobby = _Lobby(party=3)
    assert not lobby.team.holds_ready()
    lobby.party = 2
    assert lobby.team.holds_ready() and lobby.team.due_in_party()


def test_the_leader_is_due_from_the_partys_lobby_and_the_member_never_is():
    lobby = _Lobby()
    assert not lobby.team.due_in_party()                        # no READY held yet
    lobby.team.holds_ready()
    assert lobby.team.due_in_party()
    lobby.clock.t += ta.READY_HELD_S + 1
    assert not lobby.team.due_in_party()                        # that lobby is gone
    member = _Lobby(ta.MEMBER)
    member.team.holds_ready()
    assert not member.team.due_in_party()


def test_a_header_that_never_reads_lets_ready_go_and_one_that_does_holds_it_again(caplog):
    lobby = _Lobby(party=None)
    with caplog.at_level(logging.WARNING, logger="wingman.teams"):
        held = [lobby.team.holds_ready() for _ in range(ta.MAX_UNREAD + 5)]
    assert held == [True] * (ta.MAX_UNREAD - 1) + [False] * 6
    assert caplog.text.count("READY is no longer held for a missing seat") == 1
    lobby.party = 2
    assert lobby.team.holds_ready()


def test_a_seat_whose_tries_all_fail_flies_with_who_is_there():
    lobby = _Lobby()
    lobby.team.failures = ta.MAX_FAILURES
    assert not lobby.team.holds_ready() and lobby.counts == 0


def test_the_errands_start_the_teams_try_and_no_reading_from_a_partys_lobby():
    """ADR 166's leaderboard reading starts from the solo lobby alone."""
    reading, invite = _Errand(due=True), _Errand(due=True, due_in_party=True, ready=True)
    errands = LobbyErrands((reading, reading.start), (invite, invite.start))
    assert errands.due(False)
    errands.start_due(False)
    assert (reading.started, invite.started) == (0, 1)
    assert errands.holds("READY") and not errands.holds("PLAY") and not errands.holds(None)
    assert not LobbyErrands((reading, reading.start)).due(False)


def test_main_leaves_a_held_ready_alone_after_an_invite_and_tries_from_either_lobby():
    source = Path("wingman/main.py").read_text(encoding="utf-8")
    accepted = source[source.index("def _click_ready_after_invite():"):]
    held = accepted.index('elif ready == "PLAY" or errands.holds(ready):')
    assert held < accepted.index("ctrl.click_crop(analyzer.crops[ready]")
    assert "solo = analyzer.play_seen_within(SQUADRON_PLAY_SEEN_S)" in source


# -- who is in the party -------------------------------------------------------------

def test_the_panel_lists_who_is_between_its_header_and_the_invite_button():
    """The friends below INVITE TO PARTY are not in the party, whatever they are called."""
    import numpy as np
    frame, panel = np.full((1200, 1920, 3), 60, np.uint8), _crops()[ta.PARTY_PANEL]
    reader = _Reader([("PARTY (2/5)", 20, 14, 120, 40), ("[ISAF] Dan", 20, 54, 120, 80),
                      ("Su-33 0", 20, 80, 90, 100), ("INVITE TO PARTY", 60, 120, 200, 145),
                      ("Pilot", 20, 200, 90, 220)])
    dan, pilot = PartnerName.parse("Dan"), PartnerName.parse("Pilot")
    assert ta.in_party(reader, frame, panel, (dan, pilot)) == [dan]
    assert ta.in_party(_Reader([("Dan", 20, 54, 120, 80)]), frame, panel, (dan,)) == []


def test_the_seats_are_counted_by_name_and_by_heads_only_without_names():
    crew = (_TWO, _THREE)
    assert ta.PartyReading(4, (_TWO,)).seats(crew) == 2             # two guests
    assert ta.PartyReading(3, crew).seats(crew) == 3
    assert ta.PartyReading(2, crew).seats(crew) == 2                # never more than are there
    assert ta.PartyReading().seats(crew) is None
    assert ta.PartyReading(3).seats(()) == 3


def test_every_seat_knows_the_names_of_the_others():
    zero = PartnerName.parse(_NAMES["acct1"])
    assert ta.crew_names(_teams(), "delta", "acct1") == _BOTH
    assert ta.crew_names(_teams(), "delta", "acct2") == (zero, _THREE)
    assert ta.crew_names(_teams(), "delta", "acct3") == (zero, _TWO)
    nameless = _teams(names={"acct1": _NAMES["acct1"]})
    assert ta.crew_names(nameless, "delta", "acct3") == ()


def test_a_member_that_lacks_a_name_says_that_it_counts_heads(caplog):
    with caplog.at_level(logging.WARNING, logger="wingman.teams"):
        _build(_teams(names={"acct1": _NAMES["acct1"]}), "acct3", team="delta")
        assert "TEAM DELTA: teams.names does not name every seat" in caplog.text
        caplog.clear()
        _build(_teams(), "acct3", team="delta")
    assert "does not name every seat" not in caplog.text


def test_a_full_party_has_no_invite_button_and_ends_at_the_friends_under_it():
    import numpy as np
    frame, panel = np.full((1200, 1920, 3), 60, np.uint8), _crops()[ta.PARTY_PANEL]
    reader = _Reader([("PARTY (5/5)", 20, 14, 120, 40), ("[ISAF] Dan", 20, 54, 120, 80),
                      ("ONLINE (1)", 20, 180, 120, 200), ("Pilot", 20, 210, 90, 230)])
    dan, pilot = PartnerName.parse("Dan"), PartnerName.parse("Pilot")
    assert ta.read_party(reader, frame, panel, (dan, pilot)) == ta.PartyReading(5, (dan,))


@pytest.fixture(scope="module")
def reader():
    easyocr = pytest.importorskip("easyocr")
    return easyocr.Reader(["en"], gpu=False, verbose=False)


@pytest.mark.slow
@pytest.mark.parametrize("name, there", [("lobby_party_1_of_5.png", {"0"}),
                                         ("lobby_party_2_of_5.png", {"1"}),
                                         ("lobby_party_dan_and_3.png", {"DAN", "3"})])
def test_the_party_panel_names_our_accounts(reader, name, there):
    """The other member of the second is blacked out in the fixture. The third holds team
    epsilon's two members (2026-12-20)."""
    ours = [PartnerName.parse(f"🄼🄾🄱🄸🅄🅂{n}") for n in range(4)] + [PartnerName.parse("Dan")]
    found = ta.in_party(reader, _load(name), _crops()[ta.PARTY_PANEL], ours)
    assert {partner.tail for partner in found} == there


@pytest.mark.slow
@pytest.mark.parametrize("crew, seats", [(("🄼🄾🄱🄸🅄🅂2", "🄼🄾🄱🄸🅄🅂3"), 3),
                                         (("Dan", "🄼🄾🄱🄸🅄🅂3"), 2)])
def test_a_party_of_four_is_whole_for_the_team_whose_seats_are_in_it(reader, crew, seats):
    """2026-12-26 18:34: 🄼🄾🄱🄸🅄🅂0, 2, 1 and 3 in one party. That is delta and a guest. For
    epsilon, 🄼🄾🄱🄸🅄🅂1's team, it is two guests and no Dan."""
    names = tuple(PartnerName.parse(name) for name in crew)
    party = ta.read_party(reader, _load("lobby_party_4_of_5_all_ours.png"),
                          _crops()[ta.PARTY_PANEL], names)
    assert party.size == 4 and party.seats(names) == seats
