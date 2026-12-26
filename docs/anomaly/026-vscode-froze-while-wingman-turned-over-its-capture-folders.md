# Anomaly 026 — VS Code Froze While Wingman Turned Over Its Capture Folders

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-19 | 1.10.0          |

## Summary

While wingman runs, the VS Code window on `:0` sometimes stops responding, and the desktop offers to
wait or close it. VS Code's own watchdog logged six such hangs from 2026-12-16 to 2026-12-19, lasting
from 2.5 s to 94 s. Every stack sample is in the workbench's animation-frame queue, draining work
queued by the Explorer file tree.

Wingman keeps its capture folders inside the workspace, at about 1,000 files each, and deletes the
oldest file as it writes each new one. `test_screenshots/path_blackbox` replaced all 1,000 of its
files in about an hour. VS Code watches the whole workspace, so the Explorer gets an event for every
write and every delete.

The fix is workspace configuration, not wingman code: `.vscode/settings.json` now excludes the
capture folders from VS Code's file watcher. Nothing in wingman changes.

## Evidence

### The hangs

From `~/.config/Code/logs/*/main.log` (`CodeWindow: detected unresponsive` / `recovered from
unresponsive`). Every hang fell inside a wingman session.

| Detected            | Recovered    | Length | Stack samples |
|---------------------|--------------|--------|---------------|
| 2026-12-16 05:57:14 | not logged   | —      | 3             |
| 2026-12-16 11:52:50 | 11:52:53     | 2.5 s  | 2             |
| 2026-12-16 15:31:38 | 15:31:40     | 2.5 s  | 2             |
| 2026-12-17 01:13:58 | not logged   | —      | 7             |
| 2026-12-18 00:43:50 | 00:44:03     | 13 s   | 13            |
| 2026-12-19 00:41:46 | 00:43:20     | 94 s   | 14            |

### Where the window was stuck

Every sample, in every hang, is in the same loop of `workbench.desktop.main.js` (snap revisions 285
and 286), for example from the 2026-12-19 hang:

```
2026-12-19 00:42:01.815 [error] CodeWindow unresponsive samples:
<10>
    at sort (.../workbench.desktop.main.js:37:4165)
    at Array.sort (<anonymous>)
    at i (.../workbench.desktop.main.js:37:4483)
<4>
    at Array.shift (<anonymous>)
    at i (.../workbench.desktop.main.js:37:4500)
Total Samples: 14
```

Line 37 is the per-window animation-frame scheduler. It drains its queue with
`for(...; r.length>0;) r.sort(...), r.shift().execute()`: it re-sorts the whole queue before taking
each task off. The cost grows with the square of the queue length. The one task named in the samples
(`_runner` at line 2864 in revision 286, line 2810 in revision 285) is the Explorer's file renderer,
which queues an `updateWidth` on every file label it renders.

### How fast wingman turns the folders over

Counted at 02:24 on 2026-12-19, after the 22:24 session ended at 01:36 and the next ran to 02:20:

| Folder                              | Files | Oldest file      |
|-------------------------------------|-------|------------------|
| `test_screenshots/path_blackbox`    | 1,000 | 2026-12-19 01:18 |
| `test_screenshots/unknown_anomalies`| 1,207 | 2026-12-17 22:40 |
| `test_screenshots/score_popup`      | 1,000 | 2026-12-17 21:49 |
| `test_screenshots/end_screens`      | 1,000 | 2026-12-17 20:21 |
| `test_screenshots/hud_digits`       | 1,000 | 2026-12-16 03:39 |
| `test_screenshots/jet_name`         | 1,000 | 2026-12-14 07:08 |
| `test_screenshots/round_performance`| 1,000 | 2026-12-13 11:43 |
| `docs/performance/current`          | 1,848 | 2026-10-03 02:13 |

`path_blackbox` writes in bursts: one death keeps up to 18 pictures (`..._death_01_...` to
`..._death_18_...`), and `capture_budget.prune` deletes one old file for each new one
(`Capture budget: pruned 1 oldest file(s) ... from test_screenshots/...`).

The operator opens blackbox pictures in the editor (2026-12-18 `20261218_074843_death_18_...jpg`),
which reveals and expands `path_blackbox`, the busiest folder, in the Explorer.

### Load

The 15-minute load average at 02:23 on 2026-12-19 was 27 on 20 cores, just after a session ended.
EasyOCR and torch keep the machine busy during a run, so every hang runs slower.

## Cause

Confirmed: the window is blocked in VS Code's animation-frame queue, the queued work is Explorer file
rendering, and wingman changes files in watched workspace folders thousands of times an hour.

Inferred, not measured: the backlog builds while the VS Code window is hidden behind the game, where
Chromium throttles animation frames, and the window freezes when it drains the backlog on return.
This would explain hangs that last tens of seconds after short, steady file churn. Two hangs
(05:57:14 and 01:13:58) came seconds before the operator restarted a session, which fits the operator
switching back to VS Code, but the logs cannot show focus.

## Fix

`.vscode/settings.json` (new, workspace scope):

```json
"files.watcherExclude": {
  "**/test_screenshots/**": true,
  "**/docs/performance/current/**": true
}
```

The folders stay visible in the Explorer and pictures still open. The Explorer no longer refreshes
them live: collapse and expand the folder, or press the Explorer's Refresh button, to see new files.
The setting takes effect when the file is saved; no restart is needed.

If the hangs continue, the stronger step is to hide the same folders from the Explorer with
`files.exclude`, at the cost of browsing them in VS Code.

## Validation

1. Over the next three wingman sessions of at least 30 rounds, `main.log` in the newest
   `~/.config/Code/logs/` directory records no `CodeWindow: detected unresponsive`.
2. If a hang is still logged, its samples are compared with the ones above. Samples in the same
   line-37 loop mean the Explorer still receives the churn (check for another watched writer);
   samples elsewhere are a different cause and get a new anomaly.
