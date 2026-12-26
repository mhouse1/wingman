"""In-game key bindings, and the emote list, in one place.

Extracted from `controller.py` so the mapping between a wingman action and the
key it presses is findable without reading the controller. Everything here is
re-exported by `wingman.controller`, so existing imports keep working — see
`tests/test_keybindings.py`.

**These must match the game's own control settings.** MetalStorm stores its
bindings in the Wine prefix registry (`inputBindingOverrides1/2` under
`Software\\Starform\\Metalstorm`), and wingman's `scripts/sync-metalstorm-settings.py`
copies them between accounts. Changing a value here without rebinding in-game
makes wingman press the wrong key; the failure looks like the aircraft ignoring
commands rather than like a configuration error.
"""

# --- Flight controls --------------------------------------------------------
NOSE_UP_KEY = 'i'          # FLIGHT_CONTROL_KEY
NOSE_DOWN_KEY = 'k'        # FLIGHT_CONTROL_KEY
ROLL_LEFT_KEY = 'j'        # FLIGHT_CONTROL_KEY barrel roll
ROLL_RIGHT_KEY = 'l'       # FLIGHT_CONTROL_KEY barrel roll
# The game's roll. Its binding is named Flight/yaw, and ADR 070 took it for the
# left rudder, but in the Cursor control scheme `;` rolls the aircraft about its
# own axis while j/l bank it into a turn (operator, 2026-11-16; ADR 185).
BARREL_ROLL_KEY = ';'
YAW_LEFT = BARREL_ROLL_KEY  # ADR 070's name for the same key
# ADR 239: the four steering keys above. A hold_while_steering ability (the SU-47's
# loop) holds `q` only while wingman holds one of these.
FLIGHT_CONTROL_KEYS = (NOSE_UP_KEY, NOSE_DOWN_KEY, ROLL_LEFT_KEY, ROLL_RIGHT_KEY)
AFTERBURNER_KEY = 'e'
AIRBRAKE_KEY = 'd'
# The jet's auxiliary feature: on the KF-21 it sends the drone into defense mode
# (operator, 2026-11-16), pressed per jet profile `auxiliary_feature`; on the
# swing-wing jets it toggles the wing sweep (ADR 248), per jet profile
# `wing_sweep`. A profile has at most one of the two.
AUXILIARY_FEATURE_KEY = 'w'

# --- Weapons and countermeasures -------------------------------------------
DEPLOY_FLARES_KEY = 'space'
FIRE_MACHINE_GUN = 'a'
FIRE_ACTIVE_WEAPON = 'f'
SWITCH_WEAPON = 'g'
SPECIAL_ABILITY = 'q'

# --- Chat -------------------------------------------------------------------
# The game's Good Luck emote. Only the legacy `starting_signal: good_luck` loop
# taps it (ADR 189 made the HUD signal the default). It was also wingman's
# mission start key until ADR 212 moved that hotkey to Home.
GOOD_LUCK_EMOTE_KEY = 'u'
# The game's "Moving to" emote (EMOTE1). ADR 245: tapped when the chase takes a
# target, so the other players know where wingman is going. The top-row 1: the
# saved bindings name numpad1, but an injected numpad 1 showed no emote in the
# game, and the top-row 1 did (operator, 2026-12-20).
MOVING_TO_EMOTE_KEY = '1'

# --- Camera -----------------------------------------------------------------
PADLOCK_CAMERA = 'p'
# The game's full-map toggle: one press shows the whole arena, the next hides
# it. Wingman does not press it yet (Design 017, "The full map"). Listed here
# so that no wingman hotkey can sit on it again: until 2026-10-04 the
# auto-mission hotkey did, and the operator's presses to look at the map had
# wingman force GAME_LOBBY and click PLAY.
FULL_MAP_KEY = 'm'

# --- Manual-takeover detection ---------------------------------------------
# Arrow keys also trigger GAME_BATTLE_MANUAL.
ALT_FLIGHT_KEYS = ('up', 'down', 'left', 'right')

# Keys the maneuver-key hotkey listener watches as a manual-takeover signal.
# Anything held programmatically from this set MUST be bracketed with
# _inc_programmatic_key / release grace, or its XTest auto-repeats read as the
# player and self-cancel the mission (ADR 070 d4).
# SAF-001: dedicated manual-takeover key. Deliberately one wingman NEVER
# injects — on a shared display its own presses and the operator's are
# indistinguishable in content, and telling them apart by timing was measured
# failing (echoes 1.67-9.74 s late against a 1.0 s grace, four spurious
# takeovers in 23 minutes, 2026-08-30). Enter is chosen for size: it is found
# without looking, which is the point of a control you reach for in a hurry.
MANUAL_TAKEOVER_KEY = 'enter'

_WATCHED_MANEUVER_KEYS = (NOSE_UP_KEY, NOSE_DOWN_KEY, ROLL_LEFT_KEY, ROLL_RIGHT_KEY,
                          *ALT_FLIGHT_KEYS, MANUAL_TAKEOVER_KEY)

# --- Wingman's own hotkeys --------------------------------------------------
# These are wingman controls, not game controls: they are grabbed from the
# keyboard rather than injected, so they must not collide with the game bindings
# above (test_keybindings.py asserts that).
TOGGLE_WEAPON_LOOP_KEY = 'x'   # toggle the weapon firing loop
MISSION_J20_KEY = 'home'       # start the configured mission
                               # (mission.default_mission, ADR 145); in
                               # GAME_BATTLE_MANUAL it hands the aircraft back.
                               # Was 'u' until ADR 212: 'u' sits between the
                               # i and j flight keys, so a slip while flying
                               # by hand gave the aircraft back to wingman.
MISSION_ACS_KEY = 'o'          # start ACS_MISSION (docs/missions/acs.md, ADR 160)
CANCEL_MISSION_KEY = 'end'     # cancel the active mission
CAPTURE_SCREEN_SHOT = 'v'      # capture a screenshot (testing/debugging)
AUTO_MISSION_KEY = 'n'         # start unattended mode: click PLAY/READY from the
                               # detected game state. Was 'm' until 2026-10-04;
                               # moved off the game's full-map key (FULL_MAP_KEY)
SIMULATE_RESPAWN_KEY = 'b'     # inject a fake respawn OCR result (testing)
FINISH_ROUND_THEN_EXIT = 'z'    # finish the round, exit wingman at the lobby,
                               # then close MetalStorm (ADR 094). Press again
                               # to cancel a pending exit.
# --- Available emotes in-game ----------------------------------------------
# Two are wired up (EMOTE1, EMOTE5). The rest are kept for the emote support
# requested in Design 003; the comments record the intended binding so the
# decision does not have to be remade later.
#
#   EMOTE1   Moving to       '1' (MOVING_TO_EMOTE_KEY, ADR 245)
#   EMOTE2   Help!
#   EMOTE3   Defend
#   EMOTE4   Attack          bind to T — pairs with Design 003 target painting,
#                            for marking targets for the weapon loop
#   EMOTE5   Good luck       bound to 'u' (GOOD_LUCK_EMOTE_KEY)
#   EMOTE6   Well Played
#   EMOTE7   Wow!
#   EMOTE8   Thanks!
#   EMOTE9   Good Game!
#   EMOTE10  Oops!
EMOTES = {
    "EMOTE1": "Moving to",
    "EMOTE2": "Help!",
    "EMOTE3": "Defend",
    "EMOTE4": "Attack",
    "EMOTE5": "Good luck",
    "EMOTE6": "Well Played",
    "EMOTE7": "Wow!",
    "EMOTE8": "Thanks!",
    "EMOTE9": "Good Game!",
    "EMOTE10": "Oops!",
}
