/**
 * 3 点ゲージ（面ひずみ解析）が実データでうまく出ない原因を切り分ける診断スクリプト。
 * ビューアと同じ計算（frontend/src/components/cad/panelInspection.ts）を STL に直接当てて、次を標準出力に出す。
 *
 *   1. メッシュ: 三角形数・辺の長さの分布・外形
 *   2. 三角形の向き: 隣どうしで巻き方向が逆の辺の数（混在すると法線が乱れ、値がまだらになる）、法線の平均の向き
 *   3. 開いた辺: 縁・割れ目・ぶら下がり節点（T 字の継ぎ目）の量の目安
 *   4. 面の読み取り: 三角形の上のランダムな点を法線の線で読み直して、読めない（面を見失う）割合
 *   5. ゲージ値: 向き（auto / x / y / z）・縁で縮める有無・ピッチ・ピンの当てはめの有無を変えたときの分布
 *      ピッチを半分にすると、形の曲率による分は 1/4 になり、局所的なへこみはあまり変わらない。
 *      ピンの当てはめ（自動）と 1 点読みの差が、節点の凹凸・スキャンのノイズの分。
 *
 * 使い方（Node 22.6 以降。型の除去で .ts をそのまま動かす）:
 *   node tools/panel_gauge_diag.ts <file.stl> [ピッチ mm=100] [サンプル点数=3000]
 */

import { readFileSync } from 'node:fs';
import { SurfaceSampler, makeContext, modelAxes, valueAt, type PanelCheckSettings } from '../frontend/src/components/cad/panelInspection.ts';

const [, , file, pitchArg, sampleArg] = process.argv;
if (!file) {
  console.error('usage: node tools/panel_gauge_diag.ts <file.stl> [pitch=100] [samples=3000]');
  process.exit(1);
}
const PITCH = Number(pitchArg ?? 100);
const SAMPLES = Number(sampleArg ?? 3000);

// ---- STL の読み込み（三角形ごとに 3 頂点。ビューアの mesh と同じ並び） ----
/** 頂点（三角形ごとに 3 つ）と、ファイルに書かれた三角形の法線（facet normal）。 */
function readStl(path: string): { pos: Float32Array; stored: Float32Array } {
  const buf = readFileSync(path);
  if (buf.length >= 84) {
    const n = buf.readUInt32LE(80);
    if (84 + n * 50 === buf.length) {
      const pos = new Float32Array(n * 9);
      const stored = new Float32Array(n * 3);
      for (let t = 0; t < n; t++) {
        for (let k = 0; k < 3; k++) stored[t * 3 + k] = buf.readFloatLE(84 + t * 50 + k * 4);
        for (let k = 0; k < 9; k++) pos[t * 9 + k] = buf.readFloatLE(84 + t * 50 + 12 + k * 4);
      }
      return { pos, stored };
    }
  }
  const text = buf.toString('latin1');
  const nums: number[] = [];
  for (const m of text.matchAll(/vertex\s+(\S+)\s+(\S+)\s+(\S+)/g)) nums.push(Number(m[1]), Number(m[2]), Number(m[3]));
  const ns: number[] = [];
  for (const m of text.matchAll(/facet\s+normal\s+(\S+)\s+(\S+)\s+(\S+)/g)) ns.push(Number(m[1]), Number(m[2]), Number(m[3]));
  return { pos: new Float32Array(nums), stored: new Float32Array(ns) };
}

const { pos: P, stored: STORED } = readStl(file);
const nTri = P.length / 9;
const I = new Uint32Array(nTri * 3).map((_, k) => k);

// ---- 同じ位置の頂点をまとめる（src/cad/analysis.py の weld と同じく、座標が完全に一致するもの） ----
const keyOf = (i: number) => `${P[i * 3]},${P[i * 3 + 1]},${P[i * 3 + 2]}`;
const welded = new Map<string, number>();
const wid = new Int32Array(nTri * 3);
for (let i = 0; i < nTri * 3; i++) {
  const k = keyOf(i);
  let w = welded.get(k);
  if (w === undefined) welded.set(k, (w = welded.size));
  wid[i] = w;
}
const nW = welded.size;

// ---- 三角形の法線と、折れ目 40° の頂点法線（src/cad/analysis.py の crease_normals と同じ考え方） ----
const fn = new Float64Array(nTri * 3);
for (let t = 0; t < nTri; t++) {
  const o = t * 9;
  const ux = P[o + 3] - P[o], uy = P[o + 4] - P[o + 1], uz = P[o + 5] - P[o + 2];
  const vx = P[o + 6] - P[o], vy = P[o + 7] - P[o + 1], vz = P[o + 8] - P[o + 2];
  fn[t * 3] = uy * vz - uz * vy;
  fn[t * 3 + 1] = uz * vx - ux * vz;
  fn[t * 3 + 2] = ux * vy - uy * vx;
}
const vtStart = new Int32Array(nW + 1);
for (let i = 0; i < nTri * 3; i++) vtStart[wid[i] + 1]++;
for (let w = 0; w < nW; w++) vtStart[w + 1] += vtStart[w];
const vtItems = new Int32Array(nTri * 3);
{
  const fill = vtStart.slice(0, nW);
  for (let i = 0; i < nTri * 3; i++) vtItems[fill[wid[i]]++] = (i / 3) | 0;
}
const COS40 = Math.cos((40 * Math.PI) / 180);
const N = new Float32Array(nTri * 9);
for (let i = 0; i < nTri * 3; i++) {
  const t0 = (i / 3) | 0;
  const a = [fn[t0 * 3], fn[t0 * 3 + 1], fn[t0 * 3 + 2]];
  const la = Math.hypot(a[0], a[1], a[2]) || 1;
  let sx = 0, sy = 0, sz = 0;
  for (let k = vtStart[wid[i]]; k < vtStart[wid[i] + 1]; k++) {
    const t = vtItems[k];
    const lb = Math.hypot(fn[t * 3], fn[t * 3 + 1], fn[t * 3 + 2]) || 1;
    if ((a[0] * fn[t * 3] + a[1] * fn[t * 3 + 1] + a[2] * fn[t * 3 + 2]) / (la * lb) < COS40) continue;
    sx += fn[t * 3]; sy += fn[t * 3 + 1]; sz += fn[t * 3 + 2];
  }
  const l = Math.hypot(sx, sy, sz) || 1;
  N[i * 3] = sx / l; N[i * 3 + 1] = sy / l; N[i * 3 + 2] = sz / l;
}

const pct = (a: number[], p: number) => a[Math.min(a.length - 1, Math.max(0, Math.round(p * (a.length - 1))))];
const f4 = (v: number) => (Number.isFinite(v) ? v.toFixed(4) : 'NaN');

// ---- 1. メッシュ ----
{
  const lens: number[] = [];
  const step = Math.max(1, Math.floor(nTri / 200000));
  for (let t = 0; t < nTri; t += step) for (let e = 0; e < 3; e++) {
    const a = t * 9 + e * 3, b = t * 9 + ((e + 1) % 3) * 3;
    lens.push(Math.hypot(P[a] - P[b], P[a + 1] - P[b + 1], P[a + 2] - P[b + 2]));
  }
  lens.sort((x, y) => x - y);
  const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i < P.length; i += 3) for (let k = 0; k < 3; k++) { lo[k] = Math.min(lo[k], P[i + k]); hi[k] = Math.max(hi[k], P[i + k]); }
  console.log(`[1] mesh: triangles=${nTri} welded vertices=${nW}`);
  console.log(`    edge length p1=${f4(pct(lens, 0.01))} p25=${f4(pct(lens, 0.25))} median=${f4(pct(lens, 0.5))} p75=${f4(pct(lens, 0.75))} p95=${f4(pct(lens, 0.95))} p99=${f4(pct(lens, 0.99))}`);
  console.log(`    bbox min=(${lo.map(f4).join(', ')}) max=(${hi.map(f4).join(', ')})`);
}

// ---- 2・3. 巻き方向・開いた辺 ----
{
  // 辺（まとめた頂点の組）→ その辺を a→b の向きで通る数・b→a の向きで通る数
  const edges = new Map<string, [number, number]>();
  for (let t = 0; t < nTri; t++) for (let e = 0; e < 3; e++) {
    const a = wid[t * 3 + e], b = wid[t * 3 + ((e + 1) % 3)];
    if (a === b) continue;
    const k = a < b ? `${a},${b}` : `${b},${a}`;
    let c = edges.get(k);
    if (!c) edges.set(k, (c = [0, 0]));
    c[a < b ? 0 : 1]++;
  }
  let manifold = 0, flipped = 0, open = 0, nonManifold = 0, openLen = 0;
  for (const [k, c] of edges) {
    const n = c[0] + c[1];
    if (n === 1) open++;
    else if (n === 2) {
      manifold++;
      if (c[0] !== 1) flipped++;
    } else nonManifold++;
  }
  // 開いた辺の長さの合計（縁の長さ + 割れ目・ぶら下がり節点の継ぎ目）
  {
    const wpos = new Float64Array(nW * 3);
    for (let i = 0; i < nTri * 3; i++) { wpos[wid[i] * 3] = P[i * 3]; wpos[wid[i] * 3 + 1] = P[i * 3 + 1]; wpos[wid[i] * 3 + 2] = P[i * 3 + 2]; }
    for (const [k, c] of edges) if (c[0] + c[1] === 1) {
      const [a, b] = k.split(',').map(Number);
      openLen += Math.hypot(wpos[a * 3] - wpos[b * 3], wpos[a * 3 + 1] - wpos[b * 3 + 1], wpos[a * 3 + 2] - wpos[b * 3 + 2]);
    }
  }
  console.log(`[2] winding: shared edges=${manifold}, of which neighbours wound the OPPOSITE way=${flipped} (${((100 * flipped) / Math.max(1, manifold)).toFixed(2)}%)  ← 0% でなければ三角形の向きが混在`);
  let ax = 0, ay = 0, az = 0;
  for (let t = 0; t < nTri; t++) { ax += fn[t * 3]; ay += fn[t * 3 + 1]; az += fn[t * 3 + 2]; }
  const al = Math.hypot(ax, ay, az) || 1;
  let agree = 0, area = 0;
  for (let t = 0; t < nTri; t++) {
    const a = Math.hypot(fn[t * 3], fn[t * 3 + 1], fn[t * 3 + 2]);
    area += a;
    if (fn[t * 3] * ax + fn[t * 3 + 1] * ay + fn[t * 3 + 2] * az > 0) agree += a;
  }
  console.log(`    mean normal (area weighted)=(${f4(ax / al)}, ${f4(ay / al)}, ${f4(az / al)})  area facing it=${((100 * agree) / area).toFixed(1)}%  ← 車の外側を向いているか確認（内向きなら凸が負＝凹に出る）`);
  // ファイルに書かれた法線と、頂点の並び順（巻き方向）から求めた法線が逆かどうか。
  // Locohane は巻き方向から表裏を決める（ファイルの法線は使わない）。GOM 等がファイルの法線を使っていれば、表裏が食い違う。
  if (STORED.length === nTri * 3) {
    let same = 0, opposite = 0, zero = 0;
    for (let t = 0; t < nTri; t++) {
      const s = [STORED[t * 3], STORED[t * 3 + 1], STORED[t * 3 + 2]];
      const ls = Math.hypot(s[0], s[1], s[2]);
      const lf = Math.hypot(fn[t * 3], fn[t * 3 + 1], fn[t * 3 + 2]);
      if (!(ls > 0) || !(lf > 0)) { zero++; continue; }
      if ((s[0] * fn[t * 3] + s[1] * fn[t * 3 + 1] + s[2] * fn[t * 3 + 2]) / (ls * lf) >= 0) same++;
      else opposite++;
    }
    console.log(`    stored facet normal vs winding: same=${same} OPPOSITE=${opposite} (zero/unset=${zero})  ← OPPOSITE が多ければ、GOM（ファイルの法線）と Locohane（巻き方向）で表裏が逆`);
  }
  // 小さい・潰れた三角形と、隣の三角形との折れ角（メッシュエラーの目安）。
  {
    let degenerate = 0;
    const lensMed = (() => { const l: number[] = []; for (let t = 0; t < nTri; t += Math.max(1, Math.floor(nTri / 50000))) { const o = t * 9; l.push(Math.hypot(P[o] - P[o + 3], P[o + 1] - P[o + 4], P[o + 2] - P[o + 5])); } l.sort((a, b) => a - b); return l[l.length >> 1] || 1; })();
    for (let t = 0; t < nTri; t++) if (Math.hypot(fn[t * 3], fn[t * 3 + 1], fn[t * 3 + 2]) < lensMed * lensMed * 1e-4) degenerate++;
    const fold = [0, 0, 0];
    for (const [k, c] of edges) {
      if (c[0] + c[1] !== 2) continue;
      const [a, b] = k.split(',').map(Number);
      // 辺 a-b を持つ 2 つの三角形（a につながる三角形のうち b も持つもの）
      const ts: number[] = [];
      for (let q = vtStart[a]; q < vtStart[a + 1] && ts.length < 2; q++) {
        const t = vtItems[q];
        if (wid[t * 3] === b || wid[t * 3 + 1] === b || wid[t * 3 + 2] === b) ts.push(t);
      }
      if (ts.length < 2) continue;
      const [t1, t2] = ts;
      const l1 = Math.hypot(fn[t1 * 3], fn[t1 * 3 + 1], fn[t1 * 3 + 2]), l2 = Math.hypot(fn[t2 * 3], fn[t2 * 3 + 1], fn[t2 * 3 + 2]);
      if (!(l1 > 0) || !(l2 > 0)) continue;
      const cos = (fn[t1 * 3] * fn[t2 * 3] + fn[t1 * 3 + 1] * fn[t2 * 3 + 1] + fn[t1 * 3 + 2] * fn[t2 * 3 + 2]) / (l1 * l2);
      if (cos < Math.cos((30 * Math.PI) / 180)) fold[0]++;
      if (cos < Math.cos((60 * Math.PI) / 180)) fold[1]++;
      if (cos < 0) fold[2]++;
    }
    console.log(`    tiny/degenerate triangles=${degenerate}  neighbour bend >30deg=${fold[0]} >60deg=${fold[1]} >90deg (folded back)=${fold[2]}  ← 外板のなめらかな面なら >90deg は 0 のはず`);
  }
  console.log(`[3] open edges=${open} (total length=${openLen.toFixed(1)}), non-manifold edges=${nonManifold}  ← 外周の長さより大幅に長ければ、内部に割れ目・T 字の継ぎ目がある`);
}

// ---- 4. 面の読み取り ----
const sm = new SurfaceSampler({ positions: P, indices: I, normals: N });
let seed = 12345;
const rnd = () => ((seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 4294967296);
{
  let miss = 0, wrong = 0, tried = 0;
  const lateral = [0, 0.5, 2, 5];
  const missBy = lateral.map(() => 0);
  for (let s = 0; s < 4000; s++) {
    const t = Math.floor(rnd() * nTri);
    const o = t * 9;
    let u = rnd(), v = rnd();
    if (u + v > 1) { u = 1 - u; v = 1 - v; }
    const w = 1 - u - v;
    const q = [0, 1, 2].map((k) => w * P[o + k] + u * P[o + 3 + k] + v * P[o + 6 + k]);
    const l = Math.hypot(fn[t * 3], fn[t * 3 + 1], fn[t * 3 + 2]);
    if (!(l > 0)) continue;
    const n = [fn[t * 3] / l, fn[t * 3 + 1] / l, fn[t * 3 + 2] / l];
    tried++;
    const eps = sm.edge * 0.05;
    const h = sm.heightAt(q[0] + n[0] * eps, q[1] + n[1] * eps, q[2] + n[2] * eps, n[0], n[1], n[2]);
    if (!Number.isFinite(h)) miss++;
    else if (Math.abs(h + eps) > sm.edge * 0.01) wrong++;
    // どの三角形の大きさで見失うか（三角形の長い辺の長さ）
    const L = Math.max(
      Math.hypot(P[o] - P[o + 3], P[o + 1] - P[o + 4], P[o + 2] - P[o + 5]),
      Math.hypot(P[o + 3] - P[o + 6], P[o + 4] - P[o + 7], P[o + 5] - P[o + 8]),
      Math.hypot(P[o + 6] - P[o], P[o + 7] - P[o + 1], P[o + 8] - P[o + 2])
    );
    if (!Number.isFinite(h)) for (let k = lateral.length - 1; k >= 0; k--) if (L >= lateral[k] * sm.edge) { missBy[k]++; break; }
  }
  console.log(`[4] surface reads on random points of triangles: tried=${tried} miss=${miss} (${((100 * miss) / tried).toFixed(2)}%) wrong height=${wrong}  ← 0% でなければ面を見失っている（断面が途中で切れる）`);
  console.log(`    misses by triangle size (longest edge / median edge): <0.5:${missBy[0]} 0.5-2:${missBy[1]} 2-5:${missBy[2]} >=5:${missBy[3]}  (median edge=${f4(sm.edge)})`);
}

// ---- 5. ゲージ値 ----
{
  // 外周からピッチの半分以上内側の点だけを使いたいが、縁は分からないので、「縮めない」で値が出た点を内側とみなす。
  const nV = P.length / 3;
  const picks: number[] = [];
  for (let s = 0; s < SAMPLES; s++) picks.push(Math.floor(rnd() * nV));
  const runCase = (label: string, extra: Partial<PanelCheckSettings>) => {
    const s: PanelCheckSettings = { kind: 'gauge', length: PITCH, width: 0, direction: 'auto', side: 'low', reference: 'shape', edgeShrink: true, ...extra };
    const axes = modelAxes(null, s);
    if (!axes) return [] as number[];
    const ctx = makeContext(sm, s, axes, null, null, null, null);
    const vals = picks.map((v) => valueAt(ctx, v));
    const f = vals.filter(Number.isFinite).sort((a, b) => a - b);
    const over = f.filter((v) => Math.abs(v) > 0.01).length;
    console.log(
      `    ${label.padEnd(30)} n=${f.length}/${vals.length} p1=${f4(pct(f, 0.01))} p10=${f4(pct(f, 0.1))} median=${f4(pct(f, 0.5))} p90=${f4(pct(f, 0.9))} p99=${f4(pct(f, 0.99))} |v|>0.01: ${((100 * over) / Math.max(1, f.length)).toFixed(1)}%`
    );
    return vals;
  };
  console.log(`[5] gauge values on ${SAMPLES} random vertices (pitch=${PITCH})`);
  const shrink = runCase('auto, shrink at edges', {});
  const full = runCase('auto, no shrink', { edgeShrink: false });
  runCase('x only, no shrink', { direction: 'x', edgeShrink: false });
  runCase('y only, no shrink', { direction: 'y', edgeShrink: false });
  runCase('z only, no shrink', { direction: 'z', edgeShrink: false });
  runCase(`auto, no shrink, pitch=${PITCH / 2}`, { edgeShrink: false, length: PITCH / 2 });
  // ピンの当てはめをしない（三角形の上の 1 点で読む。0 は自動なので、とても小さい半径にする）。自動との差が節点の凹凸・ノイズの分。
  runCase('auto, no shrink, 1-point read', { edgeShrink: false, smoothRadius: 1e-9 });
  let shrunk = 0;
  for (let i = 0; i < picks.length; i++) if (Number.isFinite(shrink[i]) && !Number.isFinite(full[i])) shrunk++;
  console.log(`    points that only got a value by shrinking the pitch: ${shrunk}/${picks.length}  ← 縁から遠い点でも多ければ、途中で面を見失って短いゲージになっている`);
}
