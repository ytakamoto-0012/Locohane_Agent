/**
 * 3D ビューアの計測（クリックした点の座標、R・⌀、2 点間の距離、平面どうしの距離、3 点を通る円弧の半径）の計算。
 * three.js を使わない純粋な関数にしている（CadScene はクリックした点・要素を渡し、描く線と文字をここから受け取る）。
 *
 * 半径・平面の向きはメッシュでなく B-rep の値（ビューア用データの faces / edgeList の radius・axisOrigin・
 * axisDirection・circleCenter・normal 等。src/cad/export_mesh.py）を使うので正確。点を使う計測（距離・3 点円弧）は、
 * 頂点・直線のエッジ・円のエッジ・平面・円筒面・球面の上の点なら形の上の正確な点に合わせ（CadScene.measurePointAt）、
 * それ以外の曲面の点は表示用の三角形の上の点になるので approximate（概算）として示す。
 */
import { toLocalPoint, type CadItemInfo, type CadLocalAxis, type CadSelection } from './cadData';

export type Vec3 = [number, number, number];

/**
 * 計測の種類。point = クリックした点の XYZ 座標、radius = 面・エッジの R と ⌀、distance = 2 点間、pointEdge = 点とエッジの法線距離、planes = 平面どうし、
 * arc3 = 3 点を通る円弧。
 */
export type MeasureTool = 'point' | 'radius' | 'distance' | 'pointEdge' | 'planes' | 'arc3';

export const MEASURE_TOOLS: MeasureTool[] = ['point', 'radius', 'distance', 'pointEdge', 'planes', 'arc3'];

/** 1 つの計測に要るクリックの数。 */
export const PICKS_NEEDED: Record<MeasureTool, number> = { point: 1, radius: 1, distance: 2, pointEdge: 2, planes: 2, arc3: 3 };

/** クリックで拾った点。item はその点が乗る要素（面・エッジ・頂点）、exact は形の上の正確な点か。 */
export interface MeasurePick {
  point: Vec3;
  item: CadSelection | null;
  exact: boolean;
  /** 断面の切り口の線の上の点（item は null）。sectionModel はそのモデル（1〜3 = ②③④。① なら省く）。 */
  onSection?: boolean;
  sectionModel?: number;
}

/** 3D 表示に重ねるもの（線分は 2 点ずつ、点は印、文字は labelAt に出す）。 */
export interface MeasureDraw {
  segments: Vec3[];
  points: Vec3[];
  labelAt: Vec3;
  label: string;
  /** true なら文字を labelAt の右上へ離して置き、labelAt から引き出し線でつなぐ（座標のように、点に文字が重なると場所が分からないもの）。 */
  leader?: boolean;
}

/** 確定時に AI へ返す計測の結果（src/tools/cad_viewer.py の _valid_measurements が受ける形）。 */
export interface MeasureResult {
  type: 'point' | 'radius' | 'distance' | 'point_edge_distance' | 'plane_distance' | 'plane_angle' | 'arc3';
  [key: string]: unknown;
}

export interface CadMeasurement {
  tool: MeasureTool;
  result: MeasureResult;
  draw: MeasureDraw;
  /** 概算（表示用の三角形の上の点を使った）か。 */
  approximate: boolean;
}

/** 計測できなかった理由（文言は i18n の cad.measure.error.<key>）。 */
export type MeasureError = 'noRadius' | 'notPlane' | 'notEdge' | 'samePick' | 'collinear' | 'samePlane';

export type MeasureOutcome = { ok: CadMeasurement } | { error: MeasureError };

// 平面どうしを平行とみなす角度（度）。ビューア用データの法線は小数 6 桁に丸めてあるので、その誤差より大きくとる。
const PARALLEL_DEG = 0.01;
// 3 点円弧の円を描く分割数。
const CIRCLE_SEGMENTS = 96;

export const sub = (a: Vec3, b: Vec3): Vec3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
export const add = (a: Vec3, b: Vec3): Vec3 => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
export const scale = (a: Vec3, s: number): Vec3 => [a[0] * s, a[1] * s, a[2] * s];
export const dot = (a: Vec3, b: Vec3): number => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
export const cross = (a: Vec3, b: Vec3): Vec3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
export const norm = (a: Vec3): number => Math.hypot(a[0], a[1], a[2]);
export const unit = (a: Vec3): Vec3 | null => {
  const n = norm(a);
  return n > 1e-12 ? scale(a, 1 / n) : null;
};

/** 3 つの数の配列なら Vec3、そうでなければ null（ビューア用データの値は unknown なので確かめる）。 */
export function asVec3(v: unknown): Vec3 | null {
  if (!Array.isArray(v) || v.length !== 3 || !v.every((x) => typeof x === 'number' && Number.isFinite(x))) return null;
  return [v[0], v[1], v[2]];
}

const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);

/** 表示用の数（小数 3 桁まで、末尾の 0 は付けない）。 */
/**
 * カラーマップの値（曲率・偏差・3 点ゲージ・砥石）の書式。有効 4 桁で、0.0001 未満は指数で書く
 * （面ひずみレベルの曲率 1e-6 等が fmtNum では 0 に丸まるため）。1000 以上は fmtNum と同じ。
 */
export function fmtScalar(n: number): string {
  if (!Number.isFinite(n)) return String(n);
  if (n === 0) return '0';
  const a = Math.abs(n);
  if (a >= 1000) return fmtNum(n);
  if (a < 1e-4) return n.toExponential(2);
  return String(Number(n.toPrecision(4)));
}

export function fmtNum(n: number): string {
  const r = Math.round(n * 1000) / 1000;
  return String(Object.is(r, -0) ? 0 : r);
}

/** 軸（点 o・向き d）へ p から下ろした足。 */
function footOnAxis(p: Vec3, o: Vec3, d: Vec3): Vec3 {
  return add(o, scale(d, dot(sub(p, o), d)));
}

/** p を、中心 c・軸 d・半径 r の円（円筒なら p の高さの断面の円）の上へ寄せた点。p が軸の上なら null。 */
export function onCircle(p: Vec3, c: Vec3, d: Vec3, r: number): Vec3 | null {
  const foot = footOnAxis(p, c, d);
  const radial = unit(sub(p, foot));
  return radial ? add(foot, scale(radial, r)) : null;
}

/** 球面（中心 c・半径 r）の上へ寄せた点。 */
export function onSphere(p: Vec3, c: Vec3, r: number): Vec3 | null {
  const dir = unit(sub(p, c));
  return dir ? add(c, scale(dir, r)) : null;
}

const vecOut = (v: Vec3): number[] => v.map((x) => Math.round(x * 1e6) / 1e6);
const ref = (s: CadSelection | null) => (s ? { kind: s.kind, id: s.id, ...(s.model ? { model: s.model } : {}) } : null);
/** 拾った点の参照。断面の切り口の線の上の点は {kind: 'section'}（要素ではないので id は無い）。 */
const pickRef = (p: MeasurePick) => (p.onSection ? { kind: 'section', ...(p.sectionModel ? { model: p.sectionModel } : {}) } : ref(p.item));

/**
 * 面・エッジの R と ⌀。円筒面・球面・円錐面（クリックした点の高さの半径）・トーラス面（管の半径 = 丸めの R）・
 * 円のエッジに対応する。線は中心（軸の足）からクリックした点への半径の線。
 */
export function measureRadius(info: CadItemInfo | undefined, pick: MeasurePick): MeasureOutcome {
  if (!info || !pick.item) return { error: 'noRadius' };
  const p = pick.point;
  const g = info.geomType;
  let r: number | null = null;
  let center: Vec3 | null = null;
  let axis: Vec3 | null = null;
  const extra: Record<string, unknown> = {};
  if (info.kind === 'face' && g === 'CYLINDER') {
    const o = asVec3(info.axisOrigin);
    axis = unit(asVec3(info.axisDirection) ?? [0, 0, 0]);
    r = num(info.radius);
    if (o && axis) center = footOnAxis(p, o, axis);
  } else if (info.kind === 'face' && g === 'SPHERE') {
    r = num(info.radius);
    center = asVec3(info.sphereCenter);
  } else if (info.kind === 'face' && g === 'CONE') {
    const apex = asVec3(info.apex);
    axis = unit(asVec3(info.axisDirection) ?? [0, 0, 0]);
    if (apex && axis) {
      center = footOnAxis(p, apex, axis);
      r = norm(sub(p, center));
      extra.radius_at = 'clicked point';
      if (num(info.semiAngleDeg) !== null) extra.semi_angle_deg = info.semiAngleDeg;
    }
  } else if (info.kind === 'face' && g === 'TORUS') {
    const o = asVec3(info.axisOrigin);
    axis = unit(asVec3(info.axisDirection) ?? [0, 0, 0]);
    const major = num(info.majorRadius);
    r = num(info.minorRadius);
    if (o && axis && major !== null) {
      // 管の中心の円（半径 major）の上で、クリックした点に一番近い点。
      const radial = unit(sub(sub(p, o), scale(axis, dot(sub(p, o), axis))));
      if (radial) center = add(o, scale(radial, major));
      extra.major_radius = major;
    }
  } else if (info.kind === 'edge' && g === 'CIRCLE') {
    r = num(info.radius);
    center = asVec3(info.circleCenter);
    axis = unit(asVec3(info.axisDirection) ?? [0, 0, 0]);
  }
  if (r === null || r <= 0 || !center) return { error: 'noRadius' };
  // 円錐の半径は、クリックした点の高さの半径なので、点が表示用の三角形の上なら概算（B-rep の半径は頂点の 0 から
  // 離れているため、他の面と違って点の位置が値を決める。CadScene.measurePointAt が形の上の点に合わせられないのは
  // approximate として示す）。
  const approximate = g === 'CONE' && !pick.exact;
  // 半径の線の外側の端（円・円筒の上の点。クリックした点が三角形の上でも形の上に寄せる）。
  const rim = (axis && (g === 'CYLINDER' || g === 'CIRCLE') ? onCircle(p, center, axis, r) : null) ?? p;
  const label = `${approximate ? '≈' : ''}R${fmtNum(r)}  ⌀${fmtNum(r * 2)}`;
  return {
    ok: {
      tool: 'radius',
      approximate,
      draw: { segments: [center, rim], points: [center], labelAt: rim, label },
      result: {
        type: 'radius',
        radius: r,
        diameter: r * 2,
        geomType: g,
        center: vecOut(center),
        ...(axis ? { axis: vecOut(axis) } : {}),
        item: pickRef(pick),
        ...extra,
        // 円錐の半径をクリックした点が表示用の三角形の上だったときだけ入れる（AI に概算と分かるように）。
        ...(approximate ? { approximate } : {})
      }
    }
  };
}

/**
 * クリックした点の座標の表示（「X 1 Y 2 Z 3」）。ローカル座標系（axis）を選んでいればその座標系の値（X'・Y'・Z'）。
 * 座標系はあとから切り替えられるので、計測の結果にはワールドの点だけを持ち、表示のたびにここで変える。
 */
export function pointLabel(p: Vec3, axis: CadLocalAxis | null, approximate = false): string {
  const v = toLocalPoint(axis, p);
  const names = axis ? ["X'", "Y'", "Z'"] : ['X', 'Y', 'Z'];
  return `${approximate ? '≈' : ''}${names.map((k, i) => `${k} ${fmtNum(v[i])}`).join('  ')}`;
}

/** 計測の表示の文字（座標は今の座標系で。それ以外は座標系によらないので draw.label のまま）。 */
export function measureLabel(m: CadMeasurement, axis: CadLocalAxis | null): string {
  if (m.tool === 'point') {
    const p = asVec3(m.result.point);
    if (p) return pointLabel(p, axis, m.approximate);
  }
  return m.draw.label;
}

/** クリックした点の XYZ 座標（結果はワールド。表示は measureLabel で今の座標系にする）。 */
export function measurePoint(pick: MeasurePick): MeasureOutcome {
  const approximate = !pick.exact;
  return {
    ok: {
      tool: 'point',
      approximate,
      draw: { segments: [], points: [pick.point], labelAt: pick.point, label: pointLabel(pick.point, null, approximate) },
      result: { type: 'point', point: vecOut(pick.point), item: pickRef(pick), approximate }
    }
  };
}

/** 2 点間の距離と、各軸の成分（ΔX・ΔY・ΔZ）。 */
export function measureDistance(a: MeasurePick, b: MeasurePick): MeasureOutcome {
  const d = sub(b.point, a.point);
  const dist = norm(d);
  if (dist < 1e-12) return { error: 'samePick' };
  const approximate = !a.exact || !b.exact;
  const mid = scale(add(a.point, b.point), 0.5);
  return {
    ok: {
      tool: 'distance',
      approximate,
      draw: { segments: [a.point, b.point], points: [a.point, b.point], labelAt: mid, label: `${approximate ? '≈' : ''}${fmtNum(dist)}` },
      result: {
        type: 'distance',
        distance: dist,
        delta: vecOut(d),
        points: [vecOut(a.point), vecOut(b.point)],
        items: [pickRef(a), pickRef(b)],
        approximate
      }
    }
  };
}

/** 折れ線（points の隣どうしを結ぶ線分）の上で p に一番近い点と、そこまでの距離。点が無ければ null。 */
export function nearestOnPolyline(p: Vec3, points: Vec3[]): { point: Vec3; distance: number } | null {
  if (!points.length) return null;
  let best: { point: Vec3; distance: number } = { point: points[0], distance: norm(sub(p, points[0])) };
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1];
    const d = sub(points[i], a);
    const dd = dot(d, d);
    const t = dd > 0 ? Math.max(0, Math.min(1, dot(sub(p, a), d) / dd)) : 0;
    const q = add(a, scale(d, t));
    const dist = norm(sub(p, q));
    if (dist < best.distance) best = { point: q, distance: dist };
  }
  return best;
}

/**
 * 点 a.point からエッジ（edge.item）への法線距離（垂線の長さ）。
 * 直線は B-rep の始点・終点を通る直線へ下ろした垂線（足が線分の外なら on_extension）、円・円弧は円へ下ろした垂線
 * （足が円弧の外なら on_extension）で、どちらも正確。それ以外の曲線は表示用の折れ線の上で一番近い点（概算）。
 * polyline はそのエッジの表示用の折れ線の点。
 */
export function measurePointEdge(info: CadItemInfo | undefined, a: MeasurePick, edge: MeasurePick, polyline: Vec3[]): MeasureOutcome {
  if (!info || !edge.item || edge.item.kind !== 'edge') return { error: 'notEdge' };
  if (a.item && a.item.kind === 'edge' && a.item.id === edge.item.id) return { error: 'samePick' };
  const p = a.point;
  const g = typeof info.geomType === 'string' ? info.geomType : 'OTHER';
  // 表示用の折れ線は B-rep の線からトポロジーの細かさ程度ずれるので、足がエッジの上かはその程度の幅で見る。
  const along = polyline.length > 1 ? norm(sub(polyline[polyline.length - 1], polyline[0])) : 0;
  const slack = Math.max(1e-6, along * 1e-4);
  let foot: Vec3 | null = null;
  let exact = false;
  let onExtension = false;
  const s = asVec3(info.start);
  const e = asVec3(info.end);
  if (g === 'LINE' && s && e) {
    const d = unit(sub(e, s));
    if (d) {
      const t = dot(sub(p, s), d);
      foot = add(s, scale(d, t));
      exact = true;
      onExtension = t < -slack || t > norm(sub(e, s)) + slack;
    }
  } else if (g === 'CIRCLE') {
    const c = asVec3(info.circleCenter);
    const axis = unit(asVec3(info.axisDirection) ?? [0, 0, 0]);
    const r = num(info.radius);
    if (c && axis && r) {
      // 円の平面へ写した向きの円の上の点（onCircle は円筒用で点の高さを残すので使わない）。
      // 点が円の軸の上なら、円のどの点までも同じ距離（円の最初の点を足にする）。
      const radial = unit(sub(sub(p, c), scale(axis, dot(sub(p, c), axis))));
      foot = radial ? add(c, scale(radial, r)) : (polyline[0] ?? null);
      exact = !!foot;
      // 足は円の上、折れ線は円の弦なので、円弧の内側の足でも折れ線から弦の膨らみ（r − √(r² − (弦/2)²)）まで離れる。
      // 一番長い弦の膨らみより離れていれば円弧の外（延長した円の上）とみなす。
      let longest = 0;
      for (let i = 1; i < polyline.length; i++) longest = Math.max(longest, norm(sub(polyline[i], polyline[i - 1])));
      const sag = r - Math.sqrt(Math.max(0, r * r - (longest / 2) ** 2));
      const near = foot ? nearestOnPolyline(foot, polyline) : null;
      onExtension = !!near && near.distance > Math.max(slack, r * 1e-3, sag * 1.5);
    }
  }
  if (!foot) {
    const near = nearestOnPolyline(p, polyline);
    if (!near) return { error: 'notEdge' };
    foot = near.point;
  }
  const d = sub(p, foot);
  const dist = norm(d);
  if (dist < 1e-12) return { error: 'samePick' };
  const approximate = !a.exact || !exact;
  const label = `${approximate ? '≈' : ''}⊥${fmtNum(dist)}`;
  return {
    ok: {
      tool: 'pointEdge',
      approximate,
      draw: { segments: [p, foot], points: [p, foot], labelAt: scale(add(p, foot), 0.5), label },
      result: {
        type: 'point_edge_distance',
        distance: dist,
        foot: vecOut(foot),
        delta: vecOut(scale(d, -1)),
        points: [vecOut(p), vecOut(foot)],
        items: [pickRef(a), ref(edge.item)],
        geomType: g,
        approximate,
        on_extension: onExtension
      }
    }
  };
}

/** 平面の面か（PLANE で法線と中心を持つ）。 */
export function isPlane(info: CadItemInfo | undefined): boolean {
  return !!info && info.kind === 'face' && info.geomType === 'PLANE' && !!asVec3(info.normal) && !!asVec3(info.center);
}

/**
 * 平面どうし。平行なら距離（1 つめの面の法線の向きに測る）、平行でなければ 2 つの平面のなす角（0〜90°）。
 * 線は、平行なら 1 つめの面の中心から 2 つめの平面へ下ろした垂線。
 */
export function measurePlanes(f1: CadItemInfo | undefined, f2: CadItemInfo | undefined, a: MeasurePick, b: MeasurePick): MeasureOutcome {
  if (!isPlane(f1) || !isPlane(f2)) return { error: 'notPlane' };
  if (a.item && b.item && a.item.kind === b.item.kind && a.item.id === b.item.id) return { error: 'samePick' };
  const n1 = unit(asVec3(f1!.normal)!)!;
  const n2 = unit(asVec3(f2!.normal)!)!;
  const c1 = asVec3(f1!.center)!;
  const c2 = asVec3(f2!.center)!;
  const cos = Math.min(1, Math.abs(dot(n1, n2)));
  const angle = (Math.acos(cos) * 180) / Math.PI;
  const items = [pickRef(a), pickRef(b)];
  if (angle <= PARALLEL_DEG) {
    const along = dot(sub(c2, c1), n1);
    const dist = Math.abs(along);
    if (dist < 1e-9) return { error: 'samePlane' };
    const foot = add(c1, scale(n1, along));
    return {
      ok: {
        tool: 'planes',
        approximate: false,
        draw: { segments: [c1, foot], points: [c1, foot], labelAt: scale(add(c1, foot), 0.5), label: fmtNum(dist) },
        result: { type: 'plane_distance', distance: dist, direction: vecOut(scale(n1, Math.sign(along))), items }
      }
    };
  }
  return {
    ok: {
      tool: 'planes',
      approximate: false,
      draw: { segments: [c1, c2], points: [c1, c2], labelAt: scale(add(c1, c2), 0.5), label: `∠${fmtNum(angle)}°` },
      result: { type: 'plane_angle', angle_deg: angle, items }
    }
  };
}

/** 3 点を通る円（外接円）の中心・半径・法線。3 点が一直線上（か重なる）なら null。 */
export function circleThrough(a: Vec3, b: Vec3, c: Vec3): { center: Vec3; radius: number; normal: Vec3 } | null {
  const ab = sub(b, a);
  const ac = sub(c, a);
  const n = cross(ab, ac);
  const n2 = dot(n, n);
  const lab = norm(ab);
  const lac = norm(ac);
  // 一直線上かを、辺の長さに対する平行四辺形の面積の割合（= 角の sin）で判定する（大きさによらない）。
  if (lab < 1e-12 || lac < 1e-12 || Math.sqrt(n2) < 1e-9 * lab * lac) return null;
  // 中心 = a + (|ac|² (n × ab) + |ab|² (ac × n)) / (2 |n|²)
  const off = scale(add(scale(cross(n, ab), dot(ac, ac)), scale(cross(ac, n), dot(ab, ab))), 1 / (2 * n2));
  return { center: add(a, off), radius: norm(off), normal: unit(n)! };
}

/** 3 点を通る円弧の半径。円全体を描き、3 点と中心に印を付ける。 */
export function measureArc3(a: MeasurePick, b: MeasurePick, c: MeasurePick): MeasureOutcome {
  const circle = circleThrough(a.point, b.point, c.point);
  if (!circle) return { error: 'collinear' };
  const { center, radius, normal } = circle;
  const u = unit(sub(a.point, center))!;
  const v = cross(normal, u);
  const segments: Vec3[] = [];
  let prev = a.point;
  for (let i = 1; i <= CIRCLE_SEGMENTS; i++) {
    const t = (i / CIRCLE_SEGMENTS) * Math.PI * 2;
    const q = add(center, add(scale(u, radius * Math.cos(t)), scale(v, radius * Math.sin(t))));
    segments.push(prev, q);
    prev = q;
  }
  segments.push(center, b.point);
  const approximate = !a.exact || !b.exact || !c.exact;
  return {
    ok: {
      tool: 'arc3',
      approximate,
      draw: {
        segments,
        points: [a.point, b.point, c.point, center],
        labelAt: scale(add(center, b.point), 0.5),
        label: `${approximate ? '≈' : ''}R${fmtNum(radius)}  ⌀${fmtNum(radius * 2)}`
      },
      result: {
        type: 'arc3',
        radius,
        diameter: radius * 2,
        center: vecOut(center),
        normal: vecOut(normal),
        points: [a.point, b.point, c.point].map(vecOut),
        items: [pickRef(a), pickRef(b), pickRef(c)],
        approximate
      }
    }
  };
}

/**
 * 集めたクリック（PICKS_NEEDED[tool] 個）から計測する。info は要素の情報を引く関数、edgePoints はエッジの
 * 表示用の折れ線の点を返す関数（点とエッジの法線距離に使う）。
 */
export function measure(
  tool: MeasureTool,
  picks: MeasurePick[],
  info: (s: CadSelection | null) => CadItemInfo | undefined,
  edgePoints: (id: number, model: number) => Vec3[] = () => []
): MeasureOutcome {
  switch (tool) {
    case 'point':
      return measurePoint(picks[0]);
    case 'radius':
      return measureRadius(info(picks[0].item), picks[0]);
    case 'distance':
      return measureDistance(picks[0], picks[1]);
    case 'pointEdge': {
      const edge = picks[1].item;
      return measurePointEdge(info(edge), picks[0], picks[1], edge?.kind === 'edge' ? edgePoints(edge.id, edge.model ?? 0) : []);
    }
    case 'planes':
      return measurePlanes(info(picks[0].item), info(picks[1].item), picks[0], picks[1]);
    case 'arc3':
      return measureArc3(picks[0], picks[1], picks[2]);
  }
}
