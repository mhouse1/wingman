# ADR 224 — The Actuator Refuses Every Press but Flares in a Takeover

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-10 | 1.10.0          |

[Future 020](../FUTURE/020-architecture-assessment-third-pass.md) item 1. SAF-001 at press time was
opt-in: 38 per-writer checks (27 in `controller.py`, 11 in `tick_handlers.py`), and `_climb_key`
had none. The flight-writer registry (CR-018-10) stops writers that are running when a takeover
begins; a writer that starts during one was stopped by nothing unless it checked for itself. On
2026-12-06 at 07:31:27 and 07:32:00 the spawn guard did that and pressed nose-up into the
operator's flying. Operator, 2026-12-10: "document it and then fix it all".

## Decision

- **D1. A press veto in the Actuator.** `Actuator.set_press_veto(veto)` installs a rule that every
  `press()` and `tap()` passes before anything else. `Controller.__init__` installs
  `Controller._press_veto`: in GAME_BATTLE_MANUAL no key but `DEPLOY_FLARES_KEY` goes down, whoever
  the owner is. Flares are exempt by key, exactly as `_execute_key_press` already exempted them.
- **D2. Releases are never vetoed.** A vetoed release is a latched key.
- **D3. The veto fails open.** A rule that raises is reported through `log_suppressed` and the press
  goes ahead, so a broken rule cannot also stop the flares. `_manual_takeover_active()` never raises.
- **D4. Every refusal is visible.** `Actuator: refused <owner> pressing <key> — manual takeover
  (SAF-001)` at WARNING, the first time for its key and owner, then at most every 10 s with the count.
  In correct operation the line never appears; each one names a writer that missed its own check.
- **D5. Lease decisions and X calls are atomic.** `press`, `release`, `reevaluate` and `release_all`
  call the backend under the Actuator's lock. Before, `release()` decided "no other holder" under the
  lock and released outside it, so a press by another owner in between was lifted while the lease
  table still listed it. The backend serialises on its own lock and calls nothing back, and the hold
  policy reads plain flags, so the change adds no lock order. `tap()` stays outside the lock: the
  backend waits 50 ms between its two events, and a tap records no lease.
- **D6. The writers' own checks stay**, as defence in depth and for their log lines.

## Consequences

- A writer added later cannot press into a takeover by forgetting a check.
- No behaviour changes where every writer already checked; the veto only refuses presses that were
  already wrong.
- `tests/conftest.py` clears the veto around every test, so a Controller built by one test cannot
  refuse the next test's presses.

## Validation

1. **Tests.** `tests/test_actuator.py`: a vetoed press and tap press nothing and log once; flares pass;
   a release is never vetoed; a raising veto fails open; refusals are rate-limited; every backend call
   is made under the lock; a concurrent press survives another owner's release (the lease table and the
   X key agree); the controller's rule refuses every key but flares in GAME_BATTLE_MANUAL only; a
   `_climb_key` writer is refused in a takeover; constructing a Controller installs the veto.

   **Met on 2026-12-10:** `tests/test_actuator.py` 37 passed; the 51 test files that touch the takeover
   or the Actuator, 2,062 passed and 1 skipped.
2. **Live.** Over the first sessions, zero `Actuator: refused` lines outside a takeover, and in a
   takeover the operator flies with no wingman flight key pressed. A refusal line is a writer to fix.
