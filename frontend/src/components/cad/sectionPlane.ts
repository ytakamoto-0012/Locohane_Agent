/**
 * 断面表示（CadScene から使う）。ワールドの X・Y・Z のどれかに垂直な平面でモデルを切り、片側だけを描く（three.js の
 * クリップ面）。切り口の線は、表示用の三角形と平面の交わり（線分）を求めて描く。平面は半透明の板で出し、板をドラッグすると
 * 平面の法線の向きに動く（ゼブラの光源のギズモと同じく、つかんだ所だけを動かす）。
 */
import * as THREE from 'three';

/** 断面の設定（ビューアの右のパネル「断面」）。 */
export interface SectionSettings {
  /** 平面の法線の向き（0 = X・1 = Y・2 = Z。ワールドの軸）。 */
  axis: 0 | 1 | 2;
  /** 平面の位置（その軸の座標）。 */
  offset: number;
  /** false なら座標が offset 以下の側を残し、true なら以上の側を残す。 */
  flip: boolean;
  /** 切り口の線を描く。 */
  lines: boolean;
  /** 平面（ドラッグで動かす板）を描く。 */
  plane: boolean;
}

export const AXIS_VECTORS: THREE.Vector3[] = [new THREE.Vector3(1, 0, 0), new THREE.Vector3(0, 1, 0), new THREE.Vector3(0, 0, 1)];

/**
 * 残す側を正とする平面（three.js のクリップ面は、平面からの距離が負の側を描かない）。
 * flip でなければ「軸の座標 ≤ offset」を残す（法線は軸の逆向き）。
 */
export function sectionClipPlane(s: SectionSettings): THREE.Plane {
  const n = AXIS_VECTORS[s.axis].clone();
  return s.flip ? new THREE.Plane(n, -s.offset) : new THREE.Plane(n.negate(), s.offset);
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

/** 平面を表す半透明の板と縁の線。大きさはモデルの外接箱に合わせる（update）。 */
export class SectionPlaneVisual {
  readonly group = new THREE.Group();
  private readonly board: THREE.Mesh;
  private readonly border: THREE.LineLoop;
  private readonly boardMaterial: THREE.MeshBasicMaterial;
  private readonly borderMaterial: THREE.LineBasicMaterial;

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
    this.group.add(this.board, this.border);
    this.group.traverse((o) => {
      o.renderOrder = 5;
      // 画面分割のどの画面にも出す。
      o.layers.enableAll();
    });
    this.group.visible = false;
  }

  /** 平面の向き・位置と、外接箱 (min, max) を覆う大きさに合わせる。 */
  update(s: SectionSettings, min: THREE.Vector3, max: THREE.Vector3): void {
    const center = min.clone().add(max).multiplyScalar(0.5);
    const size = max.clone().sub(min);
    center.setComponent(s.axis, s.offset);
    // 板の面内の 2 つの向き（軸の順に回す）と、その向きの大きさ（外接箱より 1 割大きく）。
    const u = (s.axis + 1) % 3;
    const v = (s.axis + 2) % 3;
    const su = Math.max(size.getComponent(u), 1e-6) * 1.1;
    const sv = Math.max(size.getComponent(v), 1e-6) * 1.1;
    const basis = new THREE.Matrix4().makeBasis(AXIS_VECTORS[u], AXIS_VECTORS[v], AXIS_VECTORS[s.axis]);
    this.group.quaternion.setFromRotationMatrix(basis);
    this.group.position.copy(center);
    this.group.scale.set(su, sv, 1);
    this.group.updateMatrixWorld(true);
  }

  /** つかめる板に光線が当たった点（ワールド）。当たらなければ null。 */
  pick(raycaster: THREE.Raycaster): THREE.Vector3 | null {
    if (!this.group.visible) return null;
    const saved = raycaster.layers.mask;
    raycaster.layers.enableAll();
    try {
      return raycaster.intersectObject(this.board, false)[0]?.point.clone() ?? null;
    } finally {
      raycaster.layers.mask = saved;
    }
  }

  /** マウスを乗せている・つかんでいるときに目立たせる。 */
  setActive(on: boolean): void {
    this.boardMaterial.opacity = on ? 0.22 : 0.12;
    this.borderMaterial.color.setHex(on ? 0xffc53d : 0x3e7bfa);
  }

  dispose(): void {
    this.board.geometry.dispose();
    this.border.geometry.dispose();
    this.boardMaterial.dispose();
    this.borderMaterial.dispose();
  }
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
