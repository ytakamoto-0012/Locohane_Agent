/**
 * ゼブラの「保存した設定」: 視点（カメラ）とゼブラの光源・縞の設定に名前を付けて保存し、一覧から当てる。
 *
 * ビューアは会話の履歴に残らず開いている間しか無いので、設定はサーバーのユーザー別ファイルに置く
 * （action "cad_viewer_views"。src/cad/saved_views.py）。サーバーは中身を解釈しない。
 *
 * 位置・長さはワールド座標のまま、保存したときのモデルの中心と半径（frame）と一緒に持つ。当てるときは
 * 「中心からの位置 ÷ 半径」を今のモデルの中心と半径に直す。同じモデルならそのまま元に戻り、
 * 別のモデルでも大きさの比で同じ見え方・同じ照明の当たり方になる。three.js は使わない（本体のバンドルに入れる）。
 */
import { DEFAULT_ZEBRA, migrateZebra, type ZebraSettings } from './surfaceShading';

type Vec3 = [number, number, number];
type Quat = [number, number, number, number];

/** 視点（CadScene.getCameraState / setCameraState。ワールド座標）。 */
export interface CadCameraState {
  position: Vec3;
  quaternion: Quat;
  /** 正投影カメラの zoom（zoom = 1 で画面の縦の半分がモデル半径なので、モデルの大きさによらない）。 */
  zoom: number;
  /** 回転の中心。 */
  pivot: Vec3;
  /** 「回転中心」で指定した点（無ければ null）。 */
  fixedPivot: Vec3 | null;
  /** ゼブラの「投影を固定」をしたときのカメラの姿勢（固定していなければ null）。 */
  frozenQ: Quat | null;
}

/** 保存する中身（サーバーの view）。 */
export interface SavedViewBody {
  version: 1;
  /** 保存したときのモデルの中心と半径（外接箱の中心と対角線の半分）。 */
  frame: { center: Vec3; radius: number };
  camera: CadCameraState;
  zebra: ZebraSettings;
}

/** サーバーの一覧の 1 件。 */
export interface SavedView {
  name: string;
  /** 保存したときのモデルのファイル名（表示用）。 */
  model: string;
  /** 保存した時刻（UNIX 秒）。 */
  updated: number;
  view: SavedViewBody;
}

/** モデルの中心と半径（CadScene と同じ求め方）。 */
export function modelFrame(bbox: { min: number[]; max: number[] }): { center: Vec3; radius: number } {
  const c = [0, 1, 2].map((i) => ((bbox.min[i] ?? 0) + (bbox.max[i] ?? 0)) / 2) as Vec3;
  const d = Math.hypot(...[0, 1, 2].map((i) => (bbox.max[i] ?? 0) - (bbox.min[i] ?? 0)));
  return { center: c, radius: Math.max(Number.isFinite(d) ? d / 2 : 0, 1e-6) };
}

/** 今の視点とゼブラの設定から、保存する中身を作る。 */
export function captureView(bbox: { min: number[]; max: number[] }, camera: CadCameraState, zebra: ZebraSettings): SavedViewBody {
  return { version: 1, frame: modelFrame(bbox), camera, zebra: { ...zebra } };
}

const isNum = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);
const isVec = (v: unknown, n: number): boolean => Array.isArray(v) && v.length === n && v.every(isNum);

/**
 * 保存した中身を今のモデルに当てる形にする（位置は中心からの比、長さは半径の比で直す）。形が合わないときは null。
 * ゼブラの設定は、無い項目・型の違う項目を今の設定（無ければ既定）で埋める（古い版で保存したもの・手で書き換えたもの）。
 */
export function applyView(
  body: unknown,
  bbox: { min: number[]; max: number[] },
  current: ZebraSettings
): { camera: CadCameraState; zebra: ZebraSettings } | null {
  const b = body as Partial<SavedViewBody> | null;
  const cam = b?.camera as Partial<CadCameraState> | undefined;
  if (!b || !cam || !isVec(cam.position, 3) || !isVec(cam.quaternion, 4) || !isVec(cam.pivot, 3)) return null;
  const from = b.frame && isVec(b.frame.center, 3) && isNum(b.frame.radius) && b.frame.radius > 0 ? b.frame : modelFrame(bbox);
  const to = modelFrame(bbox);
  // 同じモデル（中心と半径が同じ）なら、丸めの誤差も入れずにそのまま戻す。
  const tol = 1e-9 * to.radius;
  const same = Math.abs(to.radius - from.radius) <= tol && [0, 1, 2].every((i) => Math.abs(to.center[i] - from.center[i]) <= tol);
  const k = same ? 1 : to.radius / from.radius;
  const point = (p: Vec3): Vec3 => (same ? ([...p] as Vec3) : ([0, 1, 2].map((i) => to.center[i] + (p[i] - from.center[i]) * k) as Vec3));
  const length = (v: number) => (same || !(v > 0) ? v : Number((v * k).toPrecision(6)));

  const camera: CadCameraState = {
    position: point(cam.position as Vec3),
    quaternion: cam.quaternion as Quat,
    zoom: isNum(cam.zoom) && cam.zoom > 0 ? cam.zoom : 1,
    pivot: point(cam.pivot as Vec3),
    fixedPivot: isVec(cam.fixedPivot, 3) ? point(cam.fixedPivot as Vec3) : null,
    frozenQ: isVec(cam.frozenQ, 4) ? (cam.frozenQ as Quat) : null
  };

  // 前の版の設定（蛍光灯の本数 stripes）は、保存したときのモデルの大きさで間隔に直す。
  const saved = migrateZebra((b.zebra ?? {}) as Partial<ZebraSettings> & { stripes?: number }, from.radius);
  const zebra = { ...current } as ZebraSettings;
  for (const key of Object.keys(DEFAULT_ZEBRA) as (keyof ZebraSettings)[]) {
    const v = saved[key];
    const ref = DEFAULT_ZEBRA[key];
    const ok = Array.isArray(ref) ? isVec(v, ref.length) : typeof v === typeof ref && (typeof v !== 'number' || Number.isFinite(v));
    if (ok) (zebra as unknown as Record<string, unknown>)[key] = Array.isArray(v) ? [...v] : v;
  }
  // 基準点はモデルの上の点、合わせる点の距離・光源の大きさは長さなので、モデルの大きさに合わせる。
  zebra.planeBase = point(zebra.planeBase);
  zebra.planeOffset = (same ? [...zebra.planeOffset] : zebra.planeOffset.map((v) => Number((v * k).toPrecision(6)))) as Vec3;
  zebra.tubeLength = length(zebra.tubeLength);
  zebra.planeWidth = length(zebra.planeWidth);
  zebra.planeHeight = length(zebra.planeHeight);
  zebra.pitch = length(zebra.pitch);
  return { camera, zebra };
}
