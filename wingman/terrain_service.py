"""Design 020 Phase 4 (shadow): where the aircraft is on the map, and whether its path meets the ground.

Each battle tick, given the MINIMAP crop and the compass's north bearing:

1. **Fix.** The crop, turned north-up, is matched against the game's own minimap
   texture for the map being played (normalised cross-correlation with the rim,
   the own icon and the view cone masked out, sub-pixel peak). The texture spans
   ±10 km of the arena centre, +x east, +z north (Design 020, "Phase 0 results").
2. **Path.** Ground speed and track come from this fix and the last one; altitude
   is the HUD reading carried forward at its rate. The path is projected straight
   ahead and `track_spread_deg` either side for `horizon_s`.
3. **Time to impact** against the height map built from the game's collision
   meshes. The HUD altitude is the mesh height itself, signed (Design 020,
   settled 2026-11-07). Logged twice: with no clearance (`ttc_y`), and with the
   path required to clear the ground by `clearance_margin_m` (`ttc_m`). Over 39
   live crashes a margin of 150 m warned before 85% at 6.6% of ordinary ticks,
   against 67% at 4.6% with none.

Shadow only: nothing steers on this. It reads files on disk and the screen,
nothing else. Without data for the map it answers nothing, and wingman flies as
before. The data (texture and height map) is built offline by the tools in
`test_screenshots/terrain/tools/` and is not shipped.

Standard library, numpy and OpenCV only.
"""

from __future__ import annotations

import logging
import math
import os
import random
import threading
import time
from dataclasses import dataclass

import cv2
import numpy as np

from . import round_trial
from .airspace import INSIDE_GROUND_M
from .config_schema import schema_default

logger = logging.getLogger(__name__)

_TEXTURE_SPAN_M = 20000.0       # the minimap texture covers ±10 km
_REFERENCE_CROP_PX = 320        # the MINIMAP crop's width at 1920 by 1200


def _d(key: str):
    return schema_default(f"terrain_service.{key}")


@dataclass(frozen=True)
class Fix:
    t: float
    x: float
    z: float
    score: float
    second: float


@dataclass(frozen=True)
class SteerVerdict:
    """Design 020 Phase 7 (ADR 176): the chase's commanded manoeuvre projected through the
    height map, in seconds to impact (None = clear for the horizon)."""
    pitch: "str | None"          # the pitch the chase holds: "up", "down" or None
    roll: "str | None"           # the roll it holds: "left", "right" or None
    commanded: "float | None"    # the path flown as commanded
    no_push: "float | None"      # the same roll with the nose-down withheld
    other_roll: "float | None"   # the same pitch with the roll flipped
    hold: "float | None"         # no command at all
    fix_age_s: float
    withhold_down: bool          # the guard would withhold the nose-down
    flip_roll: bool              # the guard would roll the other way this tick

    def log_text(self) -> str:
        def ttc(v):
            return "clear" if v is None else f"{v:.1f}s"
        verdict = ("withhold-down" if self.withhold_down else "") + (
            "+" if self.withhold_down and self.flip_roll else "") + ("flip-roll" if self.flip_roll else "")
        return (f"pitch={self.pitch or '-'} roll={self.roll or '-'} commanded={ttc(self.commanded)} "
                f"no_push={ttc(self.no_push)} other_roll={ttc(self.other_roll)} hold={ttc(self.hold)} "
                f"fix_age={self.fix_age_s:.1f}s verdict={verdict or '-'}")


@dataclass(frozen=True)
class TerrainReading:
    fix: "Fix | None"
    reason: "str | None" = None          # why there is no fix
    ground: "float | None" = None        # height-map top under the fix, mesh metres
    ttc_y: "float | None" = None         # seconds to impact if HUD = mesh height
    ttc_m: "float | None" = None         # seconds until the path is within the clearance margin
    speed: "float | None" = None         # horizontal speed flown, m/s: the HUD's when given, else the fixes'
    fix_speed: "float | None" = None     # ADR 174 rev 3: the fixes' own, logged beside the HUD's
    # Design 020 way_out: each candidate's seconds to impact (None = clear for the way-out
    # horizon), and the best of them. Filled when the straight path meets the ground within
    # decide_s, or the 2 s warning fires; action() flies it in the `map` arm (ADR 174 rev 1).
    way_out: "dict | None" = None
    way_out_best: "str | None" = None
    # The altitude is 30 m or more below the ground under the fix: a fix off at a cliff
    # or a stale altitude, not a real state. Such a reading warns of nothing.
    inside_ground: bool = False
    # ADR 215: the altitude lies in an overhang's free gap, between its floor and its underside.
    under_overhang: bool = False

    def log_text(self, map_name: "str | None") -> str:
        if self.fix is None:
            return f"map={map_name} fix=none({self.reason})"
        f = self.fix

        def ttc(v):
            return "clear" if v is None else f"{v:.1f}s"
        speed = "n/a" if self.speed is None else f"{self.speed:.0f}"
        if self.speed is not None and self.fix_speed is not None and abs(self.fix_speed - self.speed) >= 1:
            speed += f"(fix {self.fix_speed:.0f})"
        text = (f"map={map_name} fix={f.x:.0f},{f.z:.0f} score={f.score:.2f}/{f.second:.2f} "
                f"ground={self.ground:.0f} speed={speed} ttc_y={ttc(self.ttc_y)} ttc_m={ttc(self.ttc_m)}")
        if self.way_out:
            outs = " ".join(f"{k}={ttc(v)}" for k, v in self.way_out.items())
            text += f" way_out={self.way_out_best} [{outs}]"
        if self.inside_ground:
            text += " inside_ground"
        if self.under_overhang:
            text += " under_overhang"
        return text


class _MapData:
    """One map's minimap texture (grey, float32) and height map: the top surface and, under an
    overhang, the free gap between its floor and its underside (ADR 215)."""

    def __init__(self, minimap_path: str, height_path: str, overhangs: bool = True):
        img = cv2.imread(minimap_path, cv2.IMREAD_GRAYSCALE)
        if img is None:
            raise FileNotFoundError(minimap_path)
        self.texture = img.astype(np.float32)
        hm = np.load(height_path)
        self.top = hm["top"].astype(np.float32)
        self.cell = float(hm["cell"])
        self.origin = float(hm["origin"])
        # ADR 215: NaN except under an overhang. A file built without the layers, or
        # `overhangs: false`, leaves every cell solid under its top, as before.
        has = overhangs and "floor" in hm.files and "ceil" in hm.files
        self.floor = hm["floor"].astype(np.float32) if has else None
        self.ceil = hm["ceil"].astype(np.float32) if has else None
        self._off_map = float(self.top.min())       # the water plane
        self._scaled: dict = {}

    def scaled(self, mpp: float, pad: int, blur_px: float = 0.0) -> np.ndarray:
        """The texture at `mpp` metres a pixel, blurred by `blur_px`, padded by `pad` so a fix can
        reach the edge."""
        key = (round(mpp, 3), pad, round(blur_px, 2))
        img = self._scaled.get(key)
        if img is None:
            side = max(1, int(round(_TEXTURE_SPAN_M / mpp)))
            small = cv2.resize(self.texture, (side, side), interpolation=cv2.INTER_AREA)
            if blur_px > 0:
                small = cv2.GaussianBlur(small, (0, 0), blur_px)
            img = cv2.copyMakeBorder(small, pad, pad, pad, pad, cv2.BORDER_CONSTANT,
                                     value=float(small.mean()))
            self._scaled[key] = img
        return img

    def ground(self, x: float, z: float) -> float:
        n = self.top.shape[0]
        i = int((z - self.origin) / self.cell)
        j = int((x - self.origin) / self.cell)
        if 0 <= i < n and 0 <= j < n:
            return float(self.top[i, j])
        return float(self.top.min())    # off the map: the water plane

    def _cell(self, x: float, z: float) -> "tuple[int, int] | None":
        n = self.top.shape[0]
        i = int((z - self.origin) / self.cell)
        j = int((x - self.origin) / self.cell)
        return (i, j) if 0 <= i < n and 0 <= j < n else None

    def gap(self, x: float, z: float) -> "tuple[float, float] | None":
        """ADR 215: an overhang's free gap at (x, z) as (floor, underside); None where there is none."""
        ij = self._cell(x, z) if self.ceil is not None else None
        if ij is None:
            return None
        c = float(self.ceil[ij])
        return None if c != c else (float(self.floor[ij]), c)

    def blocked(self, x: float, z: float, y: float, margin: float = 0.0) -> bool:
        """ADR 215: whether the band from y - margin to y + margin at (x, z) meets the ground. It
        does when it reaches under the top surface, unless it lies wholly in an overhang's free
        gap. Off the map, the water plane. With no margin, the point itself."""
        ij = self._cell(x, z)
        if ij is None:
            return y - margin < self._off_map
        if y - margin >= self.top[ij]:
            return False
        if self.ceil is not None:
            c = self.ceil[ij]
            if c == c:
                return y - margin < self.floor[ij] or y + margin > c
        return True

    def inside(self, x: float, z: float, y: float, tol: float = INSIDE_GROUND_M) -> bool:
        """Whether height y is `tol` or more under the top surface at (x, z) and outside an
        overhang's free gap: a fix off at a cliff or a stale altitude, not a real state
        (airspace.HeightMap.inside agrees). The gap has the tolerance at both ends (CR-020-01):
        a lagging fix or altitude puts a climb a few metres into the underside, as it puts a
        descent a few metres into the floor or the top, and none of them is a fault."""
        ij = self._cell(x, z)
        if ij is None:
            return y < self._off_map - tol
        if y >= self.top[ij] - tol:
            return False
        return not self.in_gap(x, z, y, tol)

    def in_gap(self, x: float, z: float, y: float, tol: float = INSIDE_GROUND_M) -> bool:
        """ADR 215: whether height y lies in an overhang's free gap at (x, z), `tol` either side
        of its floor and its underside (CR-020-01)."""
        gap = self.gap(x, z)
        return gap is not None and gap[0] - tol <= y <= gap[1] + tol


class TerrainService:
    """Shadow position fix and time to impact from the minimap (Design 020 Phase 4)."""

    def __init__(self, cfg: "dict | None" = None):
        cfg = cfg or {}

        def get(key):
            return cfg.get(key, _d(key))
        self.enabled = bool(get("enabled"))
        self._maps = dict(cfg.get("maps") or {})      # a MapOf: no single default
        self._mpp_ref = float(get("mpp_at_320px"))
        self._min_score = float(get("min_score"))
        self._min_gap = float(get("min_gap"))
        self._horizon = float(get("horizon_s"))
        self._spread = float(get("track_spread_deg"))
        self._max_fix_gap = float(get("max_fix_gap_s"))
        self._window_m = float(get("search_window_m"))
        self._blur_m = float(get("match_blur_m"))
        self._clearance = float(get("clearance_margin_m"))
        # ADR 174: a warning is ttc_y at or under warn_s; in the `map` arm, drawn per
        # round with probability trial_share, it starts the emergency climb.
        self._warn_s = float(get("warn_s"))
        self._way_out_h = float(get("way_out_horizon_s"))
        self._decide_s = float(get("decide_s"))
        self.turn_max_s = float(get("turn_max_s"))
        self.trial_share = float(get("trial_share"))
        # ADR 215: the collision test uses the overhang layer.
        self._overhangs = bool(get("overhangs"))
        self._rng = random.Random()
        self.arm: "str | None" = None
        self.rounds = 0
        self._loaded: dict = {}          # map name -> _MapData, or None when it failed
        self._last_fix: "Fix | None" = None
        self._last_map: "str | None" = None
        self._masks: dict = {}
        self._climb_at: "float | None" = None    # monotonic time action() last said "climb"
        # Design 020 Phase 7 (ADR 176): the chase's steer guard. The last fix with a
        # ground speed, kept for steer_check to carry forward between map ticks.
        sg = cfg.get("steer_guard") or {}

        def sget(key):
            return sg.get(key, _d("steer_guard." + key))
        self.steer_guard_enabled = bool(sget("enabled"))
        self._steer_pitch_deg_s = float(sget("pitch_deg_s"))
        self._steer_turn_deg_s = float(sget("turn_deg_s"))
        self._steer_decide_s = float(sget("decide_s"))
        self._steer_max_fix_age_s = float(sget("max_fix_age_s"))
        self._steer_state: "tuple[str, float, float, float, float, float] | None" = None
        # The map identified from the minimap when the lobby never named it (identify()).
        self._ident: "str | None" = None
        self._ident_votes: list = []
        self._ident_tries = 0
        # ADR 219: weak matches in a row on the map being read, and the map the minimap named in
        # place of the lobby's for this battle.
        self._reidentify_after = int(get("reidentify_after_weak"))
        self._weak_run = 0
        self._renamed: "str | None" = None
        # ADR 219: the maps identify() searches, loaded off the main loop (start_preload). Set
        # when the loads are in; the thread hands them over in _preloaded.
        self._preload: "threading.Event | None" = None
        self._preloaded: dict = {}

    def has_map(self, map_name: "str | None") -> bool:
        return map_name is not None and map_name in self._maps

    def map_for(self, named: "str | None", crop: np.ndarray, north_bearing: "float | None") -> "str | None":
        """The map to read this tick: the lobby's name; the one the minimap names when the lobby
        named none with data (Design 020, 2026-11-27); or, after `reidentify_after_weak` weak
        matches in a row on the lobby's map, the one the minimap names in its place (ADR 219).

        The game turns its map rotation over at :00 and :30. A round that starts across the
        turnover flies the new map under the lobby's old name: in December 48 of 1,417 rounds
        read weak all round, 34 of them among the 103 that started within a minute of the
        turnover, and each of the 46 with a round after it was named differently from that
        round (Anomaly 019). Once named, the map holds for the battle. A name sharing the lobby
        map's minimap texture is the lobby's map: identify cannot tell them apart, and the
        lobby's name is the more specific (Icebound Snow has its own height map). None when
        there is no map to read."""
        if self._renamed is not None:
            return self._renamed
        if not self.has_map(named):
            return self.identify(crop, north_bearing)
        if self._reidentify_after <= 0 or self._weak_run < self._reidentify_after:
            return named
        found = self.identify(crop, north_bearing, REIDENT_MAX_TRIES)
        if found is None or self._same_texture(found, named):
            return named
        logger.info("TERRAIN: the minimap shows %s, not the lobby's %s, after %d weak matches in a "
                    "row: the rest of the battle is read on %s (ADR 219)", found, named,
                    self._weak_run, found)
        self._renamed, self._weak_run = found, 0
        return found

    def _same_texture(self, a: str, b: str) -> bool:
        """Whether two map names read the same minimap texture: a lighting variant and its map, or
        Icebound and Icebound Snow, whose height maps differ."""
        ea, eb = self._maps.get(a) or {}, self._maps.get(b) or {}
        return ea.get("minimap") == eb.get("minimap")

    def new_round(self) -> "str | None":
        """ADR 174: draw this round's arm, `map` or `control`; None while the trial is off."""
        if not self.enabled or self.trial_share <= 0.0:
            self.arm = None
            return None
        self.arm = round_trial.draw(self._rng, self.trial_share, "map", "control")
        self.rounds += 1
        self._climb_at = None
        return self.arm

    def warns(self, reading: "TerrainReading | None") -> bool:
        """ADR 174: the path meets the ground within warn_s, with no margin."""
        return (reading is not None and not reading.inside_ground and reading.ttc_y is not None
                and reading.ttc_y <= self._warn_s)

    def flies(self) -> bool:
        """ADR 174: whether a warning starts the emergency climb this round."""
        return self.arm == "map"

    def _data(self, map_name: str) -> "_MapData | None":
        self._adopt_preload()
        if map_name not in self._loaded:
            self._loaded[map_name] = self._load(map_name)
        return self._loaded[map_name]

    def _load(self, map_name: str) -> "_MapData | None":
        """One map's data from disk, or None when it cannot be read. Touches no shared state, so
        the preload thread calls it too (ADR 219)."""
        entry = self._maps.get(map_name) or {}
        try:
            data = _MapData(str(entry.get("minimap")), str(entry.get("height")), self._overhangs)
        except Exception as exc:
            logger.warning("TERRAIN: no data for %s (%s); answering nothing on this map",
                           map_name, exc)
            return None
        logger.info("TERRAIN: loaded %s (%s)", map_name, os.path.dirname(str(entry.get("height"))))
        return data

    def _ident_names(self) -> list:
        """One map name for each texture identify() searches: lighting variants share theirs."""
        names, seen = [], set()
        for name, entry in self._maps.items():
            key = (entry.get("minimap"), entry.get("mpp_at_320px") or self._mpp_ref)
            if key not in seen:
                seen.add(key)
                names.append(name)
        return names

    def start_preload(self) -> "threading.Thread | None":
        """ADR 219: load the maps identify() searches on a background thread, so that its first
        try in a battle costs the searches and not the loads. On the main loop the first try took
        2.7 s on VEDA, nearly all of it decoding the seven textures, and peak memory rose 473 MB:
        a stall in the middle of a battle. Started with the session, the loads are in long before
        its first battle, and identify() spends no try until they are. Only while
        reidentify_after_weak is on, so that off nothing changes. A one-shot daemon thread that
        ends within seconds; the main loop alone writes the loaded maps, when it takes them over."""
        if not self.enabled or self._reidentify_after <= 0 or self._preload is not None:
            return None
        names = self._ident_names()
        if not names:
            return None
        done = threading.Event()
        self._preload = done

        def run() -> None:
            loaded: dict = {}
            t0 = time.monotonic()
            try:
                for name in names:
                    loaded[name] = self._load(name)
            finally:
                self._preloaded = loaded
                done.set()
            logger.info("TERRAIN: %d of %d maps loaded for identify in %.1f s, off the main loop "
                        "(ADR 219)", sum(d is not None for d in loaded.values()), len(names),
                        time.monotonic() - t0)

        thread = threading.Thread(target=run, name="terrain-preload", daemon=True)
        thread.start()
        return thread

    def _adopt_preload(self) -> None:
        """ADR 219: the background loads, once in, join the main loop's own; a map the main loop
        loaded meanwhile keeps its own copy."""
        if self._preload is not None and self._preload.is_set() and self._preloaded:
            for name, data in self._preloaded.items():
                self._loaded.setdefault(name, data)
            self._preloaded = {}

    def _mask(self, h: int, w: int):
        key = (h, w)
        m = self._masks.get(key)
        if m is None:
            cy, cx = (h - 1) / 2.0, (w - 1) / 2.0
            radius = min(h, w) / 2.0
            yy, xx = np.mgrid[:h, :w]
            r = np.hypot(xx - cx, yy - cy)
            ang = np.degrees(np.arctan2(xx - cx, -(yy - cy)))
            # inside the rim, outside the own icon, and not the view cone ahead
            m = ((r < 0.80 * radius) & (r > 0.12 * radius) & ~(np.abs(ang) < 22)).astype(np.float32)
            self._masks[key] = m
        return m

    def fix(self, map_name: str, crop: np.ndarray, north_bearing: float, now: float) -> "Fix | None":
        """Where the minimap's centre is on the map, or None when the match is weak or ambiguous."""
        prepared = self._prepare(map_name, crop, north_bearing)
        if prepared is None:
            return None
        tpl, msk, mpp, half, padded = prepared
        last = self._last_fix
        if last is not None and 0 < now - last.t <= self._max_fix_gap:
            # Near the last fix first: the aircraft cannot have gone far, and a
            # window is a fraction of the cost of the whole map.
            found = self._search(padded, tpl, msk, mpp, half, (last.x, last.z), self._window_m)
            if found is not None:
                return Fix(now, *found)
        found = self._search(padded, tpl, msk, mpp, half, None, None)
        return None if found is None else Fix(now, *found)

    def _prepare(self, map_name: str, crop: np.ndarray, north_bearing: float):
        """The crop turned north-up and masked, its scale, and the map's texture at that scale:
        (template, mask, metres a pixel, half-size, padded texture), or None."""
        data = self._data(map_name)
        if data is None or crop is None or crop.size == 0:
            return None
        g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).astype(np.float32) if crop.ndim == 3 else crop.astype(np.float32)
        h, w = g.shape
        cy, cx = (h - 1) / 2.0, (w - 1) / 2.0
        radius = min(h, w) / 2.0
        half = int(0.80 * radius) + 1
        if int(cy) - half < 0 or int(cx) - half < 0:
            return None
        turn = cv2.getRotationMatrix2D((cx, cy), north_bearing, 1.0)     # N to the top
        gr = cv2.warpAffine(g, turn, (w, h))
        mr = cv2.warpAffine(self._mask(h, w), turn, (w, h), flags=cv2.INTER_NEAREST)
        rows = slice(int(cy) - half, int(cy) + half)
        cols = slice(int(cx) - half, int(cx) + half)
        tpl, msk = gr[rows, cols], mr[rows, cols]
        if float(msk.sum()) < 100 or float(tpl[msk > 0].std()) < 1.0:
            return None
        # Design 020: some maps' minimaps are zoomed differently (Crucible about 21 m/px at 320).
        ref = (self._maps.get(map_name) or {}).get("mpp_at_320px") or self._mpp_ref
        mpp = float(ref) * _REFERENCE_CROP_PX / float(w)
        # Design 020: blur both sides by about 100 m. Stone Forest's minimap draws trees as
        # speckle its texture lacks: unblurred 0 of 55 recorded crops fixed, blurred 50 of 55
        # (99% of consecutive fixes agreeing); Crimson Canyon's margin rose 0.49 to 0.51.
        blur_px = self._blur_m / mpp
        if blur_px > 0:
            tpl = cv2.GaussianBlur(tpl, (0, 0), blur_px)
        padded = data.scaled(mpp, half, blur_px)
        return tpl, msk, mpp, half, padded

    def reset_identity(self) -> None:
        """A new battle: the map identified from the minimap is forgotten, with the map named in
        place of the lobby's and the run of weak matches (ADR 219)."""
        self._ident, self._ident_votes, self._ident_tries = None, [], 0
        self._renamed, self._weak_run = None, 0

    def identify(self, crop: np.ndarray, north_bearing: "float | None",
                 max_tries: "int | None" = None) -> "str | None":
        """The map the minimap shows, when the lobby never named it; None until two tries agree.

        A session started into a match already loading goes from GAME_UNKNOWN straight to battle
        and never reads the map: on 2026-11-27 at 06:27 a whole Icebound Snow round logged no
        TERRAIN line, the operator's manual flying in it included (Design 020). Each map's
        texture is searched whole once (lighting variants share theirs); the best must fix at
        min_score and min_gap and beat the next map by IDENT_MARGIN, and two tries in a row must
        agree. At most IDENT_MAX_TRIES tries a battle, so a map without data costs a few searches,
        not one every tick; `max_tries` sets another limit (ADR 219's REIDENT_MAX_TRIES)."""
        if self._ident is not None:
            return self._ident
        limit = IDENT_MAX_TRIES if max_tries is None else max_tries
        if self._ident_tries >= limit or crop is None or north_bearing is None:
            return None
        if self._preload is not None and not self._preload.is_set():
            return None          # ADR 219: the maps are still loading off the main loop; not a try
        self._ident_tries += 1
        # Naming the map needs no fine position: the search runs at IDENT_SCALE of the crop's
        # resolution, about 1/IDENT_SCALE**4 of the work. Full size cost 1.3 s a try on VEDA.
        small = cv2.resize(crop, None, fx=IDENT_SCALE, fy=IDENT_SCALE, interpolation=cv2.INTER_AREA)
        scores = []
        for name in self._ident_names():
            prepared = self._prepare(name, small, north_bearing)
            if prepared is None:
                continue
            tpl, msk, mpp, half, padded = prepared
            raw = self._search(padded, tpl, msk, mpp, half, None, None, gate=False)
            if raw is not None:
                scores.append((raw[2], raw[3], name))
        scores.sort(reverse=True)
        winner = None
        if scores:
            score, second, name = scores[0]
            runner = scores[1][0] if len(scores) > 1 else -1.0
            if (score >= self._min_score and score - second >= self._min_gap
                    and score - runner >= IDENT_MARGIN):
                winner = name
        self._ident_votes = (self._ident_votes + [winner])[-2:]
        if winner is not None and self._ident_votes == [winner, winner]:
            self._ident = winner
            logger.info("TERRAIN: identified %s from the minimap (score %.2f, next map %.2f; Design 020)",
                        winner, scores[0][0], scores[1][0] if len(scores) > 1 else float("nan"))
        return self._ident

    def _search(self, padded, tpl, msk, mpp, half, near, radius_m, gate: bool = True):
        """(x, z, score, second) of the best match, in the window around `near` or everywhere;
        None when it fails min_score or min_gap, unless `gate` is off."""
        r0 = c0 = 0
        img = padded
        if near is not None:
            n = padded.shape[0] - 2 * half                    # result positions = unpadded pixels
            u = int(round((near[0] + _TEXTURE_SPAN_M / 2) / mpp))
            v = int(round((_TEXTURE_SPAN_M / 2 - near[1]) / mpp))
            rad = int(round(radius_m / mpp))
            r0, r1 = max(0, v - rad), min(n - 1, v + rad)
            c0, c1 = max(0, u - rad), min(n - 1, u + rad)
            if r1 <= r0 or c1 <= c0:
                return None
            img = padded[r0:r1 + 2 * half + 1, c0:c1 + 2 * half + 1]
        res = cv2.matchTemplate(img, tpl, cv2.TM_CCOEFF_NORMED, mask=msk)
        res = np.nan_to_num(res, nan=-1.0, posinf=-1.0, neginf=-1.0)
        _, score, _, (px, py) = cv2.minMaxLoc(res)
        excl = max(1, int(round(1000.0 / mpp)))              # the best match more than 1 km away
        other = res.copy()
        other[max(0, py - excl):py + excl + 1, max(0, px - excl):px + excl + 1] = -1.0
        second = float(other.max()) if other.size else -1.0
        if gate and (score < self._min_score or score - second < self._min_gap):
            return None
        fx, fy = _subpixel(res, px, py)
        # padding is `half`, so the peak's index is the template centre's texture pixel
        fx, fy = fx + c0, fy + r0
        return (fx * mpp - _TEXTURE_SPAN_M / 2, _TEXTURE_SPAN_M / 2 - fy * mpp, float(score), second)

    def observe(self, map_name: "str | None", crop, north_bearing: "float | None",
                altitude: "float | None", altitude_rate: "float | None", now: float,
                hud_horizontal: "float | None" = None) -> "TerrainReading | None":
        """This tick's reading, or None when the service has nothing to say (off, or no data for the map).

        `hud_horizontal`: the horizontal speed from the HUD (speed times the cosine of the path angle),
        m/s, or None. ADR 174 revision 3: when given, the path is flown at it along the fixes' track. The
        fixes alone gave 1.5 times the HUD's speed or more on 11% of the 8,554 readings of 2026-11-08
        10:00 to 19:30: at 19:32:44 they gave 185 m/s while the aircraft climbed at +55 deg and 356 kph
        (57 m/s across the ground), and the map called a climb for a mountain it would not reach."""
        if not self.enabled or not self.has_map(map_name):
            return None
        if map_name != self._last_map:
            self._last_map, self._last_fix, self._steer_state = map_name, None, None
        if self._data(map_name) is None:
            return None
        if north_bearing is None:
            return TerrainReading(None, "no-compass")
        fix = self.fix(map_name, crop, north_bearing, now)
        if fix is None:
            self._weak_run += 1                       # ADR 219: map_for counts these
            return TerrainReading(None, "weak-match")
        self._weak_run = 0
        prev, self._last_fix = self._last_fix, fix
        data = self._data(map_name)
        ground = data.ground(fix.x, fix.z)
        if prev is None or not 0.2 <= fix.t - prev.t <= self._max_fix_gap or altitude is None:
            return TerrainReading(fix, ground=ground)
        dt = fix.t - prev.t
        vx, vz = (fix.x - prev.x) / dt, (fix.z - prev.z) / dt
        speed = fix_speed = math.hypot(vx, vz)
        hud = hud_horizontal if hud_horizontal is not None and 30.0 <= hud_horizontal <= 700.0 else None
        # A HUD misread (148 kph in a 900 kph dive) would fly the path too slowly and warn late,
        # so the HUD is taken only within a factor of the fixes: 0.31 at 19:32:44, while the
        # fixes' own spread is 0.83 to 1.55 (p10 to p90).
        if hud is not None and speed >= 30.0 and 0.25 <= hud / speed <= 2.0:
            # The fixes give the track; the HUD gives how fast it is flown.
            vx, vz, speed = vx * hud / speed, vz * hud / speed, hud
        elif not 30.0 <= speed <= 700.0:
            return TerrainReading(fix, ground=ground, speed=speed)
        rate = float(altitude_rate or 0.0)
        self._steer_state = (map_name, fix.t, fix.x, fix.z, vx, vz)
        ttc_y = self.time_to_impact(data, fix.x, fix.z, vx, vz, float(altitude), rate)
        ttc_m = self.time_to_impact(data, fix.x, fix.z, vx, vz, float(altitude), rate, self._clearance)
        if data.inside(fix.x, fix.z, float(altitude)):
            return TerrainReading(fix, ground=ground, speed=speed, ttc_y=ttc_y, ttc_m=ttc_m,
                                  inside_ground=True, fix_speed=fix_speed)
        under = data.in_gap(fix.x, fix.z, float(altitude))
        # Design 020: decide while there is room to. The way out is worked out whenever the
        # straight path meets the ground within decide_s (offline, 107 crashes: deciding at
        # 5 s found a clear way out for 62, at 2 s for 12), or the 2 s warning's spread does.
        hold = fly_candidate(data, fix.x, fix.z, vx, vz, float(altitude), rate, 0.0, 0.0, self._way_out_h)
        outs = best = None
        if (hold is not None and hold <= self._decide_s) or ttc_y is not None:
            outs, best = self.way_out(data, fix.x, fix.z, vx, vz, float(altitude), rate)
        return TerrainReading(fix, ground=ground, speed=speed, ttc_y=ttc_y, ttc_m=ttc_m,
                              way_out=outs, way_out_best=best, fix_speed=fix_speed,
                              under_overhang=under)

    def rock_under(self, map_name: str, x: float, z: float, altitude: "float | None") -> "float | None":
        """ADR 222: the rock under the aircraft at (x, z), in mesh metres: an overhang's gap floor
        when the altitude lies in its gap (with the gap's tolerance), else the top surface. Off
        the map, and in a cell with no surface (Crucible's opening), the water plane. None with
        no data for the map.

        None too when the altitude lies inside the rock: that fix is not a real state, and
        `warns()` and the way out ignore it. Its top reads above the aircraft, so every pull-out
        would bottom out under it. Over 13 logs, 2026-12-08 to 12-10, such fixes were 1.5% of
        the readings under the chase hold but 23% of those that met the rock floor."""
        data = self._data(map_name)
        if data is None:
            return None
        if altitude is not None and data.inside(x, z, float(altitude)):
            return None
        gap = data.gap(x, z)
        if gap is not None and altitude is not None and data.in_gap(x, z, float(altitude)):
            return gap[0]
        return data.ground(x, z)

    def steer_check(self, pitch: "str | None", roll: "str | None", altitude: "float | None",
                    altitude_rate: "float | None", now: float) -> "SteerVerdict | None":
        """Design 020 Phase 7 (ADR 176): project the chase's held pitch and roll through the
        height map from the last fix, carried forward along its track to `now`. None when the
        guard is off, no fix with a ground speed is recent enough, or the altitude is unknown.

        The chase steers at a target by screen error and never consulted the map: dives went from
        -15 to -90 deg inside one 1.5 s map reading, with the straight path reading clear 3 s
        before impact (Stone Forest 2026-11-08 18:52 and 22:22, Stormbreak 19:57 and 21:53). The
        projection runs on the chase's own tick, from the last fix and the HUD's altitude, so a
        command is judged before it is flown rather than after the next map tick."""
        if not self.steer_guard_enabled or self._steer_state is None or altitude is None:
            return None
        map_name, t, x, z, vx, vz = self._steer_state
        age = now - t
        if age < 0 or age > self._steer_max_fix_age_s:
            return None
        data = self._data(map_name)
        if data is None:
            return None
        x, z = x + vx * age, z + vz * age
        rate = float(altitude_rate or 0.0)
        push = -self._steer_pitch_deg_s if pitch == "down" else (
            self._steer_pitch_deg_s if pitch == "up" else 0.0)
        turn = -self._steer_turn_deg_s if roll == "left" else (
            self._steer_turn_deg_s if roll == "right" else 0.0)
        h = self._way_out_h

        def fly(turn_deg_s, pull_deg_s):
            return fly_candidate(data, x, z, vx, vz, float(altitude), rate, turn_deg_s, pull_deg_s, h,
                                 reaction_s=0.0)
        commanded = fly(turn, push)
        no_push = fly(turn, 0.0) if pitch == "down" else commanded
        other_roll = fly(-turn, push) if roll else commanded
        hold = fly(0.0, 0.0)

        def better(alt, than):
            return alt is None or (than is not None and alt > than + 1.0)
        hits = commanded is not None and commanded <= self._steer_decide_s
        withhold = bool(hits and pitch == "down" and better(no_push, commanded))
        flip = bool(hits and roll and better(other_roll, commanded))
        return SteerVerdict(pitch, roll, commanded, no_push, other_roll, hold, age, withhold, flip)

    def level_clear(self, altitude: "float | None", now: float, horizon_s: float,
                    max_fix_age_s: float = 2.0) -> "tuple[bool | None, str]":
        """ADR 204: whether the path flown level from the last fix, carried forward to `now`,
        stays clearance_margin_m above the ground for `horizon_s`, on the track and the
        track_spread_deg either side. (True, why) clear; (False, why) it meets the ground;
        (None, why) no evidence: no fix with a ground speed within `max_fix_age_s`, or no
        altitude.

        The ttc fields judge the path as flown, over horizon_s (3 s): a level-off decision
        needs the level path over longer, since the climb it replaces is what would have
        carried the aircraft over whatever lies ahead."""
        if altitude is None:
            return None, "no altitude"
        state = self._steer_state
        if state is None:
            return None, "no fix with a ground speed"
        map_name, t, x, z, vx, vz = state
        age = now - t
        if age < 0 or age > max_fix_age_s:
            return None, f"fix {age:.1f}s old"
        data = self._data(map_name)
        if data is None:
            return None, "no map data"
        x, z = x + vx * age, z + vz * age
        alt = float(altitude)
        gap = data.gap(x, z)
        # ADR 215: under an overhang the ground below is its floor. In the gap by the same
        # tolerance `inside` uses (CR-020-10): 10 m under the floor read as 1,300 m under the top.
        in_gap = data.in_gap(x, z, alt)
        ground = gap[0] if in_gap else data.ground(x, z)
        over = alt - ground
        if data.blocked(x, z, alt, self._clearance):
            if in_gap and alt + self._clearance > gap[1]:
                return False, (f"{gap[1] - alt:.0f} m under an overhang, inside the "
                               f"{self._clearance:.0f} m margin")
            return False, f"{over:.0f} m over the ground, under the {self._clearance:.0f} m margin"
        speed = math.hypot(vx, vz)
        track = math.atan2(vx, vz)
        steps = int(round(horizon_s / 0.1))
        for off in (-self._spread, 0.0, self._spread):
            th = track + math.radians(off)
            sx, sz = speed * math.sin(th), speed * math.cos(th)
            for k in range(1, steps + 1):
                s = k * 0.1
                if data.blocked(x + sx * s, z + sz * s, alt, self._clearance):
                    return False, (f"level path within {self._clearance:.0f} m of the ground "
                                   f"in {s:.1f}s ({off:+.0f} deg)")
        return True, (f"level path clear for {horizon_s:.0f}s, {over:.0f} m over the ground "
                      f"(fix {age:.1f}s old)")

    def ground_ahead(self, now: float, horizon_s: "float | None" = None,
                     max_fix_age_s: float = 2.0) -> "float | None":
        """CR-020-05: the highest top surface under the aircraft and along its track for
        `horizon_s` (`decide_s` when None), from the last fix with a ground speed carried forward
        to `now`. The ring descent never aims under it. None with no such fix within
        `max_fix_age_s`, or no map data. An overhang counts by its top, so no descent flies
        under one."""
        state = self._steer_state
        if state is None:
            return None
        map_name, t, x, z, vx, vz = state
        age = now - t
        if age < 0 or age > max_fix_age_s:
            return None
        data = self._data(map_name)
        if data is None:
            return None
        x, z = x + vx * age, z + vz * age
        steps = max(0, int(round((self._decide_s if horizon_s is None else horizon_s) / 0.1)))
        return max(data.ground(x + vx * k * 0.1, z + vz * k * 0.1) for k in range(steps + 1))

    def action(self, reading: "TerrainReading | None") -> "str | None":
        """ADR 174 revised: what to fly this tick in the `map` arm — "climb", "left", "right", or None.

        The best candidate when the straight path meets the ground within decide_s and a better
        one exists; the climb when nothing beats holding course and the 2 s warning fires; nothing
        when the straight path is clear (the warning's 15 deg spread alone does not fly), or the
        reading is inside the ground. A "climb" is remembered for `climb_wanted`."""
        act = self._decide(reading)
        if act == "climb":
            self._climb_at = time.monotonic()
        return act

    def climb_wanted(self, max_age_s: float = 2.0) -> bool:
        """ADR 174 revision 2: `action` said "climb" within `max_age_s`. The controller reads it so
        that a map climb is not refused for a path that is already climbing: 2026-11-08 17:30:51,
        climbing at +18 deg up the north-west canyon, the map saw the 1,061 m wall 2.9 s out, the
        climb was refused as "level or climbing", and the aircraft hit the wall 2.6 s later."""
        return self._climb_at is not None and time.monotonic() - self._climb_at <= max_age_s

    def _decide(self, reading: "TerrainReading | None") -> "str | None":
        if not self.flies():
            return None
        return self.map_act(reading)

    def map_act(self, reading: "TerrainReading | None") -> "str | None":
        """What the `map` arm flies for this reading, whichever arm the round drew (ADR 214 falls
        back to it, and starts its own choice wherever it would act)."""
        if reading is None or reading.inside_ground or not reading.way_out:
            return None
        return way_out_act(reading.way_out, reading.way_out_best, self.warns(reading))

    def note_act(self, act: "str | None") -> None:
        """ADR 214: an act chosen outside `action` (the known-air escape). A climb is remembered
        for `climb_wanted`, as `action` remembers its own."""
        if act == "climb":
            self._climb_at = time.monotonic()

    def escape_paths(self, altitude: "float | None", altitude_rate: "float | None", now: float,
                     max_fix_age_s: float = 2.0) -> "dict | None":
        """ADR 214: holding course and each way-out candidate, projected from the last fix with a
        ground speed carried forward to `now`: name -> (seconds to impact or None, rows s, x, z,
        height). None with no such fix within `max_fix_age_s`, no altitude or no map data."""
        start = projection_start(self, altitude, now, max_fix_age_s)
        if start is None:
            return None
        data, x, z, vx, vz = start
        rate = float(altitude_rate or 0.0)
        out = {"hold": fly_path(data, x, z, vx, vz, float(altitude), rate, 0.0, 0.0, self._way_out_h)}
        for name, turn, pull, level, react in WAY_OUT_CANDIDATES:
            out[name] = fly_path(data, x, z, vx, vz, float(altitude), rate, turn, pull, self._way_out_h,
                                 reaction_s=react, level_deg_s=level)
        return out

    def way_out(self, data: _MapData, x: float, z: float, vx: float, vz: float,
                height: float, climb_rate: float) -> "tuple[dict, str]":
        """Design 020: each candidate manoeuvre's seconds to impact over the way-out horizon (None =
        clear), and the best: clear, or else the latest impact; ties to the one that turns least."""
        outs = {"hold": fly_candidate(data, x, z, vx, vz, height, climb_rate, 0.0, 0.0, self._way_out_h)}
        for name, turn, pull, level, react in WAY_OUT_CANDIDATES:
            outs[name] = fly_candidate(data, x, z, vx, vz, height, climb_rate, turn, pull, self._way_out_h,
                                       reaction_s=react, level_deg_s=level)
        def merit(name):
            v = outs[name]
            return float("inf") if v is None else v
        best = max(outs, key=merit)                  # dict order keeps the least-turning first on ties
        return outs, best

    def time_to_impact(self, data: _MapData, x: float, z: float, vx: float, vz: float,
                       height: float, climb_rate: float, margin: float = 0.0) -> "float | None":
        """First time within the horizon that the straight or turned path, or the band `margin`
        either side of it (ADR 215: an overhang's underside as well as the ground), meets the
        ground; None if clear."""
        speed = math.hypot(vx, vz)
        track = math.atan2(vx, vz)
        best = None
        steps = int(round(self._horizon / 0.1))
        for off in (-self._spread, 0.0, self._spread):
            th = track + math.radians(off)
            sx, sz = speed * math.sin(th), speed * math.cos(th)
            for k in range(1, steps + 1):
                s = k * 0.1
                if data.blocked(x + sx * s, z + sz * s, height + climb_rate * s, margin):
                    best = s if best is None else min(best, s)
                    break
        return best


# Design 020 way_out: candidate manoeuvres as (turn deg/s, signed; pull deg/s of path angle;
# level deg/s, raising a dive toward level; reaction s before it takes hold). Measured
# 2026-11-08 over 19 flown terrain turns: the heading came round at a median of 10 deg/s
# (1 to 43), and 7 of 8 deaths after a turn the model had called clear (at 25 deg/s after
# 0.5 s) were crashes. So turns are modelled at 12 deg/s after a 1 s roll-in. Pull-outs
# reach about 22 deg/s (Research 020). A turn is flown as a bank and pull with the nose held
# up, so it also levels a dive: the 06:31:08 turn took the nose from -32 to +8 deg in about
# 3 s. Order breaks ties: the one that turns least first.
WAY_OUT_CANDIDATES = (
    ("climb", 0.0, 22.0, 0.0, 0.5),
    ("left", -12.0, 0.0, 13.0, 1.0),
    ("right", 12.0, 0.0, 13.0, 1.0),
    ("left+climb", -10.0, 15.0, 0.0, 1.0),
    ("right+climb", 10.0, 15.0, 0.0, 1.0),
)


# identify(): the best map's score must beat the next map's by this, and it is tried at most this
# many times a battle (each try searches every map's texture whole).
IDENT_MARGIN = 0.10
IDENT_MAX_TRIES = 6
IDENT_SCALE = 1.0 / 3.0
# ADR 219: the tries a battle when the lobby's map reads weak. On the black-box frames of
# 2026-12-09 04:03 and 04:04 (a blind round's last seconds before two deaths) the minimap named no
# map for up to 8 s at a time, and at the tick's spacing two agreeing tries came as late as the
# seventh and the eighth. A try costs about 25 ms once the maps are loaded (start_preload): forty
# cost about a second, and only in a battle with a run of weak matches.
REIDENT_MAX_TRIES = 40


def projection_start(svc: "TerrainService", altitude: "float | None", now: float, max_fix_age_s: float):
    """(map data, x, z, vx, vz) carried from the service's last fix to `now`, or None with no
    altitude, no fix within `max_fix_age_s` or no map data. Shared by `escape_paths` and
    `hold_path`, outside the class for the size ratchet (ADR 229)."""
    if altitude is None or svc._steer_state is None:
        return None
    map_name, t, x, z, vx, vz = svc._steer_state
    age = now - t
    if age < 0 or age > max_fix_age_s:
        return None
    data = svc._data(map_name)
    if data is None:
        return None
    return data, x + vx * age, z + vz * age, vx, vz


def hold_path(svc: "TerrainService", altitude: "float | None", altitude_rate: "float | None", now: float,
              max_fix_age_s: float = 2.0) -> "tuple[float | None, np.ndarray] | None":
    """ADR 242: `escape_paths`'s holding course alone, (seconds to impact or None, rows s, x, z,
    height), for the low-air shadow on every fix. None as `escape_paths`."""
    start = projection_start(svc, altitude, now, max_fix_age_s)
    if start is None:
        return None
    data, x, z, vx, vz = start
    return fly_path(data, x, z, vx, vz, float(altitude), float(altitude_rate or 0.0), 0.0, 0.0,
                    svc._way_out_h)


def _meets_ground(data):
    """The collision test for a height map: its gap-aware `blocked` (ADR 215), or the top surface
    alone for one with only `ground`. scripts/airspace-golden.py passes the airspace record's
    HeightMap, so the golden paths' way-out check keeps the top-only test."""
    blocked = getattr(data, "blocked", None)
    if blocked is not None:
        return blocked
    return lambda x, z, y: data.ground(x, z) > y


def fly_candidate(data: "_MapData", x: float, z: float, vx: float, vz: float, height: float,
                  climb_rate: float, turn_deg_s: float, pull_deg_s: float, horizon_s: float,
                  reaction_s: float = 0.5, max_path_deg: float = 50.0, step_s: float = 0.1,
                  level_deg_s: float = 0.0) -> "float | None":
    """Seconds until a manoeuvre, started after `reaction_s` on the current path, meets the ground;
    None if it stays clear for `horizon_s`. Speed is held. The pull raises the path angle to at
    most `max_path_deg`; `level_deg_s` raises a dive toward level and no further."""
    vh = math.hypot(vx, vz)
    speed = math.hypot(vh, climb_rate)
    path = math.atan2(climb_rate, vh)
    heading = math.atan2(vx, vz)
    meets = _meets_ground(data)
    for k in range(1, int(round(horizon_s / step_s)) + 1):
        s = k * step_s
        if s > reaction_s:
            heading += math.radians(turn_deg_s) * step_s
            if pull_deg_s:
                # A negative pull is the chase's nose-down (ADR 176); the path floors at vertical.
                path = max(min(path + math.radians(pull_deg_s) * step_s, math.radians(max_path_deg)),
                           -math.pi / 2)
            elif level_deg_s and path < 0:
                path = min(path + math.radians(level_deg_s) * step_s, 0.0)
        horiz = speed * math.cos(path) * step_s
        x += horiz * math.sin(heading)
        z += horiz * math.cos(heading)
        height += speed * math.sin(path) * step_s
        if meets(x, z, height):
            return round(s, 1)
    return None


def way_out_act(outs: "dict | None", best: "str | None", warns: bool) -> "str | None":
    """The map arm's act for a way-out table (ADR 174 revised): nothing while holding course is
    clear; else the best candidate's side, or the climb; when holding course is best, the climb
    only on the warning."""
    if not outs or outs.get("hold") is None:
        return None
    if best in ("left", "left+climb"):
        return "left"
    if best in ("right", "right+climb"):
        return "right"
    if best == "climb":
        return "climb"
    return "climb" if warns else None


def fly_path(data: "_MapData", x: float, z: float, vx: float, vz: float, height: float,
             climb_rate: float, turn_deg_s: float, pull_deg_s: float, horizon_s: float,
             reaction_s: float = 0.5, max_path_deg: float = 50.0, step_s: float = 0.1,
             level_deg_s: float = 0.0) -> "tuple[float | None, np.ndarray]":
    """`fly_candidate`'s manoeuvre with the points it passes (ADR 214): (seconds to impact or None,
    rows s, x, z, height up to the impact or the horizon). The same model step for step;
    tests/test_known_air.py checks the two agree."""
    vh = math.hypot(vx, vz)
    speed = math.hypot(vh, climb_rate)
    path = math.atan2(climb_rate, vh)
    heading = math.atan2(vx, vz)
    rows = []
    meets = _meets_ground(data)
    for k in range(1, int(round(horizon_s / step_s)) + 1):
        s = k * step_s
        if s > reaction_s:
            heading += math.radians(turn_deg_s) * step_s
            if pull_deg_s:
                path = max(min(path + math.radians(pull_deg_s) * step_s, math.radians(max_path_deg)),
                           -math.pi / 2)
            elif level_deg_s and path < 0:
                path = min(path + math.radians(level_deg_s) * step_s, 0.0)
        horiz = speed * math.cos(path) * step_s
        x += horiz * math.sin(heading)
        z += horiz * math.cos(heading)
        height += speed * math.sin(path) * step_s
        rows.append((round(s, 1), x, z, height))
        if meets(x, z, height):
            return round(s, 1), np.asarray(rows, dtype=np.float64)
    return None, np.asarray(rows, dtype=np.float64).reshape(-1, 4)


def _subpixel(res: np.ndarray, x: int, y: int) -> "tuple[float, float]":
    """The correlation peak refined by a parabola through it and its neighbours, per axis."""
    def offset(a, b, c):
        denom = a - 2.0 * b + c
        return 0.0 if denom >= 0 else 0.5 * (a - c) / denom
    dx = offset(res[y, x - 1], res[y, x], res[y, x + 1]) if 0 < x < res.shape[1] - 1 else 0.0
    dy = offset(res[y - 1, x], res[y, x], res[y + 1, x]) if 0 < y < res.shape[0] - 1 else 0.0
    return x + float(dx), y + float(dy)
