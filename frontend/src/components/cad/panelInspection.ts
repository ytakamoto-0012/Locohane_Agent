/**
 * 外板の面ひずみの解析（3 点ゲージ・砥石）。自動車のドア・フード等の外観検査で、プレス品の面を検査具でなぞる作業を
 * 表示用の三角形の上で再現する（ZEISS INSPECT〔旧 GOM Inspect〕の Surface Defect Map、AutoForm・JSTAMP の
 * Three Point Gauging / 仮想ストーニングと同じ考え方）。three.js は使わない（CadViewerBar.tsx から呼ぶ）。
 *
 * - 3 点ゲージ: 長さ L の定規の両端の 2 本の支えのピンを面に当て、真ん中のピン（ダイヤルゲージ）の高さを読む。
 *   値 = 中央の高さ − 両端の高さの平均（面の外向きの法線の向きが正）。凸 = 正、凹（へこみ・面落ち）= 負。
 * - 砥石: 長さ L・幅 W のまっすぐな砥石を面に外側から当てたとき、その点が砥石に触れない深さ（凹み）。
 *   砥石は点を中心に置き、両側の面の高い所に載る（断面の上側の凸包。数値ストーニング）。凸（盛り上がり）は
 *   裏から砥石を当てた高さ。値は凹み = 負、凸 = 正。
 *
 * 断面の取り方: 点 p・外向きの法線 n・面に沿う向き d に対し、p + s·d（s = −L/2〜L/2）を通る n に平行な線と
 * 三角形の交点の高さ（n 方向）を読む（曲がった面でも追えるよう、p から外へ少しずつ進んで前の高さから次を予想する）。
 * 幅のある砥石は d に直交する向きに ±W/2 ずらした 2 本の線も読み、表から当てるときは高い方、裏からは低い方を使う
 * （砥石の幅方向の傾きは考えない近似）。
 *
 * 基準との差（reference = 'deviation'）: 比較モデルの ① からの偏差（頂点ごとの値）を断面の高さの代わりに使う。
 * 3 点ゲージは線形なので「実物のゲージ値 − 公称形状のゲージ値」と同じになり、砥石は公称形状を平らに伸ばした面に
 * 当てたのと同じになる（設計の曲率に左右されず、面ひずみだけが残る）。
 *
 * 向き: 'x' | 'y' | 'z' はワールドの軸、'line' はビューアで 2 点をクリックして決めた直線の向きを接平面に写した向き、'auto' は 0・45・90・135 度の 4 本（砥石は前後対称なので
 * AutoForm の 8 方向と同じ）を調べ、いちばん悪い値（3 点ゲージは最も凹、砥石は最も深い）を採る。
 *
 * 縁: 定規・砥石が面の縁からはみ出す向きは、縁までの短い方の距離（二分で求める）に合わせてピッチ・長さを左右対称に縮めて当てる
 * （edgeShrink。外板の検査は縁の近くを見たいことが多いため。「単体」では短い分だけ値が小さくなるが、「① との差」ではそのまま比べられる）。
 *
 * 計算量を抑えるため、解析点（間隔 spacing ごとに 1 点の頂点）で求め、ほかの頂点は近くの解析点から距離の重みで補う。
 */

export type PanelCheckKind = 'gauge' | 'stoning';
export type PanelDirection = 'auto' | 'x' | 'y' | 'z' | 'line';
export type StoningSide = 'low' | 'high' | 'both';
export type PanelReference = 'shape' | 'deviation';

export const PANEL_DIRECTIONS: PanelDirection[] = ['auto', 'x', 'y', 'z', 'line'];
export const STONING_SIDES: StoningSide[] = ['low', 'high', 'both'];

export interface PanelCheckSettings {
  kind: PanelCheckKind;
  /** ゲージの両端のピンの間隔・砥石の長さ（モデルの単位）。 */
  length: number;
  /** 砥石の幅（0 で線の砥石）。3 点ゲージでは使わない。 */
  width: number;
  direction: PanelDirection;
  /** direction = 'line' のときの向き（ワールド座標。ビューアで 2 点をクリックして決める）。 */
  lineDirection?: [number, number, number] | null;
  /** 砥石で調べる側（凹み・凸・両方）。3 点ゲージでは使わない。 */
  side: StoningSide;
  reference: PanelReference;
  /** 解析点の間隔（0 以下で自動 = 長さの 1/30）。 */
  spacing: number;
  /** 縁の近くで定規・砥石が面からはみ出すとき、縁までの距離に合わせてピッチ・長さを縮めるか（省略時 true）。 */
  edgeShrink?: boolean;
}

/** 長さに対する既定の解析点の間隔の割合。 */
const AUTO_SPACING_RATIO = 1 / 30;
/** 片側の断面の点の数（砥石・3 点ゲージ）。3 点ゲージは端の高さを読むために途中も追う。 */
const STONE_STEPS = 12;
const GAUGE_STEPS = 4;
/** 断面を読む三角形・頂点として認める、法線の向きのそろい（cos）。薄板の裏側・立った壁を拾わない。 */
const MIN_NORMAL_DOT = 0.3;
/** 自動の向きの数（0・45・90・135 度）。 */
const AUTO_DIRECTIONS = 4;
/** 縁で縮めないとき、片側の断面がこの割合まで届けば砥石の値を出す（足りない向きは使わない）。 */
const STONE_MIN_REACH = 0.5;
/** 縁で縮めるとき、設定の長さのこの割合より短くなる向きは使わない（縁のすぐ際は値を出さない）。 */
export const MIN_SHRINK_RATIO = 0.1;
/** 縁の位置を二分で求める回数（1 歩の 1/64 まで）。 */
const EDGE_BISECT = 6;
/** 三角形に当たらないとき、頂点の接平面で読んでよい横のずれ（辺の長さの中央値に対する割合）。大きいと縁の外まで読んでしまう。 */
const FALLBACK_LATERAL = 0.1;

export interface PanelMeshInput {
  positions: Float32Array;
  indices: Uint32Array;
  /** 頂点ごとの単位法線（外向き）。null なら三角形から求める。 */
  normals: Float32Array | null;
  /** 基準との差で使う、頂点ごとの値（① からの偏差）。 */
  field?: Float32Array | null;
  /** ワールドの X・Y・Z をこのモデルの座標に写す 3×3（行ごと。比較モデルは ① → モデルの回転）。null なら単位行列。 */
  axes?: number[][] | null;
}

export interface PanelCheckResult {
  /** 頂点ごとの値（値が無い頂点は NaN）。 */
  values: Float32Array;
  /** 解析点の数・使った間隔。 */
  points: number;
  spacing: number;
}

export interface ComputeOptions {
  signal?: AbortSignal;
  /** 進み具合（0〜1）。 */
  onProgress?: (fraction: number) => void;
}

/** 画面を止めないよう、この時間ごとに一度ブラウザへ処理を返す（ミリ秒）。 */
const YIELD_MS = 25;

/** int16 の正規化された法線（ビューア用データの analysis.normals）を単位ベクトルの float に直す。 */
export function normalsFromInt16(raw: Int16Array, vertexCount: number): Float32Array | null {
  if (raw.length !== vertexCount * 3) return null;
  const out = new Float32Array(raw.length);
  for (let i = 0; i < raw.length; i += 3) {
    const x = raw[i] / 32767;
    const y = raw[i + 1] / 32767;
    const z = raw[i + 2] / 32767;
    const l = Math.hypot(x, y, z) || 1;
    out[i] = x / l;
    out[i + 1] = y / l;
    out[i + 2] = z / l;
  }
  return out;
}

/** 三角形の面積で重みを付けた頂点の法線（解析の法線が無いとき）。 */
function triangleNormals(pos: Float32Array, idx: Uint32Array): Float32Array {
  const out = new Float32Array(pos.length);
  for (let t = 0; t + 2 < idx.length; t += 3) {
    const a = idx[t] * 3;
    const b = idx[t + 1] * 3;
    const c = idx[t + 2] * 3;
    const ux = pos[b] - pos[a];
    const uy = pos[b + 1] - pos[a + 1];
    const uz = pos[b + 2] - pos[a + 2];
    const vx = pos[c] - pos[a];
    const vy = pos[c + 1] - pos[a + 1];
    const vz = pos[c + 2] - pos[a + 2];
    const nx = uy * vz - uz * vy;
    const ny = uz * vx - ux * vz;
    const nz = ux * vy - uy * vx;
    for (const k of [a, b, c]) {
      out[k] += nx;
      out[k + 1] += ny;
      out[k + 2] += nz;
    }
  }
  for (let i = 0; i < out.length; i += 3) {
    const l = Math.hypot(out[i], out[i + 1], out[i + 2]) || 1;
    out[i] /= l;
    out[i + 1] /= l;
    out[i + 2] /= l;
  }
  return out;
}

/** 点の近くの頂点を引く索引（一様な格子をハッシュで持つ）と、頂点を共有する三角形の一覧。 */
class SurfaceSampler {
  readonly pos: Float32Array;
  readonly idx: Uint32Array;
  readonly nrm: Float32Array;
  readonly field: Float32Array | null;
  readonly cell: number;
  readonly edge: number;
  private readonly maxRing: number;
  private readonly mask: number;
  private readonly cellStart: Int32Array;
  private readonly cellItems: Int32Array;
  private readonly triStart: Int32Array;
  private readonly triItems: Int32Array;
  // 同じ位置の頂点を 1 つにまとめた（溶接した）頂点。STL の表示用データは平面領域ごと・B-rep は面ごとに頂点を持ち、
  // 境目で同じ位置の頂点が複製されているため、まとめないと境目の向こうの三角形を辿れない。
  private readonly wPos: Float32Array;
  private readonly wNrm: Float32Array;
  /** まとめた頂点の代表（元の頂点の番号。field を読む）。 */
  private readonly wRep: Int32Array;
  // 最後に当たった三角形と、交点の重心座標（field を補うため）。
  hitTri = -1;
  hitU = 0;
  hitV = 0;
  hitVertex = -1;

  constructor(input: PanelMeshInput) {
    this.pos = input.positions;
    this.idx = input.indices;
    const n = this.pos.length / 3;
    this.nrm = input.normals && input.normals.length === this.pos.length ? input.normals : triangleNormals(this.pos, this.idx);
    this.field = input.field && input.field.length === n ? input.field : null;
    const { median, p95 } = edgeLengths(this.pos, this.idx);
    this.edge = median;
    this.cell = Math.max(median * 1.5, 1e-9);
    // 大きな三角形（CAD の平らな面）の頂点まで届くよう、辺の長さの 95% 点まで探す（届かない点は値を出さない）。
    this.maxRing = Math.min(6, Math.max(2, Math.ceil(p95 / this.cell) + 1));
    // 溶接: 辺の長さの 1e-4 倍より近い頂点を 1 つにする（法線は平均）。
    const weld = weldVertices(this.pos, this.nrm, median * 1e-4);
    const m = weld.rep.length;
    this.wPos = weld.pos;
    this.wNrm = weld.nrm;
    this.wRep = weld.rep;
    let size = 1;
    while (size < m * 2) size <<= 1;
    this.mask = size - 1;
    const keys = new Int32Array(m);
    const counts = new Int32Array(size + 1);
    for (let i = 0; i < m; i++) {
      const k = this.keyOf(this.wPos[i * 3], this.wPos[i * 3 + 1], this.wPos[i * 3 + 2]);
      keys[i] = k;
      counts[k + 1]++;
    }
    for (let i = 0; i < size; i++) counts[i + 1] += counts[i];
    this.cellStart = counts;
    this.cellItems = new Int32Array(m);
    const fill = counts.slice(0, size);
    for (let i = 0; i < m; i++) this.cellItems[fill[keys[i]]++] = i;
    // まとめた頂点 → それを角に持つ三角形
    const id = weld.id;
    const tc = new Int32Array(m + 1);
    for (let t = 0; t < this.idx.length; t++) tc[id[this.idx[t]] + 1]++;
    for (let i = 0; i < m; i++) tc[i + 1] += tc[i];
    this.triStart = tc;
    this.triItems = new Int32Array(this.idx.length);
    const tf = tc.slice(0, m);
    for (let t = 0; t < this.idx.length; t++) this.triItems[tf[id[this.idx[t]]]++] = (t / 3) | 0;
  }

  private hash(ix: number, iy: number, iz: number): number {
    return ((Math.imul(ix, 73856093) ^ Math.imul(iy, 19349663) ^ Math.imul(iz, 83492791)) >>> 0) & this.mask;
  }

  private keyOf(x: number, y: number, z: number): number {
    return this.hash(Math.floor(x / this.cell), Math.floor(y / this.cell), Math.floor(z / this.cell));
  }

  /**
   * 点 (x, y, z) を通り向き (nx, ny, nz) の線と面の交点の、点からの距離 t（線の向きが正）。
   * 法線がその向きとそろう面だけを見る。見つからなければ NaN。
   */
  heightAt(x: number, y: number, z: number, nx: number, ny: number, nz: number): number {
    const cands = this.nearest(x, y, z, nx, ny, nz);
    this.hitTri = -1;
    this.hitVertex = -1;
    if (cands[0] < 0) return NaN;
    let bestT = NaN;
    for (const v of cands) {
      if (v < 0) break;
      for (let k = this.triStart[v]; k < this.triStart[v + 1]; k++) {
        const tri = this.triItems[k];
        const t = this.rayTriangle(tri, x, y, z, nx, ny, nz);
        if (t !== null && (Number.isNaN(bestT) || Math.abs(t.t) < Math.abs(bestT))) {
          bestT = t.t;
          this.hitTri = tri;
          this.hitU = t.u;
          this.hitV = t.v;
        }
      }
      if (!Number.isNaN(bestT)) return bestT;
    }
    // 三角形に当たらない（頂点のすぐ近くの細い隙間等）ときは、いちばん近い頂点の接平面で読む。縁の外は値なし。
    const v = cands[0];
    const px = this.wPos[v * 3];
    const py = this.wPos[v * 3 + 1];
    const pz = this.wPos[v * 3 + 2];
    const d = Math.hypot(px - x, py - y, pz - z);
    const vnx = this.wNrm[v * 3];
    const vny = this.wNrm[v * 3 + 1];
    const vnz = this.wNrm[v * 3 + 2];
    const along = vnx * nx + vny * ny + vnz * nz;
    const lateral = Math.sqrt(Math.max(0, d * d - ((px - x) * nx + (py - y) * ny + (pz - z) * nz) ** 2));
    if (lateral > this.edge * FALLBACK_LATERAL || along < MIN_NORMAL_DOT) return NaN;
    this.hitVertex = this.wRep[v];
    return (vnx * (px - x) + vny * (py - y) + vnz * (pz - z)) / along;
  }

  /** 直前の heightAt で読んだ点の field（基準との差の値）。 */
  fieldAtHit(): number {
    const f = this.field;
    if (!f) return NaN;
    if (this.hitTri >= 0) {
      const t = this.hitTri * 3;
      const w = 1 - this.hitU - this.hitV;
      return w * f[this.idx[t]] + this.hitU * f[this.idx[t + 1]] + this.hitV * f[this.idx[t + 2]];
    }
    return this.hitVertex >= 0 ? f[this.hitVertex] : NaN;
  }

  /** 線と三角形の交点（Möller–Trumbore。t は線の両向き）。法線が線の向きとそろわない三角形・外れは null。 */
  private rayTriangle(tri: number, ox: number, oy: number, oz: number, dx: number, dy: number, dz: number): { t: number; u: number; v: number } | null {
    const p = this.pos;
    const ia = this.idx[tri * 3];
    const ib = this.idx[tri * 3 + 1];
    const ic = this.idx[tri * 3 + 2];
    const nr = this.nrm;
    const dot = (nr[ia * 3] + nr[ib * 3] + nr[ic * 3]) * dx + (nr[ia * 3 + 1] + nr[ib * 3 + 1] + nr[ic * 3 + 1]) * dy + (nr[ia * 3 + 2] + nr[ib * 3 + 2] + nr[ic * 3 + 2]) * dz;
    if (dot < 3 * MIN_NORMAL_DOT) return null;
    const ax = p[ia * 3];
    const ay = p[ia * 3 + 1];
    const az = p[ia * 3 + 2];
    const e1x = p[ib * 3] - ax;
    const e1y = p[ib * 3 + 1] - ay;
    const e1z = p[ib * 3 + 2] - az;
    const e2x = p[ic * 3] - ax;
    const e2y = p[ic * 3 + 1] - ay;
    const e2z = p[ic * 3 + 2] - az;
    const px = dy * e2z - dz * e2y;
    const py = dz * e2x - dx * e2z;
    const pz = dx * e2y - dy * e2x;
    const det = e1x * px + e1y * py + e1z * pz;
    if (Math.abs(det) < 1e-20) return null;
    const inv = 1 / det;
    const tx = ox - ax;
    const ty = oy - ay;
    const tz = oz - az;
    const u = (tx * px + ty * py + tz * pz) * inv;
    const eps = 1e-6;
    if (u < -eps || u > 1 + eps) return null;
    const qx = ty * e1z - tz * e1y;
    const qy = tz * e1x - tx * e1z;
    const qz = tx * e1y - ty * e1x;
    const v = (dx * qx + dy * qy + dz * qz) * inv;
    if (v < -eps || u + v > 1 + eps) return null;
    const t = (e2x * qx + e2y * qy + e2z * qz) * inv;
    return { t, u, v };
  }

  private readonly cand = new Int32Array(3);
  private readonly candD = new Float64Array(3);

  /** 点に近い順に 3 つの頂点（法線が向きとそろうものだけ。無ければ -1）。近い輪から探し、見つかった輪の次の輪までで止める。 */
  private nearest(x: number, y: number, z: number, nx: number, ny: number, nz: number): Int32Array {
    const cand = this.cand;
    const candD = this.candD;
    cand.fill(-1);
    candD.fill(Infinity);
    const cx = Math.floor(x / this.cell);
    const cy = Math.floor(y / this.cell);
    const cz = Math.floor(z / this.cell);
    let foundRing = -1;
    for (let r = 0; r <= this.maxRing; r++) {
      if (foundRing >= 0 && r > foundRing + 1) break;
      for (let ix = cx - r; ix <= cx + r; ix++)
        for (let iy = cy - r; iy <= cy + r; iy++)
          for (let iz = cz - r; iz <= cz + r; iz++) {
            // 輪の表面のセルだけ（内側は前の輪で見た）。
            if (r > 0 && Math.abs(ix - cx) !== r && Math.abs(iy - cy) !== r && Math.abs(iz - cz) !== r) continue;
            const h = this.hash(ix, iy, iz);
            for (let k = this.cellStart[h]; k < this.cellStart[h + 1]; k++) {
              const v = this.cellItems[k];
              const vx = this.wPos[v * 3] - x;
              const vy = this.wPos[v * 3 + 1] - y;
              const vz = this.wPos[v * 3 + 2] - z;
              const d = vx * vx + vy * vy + vz * vz;
              if (d >= candD[2]) continue;
              if (this.wNrm[v * 3] * nx + this.wNrm[v * 3 + 1] * ny + this.wNrm[v * 3 + 2] * nz < MIN_NORMAL_DOT) continue;
              let j = 2;
              while (j > 0 && candD[j - 1] > d) {
                candD[j] = candD[j - 1];
                cand[j] = cand[j - 1];
                j--;
              }
              candD[j] = d;
              cand[j] = v;
            }
          }
      if (foundRing < 0 && cand[0] >= 0) foundRing = r;
    }
    return cand;
  }
}

/**
 * 距離 tol より近い頂点を 1 つにまとめる（格子に丸めた座標で引く。丸めの境目をまたぐ組を逃さないよう隣の格子も見る）。
 * 法線は向きが近い（cos > 0.5）ものだけ足して平均する（薄板の表裏・鋭い折れ目の頂点は位置が同じでも別にしない）。
 */
function weldVertices(pos: Float32Array, nrm: Float32Array, tol: number): { id: Int32Array; rep: Int32Array; pos: Float32Array; nrm: Float32Array } {
  const n = pos.length / 3;
  const q = tol > 0 ? tol : 1e-9;
  const grid = new Map<string, number[]>();
  const id = new Int32Array(n);
  const rep: number[] = [];
  const sumN: number[] = [];
  for (let i = 0; i < n; i++) {
    const x = pos[i * 3];
    const y = pos[i * 3 + 1];
    const z = pos[i * 3 + 2];
    const cx = Math.floor(x / q);
    const cy = Math.floor(y / q);
    const cz = Math.floor(z / q);
    let found = -1;
    for (let dx = -1; dx <= 1 && found < 0; dx++)
      for (let dy = -1; dy <= 1 && found < 0; dy++)
        for (let dz = -1; dz <= 1 && found < 0; dz++) {
          const list = grid.get(`${cx + dx},${cy + dy},${cz + dz}`);
          if (!list) continue;
          for (const w of list) {
            const r = rep[w];
            if (Math.abs(pos[r * 3] - x) > q || Math.abs(pos[r * 3 + 1] - y) > q || Math.abs(pos[r * 3 + 2] - z) > q) continue;
            if (nrm[r * 3] * nrm[i * 3] + nrm[r * 3 + 1] * nrm[i * 3 + 1] + nrm[r * 3 + 2] * nrm[i * 3 + 2] <= 0.5) continue;
            found = w;
            break;
          }
        }
    if (found < 0) {
      found = rep.length;
      rep.push(i);
      sumN.push(0, 0, 0);
      const key = `${cx},${cy},${cz}`;
      const list = grid.get(key);
      if (list) list.push(found);
      else grid.set(key, [found]);
    }
    id[i] = found;
    sumN[found * 3] += nrm[i * 3];
    sumN[found * 3 + 1] += nrm[i * 3 + 1];
    sumN[found * 3 + 2] += nrm[i * 3 + 2];
  }
  const m = rep.length;
  const wPos = new Float32Array(m * 3);
  const wNrm = new Float32Array(m * 3);
  for (let w = 0; w < m; w++) {
    const r = rep[w];
    wPos[w * 3] = pos[r * 3];
    wPos[w * 3 + 1] = pos[r * 3 + 1];
    wPos[w * 3 + 2] = pos[r * 3 + 2];
    const l = Math.hypot(sumN[w * 3], sumN[w * 3 + 1], sumN[w * 3 + 2]) || 1;
    wNrm[w * 3] = sumN[w * 3] / l;
    wNrm[w * 3 + 1] = sumN[w * 3 + 1] / l;
    wNrm[w * 3 + 2] = sumN[w * 3 + 2] / l;
  }
  return { id, rep: Int32Array.from(rep), pos: wPos, nrm: wNrm };
}

/** 三角形の辺の長さの中央値と 95% 点（多いときは間引いて見る）。 */
function edgeLengths(pos: Float32Array, idx: Uint32Array): { median: number; p95: number } {
  const nTri = Math.floor(idx.length / 3);
  const step = Math.max(1, Math.floor(nTri / 20000));
  const list: number[] = [];
  for (let t = 0; t < nTri; t += step) {
    for (let e = 0; e < 3; e++) {
      const a = idx[t * 3 + e] * 3;
      const b = idx[t * 3 + ((e + 1) % 3)] * 3;
      const l = Math.hypot(pos[a] - pos[b], pos[a + 1] - pos[b + 1], pos[a + 2] - pos[b + 2]);
      if (l > 0) list.push(l);
    }
  }
  if (!list.length) return { median: 1, p95: 1 };
  list.sort((a, b) => a - b);
  return { median: list[Math.floor(list.length / 2)], p95: list[Math.floor(list.length * 0.95)] };
}

/** 解析点の間隔（自動なら長さの 1/30。辺の長さより細かくはしない）。 */
export function effectiveSpacing(settings: PanelCheckSettings): number {
  return settings.spacing > 0 ? settings.spacing : settings.length * AUTO_SPACING_RATIO;
}

/**
 * 片側の断面を読む。p から向き d へ s = step, 2·step, … と進み、各点の高さ（法線の向き）を out に入れる。
 * 読めた点の数を返す（途中で面が切れたらそこまで）。field を使うときは高さの代わりに field の値を入れる。
 */
function traceSide(
  sm: SurfaceSampler,
  px: number,
  py: number,
  pz: number,
  n: [number, number, number],
  d: [number, number, number],
  sign: number,
  steps: number,
  step: number,
  useField: boolean,
  out: Float64Array
): number {
  let prev = 0;
  let prev2 = 0;
  for (let k = 1; k <= steps; k++) {
    const s = sign * k * step;
    // 前の 2 点の高さから次の高さを予想し、その近くの面を探す（曲がった面でも外れないように）。
    const pred = k === 1 ? 0 : k === 2 ? prev * 2 : 2 * prev - prev2;
    const x = px + d[0] * s + n[0] * pred;
    const y = py + d[1] * s + n[1] * pred;
    const z = pz + d[2] * s + n[2] * pred;
    const t = sm.heightAt(x, y, z, n[0], n[1], n[2]);
    if (!Number.isFinite(t)) return k - 1;
    const h = pred + t;
    let value = h;
    if (useField) {
      value = sm.fieldAtHit();
      if (!Number.isFinite(value)) return k - 1;
    }
    out[k - 1] = value;
    prev2 = prev;
    prev = h;
  }
  return steps;
}

/** 断面（中心 z0、左右 steps 点ずつ・間隔 step。読めた数 nl・nr）の上側の凸包の中心での高さ − z0（凹みの深さ。0 以上）。 */
function lowDepth(left: Float64Array, nl: number, right: Float64Array, nr: number, z0: number, step: number): number {
  let best = z0;
  for (let i = 0; i <= nl; i++) {
    const si = -i * step;
    const zi = i === 0 ? z0 : left[i - 1];
    for (let j = i === 0 ? 1 : 0; j <= nr; j++) {
      const sj = j * step;
      const zj = j === 0 ? z0 : right[j - 1];
      if (sj - si <= 0) continue;
      const h = (zi * sj - zj * si) / (sj - si);
      if (h > best) best = h;
    }
  }
  return best - z0;
}

/** 裏から当てたときの凸の高さ（下側の凸包の中心での高さとの差。0 以上）。 */
function highHeight(left: Float64Array, nl: number, right: Float64Array, nr: number, z0: number, step: number): number {
  let best = z0;
  for (let i = 0; i <= nl; i++) {
    const si = -i * step;
    const zi = i === 0 ? z0 : left[i - 1];
    for (let j = i === 0 ? 1 : 0; j <= nr; j++) {
      const sj = j * step;
      const zj = j === 0 ? z0 : right[j - 1];
      if (sj - si <= 0) continue;
      const h = (zi * sj - zj * si) / (sj - si);
      if (h < best) best = h;
    }
  }
  return z0 - best;
}

function normalize(v: [number, number, number]): [number, number, number] | null {
  const l = Math.hypot(v[0], v[1], v[2]);
  return l > 1e-9 ? [v[0] / l, v[1] / l, v[2] / l] : null;
}

function cross(a: [number, number, number], b: [number, number, number]): [number, number, number] {
  return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
}

/** 接平面に写した向き（法線とほぼ平行な軸は使えないので null）。 */
function tangentOf(axis: [number, number, number], n: [number, number, number]): [number, number, number] | null {
  const a = axis[0] * n[0] + axis[1] * n[1] + axis[2] * n[2];
  if (Math.abs(a) > 0.95) return null;
  return normalize([axis[0] - a * n[0], axis[1] - a * n[1], axis[2] - a * n[2]]);
}

/** 点 v で調べる向きの一覧。 */
function directionsAt(n: [number, number, number], settings: PanelCheckSettings, axes: [number, number, number][]): [number, number, number][] {
  if (settings.direction !== 'auto') {
    const d = tangentOf(axes[settings.direction === 'x' ? 0 : settings.direction === 'y' ? 1 : settings.direction === 'z' ? 2 : 3], n);
    return d ? [d] : [];
  }
  // 法線といちばん直交に近いワールドの軸を 0 度にする。
  let best = 0;
  for (let i = 1; i < 3; i++) if (Math.abs(axes[i][0] * n[0] + axes[i][1] * n[1] + axes[i][2] * n[2]) < Math.abs(axes[best][0] * n[0] + axes[best][1] * n[1] + axes[best][2] * n[2])) best = i;
  const e1 = tangentOf(axes[best], n);
  if (!e1) return [];
  const e2 = cross(n, e1);
  const out: [number, number, number][] = [];
  for (let k = 0; k < AUTO_DIRECTIONS; k++) {
    const a = (Math.PI * k) / AUTO_DIRECTIONS;
    const c = Math.cos(a);
    const s = Math.sin(a);
    out.push([e1[0] * c + e2[0] * s, e1[1] * c + e2[1] * s, e1[2] * c + e2[2] * s]);
  }
  return out;
}

/**
 * 片側に面が続く長さ（half まで）。途中で面が切れたら、切れた歩と前の歩の間を二分して縁の位置を求める。
 * 高さは buf に入れる（traceSide と同じ並び）。
 */
function reachSide(
  sm: SurfaceSampler,
  px: number,
  py: number,
  pz: number,
  n: [number, number, number],
  d: [number, number, number],
  sign: number,
  half: number,
  buf: Float64Array
): number {
  const step = half / STONE_STEPS;
  const k = traceSide(sm, px, py, pz, n, d, sign, STONE_STEPS, step, false, buf);
  if (k >= STONE_STEPS) return half;
  const hk = k > 0 ? buf[k - 1] : 0;
  const hk1 = k > 1 ? buf[k - 2] : 0;
  const slope = k > 0 ? (hk - hk1) / step : 0;
  let a = k * step;
  let b = (k + 1) * step;
  for (let it = 0; it < EDGE_BISECT; it++) {
    const s = (a + b) / 2;
    const pred = hk + slope * (s - k * step);
    const t = sm.heightAt(px + d[0] * sign * s + n[0] * pred, py + d[1] * sign * s + n[1] * pred, pz + d[2] * sign * s + n[2] * pred, n[0], n[1], n[2]);
    if (Number.isFinite(t)) a = s;
    else b = s;
  }
  return a;
}

/** 3 点ゲージを向き d・半分の長さ half で当てた値（両端が読めなければ NaN）と、両端まで読めたか。 */
function gaugeAlong(
  sm: SurfaceSampler,
  px: number,
  py: number,
  pz: number,
  n: [number, number, number],
  d: [number, number, number],
  half: number,
  useField: boolean,
  f0: number,
  buf: Float64Array[]
): { value: number; full: boolean } {
  const step = half / GAUGE_STEPS;
  const [l, r] = buf;
  const a = traceSide(sm, px, py, pz, n, d, -1, GAUGE_STEPS, step, useField, l);
  const b = traceSide(sm, px, py, pz, n, d, 1, GAUGE_STEPS, step, useField, r);
  if (a < GAUGE_STEPS || b < GAUGE_STEPS) return { value: NaN, full: false };
  return { value: f0 - (l[GAUGE_STEPS - 1] + r[GAUGE_STEPS - 1]) / 2, full: true };
}

/**
 * 砥石を向き d・半分の長さ half で当てた値（凹み = 負、凸 = 正）と、中心の線が両側とも端まで読めたか。
 * 片側が STONE_MIN_REACH まで届かなければ NaN。幅があれば、向きに直交する ±W/2 の線も読み、表からは高い方・裏からは低い方を断面にする。
 */
function stoneAlong(
  sm: SurfaceSampler,
  px: number,
  py: number,
  pz: number,
  n: [number, number, number],
  d: [number, number, number],
  half: number,
  settings: PanelCheckSettings,
  useField: boolean,
  f0: number,
  buf: Float64Array[]
): { value: number; full: boolean } {
  const step = half / STONE_STEPS;
  const need = Math.ceil(STONE_STEPS * STONE_MIN_REACH);
  const lines = settings.width > 0 ? [0, -settings.width / 2, settings.width / 2] : [0];
  const [lMax, rMax, lMin, rMin, lt, rt] = buf;
  const c = cross(n, d);
  let nl = STONE_STEPS;
  let nr = STONE_STEPS;
  let z0Max = f0;
  let z0Min = f0;
  for (let li = 0; li < lines.length; li++) {
    const o = lines[li];
    let ox = px;
    let oy = py;
    let oz = pz;
    let z0 = f0;
    if (o !== 0) {
      // 幅の端の線の中心（p から直交する向きへ o。そこでの高さも読む）。
      const t = sm.heightAt(px + c[0] * o, py + c[1] * o, pz + c[2] * o, n[0], n[1], n[2]);
      if (!Number.isFinite(t)) continue;
      const zc = useField ? sm.fieldAtHit() : t;
      if (!Number.isFinite(zc)) continue;
      ox = px + c[0] * o + n[0] * t;
      oy = py + c[1] * o + n[1] * t;
      oz = pz + c[2] * o + n[2] * t;
      z0 = zc;
    }
    const a = traceSide(sm, ox, oy, oz, n, d, -1, STONE_STEPS, step, useField, lt);
    const b = traceSide(sm, ox, oy, oz, n, d, 1, STONE_STEPS, step, useField, rt);
    if (li === 0 && (a < need || b < need)) return { value: NaN, full: false };
    // 端の線の高さは、中心の線の接平面からの高さに直す（ずらした分の高さを足す）。
    const shift = o !== 0 && !useField ? z0 : 0;
    const k = Math.min(a, li === 0 ? a : nl);
    const m = Math.min(b, li === 0 ? b : nr);
    for (let i = 0; i < k; i++) {
      const h = lt[i] + shift;
      lMax[i] = li === 0 ? h : Math.max(lMax[i], h);
      lMin[i] = li === 0 ? h : Math.min(lMin[i], h);
    }
    for (let i = 0; i < m; i++) {
      const h = rt[i] + shift;
      rMax[i] = li === 0 ? h : Math.max(rMax[i], h);
      rMin[i] = li === 0 ? h : Math.min(rMin[i], h);
    }
    if (li === 0) {
      nl = a;
      nr = b;
    } else {
      z0Max = Math.max(z0Max, z0);
      z0Min = Math.min(z0Min, z0);
    }
  }
  const low = settings.side === 'high' ? 0 : lowDepth(lMax, nl, rMax, nr, z0Max, step) + (z0Max - f0);
  const high = settings.side === 'low' ? 0 : highHeight(lMin, nl, rMin, nr, z0Min, step) + (f0 - z0Min);
  const value = settings.side === 'low' ? -low : settings.side === 'high' ? high : low >= high ? -low : high;
  return { value, full: nl === STONE_STEPS && nr === STONE_STEPS };
}

/**
 * 1 つの解析点（頂点 v）の値。縁の近くで定規・砥石が面からはみ出す向きは、edgeShrink なら縁までの短い方の距離に
 * 合わせてピッチ・長さを左右対称に縮めて当てる（設定の長さの MIN_SHRINK_RATIO 未満になる向きは使わない）。
 */
function valueAt(sm: SurfaceSampler, v: number, settings: PanelCheckSettings, axes: [number, number, number][], buf: Float64Array[]): number {
  const p = sm.pos;
  const px = p[v * 3];
  const py = p[v * 3 + 1];
  const pz = p[v * 3 + 2];
  const n: [number, number, number] = [sm.nrm[v * 3], sm.nrm[v * 3 + 1], sm.nrm[v * 3 + 2]];
  const useField = settings.reference === 'deviation';
  const f0 = useField ? (sm.field?.[v] ?? NaN) : 0;
  if (!Number.isFinite(f0)) return NaN;
  const half = settings.length / 2;
  const shrink = settings.edgeShrink !== false;
  const minHalf = Math.max(half * MIN_SHRINK_RATIO, sm.edge * 2);
  const gauge = settings.kind === 'gauge';
  const along = (d: [number, number, number], h: number) =>
    gauge ? gaugeAlong(sm, px, py, pz, n, d, h, useField, f0, buf) : stoneAlong(sm, px, py, pz, n, d, h, settings, useField, f0, buf);
  let worst = NaN;
  for (const d of directionsAt(n, settings, axes)) {
    let r = along(d, half);
    if (!r.full && shrink) {
      const reach = Math.min(reachSide(sm, px, py, pz, n, d, -1, half, buf[6]), reachSide(sm, px, py, pz, n, d, 1, half, buf[6]));
      // 二分で求めた縁のわずかに内側までにする（縁の上の点を読み損ねないように）。
      const h = reach * 0.98;
      if (h < minHalf) continue;
      r = along(d, h);
    }
    const value = r.value;
    if (!Number.isFinite(value)) continue;
    if (gauge ? Number.isNaN(worst) || value < worst : Number.isNaN(worst) || Math.abs(value) > Math.abs(worst)) worst = value;
  }
  return worst;
}

/** 法線の向きのおおまかな区分（格子で解析点を選ぶとき、薄板の表と裏を同じ点にしない）。 */
function normalBucket(nx: number, ny: number, nz: number): number {
  const ax = Math.abs(nx);
  const ay = Math.abs(ny);
  const az = Math.abs(nz);
  if (ax >= ay && ax >= az) return nx >= 0 ? 0 : 1;
  if (ay >= az) return ny >= 0 ? 2 : 3;
  return nz >= 0 ? 4 : 5;
}

/**
 * 3 点ゲージ・砥石の値を頂点ごとに求める（重いので少しずつ進め、途中でブラウザへ返す。signal で止められる）。
 */
export async function computePanelCheck(input: PanelMeshInput, settings: PanelCheckSettings, opts: ComputeOptions = {}): Promise<PanelCheckResult> {
  const nVert = input.positions.length / 3;
  const values = new Float32Array(nVert).fill(NaN);
  if (!nVert || !input.indices.length || !(settings.length > 0)) return { values, points: 0, spacing: 0 };
  if (settings.reference === 'deviation' && !(input.field && input.field.length === nVert)) return { values, points: 0, spacing: 0 };
  const sm = new SurfaceSampler(input);
  const spacing = Math.max(effectiveSpacing(settings), sm.edge * 0.5);
  const ax = input.axes;
  const axes: [number, number, number][] = [0, 1, 2].map((i) => {
    const row = ax?.[i];
    return (normalize(row && row.length >= 3 ? [row[0], row[1], row[2]] : [i === 0 ? 1 : 0, i === 1 ? 1 : 0, i === 2 ? 1 : 0]) ?? [1, 0, 0]) as [number, number, number];
  });
  // 2 点で決めた向き（ワールド）をこのモデルの座標へ（axes[i] はワールドの軸 i のこのモデルでの向き）。
  if (settings.direction === 'line') {
    const l = settings.lineDirection;
    const d = l ? normalize([0, 1, 2].map((k) => l[0] * axes[0][k] + l[1] * axes[1][k] + l[2] * axes[2][k]) as [number, number, number]) : null;
    if (!d) return { values, points: 0, spacing: 0 };
    axes.push(d);
  }
  // 解析点: 間隔 spacing の格子のセル（と法線の区分）ごとに最初の頂点。
  const pos = input.positions;
  const nrm = sm.nrm;
  const cellKey = (i: number) =>
    `${Math.floor(pos[i * 3] / spacing)},${Math.floor(pos[i * 3 + 1] / spacing)},${Math.floor(pos[i * 3 + 2] / spacing)},${normalBucket(nrm[i * 3], nrm[i * 3 + 1], nrm[i * 3 + 2])}`;
  const every = spacing <= sm.edge;
  const picked: number[] = [];
  const cellOf = new Map<string, number[]>();
  if (every) for (let i = 0; i < nVert; i++) picked.push(i);
  else {
    for (let i = 0; i < nVert; i++) {
      const key = cellKey(i);
      const list = cellOf.get(key);
      if (!list) {
        cellOf.set(key, [i]);
        picked.push(i);
      }
    }
  }
  const buf = Array.from({ length: 7 }, () => new Float64Array(Math.max(STONE_STEPS, GAUGE_STEPS)));
  const pointValue = new Float64Array(picked.length);
  let last = performance.now();
  for (let k = 0; k < picked.length; k++) {
    pointValue[k] = valueAt(sm, picked[k], settings, axes, buf);
    if (performance.now() - last > YIELD_MS) {
      if (opts.signal?.aborted) throw new DOMException('aborted', 'AbortError');
      opts.onProgress?.((k / picked.length) * (every ? 1 : 0.9));
      await new Promise((r) => setTimeout(r, 0));
      last = performance.now();
    }
  }
  if (every) {
    for (let k = 0; k < picked.length; k++) values[picked[k]] = pointValue[k];
  } else {
    // ほかの頂点は、周りのセルの解析点から距離の重みで補う（法線の向きがそろうものだけ）。
    const byCell = new Map<string, number[]>();
    picked.forEach((v, k) => {
      const key = `${Math.floor(pos[v * 3] / spacing)},${Math.floor(pos[v * 3 + 1] / spacing)},${Math.floor(pos[v * 3 + 2] / spacing)}`;
      const list = byCell.get(key);
      if (list) list.push(k);
      else byCell.set(key, [k]);
    });
    const r2 = (spacing * 1.5) ** 2;
    for (let i = 0; i < nVert; i++) {
      const cx = Math.floor(pos[i * 3] / spacing);
      const cy = Math.floor(pos[i * 3 + 1] / spacing);
      const cz = Math.floor(pos[i * 3 + 2] / spacing);
      let sw = 0;
      let sv = 0;
      for (let dx = -1; dx <= 1; dx++)
        for (let dy = -1; dy <= 1; dy++)
          for (let dz = -1; dz <= 1; dz++) {
            const list = byCell.get(`${cx + dx},${cy + dy},${cz + dz}`);
            if (!list) continue;
            for (const k of list) {
              const val = pointValue[k];
              if (!Number.isFinite(val)) continue;
              const v = picked[k];
              if (nrm[v * 3] * nrm[i * 3] + nrm[v * 3 + 1] * nrm[i * 3 + 1] + nrm[v * 3 + 2] * nrm[i * 3 + 2] < 0.5) continue;
              const ddx = pos[v * 3] - pos[i * 3];
              const ddy = pos[v * 3 + 1] - pos[i * 3 + 1];
              const ddz = pos[v * 3 + 2] - pos[i * 3 + 2];
              const d2 = ddx * ddx + ddy * ddy + ddz * ddz;
              if (d2 > r2) continue;
              const w = 1 / (d2 + spacing * spacing * 0.01);
              sw += w;
              sv += w * val;
            }
          }
      values[i] = sw > 0 ? sv / sw : NaN;
      if ((i & 4095) === 0 && performance.now() - last > YIELD_MS) {
        if (opts.signal?.aborted) throw new DOMException('aborted', 'AbortError');
        opts.onProgress?.(0.9 + (0.1 * i) / nVert);
        await new Promise((r) => setTimeout(r, 0));
        last = performance.now();
      }
    }
  }
  opts.onProgress?.(1);
  return { values, points: picked.length, spacing };
}

/** 値の統計（AI へ返す・パネルに出す）。threshold を超えた頂点の数も数える（凹 = 負、凸 = 正）。 */
export function panelCheckStats(values: Float32Array, threshold: number): { count: number; min: number; max: number; below: number; above: number } | null {
  let count = 0;
  let min = Infinity;
  let max = -Infinity;
  let below = 0;
  let above = 0;
  for (let i = 0; i < values.length; i++) {
    const v = values[i];
    if (!Number.isFinite(v)) continue;
    count++;
    if (v < min) min = v;
    if (v > max) max = v;
    if (v < -threshold) below++;
    else if (v > threshold) above++;
  }
  return count ? { count, min, max, below, above } : null;
}
