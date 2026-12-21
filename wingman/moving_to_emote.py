"""ADR 245: the "Moving to" emote when the chase takes a target.

Operator, 2026-12-20: on engaging a target wingman presses `1`, the game's
"Moving to" emote, so the other players know where it is going.

The objective is the pursuit's own goal (`pursuit_goal.goal`, logged as
PURSUITGOAL; operator, 2026-12-20: "in the state machine that is determining
which target we can just put the emote there"): an enemy ("target"), the
"resupply" marker or a "priority" objective (17:18: no emote while it flew to
resupply). A different goal is a new objective, once it has held `dwell_s`:
from 17:19:14 the goal flipped between resupply and target 8 times in 9 s.
While one objective holds, the emote is repeated every `refresh_s` (17:19:08:
one emote at 17:18:43, then 31 s on the same target with none). A new target
is also one the chase steers at after either of these:

- the tracker forgot its last target (`forgot`: its mode went to ACQUIRING)
  since the chase last steered at one, so the lock now is a fresh pick. The
  tracker keeps no identity, so this is as close to "a new enemy" as it gets.
  Over the 19 pursuits of 2026-12-20 15:49-16:23 it made 45 such locks, 2.4 a
  pursuit, a median 7 s after forgetting the last; the 10 s gap alone emoted
  for few of them, so mid-pursuit targets went without an emote;
- `gap_s` with no target steering, which covers the pursuit's first target
  when the tracker was still locked from before;
- the range reader saw the nameplate's range jump to another aircraft's
  (`switches` rose, `target_range.RangeIdentity`, D15): the tracker keeps the
  nameplate nearest its last when the target goes, so at 23:30:40 the chase
  moved from a 5.7 km target to one at 10 km with no lock dropped, and the
  emote came only with the refresh 14 s later.

A lock that flickers inside the tracker's grace is the same target.

A new target makes the emote pending; it is pressed once the target's marker is
within `aim_err` of the crosshair (the larger of the tracker's two normalised
errors). The game pins "Moving To" to an enemy, apparently the one it takes as
aimed at: of 9 held presses on 2026-12-20 (17:02-17:12), 5 put the bubble
160-175 px straight above wingman's target, and in the 4 that did not,
wingman's target was at the bottom edge, over 490 px below the crosshair, at the
press. `cooldown_s` is the least time between two emotes, so the team chat does
not fill up; a pending emote waits it out.

`note` decides and does no I/O. `tick` is the controller's hook: it calls the
`press` callable the controller gives, and logs. The controller's press starts
`hold_and_check` on a thread of its own: the key is held for `hold_s` through
the Actuator (so a takeover vetoes it). `check_after_s` later the screen is
grabbed and searched for the bubble (`emote_bubble.py`); with none, the key is
pressed again, up to `retries` times (operator, 2026-12-20: "if no moving to
alert was detected issue it again"). It lives here rather than in the
controller to keep `Controller` inside its size ratchet (ADR 229).
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

import cv2

from . import capture_budget
from .config_schema import schema_default
from .emote_bubble import find_moving_to_bubble
from .suppressed import log_suppressed

logger = logging.getLogger(__name__)


class MovingToEmote:
    def __init__(self, enabled: bool, gap_s: float, cooldown_s: float,
                 press: "Callable[[], None] | None" = None,
                 hold_s: float = 0.15, check_after_s: float = 0.0, retries: int = 0,
                 aim_err: float = 0.0, dwell_s: float = 0.0, refresh_s: float = 0.0) -> None:
        if min(gap_s, cooldown_s, hold_s, check_after_s, retries, aim_err,
               dwell_s, refresh_s) < 0:
            raise ValueError("gap_s, cooldown_s, hold_s, check_after_s, retries, aim_err, "
                             "dwell_s and refresh_s must not be negative")
        self.enabled = bool(enabled)
        self.gap_s = float(gap_s)
        self.cooldown_s = float(cooldown_s)
        self.hold_s = float(hold_s)
        self.check_after_s = float(check_after_s)
        self.retries = int(retries)
        self.aim_err = float(aim_err)   # 0: press at once, wherever the target is
        self.dwell_s = float(dwell_s)   # a new objective holds this long first
        self.refresh_s = float(refresh_s)   # 0: once per objective
        self._press = press
        self._last_target_ts: "float | None" = None
        self._last_kind: "str | None" = None   # the objective the chase last steered at
        self._emoted_kind: "str | None" = None  # the objective last marked
        self._last_emote_ts: "float | None" = None
        self._forgot = False   # the tracker forgot its target since the last steering at one
        self._switches: "int | None" = None   # the range reader's switch count last seen
        self.switched = False  # the last emote was for a switch the range reader saw
        self._switch_seen = False   # a switch since the last steering at a target
        self._pending_switched = False   # the pending emote is for such a switch
        self._pending = False  # a new target is waiting for the crosshair or the cooldown
        self._pending_since = 0.0
        self._refreshing = False  # the pending emote repeats one, rather than a new objective
        self.count = 0
        self.last_aim: "float | None" = None   # the aim error of the last emote

    @classmethod
    def from_pursuit_mode(cls, pursuit_mode: dict,
                          press: "Callable[[], None] | None" = None) -> "MovingToEmote":
        """From config.yaml's `pursuit_mode` block; missing keys take the schema's defaults."""
        block = pursuit_mode.get("moving_to_emote") or {}

        def get(key):
            return block.get(key, schema_default("pursuit_mode.moving_to_emote." + key))
        return cls(bool(get("enabled")), get("gap_s"), get("cooldown_s"), press,
                   get("hold_s"), get("check_after_s"), get("retries"), get("aim_err"),
                   get("dwell_s"), get("refresh_s"))

    def note(self, engaging: "bool | str | None", now: float, forgot: bool = False,
             aim: "float | None" = None, switches: "int | None" = None) -> bool:
        """One pursuit cycle. ``engaging``: the kind of objective the chase steers
        at ("target", "resupply marker", ...), or None/False for none; True is a
        target. ``forgot``: the tracker has no target in memory this cycle.
        ``aim``: how far the objective is from the crosshair, the larger of the
        two normalised errors, or None when unknown. ``switches``: the range
        reader's count of switches to another aircraft (D15), or None.

        True when the emote is due now; the caller presses it."""
        kind = "target" if engaging is True else (engaging or None)
        if forgot:
            self._forgot = True
        if switches is not None:
            if self._switches is not None and switches > self._switches:
                self._forgot = self._switch_seen = True
            self._switches = switches
        if kind is None:
            return False
        # A change of goal is new against the objective last marked, not the one
        # last chased: a target spell too short to be marked, between two of a
        # resupply run, must not mark the run again (18:22:03-18:22:14).
        changed = kind != self._last_kind
        new = ((self._forgot and kind == "target") or self._last_target_ts is None
               or now - self._last_target_ts >= self.gap_s
               or (changed and kind != self._emoted_kind))
        if changed and not new:
            self._pending = False   # back on the marked objective: the spell's emote lapses
        if self.enabled and new:
            self._pending_switched = self._switch_seen and kind == "target"
        if kind == "target":
            self._forgot = self._switch_seen = False
        self._last_kind = kind
        self._last_target_ts = now
        if self.enabled and new:
            self._pending, self._pending_since, self._refreshing = True, now, False
        elif (self.enabled and not self._pending and self.refresh_s > 0
              and self._last_emote_ts is not None
              and now - self._last_emote_ts >= self.refresh_s):
            self._pending, self._pending_since, self._refreshing = True, now, True
        if not self._pending or now - self._pending_since < self.dwell_s:
            return False
        if self.aim_err > 0 and (aim is None or aim > self.aim_err):
            return False
        if (self._last_emote_ts is not None
                and now - self._last_emote_ts < self.cooldown_s):
            return False
        self._pending = False
        self._last_emote_ts = now
        self._emoted_kind = kind
        self.switched = self._pending_switched and not self._refreshing
        self.last_aim = aim
        self.count += 1
        return True

    def tick(self, engaging: "bool | str | None", now: float, forgot: bool = False,
             aim: "float | None" = None, switches: "int | None" = None) -> None:
        """The controller's hook, every pursuit cycle: press the emote when due.
        A failed press is logged once and must not cost the steering cycle."""
        try:
            if not self.note(engaging, now, forgot, aim, switches):
                return
            if self._press is not None:
                self._press()
            logger.info("EMOTE: 'Moving to' — the chase %s %s, %s off the "
                        "crosshair (ADR 245, #%d)",
                        "is still on the" if self._refreshing
                        else "switched to another" if self.switched
                        else "took the", self._last_kind,
                        "-" if aim is None else "%.2f" % aim, self.count)
        except Exception as exc:
            log_suppressed(logger, "moving_to_emote", exc)


def _hold(press: "Callable[[], bool]", release: "Callable[[], None]",
          hold_s: float) -> "bool | None":
    """Press, hold ``hold_s``, release. False when the press was refused (a
    takeover), and then nothing is released; a press that raised is released
    all the same, and None is returned."""
    pressed = None
    try:
        pressed = press()
        if pressed:
            time.sleep(hold_s)
    finally:
        if pressed is not False:
            release()
    return pressed


def hold_and_check(press: "Callable[[], bool]", release: "Callable[[], None]",
                   hold_s: float, grab: "Callable[[], object] | None" = None,
                   check_after_s: float = 0.0, retries: int = 0,
                   find: "Callable[[object], tuple | None]" = find_moving_to_bubble,
                   out_dir: "str | Path" = "tests/test-output") -> None:
    """The emote press's own thread, so the steering cycle does not wait.

    Holds the key for ``hold_s``: a 50 ms tap can reach the game as a press
    and a release inside one frame, and the game then never sees the key down
    (2026-12-20: the operator saw some emotes and not others; held, 11 of 11
    showed). With ``grab`` and a ``check_after_s`` above 0, the screen is
    searched for the bubble that long after the press. With none, the picture
    is saved as ``emote_none_<press time>.png`` and the key is pressed again,
    up to ``retries`` times. A refused press ends it. Never raises."""
    try:
        for attempt in range(1, retries + 2):
            started = time.monotonic()
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
            if not _hold(press, release, hold_s):
                return
            if grab is None or check_after_s <= 0:
                return
            time.sleep(max(0.0, check_after_s - (time.monotonic() - started)))
            frame = grab()
            if frame is None:
                return
            box = find(frame)
            if box is not None:
                x, y, w, h = box
                logger.info("EMOTE: bubble at (%d, %d) %.1fs after press %d",
                            x + w // 2, y + h, check_after_s, attempt)
                return
            _save_miss(frame, stamp, out_dir)
            if attempt <= retries:
                logger.warning("EMOTE: no bubble %.1fs after press %d — pressing again",
                               check_after_s, attempt)
            else:
                logger.warning("EMOTE: no bubble after %d press(es) — giving up", attempt)
    except Exception as exc:
        log_suppressed(logger, "moving_to_emote_hold", exc)


def _save_miss(frame, stamp: str, out_dir: "str | Path") -> None:
    """The picture with no bubble, for diagnosis. Within the capture budget."""
    out = Path(out_dir)
    if not capture_budget.admit(out, "Emote miss", patterns="emote_*.png"):
        return
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"emote_none_{stamp}.png"
    cv2.imwrite(str(path), frame)
    logger.info("EMOTE: saved the picture with no bubble: %s", path)
