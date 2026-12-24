/**
 * 右のパネルの「AI」（CadViewerBar.tsx）が使う、three.js を使わない純粋な関数。
 *
 * AI（src/cad/viewer_ai.py）には要素の一覧を渡さず、モデルの概要（buildAiContext）だけを渡す。AI は「何を選ぶか」の
 * 条件（where）を返し、要素の特定はここで決まった手順で行う（matchWhere・filterIds）。操作の名前・引数は
 * src/cad/viewer_ai.py の _OPS と同じ。
 */
import {
  attributeColor,
  featureSizeLabel,
  itemsOf,
  MODEL_MARKS,
  partOf,
  selectionKey,
  type CadColorOverrides,
  type CadData,
  type CadFeature,
  type CadItemInfo,
  type CadKind,
  type CadLocalAxis,
  type CadSelection
} from './cadData';
import type { Vec3 } from './measure';
import type { PanelCheckSettings } from './panelInspection';
import { normalizeGlossDiffuse, normalizeGlossLightTiltDeg, type ZebraSettings } from './surfaceShading';

/** ゼブラの設定を、AI の zebra 操作の項目名（src/cad/viewer_ai.py）で表したもの。 */
export function zebraForAi(z: ZebraSettings): Record<string, unknown> {
  return {
    light: z.light,
    orientation: z.orientation,
    pitch: z.pitch,
    dome_pitch_deg: z.domePitchDeg,
    width: z.width,
    rot_x_deg: z.rotXDeg,
    rot_y_deg: z.rotYDeg,
    rot_z_deg: z.rotZDeg,
    plane_base: z.planeBase,
    plane_offset: z.planeOffset,
    plane_anchor: z.planeAnchor,
    tube_length: z.tubeLength,
    plane_width: z.planeWidth,
    plane_height: z.planeHeight,
    view_fixed: z.viewFixed,
    show_lights: z.showLights,
    gloss: z.gloss,
    gloss_light_deg: z.glossLightDeg ?? 0,
    gloss_light_tilt_deg: normalizeGlossLightTiltDeg(z.glossLightTiltDeg),
    gloss_diffuse: normalizeGlossDiffuse(z.glossDiffuse),
    soft: z.soft,
    softness: z.softness,
    frozen: z.frozen,
    base_lines: z.baseLines,
    base_line_color: z.baseLineColor,
    line_width: z.lineWidth
  };
}

/** 3 点ゲージ・砥石の設定を、AI の panel_check 操作の項目名で表したもの。 */
export function panelForAi(p: PanelCheckSettings, selectedOnly = false): Record<string, unknown> {
  return {
    kind: p.kind,
    length: p.length,
    ...(p.kind === 'stoning' ? { width: p.width, side: p.side } : {}),
    direction: p.direction,
    ...(p.lineDirection ? { line_direction: p.lineDirection } : {}),
    reference: p.reference,
    selected_only: selectedOnly,
    edge_shrink: p.edgeShrink !== false,
    smooth_radius: p.smoothRadius ?? 0
  };
}

/**
 * この画面が当てられる操作（CadViewerBar.tsx の runAiActions の case と同じ。src/cad/viewer_ai.py の _OPS と一致させる。
 * tests/test_cad_viewer_ai.py が突き合わせる）。サーバーへ送り、足りなければ「再読み込みして」と返してもらう
 * （アプリを更新した後、開いていたタブは古い画面のまま通信だけつなぎ直すため）。
 */
export const CLIENT_OPS = [
  'select',
  'select_features',
  'select_all',
  'clear_selection',
  'select_same',
  'select_connected',
  'set_mode',
  'hide',
  'isolate',
  'show_parts',
  'show_all',
  'color',
  'reset_colors',
  'visibility',
  'view',
  'fit',
  'rotate',
  'expand',
  'origin_axes',
  'local_axis',
  'pmi_labels',
  'analysis',
  'saved_view',
  'measure',
  'measure_mode',
  'clear_measurements',
  'query',
  'undo',
  'redo',
  'sew',
  'align',
  'compare',
  'save',
  'screenshot',
  'normals',
  'back_faces',
  'reorder_models',
  'zebra',
  'curvature',
  'deviation',
  'panel_check',
  'colormap',
  'selection_settings',
  'display',
  'save_view',
  'delete_view',
  'open_model',
  'handoff'
];

/** やり取りの 1 件。user = 利用者の指示、ai = AI の返事（と行った操作）、result = 操作の結果、error = ビューアだけに出す失敗。 */
export interface AiLogEntry {
  role: 'user' | 'ai' | 'result' | 'error';
  text: string;
  /** ai: その手で行った操作（AI へ送り返すときに返事と一緒に書く）。 */
  actions?: AiAction[];
  /** user: 'agent' = メインの AI が show_cad_viewer の viewer_ai_instruction で任せた指示（会話の窓に「メイン AI」と出す）。 */
  from?: 'agent';
  /** user: 添付したファイルの名前（会話の窓に出す）。 */
  files?: string[];
  /** user: 添付の保存先と @N（app.py の cad_viewer_ai_attach が返した本文）。AI へは指示の後ろに付けて送る。 */
  attached?: string;
}

/** AI が返した操作 1 つ（op と引数。backend で形を確かめてある）。 */
export interface AiAction {
  op: string;
  [key: string]: unknown;
}

/** AI の 1 手（app.py の cad_viewer_ai の答え）。 */
export interface AiStep {
  actions: AiAction[];
  reply: string;
  done: boolean;
  dropped: string[];
  /** AI がツール（ファイル・ナレッジの検索・書き込み）で行ったこと（"tool ..." の行。無ければ空）。結果としてやり取りに残す。 */
  found: string;
  /** open_model があるとき、backend が読み込んでおいたモデルの ID（答えとして返すと、そのモデルで開き直る）。 */
  openId: string;
}

/** 範囲の条件。 */
export interface AiRange {
  min?: number;
  max?: number;
}

/** 向きの条件（dir は "+Z" 等か [x, y, z]、tol_deg は許す角度の差）。 */
export interface AiDir {
  dir: string | number[];
  tol_deg?: number;
}

/** 要素を選ぶ条件（src/cad/viewer_ai.py の _WHERE_KEYS と同じ）。 */
export interface AiWhere {
  geom_type?: string[];
  radius?: AiRange;
  diameter?: AiRange;
  area?: AiRange;
  length?: AiRange;
  depth?: AiRange;
  normal?: AiDir;
  axis?: AiDir;
  part?: string;
  color?: string;
  shape?: string;
  through?: boolean;
  free?: boolean;
  ids?: number[];
  in_selection?: boolean;
  largest?: number;
  smallest?: number;
}

/** 条件を当てるときに要る、今の状態。 */
export interface AiMatchContext {
  data: CadData;
  colors: CadColorOverrides;
  /** 今選んでいる要素（selectionKey の集合）。 */
  selected: ReadonlySet<string>;
}

// 向きの条件の既定の角度の差（度）。
const DEFAULT_TOL_DEG = 5;

const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);

function vec3(v: unknown): Vec3 | null {
  if (!Array.isArray(v) || v.length !== 3 || !v.every((x) => typeof x === 'number' && Number.isFinite(x))) return null;
  return [v[0], v[1], v[2]];
}

/** "+Z"・"-x"・[x, y, z] を単位ベクトルにする。使えなければ null。 */
export function parseDir(d: unknown): Vec3 | null {
  if (typeof d === 'string') {
    const m = /^([+-]?)([xyz])$/i.exec(d.trim());
    if (!m) return null;
    const s = m[1] === '-' ? -1 : 1;
    const axis = m[2].toLowerCase();
    return axis === 'x' ? [s, 0, 0] : axis === 'y' ? [0, s, 0] : [0, 0, s];
  }
  const v = vec3(d);
  if (!v) return null;
  const n = Math.hypot(v[0], v[1], v[2]);
  return n > 1e-12 ? [v[0] / n, v[1] / n, v[2] / n] : null;
}

/** 2 つの向きのなす角（度）。eitherSign なら表裏を問わない（0〜90）。 */
export function angleBetween(a: Vec3, b: Vec3, eitherSign: boolean): number {
  const na = Math.hypot(...a);
  const nb = Math.hypot(...b);
  if (!(na > 0 && nb > 0)) return 180;
  let c = (a[0] * b[0] + a[1] * b[1] + a[2] * b[2]) / (na * nb);
  if (eitherSign) c = Math.abs(c);
  return (Math.acos(Math.max(-1, Math.min(1, c))) * 180) / Math.PI;
}

/** 色の名前（英語・日本語）→ #rrggbb。 */
const COLOR_NAMES: Record<string, string> = {
  red: '#e5484d',
  赤: '#e5484d',
  orange: '#f76b15',
  オレンジ: '#f76b15',
  橙: '#f76b15',
  yellow: '#ffd60a',
  黄: '#ffd60a',
  黄色: '#ffd60a',
  green: '#30a46c',
  緑: '#30a46c',
  blue: '#3e63dd',
  青: '#3e63dd',
  cyan: '#05a2c2',
  水色: '#05a2c2',
  シアン: '#05a2c2',
  purple: '#8e4ec6',
  violet: '#8e4ec6',
  紫: '#8e4ec6',
  pink: '#d6409f',
  magenta: '#d6409f',
  ピンク: '#d6409f',
  brown: '#a1662f',
  茶: '#a1662f',
  茶色: '#a1662f',
  black: '#1c1c1f',
  黒: '#1c1c1f',
  white: '#f4f4f5',
  白: '#f4f4f5',
  gray: '#8b8d98',
  grey: '#8b8d98',
  灰: '#8b8d98',
  灰色: '#8b8d98',
  グレー: '#8b8d98'
};

/** AI が書いた色（#rrggbb・#rgb・色の名前）を小文字の #rrggbb にする。使えなければ null。 */
export function toHex(color: unknown): string | null {
  if (typeof color !== 'string') return null;
  const c = color.trim();
  if (/^#[0-9a-f]{6}$/i.test(c)) return c.toLowerCase();
  const short = /^#([0-9a-f])([0-9a-f])([0-9a-f])$/i.exec(c);
  if (short) return `#${short[1]}${short[1]}${short[2]}${short[2]}${short[3]}${short[3]}`.toLowerCase();
  return COLOR_NAMES[c.toLowerCase()] ?? COLOR_NAMES[c.replace(/色$/, '')] ?? null;
}

/** 要素の半径（円筒・球・円のエッジ・円錐の基準半径・トーラスの管の半径）。 */
function radiusOf(info: CadItemInfo): number | null {
  return num(info.radius) ?? num(info.refRadius) ?? num(info.minorRadius);
}

/** 要素の直径（穴は穴の径、ほかは半径の 2 倍）。 */
function diameterOf(info: CadItemInfo): number | null {
  const d = num(info.diameter);
  if (d !== null) return d;
  const r = radiusOf(info);
  return r === null ? null : 2 * r;
}

/** 大きさの順に並べるときの値（面は面積、エッジ・外周は長さ、穴は径、部品は大きさの対角線）。 */
export function sizeOf(kind: CadKind, info: CadItemInfo): number | null {
  if (kind === 'face') return num(info.area);
  if (kind === 'edge') return num(info.length);
  if (kind === 'outer') return num(info.perimeter);
  if (kind === 'hole') return diameterOf(info) ?? num(info.perimeter);
  if (kind === 'part') {
    const bb = info.bbox as { size?: unknown } | undefined;
    const s = vec3(bb?.size);
    return s ? Math.hypot(...s) : null;
  }
  return null;
}

function inRange(v: number | null, r: AiRange | undefined): boolean {
  if (!r) return true;
  if (v === null) return false;
  return (r.min === undefined || v >= r.min) && (r.max === undefined || v <= r.max);
}

function dirMatch(v: Vec3 | null, cond: AiDir | undefined, eitherSign: boolean): boolean {
  if (!cond) return true;
  const want = parseDir(cond.dir);
  if (!want || !v) return false;
  return angleBetween(v, want, eitherSign) <= (cond.tol_deg ?? DEFAULT_TOL_DEG);
}

/** 部品・レイヤーの名前（パス）。 */
function partName(data: CadData, part: number | null): string {
  if (part === null) return '';
  const p = data.parts?.[part];
  return `${p?.name ?? ''} ${p?.path ?? ''}`.toLowerCase();
}

/** 要素 1 つが条件に合うか（largest・smallest は filterIds が扱う）。 */
export function matchWhere(kind: CadKind, id: number, info: CadItemInfo | undefined, where: AiWhere | undefined, ctx: AiMatchContext): boolean {
  if (!info) return false;
  if (!where) return true;
  if (where.ids && !where.ids.includes(id)) return false;
  if (where.in_selection && !ctx.selected.has(selectionKey(kind, id))) return false;
  if (where.geom_type?.length) {
    const g = String(info.geomType ?? '').toUpperCase();
    if (!where.geom_type.some((t) => t.toUpperCase() === g)) return false;
  }
  if (!inRange(radiusOf(info), where.radius)) return false;
  if (!inRange(diameterOf(info), where.diameter)) return false;
  if (!inRange(num(info.area), where.area)) return false;
  if (!inRange(num(info.length) ?? num(info.perimeter), where.length)) return false;
  if (where.depth) {
    const f = typeof info.feature === 'string' ? ctx.data.features?.find((x) => x.id === info.feature) : undefined;
    if (!inRange(num(info.depth) ?? num(f?.depth), where.depth)) return false;
  }
  // 面の法線は平面だけ（曲面は場所で変わる）。穴・外周は縁の平面の法線。向きの正負を見る。
  if (where.normal && !dirMatch(vec3(info.normal), where.normal, false)) return false;
  // 軸は表裏を問わない（円筒・円錐・トーラス・円のエッジの軸、直線のエッジの向き、穴の向き）。
  if (where.axis && !dirMatch(vec3(info.axisDirection) ?? vec3(info.direction) ?? (kind === 'hole' ? vec3(info.normal) : null), where.axis, true))
    return false;
  if (where.part) {
    const name = kind === 'part' ? `${info.name ?? ''} ${info.path ?? ''}`.toLowerCase() : partName(ctx.data, partOf(ctx.data, { kind, id }));
    if (!name.includes(where.part.toLowerCase())) return false;
  }
  if (where.color) {
    const want = toHex(where.color);
    if (!want || attributeColor(ctx.data, ctx.colors, { kind, id }) !== want) return false;
  }
  if (where.shape) {
    const shape = typeof info.shape === 'string' ? info.shape : num(info.diameter) !== null ? 'circle' : '';
    if (shape.toLowerCase() !== where.shape.toLowerCase()) return false;
  }
  if (where.through !== undefined && info.through !== where.through) return false;
  if (where.free !== undefined && !!info.free !== where.free) return false;
  return true;
}

/** ids のうち条件に合うもの（largest・smallest があれば、大きさの順にその数だけ）。 */
export function filterIds(kind: CadKind, ids: readonly number[], where: AiWhere | undefined, ctx: AiMatchContext): number[] {
  const items = itemsOf(ctx.data, kind);
  // ids の条件は先に集合で絞る（matchWhere の includes は要素ごとに配列をなめるので、面が多いと非常に遅い）。
  let base: readonly number[] = ids;
  let rest = where;
  if (where?.ids) {
    const want = new Set(where.ids);
    base = ids.filter((id) => want.has(id));
    rest = { ...where, ids: undefined };
  }
  let out = base.filter((id) => matchWhere(kind, id, items[id], rest, ctx));
  const n = where?.largest ?? where?.smallest;
  if (n) {
    const sign = where?.largest ? -1 : 1;
    out = out
      .map((id) => ({ id, size: sizeOf(kind, items[id]) }))
      .filter((x) => x.size !== null)
      .sort((a, b) => sign * ((a.size as number) - (b.size as number)))
      .slice(0, n)
      .map((x) => x.id);
  }
  return out;
}

/** 穴・ボス（data.features）が条件に合うか。 */
export function featureMatches(f: CadFeature, type: 'hole' | 'boss', where: AiWhere | undefined): boolean {
  if (f.type !== type) return false;
  if (!where) return true;
  if (!inRange(num(f.diameter), where.diameter)) return false;
  if (where.radius && !inRange(num(f.diameter) === null ? null : (f.diameter as number) / 2, where.radius)) return false;
  if (!inRange(num(f.depth), where.depth)) return false;
  if (where.shape && (f.shape ?? 'circle').toLowerCase() !== where.shape.toLowerCase()) return false;
  if (where.through !== undefined && !!f.through !== where.through) return false;
  if (where.axis && !dirMatch(vec3(f.axisDirection), where.axis, true)) return false;
  return true;
}

/**
 * AI へ見せる値を短くする。1 以上は小数 digits 桁、1 未満は有効数字 digits 桁（小数の桁で丸めると、メートル単位の
 * モデルの寸法・面積や曲率の範囲のような小さな値が 0 になり、AI が条件や範囲を組めなくなるため）。
 */
const round = (v: unknown, digits = 4): unknown => {
  if (typeof v === 'number') {
    if (!Number.isFinite(v) || v === 0) return v === 0 ? 0 : v;
    const r = Math.abs(v) >= 1 ? Math.round(v * 10 ** digits) / 10 ** digits : Number(v.toPrecision(digits));
    return r === 0 ? 0 : r;
  }
  if (Array.isArray(v)) return v.map((x) => round(x, digits));
  if (v && typeof v === 'object') return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, round(x, digits)]));
  return v;
};

/** 問い合わせ（query）・選択の報告に出す、要素 1 つの短い値。 */
export function itemSummary(kind: CadKind, id: number, info: CadItemInfo | undefined, ctx: AiMatchContext): Record<string, unknown> {
  const out: Record<string, unknown> = { kind, id };
  if (!info) return out;
  for (const k of [
    'geomType',
    'name',
    'area',
    'length',
    'perimeter',
    'radius',
    'diameter',
    'shape',
    'through',
    'center',
    'point',
    'normal',
    'axisDirection',
    'direction',
    'free'
  ]) {
    if (info[k] !== undefined && info[k] !== null) out[k] = round(info[k]);
  }
  if (kind === 'hole' && typeof info.shape === 'string') out.size = featureSizeLabel(info as Parameters<typeof featureSizeLabel>[0]);
  const part = partOf(ctx.data, { kind, id });
  if (part !== null && kind !== 'part') out.part = ctx.data.parts?.[part]?.name ?? part;
  const color = attributeColor(ctx.data, ctx.colors, { kind, id });
  if (color) out.color = color;
  return out;
}

/** 穴・ボスの短い値。 */
export function featureSummary(f: CadFeature): Record<string, unknown> {
  return {
    id: f.id,
    type: f.type,
    size: featureSizeLabel(f),
    ...(f.diameter !== undefined ? { diameter: round(f.diameter) } : {}),
    ...(f.depth !== undefined ? { depth: round(f.depth) } : {}),
    ...(f.through !== undefined ? { through: f.through } : {}),
    ...(f.axisDirection ? { axis: round(f.axisDirection) } : {}),
    faces: f.faces.length
  };
}

/** 値の出現の数を数えて、多い順に上位 limit 件（[値, 数]）。 */
function countBy<T>(values: T[], limit: number): [T, number][] {
  const m = new Map<T, number>();
  for (const v of values) m.set(v, (m.get(v) ?? 0) + 1);
  return [...m.entries()].sort((a, b) => b[1] - a[1]).slice(0, limit);
}

/** 穴・ボスを形と大きさ（・通しか）でまとめた一覧。 */
export function featureGroups(data: CadData, limit = 30): Record<string, unknown>[] {
  const groups = new Map<string, { type: string; size: string; through?: boolean; depth?: number; count: number }>();
  for (const f of data.features ?? []) {
    const key = `${f.type}|${featureSizeLabel(f)}|${f.through ?? ''}|${f.through ? '' : round(f.depth ?? '', 2)}`;
    const g = groups.get(key);
    if (g) g.count++;
    else
      groups.set(key, {
        type: f.type,
        size: featureSizeLabel(f),
        ...(f.through !== undefined ? { through: f.through } : {}),
        ...(!f.through && f.depth !== undefined ? { depth: round(f.depth, 3) as number } : {}),
        count: 1
      });
  }
  return [...groups.values()].sort((a, b) => b.count - a.count).slice(0, limit);
}

/** 開いた形の穴（holeList）を大きさでまとめた一覧。 */
function holeGroups(data: CadData, limit = 20): Record<string, unknown>[] {
  const labels = (data.holeList ?? []).map((h) =>
    typeof h.shape === 'string' ? featureSizeLabel(h as Parameters<typeof featureSizeLabel>[0]) : num(h.diameter) !== null ? `⌀${round(h.diameter, 2)}` : 'other'
  );
  return countBy(labels, limit).map(([size, count]) => ({ size, count }));
}

/** AI へ渡す、今の状態（CadViewerBar.tsx が持つ値）。 */
export interface AiViewerState {
  kinds: CadKind[];
  mode: CadKind;
  selection: CadSelection[];
  colors: CadColorOverrides;
  hiddenParts: ReadonlySet<number>;
  hiddenItems: ReadonlySet<string>;
  kindVisible: { face: boolean; edge: boolean; vertex: boolean };
  hiddenSpace: boolean;
  analysisMode: string;
  analysisAvailable: string[];
  curvatureKind: string;
  localAxisId: number | null;
  /** 「座標系」に出す座標系（①、続けて ②③④ のもの）。無ければ data.localAxes。 */
  localAxes?: CadLocalAxis[];
  measurements: string[];
  savedViews: string[] | null;
  canUndo: boolean;
  canRedo: boolean;
  expanded: boolean;
  split: string;
  splitLayouts: string[];
  comparisons: { mark: string; name: string; error?: string }[];
  pmiCount: number;
  canSew: boolean;
  canAlign: boolean;
  canSave: boolean;
  /** 今の設定（開いているパネルの値。AI が「縞を倍に」のように今の値から変えられるように）。 */
  settings: Record<string, unknown>;
}

/** 部品の数がこれを超えたら、概要には先頭のこの数だけ載せる（残りは query で引く）。 */
const CONTEXT_PARTS_MAX = 60;

/** AI へ渡すモデルの概要と今の状態（要素の一覧は入れない。大きさは要素の数によらずほぼ一定）。 */
export function buildAiContext(data: CadData, s: AiViewerState): Record<string, unknown> {
  const ctx: AiMatchContext = { data, colors: s.colors, selected: new Set(s.selection.map((x) => selectionKey(x.kind, x.id, x.model))) };
  const parts = data.parts ?? [];
  const faceTypes = Object.fromEntries(countBy(data.faces.map((f) => String(f.geomType ?? 'OTHER')), 12));
  const edgeTypes = Object.fromEntries(countBy(data.edgeList.map((e) => String(e.geomType ?? 'OTHER')), 12));
  const faceColors = countBy(
    data.faces.map((_, i) => attributeColor(data, s.colors, { kind: 'face', id: i }) ?? 'none'),
    15
  ).map(([color, faces]) => ({ color, faces }));
  const byKind: Record<string, number> = {};
  for (const x of s.selection) byKind[x.kind] = (byKind[x.kind] ?? 0) + 1;
  const model: Record<string, unknown> = {
    file: (data.source.path ?? '').split(/[\\/]/).pop() || data.source.kind,
    format: data.source.format ?? data.source.kind,
    units: data.units,
    bbox: { min: round(data.bbox.min, 3), max: round(data.bbox.max, 3), size: round(data.bbox.size, 3) },
    counts: {
      faces: data.faces.length,
      edges: data.edgeList.length,
      vertices: data.vertexList.length,
      parts: parts.length,
      holes: data.holeList?.length ?? 0,
      outers: data.outerList?.length ?? 0,
      features: data.features?.length ?? 0
    },
    face_types: faceTypes,
    edge_types: edgeTypes,
    face_colors: faceColors
  };
  if (parts.length)
    model.parts = parts.slice(0, CONTEXT_PARTS_MAX).map((p, i) => ({
      id: i,
      name: p.name ?? p.path ?? `#${i}`,
      ...(attributeColor(data, s.colors, { kind: 'part', id: i }) ? { color: attributeColor(data, s.colors, { kind: 'part', id: i }) } : {}),
      ...(s.hiddenParts.has(i) ? { hidden: true } : {})
    }));
  if (parts.length > CONTEXT_PARTS_MAX) model.parts_more = `${parts.length - CONTEXT_PARTS_MAX} more parts (use query target=parts)`;
  if (data.features?.length) model.features = featureGroups(data);
  if (data.holeList?.length) model.holes = holeGroups(data);
  if (data.topologyDeferred) model.holes_status = 'holes, outer boundaries, connected faces and local axes are still being searched; they are not known yet';
  // ①②③④ の座標系（②③④ のものは ① の座標に動かしてある。model はその線のあるモデル）。
  const axes = s.localAxes ?? data.localAxes ?? [];
  if (axes.length) model.local_axes = axes.map((a) => ({ id: a.id, origin: round(a.origin, 3), ...(a.model ? { model: MODEL_MARKS[a.model] } : {}) }));
  if (s.pmiCount) model.pmi_count = s.pmiCount;
  if (s.comparisons.length) model.comparisons = s.comparisons;
  const state: Record<string, unknown> = {
    selectable_kinds: s.kinds,
    click_mode: s.mode,
    selection: {
      count: s.selection.length,
      by_kind: byKind,
      // 選んでいる要素の先頭だけ（数万件になりうる。全部は query target=selection で引く）。
      first: s.selection.slice(0, 6).map((x) => (x.model ? { model: x.model, kind: x.kind, id: x.id } : itemSummary(x.kind, x.id, itemsOf(data, x.kind)[x.id], ctx)))
    },
    hidden: { parts: s.hiddenParts.size, elements: s.hiddenItems.size },
    visible_kinds: s.kindVisible,
    analysis: s.analysisMode,
    analysis_available: s.analysisAvailable,
    ...(s.analysisMode === 'curvature' ? { curvature_kind: s.curvatureKind } : {}),
    local_axis: s.localAxisId,
    measurements: s.measurements.slice(-10),
    color_changes: s.colors.faces.size + s.colors.parts.size,
    can_undo: s.canUndo,
    can_redo: s.canRedo,
    expanded: s.expanded,
    ...(s.hiddenSpace ? { hidden_space: true } : {}),
    ...(s.splitLayouts.length > 1 ? { split: s.split, split_layouts: s.splitLayouts } : {}),
    ...(s.savedViews ? { saved_views: s.savedViews.slice(0, 30) } : {}),
    available: { sew: s.canSew, align: s.canAlign, save: s.canSave },
    settings: round(s.settings, 4)
  };
  return { model, state };
}

/**
 * AI へ送るやり取り（error は送らない。ai は返事と行った操作）。確定のときに show_cad_viewer へ返す写しにも使う
 * （大きさは backend が縮める）。
 */
export function logForAi(log: AiLogEntry[]): AiSentEntry[] {
  return log.flatMap((e): AiSentEntry[] => {
    if (e.role === 'error') return [];
    if (e.role === 'ai') {
      const acts = e.actions?.length ? `\n[actions] ${JSON.stringify(e.actions)}` : '';
      return [{ role: 'ai', text: `${e.text || '(no reply)'}${acts}` }];
    }
    if (e.role === 'user' && e.attached) return [{ role: 'user', text: e.text ? `${e.text}

${e.attached}` : e.attached }];
    return [{ role: e.role, text: e.text }];
  });
}

/** AI（・確定のときは show_cad_viewer）へ送るやり取りの 1 件。 */
export interface AiSentEntry {
  role: 'user' | 'ai' | 'result';
  text: string;
}
