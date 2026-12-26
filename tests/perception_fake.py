"""The one test double for the Perception port. CR-018-15.

Thirty-five analyzer-shaped stubs had each re-implemented whatever subset of the
analyzer their test touched, so a new read or command on the controller side broke
them one by one. Controller-facing stubs now inherit from this class and override
only what their test is about.

Defaults are the real analyzer's starting values (GAME_UNKNOWN, not alive, no
incoming, nose unknown) and the values its getters return when there is no reading
(None). `trigger_event` applies the real transition table, so a fake FSM cannot
accept a transition the real one refuses. `tests/test_perception_port.py` checks
that this class and GameStateAnalyzer both provide every member of the port.
"""

import time

from wingman.state import FSM_TRANSITIONS, GameState


def _sources(transition):
    source = transition["source"]
    return source if isinstance(source, list) else [source]


class PerceptionFake:
    # Plain attributes rather than properties, so a subclass or a test can set them.
    game_state = GameState.GAME_UNKNOWN
    game_battle_alive = False
    starting_battle_confirmed = False

    # --- reads -------------------------------------------------------------------
    def get_telemetry(self):
        return None

    def hud_telemetry_age_s(self) -> float:
        # The real analyzer stamps the HUD as seen when it is built (ADR 195).
        return 0.0

    def get_ammo_missiles(self):
        return None

    def get_ammo_missiles_read_seq(self):
        return None

    def get_ammo_flares(self):
        return None

    def get_health(self):
        return None

    def get_incoming_cache_timestamp(self) -> float:
        return 0.0

    def get_incoming_cache_result(self):
        return (False, 0.0, None)

    def incoming_last_seen_ts(self) -> float:
        return 0.0

    def get_afterburner_fuel_pct(self):
        return None

    def special_weapon_glyph(self):
        return None

    def special_weapon_ready(self):
        return None

    def selected_weapon(self):
        return None

    def scan_region_for_good_luck(self, frame) -> bool:
        return False

    def crops_for_state(self, state=None) -> dict:
        return {}

    # --- commands ----------------------------------------------------------------
    def trigger_event(self, name: str) -> bool:
        self.__dict__.setdefault("trigger_calls", []).append(name)
        for t in FSM_TRANSITIONS:
            if t["trigger"] == name and self.game_state.name in _sources(t):
                self.game_state = GameState[t["dest"]]
                return True
        return False

    def arm_starting_health_scan(self):
        pass

    def disarm_starting_health_scan(self):
        pass

    def probe_starting_frame(self, frame) -> None:
        self.__dict__.setdefault("probed_frames", []).append(frame)

    def mark_health_dead_synthetic(self):
        pass

    def inject_respawn_ocr_result(self, detected, confidence, method="ocr") -> None:
        self.__dict__.setdefault("injected_respawn", []).append((detected, confidence, method))

    def offer_lobby_frame(self, frame, clear_retry: bool = False) -> None:
        self.__dict__.setdefault("offered_lobby_frames", []).append((frame, clear_retry))

    def read_after_round(self, frame) -> "frozenset | None":
        return frozenset()

    def lobby_button_lit(self, frame, crop: str) -> bool:
        return False

    def wake_lobby_scan(self) -> None:
        self.__dict__["lobby_scan_wakes"] = self.__dict__.get("lobby_scan_wakes", 0) + 1

    def note_battle_event(self) -> None:
        self._last_battle_event_ts = time.time()

    def note_special_weapon_press(self) -> None:
        self.__dict__["special_weapon_presses"] = self.__dict__.get("special_weapon_presses", 0) + 1

    def stop_if_lobby_on_screen(self) -> None:
        pass
