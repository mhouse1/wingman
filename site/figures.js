// The page's figures. Each chart is drawn from the table that sits under it in the page.
import { ready } from './data.js';

const INK = '#122040', SOFT = '#42526e', GRID = '#1220401f', WINGMAN = '#b5125f', PERSON = '#1f56a6', LIMIT = '#8a5316';

const NS = 'http://www.w3.org/2000/svg';
const node = (tag, attrs = {}, text) => {
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  if (text !== undefined) n.textContent = text;
  return n;
};
const num = (s) => Number(s.replace(/[^\d.-]/g, ''));
const rowsOf = (figure) => [...figure.querySelectorAll('tbody tr')].map((tr) => [...tr.children].map((td) => td.textContent.trim()));
const comma = (v) => Math.round(v).toLocaleString('en-US');

// Draw again whenever the plot's width changes, in real pixels, so lettering keeps its size
function plot(figure, height, paint) {
  const box = figure.querySelector('.plot');
  const tip = document.createElement('div');
  tip.className = 'tip';
  tip.setAttribute('role', 'status');
  const label = figure.querySelector('figcaption b').textContent;
  let last = 0;
  new ResizeObserver(() => {
    const w = Math.round(box.clientWidth);
    if (!w || w === last) return;
    last = w;
    const h = typeof height === 'function' ? height(w) : height;
    const svg = node('svg', { width: w, height: h, viewBox: `0 0 ${w} ${h}`, role: 'group', 'aria-label': label });
    const show = (x, y, value, about) => {
      const b = document.createElement('b');
      b.textContent = value;
      tip.replaceChildren(b, ` ${about}`);
      tip.classList.add('on');
      tip.style.left = `${Math.min(Math.max(x, 90), w - 90)}px`;
      tip.style.top = `${y}px`;
    };
    paint({ svg, w, h, show, hide: () => tip.classList.remove('on') });
    box.replaceChildren(svg, tip);
  }).observe(box);
}
const write = (svg, text, x, y, attrs = {}) => svg.append(node('text', { x, y, fill: INK, 'dominant-baseline': 'middle', ...attrs }, text));
const hit = (svg, attrs, about, on, off) => {
  const r = node('rect', { fill: 'transparent', tabindex: 0, role: 'img', 'aria-label': about, ...attrs });
  for (const e of ['pointerenter', 'focus']) r.addEventListener(e, on);
  for (const e of ['pointerleave', 'blur']) r.addEventListener(e, off);
  svg.append(r);
};

// Wilson 95% interval for k of n
const interval = (k, n) => {
  const z = 1.96, p = k / n, d = 1 + z * z / n, c = p + z * z / (2 * n), m = z * Math.sqrt(p * (1 - p) / n + z * z / (4 * n * n));
  return [(c - m) / d, (c + m) / d];
};

const charts = {
  // Dot and interval, two comparisons one above the other
  evade(figure) {
    const rows = rowsOf(figure).map(([test, arm, k, n]) => ({ test, arm, k: num(k), n: num(n) }));
    const tests = [...new Set(rows.map((r) => r.test))], ROW = 34, HEAD = 40;
    plot(figure, tests.length * HEAD + rows.length * ROW + 34, ({ svg, w, h, show, hide }) => {
      const left = w < 480 ? 104 : 150, right = 52, x = (v) => left + (v - 0.5) / 0.5 * (w - left - right);
      for (let v = 5; v <= 10; v++) {
        svg.append(node('line', { x1: x(v / 10), x2: x(v / 10), y1: 26, y2: h - 26, stroke: GRID }));
        write(svg, `${v * 10}%`, x(v / 10), h - 11, { 'text-anchor': 'middle', fill: SOFT });
      }
      let y = 0;
      for (const test of tests) {
        write(svg, test, 0, y + 17, { 'font-weight': 700 });
        y += HEAD;
        for (const r of rows.filter((q) => q.test === test)) {
          const [lo, hi] = interval(r.k, r.n), cy = y + ROW / 2 - 6, withIt = r.arm === 'With it', share = r.k / r.n;
          write(svg, r.arm, 0, cy, { fill: SOFT });
          svg.append(
            node('line', { x1: x(lo), x2: x(hi), y1: cy, y2: cy, stroke: WINGMAN, 'stroke-width': 2, 'stroke-linecap': 'round' }),
            node('circle', { cx: x(share), cy, r: withIt ? 6 : 5, fill: withIt ? WINGMAN : 'var(--ground)', stroke: withIt ? 'var(--ground)' : WINGMAN, 'stroke-width': 2 }));
          write(svg, `${(share * 100).toFixed(share > 0.7 || share === 42 / 62 ? 0 : 1)}%`, x(hi) + 9, cy, { 'font-weight': 700 });
          const about = `${withIt ? 'with' : 'without'} the manoeuvre: ${comma(r.k)} of ${comma(r.n)}, 95% interval ${(lo * 100).toFixed(0)} to ${(hi * 100).toFixed(0)}%`;
          hit(svg, { x: 0, y: cy - ROW / 2, width: w, height: ROW }, `${(share * 100).toFixed(1)}% ${about}`, () => show(x(share), cy - 12, `${(share * 100).toFixed(1)}%`, about), hide);
          y += ROW;
        }
      }
    });
  },

  // One line: memory held, by minute
  leak(figure) {
    const rows = rowsOf(figure).map((r) => r.map(num));
    plot(figure, 268, ({ svg, w, h, show, hide }) => {
      const left = 52, right = 84, top = 16, base = h - 32, x = (m) => left + m / 105 * (w - left - right), y = (v) => base - v / 1400 * (base - top);
      for (let v = 0; v <= 1200; v += 400) {
        svg.append(node('line', { x1: left, x2: w - right, y1: y(v), y2: y(v), stroke: GRID }));
        write(svg, comma(v), left - 10, y(v), { 'text-anchor': 'end', fill: SOFT });
      }
      for (const m of [0, 30, 60, 90]) write(svg, m ? `${m}` : '0 min', x(m), h - 12, { 'text-anchor': 'middle', fill: SOFT });
      const d = rows.map(([m, v], i) => `${i ? 'L' : 'M'}${x(m)} ${y(v)}`).join('');
      const [em, ev] = rows.at(-1);
      svg.append(
        node('path', { d: `${d}L${x(em)} ${base}L${x(rows[0][0])} ${base}Z`, fill: WINGMAN, opacity: 0.1 }),
        node('path', { d, fill: 'none', stroke: WINGMAN, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }),
        node('circle', { cx: x(em), cy: y(ev), r: 5, fill: WINGMAN, stroke: 'var(--ground)', 'stroke-width': 2 }));
      write(svg, `${comma(ev)} MB`, x(em) + 10, y(ev), { 'font-weight': 700 });
      const rule = node('line', { y1: top, y2: base, stroke: SOFT, opacity: 0 });
      svg.append(rule);
      rows.forEach(([m, v], i) => {
        const a = i ? (x(rows[i - 1][0]) + x(m)) / 2 : left, b = rows[i + 1] ? (x(m) + x(rows[i + 1][0])) / 2 : w - right;
        hit(svg, { x: a, y: top, width: b - a, height: base - top }, `${v} MB after ${m} minutes`,
          () => { rule.setAttribute('x1', x(m)); rule.setAttribute('x2', x(m)); rule.setAttribute('opacity', 0.5); show(x(m), y(v) - 10, `${comma(v)} MB`, `after ${m} minutes`); },
          () => { rule.setAttribute('opacity', 0); hide(); });
      });
    });
  },

  // Two dots a row: Wingman, and a person in the same mode
  gap(figure) {
    const rows = rowsOf(figure).map(([mode, a, an, b, bn]) => ({ mode, a: num(a), an: num(an), b: num(b), bn: num(bn) }));
    const ROW = 62;
    plot(figure, rows.length * ROW + 36, ({ svg, w, h, show, hide }) => {
      const left = 6, right = 30, x = (v) => left + v / 1400 * (w - left - right);
      for (let v = 0; v <= 1200; v += 400) {
        svg.append(node('line', { x1: x(v), x2: x(v), y1: 0, y2: h - 30, stroke: GRID }));
        write(svg, comma(v), x(v), h - 13, { 'text-anchor': v ? 'middle' : 'start', fill: SOFT });
      }
      rows.forEach((r, i) => {
        const cy = i * ROW + 42;
        write(svg, r.mode, left, cy - 28, { 'font-weight': 700 });
        svg.append(node('line', { x1: x(r.a), x2: x(r.b), y1: cy, y2: cy, stroke: '#9fb3c1', 'stroke-width': 2 }));
        for (const [v, n, color, who] of [[r.a, r.an, WINGMAN, 'Wingman'], [r.b, r.bn, PERSON, 'By hand']]) {
          svg.append(node('circle', { cx: x(v), cy, r: 7, fill: color, stroke: 'var(--ground)', 'stroke-width': 2 }));
          const before = who === 'Wingman';
          write(svg, comma(v), x(v) + (before ? -13 : 13), cy, { 'text-anchor': before ? 'end' : 'start', 'font-weight': 700 });
          const about = `points a round, ${who === 'Wingman' ? 'Wingman' : 'by hand'}, ${n} rounds`;
          hit(svg, { x: x(v) - 22, y: cy - 20, width: 44, height: 40 }, `${r.mode}: ${v} ${about}`, () => show(x(v), cy - 14, comma(v), about), hide);
        }
      });
    });
  },

  // Two dives of the round above: height, and where a pull-out started then would have ended
  async dives(figure) {
    const { run } = await ready, T = run.track, FLOOR = 600;
    const spans = [[82, 94], [130, 142]], body = figure.querySelector('tbody');
    for (const [a, b] of spans) {
      for (const [t, height, low] of run.read.pull.filter(([t, , , path]) => t >= a && t <= b && path < -8)) {
        const tr = document.createElement('tr');
        for (const v of [t.toFixed(1), comma(height), comma(low)]) tr.append(Object.assign(document.createElement('td'), { textContent: v }));
        body.append(tr);
      }
    }
    plot(figure, (w) => (w < 560 ? 520 : 300), ({ svg, w, h, show, hide }) => {
      const stack = w < 560, cellW = stack ? w : (w - 36) / 2, cellH = stack ? h / 2 : h;
      spans.forEach(([a, b], i) => {
        const g = node('g', { transform: `translate(${stack ? 0 : i * (cellW + 36)} ${stack ? i * cellH : 0})` });
        svg.append(g);
        const left = 46, top = 34, base = cellH - 34, x = (t) => left + (t - a) / (b - a) * (cellW - left - 4), y = (m) => base - (m + 100) / 1700 * (base - top);
        write(g, i ? 'Second dive' : 'First dive', left, 12, { 'font-weight': 700 });
        for (const v of [0, 500, 1000, 1500]) {
          g.append(node('line', { x1: left, x2: cellW, y1: y(v), y2: y(v), stroke: GRID }));
          write(g, comma(v), left - 8, y(v), { 'text-anchor': 'end', fill: SOFT });
        }
        for (const t of [a + 2, a + 6, a + 10]) write(g, `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`, x(t), cellH - 14, { 'text-anchor': 'middle', fill: SOFT });
        g.append(node('line', { x1: left, x2: cellW, y1: y(FLOOR), y2: y(FLOOR), stroke: SOFT, 'stroke-width': 1.5, 'stroke-dasharray': '6 4' }));
        write(g, 'limit, 600 m', cellW, y(FLOOR) - 10, { 'text-anchor': 'end', fill: SOFT });
        let d = '';
        for (let k = a / T.dt; k <= b / T.dt; k++) d += `${d ? 'L' : 'M'}${x(k * T.dt).toFixed(1)} ${y(T.alt[k]).toFixed(1)}`;
        g.append(node('path', { d, fill: 'none', stroke: WINGMAN, 'stroke-width': 2, 'stroke-linejoin': 'round' }));
        const from = run.recovery[i][0];
        g.append(node('line', { x1: x(from), x2: x(from), y1: y(1500), y2: y(-100), stroke: INK, 'stroke-width': 1 }));
        write(g, 'starts to pull out', x(from) + 8, y(1500) - 10);
        for (const [t, height, low] of run.read.pull.filter(([t, , , path]) => t >= a && t <= b && path < -8)) {
          g.append(node('circle', { cx: x(t), cy: y(low), r: 3.5, fill: LIMIT }));
          const off = [stack ? 0 : i * (cellW + 36), stack ? i * cellH : 0], area = node('rect', { x: x(t) - 6, y: y(low) - 12, width: 12, height: 24, fill: 'transparent' });
          area.addEventListener('pointerenter', () => show(off[0] + x(t), off[1] + y(low) - 10, `${comma(low)} m`, `if it pulled up at ${comma(height)} m`));
          area.addEventListener('pointerleave', hide);
          g.append(area);
        }
      });
    });
  },
};

// Every place Wingman has flown on one map, seen from above, and where its flights hit the ground
async function flown(figure) {
  const { run, air } = await ready, canvas = figure.querySelector('canvas'), g = canvas.getContext('2d');
  const X = 5200, Z0 = -6700, Z1 = 6700, STEPS = [[900, '#0f3d7a'], [2000, '#3f7ab0'], [3500, '#7faac9'], [1e9, '#b7cfdf']];
  const shade = (m) => STEPS.find(([top]) => m < top)[1];
  new ResizeObserver(() => {
    const w = canvas.clientWidth, h = w * (Z1 - Z0) / (2 * X), d = Math.min(devicePixelRatio, 2);
    canvas.width = w * d;
    canvas.height = h * d;
    canvas.style.height = `${h}px`;
    g.setTransform(d, 0, 0, d, 0, 0);
    const at = (x, z) => [(x + X) / (2 * X) * w, (Z1 - z) / (Z1 - Z0) * h];
    g.fillStyle = '#eef4f6';
    g.fillRect(0, 0, w, h);
    g.beginPath();
    for (let k = -7000; k <= 7000; k += 1000) { const [x] = at(k, 0), [, y] = at(0, k); g.moveTo(x, 0); g.lineTo(x, h); g.moveTo(0, y); g.lineTo(w, y); }
    g.strokeStyle = '#d2dfe7';
    g.stroke();
    const order = Array.from({ length: air.length / 3 }, (_, i) => i * 3).sort((a, b) => air[b + 2] - air[a + 2]), size = Math.max(1, w / 640);
    for (const i of order) { const [x, y] = at(air[i], air[i + 1]); g.fillStyle = shade(air[i + 2]); g.fillRect(x, y, size, size); }
    g.beginPath();
    const r = Math.max(2.6, w / 230);
    for (const [cx, cz] of run.air.crashes) { const [x, y] = at(cx, cz); g.moveTo(x - r, y - r); g.lineTo(x + r, y + r); g.moveTo(x + r, y - r); g.lineTo(x - r, y + r); }
    g.strokeStyle = WINGMAN;
    g.lineWidth = Math.max(1.2, w / 560);
    g.stroke();
  }).observe(canvas);
}

export function start() {
  for (const figure of document.querySelectorAll('[data-chart]')) charts[figure.dataset.chart](figure);
  for (const figure of document.querySelectorAll('[data-flown]')) flown(figure);
}
