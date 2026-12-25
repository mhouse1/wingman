"""The pursuit's log lines about its marked objective: the crown or a control point.

Moved out of `Controller.pursue_and_engage` as they were, to make room there for ADR 263
(ADR 251 D6): `view` logs an objective coming into view and going out of it, and `state` is
the DEBUG line of every engage cycle that has one. They go to the logger given, the pursuit's
own. One instance per pursuit.
"""

from __future__ import annotations

import logging
import time


class MarkedObjectiveLog:
    # Out of view this long before the log says so.
    GONE_S = 2.0

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger
        self._in_view = False
        self._last_ts = 0.0

    @staticmethod
    def where(marker, pins: list) -> str:
        """Where the objective is: at its marker, else at its pin, else in the pin's last
        direction."""
        if marker is not None:
            return "marker at (%.0f,%.0f)" % (marker.x, marker.y)
        return ("pin on the ring at %+.0f deg" % pins[0].angle_deg if pins
                else "pin's direction held")

    def view(self, name: str, marker, pins: list, searching: bool, steering: bool) -> None:
        """One steering cycle. `marker` is the one proposed to steer at, or None; `searching`,
        that the turn is toward its pin; `steering`, that the objective may steer at all."""
        now = time.time()
        if marker is not None or pins or searching:
            self._last_ts = now
            if not self._in_view:
                self._logger.info("%s: %s (%s)", name,
                                  "marker in view at (%.0f,%.0f)" % (marker.x, marker.y)
                                  if marker is not None else self.where(None, pins),
                                  "steering to it" if steering else "shadow")
            self._in_view = True
        elif self._in_view and now - self._last_ts >= self.GONE_S:
            self._logger.info("%s: out of view for 2.0s", name)
            self._in_view = False

    def state(self, tag: str, marker, size: str, pins: list, *, stale: bool, proposed: bool,
              control: bool, search: bool, steering: bool) -> None:
        """One engage cycle, also when a nearer target keeps the steering. `size` is this
        cycle's own sighting's; nothing is logged with no marker, no pin and no search."""
        if marker is None and not pins and not search:
            return
        self._logger.debug(
            "%s: marker=%s stale=%s pin=%s proposed=%s control=%s search=%s mode=%s size=%s", tag,
            "-" if marker is None else "(%.0f,%.0f)" % (marker.x, marker.y), stale,
            "%+.0f" % pins[0].angle_deg if pins else "-", proposed, control, search,
            "actuate" if steering else "shadow", size)
