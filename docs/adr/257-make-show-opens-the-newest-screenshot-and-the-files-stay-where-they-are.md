# ADR 257 — `make show` Opens the Newest Screenshot, and the Files Stay Where They Are

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-23 | 1.10.0          |

Operator, 2026-12-23: finding the latest `v` screenshot is hard "because the wingman project has so
many files that i have to scroll through in the vscode explorer".

## Decision

- **D1. `make show` opens the newest screenshot in VS Code.** `make show N=3` opens the last three.
  It takes `tests/test-output/screenshot_*.png`, so pictures from the `v` hotkey and from
  `make screenshot` both count.
- **D2. Newest is judged by the name, not the file's time.** The name carries the capture time, so
  copying or editing an old picture does not make it the newest.
- **D3. The newest is passed to `code` first.** Given several files, VS Code puts the first one in
  front.
- **D4. Screenshots stay in `tests/test-output/`.** Neither the hotkey nor `make screenshot`
  changes where it writes.

## Consequences

- The newest picture is one command away, with no scrolling. With VS Code's default auto-reveal, the
  Explorer also moves to the file, next to the other recent ones.
- Existing references to screenshots keep working (see the first alternative below).
- `tests/test-output/` stays crowded. Browsing it by hand is as slow as before.
- `make show` needs the `code` command on the `PATH`. Without it the target fails, after printing
  the path of each picture.

## Alternatives rejected

- **Any new folder.** 21 files under `docs/`, `tests/` and `wingman/` name
  `tests/test-output/screenshot_…`, among them eight ADRs and four anomaly documents. Moving the
  pictures would break those references, and leaving the old ones behind would split them over two
  folders.
- **`.ascreenshots`, at the top of the Explorer.** The Explorer sorts names in ascending order, so
  the newest of about 340 pictures would still be at the end of the open folder.
- **`z-screenshots`, at the bottom.** By default the Explorer lists folders before files, so the
  files in the repository root (`CLAUDE.md`, `Makefile`, the logs) would sit below it.

## Validation

All on VEDA, 2026-12-23. No automated test covers the target.

- [x] `make show` printed `screenshot_20261223_214740.png`, the newest at the time, and exited 0.
- [x] A `v` press in a live session at 22:01:10 saved `screenshot_20261223_220110.png`; the next
      `make show` printed that file.
- [x] `make show N=2` opened a picture that was not open before. Passed oldest first, VS Code put the
      older one in front; after D3's order was applied, the newest was in front.
- [x] With nothing to show, the target prints `No screenshots in tests/test-output/ yet` and fails
      (tried with `N=0`).
- [ ] The operator uses it in a session and no longer needs to scroll for a `v` screenshot.
