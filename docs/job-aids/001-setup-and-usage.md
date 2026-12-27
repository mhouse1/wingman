# Job Aid 001 — Setup and Usage

## Requirements

- Ubuntu 24.04 or later, or Windows 10/11
- Python `>=3.10`
- Game running in a predictable display layout
- Astral `uv` package manager (recommended)

---

## Quick Start (Linux)

[Job Aid 015](015-provision-a-wingman-machine.md) takes a machine from a fresh Ubuntu install to its
first round, and from there into the fleet and a team.
[Job Aid 010](010-run-metalstorm-on-linux.md) has the game's own setup and troubleshooting.

---

## Quick Start (Windows)

1. Install `uv` if needed:

```powershell
pipx install uv
```

2. From the repository root, sync dependencies:

```powershell
uv sync --all-groups
```

3. Launch Wingman:

```bash
make r
```

Or if you need debug logging:

```bash
uv run python -m wingman.main --log-level DEBUG
```

---

## Runtime Hotkeys

Default hotkeys are defined in `wingman/controller.py`.

| Key | Action |
|-----|--------|
| `enter` | In a battle: take the aircraft until the round ends or `enter` is pressed again. Outside a battle: lobby manual until `enter` is pressed again. Wingman clicks and presses nothing, and at the game window only `enter` and the arrow keys are hotkeys, so you can type in the party chat (`ctrl+alt` with a key still reaches its hotkey). An `enter` that sends a message keeps it on |
| `n` | Start unattended mode (clicks play, waits for game start, auto-launches the mission for the jet: `j20` on a J-20, otherwise the one `mission.default_mission` names, `acs` as shipped) |
| `home` | Start the mission for the jet on record manually; in manual takeover, hand control back to wingman (was `u` until ADR 212) |
| `o` | Start ACS_MISSION manually (takes over from a running mission) |
| `end` | Cancel current mission |
| `backspace` | Exit script |
| `x` | Toggle weapon loop (battle only) |
| `p` | Padlock camera (sets 10s cooldown on padlock loop) |
| `v` | Capture screenshot with grid overlay (saved to `tests/test-output`) |
| `b` | Simulate respawn detection (testing) |

---

## Configuration

Main config file: `wingman/config.yaml`

| Setting | Description |
|---------|-------------|
| `loop_interval_sec` | Main loop cadence |
| `region.left/top/width/height` | Screen capture region |
| `region.monitor` | Monitor index |
| `respawn_detection.grid_size` | OCR grid size (default 8x8) |
| `respawn_detection.region` | Grid region index for `RESPAWN` detection (default 44) |
| `respawn_detection.incoming_region` | Grid region index for `INCOMING` detection (default 21) |
| `respawn_detection.ocr_cooldown` | OCR scheduling interval |
| `mission.restart_delay_after_unlock` | Delay before mission restart after respawn (default 4s) |
| `mission.weapon_loop_interval` | Firing loop interval |
| `mission.default_mission` | Mission launched at battle entry, by `home` and by the no-prior-mission restart, for a jet with no mission of its own: `acs` (ACS_MISSION, shipped) or `j20` (ADR 160). A respawn restarts whichever ran last (`_last_mission`) |
| `jet_profile.profiles` | Per jet (ADR 171): `match`, the start of the name on the lobby label, and `mission`, which that jet flies instead of `mission.default_mission` |
| `j20_mission` | `mission_j20`'s cycle: `resupply_return`, `descent_angle_deg`, `resume_alt_m` (ADR 171). The rest of the block tunes the shared Engage tactic |
| `acs_mission` | ACS_MISSION numbers: level-off `climb_alt_m`, nose angle, `alt_floor_m` (ADR 147 per-mission floor), `yield_to_target` |

If detection is unstable, verify the capture region and grid indices first.

---

The game window may be behind other windows while wingman runs, provided version 4 of the
`wingman-window-left` desktop extension is loaded (`gnome-extensions info wingman-window-left@wingman.local`
shows `Version: 4`; it loads at login). Without it the game drops to one frame a second when covered.

---

## Testing

Common commands:

```bash
make test
make test1
make test2
```

Direct pytest example:

```bash
uv run pytest tests/test_automated_levels.py --html=tests/test-output/report.html --self-contained-html
```

See [Job Aid 004 — How to Test the Game State Analyzer](004-how-to-test-analyzer.md) for analyzer-specific test guidance.

---

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| Hotkeys do not respond | Run terminal/editor with sufficient keyboard hook permissions |
| OCR is slow | Use `--log-level DEBUG` and check `Analyzer: Parallel OCR Timings` in logs; consider enabling GPU (see [TODO-enable-gpu-ocr.md](../TODO-enable-gpu-ocr.md)) |
| No detection occurring | Validate capture region and grid region indices in `config.yaml` |
| Launcher can't find `uv` | Use manual command: `uv run python -m wingman.main` |

---

## Performance and Architecture Docs

- [docs/performance/](../performance/) — OCR timing benchmarks and tracking
- [docs/adr/012-dual-region-ocr-architecture.md](../adr/012-dual-region-ocr-architecture.md) — Dual-region OCR design
- [docs/adr/016-ocr-multiprocessing-to-threading-migration.md](../adr/016-ocr-multiprocessing-to-threading-migration.md) — Threading migration (v1.5.0)
- [docs/TODO-enable-gpu-ocr.md](../TODO-enable-gpu-ocr.md) — GPU enablement guide

---

## Safety Notes

- Use responsibly and follow the game terms/policies applicable to your account.
- This project sends keyboard/mouse inputs automatically; test in controlled scenarios first.
