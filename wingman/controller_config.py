"""Typed construction parameters for `Controller`.

Closes Future 002 finding A-02. `Controller.__init__` had grown to 21
positional-or-keyword parameters, four of them raw `*_cfg: dict | None` blocks
appended one per feature (telemetry, missile evade, climb, fuel). That shape has
two costs: every new tactic widens the signature, and the `cfg.get(...)`
extraction for each block was duplicated at the call site in `main.py` rather
than living in one place.

The split here is **collaborators vs configuration**. Objects the controller
talks to — analyzer, capture, exit event, callbacks — stay explicit constructor
arguments, because they are wiring and a reader needs to see them. Everything
that is a tuned value moves into this frozen dataclass.

`from_config` is the single place that knows which `config.yaml` block feeds
which controller setting; the schema in `config_schema.py` guarantees those keys
exist and are the right type before this runs.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from .config_schema import schema_default


@dataclass(frozen=True)
class ControllerConfig:
    """Tuning and mode flags for `Controller`.

    Frozen so a tactic thread cannot retune the controller mid-flight; use
    `dataclasses.replace` (or the `**overrides` argument of `from_config`) to
    derive a variant.
    """

    # --- Fire control ---
    fire_button: str = "left"
    fire_hold_seconds: float = 0.0
    weapon_loop_interval: float = 0.5

    # --- Match-entry timing (mission: block) ---
    starting_max_wait_s: float = 90.0
    # ADR 189: "hud" or "good_luck" (mission.starting_signal).
    starting_signal: str = "hud"
    starting_health_probe_interval_s: float = 0.4
    good_luck_wait_s: float = 13.0
    good_luck_bypass_on_alive: bool = True
    capture_stale_inject_s: float = 10.0
    j20_turn_guard_s: float = 10.0      # ADR 132
    # ADR 144: which mission battle entry launches. "j20" is the pre-existing
    # behaviour; "acs" selects ACS_MISSION, the scripted sequence (ADR 160: it was
    # "su30", and the other missions were removed). The start hotkey (Home, ADR 212) launches the
    # same one.
    default_mission: str = "j20"

    # --- Run-mode flags. Not pure config: replay and capture lanes override
    #     these, which is why they are `replace`-able rather than read-only
    #     properties of the YAML.
    target_painting_mode: bool = False
    simulate_os_input: bool = False
    disable_hotkeys: bool = False
    capture_with_overlay: bool = True
    # `sound.manual_cue`: played when manual mode starts. Live runs only, so
    # main passes it and every other lane keeps the silent "".
    manual_cue: str = ""

    # --- Subsystem blocks, passed through to the owning helpers ---
    telemetry: dict = field(default_factory=dict)
    missile_evade: dict = field(default_factory=dict)
    climb: dict = field(default_factory=dict)
    afterburner_cruise: dict = field(default_factory=dict)
    stall_prevention: dict = field(default_factory=dict)
    fuel: dict = field(default_factory=dict)
    # Code Review 019 step 3e: the clear-path block (`clear_path.steer`).
    clear_path: dict = field(default_factory=dict)
    # Code Review 019 cycle 9: the airbrake on objective approaches.
    approach_brake: dict = field(default_factory=dict)
    # ADR 144: mission_acs's block (climb altitude, nose angle, pulse timing).
    acs: dict = field(default_factory=dict)
    # ADR 171: `j20_mission`, read for mission_j20's rearm cycle, and
    # `jet_profile.profiles`, read for which mission a jet flies.
    j20: dict = field(default_factory=dict)
    jet_profiles: dict = field(default_factory=dict)
    # ADR 140: only `confirm_seconds` is read here — the vision fields
    # (region_pct/green_lower/green_upper/min_pixels) belong to
    # TargetTracker, which is constructed directly from the raw config dict
    # in main.py, not through this dataclass.
    padlock_center_indicator: dict = field(default_factory=dict)
    # HLDD 015: the missiles-empty alternative to eject_and_dive. Own
    # top-level block (not nested under telemetry.eject_closed_loop) since
    # it is a sibling strategy at the same trigger, not a variation of the
    # dive itself.
    pursuit_mode: dict = field(default_factory=dict)
    # ADR 186: the special_weapon block, for the abilities aimed on the pursuit's
    # pictures (the nuke's lead diamond). The battle tick reads its own copy.
    special_weapon: dict = field(default_factory=dict)
    # ADR 246: the weapon block, for the long-range weapon switch.
    weapon: dict = field(default_factory=dict)
    # HLDD 005 Sustained-Hold Actuation (2026-09-23): Controller only reads
    # tracking.sustained_hold_enabled from this — every other tracking.* tuning
    # value (deadband, kp, ...) still flows in per-call from whichever caller
    # reads it (TrackingHudHandler owns that for the ambient path), not from
    # here. This field exists solely so the two callers that pass no explicit
    # kwargs today (_eject_heatdive_loop, pursue_and_engage) have a way to know
    # the flag at all.
    tracking: dict = field(default_factory=dict)

    @classmethod
    def from_config(cls, cfg: dict | None, **overrides) -> "ControllerConfig":
        """Build from a validated `config.yaml` mapping.

        `overrides` applies run-mode flags the YAML cannot know about (replay
        mode, capture mode). Unknown override names raise `TypeError` here
        rather than being silently ignored — the same fail-fast contract the
        config schema enforces on the YAML side.
        """
        cfg = cfg or {}
        mission = cfg.get("mission", {}) or {}
        bt = cfg.get("behavior_tree", {}) or {}
        j20 = cfg.get("j20_mission", {}) or {}
        debug = cfg.get("debug", {}) or {}

        base = cls(
            weapon_loop_interval=float(mission.get("weapon_loop_interval", 0.5)),
            starting_max_wait_s=float(mission.get("starting_max_wait_s", 90.0)),
            starting_signal=str(mission.get(
                "starting_signal", schema_default("mission.starting_signal"))),
            starting_health_probe_interval_s=float(
                mission.get("starting_health_probe_interval_s", 0.4)),
            good_luck_wait_s=float(mission.get("good_luck_wait_s", 13.0)),
            good_luck_bypass_on_alive=bool(mission.get("good_luck_bypass_on_alive", True)),
            capture_stale_inject_s=float(mission.get("capture_stale_inject_s", 10.0)),
            j20_turn_guard_s=float(mission.get("j20_turn_guard_s", 10.0)),
            default_mission=str(mission.get("default_mission", "j20")),
            target_painting_mode=bool(j20.get("target_painting_mode", False)),
            capture_with_overlay=bool(debug.get("capture_with_overlay", True)),
            telemetry=cfg.get("telemetry", {}) or {},
            missile_evade=bt.get("missile_evade", {}) or {},
            climb=bt.get("climb", {}) or {},
            afterburner_cruise=bt.get("afterburner_cruise", {}) or {},
            stall_prevention=bt.get("stall_prevention", {}) or {},
            fuel=cfg.get("fuel", {}) or {},
            acs=cfg.get("acs_mission", {}) or {},
            j20=j20,
            jet_profiles=(cfg.get("jet_profile", {}) or {}).get("profiles", {}) or {},
            padlock_center_indicator=cfg.get("padlock_center_indicator", {}) or {},
            pursuit_mode=cfg.get("pursuit_mode", {}) or {},
            special_weapon=cfg.get("special_weapon", {}) or {},
            weapon=cfg.get("weapon", {}) or {},
            tracking=cfg.get("tracking", {}) or {},
            clear_path=cfg.get("clear_path", {}) or {},
            approach_brake=cfg.get("approach_brake", {}) or {},
        )
        if not overrides:
            return base
        known = {f for f in base.__dataclass_fields__}
        unknown = sorted(set(overrides) - known)
        if unknown:
            raise TypeError(
                f"ControllerConfig.from_config got unknown override(s): {unknown}. "
                f"Known fields: {sorted(known)}"
            )
        return replace(base, **overrides)
