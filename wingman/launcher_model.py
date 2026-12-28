"""What the launcher window shows (Design 024): rows, their words and what each one offers, from
`session-ctl.py`'s plan, its watch lines and its checks. It draws nothing and runs nothing, and
imports the standard library only, so it is tested without a display."""

from __future__ import annotations

import re
import time
from typing import NamedTuple

from .machine_state import FLYING, FREE, STARTING, TARGET_OF_ACCOUNT, not_on

NO_ANSWER = "no-answer"
# make's name for an account says nothing about it: r is acct1, and r1 the main one.
ACCOUNTS = {target: account for account, target in TARGET_OF_ACCOUNT.items() if account}


class Tool(NamedTuple):
    """A button under Tools. `action` is what session-ctl.py runs; `hint` says what a press does;
    `report`: its output is there to be read, so it gets a window; `local`: it needs this
    machine's desktop."""

    label: str
    action: str
    icon: str
    hint: str
    report: bool = False
    local: bool = False


# One row a kind, in the colour launcher_theme.TOOL_ROWS gives it.
TOOL_ROWS: "dict[str, tuple[Tool, ...]]" = {
    "watch": (
        Tool("Live log", "log", "view-list-bullet",
             "Follow the session's log as it is written, INFO and higher"),
        Tool("Terminal", "terminal", "utilities-terminal", "Open a terminal in wingman's folder")),
    "pictures": (
        Tool("Screenshot", "screenshot", "camera-photo",
             "Drag over any part of the screen to keep a picture of it", local=True),
        Tool("Open screenshot", "show", "image-x-generic",
             "Open the newest picture taken with v", local=True),
        Tool("Live HUD picture", "hud-picture", "video-display",
             "Open the picture of what wingman reads. HUD, under Settings, turns it on",
             local=True)),
    "checks": (
        Tool("Preflight", "preflight", "object-select",
             "Check that everything a session needs is in place", report=True),
        Tool("Fleet check", "fleet-check", "network-workgroup",
             "Check the link between the machines", report=True)),
    "reports": (
        Tool("Session report", "session-report", "x-office-document",
             "How the last session flew", report=True),
        Tool("Team report", "team-report", "system-users",
             "The last team session, its seats side by side", report=True, local=True),
        Tool("Dashboard", "dashboard", "web-browser", "Open the scores in the browser",
             local=True)),
    "settings": (
        Tool("Rounds", "rounds", "media-playlist-repeat",
             "Set how many rounds a session flies before the game restarts"),
        Tool("Invites", "invite", "contact-new",
             "Accept party invites, or reject them, from the next session on"),
        Tool("HUD", "hud", "view-reveal",
             "Write the live HUD picture, or stop, from the next session on")),
}
SETTINGS = frozenset(tool.action for tool in TOOL_ROWS["settings"])
TOOLS = tuple(tool for row in TOOL_ROWS.values() for tool in row)
LOCAL_ONLY = frozenset(t.action for t in TOOLS if t.local)


def tool_command(action: str, host: str, value: "str | None" = None) -> "list[str]":
    """session-ctl.py's arguments for a tool. Following the log and opening a terminal are
    commands of their own; the rest are actions."""
    head = [action] if action in ("log", "terminal") else ["action", action]
    return [*head, "--host", host, *(["--value", value] if value is not None else [])]


_ESCAPES = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def plain(text: str) -> str:
    """A line without the colour codes a terminal would act on. wingman.log has them."""
    return _ESCAPES.sub("", text)


_TONES = (("bad", re.compile(r"\[(FAIL|ERROR|CRITICAL)\]|^Traceback")),
          ("warn", re.compile(r"\[WARN(ING)?\]")),
          ("good", re.compile(r"\[PASS\]|Game state: ")))


def tone(line: str) -> str:
    """bad, warn, good or "": the colour a line of a log or a report is shown in."""
    return next((name for name, words in _TONES if words.search(line)), "")


TOAST_CHARS = 70


def as_toast(lines: "list[str]") -> "str | None":
    """What a tool that is no report printed, when it fits in a passing line; None when it needs
    a dialog."""
    told = [ln for ln in (plain(ln).strip() for ln in lines) if ln and not ln.startswith("{")]
    if len(told) > 1 or any(len(ln) > TOAST_CHARS for ln in told):
        return None
    return told[0] if told else ""


def fitted(want: int, room: int) -> int:
    """A window's side: `want`, or most of a smaller screen."""
    return min(want, room * 9 // 10) if room > 0 else want


def label(target: "str | None") -> str:
    return target.upper() if target else "a session"


def when(at: float) -> str:
    then, today = time.localtime(at), time.localtime()
    return time.strftime("%H:%M" if then[:3] == today[:3] else "%b %d %H:%M", then)


def clock(since: "float | None") -> str:
    return f"since {when(since)}" if since else ""


def what(state: dict) -> str:
    """What a machine that is not free has on it: "Team Alpha", or "R3"."""
    if state.get("team"):
        return f"Team {state['team'].capitalize()}"
    return label(state.get("target"))


def describe(state: dict) -> str:
    """One machine's state, as `make sessions` prints it."""
    kind = state["state"]
    if kind == FREE:
        return "free"
    if kind == NO_ANSWER:
        return f"no answer: {state.get('why') or 'ssh failed'}"
    seat = f" ({label(state['target'])})" if state.get("team") and state.get("target") else ""
    session = _session_text(state) if kind == FLYING else ""
    return " · ".join(p for p in
                      (" ".join(p for p in (kind, what(state) + seat,
                                            clock(state.get("since"))) if p), session) if p)


HINT_LINES = 8


def _some(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _listed(title: str, names: "list[str]", noun: str) -> "list[str]":
    """`names` under their title, as lines of a hint, and how many more there are."""
    if not names:
        return []
    more = len(names) - HINT_LINES
    return [f"{title}, {_some(len(names), noun)}:", *(f"    {n}" for n in names[:HINT_LINES]),
            *([f"    and {more} more"] if more > 0 else [])]


def _far(part: dict) -> "tuple[int, str]":
    """How much one side lacks: in commits when the code is committed, else in files."""
    if part["files"] and part["commits"]:
        return len(part["commits"]), "commit"
    return len(part["files"]), "file"


def version(host: str, code: "dict | None", here: str) -> Version:
    """The code `host` has, and how far it is from the code on this machine: `code` is
    code_version.compare's. Files that decide nothing in the air, such as documents, do not count.
    Code that was sent and waits for the machine's next session start does not put it behind."""
    if not code:
        return Version("?", "unknown", f"{host} did not say which code it has")
    behind, ahead, changed = code["behind"], code["ahead"], code["changed"]
    waiting = code["waiting"]
    sent = f"sent {when(code['sent'])}" if code["sent"] else ""
    hint = [f"{host}: " + (f"the code {sent}, on commit {code['commit']}" if sent else
                           f"commit {code['commit']} of {when(code['at'])}, {code['subject']}")
            + f". Wingman {code['number']}"]
    (less, less_of), (more, more_of) = _far(behind), _far(ahead)
    if host == here:
        text, look = sent or code["commit"], "same"
        text += f" + {_some(len(changed), 'file')}" if changed else ""
        hint += _listed("Changed since" if sent else "Not committed", changed, "file")
    elif not code["differ"]:
        text, look = "same code", "same"
        hint.append(f"The same code as {here}")
    elif less and more:
        text, look = f"{less} behind · {more} ahead", "ahead"
    elif less or more:
        text, look = ((f"{_some(less, less_of)} behind", "behind") if less else
                      (f"{_some(more, more_of)} ahead", "ahead"))
    elif waiting["files"]:
        text, look = "new code at next start", "waiting"
    else:
        text, look = "other code", "behind"
        hint.append(f"{_some(code['differ'], 'file')} differ, and nothing says which side is newer")
    for title, part in (("Behind", behind), ("Ahead", ahead)):
        if part["files"]:
            hint += [*_listed(title, part["commits"], "commit"),
                     *_listed(title, part["files"], "file")]
    if waiting["files"]:
        hint += _listed(f"Sent {when(waiting['at'])}, in place at its next start", waiting["files"],
                        "file")
    if host != here and code["differ"]:
        hint.append(f"A start from this window sends the code on {here} there" + (
            f". It replaces what only {host} has" if more else ""))
    if code["refused"]:
        hint.append("Wingman did not start with the code sent last, so sessions there leave it out")
    hint += _listed("Not in the session that flies there", code["unflown"] or [], "file")
    return Version(text, look, "\n".join(hint), bool(code["unflown"]))


def machine_reason(host: str, state: dict) -> str:
    """Why nothing can start on `host`."""
    if state["state"] == NO_ANSWER:
        return f"{host} does not answer: {state.get('why') or 'ssh failed'}"
    verb = "is starting" if state["state"] == STARTING else "is flying"
    return f"{host} {verb} {what(state)}"


def _jet_text(session: dict) -> str:
    """The jet a session flies. It is read as PLAY or READY is clicked, so in the lobby the one on
    record is the last round's, and the operator may have picked another since. A session with
    older code does not tell its jet."""
    state = session.get("state") or ""
    if "jet" not in session or state == "GAME_LOBBY":
        return ""
    return session["jet"] or ("jet not read" if "BATTLE" in state else "")


def _session_text(reading: dict) -> str:
    session = reading.get("session")
    if not session:
        return "No control socket; press z in that game's window"
    if session.get("phase") == "waiting":
        return "between sessions"
    pieces = [jet] if (jet := _jet_text(session)) else []
    if session.get("round"):
        pieces.append(f"round {session['round']}")
    if session.get("state"):
        pieces.append(session["state"].replace("GAME_", "").replace("_", " ").title())
    if session.get("finish_pending"):
        state = session.get("state") or ""
        pieces.append("closes after this round" if "BATTLE" in state else
                      "closing from the lobby" if state else "finish pending")
    if session.get("operator_holds"):
        pieces.append(f"operator holds {session['operator_holds']}")
    return " · ".join(pieces)


def _control_action(state: dict) -> str:
    if state["state"] == STARTING:
        return "finish"
    if state.get("session"):
        if state["session"].get("phase") == "shutdown":
            return ""
        if state["session"].get("phase") == "waiting":
            return "finish"
        return "carry-on" if state["session"].get("finish_pending") else "finish"
    return ""


def elsewhere(target: str, host: str, states: "dict[str, dict | None]") -> "str | None":
    """The machine other than `host` that flies `target`'s account. The game signs an account out
    of one machine when it signs in on another."""
    for other, state in states.items():
        if other != host and state and state["state"] in (FLYING, STARTING) \
                and state.get("target") == target:
            return f"{label(target)} is on {other} already, and an account flies on one machine"
    return None


# Lines that say nothing to the operator: make's own, systemd's, and the echo of `make r`'s recipe,
# whose every line but the last ends in a backslash.
NOISE = ("make: ", "make[", "status=", "exit $status", "Started ", "Stopped ", "wingman-")


def said(lines: "list[str]") -> "list[str]":
    kept = (ln.strip() for ln in lines)
    return [ln for ln in kept if ln and not ln.startswith(NOISE) and not ln.endswith("\\")]


def reason_of(lines: "list[str]") -> str:
    """Why a start ended, from what it printed: the last line that names a refusal or an error,
    else the last one that is not noise."""
    told = said(lines)
    closing = [ln for ln in told if not ln.endswith("ended before wingman ran")]
    for ln in reversed(closing):
        if "not started: " in ln:
            return ln.split("not started: ", 1)[1]
        if ln.startswith("Another Wingman launcher") or "ERROR" in ln:
            return ln
    return (closing or told or ["it ended without a word"])[-1]


class Row(NamedTuple):
    key: str
    title: str
    subtitle: str
    mark: str = ""                    # "", flying, starting, busy or warning
    action: str = ""                  # "", start, wait (a Start not ready), finish or carry-on
    details: "tuple[str, ...]" = ()   # behind a Details button, when there are any
    # A flying team's seats, one for each line of `details`: the machine, and finish, carry-on or "".
    seats: "tuple[tuple[str, str], ...]" = ()
    pilots: "tuple[Pilot, ...]" = ()  # who flies, or would: one coloured chip each


class Pilot(NamedTuple):
    target: str
    label: str
    host: str
    up: bool = True                   # False: a flying team's seat that does not fly


class Setting(NamedTuple):
    text: str                         # what stands on the button: On, Off, 30, ... or ?
    look: str                         # on, off or unknown
    hint: str


class Version(NamedTuple):
    text: str                         # 952df88 + 3 files here; same code, 2 commits behind, ... there
    look: str                         # same, waiting, behind, ahead or unknown
    hint: str
    older: bool = False               # its session started with older code than is on its disk


class Button(NamedTuple):
    target: str
    label: str
    reason: str                       # why it cannot be pressed, or ""
    note: str                         # under the name: the account, flying, or where it only flies
    flying: bool = False              # on the machine that was asked about


class Start:
    """One start this window asked for: its output, and how it ended."""

    def __init__(self, target: str, host: str):
        self.target, self.host = target, host
        self.lines: "list[str]" = []
        self.running, self.failed = True, False


class Model:
    def __init__(self, plan: dict):
        self.states: "dict[str, dict | None]" = {}
        self.checks: "dict[str, list | None]" = {}
        self.settings: "dict[str, dict | None]" = {}
        self.versions: "dict[str, dict | None]" = {}
        self.starts: "dict[tuple[str, str], Start]" = {}
        self.closed_seats: "dict[str, set[str]]" = {}
        self.finishing_teams: set[str] = set()
        self.set_plan(plan)

    def set_plan(self, plan: dict) -> None:
        self.here, self.hosts = plan["here"], plan["hosts"]
        self.teams, self.pilots = plan["teams"], plan["pilots"]
        self.states = {h: self.states.get(h) for h in self.hosts}

    # -- what happened --

    def set_state(self, line: dict) -> bool:
        """A watch line. True when the teams must be checked again: a machine came free, or
        answers again."""
        host = line["host"]
        if host not in self.states:
            return False
        old = self.states[host]
        self.states[host] = {k: v for k, v in line.items() if k != "host"}
        kind = line["state"]
        new_state = self.states[host]
        new_team = new_state.get("team")
        old_team = old.get("team") if old else None
        if new_team and new_team != old_team and kind in (FLYING, STARTING):
            self.closed_seats.pop(new_team, None)
            self.finishing_teams.discard(new_team)
        if (kind == FREE and old_team and old
                and (old.get("session") or {}).get("finish_pending")):
            self.closed_seats.setdefault(old_team, set()).add(host)
        if kind == FLYING:                 # an old failure on this machine is history now
            self.starts = {k: s for k, s in self.starts.items() if s.running or s.host != host}
        return kind == FREE and (old is None or old["state"] != FREE)

    def set_check(self, line: dict) -> None:
        self.checks[line["team"]] = line["reasons"]

    def set_settings(self, line: dict) -> None:
        """What a machine's own files say: its settings, and how its code stands to this one's."""
        self.settings[line["host"]] = line["settings"]
        self.versions[line["host"]] = line.get("version")

    def version(self, host: str) -> Version:
        if host not in self.versions:
            return Version("…", "unknown", f"Asking {host}")
        return version(host, self.versions[host], self.here)

    def _flight(self, host: str, state: dict) -> str:
        """What a row says of the session that flies on `host`."""
        if state["state"] != FLYING:
            return ""
        return _session_text(state) + (" · older code" if self.version(host).older else "")

    def setting(self, action: str, host: str) -> Setting:
        """How a setting stands on `host`: what its next session will read."""
        if host not in self.settings:
            return Setting("…", "unknown", f"Asking {host}")
        value = (self.settings[host] or {}).get(action)
        if value is None:
            return Setting("?", "unknown", f"{host} did not say how this is set")
        if action == "rounds":
            return Setting(str(value), "on", f"The game restarts after {value} rounds. Press to "
                           "change it from the next session on") if value else Setting(
                "Off", "off", "The game never restarts by itself: session_cycle.enabled is off")
        now, press = {
            ("invite", True): ("Party invites are accepted", "reject them"),
            ("invite", False): ("Party invites are rejected", "accept them"),
            ("hud", True): ("The live HUD picture is written", "stop it"),
            ("hud", False): ("The live HUD picture is not written", "write it")}[action, value]
        return Setting("On" if value else "Off", "on" if value else "off",
                       f"{now}. Press to {press} from the next session on")

    def begin(self, target: str, host: "str | None" = None) -> Start:
        host = host or self.here
        self.starts = {k: s for k, s in self.starts.items() if s.running}
        if target in {entry["name"] for entry in self.teams}:
            self.closed_seats.pop(target, None)
            self.finishing_teams.discard(target)
        start = self.starts[(target, host)] = Start(target, host)
        return start

    def finished(self, start: Start, status: int) -> None:
        start.running, start.failed = False, status != 0
        if not start.failed:
            self.starts.pop((start.target, start.host), None)

    # -- what it means --

    def _reserved(self, host: str) -> "Start | None":
        """A start of this window that needs `host`, before the machine itself shows it."""
        for s in self.starts.values():
            seats = next((t["seats"] for t in self.teams if t["name"] == s.target), [])
            if s.running and host in {s.host, *(seat["host"] for seat in seats)}:
                return s
        return None

    def _blocked(self, target: str, host: str) -> "str | None":
        """Why `target` cannot start on `host`, as far as the machines' states tell."""
        never = not_on(target, host)
        if never:
            return never
        state = self.states.get(host)
        if state is None:
            return f"asking {host}"
        if state["state"] != FREE:
            return machine_reason(host, state)
        taken = self._reserved(host)
        if taken:
            return f"{host} is starting {what({'team': taken.target} if taken.target not in self.pilots else {'target': taken.target})}"
        return elsewhere(target, host, self.states)

    def team_reasons(self, entry: dict) -> "list[str]":
        if entry["problem"]:
            return [entry["problem"]]
        found = [r for r in (self._blocked(s["target"], s["host"]) for s in entry["seats"]) if r]
        for r in self.checks.get(entry["name"]) or []:
            state = self.states.get(r["host"])
            told = state is None or state["state"] != FREE    # its state says it in better words
            if r["kind"] == "refused" or not told:
                found.append(f"{r['host']}: {r['text']}")
        return list(dict.fromkeys(found))

    def _where(self, host: str) -> str:
        return "here" if host == self.here else f"on {host}"

    def seats_text(self, entry: dict) -> str:
        return " · ".join(f"{label(s['target'])} {self._where(s['host'])}" for s in entry["seats"])

    def subtitle(self) -> str:
        flying = sum(1 for s in self.states.values() if s and s["state"] == FLYING)
        if len(self.hosts) == 1:
            return f"{self.here} · {self.version(self.here).text}"
        return f"{flying} of {len(self.hosts)} machines flying"

    def flying_rows(self) -> "list[Row]":
        rows, teams = [], {}
        for host, state in self.states.items():
            if state is None or state["state"] == FREE:
                continue
            if state["state"] == NO_ANSWER:
                rows.append(Row(f"host:{host}", host,
                                f"No answer: {state.get('why') or 'ssh failed'}", "warning"))
            elif state.get("team"):
                teams.setdefault(state["team"], {})[host] = state
            else:
                verb = "Flying" if state["state"] == FLYING else "Starting"
                detail = self._flight(host, state)
                rows.append(Row(f"host:{host}",
                                f"{label(state.get('target'))} {self._where(host)}",
                                " · ".join(p for p in (
                                    f"{verb} {clock(state.get('since'))}".strip(), detail) if p),
                                state["state"], _control_action(state),
                                pilots=self._pilots_of([{"target": state.get("target"),
                                                         "host": host}])))
        return [self._team_row(n, by_host) for n, by_host in teams.items()] + rows

    @staticmethod
    def _pilots_of(seats: "list[dict]", up=None) -> "tuple[Pilot, ...]":
        """A chip a seat whose account is known. `up`: the machines that fly the team."""
        return tuple(Pilot(s["target"], label(s["target"]), s["host"], up is None or s["host"] in up)
                     for s in seats if s["target"])

    def _team_parts(self, by_host: "dict[str, dict]") -> list[str]:
        parts = []
        for host, state in by_host.items():
            word = "" if state["state"] == FLYING else " starting"
            who = label(state["target"]) if state.get("target") else "leader"
            detail = self._flight(host, state)
            parts.append(" ".join(p for p in
                                 (f"{who}{word} {self._where(host)}", detail) if p))
        return parts

    def _team_missing(self, entry: dict, by_host: "dict[str, dict]") -> list[str]:
        return [f"{label(seat['target'])} is not flying {self._where(seat['host'])}"
                for seat in entry["seats"] if seat["host"] not in by_host]

    def _team_details(self, entry: dict) -> tuple[str, ...]:
        return tuple(f"{label(seat['target'])} on {seat['host']}: "
                     f"{describe(self.states[seat['host']]) if self.states.get(seat['host']) else 'no answer'}"
                     for seat in entry["seats"])

    def _team_row(self, name: str, by_host: "dict[str, dict]") -> Row:
        entry = next((t for t in self.teams if t["name"] == name), {"seats": []})
        parts = self._team_parts(by_host)
        missing = self._team_missing(entry, by_host)
        starting = any(s["state"] == STARTING for s in by_host.values())
        since = clock(min((s["since"] for s in by_host.values() if s.get("since")), default=None))
        mark = "starting" if starting else "warning" if missing else "flying"
        finishing = (name in self.finishing_teams or any(
            (state.get("session") or {}).get("finish_pending") for state in by_host.values()))
        closed = len(self.closed_seats.get(name, ()))
        progress = (f"Finishing, {closed} of {len(entry['seats'])} closed",) if finishing else ()
        said = [*parts, *([] if starting or finishing else missing), *progress, since]
        actions = [_control_action(state) for state in by_host.values()]
        action = ("carry-on" if "carry-on" in actions else "finish") if any(actions) else ""
        if name in self.finishing_teams and "carry-on" not in actions:
            action = ""
        return Row(f"team:{name}", f"Team {name.capitalize()}",
                   " · ".join(p for p in said if p), mark, action, self._team_details(entry),
                   tuple((seat["host"], _control_action(by_host.get(seat["host"]) or {"state": FREE}))
                         for seat in entry["seats"]),
                   self._pilots_of(entry["seats"], by_host))

    def request_team_finish(self, name: str, command: str) -> None:
        if command == "finish":
            self.finishing_teams.add(name)
        elif command == "carry-on":
            self.finishing_teams.discard(name)

    def can_stop_now(self, host: "str | None") -> bool:
        """The session on `host` answers and has not begun to close."""
        state = self.states.get(host) or {}
        return (state.get("session") or {}).get("phase") == "active"

    def host_marks(self) -> "list[tuple[str, str]]":
        """Each machine and how it is: flying, starting, warning when it does not answer, or ""."""
        return [(h, {NO_ANSWER: "warning", FREE: ""}.get(s["state"], s["state"]) if s else "")
                for h, s in self.states.items()]

    def _block_mark(self, entry: dict, reasons: "list[str]") -> str:
        """busy when a machine only flies something else, which is no fault; else warning."""
        busy = {self._blocked(s["target"], s["host"]) for s in entry["seats"]
                if (self.states.get(s["host"]) or {}).get("state") != NO_ANSWER
                and not not_on(s["target"], s["host"])}
        return "busy" if busy.issuperset(reasons) else "warning"

    def team_rows(self) -> "list[Row]":
        rows = []
        in_air = {s["team"] for s in self.states.values()
                  if s and s.get("team") and s["state"] in (FLYING, STARTING)}
        for entry in self.teams:
            name = entry["name"]
            row = Row(f"team:{name}", name.capitalize(), self.seats_text(entry),
                      pilots=self._pilots_of(entry["seats"]))
            start = self.starts.get((name, self.here))
            if start and start.running:
                rows.append(row._replace(subtitle=(said(start.lines) or ["Starting"])[-1],
                                         mark="starting"))
                continue
            if name in in_air:
                continue
            reasons = self.team_reasons(entry)
            if start and start.failed:
                why = f"Did not start: {reason_of(start.lines)}"
                rows.append(row._replace(
                    subtitle=why, mark="warning", action="wait" if reasons else "start",
                    details=(why, *reasons, "", *said(start.lines)[-12:])))
            elif reasons:
                rows.append(row._replace(subtitle=reasons[0], action="wait",
                                         mark=self._block_mark(entry, reasons),
                                         details=tuple(reasons)))
            else:
                rows.append(row._replace(action="start" if name in self.checks else "wait"))
        return rows

    def pilot_buttons(self, host: str) -> "list[Button]":
        state = self.states.get(host) or {}
        flown = state.get("target") if state.get("state") == FLYING else None
        return [Button(t, label(t), self._blocked(t, host) or "",
                       "flying" if t == flown else "not here" if not_on(t, host)
                       else ACCOUNTS.get(t, ""), t == flown)
                for t in self.pilots]

    def pilot_note(self, host: str) -> str:
        """The line under the pilots: how a start on `host` goes or went, or why none can."""
        for s in self.starts.values():
            if s.target in self.pilots and s.host == host:
                if s.running:
                    return (said(s.lines) or [f"Starting {label(s.target)}"])[-1]
                return f"{label(s.target)} did not start: {reason_of(s.lines)}"
        reasons = {b.reason for b in self.pilot_buttons(host) if not not_on(b.target, host)}
        return reasons.pop() if len(reasons) == 1 else ""
