// A made-up delta-canard fighter, drawn as paper faces with inked edges. Not the game's model.
// Nose toward -z, up +y, two units long. set() moves the parts the log knows about.
import * as THREE from 'three';
import { LineSegments2 } from './vendor/three/lines/LineSegments2.js';
import { LineSegmentsGeometry } from './vendor/three/lines/LineSegmentsGeometry.js';

// Skin over a row of cross-sections that all have the same number of points
function loft(sections, caps = true) {
  const pos = [];
  const tri = (a, b, c) => pos.push(...a, ...b, ...c);
  const ring = ([z, pts]) => pts.map(([x, y]) => [x, y, z]);
  for (let s = 1; s < sections.length; s++) {
    const a = ring(sections[s - 1]), b = ring(sections[s]);
    for (let i = 0; i < a.length; i++) {
      const j = (i + 1) % a.length;
      tri(a[i], b[i], b[j]);
      tri(a[i], b[j], a[j]);
    }
  }
  if (caps) {
    const front = ring(sections[0]), back = ring(sections.at(-1));
    for (let i = 1; i < front.length - 1; i++) {
      tri(front[0], front[i], front[i + 1]);
      tri(back[0], back[i + 1], back[i]);
    }
  }
  return finish(pos);
}

function plate(points) {
  const pos = [];
  for (let i = 1; i < points.length - 1; i++) pos.push(...points[0], ...points[i], ...points[i + 1]);
  return finish(pos);
}

function finish(pos) {
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  g.computeVertexNormals();
  return g;
}

const eight = (w, top, bottom, c = 0.45) => {
  const h = top - bottom, a = top - h * 0.3, b = bottom + h * 0.3;
  return [[-w * c, top], [w * c, top], [w, a], [w, b], [w * c, bottom], [-w * c, bottom], [-w, b], [-w, a]];
};
const box = (w, top, bottom) => [[-w, top], [w, top], [w, bottom], [-w, bottom]];
const mirror = (points) => points.map(([x, y, z]) => [-x, y, z]);

export function makeJet(inkLine) {
  const jet = new THREE.Group();
  const paper = face('#fdfefe'), glass = face('#8fb2d6'), dark = face('#5b7391'), mark = face('#b5125f');
  const skin = (geometry, material, angle = 24, parent = jet) => {
    const mesh = new THREE.Mesh(geometry, material);
    const edges = new LineSegments2(
      new LineSegmentsGeometry().fromEdgesGeometry(new THREE.EdgesGeometry(geometry, angle)), inkLine);
    mesh.add(edges);
    parent.add(mesh);
    return mesh;
  };
  const both = (points, material, parent) => [points, mirror(points)].map((p) => skin(plate(p), material, 1, parent));

  skin(loft([
    [-1.0, eight(0.006, 0.004, -0.01)], [-0.86, eight(0.032, 0.03, -0.034)], [-0.64, eight(0.058, 0.06, -0.062)],
    [-0.36, eight(0.082, 0.09, -0.088)], [0.0, eight(0.108, 0.104, -0.104)], [0.44, eight(0.112, 0.1, -0.1)],
    [0.8, eight(0.084, 0.084, -0.076)], [0.93, eight(0.07, 0.07, -0.064)],
  ], false), paper, 30);
  skin(loft([[0.93, eight(0.07, 0.07, -0.064)], [1.0, eight(0.055, 0.056, -0.05)]]), dark, 30);
  skin(loft([
    [-0.66, eight(0.02, 0.066, 0.05)], [-0.54, eight(0.043, 0.122, 0.06)], [-0.42, eight(0.05, 0.148, 0.07)],
    [-0.28, eight(0.046, 0.14, 0.08)], [-0.08, eight(0.03, 0.112, 0.09)],
  ]), glass, 30);
  skin(loft([[-0.4, box(0.066, -0.09, -0.166)], [-0.1, box(0.076, -0.09, -0.166)], [0.34, box(0.05, -0.09, -0.11)]]), paper);
  skin(plate([[-0.056, -0.098, -0.402], [0.056, -0.098, -0.402], [0.056, -0.158, -0.402], [-0.056, -0.158, -0.402]]), dark, 1);

  both([[0.1, 0.0, -0.12], [0.33, -0.006, 0.34], [0.57, -0.012, 0.6], [0.57, -0.012, 0.7], [0.1, 0.0, 0.8]], paper);
  both([[0.115, 0.002, 0.7], [0.55, -0.01, 0.62], [0.55, -0.01, 0.64], [0.115, 0.002, 0.72]], paper);
  both([[0.075, 0.05, -0.46], [0.275, 0.082, -0.24], [0.275, 0.082, -0.18], [0.085, 0.05, -0.2]], paper);
  both([[0.052, -0.09, 0.62], [0.088, -0.2, 0.74], [0.088, -0.2, 0.84], [0.052, -0.08, 0.86]], paper);
  skin(plate([[0, 0.092, 0.26], [0, 0.29, 0.62], [0, 0.29, 0.9], [0, 0.076, 0.92]]), paper, 1);
  skin(plate([[0, 0.29, 0.62], [0, 0.39, 0.8], [0, 0.39, 0.94], [0, 0.29, 0.9]]), mark, 1);

  // Up to four missiles on the rails: as many as Wingman last read off the counter
  const rails = [0.42, -0.42, 0.26, -0.26].map((x) => {
    const rail = new THREE.Group();
    rail.position.set(x, -0.045, Math.abs(x) > 0.3 ? 0.5 : 0.3);
    const r = 0.0125;
    skin(loft([[-0.2, eight(0.002, 0.002, -0.002)], [-0.15, eight(r, r, -r)], [0.2, eight(r, r, -r)]]), paper, 40, rail);
    skin(plate([[-0.04, 0, 0.12], [0.04, 0, 0.12], [0.04, 0, 0.19], [-0.04, 0, 0.19]]), paper, 1, rail);
    jet.add(rail);
    return rail;
  });

  const brakes = [1, -1].map((side) => {
    const hinge = new THREE.Group();
    hinge.position.set(side * 0.062, 0.098, 0.4);
    hinge.rotation.z = -side * 0.5;
    const petal = new THREE.Group();
    skin(plate([[-0.045, 0, 0], [0.045, 0, 0], [0.038, 0, 0.24], [-0.038, 0, 0.24]]), mark, 1, petal);
    hinge.add(petal);
    jet.add(hinge);
    return petal;
  });

  const flame = new THREE.Group();
  flame.position.set(0, 0.003, 1.0);
  for (const [r, len, color, opacity] of [[0.05, 0.62, '#b5125f', 0.42], [0.03, 0.34, '#ffffff', 0.9]]) {
    const cone = new THREE.Mesh(
      new THREE.ConeGeometry(r, len, 10, 1, true).rotateX(Math.PI / 2).translate(0, 0, len / 2),
      new THREE.MeshBasicMaterial({ color, transparent: true, opacity, side: THREE.DoubleSide, depthWrite: false }));
    flame.add(cone);
  }
  jet.add(flame);

  let burn = 0, brake = 0;
  jet.userData.set = ({ missiles, burner, airbrake, seconds, still }) => {
    rails.forEach((rail, i) => { rail.visible = i < missiles; });
    const k = still ? 1 : 0.16;
    burn += ((burner ? 1 : 0) - burn) * k;
    brake += ((airbrake ? 1 : 0) - brake) * k;
    flame.visible = burn > 0.03;
    flame.scale.set(1, 1, burn * (still ? 1 : 0.9 + 0.16 * Math.sin(seconds * 47) + 0.08 * Math.sin(seconds * 71)) || 0.001);
    brakes.forEach((hinge) => { hinge.visible = brake > 0.03; hinge.rotation.x = -brake * 0.95; });
  };
  return jet;
}

function face(color) {
  return new THREE.MeshLambertMaterial({
    color, side: THREE.DoubleSide, flatShading: true, polygonOffset: true, polygonOffsetFactor: 1.5, polygonOffsetUnits: 1.5,
  });
}
