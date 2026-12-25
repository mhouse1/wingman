// The round played back from the log: where the jet was, what Wingman read, what it chose.
import { ready, along, latest, holding, downed, clock, metres, clamp, mix } from './data.js';

const INK = '#122040', SOFT = '#5f7690', BLUE = '#1f56a6', MAGENTA = '#b5125f', EARTH = '#8a5316', PAPER = '#fbfcfc';
const SCREEN = [1920, 1200], FOCAL = 1150;                     // the picture the log's pixels are measured on
const GOALS = {                                                // what the pursuit says it is flying at
  watch: ['Watching for a target', 'search'], search: ['Searching', 'search'], target: ['Chasing a target', 'chase'],
  none: ['Pulling out of the dive', 'pull'], resupply: ['Flying to the resupply ring', 'rearm'], climb_out: ['Climbing away, rearmed', 'rearm'],
};
const TONE = { search: '#a9bccb', chase: MAGENTA, pull: EARTH, rearm: BLUE };
const KEYS = [['i', 'nose up'], ['k', 'nose down'], ['j', 'roll left'], ['l', 'roll right'], [';', 'barrel roll'], ['e', 'afterburner'],
  ['d', 'airbrake'], ['f', 'missile'], ['g', 'next weapon'], ['a', 'gun'], [' ', 'flares']];

const el = (tag, props = {}, ...kids) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...kids);
  return node;
};

// A canvas that follows its box and the screen's pixel density
function surface(canvas, ratio, repaint) {
  const g = canvas.getContext('2d');
  const s = { g, w: 0, h: 0 };
  new ResizeObserver(() => {
    const w = canvas.clientWidth, dpr = Math.min(devicePixelRatio, 2.5);
    s.w = w;
    s.h = ratio ? w / ratio : canvas.clientHeight;
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(s.h * dpr);
    if (ratio) canvas.style.height = `${s.h}px`;
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    s.back = null;
    repaint();
  }).observe(canvas);
  return s;
}
const say = (g, text, x, y, { size = 14, color = INK, weight = 700, align = 'left', base = 'middle', halo } = {}) => {
  g.font = `${weight} ${size}px B612, sans-serif`;
  g.textAlign = align;
  g.textBaseline = base;
  if (halo) { g.lineWidth = 4; g.lineJoin = 'round'; g.strokeStyle = halo; g.strokeText(text, x, y); }
  g.fillStyle = color;
  g.fillText(text, x, y);
};
const corners = (g, x, y, r, color, width) => {
  g.beginPath();
  for (const [a, b] of [[-1, -1], [1, -1], [1, 1], [-1, 1]]) { g.moveTo(x + a * r, y + b * r * 0.4); g.lineTo(x + a * r, y + b * r); g.lineTo(x + a * r * 0.4, y + b * r); }
  g.strokeStyle = color;
  g.lineWidth = width;
  g.stroke();
};

export async function start(root) {
  const { run, air } = await ready;
  const T = run.track, END = run.round.seconds;
  const mapCanvas = el('canvas'), screenCanvas = el('canvas'), lineCanvas = el('canvas');
  const marks = el('span', { className: 'marks' }, ...Array.from({ length: run.round.kills }, () => el('i')));
  const score = el('p', { className: 'under' }, el('span', { className: 'tally' }, 'Shot down ', marks),
    el('span', { className: 'note', textContent: 'Each box is a region Wingman reads. It fills when a new value comes in.' }));
  const goal = el('p', { className: 'goal' }), lines = el('ol', { className: 'lines' });
  const caps = KEYS.map(([key, name]) => {
    const cap = el('li', {}, el('kbd', { textContent: key === ' ' ? 'space' : key }), el('span', { textContent: name }));
    return { key, cap };
  });
  const play = el('button', { type: 'button', className: 'play' });
  const seek = el('input', { type: 'range', min: 0, max: END, step: 0.1, value: 0 });
  seek.setAttribute('aria-label', 'Time in the round');
  const time = el('span', { className: 'time' });
  const rate = el('button', { type: 'button', className: 'rate' });
  const pane = (name, title, ...kids) => {
    const box = el('section', { className: `pane ${name}` }, el('h3', { textContent: title }), ...kids);
    box.setAttribute('aria-label', title);
    return box;
  };
  mapCanvas.setAttribute('role', 'img');
  mapCanvas.setAttribute('aria-label', 'Map of the arena from above, with the flight so far.');
  screenCanvas.setAttribute('role', 'img');
  screenCanvas.setAttribute('aria-label', 'Outline of the game screen, with the regions Wingman reads and what it last read in each.');
  lineCanvas.setAttribute('aria-hidden', 'true');
  const legend = el('p', { className: 'legend' }, ...[['chase', 'chasing'], ['rearm', 'rearming'], ['pull', 'pulling out'], ['search', 'searching']]
    .flatMap(([k, text]) => { const i = el('i'); i.style.background = TONE[k]; return [el('span', {}, i, text)]; }), el('span', { textContent: 'The line is height.' }));
  root.replaceChildren(
    pane('map', 'Where it is', mapCanvas), pane('screen', 'What it reads', screenCanvas, score),
    pane('why', 'What it decides', goal, el('ul', { className: 'caps' }, ...caps.map((c) => c.cap)), lines),
    el('div', { className: 'transport' }, play, el('div', { className: 'line' }, lineCanvas, seek), time, rate), legend);
  root.classList.add('ready');

  let t = 0, playing = false, speed = 4, seen = false, before = 0, shownLine = -1;
  const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;

  /* the map, north up */
  const VIEW = { x0: -3300, x1: 3500, z0: -6250, z1: 3650 };
  const map = surface(mapCanvas, (VIEW.x1 - VIEW.x0) / (VIEW.z1 - VIEW.z0), () => draw());
  const at = (x, z) => [(x - VIEW.x0) / (VIEW.x1 - VIEW.x0) * map.w, (VIEW.z1 - z) / (VIEW.z1 - VIEW.z0) * map.h];
  function mapBack() {
    const c = document.createElement('canvas'), d = mapCanvas.width / map.w, g = c.getContext('2d');
    c.width = mapCanvas.width;
    c.height = mapCanvas.height;
    g.scale(d, d);
    g.fillStyle = '#d7e6ee';
    g.fillRect(0, 0, map.w, map.h);
    g.strokeStyle = '#a9c4d4';
    g.lineWidth = 1;
    g.beginPath();
    for (let k = -8; k <= 8; k++) {
      const [x] = at(k * 1000, 0), [, y] = at(0, k * 1000);
      g.moveTo(x, 0); g.lineTo(x, map.h);
      g.moveTo(0, y); g.lineTo(map.w, y);
    }
    g.stroke();
    g.fillStyle = '#2a5b956b';
    for (let i = 0; i < air.length; i += 6) { const [x, y] = at(air[i], air[i + 1]); g.fillRect(x, y, 1, 1); }
    g.beginPath();
    for (let i = 0; i < T.x.length; i++) g[i ? 'lineTo' : 'moveTo'](...at(T.x[i], T.z[i]));
    g.strokeStyle = '#b5125f40';
    g.lineWidth = 1.5;
    g.stroke();
    const km = map.w * 1000 / (VIEW.x1 - VIEW.x0);
    g.strokeStyle = INK;
    g.lineWidth = 2;
    g.beginPath();
    g.moveTo(16, map.h - 18); g.lineTo(16 + km, map.h - 18);
    g.moveTo(16, map.h - 23); g.lineTo(16, map.h - 13);
    g.moveTo(16 + km, map.h - 23); g.lineTo(16 + km, map.h - 13);
    g.stroke();
    say(g, '1 km', 16 + km + 9, map.h - 18, { halo: '#d7e6ee' });
    say(g, 'N', map.w - 22, 44, { size: 16, align: 'center' });
    g.beginPath();
    g.moveTo(map.w - 22, 12); g.lineTo(map.w - 16, 30); g.lineTo(map.w - 28, 30);
    g.fillStyle = INK;
    g.fill();
    return c;
  }
  const heading = (s) => Math.atan2(along(T, 'x', s + 0.5) - along(T, 'x', s - 0.5), along(T, 'z', s + 0.5) - along(T, 'z', s - 0.5));

  function drawMap() {
    const { g } = map;
    map.back ??= mapBack();
    g.drawImage(map.back, 0, 0, map.w, map.h);
    const [rx, ry] = at(run.passes[0][1], run.passes[0][2]);
    g.beginPath();
    g.arc(rx, ry, 9, 0, 7);
    g.strokeStyle = BLUE;
    g.lineWidth = 3;
    g.stroke();
    say(g, 'resupply', rx + 15, ry, { color: BLUE, halo: '#d7e6ee' });
    g.beginPath();
    for (let s = 0; s <= t; s += T.dt) g[s ? 'lineTo' : 'moveTo'](...at(along(T, 'x', s), along(T, 'z', s)));
    const x = along(T, 'x', t), z = along(T, 'z', t), [jx, jy] = at(x, z);
    g.lineTo(jx, jy);
    g.strokeStyle = MAGENTA;
    g.lineWidth = 2.6;
    g.lineJoin = 'round';
    g.stroke();
    const aim = latest(run.targets, t);
    if (aim?.[3] && t - aim[0] < 0.8) {
      const [tx, ty] = at(aim[4], aim[5]);
      g.setLineDash([5, 4]);
      g.beginPath();
      g.moveTo(jx, jy); g.lineTo(tx, ty);
      g.strokeStyle = BLUE;
      g.lineWidth = 1.6;
      g.stroke();
      g.setLineDash([]);
      corners(g, tx, ty, 9, BLUE, 2.4);
    }
    g.save();
    g.translate(jx, jy);
    g.rotate(heading(t));
    g.beginPath();
    [[0, -17], [3.4, -4], [12, 7], [12, 10], [3.4, 8], [3, 12], [-3, 12], [-3.4, 8], [-12, 10], [-12, 7], [-3.4, -4]].forEach(([a, b], i) => g[i ? 'lineTo' : 'moveTo'](a, b));
    g.closePath();
    g.fillStyle = '#fff';
    g.strokeStyle = INK;
    g.lineWidth = 2;
    g.fill();
    g.stroke();
    g.restore();
  }

  /* the screen: the regions are the real ones from the settings file */
  const screen = surface(screenCanvas, SCREEN[0] / SCREEN[1], () => draw());
  function drawScreen() {
    const { g, w, h } = screen, k = w / SCREEN[0], small = w < 560, size = small ? 12.5 : 15;
    const fresh = (series) => { const r = latest(series, t); return r && t - r[0] < 0.4; };
    const rise = Math.atan2(along(T, 'alt', t + 0.5) - along(T, 'alt', t - 0.5), Math.hypot(along(T, 'x', t + 0.5) - along(T, 'x', t - 0.5), along(T, 'z', t + 0.5) - along(T, 'z', t - 0.5)));
    const horizon = clamp(h / 2 + Math.tan(clamp(rise, -1.2, 1.2)) * FOCAL * k, -4, h + 4);
    g.fillStyle = '#f3f7f8';
    g.fillRect(0, 0, w, h);
    g.fillStyle = '#d3e2ea';
    g.fillRect(0, horizon, w, h - horizon);
    g.fillStyle = '#8fa9bb';
    g.fillRect(0, horizon - 0.5, w, 1);

    const box = (name, live) => {
      const [a, b, c, d] = run.crops[name], x = a * w, y = b * h, bw = (c - a) * w, bh = (d - b) * h;
      g.fillStyle = live ? '#1f56a63d' : '#ffffff8c';
      g.fillRect(x, y, bw, bh);
      g.strokeStyle = BLUE;
      g.lineWidth = 1.3;
      g.strokeRect(x, y, bw, bh);
      return { x, y, w: bw, h: bh, cx: x + bw / 2, cy: y + bh / 2 };
    };
    const [a, b, c, d] = run.crops.TERRAIN_FORWARD;
    g.setLineDash([4, 5]);
    g.strokeStyle = '#1f56a68c';
    g.lineWidth = 1;
    g.strokeRect(a * w, b * h, (c - a) * w, (d - b) * h);
    g.setLineDash([]);
    if (!small) say(g, 'terrain ahead', a * w + 8, b * h + 14, { size: 13, color: BLUE, weight: 400 });

    box('GUN_HEAT', holding(run, 'a', t));
    box('SPECIAL_WEAPON');
    const flight = box('ALTITUDE_SPEED', fresh(run.read.spd) || fresh(run.read.alt));
    say(g, `${metres(latest(run.read.spd, Math.max(t, 1.2))[1])} km/h`, flight.x - 7, flight.y + (small ? 7 : 6), { size, align: 'right' });
    say(g, `${metres(latest(run.read.alt, Math.max(t, 1.2))[1])} m`, flight.x - 7, flight.y + (small ? 21 : 25), { size, align: 'right' });
    const fuel = box('FUEL_100', fresh(run.read.fuel));
    say(g, `${latest(run.read.fuel, Math.max(t, 0.8))[1]}% fuel`, fuel.x + fuel.w + 7, fuel.cy, { size });
    const missiles = box('AMMO_MISSILE', fresh(run.read.missiles)), n = latest(run.read.missiles, Math.max(t, 0.8))[1];
    say(g, `${n} missile${n === 1 ? '' : 's'}`, missiles.x - 7, missiles.cy, { size, align: 'right' });
    const flares = box('AMMO_FLARES');
    if (!small) say(g, '4 flares', flares.x - 7, flares.cy, { size, align: 'right' });
    const weapon = box('WEAPON_NAME', fresh(run.read.weapon));
    if (!small) say(g, latest(run.read.weapon, t)?.[1] ?? '', weapon.x + weapon.w - 6, weapon.cy + 0.5, { size: 14, align: 'right' });
    const health = box('HEALTH');
    if (!small) say(g, '215 health', health.x - 7, health.cy, { size, align: 'right' });
    const warn = box('incoming');
    if (holding(run, ';', t)) {
      const big = small ? 12.5 : 16, wide = small ? 112 : 142;
      g.fillStyle = INK;
      g.fillRect(warn.cx - wide / 2, warn.cy - big * 0.85, wide, big * 1.7);
      say(g, 'LOCK WARNING', warn.cx, warn.cy + 0.5, { size: big, color: '#fff', align: 'center' });
    } else if (!small) say(g, 'warnings', warn.cx, warn.cy, { size: 13, color: BLUE, weight: 400, align: 'center' });

    // The minimap turns with the jet; the fix below it is where Wingman places itself
    const mini = box('MINIMAP', latest(T.fixes, t) && t - latest(T.fixes, t)[0] < 0.4), r = Math.min(mini.w, mini.h) / 2 - 5, turn = -heading(t);
    g.beginPath();
    g.arc(mini.cx, mini.cy, r, 0, 7);
    g.fillStyle = '#e6eef2';
    g.fill();
    g.strokeStyle = SOFT;
    g.lineWidth = 1.5;
    g.stroke();
    say(g, 'N', mini.cx + Math.sin(turn) * (r - 10), mini.cy - Math.cos(turn) * (r - 10), { size: small ? 13 : 14, align: 'center' });
    g.beginPath();
    g.moveTo(mini.cx, mini.cy - 7); g.lineTo(mini.cx + 5, mini.cy + 6); g.lineTo(mini.cx - 5, mini.cy + 6);
    g.fillStyle = INK;
    g.fill();
    const fix = latest(T.fixes, t);
    if (fix && !small) {
      const km = (v, plus, minus) => `${(Math.abs(v) / 1000).toFixed(1)} km ${v < 0 ? minus : plus}`;
      say(g, `${km(fix[2], 'north', 'south')}, ${km(fix[1], 'east', 'west')}`, mini.x + mini.w, mini.y + mini.h + 14, { size: 13, align: 'right' });
    }

    g.strokeStyle = INK;
    g.lineWidth = 1.5;
    g.beginPath();
    g.moveTo(w / 2 - 9, h / 2); g.lineTo(w / 2 + 9, h / 2);
    g.moveTo(w / 2, h / 2 - 9); g.lineTo(w / 2, h / 2 + 9);
    g.stroke();
    const ring = latest(run.ring, t);
    if (ring && t - ring[0] < 0.7) {
      g.beginPath();
      g.arc(ring[1] * k, ring[2] * k, small ? 8 : 13, 0, 7);
      g.strokeStyle = BLUE;
      g.lineWidth = 3;
      g.stroke();
      say(g, 'resupply', ring[1] * k + (small ? 12 : 20), ring[2] * k, { size, color: BLUE, halo: '#e6eef2' });
    }
    const aim = latest(run.targets, t);
    if (aim && t - aim[0] < 0.8) {
      const x = aim[1] * k, y = clamp(aim[2] * k, 10, h - 10);
      corners(g, x, y, small ? 9 : 16, MAGENTA, small ? 2 : 3);
      if (aim[3]) say(g, `${aim[3].toFixed(1)} km`, x + (small ? 13 : 23), y, { size, halo: '#e6eef2' });
    }
  }

  /* the time line: height, coloured by what it is doing */
  const line = surface(lineCanvas, 0, () => draw());
  const PADX = 9;                      // half the slider's thumb, so the marker and the thumb agree
  function drawLine() {
    const { g, w, h } = line, x = (s) => PADX + s / END * (w - 2 * PADX), y = (m) => h - 14 - m / 4300 * (h - 26);
    g.clearRect(0, 0, w, h);
    for (const [name, a, b] of run.goals) {
      const tone = TONE[GOALS[name][1]];
      g.fillStyle = tone;
      g.fillRect(x(a), h - 8, Math.max(1, x(b) - x(a) - 1), 8);
      if (GOALS[name][1] === 'search') continue;
      g.globalAlpha = 0.12;
      g.fillRect(x(a), 0, x(b) - x(a), h - 10);
      g.globalAlpha = 1;
    }
    for (const [from, to, color, width] of [[0, END, '#8ba0b3', 1.5], [0, t, INK, 2.4]]) {
      g.beginPath();
      for (let s = from; s <= to; s += T.dt) g[s ? 'lineTo' : 'moveTo'](x(s), y(along(T, 'alt', s)));
      g.strokeStyle = color;
      g.lineWidth = width;
      g.lineJoin = 'round';
      g.stroke();
    }
    g.fillStyle = INK;
    g.fillRect(x(t) - 1, 0, 2, h);
    g.beginPath();
    g.arc(x(t), y(along(T, 'alt', t)), 6, 0, 7);
    g.fillStyle = MAGENTA;
    g.fill();
    g.strokeStyle = PAPER;
    g.lineWidth = 2;
    g.stroke();
  }

  function drawWords() {
    const now = run.goals.find(([, a, b]) => a <= t && t < b) ?? run.goals.at(-1);
    const [text, kind] = GOALS[now[0]], aim = latest(run.targets, t);
    const words = now[0] === 'target' && aim?.[3] ? `${text}, ${aim[3].toFixed(1)} km away` : text;
    if (goal.textContent !== words) goal.textContent = words;
    goal.style.setProperty('--tone', TONE[kind]);
    for (const { key, cap } of caps) cap.classList.toggle('down', holding(run, key, t));
    const upto = run.log.filter(([s]) => s <= t).length;
    if (upto !== shownLine) {
      shownLine = upto;
      lines.replaceChildren(...run.log.slice(Math.max(0, upto - 5), upto).map(([s, , message]) =>
        el('li', {}, el('time', { textContent: clock(s) }), el('span', { textContent: message }))));
    }
    const won = downed(run, t);
    [...marks.children].forEach((m, i) => m.classList.toggle('full', i < won));
    time.textContent = `${clock(t)} / ${clock(END)}`;
    seek.setAttribute('aria-valuetext', `${clock(t)}, ${words}, ${won} shot down`);
  }

  function draw() {
    if (map.w) drawMap();
    if (screen.w) drawScreen();
    if (line.w) drawLine();
    drawWords();
  }
  function go(to) {
    t = clamp(to, 0, END);
    seek.value = t;
    draw();
  }
  function set(on) {
    playing = on;
    play.textContent = on ? 'Pause' : t >= END ? 'Replay' : 'Play';
    before = performance.now();
    if (on) requestAnimationFrame(tick);
  }
  function tick(now) {
    if (!playing) return;
    if (seen && !document.hidden) go(t + Math.min(0.1, (now - before) / 1000) * speed);
    before = now;
    if (t >= END) set(false);
    else requestAnimationFrame(tick);
  }
  const pace = () => { rate.textContent = `Speed ${speed}×`; rate.setAttribute('aria-label', `Speed: ${speed} times. Change`); };
  play.addEventListener('click', () => { if (t >= END) go(0); set(!playing); });
  rate.addEventListener('click', () => { speed = { 1: 4, 4: 10, 10: 1 }[speed]; pace(); });
  seek.addEventListener('input', () => go(+seek.value));
  for (const moment of document.querySelectorAll('[data-moment]')) {
    const button = el('button', { type: 'button' }, ...moment.childNodes);
    button.addEventListener('click', () => { go(+moment.dataset.moment); if (!playing && !calm) set(true); });
    moment.replaceChildren(button);
  }

  let touched = false;
  root.addEventListener('pointerdown', () => { touched = true; });
  new IntersectionObserver(([e]) => {
    seen = e.isIntersecting;
    if (seen && !touched && !calm && !playing && t === 0) set(true);     // plays by itself once in view, silent and pausable
  }, { threshold: 0.35 }).observe(root);
  pace();
  set(false);
  await document.fonts.load('700 15px B612').catch(() => {});
  go(calm ? 85.7 : 0);
}
