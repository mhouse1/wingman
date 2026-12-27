# ADR 256 — Each Team's Leader Invites Its Member From Each Solo Lobby

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-23 | 1.10.0          |

Operator, 2026-12-23: "implement team-alpha with capability for veda to invite impulse to join
party and fly as a squadron, where veda flies as 'make r' and impulse flies as 'make r3' […]
theres text 'INVITE TO PARTY' that must be clicked from veda to see ISAF mobius3 online and
available for inviting to party". Then: "implement it but dont run it yet, note that team-alpha
is 'make r' and 'make r3' team-bravo is 'make r1' and 'make r2'". After the first party formed
(19:26): "do not click play if in team mode until team member joins" (D9).

Builds on [ADR 166](166-read-the-squadron-leaderboard-from-the-lobby.md) (a lobby errand on its
own thread, back by the page's own arrow) and
[ADR 196](196-an-accepted-invite-gets-its-own-squad-clock-and-one-ready-click.md) (the member
accepts an invite and readies once). Neither is edited.
[ADR 267](267-a-team-may-have-more-than-one-member-and-no-seat-readies-until-the-party-is-full.md) extends
this to teams of three or more, and lets the roster name each member's machine.

## Decision

- **D1. A roster of teams, by account.** `teams.roster` gives each team a leader and a member.
  Each seat is a `WINGMAN_ACCOUNT`, and `main` stands for `make r1`, which sets none.
  `teams.names` spells each account's in-game name as the game does. The roster and the names
  are the same on both machines and live in each machine's `config.local.yaml`. None ship, and
  `teams.enabled` ships false.

  | Team | Leader | Member |
  |------|--------|--------|
  | alpha | `make r` (acct1, 🄼🄾🄱🄸🅄🅂0) | `make r3` (acct3, 🄼🄾🄱🄸🅄🅂3) |
  | bravo | `make r1` (main, 🄼🄾🄱🄸🅄🅂1) | `make r2` (acct2, 🄼🄾🄱🄸🅄🅂2) |
  | charlie | `make r4` (acct4, Dan) | `make r3` (acct3, 🄼🄾🄱🄸🅄🅂3) |

  The first of each pair the operator named leads. The roster can change that. An account may
  sit in more than one team, as acct3 does (D12).

  A session started for a team takes the seat of its own account in it. It takes no seat:
  - when it was started by a plain `make rN`, which names no team (D13);
  - in replay and capture runs;
  - while any of the errand's crops is missing;
  - if its account has two seats in one team;
  - if `WINGMAN_TEAM` names a team that does not seat its account (D12);
  - if it would lead a member that has no name.
- **D2. The leader invites from a solo lobby, as a lobby errand.** When PLAY is on screen and the
  leader is due, the quick-scan holds PLAY, and main starts the try on a thread of its own:
  1. PLAY must read. That means a solo lobby. If the PARTY header reads 2 or more, the try ends.
  2. Click INVITE TO PARTY where OCR finds it in the PARTY panel, then wait for the INVITE
     PLAYERS title.
  3. Turn the leader's own ALLOW PARTY INVITES FROM to ALL PLAYERS (D8).
  4. Read one row per INVITE or CANCEL INVITE button and find the member's row. Click its INVITE
     when the member is online, whatever its status says (D4).
  5. Go back by the page's own arrow. ESC is never pressed: on the lobby it opens Exit to
     Desktop.
  6. Wait up to `join_wait_s` (90 s) for the header to read PARTY (2/5). PLAY stays held
     after it either way (D9).

  Any try that does not end in a party is tried again from the same solo lobby once
  `retry_after_s` (60 s) has passed. A try fails when the screens are not what it expects; a member that is
  offline or not listed is not a failure. After five failures in a row, the leader sends
  no more invites that session, and lets PLAY go (D9).
- **D3. A boxed name is found by its shape.** The accounts' names are squared letters (U+1F130
  to U+1F149), and OCR reads them as noise. To find one, wingman thresholds the row's name band
  (Otsu) and keeps the outlines that look like empty squares:
  - width/height 0.75 to 1.33;
  - 8 px tall or more;
  - a hole of at least 45% of the outline's box.

  The longest run of squares alike in size is the boxed part of the name. A square inside the
  one before it is skipped: that is a hollow letter such as an O. The glyphs after the last
  square are read alone, at 4×, digits only when the member's tail is digits. A row is the
  member's when it has as many squares as the member's name and reads the same tail. A plain
  name matches on its letters.
- **D4. An invite still out gets one whole join wait, and is then withdrawn and sent again.**
  When the member's button reads CANCEL INVITE, clicking it takes the invite back. The leader
  leaves it and waits for the join as if it had just sent the invite. If that invite has already
  gone unanswered for a whole `join_wait_s`, the member may no longer have it. The leader then
  clicks CANCEL INVITE, waits for the row to read INVITE and invites again. (Until 2026-12-26 no
  invite was ever withdrawn, and team delta waited 11 minutes for a lost one:
  [Anomaly 033](../anomaly/033-team-deltas-third-seat-lost-its-invite-and-the-leader-waited-for-it-without-end.md).)

  A member that is offline is not invited: the try ends, and the next one is due 60 s later. A
  member read as "In Match" is invited all the same. The status lags: it still said In Match three
  minutes after the member was back in its lobby (Anomaly 031, defect 7).
- **D5. The member waits in each solo lobby, and accepts.** The member holds PLAY in each solo
  lobby until it is in its leader's party (D9). If PLAY has gone unread for more than 120 s,
  the next PLAY is a new lobby. (10 s at first; Impulse's quick-scan reads PLAY every 12 to
  30 s, so every read began a new lobby:
  [Anomaly 031](../anomaly/031-team-alphas-first-launch-read-no-names-and-its-member-never-stopped-waiting.md).
  The wait was capped at `invite_wait_s`, 480 s, until D9 removed the key.)
  - The wait is a lobby kept on purpose: the escape loop presses no ESC during it, the
    liveness guard counts it as progress, and the startup watchdog does not count it.
  - The member accepts its leader's invite whatever `accept_invite` says. With
    `accept_invite` false, ADR 196's path would click REJECT on it. D11 rejects everyone
    else's.
  - The popup batch still runs every 5 s while PLAY is held, so INVITED is read and ACCEPT
    clicked.
  - In the party, the member's lobby shows READY, and ADR 196 D3 clicks it.
- **D6. To main and the analyzer, the errands are one.** `LobbyErrands` holds ADR 166's
  leaderboard and the team errand:
  - only one runs at a time;
  - the quick-scan's PLAY hold asks each errand;
  - while an errand holds the lobby, the 45 s ESC loop stands down. That is a leader's try or
    the member's visit running, or either seat holding PLAY for its partner (`holds_lobby()`).

  The leaderboard's wiring moved from `main.py` to `wingman/lobby_errands.py` with them.
- **D7. Each try is logged with the rows it read.** The log line is `TEAM <NAME>: <outcome> —
  <why>. Rows: <rows> (ADR 256)`. With `capture` on, the INVITE PLAYERS frame is kept as a PNG
  in `test_screenshots/teams/`, with the team in its name. A JPEG would blur the squares' edges.
  While `teams.enabled` is false, a session that has a seat logs the seat it would take and
  takes none.
- **D8. Each account allows party invites from ALL PLAYERS.** ALLOW PARTY INVITES FROM, top
  left of INVITE PLAYERS, is the account's own setting. Set to DON'T ALLOW INVITES, the member
  never gets its leader's invite (Anomaly 031, defect 8). Operator, 2026-12-23: "if any account
  shows dont allow invites it click the arrow until it shows allow invites from 'ALL PLAYERS'".
  - The leader turns its own setting on every try, before it reads the rows.
  - The member visits INVITE PLAYERS for its own: a lobby errand, due from its first solo
    lobby of each session until the setting reads ALL PLAYERS. A visit opens the page as a try
    does, turns the setting and goes back by the page's arrow. One that fails is due again
    60 s later, and five failures in a row end the visits for the session. A member already in
    a party needs none: an invite has come through. PLAY and the lobby are held from due to
    the visit's end, and for up to 120 s after it.
  - The leader's invite can arrive during that visit. The visit then ends where it is, and the
    quick-scan accepts the invite as D5 says (Anomaly 033).
  - The bar is found by its shape in `TEAM_ALLOW_INVITES`: black, with the grey of an arrow
    under the pointer counted in, and 7 to 8.6 times as wide as tall. Its choice is read
    between the arrows. Each arrow is a cell about as wide as the bar is tall.
  - The right arrow is clicked until the choice reads ALL PLAYERS, its letters 80% alike. If a
    click changes nothing (the end of a list that does not wrap), the left arrow is used
    instead. At most 6 clicks are made, and nothing is clicked while the choice does not read.
  - The crop stops above INVITE SQUADRON, which messages the whole squadron.
- **D9. No seat flies alone.** Operator, 2026-12-23: "do not click play if in team mode until
  team member joins". At 19:21:42 the leader flew a round alone after its 90 s join wait.
  - Once the party formed, both lobbies showed READY, not PLAY: the leader clicked READY at
    19:26:13 and the member at 19:26:22, and both went into matchmaking. So PLAY on screen
    means the seat is still alone.
  - Either seat holds PLAY whenever PLAY shows, for as long as it shows. The leader sends a try
    every `retry_after_s`. The member waits for the invite, and visits its setting until that
    reads ALL PLAYERS.
  - The hold lets go in two cases only. One is five failed tries or visits in a row: a page
    wingman cannot work must not stall the session for good. The other is a try or visit
    that found the seat in a party in the last 120 s, in case a party's lobby ever shows
    PLAY.
  - The hold is a lobby kept on purpose (`holds_lobby()`), as D5's wait was: no ESC, no
    liveness stop, no startup watchdog.
- **D10. One command starts a team.** Operator, 2026-12-23: "implement 'make alpha' and 'make
  bravo' which runs the teams respectively". `make alpha` and `make bravo` run
  `scripts/team.py start <team>`, which:
  1. takes the team's accounts from `teams.roster` and the make target that flies each
     (acct1 `r`, main `r1`, acct2 to acct4 `r2` to `r4`). The leader flies on this machine.
     The member flies on the fleet peer, Design 023's `fleet.pull.hosts`, or the one `HOST=`
     names;
  2. refuses, and starts nothing, while a wingman session, a `make r` loop or a `wingman-r*`
     unit runs on either machine. A running session is never stopped for a team;
  3. refuses unless the peer's own overlay has `teams.enabled` on and seats that account as
     the team's member, because a member seated nowhere flies solo while the leader's tries
     fail;
  4. deploys this tree to the peer (`fleet.py deploy`, which the member's session applies as
     it starts), so both seats fly the same code. `DEPLOY=0` skips it, and a failed deploy
     refuses;
  5. starts the member there in the systemd user unit `wingman-<target>-<time>`, through the desktop
     launcher, as that target would start by hand;
  6. prints the leader's target, which the Makefile then runs here in the foreground, ADR
     202's loop included.

  It tries ssh again for 120 s, because the peer's name drops out of mDNS in bursts. Its output
  names hosts and targets, never an address.
- **D11. A team's seats take only their own team's invite.** Operator, 2026-12-23: "if either
  team member gets an invite it auto accepts and causing the team to break up". Until then the
  member accepted every invite, and so did a leader whose overlay set `accept_invite` (acct1 on
  VEDA logged `Party invites: ACCEPT` at 22:00:46). An invite from anyone in the squadron took
  that seat out of its team's party. Now each invite is decided as it shows, by
  `teams.InvitePolicy`:
  - A leader rejects every invite, whatever `accept_invite` says. Its member never sends one.
  - A member reads the sender off the INVITED dialog. The crop is `TEAM_INVITER`, the line
    under "You have been invited to a party by", and the name is found by the squares of its
    boxed letters (D3). It accepts its leader's invite and rejects one read as anyone else's:
    a plain name, or another boxed name such as the other team's leader.
  - An invite whose sender does not read is rejected once the member's team is formed: it
    has accepted an invite and no PLAY has been read since. Before that it is accepted, as
    every invite was. The first 15 s after a join do not count, because the frame after
    ACCEPT can still show PLAY.
  - A seat outside a team keeps `accept_invite` (ADR 196).

  A plain name is matched whole, less the squadron tag (D12).

  Each team seat logs every answer: `TEAM ALPHA: party invite REJECTED — sent by ISAF…, not its
  leader 🄼🄾🄱🄸🅄🅂0`.
- **D12. An account may sit in more than one team, and each session is told its team.**
  Operator, 2026-12-24: "implement 'make charlie' where it flies 'make r4' on veda and 'make r3'
  on impulse". That makes acct3 the member of alpha and of charlie. Until then an account with
  two seats took neither.
  - `make alpha`, `make bravo` and `make charlie` give both seats the team's name in
    `WINGMAN_TEAM`: the leader's on its make command line, the member's in its systemd unit.
    ADR 202's loop keeps it. The session takes its account's seat in that team, so its rounds
    are tagged with that team (ADR 258).
  - `WINGMAN_TEAM` can be given by hand: `make r3 WINGMAN_TEAM=charlie`. Without it a session
    has no seat (D13).
  - Charlie's leader is the first with a plain name. D11 matched a plain name anywhere in the
    sender's, so `Jordan` or `Danger7` passed for `Dan`. Now the squadron tag is dropped and the
    whole name must match. The same holds for a row on INVITE PLAYERS since 2026-12-26, when team
    epsilon made Dan a member ([ADR 267](267-a-team-may-have-more-than-one-member-and-no-seat-readies-until-the-party-is-full.md)).
- **D13. A plain `make rN` flies solo.** Operator, 2026-12-24: "normal 'make r4' should run
  without inviting others". Until then an account in the roster took its first seat whenever it
  ran: started from its icon at 01:23, acct4 led charlie and invited acct3. Now only a session
  that `WINGMAN_TEAM` names a team for takes a seat. Any other clicks PLAY at once, sends no
  invite, leaves its invites setting alone, and answers invites as `accept_invite` says
  (ADR 196). An account with a seat logs `TEAMS: acct4 flies solo`.

## Consequences

- **A team flies only as a pair, and only when started as one (D13).** Each machine runs one game
  at a time, so `make alpha` flies `make r` on VEDA and `make r3` on Impulse, `make bravo`
  `make r1` and `make r2`, and `make charlie` `make r4` and `make r3`. The same targets started
  on their own fly solo. A leader whose member is not running sends a try every solo lobby that
  ends `not listed` or `offline`.
- **A party can outlive both games.** A solo session started soon after a team's can find its
  account still in that party, its lobby showing READY in place of PLAY. It leaves that party since
  [ADR 269](269-a-solo-session-leaves-the-party-a-teams-session-left-behind.md).
- **Each seat stops on its own (D10).** `make alpha`, `make bravo` and `make charlie` start both seats, but a z
  or Ctrl-C in the leader's terminal stops only the leader. The member stops by z in its own
  game. Until then it holds PLAY in its lobby for the leader's next invite (D9).
- **No round starts solo (D9).** A seat whose partner is not running waits in its lobby for as
  long as that lasts. It flies no rounds, so no ADR 202 cycle comes; the log shows the
  leader's try every minute ending `offline` or `not listed`, or the member's one
  `PLAY held in this lobby until the leader's invite is accepted`.
- **Invites from outside the team are rejected (D11).** Until D11, a member accepted any
  invite: a squadron member's invite during the wait, or after the party formed, took it into
  that party. Now the dialog's sender decides. The cost is a misread: a member that misreads
  its own leader's invite rejects it, and the leader's next try comes `retry_after_s` later.
  After five tries in a row that fail, the leader stops trying for the session (D9).
- **Popups pause during a try.** A try that sends no invite took 31 to 35 s on 2026-12-23,
  mostly three reads of the rows at 10 to 13 s each; the join can take up to 90 s more.
  Meanwhile the quick-scan skips the lobby, popups included, as it does for ADR 166.
- **Session cycles re-form the party.** Each machine runs its own ADR 202 cycle. When the
  leader's game closes, the party breaks, the member's next lobby is solo and waits, and the
  leader's next session invites again. When the member's game closes, the leader's next lobby
  reads PARTY (1/5) and sends the invite again.
- **A team session hashes as one.** `teams` is part of the machine card's `config_hash`. The
  dashboard's "Config vs veda" says "different" while one machine has a roster or a switch the
  other lacks.
- **The member's first lobby of a session spends one visit on INVITE PLAYERS**, about as long
  as a leader's try without the rows' read. It falls inside the member's wait.
- **Learned from the first party (2026-12-23 19:26):** both lobbies show READY once the member
  joins. The member read the INVITED popup 15 s after the leader's INVITE click: 19:25:54 to
  19:26:09, with Impulse's quick-scan cycle at 12 to 28 s. A member online and free reads
  `Online 1/5 Closed` (18:18:38).

## Evidence

OCR on archived screens, 2026-12-23. The fixtures in `tests/fixtures/teams/` keep only our own
accounts' rows.

| Screen | What was read |
|--------|---------------|
| INVITE PLAYERS, 2026-10-11 | Title read. 🄼🄾🄱🄸🅄🅂2: 6 squares and `2` (confidence 0.99 to 1.00), online, "In Match 0/0 Closed", INVITE. 🄼🄾🄱🄸🅄🅂1: 6 squares and `1`, offline. Plain names: no squares. |
| The same rows, plain OCR | `MMpo]p]Q@]ls]2` (confidence 0.04) and `MpoJ][ J@u]lsh` |
| Solo lobby, 2026-12-23 15:48 | PARTY (1/5) read as 1. INVITE TO PARTY at y 0.155 to 0.175. PLAY. |
| Party lobby, 2026-11-02 | PARTY (2/5) read as 2. INVITE TO PARTY at y 0.199 to 0.216. READY, "0 / 2 READY". |

Three other ways of reading the names did worse: inverting the band, erasing the outlines
before OCR, and OCR of the whole name.

Each account's own name was read off VEDA's lobby frames from that account's sessions. The
lobby's PARTY panel shows it.

| Account | Session (stamp of its run file) | Lobby frame | Name |
|---------|---------------------------------|-------------|------|
| main | 2026-12-22 10:08:18 | 10:09:00 | 🄼🄾🄱🄸🅄🅂1 |
| acct1 | 2026-12-23 15:46:55 | 15:47:11 | 🄼🄾🄱🄸🅄🅂0 |
| acct2 | 2026-12-22 07:30:36 | 07:35:46, in a party with acct4 | 🄼🄾🄱🄸🅄🅂2 |
| acct3 | 2026-12-22 22:22:56 | 22:23:26 | 🄼🄾🄱🄸🅄🅂3 |
| acct4 | 2026-12-23 05:38:13 | 05:45:40 | Dan |

No INVITED dialog from a plain name is on file. The game's own `[ISAF] Dan`, cut from three
lobby panels and laid on the dialog's sender line, read `[ISAF] Dan` in all nine readings, at
1920, 1600 and 1280 px (2026-12-24).

## Implementation

- `wingman/teams.py`:
  - the seats (`session_account`, `find_seat`, `session_seat`);
  - the member's acceptance (`accept_invite`);
  - the trip to INVITE PLAYERS and back (`InvitePlayersTrip`), with the setting's reader
    (`setting_bar`, `read_invites_setting`) and its arrows (`allow_all_players`);
  - the leader's try (`InviteNavigation`) and the boxed-name reader;
  - the member's visit (`AllowInvitesNavigation`, `note_visit`);
  - the schedule (`Team`), with D9's hold.
- `wingman/lobby_errands.py`: `LobbyErrands`, and the wiring of both errands (`build`);
  `unheld_for`, the time the startup watchdog counts (Anomaly 031).
- `wingman/main.py`: one `errands` in place of the leaderboard's own hooks, and
  `teams.accept_invite` in place of reading `accept_invite` directly.
- `wingman/config.yaml`: the `teams` section, shipped with no roster and off, and the crops
  `TEAM_PARTY_PANEL`, `TEAM_INVITE_LIST`, `TEAM_INVITE_NAMES`, `TEAM_BACK` and
  `TEAM_ALLOW_INVITES`.
- `wingman/config_schema.py`: the section's defaults and shape (`invite_wait_s` removed by D9).
- `wingman/liveness_guard.py`: `holds`, so a lobby kept on purpose is not a stall
  (Anomaly 031).
- `wingman/teams.py`'s `InvitePolicy`, `read_inviter` and `is_sender`, with the crop
  `TEAM_INVITER`; `wingman/main.py` asks the policy at each INVITED dialog (D11).
  `tests/test_team_invites.py` covers each seat's answers on a fake clock, and reads
  `tests/fixtures/teams/invited_by_mobius0.png` with real OCR.
- `scripts/team.py` and the Makefile's `alpha`, `bravo` and `charlie` (D10, D12). `tests/test_team_cli.py`
  covers them with a recording runner in place of ssh, and runs the peer's check script in
  bash against a fake checkout.
- `tests/test_teams.py`:
  - every outcome of a try and of a visit, on a fake game whose setting steps round or to an
    end;
  - the schedule, on a fake clock;
  - each account's seat;
  - the setting's bar at both scales and under the pointer, on the operator's screens with
    every player's row blacked out;
  - real OCR on the fixtures.

## Validation

First launched on 2026-12-23 at 17:12 (operator: "launch team alpha"). That launch formed no
party and found eight defects, all fixed the same evening:
[Anomaly 031](../anomaly/031-team-alphas-first-launch-read-no-names-and-its-member-never-stopped-waiting.md).
The checks below count from the first sessions on the fixed tree. Each machine's
`config.local.yaml` sets `teams.enabled: true` and the roster.

- **V1. A leader alone.** With its member not running, each try:
  - opens INVITE PLAYERS;
  - reads the rows;
  - logs `offline` or `not listed`;
  - is back in the lobby within 15 s with no ESC pressed;
  - is followed by the round.
- **V2. Team alpha.** With VEDA on `make r` and Impulse on `make r3`, a try ends `joined`, and
  both fly their next round in the same match.
- **V3. Team bravo.** The same with VEDA on `make r1` and Impulse on `make r2`.
- **V4. After a session cycle** on either machine, the party re-forms within one lobby.
- **V5. Nothing is lost.** Over 10 rounds, neither machine logs a LIVENESS GUARD or a
  LOBBY_STALL, and neither reaches Exit to Desktop.
- **V6. The setting.** The member's first visit of a session logs `invites allowed`. A setting
  found at DON'T ALLOW INVITES, on either seat, reads ALL PLAYERS after one visit or try, and
  INVITE SQUADRON is never clicked.
- **V7. A leader set to DON'T ALLOW INVITES.** With the leader's own setting turned to DON'T
  ALLOW INVITES by hand before its launch, its first try logs `invites from DON'T ALLOW
  INVITES > ALL PLAYERS` and goes on to the member's INVITE.
- **V8. No seat flies alone (D9).** Over a team session, neither seat logs `Clicking PLAY`.
  Each round starts from READY, and a seat waiting for its partner logs no LIVENESS GUARD,
  ESC loop or startup STALL.
- **V9. One command (D10).** With nothing running on either machine, `make alpha` starts
  `wingman-r3` on the peer and `make r` here, and the pair goes on as in V2. The same holds for
  `make bravo` (`wingman-r2`, `make r1`), as in V3. Run while a session is up on either
  machine, each target prints `team: not started:` with the reason, and starts nothing.
- **V10. Only the team's invite (D11).** Over a team session, each seat logs `TEAM <NAME>: party
  invite` for every INVITED dialog. The member's leader's invites log `ACCEPTED — its leader
  …'s invite`. Every other invite, on either seat, logs `REJECTED`, and the party is not
  broken by any of them. Each `sender unread` line is counted, because each is a reading
  that failed.
- **V11. Team charlie (D12).** `make charlie` starts `wingman-r3` on the peer and `make r4` here.
  The member logs `TEAM CHARLIE: acct3 is the member`, reads `Dan` off the INVITED dialog and
  accepts (`its leader Dan's invite`), and both seats' rounds are tagged `charlie`. The next
  `make alpha` seats the same acct3 as alpha's member.
- **V12. Solo (D13).** A plain `make r4` logs `TEAMS: acct4 flies solo`, clicks PLAY in its first
  lobby and never opens INVITE PLAYERS.
