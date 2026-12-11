"""The single place wingman injects a key (CR-018-09).

Every press and release of the keyboard backend goes through one ``Actuator``.
``tests/test_actuator.py`` fails if another module calls the backend itself.
What the object guarantees:

- **The press veto** (ADR 224). ``set_press_veto`` installs the rule every press
  passes first. The controller's rule is SAF-001's: while the operator holds the
  aircraft, no key but flares goes down, whichever writer asks. A writer that
  forgets its own takeover check is refused here. A release is never vetoed: a
  vetoed release is a latched key.
- **The focus gate** (ADR 098). A press made with ``focus_gate=True`` presses
  nothing when the focus guard refuses it; the caller's hold and release go on as
  if it had (gate the injection, never the control flow).
- **Owners and leases.** Every press names its owner, and ``held()`` reports who
  holds what. For a ``leased_keys`` key, an owner's release lifts the key only
  when no remaining owner may hold it now; who may is the controller's policy
  (``set_hold_policy``), and ``reevaluate`` lifts the key the moment that policy
  turns against every holder.
- **Atomic decisions** (ADR 224). The lease bookkeeping and the backend call are
  made under one lock, so a release that decided "no other holder" cannot lift a
  key another owner pressed in between. The backend serialises on its own lock
  and calls nothing back, so holding this one across it adds no lock order.

Errors from the backend reach the caller unchanged, except in ``release_all``,
which keeps sweeping past a failed key.
"""

import logging
import threading
import time

from .suppressed import log_suppressed

logger = logging.getLogger(__name__)

# A refused press is logged at WARNING the first time for its key and owner, then
# at most once per this many seconds with the count, so a writer pressing every
# steering cycle cannot flood the log.
_REFUSAL_LOG_EVERY_S = 10.0


class Actuator:
    """Every key wingman presses or releases goes through one of these methods.

    ``keyboard`` and ``may_inject`` are called on every use rather than read
    once, so a test that swaps ``controller.keyboard_module`` or the focus guard
    still reaches every press.
    """

    def __init__(self, keyboard, may_inject, *, leased_keys=(), clock=time.monotonic):
        self._keyboard = keyboard
        self._may_inject = may_inject
        self._leased = frozenset(leased_keys)
        self._may_hold = lambda _key, _owner: True
        self._veto = None
        self._clock = clock
        self._held: "dict[str, set[str]]" = {}
        self._refusals: "dict[tuple[str, str], list]" = {}   # (key, owner) -> [logged_at, unlogged]
        self._lock = threading.Lock()

    def set_hold_policy(self, may_hold) -> None:
        """``may_hold(key, owner) -> bool``: may this owner's lease count now."""
        self._may_hold = may_hold

    def set_press_veto(self, veto) -> None:
        """``veto(key, owner) -> str | None``: why this press must not happen now,
        or None. ``None`` as the veto refuses nothing (the default)."""
        self._veto = veto

    def _refused(self, key: str, owner: str) -> bool:
        veto = self._veto
        if veto is None:
            return False
        try:
            why = veto(key, owner)
        except Exception as exc:
            # Fail open: the veto guards flight keys, and a broken rule must not
            # also stop the flares.
            log_suppressed(logger, "actuator_press_veto", exc)
            return False
        if not why:
            return False
        now = self._clock()
        with self._lock:
            entry = self._refusals.get((key, owner))
            if entry is None:
                self._refusals[(key, owner)] = [now, 0]
                more = None
            elif now - entry[0] >= _REFUSAL_LOG_EVERY_S:
                more, entry[0], entry[1] = entry[1], now, 0
            else:
                entry[1] += 1
                return True
        logger.warning("Actuator: refused %s pressing %r — %s%s", owner, key, why,
                       "" if not more else f" ({more} more refused since the last line)")
        return True

    def refusals(self) -> "dict[tuple[str, str], int]":
        """Refused presses seen so far, by (key, owner): 1 or more each."""
        with self._lock:
            return {k: 1 + v[1] for k, v in self._refusals.items()}

    def press(self, key: str, owner: str, *, focus_gate: bool) -> bool:
        """Press ``key`` for ``owner``. True if the key was actually pressed.

        A vetoed or focus-refused press returns False and presses nothing.
        """
        kb = self._keyboard()
        if kb is None:
            return False
        if self._refused(key, owner):
            return False
        if focus_gate and not self._may_inject("key"):
            return False
        with self._lock:
            kb.press(key)
            self._held.setdefault(key, set()).add(owner)
        return True

    def release(self, key: str, owner: str) -> None:
        """Release ``key``. Never gated: a gated release is a latched key.

        For a leased key this ends ``owner``'s lease, and the key goes up only
        when no remaining owner may hold it right now.
        """
        kb = self._keyboard()
        if kb is None:
            return
        if key in self._leased:
            with self._lock:
                owners = self._held.get(key, set())
                owners.discard(owner)
                if not owners:
                    self._held.pop(key, None)
                holding = [o for o in sorted(owners) if self._may_hold(key, o)]
                if not holding:
                    kb.release(key)
            if holding:
                logger.debug("Actuator: %s released %r; still held for %s",
                             owner, key, ", ".join(holding))
            return
        with self._lock:
            kb.release(key)
            owners = self._held.pop(key, set())
        others = owners - {owner}
        if others:
            logger.debug("Actuator: %s released %r while %s held it",
                         owner, key, ", ".join(sorted(others)))

    def reevaluate(self, key: str) -> None:
        """Lift a leased key at once when every holder must now yield.

        Called when a condition in the policy changes (an emergency climb
        starting), so the key does not wait for each holder's next tick to let
        go. The leases stay: a holder re-presses when it may again.
        """
        kb = self._keyboard()
        if kb is None or key not in self._leased:
            return
        with self._lock:
            owners = sorted(self._held.get(key, ()))
            lift = bool(owners) and not any(self._may_hold(key, o) for o in owners)
            if lift:
                kb.release(key)
        if lift:
            logger.info("Actuator: %r released: its holders (%s) all yield now",
                        key, ", ".join(owners))

    def tap(self, key: str, owner: str) -> None:
        """Press and release ``key`` in one backend call. Vetoed like a press.

        Not under the lock: the backend waits between the two events, and a tap
        records no lease."""
        kb = self._keyboard()
        if kb is None:
            return
        if self._refused(key, owner):
            return
        kb.press_and_release(key)

    def release_all(self, keys, context: str, latch_note: str) -> None:
        """Release every key in ``keys``. A failed release is logged and the sweep
        continues, because the next key may be the one that is actually stuck."""
        kb = self._keyboard()
        if kb is None:
            return
        with self._lock:
            for key in keys:
                try:
                    kb.release(key)
                except Exception:
                    logger.error("%s release of %r failed — %s", context, key, latch_note)
            self._held.clear()

    def held(self) -> "dict[str, tuple[str, ...]]":
        """Keys this process pressed and has not released, with their owners."""
        with self._lock:
            return {k: tuple(sorted(v)) for k, v in self._held.items()}
