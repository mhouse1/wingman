"""Behavioural tests for the ADR 060 Phase 2 tick-loop handlers.

Each handler is driven directly with stub collaborators — no capture, no OCR,
no main loop — which is the testability the extraction exists to buy.

Usage: uv run pytest tests/test_tick_handlers.py -q
"""

import time
from types import SimpleNamespace

import pytest

from wingman.analyzer import GameState
from wingman.telemetry import TelemetrySignal, TelemetrySnapshot
from wingman.tick_handlers import WaitingFallbackHandler


class _AnalyzerStub:
    def __init__(self, *, cancel=False, play_crop=None, diff=None, leave_pending=False,
                 join_refused=False):
        self.crops = {"CANCEL": object(), "PLAY": object(), "READY": object()}
        self._join_refused = join_refused
        self._cancel = cancel
        self._play_crop = play_crop
        self._diff = diff
        self._leave_pending = leave_pending
        self.triggers = []

    def squad_leave_pending(self):
        return self._leave_pending

    def join_refused_recently(self):
        return self._join_refused

    def scan_region_for_cancel(self, _frame):
        return self._cancel

    def scan_region_for_play_button(self, _frame):
        return self._play_crop

    def compute_waiting_cancel_diff(self, _frame):
        return self._diff

    def trigger_event(self, name):
        self.triggers.append(name)
        return True


class _CtrlStub:
    def __init__(self):
        self.clicks = []

    def click_crop(self, crop, **kw):
        self.clicks.append(kw.get("region_name"))


def _handler(analyzer, ctrl=None, lobby_manual=lambda: False, **cfg):
    base = {"waiting_fallback_min_elapsed_s": 0.0, "waiting_fallback_score_threshold": 2,
            "waiting_fallback_consecutive_required": 1, "waiting_fallback_diff_threshold": 0.08}
    base.update(cfg)
    return WaitingFallbackHandler(analyzer, ctrl or _CtrlStub(), base,
                                  cancel_scan_interval_s=0.0, lobby_manual=lobby_manual)


class TestArming:
    def test_entering_waiting_arms_the_clock(self):
        h = _handler(_AnalyzerStub())
        h.on_state_change(GameState.GAME_WAITING)
        assert h.waiting_since > 0

    def test_leaving_waiting_clears_the_clock(self):
        h = _handler(_AnalyzerStub())
        h.on_state_change(GameState.GAME_WAITING)
        h.on_state_change(GameState.GAME_LOBBY)
        assert h.waiting_since == 0.0

    def test_tick_is_inert_outside_waiting(self):
        a = _AnalyzerStub(cancel=True)
        h = _handler(a)
        h.on_state_change(GameState.GAME_BATTLE)
        assert h.tick(object(), GameState.GAME_BATTLE) is False
        assert a.triggers == []


class TestCancelDetection:
    def test_cancel_detected_triggers_transition(self):
        a = _AnalyzerStub(cancel=True)
        h = _handler(a)
        h.on_state_change(GameState.GAME_WAITING)
        assert h.tick(object(), GameState.GAME_WAITING) is False
        assert a.triggers == ["cancel_detected"]

    def test_timeout_returns_to_lobby(self):
        a = _AnalyzerStub()
        h = _handler(a)
        h.on_state_change(GameState.GAME_WAITING)
        h._waiting_since = time.time() - 200.0  # past the 180s timeout
        h.tick(object(), GameState.GAME_WAITING)
        assert a.triggers == ["waiting_timeout"]
        assert h.waiting_since == 0.0


class TestQueueFallback:
    def test_fallback_promotes_and_requests_continue(self):
        """Score 2 per tick (diff over threshold) with threshold 2 → fires at once."""
        a = _AnalyzerStub(diff=0.5)
        h = _handler(a)
        h.on_state_change(GameState.GAME_WAITING)
        assert h.tick(object(), GameState.GAME_WAITING) is True  # loop must `continue`
        assert a.triggers == ["cancel_detected"]

    def test_visible_play_resets_the_score(self):
        a = _AnalyzerStub(diff=0.5, play_crop="PLAY")
        h = _handler(a, waiting_fallback_score_threshold=99)
        h.on_state_change(GameState.GAME_WAITING)
        h.tick(object(), GameState.GAME_WAITING)
        assert h._score == 0
        assert a.triggers == []

    def test_disabled_fallback_never_promotes(self):
        a = _AnalyzerStub(diff=0.9)
        h = _handler(a, waiting_fallback_enabled=False)
        h.on_state_change(GameState.GAME_WAITING)
        assert h.tick(object(), GameState.GAME_WAITING) is False
        assert a.triggers == []


class TestPlayReclick:
    def test_visible_play_is_reclicked_after_interval(self):
        a = _AnalyzerStub(play_crop="PLAY")
        ctrl = _CtrlStub()
        h = _handler(a, ctrl, waiting_fallback_enabled=False, play_reclick_missed_interval=0.0)
        h.on_state_change(GameState.GAME_WAITING)
        h.tick(object(), GameState.GAME_WAITING)
        assert ctrl.clicks == ["PLAY"]

    def test_absent_play_is_not_clicked(self):
        """Clicking PLAY during matchmaking cancels it — never click blind."""
        a = _AnalyzerStub(play_crop=None)
        ctrl = _CtrlStub()
        h = _handler(a, ctrl, waiting_fallback_enabled=False, play_reclick_missed_interval=0.0)
        h.on_state_change(GameState.GAME_WAITING)
        h.tick(object(), GameState.GAME_WAITING)
        assert ctrl.clicks == []

    def test_visible_ready_is_reclicked_after_interval(self):
        a = _AnalyzerStub(play_crop="READY")
        ctrl = _CtrlStub()
        h = _handler(a, ctrl, waiting_fallback_enabled=False, play_reclick_missed_interval=0.0)
        h.on_state_change(GameState.GAME_WAITING)
        h.tick(object(), GameState.GAME_WAITING)
        assert ctrl.clicks == ["READY"]

    def test_ready_is_not_reclicked_while_a_squad_leave_is_pending(self):
        """2026-10-11: each READY click raised a dialog over the lobby, and the
        red X that leaves the squad needs the lobby clear."""
        a = _AnalyzerStub(play_crop="READY", leave_pending=True)
        ctrl = _CtrlStub()
        h = _handler(a, ctrl, waiting_fallback_enabled=False, play_reclick_missed_interval=0.0)
        h.on_state_change(GameState.GAME_WAITING)
        h.tick(object(), GameState.GAME_WAITING)
        assert ctrl.clicks == []

    @pytest.mark.parametrize("crop", ["PLAY", "READY"])
    def test_nothing_is_reclicked_during_lobby_manual(self, crop):
        """SAF-001.5: the button on screen is the operator's to click."""
        a = _AnalyzerStub(play_crop=crop)
        ctrl = _CtrlStub()
        h = _handler(a, ctrl, lobby_manual=lambda: True, waiting_fallback_enabled=False,
                     play_reclick_missed_interval=0.0)
        h.on_state_change(GameState.GAME_WAITING)
        h.tick(object(), GameState.GAME_WAITING)
        assert ctrl.clicks == []

    def test_play_is_still_reclicked_while_a_squad_leave_is_pending(self):
        """PLAY means the squad is already gone; only READY is held."""
        a = _AnalyzerStub(play_crop="PLAY", leave_pending=True)
        ctrl = _CtrlStub()
        h = _handler(a, ctrl, waiting_fallback_enabled=False, play_reclick_missed_interval=0.0)
        h.on_state_change(GameState.GAME_WAITING)
        h.tick(object(), GameState.GAME_WAITING)
        assert ctrl.clicks == ["PLAY"]

    def test_state_is_private_to_the_handler(self):
        """ADR 060 rule 2: no other concern can reach this handler's state."""
        h = _handler(_AnalyzerStub())
        h.on_state_change(GameState.GAME_WAITING)
        other = _handler(_AnalyzerStub())
        assert other.waiting_since == 0.0  # independent instances share nothing


class _EnemyAnalyzerStub:
    def __init__(self, red=False):
        self._red = red

    def detect_enemy_red(self, _frame):
        return self._red


class _EnemyCtrlStub:
    def __init__(self, mission_running=True):
        self._running = mission_running
        self.disengages = 0

    def is_mission_running(self):
        return self._running

    def disengage_roll_right(self):
        self.disengages += 1


class TestEnemyPresence:
    def _h(self, red=False, mission_running=True, after=30.0):
        from wingman.tick_handlers import EnemyPresenceHandler
        a = _EnemyAnalyzerStub(red)
        c = _EnemyCtrlStub(mission_running)
        return EnemyPresenceHandler(a, c, disengage_after_s=after), c

    def test_inert_until_armed(self):
        h, c = self._h(after=0.0)
        assert h.tick(object(), GameState.GAME_BATTLE) is False
        assert c.disengages == 0  # clock never armed → no disengage

    def test_battle_entry_arms_the_clock(self):
        h, _ = self._h()
        h.on_state_change(GameState.GAME_BATTLE)
        assert h.last_seen_ts > 0

    def test_non_battle_entry_does_not_arm(self):
        h, _ = self._h()
        h.on_state_change(GameState.GAME_LOBBY)
        assert h.last_seen_ts == 0.0

    def test_red_seen_keeps_resetting_the_clock(self):
        h, c = self._h(red=True, after=0.0)
        h.arm()
        h.tick(object(), GameState.GAME_BATTLE)
        assert c.disengages == 0  # enemy present → never disengages

    def test_idle_window_triggers_disengage(self):
        h, c = self._h(red=False, after=0.0)
        h.arm()
        h.tick(object(), GameState.GAME_BATTLE)
        assert c.disengages == 1

    def test_no_disengage_without_running_mission(self):
        h, c = self._h(red=False, mission_running=False, after=0.0)
        h.arm()
        h.tick(object(), GameState.GAME_BATTLE)
        assert c.disengages == 0

    def test_disengage_resets_clock_so_it_does_not_repeat(self):
        h, c = self._h(red=False, after=5.0)
        h.arm()
        h._last_seen_ts = time.time() - 10.0
        h.tick(object(), GameState.GAME_BATTLE)
        h.tick(object(), GameState.GAME_BATTLE)
        assert c.disengages == 1  # second tick is inside the fresh window

    def test_inert_outside_battle(self):
        h, c = self._h(red=False, after=0.0)
        h.arm()
        h.tick(object(), GameState.GAME_BATTLE_MANUAL)
        assert c.disengages == 0


class _AmmoAnalyzerStub:
    def __init__(self, *, state=GameState.GAME_BATTLE, respawning=False,
                 incoming=False, incoming_ts=0.0):
        self.game_state = state
        self._respawning = respawning
        self._incoming = incoming
        self._incoming_ts = incoming_ts
        self.triggers = []
        self.low_flares_event = _EventStub()
        self.no_missiles_event = _EventStub()
        self.flares = None
        self.special_ready = True   # ADR 173: the special weapon's ring is lit

    def special_weapon_ready(self):
        return self.special_ready

    def get_ammo_flares(self):
        return self.flares

    def get_respawn_cache_result(self):
        return (self._respawning, 0.0, None)

    def get_incoming_cache_result(self):
        return (self._incoming, 0.0, None)

    def get_incoming_cache_timestamp(self):
        return self._incoming_ts

    def trigger_event(self, name):
        self.triggers.append(name)
        return True


class _EventStub:
    def __init__(self):
        self._set = False

    def set(self):
        self._set = True

    def clear(self):
        self._set = False

    def is_set(self):
        return self._set


class _AmmoCtrlStub:
    def __init__(self, mission_running=True, pursuit_mode=False):
        self._running = mission_running
        self._pursuit_mode = pursuit_mode
        self.reloads = 0
        self.ejects = 0
        self.pursuits = 0
        self.padlock_switches = 0
        self.flare_at = None

    def special_weapon_profile(self):
        """ADR 173: `flare_at` stands for the J-20's low_flares special weapon."""
        if self.flare_at is None:
            return None
        return {"ability": "flare_reload", "trigger": "low_flares",
                "flares_at": self.flare_at}

    def activate_special_weapon(self, block=False, ignore_cancel=True):
        self.reloads += 1
        self.reload_ignored_cancel = ignore_cancel

    def is_mission_running(self):
        return self._running

    def reload_flares(self, ignore_cancel=False):
        self.reloads += 1
        self.reload_ignored_cancel = ignore_cancel

    def eject_and_dive(self, on_complete=None):
        self.ejects += 1

    def pursuit_mode_enabled(self):
        return self._pursuit_mode

    def pursue_and_engage(self, on_complete=None):
        self.pursuits += 1

    def padlock_target_switch(self):
        self.padlock_switches += 1

    def is_padlock_blocked(self):
        return False

    def deploy_flares(self, **kw):
        self.flares_deployed = getattr(self, "flares_deployed", 0) + 1

    # FR-011: the event each alert edge hands the flare roll; tests may set it to raise.
    flare_roll_error = None

    def flare_roll(self, flares_done):
        self.flare_rolls = getattr(self, "flare_rolls", []) + [flares_done]
        if self.flare_roll_error is not None:
            raise self.flare_roll_error
        return True

    # ADR 163: the controller's answer on an alert edge; tests set it.
    pursuit_evade_result = (None, False)

    def pursuit_evade_on_alert(self, ts):
        self.pursuit_evade_alerts = getattr(self, "pursuit_evade_alerts", []) + [ts]
        if isinstance(self.pursuit_evade_result, Exception):
            raise self.pursuit_evade_result
        return self.pursuit_evade_result

    # ADR 165: the round starts the flare handler passes on; tests may set it to raise.
    new_rounds = 0
    new_round_error = None

    def pursuit_evade_new_round(self):
        self.new_rounds += 1
        if self.new_round_error is not None:
            raise self.new_round_error

    # ADR 172: the terrain trial draws at the same round start.
    agreement_rounds = 0

    def agreement_trial_new_round(self):
        self.agreement_rounds += 1

    # Design 021 Phase 3: and the gun aim trial.
    gun_aim_rounds = 0

    def gun_aim_new_round(self):
        self.gun_aim_rounds += 1

    # ADR 179: and the closing brake trial.
    closing_brake_rounds = 0

    def closing_brake_new_round(self):
        self.closing_brake_rounds += 1


def _ammo(analyzer=None, ctrl=None, bt_owns_eject=False, stats=None, **cfg):
    from wingman.tick_handlers import AmmoEventsHandler
    base = {"no_missiles_abort_grace_s": 0.0, "no_missiles_consecutive_required": 2}
    base.update(cfg)
    a = analyzer or _AmmoAnalyzerStub()
    c = ctrl or _AmmoCtrlStub()
    return (AmmoEventsHandler(a, c, base, bt_owns_eject=bt_owns_eject, stats_tracker=stats),
            a, c)


class TestNoMissiles:
    def test_requires_consecutive_confirmations(self):
        h, a, c = _ammo()
        h.handle_no_missiles()
        assert c.ejects == 0            # 1/2 — awaiting confirmation
        h.handle_no_missiles()
        assert c.ejects == 1            # 2/2 — fires
        assert a.triggers == ["eject_started"]

    def test_no_eject_without_running_mission(self):
        h, _, c = _ammo(ctrl=_AmmoCtrlStub(mission_running=False))
        h.handle_no_missiles()
        h.handle_no_missiles()
        assert c.ejects == 0

    def test_no_eject_outside_game_battle(self):
        """Eject is auto-mode only — must not inject into a manual flight."""
        h, _, c = _ammo(_AmmoAnalyzerStub(state=GameState.GAME_BATTLE_MANUAL))
        h.handle_no_missiles()
        h.handle_no_missiles()
        assert c.ejects == 0

    def test_respawn_screen_suppresses(self):
        h, _, c = _ammo(_AmmoAnalyzerStub(respawning=True))
        h.handle_no_missiles()
        h.handle_no_missiles()
        assert c.ejects == 0

    def test_post_respawn_window_suppresses(self):
        h, _, c = _ammo()
        h.suppress_after_respawn(60.0)
        h.handle_no_missiles()
        h.handle_no_missiles()
        assert c.ejects == 0

    def test_positive_missile_count_resets_the_streak(self):
        h, _, c = _ammo()
        h.handle_no_missiles()                                   # streak 1
        h.tick_missile_count(4, GameState.GAME_BATTLE)           # reload → reset
        h.handle_no_missiles()                                   # streak 1 again
        assert c.ejects == 0


class TestNoMissilesBtOwnsEject:
    """ADR 024 3.1b: with bt_owns_eject the handler keeps the debounce and
    every suppression gate but hands the confirmed verdict to the Eject leaf
    instead of actuating."""

    def test_confirmation_raises_flag_without_actuating(self):
        h, a, c = _ammo(bt_owns_eject=True)
        h.handle_no_missiles()
        assert h.consume_missiles_empty_confirmed() is False  # 1/2 — not yet
        h.handle_no_missiles()
        assert c.ejects == 0                                  # BT owns actuation
        assert a.triggers == []                               # no FSM event either
        assert h.consume_missiles_empty_confirmed() is True
        assert h.consume_missiles_empty_confirmed() is False  # consumed once

    def test_fire_eject_actuates_the_shared_path(self):
        h, a, c = _ammo(bt_owns_eject=True)
        h.fire_eject()
        assert c.ejects == 1
        assert a.triggers == ["eject_started"]

    def test_suppression_gates_still_apply(self):
        h, _, c = _ammo(bt_owns_eject=True)
        h.suppress_after_respawn(60.0)
        h.handle_no_missiles()
        h.handle_no_missiles()
        assert h.consume_missiles_empty_confirmed() is False

    def test_respawn_suppression_clears_a_pending_verdict(self):
        """A confirmed-but-unconsumed verdict must not survive into the next
        life — the exact stale-ammo hazard the 3.1b gate exists for."""
        h, _, _ = _ammo(bt_owns_eject=True)
        h.handle_no_missiles()
        h.handle_no_missiles()
        h.suppress_after_respawn(10.0)
        assert h.consume_missiles_empty_confirmed() is False

    def test_state_change_clears_a_pending_verdict(self):
        h, _, _ = _ammo(bt_owns_eject=True)
        h.handle_no_missiles()
        h.handle_no_missiles()
        h.on_state_change(GameState.GAME_BATTLE)
        assert h.consume_missiles_empty_confirmed() is False


class TestPadlockSpread:
    def test_two_missiles_fired_switches_target(self):
        h, _, c = _ammo()
        h.tick_missile_count(4, GameState.GAME_BATTLE)
        h.tick_missile_count(3, GameState.GAME_BATTLE)
        assert c.padlock_switches == 0
        h.tick_missile_count(2, GameState.GAME_BATTLE)
        assert c.padlock_switches == 1

    def test_reload_resets_the_partial_count(self):
        h, _, c = _ammo()
        h.tick_missile_count(4, GameState.GAME_BATTLE)
        h.tick_missile_count(3, GameState.GAME_BATTLE)   # 1 fired
        h.tick_missile_count(4, GameState.GAME_BATTLE)   # reloaded
        h.tick_missile_count(3, GameState.GAME_BATTLE)   # 1 fired since reload
        assert c.padlock_switches == 0

    def test_inert_outside_battle(self):
        h, _, c = _ammo()
        h.tick_missile_count(4, GameState.GAME_BATTLE_MANUAL)
        h.tick_missile_count(2, GameState.GAME_BATTLE_MANUAL)
        assert c.padlock_switches == 0


class TestFlares:
    def test_low_flares_reloads_once_within_cooldown(self):
        h, _, c = _ammo()
        h.handle_low_flares()
        h.handle_low_flares()
        assert c.reloads == 1

    def test_a_jet_with_a_reload_point_reloads_at_one_flare_in_a_pursuit(self):
        """Operator, 2026-11-02, for the J-20: reload at 1 flare, in battle or in a
        pursuit (GAME_BATTLE_EJECT)."""
        h, a, c = _ammo(_AmmoAnalyzerStub(state=GameState.GAME_BATTLE_EJECT))
        c.flare_at = 1
        a.flares = 2
        h.tick_events()
        assert c.reloads == 0
        a.flares = 1
        h.tick_events()
        assert c.reloads == 1
        assert c.reload_ignored_cancel, "a pursuit runs with the mission cancelled"
        h.tick_events()                     # the cooldown
        assert c.reloads == 1

    def test_a_reading_that_steps_past_one_still_reloads(self):
        h, a, c = _ammo()
        c.flare_at = 1
        a.flares = 0
        h.tick_events()
        assert c.reloads == 1

    def test_without_a_reload_point_nothing_reloads_at_one(self):
        """The twin: other jets keep the low-flares reload at exactly 2."""
        h, a, c = _ammo(_AmmoAnalyzerStub(state=GameState.GAME_BATTLE_EJECT))
        a.flares = 1
        h.tick_events()
        assert c.reloads == 0

    def test_a_jet_with_a_reload_point_skips_the_reload_at_two(self):
        h, a, c = _ammo()
        c.flare_at = 1
        a.flares = 2
        h.handle_low_flares()
        assert c.reloads == 0

    def test_low_flares_inert_outside_battle(self):
        h, _, c = _ammo(_AmmoAnalyzerStub(state=GameState.GAME_LOBBY))
        h.handle_low_flares()
        assert c.reloads == 0

    def test_incoming_deploys_flares_once_per_detection(self):
        a = _AmmoAnalyzerStub(incoming=True, incoming_ts=100.0)
        h, _, _ = _ammo(a)
        assert h.deploy_flares_on_new_incoming() is True
        assert h.deploy_flares_on_new_incoming() is False   # same timestamp

    def test_last_incoming_alert_ts_is_readable(self):
        """ADR 143: RespawnHandler's died-armed classifier reads this
        publicly — must reflect the same value the private field holds."""
        a = _AmmoAnalyzerStub(incoming=True, incoming_ts=100.0)
        h, _, _ = _ammo(a)
        assert h.last_incoming_alert_ts == 0.0   # nothing deployed yet
        h.deploy_flares_on_new_incoming()
        assert h.last_incoming_alert_ts == 100.0

    def test_incoming_suppressed_after_respawn(self):
        a = _AmmoAnalyzerStub(incoming=True, incoming_ts=100.0)
        h, _, c = _ammo(a)
        h.suppress_after_respawn(60.0)
        assert h.deploy_flares_on_new_incoming() is False
        assert not getattr(c, "pursuit_evade_alerts", []), "a suppressed alert is no engagement"

    def test_the_alert_edge_asks_the_controller_and_counts_the_arm(self):
        """ADR 163: the summary's engagement opens first, then the arm and the
        evade attach to it, all at the one alert time."""
        stats = _StatsStub()
        a = _AmmoAnalyzerStub(incoming=True, incoming_ts=100.0)
        h, _, c = _ammo(a, stats=stats)
        c.pursuit_evade_result = ("evade", True)
        assert h.deploy_flares_on_new_incoming() is True
        assert stats.events == ["flare_burst_deployed", "evade_trial_evade", "missile_evade"]
        assert len(c.pursuit_evade_alerts) == 1

    def test_a_control_engagement_counts_its_arm_and_no_evade(self):
        stats = _StatsStub()
        a = _AmmoAnalyzerStub(incoming=True, incoming_ts=100.0)
        h, _, c = _ammo(a, stats=stats)
        c.pursuit_evade_result = ("control", False)
        h.deploy_flares_on_new_incoming()
        assert stats.events == ["flare_burst_deployed", "evade_trial_control"]

    def test_an_alert_outside_the_trial_adds_nothing(self):
        stats = _StatsStub()
        a = _AmmoAnalyzerStub(incoming=True, incoming_ts=100.0)
        h, _, _ = _ammo(a, stats=stats)
        h.deploy_flares_on_new_incoming()
        assert stats.events == ["flare_burst_deployed"]

    def test_a_failing_trial_costs_neither_the_flares_nor_the_engagement(self):
        stats = _StatsStub()
        a = _AmmoAnalyzerStub(incoming=True, incoming_ts=100.0)
        h, _, c = _ammo(a, stats=stats)
        c.pursuit_evade_result = RuntimeError("boom")
        assert h.deploy_flares_on_new_incoming() is True
        assert stats.events == ["flare_burst_deployed"]

    def test_every_alert_edge_rolls_until_the_last_flare_is_out(self):
        """FR-011: the roll gets the event the burst sets after its last flare,
        not before, and the flares do not wait for the roll."""
        a = _AmmoAnalyzerStub(incoming=True, incoming_ts=100.0)
        h, _, c = _ammo(a)
        assert h.deploy_flares_on_new_incoming() is True
        assert len(c.flare_rolls) == 1
        flares_done = c.flare_rolls[0]
        assert flares_done.wait(timeout=3.0), "the burst never reported its last flare"
        assert c.flares_deployed == 3

    def test_a_suppressed_alert_rolls_nothing(self):
        a = _AmmoAnalyzerStub(incoming=True, incoming_ts=100.0)
        h, _, c = _ammo(a)
        h.suppress_after_respawn(60.0)
        h.deploy_flares_on_new_incoming()
        assert not getattr(c, "flare_rolls", [])

    def test_a_failing_roll_costs_neither_the_flares_nor_the_trial(self):
        stats = _StatsStub()
        a = _AmmoAnalyzerStub(incoming=True, incoming_ts=100.0)
        h, _, c = _ammo(a, stats=stats)
        c.flare_roll_error = RuntimeError("boom")
        c.pursuit_evade_result = ("control", False)
        assert h.deploy_flares_on_new_incoming() is True
        assert stats.events == ["flare_burst_deployed", "evade_trial_control"]
        assert c.flare_rolls[0].wait(timeout=3.0)
        assert c.flares_deployed == 3

    def test_tick_events_only_fires_set_events(self):
        a = _AmmoAnalyzerStub()
        h, _, c = _ammo(a)
        h.tick_events()
        assert c.reloads == 0
        a.low_flares_event.set()
        h.tick_events()
        assert c.reloads == 1


class TestEvadeTrialRounds:
    """ADR 165: the flare handler tells the trial where a round starts, by the
    session summary's own rule: entering a battle state from outside one."""

    def test_a_battle_entry_from_outside_a_battle_starts_a_round(self):
        h, _, c = _ammo()
        h.on_state_change(GameState.GAME_WAITING, GameState.GAME_LOBBY)
        h.on_state_change(GameState.GAME_STARTING, GameState.GAME_WAITING)
        assert c.new_rounds == 0
        h.on_state_change(GameState.GAME_BATTLE, GameState.GAME_STARTING)
        assert c.new_rounds == 1
        assert c.agreement_rounds == 1           # ADR 172, the same round start
        assert c.gun_aim_rounds == 1             # Design 021 Phase 3, the same
        assert c.closing_brake_rounds == 1       # ADR 179, the same

    def test_moves_between_battle_states_stay_in_the_round(self):
        h, _, c = _ammo()
        h.on_state_change(GameState.GAME_BATTLE, GameState.GAME_STARTING)
        h.on_state_change(GameState.GAME_BATTLE_EJECT, GameState.GAME_BATTLE)
        h.on_state_change(GameState.GAME_BATTLE_MANUAL, GameState.GAME_BATTLE_EJECT)
        h.on_state_change(GameState.GAME_BATTLE, GameState.GAME_BATTLE_MANUAL)
        assert c.new_rounds == 1
        h.on_state_change(GameState.GAME_END_B, GameState.GAME_BATTLE)
        h.on_state_change(GameState.GAME_LOBBY, GameState.GAME_END_B)
        h.on_state_change(GameState.GAME_BATTLE, GameState.GAME_STARTING)
        assert c.new_rounds == 2

    def test_a_start_mid_battle_is_a_round(self):
        """Wingman started on a battle: GAME_UNKNOWN to GAME_BATTLE opens one."""
        h, _, c = _ammo()
        h.on_state_change(GameState.GAME_BATTLE, GameState.GAME_UNKNOWN)
        assert c.new_rounds == 1

    def test_a_failing_round_start_costs_the_state_change_nothing(self):
        h, _, c = _ammo()
        c.new_round_error = RuntimeError("boom")
        h.on_state_change(GameState.GAME_BATTLE, GameState.GAME_STARTING)
        assert c.new_rounds == 1
        assert h.battle_started_ts > 0.0


class _RespawnAnalyzerStub:
    def __init__(self, *, state=GameState.GAME_BATTLE, missiles=4,
                 alive_after_observed_death=False, telemetry=None):
        self.game_state = state
        self.alive_after_observed_death = alive_after_observed_death
        self._missiles = missiles
        self._telemetry = telemetry
        self.alive_event = _EventStub()
        self.health_respawn_event = _EventStub()
        self.triggers = []
        self.health_resets = 0

    def get_ammo_missiles(self):
        return self._missiles

    def get_telemetry(self):
        return self._telemetry

    def reset_health_for_respawn(self):
        self.health_resets += 1

    def trigger_event(self, name):
        self.triggers.append(name)
        return True


class _RespawnCtrlStub:
    def __init__(self, *, mission_running=False, teardown=False, auto_restart=True,
                 ejecting=False, secondary_weapon_active=False, manual_held=False):
        self._manual_held = manual_held
        self._running = mission_running
        self._teardown = teardown
        self._auto = auto_restart
        self._ejecting = ejecting
        self._secondary_weapon_active = secondary_weapon_active
        self.restarts = 0
        self.eject_stops = 0
        self.cancels = 0
        self.spawn_guard_starts = 0
        self.spawn_alive_notifies = 0

    def is_ejecting(self):
        return self._ejecting

    def manual_held_for_round(self):
        return self._manual_held

    def is_secondary_weapon_active(self):
        return self._secondary_weapon_active

    def is_mission_running(self):
        return self._running

    def is_mission_teardown_in_progress(self):
        return self._teardown

    def is_auto_respawn_restart_enabled(self):
        return self._auto

    def restart_last_mission(self):
        self.restarts += 1

    def stop_eject_sequence(self, **kw):
        self.eject_stops += 1

    def cancel_mission(self):
        self.cancels += 1

    def set_auto_respawn_restart(self, v):
        self._auto = v

    def start_spawn_guard(self):
        self.spawn_guard_starts += 1

    def notify_spawn_alive(self):
        self.spawn_alive_notifies += 1


def _respawn(analyzer=None, ctrl=None, *, stability_s=0.0, enemy=None, ammo=None,
             emit_capture_event=None, crash_capture=None, clock=None,
             behavior_tree=None):
    from wingman.main import RespawnState, _alive_transition_disposition
    from wingman.tick_handlers import RespawnHandler
    a = analyzer or _RespawnAnalyzerStub()
    c = ctrl or _RespawnCtrlStub()
    enemy = enemy or SimpleNamespace(arm=lambda: None)
    # last_incoming_alert_ts: ADR 143's classifier reads this — 0.0 (never)
    # is the fail-open default for a stub that isn't exercising it.
    ammo = ammo or SimpleNamespace(suppress_after_respawn=lambda s: None,
                                   last_incoming_alert_ts=0.0)
    # Real capture disabled by default — no test should write to disk
    # unless it is specifically exercising ADR 137 D5's capture behavior.
    mission_cfg = {"respawn_clear_stability_s": stability_s,
                   "crash_capture": {"enabled": False} if crash_capture is None else crash_capture}
    h = RespawnHandler(a, c, mission_cfg,
                       enemy_presence=enemy, ammo_events=ammo,
                       behavior_tree=behavior_tree,
                       disposition_fn=_alive_transition_disposition,
                       respawn_state_enum=RespawnState,
                       emit_capture_event=emit_capture_event,
                       clock=clock or time.time)
    return h, a, c


class _FakeClock:
    """Settable clock — the fixed-lookback selection (ADR 137 D8) picks a
    buffered sample by its AGE, which a real test executing in milliseconds
    cannot exercise meaningfully with time.time() alone."""

    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


class TestAliveTransitionFlow:
    """ADR 059/061: the alive event is the only restart path and is never
    consumed silently."""

    def test_restarts_when_clear_and_stable(self):
        h, a, c = _respawn()
        h.note_respawn_screen(False)   # arms the clear clock
        h.handle_alive_transition()
        assert c.restarts == 1

    def test_deferral_rearms_the_one_shot_event(self):
        """Respawn screen still up → must re-arm, never swallow (ADR 059)."""
        h, a, c = _respawn()
        h.note_respawn_screen(True)    # clear clock == 0
        h.handle_alive_transition()
        assert c.restarts == 0
        assert a.alive_event.is_set()  # re-armed for the next tick

    def test_stability_window_defers_and_rearms(self):
        h, a, c = _respawn(stability_s=999.0)
        h.note_respawn_screen(False)
        h.handle_alive_transition()
        assert c.restarts == 0
        assert a.alive_event.is_set()

    def test_eject_with_observed_death_terminates_eject_and_rearms(self):
        """ADR 061: the missed-overlay respawn case."""
        a = _RespawnAnalyzerStub(state=GameState.GAME_BATTLE_EJECT,
                                 alive_after_observed_death=True)
        h, a, c = _respawn(a)
        h.note_respawn_screen(False)
        h.handle_alive_transition()
        assert c.eject_stops == 1
        assert a.alive_event.is_set()   # restart fires once state returns to battle
        assert c.restarts == 0

    def test_eject_without_observed_death_is_consumed(self):
        a = _RespawnAnalyzerStub(state=GameState.GAME_BATTLE_EJECT,
                                 alive_after_observed_death=False)
        h, a, c = _respawn(a)
        h.note_respawn_screen(False)
        h.handle_alive_transition()
        assert c.eject_stops == 0
        assert not a.alive_event.is_set()

    def test_manual_state_never_restarts(self):
        a = _RespawnAnalyzerStub(state=GameState.GAME_BATTLE_MANUAL)
        h, a, c = _respawn(a)
        h.note_respawn_screen(False)
        h.handle_alive_transition()
        assert c.restarts == 0

    def test_teardown_race_defers_and_rearms(self):
        """v1.6.29 race: lock held by a CANCELLED mission thread."""
        h, a, c = _respawn(ctrl=_RespawnCtrlStub(mission_running=True, teardown=True))
        h.note_respawn_screen(False)
        h.handle_alive_transition()
        assert c.restarts == 0
        assert a.alive_event.is_set()

    def test_genuine_running_mission_consumes_without_rearm(self):
        h, a, c = _respawn(ctrl=_RespawnCtrlStub(mission_running=True, teardown=False))
        h.note_respawn_screen(False)
        h.handle_alive_transition()
        assert c.restarts == 0
        assert not a.alive_event.is_set()

    def test_empty_missiles_skips_restart(self):
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=0))
        h.note_respawn_screen(False)
        h.handle_alive_transition()
        assert c.restarts == 0

    def test_auto_restart_disabled_consumes(self):
        h, a, c = _respawn(ctrl=_RespawnCtrlStub(auto_restart=False))
        h.note_respawn_screen(False)
        h.handle_alive_transition()
        assert c.restarts == 0


class TestRespawnDetection:
    def _gs(self, respawning=True):
        return {"is_respawning": respawning, "respawn_confidence": 1.0}

    def test_detection_runs_the_flow_and_requests_continue(self):
        h, a, c = _respawn()
        assert h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE) is True
        assert c.cancels == 1
        assert a.health_resets == 1
        assert not a.alive_event.is_set()   # stale pending event cleared

    def test_no_respawn_is_a_noop(self):
        h, a, c = _respawn()
        assert h.tick_detect(object(), self._gs(False), GameState.GAME_BATTLE) is False
        assert c.cancels == 0

    def test_eject_is_stopped_even_when_cooldown_suppresses_restart(self):
        """CR-013-4 regression: the eject interrupt must not be nested under
        the restart dedup cooldown."""
        h, a, c = _respawn()
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)   # arms cooldown
        h.note_gameplay_resumed()
        c.cancels = 0
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)   # inside cooldown
        assert c.eject_stops == 2      # stopped both times
        assert c.cancels == 0          # but the restart flow was suppressed

    def test_health_fallback_event_triggers_the_flow(self):
        """ADR 064 dual mode: OCR missed the overlay, health evidence fired."""
        h, a, c = _respawn()
        a.health_respawn_event.set()
        assert h.tick_detect(object(), self._gs(False), GameState.GAME_BATTLE) is True
        assert c.cancels == 1
        assert not a.health_respawn_event.is_set()   # consumed

    def test_manual_death_returns_to_auto(self):
        """ADR 059: death ends manual takeover and the last mission resumes.

        Briefly shipped the other way on 2026-08-30 — the operator then hit two
        deaths inside one takeover, each needing 'u' before wingman would fly
        again, which makes an unattended session need attending."""
        h, a, c = _respawn(_RespawnAnalyzerStub(state=GameState.GAME_BATTLE_MANUAL))
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE_MANUAL)
        assert "respawn_reset" in a.triggers

    def test_manual_can_be_made_to_survive_death(self):
        """The persisting behaviour stays reachable — it is a default, not a
        removal."""
        h, a, c = _respawn(_RespawnAnalyzerStub(state=GameState.GAME_BATTLE_MANUAL))
        h._manual_persists_through_respawn = True
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE_MANUAL)
        assert "respawn_reset" not in a.triggers

    def test_an_enter_hold_survives_death_whatever_the_config(self):
        """SAF-001.4 (operator, 2026-10-30): a takeover by Enter holds until the
        round ends. The respawn keeps GAME_BATTLE_MANUAL and promises no restart:
        the operator flies the new life."""
        h, a, c = _respawn(_RespawnAnalyzerStub(state=GameState.GAME_BATTLE_MANUAL),
                           _RespawnCtrlStub(manual_held=True, auto_restart=False))
        assert h._manual_persists_through_respawn is False
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE_MANUAL)
        assert "respawn_reset" not in a.triggers
        assert c._auto is False

    def test_latch_dedupes_while_screen_persists(self):
        h, a, c = _respawn()
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        assert c.cancels == 1   # RESPAWNING latch blocks the second run

    def test_gameplay_resumed_clears_the_latch(self):
        from wingman.main import RespawnState
        h, a, c = _respawn()
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        assert h.state == RespawnState.RESPAWNING
        h.note_gameplay_resumed()
        assert h.state == RespawnState.IDLE

    def test_collaborators_are_called_explicitly_not_via_shared_state(self):
        """ADR 060 rule 2: cross-concern effects are named calls."""
        armed, suppressed = [], []
        h, a, c = _respawn(enemy=SimpleNamespace(arm=lambda: armed.append(1)),
                           ammo=SimpleNamespace(suppress_after_respawn=suppressed.append,
                                                last_incoming_alert_ts=0.0))
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        assert armed == [1]
        assert suppressed == [10.0]


class TestCrashWithMissilesInstrument:
    """ADR 137: crashed into terrain while still armed, not a deliberate
    eject (ADR 069/106/109's intentional empty-rack trade)."""

    def _gs(self, respawning=True):
        return {"is_respawning": respawning, "respawn_confidence": 1.0}

    def test_emits_when_not_ejecting_and_missiles_remain(self):
        events = []
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2),
                           emit_capture_event=events.append)
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        assert "crash_with_missiles" in events

    def test_does_not_emit_while_ejecting(self):
        events = []
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2),
                           ctrl=_RespawnCtrlStub(ejecting=True),
                           emit_capture_event=events.append)
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        assert "crash_with_missiles" not in events

    def test_does_not_emit_when_secondary_weapon_was_active(self):
        """ADR 136/137: once heatdive has switched weapons this dive,
        AMMO_MISSILE reads the heatseeker rack, not the primary one — a
        crash here is not "still had missiles" in the sense this stat
        tracks, even though is_ejecting() may already read False (the eject
        sequence can end before the aircraft actually dies)."""
        events = []
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2),
                           ctrl=_RespawnCtrlStub(ejecting=False, secondary_weapon_active=True),
                           emit_capture_event=events.append)
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        assert "crash_with_missiles" not in events
        assert "respawn_detected" in events   # only the crash count is suppressed

    def test_still_emits_when_secondary_weapon_inactive(self):
        events = []
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2),
                           ctrl=_RespawnCtrlStub(ejecting=False, secondary_weapon_active=False),
                           emit_capture_event=events.append)
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        assert "crash_with_missiles" in events

    def test_does_not_emit_when_missiles_already_zero(self):
        """Nothing was wasted — this respawn belongs to the eject/empty-rack
        path even if the eject state itself already cleared."""
        events = []
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=0),
                           emit_capture_event=events.append)
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        assert "crash_with_missiles" not in events

    def test_emits_when_missiles_unreadable(self):
        """Fail-open: an OCR miss counts as still-armed (ADR 137) — the cost
        of a false positive here is far lower than a silently uncounted
        real crash."""
        events = []
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=None),
                           emit_capture_event=events.append)
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        assert "crash_with_missiles" in events

    def test_respawn_detected_still_emitted_alongside_it(self):
        events = []
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2),
                           emit_capture_event=events.append)
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        # ADR 143: no recent incoming alert or hard emergency in this stub
        # (both default timestamps are 0.0, i.e. "never") — unclassified.
        assert events == ["crash_with_missiles", "died_armed_unclassified",
                          "respawn_detected"]

    def test_logs_the_raw_altitude_not_the_smoothed_one(self, caplog):
        """ADR 137 D4, code-review finding 2026-09-11: stable_value lags real
        altitude by up to ~1500m in a fast dive (the exact mechanism D4
        exists to work around) — the diagnostic line must report .value."""
        snap = TelemetrySnapshot(
            speed=TelemetrySignal(value=900, stable_value=900, ts=1.0, rate=0.0),
            altitude=TelemetrySignal(value=317, stable_value=1820, ts=1.0, rate=-602.0),
            taken_at_s=1.0)
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=1, telemetry=snap),
                           emit_capture_event=lambda _n: None)
        with caplog.at_level("WARNING"):
            h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        [msg] = [r.getMessage() for r in caplog.records if "DIED ARMED" in r.getMessage()]
        assert "alt=317" in msg, msg
        assert "1820" not in msg, msg
        assert "rate=-602.0" in msg, msg

    def test_a_telemetry_read_failure_does_not_break_the_tick(self):
        """The diagnostic must never be able to take down respawn handling —
        the same fail-safe posture _capture_crash_frame already has."""
        class _BoomAnalyzer(_RespawnAnalyzerStub):
            def get_telemetry(self):
                raise RuntimeError("ocr thread died mid-read")
        events = []
        h, a, c = _respawn(_BoomAnalyzer(missiles=2), emit_capture_event=events.append)
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)   # must not raise
        assert events == ["crash_with_missiles", "died_armed_unclassified",
                          "respawn_detected"]


class _BehaviorTreeStub:
    """Minimal stand-in for BehaviorTreeHandler — just the two calls
    RespawnHandler makes on it: arm_absence_clock() (unrelated to ADR 143,
    called unconditionally) and climb_last_hard_emergency_ts() (ADR 143's
    terrain signal)."""

    def __init__(self, last_hard_emergency_ts=0.0):
        self._ts = last_hard_emergency_ts

    def arm_absence_clock(self):
        pass

    def climb_last_hard_emergency_ts(self):
        return self._ts


class TestDiedArmedClassification:
    """ADR 143: enemy_fire / terrain / unclassified, computed from a recent
    incoming-missile alert vs. a recent hard climb emergency — replacing the
    misleading "it's all a crash" framing ADR 137's own seventh trial found
    was mostly wrong (89% level-or-climbing, consistent with getting shot
    down rather than flying into anything)."""

    def _gs(self, respawning=True):
        return {"is_respawning": respawning, "respawn_confidence": 1.0}

    def test_enemy_fire_when_incoming_alert_recent(self):
        events = []
        clock = _FakeClock(1000.0)
        ammo = SimpleNamespace(suppress_after_respawn=lambda s: None,
                               last_incoming_alert_ts=994.0)   # 6s ago
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2), ammo=ammo,
                           clock=clock, emit_capture_event=events.append)
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        assert "died_armed_enemy_fire" in events

    def test_enemy_fire_lookback_is_configurable(self):
        """An alert just outside the configured window must not classify as
        enemy fire — the default is a starting point, not load-bearing."""
        events = []
        clock = _FakeClock(1000.0)
        ammo = SimpleNamespace(suppress_after_respawn=lambda s: None,
                               last_incoming_alert_ts=989.0)   # 11s ago
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2), ammo=ammo,
                           clock=clock, emit_capture_event=events.append,
                           crash_capture={"enabled": False,
                                          "enemy_fire_lookback_s": 10.0})
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        assert "died_armed_unclassified" in events
        assert "died_armed_enemy_fire" not in events

    def test_terrain_when_hard_emergency_recent(self):
        events = []
        clock = _FakeClock(1000.0)
        ammo = SimpleNamespace(suppress_after_respawn=lambda s: None,
                               last_incoming_alert_ts=0.0)   # never
        bt = _BehaviorTreeStub(last_hard_emergency_ts=997.0)   # 3s ago
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2), ammo=ammo,
                           clock=clock, behavior_tree=bt,
                           emit_capture_event=events.append)
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        assert "died_armed_terrain" in events

    def test_both_signals_recent_is_contested_not_terrain(self):
        """Terrain used to win this tie. On 2026-10-03, 5 of 35 terrain-labelled
        deaths had a missile alert active up to the death, 3 of them with 16 s
        or more to the ground: a missile kill during a dive recovery."""
        events = []
        clock = _FakeClock(1000.0)
        ammo = SimpleNamespace(suppress_after_respawn=lambda s: None,
                               last_incoming_alert_ts=996.0)   # 4s ago
        bt = _BehaviorTreeStub(last_hard_emergency_ts=998.0)   # 2s ago
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2), ammo=ammo,
                           clock=clock, behavior_tree=bt,
                           emit_capture_event=events.append)
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        assert "died_armed_contested" in events
        assert "died_armed_terrain" not in events
        assert "died_armed_enemy_fire" not in events

    def test_unclassified_when_neither_signal_is_recent(self):
        events = []
        clock = _FakeClock(1000.0)
        ammo = SimpleNamespace(suppress_after_respawn=lambda s: None,
                               last_incoming_alert_ts=0.0)
        bt = _BehaviorTreeStub(last_hard_emergency_ts=0.0)
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2), ammo=ammo,
                           clock=clock, behavior_tree=bt,
                           emit_capture_event=events.append)
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        assert "died_armed_unclassified" in events

    def test_no_behavior_tree_wired_falls_back_to_incoming_only(self):
        """replay mode / a minimal harness: behavior_tree=None must not
        raise, and must simply never contribute a terrain verdict."""
        events = []
        clock = _FakeClock(1000.0)
        ammo = SimpleNamespace(suppress_after_respawn=lambda s: None,
                               last_incoming_alert_ts=995.0)   # 5s ago
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2), ammo=ammo,
                           clock=clock, behavior_tree=None,
                           emit_capture_event=events.append)
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        assert "died_armed_enemy_fire" in events

    def test_log_line_names_the_cause_and_incoming_age(self, caplog):
        clock = _FakeClock(1000.0)
        ammo = SimpleNamespace(suppress_after_respawn=lambda s: None,
                               last_incoming_alert_ts=994.0)   # 6s ago
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2), ammo=ammo,
                           clock=clock)
        with caplog.at_level("WARNING"):
            h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        [msg] = [r.getMessage() for r in caplog.records if "DIED ARMED" in r.getMessage()]
        assert "cause=enemy_fire" in msg, msg
        assert "incoming 6.0s ago" in msg, msg


class TestCrashCapture:
    """ADR 137 D5: a frame saved at the exact crash_with_missiles tick —
    log-only evidence could not tell a perception gap from an ordinary
    death screen, since every OCR channel reads "no digits" either way."""

    def _gs(self, respawning=True):
        return {"is_respawning": respawning, "respawn_confidence": 1.0}

    def _no_real_disk(self, monkeypatch):
        from pathlib import Path
        monkeypatch.setattr(Path, "mkdir", lambda *a, **kw: None)

    def test_saves_a_frame_on_crash_when_enabled(self, monkeypatch):
        import cv2
        self._no_real_disk(monkeypatch)
        writes = []
        monkeypatch.setattr(cv2, "imwrite",
                            lambda path, frame: writes.append((path, frame)) or True)
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2),
                           crash_capture={"enabled": True, "max_per_session": 20,
                                          "dir": "test_screenshots/crash_with_missiles"})
        h.tick_detect("a_frame", self._gs(True), GameState.GAME_BATTLE)
        assert len(writes) == 1
        assert writes[0][1] == "a_frame"
        assert "test_screenshots/crash_with_missiles" in writes[0][0]

    def test_disabled_never_writes(self, monkeypatch):
        import cv2
        writes = []
        monkeypatch.setattr(cv2, "imwrite",
                            lambda path, frame: writes.append((path, frame)) or True)
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2),
                           crash_capture={"enabled": False})
        h.tick_detect("a_frame", self._gs(True), GameState.GAME_BATTLE)
        assert writes == []

    def test_no_crash_no_capture(self, monkeypatch):
        import cv2
        writes = []
        monkeypatch.setattr(cv2, "imwrite",
                            lambda path, frame: writes.append((path, frame)) or True)
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=0),   # empty rack: not a crash
                           crash_capture={"enabled": True, "max_per_session": 20,
                                          "dir": "test_screenshots/crash_with_missiles"})
        h.tick_detect("a_frame", self._gs(True), GameState.GAME_BATTLE)
        assert writes == []

    def test_stops_at_the_session_cap(self, monkeypatch):
        """Exercises _capture_crash_frame directly — tick_detect's own
        cooldown (ADR 059) means driving four crashes through the full
        respawn flow in one test would test the cooldown, not the cap."""
        import cv2
        self._no_real_disk(monkeypatch)
        writes = []
        monkeypatch.setattr(cv2, "imwrite",
                            lambda path, frame: writes.append((path, frame)) or True)
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2),
                           crash_capture={"enabled": True, "max_per_session": 2,
                                          "dir": "test_screenshots/crash_with_missiles"})
        for _ in range(4):
            h._capture_crash_frame("a_frame")
        assert len(writes) == 2

    def test_same_second_captures_get_distinct_filenames(self, monkeypatch):
        """Regression guard, code-review finding 2026-09-11: the filename
        must not depend only on wall-clock seconds — two captures landing in
        the same second must not overwrite each other."""
        import cv2
        self._no_real_disk(monkeypatch)
        writes = []
        monkeypatch.setattr(cv2, "imwrite",
                            lambda path, frame: writes.append(path) or True)
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2),
                           crash_capture={"enabled": True, "max_per_session": 20,
                                          "dir": "test_screenshots/crash_with_missiles"})
        h._capture_crash_frame("frame_1")
        h._capture_crash_frame("frame_2")
        assert len(writes) == 2
        assert writes[0] != writes[1], writes

    def test_imwrite_returning_false_is_not_counted_as_saved(self, monkeypatch):
        """Regression guard, code-review finding 2026-09-11: cv2.imwrite can
        fail by returning False rather than raising — that must not be
        recorded as a successful capture."""
        import cv2
        self._no_real_disk(monkeypatch)
        monkeypatch.setattr(cv2, "imwrite", lambda path, frame: False)
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2),
                           crash_capture={"enabled": True, "max_per_session": 20,
                                          "dir": "test_screenshots/crash_with_missiles"})
        h._capture_crash_frame("a_frame")
        assert h._crash_captures == 0

    def test_a_write_failure_does_not_raise(self, monkeypatch):
        import cv2
        self._no_real_disk(monkeypatch)
        def _boom(_path, _frame):
            raise OSError("disk full")
        monkeypatch.setattr(cv2, "imwrite", _boom)
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2),
                           crash_capture={"enabled": True, "max_per_session": 20,
                                          "dir": "test_screenshots/crash_with_missiles"})
        # Must not raise — a capture failure is not allowed to break respawn handling.
        h.tick_detect("a_frame", self._gs(True), GameState.GAME_BATTLE)

    def test_none_frame_is_skipped(self, monkeypatch):
        import cv2
        writes = []
        monkeypatch.setattr(cv2, "imwrite",
                            lambda path, frame: writes.append((path, frame)) or True)
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2),
                           crash_capture={"enabled": True, "max_per_session": 20,
                                          "dir": "test_screenshots/crash_with_missiles"})
        h.tick_detect(None, self._gs(True), GameState.GAME_BATTLE)
        assert writes == []

    def test_enabled_defaults_to_off_when_section_is_absent(self, monkeypatch):
        """Code-review finding 2026-09-11: a config/caller that omits
        crash_capture entirely must not silently start writing to disk."""
        import cv2
        from wingman.main import RespawnState, _alive_transition_disposition
        from wingman.tick_handlers import RespawnHandler
        writes = []
        monkeypatch.setattr(cv2, "imwrite",
                            lambda path, frame: writes.append((path, frame)) or True)
        h = RespawnHandler(
            _RespawnAnalyzerStub(missiles=2), _RespawnCtrlStub(), {},  # no crash_capture key at all
            enemy_presence=SimpleNamespace(arm=lambda: None),
            ammo_events=SimpleNamespace(suppress_after_respawn=lambda s: None,
                                        last_incoming_alert_ts=0.0),
            disposition_fn=_alive_transition_disposition,
            respawn_state_enum=RespawnState)
        h.tick_detect("a_frame", self._gs(True), GameState.GAME_BATTLE)
        assert writes == []

    def test_replay_mode_disables_capture_even_if_config_enables_it(self):
        """Code-review finding 2026-09-11: rr-path1-gate and the OCR replay
        integration tests run the real main.py against the real config.yaml
        (crash_capture enabled) — replay_mode must still suppress real writes."""
        h, a, c = _respawn(_RespawnAnalyzerStub(missiles=2),
                           crash_capture={"enabled": True, "max_per_session": 20})
        assert h._crash_capture_enabled is True   # sanity: enabled without replay_mode
        from wingman.main import RespawnState, _alive_transition_disposition
        from wingman.tick_handlers import RespawnHandler
        h2 = RespawnHandler(
            _RespawnAnalyzerStub(missiles=2), _RespawnCtrlStub(),
            {"crash_capture": {"enabled": True, "max_per_session": 20}},
            enemy_presence=SimpleNamespace(arm=lambda: None),
            ammo_events=SimpleNamespace(suppress_after_respawn=lambda s: None),
            disposition_fn=_alive_transition_disposition,
            respawn_state_enum=RespawnState,
            replay_mode=True)
        assert h2._crash_capture_enabled is False


class _FakeFrame:
    """Minimal frame stand-in with a real .copy(), unlike the plain
    str/object() frames most other tests use — needed because the pre-crash
    buffer calls .copy() on whatever it samples."""

    def __init__(self, label):
        self.label = label

    def copy(self):
        return _FakeFrame(self.label)

    def __eq__(self, other):
        return isinstance(other, _FakeFrame) and self.label == other.label

    def __repr__(self):
        return f"_FakeFrame({self.label!r})"


class TestPreCrashBuffer:
    """ADR 137 D8: crash_with_missiles fires on respawn-DETECTED, after the
    in-flight HUD has already been replaced by several seconds of death
    sequence (explosion, respawn text, KILLED BY panel) with inconsistent
    per-tick OCR visibility throughout. Three prior cuts each picked "the
    newest sample that still looked valid" and each found a new way for a
    dying tick to still look valid — held-over altitude, a plausible-looking
    missile misread, an unrecognized respawn-text color variant. This
    settled on a fixed lookback instead: always use whichever buffered
    frame is closest to `pre_crash_lookback_s` before detection, sidestepping
    the need to detect where the death sequence actually starts."""

    def _gs(self, respawning=True):
        return {"is_respawning": respawning, "respawn_confidence": 1.0}

    def _flying_ctrl(self):
        return _RespawnCtrlStub(mission_running=True)

    def test_buffers_while_flying_with_a_running_mission(self):
        h, a, c = _respawn(
            _RespawnAnalyzerStub(missiles=2),
            ctrl=self._flying_ctrl(),
            crash_capture={"enabled": True, "pre_crash_buffer_s": 8.0})
        h.tick_detect(_FakeFrame("t1"), self._gs(False), GameState.GAME_BATTLE)
        assert len(h._pre_crash_buffer) == 1

    def test_does_not_buffer_without_a_running_mission(self):
        h, a, c = _respawn(
            _RespawnAnalyzerStub(missiles=2),
            ctrl=_RespawnCtrlStub(mission_running=False),
            crash_capture={"enabled": True, "pre_crash_buffer_s": 8.0})
        h.tick_detect(_FakeFrame("t1"), self._gs(False), GameState.GAME_BATTLE)
        assert len(h._pre_crash_buffer) == 0

    def test_does_not_buffer_outside_game_battle(self):
        h, a, c = _respawn(
            _RespawnAnalyzerStub(missiles=2),
            ctrl=self._flying_ctrl(),
            crash_capture={"enabled": True, "pre_crash_buffer_s": 8.0})
        h.tick_detect(_FakeFrame("t1"), self._gs(False), GameState.GAME_BATTLE_MANUAL)
        assert len(h._pre_crash_buffer) == 0

    def test_does_not_buffer_when_crash_capture_disabled(self):
        """No point paying the frame.copy() cost when nothing will ever
        read the buffer."""
        h, a, c = _respawn(
            _RespawnAnalyzerStub(missiles=2),
            ctrl=self._flying_ctrl(),
            crash_capture={"enabled": False})
        h.tick_detect(_FakeFrame("t1"), self._gs(False), GameState.GAME_BATTLE)
        assert len(h._pre_crash_buffer) == 0

    def test_does_not_buffer_a_tick_where_respawn_is_already_detected(self):
        """Live regression, 2026-09-12: even with the freshness fix, a saved
        frame was still a KILLED BY panel — missiles read a plausible,
        non-stale number (no holdover at that layer) while the death
        overlay was already up, likely OCR catching part of the panel's own
        stat digits. current_game_state can lag a tick or two behind the
        per-tick game_state['is_respawning'] flag the respawn OCR sets —
        this must gate on the more direct, immediate signal."""
        h, a, c = _respawn(
            _RespawnAnalyzerStub(missiles=2),
            ctrl=self._flying_ctrl(),
            crash_capture={"enabled": True, "pre_crash_buffer_s": 8.0})
        # Calls the sampler directly (not tick_detect) so this stays a unit
        # test of the buffering gate alone — a respawning tick would also
        # walk into the full crash-detection flow, which is a separate
        # behavior already covered elsewhere.
        h._sample_pre_crash_buffer(_FakeFrame("t1"), self._gs(True), GameState.GAME_BATTLE)
        assert len(h._pre_crash_buffer) == 0

    def test_buffers_even_when_nothing_is_readable(self):
        """The frame itself is always valid, regardless of whether OCR read
        anything this tick — buffering no longer requires missiles or
        altitude to be available. Fixed-lookback selection (below) is what
        makes this safe: a tick with nothing readable simply contributes a
        candidate with None numbers, it does not become "the" pick unless
        its age happens to be the closest to the target."""
        h, a, c = _respawn(
            _RespawnAnalyzerStub(missiles=None, telemetry=None),
            ctrl=self._flying_ctrl(),
            crash_capture={"enabled": True, "pre_crash_buffer_s": 8.0})
        h.tick_detect(_FakeFrame("t1"), self._gs(False), GameState.GAME_BATTLE)
        assert len(h._pre_crash_buffer) == 1
        _, missiles, alt, rate, _ts = h._pre_crash_buffer[0]
        assert missiles is None and alt is None and rate is None

    def test_buffered_entry_reports_missiles_when_readable(self):
        h, a, c = _respawn(
            _RespawnAnalyzerStub(missiles=2, telemetry=None),
            ctrl=self._flying_ctrl(),
            crash_capture={"enabled": True, "pre_crash_buffer_s": 8.0})
        h.tick_detect(_FakeFrame("t1"), self._gs(False), GameState.GAME_BATTLE)
        _, missiles, _alt, _rate, _ts = h._pre_crash_buffer[0]
        assert missiles == 2

    def test_buffered_entry_omits_a_stale_altitude_reading(self):
        """TelemetrySignal.value holds its last reading for up to
        stale_after_s (6.0s default) so slower consumers can tolerate brief
        OCR gaps — it is not "the HUD shows this now." The tick still gets
        buffered (frames are always valid), but the stored altitude must
        not be a misleadingly stale number."""
        snap = TelemetrySnapshot(
            speed=TelemetrySignal(value=500, stable_value=500, ts=1.0, rate=0.0),
            altitude=TelemetrySignal(value=2000, stable_value=2000, ts=1.0, rate=-100.0),
            taken_at_s=9.0)   # 8s old — well past a live tick, still under the 6s default
        h, a, c = _respawn(
            _RespawnAnalyzerStub(missiles=None, telemetry=snap),
            ctrl=self._flying_ctrl(),
            crash_capture={"enabled": True, "pre_crash_buffer_s": 8.0,
                           "pre_crash_freshness_s": 2.0})
        h.tick_detect(_FakeFrame("t1"), self._gs(False), GameState.GAME_BATTLE)
        assert len(h._pre_crash_buffer) == 1
        _, _missiles, alt, rate, _ts = h._pre_crash_buffer[0]
        assert alt is None and rate is None

    def test_buffered_entry_reports_a_fresh_altitude_reading(self):
        snap = TelemetrySnapshot(
            speed=TelemetrySignal(value=500, stable_value=500, ts=9.0, rate=0.0),
            altitude=TelemetrySignal(value=2000, stable_value=2000, ts=9.0, rate=-100.0),
            taken_at_s=9.2)   # 0.2s old — genuinely just read
        h, a, c = _respawn(
            _RespawnAnalyzerStub(missiles=None, telemetry=snap),
            ctrl=self._flying_ctrl(),
            crash_capture={"enabled": True, "pre_crash_buffer_s": 8.0,
                           "pre_crash_freshness_s": 2.0})
        h.tick_detect(_FakeFrame("t1"), self._gs(False), GameState.GAME_BATTLE)
        _, _missiles, alt, _rate, _ts = h._pre_crash_buffer[0]
        assert alt == 2000

    def test_prunes_entries_older_than_the_window(self):
        clock = _FakeClock(1000.0)
        h, a, c = _respawn(
            _RespawnAnalyzerStub(missiles=2),
            ctrl=self._flying_ctrl(), clock=clock,
            crash_capture={"enabled": True, "pre_crash_buffer_s": 5.0})
        stale = (_FakeFrame("stale"), 2, None, None, clock.t - 60.0)
        h._pre_crash_buffer.append(stale)
        h.tick_detect(_FakeFrame("fresh"), self._gs(False), GameState.GAME_BATTLE)
        assert stale not in h._pre_crash_buffer
        assert len(h._pre_crash_buffer) == 1

    # -- fixed-lookback selection --------------------------------------------

    def test_lookback_picks_the_entry_closest_to_the_target_age(self):
        """The core of the D8 redesign: not the newest sample, whichever one
        is closest to pre_crash_lookback_s seconds old at the moment of
        picking."""
        clock = _FakeClock(1000.0)
        h, a, c = _respawn(
            _RespawnAnalyzerStub(missiles=1), ctrl=self._flying_ctrl(), clock=clock,
            crash_capture={"enabled": True, "pre_crash_buffer_s": 8.0,
                           "pre_crash_lookback_s": 5.0})
        # Candidates at ages (relative to the pick, at t=1000): 7s, 5s, 3s, 1s.
        for label, age in [("age7", 7.0), ("age5", 5.0), ("age3", 3.0), ("age1", 1.0)]:
            h._pre_crash_buffer.append((_FakeFrame(label), 1, None, None, 1000.0 - age))
        pre = h._lookback_pre_crash_sample()
        assert pre[0] == _FakeFrame("age5")

    def test_lookback_picks_the_nearest_when_no_exact_match(self):
        clock = _FakeClock(1000.0)
        h, a, c = _respawn(
            _RespawnAnalyzerStub(missiles=1), ctrl=self._flying_ctrl(), clock=clock,
            crash_capture={"enabled": True, "pre_crash_buffer_s": 8.0,
                           "pre_crash_lookback_s": 5.0})
        for label, age in [("age7", 7.0), ("age4.2", 4.2), ("age1", 1.0)]:
            h._pre_crash_buffer.append((_FakeFrame(label), 1, None, None, 1000.0 - age))
        pre = h._lookback_pre_crash_sample()
        assert pre[0] == _FakeFrame("age4.2")   # closer to 5.0 than age7 (2.0 vs 0.8 away)

    def test_lookback_returns_none_for_an_empty_buffer(self):
        h, a, c = _respawn(
            _RespawnAnalyzerStub(missiles=1), ctrl=self._flying_ctrl(),
            crash_capture={"enabled": True, "pre_crash_buffer_s": 8.0})
        assert h._lookback_pre_crash_sample() is None

    def test_crash_capture_uses_the_lookback_frame_not_the_death_screen_frame(
            self, monkeypatch):
        """End-to-end: the frame saved to disk comes from the fixed-lookback
        pick, not the tick where the death overlay has already replaced the
        HUD — with only one candidate buffered, it wins regardless of the
        exact target age."""
        import cv2
        writes = []
        monkeypatch.setattr(cv2, "imwrite",
                            lambda path, frame: writes.append((path, frame)) or True)
        snap = TelemetrySnapshot(
            speed=TelemetrySignal(value=900, stable_value=900, ts=1.0, rate=0.0),
            altitude=TelemetrySignal(value=1500, stable_value=1500, ts=1.0, rate=-400.0),
            taken_at_s=1.0)
        analyzer = _RespawnAnalyzerStub(missiles=3, telemetry=snap)
        clock = _FakeClock(1.0)
        h, a, c = _respawn(
            analyzer, ctrl=self._flying_ctrl(), clock=clock,
            crash_capture={"enabled": True, "max_per_session": 20,
                           "pre_crash_buffer_s": 8.0, "pre_crash_lookback_s": 5.0,
                           "dir": "test_screenshots/crash_with_missiles"})
        # One live tick while the HUD is still readable.
        h.tick_detect(_FakeFrame("pre_crash"), self._gs(False), GameState.GAME_BATTLE)
        # The death tick: HUD already gone, exactly like a real death screen.
        analyzer._missiles = None
        analyzer._telemetry = None
        clock.advance(0.1)
        h.tick_detect(_FakeFrame("death_screen"), self._gs(True), GameState.GAME_BATTLE)
        assert len(writes) == 1
        assert writes[0][1] == _FakeFrame("pre_crash")

    def test_logs_the_lookback_numbers_not_none(self, caplog):
        snap = TelemetrySnapshot(
            speed=TelemetrySignal(value=900, stable_value=900, ts=1.0, rate=0.0),
            altitude=TelemetrySignal(value=1500, stable_value=1500, ts=1.0, rate=-400.0),
            taken_at_s=1.0)
        analyzer = _RespawnAnalyzerStub(missiles=3, telemetry=snap)
        clock = _FakeClock(1.0)
        h, a, c = _respawn(
            analyzer, ctrl=self._flying_ctrl(), clock=clock,
            crash_capture={"enabled": True, "pre_crash_buffer_s": 8.0})
        h.tick_detect(_FakeFrame("pre_crash"), self._gs(False), GameState.GAME_BATTLE)
        analyzer._missiles = None
        analyzer._telemetry = None
        clock.advance(0.1)
        with caplog.at_level("WARNING"):
            h.tick_detect(_FakeFrame("death_screen"), self._gs(True), GameState.GAME_BATTLE)
        [msg] = [r.getMessage() for r in caplog.records if "DIED ARMED" in r.getMessage()]
        assert "3 missile" in msg, msg
        assert "alt=1500" in msg, msg
        assert "rate=-400.0" in msg, msg
        assert "pre-crash frame" in msg, msg

    def test_falls_back_to_the_current_frame_when_buffer_is_empty(
            self, monkeypatch):
        """No prior live tick was ever buffered (e.g. death on the very
        first tick) — must behave exactly like the pre-D8 instrument rather
        than crash or silently drop the capture."""
        import cv2
        writes = []
        monkeypatch.setattr(cv2, "imwrite",
                            lambda path, frame: writes.append((path, frame)) or True)
        h, a, c = _respawn(
            _RespawnAnalyzerStub(missiles=2),
            crash_capture={"enabled": True, "max_per_session": 20,
                           "pre_crash_buffer_s": 8.0,
                           "dir": "test_screenshots/crash_with_missiles"})
        h.tick_detect(_FakeFrame("only_frame"), self._gs(True), GameState.GAME_BATTLE)
        assert writes[0][1] == _FakeFrame("only_frame")

    def test_falls_back_log_names_the_missing_buffer(self, caplog):
        h, a, c = _respawn(
            _RespawnAnalyzerStub(missiles=2),
            crash_capture={"enabled": True, "pre_crash_buffer_s": 8.0})
        with caplog.at_level("WARNING"):
            h.tick_detect(_FakeFrame("only_frame"), self._gs(True), GameState.GAME_BATTLE)
        [msg] = [r.getMessage() for r in caplog.records if "DIED ARMED" in r.getMessage()]
        assert "no pre-crash frame buffered" in msg, msg


class _TrackerStub:
    def __init__(self, enabled=True, obs=None):
        self.enabled = enabled
        self._obs = obs or {"error_norm": 0.5, "visible": True, "mode": "TRACKING"}
        self.resets = 0
        self.updates = 0

    def update(self, _frame):
        self.updates += 1
        return self._obs

    def reset(self):
        self.resets += 1


class _HudStub:
    def __init__(self):
        self.renders = []

    def maybe_render(self, frame, obs, state, health, missiles, flares):
        self.renders.append((obs, state))


class _TrackCtrlStub:
    def __init__(self, mission_running=True):
        self._running = mission_running
        self.orients = []

    def is_mission_running(self):
        return self._running

    def orient_nose_to_target(self, err, **kw):
        self.orients.append(err)
        return "right"

    def padlock_state(self):
        return False

    def is_padlock_blocked(self):
        return False


class _TrackAnalyzerStub:
    def get_ammo_missiles(self):
        return 4

    def get_ammo_flares(self):
        return 2


def _tracking(tracker=None, hud=None, ctrl=None, tracking_cfg=None):
    from wingman.tick_handlers import TrackingHudHandler
    t = tracker or _TrackerStub()
    h = hud or _HudStub()
    c = ctrl or _TrackCtrlStub()
    return TrackingHudHandler(t, h, _TrackAnalyzerStub(), c, tracking_cfg or {}), t, h, c


class TestTrackingHud:
    def test_senses_but_does_not_orient_by_default(self):
        """`actuate` defaults to False even when the tracker itself is
        enabled — Design 005's dry-run mode, not the pre-split behaviour.
        Flipping `tracking.enabled` alone must never start live actuation."""
        handler, t, _, c = _tracking()
        handler.tick(object(), GameState.GAME_BATTLE, {"health": 100})
        assert t.updates == 1
        assert c.orients == []

    def test_tracks_and_orients_in_battle_when_actuate_is_on(self):
        handler, t, _, c = _tracking(tracking_cfg={"actuate": True})
        handler.tick(object(), GameState.GAME_BATTLE, {"health": 100})
        assert t.updates == 1
        assert c.orients == [0.5]

    def test_no_autonomous_roll_without_running_mission(self):
        """Sensing does not need a running mission — only actuation does
        (SAF-001: no autonomous roll without mission control)."""
        handler, t, _, c = _tracking(
            ctrl=_TrackCtrlStub(mission_running=False),
            tracking_cfg={"actuate": True},
        )
        handler.tick(object(), GameState.GAME_BATTLE, {"health": 100})
        assert t.updates == 1
        assert c.orients == []

    def test_sensing_runs_in_manual_mode_but_actuation_never_does(self):
        """The whole point of the sensing/actuation split: fly manually,
        point at targets, validate detection quality — with actuate:true
        this must still never roll the aircraft while the operator has
        control (SAF-001)."""
        handler, t, _, c = _tracking(tracking_cfg={"actuate": True})
        handler.tick(object(), GameState.GAME_BATTLE_MANUAL, {"health": 100})
        assert t.updates == 1
        assert c.orients == []

    def test_disabled_tracker_is_skipped(self):
        handler, t, _, _ = _tracking(tracker=_TrackerStub(enabled=False))
        handler.tick(object(), GameState.GAME_BATTLE, {"health": 100})
        assert t.updates == 0

    def test_hud_renders_in_manual_mode_too(self):
        handler, _, hud, _ = _tracking()
        handler.tick(object(), GameState.GAME_BATTLE_MANUAL, {"health": 100})
        assert len(hud.renders) == 1

    def test_hud_not_rendered_outside_battle(self):
        handler, _, hud, _ = _tracking()
        handler.tick(object(), GameState.GAME_LOBBY, {"health": 100})
        assert hud.renders == []

    def test_hud_receives_the_tracking_observation(self):
        handler, _, hud, _ = _tracking()
        handler.tick(object(), GameState.GAME_BATTLE, {"health": 100})
        obs, state = hud.renders[0]
        assert obs["mode"] == "TRACKING"
        assert state == "GAME_BATTLE"

    def test_leaving_battle_resets_the_tracker(self):
        """Regression: this reset was orphaned into an unreachable branch during
        the step 2.3 extraction and silently stopped firing."""
        handler, t, _, _ = _tracking()
        handler.on_state_change(GameState.GAME_LOBBY, GameState.GAME_BATTLE)
        assert t.resets == 1

    def test_moving_between_battle_states_does_not_reset(self):
        handler, t, _, _ = _tracking()
        handler.on_state_change(GameState.GAME_BATTLE_EJECT, GameState.GAME_BATTLE)
        handler.on_state_change(GameState.GAME_BATTLE_MANUAL, GameState.GAME_BATTLE_EJECT)
        assert t.resets == 0

    def test_entering_battle_does_not_reset(self):
        handler, t, _, _ = _tracking()
        handler.on_state_change(GameState.GAME_BATTLE, GameState.GAME_LOBBY)
        assert t.resets == 0


class TestUnknownAnomalyRecorder:
    """ADR 074: screenshots of GAME_UNKNOWN episodes that outlive the threshold."""

    def _recorder(self, tmp_path, clock, **cfg_overrides):
        from wingman.tick_handlers import UnknownAnomalyRecorder
        cfg = {"screenshot_after_s": 30.0, "recapture_interval_s": 120.0,
               "max_per_episode": 2, "dir": str(tmp_path)}
        cfg.update(cfg_overrides)
        return UnknownAnomalyRecorder(cfg, clock=clock)

    def test_the_shipped_config_captures_a_stuck_screen(self, tmp_path):
        """2026-10-03: wingman sat on the game's Invite Players screen
        for five minutes and saved nothing, because config.yaml had carried
        max_per_episode: 0 since 2026-09-21. The recorder logged "screenshot
        cap 0 reached" and the only picture was one grabbed by hand."""
        import yaml
        from pathlib import Path
        from wingman.tick_handlers import UnknownAnomalyRecorder
        shipped = yaml.safe_load(
            (Path(__file__).resolve().parents[1] / "wingman" / "config.yaml").read_text(
                encoding="utf-8"))["unknown_anomaly"]
        assert shipped["max_per_episode"] >= 1
        now = [1000.0]
        recorder = UnknownAnomalyRecorder(dict(shipped, dir=str(tmp_path)),
                                          clock=lambda: now[0])
        recorder.tick(self._frame(), GameState.GAME_UNKNOWN)
        now[0] += float(shipped["screenshot_after_s"]) + 1.0
        recorder.tick(self._frame(), GameState.GAME_UNKNOWN)
        assert len(list(tmp_path.glob("*.png"))) == 1

    @staticmethod
    def _frame():
        import numpy as np
        return np.zeros((4, 4, 3), dtype=np.uint8)

    @staticmethod
    def _clock(start=1000.0):
        state = {"now": start}
        def clock():
            return state["now"]
        clock.state = state
        return clock

    def test_lobby_blackout_captures_evidence(self, tmp_path):
        """ADR 087: a classified state whose crops all read empty is captured.

        On 2026-08-21 wingman sat in GAME_LOBBY for 8 minutes with every lobby
        crop blank, pressing ESC on a loop. No screenshot was taken because the
        capture was gated on GAME_UNKNOWN, so the screen that caused it could
        not be identified afterwards.
        """
        clock = self._clock()
        r = self._recorder(tmp_path, clock)
        # Blackout beats arrive every 10s from the analyzer.
        r.note_lobby_stall()
        assert r.tick(self._frame(), GameState.GAME_LOBBY) is None
        clock.state["now"] += 10.0
        r.note_lobby_stall()
        assert r.tick(self._frame(), GameState.GAME_LOBBY) is None, \
            "captured before the threshold"
        clock.state["now"] += 25.0          # 35s since the first beat
        r.note_lobby_stall()
        path = r.tick(self._frame(), GameState.GAME_LOBBY)
        assert path is not None, "no evidence captured for a lobby blackout"
        assert "blackout" in str(path), f"episode not named in {path}"

    def test_lobby_blackout_stops_when_scan_recovers(self, tmp_path):
        """A recovered scan stops emitting beats; the episode must lapse."""
        clock = self._clock()
        r = self._recorder(tmp_path, clock)
        r.note_lobby_stall()
        clock.state["now"] += 40.0          # past the threshold, but no new beat
        assert r.tick(self._frame(), GameState.GAME_LOBBY) is None, \
            "captured after the blackout had already cleared"
        assert list(tmp_path.iterdir()) == []

    def test_state_change_ends_blackout_episode(self, tmp_path):
        """Classification producing a new answer means the blackout is over."""
        clock = self._clock()
        r = self._recorder(tmp_path, clock)
        r.note_lobby_stall()
        clock.state["now"] += 35.0
        r.on_state_change(GameState.GAME_BATTLE, GameState.GAME_LOBBY)
        r.note_lobby_stall()                # fresh episode, clock restarts
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is None
        assert list(tmp_path.iterdir()) == []

    def test_normal_startup_never_captures(self, tmp_path):
        clock = self._clock()
        r = self._recorder(tmp_path, clock)
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is None  # arms
        clock.state["now"] += 5.0   # startup classification window
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is None
        r.on_state_change(GameState.GAME_LOBBY, GameState.GAME_UNKNOWN)
        assert list(tmp_path.iterdir()) == []

    def test_captures_after_threshold_with_stuck_duration_in_name(self, tmp_path):
        clock = self._clock()
        r = self._recorder(tmp_path, clock)
        r.on_state_change(GameState.GAME_UNKNOWN, GameState.GAME_STARTING_STALLED)
        clock.state["now"] += 31.0
        path = r.tick(self._frame(), GameState.GAME_UNKNOWN)
        assert path is not None and "stuck31s" in path
        assert (tmp_path / path.split("/")[-1]).exists()

    def test_recapture_interval_and_episode_cap(self, tmp_path):
        clock = self._clock()
        r = self._recorder(tmp_path, clock)
        r.on_state_change(GameState.GAME_UNKNOWN, GameState.GAME_STARTING_STALLED)
        clock.state["now"] += 31.0
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is not None   # 1st
        clock.state["now"] += 5.0
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is None       # interval gate
        clock.state["now"] += 120.0
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is not None   # 2nd
        clock.state["now"] += 120.0
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is None       # cap (max 2)

    def test_episode_reset_on_reentry(self, tmp_path):
        clock = self._clock()
        r = self._recorder(tmp_path, clock)
        r.on_state_change(GameState.GAME_UNKNOWN, GameState.GAME_STARTING_STALLED)
        clock.state["now"] += 31.0
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is not None
        r.on_state_change(GameState.GAME_LOBBY, GameState.GAME_UNKNOWN)
        r.on_state_change(GameState.GAME_UNKNOWN, GameState.GAME_LOBBY)
        clock.state["now"] += 5.0
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is None   # fresh clock
        clock.state["now"] += 26.0
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is not None

    def test_other_states_ignored(self, tmp_path):
        clock = self._clock()
        r = self._recorder(tmp_path, clock)
        clock.state["now"] += 100.0
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is None
        assert list(tmp_path.iterdir()) == []

    def test_dismissal_attempt_defers_capture(self, tmp_path):
        """A popup being handled is not an anomaly — hold the capture."""
        clock = self._clock()
        r = self._recorder(tmp_path, clock, dismiss_grace_s=20.0)
        r.on_state_change(GameState.GAME_UNKNOWN, GameState.GAME_STARTING_STALLED)
        clock.state["now"] += 31.0
        r.note_dismiss_attempt("NEW_FLIGHT_PASS")
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is None
        clock.state["now"] += 19.0
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is None   # still in grace
        assert list(tmp_path.iterdir()) == []

    def test_capture_proceeds_when_dismissal_does_not_clear(self, tmp_path):
        """Grace runs from the FIRST attempt, so repeated failing clicks still capture."""
        clock = self._clock()
        r = self._recorder(tmp_path, clock, dismiss_grace_s=20.0)
        r.on_state_change(GameState.GAME_UNKNOWN, GameState.GAME_STARTING_STALLED)
        clock.state["now"] += 31.0
        r.note_dismiss_attempt("NEW_FLIGHT_PASS")
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is None
        for _ in range(4):            # popup re-detected and re-clicked every 5s
            clock.state["now"] += 6.0
            r.note_dismiss_attempt("NEW_FLIGHT_PASS")
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is not None
        assert r._dismiss_attempts == 5

    def test_successful_dismissal_never_captures(self, tmp_path):
        """Popup cleared, state left GAME_UNKNOWN — no evidence needed."""
        clock = self._clock()
        r = self._recorder(tmp_path, clock, dismiss_grace_s=20.0)
        r.on_state_change(GameState.GAME_UNKNOWN, GameState.GAME_STARTING_STALLED)
        clock.state["now"] += 31.0
        r.note_dismiss_attempt("NEW_FLIGHT_PASS")
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is None
        r.on_state_change(GameState.GAME_LOBBY, GameState.GAME_UNKNOWN)
        assert list(tmp_path.iterdir()) == []

    def test_dismiss_history_resets_between_episodes(self, tmp_path):
        """A later stall must not inherit the previous episode's grace window."""
        clock = self._clock()
        r = self._recorder(tmp_path, clock, dismiss_grace_s=20.0)
        r.on_state_change(GameState.GAME_UNKNOWN, GameState.GAME_STARTING_STALLED)
        r.note_dismiss_attempt("NEW_FLIGHT_PASS")
        r.on_state_change(GameState.GAME_LOBBY, GameState.GAME_UNKNOWN)
        r.on_state_change(GameState.GAME_UNKNOWN, GameState.GAME_LOBBY)
        assert r._dismiss_attempts == 0 and r._dismiss_popups == []
        clock.state["now"] += 31.0
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is not None

    def test_no_dismissal_still_captures_immediately(self, tmp_path):
        """Nothing matched the screen — the original ADR 074 path is unchanged."""
        clock = self._clock()
        r = self._recorder(tmp_path, clock, dismiss_grace_s=20.0)
        r.on_state_change(GameState.GAME_UNKNOWN, GameState.GAME_STARTING_STALLED)
        clock.state["now"] += 31.0
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is not None

    def test_popup_absent_ends_grace_and_records_cleared(self, tmp_path):
        """Popup gone but still unclassified: capture at once, blame nothing.

        Regression for the live 2026-08-20 mislabel — the ESC HAD
        worked (5 consecutive 'not found' scans) yet the capture claimed the
        dismissal "did NOT clear it", because failure was inferred from the
        state instead of from the popup still being on screen.
        """
        clock = self._clock()
        r = self._recorder(tmp_path, clock, dismiss_grace_s=20.0)
        r.on_state_change(GameState.GAME_UNKNOWN, GameState.GAME_STARTING_STALLED)
        clock.state["now"] += 31.0
        r.note_dismiss_attempt("NEW_FLIGHT_PASS")
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is None   # in grace
        r.note_popup_absent()                                          # ESC worked
        assert r._first_dismiss_ts == 0.0
        assert r._cleared_popups == ["NEW_FLIGHT_PASS"]
        # Grace no longer applies: the stall is real but not a popup failure.
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is not None

    def test_popup_absent_before_any_dismissal_is_a_noop(self, tmp_path):
        clock = self._clock()
        r = self._recorder(tmp_path, clock, dismiss_grace_s=20.0)
        r.on_state_change(GameState.GAME_UNKNOWN, GameState.GAME_STARTING_STALLED)
        r.note_popup_absent()
        assert r._cleared_popups == [] and r._dismiss_attempts == 0
        clock.state["now"] += 31.0
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is not None

    def test_popup_reappearing_after_clear_re_arms_grace(self, tmp_path):
        """A popup that comes back is a fresh handling attempt, not a cleared one."""
        clock = self._clock()
        r = self._recorder(tmp_path, clock, dismiss_grace_s=20.0)
        r.on_state_change(GameState.GAME_UNKNOWN, GameState.GAME_STARTING_STALLED)
        clock.state["now"] += 31.0
        r.note_dismiss_attempt("NEW_FLIGHT_PASS")
        r.note_popup_absent()
        r.note_dismiss_attempt("NEW_FLIGHT_PASS")      # back again
        assert r.tick(self._frame(), GameState.GAME_UNKNOWN) is None   # grace re-armed
        assert list(tmp_path.iterdir()) == []


class TestHealthDropoutRecorder:
    """ADR 080 d2: frames captured during live-flight health OCR dropouts."""

    class _FakeDropoutAnalyzer:
        def __init__(self):
            self.gap = None
            self.live = True

        def health_confirmed_gap_s(self):
            return self.gap

        def telemetry_hud_live(self):
            return self.live

    def _recorder(self, tmp_path, analyzer, clock, **cfg_overrides):
        from wingman.tick_handlers import HealthDropoutRecorder
        cfg = {"capture_after_s": 5.0, "recapture_interval_s": 60.0,
               "max_per_session": 2, "dir": str(tmp_path)}
        cfg.update(cfg_overrides)
        return HealthDropoutRecorder(cfg, analyzer, clock=clock)

    @staticmethod
    def _frame():
        import numpy as np
        return np.zeros((4, 4, 3), dtype=np.uint8)

    @staticmethod
    def _clock(start=1000.0):
        state = {"now": start}
        def clock():
            return state["now"]
        clock.state = state
        return clock

    def test_short_gap_never_captures(self, tmp_path):
        a = self._FakeDropoutAnalyzer()
        a.gap = 3.0
        r = self._recorder(tmp_path, a, self._clock())
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is None
        assert list(tmp_path.iterdir()) == []

    def test_captures_past_threshold_with_gap_in_name(self, tmp_path):
        a = self._FakeDropoutAnalyzer()
        a.gap = 7.2
        r = self._recorder(tmp_path, a, self._clock())
        path = r.tick(self._frame(), GameState.GAME_BATTLE)
        assert path is not None and "gap7s" in path
        assert (tmp_path / path.split("/")[-1]).exists()

    def test_stale_telemetry_gap_never_captures(self, tmp_path):
        """A gap with stale telemetry is a death/menu gap, not a dropout."""
        a = self._FakeDropoutAnalyzer()
        a.gap = 20.0
        a.live = False
        r = self._recorder(tmp_path, a, self._clock())
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is None
        assert list(tmp_path.iterdir()) == []

    def test_one_per_episode_plus_recapture_and_session_cap(self, tmp_path):
        a = self._FakeDropoutAnalyzer()
        a.gap = 6.0
        clock = self._clock()
        r = self._recorder(tmp_path, a, clock)
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is not None  # 1st
        clock.state["now"] += 5.0
        a.gap = 11.0
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is None     # interval gate
        clock.state["now"] += 60.0
        a.gap = 71.0
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is not None  # recapture
        clock.state["now"] += 60.0
        a.gap = 131.0
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is None     # session cap (2)

    def test_confirmed_read_resets_episode(self, tmp_path):
        a = self._FakeDropoutAnalyzer()
        a.gap = 6.0
        clock = self._clock()
        r = self._recorder(tmp_path, a, clock)
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is not None  # episode 1
        a.gap = 0.5                                                      # confirm landed
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is None
        clock.state["now"] += 1.0
        a.gap = 6.0                                                      # new episode
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is not None  # captures again

    def test_non_battle_state_never_captures(self, tmp_path):
        a = self._FakeDropoutAnalyzer()
        a.gap = 30.0
        r = self._recorder(tmp_path, a, self._clock())
        assert r.tick(self._frame(), GameState.GAME_LOBBY) is None
        assert list(tmp_path.iterdir()) == []

    def test_disabled_config_is_noop(self, tmp_path):
        a = self._FakeDropoutAnalyzer()
        a.gap = 30.0
        r = self._recorder(tmp_path, a, self._clock(), enabled=False)
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is None
        assert list(tmp_path.iterdir()) == []


class TestRespawnHealthStallRecorder:
    """ADR 137 D7: frames captured while health stays unconfirmed after a
    respawn, long enough that mission_j20 hasn't restarted — the exact
    window HealthDropoutRecorder's telemetry_hud_live() gate excludes."""

    class _FakeStallAnalyzer:
        def __init__(self):
            self.gap = None

        def health_confirmed_gap_s(self):
            return self.gap

    class _FakeStallCtrl:
        def __init__(self, mission_running=False):
            self.mission_running = mission_running

        def is_mission_running(self):
            return self.mission_running

    def _recorder(self, tmp_path, analyzer, ctrl, clock, **cfg_overrides):
        from wingman.tick_handlers import RespawnHealthStallRecorder
        cfg = {"capture_after_s": 8.0, "recapture_interval_s": 15.0,
               "max_per_session": 2, "dir": str(tmp_path)}
        cfg.update(cfg_overrides)
        return RespawnHealthStallRecorder(cfg, analyzer, ctrl, clock=clock)

    @staticmethod
    def _frame():
        import numpy as np
        return np.zeros((4, 4, 3), dtype=np.uint8)

    @staticmethod
    def _clock(start=1000.0):
        state = {"now": start}
        def clock():
            return state["now"]
        clock.state = state
        return clock

    def test_short_gap_never_captures(self, tmp_path):
        a, c = self._FakeStallAnalyzer(), self._FakeStallCtrl()
        a.gap = 3.0
        r = self._recorder(tmp_path, a, c, self._clock())
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is None
        assert list(tmp_path.iterdir()) == []

    def test_captures_past_threshold_with_gap_in_name(self, tmp_path):
        a, c = self._FakeStallAnalyzer(), self._FakeStallCtrl()
        a.gap = 9.2
        r = self._recorder(tmp_path, a, c, self._clock())
        path = r.tick(self._frame(), GameState.GAME_BATTLE)
        assert path is not None and "gap9s" in path
        assert (tmp_path / path.split("/")[-1]).exists()

    def test_mission_already_running_never_captures(self, tmp_path):
        """This is exactly the case HealthDropoutRecorder already covers —
        the complementary gate here must not double-capture it."""
        a, c = self._FakeStallAnalyzer(), self._FakeStallCtrl(mission_running=True)
        a.gap = 30.0
        r = self._recorder(tmp_path, a, c, self._clock())
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is None
        assert list(tmp_path.iterdir()) == []

    def test_non_battle_state_never_captures(self, tmp_path):
        a, c = self._FakeStallAnalyzer(), self._FakeStallCtrl()
        a.gap = 30.0
        r = self._recorder(tmp_path, a, c, self._clock())
        assert r.tick(self._frame(), GameState.GAME_LOBBY) is None
        assert list(tmp_path.iterdir()) == []

    def test_one_per_episode_plus_recapture_and_session_cap(self, tmp_path):
        a, c = self._FakeStallAnalyzer(), self._FakeStallCtrl()
        a.gap = 9.0
        clock = self._clock()
        r = self._recorder(tmp_path, a, c, clock)
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is not None  # 1st
        clock.state["now"] += 5.0
        a.gap = 14.0
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is None     # interval gate
        clock.state["now"] += 15.0
        a.gap = 29.0
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is not None  # recapture
        clock.state["now"] += 15.0
        a.gap = 44.0
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is None     # session cap (2)

    def test_mission_restarting_mid_episode_ends_it(self, tmp_path):
        """The moment mission_j20 restarts, this is no longer the window
        being investigated — a later stall must start a fresh episode."""
        a, c = self._FakeStallAnalyzer(), self._FakeStallCtrl()
        a.gap = 9.0
        clock = self._clock()
        r = self._recorder(tmp_path, a, c, clock)
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is not None  # episode 1
        c.mission_running = True
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is None      # mission back
        c.mission_running = False
        clock.state["now"] += 1.0
        a.gap = 9.0
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is not None  # new episode

    def test_disabled_config_is_noop(self, tmp_path):
        a, c = self._FakeStallAnalyzer(), self._FakeStallCtrl()
        a.gap = 30.0
        r = self._recorder(tmp_path, a, c, self._clock(), enabled=False)
        assert r.tick(self._frame(), GameState.GAME_BATTLE) is None
        assert list(tmp_path.iterdir()) == []

    def test_none_frame_is_skipped(self, tmp_path):
        a, c = self._FakeStallAnalyzer(), self._FakeStallCtrl()
        a.gap = 30.0
        r = self._recorder(tmp_path, a, c, self._clock())
        assert r.tick(None, GameState.GAME_BATTLE) is None
        assert list(tmp_path.iterdir()) == []


# --- Design 010: the pre-crossing trace buffer -------------------------------

class _FakeBoundaryAnalyzer:
    """Analyzer stub exposing only what _instrument_boundary touches."""

    def __init__(self, crossed_seq, reading=(0.5, -0.5), auto_confirm=None):
        self._crossed = list(crossed_seq)
        self._reading = reading
        self.ocr_calls = 0
        # (ok, text) to invoke the callback with immediately, synchronously
        # — real OCR is async, but a same-thread invocation is enough to
        # prove what instrument_boundary's closure actually captured and
        # passed through, without needing a real thread pool in a test.
        self._auto_confirm = auto_confirm

    def detect_return_to_battle(self, _frame):
        return self._crossed.pop(0) if self._crossed else False

    def detect_map_boundary(self, _frame):
        return self._reading

    def confirm_return_to_battle_async(self, _frame, _cb):
        self.ocr_calls += 1
        if self._auto_confirm is not None:
            _cb(*self._auto_confirm)


class _StatsStub:
    def __init__(self):
        self.events = []

    def on_event(self, event_name, ts):
        self.events.append(event_name)


def _boundary_handler(analyzer, stats=None):
    import collections
    from wingman.tick_handlers import BoundaryPerceptionHandler
    h = BoundaryPerceptionHandler.__new__(BoundaryPerceptionHandler)
    h._analyzer = analyzer
    h._stats = stats
    h._rtb_false_positives = 0
    h._rtb_active = False
    h._boundary_crossings = 0
    h._boundary_approaches = 0
    h._boundary_near_since = 0.0
    h._boundary_near_frac = 0.25
    h._boundary_trace = collections.deque(maxlen=20)
    h._session_start = 0.0
    h._rtb_confirmed = False
    h._boundary_reading = None
    h._boundary_turn_min_dist = 1.0
    # _on_rtb_confirmed's success path calls _capture_rtb_frame ->
    # _capture_boundary_frame, which reads _rtb_capture_max before its own
    # `frame is None` check — 0 disables capture (no real file I/O in a
    # test) and short-circuits before _captures/_rtb_capture_dir are ever
    # touched. Previously missing here; silently swallowed by
    # _on_rtb_confirmed's outer `except Exception: pass` because no
    # existing test asserted anything past that call.
    h._rtb_capture_max = 0
    h._captures = {}
    return h



def test_the_trace_records_every_tick_not_only_crossings():
    """A crossing logged alone says it happened, not why."""
    h = _boundary_handler(_FakeBoundaryAnalyzer([False, False, False]))
    for i in range(3):
        h.instrument_boundary(None, float(i))
    assert len(h._boundary_trace) == 3


def test_the_trace_is_bounded():
    """A session must not grow a trace buffer without limit."""
    h = _boundary_handler(_FakeBoundaryAnalyzer([False] * 50))
    for i in range(50):
        h.instrument_boundary(None, float(i))
    assert len(h._boundary_trace) == 20


def _flying(**kw):
    from wingman.behavior_tree import AnalyzerSnapshot
    base = dict(health=100, missiles=4, flares=4, ring_short=0, ring_mid=0,
                ring_long=0, enemy_absent_seconds=0.0, altitude=5000.0,
                is_respawning=False, incoming_detected=False,
                mission_running=True, game_state=GameState.GAME_BATTLE)
    base.update(kw)
    return AnalyzerSnapshot(**base)


def test_a_crossing_counts_once_per_edge_not_per_tick():
    """The banner stays up for seconds; counting per tick would inflate it.

    The edge is still detected per-edge, but the COUNT now lands only when OCR
    confirms — so two edges plus two confirmations make two crossings, and the
    ticks in between add nothing."""
    h = _boundary_handler(_FakeBoundaryAnalyzer([True, True, True, False, True]))
    for i in range(5):
        h.instrument_boundary(None, float(i), snap=_flying(), selection="Engage")
    assert h._boundary_crossings == 0, "nothing counts before the OCR verdict"
    h._on_rtb_confirmed(True, "RETURNTOBATTLE")
    h._on_rtb_confirmed(True, "RETURNTOBATTLE")
    assert h._boundary_crossings == 2


def test_the_banner_is_ignored_while_ejecting():
    """Live 2026-08-30: the colour test fired on the eject fireball one tick
    after an eject — bright red, centre screen, where the banner sits."""
    h = _boundary_handler(_FakeBoundaryAnalyzer([True, True]))
    h.instrument_boundary(None, 0.0, snap=_flying(), selection="Eject")
    h.instrument_boundary(None, 1.0, snap=_flying(is_respawning=True),
                           selection="Idle")
    assert h._boundary_crossings == 0


def test_the_banner_is_ignored_outside_battle():
    h = _boundary_handler(_FakeBoundaryAnalyzer([True]))
    h.instrument_boundary(None, 0.0,
                           snap=_flying(game_state=GameState.GAME_LOBBY),
                           selection="Idle")
    assert h._boundary_crossings == 0


def test_an_unconfirmed_crossing_never_enters_the_count():
    """Supersedes the retraction: the count is not incremented on the colour
    trigger at all, so there is nothing to take back.

    Live 2026-09-01: 6 triggers in 84 minutes, 1 confirmed. Incrementing first
    logged five WARNING/retraction pairs that each read as a real excursion —
    and because the count was decremented back to zero every time, all five
    announced themselves as "crossing 1 this session"."""
    h = _boundary_handler(_FakeBoundaryAnalyzer([True]))
    h.instrument_boundary(None, 0.0, snap=_flying(), selection="Engage")
    assert h._boundary_crossings == 0
    h._on_rtb_confirmed(False, None)
    assert h._boundary_crossings == 0
    assert h._rtb_false_positives == 1


def test_a_confirmed_crossing_is_kept():
    h = _boundary_handler(_FakeBoundaryAnalyzer([True]))
    h.instrument_boundary(None, 0.0, snap=_flying(), selection="Engage")
    h._on_rtb_confirmed(True, "RETURNTOBATTLE:5")
    assert h._boundary_crossings == 1
    assert h._rtb_false_positives == 0


# --- Operator directive: RTB crossings with primary missiles still aboard,
# same "still armed" shape as crash_with_missiles. -------------------------

def test_a_confirmed_crossing_with_missiles_emits_the_stats_event():
    stats = _StatsStub()
    h = _boundary_handler(_FakeBoundaryAnalyzer([True]), stats=stats)
    h.instrument_boundary(None, 0.0, snap=_flying(), selection="Engage")
    h._on_rtb_confirmed(True, "RETURNTOBATTLE", missiles=3)
    assert stats.events == ["return_to_battle_with_missiles"]


def test_a_confirmed_crossing_with_zero_missiles_does_not_emit():
    """Crossed back in with an empty rack — not the 'still armed' story
    this stat tracks."""
    stats = _StatsStub()
    h = _boundary_handler(_FakeBoundaryAnalyzer([True]), stats=stats)
    h.instrument_boundary(None, 0.0, snap=_flying(), selection="Engage")
    h._on_rtb_confirmed(True, "RETURNTOBATTLE", missiles=0)
    assert stats.events == []


def test_an_unknown_missile_count_still_emits():
    """Same treatment crash_with_missiles gives an unresolved OCR read
    (`missiles is None or missiles > 0`) — unknown counts as not-empty,
    not as a reason to stay silent."""
    stats = _StatsStub()
    h = _boundary_handler(_FakeBoundaryAnalyzer([True]), stats=stats)
    h.instrument_boundary(None, 0.0, snap=_flying(), selection="Engage")
    h._on_rtb_confirmed(True, "RETURNTOBATTLE", missiles=None)
    assert stats.events == ["return_to_battle_with_missiles"]


def test_a_secondary_weapon_active_crossing_does_not_emit_even_with_missiles():
    """Same reason RespawnHandler.tick_detect excludes crash_with_missiles
    during heatdive: once ADR 136 has switched weapons, AMMO_MISSILE reads
    the secondary (heatseeker) rack, not the primary one — `missiles=3`
    here is a real but WRONG-rack reading, not an unknown one, so it must
    not fall through the 'unknown counts as armed' rule."""
    stats = _StatsStub()
    h = _boundary_handler(_FakeBoundaryAnalyzer([True]), stats=stats)
    h.instrument_boundary(None, 0.0, snap=_flying(), selection="Engage")
    h._on_rtb_confirmed(True, "RETURNTOBATTLE", missiles=3,
                        had_secondary_weapon_active=True)
    assert stats.events == []


def test_the_secondary_weapon_flag_is_captured_at_trigger_time_and_threaded_through():
    """Wiring test, same shape as the missiles-threading test below: the
    flag must come from THIS tick's read, carried through the async
    closure, not re-read when OCR resolves."""
    stats = _StatsStub()
    analyzer = _FakeBoundaryAnalyzer([True], auto_confirm=(True, "RETURNTOBATTLE"))
    h = _boundary_handler(analyzer, stats=stats)
    h.instrument_boundary(None, 0.0, snap=_flying(missiles=7),
                          selection="Engage", had_secondary_weapon_active=True)
    assert stats.events == []


def test_an_unconfirmed_crossing_does_not_emit_the_stats_event():
    stats = _StatsStub()
    h = _boundary_handler(_FakeBoundaryAnalyzer([True]), stats=stats)
    h.instrument_boundary(None, 0.0, snap=_flying(), selection="Engage")
    h._on_rtb_confirmed(False, None, missiles=3)
    assert stats.events == []


def test_missing_stats_tracker_does_not_raise():
    """`stats_tracker` is optional (ADR 070's evade-entry seam) — every
    existing construction that never set it must keep working."""
    h = _boundary_handler(_FakeBoundaryAnalyzer([True]))  # stats=None, default
    h.instrument_boundary(None, 0.0, snap=_flying(), selection="Engage")
    h._on_rtb_confirmed(True, "RETURNTOBATTLE", missiles=3)  # must not raise
    assert h._boundary_crossings == 1


def test_missiles_is_captured_at_trigger_time_and_threaded_through():
    """The count must come from THIS tick's snap, not read fresh when OCR
    resolves — instrument_boundary's own docstring reasoning for why
    `frame` is bound the same way."""
    stats = _StatsStub()
    analyzer = _FakeBoundaryAnalyzer([True], auto_confirm=(True, "RETURNTOBATTLE"))
    h = _boundary_handler(analyzer, stats=stats)
    h.instrument_boundary(None, 0.0, snap=_flying(missiles=7), selection="Engage")
    assert stats.events == ["return_to_battle_with_missiles"]


def test_ocr_confirmation_is_one_shot_per_crossing():
    """A read costs ~340 ms; per-tick confirmation would swamp the budget."""
    analyzer = _FakeBoundaryAnalyzer([True, True, True])
    h = _boundary_handler(analyzer)
    for i in range(3):
        h.instrument_boundary(None, float(i), snap=_flying(), selection="Engage")
    assert analyzer.ocr_calls == 1


def test_the_trace_carries_the_selected_tactic():
    """What wingman was doing on the way out is the question being asked."""
    h = _boundary_handler(_FakeBoundaryAnalyzer([False]))
    h.instrument_boundary(None, 0.0, snap=None, selection="Climb")
    assert h._boundary_trace[-1]["tactic"] == "Climb"


def test_instrumentation_never_raises_into_the_tick():
    class _Boom:
        def detect_return_to_battle(self, _f):
            raise RuntimeError("detector exploded")
    h = _boundary_handler(_Boom())
    h.instrument_boundary(None, 0.0)   # must not propagate


def test_the_trace_is_dumped_only_for_confirmed_crossings():
    """Measured 2026-08-30: 26 colour triggers in 26 minutes, all retracted,
    with false positives reaching red_frac 0.773 — redder than the real banner
    at 0.390, so no threshold separates them. Dumping 20 records per trigger
    would add ~180 multi-KB WARNING lines to a three-hour soak."""
    import wingman.tick_handlers as th
    h = _boundary_handler(_FakeBoundaryAnalyzer([True]))
    h.instrument_boundary(None, 0.0, snap=_flying(), selection="Engage")
    dumped = []
    real_warning = th.logger.warning
    th.logger.warning = lambda fmt, *a: dumped.append(fmt % a if a else fmt)
    try:
        h._on_rtb_confirmed(False, None, trace=[{"t": 1}])
        assert not any("trace" in d for d in dumped), "retracted must not dump"
        h._on_rtb_confirmed(True, "RETURNTOBATTLE", trace=[{"t": 1}])
        assert any("trace" in d for d in dumped), "confirmed must dump"
    finally:
        th.logger.warning = real_warning


# --- SAF-001 + ADR 028 rev 5: who may command flight, and on which axis ------

def test_the_navigator_never_runs_outside_game_battle():
    """SAF-001. GAME_BATTLE_MANUAL means the operator has the aircraft; the
    selector already yields Idle there, and the dispatch states it too so a
    future leaf cannot reintroduce commanded flight during a takeover."""
    import pathlib
    src = pathlib.Path("wingman/tick_handlers.py").read_text()
    assert "snap.game_state == GameState.GAME_BATTLE" in src
    gate = src[src.index("_may_fly = ("):src.index("return False", src.index("_may_fly = ("))]
    assert "TACTIC_ENGAGE" in gate and "TACTIC_REGROUP" in gate and "TACTIC_CLIMB" in gate


def test_climb_steers_concurrently_but_without_orbit():
    """Climb owns pitch, the navigator owns roll — the selector's either/or was
    costing horizontal steering on ~43% of battle ticks."""
    import pathlib
    src = pathlib.Path("wingman/tick_handlers.py").read_text()
    branch = src[src.index("elif _may_fly and selection == TACTIC_CLIMB:"):
                 src.index("return False", src.index("elif _may_fly and selection == TACTIC_CLIMB:"))]
    assert "steer_only=True" in branch


# --- ADR 106: capture the frame behind a confirmed crossing -------------------

def _capture_handler(tmp_path, **kw):
    h = _boundary_handler(_FakeBoundaryAnalyzer([]))
    h._rtb_capture_dir = str(tmp_path)
    h._rtb_capture_max = kw.get("max", 20)
    h._approach_capture_max = kw.get("approach_max", 10)
    h._captures = {}
    return h


def _frame():
    import numpy as np
    return np.zeros((32, 48, 3), dtype=np.uint8)


def test_a_confirmed_crossing_saves_the_frame(tmp_path):
    """The map-clustering question needs the WHOLE frame — a map is identifiable
    from its terrain and scoreboard, not from a 320px minimap disc."""
    h = _capture_handler(tmp_path)
    h._on_rtb_confirmed(True, "RETURNTOBATTLE", None, _frame())
    saved = list(tmp_path.glob("rtb_*.png"))
    assert len(saved) == 1
    assert "crossing1" in saved[0].name, saved[0].name


def test_an_unconfirmed_trigger_saves_nothing(tmp_path):
    """The colour trigger runs at 94% false positives. Capturing on it would
    bury the frames that matter under a hundred that do not."""
    h = _capture_handler(tmp_path)
    h._on_rtb_confirmed(False, None, None, _frame())
    assert list(tmp_path.glob("*.png")) == []


def test_the_capture_is_capped_per_session(tmp_path):
    """The folder is gitignored, but a bad night should not write hundreds of
    2 MB frames to the operator's disk."""
    h = _capture_handler(tmp_path, max=2)
    for _ in range(5):
        h._on_rtb_confirmed(True, "RETURNTOBATTLE", None, _frame())
    assert len(list(tmp_path.glob("rtb_*.png"))) == 2
    assert h._boundary_crossings == 5, "the cap must not suppress the COUNT"


def test_a_capture_of_zero_disables_it(tmp_path):
    h = _capture_handler(tmp_path, max=0)
    h._on_rtb_confirmed(True, "RETURNTOBATTLE", None, _frame())
    assert list(tmp_path.glob("*.png")) == []


def test_a_missing_frame_does_not_lose_the_crossing(tmp_path):
    """Evidence is a bonus; the count is the metric ADR 106 tracks."""
    h = _capture_handler(tmp_path)
    h._on_rtb_confirmed(True, "RETURNTOBATTLE", None, None)
    assert h._boundary_crossings == 1
    assert list(tmp_path.glob("*.png")) == []


def test_an_unwritable_directory_never_raises(tmp_path):
    """This runs on an OCR pool thread, where an exception is swallowed —
    losing the evidence must not also lose the count."""
    h = _capture_handler(tmp_path)
    h._rtb_capture_dir = "/proc/nonexistent/cannot-create"
    h._on_rtb_confirmed(True, "RETURNTOBATTLE", None, _frame())
    assert h._boundary_crossings == 1


def test_boundary_readings_are_suppressed_after_a_respawn():
    """2026-09-04, twice in 40 seconds: one tick after the FSM cleared
    respawn=False, a well-formed reading appeared — dist=0.073 fwd=+0.032, a
    0.44 bearing that passed the entry gate — with the RETURN TO BATTLE colour
    trigger firing on the same frame. The respawn overlay outlives the flag.

    An aircraft never respawns 0.07R from an edge, so the reading is false
    however well-formed it looks. Gating on the flag alone is not enough; the
    screen needs time to settle."""
    import inspect
    # ADR 139 D5: this logic lives on BoundaryPerceptionHandler.perceive()
    # now, not BehaviorTreeHandler — the slot table moved it, not the guard.
    from wingman.tick_handlers import BoundaryPerceptionHandler
    src = inspect.getsource(BoundaryPerceptionHandler)
    assert "_respawn_settle_until" in src
    # Suppression must clear the READING, so the instrumentation and the tactic
    # see the same thing — a false approach must not reach the stats either.
    # Suppression must clear the READING itself, so the instrumentation and the
    # tactic see the same thing — a false approach must not reach the stats.
    guard = src.split("if reading is not None and (")[1]
    assert "reading = None" in guard.split("def ")[0]
    # DURING the respawn too, not only after it. The first version armed the
    # deadline in an if and suppressed in the elif, so the respawn tick itself —
    # the least trustworthy frame there is — passed straight through. Measured
    # 2026-09-04: respawn=True with dist=0.093 on the same tick.
    assert "is_respawning or now < self._respawn_settle_until" in src


def test_terrain_detection_is_gated_to_battle_states():
    """HLDD 001 Phase 1: TERRAIN_FORWARD has no natural 'not present here'
    signal the way the boundary/minimap detectors do — it reads whatever is
    on screen, menu chrome included. Confirmed live 2026-09-16: the very
    first shadow-mode trial fired 'TERRAIN AHEAD sky fraction 0.00' from a
    lobby popup before a single round had started. Without this gate, a
    live false-positive-rate measurement would be measuring menu noise, not
    flight."""
    import inspect
    from wingman.tick_handlers import BehaviorTreeHandler
    src = inspect.getsource(BehaviorTreeHandler)
    assert "if current_game_state in _BATTLE_STATES:" in src
    assert "self._analyzer.detect_terrain_ahead(frame)" in src


def test_terrain_detection_is_gated_to_a_confirmed_off_padlock_state():
    """ADR 142: the padlock camera re-points the capture away from
    forward-looking on its own ~6s cadence (ADR 136's _padlock_loop),
    which would otherwise feed a reading aimed at an enemy, not the
    terrain ahead, straight into ClimbCondition. Gated on `is False`
    specifically (skip on True OR None) — an unconfirmed camera state is
    exactly the case this exists to distrust, not a reason to assume
    forward-looking and proceed."""
    import inspect
    from wingman.tick_handlers import BehaviorTreeHandler
    src = inspect.getsource(BehaviorTreeHandler)
    assert "and self._ctrl.padlock_state() is False):" in src


def test_padlock_center_dot_runs_before_the_terrain_gate_consults_it():
    """The gate must read THIS tick's padlock_state(), not last tick's —
    note_padlock_center_dot (which updates padlock_state()) must appear
    earlier in tick()'s source than the terrain gate that consults it."""
    import inspect
    from wingman.tick_handlers import BehaviorTreeHandler
    src = inspect.getsource(BehaviorTreeHandler)
    note_pos = src.index("self._ctrl.note_padlock_center_dot(")
    gate_pos = src.index("self._ctrl.padlock_state() is False")
    assert note_pos < gate_pos, \
        "padlock_state() must be refreshed before the terrain gate reads it"


def test_terrain_capture_fires_only_on_the_false_to_true_edge():
    """One occurrence saves one frame, not one per tick the trigger stays
    latched — the same edge-detected shape as every other rare-event capture
    in this file, confirmed structurally since no full BehaviorTreeHandler
    construction fixture exists to tick twice against."""
    import inspect
    from wingman.tick_handlers import BehaviorTreeHandler
    src = inspect.getsource(BehaviorTreeHandler)
    assert "if terrain_ahead_now and not self._terrain_ahead_prev:" in src
    assert "self._terrain_ahead_prev = terrain_ahead_now" in src


def test_approach_captures_cannot_crowd_out_crossings(tmp_path):
    """2026-09-04: a session with six confirmed crossings saved 18 approach
    frames, 0 crossing frames, and suppressed 125. One shared FIFO counter hands
    priority to whichever event arrives first — the frequent one — which is the
    exact crowding-out ADR 108 D4 said it was preventing.

    Crossings are the rarer and more valuable frame, so they get a budget
    approaches cannot spend."""
    h = _capture_handler(tmp_path, approach_max=2)
    for i in range(6):
        h._capture_boundary_frame(_frame(), "approach", str(i))
    assert len(list(tmp_path.glob("approach_*.png"))) == 2, "approach cap holds"

    h._on_rtb_confirmed(True, "RETURNTOBATTLE", None, _frame())
    assert list(tmp_path.glob("rtb_*.png")), \
        "a crossing must still be captured after approaches exhaust their own cap"


def test_each_kind_counts_against_its_own_budget(tmp_path):
    h = _capture_handler(tmp_path, max=1, approach_max=1)
    h._capture_boundary_frame(_frame(), "approach", "1")
    h._capture_boundary_frame(_frame(), "approach", "2")
    h._on_rtb_confirmed(True, "RETURNTOBATTLE", None, _frame())
    h._on_rtb_confirmed(True, "RETURNTOBATTLE", None, _frame())
    assert len(list(tmp_path.glob("approach_*.png"))) == 1
    assert len(list(tmp_path.glob("rtb_*.png"))) == 1


def test_trace_writer_records_on_the_same_edge_as_the_selection_log():
    """Design 012: the JSONL trace is a third sink on the exact selection-
    change edge that already drives the BT[...] INFO log line — never a
    separate check that could drift out of sync with it."""
    import inspect
    from wingman.tick_handlers import BehaviorTreeHandler
    src = inspect.getsource(BehaviorTreeHandler.tick)
    after_log = src.split('logger.info("BT[%s]: tactic %s')[1]
    edge = after_log.split("self._last_selection = selection")[0]
    assert "if self._trace_writer is not None:" in edge
    assert "self._trace_writer.record(self._last_selection, selection," in edge
    assert "tree_status_dict(self._tree)" in edge


class TestBoundaryMedianFilter:
    """ADR 113. A single tick is not evidence.

    Measured over 636 readings on 2026-09-04: 16% of consecutive ticks moved
    more than 0.15R, 3% more than 0.40R. At 1179-1455 KPH a 0.40R step is not
    reachable at any plausible minimap scale — that tail is the detector
    changing its mind. BoundaryTurn consumed it raw, and logged
    "0.50R -> 0.57R (closest 0.05R, receded)" ten seconds before a crossing.
    """

    @staticmethod
    def _h():
        import collections
        from wingman.tick_handlers import BoundaryPerceptionHandler
        h = BoundaryPerceptionHandler.__new__(BoundaryPerceptionHandler)
        h._boundary_recent = collections.deque(maxlen=3)
        h._boundary_median_age_s = 5.0
        return h

    def test_a_single_outlier_is_rejected(self):
        """The failure this exists for: 0.50 -> 0.07 -> 0.09 in three ticks."""
        h = self._h()
        h._median_boundary((0.50, -0.30), 100.0)
        h._median_boundary((0.09, -0.05), 101.5)
        out = h._median_boundary((0.07, -0.04), 103.0)
        assert out == (0.09, -0.05), "the spike was passed through"

    def test_a_real_approach_survives_the_filter(self):
        """A genuine approach is monotonic over many ticks, so the median
        tracks it with one tick of lag rather than suppressing it."""
        h = self._h()
        h._median_boundary((0.36, 0.35), 100.0)
        h._median_boundary((0.27, 0.26), 101.5)
        out = h._median_boundary((0.18, 0.17), 103.0)
        assert out == (0.27, 0.26)
        out = h._median_boundary((0.10, 0.09), 104.5)
        assert out == (0.18, 0.17), "a closing boundary must keep closing"

    def test_the_pair_stays_consistent(self):
        """dist and fwd come from ONE frame. Averaging them independently
        would synthesise a bearing no frame reported."""
        h = self._h()
        for i, r in enumerate([(0.50, -0.49), (0.10, +0.09), (0.30, -0.02)]):
            out = h._median_boundary(r, 100.0 + 1.5 * i)
        assert out == (0.30, -0.02), "returned a pair that was never observed"

    def test_fewer_than_three_readings_passes_the_raw_value(self):
        """Never worse than the pre-ADR-113 behaviour: after a blind gap the
        raw reading is used rather than going blind for three more ticks."""
        h = self._h()
        assert h._median_boundary((0.42, 0.40), 100.0) == (0.42, 0.40)
        assert h._median_boundary((0.31, 0.30), 101.5) == (0.31, 0.30)

    def test_stale_readings_are_dropped(self):
        """A reading either side of a 30 s blind gap says nothing about the
        same approach."""
        h = self._h()
        h._median_boundary((0.50, -0.49), 100.0)
        h._median_boundary((0.48, -0.47), 101.5)
        out = h._median_boundary((0.12, +0.11), 140.0)
        assert out == (0.12, +0.11), "filtered against readings 40s old"
        assert len(h._boundary_recent) == 1

    def test_no_reading_does_not_disturb_the_window(self):
        h = self._h()
        h._median_boundary((0.50, -0.49), 100.0)
        assert h._median_boundary(None, 101.5) is None
        assert len(h._boundary_recent) == 1


class TestBlindFrameCapture:
    """ADR 117. Every boundary frame in the corpus is one where detection
    SUCCEEDED — approach frames are written on a reading. The detector read on
    23% of ticks (514 of 2204), and the crossing had its last reading
    14 s earlier, so the failure case has never been looked at."""

    @staticmethod
    def _h(cap=40, interval=45.0):
        import collections
        from wingman.tick_handlers import BoundaryPerceptionHandler
        h = BoundaryPerceptionHandler.__new__(BoundaryPerceptionHandler)
        h._boundary_recent = collections.deque(maxlen=3)
        h._boundary_median_age_s = 5.0
        h._blind_capture_max = cap
        h._blind_capture_interval_s = interval
        h._blind_capture_next_ts = 0.0
        h._rtb_capture_max = 5
        h._approach_capture_max = 5
        h._captures = {}
        h._rtb_capture_dir = "/nonexistent-on-purpose"
        return h

    def test_the_blind_kind_has_its_own_budget(self):
        """Not shared with rtb or approach. A shared counter hands priority to
        whichever event is most frequent, and blindness is the common case —
        the exact mistake ADR 108 D4 made in the other direction."""
        h = self._h(cap=40)
        h._captures["approach"] = 5
        h._captures["rtb"] = 5
        assert h._blind_capture_max == 40
        assert h._captures.get("blind", 0) == 0

    def test_a_zero_cap_disables_capture_entirely(self):
        """It is a diagnostic, not a permanent disk cost."""
        h = self._h(cap=0)
        h._capture_boundary_frame(object(), "blind", "1")
        assert h._captures.get("blind", 0) == 0

    def test_capture_stops_at_the_cap(self):
        h = self._h(cap=2)
        h._captures["blind"] = 2
        h._capture_boundary_frame(object(), "blind", "3")
        assert h._captures["blind"] == 2, "wrote past the cap"

    def test_capture_never_raises_on_a_bad_frame(self):
        """It runs on the tick path; losing evidence must not cost anything."""
        h = self._h()
        h._capture_boundary_frame(object(), "blind", "1")  # not an image
        h._capture_boundary_frame(None, "blind", "1")


class TestTerrainAheadCapture:
    """HLDD 001 Phase 1: evidence capture on the terrain-ahead trigger, same
    cap-and-never-raise shape as ADR 137 D5's _capture_crash_frame — added
    2026-09-16 after a live shadow trial's first firings could only be
    judged from log text and timing correlation, not an actual frame."""

    @staticmethod
    def _h(cap=20, cooldown_s=0.0):
        from wingman.tick_handlers import BehaviorTreeHandler
        h = BehaviorTreeHandler.__new__(BehaviorTreeHandler)
        h._terrain_capture_max = cap
        h._terrain_capture_cooldown_s = cooldown_s
        h._terrain_last_capture_ts = 0.0
        h._terrain_capture_dir = "/nonexistent-on-purpose"
        h._terrain_captures = 0
        return h

    def test_a_zero_cap_disables_capture_entirely(self):
        """It is a diagnostic, not a permanent disk cost."""
        h = self._h(cap=0)
        h._capture_terrain_frame(object())
        assert h._terrain_captures == 0

    def test_capture_stops_at_the_cap(self):
        h = self._h(cap=2)
        h._terrain_captures = 2
        h._capture_terrain_frame(object())
        assert h._terrain_captures == 2, "wrote past the cap"

    def test_capture_never_raises_on_a_bad_frame(self):
        """It runs on the tick path; losing evidence must not cost anything."""
        h = self._h()
        h._capture_terrain_frame(object())  # not an image
        h._capture_terrain_frame(None)

    def test_cooldown_blocks_a_capture_too_soon_after_the_last_one(self, tmp_path):
        """2026-09-16: one ~5-minute dogfight re-crossed the edge every
        10-25s and burned most of a session's budget. The cooldown bounds
        how much of it one episode can spend."""
        h = self._h(cap=20, cooldown_s=20.0)
        h._terrain_capture_dir = str(tmp_path)
        h._capture_terrain_frame(_frame(), now=1000.0)
        assert h._terrain_captures == 1
        h._capture_terrain_frame(_frame(), now=1010.0)   # 10s later, inside cooldown
        assert h._terrain_captures == 1, "wrote inside the cooldown window"

    def test_capture_after_cooldown_elapses_succeeds(self, tmp_path):
        h = self._h(cap=20, cooldown_s=20.0)
        h._terrain_capture_dir = str(tmp_path)
        h._capture_terrain_frame(_frame(), now=1000.0)
        assert h._terrain_captures == 1
        h._capture_terrain_frame(_frame(), now=1025.0)   # 25s later, past cooldown
        assert h._terrain_captures == 2, "did not capture once the cooldown had elapsed"

    def test_zero_cooldown_never_blocks(self, tmp_path):
        """The default before this change — every existing test above relies
        on it — must still be available as an explicit opt-out."""
        h = self._h(cap=20, cooldown_s=0.0)
        h._terrain_capture_dir = str(tmp_path)
        h._capture_terrain_frame(_frame(), now=1000.0)
        h._capture_terrain_frame(_frame(), now=1000.001)
        assert h._terrain_captures == 2

    def test_a_failed_write_does_not_start_the_cooldown(self, tmp_path):
        """A cooldown armed by a write that never landed would silently
        suppress the NEXT real occurrence too."""
        h = self._h(cap=20, cooldown_s=20.0)
        h._terrain_capture_dir = str(tmp_path)
        h._capture_terrain_frame(object(), now=1000.0)   # not an image — write fails
        assert h._terrain_captures == 0
        h._capture_terrain_frame(_frame(), now=1000.5)
        assert h._terrain_captures == 1, "the failed write armed the cooldown"


class TestTurnBearingTracking:
    """ADR 125. A turn's job is to change HEADING, and nothing measured it.

    The attitude sampler reports pitch (derived from altitude rate); the range
    summary says where the aircraft ended up. Neither answers "did the aircraft
    rotate", and two hypotheses for the turn's ineffectiveness have already been
    disproved for want of it — a stall theory (contradicted: steeper pulls did
    better) and a minimum-speed theory (evaporated at n=440: turns that failed
    were FASTER, 660 vs 537 KPH median).
    """

    @staticmethod
    def _bearings(seq):
        """Net and path bearing change, the way the handler computes them."""
        net = 0.0
        path = 0.0
        for a, b in zip(seq, seq[1:], strict=False):
            d = (b - a + 180.0) % 360.0 - 180.0
            net += d
            path += abs(d)
        return net, path

    def test_a_steady_turn_accumulates_bearing(self):
        net, path = self._bearings([0.0, 20.0, 40.0, 60.0])
        assert net == 60.0
        assert path == 60.0

    def test_the_wrap_seam_is_not_read_as_a_reverse_turn(self):
        """Crossing +/-180 must not register as a 350-degree swing the other
        way — the aircraft turned 20 degrees, not most of a circle."""
        net, path = self._bearings([170.0, -170.0])
        assert net == 20.0, f"seam misread as {net}"
        assert path == 20.0

    def test_an_oscillation_shows_a_large_path_and_a_small_net(self):
        """The distinction that matters: an aircraft rocking between two
        headings has turned nowhere, and net alone would say so while path
        reveals the effort spent."""
        net, path = self._bearings([0.0, 30.0, 0.0, 30.0, 0.0])
        assert net == 0.0
        assert path == 120.0

    def test_a_single_sample_yields_no_bearing(self):
        net, path = self._bearings([45.0])
        assert net == 0.0 and path == 0.0


def _battle_snap():
    """A REAL AnalyzerSnapshot in battle, not a stub with the two fields the
    caller happens to read — the fixture trap this project keeps hitting."""
    from wingman.analyzer import GameState
    from wingman.behavior_tree import AnalyzerSnapshot
    return AnalyzerSnapshot(
        health=100, missiles=4, flares=4,
        ring_short=0, ring_mid=0, ring_long=0,
        enemy_absent_seconds=0.0,
        altitude=3000.0,
        incoming_detected=False, mission_running=True,
        is_respawning=False, game_state=GameState.GAME_BATTLE)


class TestBoundaryInstrumentationSurvivesReadingWidth:
    """ADR 127. ADR 122 widened the boundary reading from (dist, forward) to
    (dist, forward, lateral). `_instrument_boundary` kept destructuring two, so
    every READABLE tick raised ValueError into a broad handler that logged at
    DEBUG — 1880 times in one session.

    Approach counting, approach frames and the boundary trace were dead for
    8.5 hours of soak, and the only symptom was a DEBUG line that stopped
    appearing. Crossing counts were unaffected: they are computed before the
    unpack, which is why ADR 106's rows survived.
    """

    @staticmethod
    def _h():
        import collections
        import unittest.mock as _m
        from wingman.tick_handlers import BoundaryPerceptionHandler
        h = BoundaryPerceptionHandler.__new__(BoundaryPerceptionHandler)
        h._analyzer = _m.MagicMock()
        h._analyzer.detect_return_to_battle.return_value = False
        h._boundary_trace = collections.deque(maxlen=20)
        h._session_start = 0.0
        h._rtb_active = False
        h._rtb_confirmed = False
        h._boundary_near_since = 0.0
        h._boundary_approaches = 0
        h._boundary_near_frac = 0.35
        h._rtb_capture_max = 0
        h._approach_capture_max = 0
        h._blind_capture_max = 0
        h._captures = {}
        h._rtb_capture_dir = "/nonexistent-on-purpose"
        return h

    def _run(self, h, reading, caplog):
        import logging
        h._boundary_reading = reading
        snap = _battle_snap()
        with caplog.at_level(logging.DEBUG):
            h.instrument_boundary(object(), 100.0, snap, "Engage")
        return caplog.text

    def test_a_three_tuple_reading_does_not_break_instrumentation(self, caplog):
        """The live failure. A widened reading must flow through, not raise."""
        text = self._run(self._h(), (0.30, 0.20, 0.10), caplog)
        assert "too many values to unpack" not in text
        assert "INSTRUMENTATION FAILED" not in text

    def test_a_three_tuple_reading_still_counts_approaches(self, caplog):
        """What the outage actually cost: 40 approaches in the session before
        ADR 122, zero in the two after it."""
        h = self._h()
        self._run(h, (0.10, 0.09, 0.02), caplog)   # near, ahead
        assert h._boundary_approaches == 1, "approach was not counted"

    def test_a_two_tuple_reading_still_works(self, caplog):
        """Back-compatibility: anything still emitting the old width must not
        start failing because of the fix."""
        text = self._run(self._h(), (0.30, 0.20), caplog)
        assert "INSTRUMENTATION FAILED" not in text

    def test_the_first_failure_is_loud_and_repeats_are_not(self, caplog):
        """A per-tick path that swallows at DEBUG turns a total outage into
        silence. The first one has to be impossible to miss; the rest must not
        flood the log."""
        import logging
        h = self._h()
        h._analyzer.detect_return_to_battle.side_effect = RuntimeError("boom")
        h._boundary_reading = (0.3, 0.2, 0.1)
        snap = _battle_snap()
        with caplog.at_level(logging.DEBUG):
            h.instrument_boundary(object(), 100.0, snap, "Engage")
            first_errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
            h.instrument_boundary(object(), 101.0, snap, "Engage")
            all_errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert len(first_errors) == 1, "first failure was not reported at ERROR"
        assert len(all_errors) == 1, "repeat failures must not flood at ERROR"


# ---------------------------------------------------------------------------
# ADR 141 D6: _start_climb / _update_climb must read the HARD emergency
# signal, not the broad one.
#
# Live 2026-09-20, first live session after the altitude floor shipped: a
# fresh respawn at 1109m (well below the 4000m floor, no dive or terrain in
# progress) escalated the running hold to "emergency" actuation (airbrake
# held, afterburner suppressed) purely because the BROAD signal — which
# includes the floor — was what both functions read. That actuation mode
# exists for "recovering from a fast, dangerous dive" (ADR 137's original
# case), where braking is correct. Applied to a calm floor-triggered climb
# instead, it starved the climb of thrust: nose pitched to the ceiling with
# no afterburner, speed bled off, and the aircraft fell into a repeated
# stall/dive/recover cycle for about 40 seconds (screenshot
# test_screenshots/terrain_ahead/terrain_20260920_064104_6.png), one
# recovery bottoming out at 431m with 5s to ground. Fix: both functions now
# read ``climb_hard_emergency_fn`` (ttg or terrain only — the same signal
# BoundaryTurn's yield already uses, ADR 141 D2) instead of the broad
# ``climb_emergency_fn``.
# ---------------------------------------------------------------------------

class _ClimbCtrlStub:
    def __init__(self):
        self.climb_calls = []
        self.emergency_calls = []
        self.climbing = False

    def is_climbing(self):
        return self.climbing

    def climb_mode(self, **kw):
        self.climb_calls.append(kw)

    def set_climb_emergency(self, value):
        self.emergency_calls.append(bool(value))


def _climb_handler(*, altitude=1109.0, hard_emergency=False, broad_emergency=None,
                   sustain_enabled=True, sustain_exit_alt=5000.0,
                   emergency_enter=500.0):
    from wingman.tick_handlers import BehaviorTreeHandler
    h = BehaviorTreeHandler.__new__(BehaviorTreeHandler)
    h._last_altitude = altitude
    h._climb_band = (emergency_enter, 1000.0)
    h._sustain_enabled = sustain_enabled
    h._sustain_exit_alt = sustain_exit_alt
    h._sustain_max_s = 90.0
    h._climb_fuel_reserve = 10.0
    h._climb_exit_lead_s = 0.0
    h._climb_hard_emergency_fn = lambda: hard_emergency
    # A default opposite of hard_emergency, so a test that accidentally
    # reads the broad signal instead of the hard one is caught immediately
    # rather than passing by coincidence.
    h._climb_emergency_fn = (
        (lambda: not hard_emergency) if broad_emergency is None
        else (lambda: broad_emergency))
    h._ctrl = _ClimbCtrlStub()
    return h


class TestClimbEmergencyActuationUsesTheHardSignal:
    def test_a_floor_only_emergency_starts_a_normal_climb(self):
        """The exact live incident: broad=True (floor), hard=False (no dive,
        no terrain) — the actuator must not brake."""
        h = _climb_handler(hard_emergency=False, broad_emergency=True)
        h._start_climb()
        assert len(h._ctrl.climb_calls) == 1
        assert h._ctrl.climb_calls[0]["emergency"] is False

    def test_a_hard_emergency_still_starts_an_emergency_climb(self):
        h = _climb_handler(hard_emergency=True, broad_emergency=True)
        h._start_climb()
        assert h._ctrl.climb_calls[0]["emergency"] is True

    def test_update_climb_reads_the_hard_signal_too(self):
        h = _climb_handler(hard_emergency=False, broad_emergency=True)
        h._update_climb(object())
        assert h._ctrl.emergency_calls == [False]

    def test_update_climb_escalates_on_a_real_hard_emergency(self):
        h = _climb_handler(hard_emergency=True, broad_emergency=True)
        h._update_climb(object())
        assert h._ctrl.emergency_calls == [True]

    def test_a_running_hold_hears_the_verdict_whatever_leaf_is_selected(self):
        """2026-10-02: Idle won the selection, _update_climb stopped running,
        and the hold kept a stale emergency for 30 s."""
        h = _climb_handler(hard_emergency=False, broad_emergency=False)
        h._ctrl.climbing = True
        h._push_climb_emergency()
        assert h._ctrl.emergency_calls == [False]

    def test_no_push_without_a_running_hold(self):
        h = _climb_handler(hard_emergency=True)
        h._push_climb_emergency()
        assert h._ctrl.emergency_calls == []

    def test_missing_hard_emergency_fn_defaults_to_non_emergency(self):
        h = _climb_handler(hard_emergency=False)
        h._climb_hard_emergency_fn = None
        h._start_climb()
        assert h._ctrl.climb_calls[0]["emergency"] is False

    def test_non_sustain_branch_also_uses_the_hard_signal(self):
        """Below the emergency band (terrain-avoidance climb, not sustain) —
        the other call site inside _start_climb."""
        h = _climb_handler(altitude=100.0, hard_emergency=False,
                           broad_emergency=True, emergency_enter=500.0)
        h._start_climb()
        assert "target_alt" not in h._ctrl.climb_calls[0]   # took the non-sustain branch
        assert h._ctrl.climb_calls[0]["emergency"] is False


# --- HLDD 013 Phase 1: TACTIC_ATTACK_SUPPORT wired to the boundary reading ---

class _SeekCenterCtrlStub:
    def __init__(self):
        self.orient_calls = []

    def orient_nose_to_target(self, error_norm, **kw):
        self.orient_calls.append((error_norm, kw))
        if abs(error_norm) <= kw.get("deadband", 0.0):
            return None
        return "left" if error_norm < 0 else "right"


def _seek_center_handler(*, enabled=False, trigger_frac=0.55,
                         rear_commit_deg=150.0, rear_release_deg=90.0):
    from wingman.tick_handlers import BehaviorTreeHandler
    from wingman.engage_nav import EngageNavigator
    h = BehaviorTreeHandler.__new__(BehaviorTreeHandler)
    # Own EngageNavigator instance, at the real defaults — _seek_center_error_norm
    # reuses its rear_commit_deg/rear_release_deg (config, not state).
    h._nav = EngageNavigator(
        {"rear_commit_deg": rear_commit_deg, "rear_release_deg": rear_release_deg}, {})
    h._seek_center_enabled = enabled
    h._seek_center_trigger_frac = trigger_frac
    h._seek_center_cfg = {
        "deadband": 15.0 / 90.0, "kp": 0.3,
        "min_hold_sec": 0.15, "max_hold_sec": 0.6, "cooldown_sec": 2.0,
    }
    h._seek_center_committed_sign = None
    h._seek_center_shadow_count = 0
    h._ctrl = _SeekCenterCtrlStub()
    return h


def test_seek_center_error_is_the_reciprocal_bearing_not_bearing_plus_180():
    """Vector-negate-then-atan2 (HLDD 013 Actuation), not bearing+180 with
    manual wrap-around — a boundary point at bearing 120deg (fwd=-0.5,
    lat=+0.866) reciprocates to -60deg, not +300 or any wrapped equivalent."""
    h = _seek_center_handler(enabled=True)
    h._actuate_seek_center(dist=0.2, fwd=-0.5, lat=0.8660254037844386)
    assert len(h._ctrl.orient_calls) == 1
    err, _ = h._ctrl.orient_calls[0]
    assert abs(err - (-60.0 / 90.0)) < 1e-6


def test_seek_center_steers_away_from_the_edge_not_toward_it():
    """A boundary point to the right-rear (bearing +120deg) must roll LEFT to
    escape; mirrored on the left-rear (bearing -120deg) must roll RIGHT."""
    right = _seek_center_handler(enabled=True)
    right._actuate_seek_center(dist=0.2, fwd=-0.5, lat=0.8660254037844386)
    err_right, _ = right._ctrl.orient_calls[0]
    assert err_right < 0

    left = _seek_center_handler(enabled=True)
    left._actuate_seek_center(dist=0.2, fwd=-0.5, lat=-0.8660254037844386)
    err_left, _ = left._ctrl.orient_calls[0]
    assert err_left > 0


def test_seek_center_does_nothing_without_a_lateral_component():
    """A 2-tuple reading (lateral is None) is treated exactly like no
    reading at all — must not call atan2(None, ...) or otherwise raise."""
    h = _seek_center_handler(enabled=True)
    h._actuate_seek_center(dist=0.2, fwd=0.9, lat=None)
    assert h._ctrl.orient_calls == []


def test_seek_center_does_nothing_with_no_reading_at_all():
    h = _seek_center_handler(enabled=True)
    h._actuate_seek_center(dist=None, fwd=None, lat=None)
    assert h._ctrl.orient_calls == []


def test_seek_center_does_not_fire_beyond_the_trigger_radius():
    h = _seek_center_handler(enabled=True, trigger_frac=0.55)
    h._actuate_seek_center(dist=0.56, fwd=-0.5, lat=0.8660254037844386)
    assert h._ctrl.orient_calls == []


def test_seek_center_fires_at_the_trigger_radius():
    h = _seek_center_handler(enabled=True, trigger_frac=0.55)
    h._actuate_seek_center(dist=0.55, fwd=-0.5, lat=0.8660254037844386)
    assert len(h._ctrl.orient_calls) == 1


def test_seek_center_uses_its_own_config_not_the_combat_deadband():
    """`self._ctl_cfg['deadband']` is EngageNavigator's combat-tuned bearing
    deadzone — splatting it here would silently ignore seek_center_deadzone_deg."""
    h = _seek_center_handler(enabled=True)
    h._actuate_seek_center(dist=0.2, fwd=-0.5, lat=0.8660254037844386)
    _, kw = h._ctrl.orient_calls[0]
    assert abs(kw["deadband"] - 15.0 / 90.0) < 1e-9
    assert abs(kw["deadband"] - h._nav.deadband_norm) > 1e-9


def test_seek_center_rear_commit_no_reversal_on_dead_ahead_sign_flip():
    """HLDD 013: the reciprocal bearing sits near +/-180deg exactly when the
    boundary is dead ahead — the single most important case to handle well.
    A tiny lateral jitter flips its raw sign every sample; committed, the
    direction must hold (ported from EngageNavigator._steer_intent's own
    rear-commit regression, live 2026-08-08)."""
    h = _seek_center_handler()
    first = h._seek_center_error_norm(-178.85)
    assert first == -1.0
    second = h._seek_center_error_norm(178.85)
    assert second == -1.0            # no reversal
    third = h._seek_center_error_norm(-178.28)
    assert third == -1.0


def test_seek_center_rear_commit_releases_as_the_edge_sweeps_forward():
    h = _seek_center_handler()
    bearings = [170, 135, 95, 60, 30]
    errors = [h._seek_center_error_norm(b) for b in bearings]
    assert all(e > 0 for e in errors), errors
    assert errors[0] == 1.0          # still committed
    assert errors[-1] < 1.0          # released, proportional again
    assert abs(errors[-1] - 30.0 / 90.0) < 1e-9


def test_seek_center_rear_commit_holds_through_the_release_band_boundary():
    """Release only strictly below rear_release_deg — at or above it the
    commitment must still hold (mirrors EngageNav's own off-by-one shape)."""
    h = _seek_center_handler(rear_release_deg=90.0)
    h._seek_center_error_norm(-178.0)          # commits negative
    held = h._seek_center_error_norm(-90.0)    # exactly at the release band edge
    assert held == -1.0
    released = h._seek_center_error_norm(-89.9)
    assert released < 0 and released > -1.0


def test_seek_center_shadow_mode_never_actuates():
    h = _seek_center_handler(enabled=False)
    h._actuate_seek_center(dist=0.2, fwd=-0.5, lat=0.8660254037844386)
    assert h._ctrl.orient_calls == []
    assert h._seek_center_shadow_count == 1


def test_seek_center_shadow_log_is_rate_limited():
    """ADR 117 D9's blind-skip pattern: log at the 1st, 10th, 100th
    occurrence, then every 500th — not once per qualifying tick, which
    could otherwise log continuously for as long as the aircraft idles
    near an edge."""
    import wingman.tick_handlers as th
    h = _seek_center_handler(enabled=False)
    logged = []
    real_info = th.logger.info
    th.logger.info = lambda fmt, *a: logged.append(fmt % a if a else fmt)
    try:
        for _ in range(12):
            h._actuate_seek_center(dist=0.2, fwd=-0.5, lat=0.8660254037844386)
        assert len(logged) == 2, logged     # the 1st and the 10th
        for _ in range(89):                 # advance to the 101st occurrence
            h._actuate_seek_center(dist=0.2, fwd=-0.5, lat=0.8660254037844386)
        assert len(logged) == 3, logged     # + the 100th
        assert "SEEK CENTER[shadow]" in logged[0]
    finally:
        th.logger.info = real_info


def test_seek_center_reuses_this_ticks_destructured_boundary_locals():
    """HLDD 013: must reuse the _b_dist/_b_fwd/_b_lat locals tick() already
    destructured from self._boundary.perceive() this tick, not redo the
    None/2-tuple handling perceive() already resolved via a fresh
    self._boundary.reading property fetch."""
    import pathlib
    src = pathlib.Path("wingman/tick_handlers.py").read_text()
    assert "self._actuate_seek_center(_b_dist, _b_fwd, _b_lat)" in src


def test_seek_center_ships_disabled_in_the_shipped_config():
    """Shadow first (HLDD 013 / ADR 070 / ADR 028 rev 4 precedent): a live
    session's shadow log decides whether Phase 1 goes live, not a guess."""
    import yaml
    with open("wingman/config.yaml") as f:
        cfg = yaml.safe_load(f)
    assert cfg["behavior_tree"]["attack_support"]["seek_center_enabled"] is False


# ---------------------------------------------------------------------------
# HLDD 015 normal-battle priority, shadow (2026-09-26): each navigation roll in
# GAME_BATTLE is logged beside what a lock, else the ring icon, would steer.
# ---------------------------------------------------------------------------

class _NavSource:
    def __init__(self, direction="left", age_s=0.0):
        import time as _t
        self.last_nav_roll = {"ts": _t.time() - age_s, "kind": "steer", "dir": direction,
                              "err": -0.30, "mode": "regroup"}


def _icon_frame(angle_deg):
    import math as _m
    import cv2 as _cv2
    import numpy as _np
    img = _np.zeros((1200, 1920, 3), _np.uint8)
    x = int(round(960 + 194 * _m.cos(_m.radians(angle_deg))))
    y = int(round(600 + 194 * _m.sin(_m.radians(angle_deg))))
    bgr = tuple(int(c) for c in _cv2.cvtColor(_np.uint8([[[3, 165, 255]]]), _cv2.COLOR_HSV2BGR)[0, 0])
    _cv2.rectangle(img, (x - 15, y - 15), (x + 15, y + 15), bgr, -1)
    return img


def _battlepri(caplog, obs, frame, nav=None, enabled=True):
    from wingman.icon_steering import IconSteeringConfig
    from wingman.tick_handlers import TrackingHudHandler
    nav = nav if nav is not None else _NavSource()
    handler = TrackingHudHandler(_TrackerStub(obs=obs), _HudStub(), _TrackAnalyzerStub(),
                                 _TrackCtrlStub(), {"battle_priority_shadow": enabled},
                                 nav_source=nav, icon_cfg=IconSteeringConfig(enabled=True))
    with caplog.at_level("DEBUG", logger="wingman.tick_handlers"):
        handler.tick(frame, GameState.GAME_BATTLE, {"health": 100})
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("BATTLEPRI:")], nav


_NO_LOCK = {"error_norm": None, "visible": False, "mode": "ACQUIRING"}


class TestBattlePriorityShadow:
    def test_a_lock_the_other_way_is_logged_as_a_disagreement(self, caplog):
        lines, _ = _battlepri(caplog, {"error_norm": 0.3, "visible": True, "mode": "TRACKING"},
                              _icon_frame(180))
        assert len(lines) == 1
        assert "nav=steer:left" in lines[0] and "would=track:right" in lines[0]
        assert "agree=no" in lines[0]

    def test_a_centred_lock_wants_no_roll(self, caplog):
        lines, _ = _battlepri(caplog, {"error_norm": 0.02, "visible": True, "mode": "TRACKING"},
                              _icon_frame(0))
        assert "would=track:hold agree=no" in lines[0]

    def test_without_a_lock_the_icon_side_is_compared(self, caplog):
        lines, _ = _battlepri(caplog, _NO_LOCK, _icon_frame(0))
        assert "icon=0deg" in lines[0] and "would=icon:right agree=no" in lines[0]

    def test_an_icon_straight_below_wants_the_wings_level(self, caplog):
        lines, _ = _battlepri(caplog, _NO_LOCK, _icon_frame(90))
        assert "would=icon:level" in lines[0]

    def test_neither_lock_nor_icon_leaves_the_navigation(self, caplog):
        import numpy as _np
        lines, _ = _battlepri(caplog, _NO_LOCK, _np.zeros((1200, 1920, 3), _np.uint8))
        assert "would=nav:left agree=yes" in lines[0]

    def test_the_roll_is_consumed_so_it_is_logged_once(self, caplog):
        _lines, nav = _battlepri(caplog, _NO_LOCK, _icon_frame(0))
        assert nav.last_nav_roll is None

    def test_no_line_without_a_navigation_roll_this_tick(self, caplog):
        nav = _NavSource()
        nav.last_nav_roll = None
        lines, _ = _battlepri(caplog, _NO_LOCK, _icon_frame(0), nav=nav)
        assert lines == []
        lines, _ = _battlepri(caplog, _NO_LOCK, _icon_frame(0), nav=_NavSource(age_s=5.0))
        assert lines == []

    def test_off_logs_nothing(self, caplog):
        lines, _ = _battlepri(caplog, _NO_LOCK, _icon_frame(0), enabled=False)
        assert lines == []


def test_the_tree_records_the_navigation_roll_it_commanded():
    from types import SimpleNamespace
    from wingman.tick_handlers import BehaviorTreeHandler
    bt = BehaviorTreeHandler(None, _TrackCtrlStub(), {})
    bt._nav.update = lambda *a, **k: SimpleNamespace(
        mode="regroup", kind="steer", reason="steering", error_norm=-0.3, direction=None)
    bt._actuate_engage([], 4000.0, 0.0)
    assert bt.last_nav_roll is not None
    assert bt.last_nav_roll["dir"] == "right"      # the ctrl stub always answers "right"
    assert bt.last_nav_roll["kind"] == "steer" and bt.last_nav_roll["mode"] == "regroup"


class TestKillCardHook:
    """Code Review 019 cycle 19: the respawn handler hands the kill card reader
    each frame of a latched respawn screen and closes the death when gameplay
    resumes; re-detections inside the restart cooldown are not a new death."""

    class _Card:
        def __init__(self):
            self.frames = []
            self.ends = 0

        def submit(self, frame):
            self.frames.append(frame)

        def end(self):
            self.ends += 1

    @staticmethod
    def _gs(respawning=True):
        return {"is_respawning": respawning, "respawn_confidence": 1.0}

    def test_each_respawn_screen_frame_is_read_and_the_death_closed_once(self):
        h, a, c = _respawn()
        card = self._Card()
        h._kill_card = card
        first, second = object(), object()
        h.tick_detect(first, self._gs(True), GameState.GAME_BATTLE)
        h.tick_detect(second, self._gs(True), GameState.GAME_BATTLE)
        assert card.frames == [first, second]
        h.note_gameplay_resumed()
        h.note_gameplay_resumed()
        assert card.ends == 1

    def test_a_re_detection_inside_the_cooldown_is_not_read(self):
        h, a, c = _respawn()
        card = self._Card()
        h._kill_card = card
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)
        h.note_gameplay_resumed()
        h.tick_detect(object(), self._gs(True), GameState.GAME_BATTLE)   # cooldown
        assert len(card.frames) == 1 and card.ends == 1

    def test_no_respawn_reads_nothing(self):
        h, a, c = _respawn()
        card = self._Card()
        h._kill_card = card
        h.tick_detect(object(), self._gs(False), GameState.GAME_BATTLE)
        assert card.frames == []


def test_the_boundary_turn_scales_with_speed_to_its_cap():
    """ADR 171: speed over speed_ref_kph, from 1 to max_speed_scale; a stale read
    keeps the last value."""
    import time as _time
    from wingman.telemetry import TelemetrySignal, TelemetrySnapshot
    from wingman.tick_handlers import BehaviorTreeHandler

    class _Speed:
        def __init__(self):
            self.kph, self.fresh = 2000.0, True

        def get_telemetry(self):
            now = _time.time()
            ts = now if self.fresh else now - 60.0
            return TelemetrySnapshot(
                speed=TelemetrySignal(value=self.kph, stable_value=self.kph, ts=ts, rate=0.0),
                altitude=TelemetrySignal(value=5000, stable_value=5000.0, ts=ts, rate=0.0),
                taken_at_s=now, stale_after_s=6.0)

    bt = BehaviorTreeHandler.__new__(BehaviorTreeHandler)
    bt._analyzer = _Speed()
    bt._boundary_speed_ref, bt._boundary_speed_max, bt._boundary_scale_last = 1000.0, 1.6, 1.0
    assert bt._boundary_speed_scale() == 1.6
    bt._analyzer.kph = 1200.0
    assert bt._boundary_speed_scale() == 1.2
    bt._analyzer.kph = 800.0
    assert bt._boundary_speed_scale() == 1.0
    bt._analyzer.kph, bt._analyzer.fresh = 2000.0, False
    assert bt._boundary_speed_scale() == 1.0


def test_reload_flares_passes_ignore_cancel_to_the_press(monkeypatch):
    """`reload_flares cancelled` in a pursuit, with the J-20 at 1 flare."""
    from wingman.controller import Controller
    c = Controller.__new__(Controller)
    seen = {}
    monkeypatch.setattr(c, "_execute_key_press", lambda key, **kw: seen.update(kw), raising=False)
    c.reload_flares(ignore_cancel=True)
    assert seen.get("ignore_cancel") is True
    c.reload_flares()
    assert seen.get("ignore_cancel") is False


def test_the_special_weapon_presses_through_a_cancelled_mission(monkeypatch):
    """ADR 173: the pursuit runs with the mission cancelled; the J-20's reload and
    the MiG-23's burst must still go out there."""
    from wingman.controller import Controller
    c = Controller.__new__(Controller)
    seen = {}
    monkeypatch.setattr(c, "_execute_key_press", lambda key, **kw: seen.update(kw, key=key),
                        raising=False)
    c.activate_special_weapon()
    assert seen.get("ignore_cancel") is True
    assert seen.get("key") == "q"


class TestJoinRefused:
    """ADR 196 D8: 2026-11-19 22:00:47, QUEUE_FALLBACK took the dimmed lobby
    behind "Unable to join" for matchmaking, and GAME_STARTING sat 150 s."""

    def test_a_refusal_sends_waiting_back_to_the_lobby(self):
        analyzer = _AnalyzerStub(join_refused=True)
        handler = _handler(analyzer)
        handler.on_state_change(GameState.GAME_WAITING)
        assert handler.tick(object(), GameState.GAME_WAITING) is True
        assert analyzer.triggers == ["waiting_timeout"]
        assert "cancel_detected" not in analyzer.triggers

    def test_no_refusal_leaves_waiting_alone(self):
        analyzer = _AnalyzerStub(join_refused=False)
        handler = _handler(analyzer)
        handler.on_state_change(GameState.GAME_WAITING)
        handler.tick(object(), GameState.GAME_WAITING)
        assert "waiting_timeout" not in analyzer.triggers
