/**
 * 3 点ゲージ（panelInspection.ts）の回帰テスト。FEM・スキャンのメッシュで面ひずみを測れること。
 *   node --test frontend/tests/panelInspection.test.ts
 * （Node 22.6 以降。tests/test_cad_panel_inspection.py が pytest から呼ぶ）
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { SurfaceSampler, buildPatch, makeContext, modelAxes, patchEntry, patchValueAt, patchVertex, valueAt, valueAtPoint, type PanelCheckSettings } from '../src/components/cad/panelInspection.ts';

type Surf = (x: number, y: number) => number;

/** 乱数（再現できるように固定の種）。-1〜1。 */
function rng(seed: number): () => number {
  let s = seed >>> 0;
  return () => ((s = (Math.imul(s, 1664525) + 1013904223) >>> 0) / 4294967296 - 0.5) * 2;
}

/**
 * 正方形 [-half, half]² の上の面 z = f(x, y) を、STL と同じく三角形ごとに 3 頂点を持つメッシュにする。
 * size(x, y) は四分木の要素の大きさ（base から半分ずつ細かくする。つなぎ目の合わないぶら下がり節点ができる）。
 * rough は節点ごとの凹凸（同じ位置の節点は同じ値）。法線は同じ位置の頂点の面の法線の平均（ビューアの解析の法線の代わり）。
 */
function mesh(f: Surf, half: number, base: number, size: (x: number, y: number) => number, rough = 0, seed = 1) {
  const r = rng(seed);
  const noise = new Map<string, number>();
  const z = (x: number, y: number) => {
    const k = `${x},${y}`;
    let v = noise.get(k);
    if (v === undefined) noise.set(k, (v = rough * r()));
    return f(x, y) + v;
  };
  const tris: number[] = [];
  const rec = (x: number, y: number, s: number) => {
    if (s > size(x + s / 2, y + s / 2) * 1.01) {
      const h = s / 2;
      rec(x, y, h);
      rec(x + h, y, h);
      rec(x, y + h, h);
      rec(x + h, y + h, h);
      return;
    }
    const a = [x, y, z(x, y)];
    const b = [x + s, y, z(x + s, y)];
    const c = [x + s, y + s, z(x + s, y + s)];
    const d = [x, y + s, z(x, y + s)];
    tris.push(...a, ...b, ...c, ...a, ...c, ...d);
  };
  for (let x = -half; x < half; x += base) for (let y = -half; y < half; y += base) rec(x, y, base);
  const P = new Float32Array(tris);
  const I = new Uint32Array(P.length / 3).map((_, k) => k);
  // 同じ位置の頂点の面の法線の平均
  const acc = new Map<string, number[]>();
  const fn: number[][] = [];
  for (let t = 0; t < P.length / 9; t++) {
    const o = t * 9;
    const u = [P[o + 3] - P[o], P[o + 4] - P[o + 1], P[o + 5] - P[o + 2]];
    const v = [P[o + 6] - P[o], P[o + 7] - P[o + 1], P[o + 8] - P[o + 2]];
    const n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]];
    fn.push(n);
    for (let k = 0; k < 3; k++) {
      const key = `${P[o + k * 3]},${P[o + k * 3 + 1]}`;
      const s = acc.get(key) ?? [0, 0, 0];
      acc.set(key, [s[0] + n[0], s[1] + n[1], s[2] + n[2]]);
    }
  }
  const N = new Float32Array(P.length);
  for (let i = 0; i < P.length / 3; i++) {
    const s = acc.get(`${P[i * 3]},${P[i * 3 + 1]}`)!;
    const l = Math.hypot(s[0], s[1], s[2]) || 1;
    N.set([s[0] / l, s[1] / l, s[2] / l], i * 3);
  }
  return { sm: new SurfaceSampler({ positions: P, indices: I, normals: N }), P };
}

function gauge(sm: SurfaceSampler, extra: Partial<PanelCheckSettings> = {}) {
  const s: PanelCheckSettings = { kind: 'gauge', length: 100, width: 0, direction: 'y', side: 'low', reference: 'shape', edgeShrink: true, ...extra };
  return makeContext(sm, s, modelAxes(null, s)!, null, null, null, null);
}

/** (x, y) にいちばん近い頂点。 */
function vertexAt(P: Float32Array, x: number, y: number): number {
  let best = -1;
  let bd = Infinity;
  for (let i = 0; i < P.length / 3; i++) {
    const d = (P[i * 3] - x) ** 2 + (P[i * 3 + 1] - y) ** 2;
    if (d < bd) {
      bd = d;
      best = i;
    }
  }
  return best;
}

/** 中心から rMin〜rMax の頂点（stride ごと）の値。 */
function ring(ctx: ReturnType<typeof gauge>, P: Float32Array, rMin: number, rMax: number, stride = 3): number[] {
  const out: number[] = [];
  for (let i = 0; i < P.length / 3; i += stride) {
    const r = Math.hypot(P[i * 3], P[i * 3 + 1]);
    if (r >= rMin && r <= rMax) out.push(valueAt(ctx, i));
  }
  return out;
}

const dent = (A: number, sig: number): Surf => (x, y) => A * Math.exp(-(x * x + y * y) / (2 * sig * sig));
const plus = (...fs: Surf[]): Surf => (x, y) => fs.reduce((s, f) => s + f(x, y), 0);

test('adaptive 8 mm → 1 mm mesh: no surface is lost at the size boundaries', () => {
  // 帯状に 1 mm に細かくした、つなぎ目の合わないメッシュ。平らな所の値は 0、へこみは −0.05。
  const bands = (x: number, y: number) => ((Math.floor((x + 1000) / 23) + Math.floor((y + 1000) / 31)) % 3 === 0 ? 1 : 8);
  // へこみ（σ 6）の裾をゲージの端が拾わない、中心から 6σ + 50 より外の点で見る。
  const { sm, P } = mesh(plus((x) => -(x * x) / 6000, dent(-0.05, 6)), 160, 8, bands);
  const ctx = gauge(sm, { direction: 'auto' });
  assert.ok(Math.abs(valueAt(ctx, vertexAt(P, 0, 0)) + 0.05) < 0.003);
  const away = ring(ctx, P, 90, 105, 2);
  assert.ok(away.every(Number.isFinite), 'every point gets a value');
  // 古い実装では、見失った向きが捨てられて曲がった向き（+0.4）が残り、0.1〜0.4 が出ていた。
  for (const v of away) assert.ok(Math.abs(v) < 0.01, `value ${v}`);
});

test('node roughness of FEM results is smoothed by the pin radius', () => {
  const f = plus((x, y) => -(x * x + y * y) / 40000, dent(-0.05, 6));
  const { sm, P } = mesh(f, 160, 1, () => 1, 0.02, 3);
  const spread = (ctx: ReturnType<typeof gauge>) => {
    const v = ring(ctx, P, 90, 100, 7).filter(Number.isFinite).sort((a, b) => a - b);
    return (v[Math.floor(v.length * 0.95)] - v[Math.floor(v.length * 0.05)]) / 2;
  };
  const auto = spread(gauge(sm));
  const point = spread(gauge(sm, { smoothRadius: 0.01 }));
  assert.ok(point > 0.015, `1-point read picks up the roughness (${point})`);
  assert.ok(auto < 0.009, `auto pin radius smooths it (${auto})`);
  // へこみは残る（曲率の分 100²/8/20000 = 0.0625 を引いて −0.05）
  const d = valueAt(gauge(sm), vertexAt(P, 0, 0)) - 0.0625;
  assert.ok(Math.abs(d + 0.05) < 0.01, `dent ${d}`);
});

test('chord error of large elements on a curved surface is removed', () => {
  // 8 mm の要素の球（R 500）。三角形は弦なので、端のピンが面より低く読めて +0.013 ずれていた。
  const R = 500;
  const { sm, P } = mesh((x, y) => -(R - Math.sqrt(R * R - x * x - y * y)), 120, 8, () => 8);
  const exact = R - Math.sqrt(R * R - 50 * 50);
  const ctx = gauge(sm, { direction: 'x', edgeShrink: false });
  for (const [x, y] of [[0, 0], [12, -20], [-30, 8]]) {
    const v = valueAt(ctx, vertexAt(P, x, y));
    assert.ok(Math.abs(v - exact) < 0.002, `value ${v} vs ${exact}`);
  }
});

test('mesh-error spikes near the read points do not leak into the value', () => {
  // 1 mm メッシュで、測る点の近くの節点に ±0.1 の尖り（メッシュエラー・スキャンの外れ点）を入れる。
  const spikes = new Set(['0,1', '50,0', '-50,1', '1,-1']);
  const f: Surf = (x, y) => -(x * x + y * y) / 40000 + (spikes.has(`${x},${y}`) ? 0.1 : 0);
  const { sm, P } = mesh(f, 80, 1, () => 1);
  const v = valueAt(gauge(sm, { direction: 'x' }), vertexAt(P, 0, 0));
  assert.ok(Math.abs(v - 0.0625) < 0.004, `value ${v}`);
});

test('a clean mesh gives the same values with the pin radius as without', () => {
  const { sm, P } = mesh(plus((x) => -(x * x) / 6000, dent(-0.05, 15)), 120, 2, () => 2);
  for (const [x, y] of [[0, 0], [30, 10], [-60, 40]]) {
    const i = vertexAt(P, x, y);
    const a = valueAt(gauge(sm, { direction: 'auto' }), i);
    const b = valueAt(gauge(sm, { direction: 'auto', smoothRadius: 0.01 }), i);
    assert.ok(Math.abs(a - b) < 0.002, `${a} vs ${b}`);
  }
});

test('smoothed curvature: a quadric fit recovers the curvature of a noisy scan', () => {
  // R 500 の球（凸 = 正なので k1 = k2 = 1/500）を 0.5 mm の格子にして、ノイズ ±0.01 を入れる（スキャンのつもり）。
  const R = 500;
  const { sm, P } = mesh((x, y) => -(R - Math.sqrt(R * R - x * x - y * y)), 40, 0.5, () => 0.5, 0.01, 7);
  const out = new Float64Array(2);
  const vals: number[] = [];
  for (const [x, y] of [[0, 0], [10, -5], [-12, 8], [5, 15]]) {
    assert.ok(sm.curvatureAt(vertexAt(P, x, y), 6, out));
    vals.push(out[0], out[1]);
  }
  for (const k of vals) assert.ok(Math.abs(k - 1 / R) < 0.25 / R, `k ${k} vs ${1 / R}`);
  // 半径の中の頂点が足りなければ求めない（読み込み時の値を使う）
  assert.equal(sm.curvatureAt(vertexAt(P, 0, 0), 0.3, out), false);
});

test('smoothed curvature: sign and principal directions on a cylinder', () => {
  // 外へふくらむ円柱（R 200、x の向きに曲がる）: k1 = 1/200、k2 = 0
  const { sm, P } = mesh((x) => -(200 - Math.sqrt(200 * 200 - x * x)), 30, 1, () => 1);
  const out = new Float64Array(2);
  assert.ok(sm.curvatureAt(vertexAt(P, 3, -4), 5, out));
  assert.ok(Math.abs(out[0] - 1 / 200) < 0.0002, `k1 ${out[0]}`);
  assert.ok(Math.abs(out[1]) < 0.0002, `k2 ${out[1]}`);
});

/**
 * CAD（B-rep。面の番号を持つ）の面: 球（R 500）を 10 mm 幅の帯の面に分け、x = 23〜27 に面の隙間（縫い合わされていない
 * IGES のパッチの間のすき間のつもり）を空け、15 mm 下に別の平らな面（大きな三角形 2 つ）を置く。
 */
function brepWithGap() {
  const R = 500;
  const f = (x: number, y: number) => -(R - Math.sqrt(R * R - x * x - y * y));
  const faces: number[][] = [];
  const s = 2;
  for (let x0 = -60; x0 < 60; x0 += 10) {
    const tris: number[] = [];
    for (let x = x0; x < x0 + 10; x += s) {
      if (x + s > 23 && x < 27) continue;
      for (let y = -60; y < 60; y += s) {
        const a = [x, y, f(x, y)];
        const b = [x + s, y, f(x + s, y)];
        const c = [x + s, y + s, f(x + s, y + s)];
        const d = [x, y + s, f(x, y + s)];
        tris.push(...a, ...b, ...c, ...a, ...c, ...d);
      }
    }
    faces.push(tris);
  }
  faces.push([-80, -80, -15, 80, -80, -15, 80, 80, -15, -80, -80, -15, 80, 80, -15, -80, 80, -15]);
  const all = faces.flat();
  const P = new Float32Array(all);
  const I = new Uint32Array(P.length / 3).map((_, k) => k);
  const N = new Float32Array(P.length);
  for (let i = 0; i < P.length / 3; i++) {
    const x = P[i * 3];
    const y = P[i * 3 + 1];
    if (P[i * 3 + 2] === -15) N.set([0, 0, 1], i * 3);
    else {
      const l = R;
      N.set([-x / l, -y / l, Math.sqrt(R * R - x * x - y * y) / l], i * 3);
    }
  }
  const faceRanges: [number, number][] = [];
  let start = 0;
  for (const t of faces) {
    faceRanges.push([start, t.length / 9]);
    start += t.length / 9;
  }
  return { sm: new SurfaceSampler({ positions: P, indices: I, normals: N, faceRanges, brep: true }), P, exact: R - Math.sqrt(R * R - 50 * 50) };
}

test('CAD faces: a read across a gap between unsewn patches does not land on another face below', () => {
  const { sm, P, exact } = brepWithGap();
  const ctx = gauge(sm, { direction: 'x', edgeShrink: false });
  // x = 0 から +25 の読みが隙間に落ちる。前は 15 mm 下の面を読み、−15 前後の値になっていた。
  for (const [x, y] of [[0, 0], [0, 20], [-2, -30]]) {
    const v = valueAt(ctx, vertexAt(P, x, y));
    assert.ok(Math.abs(v - exact) < 0.05, `value ${v} vs ${exact}`);
  }
});

test('mesh faces (STL planar regions) are not treated as CAD faces', () => {
  const { P } = brepWithGap();
  const I = new Uint32Array(P.length / 3).map((_, k) => k);
  const sm = new SurfaceSampler({ positions: P, indices: I, normals: null, faceRanges: [[0, I.length / 3]] });
  assert.equal(sm.brep, false);
  assert.ok(sm.triFace !== null);
});

/**
 * CAD（B-rep）の平らな面: 角にしか頂点の無い 2 枚の大きな三角形の板（x = 0〜200、z = 0）と、x = 200 で上へ折れた板。
 * 細かい面（辺の長さの中央値を小さくする）を離れた所に置く。
 */
function brepPlates() {
  const tris: number[] = [];
  const ranges: [number, number][] = [];
  const face = (list: number[][]) => {
    ranges.push([tris.length / 9, list.length / 3]);
    for (const p of list) tris.push(...p);
  };
  const fine: number[][] = [];
  for (let x = -140; x < -100; x += 2)
    for (let y = 0; y < 40; y += 2) fine.push([x, y, 0], [x + 2, y, 0], [x + 2, y + 2, 0], [x, y, 0], [x + 2, y + 2, 0], [x, y + 2, 0]);
  face(fine);
  face([[0, 0, 0], [200, 0, 0], [200, 100, 0], [0, 0, 0], [200, 100, 0], [0, 100, 0]]);
  face([[200, 0, 0], [300, 0, 50], [300, 100, 50], [200, 0, 0], [300, 100, 50], [200, 100, 0]]);
  return { sm: new SurfaceSampler({ positions: new Float32Array(tris), indices: new Uint32Array(tris.length / 3).map((_, k) => k), normals: null, faceRanges: ranges, brep: true }) };
}

test('CAD faces: large flat triangles are read in their middle and split into a patch for the values', () => {
  const { sm } = brepPlates();
  const s: PanelCheckSettings = { kind: 'gauge', length: 25, width: 0, direction: 'x', side: 'low', reference: 'shape', edgeShrink: true };
  const ctx = makeContext(sm, s, modelAxes(null, s)!, null, null, null, null);
  // 近くに頂点の無い板の中ほどでも読める（前は値なし）。
  assert.ok(Math.abs(valueAtPoint(ctx, [100, 50, 0], [0, 0, 1])) < 1e-6);
  // 折れ目の近くは凹（負）。
  assert.ok(valueAtPoint(ctx, [195, 50, 0], [0, 0, 1]) < -0.5);
  const patch = buildPatch(sm, new Set([1, 2]), 5);
  assert.ok(patch);
  assert.equal(patch.tris.length, 4);
  const P = patch.positions;
  const N = patch.normals;
  for (let v = 0; v < patch.values.length; v++) patch.values[v] = valueAtPoint(ctx, [P[v * 3], P[v * 3 + 1], P[v * 3 + 2]], [N[v * 3], N[v * 3 + 1], N[v * 3 + 2]]);
  let flat = 0;
  for (let v = 0; v < patch.values.length; v++) {
    const x = P[v * 3];
    if (x > 20 && x < 180) {
      assert.ok(Math.abs(patch.values[v]) < 1e-6, `x=${x}: ${patch.values[v]}`);
      flat++;
    }
  }
  assert.ok(flat > 100);
  // 元の三角形の重心座標から、上掛けの頂点の値がそのまま読める。
  const e = patchEntry(patch, patch.tris[0]);
  const n = patch.divs[e];
  const vtx = patchVertex(patch.starts[e], n, 3, 2);
  assert.equal(patchValueAt(patch, e, 3 / n, 2 / n), patch.values[vtx]);
  // CAD でなければ上掛けは作らない。
  assert.equal(buildPatch(new SurfaceSampler({ positions: sm.pos, indices: sm.idx, normals: null }), null, 5), null);
});
