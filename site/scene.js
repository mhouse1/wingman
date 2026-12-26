// The replay behind the opening of the page: one logged round, flown again as you scroll.
import * as THREE from 'three';
import { LineSegments2 } from './vendor/three/lines/LineSegments2.js';
import { LineSegmentsGeometry } from './vendor/three/lines/LineSegmentsGeometry.js';
import { LineMaterial } from './vendor/three/lines/LineMaterial.js';
import { ready, along, latest, holding, downed, clock, metres, clamp, mix, ease, ramp } from './data.js';
import { makeJet } from './jet.js';
import { makeStack } from './stack.js';

const U = 0.01;                       // scene units per metre
const SEA = '#d7e6ee', INK = '#122040', BLUE = '#1f56a6', MAGENTA = '#b5125f', EARTH = '#8a5316';
const FLOOR_M = 600;                  // Wingman's pull-out limit
const ROSE = 76;                      // radius of the compass rose, in units

const $ = (q, el = document) => el.querySelector(q);
const root = document.documentElement;
const section = $('#run'), stage = $('.stage'), canvas = $('.stage canvas');
const still = matchMedia('(prefers-reduced-motion: reduce)');

/* The camera's script. p: place in the scroll. t: second of the round. az, el: where the
   camera stands from what it looks at, in degrees (az clockwise from north). d: how far, in
   hundreds of metres. look: 1 looks at the jet, 0 at `at` (x, altitude, z in units).
   sx, sy: where the subject sits, as a share of the screen off its centre. */
const SHOTS = [
  { p: 0.000, t: 0.6, az: 329, el: 13, d: 8.4, look: 1, sx: 0.225, sy: -0.1 },
  { p: 0.050, t: 3.0, az: 318, el: 15, d: 9.5, look: 1, sx: 0.21, sy: -0.07 },
  { p: 0.125, t: 10.5, az: 292, el: 24, d: 58, look: 0.8, sx: 0.1, sy: 0.02 },
  { p: 0.190, t: 33.0, az: 262, el: 27, d: 78, look: 0.55, sx: 0.1, sy: 0.02 },
  { p: 0.235, t: 44.0, az: 205, el: 20, d: 24, look: 1, sx: 0.12, sy: -0.02 },
  { p: 0.310, t: 78.0, az: 200, el: 16, d: 20, look: 1, sx: 0.12, sy: -0.02 },
  { p: 0.352, t: 84.5, az: 112, el: 5, d: 30, look: 1, sx: 0.03, sy: 0.01 },
  { p: 0.432, t: 86.0, az: 102, el: 4, d: 31, look: 1, sx: 0.03, sy: 0.01 },
  { p: 0.466, t: 92.0, az: 70, el: 9, d: 29, look: 1, sx: 0.1, sy: 0 },
  { p: 0.505, t: 103.0, az: -22, el: 15, d: 30, look: 1, sx: 0.12, sy: 0 },
  { p: 0.555, t: 114.0, az: -48, el: 14, d: 21, look: 1, sx: 0.13, sy: -0.03 },
  { p: 0.600, t: 165.4, az: -124, el: 14, d: 17, look: 1, sx: 0.14, sy: -0.05 },
  { p: 0.632, t: 168.3, az: -132, el: 12, d: 13.5, look: 1, sx: 0.15, sy: -0.06 },
  { p: 0.680, t: 174.4, az: -138, el: 12, d: 15, look: 1, sx: 0.14, sy: -0.04 },
  { p: 0.710, t: 184.0, az: -124, el: 28, d: 70, look: 0.35, sx: 0.08, sy: 0 },
  { p: 0.762, t: 201.5, az: -110, el: 36, d: 124, look: 0, sx: 0.04, sy: 0.02 },
  { p: 0.800, t: 201.5, az: -110, el: 37, d: 126, look: 0, sx: 0.04, sy: 0.02 },
];
const CENTRE = new THREE.Vector3(2, 8, 17);      // the middle of the flight
const STACK_FROM = 0.805, STACK_OPEN = 0.9;       // the exploded view

function shotAt(p) {
  let i = 1;
  while (i < SHOTS.length - 1 && SHOTS[i].p < p) i++;
  const a = SHOTS[i - 1], b = SHOTS[i], k = clamp((p - a.p) / (b.p - a.p)), e = ease(k), out = {};
  for (const key of Object.keys(a)) out[key] = mix(a[key], b[key], key === 't' ? k : e);
  return out;
}

/* ------------------------------------------------------------------ helpers */

const inks = [];
function ink(color, width, opacity = 1, extra = {}) {
  const m = new LineMaterial({ color, linewidth: width, transparent: Boolean(opacity < 1 || extra.fades), opacity, fog: true, ...extra.line });
  m.userData.opacity = opacity;
  inks.push(m);
  return m;
}
function strokes(points, material) {
  const g = new LineSegmentsGeometry();
  g.setPositions(points);
  const mesh = new LineSegments2(g, material);
  mesh.frustumCulled = false;
  return mesh;
}

// A line of lettering printed on the chart
function printed(text, height, color, weight = 'bold') {
  const px = 128, c = document.createElement('canvas'), x = c.getContext('2d');
  const font = `${weight} ${px}px B612, sans-serif`;
  x.font = font;
  c.width = Math.ceil(x.measureText(text).width) + 16;
  c.height = Math.ceil(px * 1.3);
  x.font = font;
  x.fillStyle = color;
  x.textBaseline = 'middle';
  x.fillText(text, 8, c.height / 2);
  const map = new THREE.CanvasTexture(c);
  map.anisotropy = 8;
  map.colorSpace = THREE.SRGBColorSpace;
  const mesh = new THREE.Mesh(
    new THREE.PlaneGeometry((height * c.width) / px, (height * c.height) / px).rotateX(-Math.PI / 2),
    new THREE.MeshBasicMaterial({ map, transparent: true, depthWrite: false }));
  return mesh;
}

/* ------------------------------------------------------------------ the chart */

function makeChart(run) {
  const chart = new THREE.Group();
  const thin = [], bold = [];
  for (let k = -8; k <= 8; k++) {
    const to = k % 5 === 0 ? bold : thin, v = k * 10, reach = Math.sqrt(ROSE * ROSE - v * v);
    if (Number.isNaN(reach)) continue;
    to.push(v, 0, -reach, v, 0, reach, -reach, 0, v, reach, 0, v);
  }
  chart.add(strokes(thin, ink('#a5c0d1', 1, 0.8, { fades: true })), strokes(bold, ink('#7fa3bb', 1.4, 0.9, { fades: true })));

  const ring = [], ticks = [];
  const spot = (deg, r) => [Math.sin(deg * Math.PI / 180) * r, 0.02, -Math.cos(deg * Math.PI / 180) * r];
  for (let deg = 0; deg < 360; deg++) {
    ring.push(...spot(deg, ROSE), ...spot(deg + 1, ROSE));
    if (deg % 5 === 0) ticks.push(...spot(deg, ROSE), ...spot(deg, ROSE - (deg % 30 === 0 ? 4 : deg % 10 === 0 ? 2.6 : 1.5)));
    if (deg % 30 === 0) {
      const name = { 0: 'N', 90: 'E', 180: 'S', 270: 'W' }[deg] ?? String(deg / 10);
      const label = printed(name, deg % 90 === 0 ? 6.4 : 4.6, BLUE);
      label.position.set(...spot(deg, ROSE + 6));
      label.rotation.y = -deg * Math.PI / 180;
      chart.add(label);
    }
  }
  chart.add(strokes(ring, ink(BLUE, 2.2)), strokes(ticks, ink(BLUE, 1.4)));

  // The tinted band charts draw along the inside of an airspace boundary
  chart.add(new THREE.Mesh(
    new THREE.RingGeometry(ROSE - 9, ROSE, 180, 1).rotateX(-Math.PI / 2),
    new THREE.ShaderMaterial({
      transparent: true, depthWrite: false, uniforms: { r: { value: ROSE }, c: { value: new THREE.Color(BLUE) } },
      vertexShader: 'varying vec3 p; void main(){ p = position; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
      fragmentShader: 'varying vec3 p; uniform float r; uniform vec3 c; void main(){ float k = smoothstep(r - 9.0, r, length(p.xz)); gl_FragColor = vec4(c, k * k * 0.3); }',
    })));

  const name = printed(run.round.map.toUpperCase().split('').join('\u2009'), 4.6, '#5c86a8');
  name.position.set(58, 0.03, -2);
  name.rotation.y = -70 * Math.PI / 180;
  chart.add(name);
  return chart;
}

/* ------------------------------------------------------------------ flown air */

function makeAir(air) {
  const n = air.length / 3, pos = new Float32Array(air.length);
  for (let i = 0; i < n; i++) {
    pos[3 * i] = air[3 * i] * U;
    pos[3 * i + 1] = air[3 * i + 2] * U;
    pos[3 * i + 2] = -air[3 * i + 1] * U;
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  const m = new THREE.ShaderMaterial({
    transparent: true, depthWrite: false,
    uniforms: {
      from: { value: new THREE.Vector3() }, reach: { value: 0 }, dpr: { value: 1 }, fade: { value: 1 },
      low: { value: new THREE.Color('#1d4d8f') }, high: { value: new THREE.Color('#6c97b8') },
    },
    vertexShader: `
      uniform vec3 from; uniform float reach, dpr; varying float a, h;
      void main() {
        vec4 v = modelViewMatrix * vec4(position, 1.0);
        float d = distance(position, from);
        float edge = reach - d;
        a = smoothstep(0.0, 9.0, edge) * (0.55 + 0.45 * smoothstep(16.0, 0.0, edge)) * smoothstep(210.0, 60.0, -v.z);
        a *= smoothstep(3.0, 9.0, -v.z);
        h = clamp(position.y / 42.0, 0.0, 1.0);
        gl_PointSize = clamp(150.0 / -v.z, 1.6, 3.4) * dpr;
        gl_Position = projectionMatrix * v;
      }`,
    fragmentShader: `
      uniform vec3 low, high; uniform float fade; varying float a, h;
      void main() {
        if (length(gl_PointCoord - 0.5) > 0.5) discard;
        gl_FragColor = vec4(mix(low, high, h), a * fade * 0.72);
        #include <colorspace_fragment>
      }`,
  });
  const points = new THREE.Points(g, m);
  points.frustumCulled = false;
  return points;
}

/* ------------------------------------------------------------------ the flight */

class Flight {
  constructor(run) {
    this.run = run;
    const T = this.track = run.track, n = T.x.length;
    this.n = n;
    this.group = new THREE.Group();
    this.points = Array.from({ length: n }, (_, i) => new THREE.Vector3(T.x[i] * U, T.alt[i] * U, -T.z[i] * U));

    const line = [], shade = [];
    for (let i = 1; i < n; i++) {
      const a = this.points[i - 1], b = this.points[i];
      line.push(a.x, a.y, a.z, b.x, b.y, b.z);
      shade.push(a.x, 0.05, a.z, b.x, 0.05, b.z);
    }
    this.line = strokes(line, ink(MAGENTA, 3.4, 1, { fades: true }));
    this.recent = strokes(line.slice(0, RECENT * 6), ink(MAGENTA, 3.4));
    this.shade = strokes(shade, ink('#5d7f9b', 1.6, 0.75, { fades: true }));

    // The drop to the sea: a tinted curtain, and a line at each fix
    const wall = new Float32Array(n * 6), tint = new Float32Array(n * 2), when = new Float32Array(n * 2), index = [];
    this.points.forEach((p, i) => {
      wall.set([p.x, p.y, p.z, p.x, 0, p.z], i * 6);
      tint.set([1, 0], i * 2);
      when.set([i * T.dt, i * T.dt], i * 2);
      if (i) index.push(2 * i - 2, 2 * i - 1, 2 * i, 2 * i, 2 * i - 1, 2 * i + 1);
    });
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(wall, 3));
    g.setAttribute('tint', new THREE.BufferAttribute(tint, 1));
    g.setAttribute('when', new THREE.BufferAttribute(when, 1));
    g.setIndex(index);
    this.wall = new THREE.Mesh(g, new THREE.ShaderMaterial({
      transparent: true, depthWrite: false, side: THREE.DoubleSide,
      uniforms: { c: { value: new THREE.Color(MAGENTA) }, fade: { value: 1 }, now: { value: 0 }, memory: { value: 1e4 } },
      vertexShader: `
        attribute float tint, when; uniform float now, memory; varying float k, old;
        void main() { k = tint; old = exp((when - now) / memory); gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
      fragmentShader: `
        uniform vec3 c; uniform float fade; varying float k, old;
        void main() {
          gl_FragColor = vec4(c, (0.02 + 0.17 * k * k) * fade * old);
          #include <colorspace_fragment>
        }`,
    }));
    this.wall.frustumCulled = false;

    const drops = [];
    for (const [t] of T.fixes) {
      const p = this.at(t);
      drops.push(p.x, p.y, p.z, p.x, 0, p.z);
    }
    this.drops = strokes(drops, ink(MAGENTA, 1, 0.34, { fades: true }));
    this.group.add(this.wall, this.drops, this.shade, this.line, this.recent);
    this.pose();
  }

  at(t, out = new THREE.Vector3()) {
    const T = this.track;
    return out.set(along(T, 'x', t) * U, along(T, 'alt', t) * U, -along(T, 'z', t) * U);
  }

  // The jet's attitude every step. "Up" is carried along the path, so a climb through the
  // vertical does not flip the drawing, and leans back toward level flight plus the bank.
  pose() {
    const T = this.track, a = new THREE.Vector3(), b = new THREE.Vector3(), up = new THREE.Vector3(0, 1, 0);
    const world = new THREE.Vector3(0, 1, 0), want = new THREE.Vector3(), side = new THREE.Vector3(), m = new THREE.Matrix4();
    this.attitude = [];
    let nose = new THREE.Vector3(0, 0, -1);
    for (let i = 0; i < this.n; i++) {
      this.at(Math.max(0, i * T.dt - 0.4), a);
      this.at(i * T.dt + 0.4, b);
      b.sub(a);
      if (b.lengthSq() > 0.01) nose = nose.clone().lerp(b.normalize(), i ? 0.75 : 1).normalize();
      up.addScaledVector(nose, -up.dot(nose)).normalize();
      want.copy(world).addScaledVector(nose, -world.dot(nose));
      const level = want.length();
      if (level > 0.12) {
        want.normalize().applyAxisAngle(nose, T.bank[i] * Math.PI / 180);
        const turn = Math.atan2(side.crossVectors(up, want).dot(nose), up.dot(want));
        const limit = 0.55 * ramp(level, 0.1, 0.5);
        up.applyAxisAngle(nose, clamp(turn, -limit, limit));
      }
      side.crossVectors(nose, up);
      m.makeBasis(side, up, nose.clone().negate());
      this.attitude.push(new THREE.Quaternion().setFromRotationMatrix(m));
    }
    this.rolls = this.run.keys.filter(([k]) => k === ';').map(([, from, to]) => [from, to, Math.max(1, Math.round((to - from) / 1.3))]);
  }

  turned(t, out) {
    const i = clamp(t / this.track.dt, 0, this.n - 1.001), k = Math.floor(i);
    out.slerpQuaternions(this.attitude[k], this.attitude[k + 1], i - k);
    for (const [a, b, turns] of this.rolls) {
      if (t > a && t < b) out.multiply(ROLL.setFromAxisAngle(Z, -ramp(t, a, b) * turns * 2 * Math.PI));
    }
    return out;
  }

  // The track up to t. Close to the jet only the last seconds stay bold.
  show(t, near) {
    const done = clamp(Math.floor(t / this.track.dt), 0, this.n - 1);
    this.line.material.linewidth = mix(3.4, 1.5, near);
    this.line.material.opacity = mix(1, 0.5, near);
    this.recent.visible = near > 0 && done > 0;
    if (this.recent.visible) {
      const a = Math.max(0, done - RECENT), bits = new Float32Array(RECENT * 6);
      for (let i = 0; i < RECENT; i++) {
        const j = Math.min(a + i, done - 1), p = this.points[j], q = this.points[j + 1];
        bits.set([p.x, p.y, p.z, q.x, q.y, q.z], i * 6);
      }
      this.recent.geometry.setPositions(bits);
    }
    this.line.geometry.instanceCount = done;
    this.shade.geometry.instanceCount = done;
    this.wall.geometry.setDrawRange(0, done * 6);
    this.drops.geometry.instanceCount = this.track.fixes.filter(([at]) => at <= t).length;
    this.line.visible = this.shade.visible = this.wall.visible = done > 0;
  }
}
const Z = new THREE.Vector3(0, 0, 1), ROLL = new THREE.Quaternion();
const RECENT = 72;                    // track steps kept bold behind the jet: 18 s

/* ------------------------------------------------------------------ the pull-out */

function makeFloor(flight) {
  const group = new THREE.Group(), y = FLOOR_M * U, half = 11;
  const c = flight.at(88.4), hatch = [], edge = [];
  for (let k = -2 * half; k <= 2 * half; k += 1.6) {
    const a = Math.max(-half, k - half), b = Math.min(half, k + half);
    hatch.push(a, 0, a - k, b, 0, b - k);
  }
  [[-1, -1, 1, -1], [1, -1, 1, 1], [1, 1, -1, 1], [-1, 1, -1, -1]].forEach(([a, b, d, e]) => edge.push(a * half, 0, b * half, d * half, 0, e * half));
  group.add(strokes(hatch, ink(EARTH, 1, 0.5, { fades: true })), strokes(edge, ink(EARTH, 1.8, 1, { fades: true })));
  group.position.set(c.x, y, c.z);

  // Where a pull-out started now would go: an arc that levels off at the predicted lowest point
  const arc = strokes(new Array(6 * 24).fill(0), ink(EARTH, 3, 1, { fades: true, line: { dashed: true, dashSize: 0.55, gapSize: 0.35 } }));
  const pts = new Float32Array(6 * 24);
  const low = new THREE.Vector3(), dir = new THREE.Vector3(), v = new THREE.Vector3();
  const place = (t) => {
    const read = latest(flight.run.read.pull, t);
    const from = flight.at(t), drop = from.y - (read?.[2] ?? 1e6) * U;
    const live = Boolean(read) && t - read[0] < 1 && read[3] < -8 && drop > 0.1;
    if (live) {
      flight.at(t + 0.4, dir).sub(flight.at(t - 0.4, v));
      const slope = Math.atan2(-dir.y, Math.hypot(dir.x, dir.z)), r = drop / (1 - Math.cos(slope));
      dir.y = 0;
      dir.normalize();
      for (let i = 0; i <= 24; i++) {
        const s = slope * (1 - i / 24);
        v.copy(from).addScaledVector(dir, r * (Math.sin(slope) - Math.sin(s)));
        v.y = from.y - r * (Math.cos(s) - Math.cos(slope));
        if (i < 24) pts.set([v.x, v.y, v.z], i * 6);
        if (i > 0) pts.set([v.x, v.y, v.z], i * 6 - 3);
      }
      low.copy(v);
      arc.geometry.setPositions(pts);
      arc.computeLineDistances();
    }
    return { live, metres: read?.[2], low };
  };
  return { group, arc, place };
}

/* ------------------------------------------------------------------ the stage */

export async function start() {
  const { run, air } = await ready;
  await Promise.all(['bold 40px B612', '16px B612'].map((f) => document.fonts.load(f))).catch(() => {});
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, powerPreference: 'high-performance' });
  renderer.setClearColor(SEA);

  const scene = new THREE.Scene();
  scene.fog = new THREE.Fog(SEA, 90, 260);
  scene.add(new THREE.HemisphereLight('#ffffff', '#a9c4d6', 2.4));
  const sun = new THREE.DirectionalLight('#ffffff', 1.6);
  sun.position.set(-30, 60, -10);
  scene.add(sun);
  const camera = new THREE.PerspectiveCamera(34, 1, 0.5, 600);

  const world = new THREE.Group();
  const chart = makeChart(run), dots = makeAir(air), flight = new Flight(run);
  const floor = makeFloor(flight);
  const passAt = run.passes[0], hoop = new THREE.Group();
  const circle = [];
  for (let i = 0; i < 48; i++) for (const k of [i, i + 1]) circle.push(Math.cos(k * Math.PI / 24), Math.sin(k * Math.PI / 24), 0);
  hoop.add(strokes(circle, ink(BLUE, 4.5)));
  hoop.scale.setScalar(1.7);
  flight.at(passAt[0] - 0.6, hoop.position);
  hoop.quaternion.copy(flight.turned(passAt[0] - 0.6, new THREE.Quaternion()));
  const sight = strokes([0, 0, 0, 0, 0, 1], ink(BLUE, 1.6, 0.8, { fades: true, line: { dashed: true, dashSize: 0.9, gapSize: 0.6 } }));
  world.add(chart, dots, flight.group, floor.group, floor.arc, hoop, sight);
  scene.add(world);

  const jetInk = ink(INK, 1.5);
  const jet = makeJet(jetInk);
  scene.add(jet);
  const stack = makeStack(run, { ink, strokes });
  scene.add(stack.group);

  /* the page around the scene */
  const captions = [...document.querySelectorAll('.cap')].map((el) => ({ el, from: +el.dataset.from, to: +el.dataset.to }));
  const tags = Object.fromEntries([...document.querySelectorAll('.tag')].map((el) => [el.dataset.tag, el]));
  const strip = { el: $('.strip'), time: $('.strip .time'), alt: $('.strip .alt'), spd: $('.strip .spd'), marks: [...document.querySelectorAll('.strip .marks i')], tally: $('.strip .tally b') };
  const parts = [...document.querySelectorAll('.part')];
  const leaders = [...document.querySelectorAll('.leaders path')];

  let W = 0, H = 0, wide = true;
  const size = () => {
    W = stage.clientWidth; H = stage.clientHeight; wide = W > 820;
    const dpr = Math.min(devicePixelRatio, wide ? 2 : 1.75);
    renderer.setPixelRatio(dpr);
    renderer.setSize(W, H, false);
    camera.aspect = W / H;
    dots.material.uniforms.dpr.value = dpr;
    inks.forEach((m) => m.resolution.set(W, H));
  };
  new ResizeObserver(() => { size(); dirty = true; }).observe(stage);

  const target = new THREE.Vector3(), here = new THREE.Vector3(), eye = new THREE.Vector3(), v = new THREE.Vector3(), q = new THREE.Quaternion();
  const put = (el, at, on, text) => {
    if (!el) return;
    v.copy(at).project(camera);
    const seen = on && v.z < 1 && Math.abs(v.x) < 1.1 && Math.abs(v.y) < 1.1;
    el.classList.toggle('on', seen);
    if (!seen) return;
    el.style.transform = `translate(${((v.x + 1) / 2 * W).toFixed(1)}px, ${((1 - v.y) / 2 * H).toFixed(1)}px)`;
    if (text !== undefined && el.lastElementChild.textContent !== text) el.lastElementChild.textContent = text;
  };

  let p = 0, goal = 0, dirty = true, shown = true, before = performance.now();
  const measure = () => {
    const r = section.getBoundingClientRect();
    goal = clamp(-r.top / (r.height - innerHeight));
    if (still.matches) {        // no gliding: the view steps from caption to caption
      const c = captions.find((k) => goal >= k.from && goal < k.to) ?? captions.findLast((k) => goal >= k.from) ?? captions[0];
      goal = c.el.dataset.hold ? +c.el.dataset.hold : (c.from + c.to) / 2;
    }
  };

  function draw(now) {
    const seconds = now / 1000, calm = still.matches;
    const shot = shotAt(p), t = shot.t;
    const open = ramp(p, STACK_FROM, STACK_OPEN), leaving = ramp(p, STACK_FROM - 0.012, STACK_FROM + 0.03);

    flight.at(t, here);
    flight.turned(t, q);
    const sway = calm ? 0 : 1 - ramp(p, 0.02, 0.06);
    q.multiply(ROLL.setFromAxisAngle(Z, Math.sin(seconds * 0.7) * 0.07 * sway));

    const far = shot.d * (wide ? 1 : 1.25) * (camera.aspect < 0.8 ? 1.15 : 1);
    const az = (shot.az + Math.sin(seconds * 0.21) * 2.5 * sway) * Math.PI / 180, el = shot.el * Math.PI / 180;
    target.lerpVectors(CENTRE, here, shot.look);
    eye.set(Math.sin(az) * Math.cos(el), Math.sin(el), -Math.cos(az) * Math.cos(el)).multiplyScalar(far).add(target);
    jet.position.copy(here);
    jet.quaternion.copy(q);
    jet.scale.setScalar(clamp(far * 0.115, 1.5, 5.2));

    if (open > 0 || leaving > 0) stack.pose({ camera, eye, target, jet, open, leaving, p, wide, seconds: calm ? 0 : seconds });
    camera.position.copy(eye);
    camera.lookAt(target);
    const sx = wide ? mix(shot.sx, stack.shift.x, leaving) : 0, sy = wide ? mix(shot.sy, stack.shift.y, leaving) : mix(0.13, 0.12, leaving);
    camera.setViewOffset(W, H, -sx * W, sy * H, W, H);
    camera.updateMatrixWorld();

    world.visible = leaving < 1;
    stack.group.visible = leaving > 0;
    scene.fog.near = mix(90, 8, leaving);
    scene.fog.far = mix(260, 40, leaving);
    if (stack.group.visible && leaving >= 1) { scene.fog.near = 300; scene.fog.far = 600; }

    jet.userData.set({
      missiles: latest(run.read.missiles, Math.max(t, 0.8))?.[1] ?? 2, burner: holding(run, 'e', t) && leaving < 0.5,
      airbrake: holding(run, 'd', t), seconds, still: calm,
    });
    const near = ramp(p, 0.2, 0.24) - ramp(p, 0.68, 0.72);      // 1 while the camera rides close to the jet
    flight.show(t, near);
    const u = dots.material.uniforms;
    u.from.value.copy(flight.points[0]);
    u.reach.value = calm && p > 0.06 ? 400 : 260 * ramp(p, 0.045, 0.19) ** 1.4;
    u.fade.value = (1 - leaving) * mix(1, 0.34, near);
    const wall = flight.wall.material.uniforms;
    wall.fade.value = ramp(p, 0.04, 0.09) * (1 - leaving) * mix(1, 0.72, near);
    wall.now.value = t;
    wall.memory.value = near > 0.01 ? mix(400, 7, near ** 0.2) : 1e4;
    flight.drops.material.opacity = mix(0.34, 0.16, near);
    flight.shade.visible = near < 0.5 && flight.line.visible;

    /* what is in view of the jet */
    const aim = latest(run.targets, t), chasing = aim && t - aim[0] < 0.7 && aim[3] > 0 && p > 0.2 && p < 0.335;
    sight.visible = Boolean(chasing);
    if (chasing) {
      v.set(aim[4] * U, Math.max(aim[6], 120) * U, -aim[5] * U);
      sight.geometry.setPositions([here.x, here.y, here.z, v.x, v.y, v.z]);
      sight.computeLineDistances();
      put(tags.target, eyeOf(v), true, `target, ${aim[3].toFixed(1)} km`);
    } else tags.target?.classList.remove('on');

    const dive = p > 0.335 && p < 0.47, f = ramp(p, 0.335, 0.36) - ramp(p, 0.45, 0.47);
    floor.group.visible = dive;
    floor.group.children.forEach((c) => { c.material.opacity = c.material.userData.opacity * f; });
    const pull = dive ? floor.place(t) : { live: false };
    floor.arc.visible = pull.live;
    put(tags.low, eyeOf(pull.low ?? here), pull.live, `${metres(pull.metres ?? 0)} m, if it pulled up now`);
    put(tags.floor, eyeOf(v.copy(floor.group.position).add(CORNER)), dive && f > 0.5);

    const ringOn = (p > 0.47 && p < 0.7);
    hoop.visible = ringOn;
    put(tags.ring, eyeOf(v.copy(hoop.position).add(UP)), p > 0.48 && p < 0.585);
    const lock = holding(run, ';', t) && p > 0.59 && p < 0.69;
    put(tags.lock, eyeOf(v.copy(here).add(UP)), lock);

    renderer.render(scene, camera);

    /* captions, instrument strip, part labels */
    for (const c of captions) {
      const k = c.from <= 0 ? 1 - ramp(p, c.to - 0.02, c.to) : Math.min(ramp(p, c.from, c.from + 0.012), 1 - ramp(p, c.to - 0.012, c.to));
      c.el.style.opacity = k.toFixed(3);
      c.el.style.visibility = k > 0.01 ? 'visible' : 'hidden';
      if (!calm) c.el.style.translate = `0 ${((1 - k) * (p < (c.from + c.to) / 2 ? 14 : -14)).toFixed(1)}px`;
    }
    const inFlight = p > 0.055 && p < STACK_FROM;
    strip.el.classList.toggle('on', inFlight);
    if (inFlight) {
      strip.time.textContent = clock(t);
      strip.alt.textContent = metres(along(run.track, 'alt', t));
      strip.spd.textContent = metres(latest(run.read.spd, Math.max(t, 1.2))?.[1] ?? 0);
      const n = p > 0.755 ? run.round.kills : downed(run, t);
      strip.marks.forEach((m, i) => m.classList.toggle('full', i < n));
      strip.tally.textContent = n;
    }
    stack.label({ parts, leaders, camera, W, H, open, p, wide });
  }
  const CORNER = new THREE.Vector3(-11, 0, -11), UP = new THREE.Vector3(0, 2.1, 0), copy = new THREE.Vector3();
  function eyeOf(at) { return copy.copy(at); }

  function frame(now) {
    requestAnimationFrame(frame);
    if (!shown || document.hidden) { before = now; return; }
    measure();
    const dt = Math.min(0.1, (now - before) / 1000);
    before = now;
    const jump = Math.abs(goal - p) > 0.09;                      // a link or the End key: no fast-forward
    const next = still.matches || jump ? goal : Math.abs(goal - p) < 0.00002 ? goal : mix(p, goal, 1 - Math.exp(-dt * 7));
    const moving = next !== p, idle = !still.matches && (p < 0.06 || holding(run, 'e', shotAt(p).t));
    p = next;
    if (moving || idle || dirty) { dirty = false; draw(now); }
  }
  new IntersectionObserver(([e]) => { shown = e.isIntersecting; dirty = true; }).observe(section);
  still.addEventListener('change', () => { dirty = true; });

  size();
  measure();
  p = goal;
  draw(performance.now());
  root.classList.add('live');
  size();
  measure();
  p = goal;
  dirty = true;
  requestAnimationFrame(frame);
}
