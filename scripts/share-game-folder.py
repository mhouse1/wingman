#!/usr/bin/env python3
"""Give a fleet peer this machine's game settings, or one account's login (Job Aid 014).

    make share-settings HOST=<name>                  # the main prefix's settings, no login
    make share-login ACCOUNT=acct3 HOST=<name>       # that account's login, so nobody types it
    ... DRY=--dry-run                                # says what would change; sends no value

HOST is a name in `fleet.pull.hosts` (Design 023). The game must have started once in the
peer's folder and be closed there.

Settings go through the allowlist of sync-metalstorm-settings.py. A login is six values and a
file: the token has the device id written in it, and the game keeps that id in
starform-guest-identifier.txt as well, so they go together. A guest login, which the game makes
on its first start, is replaced; an account's never is. The peer's user.reg is backed up first.

The values travel only on ssh's stdin. Nothing here prints one, writes one to a file on this
machine, or shows the peer's error text, which could quote the program that carries them.
"""

import argparse
import importlib.util
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "scripts"), str(REPO)]

_spec = importlib.util.spec_from_file_location(
    "sync_metalstorm_settings", REPO / "scripts" / "sync-metalstorm-settings.py")
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)

PREFIXES = Path("Games/Heroic/Prefixes")          # under the home folder, on every machine
FOLDERS = {"main": "Metalstorm", **{f"acct{n}": f"Metalstorm-acct{n}" for n in range(1, 5)}}
LOGIN = frozenset("client-settings--default_" + name for name in (
    "auth_token", "selectedAccountId", "generatedDeviceIdentifier", "find-accounts-for-did",
    "skipAccountFlow-v1", "waitingForAccountConfimration-v1"))      # the game's own spelling

# Runs on the peer, from its checkout. JOB becomes a JSON literal.
PEER = r'''
import importlib.util, json, os, re, sys, time
from pathlib import Path

def stop(why):
    print("REFUSED:", why)
    sys.exit(1)

def body(raw):
    return re.sub(r"[\s\\]", "", raw[raw.index('"', 1) + 2:])

def text_of(raw):
    return bytes.fromhex(re.sub(r"[^0-9a-f]", "", body(raw).split(":", 1)[-1])).rstrip(b"\0")

def run(job):
    sys.path.insert(0, os.getcwd())
    spec = importlib.util.spec_from_file_location("s", "scripts/sync-metalstorm-settings.py")
    sync = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sync)
    name, login = job["folder"], job["kind"] == "login"
    prefix = Path.home() / job["prefixes"] / name
    reg = prefix / "user.reg"
    if not reg.is_file():
        stop(f"{name} is not built there yet")
    if not sync.wait_until_free(prefix, 0.0):
        stop(f"the game is still open in {name}")
    old = reg.read_text(encoding="utf-8")
    have, start, _ = sync.parse_section(old)
    if start is None:
        stop(f"the game has never started in {name}")
    ids = []
    if login:
        ids = sorted({f.resolve() for f in (prefix / "drive_c/users").glob(
            "*/AppData/LocalLow/Starform/Metalstorm/starform-guest-identifier.txt")})
        if not ids:
            stop(f"the game has not written its device id file in {name} yet")
        filled = {n for n in ("auth_token", "selectedAccountId")
                  for k, v in have.items() if f"default_{n}_" in k and text_of(v)}
        if "selectedAccountId" in filled:          # a guest's login names no account
            stop(f"{name} is already logged in to an account")
        if "auth_token" in filled:
            print(f"{name} holds a guest login, which this replaces")
    if job["values"] is None:
        print(f"[dry-run] {name} would take {len(job['names'])} values, "
              f"{sum(n not in have for n in job['names'])} of them new")
        return
    copy = job["values"]
    merged, added = sync.merge_entries(old, copy)
    after, _, _ = sync.parse_section(merged)
    if any(body(after[k]) != body(v) for k, v in copy.items()) or any(
            after[k] != v for k, v in have.items() if k not in copy):
        stop("the merge went wrong, and nothing was written")
    backup = reg.with_name(f"user.reg.bak-{time.strftime('%Y%m%d_%H%M%S')}")
    backup.write_text(old, encoding="utf-8")
    new = reg.with_name("user.reg.new")
    new.write_text(merged, encoding="utf-8")
    os.chmod(new, reg.stat().st_mode & 0o777)
    os.replace(new, reg)
    for f in ids:
        f.write_bytes(next(text_of(v) for k, v in copy.items() if "generatedDeviceIdentifier" in k))
    print(f"OK: {len(copy)} values into {name} ({len(added)} new), backup {backup.name}")

try:
    run(json.loads(JOB))
except Exception as exc:          # its text could quote a value
    stop(f"the copy failed there ({type(exc).__name__})")
'''


def job(kind: str, account: str, dry: bool, home: "Path | None" = None) -> dict:
    """What the peer is sent. A dry run carries the values' names alone."""
    folder = FOLDERS["main" if kind == "settings" else account]
    reg = (home or Path.home()) / PREFIXES / folder / "user.reg"
    if not reg.is_file():
        raise ValueError(f"{folder} is not built on this machine")
    entries, _, _ = sync.parse_section(reg.read_text(encoding="utf-8", errors="replace"))
    if kind == "settings":
        pick = {k: v for k, v in entries.items() if sync.is_allowed(k)}
        for k in pick:
            assert not any(m in k for m in sync._IDENTITY_MARKERS), f"BUG: {k!r} is no setting"
    else:
        pick = {k: v for k, v in entries.items() if sync.base_name(k) in LOGIN}
        if not any("selectedAccountId" in k and "hex:00" not in v for k, v in pick.items()):
            raise ValueError(f"{folder} is not logged in to an account on this machine")
    return {"kind": kind, "folder": folder, "prefixes": str(PREFIXES), "names": sorted(pick),
            "values": None if dry else pick}


def program(job_: dict) -> str:
    return PEER.replace("JOB", repr(json.dumps(job_)), 1)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("kind", choices=("settings", "login"))
    parser.add_argument("--host", required=True)
    parser.add_argument("--account", choices=sorted(FOLDERS))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.kind == "login" and not args.account:
        parser.error("a login needs --account (ACCOUNT=acct3)")
    import team
    from wingman import fleet
    try:
        host = fleet.from_config(team.load_config()).host(args.host)
        script = (f"cd {team._checkout(host)} && python3 - <<'PYEOF'\n"
                  f"{program(job(args.kind, args.account, args.dry_run))}\nPYEOF\n")
        proc = team.run_on_peer(host, script, wait_s=0.0)
    except (ValueError, OSError) as exc:        # ValueError: TeamError and FleetConfigError
        print(f"ERROR: {exc}")
        return 1
    print(f"{host.name}: " + (proc.stdout.strip().replace("\n", f"\n{host.name}: ")
                              or f"ERROR: nothing was copied (exit {proc.returncode})"))
    return 1 if proc.returncode else 0


if __name__ == "__main__":
    sys.exit(main())
