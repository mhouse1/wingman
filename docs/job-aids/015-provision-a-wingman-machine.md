# Job Aid 015 — Provision a Wingman Machine

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-26 | 1.10.0          |

Take a machine from a fresh Ubuntu install to a seat in a team. Each part stands on its own: stop
after Part A for a machine that flies alone, after Part B for one whose rounds reach the dashboard.

| Part | What you get | Done when |
|---|---|---|
| [A](#part-a--a-machine-that-flies) | The machine flies | A round flown with `make rN` ends in a stats file |
| [B](#part-b--join-the-fleet) | Its rounds are on VEDA's dashboard, and it flies VEDA's code | `make fleet-check` on VEDA passes for it |
| [C](#part-c--take-a-seat-in-a-team) | It flies in a party with the other machines | `make alpha` to `make foxtrot` starts it |
| [D](#part-d--fly-with-nobody-logged-in) | It flies with nobody logged in, after a restart too | A start from VEDA flies while the machine shows its login screen |

**To type no game login on the new machine,** do A1 and A2, then B1 and B3, and come back to A3. The
collector can then hand over its settings and its logins.

**Collector** below means VEDA, which keeps the dashboard and pushes the code. **Peer** means every
other machine, the new one included.

## What never goes in a tracked file

The repository is public. These steps use placeholders in angle brackets. Put the real values only
where this table says.

| Value | Placeholder | Where it goes |
|---|---|---|
| A machine's address, and the login that runs wingman on it | `<address>`, `<login>` | `~/.ssh/config` on the collector |
| The ssh alias you give it there | `<alias>` | `~/.ssh/config`, and `fleet.pull.hosts` in the collector's `wingman/config.local.yaml` |
| Its fleet name: lower-case letters, digits and hyphens | `<name>` | `wingman/config.local.yaml` on both machines |
| Its checkout, relative to its home folder | `<checkout>` | The collector's `wingman/config.local.yaml` |
| The roster and the accounts' in-game names | `teams:` | `wingman/config.local.yaml` on every machine |
| ssh private keys | none | `~/.ssh`, on the machine that made them. Never copied |
| Game and Epic logins | none | Typed into the game or the browser, or sent by `make share-login` (A4). The Wine prefix keeps them |

- `wingman/config.local.yaml` is git-ignored. `git check-ignore wingman/config.local.yaml` prints its
  name when that holds.
- A Wine prefix's `user.reg` holds the account's login token. Do not paste from that file or copy a prefix
  by hand. `make share-login` moves a login from one of your machines to another over ssh, and prints none
  of it.
- Hardware, OS release, network addresses and home paths stay out of documents, commit messages and
  screenshots too ([Design 023](../hldd/023-fleet-link-veda-and-impulse-hldd.md)).
- Before a commit that touches setup, look for what slipped in. Stage it, then read every line this
  prints:

  ```bash
  git diff --cached | grep -E '^\+.*(([0-9]{1,3}\.){3}[0-9]{1,3}|/home/|PRIVATE KEY|ssh-(rsa|ed25519) AAAA)'
  ```

## Part A — A machine that flies

Everything here is done on the new machine.

### A1. Prepare Ubuntu

Install the Ubuntu release the collector runs, 24.04 or later, with all updates. Then:

```bash
sudo apt update && sudo apt install git make curl rsync openssh-server
gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type nothing
timedatectl
```

- `timedatectl` must say `System clock synchronized: yes` and show the collector's time zone. Rounds are
  paired by their start time. `sudo timedatectl set-timezone <zone>` sets the zone.
- Keep the machine on mains power. Leave a laptop's lid open, because closing it suspends the machine.
- Stay logged in to its GNOME desktop, at the machine itself: the game's display is a window of that session.
  A Remote Login session does not do, because it has no monitor once its client goes, and the game then runs
  at one frame a second. A machine that nobody will log in to needs [Part D](#part-d--fly-with-nobody-logged-in).
- To work on it from another machine, turn on Desktop Sharing in **Settings > System > Remote Desktop**, and
  connect with an RDP client such as Remmina. It starts when you log in to the desktop. After every restart,
  log in at the machine first.

**Check:** `gsettings get org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type` prints
`'nothing'`, and `command -v rrsync` prints a path.

### A2. Get the code and run the setup script

In GNOME Terminal, not in VS Code's terminal ([Job Aid 010](010-run-metalstorm-on-linux.md) says why):

```bash
git clone https://github.com/mhouse1/wingman.git ~/<checkout>
cd ~/<checkout>
bash scripts/setup-linux.sh
```

The script installs Heroic, the 32-bit graphics libraries, `uv` and the Python environment. It stops
twice for you: to log in to Epic, and to install MetalStorm and start it once. Then log out and in again
so that GNOME loads the window extension.

If the game does not start from Heroic, carry on: the launch below does not use Heroic. Heroic can pick a
Proton build for ARM, whose name ends in `aarch64`, and nothing starts with it on an x86_64 machine. The
script also downloads the x86_64 build, under a name `make` does not look for. When preflight warns about
`proton`, link it:

```bash
cd ~/.var/app/com.heroicgameslauncher.hgl/config/heroic/tools/proton
ls                                                  # find the GE-Proton build that ends in x86_64
ln -s <GE-Proton build>-x86_64 GE-Proton-latest
```

**Check:** back in the checkout, `make preflight` ends with `0 failed` and has no `[WARN]` line. A `[WARN]`
names what the game launch still lacks, and Job Aid 010 has the fix.

### A3. Give the main prefix its settings and key bindings

Every account's settings are copied from the main prefix at launch
([Job Aid 014](014-add-an-account-and-keep-bindings-in-sync.md)), so it is needed even on a machine that
will only fly another account. It needs no login unless the machine flies `make r1`.

1. On the new machine, build it. The first launch also downloads the Steam runtime, so it may wait longer:

   ```bash
   make g WINE_PREFIX=$HOME/Games/Heroic/Prefixes/Metalstorm UMU_RUNTIME_UPDATE=1 GAME_WAIT_TIMEOUT_S=900
   ```

   Quit when the game is up, without logging in. If a failed start from Heroic left a `Metalstorm` folder
   with no `user.reg`, move that folder aside first.
2. On the collector, once B1 and B3 are done, send its settings. They carry no login:

   ```bash
   make share-settings HOST=<name>
   ```

   A machine that stays out of the fleet gets the key bindings alone: `make deploy-keybindings`, on that
   machine.

**Check:** `make share-settings HOST=<name> DRY=--dry-run` says `0 of them new`. After
`make deploy-keybindings`, a run with `DRY=--dry-run` lists nothing to change.

### A4. Add each account this machine will fly

For each one, build its prefix ([Job Aid 014](014-add-an-account-and-keep-bindings-in-sync.md), Step 1), and
quit without logging in. Then give it its login, in one of two ways:

| The account | Do this |
|---|---|
| Already flies on the collector | Copy its login from there: [Job Aid 016](016-copy-an-accounts-login-to-another-machine.md) |
| Is new, or should have a login of its own here | Job Aid 014, Step 2: log in by hand |

An account can be signed in on one device at a time. Starting it here ends the session of a machine that is
flying it.

**Check:** `make g2` (or the account's own target) shows that account's pilot in the lobby.

### A5. Fly one round, at the machine

```bash
make r2        # the target of an account from A4
```

GNOME may ask for a permission the first time, and nobody can answer it later from another machine.

**Check:** after the round and `z`, `ls docs/performance/current/` shows a new `run_*_stats.json`.

## Part B — Join the fleet

The new machine's code comes first and its `fleet:` setting second. A clone from GitHub can be older than
the tree the collector flies, and wingman stops at startup on a config key its code does not know.

### B1. Let the collector log in

On the **new machine**, print its host keys' fingerprints:

```bash
for f in /etc/ssh/ssh_host_*_key.pub; do ssh-keygen -lf "$f"; done
```

On the **collector**, add an alias to `~/.ssh/config`. Give the machine a fixed address in the router
first: a `.local` name drops out for seconds at a time.

```text
Host <alias>
    HostName <address>
    User <login>
```

Then:

```bash
ssh <alias>          # compare the fingerprint it shows with the list above before you type yes
ssh-copy-id <alias>
```

If the fingerprints differ, answer no: the address belongs to another machine.

**Check:** `ssh -o BatchMode=yes <alias> 'bash -lc "command -v uv git make rrsync"'` prints four paths and
asks nothing.

### B2. Let the collector read its finished sessions, and nothing else

1. On the collector, print the line for the pull key:

   ```bash
   uv run --active python scripts/fleet.py authorized-key
   ```

   It says how to make the key when there is none yet. The line holds the public key only.
2. On the new machine, as `<login>`, add that line to `~/.ssh/authorized_keys`, and run
   `chmod 600 ~/.ssh/authorized_keys`.

### B3. Name it on the collector and push the code

1. In the collector's `wingman/config.local.yaml`, add it to the list:

   ```yaml
   fleet:
     enabled: true
     pull:
       hosts:
         - {name: <peer already there>, address: <its alias>, checkout: <its checkout>}
         - {name: <name>, address: <alias>, checkout: <checkout>}
   ```

   From here on, each session start on the collector pushes to the new machine too, and skips it when it
   does not answer.
2. `make fleet-deploy HOST=<name>`. The first push carries the terrain data, about 760 MB,
   and the few pictures a session matches the screen against.

### B4. Switch the new machine to that code, then turn its fleet setting on

On the new machine, in its checkout, with no session running:

```bash
git status                                         # keep any work of your own: the next lines drop it
git update-ref refs/fleet/previous HEAD
git checkout --detach -f refs/fleet/deploy
uv sync --all-groups
```

Only now create or edit its `wingman/config.local.yaml`:

```yaml
fleet:
  enabled: true
  name: <name>        # exactly as in the collector's list
```

Set `name` even when it looks like the machine's own hostname. VEDA leaves out a session whose run file
names another host than the folder it was pulled into.

```bash
uv run --active python scripts/fleet.py apply      # puts the terrain data and pictures in place
make fleet-backfill                                # once: its past sessions go to the outbox
```

After this the machine updates itself: each `make rN` first switches to the collector's last push.

### B5. Check it from the collector

```bash
make fleet-check
make fleet-pull
make install-fleet-timer      # once for the whole fleet
```

**Check:** every `fleet-check` line for `<name>` says `pass`, and the dashboard's **Host** box lists it.
`same tree` fails after an edit on the collector until the next push.

## Part C — Take a seat in a team

### C1. Choose the seats

- The leader flies on the machine where you type `make <team>`. Each member flies on a peer of its own: a
  machine flies one seat.
- Each account must be logged in on the machine that flies it (A4), and flying nowhere else.
- The leader finds its members on the game's INVITE PLAYERS page. Open it once by hand and check that
  every member's account is listed.

### C2. Put the same roster on every machine

In every machine's `wingman/config.local.yaml`, the collector's last:

```yaml
teams:
  enabled: true
  names:                       # spelled as the game spells them, boxed letters and all
    acct1: <in-game name>
    acct2: <in-game name>
    acct3: <in-game name>
  roster:
    delta: {leader: acct1, members: {acct2: <peer>, acct3: <other peer>}}
    epsilon: {leader: main, members: {acct4: <peer>, acct3: <other peer>}}
    foxtrot: {leader: acct1, members: {acct4: <peer>, acct2: <other peer>}}
```

- `members` gives each member's account and the fleet name of the machine it flies on
  ([ADR 267](../adr/267-a-team-may-have-more-than-one-member-and-no-seat-readies-until-the-party-is-full.md)).
  A team of two may keep `member: acct3` while the collector has a single peer.
- With more than one peer in `fleet.pull.hosts`, a team of two needs `members` as well, or `HOST=<name>`
  on the command line.
- **`members` needs the code that knows it.** A peer already in the fleet must have taken the
  collector's last push before its roster says `members`: either it has started a session since, or you
  ran `uv run --active python scripts/fleet.py apply` there with no session running.

### C3. Start the team

On the collector:

```bash
make delta
```

It checks every machine before it starts anything, and says which one refuses and why: a session running
there, a roster that differs, no Proton build, or no game folder for its account. It cannot tell whether the
account is logged in: A4's check does that. Then it pushes the code, starts each member on its peer, and
flies the leader here. Expect, in the leader's log:

- `TEAM DELTA: a team of 3 — READY is held until the PARTY header counts them all`
- `TEAM DELTA: READY held — the party has 2 of 3`, while one member is still on its way
- `TEAM DELTA: joined`

The **Wingman** window starts it too, without a terminal: `make install-launchers` puts its icon on the
desktop, and `make launcher` opens it from here
([ADR 268](../adr/268-one-window-starts-every-team-and-pilot-in-place-of-nine-icons.md)). If the team cannot
start, its row says why.

`z` in a game's window stops that seat. To stop the whole team, press **Finish round** in the Wingman window,
or run `make finish TEAM=delta` here: each seat closes after its round
([ADR 271](../adr/271-the-launcher-finishes-sessions-follows-logs-and-shows-each-setting-as-it-stands.md)).

**Check:** once every seat has ended, `make team-report TEAM=delta` lists the rounds with all the seats
in them.

## Part D — Fly with nobody logged in

For a machine that only takes starts from the collector. Wingman opens the game on a headless desktop of its
own, with a virtual monitor, and starts that desktop when it needs it
([ADR 272](../adr/272-a-machine-with-nobody-logged-in-flies-on-a-headless-desktop.md)). It needs Part B, and
GNOME Shell with the `--headless` and `--virtual-monitor` options, which 50.1 has.

1. On the machine, once, as `<login>`:

   ```bash
   sudo loginctl enable-linger "$USER"      # user services run without a login
   sudo usermod -aG render "$USER"          # the GPU, which a login at the machine gave before
   ```

2. Once it has the collector's present code, add this to its `wingman/config.local.yaml`:

   ```yaml
   nested:
     headless_desktop: true
   ```

3. Restart it, and leave it at its login screen. The group counts only from then on.

The game is not on the machine's screen now. Finish its sessions from the Wingman window or with
`make finish HOST=<name>`.

**Check:** `loginctl show-user "$USER" -p Linger` says `Linger=yes`, and `id "$USER"` lists `render`. Start
its pilot from the Wingman window. After the first round,
`grep "GAME STATS: last match" wingman.log | tail -1` shows an `avg_fps` of 20 or more.

## Take a machine out

1. Remove its entry from `fleet.pull.hosts`, and its seats from every machine's roster.
2. After Part D, run `systemctl --user stop wingman-desktop`, `sudo loginctl disable-linger "$USER"` and
   `sudo gpasswd -d "$USER" render` there.
3. On that machine, delete the `wingman-fleet-pull` line from `~/.ssh/authorized_keys`, and remove
   `fleet:` and `teams:` from its `wingman/config.local.yaml`.
4. Log its accounts out in the game before you give the machine away: each prefix holds a login.

## Troubleshooting

| What you see | Cause | What to do |
|---|---|---|
| `Host key verification failed` | The collector has not accepted this machine's key, or the machine was reinstalled | B1. After a reinstall, `ssh-keygen -R <address>` first, then compare the fingerprints again |
| `fleet-check`: `FAIL  name resolves` | The alias or the address is wrong, or the machine is off | Check `~/.ssh/config`, and give the machine a fixed address |
| `fleet-check`: `FAIL  pull key lists the outbox` | The line is missing from `authorized_keys`, `rrsync` is missing, or no session has filled the outbox yet | B2, then `make fleet-backfill` on the machine |
| Wingman stops at startup: `unknown key` under `fleet` or `teams` | The overlay is ahead of the code | Take the key out, do B4 or `scripts/fleet.py apply`, and put it back |
| The ingest skips the machine's sessions as another host's | `fleet.name` is missing there, or differs from the collector's list | B4 |
| `not started: … does not seat acct3 as team delta's member` | That machine's roster lacks the team | C2 |
| `not started: … other seats than this machine's` | The rosters differ | Make the team's line name the same accounts on every machine |
| `not started: … fleet.pull.hosts lists …: name acct3's in teams.roster` | Two peers, and the roster does not say which one | C2: `members: {acct3: <name>}` |
| `not started: … process …` or `… unit wingman-r3-….service` | A session is running there. It is never stopped for you | Press `z` in that game, then start the team again |
| `not started: … it has no Proton build where make looks` | Heroic has not installed one there, or it has another name | A2: link the x86_64 build |
| `not started: … its Proton build … is for ARM` | `PROTON_ROOT` or the `GE-Proton-latest` link names the `aarch64` download | Point it at an `x86_64` build (A2) |
| `not started: … it has no game folder Metalstorm-acct3 for acct3` | The account has never been set up there | A4 |
| `… its desktop has no monitor, so the game would run at one frame a second` | The desktop is a remote login session with no client connected | [Part D](#part-d--fly-with-nobody-logged-in), or log in at the machine |
| `… nobody is logged in to its desktop, and nested.headless_desktop is off …` | The machine was restarted, or was never set to fly this way | The same |
| `the headless desktop did not answer within 20 s` | GNOME Shell did not start in the unit `wingman-desktop` | `journalctl --user -u wingman-desktop` there. A GPU error means the `render` group is not in force yet: restart the machine |
| The party stays at 2 of 3 | A member's game is not in its lobby, or its account is not on the leader's INVITE PLAYERS page | Look at that machine's log for its `TEAM` lines, and at C1 |
| "Connected on a different device" on a machine | Its account signed in somewhere else | Fly that account on one machine only |

## References

- [Job Aid 010](010-run-metalstorm-on-linux.md): the game on Linux, step by step, with its own
  troubleshooting
- [Job Aid 011](011-wingman-keybindings.md): the key bindings wingman needs
- [Job Aid 014](014-add-an-account-and-keep-bindings-in-sync.md): accounts and their prefixes
- [Design 023](../hldd/023-fleet-link-veda-and-impulse-hldd.md): how the fleet link works
- [ADR 256](../adr/256-each-teams-leader-invites-its-member-from-each-solo-lobby.md) and
  [ADR 267](../adr/267-a-team-may-have-more-than-one-member-and-no-seat-readies-until-the-party-is-full.md):
  how a team forms
