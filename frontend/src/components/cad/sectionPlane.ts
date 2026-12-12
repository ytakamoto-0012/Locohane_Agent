/**
 * 断面表示（CadScene から使う）。ワールドの X・Y・Z のどれかに垂直な平面（2 つの傾きで傾けられる）でモデルを切り、片側だけを
 * 描く（three.js のクリップ面）。切り口の線は、表示用の三角形と平面の交わり（線分）を求めて描く。平面は半透明の板で出し、
 * 板の中心にゼブラの光源（蛍光灯）のギズモと同じつまみを出す: 法線の向きの矢印をドラッグすると平面がその向きに動き、
 * 2 本の輪をドラッグするとその輪の軸の周りに傾く。つまみは画面の上で一定の大きさに描き、板そのものはつかまない
 * （板の上でのクリック・ドラッグは、ふつうの選択・視点の操作になる）。
 */
import * as THREE from 'three';

/** 断面の設定（ビューアの右のパネル「断面」）。 */
export interface SectionSettings {
  /** 平面の法線の向き（0 = X・1 = Y・2 = Z。ワールドの軸）。 */
  axis: 0 | 1 | 2;
  /** 平面の位置（外接箱の中心を通る、その軸に平行な直線と平面が交わる所の、その軸の座標）。 */
  offset: number;
  /**
   * 平面の傾き（度）。tiltU は板の面内の 1 つ目の軸（axis の次の軸。Z なら X）の周り、tiltV は 2 つ目の軸（Z なら Y）の周り
   * （tiltU を回してから tiltV を回す）。省くと 0（軸に垂直）。±MAX_SECTION_TILT までにする。
   */
  tiltU?: number;
  tiltV?: number;
  /** false なら座標が offset 以下の側を残し、true なら以上の側を残す。 */
  flip: boolean;
  /** 切り口の線を描く。 */
  lines: boolean;
  /** 平面（ドラッグで動かす板）を描く。 */
  plane: boolean;
}

/**
 * 切り口の線の色（① ② ③ ④ の順）。モデルごとに変えて、どのモデルの切り口かを見分けられるようにする。比較モデルの既定の色
 * （① 緑・② 赤・③ 青・④ 黄）の上でも見えるよう、それと離れた色にする。
 */
export const SECTION_LINE_COLORS = ['#ff2fd0', '#00d5ff', '#ff9500', '#8a2be2'];

/**
 * 断面に垂直に見る向き（注視点からカメラへの向き）と画面の上の向き。残す側の反対（切り取った側）から、切り口を正面に見る。
 * 上は、傾けていない平面で XY+・YZ+・ZX+ の視点と同じ向き（Z 軸なら Y、X 軸なら Z、Y 軸なら X）を、平面と同じだけ傾けたもの。
 */
export function sectionViewDirection(s: SectionSettings): { dir: THREE.Vector3; up: THREE.Vector3 } {
  const n = sectionNormal(s);
  const up = AXIS_VECTORS[sectionInPlaneAxes(s.axis)[1]].clone().applyQuaternion(sectionRotation(s));
  return { dir: s.flip ? n.negate() : n, up };
}

/**
 * obj（描かない当たり判定の形）に光線が当たった所を、近い順に返す。raycaster.intersectObject は CadScene が断面で切り取った側の当たりを
 * 捨てるように差し替えているので、つまみ（切り取った側にも伸びる）にはその形の raycast を直接呼ぶ。
 */
export function gizmoHits(raycaster: THREE.Raycaster, obj: THREE.Object3D): THREE.Intersection[] {
  const hits: THREE.Intersection[] = [];
  obj.raycast(raycaster, hits);
  return hits.sort((a, b) => a.distance - b.distance);
}

export const AXIS_VECTORS: THREE.Vector3[] = [new THREE.Vector3(1, 0, 0), new THREE.Vector3(0, 1, 0), new THREE.Vector3(0, 0, 1)];

/** 傾きの上限（度）。軸の向きとの角度が 90 度に近づくと「その軸の座標」で位置を表せなくなるため。 */
export const MAX_SECTION_TILT = 80;

/** 板の面内の 2 つの軸（axis の次・その次。右手系の順）。 */
export function sectionInPlaneAxes(axis: 0 | 1 | 2): [number, number] {
  return [(axis + 1) % 3, (axis + 2) % 3];
}

const DEG = Math.PI / 180;

/** 平面の向きの回転（軸に垂直な板を tiltU・tiltV だけ傾ける）。 */
export function sectionRotation(s: Pick<SectionSettings, 'axis' | 'tiltU' | 'tiltV'>): THREE.Quaternion {
  const [u, v] = sectionInPlaneAxes(s.axis);
  const qu = new THREE.Quaternion().setFromAxisAngle(AXIS_VECTORS[u], (s.tiltU ?? 0) * DEG);
  const qv = new THREE.Quaternion().setFromAxisAngle(AXIS_VECTORS[v], (s.tiltV ?? 0) * DEG);
  return qv.multiply(qu);
}

/** 平面の法線（ワールド。傾きが 0 なら軸の向き）。 */
export function sectionNormal(s: Pick<SectionSettings, 'axis' | 'tiltU' | 'tiltV'>): THREE.Vector3 {
  return AXIS_VECTORS[s.axis].clone().applyQuaternion(sectionRotation(s));
}

/**
 * 法線 n（ワールド・長さ 1）を表す傾き（度。sectionNormal の逆）。±MAX_SECTION_TILT に収める。
 * 軸 a・面内の軸 u・v で n = (cos U sin V, −sin U, cos U cos V)（u・v・a の成分）。
 */
export function sectionTiltsOf(axis: 0 | 1 | 2, n: THREE.Vector3): { tiltU: number; tiltV: number } {
  const [u, v] = sectionInPlaneAxes(axis);
  const nu = n.getComponent(u);
  const nv = n.getComponent(v);
  const na = n.getComponent(axis);
  const clamp = (x: number) => Math.max(-MAX_SECTION_TILT, Math.min(MAX_SECTION_TILT, Math.round(x * 100) / 100));
  const tiltU = clamp(Math.asin(Math.max(-1, Math.min(1, -nv))) / DEG);
  const tiltV = clamp(Math.atan2(nu, na) / DEG);
  return { tiltU: tiltU || 0, tiltV: tiltV || 0 };
}

/**
 * 輪で回した後の法線 n（ワールド）が、平面の中心 pivot を通るときの設定（軸・位置・傾き・残す側）。残す側は回す前と同じ側（start の flip と
 * 法線の向きで決まる）のままにする。今の軸のまま表せる（軸との角度が 60 度まで）ならその軸のまま、表せなければ n に一番近い軸に
 * 持ち替える（傾きの上限で値が折り返して、平面の向きが急に変わらないように）。法線が軸と逆を向いたら、法線を反転して残す側を入れ替える
 * （同じ平面・同じ残す側のまま）。center は外接箱の中心（位置を測る直線が通る点）。
 */
export function sectionAfterRotate(
  start: SectionSettings,
  n: THREE.Vector3,
  pivot: THREE.Vector3,
  center: THREE.Vector3
): Pick<SectionSettings, 'axis' | 'offset' | 'tiltU' | 'tiltV' | 'flip'> {
  let axis = start.axis;
  if (Math.abs(n.getComponent(axis)) < 0.5) {
    const a = [0, 1, 2].map((i) => Math.abs(n.getComponent(i)));
    axis = a.indexOf(Math.max(...a)) as 0 | 1 | 2;
  }
  let flip = start.flip;
  const normal = n.clone().normalize();
  if (normal.getComponent(axis) < 0) {
    normal.negate();
    flip = !flip;
  }
  const tilts = sectionTiltsOf(axis, normal);
  // 丸めた傾きの法線で、pivot を通る平面が中心を通る軸に平行な直線と交わる所。
  const m = sectionNormal({ axis, ...tilts });
  const na = m.getComponent(axis);
  const offset = center.getComponent(axis) + m.dot(pivot.clone().sub(center)) / (Math.abs(na) < 1e-6 ? 1e-6 : na);
  return { axis, offset, ...tilts, flip };
}

/**
 * 平面が外接箱 (min, max) に掛かる位置（offset）の範囲 [下限, 上限]。傾けた平面は、外接箱の角に触れるまで動ける（傾きが 0 なら、その軸の
 * 外接箱の範囲と同じ）。位置は外接箱の中心を通る軸に平行な直線との交わりで表す（sectionPivot）ので、法線の向きの幅をその軸の成分で割る。
 */
export function sectionOffsetRange(s: Pick<SectionSettings, 'axis' | 'tiltU' | 'tiltV'>, min: ArrayLike<number>, max: ArrayLike<number>): [number, number] {
  const n = sectionNormal(s).toArray();
  // 外接箱の点 x の n·(x − 中心) の最大（最小はその符号違い）。
  let reach = 0;
  for (let i = 0; i < 3; i++) reach += Math.abs(n[i]) * Math.abs((max[i] ?? 0) - (min[i] ?? 0)) * 0.5;
  const na = Math.max(Math.abs(n[s.axis]), 1e-6);
  const c = ((min[s.axis] ?? 0) + (max[s.axis] ?? 0)) / 2;
  return [c - reach / na, c + reach / na];
}

/** 平面が通る点: 外接箱の中心 center の、軸の座標を offset にした点。 */
export function sectionPivot(s: SectionSettings, center: THREE.Vector3): THREE.Vector3 {
  return center.clone().setComponent(s.axis, s.offset);
}

/**
 * 残す側を正とする平面（three.js のクリップ面は、平面からの距離が負の側を描かない）。
 * flip でなければ法線の向きの手前（傾きが 0 なら「軸の座標 ≤ offset」）を残す。center は外接箱の中心（傾けたときの回る中心）。
 */
export function sectionClipPlane(s: SectionSettings, center: THREE.Vector3 = new THREE.Vector3()): THREE.Plane {
  const n = sectionNormal(s);
  const p = sectionPivot(s, center);
  return s.flip ? new THREE.Plane().setFromNormalAndCoplanarPoint(n, p) : new THREE.Plane().setFromNormalAndCoplanarPoint(n.negate(), p);
}

/** 法線の向きに t だけ動かしたときの offset（軸に平行な直線との交わりで表すので、法線の軸の成分で割る）。 */
export function sectionOffsetAfterMove(s: SectionSettings, t: number): number {
  const na = sectionNormal(s).getComponent(s.axis);
  return s.offset + t / (Math.abs(na) < 1e-6 ? 1e-6 : na);
}

/**
 * 輪をドラッグしたときの回転の角度（ラジアン。軸 w の周り、右ねじの向きが正）。中心 c を通り w に垂直な平面と、つかんだときの光線
 * ray0・今の光線 ray1 の交わりの向きの差で求める。輪を真横から見ていて交わりが取れないときは null（呼び出し側で画面の動きを使う）。
 */
export function sectionRingAngle(ray0: THREE.Ray, ray1: THREE.Ray, c: THREE.Vector3, w: THREE.Vector3): number | null {
  const plane = new THREE.Plane().setFromNormalAndCoplanarPoint(w, c);
  const hit = (r: THREE.Ray) => (Math.abs(r.direction.dot(w)) < 0.05 ? null : r.intersectPlane(plane, new THREE.Vector3()));
  const a = hit(ray0);
  const b = hit(ray1);
  if (!a || !b) return null;
  const r0 = a.sub(c);
  const r1 = b.sub(c);
  if (r0.lengthSq() < 1e-18 || r1.lengthSq() < 1e-18) return null;
  return Math.atan2(w.dot(r0.clone().cross(r1)), r0.dot(r1));
}

/**
 * 三角形（positions・indices）と平面 plane の交わりの線分（LineSegments の座標。2 点で 1 本）。
 * triangles を渡せばその三角形の番号の範囲（[先頭, 数] の並び）だけを調べる（隠した面を除くため）。
 */
export function sectionSegments(positions: Float32Array, indices: Uint32Array, plane: THREE.Plane, triangles?: [number, number][]): Float32Array {
  const nx = plane.normal.x;
  const ny = plane.normal.y;
  const nz = plane.normal.z;
  const c = plane.constant;
  const out: number[] = [];
  const dist = (v: number) => nx * positions[v * 3] + ny * positions[v * 3 + 1] + nz * positions[v * 3 + 2] + c;
  const lerp = (a: number, b: number, da: number, db: number) => {
    const t = da / (da - db);
    out.push(
      positions[a * 3] + (positions[b * 3] - positions[a * 3]) * t,
      positions[a * 3 + 1] + (positions[b * 3 + 1] - positions[a * 3 + 1]) * t,
      positions[a * 3 + 2] + (positions[b * 3 + 2] - positions[a * 3 + 2]) * t
    );
  };
  const one = (t: number) => {
    const a = indices[t * 3];
    const b = indices[t * 3 + 1];
    const d = indices[t * 3 + 2];
    const da = dist(a);
    const db = dist(b);
    const dd = dist(d);
    // 3 点とも同じ側（0 は正の側に数える。平面にちょうど載った辺が 2 本の線分にならないように）。
    const sa = da >= 0;
    const sb = db >= 0;
    const sd = dd >= 0;
    if (sa === sb && sb === sd) return;
    // 1 点だけ反対側にある頂点から、ほかの 2 点への辺が平面を横切る。
    if (sa !== sb && sa !== sd) {
      lerp(a, b, da, db);
      lerp(a, d, da, dd);
    } else if (sb !== sa && sb !== sd) {
      lerp(b, a, db, da);
      lerp(b, d, db, dd);
    } else {
      lerp(d, a, dd, da);
      lerp(d, b, dd, db);
    }
  };
  if (triangles) {
    for (const [s, n] of triangles) for (let t = s; t < s + n; t++) one(t);
  } else {
    const n = indices.length / 3;
    for (let t = 0; t < n; t++) one(t);
  }
  return new Float32Array(out);
}

/** 輪の色（板の面内の軸 X・Y・Z の色。ゼブラの光源のギズモと同じ）と、マウスを乗せた・つかんだときの色。 */
const AXIS_COLORS = [0xe5484d, 0x30a46c, 0x3e7bfa];
const ACTIVE_COLOR = 0xffc53d;

/** 断面の平面でつかめる所: 法線の向きの矢印（動かす）か、傾ける輪（0 = 板の面内の 1 つ目の軸の周り・1 = 2 つ目の軸の周り）。 */
export type SectionHandle = { kind: 'move' } | { kind: 'rotate'; ring: 0 | 1 };

/**
 * 平面を表す半透明の板と縁の線、動かす矢印と傾ける 2 本の輪。板の大きさはモデルの外接箱に合わせ（update）、矢印と輪は
 * 画面の上で一定の大きさにする（setHandleSize。ゼブラの光源のギズモと同じ）。輪は板の中心にあり、板の面内の 2 つの軸
 * （傾けた後の向き）の周りを回る。矢印は板の中心から法線の向きに伸ばす。
 */
export class SectionPlaneVisual {
  readonly group = new THREE.Group();
  private readonly boardGroup = new THREE.Group();
  private readonly board: THREE.Mesh;
  private readonly border: THREE.LineLoop;
  private readonly boardMaterial: THREE.MeshBasicMaterial;
  private readonly borderMaterial: THREE.LineBasicMaterial;
  private readonly rings: { visual: THREE.Mesh; pick: THREE.Mesh; material: THREE.MeshBasicMaterial; color: number }[] = [];
  private readonly ringGroup = new THREE.Group();
  private readonly arrowVisuals: THREE.Mesh[] = [];
  private readonly arrowPick: THREE.Mesh;
  private readonly arrowMaterial: THREE.MeshBasicMaterial;
  private arrowColor = 0x3e7bfa;
  /** 輪の軸（ワールド。update で求める）。 */
  private readonly ringAxes: [THREE.Vector3, THREE.Vector3] = [new THREE.Vector3(1, 0, 0), new THREE.Vector3(0, 1, 0)];

  constructor() {
    this.boardMaterial = new THREE.MeshBasicMaterial({
      color: 0x3e7bfa,
      transparent: true,
      opacity: 0.12,
      side: THREE.DoubleSide,
      depthWrite: false
    });
    this.board = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), this.boardMaterial);
    const pts = [
      [-0.5, -0.5, 0],
      [0.5, -0.5, 0],
      [0.5, 0.5, 0],
      [-0.5, 0.5, 0]
    ].flat();
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.Float32BufferAttribute(pts, 3));
    this.borderMaterial = new THREE.LineBasicMaterial({ color: 0x3e7bfa, transparent: true, opacity: 0.8, depthTest: false });
    this.border = new THREE.LineLoop(g, this.borderMaterial);
    this.boardGroup.add(this.board, this.border);
    // 輪（TorusGeometry は Z 軸の周り）。板の面内の X（ring 0）・Y（ring 1）の周りに向ける。当たり判定は見えない太めの輪で行う。
    const pickMaterial = new THREE.MeshBasicMaterial({ visible: false });
    for (const k of [0, 1] as const) {
      const material = new THREE.MeshBasicMaterial({ color: 0x3e7bfa, depthTest: false, depthWrite: false, transparent: true, opacity: 0.95 });
      const visual = new THREE.Mesh(new THREE.TorusGeometry(1, 0.02, 8, 128), material);
      const pick = new THREE.Mesh(new THREE.TorusGeometry(1, 0.14, 6, 64), pickMaterial);
      const q = new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 0, 1), k === 0 ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(0, 1, 0));
      for (const m of [visual, pick]) m.quaternion.copy(q);
      this.ringGroup.add(visual, pick);
      this.rings.push({ visual, pick, material, color: 0x3e7bfa });
    }
    // 矢印（CylinderGeometry・ConeGeometry は Y 軸に沿う）を板の法線（Z）に向ける。中心の近くは輪と重ならないよう空ける
    // （ゼブラの光源のギズモの矢印と同じ形）。
    this.arrowMaterial = new THREE.MeshBasicMaterial({ color: 0x3e7bfa, depthTest: false, depthWrite: false, transparent: true, opacity: 0.95 });
    const arrowQ = new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 1, 0), new THREE.Vector3(0, 0, 1));
    const shaft = new THREE.Mesh(new THREE.CylinderGeometry(0.025, 0.025, 1.2, 12), this.arrowMaterial);
    shaft.position.set(0, 0, 0.85);
    const head = new THREE.Mesh(new THREE.ConeGeometry(0.08, 0.25, 16), this.arrowMaterial);
    head.position.set(0, 0, 1.575);
    this.arrowPick = new THREE.Mesh(new THREE.CylinderGeometry(0.11, 0.11, 1.5, 8), pickMaterial);
    this.arrowPick.position.set(0, 0, 1.0);
    for (const m of [shaft, head, this.arrowPick]) m.quaternion.copy(arrowQ);
    this.arrowVisuals.push(shaft, head);
    this.ringGroup.add(shaft, head, this.arrowPick);
    this.group.add(this.boardGroup, this.ringGroup);
    this.group.traverse((o) => {
      o.renderOrder = 5;
      // 画面分割のどの画面にも出す。
      o.layers.enableAll();
    });
    for (const r of this.rings) r.visual.renderOrder = 6;
    for (const m of this.arrowVisuals) m.renderOrder = 6;
    this.ringGroup.traverse((o) => {
      o.frustumCulled = false;
    });
    this.group.visible = false;
  }

  /** 平面の向き・位置と、外接箱 (min, max) を覆う大きさに合わせる。 */
  update(s: SectionSettings, min: THREE.Vector3, max: THREE.Vector3): void {
    const center = min.clone().add(max).multiplyScalar(0.5);
    const size = max.clone().sub(min);
    // 板の面内の 2 つの向き（軸の順に回す）と、その向きの大きさ（外接箱より 1 割大きく。傾けた分だけ伸ばす）。
    const [u, v] = sectionInPlaneAxes(s.axis);
    const cosU = Math.max(Math.cos((s.tiltU ?? 0) * DEG), 0.3);
    const cosV = Math.max(Math.cos((s.tiltV ?? 0) * DEG), 0.3);
    const su = (Math.max(size.getComponent(u), 1e-6) * 1.1) / cosV;
    const sv = (Math.max(size.getComponent(v), 1e-6) * 1.1) / cosU;
    const basis = new THREE.Matrix4().makeBasis(AXIS_VECTORS[u], AXIS_VECTORS[v], AXIS_VECTORS[s.axis]);
    const q = sectionRotation(s).multiply(new THREE.Quaternion().setFromRotationMatrix(basis));
    this.group.quaternion.copy(q);
    this.group.position.copy(sectionPivot(s, center));
    this.boardGroup.scale.set(su, sv, 1);
    this.ringAxes[0].set(1, 0, 0).applyQuaternion(q);
    this.ringAxes[1].set(0, 1, 0).applyQuaternion(q);
    // 輪の色は、その輪が回す軸（傾けていなければワールドの軸）の色。
    this.rings[0].color = AXIS_COLORS[u];
    this.rings[1].color = AXIS_COLORS[v];
    this.arrowColor = AXIS_COLORS[s.axis];
    this.setActive(null);
    this.group.updateMatrixWorld(true);
  }

  /** 矢印と輪の大きさ（輪の半径、ワールド）。画面の上で一定の大きさになるよう、描くたびに合わせる。 */
  setHandleSize(size: number): void {
    if (size > 0 && Number.isFinite(size)) this.ringGroup.scale.setScalar(size);
  }

  /** 輪 ring の軸（ワールド・長さ 1）。 */
  ringAxis(ring: 0 | 1): THREE.Vector3 {
    return this.ringAxes[ring].clone();
  }

  /** 板の中心（ワールド。輪の中心）。 */
  center(): THREE.Vector3 {
    return this.group.position.clone();
  }

  /** つかめる所（矢印・輪）に光線が当たった点（ワールド）とその所。矢印を輪より先に調べる。板はつかまない。当たらなければ null。 */
  pick(raycaster: THREE.Raycaster): { point: THREE.Vector3; handle: SectionHandle } | null {
    if (!this.group.visible) return null;
    const saved = raycaster.layers.mask;
    raycaster.layers.enableAll();
    this.group.updateMatrixWorld(true);
    try {
      const arrow = gizmoHits(raycaster, this.arrowPick)[0];
      if (arrow) return { point: arrow.point.clone(), handle: { kind: 'move' } };
      for (const k of [0, 1] as const) {
        const hit = gizmoHits(raycaster, this.rings[k].pick)[0];
        if (hit) return { point: hit.point.clone(), handle: { kind: 'rotate', ring: k } };
      }
      return null;
    } finally {
      raycaster.layers.mask = saved;
    }
  }

  /** マウスを乗せている・つかんでいる所を目立たせる（null で戻す）。 */
  setActive(handle: SectionHandle | null): void {
    const move = handle?.kind === 'move';
    // 矢印をつかんでいる間は板も少し濃くする（どの平面が動くかを見やすく）。
    this.boardMaterial.opacity = move ? 0.22 : 0.12;
    this.arrowMaterial.color.setHex(move ? ACTIVE_COLOR : this.arrowColor);
    for (const k of [0, 1] as const) {
      const on = handle?.kind === 'rotate' && handle.ring === k;
      this.rings[k].material.color.setHex(on ? ACTIVE_COLOR : this.rings[k].color);
    }
  }

  dispose(): void {
    this.board.geometry.dispose();
    this.border.geometry.dispose();
    this.boardMaterial.dispose();
    this.borderMaterial.dispose();
    for (const m of [...this.arrowVisuals, this.arrowPick]) m.geometry.dispose();
    this.arrowMaterial.dispose();
    for (const r of this.rings) {
      r.visual.geometry.dispose();
      r.pick.geometry.dispose();
      r.material.dispose();
    }
  }
}

/**
 * 矢印をドラッグしたときの移動量（法線 n の向きの距離。ゼブラの光源の矢印と同じ）。画面の上の矢印の向きに沿ったドラッグの量
 * （dx・dy はピクセル、camQ はカメラの姿勢）で求める。矢印がほぼ画面の奥を向いているときは、画面の上下の動きで動かす（上 = 正）。
 */
export function sectionArrowDistance(n: THREE.Vector3, camQ: THREE.Quaternion, dx: number, dy: number, worldPerPixel: number): number {
  const s = Math.max(worldPerPixel, 1e-12);
  const right = new THREE.Vector3(1, 0, 0).applyQuaternion(camQ);
  const up = new THREE.Vector3(0, 1, 0).applyQuaternion(camQ);
  // n の向きに 1 だけ進んだときの、画面の上の移動（ピクセル。平行投影なので場所によらない）。
  const px = n.dot(right) / s;
  const py = -n.dot(up) / s;
  const len2 = px * px + py * py;
  return len2 > 0.04 / (s * s) ? (dx * px + dy * py) / len2 : -dy * s;
}

/**
 * 平面をつかんだ点 grab から法線 n の向きにドラッグしたときの移動量（n の向きの距離）。マウスの光線 ray に一番近い、
 * grab を通る n の向きの直線上の点で求める。視線が法線とほぼ平行なときは、画面の上下の動き dy（ピクセル）で動かす。
 */
export function sectionDragDistance(ray: THREE.Ray, grab: THREE.Vector3, n: THREE.Vector3, dy: number, worldPerPixel: number): number {
  const d = ray.direction;
  const w0 = grab.clone().sub(ray.origin);
  const b = n.dot(d);
  const denom = 1 - b * b;
  if (denom < 1e-4) return -dy * worldPerPixel;
  const dn = n.dot(w0);
  const e = d.dot(w0);
  return (b * e - dn) / denom;
}
