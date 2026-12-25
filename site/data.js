// The logged round and the air Wingman has flown, shared by the replay and the player.
// Both files come from scripts/site-replay.py.

export const ready = Promise.all([
  fetch('data/run.json').then(ok).then((r) => r.json()),
  fetch('data/air.bin').then(ok).then((r) => r.arrayBuffer()).then((b) => new Int16Array(b)),
]).then(([run, air]) => ({ run, air }));

function ok(response) {
  if (!response.ok) throw new Error(`${response.url}: ${response.status}`);
  return response;
}

export const clamp = (v, lo = 0, hi = 1) => Math.min(hi, Math.max(lo, v));
export const mix = (a, b, k) => a + (b - a) * k;
export const ease = (v) => { const k = clamp(v); return k * k * (3 - 2 * k); };
// 0 before a, 1 after b, eased between
export const ramp = (v, a, b) => ease((v - a) / (b - a));

// A track column read at time t, through a Catmull-Rom curve
export function along(track, name, t) {
  const v = track[name];
  const i = clamp(t / track.dt, 0, v.length - 1.0001);
  const n = Math.floor(i);
  const k = i - n;
  const a = v[Math.max(n - 1, 0)], b = v[n], c = v[n + 1], d = v[Math.min(n + 2, v.length - 1)];
  return b + 0.5 * k * (c - a + k * (2 * a - 5 * b + 4 * c - d + k * (3 * (b - c) + d - a)));
}

// The last entry of a [[time, …], …] series at or before t, or undefined
export function latest(series, t) {
  let lo = 0, hi = series.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (series[mid][0] <= t) lo = mid + 1; else hi = mid;
  }
  return series[lo - 1];
}

export const holding = (run, key, t) => run.keys.some(([k, a, b]) => k === key && a <= t && t < b);

// Aircraft shot down by time t. The popups Wingman reads name four of the five; the last
// one comes from the scoreboard at the end of the round.
const TALLY = [1, 3, 4];
export const downed = (run, t) => {
  const seen = run.popups.filter(([at]) => at <= t).length;
  return t >= run.round.seconds - 0.05 ? run.round.kills : seen ? TALLY[seen - 1] : 0;
};

export const clock = (t) => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, '0')}`;
export const metres = (v) => Math.round(v).toLocaleString('en-US');
