# ADR 229 — The Largest Functions and Classes May Shrink, and May Not Grow

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-10 | 1.10.0          |

> **Extended by [ADR 251](251-the-ratchet-counts-code-and-branches-and-only-the-controller-touches-its-private-state.md)**
> (2026-12-22): sizes count code lines (80 and 320), complexity and the largest files are held,
> and code outside `Controller` may not touch its private state. D1's line count and D2's advice
> are replaced there.

[Future 020](../FUTURE/020-architecture-assessment-third-pass.md) item 2. Future 003 set out to
shrink the largest units and could not hold the line: each feature landed in the unit that was
already largest, because that is where its neighbours were. On 2026-12-10, after ADRs 224 to 228:

| Unit | Lines |
|---|---|
| `main.py:main` | 2,223 |
| `controller.py:Controller.pursue_and_engage` | 1,322 (its loop `_run` is 1,213) |
| `controller.py:Controller.__init__` | 1,238 |
| `controller.py:Controller` | 11,646 |
| `analyzer.py:GameStateAnalyzer` | 4,778 |

38 functions are 120 lines or more, and 11 classes are 500 lines or more.

## Decision

- **D1. A baseline of the largest units.** `tests/size_ratchet.json` lists every function of 120
  lines or more and every class of 500 lines or more in `wingman/*.py`, each with its size. A
  function's size runs from its `def` line to its last line. Names are `module.py:Class.method`,
  with nested functions under their parent.
- **D2. The test.** `tests/test_size_ratchet.py`, in `make test`, fails when:
  - a listed unit grows past its size;
  - an unlisted function reaches 120 lines, or an unlisted class 500;
  - a listed unit no longer exists, because it was renamed or removed.

  The message says what to do: split the unit, or move the code to a module of its own.
- **D3. The baseline only goes down on its own.** `make size-ratchet`
  (`scripts/size-ratchet.py --lower`) lowers each size to today's, and drops a unit that has fallen
  under its threshold. It never raises a size or adds a unit. Either of those is a hand edit to the
  JSON, which a reviewer sees with its reason.

## Consequences

- New behaviour in the pursuit loop, `main()` or the Controller has to come with an equal removal,
  or live in a module of its own and be called from there. ADR 225's reader, ADR 226's census and
  ADR 228's goal function were written that way.
- Every shrink should be followed by `make size-ratchet` in the same change, or the room it made is
  left for the next growth.
- The thresholds are the measure, not a target. 120 and 500 were chosen so that today's list is
  short enough to read: 38 and 11 units.

## Validation

1. `tests/test_size_ratchet.py` passes in `make test`.
2. The next change that shrinks a listed unit lowers its entry with `make size-ratchet`.
