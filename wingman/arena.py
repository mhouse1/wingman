"""ADR 266: where the aircraft is in the arena, the turn back from its edge, and the way to
its centre.

The arena is a circle about the map's centre, (0, 0). Its edge is the orange arc on the
minimap; past it the game counts down from 10. Each map's radius is
`terrain_service.maps.<name>.arena_radius_m` (Anomaly 032).

- `ArenaGuide.look` is where the aircraft is now, from ADR 240's state on every picture. None
  where it is not known: no map data, no fix for some seconds, respawning.
- `EdgeTurn` says when to turn back from the edge, to which side, and when the turn is done.
  The chase and the tree each have one.
- `CentreSteer` is the bank that points the aircraft at the centre, for whoever has nothing
  else to fly at.

The turn is the bank key alone. Held for 2 s or more it turned the aircraft at 27 to 31 deg/s
and the wrong way 2 to 13% of the time; a bank and pull turned it at 12 to 15 deg/s and the
wrong way 18 to 24% of the time, because a pull can take the nose over the vertical.

Nothing here presses a key or starts a thread.
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass

from .config_schema import schema_default
from .map_steer import MapPointSteer

logger = logging.getLogger(__name__)

_SECTION = "pursuit_mode.arena."
_SETTINGS = ("edge_turn_s", "edge_release_deg", "edge_max_s", "centre_beyond_m",
             "centre_off_deg", "centre_on_deg")
# The time to the edge is reckoned at this speed at least: a slow aircraft picks up speed.
MIN_SPEED_MPS = 150.0
# A turn nobody has asked about for this long was another life's, or another pilot's. The
# tree asks once a tick (1.5 s, up to 3 s under load).
FORGET_S = 4.0
# After a turn that never came round, the next one waits this long.
REST_S = 5.0


@dataclass(frozen=True)
class ArenaView:
    """The aircraft in the arena, at one moment."""

    x: float
    z: float
    heading_deg: float
    radius_m: float
    centre_m: float      # to the centre
    off_deg: float       # the centre's bearing from the track; positive is to the right
    edge_s: float        # to the edge along the track; 0 outside
    fix_t: float         # when the position behind it was read


def seconds_to_edge(x: float, z: float, heading_deg: float, speed_mps: float,
                    radius_m: float) -> float:
    """Straight ahead from (x, z) to the circle; 0 on it or outside."""
    room = radius_m ** 2 - x * x - z * z
    if room <= 0:
        return 0.0
    out = x * math.sin(math.radians(heading_deg)) + z * math.cos(math.radians(heading_deg))
    return (math.sqrt(out * out + room) - out) / max(speed_mps, MIN_SPEED_MPS)


class ArenaGuide:
    """Where the aircraft is in the arena, and the settings of the turns. `look` runs on the
    pursuit's thread in a chase and on the main loop outside one."""

    def __init__(self, enabled: bool, **settings) -> None:
        self.enabled = bool(enabled)
        for key in _SETTINGS:
            setattr(self, key, float(settings.get(key, schema_default(_SECTION + key))))
        self._monitor = None
        self._radii: "dict[str, float]" = {}
        self._out_since: "float | None" = None
        self._out_fix: "float | None" = None
        self._out_last = 0.0
        self.crossings = 0
        self.turns = {"edge": 0, "gave up": 0}

    @classmethod
    def from_config(cls, cfg: "dict | None") -> "ArenaGuide":
        """From `pursuit_mode.arena`."""
        cfg = dict(cfg or {})
        return cls(cfg.pop("enabled", schema_default(_SECTION + "enabled")), **cfg)

    @classmethod
    def of(cls, ctrl) -> "ArenaGuide":
        """The controller's guide, or one that knows nothing where it has none."""
        arena = getattr(ctrl, "arena", None)
        return arena if isinstance(arena, cls) else cls(False)

    def follow(self, monitor, maps: "dict | None") -> None:
        """Take the position from `monitor` (ADR 240's FlightStateMonitor, or None) and the
        radii from `terrain_service.maps`."""
        self._radii = {name: float(entry["arena_radius_m"]) for name, entry in (maps or {}).items()
                       if (entry or {}).get("arena_radius_m")}
        self._monitor = monitor if self.enabled else None
        if self._monitor is not None:
            logger.info("ARENA: on, the edge known on %d maps; turning back %.0f s from it (ADR 266)",
                        len(self._radii), self.edge_turn_s)

    def look(self) -> "ArenaView | None":
        monitor = self._monitor
        radius = None if monitor is None else self._radii.get(monitor.map_name)
        state = None if radius is None else monitor.current()
        if state is None:
            return None
        centre_m = math.hypot(state.x, state.z)
        bearing = math.degrees(math.atan2(-state.x, -state.z))
        view = ArenaView(
            state.x, state.z, state.heading_deg, radius, centre_m,
            (bearing - state.heading_deg + 180.0) % 360.0 - 180.0,
            seconds_to_edge(state.x, state.z, state.heading_deg, state.ground_speed_mps, radius),
            state.t - state.fix_age_s)
        self._count(view, state.t)
        return view

    def _count(self, view: ArenaView, now: float) -> None:
        """Log each crossing. It takes two fixes outside: one alone can be a false match."""
        if view.centre_m <= view.radius_m:
            if self._out_since is not None:
                if now - self._out_last <= FORGET_S:
                    logger.info("ARENA: back inside after %.0f s", now - self._out_since)
                self._out_since = None
            self._out_fix = None
            return
        self._out_last = now
        if self._out_since is None and self._out_fix is not None and view.fix_t > self._out_fix + 0.1:
            self._out_since = now
            self.crossings += 1
            logger.warning("ARENA: crossed the edge, %.0f m outside at %.0f,%.0f heading %.0f, the "
                           "centre %+.0f deg off (crossing %d this session)",
                           view.centre_m - view.radius_m, view.x, view.z, view.heading_deg,
                           view.off_deg, self.crossings)
        if self._out_fix is None:
            self._out_fix = view.fix_t

    def summary_lines(self) -> "list[str]":
        """The shutdown line."""
        if self._monitor is None:
            return []
        return [f"ARENA: {self.crossings} crossings; {self.turns['edge']} turns back from the edge, "
                f"{self.turns['gave up']} given up"]


class EdgeTurn:
    """The turn back from the edge. It starts `edge_turn_s` before the aircraft would cross on
    the track it flies, and ends with the centre within `edge_release_deg` of the nose. A
    position lost in the turn keeps it going: straight on is the edge."""

    def __init__(self, guide: ArenaGuide, clock=time.monotonic) -> None:
        self._guide = guide
        self._clock = clock
        self._steer = MapPointSteer(deadzone_deg=0.0)
        self._asked = -math.inf
        self._since = 0.0
        self._rest_until = -math.inf
        self.banking: "str | None" = None     # "left" or "right" while the turn is on

    def verdict(self) -> "bool | None":
        """True: turn, to `banking`. False: no turn needed. None: the position is not known."""
        now = self._clock()
        if now - self._asked > FORGET_S:
            self.banking = None
        self._asked = now
        view = self._guide.look()
        if self.banking is None:
            if view is None:
                return None
            if (view.edge_s >= self._guide.edge_turn_s or now < self._rest_until
                    or abs(view.off_deg) <= self._guide.edge_release_deg):
                return False
            self._steer.reset()
            self._since = now
            self.banking = self._side(view)
            self._guide.turns["edge"] += 1
            logger.info("ARENA: the edge in %.1f s, %.0f m from the centre, banking %s toward it "
                        "(%+.0f deg off, ADR 266)", view.edge_s, view.centre_m, self.banking,
                        view.off_deg)
            return True
        if view is not None:
            if abs(view.off_deg) <= self._guide.edge_release_deg:
                logger.info("ARENA: turned back in %.1f s, the centre %+.0f deg off",
                            now - self._since, view.off_deg)
                self.banking = None
                return False
            self.banking = self._side(view)
        if now - self._since >= self._guide.edge_max_s:
            logger.warning("ARENA: the turn back has not come round in %.0f s, given up",
                           now - self._since)
            self._guide.turns["gave up"] += 1
            self._rest_until = now + REST_S
            self.banking = None
            return False
        return True

    def _side(self, view: ArenaView) -> str:
        cmd = self._steer.command(view.x, view.z, view.heading_deg, 0.0, 0.0)
        return "left" if (cmd.error_norm or 0.0) < 0 else "right"


class CentreSteer:
    """The bank toward the centre, for an aircraft with nothing else to fly at and more than
    `centre_beyond_m` from it. Nearer than that it may search as it likes."""

    def __init__(self, guide: ArenaGuide) -> None:
        self._guide = guide
        self._steer = MapPointSteer(deadzone_deg=guide.centre_off_deg)
        self._turning = False

    def turn(self) -> "str | None":
        """"left", "right", "level" (on course), or None: near the centre, or not known."""
        error = self.error_norm()
        if error is None:
            return None
        return "level" if error == 0 else "left" if error < 0 else "right"

    def error_norm(self) -> "float | None":
        """The same as a roll error, -1 full left to 1 full right."""
        view = self._guide.look()
        if view is None or view.centre_m <= self._guide.centre_beyond_m:
            self._turning = False
            self._steer.reset()
            return None
        # It starts centre_off_deg off and turns until centre_on_deg.
        self._steer.deadzone_deg = (self._guide.centre_on_deg if self._turning
                                    else self._guide.centre_off_deg)
        error = self._steer.command(view.x, view.z, view.heading_deg, 0.0, 0.0).error_norm or 0.0
        if bool(error) != self._turning:
            self._turning = bool(error)
            logger.info("ARENA: nothing to fly at, %.0f m from the centre, %s (%+.0f deg off, "
                        "ADR 266)", view.centre_m,
                        "banking toward it" if error else "on course for it", view.off_deg)
        return error
