# Job Aid 016 — Copy an Account's Login to Another Machine

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-26 | 1.10.0          |

Fly an account you already have on a second machine, without typing its login there. Do Steps 1 to 4 once
for each account.

- **Source**: the machine where the account is logged in already. It reaches the others over ssh.
- **Target**: the machine that will fly the account as well.

Nothing is installed on the target. It uses the wingman and the game it already has, and gains one folder:
the account's own.

## What is copied

| Copied | Not copied |
|---|---|
| The account's login, five or six values from the game's settings | Key bindings and game settings. The target takes those from its own main folder at every launch |
| The device id that belongs to that login | ssh keys, and Epic or Heroic logins |

Use the command below, never a copy of the folder or of its `user.reg`. The login works only with its device
id, and the game keeps that id in two places. The command moves both, sends them over ssh alone, and prints
neither.

## Before you start

- [ ] The target can fly another account, or has been through Part A of
      [Job Aid 015](015-provision-a-wingman-machine.md).
- [ ] The source lists the target in `fleet.pull.hosts`, in its `wingman/config.local.yaml`
      (Job Aid 015, B1 and B3). `<name>` below is the target's name in that list.
- [ ] No session is running on the target. `make sessions`, on the source, says `free`. Step 1 closes any
      game that is open there.
- [ ] The account flies nowhere, and its game is closed on the source. Opening it on one machine signs it
      out on the other.
- [ ] Someone is logged in at the target's desktop and its screen is unlocked, or `nested.headless_desktop`
      is on there (Job Aid 015, Part D).

Find the account's row. The steps use `acct3`: put your own values in its place.

| `ACCOUNT=` | Its folder on every machine, under `~/Games/Heroic/Prefixes/` | Open the game | Fly it |
|---|---|---|---|
| `main` | `Metalstorm` | `make g1` | `make r1` |
| `acct1` | `Metalstorm-acct1` | `make g` | `make r` |
| `acct2` | `Metalstorm-acct2` | `make g2` | `make r2` |
| `acct3` | `Metalstorm-acct3` | `make g3` | `make r3` |
| `acct4` | `Metalstorm-acct4` | `make g4` | `make r4` |

## Step 1 — On the target, make the account's folder

If the folder is there already, go to Step 2.

In a terminal on the target's desktop, in its wingman checkout:

```bash
make g WINE_PREFIX=$HOME/Games/Heroic/Prefixes/Metalstorm-acct3
```

Over ssh, start it as a service of the desktop's user, or it finds no desktop to draw on:

```bash
systemd-run --user --collect --unit=wingman-setup --property=KillMode=process \
  --property=WorkingDirectory="$PWD" \
  /bin/bash -lc "make g WINE_PREFIX=$HOME/Games/Heroic/Prefixes/Metalstorm-acct3"
journalctl --user -u wingman-setup -f        # Ctrl-C once it says: nested focus set
```

Give the game a minute or two. **Do not log in.** It may open as a pilot you do not know: that is a guest
account, and Step 3 replaces it.

**Check:** this names at least one file.

```bash
ls ~/Games/Heroic/Prefixes/Metalstorm-acct3/drive_c/users/*/AppData/LocalLow/Starform/Metalstorm/starform-guest-identifier.txt
```

## Step 2 — On the target, close the game

```bash
make stop-game
make nested-stop
```

**Check:** `pgrep wineserver` prints nothing. The account's settings reach the disk only when it has gone.

## Step 3 — On the source, copy the login

```bash
make share-login ACCOUNT=acct3 HOST=<name> DRY=--dry-run      # says what would change, sends no login
make share-login ACCOUNT=acct3 HOST=<name>
```

**Check:** the first prints `[dry-run] Metalstorm-acct3 would take 6 values`, and the second
`OK: 6 values into Metalstorm-acct3`. Five is right as well: some accounts have no sixth. A line that says it
replaces a guest login is normal.

## Step 4 — On the target, see that it worked

Open the game with the account's own command, `make g3`. Over ssh, use the `systemd-run` command of Step 1
with `make g3` between the last quotes. The first start in a new folder downloads some content, so the
lobby can take a few minutes.

To see the game's screen from an ssh login:

```bash
DISPLAY=:3 uv run --active python -c "import mss; mss.mss().shot(mon=-1, output='/tmp/game.png')"
```

Copy the picture to where you can open it, then delete it. While the game loads, it shows the account's
e-mail address.

**Check:** the lobby shows the account's own pilot in the PARTY panel, and no login screen came up. Then close
the game as in Step 2.

The account is ready: `make r3` flies it there. To give it a seat in a team, go on with Job Aid 015, Part C.

## If it does not work

| What you see | What it means | What to do |
|---|---|---|
| `REFUSED: … is not built there yet` | The target has no folder for this account | Step 1 |
| `REFUSED: the game has never started in …`, or `has not written its device id file` | The game was closed too early | Step 1 again, and wait for its check |
| `REFUSED: the game is still open in …` | The game, or its wineserver, is still running | Step 2 |
| `REFUSED: … is already logged in to an account` | The folder holds an account's login, which is never replaced | Nothing, if Step 4 shows the right pilot. Otherwise move the folder aside and begin at Step 1 |
| `ERROR: … is not logged in to an account on this machine` | The source has no login to give | Log in there with the account's `make g3`, quit from inside the game, and repeat Step 3 |
| `ERROR: … is not built on this machine` | The source has no folder for this account | Check `ACCOUNT=`, and that you are on the source |
| `ERROR: fleet.pull.hosts names no host …` | `HOST=` is not a name in the source's list | Use the name as the list spells it |
| The game asks for a login | The game did not take the copied one | Type the login in on the target |
| `make rN` answers `ERROR: … flies on … only` | That account may fly on named machines only | Add the target to `ONLY_ON` in `wingman/machine_state.py` and to the same rule in the Makefile (`r4-host` for acct4), then send the target the new code |
| The game's picture never changes | A locked desktop stops drawing the game | Unlock the target's screen |

## Keep in mind

- **One machine at a time.** The game signs an account out of one machine when it opens on another.
- **The two machines share one login.** Logging out on one may log out the other, which has not been tested. For
  a login of its own, type it in on the target instead of doing Step 3.
- **The login opens the account.** Copy it only to a machine of your own. Never paste from a `user.reg`.
- **Before you give a machine away,** delete the account's folder on it. The login is in the folder, and in the
  `user.reg.bak-…` files beside the original.

## What has been checked

| Item | State on 2026-12-26 |
|---|---|
| Steps 1 to 4 over ssh, on a target with someone logged in | Done live for acct4. It reached the lobby with no login, and flew six team rounds there the same day |
| The copy itself, for a second account and target | Done live for acct3, with the script `make share-login` came from |
| `main`, `acct1` and `acct2` | Not done with this command. The steps are the same |
| Step 1 on a target with nobody logged in | Not done yet. Accounts already set up do open and fly there |

## References

- [Job Aid 014](014-add-an-account-and-keep-bindings-in-sync.md): add an account that is new, and how its
  settings and key bindings are kept the same
- [Job Aid 015](015-provision-a-wingman-machine.md): set up the target, the ssh login and the fleet list
- `scripts/share-game-folder.py`: what the command does
