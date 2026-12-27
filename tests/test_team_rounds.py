"""ADR 258: which rounds a team flew together, and the report on them (Action Item 008).

The 14 rounds team bravo flew on 2026-12-23 are the reference: their starts and figures are
copied from the four stats files, and the report must give the figures counted by hand.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest
import yaml

from wingman import session_compare as sc, team_rounds as tr, teams
from wingman.config_schema import schema_default
from wingman.mission_stats import MissionStatsTracker
from wingman.state import GameEvent

_SPEC = importlib.util.spec_from_file_location("team_report", Path("scripts/team-report.py"))
report = importlib.util.module_from_spec(_SPEC)
sys.modules["team_report"] = report     # dataclasses look their module up here
_SPEC.loader.exec_module(report)
rs = report.rs

# (start, duration, score, kills, deaths, assists) of each round, by session.
LEADER_1 = [(1798074741.873, 230.7, 805, 3, 2, 4), (1798075072.073, 200.7, 960, 4, 2, 3),
            (1798075383.827, 228.1, 505, 4, 4, 2), (1798075743.798, 212.5, 410, 2, 4, 4),
            (1798076062.781, 382.5, 1540, 11, 7, 2), (1798076573.486, 349.8, 705, 3, 6, 4),
            (1798077014.521, 315.9, 1245, 6, 5, 2)]
LEADER_2 = [(1798077441.129, 269.6, 560, 4, 6, 2), (1798078015.268, 229.3, 555, 3, 3, 0),
            (1798078351.08, 211.8, 855, 4, 4, 2), (1798078673.751, 185.3, 365, 3, 4, 1),
            (1798078942.334, 209.1, 730, 3, 4, 5), (1798079241.833, 217.5, 1180, 4, 2, 4),
            (1798079529.673, 281.5, 397, 2, 7, 1)]
MEMBER_1 = [(1798074745.995, 228.7, 760, 3, 2, 3), (1798075074.86, 201.9, 235, 1, 4, 2),
            (1798075387.058, 230.6, 0, 0, 4, 0), (1798075744.972, 211.5, 250, 1, 5, 2),
            (1798076066.616, 384.9, 100, 0, 9, 2), (1798076578.155, 347.8, 200, 1, 5, 2),
            (1798077016.319, 316.6, 350, 1, 8, 4), (1798077444.961, 267.7, 150, 0, 6, 3)]
MEMBER_2 = [(1798078017.319, 232.8, 300, 2, 4, 0), (1798078354.666, 209.2, 50, 0, 2, 1),
            (1798078676.567, 188.4, 100, 0, 4, 2), (1798078944.655, 206.9, 0, 0, 4, 0),
            (1798079245.36, 217.1, 100, 0, 3, 1), (1798079531.439, 285.2, 5, 0, 6, 0)]
WITHIN = 60.0


def stats(run_id, seat, rounds, jet, start, end, party="yes", team="bravo", **mission):
    missions = [{"index": i, "start_ts": at, "duration_s": length, "outcome": "click_to",
                 "manual_takeover_count": 0, "respawn_count": deaths, "no_card_deaths": 0,
                 "performance": {"score": score, "kills": kills, "deaths": deaths,
                                 "assists": assists},
                 "tags": {"jet": jet, "team": team, "seat": seat, "party": party}, **mission}
                for i, (at, length, score, kills, deaths, assists) in enumerate(rounds)]
    return {"run_id": run_id, "session_start_ts": start, "session_duration_s": end - start,
            "wingman_version": "1.10.0", "round_performance": {}, "missions": missions,
            "tags": {"team": team, "seat": seat}}


def bravo():
    """The four stats files of the reference session, (host, stats)."""
    yf23, su33 = "YF-23 BLACK WIDOW", "SU-33 SEA FLANKER"
    return [("veda", stats("20261223_201024", "leader", LEADER_1, yf23, 1798074624.6, 1798077347.0)),
            ("impulse", stats("20261223_201033_acct2", "member", MEMBER_1, su33, 1798074633.0,
                              1798077751.0)),
            ("veda", stats("20261223_205610", "leader", LEADER_2, yf23, 1798077370.8, 1798080175.5)),
            ("impulse", stats("20261223_210443_acct2", "member", MEMBER_2, su33, 1798077883.0,
                              1798080156.0))]


def loaded(files):
    return sorted((report.session_from(data, {}, host, {}) for host, data in files),
                  key=lambda s: s.start)


def reported(files, run=None):
    sessions = loaded(files)
    chains = report.team_sessions(sessions, 900.0)
    return report.render(report.choose(chains, run, None), sessions, chains, WITHIN)


# -- recording ----------------------------------------------------------------------

def test_the_lobby_button_says_whether_the_round_is_a_partys():
    seat = tr.RoundSeat("alpha", "leader")
    seat.on_play_click("READY", object())
    assert seat.start_tags() == {"team": "alpha", "seat": "leader", "party": "yes"}
    seat.on_play_click("PLAY", object())
    assert seat.start_tags()["party"] == "no"


def test_a_click_is_spent_by_the_round_it_starts():
    seat = tr.RoundSeat("alpha", "leader")
    seat.on_play_click("READY")
    seat.start_tags()
    assert seat.start_tags()["party"] == "unknown"


def test_the_buttons_are_the_crops_the_lobby_scan_clicks():
    assert set(tr.BUTTON_PARTY) == {teams.PLAY, teams.READY}


def test_a_session_with_no_seat_still_records_the_party():
    seat = tr.RoundSeat()
    seat.on_play_click("READY")
    assert seat.start_tags() == {"party": "yes"} and seat.session_tags == {}


def _tracker(tmp_path, seat):
    """A real tracker wired as lobby_errands.build wires it."""
    hooks = {}
    analyzer = types.SimpleNamespace(
        subscribe=lambda event, callback, *, name: hooks.setdefault(event, callback))
    tracker = MissionStatsTracker(output_dir=str(tmp_path))
    tr.record(analyzer, tracker, seat)
    tracker.on_fsm_transition("lobby", "GAME_UNKNOWN", "GAME_LOBBY", 1000.0)
    return tracker, hooks[GameEvent.LOBBY_PLAY_CLICK]


def test_a_party_that_outlived_a_restart_is_recorded_without_a_join(tmp_path):
    """2026-12-23 20:56: the leader's first lobby already showed READY, and it never logged
    `joined`. The round's own button says it was the party's."""
    tracker, click = _tracker(tmp_path, teams.Seat("bravo", "leader"))
    click("READY", None)
    tracker.on_fsm_transition("battle", "GAME_STARTING", "GAME_BATTLE", 1100.0)
    tracker.on_event("died_armed_terrain", 1150.0)
    tracker.on_fsm_transition("click_to_detected", "GAME_BATTLE", "GAME_END_B", 1300.0)
    data = tracker.finalize(run_id="20261223_205610")
    assert data["tags"] == {"team": "bravo", "seat": "leader"}
    (mission,) = data["missions"]
    assert mission["tags"] == {"team": "bravo", "seat": "leader", "party": "yes"}
    assert mission["died_armed"] == {"enemy_fire": 0, "terrain": 1, "contested": 0,
                                     "unclassified": 0}
    assert data["total_died_armed_terrain"] == 1


def test_a_seat_with_no_round_is_still_on_file(tmp_path):
    """A member that waited in its lobby all session: the report must name its session."""
    tracker, _click = _tracker(tmp_path, teams.Seat("alpha", "member"))
    assert tracker.finalize(run_id="20261223_214729_acct3")["tags"] == {
        "team": "alpha", "seat": "member"}


def test_a_seat_in_a_team_of_three_says_how_many_there_are(tmp_path):
    """ADR 267: its round is whole only with all three on file."""
    tracker, click = _tracker(tmp_path, teams.Seat("delta", "member", size=3))
    click("READY", None)
    tracker.on_fsm_transition("battle", "GAME_STARTING", "GAME_BATTLE", 1100.0)
    tracker.on_fsm_transition("click_to_detected", "GAME_BATTLE", "GAME_END_B", 1300.0)
    data = tracker.finalize(run_id="20261225_120000_acct2")
    assert data["tags"] == {"team": "delta", "seat": "member", "seats": "3"}
    assert data["missions"][0]["tags"] == {**data["tags"], "party": "yes"}
    assert tr.session_tags(data, {}, "veda") == data["tags"]


# -- the rounds flown before the tags -----------------------------------------------

LOG = """\
2026-12-23 20:56:10,835 [INFO] TEAM BRAVO: main leads — invites X from each solo lobby (ADR 256)
2026-12-23 20:56:19,974 [INFO] \x1b[96m🎮 Game state: GAME_UNKNOWN → GAME_LOBBY\x1b[0m
2026-12-23 20:56:21,078 [INFO] \x1b[93m📋 Clicking READY at (1710, 1100) [game offset 0,0] x1\x1b[0m
2026-12-23 20:57:22,492 [INFO] \x1b[96m🎮 Game state: GAME_STARTING → GAME_BATTLE\x1b[0m
2026-12-23 20:58:00,000 [INFO] \x1b[96m🎮 Game state: GAME_BATTLE → GAME_BATTLE_EJECT\x1b[0m
2026-12-23 20:58:20,000 [INFO] \x1b[96m🎮 Game state: GAME_BATTLE_EJECT → GAME_BATTLE\x1b[0m
2026-12-23 21:01:51,483 [INFO] \x1b[96m🎮 Game state: GAME_BATTLE → GAME_END_B\x1b[0m
2026-12-23 21:02:06,667 [INFO] \x1b[93m📋 Clicking PLAY at (1710, 1100) [game offset 0,0] x1\x1b[0m
2026-12-23 21:06:56,497 [INFO] \x1b[96m🎮 Game state: GAME_STARTING → GAME_BATTLE\x1b[0m
""".splitlines()


def test_a_log_gives_its_seat_and_each_battles_party():
    session, battles = tr.rounds_in_log(LOG, rs.line_time)
    assert session == {"team": "bravo", "seat": "leader"}
    assert [party for _at, party in battles] == ["yes", "no"]     # an eject opens no round


def test_both_wordings_of_the_members_line_are_read():
    for words in ("is the member — waits up to 480s in each solo lobby",
                  "is the member — allows party invites from ALL PLAYERS, and never"):
        session, _ = tr.rounds_in_log([f"x [INFO] TEAM ALPHA: acct3 {words}"], rs.line_time)
        assert session == {"team": "alpha", "seat": "member"}


def test_a_rounds_own_tags_win_over_the_backfill():
    backfill = {"veda": {"r": {"session": {"team": "bravo", "seat": "leader"},
                               "rounds": {"0": "yes"}}}}
    assert tr.round_tags({"jet": "J-20"}, backfill, "veda", "r", 0) == {
        "team": "bravo", "seat": "leader", "party": "yes"}
    assert tr.round_tags({"party": "no"}, backfill, "veda", "r", 0) == {"party": "no"}
    assert tr.round_tags({}, backfill, "impulse", "r", 0) == {}     # another host's session
    assert tr.round_tags({}, backfill, "veda", "r", 7) == {}        # a round no line matched


def test_no_backfill_file_is_no_tags(tmp_path):
    assert tr.read_backfill(tmp_path / "none.json") == {}


# -- pairing ------------------------------------------------------------------------

def _seat(seat, start, party="yes", team="alpha"):
    return tr.SeatRound((seat, start), team, seat, party, start)


def test_rounds_pair_across_sessions_that_end_at_different_rounds():
    """The leader's sessions held 7 and 7 rounds, the member's 8 and 6."""
    (chain,) = report.team_sessions(loaded(bravo()), 900.0)
    p = report.pair_session(chain, WITHIN)
    assert len(p.pairs) == 14 and p.left_out == []
    assert p.pairs[7][0].session.run_id == "20261223_205610"        # the leader's second
    assert p.pairs[7][1].session.run_id == "20261223_201033_acct2"  # the member's first


def test_each_round_pairs_once_and_with_the_closest():
    pairs = tr.pair_rounds([_seat("leader", 100.0), _seat("member", 130.0),
                            _seat("member", 103.0)], WITHIN)
    assert [(a.start, b.start) for a, b in pairs] == [(100.0, 103.0)]


@pytest.mark.parametrize("member", [_seat("member", 161.0), _seat("member", 102.0, party="no"),
                                    _seat("member", 102.0, team="bravo"), _seat("leader", 102.0)])
def test_what_does_not_pair(member):
    assert tr.pair_rounds([_seat("leader", 100.0), member], WITHIN) == []


def _delta_seat(seat, start, flyer, party="yes"):
    return tr.SeatRound((flyer, start), "delta", seat, party, start, flyer, 3)


def test_each_members_round_joins_the_leaders_in_a_team_of_three():
    """ADR 267. One to one is per member: the second must not be left over."""
    rounds = [_delta_seat("leader", 100.0, "a"), _delta_seat("member", 104.0, "c"),
              _delta_seat("member", 102.0, "b"),
              _delta_seat("leader", 500.0, "a"), _delta_seat("member", 501.0, "b"),
              _delta_seat("member", 503.0, "c", party="no")]
    together = tr.pair_rounds(rounds, WITHIN)
    assert [[r.flyer for r in t] for t in together] == [["a", "b", "c"], ["a", "b"]]
    assert [tr.whole(t) for t in together] == [True, False]


def test_a_round_no_click_started_still_pairs():
    """The operator clicked READY: the party is unknown, the partner's start is not."""
    assert len(tr.pair_rounds([_seat("leader", 100.0, party="unknown"),
                               _seat("member", 102.0)], WITHIN)) == 1


# -- the report ---------------------------------------------------------------------

def test_the_report_gives_the_figures_counted_by_hand():
    text = reported(bravo())
    rows = {line.split("|")[1].strip(): [c.strip() for c in line.split("|")[2:-1]]
            for line in text.splitlines() if line.startswith(("| Leader ", "| Member ", "| Team total"))}
    assert rows["Leader"][:2] == ["14 of 14 in 2", "772"]
    assert rows["Leader"][3:] == ["354", "4.00", "4.29", "2.57"]
    assert rows["Member"][:2] == ["14 of 14 in 2", "186"]
    assert rows["Member"][3:] == ["200", "0.64", "4.71", "1.57"]
    assert rows["Team total"][1] == "958"
    assert "14 rounds paired; 0 seat rounds not paired" in text
    assert "never shared a host, account or jet" in text


def test_a_missing_partner_is_listed_with_the_reason():
    """The member's second session was not pulled yet: its 6 rounds are named, not dropped."""
    text = reported(bravo()[:3])
    assert "8 rounds paired; 6 seat rounds not paired" in text
    assert text.count("no finished session of the member covers it") == 6


def test_every_reason_a_round_is_left_out():
    files = bravo()
    leader, member = files[0][1]["missions"], files[1][1]["missions"]
    member[1]["outcome"] = "lobby_exit"
    member[2]["tags"]["party"] = "no"
    del member[3]
    (chain,) = report.team_sessions(loaded(files), 900.0)
    p = report.pair_session(chain, WITHIN)
    why = {(r.session.seat, r.start): reason for r, reason in p.left_out}
    assert why["member", member[1]["start_ts"]] == "did not reach the end screen (outcome lobby_exit)"
    assert why["leader", leader[1]["start_ts"]].startswith("the member's round did not reach")
    assert why["member", member[2]["start_ts"]].startswith("flown outside the party")
    assert why["leader", leader[2]["start_ts"]].endswith("was flown outside the party")
    assert "was up and started no round within 60 s" in why["leader", leader[3]["start_ts"]]
    assert len(p.pairs) + len(p.left_out) - sum(r.session.seat == "member" for r, _w in p.left_out) == 14


def test_an_unread_score_and_a_takeover_are_counted_and_left_out_of_the_means():
    files = bravo()
    files[1][1]["missions"][0]["performance"] = None            # the member's 760
    files[0][1]["missions"][4]["manual_takeover_count"] = 2     # the leader's 1,540
    text = reported(files)
    assert "unread scores 0 (leader) and 1 (member)" in text
    assert "rounds with a manual takeover 1 and 0" in text
    assert "| Leader     | 13 of 14 in 2" in text and "| Member     | 13 of 14 in 2" in text
    assert "| Team total | 12 of 14 in 2" in text
    assert "14 rounds paired" in text


def test_the_deaths_wingman_saw_stand_beside_the_games_count():
    """2026-12-23: the member died 4.71 times a round and saw 2.43 of them, so its causes cover
    half its deaths. The causes come from the rounds once each recorded them (ADR 258)."""
    files = bravo()
    for m in files[1][1]["missions"] + files[3][1]["missions"]:
        m["respawn_count"] = 1
    for _host, data in files:
        for m in data["missions"]:
            m["died_armed"] = {"enemy_fire": 0, "terrain": 1, "contested": 0, "unclassified": 0}
    (row,) = [line for line in reported(files).splitlines() if line.startswith("| member | 186 ")]
    cells = [c.strip() for c in row.split("|")[1:-1]]
    assert cells[2:8] == ["4.71", "1.00", "0.00", "1.00", "0.00", "0.00"]
    assert cells[-1] == "the paired rounds"


def test_a_code_change_between_sessions_is_called_out(monkeypatch):
    monkeypatch.setattr(report, "code_of", lambda run: run.get("code", "same"))
    sessions = loaded(bravo())
    assert "ran the same code, config and trial shares" in "\n".join(report.seats_table(sessions))
    sessions[2].run = {"code": "other"}
    assert "2 different combinations" in "\n".join(report.seats_table(sessions))


def test_solo_rounds_leave_out_the_ones_flown_in_any_party():
    """2026-12-23: 17 of the member's 55 rounds "solo" in the SU-33 were flown in someone
    else's party, so the baseline is the other 38."""
    solo = stats("20261210_010101_acct2", "member", MEMBER_1, "SU-33 SEA FLANKER",
                 1796000000.0, 1796003000.0, party="no")
    party = stats("20261211_010101_acct2", "member", MEMBER_2, "SU-33 SEA-FLANKER",
                  1796100000.0, 1796103000.0)
    for data, shift in ((solo, 2e6), (party, 1.9e6)):
        data["tags"] = {}
        for m in data["missions"]:
            m["start_ts"] -= shift
            m["tags"] = {"jet": m["tags"]["jet"], "party": m["tags"]["party"]}
    text = reported([*bravo(), ("impulse", solo), ("impulse", party)])
    (row,) = [line for line in text.splitlines()
              if line.startswith("| member, SU-33") and "not in a party" in line]
    assert "(8 in 1)" in row


def test_a_gap_starts_a_new_team_session_and_the_latest_with_rounds_is_reported():
    later = stats("20261223_224153", "leader", [], "", 1798083713.0, 1798083820.0)
    sessions = loaded([*bravo(), ("veda", later)])
    chains = report.team_sessions(sessions, 900.0)
    assert [len(c) for c in chains] == [4, 1]
    assert report.choose(chains, None, None) is chains[0]
    assert report.choose(chains, "20261223_224153", None) is chains[1]
    assert report.choose(chains, "20261223_210443_acct2", None) is chains[0]    # either seat's
    assert report.choose(chains, "20200101_000000", None) is None
    assert report.choose(chains, None, "alpha") is None


def test_the_shipped_thresholds_are_the_declared_ones():
    shipped = yaml.safe_load(Path("wingman/config.yaml").read_text(encoding="utf-8"))["teams"]
    for key in ("pair_within_s", "session_gap_s"):
        assert shipped[key] == schema_default(f"teams.{key}")


# -- a team of three (ADR 267) ------------------------------------------------------

def delta():
    """A session of delta: bravo's first four rounds, with a third seat on a third machine."""
    third = [(at + 2.0, *rest) for at, *rest in MEMBER_1[:4]]
    files = [("veda", stats("20261225_120000_acct1", "leader", LEADER_1[:4], "YF-23 BLACK WIDOW",
                            1798074624.6, 1798076000.0, team="delta")),
             ("impulse", stats("20261225_120010_acct2", "member", MEMBER_1[:4],
                               "SU-33 SEA FLANKER", 1798074633.0, 1798076000.0, team="delta")),
             ("third", stats("20261225_120020_acct3", "member", third, "J-20", 1798074640.0,
                             1798076000.0, team="delta"))]
    for _host, data in files:
        for tags in (data["tags"], *(m["tags"] for m in data["missions"])):
            tags["seats"] = "3"
    return files


def test_the_report_has_a_column_and_a_row_for_each_member():
    text = reported(delta())
    assert "4 rounds paired; 0 seat rounds not paired" in text
    assert ("| Leader's jet      | Score | K/D/A | Member mobius2's jet | Score | K/D/A "
            "| Member mobius3's jet | Score | K/D/A | Team | Note |") in text
    first = next(line for line in text.splitlines() if line.startswith("| 1 "))
    assert "| +4.1 s" in first and "| +6.1 s" in first and "| 2325 |" in first    # 805 + 760 twice
    rows = {line.split("|")[1].strip(): line.split("|")[3].strip() for line in text.splitlines()
            if line.startswith(("| Leader ", "| Member mobius", "| Team total"))}
    assert rows["Leader"] == "670" and rows["Member mobius2"] == rows["Member mobius3"] == "311"
    assert rows["Team total"] == "1292"
    assert ("unread scores 0 (leader), 0 (member mobius2) and 0 (member mobius3); rounds with a "
            "manual takeover 0, 0 and 0.") in text
    assert "never shared a host, account or jet" in text
    assert "| member mobius3, J-20" in text


def test_a_round_short_of_a_seat_is_left_out_and_says_which():
    files = delta()
    del files[2][1]["missions"][1]
    files[2][1]["missions"][1]["outcome"] = "lobby_exit"            # its third round
    (chain,) = report.team_sessions(loaded(files), 900.0)
    p = report.pair_session(chain, WITHIN)
    assert len(p.pairs) == 2
    why = [(report.seat_name(r.session), reason) for r, reason in p.left_out]
    assert why[0][0] == "leader" and "member mobius3's session" in why[0][1]
    assert why[1] == ("member mobius2", why[0][1])
    assert why[2] == ("leader", "the member mobius3's round did not reach the end screen "
                                "(outcome lobby_exit)")


def test_a_member_with_nothing_on_file_is_named_as_the_other_member():
    text = reported(delta()[:2])
    assert "0 rounds paired; 8 seat rounds not paired" in text
    assert text.count("no finished session of the other member covers it") == 8


def test_the_ingest_pairs_a_round_of_three_only_with_every_seat():
    rows = _ingested(delta())
    assert len(rows) == 12 and len({r.pair for r in rows}) == 4 and all(r.pair for r in rows)
    assert all(r.pair is None for r in _ingested(delta()[:2]))      # the third not pulled yet


# -- the intervals ------------------------------------------------------------------

def test_an_interval_needs_four_sessions_to_be_a_95_percent_one():
    assert sc.mean_interval([]) is None
    one = sc.mean_interval([[1.0, 3.0]])
    assert (one.mean, one.low, one.firm) == (2.0, None, False)
    assert [sc.mean_interval([[float(i)] for i in range(k)]).firm for k in (2, 3, 4, 9)] == [
        False, False, True, True]


def test_two_sessions_give_the_range_of_their_means():
    i = sc.mean_interval([[100.0] * 7, [300.0] * 7])
    assert (i.mean, i.low, i.high) == (200.0, 100.0, 300.0)


def test_the_verdict_says_no_change_unless_the_interval_leaves_zero_out():
    low, high = [[100.0], [110.0], [90.0], [105.0]], [[500.0], [510.0], [490.0], [505.0]]
    assert sc.verdict(sc.difference(low, low)) == "no change shown"
    assert sc.verdict(sc.difference(high, low)) == "higher"
    assert sc.verdict(sc.difference(low, high)) == "lower"
    assert sc.verdict(sc.difference(high[:2], low)) == "too few sessions to say"
    assert sc.verdict(sc.difference(high, [])) == "nothing to compare"


# -- Postgres -----------------------------------------------------------------------

def _ingested(files, backfill=None):
    rows = [r for host, data in files for r in rs.with_team_tags(
        rs.with_host(rs.rows_from_stats(data), host), backfill or {}, host)]
    return rs.with_pairs(rows, WITHIN)


def test_both_seats_rows_carry_one_pair():
    rows = _ingested(bravo())
    assert len(rows) == 28 and all(r.pair for r in rows)
    by_pair = {}
    for r in rows:
        by_pair.setdefault(r.pair, []).append(r.tags["seat"])
    assert len(by_pair) == 14 and all(sorted(s) == ["leader", "member"] for s in by_pair.values())
    assert "20261223_201024:0" in by_pair


def test_the_ingest_twice_gives_the_same_rows():
    first, second = _ingested(bravo()), _ingested(bravo())
    assert rs.rounds_csv(first) == rs.rounds_csv(second)
    assert len({r.key for r in first}) == len(first)


def test_rounds_flown_before_the_tags_take_them_from_the_backfill():
    files, backfill = bravo(), {}
    for host, data in files:
        seat = data.pop("tags")
        backfill.setdefault(host, {})[data["run_id"]] = {
            "session": seat, "rounds": {str(m["index"]): "yes" for m in data["missions"]}}
        for m in data["missions"]:
            m["tags"] = {"jet": m["tags"]["jet"]}
    assert all(r.pair is None for r in _ingested(files))
    rows = _ingested(files, backfill)
    assert all(r.pair and r.tags["party"] == "yes" for r in rows)


def test_a_round_without_a_partner_loads_with_no_pair():
    rows = _ingested(bravo()[:1])
    assert [r.pair for r in rows] == [None] * 7
    assert rs.rounds_csv(rows[:1]).rstrip().endswith(",veda,,0,,,,")


def test_the_schema_adds_the_pair_column():
    schema = Path("grafana/schema.sql").read_text(encoding="utf-8")
    assert "ALTER TABLE rounds ADD COLUMN IF NOT EXISTS pair text;" in schema
