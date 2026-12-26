"""The long-range weapon switch (ADR 246).

Operator, 2026-12-20: "wingman should track if its using short or long range
weapons and auto switch to long range weapon if target is more than 2km away".

`weapon.classes` gives each class a `range` (radar: long; heat-seeking and
rockets: short), and the selected weapon is read by name (ADR 180). The jet
carries two racks and SWITCH_WEAPON toggles between them; the HUD names only the
selected one. So the other rack is known only from an earlier read of it, and
this module remembers, per jet, which weapon each rack held when last read.

In a pursuit, each engage cycle (`tick`), it asks for one press of
SWITCH_WEAPON when all of these hold:

- the selected weapon, read at least `settle_s` after the last switch, is short
  range and its count is above zero;
- the target's range, read off its nameplate (target_range.py, the gun gate's
  reading), is `min_km` or more on `confirm_reads` readings in a row;
- the other rack was last read holding a long-range weapon on this jet, and is
  not known to be empty.

A rack is known empty when the pursuit switched away from it on its zero, when
the pursuit started on the secondary (whatever selected the secondary did so
because the primary ran out), and when a range switch onto it read zero
`empty_reads` cycles in a row with no count above zero first; that last case
switches straight back. A confirmed rearm clears them all.

Nothing switches back to the short-range weapon when the target closes: the
operator asked for the switch to long range only.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from .config_schema import schema_default
from .suppressed import log_suppressed

logger = logging.getLogger(__name__)

PRIMARY, SECONDARY = 0, 1
RACK_NAMES = ("primary", "secondary")
LONG, SHORT = "long", "short"


@dataclass(frozen=True)
class LongRangeConfig:
    enabled: bool
    min_km: float
    confirm_reads: int
    settle_s: float
    empty_reads: int

    @classmethod
    def from_weapon(cls, w_cfg: "dict | None") -> "LongRangeConfig":
        """`long_range_switch` from the config's `weapon` block, each key
        defaulting to the schema's one default (CR-018-16). `weapon.enabled:
        false` turns it off with the weapon-name read it needs."""
        w_cfg = w_cfg or {}
        sw = w_cfg.get("long_range_switch") or {}

        def get(key):
            value = sw.get(key)
            return schema_default(f"weapon.long_range_switch.{key}") if value is None else value

        on = bool(get("enabled")) and bool(w_cfg.get("enabled", schema_default("weapon.enabled")))
        return cls(on, float(get("min_km")), max(1, int(get("confirm_reads"))),
                   float(get("settle_s")), max(1, int(get("empty_reads"))))


@dataclass(frozen=True)
class _Rack:
    name: str
    reach: str


class WeaponRangeSwitch:
    """Remembers each jet's racks and decides the range switch; one per session.
    Called from the pursuit's thread only."""

    def __init__(self, cfg: LongRangeConfig, clock=time.monotonic) -> None:
        self._cfg = cfg
        self._clock = clock
        self._loadout: "dict[str | None, dict[int, _Rack]]" = {}
        self._selected: "tuple | None" = None      # (jet, rack, reach) last logged
        self._pursuit = None
        self._begin(None, PRIMARY, 0.0)

    @classmethod
    def from_weapon(cls, w_cfg: "dict | None") -> "WeaponRangeSwitch":
        return cls(LongRangeConfig.from_weapon(w_cfg))

    @property
    def enabled(self) -> bool:
        return self._cfg.enabled

    def rack(self, jet: "str | None", rack: int) -> "_Rack | None":
        """The weapon `rack` was last read holding on `jet`, if any."""
        return self._loadout.get(jet, {}).get(rack)

    def empty_racks(self) -> "frozenset[int]":
        return frozenset(self._empty)

    # -- the pursuit's call -------------------------------------------------

    def tick(self, ctrl, pursuit, rack: int, ammo, priority, emptied: bool) -> "str | None":
        """One engage cycle of the pursuit `pursuit` (any value that changes
        between pursuits), on `rack`, with the selected rack's `ammo` and the
        MissileUrgency snapshot `priority`. `emptied` is the pursuit's own
        decision to switch away from an empty rack this cycle.

        Returns why to press SWITCH_WEAPON, or None. The caller presses it when
        this returns a reason (and when `emptied`), so a reason is recorded here
        as a switch. Its failure presses nothing."""
        if not self._cfg.enabled:
            return None
        try:
            analyzer = ctrl._analyzer
            weapon = analyzer.selected_weapon() if analyzer is not None else None
            reader = ctrl._target_range
            reading = (reader.latest(ctrl._gun_cluster, ctrl._gun_range_max_age_s)
                       if reader is not None else None)
            return self.step(pursuit=pursuit, jet=ctrl._jet_on_record(), rack=rack,
                             weapon=weapon, reading=reading, ammo=ammo,
                             priority=priority, emptied=emptied)
        except Exception as exc:
            log_suppressed(logger, "weapon_range", exc)
            return None

    def step(self, *, pursuit, jet, rack: int, weapon, reading, ammo, priority,
             emptied: bool, now: "float | None" = None) -> "str | None":
        """`tick` on plain values. `weapon` is a weapon_name.SelectedWeapon or
        None, `reading` a target_range.RangeReading or None."""
        now = self._clock() if now is None else now
        if pursuit != self._pursuit:
            self._begin(pursuit, rack, now)
        if priority is not None and getattr(priority, "rearmed", False) and self._empty:
            logger.info("WEAPONRANGE: rearm confirmed, no rack is known empty")
            self._empty.clear()
        if emptied:
            self._mark_empty(rack, "it ran out")
            self._switched(now, None)
            return None
        self._learn(jet, rack, weapon)
        undo = self._check_own_switch(rack, weapon, ammo, now)
        if undo is not None:
            return undo
        self._count_far(reading)
        return self._far_switch(jet, rack, weapon, reading, ammo, priority, now)

    # -- internals -----------------------------------------------------------

    def _begin(self, pursuit, rack: int, now: float) -> None:
        self._pursuit = pursuit
        self._empty: "set[int]" = {PRIMARY} if rack == SECONDARY else set()
        self._failed = False
        self._blocked_logged = False
        self._switched(now, None)

    def _switched(self, now: float, to: "int | None") -> None:
        """A switch was pressed at `now`; `to` is the rack a range switch went
        to (its count is watched), None for any other switch."""
        self._last_switch = now
        self._own = to
        self._own_positive = False
        self._own_zero_run = 0
        self._own_name_checked = to is None
        self._far = 0
        self._range_ts = None

    def _mark_empty(self, rack: int, why: str) -> None:
        if rack not in self._empty:
            self._empty.add(rack)
            logger.info("WEAPONRANGE: the %s rack is empty (%s) until a rearm",
                        RACK_NAMES[rack], why)

    def _settled(self, weapon) -> bool:
        """The read names the rack selected now: taken settle_s after the last
        switch, so not the rack before it."""
        return (weapon is not None
                and getattr(weapon, "ts", 0.0) >= self._last_switch + self._cfg.settle_s)

    def _learn(self, jet, rack: int, weapon) -> None:
        if not self._settled(weapon) or getattr(weapon, "reach", None) not in (LONG, SHORT):
            return
        racks = self._loadout.setdefault(jet, {})
        racks[rack] = _Rack(weapon.name, weapon.reach)
        key = (jet, rack, weapon.reach)
        if key != self._selected:
            self._selected = key
            logger.info("WEAPONRANGE: using the %s-range %s (%s rack, %s)", weapon.reach,
                        weapon.name, RACK_NAMES[rack], jet or "jet not read")

    def _check_own_switch(self, rack: int, weapon, ammo, now: float) -> "str | None":
        """After a range switch: back to the short-range rack when the new one
        reads zero with no count first, and no more range switches in this
        pursuit when its name reads short range."""
        if self._own is None or rack != self._own:
            return None
        if not self._own_name_checked and self._settled(weapon) and weapon.reach in (LONG, SHORT):
            self._own_name_checked = True
            if weapon.reach != LONG:
                self._failed = True
                logger.warning("WEAPONRANGE: after the range switch the %s rack holds the "
                               "short-range %s; no more range switches in this pursuit",
                               RACK_NAMES[rack], weapon.name)
        if self._own_positive or ammo is None:
            return None
        if ammo > 0:
            self._own_positive = True
            return None
        self._own_zero_run += 1
        if self._own_zero_run < self._cfg.empty_reads:
            return None
        self._mark_empty(rack, "it read 0 after the range switch")
        self._switched(now, None)
        return ("the long-range %s rack read 0 after the range switch (%d reads)"
                % (RACK_NAMES[rack], self._cfg.empty_reads))

    def _count_far(self, reading) -> None:
        """Readings in a row at min_km or more. No reading (a stale one, or the
        target lost) starts the count again."""
        if reading is None or getattr(reading, "km", None) is None:
            self._far = 0
            self._range_ts = None
            return
        if reading.ts == self._range_ts:
            return                          # the same reading asked for again
        self._range_ts = reading.ts
        self._far = self._far + 1 if reading.km >= self._cfg.min_km else 0

    def _far_switch(self, jet, rack, weapon, reading, ammo, priority, now) -> "str | None":
        if self._failed or self._own is not None or self._far < self._cfg.confirm_reads:
            return None
        if getattr(priority, "empty", False):
            return None                     # every rack empty: nothing to choose
        if not self._settled(weapon) or weapon.reach != SHORT:
            return None
        if ammo is None or ammo <= 0:
            return None                     # an empty short rack is the empty rule's
        other = 1 - rack
        held = self.rack(jet, other)
        if held is None or held.reach != LONG or other in self._empty:
            if not self._blocked_logged:
                self._blocked_logged = True
                logger.info("WEAPONRANGE: target at %.1f km on the short-range %s; no switch, "
                            "the %s rack is %s", reading.km, weapon.name, RACK_NAMES[other],
                            "not read yet on this jet" if held is None
                            else "short range too" if held.reach != LONG
                            else "empty until a rearm")
            return None
        self._switched(now, other)
        return ("target at %.1f km on the short-range %s; the %s rack holds the long-range %s"
                % (reading.km, weapon.name, RACK_NAMES[other], held.name))
