/**
 * 外板の面ひずみの解析（3 点ゲージ・砥石）。自動車のドア・フード等の外観検査で、プレス品の面を検査具でなぞる作業を
 * 表示用の三角形の上で再現する（ZEISS INSPECT〔旧 GOM Inspect〕の Surface Defect Map、AutoForm・JSTAMP の
 * Three Point Gauging / 仮想ストーニングと同じ考え方）。three.js は使わない。重い計算は Web Worker
 * （panelWorker.ts）で動かし、panelCompute.ts が複数の Worker に分けて並列に回す。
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
 * ① との差（reference = 'deviation'）: 比較モデルの点 p ごとに、法線に沿って ① の上の対応する点 q を探し
 * （① からの偏差を手がかりに、p から偏差の分だけ戻った所から法線の線を ① の三角形に当てる）、② と ① のそれぞれの
 * 形に同じ向き・同じ長さで定規・砥石を当てて、断面の高さの差（② − ①）で値を求める。3 点ゲージは
 * 「実物のゲージ値 − 公称形状のゲージ値」、砥石は公称形状を平らに伸ばした面に当てたのと同じになる。
 * 2 つのモデルの離れ（平行なずれ・傾き）は断面の差の中で打ち消され、最近点の偏差を使うときのように ① の縁に
 * 張り付いた点・板の表裏の飛び・三角形の弦の誤差の模様が値に入らない。
 *
 * 向き: 'x' | 'y' | 'z' はワールドの軸、'line' はビューアで 2 点をクリックして決めた直線の向きを接平面に写した向き、'auto' は 0・45・90・135 度の 4 本（砥石は前後対称なので
 * AutoForm の 8 方向と同じ）を調べ、いちばん悪い値（3 点ゲージは最も凹、砥石は最も深い）を採る。
 *
 * 縁: 定規・砥石が面の縁からはみ出す向きは、縁までの短い方の距離（二分で求める）に合わせてピッチ・長さを左右対称に縮めて当てる
 * （edgeShrink。外板の検査は縁の近くを見たいことが多いため。「単体」では短い分だけ値が小さくなるが、「① との差」ではそのまま比べられる）。
 *
 * 平滑化半径（smoothRadius。曲率の平滑化と同じ当てはめ）: 断面の各点の高さは、その点の周り半径 r の頂点に 2 次曲面を最小二乗で当てはめた値で読む
 * （実物のゲージのピンの先の大きさ・GOM の面の平滑化に当たる）。FEM（AutoForm・PAM-STAMP）の結果の節点ごとの細かい
 * 凹凸・スキャン（ATOS 等）のノイズを 1 点で読むと、その凹凸がそのまま値のばらつきになり、閾値 0.01 程度の面ひずみが
 * 埋もれるため。2 次曲面なので形の曲率は崩さない。当てはめから大きく外れた頂点（メッシュエラーの尖り等）は 1 回除いて
 * 当てはめ直す。半径の中の頂点が少ない（要素の大きい所）ときは三角形を頂点の法線で曲面に補って読む。0 または省略で自動
 * （辺の長さの中央値の 2 倍と長さの 5% の大きい方。ただし長さの 8% まで。autoSmoothRadius）。
 *
 * 面を見失わないこと: 高さは近い頂点を角に持つ三角形から探し、当たらなければ三角形を格子に登録した索引で探し直す
 * （FEM の適応細分化で 8mm と 1mm の要素が接する所では、近い頂点がすべて細かい側になり、点を含む大きな三角形の角が
 * 候補に入らないため）。
 *
 * 計算量を抑えるため、解析点（間隔 spacing ごとに 1 点の頂点。間隔は長さと面積から自動で決める）で求め、
 * ほかの頂点は近くの解析点から距離の重みで補う。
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
  /** 縁の近くで定規・砥石が面からはみ出すとき、縁までの距離に合わせてピッチ・長さを縮めるか（省略時 true）。 */
  edgeShrink?: boolean;
  /** 平滑化半径＝高さを読むときに当てはめる半径（モデルの単位）。0 または省略で自動（autoSmoothRadius）。 */
  smoothRadius?: number;
}

/** 自動のピンの半径: 辺の長さの中央値のこの倍と、 */
const PIN_AUTO_EDGE = 2;
/** 長さ（ピッチ）のこの割合の大きい方。 */
const PIN_AUTO_LENGTH = 0.05;
/** ただし長さのこの割合まで（要素の大きいメッシュで面ひずみまでならさないように）。 */
const PIN_AUTO_MAX = 0.08;
/** 当てはめに使う頂点のおよその上限（細かいスキャンは頂点を間引いて索引に入れる。多いと遅いだけで精度は変わらない）。 */
const PIN_TARGET_POINTS = 150;
/** 2 次曲面を当てはめるのに要る頂点の数（これより少なければ当てはめず、三角形を頂点の法線で曲面に補って読む）。 */
const PIN_MIN_QUADRIC = 10;
/** 当てはめに使う頂点の法線のそろい（cos）。小径 R の向こう側の面を混ぜない。 */
const PIN_NORMAL_DOT = 0.7;
/** 当てはめから外れた頂点を除く基準（重み付きの残差の二乗平均の平方根の倍）。 */
const PIN_OUTLIER = 3;
/** 三角形の索引で、1 つの三角形を登録するセルの数の上限（超える大きな三角形は別の一覧に入れて毎回調べる）。 */
const TRI_GRID_MAX_CELLS = 512;
/** 大きな三角形を登録する粗いセルの、細かいセルに対する倍率。 */
const TRI_GRID_COARSE = 16;

/** 自動のピンの半径（settings.smoothRadius が 0・省略のとき）。 */
export function autoSmoothRadius(length: number, edge: number): number {
  return Math.min(Math.max(edge * PIN_AUTO_EDGE, length * PIN_AUTO_LENGTH), length * PIN_AUTO_MAX);
}

/** 長さに対する解析点の間隔の割合（これより細かくはしない）。 */
const SPACING_RATIO = 1 / 25;
/** 1 つのモデルで求める解析点のおよその上限（面積が大きいモデルは間隔を広げる）。 */
export const POINT_BUDGET = 60000;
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
/** ① との差で、② の点と ① の対応点の法線がこれ（cos）よりそろわなければ対応しないとみなす。 */
const CORRESPOND_DOT = 0.7;
/**
 * CAD（B-rep。面の番号を持つ）で断面をなぞるときの連続性の条件。IGES 等で面が縫い合わされていない（隙間がある）と、
 * 線が自分の面を外れて隙間の向こうの別の面・横の壁・裏の面に当たり、曲率ではなく面どうしの高さの段差を読んでいた。
 * 前の点からの高さの飛び（予想の高さとの差）が歩幅の TRACE_JUMP 倍（と辺の長さの半分の大きい方）以下で、
 * 当たった三角形の法線と前の点の法線の内積が TRACE_NORMAL_DOT 以上の面だけを読む。
 */
const TRACE_JUMP = 0.35;
const TRACE_NORMAL_DOT = 0.77;
/** 連続した面が読めない歩（面の隙間）を飛び越す数。飛び越した歩の高さは前後の点から直線で補う。 */
const TRACE_MAX_MISS = 2;

export type V3 = [number, number, number];

export interface PanelMeshInput {
  positions: Float32Array;
  indices: Uint32Array;
  /** 頂点ごとの単位法線（外向き）。null なら三角形から求める。 */
  normals: Float32Array | null;
  /** 面ごとの三角形の範囲 [先頭, 数]（範囲を選んだ面に絞るとき、① で使う）。 */
  faceRanges?: [number, number][] | null;
  /**
   * faceRanges が CAD（B-rep。STEP・IGES 等）の面か。STL 等のメッシュの faceRanges は平らな領域のまとまりで、面の選択にだけ使う
   * （断面をなぞるときの連続性の条件・同じ面での補い（TRACE_JUMP・interpolate）は B-rep だけ）。
   */
  brep?: boolean;
}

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
    out[a] += nx;
    out[a + 1] += ny;
    out[a + 2] += nz;
    out[b] += nx;
    out[b + 1] += ny;
    out[b + 2] += nz;
    out[c] += nx;
    out[c + 1] += ny;
    out[c + 2] += nz;
  }
  for (let i = 0; i < out.length; i += 3) {
    const l = Math.hypot(out[i], out[i + 1], out[i + 2]) || 1;
    out[i] /= l;
    out[i + 1] /= l;
    out[i + 2] /= l;
  }
  return out;
}

/**
 * 整数の格子の座標 (x, y, z, w) をキーにした、ぶつかりの無いハッシュ表（開番地法）。値は項目の連結リストの先頭で、
 * 項目どうしのつながりは呼び出し側の next 配列に持つ（文字列のキーの Map より桁違いに速く、メモリーも少ない）。
 */
class CellTable {
  private keys: Int32Array;
  private heads: Int32Array;
  private mask: number;
  /** 使っているセルの数（表の半分を超えたら広げる。満杯になると探す処理が終わらないため）。 */
  private used = 0;

  constructor(expected: number) {
    let size = 16;
    while (size < expected * 2) size <<= 1;
    this.mask = size - 1;
    this.keys = new Int32Array(size * 4);
    this.heads = new Int32Array(size).fill(-1);
  }

  /** 表を 2 倍に広げて入れ直す。 */
  private grow(): void {
    const oldKeys = this.keys;
    const oldHeads = this.heads;
    const size = oldHeads.length * 2;
    this.mask = size - 1;
    this.keys = new Int32Array(size * 4);
    this.heads = new Int32Array(size).fill(-1);
    for (let s = 0; s < oldHeads.length; s++) {
      if (oldHeads[s] === -1) continue;
      const k = s * 4;
      const t = this.slot(oldKeys[k], oldKeys[k + 1], oldKeys[k + 2], oldKeys[k + 3], true);
      const nk = t * 4;
      this.keys[nk] = oldKeys[k];
      this.keys[nk + 1] = oldKeys[k + 1];
      this.keys[nk + 2] = oldKeys[k + 2];
      this.keys[nk + 3] = oldKeys[k + 3];
      this.heads[t] = oldHeads[s];
    }
  }

  private slot(x: number, y: number, z: number, w: number, create: boolean): number {
    // キーは Int32Array に入るので、比べる値も同じく 32 ビット整数にそろえる（座標 ÷ 格子が大きいと元の値と一致しなくなる。
    // 丸めで別のセルと同じキーになっても、呼び出し側が実際の距離で確かめる）。
    x |= 0;
    y |= 0;
    z |= 0;
    w |= 0;
    let h = ((Math.imul(x, 73856093) ^ Math.imul(y, 19349663) ^ Math.imul(z, 83492791) ^ Math.imul(w, 2654435761)) >>> 0) & this.mask;
    for (;;) {
      if (this.heads[h] === -1) return create ? h : -1;
      const k = h * 4;
      if (this.keys[k] === x && this.keys[k + 1] === y && this.keys[k + 2] === z && this.keys[k + 3] === w) return h;
      h = (h + 1) & this.mask;
    }
  }

  /** そのセルの連結リストの先頭（無ければ -1）。 */
  head(x: number, y: number, z: number, w = 0): number {
    const s = this.slot(x, y, z, w, false);
    return s < 0 ? -1 : this.heads[s];
  }

  /** そのセルに項目を足す（next[item] に前の先頭を入れる）。セルが新しかったら true。 */
  push(x: number, y: number, z: number, w: number, item: number, next: Int32Array): boolean {
    let s = this.slot(x, y, z, w, true);
    const fresh = this.heads[s] === -1;
    if (fresh) {
      if ((this.used + 1) * 2 > this.heads.length) {
        this.grow();
        s = this.slot(x, y, z, w, true);
      }
      this.used++;
      const k = s * 4;
      this.keys[k] = x | 0;
      this.keys[k + 1] = y | 0;
      this.keys[k + 2] = z | 0;
      this.keys[k + 3] = w | 0;
    }
    next[item] = this.heads[s];
    this.heads[s] = item;
    return fresh;
  }
}

/** 点の近くの頂点を引く索引（一様な格子をハッシュで持つ）と、頂点を共有する三角形の一覧。 */
export class SurfaceSampler {
  readonly pos: Float32Array;
  readonly idx: Uint32Array;
  readonly nrm: Float32Array;
  readonly cell: number;
  readonly edge: number;
  /** 三角形の面積の合計。 */
  readonly area: number;
  /** 三角形ごとの面の番号（faceRanges があるときだけ）。 */
  readonly triFace: Int32Array | null;
  /** triFace が CAD（B-rep）の面か（PanelMeshInput.brep）。 */
  readonly brep: boolean;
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
  /** まとめた頂点の代表（元の頂点の番号）。 */
  private readonly wRep: Int32Array;
  /** 元の頂点 → まとめた頂点の番号。 */
  private readonly wId: Int32Array;
  // 最後に当たった三角形と、交点の重心座標。
  hitTri = -1;
  hitU = 0;
  hitV = 0;
  hitVertex = -1;
  /**
   * 断面をなぞるときの連続性の条件（setTraceGuard。CAD の B-rep だけで使う）。null なら条件なし。
   * n: 前の点の法線、maxT: 線の上の高さ |t| の上限。
   */
  private guard: { nx: number; ny: number; nz: number; maxT: number } | null = null;

  /** 断面をなぞるときの連続性の条件を置く（null で外す）。TRACE_JUMP・TRACE_NORMAL_DOT 参照。 */
  setTraceGuard(n: V3 | null, maxT = Infinity): void {
    this.guard = n ? { nx: n[0], ny: n[1], nz: n[2], maxT } : null;
  }

  /** 交点（rayT）と三角形 tri が連続性の条件を満たすか。 */
  private guardOk(tri: number, t: number): boolean {
    const g = this.guard;
    if (!g) return true;
    if (!(Math.abs(t) <= g.maxT)) return false;
    const nr = this.nrm;
    const ia = this.idx[tri * 3] * 3;
    const ib = this.idx[tri * 3 + 1] * 3;
    const ic = this.idx[tri * 3 + 2] * 3;
    const x = nr[ia] + nr[ib] + nr[ic];
    const y = nr[ia + 1] + nr[ib + 1] + nr[ic + 1];
    const z = nr[ia + 2] + nr[ib + 2] + nr[ic + 2];
    const l = Math.hypot(x, y, z);
    return l > 1e-12 && (x * g.nx + y * g.ny + z * g.nz) / l >= TRACE_NORMAL_DOT;
  }

  constructor(input: PanelMeshInput) {
    this.pos = input.positions;
    this.idx = input.indices;
    this.nrm = input.normals && input.normals.length === this.pos.length ? input.normals : triangleNormals(this.pos, this.idx);
    const { median, p95 } = edgeLengths(this.pos, this.idx);
    this.edge = median;
    this.cell = Math.max(median * 1.5, 1e-9);
    this.area = meshArea(this.pos, this.idx);
    // 大きな三角形（CAD の平らな面）の頂点まで届くよう、辺の長さの 95% 点まで探す（届かない点は値を出さない）。
    this.maxRing = Math.min(6, Math.max(2, Math.ceil(p95 / this.cell) + 1));
    const nTri = Math.floor(this.idx.length / 3);
    if (input.faceRanges?.length) {
      const tf = new Int32Array(nTri).fill(-1);
      input.faceRanges.forEach(([s, c], f) => {
        for (let t = s; t < s + c && t < nTri; t++) tf[t] = f;
      });
      this.triFace = tf;
    } else this.triFace = null;
    this.brep = !!input.brep && this.triFace !== null;
    // 溶接: 辺の長さの 1e-4 倍より近い頂点を 1 つにする（法線は平均）。
    const weld = weldVertices(this.pos, this.nrm, median * 1e-4);
    const m = weld.rep.length;
    this.wPos = weld.pos;
    this.wNrm = weld.nrm;
    this.wRep = weld.rep;
    this.wId = weld.id;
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

  private hash(ix: number, iy: number, iz: number, mask = this.mask): number {
    return ((Math.imul(ix, 73856093) ^ Math.imul(iy, 19349663) ^ Math.imul(iz, 83492791)) >>> 0) & mask;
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
    let bestT = NaN;
    // 近くに頂点が無くても（CAD の平らな面の大きな三角形の中ほど等）、下の三角形の索引で探す。
    for (const v of cands) {
      if (v < 0) break;
      for (let k = this.triStart[v]; k < this.triStart[v + 1]; k++) {
        const tri = this.triItems[k];
        if (this.rayTriangle(tri, x, y, z, nx, ny, nz) && this.guardOk(tri, this.rayT) && (Number.isNaN(bestT) || Math.abs(this.rayT) < Math.abs(bestT))) {
          bestT = this.rayT;
          this.hitTri = tri;
          this.hitU = this.rayU;
          this.hitV = this.rayV;
        }
      }
      // 近い頂点を角に持つ大きな斜めの三角形を延ばした遠い所に当たったときは、点の近くの面ではないので下で探し直す。
      if (!Number.isNaN(bestT) && Math.abs(bestT) <= this.cell * (this.maxRing + 1)) return bestT;
    }
    // 近い頂点の三角形に当たらない（大きさの違う要素の境目で、点を含む大きな三角形の角が近い頂点に入らない等）ときは、
    // 三角形の索引で探し直す。
    const g = this.triGridGet();
    const cx = Math.floor(x / this.cell);
    const cy = Math.floor(y / this.cell);
    const cz = Math.floor(z / this.cell);
    const test = (tri: number) => {
      if (this.rayTriangle(tri, x, y, z, nx, ny, nz) && this.guardOk(tri, this.rayT) && (Number.isNaN(bestT) || Math.abs(this.rayT) < Math.abs(bestT))) {
        bestT = this.rayT;
        this.hitTri = tri;
        this.hitU = this.rayU;
        this.hitV = this.rayV;
      }
    };
    for (let dx = -1; dx <= 1; dx++)
      for (let dy = -1; dy <= 1; dy++)
        for (let dz = -1; dz <= 1; dz++) {
          const h = this.hash(cx + dx, cy + dy, cz + dz, g.mask);
          for (let k = g.start[h]; k < g.start[h + 1]; k++) test(g.items[k]);
        }
    const C = this.cell * TRI_GRID_COARSE;
    const hc = this.hash(Math.floor(x / C), Math.floor(y / C), Math.floor(z / C), g.bigMask);
    for (let k = g.bigStart[hc]; k < g.bigStart[hc + 1]; k++) test(g.bigItems[k]);
    for (let k = 0; k < g.huge.length; k++) test(g.huge[k]);
    if (!Number.isNaN(bestT)) return bestT;
    // 三角形に当たらない（頂点のすぐ近くの細い隙間等）ときは、いちばん近い頂点の接平面で読む。縁の外は値なし。
    const v = cands[0];
    if (v < 0) return NaN;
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
    const tv = (vnx * (px - x) + vny * (py - y) + vnz * (pz - z)) / along;
    const gd = this.guard;
    if (gd && (!(Math.abs(tv) <= gd.maxT) || vnx * gd.nx + vny * gd.ny + vnz * gd.nz < TRACE_NORMAL_DOT)) return NaN;
    this.hitVertex = this.wRep[v];
    return tv;
  }

  /** 直前の heightAt で読んだ点の法線（三角形の頂点の法線を重心座標で補う）。 */
  normalAtHit(): V3 | null {
    const nr = this.nrm;
    if (this.hitTri >= 0) {
      const t = this.hitTri * 3;
      const a = this.idx[t] * 3;
      const b = this.idx[t + 1] * 3;
      const c = this.idx[t + 2] * 3;
      const w = 1 - this.hitU - this.hitV;
      return normalize([
        w * nr[a] + this.hitU * nr[b] + this.hitV * nr[c],
        w * nr[a + 1] + this.hitU * nr[b + 1] + this.hitV * nr[c + 1],
        w * nr[a + 2] + this.hitU * nr[b + 2] + this.hitV * nr[c + 2]
      ]);
    }
    if (this.hitVertex >= 0) {
      const v = this.hitVertex * 3;
      return [nr[v], nr[v + 1], nr[v + 2]];
    }
    return null;
  }

  /** 直前の heightAt で当たった三角形の面の番号（分からなければ -1）。 */
  faceAtHit(): number {
    if (!this.triFace) return -1;
    if (this.hitTri >= 0) return this.triFace[this.hitTri];
    if (this.hitVertex >= 0) {
      // 頂点の接平面で読んだときは、その頂点を角に持つ三角形の面（頂点 → 三角形の表は初めて要るときに作る）。
      if (!this.vertexTri) {
        this.vertexTri = new Int32Array(this.pos.length / 3).fill(-1);
        for (let t = 0; t < this.idx.length; t++) if (this.vertexTri[this.idx[t]] < 0) this.vertexTri[this.idx[t]] = (t / 3) | 0;
      }
      const t = this.vertexTri[this.hitVertex];
      return t >= 0 ? this.triFace[t] : -1;
    }
    return -1;
  }

  private vertexTri: Int32Array | null = null;

  /** 頂点の面の番号（面の番号が無ければ -1）。B-rep の表示用データは面ごとに頂点を持つので 1 つに決まる。 */
  faceOfVertex(v: number): number {
    if (!this.triFace) return -1;
    if (!this.vertexTri) {
      this.vertexTri = new Int32Array(this.pos.length / 3).fill(-1);
      for (let t = 0; t < this.idx.length; t++) if (this.vertexTri[this.idx[t]] < 0) this.vertexTri[this.idx[t]] = (t / 3) | 0;
    }
    const t = this.vertexTri[v];
    return t >= 0 ? this.triFace[t] : -1;
  }

  /**
   * 三角形の索引（外接箱が重なるセルに登録。初めて要るときに作る）。セルが多すぎる大きな三角形（CAD の平らな面等）は
   * TRI_GRID_COARSE 倍の粗いセルに、外接箱を heightAt の「近い」範囲だけ広げて登録する（点の入る粗いセル 1 つを見れば足りる）。
   * huge は粗いセルでも多すぎる三角形（毎回調べる）。
   */
  private triGrid: { start: Int32Array; items: Int32Array; mask: number; bigStart: Int32Array; bigItems: Int32Array; bigMask: number; huge: Int32Array } | null = null;

  private triGridGet(): { start: Int32Array; items: Int32Array; mask: number; bigStart: Int32Array; bigItems: Int32Array; bigMask: number; huge: Int32Array } {
    if (this.triGrid) return this.triGrid;
    const p = this.pos;
    const ix = this.idx;
    const nTri = Math.floor(ix.length / 3);
    const range = new Int32Array(6);
    const cellsOf = (t: number, c: number, pad: number): number => {
      let lx = Infinity, ly = Infinity, lz = Infinity, hx = -Infinity, hy = -Infinity, hz = -Infinity;
      for (let k = 0; k < 3; k++) {
        const v = ix[t * 3 + k] * 3;
        lx = Math.min(lx, p[v]); ly = Math.min(ly, p[v + 1]); lz = Math.min(lz, p[v + 2]);
        hx = Math.max(hx, p[v]); hy = Math.max(hy, p[v + 1]); hz = Math.max(hz, p[v + 2]);
      }
      range[0] = Math.floor((lx - pad) / c); range[1] = Math.floor((hx + pad) / c);
      range[2] = Math.floor((ly - pad) / c); range[3] = Math.floor((hy + pad) / c);
      range[4] = Math.floor((lz - pad) / c); range[5] = Math.floor((hz + pad) / c);
      return (range[1] - range[0] + 1) * (range[3] - range[2] + 1) * (range[5] - range[4] + 1);
    };
    /** tris を大きさ c のセルに登録した索引。 */
    const build = (tris: number[], c: number, pad: number) => {
      let size = 1;
      while (size < tris.length * 2) size <<= 1;
      const mask = size - 1;
      const counts = new Int32Array(size + 1);
      for (const t of tris) {
        cellsOf(t, c, pad);
        for (let i = range[0]; i <= range[1]; i++) for (let j = range[2]; j <= range[3]; j++) for (let k = range[4]; k <= range[5]; k++) counts[this.hash(i, j, k, mask) + 1]++;
      }
      for (let i = 0; i < size; i++) counts[i + 1] += counts[i];
      const items = new Int32Array(counts[size]);
      const fill = counts.slice(0, size);
      for (const t of tris) {
        cellsOf(t, c, pad);
        for (let i = range[0]; i <= range[1]; i++) for (let j = range[2]; j <= range[3]; j++) for (let k = range[4]; k <= range[5]; k++) items[fill[this.hash(i, j, k, mask)]++] = t;
      }
      return { start: counts, items, mask };
    };
    const fine: number[] = [];
    const big: number[] = [];
    const huge: number[] = [];
    const C = this.cell * TRI_GRID_COARSE;
    // 面から少し離れた点（前の高さからの予想・偏差の分だけ戻った点）でも当たるよう、heightAt の「近い」範囲だけ広げる。
    const pad = this.cell * (this.maxRing + 1);
    for (let t = 0; t < nTri; t++) {
      if (cellsOf(t, this.cell, 0) <= TRI_GRID_MAX_CELLS) fine.push(t);
      else if (cellsOf(t, C, pad) <= TRI_GRID_MAX_CELLS) big.push(t);
      else huge.push(t);
    }
    const f = build(fine, this.cell, 0);
    const b = build(big, C, pad);
    return (this.triGrid = { ...f, bigStart: b.start, bigItems: b.items, bigMask: b.mask, huge: Int32Array.from(huge) });
  }

  /**
   * 点 (x, y, z) を通り向き n の線の上の面の高さを、ピンの半径 r の当てはめで読む（heightAt と同じく点からの距離。
   * r が 0 以下なら heightAt のまま）。heightAt が当たった三角形（hitTri 等）はそのまま残る。
   */
  readHeight(x: number, y: number, z: number, nx: number, ny: number, nz: number, r: number): number {
    const t = this.heightAt(x, y, z, nx, ny, nz);
    if (!(r > 0) || !Number.isFinite(t)) return t;
    const hx = x + nx * t;
    const hy = y + ny * t;
    const hz = z + nz * t;
    const fit = this.fitOffset(hx, hy, hz, nx, ny, nz, r);
    if (Number.isFinite(fit)) return t + fit;
    // 半径の中の頂点が足りない（要素の大きい所）: 三角形は曲面の弦なので、頂点の法線で三角形の中を曲面として補う。
    return t + this.phongOffset(hx, hy, hz, nx, ny, nz);
  }

  /**
   * 直前の heightAt で当たった三角形の上の点 h を、頂点の法線で曲面に補った点（Phong tessellation。Boubekeur & Alexa
   * 2008）との n 方向の差。三角形の弦の誤差（大きな要素の曲面で端のピンが面より低く読める）を消す。三角形が無ければ 0。
   */
  private phongOffset(hx: number, hy: number, hz: number, nx: number, ny: number, nz: number): number {
    if (this.hitTri < 0) return 0;
    const t = this.hitTri * 3;
    const w = [1 - this.hitU - this.hitV, this.hitU, this.hitV];
    let ox = 0;
    let oy = 0;
    let oz = 0;
    for (let k = 0; k < 3; k++) {
      const v = this.idx[t + k] * 3;
      // 同じ位置の頂点をまとめて平均した法線（三角形ごとに頂点を持つ STL で、法線が面の法線のままでも滑らかになる）
      const wv = this.wId[this.idx[t + k]] * 3;
      const ax = this.wNrm[wv];
      const ay = this.wNrm[wv + 1];
      const az = this.wNrm[wv + 2];
      // h を頂点の接平面へ写す動き
      const d = (hx - this.pos[v]) * ax + (hy - this.pos[v + 1]) * ay + (hz - this.pos[v + 2]) * az;
      ox -= w[k] * d * ax;
      oy -= w[k] * d * ay;
      oz -= w[k] * d * az;
    }
    // 頂点の接平面への写しの重み付き和は、円弧の弦のたわみ s(1−s)e²/(2R) のちょうど 2 倍になるので半分にする
    // （Phong tessellation の形の係数 α = 1/2。2 次曲面で正確）。
    const off = 0.5 * (ox * nx + oy * ny + oz * nz);
    // 頂点の法線が大きく食い違う所（折れ目の近く等）で飛ばないよう、辺の長さの 5% までにする。
    const lim = this.edge * 0.05;
    return Math.max(-lim, Math.min(lim, off));
  }

  /**
   * 頂点 v の主曲率（k1 ≥ k2、外向きの法線に対して凸 = 正。src/cad/analysis.py と同じ向き）を、周り半径 r の頂点に
   * 当てはめた 2 次曲面から求めて out[0]・out[1] に入れる。外れ値は 1 回除く（ピンの当てはめと同じ）。頂点の法線の差から
   * 求める曲率（読み込み時の値）は、スキャンのノイズ・FEM の節点の凹凸をそのまま拾うので、それをならすのに使う。
   * 頂点が足りなければ false。
   */
  curvatureAt(v: number, r: number, out: Float64Array): boolean {
    const w = this.wId[v] * 3;
    const nx = this.wNrm[w];
    const ny = this.wNrm[w + 1];
    const nz = this.wNrm[w + 2];
    if (!Number.isFinite(this.fitOffset(this.wPos[w], this.wPos[w + 1], this.wPos[w + 2], nx, ny, nz, r))) return false;
    // 当てはめは u・v を r で割った座標。高さ z は外向きの法線の向き。
    const c = this.coef;
    const zu = c[1] / r;
    const zv = c[2] / r;
    const zuu = (2 * c[3]) / (r * r);
    const zuv = c[4] / (r * r);
    const zvv = (2 * c[5]) / (r * r);
    const E = 1 + zu * zu;
    const F = zu * zv;
    const G = 1 + zv * zv;
    const s = Math.sqrt(1 + zu * zu + zv * zv);
    const L = zuu / s;
    const M = zuv / s;
    const N = zvv / s;
    const det = E * G - F * F;
    // 高さが外向きなので、凸（外へふくらむ）面は z の 2 階微分が負。凸 = 正にするため平均曲率の符号を返す。
    const H = -(E * N - 2 * F * M + G * L) / (2 * det);
    const K = (L * N - M * M) / det;
    const root = Math.sqrt(Math.max(0, H * H - K));
    out[0] = H + root;
    out[1] = H - root;
    return Number.isFinite(out[0]) && Number.isFinite(out[1]);
  }

  /** ピンの当てはめ用の頂点の索引（セルの大きさ = 半径。半径が変わったら作り直す）。 */
  private pinGrid: { r: number; start: Int32Array; items: Int32Array; mask: number } | null = null;
  private fu = new Float64Array(256);
  private fv = new Float64Array(256);
  private fz = new Float64Array(256);
  private fw = new Float64Array(256);

  private pinGridGet(r: number): { r: number; start: Int32Array; items: Int32Array; mask: number } {
    if (this.pinGrid && this.pinGrid.r === r) return this.pinGrid;
    const total = this.wRep.length;
    // 半径の中に入るおよその頂点の数（面積あたりの頂点の数 × 円の面積）が多ければ、stride ごとに 1 つだけ入れる。
    const expected = this.area > 0 ? (total / this.area) * Math.PI * r * r : 0;
    const stride = Math.max(1, Math.floor(expected / PIN_TARGET_POINTS));
    // 番号の並びは面の上で規則的なことが多い（行ごと等）ので、番号のハッシュで散らして選ぶ（縞にならないように）。
    const picked: number[] = [];
    for (let i = 0; i < total; i++) if (stride === 1 || (Math.imul(i, 2654435761) >>> 0) % stride === 0) picked.push(i);
    const m = picked.length;
    let size = 1;
    while (size < m * 2) size <<= 1;
    const mask = size - 1;
    const keys = new Int32Array(m);
    const counts = new Int32Array(size + 1);
    for (let j = 0; j < m; j++) {
      const i = picked[j];
      keys[j] = this.hash(Math.floor(this.wPos[i * 3] / r), Math.floor(this.wPos[i * 3 + 1] / r), Math.floor(this.wPos[i * 3 + 2] / r), mask);
      counts[keys[j] + 1]++;
    }
    for (let i = 0; i < size; i++) counts[i + 1] += counts[i];
    const items = new Int32Array(m);
    const fill = counts.slice(0, size);
    for (let j = 0; j < m; j++) items[fill[keys[j]]++] = picked[j];
    return (this.pinGrid = { r, start: counts, items, mask });
  }

  /**
   * 面の上の点 h の周り半径 r の頂点（法線が n とそろうもの）に、n を高さとする 2 次曲面（少なければ平面）を
   * 重み付きの最小二乗で当てはめ、h を通る n の線の上での当てはめの高さ − h の高さ（= 0）を返す。外れ値を 1 回除く。
   * 頂点が足りなければ NaN。
   */
  private fitOffset(hx: number, hy: number, hz: number, nx: number, ny: number, nz: number, r: number): number {
    const g = this.pinGridGet(r);
    // 接平面の向き
    const hlp: V3 = Math.abs(nx) < 0.9 ? [1, 0, 0] : [0, 1, 0];
    const e1 = normalize(cross([nx, ny, nz], hlp));
    if (!e1) return NaN;
    const e2 = cross([nx, ny, nz], e1);
    const cx = Math.floor(hx / r);
    const cy = Math.floor(hy / r);
    const cz = Math.floor(hz / r);
    const r2 = r * r;
    let n = 0;
    for (let dx = -1; dx <= 1; dx++)
      for (let dy = -1; dy <= 1; dy++)
        for (let dz = -1; dz <= 1; dz++) {
          const hsh = this.hash(cx + dx, cy + dy, cz + dz, g.mask);
          for (let k = g.start[hsh]; k < g.start[hsh + 1]; k++) {
            const v = g.items[k];
            const px = this.wPos[v * 3] - hx;
            const py = this.wPos[v * 3 + 1] - hy;
            const pz = this.wPos[v * 3 + 2] - hz;
            const d2 = px * px + py * py + pz * pz;
            if (d2 >= r2) continue;
            if (this.wNrm[v * 3] * nx + this.wNrm[v * 3 + 1] * ny + this.wNrm[v * 3 + 2] * nz < PIN_NORMAL_DOT) continue;
            if (n >= this.fu.length) {
              const grow = (a: Float64Array) => {
                const b = new Float64Array(a.length * 2);
                b.set(a);
                return b;
              };
              this.fu = grow(this.fu);
              this.fv = grow(this.fv);
              this.fz = grow(this.fz);
              this.fw = grow(this.fw);
            }
            this.fu[n] = (px * e1[0] + py * e1[1] + pz * e1[2]) / r;
            this.fv[n] = (px * e2[0] + py * e2[1] + pz * e2[2]) / r;
            this.fz[n] = px * nx + py * ny + pz * nz;
            this.fw[n] = 1 - d2 / r2;
            n++;
          }
        }
    // 平面の当てはめは曲率の分だけ低く（凸では）読むので、2 次曲面が当てはめられないときは Phong の補いに任せる。
    if (n < PIN_MIN_QUADRIC) return NaN;
    let a = fitSurface(this.fu, this.fv, this.fz, this.fw, n, 6, this.coef);
    if (!Number.isFinite(a)) return NaN;
    // 外れ値（メッシュエラーの尖り等）を除いて当てはめ直す。
    const terms = 6;
    let sw = 0;
    let sr = 0;
    for (let i = 0; i < n; i++) {
      const e = this.fz[i] - evalSurface(this.coef, this.fu[i], this.fv[i], terms);
      sw += this.fw[i];
      sr += this.fw[i] * e * e;
    }
    const lim = PIN_OUTLIER * Math.sqrt(sr / Math.max(sw, 1e-30));
    if (lim > 0) {
      let m = 0;
      for (let i = 0; i < n; i++) {
        if (Math.abs(this.fz[i] - evalSurface(this.coef, this.fu[i], this.fv[i], terms)) > lim) continue;
        this.fu[m] = this.fu[i];
        this.fv[m] = this.fv[i];
        this.fz[m] = this.fz[i];
        this.fw[m] = this.fw[i];
        m++;
      }
      if (m < n && m >= PIN_MIN_QUADRIC) {
        const b = fitSurface(this.fu, this.fv, this.fz, this.fw, m, terms, this.coef);
        if (Number.isFinite(b)) a = b;
      }
    }
    return a;
  }

  private readonly coef = new Float64Array(6);

  private rayT = 0;
  private rayU = 0;
  private rayV = 0;

  /** 線と三角形の交点（Möller–Trumbore。t は線の両向き。結果は rayT・rayU・rayV）。法線が線の向きとそろわない三角形・外れは false。 */
  private rayTriangle(tri: number, ox: number, oy: number, oz: number, dx: number, dy: number, dz: number): boolean {
    const p = this.pos;
    const ia = this.idx[tri * 3] * 3;
    const ib = this.idx[tri * 3 + 1] * 3;
    const ic = this.idx[tri * 3 + 2] * 3;
    const nr = this.nrm;
    const dot = (nr[ia] + nr[ib] + nr[ic]) * dx + (nr[ia + 1] + nr[ib + 1] + nr[ic + 1]) * dy + (nr[ia + 2] + nr[ib + 2] + nr[ic + 2]) * dz;
    if (dot < 3 * MIN_NORMAL_DOT) return false;
    const ax = p[ia];
    const ay = p[ia + 1];
    const az = p[ia + 2];
    const e1x = p[ib] - ax;
    const e1y = p[ib + 1] - ay;
    const e1z = p[ib + 2] - az;
    const e2x = p[ic] - ax;
    const e2y = p[ic + 1] - ay;
    const e2z = p[ic + 2] - az;
    const px = dy * e2z - dz * e2y;
    const py = dz * e2x - dx * e2z;
    const pz = dx * e2y - dy * e2x;
    const det = e1x * px + e1y * py + e1z * pz;
    if (Math.abs(det) < 1e-20) return false;
    const inv = 1 / det;
    const tx = ox - ax;
    const ty = oy - ay;
    const tz = oz - az;
    const u = (tx * px + ty * py + tz * pz) * inv;
    const eps = 1e-6;
    if (u < -eps || u > 1 + eps) return false;
    const qx = ty * e1z - tz * e1y;
    const qy = tz * e1x - tx * e1z;
    const qz = tx * e1y - ty * e1x;
    const v = (dx * qx + dy * qy + dz * qz) * inv;
    if (v < -eps || u + v > 1 + eps) return false;
    this.rayT = (e2x * qx + e2y * qy + e2z * qz) * inv;
    this.rayU = u;
    this.rayV = v;
    return true;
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

/** 当てはめの基底 [1, u, v, u², uv, v²] の先頭 terms 個の値。 */
function basis(u: number, v: number, out: Float64Array): void {
  out[0] = 1;
  out[1] = u;
  out[2] = v;
  out[3] = u * u;
  out[4] = u * v;
  out[5] = v * v;
}

const basisBuf = new Float64Array(6);
const normalMat = new Float64Array(36);
const normalRhs = new Float64Array(6);

/** 当てはめた面の (u, v) での高さ。 */
function evalSurface(coef: Float64Array, u: number, v: number, terms: number): number {
  basis(u, v, basisBuf);
  let s = 0;
  for (let i = 0; i < terms; i++) s += coef[i] * basisBuf[i];
  return s;
}

/**
 * 重み付きの最小二乗で z ≈ Σ coef·basis(u, v) を解く（terms = 6 で 2 次曲面、3 で平面）。係数を coef に入れ、
 * (0, 0) での高さ（coef[0]）を返す。解けなければ NaN。
 */
function fitSurface(us: Float64Array, vs: Float64Array, zs: Float64Array, ws: Float64Array, n: number, terms: number, coef: Float64Array): number {
  const A = normalMat;
  const b = normalRhs;
  A.fill(0);
  b.fill(0);
  for (let k = 0; k < n; k++) {
    basis(us[k], vs[k], basisBuf);
    const w = ws[k];
    for (let i = 0; i < terms; i++) {
      const wi = w * basisBuf[i];
      b[i] += wi * zs[k];
      for (let j = i; j < terms; j++) A[i * 6 + j] += wi * basisBuf[j];
    }
  }
  for (let i = 0; i < terms; i++) for (let j = 0; j < i; j++) A[i * 6 + j] = A[j * 6 + i];
  // 部分ピボットのガウスの消去法
  const scale = Math.max(A[0], 1e-300);
  for (let c = 0; c < terms; c++) {
    let piv = c;
    for (let r = c + 1; r < terms; r++) if (Math.abs(A[r * 6 + c]) > Math.abs(A[piv * 6 + c])) piv = r;
    if (Math.abs(A[piv * 6 + c]) < scale * 1e-12) return NaN;
    if (piv !== c) {
      for (let j = 0; j < terms; j++) {
        const t = A[c * 6 + j];
        A[c * 6 + j] = A[piv * 6 + j];
        A[piv * 6 + j] = t;
      }
      const t = b[c];
      b[c] = b[piv];
      b[piv] = t;
    }
    for (let r = c + 1; r < terms; r++) {
      const f = A[r * 6 + c] / A[c * 6 + c];
      if (f === 0) continue;
      for (let j = c; j < terms; j++) A[r * 6 + j] -= f * A[c * 6 + j];
      b[r] -= f * b[c];
    }
  }
  for (let i = terms - 1; i >= 0; i--) {
    let s = b[i];
    for (let j = i + 1; j < terms; j++) s -= A[i * 6 + j] * coef[j];
    coef[i] = s / A[i * 6 + i];
  }
  for (let i = terms; i < 6; i++) coef[i] = 0;
  return coef[0];
}

/**
 * 距離 tol より近い頂点を 1 つにまとめる（格子に丸めた座標で引く。丸めの境目をまたぐ組を逃さないよう隣の格子も見る）。
 * 法線は向きが近い（cos > 0.5）ものだけ足して平均する（薄板の表裏・鋭い折れ目の頂点は位置が同じでも別にしない）。
 */
function weldVertices(pos: Float32Array, nrm: Float32Array, tol: number): { id: Int32Array; rep: Int32Array; pos: Float32Array; nrm: Float32Array } {
  const n = pos.length / 3;
  const q = tol > 0 ? tol : 1e-9;
  const table = new CellTable(n);
  const next = new Int32Array(n);
  const id = new Int32Array(n);
  const rep = new Int32Array(n);
  const sumN = new Float64Array(n * 3);
  let m = 0;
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
          for (let w = table.head(cx + dx, cy + dy, cz + dz); w >= 0; w = next[w]) {
            const r = rep[w];
            if (Math.abs(pos[r * 3] - x) > q || Math.abs(pos[r * 3 + 1] - y) > q || Math.abs(pos[r * 3 + 2] - z) > q) continue;
            if (nrm[r * 3] * nrm[i * 3] + nrm[r * 3 + 1] * nrm[i * 3 + 1] + nrm[r * 3 + 2] * nrm[i * 3 + 2] <= 0.5) continue;
            found = w;
            break;
          }
        }
    if (found < 0) {
      found = m++;
      rep[found] = i;
      table.push(cx, cy, cz, 0, found, next);
    }
    id[i] = found;
    sumN[found * 3] += nrm[i * 3];
    sumN[found * 3 + 1] += nrm[i * 3 + 1];
    sumN[found * 3 + 2] += nrm[i * 3 + 2];
  }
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
  return { id, rep: rep.slice(0, m), pos: wPos, nrm: wNrm };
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

/** 三角形の面積（tris が null ならすべて、あれば三角形ごとの 0/1 の印が 1 のものだけ）。 */
function meshArea(pos: Float32Array, idx: Uint32Array, tris: Uint8Array | null = null): number {
  let sum = 0;
  for (let t = 0; t + 2 < idx.length; t += 3) {
    if (tris && !tris[t / 3]) continue;
    const a = idx[t] * 3;
    const b = idx[t + 1] * 3;
    const c = idx[t + 2] * 3;
    const ux = pos[b] - pos[a];
    const uy = pos[b + 1] - pos[a + 1];
    const uz = pos[b + 2] - pos[a + 2];
    const vx = pos[c] - pos[a];
    const vy = pos[c + 1] - pos[a + 1];
    const vz = pos[c + 2] - pos[a + 2];
    sum += Math.hypot(uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx) / 2;
  }
  return sum;
}

/**
 * 解析点の間隔（自動）。長さの 1/25 を基本に、測る面積が大きいときは解析点が POINT_BUDGET 程度に収まるよう広げる
 * （辺の長さの半分より細かくはしない）。
 */
export function autoSpacing(length: number, area: number, edge: number): number {
  const byLength = length * SPACING_RATIO;
  const byBudget = area > 0 ? Math.sqrt(area / POINT_BUDGET) : 0;
  return Math.max(byLength, byBudget, edge * 0.5);
}

/**
 * 曲率をならして求めるときの解析点の間隔（半径の半分を基本に、面積が大きいときは解析点が POINT_BUDGET の 2 倍ほどに
 * 収まるよう広げる。ならした曲率は半径より細かく変わらないので、ほかの頂点は補えば足りる）。
 */
export function curvatureSpacing(radius: number, area: number, edge: number): number {
  const byBudget = area > 0 ? Math.sqrt(area / (POINT_BUDGET * 2)) : 0;
  return Math.max(radius * 0.5, byBudget, edge * 0.5);
}

/**
 * 片側の断面を読む。p から向き d へ s = step, 2·step, … と進み、各点の高さ（法線の向き）を out に入れる。
 * 読めた点の数を返す（途中で面が切れたらそこまで）。r はピンの半径（0 なら三角形の上の高さのまま）。
 */
function traceSide(sm: SurfaceSampler, px: number, py: number, pz: number, n: V3, d: V3, sign: number, steps: number, step: number, out: Float64Array, r = 0): number {
  // CAD（B-rep）は前の点から連続した面だけを読み、面の隙間は TRACE_MAX_MISS 歩まで飛び越す（TRACE_JUMP 参照）。
  const brep = sm.brep;
  let prev = 0;
  let prev2 = 0;
  let last = 0;
  let miss = 0;
  let gn: V3 = n;
  try {
    for (let k = 1; k <= steps; k++) {
      const s = sign * k * step;
      // 前の 2 点の高さから次の高さを予想し、その近くの面を探す（曲がった面でも外れないように）。
      const pred = k === 1 ? 0 : k === 2 ? prev * 2 : 2 * prev - prev2;
      const x = px + d[0] * s + n[0] * pred;
      const y = py + d[1] * s + n[1] * pred;
      const z = pz + d[2] * s + n[2] * pred;
      if (brep) sm.setTraceGuard(gn, Math.max(step * TRACE_JUMP, sm.edge * 0.5) * (1 + miss));
      const t = sm.readHeight(x, y, z, n[0], n[1], n[2], r);
      if (!Number.isFinite(t)) {
        if (!brep || miss >= TRACE_MAX_MISS) break;
        miss++;
        out[k - 1] = NaN;
        prev2 = prev;
        prev = pred;
        continue;
      }
      const h = pred + t;
      out[k - 1] = h;
      prev2 = prev;
      prev = h;
      last = k;
      miss = 0;
      if (brep) {
        const hn = sm.normalAtHit();
        if (hn) gn = hn;
      }
    }
  } finally {
    if (brep) sm.setTraceGuard(null);
  }
  // 飛び越した歩の高さを前後の読めた点から直線で補う（中心の点は高さ 0）。
  for (let i = 0; i < last; i++) {
    if (Number.isFinite(out[i])) continue;
    let j = i;
    while (j < last && !Number.isFinite(out[j])) j++;
    const h0 = i > 0 ? out[i - 1] : 0;
    const h1 = out[j];
    for (let m = i; m < j; m++) out[m] = h0 + ((h1 - h0) * (m - i + 1)) / (j - i + 1);
    i = j;
  }
  return last;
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

function normalize(v: V3): V3 | null {
  const l = Math.hypot(v[0], v[1], v[2]);
  return l > 1e-9 ? [v[0] / l, v[1] / l, v[2] / l] : null;
}

function cross(a: V3, b: V3): V3 {
  return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
}

/** 接平面に写した向き（法線とほぼ平行な軸は使えないので null）。 */
function tangentOf(axis: V3, n: V3): V3 | null {
  const a = axis[0] * n[0] + axis[1] * n[1] + axis[2] * n[2];
  if (Math.abs(a) > 0.95) return null;
  return normalize([axis[0] - a * n[0], axis[1] - a * n[1], axis[2] - a * n[2]]);
}

/** 点 v で調べる向きの一覧。 */
function directionsAt(n: V3, settings: PanelCheckSettings, axes: V3[]): V3[] {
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
  const out: V3[] = [];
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
 */
function reachSide(sm: SurfaceSampler, p: V3, n: V3, d: V3, sign: number, half: number, buf: Float64Array): number {
  const step = half / STONE_STEPS;
  const k = traceSide(sm, p[0], p[1], p[2], n, d, sign, STONE_STEPS, step, buf);
  if (k >= STONE_STEPS) return half;
  const hk = k > 0 ? buf[k - 1] : 0;
  const hk1 = k > 1 ? buf[k - 2] : 0;
  const slope = k > 0 ? (hk - hk1) / step : 0;
  let a = k * step;
  let b = (k + 1) * step;
  for (let it = 0; it < EDGE_BISECT; it++) {
    const s = (a + b) / 2;
    const pred = hk + slope * (s - k * step);
    const t = sm.heightAt(p[0] + d[0] * sign * s + n[0] * pred, p[1] + d[1] * sign * s + n[1] * pred, p[2] + d[2] * sign * s + n[2] * pred, n[0], n[1], n[2]);
    if (Number.isFinite(t)) a = s;
    else b = s;
  }
  return a;
}

/** 断面の読み取り結果（線ごと。高さは中心の点の接平面からの高さ）。 */
interface Profile {
  /** 線ごとの中心の高さ（中心の線は 0）。読めなかった線は NaN。 */
  z0: Float64Array;
  left: Float64Array[];
  right: Float64Array[];
  nl: Int32Array;
  nr: Int32Array;
}

function makeProfile(lines: number, steps: number): Profile {
  return {
    z0: new Float64Array(lines),
    left: Array.from({ length: lines }, () => new Float64Array(steps)),
    right: Array.from({ length: lines }, () => new Float64Array(steps)),
    nl: new Int32Array(lines),
    nr: new Int32Array(lines)
  };
}

/**
 * 点 p・法線 n・向き d で、中心の線と（offsets の）ずらした線の断面を読む。ずらした線の高さは中心の点の接平面からの高さにする。
 * r はピンの半径（中心の点の高さも当てはめで読む。頂点そのものの凹凸を拾わないように）。
 */
function readProfile(sm: SurfaceSampler, p: V3, n: V3, d: V3, offsets: number[], steps: number, step: number, out: Profile, r = 0): void {
  const c = cross(n, d);
  for (let li = 0; li < offsets.length; li++) {
    const o = offsets[li];
    let ox = p[0];
    let oy = p[1];
    let oz = p[2];
    let z0 = 0;
    // 断面の高さを読み始める点の、p の接平面からの高さ（断面の高さに足す）
    let shift = 0;
    if (o !== 0) {
      const t = sm.readHeight(p[0] + c[0] * o, p[1] + c[1] * o, p[2] + c[2] * o, n[0], n[1], n[2], r);
      if (!Number.isFinite(t)) {
        out.z0[li] = NaN;
        out.nl[li] = 0;
        out.nr[li] = 0;
        continue;
      }
      ox = p[0] + c[0] * o + n[0] * t;
      oy = p[1] + c[1] * o + n[1] * t;
      oz = p[2] + c[2] * o + n[2] * t;
      z0 = t;
      shift = t;
    } else if (r > 0) {
      const t = sm.readHeight(p[0], p[1], p[2], n[0], n[1], n[2], r);
      if (Number.isFinite(t)) z0 = t;
    }
    out.z0[li] = z0;
    out.nl[li] = traceSide(sm, ox, oy, oz, n, d, -1, steps, step, out.left[li], r);
    out.nr[li] = traceSide(sm, ox, oy, oz, n, d, 1, steps, step, out.right[li], r);
    if (shift !== 0) {
      for (let i = 0; i < out.nl[li]; i++) out.left[li][i] += shift;
      for (let i = 0; i < out.nr[li]; i++) out.right[li][i] += shift;
    }
  }
}

/** a ← sign·a − b（① との差の断面。読めた数は少ない方）。 */
function subtractProfile(a: Profile, b: Profile, sign: number): void {
  for (let li = 0; li < a.z0.length; li++) {
    if (!Number.isFinite(a.z0[li]) || !Number.isFinite(b.z0[li])) {
      a.z0[li] = NaN;
      a.nl[li] = 0;
      a.nr[li] = 0;
      continue;
    }
    a.z0[li] = sign * a.z0[li] - b.z0[li];
    a.nl[li] = Math.min(a.nl[li], b.nl[li]);
    a.nr[li] = Math.min(a.nr[li], b.nr[li]);
    for (let i = 0; i < a.nl[li]; i++) a.left[li][i] = sign * a.left[li][i] - b.left[li][i];
    for (let i = 0; i < a.nr[li]; i++) a.right[li][i] = sign * a.right[li][i] - b.right[li][i];
  }
}

/** 断面から 3 点ゲージ・砥石の値と、中心の線が両側とも端まで読めたか。 */
function profileValue(pr: Profile, settings: PanelCheckSettings, steps: number, step: number, env: Float64Array[]): { value: number; full: boolean } {
  const nl = pr.nl[0];
  const nr = pr.nr[0];
  if (settings.kind === 'gauge') {
    if (nl < steps || nr < steps) return { value: NaN, full: false };
    return { value: pr.z0[0] - (pr.left[0][steps - 1] + pr.right[0][steps - 1]) / 2, full: true };
  }
  const need = Math.ceil(steps * STONE_MIN_REACH);
  if (nl < need || nr < need) return { value: NaN, full: false };
  // 線ごとの断面の上側・下側の包絡（ずらした線は中心の線が読めた所まで）。
  const [lMax, rMax, lMin, rMin] = env;
  let z0Max = pr.z0[0];
  let z0Min = pr.z0[0];
  for (let i = 0; i < nl; i++) lMax[i] = lMin[i] = pr.left[0][i];
  for (let i = 0; i < nr; i++) rMax[i] = rMin[i] = pr.right[0][i];
  for (let li = 1; li < pr.z0.length; li++) {
    if (!Number.isFinite(pr.z0[li])) continue;
    z0Max = Math.max(z0Max, pr.z0[li]);
    z0Min = Math.min(z0Min, pr.z0[li]);
    const k = Math.min(nl, pr.nl[li]);
    const m = Math.min(nr, pr.nr[li]);
    for (let i = 0; i < k; i++) {
      lMax[i] = Math.max(lMax[i], pr.left[li][i]);
      lMin[i] = Math.min(lMin[i], pr.left[li][i]);
    }
    for (let i = 0; i < m; i++) {
      rMax[i] = Math.max(rMax[i], pr.right[li][i]);
      rMin[i] = Math.min(rMin[i], pr.right[li][i]);
    }
  }
  const c0 = pr.z0[0];
  const low = settings.side === 'high' ? 0 : lowDepth(lMax, nl, rMax, nr, z0Max, step) + (z0Max - c0);
  const high = settings.side === 'low' ? 0 : highHeight(lMin, nl, rMin, nr, z0Min, step) + (c0 - z0Min);
  const value = settings.side === 'low' ? -low : settings.side === 'high' ? high : low >= high ? -low : high;
  return { value, full: nl === steps && nr === steps };
}

/** ② の点に対応する ① の点（① の座標）と法線、当たった ① の面、② の法線と ① の法線の向きの符号（裏返しのメッシュなら −1）。 */
interface Correspondence {
  q: V3;
  nq: V3;
  face: number;
  sign: number;
}

/** 比較モデル → ① の 4×4（行ごと）。 */
export type Matrix4Rows = number[][];

function applyPoint(M: Matrix4Rows, p: V3): V3 {
  return [
    M[0][0] * p[0] + M[0][1] * p[1] + M[0][2] * p[2] + M[0][3],
    M[1][0] * p[0] + M[1][1] * p[1] + M[1][2] * p[2] + M[1][3],
    M[2][0] * p[0] + M[2][1] * p[1] + M[2][2] * p[2] + M[2][3]
  ];
}

function applyDir(M: Matrix4Rows, d: V3): V3 {
  return [
    M[0][0] * d[0] + M[0][1] * d[1] + M[0][2] * d[2],
    M[1][0] * d[0] + M[1][1] * d[1] + M[1][2] * d[2],
    M[2][0] * d[0] + M[2][1] * d[1] + M[2][2] * d[2]
  ];
}

/**
 * ② の点 p（モデルの座標）・法線 n に対応する ① の点。① の座標に移した点から、偏差 dev の分だけ ① の法線の側へ戻った所を
 * 通る法線の線を ① の三角形に当てる（偏差は ① の外向きの法線の側が正なので、戻ると ① の表面のすぐ近くに来る）。
 * ② の法線が ① と逆向き（裏返しのメッシュ）なら反対向きでも探す。
 */
function correspond(base: SurfaceSampler, M: Matrix4Rows, p: V3, n: V3, dev: number): Correspondence | null {
  const P = applyPoint(M, p);
  const N = normalize(applyDir(M, n));
  if (!N) return null;
  const g = Number.isFinite(dev) ? dev : 0;
  for (const sign of [1, -1]) {
    const nx = N[0] * sign;
    const ny = N[1] * sign;
    const nz = N[2] * sign;
    const sx = P[0] - nx * g;
    const sy = P[1] - ny * g;
    const sz = P[2] - nz * g;
    const t = base.heightAt(sx, sy, sz, nx, ny, nz);
    if (!Number.isFinite(t)) continue;
    const nq = base.normalAtHit();
    if (!nq || nq[0] * nx + nq[1] * ny + nq[2] * nz < CORRESPOND_DOT) continue;
    return { q: [sx + nx * t, sy + ny * t, sz + nz * t], nq, face: base.faceAtHit(), sign };
  }
  return null;
}

/** 1 つのモデルを測るときの条件（Worker の中で使う）。 */
export interface PanelContext {
  sm: SurfaceSampler;
  settings: PanelCheckSettings;
  /** ワールドの X・Y・Z（と 2 点指定の向き）のこのモデルでの向き。 */
  axes: V3[];
  /** ① との差・② の範囲の絞り込みで使う ① とその変換（このモデル → ①）、このモデルの頂点ごとの ① からの偏差。 */
  base: SurfaceSampler | null;
  toBase: Matrix4Rows | null;
  field: Float32Array | null;
  /** ① の面の番号の集合（範囲を絞るとき）。このモデルが ① なら頂点の印 baseMask を使う。 */
  regionFaces: Set<number> | null;
  /** ピンの半径（モデルの単位。① との差では ① の断面も同じ半径で読む）。 */
  smoothRadius: number;
  buf: {
    a: Profile;
    b: Profile;
    env: Float64Array[];
    reach: Float64Array;
  };
}

/** ワールドの軸（と 2 点指定の向き）のこのモデルでの向き。axesRows はワールドの軸 i のこのモデルでの向き（null なら単位行列）。 */
export function modelAxes(axesRows: number[][] | null, settings: PanelCheckSettings): V3[] | null {
  const axes: V3[] = [0, 1, 2].map((i) => {
    const row = axesRows?.[i];
    return (normalize(row && row.length >= 3 ? [row[0], row[1], row[2]] : [i === 0 ? 1 : 0, i === 1 ? 1 : 0, i === 2 ? 1 : 0]) ?? [1, 0, 0]) as V3;
  });
  if (settings.direction === 'line') {
    const l = settings.lineDirection;
    const d = l ? normalize([0, 1, 2].map((k) => l[0] * axes[0][k] + l[1] * axes[1][k] + l[2] * axes[2][k]) as V3) : null;
    if (!d) return null;
    axes.push(d);
  }
  return axes;
}

export function makeContext(
  sm: SurfaceSampler,
  settings: PanelCheckSettings,
  axes: V3[],
  base: SurfaceSampler | null,
  toBase: Matrix4Rows | null,
  field: Float32Array | null,
  regionFaces: Set<number> | null
): PanelContext {
  const steps = Math.max(STONE_STEPS, GAUGE_STEPS);
  return {
    sm,
    settings,
    axes,
    base,
    toBase,
    field,
    regionFaces,
    smoothRadius: settings.smoothRadius && settings.smoothRadius > 0 ? settings.smoothRadius : autoSmoothRadius(settings.length, sm.edge),
    buf: { a: makeProfile(3, steps), b: makeProfile(3, steps), env: Array.from({ length: 4 }, () => new Float64Array(steps)), reach: new Float64Array(steps) }
  };
}

/**
 * 1 つの解析点（頂点 v）の値。縁の近くで定規・砥石が面からはみ出す向きは、edgeShrink なら縁までの短い方の距離に
 * 合わせてピッチ・長さを左右対称に縮めて当てる（設定の長さの MIN_SHRINK_RATIO 未満になる向きは使わない）。
 * ① との差は、① の対応する点でも同じ向き・同じ長さで断面を読み、差の断面で値を出す。
 */
export function valueAt(ctx: PanelContext, v: number): number {
  const { sm } = ctx;
  const p: V3 = [sm.pos[v * 3], sm.pos[v * 3 + 1], sm.pos[v * 3 + 2]];
  const n: V3 = [sm.nrm[v * 3], sm.nrm[v * 3 + 1], sm.nrm[v * 3 + 2]];
  return valueAtPoint(ctx, p, n, ctx.field ? ctx.field[v] : NaN);
}

/** 面の上の点 p（外向きの法線 n）の値（valueAt の中身。dev はこの点の ① からの偏差）。上掛け（buildPatch）の頂点でも使う。 */
export function valueAtPoint(ctx: PanelContext, p: V3, n: V3, dev = NaN): number {
  const { sm, settings } = ctx;
  const diff = settings.reference === 'deviation';
  // ① との差・② を ① の選んだ面に絞るときは、① の対応する点を探す。
  let corr: Correspondence | null = null;
  if (ctx.base && ctx.toBase && (diff || ctx.regionFaces)) {
    corr = correspond(ctx.base, ctx.toBase, p, n, dev);
    if (!corr) return NaN;
    if (ctx.regionFaces && !ctx.regionFaces.has(corr.face)) return NaN;
  } else if (diff) return NaN;
  const half = settings.length / 2;
  const shrink = settings.edgeShrink !== false;
  const minHalf = Math.max(half * MIN_SHRINK_RATIO, sm.edge * 2);
  const gauge = settings.kind === 'gauge';
  const steps = gauge ? GAUGE_STEPS : STONE_STEPS;
  const offsets = !gauge && settings.width > 0 ? [0, -settings.width / 2, settings.width / 2] : [0];
  const { a, b, env, reach } = ctx.buf;
  const useBase = diff && corr && ctx.base && ctx.toBase;
  const evalAlong = (d: V3, dq: V3 | null, h: number) => {
    const step = h / steps;
    readProfile(sm, p, n, d, offsets, steps, step, a, ctx.smoothRadius);
    if (useBase && dq) {
      readProfile(ctx.base!, corr!.q, corr!.nq, dq, offsets, steps, step, b, ctx.smoothRadius);
      subtractProfile(a, b, corr!.sign);
    }
    return profileValue(a, settings, steps, step, env);
  };
  let worst = NaN;
  for (const d of directionsAt(n, settings, ctx.axes)) {
    // ① の上の同じ向き（② の向きを ① の座標へ移し、① の接平面に写す）。
    let dq: V3 | null = null;
    if (useBase) {
      dq = tangentOf(normalize(applyDir(ctx.toBase!, d)) ?? d, corr!.nq);
      if (!dq) continue;
    }
    let r = evalAlong(d, dq, half);
    if (!r.full && shrink) {
      let reachLen = Math.min(reachSide(sm, p, n, d, -1, half, reach), reachSide(sm, p, n, d, 1, half, reach));
      if (useBase && dq) reachLen = Math.min(reachLen, reachSide(ctx.base!, corr!.q, corr!.nq, dq, -1, half, reach), reachSide(ctx.base!, corr!.q, corr!.nq, dq, 1, half, reach));
      // 二分で求めた縁のわずかに内側までにする（縁の上の点を読み損ねないように）。
      const h = reachLen * 0.98;
      if (h < minHalf) continue;
      r = evalAlong(d, dq, h);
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

/** ① の選んだ面の三角形の頂点の印と、その三角形の面積。 */
export function faceMask(sm: SurfaceSampler, faces: Set<number>): { vertices: Uint8Array; area: number } {
  const nTri = Math.floor(sm.idx.length / 3);
  const tris = new Uint8Array(nTri);
  const vertices = new Uint8Array(sm.pos.length / 3);
  if (sm.triFace)
    for (let t = 0; t < nTri; t++) {
      if (!faces.has(sm.triFace[t])) continue;
      tris[t] = 1;
      vertices[sm.idx[t * 3]] = vertices[sm.idx[t * 3 + 1]] = vertices[sm.idx[t * 3 + 2]] = 1;
    }
  return { vertices, area: meshArea(sm.pos, sm.idx, tris) };
}

/** 解析点の一覧（間隔 spacing の格子のセルと法線の区分ごとに最初の頂点。mask があればその頂点だけ）。 */
export function pickPoints(sm: SurfaceSampler, spacing: number, mask: Uint8Array | null): Int32Array {
  const pos = sm.pos;
  const nrm = sm.nrm;
  const nVert = pos.length / 3;
  const out = new Int32Array(nVert);
  let count = 0;
  if (spacing <= sm.edge) {
    for (let i = 0; i < nVert; i++) if (!mask || mask[i]) out[count++] = i;
    return out.slice(0, count);
  }
  const table = new CellTable(Math.min(nVert, 1 << 22));
  const next = new Int32Array(nVert);
  for (let i = 0; i < nVert; i++) {
    if (mask && !mask[i]) continue;
    const fresh = table.push(
      Math.floor(pos[i * 3] / spacing),
      Math.floor(pos[i * 3 + 1] / spacing),
      Math.floor(pos[i * 3 + 2] / spacing),
      normalBucket(nrm[i * 3], nrm[i * 3 + 1], nrm[i * 3 + 2]),
      i,
      next
    );
    if (fresh) out[count++] = i;
  }
  return out.slice(0, count);
}

/**
 * 解析点の値から、すべての頂点の値を補う（周りのセルの解析点から距離の重み。法線の向きがそろうものだけ）。
 * crisp なら、いちばん近い解析点に値が無い頂点は値なしにする（範囲を絞ったときに境目をはっきりさせる）。
 * mask があれば、その頂点だけに値を入れる。
 */
export function interpolate(sm: SurfaceSampler, picked: Int32Array, pointValue: Float64Array, spacing: number, mask: Uint8Array | null, crisp: boolean): Float32Array {
  const pos = sm.pos;
  const nrm = sm.nrm;
  const nVert = pos.length / 3;
  const values = new Float32Array(nVert).fill(NaN);
  if (spacing <= sm.edge) {
    for (let k = 0; k < picked.length; k++) values[picked[k]] = pointValue[k];
    return values;
  }
  const table = new CellTable(picked.length);
  const next = new Int32Array(picked.length);
  for (let k = 0; k < picked.length; k++) {
    const v = picked[k];
    table.push(Math.floor(pos[v * 3] / spacing), Math.floor(pos[v * 3 + 1] / spacing), Math.floor(pos[v * 3 + 2] / spacing), 0, k, next);
  }
  const r2 = (spacing * 1.5) ** 2;
  // CAD（B-rep）は同じ面の解析点があればそれだけで補う（隣の関係ない面の値がにじまないように）。
  const brep = sm.brep;
  const pickedFace = brep ? Int32Array.from(picked, (v) => sm.faceOfVertex(v)) : null;
  for (let i = 0; i < nVert; i++) {
    if (mask && !mask[i]) continue;
    const cx = Math.floor(pos[i * 3] / spacing);
    const cy = Math.floor(pos[i * 3 + 1] / spacing);
    const cz = Math.floor(pos[i * 3 + 2] / spacing);
    let sw = 0;
    let sv = 0;
    let nearD = Infinity;
    let nearOk = false;
    let face = -1;
    let sameFace = false;
    if (pickedFace) {
      face = sm.faceOfVertex(i);
      if (face >= 0)
        for (let dx = -1; dx <= 1 && !sameFace; dx++)
          for (let dy = -1; dy <= 1 && !sameFace; dy++)
            for (let dz = -1; dz <= 1 && !sameFace; dz++)
              for (let k = table.head(cx + dx, cy + dy, cz + dz); k >= 0; k = next[k]) {
                if (pickedFace[k] !== face || !Number.isFinite(pointValue[k])) continue;
                const v = picked[k];
                const ddx = pos[v * 3] - pos[i * 3];
                const ddy = pos[v * 3 + 1] - pos[i * 3 + 1];
                const ddz = pos[v * 3 + 2] - pos[i * 3 + 2];
                if (ddx * ddx + ddy * ddy + ddz * ddz <= r2) {
                  sameFace = true;
                  break;
                }
              }
    }
    for (let dx = -1; dx <= 1; dx++)
      for (let dy = -1; dy <= 1; dy++)
        for (let dz = -1; dz <= 1; dz++)
          for (let k = table.head(cx + dx, cy + dy, cz + dz); k >= 0; k = next[k]) {
            const v = picked[k];
            if (sameFace && pickedFace![k] !== face) continue;
            if (nrm[v * 3] * nrm[i * 3] + nrm[v * 3 + 1] * nrm[i * 3 + 1] + nrm[v * 3 + 2] * nrm[i * 3 + 2] < 0.5) continue;
            const ddx = pos[v * 3] - pos[i * 3];
            const ddy = pos[v * 3 + 1] - pos[i * 3 + 1];
            const ddz = pos[v * 3 + 2] - pos[i * 3 + 2];
            const d2 = ddx * ddx + ddy * ddy + ddz * ddz;
            if (d2 > r2) continue;
            const val = pointValue[k];
            const ok = Number.isFinite(val);
            if (d2 < nearD) {
              nearD = d2;
              nearOk = ok;
            }
            if (!ok) continue;
            const w = 1 / (d2 + spacing * spacing * 0.01);
            sw += w;
            sv += w * val;
          }
    values[i] = sw > 0 && (!crisp || nearOk) ? sv / sw : NaN;
  }
  return values;
}

/**
 * CAD（B-rep）の大きな三角形を細かく割った、値を映すための上掛け。CAD の平らな面・ゆるい曲面は角にしか頂点の無い大きな
 * 三角形で表示されるので、頂点ごとの値では面の中ほどの値を映せず、角（隣の面との境目）の値が面全体に広がっていた。
 * 割った三角形ごとに n × n の小さな三角形にし、その頂点でも値を求めて、ビューアは元の三角形の上に重ねて描く。
 * 頂点は割った三角形ごとに持つ（行 i = 0〜n、列 j = 0〜n − i。重心座標 (1 − (i + j)/n, i/n, j/n)。patchVertex）。
 */
export interface PanelPatch {
  positions: Float32Array;
  normals: Float32Array;
  indices: Uint32Array;
  /** 頂点ごとの値（求まらなければ NaN）。 */
  values: Float32Array;
  /** 割った元の三角形の番号（昇順）・割った数 n・最初の頂点の番号・面の番号。 */
  tris: Int32Array;
  divs: Int32Array;
  starts: Int32Array;
  faces: Int32Array;
}

/** 上掛けの頂点の数を見積もる上限（解析点の数の上限と同じ）。超えるときは割る大きさを広げる。 */
export const PATCH_BUDGET = POINT_BUDGET;

/** 上掛けで割る小さな三角形の辺の長さ: 長さ（ピッチ）のこの割合（値はピッチより細かく変わらないので足りる）。 */
const PATCH_LENGTH_RATIO = 1 / 8;

/** 上掛けで割る三角形の辺の長さ（解析点の間隔より細かくはしない）。 */
export function patchSize(length: number, spacing: number): number {
  return Math.max(spacing, length * PATCH_LENGTH_RATIO);
}

/** 割った三角形の中の頂点 (i, j) の番号。 */
export function patchVertex(start: number, n: number, i: number, j: number): number {
  return start + i * (n + 1) - (i * (i - 1)) / 2 + j;
}

/**
 * sm の三角形のうち、辺の長さが target を超えるもの（faces があればその面の三角形だけ）を割った上掛け（値は NaN のまま）。
 * CAD（B-rep）でなければ、または割る三角形が無ければ null。頂点の数が budget を超えるなら割る大きさを広げる。
 */
export function buildPatch(sm: SurfaceSampler, faces: Set<number> | null, target: number, budget = PATCH_BUDGET): PanelPatch | null {
  if (!sm.brep || !sm.triFace || !(target > 0)) return null;
  const pos = sm.pos;
  const idx = sm.idx;
  const nTri = Math.floor(idx.length / 3);
  const cand: number[] = [];
  const longest: number[] = [];
  for (let t = 0; t < nTri; t++) {
    if (faces && !faces.has(sm.triFace[t])) continue;
    let m = 0;
    for (let k = 0; k < 3; k++) {
      const a = idx[t * 3 + k] * 3;
      const b = idx[t * 3 + ((k + 1) % 3)] * 3;
      m = Math.max(m, Math.hypot(pos[a] - pos[b], pos[a + 1] - pos[b + 1], pos[a + 2] - pos[b + 2]));
    }
    if (m > target) {
      cand.push(t);
      longest.push(m);
    }
  }
  if (!cand.length) return null;
  let size = target;
  let divs: number[] = [];
  for (let it = 0; it < 20; it++) {
    divs = longest.map((m) => Math.ceil(m / size));
    const verts = divs.reduce((s, n) => s + (n > 1 ? ((n + 1) * (n + 2)) / 2 : 0), 0);
    if (verts <= budget) break;
    size *= Math.max(1.05, Math.sqrt(verts / budget));
  }
  const keep = cand.map((_, k) => k).filter((k) => divs[k] > 1);
  if (!keep.length) return null;
  let nv = 0;
  let nt = 0;
  for (const k of keep) {
    nv += ((divs[k] + 1) * (divs[k] + 2)) / 2;
    nt += divs[k] * divs[k];
  }
  const out: PanelPatch = {
    positions: new Float32Array(nv * 3),
    normals: new Float32Array(nv * 3),
    indices: new Uint32Array(nt * 3),
    values: new Float32Array(nv).fill(NaN),
    tris: new Int32Array(keep.length),
    divs: new Int32Array(keep.length),
    starts: new Int32Array(keep.length),
    faces: new Int32Array(keep.length)
  };
  const nr = sm.nrm;
  let v = 0;
  let ti = 0;
  keep.forEach((k, e) => {
    const t = cand[k];
    const n = divs[k];
    out.tris[e] = t;
    out.divs[e] = n;
    out.starts[e] = v;
    out.faces[e] = sm.triFace![t];
    const a = idx[t * 3] * 3;
    const b = idx[t * 3 + 1] * 3;
    const c = idx[t * 3 + 2] * 3;
    for (let i = 0; i <= n; i++)
      for (let j = 0; j <= n - i; j++) {
        const wb = i / n;
        const wc = j / n;
        const wa = 1 - wb - wc;
        for (let d = 0; d < 3; d++) {
          out.positions[v * 3 + d] = wa * pos[a + d] + wb * pos[b + d] + wc * pos[c + d];
          out.normals[v * 3 + d] = wa * nr[a + d] + wb * nr[b + d] + wc * nr[c + d];
        }
        const l = Math.hypot(out.normals[v * 3], out.normals[v * 3 + 1], out.normals[v * 3 + 2]) || 1;
        for (let d = 0; d < 3; d++) out.normals[v * 3 + d] /= l;
        v++;
      }
    const s = out.starts[e];
    for (let i = 0; i < n; i++)
      for (let j = 0; j < n - i; j++) {
        const p0 = patchVertex(s, n, i, j);
        const p1 = patchVertex(s, n, i + 1, j);
        const p2 = patchVertex(s, n, i, j + 1);
        out.indices.set([p0, p1, p2], ti * 3);
        ti++;
        if (j < n - i - 1) {
          out.indices.set([p1, patchVertex(s, n, i + 1, j + 1), p2], ti * 3);
          ti++;
        }
      }
  });
  return out;
}

/** 上掛けの割った三角形 e の、重心座標 (wa, wb, wc)（元の三角形の 3 頂点の順）の点の値（小さな三角形の中で補う）。 */
export function patchValueAt(patch: PanelPatch, e: number, wb: number, wc: number): number {
  const n = patch.divs[e];
  const s = patch.starts[e];
  const x = Math.max(0, Math.min(n, wb * n));
  const y = Math.max(0, Math.min(n - x, wc * n));
  let i = Math.min(n - 1, Math.floor(x));
  let j = Math.min(n - 1 - i, Math.floor(y));
  i = Math.max(0, i);
  j = Math.max(0, j);
  const fx = x - i;
  const fy = y - j;
  const val = patch.values;
  if (fx + fy <= 1 || j >= n - i - 1) {
    const w0 = Math.max(0, 1 - fx - fy);
    return w0 * val[patchVertex(s, n, i, j)] + fx * val[patchVertex(s, n, i + 1, j)] + fy * val[patchVertex(s, n, i, j + 1)];
  }
  // 上側の三角形 (i + 1, j)・(i + 1, j + 1)・(i, j + 1)
  return (1 - fy) * val[patchVertex(s, n, i + 1, j)] + (fx + fy - 1) * val[patchVertex(s, n, i + 1, j + 1)] + (1 - fx) * val[patchVertex(s, n, i, j + 1)];
}

/** 割った三角形の番号 → 上掛けの中の順番（無ければ -1）。tris は昇順。 */
export function patchEntry(patch: PanelPatch, tri: number): number {
  let lo = 0;
  let hi = patch.tris.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const t = patch.tris[mid];
    if (t === tri) return mid;
    if (t < tri) lo = mid + 1;
    else hi = mid - 1;
  }
  return -1;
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
