# ADR 251 — The Ratchet Counts Code and Branches, and Only the Controller Touches Its Private State

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-22 | 1.10.0          |

This ADR extends [ADR 229](229-the-largest-functions-and-classes-may-shrink-and-may-not-grow.md),
whose rule stays: a listed unit may shrink and may not grow, and `make size-ratchet` lowers it.
[Code Review 023](../code-review/023-2026-12.md) (R6) found that the rule holds the `Controller`
class: it was 11 lines smaller on 2026-12-22 than on 2026-12-13, while the package grew 4,071. But
the ratchet measures the wrong things. It counts prose and cannot see branches, and its advice
pushed code into modules that read the Controller's private state. This ADR changes what the
ratchet measures. It replaces ADR 229 D1's line count and D2's advice.

## Decision

- **D1. Count code, not prose (CR-023-04).** A unit's size is the number of its lines that carry
  code, from its `def` or `class` line to its last line.
  - Blank lines, comment-only lines and docstrings do not count. A line of code with a comment after
    it does. A docstring is the first statement of a module, class or function, when that statement
    is a string.
  - The thresholds become 80 code lines for a function and 320 for a class. These are ADR 229's 120
    and 500, scaled by the share of code in the units the ratchet lists today: a median of 66% for
    functions and 64% for classes. On 2026-12-22 they list 47 functions and 10 classes.
  - `scripts/size-ratchet.py --init` writes the new baseline once, in review.
- **D2. Hold complexity as well (CR-023-05).** Every function of complexity 25 or more is listed
  with its complexity, in a third table. The same rules apply as for sizes: a listed complexity may
  fall and may not rise, and no unlisted function may reach 25.
  - Complexity is one, plus one for each of these:
    - an `if` or `elif`;
    - a loop;
    - an `except` clause;
    - a conditional expression;
    - a `match` case;
    - a comprehension `for` or `if`;
    - an extra operand of `and` or `or`.
  - A nested function is measured on its own, as it is listed on its own. So `main()` measures 281,
    where Code Review 023 counted 361 with its 32 closures. `pursue_and_engage._run` measures 375.
  - On 2026-12-22 the table lists 44 functions, 30 of which are also listed by size.
  - Ruff's C901 is not used. Its only exemption is a `noqa` comment, which stops nothing from
    growing.
- **D3. A Controller port (CR-023-03).** Outside the body of `class Controller`, no code reads or
  writes a private member of a Controller, meaning a name with a leading underscore. The rule
  covers other modules and also the module-level helpers in `controller.py`, such as `_emote_tick`.
  - The test treats these as references to a Controller:
    - a name the code uses for one: `ctrl`, `controller`, `_ctrl` or `_controller`, bare or on
      `self`;
    - a parameter annotated `Controller`;
    - a local name assigned from either.

    A `getattr` or `setattr` call with a private name counts too.
  - `tests/test_controller_port.py` holds today's accesses in `tests/controller_port.json`, counted
    per module and member. A count may fall and may not rise, and a new member fails.
  - On 2026-12-22 there are 100 accesses:

    | Where | Accesses |
    |---|---:|
    | `hotkeys.py` | 72 |
    | Module-level helpers in `controller.py` | 9 |
    | `wing_sweep.py` | 9 |
    | `special_weapon.py` | 5 |
    | `weapon_range.py` | 5 |

    Code Review 023 counted 79 lines outside `controller.py`. This counts each access.
  - Code that moves out of the class is given its inputs: values, a callable or a public member.
    `pursuit_goal`
    ([ADR 228](228-the-pursuits-goal-is-one-pure-choice-for-both-axes-and-is-recorded.md)),
    `moving_to_emote` ([ADR 245](245-the-moving-to-emote-when-the-chase-takes-a-target.md)) and
    `FlareRollTiming`
    ([ADR 250](250-in-half-the-rounds-a-flare-roll-begun-in-a-chase-lets-go-at-the-operators-length.md))
    already work this way.
  - The Perception port check widens in the same way. `tests/test_perception_port.py` checks the
    analyzer wherever it is reached through a Controller, including through a local name, in every
    module under `wingman/`. Today it checks only `controller.py` and `hotkeys.py`. The wider check
    adds one use today: `weapon_range.py` reads `selected_weapon`, which is on the port.
- **D4. Close the gaps (CR-023-06).**
  - The ratchet also walks the subpackages of `wingman/`, and names a unit by its path under
    `wingman/`, for example `tactics/climb.py:ClimbTactic`. There are no subpackages yet. Code
    Review 023's R3 and R4 would add the first.
  - Every file of 2,000 code lines or more is listed with its size, in a fourth table, under the
    same rules. On 2026-12-22 these are `controller.py` (7,351), `analyzer.py` (3,712),
    `tick_handlers.py` (2,484) and `main.py` (2,164). The next largest is `config_schema.py`, at
    1,297. Code outside the listed units in these files can then grow only as the units shrink.
  - `class Controller` may have no base class and no metaclass. A mixin split would pass every size
    check and keep one `self`. That is the split by size that
    [Future 003](../FUTURE/003-architecture-trajectory-and-target.md) §6 rules out.
- **D5. Bank each shrink, and give each raise a reason (CR-023-07).**
  - `tests/test_size_ratchet.py` fails when a listed entry is under its ceiling, and
    `tests/test_controller_port.py` fails when a module's count is under its baseline. This forces
    the room a shrink makes to be banked in the same change. `make size-ratchet` lowers the ceilings
    and the port counts together.
  - Each of these needs a line in its baseline's `raised` table, naming the entry and the reason:
    - a raised ceiling or count;
    - an added or renamed entry.
  - The test finds raises by comparing each baseline with its copy on `origin/main`. It skips that
    comparison where git has no `origin/main`, for example in a copy of the tree without its history.
    `make size-ratchet` drops an entry's `raised` line when it lowers that entry.
  - Code Review 023 put this check in the pre-push hook
    ([HLDD 016](../hldd/016-faster-test-feedback-hldd.md) Part 3). It is in `make test` instead,
    because a hook-only check would never run on VEDA:
    - the hook is opt-in, and VEDA does not have it installed (`core.hooksPath` is unset on
      2026-12-22);
    - `make p` pushes without running any checks.

    In `make test` the check runs wherever the suite runs, and the hook runs `make test` where it is
    installed.
- **D6. The message says where the code goes.** A failure of the ratchet or of the port test ends
  with:

  > Make room by moving a whole behaviour out: give it a class that owns its state, and pass it its
  > inputs (ADR 251). Deleting comments makes no room. Code that takes the Controller and reads its
  > private members fails tests/test_controller_port.py. A deliberate raise is a hand edit to the
  > baseline, with a line in its `raised` table.

  It replaces ADR 229's "Split it, or move code to a module of its own", the advice that produced
  the modules that read the Controller's private state.

## Consequences

- **Prose is free.** Adding a comment or docstring costs nothing, and deleting one makes no room.
  The ratchet no longer works against the rule in `pyproject.toml`'s SIM102 note that comments are
  the primary record.
- **The baseline is rewritten once.**
  - Three functions and two classes leave the list, because most of their lines are prose. Each can
    grow only to the threshold before the test lists it again.

    | Leaves the list | Code lines |
    |---|---:|
    | `Controller.cleanup` | 79 |
    | `BoundaryPerceptionHandler.instrument_boundary` | 67 |
    | `TargetTracker.__init__` | 64 |
    | `RespawnHandler` (class) | 278 |
    | `BoundaryPerceptionHandler` (class) | 274 |
  - Thirteen dense functions and the `PerformanceTracker` class join the list.
  - The unbanked room CR-023-07 found goes with the old baseline: 33 lines in `AmmoEventsHandler`
    and 13 in `Controller`, among others.
- **Friend modules stop multiplying.** A friend module is one that reads the Controller's private
  state from outside the class. A new feature can no longer do that. Today's 100 accesses stay
  until their code changes, and each change lowers the count:
  - the three copies of the read of the pursued target's range, in `special_weapon`, `wing_sweep`
    and `weapon_range`, can become one public read;
  - `hotkeys.py`'s 72 accesses need public members on `Controller`.

  Neither change is part of this ADR.
- **Each shrink costs one command.** `make test` fails until `make size-ratchet` banks the shrink.
  Sessions that share a working tree also see each other's unbanked shrinks, and any of them can
  bank one.
- **Branches cost what lines cost.** A branch added to one of the 44 listed functions needs one
  removed, just as a line added to a listed unit needs one removed today.
- **The extraction has its checks.** Code Review 023's R1 to R5 move the components out of
  `Controller`. Each step lowers the Controller's entries and its port count. Each new module is
  measured from its first commit.
- **Not decided here:** the extraction itself (R1 to R5), how far the tests reach into the class
  (R7), and the rule for where new code goes (R8).
- **Cost.** Measuring the package adds about a second to `make test`.

## Validation

1. `tests/test_size_ratchet.py` passes in `make test` on the code-line baseline, with the
   complexity and file tables. Its fixtures show that:
   - a comment or docstring added to a listed function changes nothing;
   - an added branch fails;
   - a module in a subpackage is measured;
   - unbanked room fails, and so does a raise with no `raised` line;
   - `Controller` with a base class fails.
2. `tests/test_controller_port.py` passes. Its fixtures show that a new private access fails,
   whether it goes through `ctrl`, through an alias or through `getattr`.
3. `tests/test_perception_port.py` checks every module under `wingman/`. A fixture shows that
   reading a member not on the port through an alias of `ctrl._analyzer` fails.
4. The first Controller extraction (Code Review 023 R1) lands with no raise and no new port access.

Implemented 2026-12-22: `scripts/size-ratchet.py`, `tests/size_ratchet.json` (written by
`--init`), `tests/controller_port.json`, `tests/test_controller_port.py`, and the widened
`tests/test_size_ratchet.py` and `tests/test_perception_port.py`. Checks 1 to 3 pass. The
port test's raise check skips until `tests/controller_port.json` is on `origin/main`. Check 4 is
outstanding.
