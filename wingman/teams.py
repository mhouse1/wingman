"""Teams: two wingmen flying in one party (ADR 256).

A team is a leader and a member, each named by its WINGMAN_ACCOUNT: acct1 for
`make r`, acct2 to acct4 for `make r2` to `make r4`, and `main` for `make r1`,
which sets none. The roster (`teams.roster`) and each account's in-game name
(`teams.names`) are the operator's, in config.local.yaml. An account may sit in more
than one team: `make alpha`, `make bravo` and `make charlie` name theirs to both seats
in WINGMAN_TEAM (D12). A session started without it, a plain `make rN`, flies solo (D13).

The leader invites the member between rounds. From a solo lobby (PLAY on screen,
PARTY (1/5)) it clicks INVITE TO PARTY in the lobby's PARTY panel, finds the
member's row on INVITE PLAYERS, clicks that row's INVITE, goes back by the page's
own back arrow and holds PLAY while the member joins. The member holds PLAY in
each solo lobby while it waits for the invite, and accepts it on ADR 196's path
whatever `accept_invite` says. In the party the lobby shows READY in place of
PLAY, and the quick-scan readies each of them as it does any squad.

Neither seat takes anyone else's invite (D11, `InvitePolicy`): the leader rejects
every one, and the member reads the sender off the INVITED dialog by the squares of
its name, or by its letters when it is plain.

The game spells most of the accounts' names in boxed letters (🄼🄾🄱🄸🅄🅂3), which OCR reads
as noise (2026-12-23: `MMpo]p]Q@]ls]2`). A boxed name is found by its shape
instead: a row of hollow squares of one size, the glyphs after the last square
read alone.

Each account's own ALLOW PARTY INVITES FROM, top left of INVITE PLAYERS, is turned
to ALL PLAYERS by its arrows: by the leader on each try, and by the member on a
visit of its own from its first solo lobby. A member set to DON'T ALLOW INVITES
never gets the invite (Anomaly 031).

ESC is never pressed: on the lobby it opens Exit to Desktop (ADR 166).
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from difflib import SequenceMatcher
from pathlib import Path
from typing import NamedTuple

import cv2
import numpy as np

from . import capture_budget
from .config_schema import schema_default
from .crop_region import CropCoords
from .squadron_ranking import _crop, crop_text, letters, shows, word_box

logger = logging.getLogger(__name__)

# The crops in wingman/config.yaml `crops:`.
PARTY_PANEL = "TEAM_PARTY_PANEL"    # the lobby's PARTY panel, its whole column
INVITE_LIST = "TEAM_INVITE_LIST"    # INVITE PLAYERS: the list, headers to bottom
INVITE_NAMES = "TEAM_INVITE_NAMES"  # INVITE PLAYERS: the names' column
BACK = "TEAM_BACK"                  # INVITE PLAYERS: the back arrow left of the title
SETTING = "TEAM_ALLOW_INVITES"      # INVITE PLAYERS: where ALLOW PARTY INVITES FROM is sought
TITLE = "STALL_INVITE_PLAYERS"      # INVITE PLAYERS: its title
PLAY = "PLAY"                       # the solo lobby's button
READY = "READY"                     # the squad lobby's button
CROPS = (PARTY_PANEL, INVITE_LIST, INVITE_NAMES, BACK, SETTING, TITLE, PLAY, READY)

# Where `teams.capture` keeps the INVITE PLAYERS frame of each try (PNG: a JPEG
# blurs the boxes' edges) and the last frame of a try that failed.
CAPTURE_DIR = "test_screenshots/teams"

# A seat in a team. "main" is the account of `make r1`, which sets no WINGMAN_ACCOUNT.
LEADER, MEMBER = "leader", "member"
MAIN_ACCOUNT = "main"

# What one of the leader's tries came to.
JOINED, NOT_JOINED = "joined", "not joined"
OFFLINE, NOT_LISTED = "offline", "not listed"
IN_PARTY, FAILED, STOPPED = "in a party", "failed", "stopped"
_INVITED = "invited"                # inside a try: sent now, or still out
ALLOWED = "invites allowed"         # the member's visit: its setting reads ALL PLAYERS

# ALLOW PARTY INVITES FROM: the choice it must show, and how hard to try for it.
ALL_PLAYERS = "ALL PLAYERS"
SETTING_CLICKS = 6      # arrow clicks at most, either way, to reach ALL PLAYERS

INVITE, CANCEL_INVITE = "INVITE", "CANCELINVITE"

POLL_S = 0.4            # a step's screen is looked for this often
JOIN_POLL_S = 2.0       # the PARTY header, while the member joins
READ_TRIES = 3          # frames read for the rows, until the member's row is read
# read_rows reads the whole list: 10.4 to 12.6 s on VEDA with a battle running (2026-12-23),
# over run_ocr's 10 s, and a try under load read no rows three times (17:29:36 to 17:29:57).
READ_ROWS_TIMEOUT_S = 30.0
# Member: PLAY unseen this long, and the next PLAY is a new lobby. Above the quick-scan's
# slowest cycle (12 to 28 s on Impulse, 2026-12-23: at 10 s each ask began a new wait, and the
# escape loop pressed ESC between asks), and below a round flown.
NEW_LOBBY_GAP_S = 120.0
MAX_FAILURES = 5        # leader: tries in a row that failed before the session stops
MIN_BOX_PX = 8          # a boxed letter's square is this tall or taller, at 1920 px
MIN_BOXES = 3           # squares in a row that make a boxed name

# D11: the INVITED dialog names its sender under "You have been invited to a party by", in
# letters as large as a title, over a blurred lobby (test_screenshots/INVITED.png).
INVITER = "TEAM_INVITER"
# The frame after ACCEPT can still show PLAY 1.5 s on (2026-11-19 18:33:41), and the
# quick-scan reads frames up to 3 s old: PLAY read this soon after a join is not the party
# breaking up.
JOIN_GRACE_S = 15.0

# SQUARED LATIN CAPITAL LETTER A to Z, as the game's own names spell them.
_SQUARED = range(0x1F130, 0x1F14A)
# The header, PARTY (2/5); never INVITE TO PARTY, which sits in the same panel.
_PARTY_RE = re.compile(r"(?<!TO )PARTY\W*(\d)\s*/\s*(\d)")
# The squadron tag in front of a sender's name, [ISAF], with either bracket misread.
_TAG_RE = re.compile(r"^\s*(?:.*[\])}]|[\[({]\S*)\s*")


class PartnerName(NamedTuple):
    """An account as the game spells it: `boxed` squared letters, then `tail`, its
    letters and digits upper case (the whole name when nothing is boxed)."""

    name: str
    boxed: int
    tail: str

    @classmethod
    def parse(cls, name: str) -> "PartnerName | None":
        """None for an empty name. A squadron tag in front ([ISAF]) is dropped."""
        name = re.sub(r"^\s*\[[^\]]*\]\s*", "", name or "").strip()
        boxed = 0
        while boxed < len(name) and ord(name[boxed]) in _SQUARED:
            boxed += 1
        tail = "".join(c for c in name[boxed:].upper() if c.isalnum())
        return cls(name, boxed, tail) if boxed or tail else None


class Seat(NamedTuple):
    """This session's place in the roster; `partner` is the member a leader invites."""

    team: str
    role: str
    partner: "PartnerName | None"


class Box(NamedTuple):
    x: int
    y: int
    w: int
    h: int


class InviteRow(NamedTuple):
    """One row of INVITE PLAYERS, as one frame read it."""

    y: float                    # the row's middle, its button's, as a fraction
    online: bool                # under Online Squadron Members
    status: str                 # the status column's words
    button: str                 # INVITE, or CANCEL INVITE once an invite is out
    button_box: CropCoords      # where its button read
    boxed: int                  # squared letters in the name; 0 for a plain name
    name: str                   # what reads after the squares, or the plain name


def session_account(environ=None) -> str:
    """This session's WINGMAN_ACCOUNT; `main` when none is set (`make r1`)."""
    environ = os.environ if environ is None else environ
    return environ.get("WINGMAN_ACCOUNT", "") or MAIN_ACCOUNT


def session_team(environ=None) -> "str | None":
    """The team this session was started for, its WINGMAN_TEAM (D12); None when none is set
    (a plain `make rN`)."""
    environ = os.environ if environ is None else environ
    return environ.get("WINGMAN_TEAM", "") or None


def _roster_seats(section, account: str) -> "list[tuple[str, str]]":
    """Every (team, role) `teams.roster` gives `account`, by the teams' names."""
    return [(name, role) for name, pair in sorted((section.get("roster") or {}).items())
            for role in (LEADER, MEMBER) if (pair or {}).get(role) == account]


def find_seat(section, account: str, team: str, warn: bool = True) -> "Seat | None":
    """`account`'s seat in `team`, by `teams.roster`, or None. An account seated twice in
    the team, or a leader whose member has no name in `teams.names`, gets none."""
    roster = section.get("roster") or {}
    every = _roster_seats(section, account)
    listed = ", ".join(f"{name}'s {role}" for name, role in every)
    seats = [seat for seat in every if seat[0] == team]
    if not seats:
        if warn:
            logger.warning("TEAMS: off — WINGMAN_TEAM is %s, and teams.roster gives %s no seat "
                           "in it (its seats: %s) (ADR 256)", team, account, listed or "none")
        return None
    if len(seats) > 1:
        if warn:
            logger.warning("TEAMS: off — %s has two seats in one team: %s (ADR 256)", account,
                           listed)
        return None
    role = seats[0][1]
    if role == MEMBER:
        return Seat(team, MEMBER, None)
    member = roster[team].get(MEMBER)
    partner = PartnerName.parse(str((section.get("names") or {}).get(member, "")))
    if partner is None and warn:
        logger.warning("TEAMS: off — team %s's member %s has no name in teams.names "
                       "(ADR 256)", team, member)
    return None if partner is None else Seat(team, LEADER, partner)


def session_seat(cfg, live: bool, account: str, quiet: bool = False) -> "Seat | None":
    """The seat this session takes in the team WINGMAN_TEAM names. None without that name:
    a plain `make rN` flies solo and invites nobody (D13). None in a replay or capture run,
    and none until `teams.enabled`, which a seat that would be taken says once."""
    section = cfg.get("teams") or {}
    team = session_team() if live else None
    if team is None:
        if live and not quiet and _roster_seats(section, account):
            logger.info("TEAMS: %s flies solo — this session was not started for a team, as "
                        "`make alpha` starts one (ADR 256 D13)", account)
        return None
    seat = find_seat(section, account, team, warn=not quiet)
    if seat is not None and not bool(section.get("enabled", schema_default("teams.enabled"))):
        if not quiet:
            logger.info("TEAMS: off — teams.enabled is false; this session (%s) would be "
                        "team %s's %s (ADR 256)", account, seat.team, seat.role)
        return None
    return seat


def read_inviter(reader, frame, crop, tail: str) -> "tuple[int, str] | None":
    """The INVITED dialog's sender (D11): (squares, what reads after them) for a boxed
    name, (0, its letters and digits, without the squadron tag) for a plain one; None when
    nothing reads. `tail` is the leader's, which says how many glyphs follow the squares."""
    gray = _crop(frame, crop)
    if gray is None:
        return None
    run = boxed_run(gray)
    if len(run) >= MIN_BOXES:
        return len(run), read_after(reader, gray, run, tail)
    text = " ".join(str(t) for t in reader.readtext(gray, detail=0, paragraph=False, workers=0))
    plain = "".join(c for c in _TAG_RE.sub("", text).upper() if c.isalnum())
    return (0, plain) if plain else None


def is_sender(inviter: "tuple[int, str] | None", leader: PartnerName) -> "bool | None":
    """Whether the sender read as `inviter` is `leader`; None when too little read to say."""
    if inviter is None:
        return None
    boxed, name = inviter
    if boxed >= MIN_BOXES:
        if not leader.boxed:
            return False
        return name == leader.tail if name else None
    if not name:
        return None
    # The whole name: "Dan" inside "Jordan" or "Danger7" is someone else (D12).
    return not leader.boxed and name == leader.tail


class InvitePolicy:
    """D11, which party invites this session accepts. Operator, 2026-12-23: "if either team
    member gets an invite it auto accepts and causing the team to break up".

    - Outside a team, every one or none, as `accept_invite` says (ADR 196).
    - A team's leader accepts none: its member never sends one, and accepting takes the
      leader out of the party it leads.
    - A team's member reads the sender off the dialog (INVITER), by the squares of a boxed
      name or the letters of a plain one. It accepts its leader's invite and rejects one read
      as anyone else's. One it cannot read it rejects once its team is formed, that is, once
      it has accepted an invite with no PLAY read since; before that it accepts, as it always
      did.
    """

    def __init__(self, configured: bool, seat: "Seat | None" = None,
                 leader: "PartnerName | None" = None, clock=time.time):
        self.configured, self.seat, self.leader, self.clock = configured, seat, leader, clock
        self.joined_at: "float | None" = None

    def formed(self, play_seen_within) -> bool:
        """The member's team is formed: it took its leader's invite, and no PLAY has been read
        since (JOIN_GRACE_S after the join, so a frame drawn before the party lobby is not
        read as the party breaking)."""
        if self.joined_at is None:
            return False
        since = self.clock() - (self.joined_at + JOIN_GRACE_S)
        return since < 0 or not play_seen_within(since)

    def decide(self, inviter, formed: bool) -> "tuple[bool, str]":
        """(accept, why) for an invite whose sender read as `inviter`."""
        if self.seat is None:
            return self.configured, "accept_invite"
        if self.seat.role == LEADER:
            return False, "a team's leader takes no invite: its member never sends one"
        sender = None if self.leader is None else is_sender(inviter, self.leader)
        if sender:
            return True, f"its leader {self.leader.name}'s invite"
        if sender is False:
            return False, f"sent by {_described(inviter)}, not its leader {self.leader.name}"
        if formed:
            return False, f"sender {_described(inviter)}, and its team is formed"
        return True, f"sender {_described(inviter)}, and its team is not formed yet"

    def accept(self, analyzer, grab_frame) -> bool:
        """Whether to accept the invite on screen. A member reads its sender off a frame of
        its own (`grab_frame`), on the OCR pool (`analyzer.run_ocr`); each team seat logs the
        answer. A member that accepts its leader's invite is formed from then on."""
        inviter = None
        if (self.seat is not None and self.seat.role == MEMBER and self.leader is not None
                and INVITER in analyzer.crops):
            frame = grab_frame()
            if frame is not None:
                inviter = analyzer.run_ocr(read_inviter, frame, analyzer.crops[INVITER],
                                           self.leader.tail)
        accept, why = self.decide(inviter, self.formed(analyzer.play_seen_within))
        if self.seat is None:
            return accept
        logger.info("TEAM %s: party invite %s — %s (ADR 256)", self.seat.team.upper(),
                    "ACCEPTED" if accept else "REJECTED", why)
        if accept and self.seat.role == MEMBER:
            self.joined_at = self.clock()
        return accept


def _described(inviter) -> str:
    if inviter is None:
        return "unread"
    boxed, name = inviter
    return f"{boxed} squares then {name or 'nothing'}" if boxed else name


def invite_policy(cfg, live: bool, account: "str | None" = None) -> InvitePolicy:
    """This session's invite policy (D11), logged."""
    configured = bool(cfg.get("accept_invite", False))
    seat = session_seat(cfg, live, session_account() if account is None else account,
                        quiet=True)
    if seat is None:
        logger.info("Party invites: %s",
                    "ACCEPT" if configured else "DECLINE (accept_invite=false)")
        return InvitePolicy(configured)
    if seat.role == LEADER:
        logger.info("Party invites: REJECT all — team %s's leader, whatever accept_invite says "
                    "(ADR 256)", seat.team)
        return InvitePolicy(configured, seat)
    section = cfg.get("teams") or {}
    leader_account = ((section.get("roster") or {}).get(seat.team) or {}).get(LEADER)
    leader = PartnerName.parse(str((section.get("names") or {}).get(leader_account, "")))
    if leader is None:
        logger.warning("Party invites: team %s's leader %s has no name in teams.names, so its "
                       "member accepts any invite until its team is formed (ADR 256)",
                       seat.team, leader_account)
    else:
        logger.info("Party invites: team %s's member accepts only its leader %s's, whatever "
                    "accept_invite says (ADR 256)", seat.team, leader.name)
    return InvitePolicy(configured, seat, leader)


def _hollow_squares(gray: np.ndarray) -> "list[Box]":
    """White outlines about as wide as tall, with a hole of half their area or more."""
    _t, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    contours, hierarchy = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    squares = []
    if hierarchy is None:
        return squares
    for i, contour in enumerate(contours):
        if hierarchy[0][i][3] != -1:            # the edge of a hole, not of a shape
            continue
        x, y, w, h = cv2.boundingRect(contour)
        if h < MIN_BOX_PX or not 0.75 <= w / h <= 1.33:
            continue
        hole, child = 0.0, hierarchy[0][i][2]
        while child != -1:
            hole = max(hole, cv2.contourArea(contours[child]))
            child = hierarchy[0][child][0]
        if hole >= 0.45 * w * h:
            squares.append(Box(x, y, w, h))
    return squares


def _inside(box: Box, outer: Box) -> bool:
    return (outer.x < box.x and box.x + box.w < outer.x + outer.w
            and outer.y < box.y and box.y + box.h < outer.y + outer.h)


def boxed_run(gray: np.ndarray) -> "list[Box]":
    """The longest row of hollow squares of one size, left to right, each close
    after the one before: the game's boxed letters. Empty for a plain name."""
    best: list = []
    run: list = []
    for box in sorted(_hollow_squares(gray)):
        if run and _inside(box, run[-1]):
            continue                            # a hollow letter in its square: an O, a D
        if run and not (abs(box.h - run[-1].h) <= 2 and abs(box.y - run[-1].y) <= 2
                        and 0 <= box.x - (run[-1].x + run[-1].w) <= 0.5 * box.h):
            run = []
        run.append(box)
        if len(run) > len(best):
            best = list(run)
    return best


def read_after(reader, gray: np.ndarray, run: "list[Box]", tail: str) -> str:
    """The glyphs right of the run's last square, read alone, upper case: as many
    as `tail` has, digits only when `tail` is digits."""
    last = run[-1]
    x1 = last.x + last.w + 1
    glyphs = gray[max(0, last.y - 1):last.y + last.h + 1,
                  x1:min(gray.shape[1], x1 + int(1.1 * last.h * max(1, len(tail))))]
    if glyphs.size == 0:
        return ""
    big = cv2.resize(glyphs, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
    big = cv2.copyMakeBorder(big, 16, 16, 16, 16, cv2.BORDER_CONSTANT,
                             value=int(np.median(gray)))
    extra = {"allowlist": "0123456789"} if tail.isdigit() else {}
    boxes = reader.readtext(big, detail=1, paragraph=False, workers=0, **extra)
    return "".join(str(text) for _x, text in sorted(
        (min(p[0] for p in box), text) for box, text, _conf in boxes)).upper()


def words(reader, frame, crop) -> "list[tuple[str, float, float, float, float]]":
    """Every box OCR reads in the crop: (text, x1, y1, x2, y2) in frame pixels,
    line by line, each line left to right."""
    gray = _crop(frame, crop)
    if gray is None:
        return []
    h, w = frame.shape[:2]
    factor = max(1.0, 1920.0 / max(1, w))      # _crop's own scale
    left, top = int(crop.x1 * w), int(crop.y1 * h)
    found = []
    for box, text, _conf in reader.readtext(gray, detail=1, paragraph=False, workers=0):
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        found.append((str(text), left + min(xs) / factor, top + min(ys) / factor,
                      left + max(xs) / factor, top + max(ys) / factor))
    lines: list = []
    for word in sorted(found, key=lambda wd: wd[2] + wd[4]):
        middle, height = (word[2] + word[4]) / 2, word[4] - word[2]
        if lines and abs(middle - lines[-1][0]) <= 0.5 * height:
            lines[-1][1].append(word)
        else:
            lines.append((middle, [word]))
    return [word for _middle, line in lines for word in sorted(line, key=lambda wd: wd[1])]


def party_size(reader, frame, crop) -> "int | None":
    """How many are in the party, off the PARTY panel's header (PARTY (2/5)); None
    when no header reads."""
    match = _PARTY_RE.search(" ".join(text.upper() for text, *_ in words(reader, frame, crop)))
    return int(match.group(1)) if match else None


def _row_name(reader, frame, names, found, middle: float, tail: str) -> "tuple[int, str]":
    """(squares, name) for the row whose button's middle is `middle` (pixels): the
    name block runs from 60 px above it to 10 px below, at 1200 px high."""
    h, w = frame.shape[:2]
    y1, y2 = max(0, int(middle - 0.05 * h)), int(middle + 0.008 * h)
    x1, x2 = int(names.x1 * w), int(names.x2 * w)
    gray = cv2.cvtColor(frame[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY) if y2 > y1 and x2 > x1 else None
    if gray is not None and w < 1920:
        gray = cv2.resize(gray, None, fx=1920.0 / w, fy=1920.0 / w, interpolation=cv2.INTER_CUBIC)
    run = boxed_run(gray) if gray is not None else []
    if len(run) >= MIN_BOXES:
        return len(run), read_after(reader, gray, run, tail)
    plain = "".join(text for text, a1, b1, _a2, b2 in found
                    if x1 <= a1 < x2 and y1 <= (b1 + b2) / 2 <= y2)
    return 0, "".join(c for c in plain.upper() if c.isalnum())


def read_rows(reader, frame, crops, tail: str) -> "list[InviteRow]":
    """INVITE PLAYERS' rows off one frame: one for each INVITE or CANCEL INVITE
    button, with the status and the name beside it."""
    h, w = frame.shape[:2]
    found = words(reader, frame, crops[INVITE_LIST])
    heads = {letters(text): (b1 + b2) / 2 for text, _a1, b1, _a2, b2 in found}
    online_y = heads.get("ONLINESQUADRONMEMBERS")
    offline_y = heads.get("OFFLINESQUADRONMEMBERS")
    rows = []
    for text, x1, y1, x2, y2 in found:
        button = letters(text)
        if button not in (INVITE, CANCEL_INVITE) or x1 < 0.7 * w:
            continue
        middle = (y1 + y2) / 2
        status = " ".join(t for t, a1, b1, _a2, b2 in found
                          if 0.55 * w <= a1 < 0.75 * w and abs((b1 + b2) / 2 - middle) <= 0.035 * h)
        online = ((online_y is None or middle > online_y)
                  and (offline_y is None or middle < offline_y))
        boxed, name = _row_name(reader, frame, crops[INVITE_NAMES], found, middle, tail)
        rows.append(InviteRow(middle / h, online, status, button,
                              CropCoords(x1 / w, y1 / h, x2 / w, y2 / h), boxed, name))
    return rows


def matches(row: InviteRow, partner: PartnerName) -> bool:
    """A boxed name: as many squares, and its tail after them. A plain name: within
    the row's, on a row with no squares."""
    if partner.boxed:
        return row.boxed == partner.boxed and row.name == partner.tail
    return row.boxed == 0 and partner.tail in row.name


def describe(row: InviteRow) -> str:
    name = f"{row.boxed} boxed + {row.name!r}" if row.boxed else repr(row.name)
    return (f"{name} {'online' if row.online else 'offline'} status {row.status!r} "
            f"{'CANCEL INVITE' if row.button == CANCEL_INVITE else row.button}")


class InvitesSetting(NamedTuple):
    """ALLOW PARTY INVITES FROM as one frame read it: the choice shown, and its arrows."""

    value: str
    next: CropCoords            # the arrow right of the choice
    previous: CropCoords        # the arrow left of it


def setting_bar(frame, crop) -> "Box | None":
    """ALLOW PARTY INVITES FROM's bar in the crop, in frame pixels, or None: black, with
    the grey of an arrow under the pointer, and 7 to 8.6 times as wide as tall (257 by
    33 px on the 2026-12-23 page, 367 by 47 on the 2026-10-11 one, at 1920 by 1200)."""
    h, w = frame.shape[:2]
    left, top = int(crop.x1 * w), int(crop.y1 * h)
    region = frame[top:int(crop.y2 * h), left:int(crop.x2 * w)].astype(np.int16)
    if region.size == 0:
        return None
    high, low = region.max(axis=2), region.min(axis=2)
    hovered = (low >= 90) & (high <= 140) & (high - low <= 12)     # (113, 115, 115)
    mask = ((high < 30) | hovered).astype(np.uint8) * 255
    rule = max(3, round(0.004 * w))     # closes the 1 px rules between its cells
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE,
                            cv2.getStructuringElement(cv2.MORPH_RECT, (rule, 1)))
    contours, _hierarchy = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    bars = []
    for contour in contours:
        x, y, bw, bh = cv2.boundingRect(contour)
        if (0.015 * h <= bh <= 0.06 * h and 7.0 * bh <= bw <= 8.6 * bh
                and cv2.contourArea(contour) >= 0.9 * bw * bh):
            bars.append(Box(left + x, top + y, bw, bh))
    return min(bars, key=lambda bar: bar.y) if bars else None


def read_invites_setting(reader, frame, crop) -> "InvitesSetting | None":
    """ALLOW PARTY INVITES FROM off one frame: the words between its arrows, each arrow
    a cell about as wide as the bar is tall. None when no bar is found or nothing reads."""
    bar = setting_bar(frame, crop)
    if bar is None:
        return None
    h, w = frame.shape[:2]
    cell = int(round(1.1 * bar.h))

    def span(x1: int, x2: int) -> CropCoords:
        return CropCoords(x1 / w, bar.y / h, x2 / w, (bar.y + bar.h) / h)

    value = crop_text(reader, frame, span(bar.x + cell, bar.x + bar.w - cell))
    if not letters(value):
        return None
    return InvitesSetting(value, span(bar.x + bar.w - cell, bar.x + bar.w),
                          span(bar.x, bar.x + cell))


def same_words(a: str, b: str) -> bool:
    """Two readings of one choice: their letters 80% alike, for a misread letter."""
    return SequenceMatcher(None, letters(a), letters(b)).ratio() >= 0.8


class _Stopped(Exception):
    """The operator stopped wingman or took the lobby, or a stop is pending: leave the
    screen as it is, at once."""


class InvitePlayersTrip:
    """A trip from a solo lobby to INVITE PLAYERS and back by the page's own arrow.

    `grab_frame()` gives a fresh frame or None; `ocr(fn, *args, timeout=)` runs
    `fn(reader, *args)` with an EasyOCR reader and returns its answer, or None (the
    timeout is run_ocr's own unless given); `click(crop_name,
    coords=None)` clicks a crop, or `coords` where OCR found what to click; `stop()`
    is true once wingman must leave. As ADR 166's leaderboard trip."""

    def __init__(self, crops, grab_frame, ocr, click, stop, step_timeout_s: float = 8.0,
                 sleep_fn=time.sleep, clock=time.monotonic):
        self.crops = crops
        self.grab_frame = grab_frame
        self.ocr = ocr
        self.click = click
        self.stop = stop
        self.step_timeout_s = step_timeout_s
        self.sleep_fn = sleep_fn
        self.clock = clock
        self.last_frame = None
        self.setting_frame = None           # the last frame ALLOW PARTY INVITES FROM read on

    def _grab(self):
        if self.stop():
            raise _Stopped
        frame = self.grab_frame()
        if frame is not None:
            self.last_frame = frame
        return frame

    def _shows(self, frame, crop: str, word: str) -> bool:
        return bool(self.ocr(shows, frame, self.crops[crop], word))

    def _in_lobby(self, frame) -> bool:
        return self._shows(frame, PLAY, "PLAY") or self._shows(frame, READY, "READY")

    def _wait_until(self, check, timeout_s: "float | None" = None, poll_s: float = POLL_S) -> bool:
        """True once a fresh frame passes `check`; False when the time runs out."""
        deadline = self.clock() + (self.step_timeout_s if timeout_s is None else timeout_s)
        while True:
            frame = self._grab()
            if frame is not None and check(frame):
                return True
            if self.clock() >= deadline:
                return False
            self.sleep_fn(poll_s)

    def run(self) -> "tuple[str, str]":
        """(outcome, what happened). Never raises for a screen that is not what it
        should be: it goes back to the lobby and says why."""
        try:
            return self._run()
        except _Stopped:
            return STOPPED, "stopped before it was done"

    def _run(self) -> "tuple[str, str]":
        raise NotImplementedError

    def _open(self) -> "tuple[str, str] | None":
        """From a solo lobby to INVITE PLAYERS: None once its title reads, else the
        outcome and why, in the lobby."""
        frame = self._grab()
        if frame is None or not self._shows(frame, PLAY, "PLAY"):
            return FAILED, "the solo lobby is not on screen"
        size = self.ocr(party_size, frame, self.crops[PARTY_PANEL])
        if size is not None and size >= 2:
            return IN_PARTY, f"the party already has {size}"
        entry = self.ocr(word_box, frame, self.crops[PARTY_PANEL], "INVITE TO PARTY")
        if entry is None:
            return FAILED, "no INVITE TO PARTY in the PARTY panel"
        self.click(PARTY_PANEL, entry)
        if not self._wait_until(lambda f: self._shows(f, TITLE, "INVITE PLAYERS")):
            return FAILED, self._back("INVITE PLAYERS did not open")
        return None

    def allow_all_players(self) -> "tuple[bool, str]":
        """ALLOW PARTY INVITES FROM turned to ALL PLAYERS: by its right arrow, then by its
        left one if the right did nothing (the end of a list that does not wrap), at most
        SETTING_CLICKS clicks. Nothing is clicked unless it reads. (Whether it reads ALL
        PLAYERS, what was read.)"""
        setting = self._read_setting()
        if setting is None:
            return False, "ALLOW PARTY INVITES FROM not read"
        seen, arrow, clicks = [setting.value], "next", 0
        while not same_words(setting.value, ALL_PLAYERS) and clicks < SETTING_CLICKS:
            self.click(SETTING, getattr(setting, arrow))
            clicks += 1
            self.sleep_fn(POLL_S)
            moved = self._read_setting(before=setting.value)
            if moved is not None:
                setting = moved
                seen.append(setting.value)
            elif arrow == "next":
                arrow = "previous"
            else:
                break
        allowed = same_words(setting.value, ALL_PLAYERS)
        if not clicks:
            return allowed, f"invites from {setting.value}"
        return allowed, (f"invites from {' > '.join(seen)} in {clicks} arrow click"
                         f"{'s' if clicks > 1 else ''}{'' if allowed else ', not ALL PLAYERS'}")

    def _read_setting(self, before: "str | None" = None) -> "InvitesSetting | None":
        """ALLOW PARTY INVITES FROM off fresh frames once it reads, and reads other than
        `before`, the choice an arrow was clicked from; None after a step's time."""
        read: list = []

        def check(frame) -> bool:
            setting = self.ocr(read_invites_setting, frame, self.crops[SETTING])
            if setting is None or (before is not None and same_words(setting.value, before)):
                return False
            read.append(setting)
            self.setting_frame = frame
            return True

        return read[-1] if self._wait_until(check) else None

    def _back(self, reason: str) -> str:
        """Back to the lobby by INVITE PLAYERS' own arrow; the reason, with
        "NOT back in the lobby" when three tries did not get there."""
        for _attempt in range(3):
            frame = self._grab()
            if frame is None:
                self.sleep_fn(POLL_S)
                continue
            if self._in_lobby(frame):
                return reason
            if self._shows(frame, TITLE, "INVITE PLAYERS"):
                self.click(BACK)
            if self._wait_until(self._in_lobby):
                return reason
        return f"{reason}; NOT back in the lobby"


class InviteNavigation(InvitePlayersTrip):
    """One of the leader's tries: from a solo lobby to INVITE PLAYERS, its own ALLOW
    PARTY INVITES FROM to ALL PLAYERS, the member's INVITE, and back, then the wait for
    the member to join."""

    def __init__(self, crops, grab_frame, ocr, click, stop, partner: PartnerName,
                 join_wait_s: float, step_timeout_s: float = 8.0,
                 sleep_fn=time.sleep, clock=time.monotonic):
        super().__init__(crops, grab_frame, ocr, click, stop, step_timeout_s, sleep_fn, clock)
        self.partner = partner
        self.join_wait_s = join_wait_s
        self.rows_frame = None
        self.rows: list = []
        self.joined_after: "float | None" = None

    def _run(self) -> "tuple[str, str]":
        refused = self._open()
        if refused is not None:
            return refused
        _allowed, setting = self.allow_all_players()
        outcome, why = self._invite()
        why = self._back(f"{setting}; {why}")
        if "NOT back in the lobby" in why:
            return FAILED, why
        if outcome != _INVITED:
            return outcome, why
        return self._wait_for_join(why)

    def _read_partner_rows(self) -> "list[InviteRow]":
        mine: list = []
        for attempt in range(READ_TRIES):
            if attempt:
                self.sleep_fn(POLL_S)
            frame = self._grab()
            if frame is None:
                continue
            self.rows = self.ocr(read_rows, frame, self.crops, self.partner.tail,
                                 timeout=READ_ROWS_TIMEOUT_S) or []
            self.rows_frame = frame
            mine = [row for row in self.rows if matches(row, self.partner)]
            if mine:
                break
        return mine

    def _invite(self) -> "tuple[str, str]":
        name = self.partner.name
        mine = self._read_partner_rows()
        if not mine:
            return NOT_LISTED, f"{name} is not on INVITE PLAYERS ({len(self.rows)} rows read)"
        online = [row for row in mine if row.online]
        if len(online) > 1:
            return FAILED, f"{len(online)} online rows read as {name}"
        row = (online or mine)[0]
        if row.button == CANCEL_INVITE:
            # Its button would withdraw the invite that is out.
            return _INVITED, "an invite to it is still out"
        if not row.online or "OFFLINE" in letters(row.status):
            return OFFLINE, f"{name} is offline"
        # "In Match" is invited all the same: the status lags (Anomaly 031: In Match three
        # minutes after the member was back in its lobby), and a member still flying
        # costs this try no more than its join wait.
        self.click(INVITE_LIST, row.button_box)
        band = CropCoords(0.7, max(0.0, row.y - 0.03), 0.995, min(1.0, row.y + 0.03))
        sent = self._wait_until(lambda f: bool(self.ocr(shows, f, band, "CANCEL INVITE")))
        return _INVITED, "invite sent" if sent else "INVITE clicked; CANCEL INVITE never read"

    def _wait_for_join(self, why: str) -> "tuple[str, str]":
        start = self.clock()

        def joined(frame) -> bool:
            size = self.ocr(party_size, frame, self.crops[PARTY_PANEL])
            return size is not None and size >= 2

        if self._wait_until(joined, timeout_s=self.join_wait_s, poll_s=JOIN_POLL_S):
            self.joined_after = self.clock() - start
            return JOINED, f"{why}; joined after {self.joined_after:.0f}s"
        return NOT_JOINED, f"{why}; not joined in {self.join_wait_s:.0f}s"


class AllowInvitesNavigation(InvitePlayersTrip):
    """The member's visit: from a solo lobby to INVITE PLAYERS, its own ALLOW PARTY
    INVITES FROM to ALL PLAYERS, and back. Set to DON'T ALLOW INVITES, it never gets
    its leader's invite (Anomaly 031)."""

    def _run(self) -> "tuple[str, str]":
        refused = self._open()
        if refused is not None:
            return refused
        allowed, setting = self.allow_all_players()
        why = self._back(setting)
        return (ALLOWED if allowed and "NOT back in the lobby" not in why else FAILED), why


class Team:
    """This session's seat in a team, as a lobby errand (ADR 166's hooks).

    In team mode no seat flies alone (operator, 2026-12-23): either seat holds PLAY
    whenever PLAY shows. A party's lobby shows READY in its place, to the leader and the
    member alike (Anomaly 031, 19:26:13 and 19:26:22), so PLAY on screen means this seat
    is still alone. The hold lets go only when MAX_FAILURES tries or visits in a row have
    failed, or when one found this seat in a party in the last NEW_LOBBY_GAP_S.
    leader: `due()` in any state once `retry_after_s` has passed since its last try
    (main starts a try only from a solo lobby); a try waits for the member to join itself.
    member: `due()` for its visit to ALLOW PARTY INVITES FROM until that reads ALL
    PLAYERS this session, as the leader's tries are.
    A lobby whose PLAY went unread for NEW_LOBBY_GAP_S is a new one.
    no seat (`role` None): never due, never holding."""

    def __init__(self, role: "str | None" = None, name: str = "",
                 retry_after_s: float = 60.0, clock=time.monotonic):
        self.role = role
        self.name = name
        self.tag = f"TEAM {name.upper()}" if name else "TEAMS"
        self.retry_after_s = retry_after_s
        self.clock = clock
        self._active = threading.Event()
        self._next_try = 0.0
        self.failures = 0
        self._asked: "float | None" = None          # PLAY last asked about
        self._party_at: "float | None" = None       # a try or visit last found a party
        self.invites_allowed = False        # member: its setting read ALL PLAYERS this session

    def due(self) -> bool:
        if (self._active.is_set() or self.failures >= MAX_FAILURES
                or self.clock() < self._next_try):
            return False
        return self.role == LEADER or (self.role == MEMBER and not self.invites_allowed)

    def active(self) -> bool:
        return self._active.is_set()

    def holds_play(self) -> bool:
        """The quick-scan's question, asked while PLAY is on screen."""
        if self.role not in (LEADER, MEMBER):
            return False
        alone = self._alone()                       # every ask: the gaps tell the lobbies apart
        return alone or self.active() or self.due()

    def holds_lobby(self) -> bool:
        """True while wingman keeps the lobby on purpose: a try or a visit running, or a
        seat holding PLAY until it is in its party. Asking changes nothing."""
        if self.active():
            return True
        if self.role not in (LEADER, MEMBER) or self._asked is None:
            return False
        return self.clock() - self._asked <= NEW_LOBBY_GAP_S and self._holding()

    def _holding(self) -> bool:
        now = self.clock()
        in_party = self._party_at is not None and now - self._party_at <= NEW_LOBBY_GAP_S
        return self.failures < MAX_FAILURES and not in_party

    def _alone(self) -> bool:
        now = self.clock()
        if (self._asked is None or now - self._asked > NEW_LOBBY_GAP_S) and self._holding():
            logger.info("%s: PLAY held in this lobby until %s (ADR 256)", self.tag,
                        "the member joins" if self.role == LEADER
                        else "the leader's invite is accepted")
        self._asked = now
        return self._holding()

    def _book(self, outcome: str) -> None:
        if outcome == STOPPED:
            return
        if self.role == MEMBER and outcome in (ALLOWED, IN_PARTY):
            self.invites_allowed = True         # in a party, an invite has come through
        if outcome in (JOINED, IN_PARTY):
            self._party_at = self.clock()
        self.failures = self.failures + 1 if outcome == FAILED else 0
        self._next_try = self.clock() + self.retry_after_s
        if self.failures >= MAX_FAILURES:
            logger.warning("%s: %d tries in a row failed — no more %s this session, and "
                           "PLAY is no longer held (ADR 256)", self.tag, self.failures,
                           "invites" if self.role == LEADER else "visits to INVITE PLAYERS")

    def start(self, navigation: InvitePlayersTrip, on_done) -> threading.Thread:
        """Run the try on a thread of its own; `on_done(outcome, why, navigation)` gets
        its answer. Active first, so the PLAY hold never drops between due and run."""
        self._active.set()

        def _run():
            outcome, why = FAILED, "the try raised"
            try:
                outcome, why = navigation.run()
            except Exception:
                logger.exception("%s: the try failed", self.tag)
            finally:
                self._book(outcome)
                self._active.clear()
            on_done(outcome, why, navigation)

        thread = threading.Thread(target=_run, daemon=True, name="team-invite")
        thread.start()
        return thread


def save_png(frame, name: str, directory=CAPTURE_DIR) -> bool:
    """Keep one frame, within the capture budget. False when it was not written.
    Never raises."""
    try:
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        if not capture_budget.admit(path, "Teams capture"):
            return False
        return bool(cv2.imwrite(str(path / f"{name}.png"), frame))
    except Exception as e:
        logger.warning("Teams capture: write failed: %s: %s", type(e).__name__, e)
        return False


def note_try(tag: str, outcome: str, why: str, navigation: InviteNavigation,
             save_frame=None, stamp: "str | None" = None) -> None:
    """Log one try with the rows it read, and keep the frame they came from."""
    rows = "; ".join(describe(row) for row in navigation.rows) or "no rows read"
    level = logging.INFO if outcome in (JOINED, IN_PARTY, STOPPED) else logging.WARNING
    logger.log(level, "%s: %s — %s. Rows: %s (ADR 256)", tag, outcome, why, rows)
    frame = navigation.rows_frame if navigation.rows_frame is not None else navigation.last_frame
    if save_frame and frame is not None:
        save_frame(frame, f"{stamp or time.strftime('%Y%m%d_%H%M%S')}_"
                          f"{tag.split()[-1].lower()}_{outcome.replace(' ', '-')}")


def note_visit(tag: str, outcome: str, why: str, navigation: InvitePlayersTrip,
               save_frame=None, stamp: "str | None" = None) -> None:
    """Log the member's visit to its setting, and keep the frame it last read the
    setting on, or the last one seen."""
    level = logging.INFO if outcome in (ALLOWED, IN_PARTY, STOPPED) else logging.WARNING
    logger.log(level, "%s: %s — %s (ADR 256)", tag, outcome, why)
    frame = (navigation.setting_frame if navigation.setting_frame is not None
             else navigation.last_frame)
    if save_frame and frame is not None and outcome != STOPPED:
        save_frame(frame, f"{stamp or time.strftime('%Y%m%d_%H%M%S')}_"
                          f"{tag.split()[-1].lower()}_setting-{outcome.replace(' ', '-')}")


def build(cfg, crops, grab_frame, ocr, click, stop, live: bool, account: str):
    """ADR 256's errand for this session, and what starts one of its trips: a leader's
    try, or the member's visit to its setting. No seat unless the session was started for
    a team (D13), config.local.yaml seats this account in it and `teams.enabled` is on."""
    section = cfg.get("teams") or {}

    def get(key):
        return section.get(key, schema_default(f"teams.{key}"))

    seat = session_seat(cfg, live, account)
    missing = [c for c in CROPS if c not in crops]
    if seat is not None and missing:
        logger.warning("TEAMS: off — crops not calibrated: %s", ", ".join(missing))
        seat = None
    team = Team(seat and seat.role, seat.team if seat else "", float(get("retry_after_s")))
    join_wait_s, step_s = float(get("join_wait_s")), float(get("step_timeout_s"))
    save_frame = save_png if bool(get("capture")) else None
    if team.role == LEADER:
        logger.info("%s: %s leads — invites %s from each solo lobby, every %.0fs until it "
                    "joins, and never clicks PLAY alone (ADR 256)", team.tag, account,
                    seat.partner.name, team.retry_after_s)
    elif team.role == MEMBER:
        logger.info("%s: %s is the member — allows party invites from ALL PLAYERS, and "
                    "never clicks PLAY alone: it waits in each solo lobby for the leader's "
                    "invite (ADR 256)", team.tag, account)

    def start() -> threading.Thread:
        if team.role == MEMBER:
            logger.info("%s: opening INVITE PLAYERS to allow party invites from ALL PLAYERS "
                        "(ADR 256)", team.tag)
            return team.start(AllowInvitesNavigation(crops, grab_frame, ocr, click, stop, step_s),
                              lambda outcome, why, navigation: note_visit(
                                  team.tag, outcome, why, navigation, save_frame))
        logger.info("%s: opening INVITE PLAYERS to invite %s (ADR 256)", team.tag,
                    seat.partner.name)
        return team.start(InviteNavigation(crops, grab_frame, ocr, click, stop, seat.partner,
                                           join_wait_s, step_s),
                          lambda outcome, why, navigation: note_try(
                              team.tag, outcome, why, navigation, save_frame))

    return team, start
