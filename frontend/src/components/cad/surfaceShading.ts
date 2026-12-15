/**
 * 3D ビューアの表面の解析表示（CadScene から使う。three.js を使うので CadScene と同じく遅延読み込みされる側に置く）。
 *
 * - ゼブラ: 視線の反射の向きが、仮想の照明（ドーム状の縞・モデルを囲む筒に並ぶ蛍光灯・平らなパネルに並ぶ蛍光灯。
 *   円筒・平面は水平／垂直に並べ、照明全体を X・Y・Z 軸の周りに回せる）のどこに当たるかで白黒の縞を描く。
 *   面のつながりの滑らかさ（G0・G1・G2）が縞の切れ・折れ・曲がりで見える。
 *   ZebraLightGuide は、その照明の形（球・筒・パネル）と明るい縞の並び・軸の向きを 3D 空間に重ねて描く。
 * - スカラー（曲率・偏差）: 頂点ごとの値を色にする。曲率は青 → 赤の虹色、偏差は公差内を緑、外側を黄 → 赤・水色 → 青。
 *
 * 法線は src/cad/analysis.py の頂点ごとの法線（ビューア用データの analysis.normals）を使う（無ければ三角形から求めた法線）。
 * 選択・ホバーの強調は頂点ごとの値（attribute hl: 0 = なし、1 = ホバー、2 = 選択）で色を重ねる。
 */
import * as THREE from 'three';
import type { PanelPatch } from './panelInspection';

/** 照明の形。dome = 無限に遠い球に描いた縞、cylinder = モデルを囲む筒に並ぶ蛍光灯、plane = 平らなパネルに並ぶ蛍光灯。 */
export type ZebraLight = 'dome' | 'cylinder' | 'plane';
/** 円筒・平面の蛍光灯の並べ方（回転前の照明の座標で、水平 = 右向きに伸びる、垂直 = 上向きに伸びる）。 */
export type ZebraOrientation = 'horizontal' | 'vertical';
/** 平面の光源の位置を合わせるパネルの点（パネルの中心か、いちばん下の蛍光灯の中央か）。 */
export type ZebraPlaneAnchor = 'center' | 'bottom';

export interface ZebraSettings {
  light: ZebraLight;
  /** 円筒・平面の蛍光灯の向き（ドームでは使わない）。 */
  orientation: ZebraOrientation;
  /**
   * 円筒・平面の蛍光灯の間隔（ピッチ。モデルの単位）。基準の 1 本（平面は位置を合わせる点、円筒は天井・手前の向き）から
   * この間隔で並べる。円筒は筒（半径 3R）の周りに沿って測る。0 以下ならモデル半径からの既定。
   */
  pitch: number;
  /** ドームの縞の間隔（緯度の度。赤道に 1 本を置き、この間隔で並べる）。 */
  domePitchDeg: number;
  /** 明るい部分の割合（0.05〜0.95）。 */
  width: number;
  /**
   * 照明を X・Y・Z 軸の周りに回す角度（度。X → Y → Z の順に回す）。軸は視点に固定なら画面の右・上・手前、
   * モデルに固定ならワールドの X・Y・Z。ドーム・円筒はモデルの中心の周り、平面は位置を合わせる点（planeAnchor）の周りに回す。
   */
  rotXDeg: number;
  rotYDeg: number;
  rotZDeg: number;
  /** 平面の光源の位置の基準点（ワールド座標。既定は原点。ビューアでクリックして選ぶ）。 */
  planeBase: [number, number, number];
  /**
   * 平面の光源（パネルの中心）の、基準点からの X・Y・Z の距離（モデルの単位）。軸は回転と同じ（視点に固定なら画面の右・上・手前、
   * モデルに固定ならワールドの X・Y・Z）。パネルは照明の手前の向きを法線にして向く。
   */
  planeOffset: [number, number, number];
  /**
   * 基準点 + 距離の位置に合わせるパネルの点。center = パネルの中心、bottom = いちばん下の蛍光灯の中央（垂直に並べたときは
   * 蛍光灯の下端 = パネルの下辺の中央）。床からの高さで置きたいときは bottom。回転もこの点の周りに回す。
   */
  planeAnchor: ZebraPlaneAnchor;
  /**
   * 円筒の光源の長さ（軸に沿った全長、モデルの単位。筒はモデルの中心から ±長さ / 2）。範囲の外へ抜ける反射は暗い。
   * 0 以下なら 2 × LIGHT_GUIDE_HALF_LENGTH × モデル半径。
   */
  tubeLength: number;
  /** 平面の光源（長方形のパネル）の幅（照明の右の向き）と高さ（照明の上の向き。モデルの単位）。0 以下なら 2 × LIGHT_PLANE_HALF_SIZE × モデル半径。 */
  planeWidth: number;
  planeHeight: number;
  /** true なら照明を視点に固定（回すと縞が流れる）、false ならモデル（ワールド）に固定。 */
  viewFixed: boolean;
  /** true なら照明（ドーム・トンネル・筒と、その中の明るい縞）の形と向きを 3D 空間に重ねて描く。 */
  showLights: boolean;
  /** true なら塗装面のような艶（視点に固定したキーライトのハイライト・縁の映り込み・上下の明暗の映り込み）を重ねる。 */
  gloss: boolean;
  /**
   * 艶のキーライトの位置（度）。画面の中心を通る視線の軸の周りに、既定の位置（左上手前）から反時計回りに回した角度。
   * 手前への傾き（モデルの中心からの距離）は変えない。
   */
  glossLightDeg: number;
  /**
   * 艶のキーライトの、視線からの傾き（度。0 = 見ている人の後ろから正面に当てる、大きいほど横から当てる）。省くと
   * DEFAULT_GLOSS_LIGHT_TILT_DEG。艶のハイライトは光の向きと視線の中間を向いた面に出るので、画面の正面を向いた面に
   * ハイライトを出すには小さくする（glossLightDeg で回しても、正面を向いた面と光の角度は変わらない）。
   */
  glossLightTiltDeg?: number;
  /**
   * 艶のキーライトの拡散光の強さ（0〜1。省くと DEFAULT_GLOSS_DIFFUSE）。キーライトの向きを向いた面ほど、なだらかに明るくする
   * （鏡のハイライトは光を目に跳ね返す向きの面にしか出ないので、ランプで照らしたように光源の側の面を明るく見せる）。
   */
  glossDiffuse?: number;
  /** true なら白と黒の境界をぼかす（蛍光灯をすりガラス越しに見たような、なだらかな明暗）。 */
  soft: boolean;
  /**
   * ぼかしの強さ（0.05〜1）。境界ごとの明暗の移り変わりの幅を、明るい帯と暗い帯の狭い方の幅に対する割合で表す
   * （1 で帯の真ん中まで移り変わる。幅 0.5 なら正弦波に近い明暗）。
   */
  softness: number;
  /**
   * true なら縞の投影を固定する（オンにしたときの視線の向きで反射を計算し続けるので、視点を回しても縞が面に貼り付いたまま動かない。
   * 視点に固定した照明も、そのときの向きのまま止まる）。
   */
  frozen: boolean;
  /** true なら画面分割で ② ③ ④ を映す画面に、① の縞の白と黒の境界線を重ねる。 */
  baseLines: boolean;
  /** ① の境界線の色（CSS の色）。 */
  baseLineColor: string;
  /** 境界線（① の境界線の重ね描き・カラーマップに重ねる境界線）の太さ（CSS のピクセル。MIN_LINE_WIDTH〜MAX_LINE_WIDTH）。 */
  lineWidth: number;
}

/** 「裏面を色分け」の裏面の色（表は面の色のまま）。CadScene が描き、法線のメニューが見本として出す。 */
export const BACK_FACE_COLOR = '#8c8c8c';

/** ドームの縞の間隔の範囲（度）。 */
export const MIN_DOME_PITCH_DEG = 0.2;
export const MAX_DOME_PITCH_DEG = 90;
/** 円筒・平面の蛍光灯の間隔の下限（モデル半径に対する割合。細かすぎて縞が画面で潰れないように）。 */
const MIN_PITCH_RATIO = 0.002;
/** 境界線の太さの範囲（CSS のピクセル）。 */
export const MIN_LINE_WIDTH = 0.5;
export const MAX_LINE_WIDTH = 10;

/** 境界線の太さを範囲に丸める（数でなければ既定値）。 */
export function clampLineWidth(px: number): number {
  return Number.isFinite(px) ? Math.max(MIN_LINE_WIDTH, Math.min(MAX_LINE_WIDTH, px)) : DEFAULT_ZEBRA.lineWidth;
}

export const DEFAULT_ZEBRA: ZebraSettings = {
  light: 'dome',
  orientation: 'horizontal',
  pitch: 0,
  domePitchDeg: 15,
  width: 0.5,
  rotXDeg: 0,
  rotYDeg: 0,
  rotZDeg: 0,
  planeBase: [0, 0, 0],
  planeOffset: [0, -300, 0],
  planeAnchor: 'center',
  tubeLength: 0,
  planeWidth: 0,
  planeHeight: 0,
  viewFixed: false,
  showLights: false,
  gloss: true,
  glossLightDeg: 0,
  soft: false,
  softness: 0.6,
  frozen: false,
  baseLines: false,
  baseLineColor: '#ff2d55',
  lineWidth: 0.5
};

/**
 * モデルの大きさに合わせた既定のゼブラの設定。照明はモデルに固定し、平面の光源は原点から手前（モデルに固定の手前 = −Y）へ
 * モデル半径の 3 倍に置く。
 */
export function defaultZebra(bbox: { min: number[]; max: number[] }): ZebraSettings {
  return { ...DEFAULT_ZEBRA, ...defaultZebraLightPlacement(bbox, DEFAULT_ZEBRA.viewFixed), ...defaultZebraLightSize(bbox), pitch: defaultZebraPitch(bbox) };
}

/** 蛍光灯の間隔の既定値（平面のパネルの高さの既定を 12 等分した間隔を 2 桁に丸めた値）。 */
export function defaultZebraPitch(bbox: { min: number[]; max: number[] }): number {
  return Number(((2 * LIGHT_PLANE_HALF_SIZE * bboxRadius(bbox)) / 12).toPrecision(2));
}

/** 蛍光灯の間隔（ワールド。0 以下・数でない値はモデル半径からの既定。細かすぎる値は下限まで）。 */
export function zebraPitch(zebra: ZebraSettings, radius: number): number {
  const p = zebra.pitch;
  const fallback = (2 * LIGHT_PLANE_HALF_SIZE * radius) / 12;
  return Math.max(typeof p === 'number' && Number.isFinite(p) && p > 0 ? p : fallback, radius * MIN_PITCH_RATIO);
}

/** ドームの縞の間隔（度。範囲に丸める）。 */
export function domePitchDeg(zebra: ZebraSettings): number {
  const d = zebra.domePitchDeg;
  return typeof d === 'number' && Number.isFinite(d) && d > 0 ? Math.max(MIN_DOME_PITCH_DEG, Math.min(MAX_DOME_PITCH_DEG, d)) : DEFAULT_ZEBRA.domePitchDeg;
}

/**
 * 前の版の設定（縞の数 stripes）を間隔に直す（保存した設定を読むとき）。ドームは 180° / 本数、平面はパネルの高さ（垂直なら幅）/ 本数、
 * 円筒は筒の周り（2π × 3R）/ 本数。
 */
export function migrateZebra(z: Partial<ZebraSettings> & { stripes?: number }, radius: number): Partial<ZebraSettings> {
  const n = typeof z.stripes === 'number' && z.stripes > 0 ? z.stripes : null;
  const { stripes: _drop, ...rest } = z;
  void _drop;
  if (!n) return rest;
  const out: Partial<ZebraSettings> = { ...rest };
  if (out.domePitchDeg === undefined) out.domePitchDeg = 180 / n;
  if (out.pitch === undefined) {
    const sizes = zebraLightHalfSizes({ ...DEFAULT_ZEBRA, ...rest } as ZebraSettings, radius);
    out.pitch =
      z.light === 'cylinder' ? (2 * Math.PI * LIGHT_GUIDE_RADIUS * radius) / n : (2 * (z.orientation === 'vertical' ? sizes.planeW : sizes.planeH)) / n;
  }
  return out;
}

/** モデルの半径（外接箱の対角線の半分。無ければ 100）。 */
function bboxRadius(bbox: { min: number[]; max: number[] }): number {
  const d = Math.hypot(...bbox.max.map((v, i) => v - (bbox.min[i] ?? 0)));
  return Number.isFinite(d) && d > 0 ? d / 2 : 100;
}

/** 光源の大きさの既定値（円筒の長さ・平面の幅と高さ。どれもモデル半径の 8 倍を 2 桁に丸めた値。ガイドの形と同じ）。 */
export function defaultZebraLightSize(bbox: { min: number[]; max: number[] }): Pick<ZebraSettings, 'tubeLength' | 'planeWidth' | 'planeHeight'> {
  const r = bboxRadius(bbox);
  const len = Number((2 * LIGHT_GUIDE_HALF_LENGTH * r).toPrecision(2));
  const side = Number((2 * LIGHT_PLANE_HALF_SIZE * r).toPrecision(2));
  return { tubeLength: len, planeWidth: side, planeHeight: side };
}

/** 光源の大きさの半分（ワールド。円筒の軸に沿った半分の長さ、平面の幅・高さの半分）。0 以下・数でない値はモデル半径からの既定。 */
export function zebraLightHalfSizes(zebra: ZebraSettings, radius: number): { tube: number; planeW: number; planeH: number } {
  const half = (v: number | undefined, fallback: number) => (typeof v === 'number' && Number.isFinite(v) && v > 0 ? v / 2 : fallback * radius);
  return {
    tube: half(zebra.tubeLength, LIGHT_GUIDE_HALF_LENGTH),
    planeW: half(zebra.planeWidth, LIGHT_PLANE_HALF_SIZE),
    planeH: half(zebra.planeHeight, LIGHT_PLANE_HALF_SIZE)
  };
}

/**
 * 光源の置き方の既定値（回転なし・基準点は原点・平面の光源は基準点から手前へモデル半径の 3 倍）。手前は視点に固定なら Z、
 * モデルに固定なら −Y。「光源をリセット」で戻す値。
 */
export function defaultZebraLightPlacement(
  bbox: { min: number[]; max: number[] },
  viewFixed: boolean
): Pick<ZebraSettings, 'rotXDeg' | 'rotYDeg' | 'rotZDeg' | 'planeBase' | 'planeOffset'> {
  const r = bboxRadius(bbox);
  const dist = Number((3 * r).toPrecision(2));
  return { rotXDeg: 0, rotYDeg: 0, rotZDeg: 0, planeBase: [0, 0, 0], planeOffset: viewFixed ? [0, 0, dist] : [0, -dist, 0] };
}

/**
 * 照明の形の大きさ（モデル半径の倍数）。トンネル・筒の半径はシェーダーの tunnel と同じ 3。筒の長さの既定は軸に沿って
 * ±LIGHT_GUIDE_HALF_LENGTH（ZebraSettings の tubeLength で変えられる）。
 */
export const LIGHT_GUIDE_RADIUS = 3;
export const LIGHT_GUIDE_HALF_LENGTH = 4;
/** 平面の光源のパネルの幅・高さの半分の既定（モデル半径の倍数。ZebraSettings の planeWidth・planeHeight で変えられる）。 */
export const LIGHT_PLANE_HALF_SIZE = 4;

/** 曲率の種類。mean = 平均曲率 (k1+k2)/2、gauss = ガウス曲率 k1·k2、k1・k2 = 最大・最小主曲率、absmax = max(|k1|,|k2|)。 */
export type CurvatureKind = 'mean' | 'gauss' | 'k1' | 'k2' | 'absmax';
export const CURVATURE_KINDS: CurvatureKind[] = ['mean', 'gauss', 'k1', 'k2', 'absmax'];

/** スカラーの色の付け方。rainbow = 範囲を青 → 赤、deviation = ±公差を緑、外側を黄 → 赤（正）・水色 → 青（負）。 */
export type ScalarScheme = 'rainbow' | 'deviation';

/** 範囲（最小・最大）の外の値の色（CSS の色）。 */
export interface OutOfRangeColors {
  over: string;
  under: string;
}

/** 範囲外の色の既定値（最大を超える = 明るいマゼンタ、最小を下回る = かなり暗い青）。 */
export const DEFAULT_OUT_OF_RANGE: OutOfRangeColors = { over: '#ff33ff', under: '#000040' };

export interface ScalarDisplay {
  values: Float32Array;
  /** 値を映す上掛け（CAD の大きな三角形を割ったもの。① の上に重ねて描く。3 点ゲージ・砥石だけ）。 */
  patch?: PanelPatch | null;
  min: number;
  max: number;
  /** deviation のときの公差（±）。 */
  tolerance: number;
  scheme: ScalarScheme;
  /** 範囲外の値をこの色で塗る（null・省略なら範囲の端の色のまま）。 */
  outOfRange?: OutOfRangeColors | null;
  /** カラーマップにゼブラを重ねる（null・省略なら重ねない）。照明・縞の設定はゼブラの表示と同じ物。 */
  zebraOverlay?: ZebraOverlay | null;
}

/** カラーマップに重ねるゼブラの描き方。stripes = 暗い帯を暗くする、lines = 白と黒の境界線を引く。 */
export type ZebraOverlayKind = 'stripes' | 'lines';
export const ZEBRA_OVERLAY_KINDS: ZebraOverlayKind[] = ['stripes', 'lines'];

export interface ZebraOverlay {
  kind: ZebraOverlayKind;
  zebra: ZebraSettings;
}

export type SurfaceDisplay = { mode: 'normal' } | { mode: 'zebra'; zebra: ZebraSettings } | { mode: 'scalar'; scalar: ScalarDisplay };

/** 表示が使うゼブラの設定（ゼブラの表示か、カラーマップに重ねるゼブラ。無ければ null）。 */
export function displayZebra(display: SurfaceDisplay | null | undefined): ZebraSettings | null {
  if (display?.mode === 'zebra') return display.zebra;
  if (display?.mode === 'scalar') return display.scalar.zebraOverlay?.zebra ?? null;
  return null;
}

/** 曲率の値（頂点ごと）。 */
export function curvatureValues(k1: Float32Array, k2: Float32Array, kind: CurvatureKind): Float32Array {
  const out = new Float32Array(k1.length);
  for (let i = 0; i < k1.length; i++) {
    const a = k1[i];
    const b = k2[i];
    out[i] = kind === 'mean' ? (a + b) / 2 : kind === 'gauss' ? a * b : kind === 'k1' ? a : kind === 'k2' ? b : Math.max(Math.abs(a), Math.abs(b));
  }
  return out;
}

/**
 * 色の範囲の目安（外れ値に引きずられないよう、ばらつきの lo〜hi 分位点）。symmetric なら 0 を中心にそろえる。
 * 値が多いときは間引いて並べる（数百万頂点でも速く）。
 */
export function autoRange(values: Float32Array, symmetric: boolean, lo = 0.02, hi = 0.98): [number, number] {
  const n = values.length;
  if (!n) return [-1, 1];
  const step = Math.max(1, Math.floor(n / 200000));
  const sample: number[] = [];
  for (let i = 0; i < n; i += step) {
    const v = values[i];
    if (Number.isFinite(v)) sample.push(v);
  }
  if (!sample.length) return [-1, 1];
  sample.sort((a, b) => a - b);
  const q = (p: number) => sample[Math.min(sample.length - 1, Math.max(0, Math.round(p * (sample.length - 1))))];
  let a = q(lo);
  let b = q(hi);
  if (symmetric) {
    const m = Math.max(Math.abs(a), Math.abs(b));
    a = -m;
    b = m;
  }
  if (!(b > a)) {
    const m = Math.max(Math.abs(a), 1e-6);
    return [a - m, a + m];
  }
  return [a, b];
}

/** 虹色（青 → 水色 → 緑 → 黄 → 赤）。t は 0〜1。シェーダーの colormap と同じ式。 */
export function rainbow(t: number): [number, number, number] {
  const c = Math.max(0, Math.min(1, t));
  const f = (x: number) => Math.max(0, Math.min(1, x));
  return [f(1.5 - Math.abs(4 * c - 3)), f(1.5 - Math.abs(4 * c - 2)), f(1.5 - Math.abs(4 * c - 1))];
}

/** 偏差の色（シェーダーと同じ）。 */
export function deviationColor(v: number, min: number, max: number, tol: number): [number, number, number] {
  if (Math.abs(v) <= tol) return [0.2, 0.74, 0.32];
  if (v > 0) return rainbow(0.62 + 0.38 * Math.max(0, Math.min(1, (v - tol) / Math.max(max - tol, 1e-12))));
  return rainbow(0.38 - 0.38 * Math.max(0, Math.min(1, (-v - tol) / Math.max(-min - tol, 1e-12))));
}

/** 凡例（CSS の linear-gradient。左 = min、右 = max）。 */
export function legendGradient(s: Pick<ScalarDisplay, 'min' | 'max' | 'tolerance' | 'scheme'>): string {
  const stops: string[] = [];
  const N = 24;
  for (let i = 0; i <= N; i++) {
    const t = i / N;
    const v = s.min + (s.max - s.min) * t;
    const [r, g, b] = s.scheme === 'deviation' ? deviationColor(v, s.min, s.max, s.tolerance) : rainbow(t);
    stops.push(`rgb(${Math.round(r * 255)}, ${Math.round(g * 255)}, ${Math.round(b * 255)}) ${(t * 100).toFixed(1)}%`);
  }
  return `linear-gradient(to right, ${stops.join(', ')})`;
}

// 断面（sectionPlane.ts）のクリップ面は three.js のチャンクで効かせる（材質に clipping: true が要る）。
const VERTEX = /* glsl */ `
#include <clipping_planes_pars_vertex>
attribute vec3 aNormal;
attribute float hl;
attribute float aScalar;
varying vec3 vNormalW;
varying vec3 vPosW;
varying float vHl;
varying float vScalar;
void main() {
  vNormalW = normalize(mat3(modelMatrix) * aNormal);
  vec4 pw = modelMatrix * vec4(position, 1.0);
  vPosW = pw.xyz;
  vHl = hl;
  vScalar = aScalar;
  vec4 mvPosition = viewMatrix * pw;
  gl_Position = projectionMatrix * mvPosition;
  #include <clipping_planes_vertex>
}
`;

// ゼブラの照明（モデルの縞を描く材質と、照明の形を描く材質で共通）。
const ZEBRA_LIGHTS_GLSL = /* glsl */ `
uniform int uLight;       // 0 = ドーム, 1 = 円筒, 2 = 平面
uniform int uVertical;    // 円筒・平面: 0 = 水平（蛍光灯が右向きに伸びる）, 1 = 垂直（上向きに伸びる）
uniform float uStripes;    // ドーム: 180° あたりの縞の数（= 180 / 間隔の度）
uniform float uPitch;      // 円筒・平面: 蛍光灯の間隔（ワールド）
uniform float uPlaneC0;    // 平面（水平）: パネルの中心から基準の蛍光灯までの下向きの距離（いちばん下の蛍光灯に合わせるとき）
uniform float uWidth;
uniform vec3 uUp;         // 照明の座標の上・手前（見る人の側）・右（ワールドの向き。X・Y・Z の回転を入れた後）
uniform vec3 uFront;
uniform vec3 uRight;
uniform vec3 uCenter;
uniform float uRadius;
uniform vec3 uPlanePos;   // 平面の光源（パネルの中心）の、モデルの中心からの位置（ワールド）
uniform float uTubeHalf;  // 円筒の光源の軸に沿った長さの半分（ワールド。筒はモデルの中心から ±uTubeHalf）
uniform vec2 uPlaneHalf;  // 平面の光源のパネルの幅（照明の右）・高さ（照明の上）の半分（ワールド）
uniform float uSoft;     // 境界のぼかし（0 = くっきり。0〜1 は明るい帯と暗い帯の狭い方の幅に対する、移り変わりの幅の割合）
uniform int uEdgeMode;    // 1 = 縞の代わりに白と黒の境界線（カラーマップに境界線を重ねるとき）
uniform float uLineWidth; // 境界線の太さ（デバイスのピクセル）

// 縞の値 s（整数ごとに 1 本）を、幅 uWidth の明るい帯（中心は fract(s) = uWidth / 2）にする。境界は画面上で 1 ピクセル
// 程度ぼかしてギザギザを抑え、uSoft が 0 より大きければ、その割合の幅でなだらかに移り変わらせる。
// 縞が 1 ピクセルより細かく詰まるところ（曲がりの強い丸め・かすめる反射）は、ちらつかないよう平均の明るさに寄せる。
float band(float s) {
  float w = fwidth(s);
  float aa = clamp(w, 1e-4, 0.5);
  float t = max(aa, uSoft * min(uWidth, 1.0 - uWidth));
  float d = abs(fract(s - 0.5 * uWidth + 0.5) - 0.5);  // 帯の中心からの距離（0〜0.5）
  float lit = 1.0 - smoothstep(0.5 * (uWidth - t), 0.5 * (uWidth + t), d);
  return mix(lit, uWidth, smoothstep(0.35, 0.9, w));
}

// 縞の値 s の明るい帯の中心（fract(s) = uWidth / 2）に、画面上で 1〜2 ピクセルの線を引く（光源の表示用。帯の幅は描かない）。
// 線が詰まりすぎるところは消す。
float centerLine(float s) {
  float w = max(fwidth(s), 1e-5);
  float d = abs(fract(s - 0.5 * uWidth + 0.5) - 0.5);
  return (1.0 - smoothstep(0.6 * w, 1.4 * w, d)) * (1.0 - smoothstep(0.15, 0.4, w));
}

// 縞の値 s の明るい帯と暗い帯の境界（fract(s) = 0 と uWidth。ぼかしたときは移り変わりの真ん中）に、画面上で uLineWidth
// ピクセル（デバイスのピクセル）の線を引く（① の境界線の重ね描き・カラーマップに境界線を重ねる用）。縁は 1 ピクセルでぼかす。
// 線が詰まりすぎるところ（線の太さが、明るい帯と暗い帯の狭い方の幅の半分を超えるところ）は消す。
float edgeLine(float s) {
  float w = max(fwidth(s), 1e-5);
  float d = abs(fract(s - 0.5 * uWidth + 0.5) - 0.5);
  float e = abs(d - 0.5 * uWidth);
  float hw = 0.5 * uLineWidth;
  float dense = w * max(uLineWidth, 1.0) / min(uWidth, 1.0 - uWidth);
  return (1.0 - smoothstep((hw - 0.5) * w, (hw + 0.5) * w, e)) * (1.0 - smoothstep(0.5, 1.0, dense));
}

// 縞の値 s の明るさ。光源の表示（ZEBRA_LINES を定義したシェーダー）では帯の中心線だけ、① の境界線（ZEBRA_EDGES）では
// 白と黒の境界だけ、モデルでは幅のある帯。
float stripe(float s) {
#if defined(ZEBRA_LINES)
  return centerLine(s);
#elif defined(ZEBRA_EDGES)
  return edgeLine(s);
#else
  return uEdgeMode == 1 ? edgeLine(s) : band(s);
#endif
}

// ドーム（無限に遠い球）の向き d の明るさ。軸からの緯度で縞を決める（赤道に明るい帯の中心を置き、uStripes で並べる）。
float domeAt(vec3 d, vec3 axis) {
  return stripe(asin(clamp(dot(d, axis), -1.0, 1.0)) / 3.14159265 * uStripes + 0.5 * uWidth);
}

// 筒の上の点 q（中心からの位置を、軸に垂直な面へ写したもの）の明るさ。軸の周りの角度で決め（基準の向き e1 に 1 本を置き、
// 筒の周りに沿って uPitch の間隔で並べる）、floorDir が 0 でなければ、その向きから ±30 度の範囲（床）は暗い。
float tubeAt(vec3 q, vec3 axis, vec3 e1, vec3 floorDir) {
  if (dot(floorDir, floorDir) > 0.5 && dot(normalize(q), floorDir) > 0.866) return 0.0;
  vec3 e2 = cross(axis, e1);
  float ang = atan(dot(q, e2), dot(q, e1));
  return stripe(ang * 3.0 * uRadius / uPitch + 0.5 * uWidth);
}

// モデルを囲む筒（軸 axis、モデルの中心を通る、半径 3R、長さ ±uTubeHalf）の内側に、軸に沿った蛍光灯が周りに uPitch の間隔で並ぶ。
// 反射の光線が筒に当たる位置の角度で明るさを決める（筒の中からの光線は、筒の長さの中なら必ず当たる。長さの外へ抜ける光線は暗い）。
// floorDir が 0 でなければ、その向きから ±30 度の範囲（床）には蛍光灯を置かない。
float tunnel(vec3 p, vec3 r, vec3 axis, vec3 e1, vec3 floorDir) {
  vec3 pp = p - dot(p, axis) * axis;
  vec3 rp = r - dot(r, axis) * axis;
  float a = dot(rp, rp);
  if (a < 1e-6) return 0.0;  // 軸と平行な反射（筒の端の方へ抜ける）
  float R = 3.0 * uRadius;
  float b = dot(pp, rp);
  float c = dot(pp, pp) - R * R;
  float t = (-b + sqrt(max(b * b - a * c, 0.0))) / a;
  if (abs(dot(p, axis) + t * dot(r, axis)) > uTubeHalf) return 0.0;
  return tubeAt(pp + t * rp, axis, e1, floorDir);
}

// 照明の軸（surfaceShading.ts の lightAxis と同じ式）。ドームは縞の極の向き（上）、円筒は筒の軸、平面はパネルの法線（手前）。
// 水平の円筒: 横向きのトンネル（軸は右）の天井と壁に並ぶ。床は暗い。垂直の円筒: モデルを囲む縦の筒（軸は上）に縦に並ぶ。
vec3 lightAxis() {
  if (uLight == 2) return uFront;
  if (uLight == 1 && uVertical == 0) return uRight;
  return uUp;
}

// 筒の周りの角度を測る基準の向き（水平のトンネルは天井、垂直の筒は手前）。
vec3 tubeRef(vec3 axis) {
  vec3 ref = uVertical == 0 ? uUp : uFront;
  return normalize(ref - dot(ref, axis) * axis);
}

// 平面のパネル（中心からの位置 q）の明るさ。幅 2 × uPlaneHalf.x（右）・高さ 2 × uPlaneHalf.y（上）の長方形の外は暗い。
// 水平なら上下の位置、垂直なら左右の位置で縞を決め、基準の蛍光灯（位置を合わせる点。水平でいちばん下の蛍光灯に合わせるときは
// パネルの中心から uPlaneC0 下）から uPitch の間隔で並べる（surfaceShading.ts の planeAnchorShift と同じ並び）。
float panelAt(vec3 q) {
  float a = dot(q, uRight);
  float b = dot(q, uUp);
  if (abs(a) > uPlaneHalf.x || abs(b) > uPlaneHalf.y) return 0.0;
  float c = uVertical == 1 ? a : b + uPlaneC0;
  return stripe(c / uPitch + 0.5 * uWidth);
}

// 点 p（中心からの位置）から向き r の光線が平面のパネルに当たるところの明るさ（パネルの裏側へ向かう光線も、前に当たれば明るい）。
float plane(vec3 p, vec3 r) {
  float d = dot(r, uFront);
  if (abs(d) < 1e-6) return 0.0;
  float t = dot(uPlanePos - p, uFront) / d;
  if (t <= 0.0) return 0.0;
  return panelAt(p + t * r - uPlanePos);
}

// 点 p（中心からの位置）で、反射の向き r の光線が照明に当たるところの明るさ（モデルの縞と ① の境界線で共通）。
float zebraLit(vec3 p, vec3 r) {
  vec3 axis = lightAxis();
  if (uLight == 0) return domeAt(r, axis);
  if (uLight == 2) return plane(p, r);
  vec3 e1 = tubeRef(axis);
  return tunnel(p, r, axis, e1, uVertical == 0 ? -e1 : vec3(0.0));
}
`;

const FRAGMENT = /* glsl */ `
uniform int uMode;        // 1 = ゼブラ, 2 = スカラー
uniform vec3 uToEye;      // 面からカメラへの向き（平行投影なので一定）
uniform vec3 uReflEye;    // 縞の反射を計算する視線の向き（ふつうは uToEye。投影を固定したときは固定したときの向き）
uniform vec3 uReflUp;     // 映り込みの上下の明暗に使う上向き（ふつうは画面の上。投影を固定したときは固定したときの向き）
uniform int uScheme;     // 0 = 虹色, 1 = 偏差
uniform float uMin;
uniform float uMax;
uniform float uTol;
uniform int uOutOn;       // 1 = 範囲外の値を uOver / uUnder で塗る
uniform int uZebraOver;   // カラーマップに重ねるゼブラ（0 = なし、1 = 縞、2 = 境界線）
uniform vec3 uOver;
uniform vec3 uUnder;
uniform vec3 uHover;
uniform vec3 uSelected;
uniform float uBackTint;  // 1 = 裏面（法線と反対の側）を uBackColor で描く（解析の色より優先）
uniform vec3 uBackColor;
uniform float uGloss;     // 1 = 艶あり
uniform float uGlossDiffuse; // キーライトの拡散光の強さ（0〜1）
uniform vec3 uKeyLight;   // 艶のハイライトを作るキーライトの向き（視点に固定、左上手前）
varying vec3 vNormalW;
varying vec3 vPosW;
varying float vHl;
varying float vScalar;
#include <clipping_planes_pars_fragment>
${ZEBRA_LIGHTS_GLSL}

vec3 rainbow(float t) {
  t = clamp(t, 0.0, 1.0);
  return clamp(vec3(1.5 - abs(4.0 * t - 3.0), 1.5 - abs(4.0 * t - 2.0), 1.5 - abs(4.0 * t - 1.0)), 0.0, 1.0);
}

void main() {
  #include <clipping_planes_fragment>
  vec3 n = normalize(vNormalW);
  if (!gl_FrontFacing) n = -n;
  float facing = abs(dot(n, uToEye));
  vec3 col;
  if (uMode == 1) {
    vec3 r = reflect(-uReflEye, n);
    float lit = zebraLit(vPosW - uCenter, r);
    if (uGloss > 0.5) {
      // 塗装面のような艶。暗い部分には上が明るく下が暗い周りの映り込み、明るい縞は中心ほど白く飛ぶ光にする。
      float sky = 0.5 + 0.5 * dot(r, uReflUp);
      vec3 dark = mix(vec3(0.012, 0.013, 0.016), vec3(0.10, 0.105, 0.115), sky * sky);
      vec3 light = mix(vec3(0.80, 0.81, 0.83), vec3(1.0), sky);
      col = mix(dark, light, lit);
      // 縁ほど映り込みが強くなる（Schlick のフレネル）。縞のコントラストを潰さないよう控えめにする。
      float fres = pow(1.0 - facing, 5.0);
      col = mix(col, vec3(0.75), 0.04 + 0.30 * fres);
      // キーライトの鋭いハイライトと、その周りのにじみ。
      vec3 h = normalize(uKeyLight + uToEye);
      float nh = max(dot(n, h), 0.0);
      col += vec3(0.9) * pow(nh, 220.0) + vec3(0.12) * pow(nh, 18.0);
      // キーライトの拡散光（光源の側を向いた面ほど明るい）。縞の明暗を潰さないよう、暗い所ほど多く足す。
      float diff = max(dot(n, uKeyLight), 0.0);
      col += uGlossDiffuse * 0.5 * diff * (vec3(1.0) - col);
      col = min(col, vec3(1.0));
    } else {
      vec3 dark = vec3(0.06);
      vec3 light = vec3(0.97);
      col = mix(dark, light, lit);
      // 形が読めるよう、少しだけ陰影を残す。
      col *= 0.82 + 0.18 * facing;
    }
  } else {
    float v = vScalar;
    if (v != v) {
      col = vec3(0.55);
    } else if (uOutOn == 1 && v > uMax) {
      col = uOver;
    } else if (uOutOn == 1 && v < uMin) {
      col = uUnder;
    } else if (uScheme == 1) {
      if (abs(v) <= uTol) col = vec3(0.2, 0.74, 0.32);
      else if (v > 0.0) col = rainbow(0.62 + 0.38 * clamp((v - uTol) / max(uMax - uTol, 1e-12), 0.0, 1.0));
      else col = rainbow(0.38 - 0.38 * clamp((-v - uTol) / max(-uMin - uTol, 1e-12), 0.0, 1.0));
    } else {
      col = rainbow((v - uMin) / max(uMax - uMin, 1e-12));
    }
    if (uZebraOver == 1) {
      // ゼブラを重ねる: 暗い帯を暗くする（色は明るい帯で読める）。
      col *= mix(0.28, 1.0, zebraLit(vPosW - uCenter, reflect(-uReflEye, n)));
    }
    col *= 0.5 + 0.5 * facing;
    if (uZebraOver == 2) {
      // ゼブラの白と黒の境界線を引く（uEdgeMode = 1 なので zebraLit は境界線の濃さ）。
      col = mix(col, vec3(0.02), zebraLit(vPosW - uCenter, reflect(-uReflEye, n)));
    }
  }
  if (uBackTint > 0.5 && !gl_FrontFacing) col = uBackColor * (0.55 + 0.45 * facing);
  if (vHl > 1.5) col = mix(col, uSelected, 0.55);
  else if (vHl > 0.5) col = mix(col, uHover, 0.5);
  gl_FragColor = vec4(col, 1.0);
}
`;

/** 解析表示の材質（ゼブラ・スカラー共通）。 */
export function createSurfaceMaterial(): THREE.ShaderMaterial {
  return new THREE.ShaderMaterial({
    vertexShader: VERTEX,
    fragmentShader: FRAGMENT,
    clipping: true,
    side: THREE.DoubleSide,
    polygonOffset: true,
    polygonOffsetFactor: 1,
    polygonOffsetUnits: 1,
    uniforms: {
      uMode: { value: 1 },
      uLight: { value: 0 },
      uVertical: { value: 0 },
      uStripes: { value: 180 / DEFAULT_ZEBRA.domePitchDeg },
      uPitch: { value: 1 },
      uPlaneC0: { value: 0 },
      uWidth: { value: DEFAULT_ZEBRA.width },
      uSoft: { value: 0 },
      uEdgeMode: { value: 0 },
      uLineWidth: { value: DEFAULT_ZEBRA.lineWidth },
      uZebraOver: { value: 0 },
      uUp: { value: new THREE.Vector3(0, 0, 1) },
      uFront: { value: new THREE.Vector3(0, -1, 0) },
      uRight: { value: new THREE.Vector3(1, 0, 0) },
      uToEye: { value: new THREE.Vector3(0, 0, 1) },
      uReflEye: { value: new THREE.Vector3(0, 0, 1) },
      uReflUp: { value: new THREE.Vector3(0, 1, 0) },
      uCenter: { value: new THREE.Vector3() },
      uRadius: { value: 1 },
      uPlanePos: { value: new THREE.Vector3(0, -3, 0) },
      uTubeHalf: { value: LIGHT_GUIDE_HALF_LENGTH },
      uPlaneHalf: { value: new THREE.Vector2(LIGHT_PLANE_HALF_SIZE, LIGHT_PLANE_HALF_SIZE) },
      uScheme: { value: 0 },
      uMin: { value: -1 },
      uMax: { value: 1 },
      uTol: { value: 0 },
      uOutOn: { value: 0 },
      uOver: { value: new THREE.Color(DEFAULT_OUT_OF_RANGE.over) },
      uUnder: { value: new THREE.Color(DEFAULT_OUT_OF_RANGE.under) },
      uHover: { value: new THREE.Color('#1fb6d4') },
      uSelected: { value: new THREE.Color('#ff7a00') },
      uBackTint: { value: 0 },
      uBackColor: { value: new THREE.Color('#8c8c8c') },
      uGloss: { value: DEFAULT_ZEBRA.gloss ? 1 : 0 },
      uGlossDiffuse: { value: DEFAULT_GLOSS_DIFFUSE },
      uKeyLight: { value: new THREE.Vector3(0, 0, 1) }
    }
  });
}

/** 艶のキーライトの既定の向き（カメラの座標。右・上・手前）。glossLightDeg = 0 のときの向き。 */
const GLOSS_KEY_LIGHT = new THREE.Vector3(-0.45, 0.6, 0.66).normalize();
/** 既定の向きの、画面の上での角度（右 = 0、反時計回り。ラジアン）。 */
export const GLOSS_KEY_LIGHT_BASE_RAD = Math.atan2(GLOSS_KEY_LIGHT.y, GLOSS_KEY_LIGHT.x);
/** 艶のキーライトの、視線からの既定の傾き（度。既定の向き GLOSS_KEY_LIGHT の傾き）。 */
export const DEFAULT_GLOSS_LIGHT_TILT_DEG = Math.round((Math.acos(GLOSS_KEY_LIGHT.z) * 180) / Math.PI);
/** 傾きの上限（度。90 で真横から当てる）。 */
export const MAX_GLOSS_LIGHT_TILT_DEG = 85;

/** 艶の拡散光の既定の強さ。 */
export const DEFAULT_GLOSS_DIFFUSE = 0.4;

/** 拡散光の強さを 0〜1 にそろえる（小数第 2 位まで。数でなければ既定）。 */
export function normalizeGlossDiffuse(v: number | undefined): number {
  if (typeof v !== 'number' || !Number.isFinite(v)) return DEFAULT_GLOSS_DIFFUSE;
  return Math.round(Math.max(0, Math.min(1, v)) * 100) / 100;
}

/** 傾きを 0〜MAX_GLOSS_LIGHT_TILT_DEG にそろえる（小数第 1 位まで。数でなければ既定）。 */
export function normalizeGlossLightTiltDeg(deg: number | undefined): number {
  if (typeof deg !== 'number' || !Number.isFinite(deg)) return DEFAULT_GLOSS_LIGHT_TILT_DEG;
  return Math.round(Math.max(0, Math.min(MAX_GLOSS_LIGHT_TILT_DEG, deg)) * 10) / 10;
}

/** 艶のキーライトの向き（カメラの座標）。視線から tilt 度傾け、視線の軸の周りに deg 度、反時計回りに回す。 */
export function glossKeyLightView(deg: number, out = new THREE.Vector3(), tilt: number = DEFAULT_GLOSS_LIGHT_TILT_DEG): THREE.Vector3 {
  const t = normalizeGlossLightTiltDeg(tilt) * (Math.PI / 180);
  const a = GLOSS_KEY_LIGHT_BASE_RAD + (Number.isFinite(deg) ? deg : 0) * (Math.PI / 180);
  return out.set(Math.sin(t) * Math.cos(a), Math.sin(t) * Math.sin(a), Math.cos(t));
}

/** 角度を -180〜180 度にそろえる（小数第 1 位まで）。 */
export function normalizeGlossLightDeg(deg: number): number {
  if (!Number.isFinite(deg)) return 0;
  const d = ((((deg + 180) % 360) + 360) % 360) - 180;
  return Math.round(d * 10) / 10;
}

const _euler = new THREE.Euler();
const _rot = new THREE.Quaternion();
const _base = new THREE.Quaternion();
const DEG = Math.PI / 180;

/**
 * 材質の照明の向きを今のカメラに合わせる（描くたびに呼ぶ）。視点に固定する照明は、カメラの上・手前・右を照明の
 * 上・手前・右にする。モデルに固定する照明は、ワールドの +Z を上、−Y を手前（正面から +Y の向きに見る）、+X を右にする。
 * そのうえで X・Y・Z 軸（視点に固定なら画面の右・上・手前、モデルに固定ならワールドの X・Y・Z）の周りに X → Y → Z の順に回す。
 * 平面の光源の位置は、基準点から回転と同じ X・Y・Z の軸に沿って測る（パネルはその位置を中心に回る）。
 * frozenQ（投影を固定したときのカメラの姿勢）があれば、縞の反射と視点に固定した照明はその姿勢で計算する（縞が動かない）。
 * 陰影・艶のハイライトは今のカメラのまま。
 */
export function updateSurfaceUniforms(
  material: THREE.ShaderMaterial,
  camera: THREE.Camera,
  zebra: ZebraSettings | null,
  frozenQ: THREE.Quaternion | null = null
): void {
  const u = material.uniforms;
  const camQ = camera.quaternion;
  const q = zebra && frozenQ ? frozenQ : camQ;
  (u.uToEye.value as THREE.Vector3).set(0, 0, 1).applyQuaternion(camQ);
  glossKeyLightView(zebra?.glossLightDeg ?? 0, u.uKeyLight.value as THREE.Vector3, zebra?.glossLightTiltDeg).applyQuaternion(camQ);
  (u.uReflEye.value as THREE.Vector3).set(0, 0, 1).applyQuaternion(q);
  (u.uReflUp.value as THREE.Vector3).set(0, 1, 0).applyQuaternion(q);
  if (!zebra) return;
  if (zebra.viewFixed) _base.copy(q);
  else _base.identity();
  _euler.set((zebra.rotXDeg || 0) * DEG, (zebra.rotYDeg || 0) * DEG, (zebra.rotZDeg || 0) * DEG, 'XYZ');
  _rot.setFromEuler(_euler).premultiply(_base);
  // 回す前の照明の上・手前（X・Y・Z の軸の座標で）。右はどちらも +X。
  const upZ = zebra.viewFixed ? 0 : 1;
  const upY = zebra.viewFixed ? 1 : 0;
  const frontY = zebra.viewFixed ? 0 : -1;
  const frontZ = zebra.viewFixed ? 1 : 0;
  (u.uUp.value as THREE.Vector3).set(0, upY, upZ).applyQuaternion(_rot);
  (u.uFront.value as THREE.Vector3).set(0, frontY, frontZ).applyQuaternion(_rot);
  (u.uRight.value as THREE.Vector3).set(1, 0, 0).applyQuaternion(_rot);
  const sizes = zebraLightHalfSizes(zebra, u.uRadius.value as number);
  u.uPitch.value = zebraPitch(zebra, u.uRadius.value as number);
  u.uPlaneC0.value = zebra.orientation === 'vertical' ? 0 : planeAnchorShift(zebra, u.uRadius.value as number);
  u.uTubeHalf.value = sizes.tube;
  (u.uPlaneHalf.value as THREE.Vector2).set(sizes.planeW, sizes.planeH);
  // 合わせる点（パネルの中心か、いちばん下の蛍光灯の中央）= 基準点 + X・Y・Z の距離（軸は回転と同じ）。パネルの中心は
  // そこから回した後の上へ planeAnchorShift だけずらす（回転はその点の周りになる）。シェーダーにはモデルの中心からの位置で渡す。
  (u.uPlanePos.value as THREE.Vector3)
    .copy(planeAnchorPoint(zebra, _base))
    .addScaledVector(u.uUp.value as THREE.Vector3, planeAnchorShift(zebra, u.uRadius.value as number))
    .sub(u.uCenter.value as THREE.Vector3);
}

/** 平面の光源の、位置を合わせる点（ワールド）= 基準点 + X・Y・Z の距離。base は X・Y・Z の軸の向き（視点に固定ならカメラの姿勢）。 */
function planeAnchorPoint(zebra: ZebraSettings, base: THREE.Quaternion): THREE.Vector3 {
  const [ox, oy, oz] = zebra.planeOffset ?? DEFAULT_ZEBRA.planeOffset;
  const [bx, by, bz] = zebra.planeBase ?? DEFAULT_ZEBRA.planeBase;
  return new THREE.Vector3(ox || 0, oy || 0, oz || 0).applyQuaternion(base).add(new THREE.Vector3(bx || 0, by || 0, bz || 0));
}

/**
 * 位置を合わせる点から、パネルの中心までの（回した後の）上向きの距離。中心なら 0。いちばん下の蛍光灯なら、水平は
 * h − ピッチ / 2（いちばん下の蛍光灯をパネルの下辺からピッチの半分の高さに置く。シェーダーの panelAt と同じ並び）、
 * 垂直は h（蛍光灯の下端）。h はパネルの高さの半分。
 */
export function planeAnchorShift(zebra: ZebraSettings, radius: number): number {
  if (zebra.planeAnchor !== 'bottom') return 0;
  const h = zebraLightHalfSizes(zebra, radius).planeH;
  if (zebra.orientation === 'vertical') return h;
  return Math.max(0, h - zebraPitch(zebra, radius) / 2);
}

/**
 * 光源のギズモ（zebraGizmo.ts）のつまみ。move = 軸に沿って動かす（平面の光源だけ）、rotate = 軸の周りに回す。
 * axis は 0〜2 = X・Y・Z で、回転・位置の欄と同じ軸（視点に固定なら画面の右・上・手前、モデルに固定ならワールドの X・Y・Z）。
 */
export interface ZebraHandle {
  kind: 'move' | 'rotate';
  axis: 0 | 1 | 2;
}

/** 回転・位置の欄の X・Y・Z の軸の向き（視点に固定ならカメラの姿勢、モデルに固定ならワールド）。 */
export function zebraAxesQuaternion(zebra: ZebraSettings, camQ: THREE.Quaternion): THREE.Quaternion {
  return zebra.viewFixed ? camQ.clone() : new THREE.Quaternion();
}

/** 光源を回す中心（ギズモを置く点）。平面は位置を合わせる点（基準点 + X・Y・Z の距離）、ドーム・円筒はモデルの中心。 */
export function zebraPivot(zebra: ZebraSettings, camQ: THREE.Quaternion, center: THREE.Vector3): THREE.Vector3 {
  return zebra.light === 'plane' ? planeAnchorPoint(zebra, zebraAxesQuaternion(zebra, camQ)) : center.clone();
}

/** 小数点以下を、step の桁にそろえる（step は 10 のべき乗の目安）。 */
function roundTo(v: number, step: number): number {
  if (!(step > 0)) return v;
  const p = Math.pow(10, Math.floor(Math.log10(step)));
  // 浮動小数点の端数（0.30000000000000004 など）を落とす。
  return Number((Math.round(v / p) * p).toPrecision(12));
}

/**
 * ギズモのつまみ handle をつかんで、画面上で (dx, dy) ピクセル（右・下が正）ドラッグした後の設定を返す。
 * grab はつかんだ点（ワールド。回転では輪の上の点）、pivot はギズモの中心、worldPerPixel は画面の 1 ピクセルのワールドでの長さ。
 * つかんだ点がマウスに付いてくるよう、ドラッグを軸（移動）・輪の接線（回転）の画面上の向きに写して量を決める。
 * 回転は今の照明の向きに軸の周りの回転を足し、X・Y・Z の角度（X → Y → Z の順。updateSurfaceUniforms と同じ）に直す。
 * 毎回ドラッグを始めたときの設定 start から計算するので、丸めの誤差はたまらない。
 */
export function dragZebraLight(
  start: ZebraSettings,
  camQ: THREE.Quaternion,
  handle: ZebraHandle,
  grab: THREE.Vector3,
  pivot: THREE.Vector3,
  dx: number,
  dy: number,
  worldPerPixel: number,
  /** 回転・位置の欄の軸に使うカメラの姿勢（投影を固定しているときは固定したときの姿勢。省略なら camQ）。 */
  axesCamQ: THREE.Quaternion = camQ
): ZebraSettings {
  const s = Math.max(worldPerPixel, 1e-12);
  const base = zebraAxesQuaternion(start, axesCamQ);
  const axis = new THREE.Vector3(handle.axis === 0 ? 1 : 0, handle.axis === 1 ? 1 : 0, handle.axis === 2 ? 1 : 0).applyQuaternion(base);
  const camRight = new THREE.Vector3(1, 0, 0).applyQuaternion(camQ);
  const camUp = new THREE.Vector3(0, 1, 0).applyQuaternion(camQ);
  // ワールドの向き v に 1 だけ進んだときの、画面上の移動（ピクセル。平行投影なので場所によらない）。
  const toScreen = (v: THREE.Vector3) => ({ x: v.dot(camRight) / s, y: -v.dot(camUp) / s });
  // ドラッグを、画面上の向き p に沿った量（p の長さを 1 進む単位として）にする。p が短すぎる（ほぼ画面の奥向き）ときは縦のドラッグを使う。
  const along = (p: { x: number; y: number }, fallback: number) => {
    const len2 = p.x * p.x + p.y * p.y;
    return len2 > 0.04 / (s * s) ? (dx * p.x + dy * p.y) / len2 : fallback;
  };
  if (handle.kind === 'move') {
    const t = along(toScreen(axis), -dy * s);
    const off: [number, number, number] = [...(start.planeOffset ?? DEFAULT_ZEBRA.planeOffset)];
    off[handle.axis] = roundTo(off[handle.axis] + t, s);
    return { ...start, planeOffset: off };
  }
  // 輪の上のつかんだ点が、軸の周りに 1 ラジアン回ったときに動く向き（接線）。
  const tangent = new THREE.Vector3().crossVectors(axis, grab.clone().sub(pivot));
  const angle = along(toScreen(tangent), -dy * 0.01);
  const rot = new THREE.Quaternion()
    .setFromEuler(new THREE.Euler((start.rotXDeg || 0) * DEG, (start.rotYDeg || 0) * DEG, (start.rotZDeg || 0) * DEG, 'XYZ'))
    .premultiply(base)
    .premultiply(new THREE.Quaternion().setFromAxisAngle(axis, angle));
  const e = new THREE.Euler().setFromQuaternion(base.clone().invert().multiply(rot), 'XYZ');
  const deg = (a: number) => roundTo(a / DEG, 0.1);
  return { ...start, rotXDeg: deg(e.x), rotYDeg: deg(e.y), rotZDeg: deg(e.z) };
}

// ① の縞の白と黒の境界線だけを描く（ほかは捨てる）。縞はモデルと同じ式（zebraLit）。
const EDGE_FRAGMENT = /* glsl */ `
#define ZEBRA_EDGES
uniform vec3 uReflEye;
uniform vec3 uLineColor;
varying vec3 vNormalW;
varying vec3 vPosW;
${ZEBRA_LIGHTS_GLSL}
void main() {
  vec3 n = normalize(vNormalW);
  if (!gl_FrontFacing) n = -n;
  float a = zebraLit(vPosW - uCenter, reflect(-uReflEye, n));
  if (a < 0.02) discard;
  gl_FragColor = vec4(uLineColor, a);
}
`;

/**
 * 画面分割で ② ③ ④ を映す画面に、① の縞の白と黒の境界線を重ねる。その画面を描いた後に奥行きを消し、① の面の奥行きだけを
 * 描いてから、その奥行きと同じところに境界線を描く（① の面が ② の面の奥にあっても手前にあっても、① の見える面の線が出る）。
 * ① の面の形（geometry）と縞の uniform（解析表示の材質と同じ物）を共有するので、① の縞の設定がそのまま映る。
 */
export class ZebraBaseLines {
  private readonly scene = new THREE.Scene();
  private readonly depthMaterial: THREE.ShaderMaterial;
  private readonly lineMaterial: THREE.ShaderMaterial;
  private readonly depthMesh: THREE.Mesh;
  private readonly lineMesh: THREE.Mesh;
  /** 共有している ① の解析表示の材質（変わったら作り直す）。 */
  readonly surface: THREE.ShaderMaterial;

  constructor(surface: THREE.ShaderMaterial) {
    this.surface = surface;
    const su = surface.uniforms;
    // 奥行きの計算を境界線と同じ頂点シェーダー・同じ polygonOffset にして、同じ奥行きの点だけ（LessEqual）線を描く。
    const common = { vertexShader: VERTEX, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 };
    this.depthMaterial = new THREE.ShaderMaterial({ ...common, fragmentShader: 'void main() { gl_FragColor = vec4(0.0); }', colorWrite: false });
    this.lineMaterial = new THREE.ShaderMaterial({
      ...common,
      fragmentShader: EDGE_FRAGMENT,
      transparent: true,
      depthWrite: false,
      depthFunc: THREE.LessEqualDepth,
      uniforms: {
        uLight: su.uLight,
        uVertical: su.uVertical,
        uStripes: su.uStripes,
        uPitch: su.uPitch,
        uPlaneC0: su.uPlaneC0,
        uWidth: su.uWidth,
        uSoft: su.uSoft,
        uUp: su.uUp,
        uFront: su.uFront,
        uRight: su.uRight,
        uCenter: su.uCenter,
        uRadius: su.uRadius,
        uPlanePos: su.uPlanePos,
        uTubeHalf: su.uTubeHalf,
        uPlaneHalf: su.uPlaneHalf,
        uReflEye: su.uReflEye,
        uLineWidth: su.uLineWidth,
        uLineColor: { value: new THREE.Color(DEFAULT_ZEBRA.baseLineColor) }
      }
    });
    this.depthMesh = new THREE.Mesh(new THREE.BufferGeometry(), this.depthMaterial);
    this.lineMesh = new THREE.Mesh(new THREE.BufferGeometry(), this.lineMaterial);
    for (const m of [this.depthMesh, this.lineMesh]) {
      m.matrixAutoUpdate = false;
      m.frustumCulled = false;
    }
    this.lineMesh.renderOrder = 1;
    this.scene.add(this.depthMesh, this.lineMesh);
  }

  /**
   * 今の画面（viewport・scissor を合わせた後）に、① の面 base の境界線を重ねて描く。画面の色は消さず、奥行きだけ消す。
   */
  render(renderer: THREE.WebGLRenderer, camera: THREE.Camera, base: THREE.Mesh, color: string): void {
    for (const m of [this.depthMesh, this.lineMesh]) {
      m.geometry = base.geometry;
      m.matrix.copy(base.matrixWorld);
      m.matrixWorld.copy(base.matrixWorld);
    }
    (this.lineMaterial.uniforms.uLineColor.value as THREE.Color).set(color);
    const autoClear = renderer.autoClear;
    const layers = camera.layers.mask;
    renderer.autoClear = false;
    camera.layers.enableAll();
    try {
      renderer.clearDepth();
      renderer.render(this.scene, camera);
    } finally {
      renderer.autoClear = autoClear;
      camera.layers.mask = layers;
    }
  }

  dispose(): void {
    // geometry は ① の面の物なので消さない。
    this.depthMaterial.dispose();
    this.lineMaterial.dispose();
  }
}

/** 表示の設定を材質に入れる。 */
export function applySurfaceDisplay(material: THREE.ShaderMaterial, display: SurfaceDisplay): void {
  const u = material.uniforms;
  const z = displayZebra(display);
  if (z) {
    u.uLight.value = z.light === 'cylinder' ? 1 : z.light === 'plane' ? 2 : 0;
    u.uVertical.value = z.orientation === 'vertical' ? 1 : 0;
    u.uStripes.value = 180 / domePitchDeg(z);
    u.uWidth.value = Math.max(0.05, Math.min(0.95, z.width));
    u.uGloss.value = z.gloss ? 1 : 0;
    u.uGlossDiffuse.value = normalizeGlossDiffuse(z.glossDiffuse);
    u.uSoft.value = z.soft ? Math.max(0.05, Math.min(1, z.softness)) : 0;
    // 太さは CSS のピクセルで持ち、シェーダーにはデバイスのピクセルで渡す（fwidth はデバイスのピクセル）。
    const dpr = typeof window !== 'undefined' ? window.devicePixelRatio || 1 : 1;
    u.uLineWidth.value = clampLineWidth(z.lineWidth) * dpr;
  }
  if (display.mode === 'zebra') {
    u.uMode.value = 1;
    u.uEdgeMode.value = 0;
    u.uZebraOver.value = 0;
  } else if (display.mode === 'scalar') {
    const s = display.scalar;
    const over = s.zebraOverlay?.kind;
    u.uMode.value = 2;
    u.uZebraOver.value = over === 'stripes' ? 1 : over === 'lines' ? 2 : 0;
    u.uEdgeMode.value = over === 'lines' ? 1 : 0;
    u.uScheme.value = s.scheme === 'deviation' ? 1 : 0;
    u.uMin.value = s.min;
    u.uMax.value = s.max;
    u.uTol.value = Math.max(0, s.tolerance);
    u.uOutOn.value = s.outOfRange ? 1 : 0;
    if (s.outOfRange) {
      (u.uOver.value as THREE.Color).set(s.outOfRange.over);
      (u.uUnder.value as THREE.Color).set(s.outOfRange.under);
    }
  }
}

const GUIDE_VERTEX = /* glsl */ `
varying vec3 vPosW;
void main() {
  vec4 pw = modelMatrix * vec4(position, 1.0);
  vPosW = pw.xyz;
  gl_Position = projectionMatrix * viewMatrix * pw;
}
`;

// 照明の形の上に、蛍光灯（明るい縞）の中心線だけを、モデルの縞と同じ式（ZEBRA_LIGHTS_GLSL）で描く（幅のある帯は
// モデルを隠して邪魔なので描かない）。ドームは中心から見た向き、トンネル・筒はその点の軸の周りの角度、パネルはその上の
// 位置で決まる。照明の形そのものはごく薄く描く。手前側の壁（表から見える面）の線は、モデルの縞が見えるよう薄くする。
const GUIDE_FRAGMENT = /* glsl */ `
#define ZEBRA_LINES
uniform vec3 uLitColor;
uniform vec3 uDarkColor;
varying vec3 vPosW;
${ZEBRA_LIGHTS_GLSL}
void main() {
  vec3 p = vPosW - uCenter;
  vec3 axis = lightAxis();
  float lit;
  if (uLight == 0) {
    lit = domeAt(normalize(p), axis);
  } else if (uLight == 2) {
    lit = panelAt(p - uPlanePos);
  } else {
    vec3 e1 = tubeRef(axis);
    lit = tubeAt(p - dot(p, axis) * axis, axis, e1, uVertical == 0 ? -e1 : vec3(0.0));
  }
  float side = uLight == 2 ? 0.8 : (gl_FrontFacing ? 0.35 : 0.9);
  gl_FragColor = vec4(mix(uDarkColor, uLitColor, lit), mix(0.025, 1.0, lit) * side);
}
`;

/** 照明の軸（シェーダーの lightAxis と同じ式）。up・front・right は updateSurfaceUniforms で入れた照明の座標。 */
function lightAxis(zebra: ZebraSettings, up: THREE.Vector3, front: THREE.Vector3, right: THREE.Vector3): THREE.Vector3 {
  if (zebra.light === 'plane') return front.clone();
  if (zebra.light === 'cylinder' && zebra.orientation !== 'vertical') return right.clone();
  return up.clone();
}

const Y_AXIS = new THREE.Vector3(0, 1, 0);
const GUIDE_AXIS_COLOR = 0xff9f1c;
const _basis = new THREE.Matrix4();

/**
 * ゼブラの照明の形を 3D 空間に描く（ドームは半径 3R の球、円筒は半径 3R・設定の長さ〔既定 8R〕の筒、平面は設定の幅×高さ
 * 〔既定 8R × 8R〕の長方形のパネル）。
 * 明るい縞（蛍光灯）は解析表示の材質と同じ uniform を使って同じ式で描くので、本数・幅・回転・位置・向きの変更がそのまま映る。
 * 照明の軸（ドームは縞の極、円筒は筒の軸、平面はパネルからモデルへ向かう法線）を矢印で示す。選択・当たり判定の対象にはしない。
 */
export class ZebraLightGuide {
  readonly group = new THREE.Group();
  private readonly material: THREE.ShaderMaterial;
  private readonly dome: THREE.Mesh;
  private readonly tube: THREE.Mesh;
  private readonly panel: THREE.Mesh;
  private readonly arrow: THREE.ArrowHelper;
  /** 平面の光源の基準点の印と、基準点から位置を合わせた点（パネルの中心か、いちばん下の蛍光灯の中央）への線。 */
  private readonly baseMarker: THREE.Points;
  private readonly baseLine: THREE.Line;

  constructor(surface: THREE.ShaderMaterial) {
    const su = surface.uniforms;
    this.material = new THREE.ShaderMaterial({
      vertexShader: GUIDE_VERTEX,
      fragmentShader: GUIDE_FRAGMENT,
      side: THREE.DoubleSide,
      transparent: true,
      depthWrite: false,
      // 照明の値はモデルの材質と同じ uniform（同じ物）を共有する。
      uniforms: {
        uLight: su.uLight,
        uVertical: su.uVertical,
        uStripes: su.uStripes,
        uPitch: su.uPitch,
        uPlaneC0: su.uPlaneC0,
        uWidth: su.uWidth,
        uSoft: su.uSoft,
        uUp: su.uUp,
        uFront: su.uFront,
        uRight: su.uRight,
        uCenter: su.uCenter,
        uRadius: su.uRadius,
        uPlanePos: su.uPlanePos,
        uTubeHalf: su.uTubeHalf,
        uPlaneHalf: su.uPlaneHalf,
        uLitColor: { value: new THREE.Color('#ffe9a8') },
        uDarkColor: { value: new THREE.Color('#3a4252') }
      }
    });
    this.dome = new THREE.Mesh(new THREE.SphereGeometry(1, 128, 64), this.material);
    this.tube = new THREE.Mesh(new THREE.CylinderGeometry(1, 1, 2, 256, 1, true), this.material);
    this.panel = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), this.material);
    this.arrow = new THREE.ArrowHelper(Y_AXIS, new THREE.Vector3(), 1, GUIDE_AXIS_COLOR);
    const markerGeometry = new THREE.BufferGeometry();
    markerGeometry.setAttribute('position', new THREE.BufferAttribute(new Float32Array(3), 3));
    this.baseMarker = new THREE.Points(
      markerGeometry,
      new THREE.PointsMaterial({ size: 9, sizeAttenuation: false, color: GUIDE_AXIS_COLOR, depthTest: false, transparent: true })
    );
    const lineGeometry = new THREE.BufferGeometry();
    lineGeometry.setAttribute('position', new THREE.BufferAttribute(new Float32Array(6), 3));
    this.baseLine = new THREE.Line(lineGeometry, new THREE.LineBasicMaterial({ color: GUIDE_AXIS_COLOR, transparent: true, opacity: 0.6, depthTest: false }));
    for (const o of [this.dome, this.tube, this.panel, this.baseMarker, this.baseLine]) {
      o.renderOrder = 2;
      o.frustumCulled = false;
    }
    this.baseMarker.renderOrder = 4;
    this.group.add(this.dome, this.tube, this.panel, this.arrow, this.baseMarker, this.baseLine);
    this.group.visible = false;
  }

  /** 形と向きを今の設定・照明の座標に合わせる（updateSurfaceUniforms の後、描くたびに呼ぶ）。 */
  update(zebra: ZebraSettings, center: THREE.Vector3, radius: number): void {
    const u = this.material.uniforms;
    const up = u.uUp.value as THREE.Vector3;
    const front = u.uFront.value as THREE.Vector3;
    const right = u.uRight.value as THREE.Vector3;
    const axis = lightAxis(zebra, up, front, right);
    const R = LIGHT_GUIDE_RADIUS * radius;
    const sizes = zebraLightHalfSizes(zebra, radius);
    this.dome.visible = zebra.light === 'dome';
    this.tube.visible = zebra.light === 'cylinder';
    this.panel.visible = zebra.light === 'plane';
    this.baseMarker.visible = zebra.light === 'plane';
    this.baseLine.visible = zebra.light === 'plane';
    if (zebra.light === 'plane') {
      // パネルの面の右・上を照明の右・上、法線を手前にする（右 × 上 = 手前なので右手系のまま）。
      this.panel.position.copy(center).add(u.uPlanePos.value as THREE.Vector3);
      this.panel.quaternion.setFromRotationMatrix(_basis.makeBasis(right, up, front));
      this.panel.scale.set(sizes.planeW, sizes.planeH, 1);
      // 矢印はパネルの中心からモデルの側（−手前）へ、パネルとモデルの中心の距離ほど伸ばす。
      const dir = front.clone().negate();
      const len = Math.max(Math.abs((u.uPlanePos.value as THREE.Vector3).dot(front)), radius);
      this.arrow.position.copy(this.panel.position);
      this.arrow.setDirection(dir);
      this.arrow.setLength(len, 0.12 * len, 0.05 * len);
      const [bx, by, bz] = zebra.planeBase ?? [0, 0, 0];
      const mp = this.baseMarker.geometry.getAttribute('position') as THREE.BufferAttribute;
      mp.setXYZ(0, bx, by, bz);
      mp.needsUpdate = true;
      const lp = this.baseLine.geometry.getAttribute('position') as THREE.BufferAttribute;
      // 線は基準点から、位置を合わせた点（パネルの中心か、いちばん下の蛍光灯の中央）まで。
      const anchor = this.panel.position.clone().addScaledVector(up, -planeAnchorShift(zebra, radius));
      lp.setXYZ(0, bx, by, bz);
      lp.setXYZ(1, anchor.x, anchor.y, anchor.z);
      lp.needsUpdate = true;
      return;
    }
    if (zebra.light === 'dome') {
      this.dome.position.copy(center);
      this.dome.scale.setScalar(R);
    } else {
      this.tube.position.copy(center);
      this.tube.quaternion.setFromUnitVectors(Y_AXIS, axis);
      this.tube.scale.set(R, sizes.tube, R);
    }
    // 軸の矢印は形を貫いて少し外まで伸ばす。
    const half = (zebra.light === 'dome' ? R : sizes.tube) * 1.15;
    this.arrow.position.copy(center).addScaledVector(axis, -half);
    this.arrow.setDirection(axis);
    this.arrow.setLength(2 * half, 0.12 * half, 0.05 * half);
  }

  dispose(): void {
    this.dome.geometry.dispose();
    this.tube.geometry.dispose();
    this.panel.geometry.dispose();
    this.baseMarker.geometry.dispose();
    (this.baseMarker.material as THREE.Material).dispose();
    this.baseLine.geometry.dispose();
    (this.baseLine.material as THREE.Material).dispose();
    this.material.dispose();
    this.arrow.dispose();
  }
}
