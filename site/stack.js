// "What it is made of": the software as five sheets that rise off the jet it flies.
import * as THREE from 'three';
import { clamp, mix, ease, ramp } from './data.js';

const WIDE = 12.4, DEEP = 7.75, GAP = 4.85, LIFT = 3.7;     // sheet size and spacing, in units
const PX = 1600, PY = 1000;                                // sheet artwork, in pixels
const INK = '#122040', SOFT = '#7d93ab', BLUE = '#1f56a6', MAGENTA = '#b5125f', PAPER = '#fbfcfc', WASH = '#e4edf2';
const CAMERA = { az: 212, el: 24.5, d: 52.5 };

function sheet(paint) {
  const c = document.createElement('canvas');
  c.width = PX;
  c.height = PY;
  const g = c.getContext('2d');
  g.fillStyle = PAPER;
  g.fillRect(0, 0, PX, PY);
  g.lineJoin = g.lineCap = 'round';
  g.textAlign = 'center';
  g.textBaseline = 'middle';
  paint(g);
  const map = new THREE.CanvasTexture(c);
  map.colorSpace = THREE.SRGBColorSpace;
  map.anisotropy = 16;
  return map;
}
const type = (g, text, x, y, size, color = INK, weight = 'bold', face = 'B612') => {
  g.font = `${weight} ${size}px ${face}, sans-serif`;
  g.fillStyle = color;
  g.fillText(text, x, y);
};
const block = (g, x, y, w, h, fill, line, width = 5, r = 14) => {
  g.beginPath();
  g.roundRect(x, y, w, h, r);
  if (fill) { g.fillStyle = fill; g.fill(); }
  if (line) { g.strokeStyle = line; g.lineWidth = width; g.stroke(); }
};
const wire = (g, points, color = SOFT, width = 5) => {
  g.beginPath();
  points.forEach(([x, y], i) => (i ? g.lineTo(x, y) : g.moveTo(x, y)));
  g.strokeStyle = color;
  g.lineWidth = width;
  g.stroke();
};

/* the five drawings */

const screen = (crops) => sheet((g) => {
  g.fillStyle = WASH;
  g.fillRect(0, 560, PX, PY - 560);
  wire(g, [[0, 560], [PX, 560]], SOFT, 4);
  const at = (name) => { const [a, b, c, d] = crops[name]; return [a * PX, b * PY, (c - a) * PX, (d - b) * PY]; };
  for (const name of Object.keys(crops)) block(g, ...at(name), null, BLUE, 9, 6);
  const [mx, my, mw, mh] = at('MINIMAP');
  g.beginPath();
  g.ellipse(mx + mw / 2, my + mh / 2, mw / 2 - 12, mh / 2 - 12, 0, 0, 7);
  g.strokeStyle = SOFT;
  g.lineWidth = 5;
  g.stroke();
  wire(g, [[mx + mw / 2, my + mh / 2 - 26], [mx + mw / 2 + 20, my + mh / 2 + 22], [mx + mw / 2 - 20, my + mh / 2 + 22], [mx + mw / 2, my + mh / 2 - 26]], INK, 7);
  wire(g, [[770, 500], [830, 500]], INK, 6);
  wire(g, [[800, 470], [800, 530]], INK, 6);
  const x = 905, y = 388, s = 46;
  for (const [a, b] of [[-1, -1], [1, -1], [1, 1], [-1, 1]]) wire(g, [[x + a * s, y + b * s * 0.45], [x + a * s, y + b * s], [x + a * s * 0.45, y + b * s]], MAGENTA, 15);
  type(g, '1,123', 400, 655, 70, INK);
});

const readers = () => sheet((g) => {
  for (let i = 0; i < 13; i++) {
    const [x, y] = seat(i);
    wire(g, [[x, y], [x, 860]], SOFT, 5);
  }
  block(g, 120, 842, PX - 240, 74, WASH, INK, 5, 10);
  for (let i = 1; i < 13; i++) wire(g, [[120 + i * (PX - 240) / 13, 842], [120 + i * (PX - 240) / 13, 916]], INK, 4);
});
const seat = (i) => [120 + (i + 0.5) * (PX - 240) / 13, i % 2 ? 560 : 260];

const NODES = {
  unknown: [250, 180, 'Unknown'], lobby: [250, 500, 'Lobby'], waiting: [250, 820, 'Waiting'], starting: [690, 820, 'Starting'],
  stalled: [690, 500, 'Stalled'], battle: [1130, 820, 'Battle'], pursuit: [1130, 500, 'Pursuit'], manual: [1440, 660, 'Manual'], end: [900, 180, 'Round end'],
};
const EDGES = [['unknown', 'lobby'], ['lobby', 'waiting'], ['waiting', 'starting'], ['starting', 'battle'], ['starting', 'stalled'], ['stalled', 'lobby'],
  ['battle', 'pursuit'], ['battle', 'manual'], ['pursuit', 'manual'], ['pursuit', 'end'], ['end', 'lobby'], ['end', 'unknown']];
const machine = () => sheet((g) => {
  for (const [a, b] of EDGES) wire(g, [NODES[a], NODES[b]], SOFT, 6);
  for (const [name, [x, y, label]] of Object.entries(NODES)) {
    const on = name === 'pursuit';
    g.font = 'bold 54px B612, sans-serif';
    const w = g.measureText(label).width + 76;
    block(g, x - w / 2, y - 56, w, 112, on ? MAGENTA : PAPER, on ? MAGENTA : INK, 6, 56);
    type(g, label, x, y + 4, 54, on ? '#fff' : INK);
  }
});

const TACTICS = ['Idle', 'Respawn', 'Eject', 'Evade', 'Terrain', 'Boundary', 'Damage', 'Disengage', 'Climb', 'Engage', 'Regroup', 'Support'];
const tree = () => sheet((g) => {
  block(g, 640, 90, 320, 116, INK, INK, 6, 14);
  type(g, 'First that fits', 800, 150, 40, '#fff');
  wire(g, [[800, 206], [800, 290]], INK, 7);
  wire(g, [[190, 290], [1410, 290]], INK, 7);
  TACTICS.forEach((name, i) => {
    const col = i % 6, row = i < 6 ? 0 : 1, x = 190 + col * 244, y = row ? 720 : 430, on = name === 'Climb';
    if (!row) wire(g, [[x, 290], [x, y - 62]], INK, 7);
    else wire(g, [[x, y - 228], [x, y - 62]], SOFT, 5);
    block(g, x - 110, y - 62, 220, 124, on ? MAGENTA : PAPER, on ? MAGENTA : INK, 6, 14);
    type(g, name, x, y + 3, 40, on ? '#fff' : INK);
  });
});

const ROWS = ['QWERTYUIOP', 'ASDFGHJKL;', 'ZXCVBNM,./'];
const USED = 'QWEADFGIJKL;';
const keyAt = (row, col) => [205 + row * 36 + col * 124, 190 + row * 172];
const keys = () => sheet((g) => {
  ROWS.forEach((row, r) => [...row].forEach((_, i) => { const [x, y] = keyAt(r, i); block(g, x - 52, y - 72, 104, 144, null, SOFT, 5, 14); }));
  block(g, 480, 730, 640, 140, null, SOFT, 5, 14);
});
const legend = (text) => sheet((g) => type(g, text, PX / 2, PY / 2, 620));

export function makeStack(run, { ink, strokes }) {
  const group = new THREE.Group();
  const paperInk = ink(INK, 1.5), side = new THREE.MeshLambertMaterial({ color: '#dfe9ee' });
  const flat = (x, y) => [(x / PX - 0.5) * WIDE, (y / PY - 0.5) * DEEP];
  const solid = (w, h, d, top, parent, x, y) => {
    const geometry = new THREE.BoxGeometry(w, h, d);
    const cover = top.isTexture ? new THREE.MeshBasicMaterial({ map: top }) : new THREE.MeshLambertMaterial({ color: top });
    for (const m of [cover, side]) Object.assign(m, { polygonOffset: true, polygonOffsetFactor: 1.2, polygonOffsetUnits: 1.2 });
    const mesh = new THREE.Mesh(geometry, [side, side, cover, side, side, side]);
    const e = new THREE.EdgesGeometry(geometry).attributes.position.array;
    mesh.add(strokes(Array.from(e), paperInk));
    mesh.position.set(x, y, 0);
    parent.add(mesh);
    return mesh;
  };

  const sheets = [screen(run.crops), readers(), machine(), tree(), keys()].map((map) => {
    const s = new THREE.Group();
    solid(WIDE, 0.14, DEEP, map, s, 0, 0);
    group.add(s);
    return s;
  });

  for (let i = 0; i < 13; i++) {
    const [x, z] = flat(...seat(i)), b = solid(0.62, 0.62, 1.15, '#ffffff', sheets[1], x, 0.38);
    b.position.z = z;
  }
  const caps = {};
  ROWS.forEach((row, r) => [...row].forEach((name, i) => {
    if (!USED.includes(name)) return;
    const [x, z] = flat(...keyAt(r, i)), cap = solid(0.78, 0.5, 1.08, legend(name), sheets[4], x, 0.32);
    cap.position.z = z;
    caps[name.toLowerCase()] = cap;
  }));
  const [sx, sz] = flat(800, 800);
  const bar = solid(4.9, 0.5, 1.06, legend(''), sheets[4], sx, 0.32);
  bar.position.z = sz;

  const base = new THREE.Vector3(), middle = new THREE.Vector3(), from = new THREE.Vector3(), level = new THREE.Quaternion();
  const facing = new THREE.Euler(0, 0, 0), held = new Set();
  const anchor = new THREE.Vector3();
  const SIDE = [1, -1, 1, -1, 1];          // which side each label stands on

  function pose({ eye, target, jet, open, leaving, wide, seconds }) {
    base.copy(jet.position);
    group.position.copy(base);
    const az = CAMERA.az * Math.PI / 180, el = CAMERA.el * Math.PI / 180, k = ease(leaving);
    group.rotation.y = -(az - Math.PI) + 0.5;
    const height = LIFT + GAP * 2.12 + 0.7;
    middle.copy(base).setY(base.y + mix(0, height * (wide ? 0.8 : 0.97), open));
    const d = CAMERA.d * (wide ? 1 : 1.5);
    from.set(Math.sin(az) * Math.cos(el), Math.sin(el), -Math.cos(az) * Math.cos(el)).multiplyScalar(mix(0.5, 1, open) * d).add(middle);
    eye.lerp(from, k);
    target.lerp(middle, k);
    facing.set(0, group.rotation.y + Math.PI / 2 - 0.32, 0.12);
    jet.quaternion.slerp(level.setFromEuler(facing), k);
    jet.scale.setScalar(mix(jet.scale.x, 5.4, k));
    sheets.forEach((s, i) => {
      const up = ramp(open, i * 0.07, 0.72 + i * 0.07);
      s.position.y = mix(0.4, LIFT + GAP * (4 - i) + (i < 4 ? 0.9 : 0), up) + Math.sin(seconds * 0.6 + i) * 0.05 * up;
      s.scale.setScalar(mix(0.04, 1, up));
      s.visible = up > 0.001;
    });
    // The keys go down as they did in the round, from its first chase on
    held.clear();
    const t = 60 + (seconds % 130);
    for (const [name, a, b] of run.keys) if (a <= t && t < b) held.add(name);
    for (const [name, cap] of Object.entries(caps)) {
      const down = held.has(name);
      cap.position.y += ((down ? 0.16 : 0.32) - cap.position.y) * 0.4;
      cap.material[2].color.set(down ? '#ef9cc3' : '#ffffff');
    }
  }

  const heading = document.querySelector('.made');
  function label({ parts, leaders, camera, W, H, open, p, wide }) {
    if (!wide) {
      const i = p < 0.868 ? -1 : clamp(Math.floor((p - 0.868) / 0.0245), 0, 4);
      parts.forEach((el, n) => { el.classList.toggle('on', n === i); el.style.transform = ''; });
      leaders.forEach((l) => l.classList.remove('on'));
      return;
    }
    parts.forEach((el, i) => {
      const on = open > 0.62 + i * 0.075;
      el.classList.toggle('on', on);
      leaders[i].classList.toggle('on', on);
      if (!on) return;
      const s = SIDE[i];
      anchor.set(0, 0, 0);
      let best = null;                      // the corner of the sheet that sticks out furthest on that side
      for (const [cx, cz] of [[-1, -1], [1, -1], [1, 1], [-1, 1]]) {
        anchor.set(cx * WIDE / 2, 0, cz * DEEP / 2);
        sheets[i].localToWorld(anchor).project(camera);
        if (!best || anchor.x * s > best.x * s) best = anchor.clone();
      }
      const ax = (best.x + 1) / 2 * W, ay = (1 - best.y) / 2 * H;
      const top = s < 0 ? heading.offsetTop + heading.offsetHeight + 28 : 76;
      const y = clamp(ay - 14, top + (i > 1 ? 40 : 0), H - el.offsetHeight - 28);
      el.style.transform = `translateY(${y.toFixed(1)}px)`;
      const lx = s < 0 ? el.offsetLeft + el.offsetWidth + 14 : el.offsetLeft - 14, ly = y + 14;
      leaders[i].setAttribute('d', `M${lx.toFixed(1)} ${ly.toFixed(1)}L${(ax + s * 6).toFixed(1)} ${ay.toFixed(1)}`);
    });
  }

  return { group, pose, label, shift: { x: 0.01, y: -0.045 } };
}
