"""Declarative schema and startup validation for `config.yaml`.

Closes Future 002 finding A-03. The failure this exists to prevent has already
happened in production once (code review 015): every value under
`behavior_tree.missile_evade` silently equalled its in-code default, because the
config is read through `cfg.get(key, default)` chains that cannot distinguish
"key absent" from "key misspelled". The British/American pair
`max_manoeuvre_s` / `max_maneuver_s` is the exact shape of the trap — the edit
appears to land, the gate passes, and the aircraft flies the old value.

The fix is deliberately narrow. This module does **not** replace the dict
interface or inject defaults, because either would change runtime behaviour
across ~200 call sites for no correctness gain. It validates the loaded mapping
against a declared shape and refuses to start on:

- an **unknown key** at any depth (with a did-you-mean suggestion),
- a **wrong type** for a known key,
- a value outside a **declared range**, and
- a **missing required key**.

Keeping the declared shape in one file also makes the config self-documenting:
the schema is the only place that lists every key the program actually reads.

Adding a config key means adding it here in the same change. That coupling is
the point — a key that is not in the schema is a key that fails at startup, so
the schema cannot silently fall behind the YAML.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field

# `bool` is a subclass of `int` in Python, so INT/NUMBER checks must reject it
# explicitly or `enabled: true` would satisfy a numeric leaf.
NUMBER = (int, float)


class ConfigError(ValueError):
    """Raised when config.yaml does not match the declared schema."""


# CR-018-16: a leaf may carry its key's one default. The schema still injects
# nothing into the loaded config (see the module docstring); a reader asks for the
# default with `schema_default("section.key")` instead of writing its own literal.
NO_DEFAULT = object()


@dataclass(frozen=True)
class Leaf:
    """A scalar or list value."""

    types: tuple = (object,)
    choices: tuple | None = None
    minimum: float | None = None
    maximum: float | None = None
    item_types: tuple | None = None   # for lists: allowed element types
    length: int | None = None         # for lists: exact required length
    allow_none: bool = False
    default: object = NO_DEFAULT      # CR-018-16: this key's one default


@dataclass(frozen=True)
class Section:
    """A mapping with a fixed, known set of child keys."""

    children: dict = field(default_factory=dict)
    required: frozenset = frozenset()


@dataclass(frozen=True)
class MapOf:
    """A mapping with caller-defined keys, all sharing one value schema.

    Used for `crops:`, where the key names are calibration targets rather than
    program constants, so unknown-key rejection does not apply to the keys —
    only to the shape of each value.
    """

    value: object


def _num(minimum=None, maximum=None) -> Leaf:
    return Leaf(types=NUMBER, minimum=minimum, maximum=maximum)


def _int(minimum=None, maximum=None) -> Leaf:
    return Leaf(types=(int,), minimum=minimum, maximum=maximum)


BOOL = Leaf(types=(bool,))
STR = Leaf(types=(str,))
FRACTION = _num(0.0, 1.0)
SECONDS = _num(0.0)
_STR_LIST = Leaf(types=(list,), item_types=(str,))
# ADR 173/186: what spends a special weapon; special_weapon.TRIGGERS is the same
# tuple (tests/test_aimed_ability.py checks), kept here so the schema stays numpy-free.
SPECIAL_WEAPON_TRIGGERS = ("incoming", "low_flares", "low_fuel", "gun_heat", "ready",
                           "lead_aligned", "charged", "hold_to_empty", "hold_for",
                           "hold_while_incoming", "hold_while_steering",
                           "pursuit_in_range", "hold_until_shot")
_NUM_LIST = Leaf(types=(list,), item_types=NUMBER)
_HSV = Leaf(types=(list,), item_types=(int,), length=3)


_CROP = Section(
    children={
        "coords": Leaf(types=(list,), item_types=(list,), length=2),
        "text": _STR_LIST,
    },
    required=frozenset({"coords"}),
)


# The missions a launch can name; ADR 160 leaves acs (was su30) and j20.
_MISSIONS = ("j20", "acs")

# Design 011 (ACS Mode) step 1. Profile names are caller-defined (like
# `crops:`), not fixed schema keys — MapOf, not Section, for the same reason.
# ADR 171: `match` is the start of the jet's name on the lobby label, and a jet
# it matches flies `mission` instead of mission.default_mission.
_JET_PROFILE = Section(children={
    "has_padlock": BOOL,
    "match": STR,
    "mission": Leaf(types=(str,), choices=_MISSIONS),
    # ADR 173: the jet's special weapon on `q` and the trigger that spends it.
    # `flares_at` is the low_flares trigger's count (the J-20's flare reload at 1,
    # operator, 2026-11-02). Absent: no special-weapon press on this jet.
    "special_weapon": Section(children={
        "ability": STR,
        # "none" (ADR 197): this jet never presses `q`, whatever its glyph.
        "trigger": Leaf(types=(str,), choices=SPECIAL_WEAPON_TRIGGERS + ("none",)),
        "flares_at": _int(0),
        # low_fuel: the afterburner fuel percentage at or under which it fires.
        "fuel_at": _num(0, 100),
        # lead_aligned (ADR 186): the colour of the ability's lead diamond.
        "lead": Leaf(types=(str,), choices=("green", "yellow")),
        # hold_for (ADR 207): how long `q` is held, in seconds.
        "hold_s": _num(0.1, 30),
        # pursuit_in_range (ADR 243): the pursued target's range, in km, under which
        # it is pressed.
        "max_range_km": _num(0.1, 20),
        # hold_until_shot (ADR 276): seconds `q` stays down after a shot, per km.
        "s_per_km": _num(0.1, 10),
        "shots": _int(1),            # ADR 277: missiles in one hold, full health
        "shots_half": _int(1),       # and at half health or less
    }, required=frozenset({"ability", "trigger"})),
    # Operator, 2026-11-16: the jet's auxiliary feature on `w` (was the wing
    # sweep), pressed once a life when the missile count reads `missiles_at` or
    # fewer (the KF-21's drone into defense mode at 3), or, with `on_incoming`, on
    # the life's first incoming missile alert if that comes first. Absent: no press.
    "auxiliary_feature": Section(children={
        "trigger": Leaf(types=(str,), choices=("low_missiles",)),
        "missiles_at": _int(0),
        "on_incoming": BOOL,
    }, required=frozenset({"trigger", "missiles_at"})),
    # ADR 198 (operator, 2026-11-20, the KF-21): flares go out on an incoming
    # alert only while the special weapon's icon is greyed out (not READY).
    # Absent or false: flares on every alert, as before.
    "flares_only_when_special_grey": BOOL,
    # ADR 248 (operator, 2026-12-22): a swing-wing jet; `w` sweeps its wings
    # (wing_sweep.py). Not with auxiliary_feature, which also presses `w`.
    "wing_sweep": BOOL,
    # Design 021 hit counter rev 7: the largest rise of the damage text that
    # is the gun's on this jet. Absent: gun_damage.GUN_STEP_MAX.
    "gun_step_max": _num(1),
})

# capture_budget: 0 = unlimited for that dimension.
_CAPTURE_BUDGET = Section(children={"max_files": _int(0), "max_mb": _num(0)})


SCHEMA = Section(
    # "Required" means the program cannot construct itself without the key, not
    # merely that a full config would normally carry it. `region` and `monitor`
    # are needed to build Capture in every lane. `crops` deliberately is NOT
    # required: the replay smoke lane substitutes the analyzer and runs without
    # any, and a schema that rejects legitimate partial configs is a schema
    # people disable.
    required=frozenset({"region", "monitor"}),
    children={
        "unattended_mode": BOOL,
        "accept_invite": BOOL,
        "jet_profile": Section(children={
            "active": STR,
            "profiles": MapOf(_JET_PROFILE),
        }),
        # Upper bound is a sanity guard (a tick slower than a minute is a typo);
        # no lower bound beyond non-negative — the replay lanes tick at 0.01.
        "loop_interval_sec": _num(0.0, 60.0),
        "monitor": _int(0),
        "region": Section(
            children={
                "left": _int(),
                "top": _int(),
                "width": _int(1),
                "height": _int(1),
            },
            required=frozenset({"left", "top", "width", "height"}),
        ),
        "game_window_offset": Section(
            children={
                "x": Leaf(types=(int,), allow_none=True),
                "y": Leaf(types=(int,), allow_none=True),
            },
        ),
        # The game's full map, opened with `m`: a north-up disc in the middle
        # of the screen with the own icon at its true place (wingman/full_map.py).
        # Sizes are fractions of the frame height (radius_frac) or of the disc's
        # radius; areas are fractions of the radius squared. Measured on two
        # pictures at 1920 by 1200, two of 2026-10-04.
        "full_map": Section(children={
            "enabled": Leaf(types=(bool,), default=True),
            "radius_frac": Leaf(types=NUMBER, minimum=0.1, maximum=0.5, default=0.3944),
            # The orange N at the top of the rim: where its middle is, how wide
            # a window to look in, its colour and its size.
            "n_offset_frac": Leaf(types=NUMBER, minimum=1, maximum=1.3, default=1.052),
            "n_window_frac": Leaf(types=NUMBER, minimum=0.01, maximum=0.3, default=0.09),
            "n_hsv_lower": Leaf(types=(list,), item_types=(int,), length=3,
                                default=[15, 160, 180]),
            "n_hsv_upper": Leaf(types=(list,), item_types=(int,), length=3,
                                default=[25, 255, 255]),
            "n_min_area_frac": Leaf(types=NUMBER, minimum=0, default=0.002),
            "n_max_area_frac": Leaf(types=NUMBER, minimum=0, default=0.008),
            # The N must be alone: out to n_clear_frac from its middle there
            # may be no more orange than n_around_max of the N's own area.
            # That is what tells it from canyon rock at the top of the screen.
            "n_clear_frac": Leaf(types=NUMBER, minimum=0.05, maximum=0.5, default=0.2),
            "n_around_max": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.25),
            # The compass ring round the disc, for `covering` only. It is
            # see-through: 0.80 to 0.92 of it reads dark over a dark scene and
            # about 0.6 over bright cloud, against 0.10 or less with no map.
            "ring_inner_frac": Leaf(types=NUMBER, minimum=1, maximum=1.3, default=1.035),
            "ring_outer_frac": Leaf(types=NUMBER, minimum=1, maximum=1.3, default=1.075),
            "ring_dark_v": Leaf(types=(int,), minimum=0, maximum=255, default=120),
            "ring_dark_share": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.6),
            # The own icon: pure white, about 0.0005 of the radius squared.
            "icon_max_s": Leaf(types=(int,), minimum=0, maximum=255, default=30),
            "icon_min_v": Leaf(types=(int,), minimum=0, maximum=255, default=235),
            "icon_min_area_frac": Leaf(types=NUMBER, minimum=0, default=0.00018),
            "icon_max_area_frac": Leaf(types=NUMBER, minimum=0, default=0.0027),
            # The green view cone, for the heading. Friendly markers are green
            # too, and far smaller.
            "cone_hsv_lower": Leaf(types=(list,), item_types=(int,), length=3,
                                   default=[35, 60, 60]),
            "cone_hsv_upper": Leaf(types=(list,), item_types=(int,), length=3,
                                   default=[85, 255, 255]),
            "cone_min_area_frac": Leaf(types=NUMBER, minimum=0, default=0.004),
            "cone_max_dist_frac": Leaf(types=NUMBER, minimum=0, default=0.45),
        }),
        "enemy_hsv": Section(children={"lower": _HSV, "upper": _HSV}),
        # Design 010 instrumentation
        "return_to_battle": Section(children={
            # x1, y1, x2, y2 as screen fractions
            "region": Leaf(types=(list,), item_types=NUMBER, length=4),
            "min_red_frac": FRACTION,
            "ocr_region": Leaf(types=(list,), item_types=NUMBER, length=4),
            "text": Leaf(types=(list,), item_types=(str,)),
        }),
        "crops": MapOf(_CROP),

        # ADR 084
        "stall_recovery": Section(children={
            "action_after_s": SECONDS,
            "unready_dwell_s": SECONDS,
            # A squad lobby (READY shown, not PLAY) with no battle this long
            # also leaves the squad, whatever the button reads.
            "squad_no_battle_s": Leaf(types=NUMBER, minimum=0, default=900.0),
            # Top and bottom of the band (screen fractions) searched for the
            # red X in the PARTY panel; the X moves down as the panel grows.
            "red_x_search_y": Leaf(types=(list,), item_types=NUMBER, length=2,
                                   default=[0.12, 0.75]),
            "scan_interval_s": SECONDS,
            "play_click_delay_s": SECONDS,
            "leave_click_delay_s": SECONDS,
            "cooldown_s": SECONDS,
        }),

        # ADR 074
        "unknown_anomaly": Section(children={
            "screenshot_after_s": SECONDS,
            "recapture_interval_s": SECONDS,
            "max_per_episode": _int(0),
            "dismiss_grace_s": SECONDS,
            "dir": STR,
            "stuck_warn_interval_s": SECONDS,
            "stuck_warn_max_interval_s": SECONDS,
        }),

        # ADR 146 (2026-09-24) — see config.yaml's own comment on this block.
        "game_unknown_close": Section(children={
            "enabled": BOOL,
            "min_stuck_s": SECONDS,
            "retry_interval_s": SECONDS,
            "max_clicks": _int(0),
            "min_score": FRACTION,
        }),

        "respawn_detection": Section(children={
            "use_ocr": BOOL,
            "use_gpu": BOOL,
            "ocr_cooldown": SECONDS,
            "text_hsv_lower": _HSV,
            "text_hsv_upper": _HSV,
            "mode": Leaf(types=(str,), choices=("ocr", "template", "dual")),
        }),

        # ADR 253: the OCR pool, sized to the machine (wingman/ocr_pool.py).
        "ocr_pool": Section(children={
            "workers": Leaf(types=(int,), minimum=1, default=13),
            "torch_threads": Leaf(types=(int,), minimum=0, default=0),
            "reserve_cpus": Leaf(types=(int,), minimum=0, default=4),
        }),

        # ADR 080 / SAF-004
        "health": Section(children={
            "death_no_digits_s": SECONDS,
            "max_plausible": _int(1),
            "value_confirm_window": _int(1),
            "value_confirm_tolerance": _num(0),
            "death_no_confirmed_s": SECONDS,
            "decline_evidence_drop": _num(0),
            "decline_evidence_window_s": SECONDS,
            "dropout_capture": Section(children={
                "enabled": BOOL,
                "capture_after_s": SECONDS,
                "recapture_interval_s": SECONDS,
                "max_per_session": _int(0),
                "dir": STR,
            }),
            # ADR 137 D7: the dropout_capture episode above explicitly
            # excludes this window (telemetry_hud_live() gates it out as a
            # "death/menu gap, not a dropout") — this is that excluded case,
            # captured on purpose instead of skipped.
            "respawn_stall_capture": Section(children={
                "enabled": BOOL,
                "capture_after_s": SECONDS,
                "recapture_interval_s": SECONDS,
                "max_per_session": _int(0),
                "dir": STR,
            }),
        }),

        # ADR 248: the swing-wing jets' wing sweep on `w` (wingman/wing_sweep.py).
        "wing_sweep": Section(children={
            # false: no press; the glyph is still read and the round line logged.
            "enabled": Leaf(types=(bool,), default=True),
            # Reads in a row that must agree before the wing state changes.
            "confirm_reads": Leaf(types=(int,), minimum=1, default=2),
            # A read older than this is no reading.
            "stale_after_s": Leaf(types=NUMBER, minimum=0, default=5.0),
            # The glyph's width over its length: under it swept, from it spread.
            "split_ratio": Leaf(types=NUMBER, minimum=0.1, maximum=2, default=0.78),
            # A pursued target under this spreads the wings (one reading).
            "spread_under_km": Leaf(types=NUMBER, minimum=0, maximum=20, default=2.0),
            # At or past this, on far_reads readings in a row, sweeps them back.
            "swept_from_km": Leaf(types=NUMBER, minimum=0, maximum=20, default=2.5),
            "far_reads": Leaf(types=(int,), minimum=1, default=2),
            # A near reading holds the near side this long: a target around 2 km
            # makes at most one spread and sweep-back pair in this time.
            "near_hold_s": Leaf(types=NUMBER, minimum=0, default=10.0),
            # D3 rules 3 and 4: nothing sweeps back under this HUD speed (kph).
            "sweep_from_kph": Leaf(types=NUMBER, minimum=0, maximum=3000, default=650),
            # The game ignores `w` for about 3 s after a press.
            "min_interval_s": Leaf(types=NUMBER, minimum=0, default=3.5),
            # A press the reading has not answered by then is repeated, up to
            # max_presses for one wanted state.
            "retry_s": Leaf(types=NUMBER, minimum=0, default=4.5),
            "max_presses": Leaf(types=(int,), minimum=1, default=2),
        }),

        # ADR 180 D1: the selected weapon, by its name on the weapon panel.
        "weapon": Section(children={
            "enabled": Leaf(types=(bool,), default=True),
            # A reading older than this is no reading: `f` is tapped.
            "stale_after_s": Leaf(types=NUMBER, minimum=0, default=6.0),
            # FR-012: battle seconds without a usable count or weapon-name read
            # before a WARNING says the crop is off the HUD. 0 = no warning.
            "panel_silent_warn_s": Leaf(types=NUMBER, minimum=0, default=120.0),
            # ADR 246: switch to the long-range rack for a target past min_km.
            "long_range_switch": Section(children={
                "enabled": Leaf(types=(bool,), default=True),
                "min_km": Leaf(types=NUMBER, minimum=0.1, maximum=20, default=2.0),
                "confirm_reads": Leaf(types=(int,), minimum=1, default=2),
                "settle_s": Leaf(types=NUMBER, minimum=0, default=3.0),
                "empty_reads": Leaf(types=(int,), minimum=1, default=3),
            }),
            # Class name -> how `f` fires it, its range (ADR 246) and the words
            # its weapons' names contain. Tried in order; a name in no class is
            # tapped.
            "classes": MapOf(Section(children={
                "fire": Leaf(types=(str,), choices=("tap", "hold_on_lead")),
                "range": Leaf(types=(str,), choices=("short", "long")),
                "names": _STR_LIST,
            }, required=frozenset({"fire", "names"}))),
        }),
        # ADR 173: the special weapon's ring reader and press policy.
        "special_weapon": Section(children={
            "enabled": Leaf(types=(bool,), default=True),
            "sectors": Leaf(types=(int,), minimum=4, default=16),
            "min_lit_sectors": Leaf(types=(int,), minimum=1, default=14),
            # A ring partly under a coloured HUD marker: this many lit, and the
            # covered sectors making up min_lit_sectors, also reads READY.
            "min_lit_when_covered": Leaf(types=(int,), minimum=1, default=13),
            "min_value": Leaf(types=NUMBER, minimum=0, maximum=255, default=200),
            "max_saturation": Leaf(types=NUMBER, minimum=0, maximum=255, default=60),
            "inside_margin": Leaf(types=NUMBER, minimum=0, default=40),
            "outside_margin": Leaf(types=NUMBER, minimum=0, default=8),
            "stale_after_s": Leaf(types=NUMBER, minimum=0, default=5.0),
            "press_retry_s": Leaf(types=NUMBER, minimum=0, default=3.0),
            "max_presses": Leaf(types=(int,), minimum=1, default=2),
            # Crops of a READY dropping to a partial ring (a press or a misread).
            "capture_dir": Leaf(types=(str,), default="test_screenshots/special_weapon/live"),
            "capture_max": Leaf(types=(int,), minimum=0, default=40),
            # The overlap of a glyph with its template that counts as a match.
            "glyph_min_iou": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.85),
            # The gun heat bar's fill at which the gun cool-down is pressed
            # (operator, 2026-11-15: "when the overheat indicator reaches 80%").
            "gun_heat_at": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.8),
            # The refuel's afterburner fuel percentage when its row sets none.
            "refuel_fuel_at": Leaf(types=NUMBER, minimum=0, maximum=100, default=50),
            # ADR 203: the longest a hold_to_empty ability holds `q` when the fuel
            # never reads empty (an unread or misread fuel gauge).
            "hold_max_s": Leaf(types=NUMBER, minimum=1, default=30.0),
            # ADR 234: a hold_while_incoming ability lets go of `q` after this many
            # incoming detection passes in a row have not seen the warning.
            "incoming_clear_passes": Leaf(types=(int,), minimum=1, default=2),
            # ADR 276, hold_until_shot: how long a target out of view, and a range read
            # off it, still count; and the range a shot with no reading counts as.
            "shot_target_memory_s": Leaf(types=NUMBER, minimum=0, default=5.0),
            "shot_unread_km": Leaf(types=NUMBER, minimum=0, maximum=20, default=3.0),
            # ADR 190: what a lit glyph with no row in `abilities` does ("other"):
            # a non-aimed trigger, or "none" to leave unknown abilities unpressed.
            "unknown_trigger": Leaf(types=(str,), default="ready",
                                    choices=("none",) + tuple(
                                        t for t in SPECIAL_WEAPON_TRIGGERS
                                        if t != "lead_aligned")),
            # ADR 186: the abilities known by their glyph on any jet.
            "abilities": MapOf(Section(children={
                "glyph": STR,
                "trigger": Leaf(types=(str,), choices=SPECIAL_WEAPON_TRIGGERS),
                "flares_at": _int(0),
                "fuel_at": _num(0, 100),
                "lead": Leaf(types=(str,), choices=("green", "yellow")),
                # charged (ADR 199): the lit ring sectors at or above which it is
                # pressed; 1 is any charge at all.
                "charge_at": _int(1),
                # hold_for (ADR 207): how long `q` is held, in seconds.
                "hold_s": _num(0.1, 30),
                # pursuit_in_range (ADR 243): the pursued target's range, in km,
                # under which it is pressed.
                "max_range_km": _num(0.1, 20),
                # hold_until_shot (ADR 276): seconds `q` stays down after a missile goes,
                # for each km to the target.
                "s_per_km": _num(0.1, 10),
                # and the missiles one hold lets go (ADR 277), at a target with full
                # health and at one with half or less; absent, as many as go.
                "shots": _int(1),
                "shots_half": _int(1),
            }, required=frozenset({"glyph", "trigger"}))),
            # ADR 186: an ability fired on its lead diamond.
            "aimed": Section(children={
                "enabled": Leaf(types=(bool,), default=True),
                "search_px": Leaf(types=NUMBER, minimum=20, default=600),
                "min_score": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.65),
                "memory_s": Leaf(types=NUMBER, minimum=0, default=0.45),
                "fire_px": Leaf(types=NUMBER, minimum=1, default=60),
            }),
        }),

        "fuel": Section(children={
            "stale_after_s": SECONDS,
            "rearm_margin_pct": _num(0, 100),
        }),

        "incoming_detection": Section(children={
            "incoming_template_matching_enabled": BOOL,
            "incoming_template_threshold": FRACTION,
            "incoming_template_near_threshold_low": FRACTION,
            "incoming_template_near_threshold_high": FRACTION,
            "incoming_template_fallback_to_ocr": BOOL,
            "incoming_fallback_tokens": _STR_LIST,
            "incoming_template_telemetry_info": BOOL,
            "incoming_debounce_ms": _num(0),
            "incoming_template_scales": _NUM_LIST,
            "incoming_template_sources": _STR_LIST,
            # ADR 254: how often the flare trigger looks for a new detection; 0 = no thread
            "flare_trigger_poll_s": Leaf(types=NUMBER, minimum=0, default=0.025),
        }),

        "mission": Section(children={
            # SAF-001
            "manual_takeover": Section(children={"persist_through_respawn": BOOL}),
            "weapon_loop_interval": SECONDS,
            "no_missiles_consecutive_required": _int(1),
            "no_missiles_abort_grace_s": SECONDS,
            "starting_stalled_reclassify_after_s": SECONDS,
            "respawn_clear_stability_s": SECONDS,
            "starting_max_wait_s": SECONDS,
            "startup_stall_exit_after_s": SECONDS,
            # ADR 189: what tells wingman a match has started. hud = health, speed
            # and altitude read off the HUD, no key pressed; good_luck = the old
            # loop that taps 'u' (the Good Luck emote) and OCRs the chat reply.
            "starting_signal": Leaf(types=(str,), choices=("hud", "good_luck"),
                                    default="hud"),
            "good_luck_wait_s": SECONDS,
            "good_luck_bypass_on_alive": BOOL,
            "starting_health_probe_interval_s": SECONDS,
            "capture_stale_inject_s": SECONDS,
            "j20_turn_guard_s": SECONDS,   # ADR 132
            # ADR 144: which mission battle entry launches; ADR 145 makes the
            # start hotkey (Home, ADR 212) launch it too; ADR 160 leaves acs (was su30) and j20
            "default_mission": Leaf(types=(str,), choices=_MISSIONS),
            "padlock_spread_missiles": _int(0),
            # ADR 137 D5, pre_crash_buffer_s/pre_crash_freshness_s/
            # pre_crash_lookback_s added D8
            "crash_capture": Section(children={
                "enabled": BOOL,
                "max_per_session": _int(0),
                "pre_crash_buffer_s": SECONDS,
                "pre_crash_freshness_s": SECONDS,
                "pre_crash_lookback_s": SECONDS,
                # ADR 143: enemy_fire_lookback_s/terrain_lookback_s
                "enemy_fire_lookback_s": SECONDS,
                "terrain_lookback_s": SECONDS,
                "dir": STR,
            }),
            # ADR 047 waiting-state fallback (read in tick_handlers.py)
            "waiting_fallback_enabled": BOOL,
            "waiting_fallback_diff_threshold": FRACTION,
            "waiting_fallback_score_threshold": _int(0),
            "waiting_fallback_consecutive_required": _int(1),
            "waiting_fallback_min_elapsed_s": SECONDS,
            "play_reclick_interval": SECONDS,
            "play_reclick_missed_interval": SECONDS,
        }),

        "startup_state_detection": Section(children={
            "unknown_max_wait_s": SECONDS,
            "debounce_consecutive_required": _int(1),
        }),

        "debug": Section(children={
            "show_window": BOOL,
            "show_grid_highlighted": BOOL,
            "draw_markers": BOOL,
            "capture_with_overlay": BOOL,
            "debug_output_dir": STR,
        }),

        "j20_mission": Section(children={
            "target_painting_mode": BOOL,
            "attack_mode_dry_run": BOOL,
            "min_safe_altitude": _num(0),
            "bearing_deadzone_deg": _num(0, 180),
            "short_ring_min_count": _int(0),
            "ring_debounce_ticks": _int(0),
            "ema_reseed_angle_deg": _num(0, 360),
            "rear_commit_deg": _num(0, 360),
            "rear_release_deg": _num(0, 360),
            "orbit_direction": Leaf(types=(str,), choices=("left", "right")),
            "orbit_roll_hold_s": SECONDS,
            "orbit_roll_interval_s": SECONDS,
            "coarse_kp": _num(0),
            "coarse_min_hold_s": SECONDS,
            "coarse_max_hold_s": SECONDS,
            "coarse_cooldown_s": SECONDS,
            # ADR 171: mission_j20's rearm cycle
            "resupply_return": Leaf(types=(bool,), default=True),
            "descent_alt_m": Leaf(types=NUMBER, minimum=0, default=4000),
            "descent_angle_deg": Leaf(types=NUMBER, minimum=-90, maximum=0, default=-20),
            "descent_tolerance_deg": Leaf(types=NUMBER, minimum=0, default=5),
            "descent_pulse_s": Leaf(types=NUMBER, minimum=0, default=0.6),
            "descent_max_s": Leaf(types=NUMBER, minimum=0, default=90.0),
            "descent_min_pull_kph": Leaf(types=NUMBER, minimum=0, default=450),
            "descent_observe_s": Leaf(types=NUMBER, minimum=0, default=5.0),
            "resume_alt_m": Leaf(types=NUMBER, minimum=0, default=4000),
            "climb_back_max_s": Leaf(types=NUMBER, minimum=0, default=90.0),
            "ceiling_alt_m": Leaf(types=NUMBER, minimum=0, default=5500),
            "ceiling_path_deg": Leaf(types=NUMBER, minimum=0, default=5),
            "climb_max_pitch_deg": Leaf(types=NUMBER, minimum=0, maximum=90, default=35),
            "climb_max_rate": Leaf(types=NUMBER, minimum=0, default=250),
            "climb_pulse_s": Leaf(types=NUMBER, minimum=0, default=0.5),
            "ceiling_pulse_s": Leaf(types=NUMBER, minimum=0, default=0.4),
            "burner_max_kph": Leaf(types=NUMBER, minimum=0, default=1500),
            "burner_rearm_kph": Leaf(types=NUMBER, minimum=0, default=1300),
            "acs_share": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.0),
        }),

        # ADR 144: mission_acs, ACS_MISSION (mission_su30 until ADR 160)
        "acs_mission": Section(children={
            "climb_alt_m": _num(0),
            # ADR 147: the hard altitude floor while acs is in play; absent
            # leaves the tree's own floor and sustain band in charge.
            "alt_floor_m": _num(0),
            "climb_max_s": SECONDS,
            "nose_angle_deg": _num(-90, 90),
            "angle_tolerance_deg": _num(0, 90),
            "angle_confirm_reads": _int(1),
            "angle_pulse_s": SECONDS,
            "angle_max_s": SECONDS,
            "tick_s": SECONDS,
            "lock_timeout_s": SECONDS,
            "yield_to_target": BOOL,   # operator, 2026-09-26
            # ADR 191: seconds each life flies level looking for a target
            # before mission_acs climbs; 0 = climb at once, as before.
            "target_watch_s": Leaf(types=NUMBER, minimum=0, default=2.0),
            # ADR 191 D7: the spawn guard spawns an acs life level instead of
            # pulsing nose-up (D4). Off: it raised terrain deaths.
            "spawn_watch_only": Leaf(types=(bool,), default=False),
            # ADR 204: the share of rounds whose lives skip the start climb when the
            # terrain service's level path is clear for start_level_horizon_s; the
            # wait is how long past the watch a life flies level for a fix. 0: off.
            "start_skip_share": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.0),
            # ADR 211: `thompson` draws a live run's rounds at the share that
            # scripts/trial-shares.py wrote after the last session
            # (test_screenshots/trials/start_climb.json); `fixed`, or a missing
            # file, draws at start_skip_share. The share stays inside
            # start_skip_floor .. 1 - start_skip_floor and moves at most
            # start_skip_max_step for every start_skip_step_rounds new rounds.
            "start_skip_allocation": Leaf(types=(str,), choices=("fixed", "thompson"),
                                          default="fixed"),
            "start_skip_floor": Leaf(types=NUMBER, minimum=0, maximum=0.5, default=0.05),
            "start_skip_max_step": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.10),
            "start_skip_step_rounds": Leaf(types=NUMBER, minimum=1, default=30),
            "start_level_horizon_s": Leaf(types=NUMBER, minimum=1, maximum=30, default=8.0),
            "start_terrain_wait_s": Leaf(types=NUMBER, minimum=0, maximum=10, default=2.0),
            "start_fix_max_age_s": Leaf(types=NUMBER, minimum=0.1, maximum=10, default=2.0),
            # ADR 204: a start climb a target cut short brings the nose into this
            # band before the pursuit, for at most recover_nose_max_s. 0 s: off.
            "recover_nose_min_deg": Leaf(types=NUMBER, minimum=-90, maximum=90, default=-15.0),
            "recover_nose_max_deg": Leaf(types=NUMBER, minimum=-90, maximum=90, default=0.0),
            "recover_nose_max_s": Leaf(types=NUMBER, minimum=0, maximum=30, default=0.0),
        }),

        # ADR 024 / 070 / 073 / 076 / 081 / 083
        "behavior_tree": Section(children={
            "mode": Leaf(types=(str,), choices=("off", "shadow", "active")),
            "disengage_after_s": SECONDS,
            "disengage_hold_s": SECONDS,
            "evade_hold_s": SECONDS,
            "evade_health_threshold": Leaf(types=NUMBER, allow_none=True),
            "missile_evade": Section(children={
            "afterburner_clear_s": _num(0),   # ADR 128 / FR-008
            "afterburner_max_s": _num(0),
                "enabled": BOOL,
                "clear_seconds": SECONDS,
                "min_clear_samples": _int(1),
                # British spelling is load-bearing: the American variant was the
                # silent-default trap this whole module exists to catch.
                "max_manoeuvre_s": SECONDS,
                "max_hold_s": SECONDS,
                "pitch_down": BOOL,
                # FR-011 / ADR 164: roll-right through each flare burst, held this
                # long after its last flare, and at most flare_roll_max_s.
                "flare_roll_after_s": Leaf(types=NUMBER, minimum=0, default=2.0),
                "flare_roll_max_s": Leaf(types=NUMBER, minimum=0, default=15.0),
                # ADR 250: in a `short` round (share; 0 = off) a roll begun while the
                # chase had its target within view_s lets go of the key at max_s, and
                # its wait goes on, so the same warning starts no second roll.
                "chase_roll": Section(children={
                    "share": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.0),
                    "max_s": Leaf(types=NUMBER, minimum=0, default=1.5),
                    "view_s": Leaf(types=NUMBER, minimum=0, default=2.0),
                }),
            }),
            # ADR 134: hold the afterburner whenever fuel is above the floor
            # and nothing higher-priority (eject/evade/climb) needs the key.
            "afterburner_cruise": Section(children={
                "enabled": BOOL,
                "min_fuel_pct": _num(0, 100),
                "rearm_fuel_pct": _num(0, 100),
                "confirm_reads": _int(1),
            }),
            # Phase 1 (operator directive): release the airbrake and hold
            # the afterburner whenever speed drops below the floor.
            "stall_prevention": Section(children={
                "enabled": BOOL,
                "min_speed_kph": _num(0),
                "confirm_reads": _int(1),
            }),
            "boundary": Section(children={
                "turn_frac": FRACTION,
                "recede_frac": FRACTION,
                "hold_s": _num(0),
                "release_frac": FRACTION,
                "min_clear_frac": FRACTION,
                "blind_ticks": _int(0),
                "entry_ratio": FRACTION,
                # ADR 171: the distances above times the speed over speed_ref_kph,
                # to max_speed_scale; 0 turns it off.
                "speed_ref_kph": Leaf(types=NUMBER, minimum=0, default=0),
                "max_speed_scale": Leaf(types=NUMBER, minimum=1, default=1.6),
            }),
            "climb": Section(children={
                "enabled": BOOL,
                "enter_below_alt": _num(0),
                "exit_above_alt": _num(0),
                "confirm_reads": _int(1),
                "max_climb_s": SECONDS,
                "pitch_pulse_s": SECONDS,
                "pulse_observe_s": SECONDS,
                "min_climb_rate": _num(0),
                "max_climb_rate": _num(0),
                "max_pitch_deg": _num(0, 90),
                "pitch_lead_s": SECONDS,
                "recover_below_time_s": Leaf(types=NUMBER, allow_none=True),
                "confirm_bypass_time_s": Leaf(types=NUMBER, allow_none=True),
                "descent_memory_s": SECONDS,
                "exit_pitch_deg": Leaf(types=NUMBER, allow_none=True),
                "exit_push_pulse_s": SECONDS,
                "exit_push_max_pulses": _int(1),
                "boundary_turn_max_s": _num(0),
                "exit_lead_s": SECONDS,
                "fuel_reserve_pct": _num(0, 100),
                "alt_floor_m": Leaf(types=NUMBER, allow_none=True),
                # ADR 159: the emergency climb brakes only while the flight path
                # is steeper than this; anywhere else its nose-up carries the
                # afterburner. null: never brake.
                "emergency_airbrake_below_deg": Leaf(
                    types=NUMBER, minimum=-90, maximum=0, allow_none=True, default=-40.0),
                # Code Review 019 cycle 21: a dive at or above this speed (KPH)
                # brakes at any angle, until it is down to the release. null: off.
                "emergency_airbrake_above_kph": Leaf(
                    types=NUMBER, minimum=0, maximum=3000, allow_none=True, default=None),
                "emergency_airbrake_release_kph": Leaf(
                    types=NUMBER, minimum=0, maximum=3000, allow_none=True, default=None),
                "spawn_guard": Section(children={
                    "enabled": BOOL,
                    "max_hold_s": SECONDS,
                    "release_overlap_s": SECONDS,
                    "pulse_s": SECONDS,
                    "observe_s": SECONDS,
                }),
                "sustain": Section(children={
                    "enabled": BOOL,
                    "enter_below_alt": _num(0),
                    "exit_above_alt": _num(0),
                    "max_climb_s": SECONDS,
                }),
                # HLDD 001 Phase 1 — trigger/debounce tuning for the forward
                # sky-occlusion detector. Detection config (crop, sky HSV)
                # lives in the top-level terrain_avoidance section instead,
                # mirroring the minimap.boundary_hsv / behavior_tree.boundary.*
                # split.
                "terrain_avoidance": Section(children={
                    "enabled": BOOL,
                    "shadow": BOOL,
                    "sky_min_frac": FRACTION,
                    "confirm_reads": _int(1),
                    "capture_max": _int(0),
                    "capture_cooldown_s": _num(0),
                    "capture_dir": STR,
                }),
                # Code Review 019 cycle 25: two terrain warnings agreeing within
                # window_s start the emergency climb, held hold_s.
                "warning_agreement": Section(children={
                    "enabled": Leaf(types=(bool,), default=False),
                    "shadow": Leaf(types=(bool,), default=True),
                    "window_s": Leaf(types=NUMBER, minimum=0, maximum=10, default=1.0),
                    "hold_s": Leaf(types=NUMBER, minimum=0, maximum=30, default=3.0),
                    # ADR 172: the share of rounds in which the agreement does not
                    # break off a resupply approach; 0 is cycle 25 as it was.
                    "resupply_holdoff_share": Leaf(types=NUMBER, minimum=0, maximum=1,
                                                   default=0.0),
                    # ADR 221: `thompson` draws a live run's rounds at the share
                    # scripts/trial-shares.py wrote from score per round
                    # (test_screenshots/trials/agree_resupply.json); `fixed`, or a
                    # missing file, draws at resupply_holdoff_share. Floor, step
                    # and step rounds as ADR 211's start_skip_ keys.
                    "resupply_holdoff_allocation": Leaf(types=(str,),
                                                        choices=("fixed", "thompson"),
                                                        default="fixed"),
                    "resupply_holdoff_floor": Leaf(types=NUMBER, minimum=0, maximum=0.5,
                                                   default=0.05),
                    "resupply_holdoff_max_step": Leaf(types=NUMBER, minimum=0, maximum=1,
                                                      default=0.10),
                    "resupply_holdoff_step_rounds": Leaf(types=NUMBER, minimum=1, default=30),
                }),
                # Code Review 019 cycle 32 (HLDD 001 part 2): the emergency climb
                # starts when a pull-out started reaction_s from now would bottom
                # out under floor_m (wingman/pullout.py).
                "pullout": Section(children={
                    "enabled": Leaf(types=(bool,), default=False),
                    "shadow": Leaf(types=(bool,), default=True),
                    "floor_m": Leaf(types=NUMBER, minimum=0, maximum=5000, default=600.0),
                    "reaction_s": Leaf(types=NUMBER, minimum=0, maximum=10, default=2.0),
                    # Cycle 36: a live alarm predicting a lowest point under this
                    # breaks the objective hold-off. null: never.
                    "bypass_holdoff_below_m": Leaf(types=NUMBER, minimum=-5000, maximum=5000,
                                                   allow_none=True, default=None),
                    # ADR 222: the share of rounds whose bypass also measures the
                    # pull-out from the rock under the latest fix, plus rock_margin_m;
                    # a fix older than rock_max_age_s leaves the fixed floor. 0: off.
                    "rock_share": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.0),
                    # ADR 231: `thompson` draws a live run's rounds at the share
                    # scripts/trial-shares.py wrote from score per round
                    # (test_screenshots/trials/pullout_floor.json); `fixed`, or a
                    # missing file, draws at rock_share. Floor, step and step rounds
                    # as ADR 221's; rock_floor is the share's floor, not a height.
                    "rock_allocation": Leaf(types=(str,), choices=("fixed", "thompson"),
                                            default="fixed"),
                    "rock_floor": Leaf(types=NUMBER, minimum=0, maximum=0.5, default=0.05),
                    "rock_max_step": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.10),
                    "rock_step_rounds": Leaf(types=NUMBER, minimum=1, default=30),
                    "rock_margin_m": Leaf(types=NUMBER, minimum=0, maximum=2000, default=150.0),
                    "rock_max_age_s": Leaf(types=NUMBER, minimum=0, maximum=30, default=3.0),
                    # ADR 230: the same check on each new picture, read by glyph
                    # (wingman/fast_pullout.py), in shadow, with its own reaction
                    # allowance.
                    "fast_shadow": Leaf(types=(bool,), default=True),
                    "fast_reaction_s": Leaf(types=NUMBER, minimum=0, maximum=10, default=0.75),
                }),
            }),
            # HLDD 013 Phase 1: TACTIC_ATTACK_SUPPORT's fallback roll — own
            # gain/hold-time knobs, independent of j20_mission's coarse_kp/
            # coarse_min_hold_s/etc (see the HLDD's Actuation section for why
            # this must not resolve to self._ctl_cfg's combat tuning).
            "attack_support": Section(children={
                "seek_center_deadzone_deg": _num(0, 180),   # matches bearing_deadzone_deg's range
                "seek_center_kp": _num(0),
                "seek_center_min_hold_s": SECONDS,
                "seek_center_max_hold_s": SECONDS,
                "seek_center_cooldown_s": SECONDS,
            }),
        }),

        "minimap": Section(children={
            "boundary_median_age_s": _num(0),   # ADR 113
            "blind_capture_max": _int(0),       # ADR 117
            "blind_capture_interval_s": _num(0),
            "minimap_present_min_px": _int(0),  # ADR 117: minimap drawn at all
            "mask_radius_frac": FRACTION,
            "min_blob_px": _int(0),
            "max_blob_px": _int(0),
            "ema_alpha": FRACTION,
            "ema_reset_after_s": SECONDS,
            # ADR 028 revision 4
            "regroup_enabled": BOOL,
            "friendly_hsv": Section(children={"lower": _HSV, "upper": _HSV}),
            # Design 017 phase 4: compass heading from the orange N on the rim.
            # Shadow: logged as hdg= on the BT line, nothing steers on it.
            "compass": Section(children={
                "enabled": Leaf(types=(bool,), default=True),
                # The letter's orange. Rock seen through the rim is redder
                # (hue 8 to 13) and enemy markers are yellower (hue 26 on).
                "n_hsv_lower": Leaf(types=(list,), item_types=(int,), length=3,
                                    default=[15, 160, 180]),
                "n_hsv_upper": Leaf(types=(list,), item_types=(int,), length=3,
                                    default=[25, 255, 255]),
                # The letters' ring, as fractions of the minimap crop's radius.
                "rim_inner_frac": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.88),
                "rim_outer_frac": Leaf(types=NUMBER, minimum=0, maximum=1, default=1.0),
                # The letter's size, as fractions of the radius squared. The N
                # measures 0.0027 to 0.0036 (68 to 90 px on a 320 px crop).
                # Pieces of the markers that sit on the rim are orange too and
                # measure 0.0006 to 0.0015: with the floor at 0.0006 they
                # counted as second candidates and the heading went unread,
                # for 56 s on 2026-10-04. The floor is above them now.
                "letter_min_area_frac": Leaf(types=NUMBER, minimum=0, default=0.002),
                "letter_max_area_frac": Leaf(types=NUMBER, minimum=0, default=0.005),
            }),
            # Design 010 instrumentation
            "boundary_hsv": Section(children={"lower": _HSV, "upper": _HSV}),
            "boundary_min_px": _int(0),
            "boundary_min_span_frac": FRACTION,
            "boundary_thin_component_max_radial_frac": FRACTION,  # ADR 117 D9
            "boundary_thin_component_min_elongation": _num(1),  # ADR 117 D9
            "boundary_thin_component_max_arc_residual_frac": _num(0),  # ADR 117 D10
            "boundary_thin_component_min_arc_radius_frac": _num(0),  # ADR 117 D11
            "boundary_relaxed_span_frac": _num(0),   # ADR 133
            "boundary_void_min_frac": _num(0),
            "boundary_void_v_max": _int(0),
            "boundary_void_s_max": _int(0),
            "boundary_void_radius_frac": _num(0),
            "boundary_close_iters": _int(0),
            "boundary_max_thickness_frac": FRACTION,
            "boundary_near_frac": FRACTION,
            "boundary_trace_ticks": _int(1),
            "boundary_respawn_settle_s": _num(0),
            "boundary_capture_dir": STR,
            "boundary_capture_max": _int(0),
            "boundary_approach_capture_max": _int(0),
        }),

        # HLDD 001 Phase 1 — forward sky-occlusion terrain-ahead detector.
        # Detection config only; the trigger/debounce tuning that consumes
        # this reading lives under behavior_tree.climb.terrain_avoidance.
        "terrain_avoidance": Section(children={
            "crop": STR,
            "sky_hsv": Section(children={"lower": _HSV, "upper": _HSV}),
            # HLDD 001 Phase 2 — looming from frame-to-frame motion. Shadow
            # only: it measures, logs and draws; nothing reads it to actuate.
            # Defaults are the values scripts/terrain-loom-spike.py measured.
            "loom": Section(children={
                "enabled": Leaf(types=(bool,), default=False),
                "pair_interval_s": Leaf(types=NUMBER, minimum=0.02, maximum=0.5,
                                        default=0.12),
                # The game sometimes holds one picture for longer than the
                # pair interval. How long to wait for it to change before
                # calling the pair same-frame; 0 never waits.
                "same_frame_wait_s": Leaf(types=NUMBER, minimum=0, maximum=1.0,
                                          default=0.25),
                # Readings per tick, from consecutive frames (N pairs take
                # N+1 grabs). More than one lets the confirm streak complete
                # inside a tick instead of across several.
                "pairs_per_tick": Leaf(types=(int,), minimum=1, maximum=6, default=1),
                "min_points": Leaf(types=(int,), minimum=4, default=25),
                "tau_warn_s": Leaf(types=NUMBER, minimum=0, default=8.0),
                "confirm_pairs": Leaf(types=(int,), minimum=1, default=3),
                "view_pct": Leaf(types=(list,), item_types=NUMBER, length=4,
                                 default=[0.20, 0.12, 0.80, 0.60]),
                "path_box_pct": Leaf(types=(list,), item_types=NUMBER, length=4,
                                     default=[0.38, 0.30, 0.62, 0.62]),
                # In a descent the flight path is below where the camera
                # points, so the picture expands from below the box, often
                # from below the frame. True counts everything under the
                # box's top edge, within its width, as on course.
                "path_open_below": Leaf(types=(bool,), default=True),
                # Banked or turning near terrain, the expansion point also
                # wanders sideways while the time to contact stays short.
                # True drops the box's left and right edges, so only a point
                # above its top edge is off course.
                "path_open_sides": Leaf(types=(bool,), default=True),
                # HUD strokes by colour: nameplates, markers and the lock
                # circle move, so the learned static-edge mask misses them.
                # Ranges measured on 85 frames, 2026-10-03 (HLDD 001 Phase 2).
                # Red wraps the hue circle, so it takes two ranges.
                # The dots grouped into shapes, each with an outline (operator's
                # design, 2026-10-03). A shape in the middle of the screen that
                # grows is a threat, and its edges give the way out. Shadow only.
                "shapes": Section(children={
                    "enabled": Leaf(types=(bool,), default=False),
                    # An outline is the border of a textured region: edge
                    # strength averaged over texture_blur_px, above this level.
                    # Measured on 104 frames, 2026-10-03.
                    "texture_energy": Leaf(types=NUMBER, minimum=0, default=14.0),
                    "texture_blur_px": Leaf(types=(int,), minimum=3, maximum=63, default=15),
                    # Smaller than this share of the view is not a shape.
                    "min_area_frac": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.01),
                    # Dots needed inside an outline to take its growth from them.
                    "min_dots": Leaf(types=(int,), minimum=3, default=8),
                    # Share of the path box an outline must cover to be "in the middle".
                    "centre_cover": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.25),
                    "tau_warn_s": Leaf(types=NUMBER, minimum=0, default=8.0),
                    "confirm_ticks": Leaf(types=(int,), minimum=1, default=2),
                    # Up is chosen only when the top edge is nearer than this
                    # fraction of the nearer side edge.
                    "up_bias": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.5),
                    # An outline this near the view's border is cut off there.
                    "edge_margin_px": Leaf(types=(int,), minimum=0, default=6),
                    # An open gap narrower than this is a notch, not a way out
                    # (at the tracking scale, where the view is 576 px wide).
                    "gap_min_px": Leaf(types=(int,), minimum=1, default=24),
                    # Straight after a threat, a tick with nothing in the middle
                    # and fewer dots followed than this is unreadable ("blind"),
                    # not clear. The same floor as loom.min_points.
                    "lost_dots": Leaf(types=(int,), minimum=0, default=25),
                }),
                "hud_mask": Section(children={
                    "enabled": Leaf(types=(bool,), default=True),
                    "margin_px": Leaf(types=(int,), minimum=0, maximum=31, default=3),
                    "red_lower": Leaf(types=(list,), item_types=(int,), length=3,
                                      default=[0, 150, 190]),
                    "red_upper": Leaf(types=(list,), item_types=(int,), length=3,
                                      default=[7, 255, 255]),
                    "red_wrap_lower": Leaf(types=(list,), item_types=(int,), length=3,
                                           default=[174, 150, 190]),
                    "red_wrap_upper": Leaf(types=(list,), item_types=(int,), length=3,
                                           default=[179, 255, 255]),
                    "green_lower": Leaf(types=(list,), item_types=(int,), length=3,
                                        default=[50, 70, 195]),
                    "green_upper": Leaf(types=(list,), item_types=(int,), length=3,
                                        default=[65, 255, 255]),
                }),
            }),
        }),

        # Code Review 019 cycle 11 (operator, 2026-10-15: "shadow first"): relative
        # terrain depth from one picture, from a monocular depth model run in a
        # process of its own (wingman.depth_worker). Logged and drawn; nothing
        # steers on it.
        # Code Review 019 cycle 19: the death's cause from the game's kill card.
        "kill_card": Section(children={
            "enabled": Leaf(types=(bool,), default=False),
        }),
        # Action Item 005 (AI-005-1): keep the frames the PERFORMANCE panel
        # reader looked at, in test_screenshots/round_performance/.
        "round_performance": Section(children={
            "capture": Leaf(types=(bool,), default=False),
        }),
        # Design 018 Phase 3, ADR 166: the squadron leaderboard, read in the lobby.
        "squadron_ranking": Section(children={
            "enabled": Leaf(types=(bool,), default=False),
            "queue_at": Leaf(types=(str,), default="09:38:30"),
            "step_timeout_s": Leaf(types=(int, float), default=8.0, minimum=0.5),
            "squadron": Leaf(types=(str,), default="Mobius Squadron"),
            "capture": Leaf(types=(bool,), default=False),
        }),
        # ADR 256: teams of wingmen in one party, each seat a WINGMAN_ACCOUNT ("main" for
        # make r1). `member` is one member; `members` (ADR 267) names each one and the
        # fleet peer it flies on. None ship: the roster and the names are the operator's
        # (config.local.yaml).
        "teams": Section(children={
            "enabled": Leaf(types=(bool,), default=False),
            "names": MapOf(STR),
            "roster": MapOf(Section(
                children={"leader": STR, "member": STR, "members": MapOf(STR)},
                required=frozenset({"leader"}))),
            "join_wait_s": Leaf(types=(int, float), default=90.0, minimum=5.0),
            "retry_after_s": Leaf(types=(int, float), default=60.0, minimum=0.0),
            "alone_alarm_s": Leaf(types=(int, float), default=900.0, minimum=0.0),  # ADR 262
            "step_timeout_s": Leaf(types=(int, float), default=8.0, minimum=0.5),
            "capture": Leaf(types=(bool,), default=True),
            # ADR 258, `make team-report`: two seats' rounds are one when their starts are
            # this close, and sessions this close are one team session.
            "pair_within_s": Leaf(types=(int, float), default=60.0, minimum=1.0),
            "session_gap_s": Leaf(types=(int, float), default=900.0, minimum=0.0),
        }),
        # ADR 167: each round's jet, read off the lobby.
        "jet_name": Section(children={
            "capture": Leaf(types=(bool,), default=False),
            "recheck_s": Leaf(types=(int, float), default=3.0, minimum=1.0),    # ADR 168
        }),
        # Design 018: the score dashboard (Grafana and Postgres, `make grafana`).
        # Off unless the operator turns it on in config.local.yaml.
        "score_dashboard": Section(children={
            "enabled": Leaf(types=(bool,), default=False),
        }),
        # Design 023: the fleet link between VEDA and its peers (wingman/fleet.py,
        # scripts/fleet.py). Off unless a host turns it on in config.local.yaml, where its
        # peers' names and addresses go: the repository is public.
        "fleet": Section(children={
            "enabled": Leaf(types=(bool,), default=False),
            # This host's fleet name: its folder under fleet/ and `host` in Postgres.
            # None: the hostname.
            "name": Leaf(types=(str,), allow_none=True, default=None),
            # Where a peer leaves its finished files for VEDA's pull, outside the checkout.
            "outbox": Leaf(types=(str,), default="~/.local/share/wingman/outbox"),
            # A file stays in the outbox this many days after it entered.
            "outbox_days": Leaf(types=NUMBER, minimum=1, maximum=365, default=14),
            "pull": Section(children={
                # VEDA only. Each peer: {name, address, checkout}. `checkout` is the peer's
                # checkout relative to its login's home, when not at this one's path.
                "hosts": Leaf(types=(list,), item_types=(dict,), default=[]),
                # The pull key, which a peer's authorized_keys roots at its outbox.
                "key": Leaf(types=(str,), default="~/.ssh/wingman_fleet"),
                "bwlimit_kbps": Leaf(types=(int,), minimum=100, maximum=1000000, default=2000),
                "interval_min": Leaf(types=NUMBER, minimum=1, maximum=1440, default=15),
            }),
        }),
        "depth_view": Section(children={
            "enabled": Leaf(types=(bool,), default=False),
            # A Hugging Face model id or a local directory.
            "model": Leaf(types=(str,), default="depth-anything/Depth-Anything-V2-Small-hf"),
            # torch threads in the worker process.
            "threads": Leaf(types=(int,), minimum=1, maximum=32, default=4),
            # The picture's height into the model, px.
            "input_px": Leaf(types=(int,), minimum=56, maximum=1024, default=252),
            # At most one picture this often.
            "min_interval_s": Leaf(types=NUMBER, minimum=0, maximum=10, default=0.3),
        }),

        # Code Review 019 cycle 9 (operator, 2026-10-15): the airbrake while the
        # resupply marker has the pursuit's steering, dosed on each fresh speed
        # reading, so the pass is not flown at the cruise burner's speed.
        "approach_brake": Section(children={
            "enabled": Leaf(types=(bool,), default=False),
            # The objectives it brakes for, each by its own switch.
            "resupply": Leaf(types=(bool,), default=False),
            "control_point": Leaf(types=(bool,), default=False),
            "crown": Leaf(types=(bool,), default=False),
            # A fresh reading above this starts a dose.
            "cap_kph": Leaf(types=NUMBER, minimum=300, maximum=3000, default=850.0),
            # The speed a dose aims at.
            "target_kph": Leaf(types=NUMBER, minimum=300, maximum=3000, default=800.0),
            # The cap and target on the resupply approach only; the defaults are
            # the ones above.
            "resupply_cap_kph": Leaf(types=NUMBER, minimum=300, maximum=3000, default=850.0),
            "resupply_target_kph": Leaf(types=NUMBER, minimum=300, maximum=3000, default=800.0),
            # The airbrake's deceleration the dose is worked out with.
            "decel_kph_s": Leaf(types=NUMBER, minimum=10, maximum=1000, default=150.0),
            # The longest dose one reading can start.
            "max_dose_s": Leaf(types=NUMBER, minimum=0.1, maximum=10, default=3.0),
            # Code Review 019 cycle 27: also brake in a dive steeper than
            # dive_path_deg below dive_below_m, with no objective steering.
            "dive": Leaf(types=(bool,), default=False),
            "dive_path_deg": Leaf(types=NUMBER, minimum=-90, maximum=0, default=-10.0),
            "dive_below_m": Leaf(types=NUMBER, minimum=0, maximum=20000, default=3000.0),
        }),

        # Code Review 019 step 3a: the terrain outlines measured on the pursuit's
        # own frames and drawn on live_hud.png under the picture they came from.
        # Shadow: it logs PATHVIEW lines and draws; nothing steers on it. Reads
        # its detector settings from terrain_avoidance.loom.
        "clear_path": Section(children={
            "enabled": Leaf(types=(bool,), default=False),
            # Step 3d: where to aim so the line to the goal stays in free air.
            # Shadow: PATH lines and the corridor on the HUD; nothing steers.
            "planner": Section(children={
                # Free air the goal, or a detour's aim point, must have round it
                # (full-frame px at 1920 wide).
                "clear_px": Leaf(types=NUMBER, minimum=0, maximum=400, default=60.0),
                # A detour keeps its side this long, unless the goal turns direct.
                "hold_s": Leaf(types=NUMBER, minimum=0, maximum=10, default=1.0),
                # Flying at something closing faster than this: escape, whatever the goal.
                "escape_tau_s": Leaf(types=NUMBER, minimum=0, maximum=30, default=3.0),
                # A closing outline blocks only when it closes sooner than this
                # fraction of the time of the surface the goal is drawn against.
                "nearer_frac": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.7),
                # The surface behind the goal closing faster than this: logged as
                # a wall and counted. Reported only; no mode depends on it.
                "wall_warn_s": Leaf(types=NUMBER, minimum=0, maximum=30, default=3.0),
                # The surface round the goal: the dots within this distance of it
                # (full-frame px at 1920 wide), on its outline, fitted alone.
                "wall_radius_px": Leaf(types=NUMBER, minimum=10, maximum=600, default=150.0),
                # Fewer dots than this there: not measured.
                "wall_min_dots": Leaf(types=(int,), minimum=3, maximum=200, default=8),
            }),
            # Step 3e: the goals whose steering follows the planner's aim while it
            # detours or escapes. Off for each in the schema.
            "steer": Section(children={
                "resupply": Leaf(types=(bool,), default=False),
                "control_point": Leaf(types=(bool,), default=False),
                "crown": Leaf(types=(bool,), default=False),
                "target": Leaf(types=(bool,), default=False),
            }),
        }),

        "tracking": Section(children={
            "enabled": BOOL,
            "actuate": BOOL,
            "acquisition_region_pct": Leaf(types=(list,), item_types=NUMBER, length=4,
                                           default=[0.0, 0.09, 1.0, 0.95]),
            "deadband": FRACTION,
            "kp": _num(0),
            "min_hold_sec": SECONDS,
            "max_hold_sec": SECONDS,
            "command_cooldown_sec": SECONDS,
            # Pitch axis (HLDD 005, 2026-09-21) — own flag, own gains,
            # deliberately not reusing actuate/deadband/kp/etc above. See
            # HLDD 005 Safety and Gating Rules for why pitch needs an
            # independent actuation gate from roll's.
            "actuate_pitch": BOOL,
            "battle_priority_shadow": BOOL,   # HLDD 015, 2026-09-26
            "pitch_deadband": FRACTION,
            "pitch_kp": _num(0),
            "pitch_min_hold_sec": SECONDS,
            "pitch_max_hold_sec": SECONDS,
            "pitch_command_cooldown_sec": SECONDS,
            # Review 018 CR-018-04 (2026-09-25): the tall-bar detector's keys
            # (prefer_red_lock, red_mass_steering, red_mass_cluster_select,
            # red_mass_nameplate_gate_enabled, red_mass_tallbar_fallback,
            # ranked_lock_priority, ranked_priority_tolerance_px) are gone;
            # an old config carrying them fails here rather than silently.
            # See config.yaml's comment on this key for what it targets.
            "red_mass_exclude_pct": Leaf(types=(list,), item_types=NUMBER, length=4),
            # Action item 001, Cycle 12 (2026-09-24) — see config.yaml's own
            # comments on these keys.
            "red_mass_exclude_zones_pct": Leaf(types=(list,), item_types=(list,)),
            "red_mass_cluster_glyph_window_px": Leaf(types=(list,), item_types=(int,), length=2),
            # 2026-09-24: the steering point (the aircraft, below its nameplate) and
            # the acquire/keep split — see config.yaml's own comments on these keys.
            "red_mass_aim_offset_px": _int(-300, 300),
            "red_mass_keep_min_glyphs": _int(0),
            "red_mass_keep_box_pct": Leaf(types=(list,), item_types=NUMBER, length=2),
            # null means "same as tracking_hsv.red_upper's hue". See
            # config.yaml's own comment on this key.
            "red_mass_hue_max": _int(0, 179),
            # null means "same as tracking_hsv.red_lower's value". See
            # config.yaml's own comment.
            "red_mass_value_min": _int(0, 255),
            # HLDD 005 nameplate gate (2026-09-23) — see config.yaml's own
            # comment on these keys for what they target and how measured.
            "red_mass_nameplate_min_glyphs": _int(0),
            "red_mass_nameplate_glyph_area": Leaf(types=(list,), item_types=(int,), length=2),
            "red_mass_nameplate_glyph_max_dim": _int(0),
            # HLDD 005 Sustained-Hold Actuation (2026-09-23) — see
            # config.yaml's own comment on this key for the phased rollout.
            "sustained_hold_enabled": BOOL,
            "pitch_lead_s": SECONDS,   # CR-018-01
            # wingman/hold_model.py: a target hold timed from the lag between a
            # key and the picture. See config.yaml's own comment for the
            # measurement. Off without the key, so a config that predates it
            # steers as it did.
            "hold_model": Section(children={
                "enabled": Leaf(types=(bool,), default=False),
                "lag_s": Leaf(types=NUMBER, minimum=0, default=0.25),
                # Half-frames of error a second of key takes off.
                "pitch_rate": Leaf(types=NUMBER, minimum=0.01, default=1.15),
                "roll_rate": Leaf(types=NUMBER, minimum=0.01, default=0.4),
                "min_pulse_s": Leaf(types=NUMBER, minimum=0, default=0.08),
                # The rates above are learned from the pictures, between these
                # fractions of them, on each axis switched on. Off without the key.
                "learn_pitch_rate": Leaf(types=(bool,), default=False),
                "learn_roll_rate": Leaf(types=(bool,), default=False),
                "learn_rate_min": Leaf(types=NUMBER, minimum=0.01, maximum=1, default=0.1),
                "learn_rate_max": Leaf(types=NUMBER, minimum=1, default=1.3),
            }),
        }),

        # CR-018-04: only the red range remains (the nameplate mask).
        "tracking_hsv": Section(children={
            "red_lower": _HSV,
            "red_upper": _HSV,
        }),

        "padlock_indicator": Section(children={
            "region_pct": Leaf(types=(list,), item_types=NUMBER, length=4),
            "green_lower": _HSV,
            "green_upper": _HSV,
            "min_contour_area": _num(0),
            "max_contour_area": _num(0),
            "min_dashes": _int(1),
        }),

        # ADR 140: fixed-screen-center padlock-off dot — distinct element
        # and distinct config block from padlock_indicator above (ADR 136's
        # dashed ring, which moves with flight attitude and is NOT reused).
        "padlock_center_indicator": Section(children={
            "region_pct": Leaf(types=(list,), item_types=NUMBER, length=4),
            "green_lower": _HSV,
            "green_upper": _HSV,
            "min_pixels": _int(1),
            "confirm_seconds": _num(0),
            "max_correction_attempts": _int(1),   # ADR 140 D6
        }),

        # HLDD 015: missiles-empty alternative to eject_and_dive — switch to
        # secondary weapons and pursue with both tracking axes instead of
        # diving. Hard-gated: enabled must stay false until Design 005's
        # Two-Axis Rollout has a live-validated pitch channel on the ambient
        # path (see pursue_and_engage's own docstring, controller.py).
        "pursuit_mode": Section(children={
            "enabled": BOOL,
            "pursuit_max_duration_s": SECONDS,
            # Operator, 2026-11-20: a 'u' typed into the lobby's party chat started
            # the pursuit in matchmaking, which then tapped 'f' into the chat box.
            # The pursuit stops when the HUD's altitude has not been read for this
            # long; the start keys need an altitude read within the window (ADR 200).
            "no_hud_stop_s": Leaf(types=NUMBER, minimum=0, default=15.0),
            "start_key_hud_window_s": Leaf(types=NUMBER, minimum=0, default=30.0),
            "recovery_max_s": SECONDS,   # ADR 148
            "pursuit_padlock_verify": BOOL,
            "ammo_zero_grace_s": SECONDS,
            "search_resume_delay_s": SECONDS,
            "search_resume_centre_err": FRACTION,
            "search_resume_centre_delay_s": SECONDS,
            # Operator, 2026-09-28: hold the machine gun while the tracked target
            # is within gun_centre_err of the screen centre on both axes.
            "gun_on_centre": Leaf(types=(bool,), default=False),
            "gun_centre_err": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.05),
            # Operator, 2026-11-13: the gun only while the target is under this
            # range, read off its nameplate (target_range.py). 0 turns the gate off.
            "gun_max_range_km": Leaf(types=NUMBER, minimum=0, default=2.0),
            "gun_range_max_age_s": Leaf(types=NUMBER, minimum=0, default=1.5),
            # ADR 173 D2c (operator, 2026-11-15): a jet with the gun cool-down
            # ability opens the gun out to this range instead.
            "gun_cooldown_max_range_km": Leaf(types=NUMBER, minimum=0, default=3.0),
            # Design 021 Phase 1 (shadow): the gun lead ring and the damage text
            # are read and logged; nothing flies on them.
            "gun_lead": Section(children={
                "enabled": Leaf(types=(bool,), default=True),
                # Searched only while the tracked target reads under this range.
                "search_max_km": Leaf(types=NUMBER, minimum=0, default=2.0),
                # Half-width of the search window around the marker, px at 1200 high.
                "search_px": Leaf(types=NUMBER, minimum=20, default=450),
                "min_score": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.45),
                "crosshair_pct": Leaf(types=(list,), item_types=NUMBER, length=2,
                                      default=[0.4997, 0.508]),
                # Phase 3: the share of rounds whose chase steers the crosshair
                # onto the ring and fires on it. 0 = every round on the marker.
                "steer_share": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.0),
                # The ring's largest distance from the crosshair for the gun to
                # open, px at 1200 high.
                "fire_px": Leaf(types=NUMBER, minimum=1, default=40),
                # The ring stays the aim point this long after it was last confirmed.
                "ring_memory_s": Leaf(types=NUMBER, minimum=0, default=0.45),
                # Dots found on the line to the marker for the ring to be this target's.
                "ring_min_dots": Leaf(types=(int,), minimum=0, maximum=4, default=2),
                # The chase steers on a ring only while the tracked target reads
                # under this range; the shadow still searches to search_max_km.
                "steer_max_km": Leaf(types=NUMBER, minimum=0, default=1.2),
                # ADR 182: the gun holds while a ring of the tracked target is in
                # use, wherever it is. false = ADR 178 D3 (within fire_px).
                "fire_while_ring_shows": Leaf(types=(bool,), default=False),
                # A gun firing on the ring keeps firing this long after the
                # target's ring was last seen (detector misses). 0 = off.
                "fire_hold_s": Leaf(types=NUMBER, minimum=0, default=0.0),
            }),
            # ADR 181: the chase stays on its target through missile and
            # terrain warnings.
            "hold_target": Section(children={
                # The share of rounds that hold. 0 = off: the flare roll, the
                # crash recovery's overrides and the terrain turn act as before.
                "share": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.0),
                # A target counts as in view this long after it last had the steering.
                "view_s": Leaf(types=NUMBER, minimum=0, default=1.0),
            }),
            # ADR 180: while the selected weapon's class fires hold_on_lead
            # (weapon.classes), `f` is held while the weapon's lead diamond is
            # on the crosshair instead of tapped.
            "rocket_lead": Section(children={
                "enabled": Leaf(types=(bool,), default=True),
                # The diamond template's lowest match score.
                "min_score": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.6),
                # Half-width of the search window around the marker, px at 1200 high.
                "search_px": Leaf(types=NUMBER, minimum=20, default=450),
                # The diamond's largest distance from the crosshair for `f` to
                # go down, px at 1200 high; it comes up at 1.5 times this.
                "fire_px": Leaf(types=NUMBER, minimum=1, default=60),
                # The diamond stays the aim point this long after it was confirmed.
                "memory_s": Leaf(types=NUMBER, minimum=0, default=0.45),
                # The chase steers the crosshair onto the diamond while it is seen.
                "steer": Leaf(types=(bool,), default=True),
            }),
            # ADR 179: in a share of rounds the chase brakes when it closes fast
            # on a target that is near.
            "closing_brake": Section(children={
                # The share of rounds that brake. 0 = off.
                "share": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.0),
                # Only with the tracked target nearer than this.
                "on_km": Leaf(types=NUMBER, minimum=0, default=1.5),
                # It starts when the range closes this fast, m/s, and ends below
                # off_mps.
                "on_mps": Leaf(types=NUMBER, minimum=0, default=150.0),
                "off_mps": Leaf(types=NUMBER, minimum=0, default=50.0),
                # The longest one hold, and the wait before the next.
                "max_hold_s": Leaf(types=NUMBER, minimum=0, default=4.0),
                "cooldown_s": Leaf(types=NUMBER, minimum=0, default=3.0),
                # No braking under this speed, or without a fresh speed reading.
                "min_kph": Leaf(types=NUMBER, minimum=0, maximum=3000, default=650.0),
            }),
            # Operator, 2026-11-21: the airbrake to turn tighter onto the aim
            # point at gun range, in a share of rounds.
            "turn_brake": Section(children={
                # The share of rounds that brake. 0 = off.
                "share": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.0),
                # It starts when the aim point is this far off the crosshair on
                # either axis (half-frame units), and ends under off_err.
                "on_err": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.25),
                "off_err": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.12),
                # Only with the tracked target nearer than this.
                "max_km": Leaf(types=NUMBER, minimum=0, default=1.5),
                # The longest one hold, and the wait before the next.
                "max_hold_s": Leaf(types=NUMBER, minimum=0, default=2.5),
                "cooldown_s": Leaf(types=NUMBER, minimum=0, default=1.5),
                # No braking under this speed, or without a fresh speed reading.
                "min_kph": Leaf(types=NUMBER, minimum=0, maximum=3000, default=800.0),
                # Under this speed the turn holds the afterburner instead; between
                # it and min_kph, neither.
                "burner_below_kph": Leaf(types=NUMBER, minimum=0, maximum=3000, default=600.0),
                # The measure: the aim point counts as on target within this.
                "on_target_err": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.1),
                # ADR 236 (Design 022 Phase 5): `thompson` draws at the share
                # scripts/trial-shares.py writes from score per round; share is the
                # fallback. Kept inside floor .. 1 - floor, moved at most max_step
                # per step_rounds rounds.
                "allocation": Leaf(types=(str,), choices=("fixed", "thompson"), default="fixed"),
                "floor": Leaf(types=NUMBER, minimum=0, maximum=0.5, default=0.05),
                "max_step": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.10),
                "step_rounds": Leaf(types=NUMBER, minimum=1, default=30),
            }),
            # ADR 245: `1`, the game's "Moving to" emote, when the chase takes a
            # target, so the other players know where wingman is going.
            "moving_to_emote": Section(children={
                "enabled": Leaf(types=(bool,), default=True),
                # A target that takes the steering after this long with none is
                # a new engagement, and so is one the tracker locked afresh after
                # forgetting the last.
                "gap_s": Leaf(types=NUMBER, minimum=0, default=10.0),
                # The least time between two emotes.
                "cooldown_s": Leaf(types=NUMBER, minimum=0, default=5.0),
                # How long the key is held: a shorter tap can fall inside one
                # game frame, press and release together, and go unseen.
                "hold_s": Leaf(types=NUMBER, minimum=0.05, maximum=1.0, default=0.15),
                # Look for the bubble this long after a press, and press again
                # without one, up to `retries` times; 0 = no check. A picture
                # with no bubble is kept as emote_none_*.png in tests/test-output.
                "check_after_s": Leaf(types=NUMBER, minimum=0, maximum=10, default=1.0),
                "retries": Leaf(types=(int,), minimum=0, maximum=3, default=1),
                # Press only with the target's marker this close to the
                # crosshair (the larger normalised error), so the game pins the
                # bubble on wingman's target; 0 = press at once.
                "aim_err": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.2),
                # A new goal must hold this long before its emote: the goal can
                # flip between resupply and target every half second.
                "dwell_s": Leaf(types=NUMBER, minimum=0, maximum=10, default=1.0),
                # Repeat the emote this often while one objective holds; 0 = once.
                "refresh_s": Leaf(types=NUMBER, minimum=0, maximum=120, default=20.0),
            }),
            # Design 021 Phase 5: where the tracked target is going, logged and
            # drawn on the HUD; ADR 247's `lead` rounds steer on it.
            "target_projection": Section(children={
                "enabled": Leaf(types=(bool,), default=True),
                # Seconds of the target's own motion the point leads by, for
                # each km of range, on x and y.
                "lead_s_per_km": Leaf(types=(list,), item_types=NUMBER, length=2,
                                      default=[0.51, 0.37]),
                # Where the point sits with the target still, from the marker,
                # px at 1200 high.
                "offset_px": Leaf(types=(list,), item_types=NUMBER, length=2,
                                  default=[14, 4]),
                "smooth_s": Leaf(types=NUMBER, minimum=0, default=0.4),
                # ADR 247: the share of rounds whose chase steers on the point
                # (arm `lead`), the longest lead it steers on (px at 1200 high,
                # direction kept), and the smoothing of that lead.
                "aim_share": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.0),
                "aim_max_px": Leaf(types=NUMBER, minimum=0, default=120.0),
                "aim_smooth_s": Leaf(types=NUMBER, minimum=0, default=0.3),
            }),
            "empty_confirm_reads": _int(1),
            "steer_interval_s": SECONDS,    # CR-018-01
            "engage_interval_s": SECONDS,   # CR-018-01
            "dive_guard_margin_m": _num(0),   # review 018 dive guard
            "dive_guard_ttg_s": SECONDS,      # review 018 dive guard
            "dive_guard_pullout_pulse_s": SECONDS,
            "dive_guard_pullout_interval_s": SECONDS,
            "dive_guard_level_rate_mps": _num(0),
            "search_floor_m": _num(0),                  # look-down search
            "resupply_priority": Section(children={
                "enabled": Leaf(types=(bool,), default=True),
                "actuate": Leaf(types=(bool,), default=False),
                # Nose-up and afterburner after a rearm, for this long.
                "rearm_climb_s": Leaf(types=NUMBER, minimum=0, default=3.0),
                # The steering deadband while the resupply marker has the steering,
                # in half-frames; a target keeps tracking.deadband's 0.05.
                "deadband": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.025),
                # Action Item 003: the climb-out started at the pass, the marker
                # lost while moving outward. Pixels at 1200 px of frame height.
                "pass_trigger": Section(children={
                    "enabled": Leaf(types=(bool,), default=False),
                    "actuate": Leaf(types=(bool,), default=False),
                    "missing_s": Leaf(types=NUMBER, minimum=0, default=0.5),
                    "min_off_centre_px": Leaf(types=NUMBER, minimum=0, default=35),
                    "min_outward_px": Leaf(types=NUMBER, default=5),
                    "lined_up_px": Leaf(types=NUMBER, minimum=0, default=120),
                    "min_size_px": Leaf(types=NUMBER, minimum=0, default=53),
                }),
                # The frame in which a resupply marker first appears, saved to
                # tests/test-output/target_tracking, two per pursuit at most.
                "save_candidate_frames": Leaf(types=(bool,), default=False),
            }),
            # Operator, 2026-10-09: the crown objective's marker and ring pin.
            "priority_target": Section(children={
                "enabled": Leaf(types=(bool,), default=False),
                "actuate": Leaf(types=(bool,), default=False),
            }),
            # Same day: the round's count of objectives flown through. An
            # objective's disc at least this many px across (at 1200 px of frame
            # height) when it was last seen is one the aircraft was at. The
            # resupply point has no size here: it is counted by its rearm.
            "objective_tally": Section(children={
                "near_px": Section(children={
                    "air_superiority": Leaf(types=NUMBER, minimum=1, default=40.0),
                    "priority_target": Leaf(types=NUMBER, minimum=1, default=30.0),
                }),
                # The crown's marker, and no further than this from the screen
                # centre: a crown flown at is ahead of the nose to the end.
                "centre_px": Leaf(types=NUMBER, minimum=1, default=300.0),
            }),
            # Same day: the control points A, B and C the enemy holds (red).
            "air_superiority": Section(children={
                "enabled": Leaf(types=(bool,), default=False),
                "actuate": Leaf(types=(bool,), default=False),
                # ADR 263: the share of rounds that fly low through such a point and
                # come back until it is captured. 0 = off.
                "point_run": Section(children={
                    "share": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.0),
                    "start_within_m": Leaf(types=NUMBER, minimum=300, maximum=8000, default=4500.0),
                    "level_m": Leaf(types=NUMBER, minimum=0, maximum=8000, default=1000.0),
                    "above_m": Leaf(types=NUMBER, minimum=0, maximum=1000, default=200.0),
                    "max_dive_deg": Leaf(types=NUMBER, minimum=0, maximum=60, default=25.0),
                    "max_below_deg": Leaf(types=NUMBER, minimum=0, maximum=20, default=8.0),
                    "pass_within_m": Leaf(types=NUMBER, minimum=300, maximum=5000, default=1500.0),
                    "climb_deg": Leaf(types=NUMBER, minimum=0, maximum=45, default=15.0),
                    "over_m": Leaf(types=NUMBER, minimum=0, maximum=2000, default=400.0),
                    "away_m": Leaf(types=NUMBER, minimum=0, maximum=5000, default=1400.0),
                    "max_passes": Leaf(types=(int,), minimum=1, maximum=10, default=3),
                    "max_s": Leaf(types=NUMBER, minimum=1, maximum=300, default=90.0),
                    "lost_s": Leaf(types=NUMBER, minimum=1, maximum=60, default=10.0),
                    "rest_s": Leaf(types=NUMBER, minimum=0, maximum=300, default=30.0),
                }),
            }),
            "search_look_down_pulse_s": SECONDS,
            "search_look_down_interval_s": SECONDS,
            "search_look_down_min_deg": _num(-90, 0),
            # ADR 266 (operator, 2026-12-25): the turn back from the arena's edge, and toward
            # the centre with nothing to fly at.
            "arena": Section(children={
                "enabled": Leaf(types=(bool,), default=False),
                "edge_turn_s": Leaf(types=NUMBER, minimum=0, maximum=30, default=7.0),
                "edge_release_deg": Leaf(types=NUMBER, minimum=5, maximum=90, default=60.0),
                "edge_max_s": Leaf(types=NUMBER, minimum=1, maximum=60, default=20.0),
                "centre_beyond_m": Leaf(types=NUMBER, minimum=0, default=3000.0),
                "centre_off_deg": Leaf(types=NUMBER, minimum=1, maximum=90, default=25.0),
                "centre_on_deg": Leaf(types=NUMBER, minimum=1, maximum=90, default=10.0),
            }),
            "search_climb_alt_m": Leaf(types=NUMBER, minimum=0, default=0.0),
            "search_climb_max_deg": Leaf(types=NUMBER, minimum=0, maximum=90, default=30.0),
            "dive_safety": BOOL,   # operator, 2026-09-26
            "crash_recovery": Leaf(types=(bool,), default=True),   # operator, 2026-10-02
            # Operator, 2026-10-08: that recovery waits until the target, the
            # resupply marker and a control point or crown that has the steering
            # have been out of view this long. 0 or null: no wait.
            "crash_recovery_clear_view_s": Leaf(
                types=NUMBER, minimum=0, allow_none=True, default=1.0),
            # How long a control point's or the crown's marker is still flown at
            # after the scan stops finding it (2026-10-20: the scan misses it for
            # 0.6 s or more while it is in view, and the 0.5 s of the resupply's
            # memory handed A to the resupply mid-approach).
            "objective_marker_hold_s": Leaf(types=NUMBER, minimum=0, maximum=5, default=1.5),
            # HLDD 015 Icon-Directed Search, shadow stage (2026-09-26).
            "icon_steering": Section(children={
                "enabled": BOOL,
                "wings_level": BOOL,
                "actuate_pitch": BOOL,
                "actuate_turn": BOOL,
                "turn_level_descent_mps": _num(0),
                "require_fresh_angle": BOOL,
                "ring_centre_pct": Leaf(types=(list,), item_types=NUMBER, length=2),
                "ring_radius_pct": Leaf(types=(list,), item_types=NUMBER, length=2),
                "area_px": Leaf(types=(list,), item_types=(int,), length=2),
                "side_px": Leaf(types=(list,), item_types=(int,), length=2),
                "red_hue_max": _int(0, 180),
                "orange_hue": Leaf(types=(list,), item_types=(int,), length=2),
                "orange_min_uniform": FRACTION,
                "sat_min": _int(0, 255),
                "val_min": _int(0, 255),
                "points_scale": _num(0),
                "points_half_life_s": SECONDS,
                "points_cap": _num(0),
                "act_pts": _num(0),
                "release_pts": _num(0),
                "icon_min_path_deg": Leaf(types=NUMBER, minimum=-90, maximum=0,
                                          allow_none=True),
                "push_floor_m": Leaf(types=NUMBER, minimum=0, allow_none=True),
                # Cycle 12 (2026-09-27): push_floor_m is checked against the last
                # altitude reading projected this far ahead (about one reading
                # interval), so a push cannot carry below the floor before the
                # next reading arrives. Named guess.
                "push_floor_lookahead_s": Leaf(types=NUMBER, minimum=0, default=3.0),
                "blind_search_after_s": SECONDS,
                # Code Review 019 cycle 39: an icon within this many degrees of the
                # horizon (or above it) gets no push, whatever the pitch score
                # still says. null: the score alone decides.
                "level_band_deg": Leaf(types=NUMBER, minimum=0, maximum=45,
                                       allow_none=True, default=None),
                # Operator, 2026-11-03: an icon below the horizon pushes only
                # within this many degrees of straight down; further to the side
                # it turns toward its side. null: every such icon pushes.
                "push_cone_deg": Leaf(types=NUMBER, minimum=0, maximum=90,
                                      allow_none=True, default=None),
            }),
        }),

        "hud": Section(children={
            "enabled": BOOL,
            "output_path": STR,
            "interval_sec": SECONDS,
            # Write live_hud.png to output_path every interval_sec (and open the
            # feh window when tracking is on). False keeps the renderer, so the
            # black box and the target-tracking archive still work.
            "write_live_png": Leaf(types=(bool,), default=True),
            # Timestamped archive of the annotated frame while target
            # tracking runs during a secondary-missile encounter (ADR 136
            # heatdive loop) — live_hud.png itself is overwritten every
            # render, so this is what lets a saved frame be lined up
            # against a wingman.log timestamp for debugging.
            "target_tracking_archive": Section(children={
                "enabled": BOOL,
                "dir": STR,
                "max_files": _int(0),
                # Action item 001: also save the exact, unannotated crop the
                # tracker scanned beside each archived frame (the annotated
                # PNG's PURSUING marker overwrites the very pixels that
                # produced the lock, so it cannot be replayed faithfully).
                "save_raw_scan": BOOL,
                # Seconds between archived frames, and a cap per contiguous
                # encounter — spreads the per-session budget across the
                # session instead of spending it in the first minutes.
                "min_interval_s": SECONDS,
                "max_per_encounter": _int(0),
            }),
            # Code Review 019 (CR-019-09): the last `seconds` of annotated HUD
            # frames, taken `rate_hz` times a second and held in memory, written
            # to `dir` at each death. Live runs only.
            "black_box": Section(children={
                "enabled": Leaf(types=(bool,), default=False),
                "dir": Leaf(types=(str,), default="test_screenshots/path_blackbox"),
                "seconds": Leaf(types=NUMBER, minimum=1, maximum=120, default=18.0),
                "rate_hz": Leaf(types=NUMBER, minimum=0.2, maximum=10, default=3.0),
                # Cycle 5: a clip of the last alarm_seconds, 1.5 s after each
                # planner alarm (DETOUR or ESCAPE), to <dir>/alarms. At most one
                # every alarm_gap_s and alarm_max a session; 0 is off.
                "alarm_max": Leaf(types=(int,), minimum=0, maximum=1000, default=0),
                "alarm_gap_s": Leaf(types=NUMBER, minimum=0, maximum=600, default=30.0),
                "alarm_seconds": Leaf(types=NUMBER, minimum=0.5, maximum=18, default=4.0),
                # Research 017 step 3: the game's own picture beside each
                # annotated frame, written to <dir>/raw under the same names.
                "raw": Leaf(types=(bool,), default=False),
            }),
        }),

        # Cross-session disk safety net shared by every capture write site
        # (wingman/capture_budget.py). Directory keys are paths.
        "capture_budget": Section(children={
            "min_free_gb": _num(0),
            "default": _CAPTURE_BUDGET,
            "dirs": MapOf(_CAPTURE_BUDGET),
            "rotated_logs": _CAPTURE_BUDGET,
            "session_video": _CAPTURE_BUDGET,
        }),

        # Design 012: opt-in session video, paired with the BT JSONL trace.
        "session_recording": Section(children={
            "fps": _num(0),
            "scale": FRACTION,
        }),

        # ADR 099: nested display lane
        "nested": Section(children={
            "enabled": BOOL,
            "display": STR,
            "size": STR,
            "isolate_pointer": Leaf(types=(bool,), default=True),   # ADR 156
            "release_stuck_modifiers": Leaf(types=(bool,), default=True),  # ADR 157
            "repair_window_frame": Leaf(types=(bool,), default=True),  # ADR 220
            # ADR 099 V3: hold one pixel on top of the game so its frames are
            # copied, not swapped, and it keeps drawing while its window on the
            # desktop is not shown. Off until a covered-window flight confirms it.
            "block_page_flips": Leaf(types=(bool,), default=False),
            "restore_size": Leaf(types=(bool,), default=True),   # ADR 162
            # ADR 272: open the nested display on a headless desktop of wingman's own. For
            # a machine nobody is logged in to; set it in that machine's config.local.yaml.
            "headless_desktop": Leaf(types=(bool,), default=False),
            # ADR 226 (Future 020 item 5): serve grab_from_thread from one thread and one X
            # connection instead of a new connection per grab. Off until a session
            # confirms the pursuit's frames are as fresh.
            "shared_grab": Leaf(types=(bool,), default=False),
        }),

        # ADR 098: focus guard for key injection
        "focus_guard": Section(children={
            "enabled": BOOL,
            "ttl_s": SECONDS,
            "session_ttl_s": SECONDS,
            "on_unknown": STR,
            "display": STR,
            "process_name": STR,
        }),

        # ADR 038 / 067 / 069
        "telemetry": Section(children={
            "nose_direction_deadband_mps": _num(0),   # ADR 123
            "max_speed_mph": _num(0),
            "max_altitude_ft": _num(0),
            # Design 020: the HUD shows the map mesh's height, signed; it reads -206 m
            # over Crimson Canyon's water. The lowest geometry on any map is Crucible's
            # kill floor at -1,480 m (measured 2026-11-07).
            "min_altitude_m": Leaf(types=NUMBER, maximum=0, default=-1600.0),
            "max_speed_change_mph_s": _num(0),
            # ADR 264: a fall in speed faster than this waits for a second reading.
            "max_speed_fall_kph_s": Leaf(types=NUMBER, minimum=0, default=300.0),
            "max_altitude_change_fps": _num(0),
            "plausibility_margin": _num(0),
            "max_gate_dt_s": SECONDS,
            "reseed_after_rejections": _int(1),
            # ADR 097: the altitude gate is an absolute vertical-rate ceiling
            # (D2) plus agreement-based anchor reseeding (D3).
            "max_alt_rate_mps": _num(0),
            "reseed_agreement_m": _num(0),
            "digit_drop_ratio": _num(0, 1),   # ADR 150
            "digit_drop_window_s": SECONDS,   # ADR 150 D4
            "smoothing_window": _int(1),
            "stale_after_s": SECONDS,
            "trend_min_alt_rate_fps": _num(0),
            "trend_min_speed_rate_mph_s": _num(0),
            # CR-018-16: the eject controller (0.8) and TelemetryProcessor (0.5)
            # used to default this differently; both now read this one.
            "steep_dive_min_sin": Leaf(types=NUMBER, minimum=0.0, maximum=1.0, default=0.8),
            "level_max_sin": FRACTION,
            "ocr_every_n_ticks": _int(1),
            # Code Review 019 cycle 38: how far into a live battle tick the tree
            # waits for that tick's reading. 0 decides on the last tick's.
            "bt_wait_s": Leaf(types=NUMBER, minimum=0.0, maximum=1.5, default=0.0),
            # ADR 225 (shadow): read every telemetry crop by glyph templates too and
            # log HUDDIGITS: agreement with the OCR. Steers nothing.
            "glyph_shadow": Leaf(types=(bool,), default=True),
            "eject_closed_loop": Section(children={
                "enabled": BOOL,
                "check_interval_s": SECONDS,
                "confirm_consecutive": _int(1),
                "legacy_nose_hold_s": SECONDS,
                "over_rotation_after_s": SECONDS,
                "target_dive_angle_deg": _num(0, 90),
                "dive_angle_floor_deg": _num(0, 90),
                "descent_target_mps": _num(0),
                "descent_floor_mps": _num(0),
                "rotation_pulse_s": SECONDS,
                "observe_after_pulse_s": SECONDS,
                "max_rotation_pulses": _int(1),
                "eject_max_s": SECONDS,
                    "abort_on_rearm": BOOL,
                "heatdive_enabled": BOOL,
                "heatdive_padlock_verify": BOOL,
                "telemetry_confirm_polls": _int(0),
            }),
        }),

        # Design 020 Phase 4 (shadow): position on the map from the minimap and time to
        # impact against the game's collision meshes. Logged as TERRAIN:, steers nothing.
        "terrain_service": Section(children={
            "enabled": Leaf(types=(bool,), default=True),
            # MATCH map name -> its minimap texture and height map, built offline
            # (test_screenshots/terrain/tools/). A map with no entry, or missing
            # files, gets no reading.
            # mpp_at_320px, per map (optional): the game zooms some minimaps differently.
            # Crucible: 0 fixes in 13 rounds at the shared 34; 10 of 12 live grabs fixed at
            # 19 to 23 (Design 020, 2026-11-08).
            "maps": MapOf(Section(children={"minimap": STR, "height": STR,
                                            "mpp_at_320px": Leaf(types=NUMBER, minimum=1),
                                            # ADR 266: the arena's edge, from the map's centre.
                                            "arena_radius_m": Leaf(types=NUMBER, minimum=1000)})),
            # ttc_m: the path must clear the ground by this much (Design 020, 39 live
            # crashes: 0 m warned 67% at 4.6% of ordinary ticks, 150 m 85% at 6.6%).
            "clearance_margin_m": Leaf(types=NUMBER, minimum=0, default=150.0),
            # ADR 215: the collision test treats an overhang's free gap (the height file's
            # floor and ceil) as air. False restores the top-only test.
            "overhangs": Leaf(types=(bool,), default=True),
            # ADR 219: after this many weak matches in a row on the lobby's map, the minimap
            # names the map (identify), and the rest of the battle is read on it when it names
            # another. The game turns its map rotation over at :00 and :30, and a round that
            # starts across the turnover flies the new map under the lobby's old name. 0 = off.
            "reidentify_after_weak": Leaf(types=(int,), minimum=0, default=0),
            # ADR 174: ttc_y at or under warn_s is a map warning; in the `map` arm,
            # drawn per round with this share, it starts the emergency climb.
            "warn_s": Leaf(types=NUMBER, minimum=0.1, maximum=10, default=2.0),
            "trial_share": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.5),
            # ADR 223: `thompson` draws a live run's rounds at the share
            # scripts/trial-shares.py wrote from score per round
            # (test_screenshots/trials/map_warning.json); `fixed`, or a missing
            # file, draws at trial_share. Floor, step and step rounds as ADR 221's.
            "trial_allocation": Leaf(types=(str,), choices=("fixed", "thompson"),
                                     default="fixed"),
            "trial_floor": Leaf(types=NUMBER, minimum=0, maximum=0.5, default=0.05),
            "trial_max_step": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.10),
            "trial_step_rounds": Leaf(types=NUMBER, minimum=1, default=30),
            # ADR 232: in `share` of rounds (tag `overhang`), a climb asked for while the latest
            # reading with a fix, no older than max_age_s, puts the aircraft in an overhang's gap
            # flies the way out instead. 0: off.
            "overhang_way_out": Section(children={
                "share": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.0),
                "max_age_s": Leaf(types=NUMBER, minimum=0.1, maximum=10, default=2.0),
            }),
            # Design 020 way_out (shadow): how far each candidate manoeuvre is projected
            # on a warning tick (the offline check over 93 crashes used 5 s).
            "way_out_horizon_s": Leaf(types=NUMBER, minimum=1, maximum=10, default=5.0),
            # ADR 174 revised: in the `map` arm, fly the way out once the straight path
            # meets the ground within this many seconds (offline, 107 crashes: a clear way
            # out at 5 s for 62, at 2 s for 12; about two acts a round).
            "decide_s": Leaf(types=NUMBER, minimum=0.5, maximum=10, default=5.0),
            # How long the bank-and-pull of a terrain turn may run before it re-decides.
            "turn_max_s": Leaf(types=NUMBER, minimum=0.5, maximum=10, default=3.0),
            # Metres per pixel of the MINIMAP crop at 320 px wide (measured: 34).
            "mpp_at_320px": Leaf(types=NUMBER, minimum=1, default=34.0),
            # A fix needs this correlation, and this margin over the best match
            # more than 1 km away (Design 020 Phase 1: 0.4 and 0.15).
            "min_score": Leaf(types=NUMBER, minimum=-1, maximum=1, default=0.4),
            "min_gap": Leaf(types=NUMBER, minimum=0, maximum=2, default=0.15),
            "horizon_s": Leaf(types=NUMBER, minimum=0.1, maximum=10, default=3.0),
            "track_spread_deg": Leaf(types=NUMBER, minimum=0, maximum=90, default=15.0),
            # Two fixes further apart than this give no ground speed.
            "max_fix_gap_s": Leaf(types=NUMBER, minimum=0.2, default=2.0),
            # With a fix that recent, search this far round it before the whole map
            # (cost: about 40 ms a tick for the whole map, measured 2026-11-07).
            "search_window_m": Leaf(types=NUMBER, minimum=500, default=2500.0),
            # Blur the crop and the texture by this much before matching (Stone Forest's
            # trees: 0 of 55 recorded crops fixed unblurred, 50 of 55 at 100 m).
            "match_blur_m": Leaf(types=NUMBER, minimum=0, maximum=500, default=100.0),
            # Design 020 Phase 7 (ADR 176, shadow): the chase's own pitch and roll command,
            # projected through the height map on every steering tick before it is flown.
            # pitch_deg_s: how fast a held nose-down steepens the path (the emergency climb's
            # nose-up measured a median 7.6 deg/s on 2026-11-08). turn_deg_s: the bank's
            # measured turn rate. decide_s: a command whose path meets the ground within this
            # is one the guard would withhold or flip. max_fix_age_s: no verdict on an older
            # fix (the fix is carried forward along its track meanwhile).
            # Design 017 phase 5b (shadow): GOLDENPATH: lines on resupply runs, from the
            # <arena>-golden.json that scripts/airspace-golden.py writes beside each height map.
            "golden_paths": Section(children={
                "enabled": Leaf(types=(bool,), default=True),
                # ADR 205 D2 and D3: the follower, drawn per round. share 0 is off. The
                # distances and the tap are starting values, not tuned.
                "follow": Section(children={
                    "share": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.0),
                    "follow_start_m": Leaf(types=NUMBER, minimum=0, default=4000.0),
                    "entry_m": Leaf(types=NUMBER, minimum=0, default=1500.0),
                    "capture_m": Leaf(types=NUMBER, minimum=0, default=400.0),
                    "lookahead_m": Leaf(types=NUMBER, minimum=0, default=600.0),
                    "handback_m": Leaf(types=NUMBER, minimum=0, default=800.0),
                    "ring_ahead_deg": Leaf(types=NUMBER, minimum=0, maximum=180, default=45.0),
                    # once engaged, the ring is kept until it lies this far off the nose (deg)
                    "keep_ring_deg": Leaf(types=NUMBER, minimum=0, maximum=180, default=120.0),
                    # the pursuit loop applies a command at most this old (s)
                    "max_fix_age_s": Leaf(types=NUMBER, minimum=0, default=3.0),
                    # one roll tap per fix: kp x |error|, clamped (s)
                    "kp": Leaf(types=NUMBER, minimum=0, default=0.6),
                    "min_hold_s": Leaf(types=NUMBER, minimum=0, default=0.15),
                    "max_hold_s": Leaf(types=NUMBER, minimum=0, default=0.8),
                    # ADR 206 D1: engage only when the way via the path is at most this much
                    # longer than straight to the path's re-arm point (m). inf is ADR 205's rule
                    "max_detour_m": Leaf(types=NUMBER, minimum=0, default=500.0),
                    # ADR 206 D1, held: let go once the aim is this far off the nose (deg);
                    # over 180 turns it off (ADR 205's rule)
                    "behind_deg": Leaf(types=NUMBER, minimum=0, maximum=360, default=90.0),
                    # ADR 206 D5: the entry point counts as reached when the way flown between
                    # two fixes passes within capture_m of it, not only a fix itself
                    "capture_between_fixes": Leaf(types=(bool,), default=False),
                    # ADR 206 D7: offer every golden path at the ring, not only the best one, and
                    # take the one with the smallest detour
                    "closest_path": Leaf(types=(bool,), default=False),
                    # ADR 206 verdict (2026-12-04): false engages no golden path (D1 to D7);
                    # the ring return (D8) flies alone
                    "follow_paths": Leaf(types=(bool,), default=True),
                    # ADR 206 D8: with no path engaged and no marker on screen, steer for the
                    # ring site within ring_return_max_m (m), down toward its height only within
                    # ring_return_descend_m (m) of it (Anomaly 017)
                    "ring_return": Leaf(types=(bool,), default=False),
                    "ring_return_max_m": Leaf(types=NUMBER, minimum=0, default=4000.0),
                    "ring_return_descend_m": Leaf(types=NUMBER, minimum=0, default=1500.0),
                    # ADR 206 D2: hand back this far along the path from its re-arm point (m);
                    # 0 turns it off (ADR 205's rule)
                    "rearm_handback_m": Leaf(types=NUMBER, minimum=0, default=300.0),
                    # ADR 206 D3: the path's altitude, one nose pulse per flight-path sample
                    "alt_tolerance_deg": Leaf(types=NUMBER, minimum=0, maximum=45, default=5.0),
                    "alt_max_up_deg": Leaf(types=NUMBER, minimum=0, maximum=60, default=20.0),
                    "alt_max_down_deg": Leaf(types=NUMBER, minimum=0, maximum=60, default=15.0),
                    "alt_pulse_s": Leaf(types=NUMBER, minimum=0, maximum=2, default=0.5),
                    "alt_min_gap_s": Leaf(types=NUMBER, minimum=0, default=3.0),
                    # never down toward a path, or from a reading, under this (the HUD drops
                    # the minus sign below 0 m)
                    "alt_floor_m": Leaf(types=NUMBER, default=50.0),
                    # ADR 206 D4: the follower also has the roll while the run seeks with
                    # nothing on screen (no marker, no target, no marked objective)
                    "roll_without_marker": Leaf(types=(bool,), default=False),
                    # ADR 210: on the follow arm, an empty-rack search with no marker on screen
                    # comes down to a ring's height plus ring_descent_margin_m (m), once it is
                    # ring_descent_start_above_m (m) over that. The ring is the lowest within
                    # ring_descent_max_ring_m (m), whatever the heading (revised 2026-12-07). The
                    # descent is no faster than the altitude over ring_descent_ttg_s (s), never
                    # steeper than ring_descent_max_down_deg, one
                    # pulse of ring_descent_pulse_s (s) per flight-path sample at most every
                    # ring_descent_min_gap_s (s), no pull under ring_descent_min_pull_kph, and
                    # stops after ring_descent_max_s (s). The control arm logs it. Named guesses.
                    "ring_descent": Leaf(types=(bool,), default=False),
                    "ring_descent_margin_m": Leaf(types=NUMBER, minimum=0, default=300.0),
                    "ring_descent_start_above_m": Leaf(types=NUMBER, minimum=0, default=200.0),
                    "ring_descent_max_ring_m": Leaf(types=NUMBER, minimum=0, default=6000.0),
                    "ring_descent_ttg_s": Leaf(types=NUMBER, minimum=31, default=45.0),
                    "ring_descent_max_down_deg": Leaf(types=NUMBER, minimum=0, maximum=45,
                                                      default=20.0),
                    "ring_descent_pulse_s": Leaf(types=NUMBER, minimum=0, maximum=2, default=0.6),
                    "ring_descent_min_gap_s": Leaf(types=NUMBER, minimum=0, default=2.5),
                    "ring_descent_min_pull_kph": Leaf(types=NUMBER, minimum=0, default=450.0),
                    "ring_descent_max_s": Leaf(types=NUMBER, minimum=0, default=90.0),
                }),
            }),
            "steer_guard": Section(children={
                "enabled": Leaf(types=(bool,), default=True),
                "pitch_deg_s": Leaf(types=NUMBER, minimum=1, maximum=45, default=10.0),
                "turn_deg_s": Leaf(types=NUMBER, minimum=1, maximum=45, default=12.0),
                "decide_s": Leaf(types=NUMBER, minimum=0.5, maximum=10, default=3.0),
                "max_fix_age_s": Leaf(types=NUMBER, minimum=0.2, maximum=10, default=2.0),
            }),
            # ADR 214: on a terrain warning, fly the way out that stays in known-good air (the
            # free-airspace record and the golden paths' corridors), drawn per round. share 0 is
            # off. warn_s: ttc_y or ttc_m at or under it triggers (before 88% of December's
            # crashes at 3 s, on 14% of ticks with a fix). min_known_s: a way out needs this much
            # known-good air over the way-out horizon. hold_s: how long a manoeuvre keeps the
            # airframe from the chase and from an objective in view. golden_halfwidth_m: a golden
            # path's corridor either side.
            "known_air": Section(children={
                "share": Leaf(types=NUMBER, minimum=0, maximum=1, default=0.0),
                "warn_s": Leaf(types=NUMBER, minimum=0.1, maximum=10, default=3.0),
                "min_known_s": Leaf(types=NUMBER, minimum=0, maximum=10, default=1.0),
                "hold_s": Leaf(types=NUMBER, minimum=0, maximum=10, default=4.0),
                "golden_halfwidth_m": Leaf(types=NUMBER, minimum=0, maximum=1000, default=150.0),
                # ADR 242 (shadow): on every fix, holding course over the way-out horizon scored
                # against known-good air, logged as LOWAIR:. Steers nothing; false stops the line.
                "shadow_hold": Leaf(types=(bool,), default=True),
            }),
        }),

        # Performance 008 — periodic RESOURCE line for long-session leak diagnosis.
    "memory_guard": Section({          # ADR 090
        "enabled": BOOL,
        "soft_limit_mb": _int(1),
        "hard_limit_mb": _int(1),
    }),
        # Operator cue: a sound when manual mode starts (2026-12-06). "" is off.
        "sound": Section(children={
            "manual_cue": Leaf(types=(str,), default=""),
        }),
        # ADR 094 — finish-round-then-exit hotkey.
        "finish_round_then_exit": Section(children={
            "close_game": BOOL,
            "game_term_grace_s": SECONDS,
        }),
        # ADR 202 — end the session after N rounds; make r relaunches on exit 75.
        # ADR 238 (Design 022 Phase 7): the score popup read as events, shadow.
        "score_popup": Section(children={
            "enabled": Leaf(types=(bool,), default=False),
            "min_interval_s": Leaf(types=NUMBER, minimum=0.1, default=1.0),
            "confirm_reads": Leaf(types=(int,), minimum=1, default=2),
            "gap_s": Leaf(types=NUMBER, minimum=0.1, default=2.5),
            "max_step": Leaf(types=(int,), minimum=1, default=1000),
            "audit_dir": Leaf(types=(str,), default=""),
        }),
        # ADR 240 (Design 022 low flight, step 1): the state on every picture, shadow.
        "flight_state": Section(children={
            "enabled": Leaf(types=(bool,), default=False),
            "turn_window_s": Leaf(types=NUMBER, minimum=0.2, default=1.0),
            "max_heading_age_s": Leaf(types=NUMBER, minimum=0.1, default=1.0),
            "speed_fixes": Leaf(types=(int,), minimum=2, default=3),
            "max_fix_gap_s": Leaf(types=NUMBER, minimum=0.5, default=3.0),
            "max_carry_s": Leaf(types=NUMBER, minimum=0.5, default=4.0),
            "log_every_s": Leaf(types=NUMBER, minimum=1, default=600.0),
        }),
        # ADR 237 (Design 022 Phase 7): the operator's keys through each takeover.
        "demonstration": Section(children={
            "enabled": Leaf(types=(bool,), default=False),
            "dir": Leaf(types=(str,), default="test_screenshots/demonstrations"),
            "poll_s": Leaf(types=NUMBER, minimum=0.005, default=0.02),
            # ADR 241: the picture at the operator's press of these keys, at most
            # one a shot_gap_s. None by default.
            "shot_keys": Leaf(types=(list,), item_types=(str,), default=[]),
            "shot_gap_s": Leaf(types=NUMBER, minimum=0.0, default=1.0),
        }),
        "session_cycle": Section(children={
            "enabled": Leaf(types=(bool,), default=False),
            "rounds": Leaf(types=(int,), minimum=1, default=2),
            "wait_s": Leaf(types=NUMBER, minimum=0, default=120.0),
            # ADR 260 — a failure closes the game and relaunches, within a limit.
            "recovery": Section(children={
                "max_relaunches": Leaf(types=(int,), minimum=0, default=3),
                "window_s": Leaf(types=NUMBER, minimum=0, default=7200.0),
                "operator_quiet_s": Leaf(types=NUMBER, minimum=0, default=900.0),
            }),
        }),
        # ADR 092 — leak gate thresholds.
        "leak_gate": Section(children={
            "log_dir": STR,
            "warmup_s": SECONDS,
            "min_window_h": _num(0),
            "min_samples": _int(1),
            "mi_use_pass_mb_h": _num(0),
            "mi_use_fail_mb_h": _num(0),
            "rss_pass_mb_h": _num(0),
            "rss_fail_mb_h": _num(0),
            "history_sessions": _int(1),
        }),
        # ADR 093 — progress watchdog.
        "liveness_guard": Section(children={
            "enabled": BOOL,
            "stall_limit_s": SECONDS,
            "hard_limit_s": SECONDS,
        }),
        # Anomaly 003 — diagnostic-only, gated on --record-session at the
        # call site (see docs/anomaly/003-eject-no-telemetry-...).
        "eject_stuck_detector": Section(children={
            "enabled": BOOL,
            "eject_stuck_after_s": SECONDS,
        }),
        # ADR 093 — ceiling on the ADR 087 blackout ESC suppression.
        "lobby_blackout": Section(children={
            "blackout_esc_ceiling_s": SECONDS,
        }),
        "resource_monitor": Section(children={
            "enabled": BOOL,
            "interval_s": SECONDS,
            "warmup_s": SECONDS,
            "game_process_name": STR,
        }),
        # Performance 008 — heap census, the Python-vs-native discriminator.
        "heap_census": Section(children={
            "enabled": BOOL,
            "interval_s": SECONDS,
            "top_n": _int(1),
            "tracemalloc": BOOL,
            "tracemalloc_depth": _int(1),
            "gc_census": BOOL,
            "max_census_ms": _int(0),
        }),
        "performance": Section(children={
            "round_histogram": Section(children={
                "enabled": BOOL,
                "png_enabled": BOOL,
                "png_every_n_rounds": _int(0),
                "output_dir": STR,
            }),
            "regression": Section(children={
                "min_sessions": _int(0),
                "min_cycles": _int(0),
                "min_crop_samples": _int(0),
                "min_reaction_events": _int(0),
                "threshold_pct": _num(0),
            }),
        }),
    },
)


def _type_name(types: tuple) -> str:
    return " or ".join(t.__name__ for t in types)


def _suggest(key: str, known) -> str:
    match = difflib.get_close_matches(key, sorted(known), n=1, cutoff=0.6)
    return f" — did you mean {match[0]!r}?" if match else ""


def _check_leaf(spec: Leaf, value, path: str, errors: list) -> None:
    if value is None:
        if not spec.allow_none:
            errors.append(f"{path}: must not be null")
        return

    if spec.types != (object,):
        # bool-before-int: `enabled: true` must not satisfy a numeric leaf.
        if bool not in spec.types and isinstance(value, bool):
            errors.append(f"{path}: expected {_type_name(spec.types)}, got bool ({value!r})")
            return
        if not isinstance(value, spec.types):
            errors.append(
                f"{path}: expected {_type_name(spec.types)}, "
                f"got {type(value).__name__} ({value!r})"
            )
            return

    if spec.choices is not None and value not in spec.choices:
        errors.append(f"{path}: {value!r} is not one of {list(spec.choices)}")
        return

    if isinstance(value, list):
        if spec.length is not None and len(value) != spec.length:
            errors.append(f"{path}: expected {spec.length} items, got {len(value)}")
        if spec.item_types is not None:
            for i, item in enumerate(value):
                if bool not in spec.item_types and isinstance(item, bool):
                    errors.append(f"{path}[{i}]: expected {_type_name(spec.item_types)}, got bool")
                elif not isinstance(item, spec.item_types):
                    errors.append(
                        f"{path}[{i}]: expected {_type_name(spec.item_types)}, "
                        f"got {type(item).__name__} ({item!r})"
                    )
        return

    if isinstance(value, NUMBER):
        if spec.minimum is not None and value < spec.minimum:
            errors.append(f"{path}: {value!r} is below the minimum {spec.minimum}")
        if spec.maximum is not None and value > spec.maximum:
            errors.append(f"{path}: {value!r} is above the maximum {spec.maximum}")


def _check(spec, value, path: str, errors: list) -> None:
    if isinstance(spec, Section):
        if not isinstance(value, dict):
            errors.append(f"{path or '<root>'}: expected a mapping, got {type(value).__name__}")
            return
        for missing in sorted(spec.required - set(value)):
            errors.append(f"{path}.{missing}".lstrip(".") + ": required key is missing")
        for key, child in value.items():
            child_path = f"{path}.{key}".lstrip(".")
            if key not in spec.children:
                errors.append(
                    f"{child_path}: unknown key{_suggest(key, spec.children)}"
                )
                continue
            _check(spec.children[key], child, child_path, errors)
        return

    if isinstance(spec, MapOf):
        if not isinstance(value, dict):
            errors.append(f"{path}: expected a mapping, got {type(value).__name__}")
            return
        for key, child in value.items():
            _check(spec.value, child, f"{path}.{key}".lstrip("."), errors)
        return

    _check_leaf(spec, value, path, errors)


def validate_config(cfg, *, schema: Section = SCHEMA) -> list[str]:
    """Return a list of human-readable problems; empty means the config is valid."""
    errors: list[str] = []
    _check(schema, cfg, "", errors)
    return sorted(errors)


def schema_default(path: str, schema: Section = SCHEMA):
    """The default the schema declares for a dotted key, e.g.
    ``schema_default("telemetry.steep_dive_min_sin")``. KeyError when the key is
    unknown or declares no default, so a reader cannot silently get None."""
    node = schema
    for part in path.split("."):
        if not isinstance(node, Section) or part not in node.children:
            raise KeyError(f"{path}: not a key in the config schema")
        node = node.children[part]
    if not isinstance(node, Leaf) or node.default is NO_DEFAULT:
        raise KeyError(f"{path}: the schema declares no default")
    return node.default


def assert_valid_config(cfg, *, source: str = "config", schema: Section = SCHEMA) -> None:
    """Raise `ConfigError` listing every problem, or return silently.

    All problems are reported at once rather than one per run — a config with
    three misspellings should cost one startup, not three.
    """
    errors = validate_config(cfg, schema=schema)
    if errors:
        listed = "\n".join(f"  - {e}" for e in errors)
        raise ConfigError(
            f"{source} failed schema validation ({len(errors)} problem"
            f"{'s' if len(errors) != 1 else ''}):\n{listed}\n"
            "Every key the program reads is declared in wingman/config_schema.py; "
            "an unknown key here is a key that would silently keep its code default."
        )
