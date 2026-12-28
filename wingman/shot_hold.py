"""How long `q` stays down for an ability held through a missile shot (ADR 276), and how
many missiles go in one hold (ADR 277).

Operator, 2026-12-28 (the YF-23): "hold 'q' down because we've engaged a target,
wingman detects missile ammo decreased by 1 and since target is 1km away 'q' is held
down for 1 second, but if target is 3km away 'q' should be held down for 3 seconds and
release". And, once the rack was seen to empty in one hold: "limit it to 3 missiles per
hold if enemy health is 100% and 2 missiles if health is 50%".

`ShotHold` decides when to let go, and whether `f` may go out meanwhile. It has no I/O and
takes the clock as an argument; `special_weapon.special_hold_plan` feeds it from the
pursuit and the analyzer.
"""

from __future__ import annotations

import logging
import threading

logger = logging.getLogger(__name__)

# One read of the count can come after two shots (reads are 1.5 s apart and missiles went
# 1.4 s apart at 02:48:57 on 2026-12-28), never after more. A larger drop is a misread
# (2 -> 22 -> 2 at 02:58:23) or the other rack's count (6 -> 2). A pursuit leaves a rack
# when it reads 0, so the next one's count goes up, and a takeover ends the hold.
_MAX_SHOTS_A_READ = 2

# ADR 277: `f` is tapped twice a second and the count is read every 1.5 s, so a missile may
# be gone and not counted yet. With `q` held, missiles leave 1.0 to 1.2 s apart (the panel
# in the black-box pictures of 03:07:18 and 03:09:05), so taps inside _LAUNCH_GAP_S let go
# one at most.
_LAUNCH_GAP_S = 0.7
# How old the panel is when its count is noted, with a tap's way to the launch: a read took
# 0.47 s, 0.86 s at its 99th percentile, over the session of 03:07.
_READ_AGE_S = 1.2
# A hold nobody has looked at for this long is over: it limits nothing.
_OVER_S = 0.5
# At or under this health a target gets the half-health limit. A half-full bar measures
# 0.50 to 0.54, its ticks and border included.
_HALF_HEALTH = 0.55


class ShotHold:
    """`observe(now, tracked, km, missiles, ...)`, several times a second while `q` is
    down: the reason to let go, or None. `may_fire(now)`, before each tap of `f`.

    - Before a shot `q` stays down while the pursuit tracks a target, through
      `target_memory_s` without one, and for at most `wait_max_s`.
    - A shot is the missile count falling by one or two. It starts the countdown:
      `s_per_km` seconds for each km the target was last read at, or `unread_km` km when
      no range was read in the last `target_memory_s`.
    - The countdown runs with the target out of view too: the missile is still flying.
      Another shot during it runs its own, and `q` goes up after the later of the two.
    - At most `shots` missiles go in the hold, or `shots_half` when the target's health was
      last read at half or less before the first of them. Unread health is full health.
      Every _LAUNCH_GAP_S of taps the count cannot show yet is taken as a missile gone, so
      the last one waits for the count and none goes over."""

    def __init__(self, now: float, *, s_per_km: float, target_memory_s: float,
                 unread_km: float, wait_max_s: float, shots: "int | None" = None,
                 shots_half: "int | None" = None):
        self._s_per_km = float(s_per_km)
        self._memory_s = float(target_memory_s)
        self._unread_km = float(unread_km)
        self._wait_max_s = float(wait_max_s)
        self._started = self._tracked_at = float(now)
        self._km = None                 # (km, when it was seen)
        self._count = None              # the missile count at the last look
        self._release_at = None
        self._reason = ""
        self._lock = threading.Lock()   # observe on the hold's thread, may_fire on the pursuit's
        self._limit = shots
        self._shots_half = shots_half
        self._health = None             # (health, when it was seen), until the first shot
        self._gone = 0
        self._looked_at = float(now)
        self._read_seq = None
        self._taps = []                 # [first, last] tap of each uncounted _LAUNCH_GAP_S
        self._said = False

    def observe(self, now: float, *, tracked: bool, km: "float | None",
                missiles: "int | None", health: "float | None" = None,
                read_seq: "int | None" = None) -> "str | None":
        with self._lock:
            self._looked_at = now
            if self._gone == 0:         # the target's health before the first shot
                if health is not None:
                    self._health = (float(health), now)
                elif self._health is not None and now - self._health[1] > self._memory_s:
                    self._health = None
            fired = self._fired(missiles)
            self._gone += fired
            if read_seq != self._read_seq:      # these taps are in the count now
                self._read_seq = read_seq
                self._taps = [t for t in self._taps if t[1] > now - _READ_AGE_S]
        if tracked:
            self._tracked_at = now
        if km is not None:
            self._km = (float(km), now)
        if fired:
            self._start_countdown(now, missiles)
        if self._release_at is not None:
            return self._reason if now >= self._release_at else None
        if now - self._tracked_at > self._memory_s:
            return "target lost, no shot"
        if now - self._started >= self._wait_max_s:
            return f"no shot in {self._wait_max_s:g} s"
        return None

    def may_fire(self, now: float) -> bool:
        """Whether a tap of `f` now can only let go a missile inside the limit; a True
        counts the tap."""
        with self._lock:
            limit, why = self._shots_allowed()
            if limit is None or now - self._looked_at > _OVER_S:
                return True
            if self._taps and now - self._taps[-1][0] < _LAUNCH_GAP_S:
                self._taps[-1][1] = now
                return True
            if self._gone + len(self._taps) < limit:
                self._taps.append([now, now])
                return True
            if self._gone < limit or self._said:
                return False
            self._said = True
        logger.info("Special weapon: %d missiles gone at a target with %s, no more this hold",
                    self._gone, why)
        return False

    def _shots_allowed(self) -> "tuple[int | None, str]":
        if self._health is None:
            return self._limit, "health unread"
        health = self._health[0]
        half = self._shots_half is not None and health <= _HALF_HEALTH
        return self._shots_half if half else self._limit, f"{health:.0%} health"

    def _fired(self, missiles: "int | None") -> int:
        was, self._count = self._count, missiles
        if was is None or missiles is None:
            return 0                    # the first look, or the respawn screen
        # Reads can fail for a while ("1" at 03:07:21): then as many as were tapped for.
        most = max(_MAX_SHOTS_A_READ, len(self._taps))
        return was - missiles if 1 <= was - missiles <= most else 0

    def _start_countdown(self, now: float, missiles: int) -> None:
        km, note = self._unread_km, " (range unread)"
        if self._km is not None and now - self._km[1] <= self._memory_s:
            km, note = self._km[0], ""
        hold_s = km * self._s_per_km
        logger.info("Special weapon: missile fired (%d left) at %.1f km%s, q up in %.1f s",
                    missiles, km, note, hold_s)
        if self._release_at is None or now + hold_s >= self._release_at:
            self._release_at = now + hold_s
            self._reason = f"{hold_s:.1f} s after a shot at {km:.1f} km{note}"
