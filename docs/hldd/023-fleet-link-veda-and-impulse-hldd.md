# Design 023 — Fleet Link: VEDA and Impulse Now, a Squadron Later

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-22 | 1.10.0          |

Operator, 2026-12-22: "create an HLDD for implementing a link from VEDA to impulse with the goal for
future squadron coordination when we add other instances, assume all wingman instances are on the
same wifi network and is running LTS ubuntu like VEDA, with future goals for applying HLDD4 and
HLDD2, early phases will be to provide capability to track performance of impulse on the dashboard
and be able to compare if wingman runs better on VEDA or impulse". The request comes from
[Action Item 007](../action-item/007-build-link-to-impulse.md).

## Decision summary

1. **Two channels.**
   - Finished session files travel after the session. VEDA pulls them from each peer with rsync
     over SSH, read-only.
   - From Phase 3, a small live message travels during the session: a UDP heartbeat every 2 s.
   - The dashboard needs only the first channel. Squadron coordination needs the second.
2. **VEDA collects, and a peer holds no credentials.** VEDA keeps the dashboard, the history and the
   pull key. In Phase 1a a peer adds an outbox step after each wingman exit: it copies its finished
   files to an outbox outside its checkout. The pull key can read that outbox and nothing
   else.
3. **Every row names its host.** The folder a file lands in on VEDA sets the host, never the file's
   content. VEDA's existing rows become `host = veda`.
4. **The hosts fly the same code, config and data, or the comparison means nothing.**
   - At each of its session starts, VEDA pushes the working tree it is about to fly to each peer
     (operator, 2026-12-22). The terrain data, the airspace records, the trial shares and the
     pictures a session matches the screen against go with it.
   - A peer switches to the pushed tree at its own next session start, before it opens the game
     ([ADR 273](../adr/273-a-peer-takes-the-pushed-code-before-it-opens-the-game.md)), never in
     mid-session.
   - Each session records a machine card: hardware, OS, the tree's hash and the config hash. The
     dashboard compares hosts only where the cards match.
5. **Two comparisons, two methods.**
   - Machine figures, such as OCR time, reaction time and tick period, are compared per session.
     They need tens of sessions.
   - Outcome figures, such as score and crashes, need about 400 rounds a host. Both hosts fly in
     the same hours, and the rounds are compared within jet.
6. **The link never stalls, slows or steers a flying instance until a phase says so.**
   - Once it steers, it sets objectives and targets only, below every safety behaviour.
   - When a peer is missing, an instance flies alone, as it does today.
7. **Coordination waits for the same match.**
   - Designs [004](004-strike-package-bravo-hldd.md) and [002](002-alpha-strike-hldd.md) need their
     instances in one match, as one party. That is Phase 5.
   - The coordination then runs in shadow, then as a per-round trial.
8. **No machine details or secrets in tracked files.** The repository is public.
   - This design names the hosts and says nothing else about them.
   - Each host's hardware, OS and network go only into its machine card, which is untracked. The log
     carries a hash of the card.
   - The heartbeat carries game state only. Host addresses live only in `config.local.yaml`.

```mermaid
flowchart LR
    subgraph IMP[Impulse]
        IW[Wingman session]
        IF[Outbox of finished files]
        IW --> IF
    end
    subgraph VH[VEDA]
        VW[Wingman session]
        VF[Own stats run and log files]
        PULL[Fleet pull]
        FF[Fleet folder per host]
        LST[Fleet listener]
        ING[Round scores ingest]
        PG[Postgres]
        GF[Grafana dashboard]
        VW --> VF
        PULL --> FF
        LST --> FF
        VF --> ING
        FF --> ING
        ING --> PG
        PG --> GF
    end
    IF -->|rsync over SSH read-only| PULL
    IW -.->|heartbeat over UDP from Phase 3| LST
    IW -.-|intent from Phase 6| VW
```

Without the diagram: on Impulse, a wingman session ends by copying its finished stats, run and log
files to an outbox. VEDA's fleet pull copies the outbox into a folder for that host. From there the
existing ingest loads them into Postgres beside VEDA's own files, and Grafana charts them. From
Phase 3, each instance's heartbeat reaches a listener on VEDA, which writes to the same host folder.
From Phase 6 the instances exchange intent with each other directly.

## Context

### The hosts

- **VEDA** is the operator's main machine and the only dashboard host
  ([ADR 100](../adr/100-repository-growth-and-generated-artifacts.md) D8). **Impulse** is the second
  instance.
- **A machine with nobody logged in** flies on a headless desktop of wingman's own
  ([ADR 272](../adr/272-a-machine-with-nobody-logged-in-flies-on-a-headless-desktop.md)), and a team's check
  refuses one whose desktop has no monitor.
- **A third machine** joins as a peer (operator, 2026-12-25), to fly the third seat of team delta
  ([ADR 267](../adr/267-a-team-may-have-more-than-one-member-and-no-seat-readies-until-the-party-is-full.md)).
  Its name and address are in `config.local.yaml` only.
- **The premise** (operator): every instance runs the same Ubuntu LTS release, on one wifi LAN.
- **The same accounts** (operator, 2026-12-22).
  - An account prefix such as `acct2` logs in the same game account on every host. The ingest's
    pilot names (`ACCOUNT_NAMES`) therefore hold for every host.
  - An account can be logged in on one device at a time. On 2026-12-22 a second sign-in showed
    the session on VEDA "Connected on a different device", and that session waited in
    `GAME_UNKNOWN` until the operator relaunched it: wingman has no crop for that screen. Hosts
    that fly at once fly different accounts.
- **A checkout path per host.** The operator expected each peer's checkout at VEDA's path. On
  2026-12-22 Impulse's active checkout, the one its sessions ran from, was at a different path, so
  each host's `checkout` is set in VEDA's `config.local.yaml` (open question 8).
- **Machine details stay out of this repository**, which is public.
  - This document names the hosts and says nothing about their hardware, OS release or network.
  - Each session records those details in its untracked machine card (see "Same code, config and
    data"), and the comparison reads them from there.

### What exists

- **The dashboard** ([Design 018](018-score-per-round-in-grafana-hldd.md)) runs Postgres and Grafana
  in Docker on VEDA.
  - `scripts/round-scores.py` reads `docs/performance/{current,release}` and `logs/`. It keeps no
    state and reloads everything on each run.
  - Every dashboard target carries `require-veda`, and the after-session ingest checks
    `socket.gethostname()`.
  - Design 018 lists "Other hosts" as a non-goal: rounds flown elsewhere are not collected. This
    design lifts that non-goal.
- **What a session writes.** Measured on one 30-round session in December 2026:
  - The stats file (`run_<id>_stats.json`), 56 KB. Each mission record carries the score, the
    K/D/A and the round's tags: `jet` and every trial arm.
  - The run file (`run_<id>.json`), 1.7 KB. It holds the OCR time per crop, the missile warning to
    flares time, and a `host` block ([ADR 095](../adr/095-host-contention-in-the-session-record.md)):
    `hostname`, `cpu_count`, `rd_mode`, and the load at start and end.
  - The log, 42.7 MB, or 5.1 MB with zstd. It holds the `RESOURCE` samples, the `PURSUIT SUMMARY`
    and `PATHVIEW SUMMARY` lines, and `TERRAIN: … ms=`. The log does not name its host.
- **Impulse already keeps its own history** (checked 2026-12-22).
  - Its `docs/performance/current/` holds 174 sessions, flown on the same accounts as VEDA's, from
    2026-08-23 to 2026-12-21: 2,422 rounds, 605 of them with a score read. Its capture budget has
    kept its newest 200 logs.
  - Phase 1a's first pull is therefore a backfill, and Phase 2 starts with Impulse's past rounds in
    hand. Those rounds still count only where they meet Phase 2's rules: flown in the same hours as
    VEDA, on matching code.
  - 169 of its 173 run files name `impulse` as their host. The other four predate the `host` block,
    so the folder, not the file, has to set the host.
- **Behaviour already tied to VEDA:**
  - `_terrain_service_config` in `wingman/main.py` turns the terrain service off on any host but
    `veda`, and logs "map data is VEDA-only". The map data is `test_screenshots/terrain/`, 757 MB
    and untracked.
  - The learned trial shares are `test_screenshots/trials/*.json`, also untracked.
    `scripts/trial-shares.py` writes them on VEDA, from VEDA's stats files.
  - `make r` runs `airspace-build` after every session, wherever `test_screenshots/terrain/` exists.
    It rebuilds the free-airspace records and golden paths
    ([Design 017](017-terrain-map-from-flight-footage-hldd.md)) from that host's own logs.
  - `wingman/config.local.yaml` differs per machine (CR-018-16).
  - `WINGMAN_VERSION` names a release, not the code that flew. VEDA flies its working tree, which
    the [ADR 202](../adr/202-restart-the-game-every-30-rounds.md) loop picks up every 30 rounds. Two
    sessions at 1.10.0 can therefore fly different code.
- **The instances do not talk to each other.**
  - Design 002 says so in its emote architecture: "There is no direct inter-process communication
    between instances; the shared medium is the in-game emote display."
  - Design 004 splits the bases between AI wingmen by a deterministic rule. The rule assumes that
    every AI read the same emote.
  - Neither design has a transport.

## Goals

1. Impulse's sessions appear on VEDA's dashboard beside VEDA's, with no manual copy.
2. Answer whether wingman runs better on VEDA or on Impulse, for machine figures and for outcome
   figures, with the count and the interval behind each answer.
3. Both hosts fly the same code, config and data, and each session records which, so that a
   difference between hosts is the machine's.
4. A live channel between instances, measured on the real wifi during matches before anything steers
   on it.
5. Room for N instances without a redesign: a third host takes a line of config and a key.
6. A foundation for Designs 004 and 002: instances in the same match share their intent and split
   objectives.
7. The link never slows, stalls or steers a flying instance until a phase says so, and never
   overrides a safety behaviour.
8. No secret and no machine detail reaches a tracked file, the LAN or the dashboard's port: no
   hardware, OS release, address, home path or key.

## Non-goals

- **Remote control.** VEDA does not send keys or clicks to Impulse's game. Each host flies its own
  game, and the operator's takeover stays local to the host.
- **Pictures between hosts.** No streaming of frames or video. Watching a peer's game is a remote
  desktop's job.
- **Links beyond the LAN.** No internet path, VPN or cloud relay.
- **A dashboard on each host.** VEDA is the only collector.
- **The Captain on the link.** The human Captain still commands by emote, as in Designs 002 and 004.
  The link joins wingman instances only.
- **Consensus or leader election.** Each instance resolves conflicts locally by one shared rule (see
  Squadron coordination).

## Design

### Channel 1: finished files, pulled by VEDA (Phase 1a)

**What crosses.** Only what the peer copies to its outbox:
- The session's run and stats files, from `docs/performance/current/`, copied when the session ends.
- The session's log, once it is complete.
  - A log is complete once wingman has exited. The step copies `wingman.log` under the name the
    next start's rotation will give it, `logs/wingman_<last-write-time>.log`
    (`_rotate_previous_log`). The ingest and `airspace-record.py` then see one file per session,
    as on VEDA.
  - The step also copies any rotated log the outbox has not had, which covers a session whose
    machine lost power before the step ran.
- Never the checkout, `config.local.yaml`, screenshots, recordings or anything of the game's.

**The outbox.** `fleet.outbox`, by default `~/.local/share/wingman/outbox/`, outside the checkout.
- The step that fills it runs in the `make r` recipe after each wingman exit, whatever the exit
  status. An ADR 202 relaunch (exit 75) runs it too, so each 30-round session reaches the outbox
  before the next one starts. Nothing runs inside wingman.
- It copies files and keeps their modification times. It never moves a file that the peer's own
  tools read.
- Each copy lands in one rename, from a staging folder beside the outbox, so a pull never takes half
  a file. A ledger beside the outbox names each file copied, so a pruned file is not copied again.
  The pull key reaches neither.
- A file last written before the outbox was first filled goes only by the backfill, so turning the
  fleet on does not copy a host's whole history unasked.
- It prunes a file 14 days (`fleet.outbox_days`) after the file entered the outbox. The entry time is
  the file's ctime, because the copy keeps the original mtime. A peer that VEDA cannot reach for a
  while loses nothing.
- **Backfill.** `make fleet-backfill`, run once on a peer, copies its existing run files, stats files
  and rotated logs into the outbox. Impulse's history (see "What exists") reaches VEDA this way.

**Where it lands.** In `fleet/<host>/performance/` and `fleet/<host>/logs/` in VEDA's checkout,
untracked through `.gitignore`. The folder sits outside `docs/`, so the numbering rule never reaches
these generated files.

**How.**
- `make fleet-pull` on VEDA runs rsync for each peer in `fleet.pull.hosts`. The command is
  `rsync -a --partial-dir=.rsync-partial --delay-updates --compress --bwlimit=<KB/s>` over
  `ssh -i ~/.ssh/wingman_fleet -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=5`, and
  copies the outbox.
  - An interrupted transfer keeps its part in `.rsync-partial/`, and a finished one renames its
    files into place together. The ingest never reads half a file.
- The pull never passes `--delete`. The peer prunes its own outbox, and VEDA keeps its copies under
  its own capture budget.
- The key is a dedicated ed25519 key without a passphrase, used for nothing else. In the peer's
  `~/.ssh/authorized_keys` it is restricted to read-only rsync of the outbox:

  ```text
  restrict,command="rrsync -ro .local/share/wingman/outbox" ssh-ed25519 <public key> wingman-fleet-pull
  ```

  - sshd runs the command in the login's home, so the outbox is named relative to it and the line
    holds no home path. `make fleet-check` prints the line for the key it finds
    (`scripts/fleet.py authorized-key`).

  - With this key, VEDA can read the outbox and nothing else. It cannot read the checkout or the
    home folder, and it gets no shell, no write access and no forwarding.
  - So the peer decides what leaves it. Secrets elsewhere on the peer, such as its
    `config.local.yaml` or its HMAC key, cannot be pulled.
  - The private key stays on VEDA, and no key is ever written into the repository.
- **When.**
  - When VEDA's `make r` loop ends (any exit but 75): the pull runs just before the recipe's
    after-session ingest, for at most 2 minutes, and leaves the ingest to that step.
  - From a systemd user timer on VEDA every 15 minutes (`make install-fleet-timer`), so a peer's
    rounds arrive while VEDA is not flying.
  - A pull that brings new files runs the ingest when the stack is up.
- **The wifi carries both games.**
  - A 30-round log is 5 MB compressed. At `--bwlimit=2000` (2 MB/s) it crosses in about 3 s, and a
    stats file in a fraction of a second.
  - From Phase 3, VEDA skips a peer whose heartbeat says it is in battle, unless that peer's last
    pull is more than 2 hours old.
- **A peer that is off.** SSH fails within 5 s. The pull prints one line and goes on to the next
  peer.

```mermaid
sequenceDiagram
    participant IW as Impulse wingman
    participant IFS as Impulse outbox
    participant VT as VEDA timer
    participant VP as VEDA fleet pull
    participant DB as Postgres
    IW->>IFS: session ends and copies its files to the outbox
    VT->>VP: every 15 minutes
    VP->>IFS: rsync read-only over SSH
    IFS-->>VP: new files only
    VP->>DB: ingest tags each row with host impulse
```

### Every row names its host (Phase 1a)

- **Sources.** The ingest reads a list of sources, each one a host and its folders.
  - VEDA's own folders are host `veda`, and each `fleet/<host>/` folder is `<host>`.
  - The folder sets the host. When a run file's `host.hostname` disagrees, the ingest skips that
    session and prints it, so a misplaced file cannot be charted under the wrong machine.
- **Keys.** Every table gains a `host` column, `NOT NULL DEFAULT 'veda'`, and every key gains
  `host`. The tables are `rounds`, `squadron_rankings`, `run_timings`, `resource_samples` and
  `resource_sessions`.
  - The resource tables are keyed by the session's start alone.
  - The others are keyed by `run_id`: the start second and the account prefix, for example
    `20261221_224912_acct4`. Both hosts use the same prefixes. A session rebuilt from a log without
    a stats file gets a `run_id` from its start time alone (`log_run_id`).
  - So two hosts' sessions could share a key. With `host` in every key, they cannot.
  - `schema.sql` must stay idempotent, so each key change runs in a `DO` block that checks
    `pg_constraint` first.
- **Tags.** The ingest also writes `tags.host`, so the Tags panel and any `tags @>` filter see it.
  `run_timings` already takes `host` from the run file.
- **Accounts.** The hosts share their accounts, so `ACCOUNT_NAMES` maps a prefix to the same pilot
  on every host and needs no change.
- **Matching a log to its session.** `logs_to_rebuild` treats a log that starts within 5 s
  (`LOG_MATCH_S`) of a known session as that session. It runs per host, so a VEDA session cannot
  claim an Impulse log.
- **Past rows.** Every row loaded so far is VEDA's, because Design 018 collected no other host.
  - The ingest re-reads every file each time, so the new tag reaches every row whose file is still
    on VEDA.
  - A schema step sets `host = veda` on the rest.
- **The dashboard.**
  - Every panel gets a `host` variable, as `account` and `jet` work today. It defaults to `veda`,
    so the existing panels keep their meaning on the day Impulse's 2,422 backfilled rounds land.
    The Fleet row shows every host.
    The box lists every host with a session on record, so a new machine can be picked before its
    first round.
  - The change markers (`grafana/changes.yaml`) say when a change went live on VEDA. They show only
    when the variable is `veda`, because a peer took each change at a different time.

### Same code, config and data (Phases 1a and 1b)

The question is whether wingman runs better on one machine. A difference in code, config or data
would answer a different question.

**The machine card.** The run file's `host` block grows to the fields below.

| Field | Why |
|---|---|
| `hostname`, `cpu_model`, `threads`, `mem_gb`, `gpu` | The machine |
| `os_release`, `kernel` | Checks that both run the same LTS |
| `power_source`, `power_profile`, and the CPU package temperature and frequency at start and end | A machine on battery or in power-saver flies as a different machine |
| `display_host`, `display_game` | The desktop's size and the size of :3 ([ADR 162](../adr/162-the-nested-display-keeps-its-size.md)) |
| `proton`, `ocr_device` | The game's runtime and where OCR runs |
| `git_head`, `tree` | The code that flew. `tree` is the hash of the whole working tree, with uncommitted and not-yet-added files (see Deploy). Equal trees mean equal code |
| `config_hash`, `overlay_keys` | The merged config, less the keys that differ per machine by design (`fleet`, `nested`, `accept_invite`, `score_dashboard`, `squadron_ranking`, `hud`). The overlay's key names let a difference be named |
| `terrain_maps`, `trial_shares_hash` | The data that flew |

**Where the card goes.** The card describes the operator's machines, and the repository is public,
so the card stays out of every tracked file.
- **In full**, the card goes only into the run file, which is untracked, and from there into VEDA's
  Postgres. Grafana serves it on 127.0.0.1 only (Design 018), so the Fleet row never leaves VEDA.
- **The log** prints one line at start, `FLEET: host=<name> card=<hash>`. The log then names its
  host without describing it. This matters because log lines get quoted into tracked documents:
  seven ADR and anomaly documents quote them today.
- **A document that compares hosts** cites each one by name, with its figures. It never quotes a
  card, an address, a path outside the repository, or a key.

- The `RESOURCE` lines gain the CPU package temperature and frequency (`cpu_temp_c`, `cpu_mhz`), so
  the dashboard can show throttling within a session.
- **The tick.** `main.py` measures each loop's elapsed time against `loop_interval_sec` but records
  no summary. The run file gains the tick's median and p95 and the count of overruns, because the
  tick is the figure most directly tied to the machine.

**Deploy.** The operator allowed VEDA to push its working tree to Impulse (2026-12-22). VEDA pushes
automatically, and a peer applies the pushed tree at its own session boundary.

1. **Snapshot.** At each VEDA session start, VEDA writes its working tree into a throwaway git
   index. This happens in the `make r` recipe before the game launch, and at each ADR 202 relaunch.
   - The index holds every tracked file as it is on disk, and every untracked file that
     `.gitignore` does not exclude.
   - `git write-tree` gives the tree's hash, and `git commit-tree` a commit on top of `HEAD`.
   - VEDA's own index and branch do not change.
2. **Push.** VEDA pushes that commit to each reachable peer's checkout as `refs/fleet/deploy`, over
   the operator's SSH login.
   - With it, rsync copies the data that git ignores and a session reads into the peer's
     `fleet/incoming/`: `test_screenshots/terrain/`, `test_screenshots/trials/`,
     `test_screenshots/special_weapon/glyphs/` (the special weapon's symbols) and
     `test_screenshots/INCOMING.png` (the missile warning). The terrain data is 757 MB the first
     time, then only its changes.
   - The list is `DEPLOY_DATA` in `wingman/fleet.py`. `tests/test_fleet.py` fails when
     `config.yaml` names a file outside it.
   - Until 2026-12-26 the symbols and the warning's picture were missing from the list. A session
     with no symbols does not look for one, so a peer never pressed a special weapon it knows by
     its symbol, nor an unknown one
     ([ADR 190](../adr/190-an-unknown-special-weapon-is-pressed-whenever-it-is-lit.md)). It used
     only those that a jet's own profile names. A comparison of hosts over rounds flown before
     that date includes this difference. The missing warning picture made none: in 165 of VEDA's
     logs, OCR made every detection and the picture none.
   - The push runs detached, so VEDA's session starts at once. Its output goes to
     `fleet/deploy.log`, and a lock keeps two pushes from overlapping.
   - A peer that is off is skipped, and gets the next start's push.
3. **Apply.** At each of the peer's own session starts, before the game launch
   ([ADR 273](../adr/273-a-peer-takes-the-pushed-code-before-it-opens-the-game.md)), its `make r` recipe first copies
   `fleet/incoming/` into `test_screenshots/`, leaving out a transfer still under way. A running
   session's data therefore never changes under it. It then checks out `refs/fleet/deploy`,
   detached and forced, when that tree differs from the one the peer has.
   - It runs `uv sync --all-groups` only when `uv.lock` changed.
   - After the checkout it runs what a live start runs first: it imports `wingman.main` and loads
     the pushed `config.yaml` with the peer's own `config.local.yaml` over it. If either fails, the
     step goes back to the previous tree, which `refs/fleet/previous` keeps with the peer's own
     edits, and says so. It does not try that pushed tree again. A tree pushed in the middle of an
     edit, with a config key its schema does not yet declare, is caught here.
   - The game launch runs in a `make` of its own, so it uses the pushed `Makefile` at once. The `r`
     recipe around it keeps the text it started with until the next `make r`.
   - The check does not cover the launch code. A fault there stops the next start, and another push
     repairs it, because the apply comes first.

- **Why a commit, not a file copy.** A commit of the whole tree carries new files that are not yet
  added. Checking it out also removes files that VEDA deleted or renamed. A copy of `git ls-files`
  would miss the first and leave the second behind. Equal tree hashes also make the parity check
  exact.
- **Why apply at the peer's start.** A peer never changes code in mid-session. It flies at most one
  session behind VEDA: in the ADR 202 loop, about 3.5 hours.
- **The peer's checkout is a deploy target, not a place to edit.**
  - Its path, relative to the home of the login that runs wingman, is `fleet.pull.hosts[].checkout`.
    Without it, VEDA's own path under its home is assumed.
  - The apply step logs any file it overwrote that had local changes.
- **Credentials.** The push uses the operator's own SSH login, not the read-only pull key.
- **By hand.** `make fleet-deploy HOST=<peer>` pushes at once, for a change the operator wants on the
  peer before VEDA's next start.

**The terrain gate.** Once the map data is on the peer, the reason for the `veda`-only gate is gone.
Phase 1b replaces the hostname check with a data check: the terrain service runs wherever its map
data is ([ADR 249](../adr/249-the-terrain-service-runs-wherever-its-map-data-is.md)). Both hosts
then fly the configuration VEDA flies.

**Learned data stays VEDA's.** Two steps learn from a host's own sessions and write data that the
next session flies:
- `trial-shares`, which writes the trial shares.
- `airspace-build`, which writes the free-airspace records and golden paths (Design 017).

Until Phase 4, both steps run on the collector only; on a peer they print that they skipped. The
peer flies VEDA's outputs, which deploy carries. Otherwise each host's data would drift apart after
one session, each learned from half the rounds.

### Comparing VEDA and Impulse (Phase 2)

[ADR 252](../adr/252-each-host-reports-its-own-session-figures-and-veda-compares-them.md) decides how the figures reach VEDA: each host writes them into its own
run file, and VEDA never parses a peer's logs to compare. It also sets the parity rule (code,
not the whole tree) and the verdict.

The comparison asks two questions.

**1. Does wingman run faster on one of them?** It is answered by machine figures, per session and
per host:

| Figure | Source today | What it shows |
|---|---|---|
| OCR time per crop, p50 and p95 | Run file, `run_timings` | Perception latency |
| Missile warning to flares | Run file, `reaction` | The reaction the operator sees |
| Tick period p95 and overruns | Run file, new in Phase 1a | Whether the loop keeps its 1.5 s |
| Pursuit scans per second | `PURSUIT SUMMARY` (`scans`, `dur`) | The steering rate in a chase |
| Path view cost and repeated pictures | `PATHVIEW SUMMARY` (`cost_median`, `repeats`) | The picture rate on the nested display |
| Terrain service time | `TERRAIN: … ms=` | Only where the service runs |
| Memory, threads, load and swap | `RESOURCE`, `resource_samples` | Headroom |
| CPU temperature and frequency | `RESOURCE`, new in Phase 1a | Throttling |

- The spread of a figure between sessions on one host should be small beside the difference between
  two machines of different classes (assumed). Phase 2 measures that spread first, then
  compares. The starting target is 20 sessions a host.
- Load from outside wingman moves these figures.
  - VEDA's run file already records its host mode (`rd_mode`,
    [ADR 095](../adr/095-host-contention-in-the-session-record.md)). The mode changes VEDA's load, so
    VEDA's sessions are split by it.
  - A full `make test` on VEDA lifted the `TERRAIN ms=` p90 from about 25 ms to 80 to 160 ms
    (measured 2026-12-09). Sessions are compared with their load recorded: `load_start`,
    `load_end`, and `load1` in every sample.

**2. Does wingman fly better on one of them?** It is answered by outcome figures, per round: score,
K/D/A, deaths without a kill card (`no_card_deaths`), re-arms and survival. What is known about
their noise:

- Score per round spreads by about 200 (Design 018).
- The lobby jet moves the mean score about twofold: about 640 for the F-14 against 355 for the J-20,
  over 873 rounds (2026-11-02). The accounts differ only by their jets.
- Blocks of rounds move together. On unchanged code, account 3 averaged 490 a round for three hours
  and then 291 for the next three (Design 018).
- A real 10% difference needs about 400 rounds a host before it shows (Design 018).

So the outcome comparison:

1. **Flies in the same hours.** Both hosts fly at once, so they share the time of day and the
   opponents in the queue. Only rounds from windows when both hosts flew enter the comparison.
2. **Compares within jet.** Each jet is compared across the two hosts, and the result is a mean over
   the jets flown on both, each weighted by its rounds.
3. **Swaps the accounts.** Accounts are pinned to jets, and both hosts fly the same accounts.
   - Each account flies on VEDA one day and on Impulse the next (a crossover), so neither host keeps
     the strong jets.
   - An account is logged in on one device at a time (see "The same accounts" above), so the hosts
     fly different accounts at any moment. A schedule says which account each host flies on which
     day.
   - Impulse already has prefixes for the accounts it has flown. An account it lacks needs a fresh
     prefix there, logged in once.
4. **Resamples whole sessions** for the interval, as
   [ADR 216](../adr/216-the-start-climb-trial-compares-its-arms-within-each-session.md) does for trials.
5. **Leaves out mismatched pairs:** sessions whose machine cards differ in tree, config hash or
   data.

At about 8.5 rounds an hour (`session_cycle`: 30 rounds is about 3.5 h), 400 rounds a host is about
47 hours of flying each. That is two to three weeks of overnight sessions (inferred). The result goes
in a `docs/performance/` document. It gives the verdict and the machine figures that explain it: a
slower reaction, for example, should show as fewer missiles survived.

**Fleet panels on the dashboard** (Phase 1a, from a `session_cards` table that holds each run
file's card and tick summary).
- **How each system performs** (operator, 2026-12-26): a table with a row per machine over the time
  range, from its first session on: rounds, jet-adjusted score, tick p95 and late ticks, OCR read
  time, missile warning to flares, CPU temperature, load, peak memory, power profile and CPU. A
  figure a machine has not recorded yet is blank.
- Machine figures by host: the tick's p95, the CPU temperature at session end, the OCR read time and
  the missile warning to flares, one point per session.
- The tick, in the table and the chart, counts only sessions in which wingman flew a round. Lobby
  ticks are quick on any machine: on 2026-12-26 the third machine had only sat in the lobby, and its
  p95 of 0.13 s would have ranked it ahead of VEDA's 1.5 s.
- One colour per host on every chart by host: VEDA yellow, Impulse green, any other machine purple.
  The rule matches "any other", so the third machine's name stays out of the dashboard file. A
  fourth machine needs a colour rule of its own.
- Outcome by host and jet, from the hours in which two or more hosts flew: rounds, mean score with
  its interval, kills and deaths.
- Parity: each host's latest tree, config hash and trial shares against VEDA's, then its terrain
  maps, power and OS. A mismatch shows red. The last pull is in `make fleet-status`; the last
  heartbeat joins in Phase 3.

### Channel 2: the live link (Phase 3)

Each instance sends a heartbeat every 2 s, as one UDP datagram, to VEDA's listener and to each peer.
The message is JSON, under 1,200 bytes so that it fits in one packet:

```json
{"v": 1, "host": "impulse", "boot": "<random>", "seq": 18233, "sent_at": 1798000000.123,
 "tree": "<hash>", "state": "GAME_BATTLE", "round": 12,
 "map": "COLOSSUS", "jet": "SU-22 FITTER", "health": 74,
 "tick_p95": 1.62, "ocr_p95": 0.48, "load1": 6.2, "cpu_temp": 81,
 "echo": {"veda": [18120, 0.051]}, "mac": "…"}
```

- **The echo.** For each peer, `echo` carries the last sequence number heard and how long ago, in
  seconds, it was heard. The peer then computes the round trip without needing the two clocks to
  agree.
- **Integrity.**
  - Each message carries an HMAC-SHA256 made with a shared key in `~/.config/wingman/fleet.key`.
    The file has mode 0600, sits outside the checkout, and is copied to each host by hand, once.
  - A receiver drops and counts any message with a bad MAC, a `sent_at` more than 30 s from its own
    clock, or a sequence number not above the last one from the same `boot`.
  - `boot` is a random value drawn at each start. An instance that restarts, every 30 rounds in the
    ADR 202 loop, is heard at once with its sequence back at 0.
  - The link uses only the standard library: `hmac`, `hashlib`, `socket` and `json`.
- **Signed, not encrypted.** Anyone on the LAN can read a heartbeat.
  - It therefore carries game state and figures only. It never carries a path, an address, an
    account name, a credential or the machine card.
  - Its fields are a fixed list, and a test fails on any other field.
- **Why UDP unicast.**
  - A heartbeat is state, and the next one replaces a lost one. Retransmission would only deliver
    old news late.
  - There is no connection to break when the wifi drops out, and a send never waits.
  - Wifi access points often send multicast at the lowest rate or drop it, and client isolation
    blocks it. Each peer gets its own copy instead, which is cheap with a handful of hosts.
- **Threads.**
  - A sender thread and a receiver thread, both daemons that stop on a `threading.Event` set in
    `cleanup()` (see CLAUDE.md).
  - The main loop hands the sender a snapshot with `put_nowait` on a bounded queue. When the queue
    is full, the snapshot is dropped.
  - The main loop reads peer state through a lock taken with `acquire(timeout=…)`. A timeout reads
    as no peers.
  - The link adds no wait to a tick.
- **On VEDA.**
  - `scripts/fleet-listener.py` runs as a systemd user service and appends each heartbeat to
    `fleet/<host>/heartbeat_<date>.jsonl`.
  - The ingest loads the heartbeats into a `fleet_heartbeats` table, thinned to one row every 10 s.
  - A "Fleet now" panel shows each host's state, round and jet, and the age of its last heartbeat.
  - The listener has its own port, so it does not clash with VEDA's wingman, which receives peers
    on the fleet port from Phase 5.
- **Link quality.**
  - From the echoes, each instance logs once a minute
    `FLEET: peer=<host> rtt_p50=… rtt_p95=… loss=… offset=…`, and the dashboard charts these lines.
  - Phase 3 is done when the figures have been measured over at least 20 hours with both instances
    in battle. Coordination is then designed to the measured numbers, not to wifi in general.
- **Firewall.** If ufw is enabled, it allows the two fleet ports from the LAN subnet only.
- **Clocks.**
  - Both hosts keep systemd-timesyncd on and use the same time zone.
  - The ingest reads log times in the operator's time zone (`TZ` in `scripts/round-scores.py`), with
    no offset. A host set to another zone would shift every one of its rounds.
  - The heartbeat's `offset` figure shows any drift.

### Squadron coordination (Phases 5 to 8)

**One match first.** Coordination means nothing unless the instances fly in the same match, on the
same team. Today each host queues alone.

- **Phase 5 forms a party.**
  - One instance leads, and the others accept its invite (`accept_invite`, `make invite`).
  - Only the leader presses PLAY; a member waits in the lobby.
  - The link carries the lobby state: `ready`, `queued`, `cycle_at_round`.
  - The leader's ADR 202 cycle sets the party's cycle, so a member neither closes its game in
    mid-party nor gets left behind.
- **Confirming the same match.** Both instances report the same map and a battle start within a few
  seconds of each other. If it can be read, each also sees the other's name on the scoreboard.
- **Not yet known:** the party size limit, whether a party always lands on one team, and what a
  member's game does when the leader closes its own. Phase 5 measures these before anything is built
  on them.

**Intent messages.** The heartbeat gains the fields that say what an instance is doing:

- `role`.
- `objective`: base A, B or C, or a resupply ring.
- `target`: the nameplate being pursued, which the pursuit emote already names.
- `racks`: empty, or resupplying.
- `position`, when the terrain service has a fix ([Design 020](020-terrain-service-from-the-maps-own-geometry-hldd.md)).
- `heading`.

These fields are state, repeated in every heartbeat, so a lost packet heals within 2 s.

**Resolution without a leader.**
- Every instance applies the same rule to the same latest messages, so the instances agree without
  exchanging votes.
- Each host has a rank: its place in the sorted list of fleet names, or an order set in config.
  Rank 0 is the lowest.

```mermaid
flowchart TD
    A[Own perception picks an objective] --> B{Peer intent is fresh}
    B -->|no| C[Fly alone as today]
    B -->|yes| D{A peer has the same objective}
    D -->|no| E[Keep the objective]
    D -->|yes| F{Own rank is the lower}
    F -->|yes| E
    F -->|no| G[Take the next objective in the split]
    C --> H[Safety behaviours still preempt]
    E --> H
    G --> H
```

- When two instances pick the same objective, the lower rank keeps it and the higher takes the next
  one in the split. Design 004's Move-to-B rule becomes: rank 0 takes A, and rank 1 takes C.
- When two instances pursue the same target, the lower rank keeps it and the other looks for
  another. Phase 6 measures how often this happens before the rule is flown.
- A peer counts as absent once its last message is 3 heartbeats old (6 s). With no fresh peer, an
  instance flies alone, as it does today.
- The link sets objectives and targets only.
  - Terrain avoidance, the emergency climb and every SAF requirement preempt it, as they preempt
    everything else.
  - A requirement that states this goes into `docs/requirements/001-safety.sdoc` before Phase 7
    flies.

**Designs 004 and 002 on the link.**
- [Design 004](004-strike-package-bravo-hldd.md):
  - The game type, the base ownership and the Captain's emote stay per instance, each read from its
    own screen.
  - The link replaces the assumption that every AI read the same emote and can split by rule alone.
    Each instance now knows where the others are going.
  - Design 004's open question 4, on a shared emote parser, still stands.
- [Design 002](002-alpha-strike-hldd.md):
  - Each host's role becomes config: `fleet.role: overwatch` or `awacs`.
  - The Captain's orders still come by emote, because the Captain is a person in the game.
  - The link lets the wingmen confirm each other's mode and share painted targets.
  - Design 002's statement that instances have no direct communication stops being true once Phase
    6 is live.
- Both designs date from May 2026. They predate ACS ([Design 011](011-acs-mode-hldd.md)), the terrain
  service, and the behaviour tree in its present form. Each needs a revision against today's code
  before its phase is built. This design gives them a transport, not their tactics.

**Shadow, then trial.** This follows the method of
[ADR 073](../adr/073-climb-tactic-shadow-first.md) and
[Design 022](022-reinforcement-learning-over-wingmans-choices-hldd.md).
- Phase 6 logs `COORD:` lines with what each instance would do, and does nothing.
- Phase 7 flies Design 004's split as a per-round trial in `TRIAL_SPECS`
  ([ADR 235](../adr/235-every-per-round-trial-is-one-row-of-a-registry.md)) at share 0.5. It is
  judged on score within sessions (ADR 216), with both instances' rounds counted.
- Phase 8 does the same for Design 002's roles.

### Pooled learning (Phase 4)

Per-round trials ([Design 022](022-reinforcement-learning-over-wingmans-choices-hldd.md)) learn
slowly. Design 022's sample budget puts an arm's first move on its own evidence at 30 to 40 hours of
play. A second instance flying the same trials doubles the rounds an hour.

- `scripts/trial-shares.py` runs on VEDA over every host's stats files, `fleet/*/performance/`
  included. `airspace-build` reads every host's logs, `fleet/*/logs/` included. Deploy then carries
  the share files and the airspace records to the peers.
- Arms are drawn per round within each session, and ADR 216 compares arms within sessions. A host's
  overall level therefore cancels out.
- What does not cancel is an arm that works on one machine and not on the other: a timing-sensitive
  steering law on a slower tick, for example. Before a pooled share is trusted, each host's arm
  effect is checked for the same sign.

### Configuration

```yaml
fleet:
  enabled: false            # on per host, in config.local.yaml only
  name: null                # this host's fleet name; null means the hostname
  outbox: ~/.local/share/wingman/outbox
  outbox_days: 14
  pull:                     # VEDA only
    hosts: []               # e.g. [{name: <peer>, address: <ssh destination>, checkout: <path>}]
    key: ~/.ssh/wingman_fleet
    bwlimit_kbps: 2000
    interval_min: 15
  # From Phase 3, declared with it:
  rank: null                # coordination order; null means its place among the sorted names
  role: null                # Phase 7 and 8: overwatch, awacs
  peers: []                 # e.g. [{name: <peer>, address: <peer address>}]
  collector: null           # VEDA's address, for heartbeats
  port: 47800               # peer to peer
  collector_port: 47801     # VEDA's listener
  heartbeat_s: 2.0
  stale_after: 3            # heartbeats
  key_file: ~/.config/wingman/fleet.key
```

- `address` is an ssh destination: `[user@]host`, or a `Host` alias in `~/.ssh/config`. It goes to
  ssh and rsync as an argument, so one that starts with `-` or holds a space or a colon is refused.
- `checkout` is the peer's checkout relative to its login's home. Without it, the peer's checkout
  is taken to be at this one's path under the home folder.
- A host's name becomes its folder under `fleet/` and its `host` in Postgres: lower-case letters,
  digits and hyphens. `incoming` is reserved.

Each key declares its default once, in `wingman/config_schema.py` (CR-018-16). The shipped
`config.yaml` leaves the fleet off, and each host turns it on in its untracked `config.local.yaml`.
Tests, replays and clones therefore run none of it. Real host names and addresses go only in
`config.local.yaml`, never in `config.yaml`, a test or a document.

### Make targets

| Target | Host | What it does |
|---|---|---|
| `make fleet-check` | Any | For each peer: the name resolves, SSH answers, the pull key reads only the outbox, the clocks agree within 100 ms, the Ubuntu release matches, and the tree hashes match. It prints pass or fail per check, not the values |
| `make fleet-pull` | VEDA | Pulls each peer's finished files, then runs the ingest when the stack is up |
| `make fleet-deploy [HOST=<peer>]` | VEDA | Pushes the working tree and the data in `DEPLOY_DATA` (terrain, trial shares, pictures) to the peer, or to every peer, now instead of at VEDA's next session start |
| `make fleet-backfill` | Peer | Once: copies the peer's existing run files, stats files and rotated logs into its outbox |
| `make fleet-status` | VEDA | Shows each peer's last pull, last heartbeat, state, parity, and the account prefix of its latest session |
| `make install-fleet-timer` | VEDA | Installs the systemd user timer that runs `fleet-pull` every 15 minutes, and from Phase 3 the listener service |

`fleet-pull`, `fleet-deploy` and `install-fleet-timer` carry `require-veda`. `make r` runs the rest:

- On VEDA: the snapshot and push at each session start, and the pull before the after-session
  ingest.
- On a peer: the apply at each session start, before the game opens, and the outbox steps.

### Files

| File | Phase | Change |
|---|---|---|
| `wingman/fleet.py` | 1a, 1b | New: the fleet config, the outbox and its ledger, the pull and push commands, snapshot and apply. Standard library only |
| `scripts/fleet.py` | 1a, 1b | New: the command line for check, pull, status, backfill, deploy, apply, the `make r` steps and the timer. Standard library and PyYAML |
| `wingman/machine_card.py` | 1a | New: the machine card, its hash and the log line. Standard library only |
| `Makefile` | 1a, 1b | The fleet steps in `make r` and the fleet targets. `trial-shares` and `airspace-build` skip on a peer (1b) |
| `scripts/round-scores.py` | 1a | Sources per host, `host` in every key and in `tags.host`, log matching per host, the cross-check of a run file's host, and the machine cards |
| `grafana/schema.sql` | 1a, 3 | `host` on every table and in every key; `session_cards`; `cpu_temp_c` and `cpu_mhz` on the samples; `fleet_heartbeats` in Phase 3 |
| `grafana/dashboards/score-per-round.json` | 1a | The `host` variable, defaulting to `veda`; change markers for `veda` only; the Fleet panels |
| `wingman/performance.py`, `wingman/main.py` | 1a, 1b | The machine card and the tick summary in the run file, and the `FLEET:` log line (1a); the terrain gate on data (1b, [ADR 249](../adr/249-the-terrain-service-runs-wherever-its-map-data-is.md)) |
| `wingman/resource_monitor.py` | 1a | CPU temperature and frequency |
| `wingman/config_schema.py`, `wingman/config.yaml` | 1a | The `fleet:` keys, off |
| `.gitignore` | 1a | `fleet/` |
| `wingman/fleet_link.py` | 3 | New: heartbeat sender and receiver, HMAC, link quality |
| `scripts/fleet-listener.py` | 3 | New: VEDA's heartbeat listener |
| `tests/test_fleet.py`, `tests/test_fleet_ingest.py`, `tests/test_fleet_wiring.py` | 1a, 1b | See Validation |
| `tests/test_fleet_link.py` | 3 | See Validation |

## Phases

```mermaid
flowchart TD
    P0[Phase 0 prerequisites] --> P1A[Phase 1a data link and dashboard]
    P1A --> P1B[Phase 1b code and data parity]
    P1B --> P2[Phase 2 VEDA and Impulse compared]
    P1A --> P3[Phase 3 live heartbeat in shadow]
    P2 --> P4[Phase 4 pooled learning]
    P3 --> P5[Phase 5 one party in one match]
    P5 --> P6[Phase 6 coordination in shadow]
    P6 --> P7[Phase 7 Design 004 base split flown]
    P6 --> P8[Phase 8 Design 002 roles flown]
    P3 --> P9[Phase 9 a third instance]
```

| Phase | What | Needs | Done when |
|---|---|---|---|
| 0 | Prerequisites. Impulse runs VEDA's LTS release and is reachable by name on the LAN. The operator's SSH login from VEDA reaches the login that runs wingman there, and that login's authorized keys hold the pull key, restricted to the outbox. Impulse keeps timesyncd on, uses VEDA's time zone, and does not suspend during a session. `make test` passes there, and one session flies end to end ([Job Aid 010](../job-aids/010-run-metalstorm-on-linux.md)) | None | `make fleet-check` passes from VEDA |
| 1a | Data link, with no change to how either host flies. The outbox steps and `fleet-backfill`, `fleet-pull` and its timer, `host` in every key, the machine card, the tick summary, and the dashboard's `host` variable and Fleet row | 0 | Impulse's backfilled history and each new session show on VEDA's dashboard, tagged `impulse`, within 15 minutes of a stats file. VEDA's row counts, and its panels at `host = veda`, are unchanged |
| 1b | Code and data parity. Snapshot, push and apply; learned data on the collector only; the terrain gate on data, with its own ADR, because it changes how Impulse flies | 1a | Both hosts' cards show the same tree within one Impulse session of each VEDA start, and Impulse's sessions log `TERRAIN:` lines |
| 2 | VEDA and Impulse compared, as in "Comparing VEDA and Impulse" | 1b | Machine figures from 20 or more sessions a host, and outcome figures from 400 or more rounds a host flown in the same hours. The verdict is written up in a `docs/performance/` document |
| 3 | Live heartbeat, in shadow. The listener and the "Fleet now" panel | 1a | Round trip, loss and clock offset measured over 20 or more hours with both in battle. Tick p95 shows no difference between sessions with the link on and off |
| 4 | Pooled learning: trial shares and airspace records from every host | 1b. Phase 2 shows both fly the same code | Trial shares are computed from both hosts' rounds, and each host's arm effect has the same sign |
| 5 | One party in one match. Leader and member, lobby state on the link, aligned cycles | 3 | Party rounds land in the same match in 90% or more of rounds, with no lobby stall from party mechanics |
| 6 | Coordination in shadow. Intent messages and `COORD:` lines | 5 | The rate of conflicts (two instances on one base or one target) is measured |
| 7 | Design 004's base split, flown as a per-round trial | 6, the SAF requirement, and Design 004 revised | Its trial verdict, on score within sessions |
| 8 | Design 002's roles, flown as a per-round trial | 6, and Design 002 revised against ACS | Its trial verdict |
| 9 | A third instance | 3 for the live link. The data link needs 1b only: every peer in `fleet.pull.hosts` is pulled from, pushed to and checked alike, so a third machine joins it by [Job Aid 015](../job-aids/015-provision-a-wingman-machine.md) | Joining takes config and a key only. The transport is re-assessed for N hosts |

### Operator setup (Phases 0 and 1)

Nothing switches the fleet on by itself. These steps are the operator's, in order. They are how Impulse
joined. For another machine follow [Job Aid 015](../job-aids/015-provision-a-wingman-machine.md), which
starts from a fresh install, checks each step, and has the ssh host key and the team's seats as well.

The order matters because the peer starts on code that predates the fleet. Its `Makefile` has no
fleet steps and no `fleet-backfill`, and its schema refuses a `fleet:` key: wingman stops at startup
on a config its schema refuses. So the code reaches the peer first, by hand, and the peer's config
gains `fleet:` after it.

1. On VEDA: `ssh-keygen -t ed25519 -N '' -C wingman-fleet-pull -f ~/.ssh/wingman_fleet`.
2. On VEDA, in `wingman/config.local.yaml`: `fleet: {enabled: true, pull: {hosts: [{name: impulse,
   address: <ssh destination>, checkout: <path>}]}}`, with `checkout` the path of the checkout the
   peer's sessions run from (open question 8). From here on, each VEDA session start also pushes
   to the peer, and an unreachable peer is skipped.
3. On VEDA: `scripts/fleet.py authorized-key` prints the pull key's line. On the peer, as the
   login that runs wingman, add it to `~/.ssh/authorized_keys`, and check that `rrsync` is on the
   `PATH` (`command -v rrsync`): the line runs it.
4. On VEDA: `make fleet-deploy HOST=impulse`. The first one carries the terrain data, about
   757 MB, into the peer's `fleet/incoming/`.
5. On the peer, once, in its checkout, with no session running, in a login shell (over ssh, a
   command without one may not find `uv`):
   - `git status`, and keep any local work: the next step overwrites it. `?? fleet/` is expected:
     step 4's data, which the peer's old `.gitignore` does not yet ignore.
   - `git update-ref refs/fleet/previous HEAD`, then `git checkout --detach -f refs/fleet/deploy`.
     Run `uv sync --all-groups` only if `uv.lock` changed (`make upgrade-linux` if the build needs
     system headers).
   - Only now set `fleet: {enabled: true, name: <peer>}` in its `wingman/config.local.yaml`.
     Then `scripts/fleet.py apply`, which copies the pushed data into place, and
     `make fleet-backfill`.
   - From its next `make r` on, the peer copies the pushed data into place and applies each push at
     its own session start.
6. On VEDA: `make fleet-check`, `make fleet-pull`, then `make install-fleet-timer`.
   - "Same tree" fails whenever VEDA's tree has changed since the last push, until the next push.
   - The clock check fails beyond 100 ms. It matters for Phase 3's live link, not for the
     dashboard.
7. Hosts fly at once only on different accounts: the game signs an account out of one
   device when another signs in. Until Phase 2's account schedule, the operator picks them.

## Validation

Phase 1a, as unit tests with no network and no Docker:

- A file under `fleet/impulse/` is tagged `impulse`. A file whose run file names another host is
  skipped and reported.
- Two hosts whose sessions share a `run_id`, or start in the same second, load as two sessions, each
  with its own rounds, timings, rankings and samples.
- `schema.sql`, applied twice over an existing Design 018 database, changes nothing the second time.
  VEDA's row counts are the same before and after.
- The panels at `host = veda` return the same rows before and after an Impulse backfill.
- The pull command uses the fleet key, `BatchMode`, a connect timeout and a bandwidth limit, and
  never `--delete`.
- The outbox step copies only these: the session's run and stats files and its log, under the name
  its rotation will give it, after wingman exits; and any rotated log not copied before.
- A backfilled file stays in the outbox for 14 days after it entered, whatever its age.
- The authorized-keys line that `fleet-check` expects roots `rrsync -ro` at the outbox.
- The startup log line carries the host name and the card's hash only. The full card appears in the
  run file and nowhere else.
- No test fixture, shipped config or document holds a real host address or a home path.
- With `fleet.enabled` off, wingman opens no UDP socket and starts no ssh, rsync or git push.

Phase 1b, as unit tests over throwaway git repositories:

- The snapshot's tree holds every tracked file as it is on disk and every untracked file not
  ignored. It holds no ignored file: no `.venv`, `config.local.yaml` or `test_screenshots/`.
- The same working tree gives the same tree hash. VEDA's index and branch are unchanged after a
  snapshot.
- Applying a pushed tree removes a file the tree no longer has, and adds a file that was not yet
  added on VEDA.
- The apply step changes the checkout only at session start, and only when the tree differs. A tree
  whose `wingman.main` fails to import, or whose config fails to load with the peer's overlay, is
  rolled back.
- Pushed data reaches the same path on the peer as on VEDA, through the push and the apply with the
  real rsync.
- `trial-shares` and `airspace-build` do nothing on a peer.

Phase 3, as unit tests:

- `put_nowait` never blocks, and a full queue drops the snapshot.
- The sender and receiver stop within 1 s of `cleanup()`.
- A message with a bad MAC, a replayed sequence number or a stale `sent_at` is dropped and counted.
- A restarted instance, with a new `boot` and its sequence back at 0, is accepted at once.
- A heartbeat with a field outside the fixed list fails the test. No field holds a path, an address,
  an account name or any part of the machine card.

The live checks are the "Done when" column of each phase.

## Risks

| Risk | Mitigation |
|---|---|
| A pull slows a game on the shared wifi | Finished files only, a bandwidth limit, and from Phase 3 no pull while the peer is in battle |
| A peer suspends, throttles or runs on battery | Phase 0 turns suspend off during sessions. The machine card records power and temperature, and the comparison splits by them |
| A push lands while a peer's session is running | The push only updates `refs/fleet/deploy`. The peer applies it at its own next session start |
| A pushed tree does not start | The apply step imports `wingman.main` and loads the config with the peer's overlay after the checkout, and goes back to the previous tree if either fails |
| Both hosts log in the same account at once | The game signs the earlier session out ("Connected on a different device"), and wingman, with no crop for that screen, waits in `GAME_UNKNOWN`. A schedule gives each host its own accounts. `fleet-status` shows the account prefix of each host's latest session |
| A peer drops off the LAN mid-day (Impulse did, 2026-12-22, and also boots into Windows) | Every step treats an unreachable peer as normal: the pull and the push skip it, and the outbox keeps 14 days. Sessions flown under Windows never reach the outbox |
| The peer's `.local` name stops resolving for 10 to 20 seconds at a time (Impulse, 2026-12-23) | A pull or push that starts then fails and says so, naming ssh's own error. The timer pulls again 15 minutes later, and VEDA pushes again at its next session start. A fixed address for the peer in `~/.ssh/config` avoids it |
| Jet, account, time of day, version or VEDA's host mode confounds the comparison | The method in "Comparing VEDA and Impulse": same hours, within jet, a crossover, and matched cards |
| A device on the wifi forges or replays messages | HMAC with sequence and time checks. A pull key that reads only the outbox. Nothing steers on the link before Phase 7, and nothing on the link outranks safety |
| A device on the wifi reads the heartbeats | They are signed, not encrypted, so they carry game state only, on a fixed field list |
| Machine details or secrets reach the public repository | The card stays in untracked files and on the 127.0.0.1 dashboard, and the log carries only its hash. Addresses live in `config.local.yaml`. Keys live outside the checkout. Documents cite hosts by name and figures only |
| The clocks drift or the time zones differ | timesyncd and one zone, checked by `fleet-check`. The heartbeat's offset is charted |
| Peer files fill VEDA's disk | The fleet folders sit under the capture budget. A peer's 30-round session is about 43 MB of log |
| Party mechanics stall a lobby | Phase 5 measures them on their own before coordination depends on them |

## Alternatives considered

- **Impulse pushes to VEDA.** Rejected for Phase 1a. Pushing needs credentials on Impulse that can
  write to VEDA. A pull keeps the collector in control and the peer credential-free. Reconsider if
  the pull's delay starts to matter.
- **Impulse writes rows into VEDA's Postgres over the LAN.** Rejected. It opens a database port on the
  wifi and makes the dashboard's store part of flight. It also loses the ingest's stateless re-read,
  which repairs any missed load.
- **Syncthing or an NFS share of the performance folders.** Workable, with no code. But two-way sync
  can carry a mistake back to the peer, and the provenance would depend on folder discipline rather
  than on who pulled. rsync pull is simpler to reason about.
- **Prometheus node exporter on each host.** Gives OS figures (CPU, temperature, memory) for free,
  but none of wingman's own figures, and adds a service on every host. It can be added later for host
  health alone.
- **An MQTT broker (mosquitto) on VEDA for the live channel.** Its retained "latest state" topics fit
  heartbeats well. But every instance would depend on a broker process and a new Python dependency.
  Reconsider at four or more instances, or when a message must be acknowledged.
- **Emotes only, Design 002's medium.** Needs no new transport. But it carries a few words, slowly,
  in view of the opponents, and cannot carry targets or positions.

## Open questions

| # | Question | Why it matters |
|---|---|---|
| 1 | Does Impulse run the same Ubuntu LTS release as VEDA? | Answered 2026-12-22: yes, checked over SSH from VEDA |
| 2 | Deploy VEDA's working tree, or commit and pull on the peer? | Answered 2026-12-22: VEDA pushes its working tree, automatically |
| 3 | Are Impulse's account prefixes the same game accounts as VEDA's? | Answered 2026-12-22: yes, the same accounts |
| 4 | Does VEDA's game share the wifi's airtime with the pulls and the peer's game? | How much the bandwidth limit matters |
| 5 | Which power profile does each host fly on? | Whether the comparison measures each machine at its best or as it is used |
| 6 | What is the game's party size, does a party always share a team, and what happens to a member when the leader closes the game? | Phase 5 |
| 7 | Can an instance read a fleet peer's name on the scoreboard or a nameplate? | Confirming the same match in Phase 5 |
| 8 | Which login on Impulse runs wingman? VEDA's SSH key reaches one login today | Phase 0. The outbox, the pull key and the push all belong to the login that runs wingman |

## Relationship to other documents

- [Action Item 007](../action-item/007-build-link-to-impulse.md): the request.
- [Design 018](018-score-per-round-in-grafana-hldd.md): the dashboard this extends. This design lifts
  its "Other hosts" non-goal and adds `host` to its tables.
- [Design 002](002-alpha-strike-hldd.md) and [Design 004](004-strike-package-bravo-hldd.md): the
  squadron designs this serves (Phases 7 and 8). This design replaces Design 002's statement that
  instances have no direct communication, from Phase 6.
- [Design 022](022-reinforcement-learning-over-wingmans-choices-hldd.md): pooled trial learning
  (Phase 4).
- [Design 020](020-terrain-service-from-the-maps-own-geometry-hldd.md): the terrain data that deploy
  copies, and the position fix that intent messages carry.
- [Design 009](009-nested-display-isolation-hldd.md): the nested display that both hosts fly on.
- [ADR 095](../adr/095-host-contention-in-the-session-record.md): the run file's `host` block, which
  the machine card extends.
- [ADR 100](../adr/100-repository-growth-and-generated-artifacts.md) D8: VEDA as the only report host.
- [ADR 202](../adr/202-restart-the-game-every-30-rounds.md): the session cycle that picks up deployed
  code and that Phase 5 aligns.
- [ADR 216](../adr/216-the-start-climb-trial-compares-its-arms-within-each-session.md) and
  [ADR 235](../adr/235-every-per-round-trial-is-one-row-of-a-registry.md): within-session comparison
  and the trial registry.
- [Job Aid 010](../job-aids/010-run-metalstorm-on-linux.md): setting up a second Linux host.
