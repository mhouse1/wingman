# Design 024 — Wingman Launcher: One Window in Place of Nine Icons

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-26 | 1.10.0          |

Operator, 2026-12-25: "we have quite a few icons now just for wingman ( i count 9+) this is taking up too
much space, we should build a lightweight wingman launcher GUI, with future possiblity of adding other
features such as show terminal, debugging, gracefully shutting down teams and single player on multiple
systems etc. create an hldd in wingman for implementing this".

## Decision summary

1. **One icon opens one small window.** It starts any team or pilot, shows what flies on each machine, and
   says why something cannot start. It replaces the nine icons of
   [ADR 244](../adr/244-gnome-launchers-start-wingman-without-a-terminal.md).
2. **The window owns nothing.** A session runs in a systemd unit of its own. Closing the window, or a crash
   of it, changes nothing for a session. No part of the launcher runs while the window is closed.
3. **The window is a thin face on a command.** One script, `scripts/session-ctl.py`, starts, reports and
   finishes sessions. The window runs it here, and over ssh on a peer. A terminal can do all that the window
   does.
4. **A session takes a finish from a command.** Before, only a key pressed at that machine finished a session
   after its round: `z` in the game's window, or `ctrl+alt+z` on its desktop. A socket that only the login
   running wingman can open adds the same request. No key is injected and no network port opens.
5. **GTK 4 and libadwaita.** Both already load in wingman's environment on VEDA and Impulse, so nothing new
   is installed.
6. **Four phases.** The first replaces the icons. Finishing sessions comes second, the log and terminal
   third, debugging and settings fourth.

**Phase 1 is built** ([ADR 268](../adr/268-one-window-starts-every-team-and-pilot-in-place-of-nine-icons.md),
2026-12-25). Where the build differs from the text below, the ADR holds:

- A unit is named `wingman-<target>-<time>`. A process that outlives a unit with `KillMode=process` keeps the
  unit's name taken, and the next start under it would fail.
- One `session-ctl watch` covers every machine, with one ssh connection a peer. The window itself never sees
  an address, and a peer needs no script of its own for the watch.
- The rows show no rounds and offer no finish before Phase 2.

**Phases 2 to 4 are built** ([ADR 271](../adr/271-the-launcher-finishes-sessions-follows-logs-and-shows-each-setting-as-it-stands.md),
2026-12-26). Most of their live checks are still open, and that ADR lists them.

- Phase 2 adds the owner-only control socket, one-shot finish note for startup gaps, live round
  snapshots, finish/carry-on for a pilot or every seat of a team, and confirmed stop-now. The socket
  remains available through a cycle's relaunch wait and is stopped by the guarded shutdown step.
  Team details also allow finishing an individual seat and show how many seats have closed.
- Phase 3 adds a bounded in-window INFO-and-higher log view and a system-terminal action for this
  machine or a peer.
- Phase 4 adds the preflight, fleet, session-report, screenshot, HUD, settings, dashboard and
  team-report actions. Actions that need this desktop are labelled and disabled on peers.

**Found and fixed on 2026-12-25**, once a session flew with the socket on:

- Every session read "No control socket" and offered no finish: the watch took `uv run`'s process for the
  session's own.
- A finish during matchmaking closed the game with the account still queued
  ([ADR 270](../adr/270-a-stop-in-matchmaking-leaves-the-queue-before-it-closes-the-game.md)).
- A report opened in a 300 px alert dialog, and one that found a problem was cut to three lines. A report has
  a window of its own now, in a fixed-width face, and opens before its command has ended.
- The Terminal button ran a command that does not exist, and a peer's terminal opened in the home folder.
- The log window had no title bar, showed colour codes, and failed after 2,000 lines.
- A blocked team's Details offered to finish the round of whoever flew on its machine.
- A flying team's Details showed its first seat only: the dialog took its height before it was filled.
- The row of a flying session was built anew at each change, so the window scrolled away from the reader.
- `tests/test_launcher_window.py` presses these buttons in the real window.

**A new look on 2026-12-26**: see [The look](#the-look).

**The jet on 2026-12-27** (operator: "update it so the launcher reports which jet it is currently flying
as"): each flying row names it. See [The window](#the-window).

![Mock-up of the window: a flying team with a Finish round button, three teams with their seats, one of them with the reason it cannot start, and five buttons for a single pilot on a chosen machine](024-wingman-launcher/mock-up-of-the-window.png)

*The first mock-up, of 2026-12-25, kept for the record. The window as built is under [The look](#the-look).*

## Context

### What was wrong on 2026-12-25

- **Space.** On VEDA, nine wingman launchers are each installed three times: in the applications menu, on the
  Desktop and in the dash, where they are 9 of 21 pins. Impulse has five, in the menu and the dash. Each new
  account or team adds one more to every place.
- **Silence.** A launcher shows nothing when it refuses. On 2026-12-25 the operator clicked the Delta icon
  at 17:43:54 and at 17:44:42. The first was refused because another launcher still held the lock, the
  second because Impulse's roster had no seat for its account. Both reasons went to the user journal only.
- **No view of the fleet.** Nothing on the desktop says which machine flies which account, or which round it
  is in.
- **Stopping takes a visit to each machine.** `make alpha` starts a team from one machine. Stopping it takes a
  key press at every one.

### What exists, and is reused

| Piece | What it gives the launcher |
|---|---|
| `make r` to `make r4`, `make alpha` to `make foxtrot` | The targets to start. The launcher adds none |
| `scripts/team.py` | The checks before a team starts, the push to each peer, and the start of a member there in a systemd unit |
| `fleet.pull.hosts` and the operator's ssh login ([Design 023](023-fleet-link-veda-and-impulse-hldd.md)) | The list of machines and the way to reach them |
| `teams.roster` | The teams, their seats and the machine each member flies on |
| `Controller.request_finish_round()` ([ADR 094](../adr/094-finish-round-then-exit-hotkey.md)) | The stop that waits for the round, already separate from the key |
| The single-instance guard (SAF-014, [safety requirements](../requirements/001-safety.md)) | The last word on two sessions on one machine |

### Measured on 2026-12-25

| Question | Result |
|---|---|
| A window with nine rows in GTK 4 and libadwaita | Shown in 0.3 to 0.5 s, 59 to 72 MB (proportional set size) |
| The same rows in Tk | Shown in 0.2 s, 15 to 16 MB |
| One command on Impulse over ssh | 0.19 s, or 0.26 s with a login shell and `uv run` |
| The checks before a team starts | 0.04 s for this machine and 0.45 s for a peer |
| A process left behind when its systemd unit's main process ends | Killed with systemd's default. It survives with `KillMode=process` |

The two windows were drawn on a private X display without the graphics card. Phase 1 measures the real one
on the desktop, beside a flying session.

## Goals

- One icon in place of nine, and no more icons when a team or an account is added.
- Every refusal is shown, in words, where the operator clicked.
- One click finishes a team on every machine, each seat after its round.
- The window costs a flying session nothing that can be measured: see the budget below.
- Everything the window does also works from a terminal.

## Non-goals

- **Flying.** The launcher sends no key or click to the game. Takeover stays on the keyboard (SAF-001).
- **Charts.** Scores and history stay on the dashboard
  ([Design 018](018-score-per-round-in-grafana-hldd.md)).
- **A service.** No daemon, no tray icon, no web page, no open port.
- **Windows.** The launcher is for the Ubuntu desktops that fly.
- **Setting a machine up.** That is [Job Aid 015](../job-aids/015-provision-a-wingman-machine.md).

## Design

### The parts

```mermaid
flowchart LR
    subgraph HERE[This machine]
        ICON[One desktop icon]
        WIN[Launcher window]
        CTL[Session control script]
        UNIT[Systemd unit for the session]
        WM[Wingman session]
        SOCK[Control socket]
        ICON --> WIN
        WIN --> CTL
        CTL -->|start| UNIT
        UNIT --> WM
        WM --> SOCK
        CTL -->|status and finish| SOCK
    end
    subgraph PEER[Each fleet peer]
        PCTL[Session control script]
        PUNIT[Systemd unit for the session]
        PSOCK[Control socket]
        PCTL -->|start| PUNIT
        PCTL -->|status and finish| PSOCK
    end
    WIN -->|over ssh| PCTL
```

Without the diagram: the icon opens the window. The window runs the control script on this machine, and
over ssh on each peer. The script starts a session in a systemd unit, and asks a running session for its
status, or to finish, over that session's control socket.

### The window

It has four groups. The machine is chosen once, for the pilots, the tools and Stop now together.

| Group | Each row or button | Actions |
|---|---|---|
| **Flying now** | A team, or a pilot on a machine: its jet, its round, its state, and any seat that differs from the rest | Finish round or Carry on, Log, and Details for a team |
| **Teams** | Each team in `teams.roster` and where its seats fly, or the first reason it cannot start | Start, or Details with every machine's reasons |
| **One pilot** | R to R4, on the chosen machine | Start |
| **Tools** | Watch, Pictures, Checks, Reports and Settings, for the chosen machine, with Stop now under them | Each opens or runs one thing. What needs this desktop is off for a peer |

- **The rows come from the roster and the host list.** A new team appears by itself. The accounts come from
  the table in `scripts/team.py`.
- **Names only.** A machine shows by its fleet name, never its address. The window reads addresses from the
  untracked `config.local.yaml` and hands them only to ssh.
- **An account flies on one machine at a time.** The game signs an account out of one device when it signs
  in on another. The window knows what every machine flies, so it refuses R3 here while R3 flies on Impulse,
  and says so.
- **Every pilot is available on every machine** (operator, 2026-12-28; R4 was on VEDA and Impulse only).
  `ONLY_ON` in `wingman/machine_state.py` can keep one to named machines. Its button is then off elsewhere and
  reads "not here", and `session-ctl.py` and a team's roster refuse it too. A plain `make rN` does not ask.
- **The jet stands before the round**: "YF-23 BLACK WIDOW · round 8 · Battle", for each seat of a team too, and
  in `make sessions`. It is the name that the round is tagged with, read off the lobby as PLAY or READY is
  clicked ([ADR 167](../adr/167-read-each-rounds-jet-from-the-lobby.md)), and again in the wait for a match
  ([ADR 168](../adr/168-read-the-jet-again-through-the-wait-for-a-match.md)).
  - **The lobby shows none.** The name on record there is the last round's, and the operator may have picked
    another jet since.
  - **"jet not read"** in a battle means that the read failed, or that the session began in the middle of a
    round.
  - A session that started with older code does not tell its jet, and its row says nothing about it.
- **On a peer** the same window shows that machine alone, because a peer lists no hosts and holds no
  credentials (Design 023).

### The look

Operator, 2026-12-26: "add color so i can remember which buttons are which , use anacondaapp's snake UI
theme".

![The window: on the left two flying pilots and the five teams with a coloured chip for each pilot, on the right the machine switch, five pilot buttons and five coloured rows of tools](024-wingman-launcher/the-window.png)

*The real window. The sessions in it are made up.*

- **The palette** is the dark one of anacondaapp's `Theme.qml`: a forest ground, viper green and the gold of
  the snake's belly, with a band of its scales under the title. The values are in
  `wingman/launcher_theme.py`.
- **A colour says what a button is**, and a word or an icon always says the same:

| What | Colour |
|---|---|
| Start, Finish round, Stop now | Green, gold, red, solid |
| R, R1, R2, R3, R4 | Lime, ivory, teal, violet, orange: on the button, in each team and while it flies |
| Watch, Pictures, Checks, Reports, Settings | Green, rose, blue, gold, grey, as a tint with a coloured icon |

- **No pilot shares a colour with a tool or an action.** Theme.qml's orange and rose are too near each other to
  be two pilots, so rose went to a row of tools.
- **A button keeps its place.** What changes stands on the left, and what is pressed by habit on the right.
  Everything fits without scrolling at 1040 by 860, with six teams. Under 900 wide the two columns stand below
  each other.
- **A pilot that cannot start keeps its colour**, as an outline. The one that flies says so.
- **Busy is no warning.** A team whose machine flies something else shows a pause mark. The amber triangle is
  for a fault.
- **A setting shows how it stands** on the chosen machine: the rounds, and On or Off for the invites and the
  HUD picture. It is what that machine's next session will read, so a session already flying may still have
  the old one. `session-ctl.py settings` reads it from the machine's own files.
- **Each machine shows how far its code is from the code here**, under its name (operator, 2026-12-26): "same
  code", "3 files behind", "2 commits behind" in gold, or "1 file ahead" in red, which is work that only that
  machine has. This machine shows its commit and how many files are not committed.
  - **Pointing at a machine lists the commits and the files**, and says when its code was sent.
  - **The files decide, not the commits.** A peer flies a snapshot of VEDA's working tree, so it can have code
    that no commit holds yet. A commit counts only if it changed code that the machine lacks. Documents and tests
    do not count.
  - **"new code at next start"** (operator, 2026-12-27), in grey, means that this machine's code is already
    there and goes into place when that machine next starts a session
    ([ADR 273](../adr/273-a-peer-takes-the-pushed-code-before-it-opens-the-game.md)). Only what has not been
    sent counts as behind. Both peers had shown "4 files behind" with those four files already there. Code that
    the machine refused does not count as waiting.
  - **"older code" in a flying row** means that wingman changed on that machine's disk after its session started.
  - `wingman/code_version.py` reads and compares. It is sent to a peer as `machine_state.py` is, and writes
    nothing there. The answer comes with the settings, and is asked for again when a machine starts or ends a
    session, or when you come back to the window. A start on this machine asks all of them again, because it
    sends them its code. `make sessions` prints it too.
- **Finish round answers at once**, and the row says what the session waits for: "closes after this round" or
  "closing from the lobby".
- **The cost**, measured on 2026-12-26 on a private display: 55 MB, and no processor time with nothing
  changing. A session that changed five times a second took 1% of a core, where it took 6% before.

### The icon

- `make install-launchers` installs one entry, `org.wingman.Launcher`, once in each of the three places. It
  removes the nine old entries, shortcuts and pins.
- A left click opens the window, or brings the open one to the front.
- A right click lists the teams, through the desktop entry's own `Actions`. A team that starts well then
  takes two clicks and no window. If it is refused, the window opens on the reason.

### Starting a session

1. The window asks `session-ctl check` for every team when it opens, and again when a machine's state
   changes. The check is `team.py`'s own, without the push and the start. It asks every machine and collects
   all the reasons, where `make <team>` stops at the first.
2. Start runs the make target in a systemd user unit, `wingman-<target>`, as `team.py` already does for a
   member.
   - The unit sets `KillMode=process`. With systemd's default, the end of the unit also kills a game that
     wingman left open on purpose, and the airspace build that `make r` leaves running.
   - The members' units on a peer have the default today. Phase 1 gives them the same setting.
3. The window shows the unit's output line by line until the session answers, such as `team: impulse does
   not answer; trying again for 120s`. A start that fails leaves its last lines in the row.
4. A pilot started on a peer gets this machine's tree first, as a team's member does. The machines then fly
   the same code (Design 023).

`team.py` refuses to start while a `wingman-r*` unit runs. It must learn the teams' unit names as well,
and leave out the unit it is itself running in.

### The control socket

A session listens on `$XDG_RUNTIME_DIR/wingman/control.sock`. A request is one line of JSON, and so is its
answer.

| Request | What it does |
|---|---|
| `status` | Returns the snapshot below |
| `finish` | Finishes the round, then closes wingman and the game: a `z` that never toggles. Sent twice, it is still one finish |
| `carry-on` | Takes a pending finish back |
| `stop-now` | Phase 4. Ends the session at once and closes the game, as Backspace twice does. The window asks first, because it abandons the aircraft |

- **`finish` and `carry-on` are two requests, not one switch.** `z` cancels a pending stop when pressed again.
  Over a slow link a repeated click would then undo itself.
- **`finish` also ends the relaunch loop.** While the session cycle's own stop is pending
  ([ADR 202](../adr/202-restart-the-game-every-30-rounds.md)), a `z` cancels that stop. A `finish` keeps the
  stop and turns off the relaunch that would follow.
- **The key and the socket share one method**, so the two cannot drift apart. The key's log line says where
  a stop came from, and the socket's says the same.
- **The snapshot** holds the account, the team and seat, the jet, the game state, the round and the cycle's
  length, whether a finish is pending, whether the operator holds the game, the start time and the tree's hash.
  Design 023's Phase 3 heartbeat carries most of the same fields: one function builds both.
- **It never slows a tick.** The main loop leaves a snapshot behind once a tick. A daemon thread answers from
  it, stops on a `threading.Event`, and is a step of the shutdown
  ([ADR 261](../adr/261-the-shutdown-runs-in-guarded-steps-and-a-forced-exit-tries-the-key-release.md)).
- **It outlives the round loop.** The thread keeps answering through the two-minute wait between two
  sessions, where a `finish` ends the wait and nothing relaunches.
- **`main()` is at its size ceiling** ([ADR 251](../adr/251-the-ratchet-counts-code-and-branches-and-only-the-controller-touches-its-private-state.md)),
  so the socket is built and stopped in its own module, `wingman/session_control.py`.

**When no session is there to ask.** While the game starts, or restarts between two sessions, there is no
socket. `finish` then leaves a note beside it. The `make r` loop looks for the note before it relaunches,
and wingman looks for it as it starts. Either one ends the run and closes the game. A new start clears the
note.

### What a machine can be doing

| State | How the script knows | What the window offers |
|---|---|---|
| Free | No unit, no `make r` loop, no session | Start |
| Starting | A unit or a loop, and no socket yet | Finish |
| Flying | The socket answers | Finish round |
| Finishing | The snapshot says a finish is pending | Carry on |
| Between sessions | The socket answers from the ADR 202 wait | Finish |
| Flown by you | The snapshot says the operator holds the game | Finish round |
| Flying, older code | A session, and no socket after the start | Nothing. The row says to press `z` in that game |
| No answer | ssh failed, with its own error | Try again |

GNOME's own idea of a running app is no evidence. On 2026-12-25 ten scopes from finished launches still
counted as running, with no process in them.

### Finishing a team

1. The window sends `finish` to every seat at the same time.
2. Each seat flies its round to the end. No seat readies for another: a pending finish already bars the
   PLAY and READY clicks.
3. Each seat closes at its next lobby. The row counts them down: "Finishing, 1 of 3 closed".
4. A machine that does not answer keeps its own line, with Try again. The others finish all the same. The
   seat left behind then holds its lobby for a team that is gone, and raises
   [ADR 262](../adr/262-a-teams-seat-that-waits-alone-for-15-minutes-raises-an-alarm.md)'s alarm after 15
   minutes.

### Watching the machines

- For this machine and for each peer, the window keeps one `session-ctl watch` running. It prints a line
  when something changes, and at least every 5 s.
- A peer's watch runs over one ssh connection, so no login repeats. It ends when the window closes.
- A peer silent for 15 s shows as "no answer". The window tries it again after 5 s, then ever more slowly up
  to once a minute.

### Keeping it light

| Budget, with the window open | Limit |
|---|---|
| Click to window | 1 s |
| Memory, proportional set size | 80 MB |
| Processor, nothing changing | 1% of one core |
| Graphics card | None: the window draws with GTK's software renderer, `GSK_RENDERER=cairo` |
| With the window closed | No process on any machine |

- The window imports no analyzer, OpenCV or EasyOCR. A test fails if it does.
- Every command runs asynchronously, so a peer that hangs cannot freeze the window.

### Safety and security

- **Who can finish a session.** The socket's folder has mode 0700 and the socket 0600. The session also
  checks the caller's user id (`SO_PEERCRED`).
- **From another machine** the way in is the ssh login that already starts a member. The launcher adds no
  key, no password and no port.
- **A fixed list of requests.** None takes a path, a command or free text. A target must be one of the known
  accounts or teams.
- **Losing the link changes nothing.** No session depends on the window, the socket or ssh to fly on.
- **Two starts at once.** The desktop launchers' lock stays, and SAF-014 still refuses a second session.
- **The requirement** is SAF-016 ([safety requirements](../requirements/001-safety.md)): a finish from outside
  the game abandons no round, presses no key, and is accepted from wingman's own login only.
- **Nothing private is tracked.** The repository is public. Addresses and logins stay in
  `config.local.yaml` and `~/.ssh`.

### Later features, and where they fit

| Feature | How | Phase |
|---|---|---|
| Show log | The last lines at INFO and above, inside the window, from a peer as well. It follows the end of the file: a session writes tens of megabytes | 3 |
| Show terminal | Opens the system's own terminal on the live log, or on a shell in that machine's checkout | 3 |
| Debugging | Take a screenshot, open the newest one, open the live HUD picture, `make preflight`, `make fleet-check`, `make session-report` | 4 |
| Settings | Rounds in a session (`make rounds`), invites (`make invite`), the HUD picture (`make hud`). Each button shows the present value | 4 |
| Stop now | `stop-now`, after a confirmation | 4 |
| Reports | A link to the dashboard, and `make team-report` for a team that has just closed | 4 |

A terminal inside the window needs VTE for GTK 4, which is not installed on VEDA. Opening the system's
terminal needs nothing.

### Make targets

| Target | What it does |
|---|---|
| `make launcher` | Opens the window |
| `make sessions` | Prints what each machine is doing |
| `make finish` | Finishes the session here. `TEAM=alpha` finishes every seat, `HOST=impulse` one machine |
| `make install-launchers` | Installs the one icon and removes the nine |

The same actions are available without the window: `session-ctl.py finish`, `carry-on`,
`stop-now`, `log`, `terminal`, `settings` and the allowlisted `action` commands. `finish` and `carry-on`
accept `--team` or `--host`. The window confirms `stop-now` before sending it.

### Files

| File | Phase | Change |
|---|---|---|
| `scripts/launcher.py` | 1, 3, 4 | The window, live logs, terminal, diagnostics, settings and reports. GTK only, no decisions |
| `wingman/launcher_model.py` | 1, 2 | Rows, states and actions from config, watch lines and session snapshots. Standard library, tested without a display |
| `wingman/launcher_theme.py` | 4 | The palette, what each colour stands for, and the style sheet. Standard library |
| `scripts/session-ctl.py` | 1, 2, 3, 4 | `start`, `check`, `watch`, `finish`, `carry-on`, `stop-now`, log, terminal, settings and allowlisted actions |
| `wingman/code_version.py` | 4 | New: which code a machine has, and how far that is from the code here. Standard library |
| `scripts/session-control.py` | 2 | New: fixed local-socket requests and startup finish note |
| `wingman/session_control.py` | 2 | New: private socket, main-loop snapshot, request dispatch and shutdown |
| `wingman/machine_state.py` | 1, 2 | Also reads the live session snapshot from the local socket |
| `scripts/team.py` | 1 | `check` collects every machine's reasons. `KillMode=process`. The teams' unit names |
| `examples/linux/org.wingman.Launcher.desktop` and its icon | 1 | New, in place of nine of each |
| `scripts/install-launchers.sh` | 1 | Installs one entry and removes the old ones |
| `wingman/hotkeys.py`, `wingman/controller.py` | 2 | The key and socket use the same finish-request method |
| `wingman/session_end.py`, `wingman/shutdown.py` | 2 | Stop-now closes the session; control socket is a guarded shutdown step |
| `tests/preflight.py` | 4 | Verifies GTK 4 and libadwaita import |
| `Makefile` | 1, 2 | Launcher, status and finish targets |

## Phases

```mermaid
flowchart LR
    P1[Phase 1 one window starts everything] --> P2[Phase 2 finish from the window]
    P2 --> P3[Phase 3 log and terminal]
    P2 --> P4[Phase 4 debugging and settings]
```

| Phase | What the operator gets | Done when |
|---|---|---|
| 1 | One icon. Start any team here, or any pilot here or on a peer. See which machine is busy, and why a start is refused | Every target has been started from the window. Both refusals of 2026-12-25 show in the window. The budget is met beside a flying session. The nine icons are gone from VEDA, and the five from Impulse |
| 2 | Rounds and states, live. Finish a pilot, a whole team or one team seat from one place, and take it back | A team on every machine finishes its round and closes from one click. A finish during a game start and one during the two-minute wait both end the run. No round is recorded as abandoned |
| 3 | The log and a terminal for any machine | A peer's log follows live, with no effect on that session's tick time |
| 4 | Debugging, settings, stop now | Each action works on this machine and on a peer, or says that it is for this machine only |

Phase 1 needs no change to a flying session, so it can ship first. The ADR written with it supersedes ADR
244's D1 and D4, one launcher for each target and all of them in the dash.

## Validation

- **Model tests, no display:** each state in the table gives its buttons. A roster with a new team gives a
  new row. An account that flies elsewhere is refused. Live snapshots show the jet and rounds, and offer
  finish or carry-on. No text ever holds an address.
- **Control tests:** repeated finish requests are idempotent; carry-on clears a pending finish; a startup
  finish note is consumed once; the socket accepts only fixed requests and checks the caller's user id.
  A malformed request changes nothing, and the thread stops within 1 s of shutdown.
- **Unit test of the unit:** a stand-in game outlives a unit that ends on purpose with the game open.
- **Import test:** the window loads without OpenCV, torch or EasyOCR.
- **Tools tests:** log tails are bounded and omit DEBUG lines; rounds accepts only positive whole numbers;
  peer-only actions say when an action belongs on this machine.
- **Replay gate:** `make rr-path1-gate` passes with the socket on.
- **Live, not yet recorded:** each phase's "Done when", recorded in its ADR. The tick time's 95th
  percentile is compared over sessions with the window open and closed.

## Risks

| Risk | What limits it |
|---|---|
| The window takes memory or processor from the game | The budget, measured in Phase 1. Close the window: nothing depends on it |
| A finish arrives by mistake | It never abandons a round, the row shows it, and Carry on takes it back |
| A machine flies older code, with no socket | The row says so. The next start pushes this tree |
| The launcher breaks, and the icons are gone | Every make target still works from a terminal, and `make sessions` and `make finish` need no window |
| GTK changes with an Ubuntu release upgrade | `make preflight` gains a check that GTK 4 and libadwaita load |
| The window grows into a second dashboard | The non-goals. A feature that charts or keeps history goes to Design 018 |

## Alternatives considered

- **One icon whose right-click menu starts everything, and no window.** Almost free, and part of this design.
  Alone it still hides every refusal, shows nothing that flies and cannot finish a session.
- **A GNOME app folder for the nine icons.** Tidies the applications menu only. The Desktop and the dash stay
  full.
- **Tk.** A fifth of the memory. It has no native Wayland window, no dark style that follows the desktop, and
  no single running copy without more code. The 45 to 55 MB it saves is held only while the window is open.
  It stays the fallback if GTK misses the budget.
- **A web page, or panels in Grafana.** Needs a service that runs all the time, a port, and a login to
  protect buttons that stop sessions.
- **A GNOME Shell extension.** The lightest to look at, but it runs inside the desktop's own process. A fault
  there takes the desktop down in the middle of a session.
- **Finish by a signal to wingman.** No new socket, but no answer, no status, and no way to tell a finish from
  taking it back.
- **Finish by sending `z` to the game's window.** Wingman would accept it, because it never presses `z` itself.
  But the key toggles, returns no answer, lands in the chat when that is open, and reaches nobody between two
  sessions.

## Open questions

| # | Question | Proposed answer |
|---|---|---|
| 1 | Remove the nine icons in Phase 1, or keep them in the applications menu for a while? | Remove them. The make targets are the fallback |
| 2 | Should a left click on the icon start the last team, instead of opening the window? | No. A start by accident signs accounts out elsewhere |
| 3 | Does finishing a team always finish every seat? | Yes. One seat can still be finished from its machine's own row |
| 4 | Should the window also open on each peer? | Yes, with the same command. It shows that machine only |

## Relationship to other documents

- [ADR 244](../adr/244-gnome-launchers-start-wingman-without-a-terminal.md): the launchers this replaces. Its
  rules on terminals, the lock and the shell's environment (D2, D3 and D5) still hold.
- [ADR 256](../adr/256-each-teams-leader-invites-its-member-from-each-solo-lobby.md) and
  [ADR 267](../adr/267-a-team-may-have-more-than-one-member-and-no-seat-readies-until-the-party-is-full.md):
  the teams it starts, and the checks before a start.
- [ADR 094](../adr/094-finish-round-then-exit-hotkey.md) and
  [ADR 260](../adr/260-a-guard-a-stall-or-a-crash-closes-the-game-and-relaunches-within-a-limit.md): what a
  finish means, and how a session ends.
- [Design 023](023-fleet-link-veda-and-impulse-hldd.md): the hosts, the push and the heartbeat. When its Phase
  3 is built, the window can read the heartbeats in place of the ssh watch.
- [Design 009](009-nested-display-isolation-hldd.md): the game's own display, and which keys reach wingman from
  it and from the desktop.
