/**
 * ゼブラの光源を 3D ビュー上で動かすギズモ（CadScene から使う）。
 *
 * 光源を回す中心（平面は位置を合わせる点、ドーム・円筒はモデルの中心）に、回転・位置の欄と同じ X・Y・Z の軸（視点に固定なら
 * 画面の右・上・手前、モデルに固定ならワールドの X・Y・Z）で、軸の周りの輪（回転）と、平面の光源では軸に沿った矢印（移動）を描く。
 * 画面の上で同じ大きさに見えるよう、描くたびに大きさを合わせる。つかみやすいよう、当たり判定は見えない太めの形で行う。
 * ドラッグの量の計算は surfaceShading.ts の dragZebraLight。
 */
import * as THREE from 'three';
import type { ZebraHandle } from './surfaceShading';

/** X・Y・Z の色（赤・緑・青）と、マウスを乗せた・つかんだつまみの色。 */
const AXIS_COLORS = [0xe5484d, 0x30a46c, 0x3e7bfa];
const ACTIVE_COLOR = 0xffc53d;
/** 輪の半径（画面のピクセル）。矢印は輪の外まで伸ばす。 */
export const GIZMO_PIXELS = 70;

const Y_AXIS = new THREE.Vector3(0, 1, 0);
const Z_AXIS = new THREE.Vector3(0, 0, 1);

interface Part {
  handle: ZebraHandle;
  /** 描く形（色を変える）。 */
  visuals: THREE.Mesh[];
  /** 当たり判定の形（描かない）。 */
  pick: THREE.Mesh;
}

export class ZebraGizmo {
  readonly group = new THREE.Group();
  private readonly parts: Part[] = [];
  private readonly arrows = new THREE.Group();
  private active: ZebraHandle | null = null;

  constructor() {
    const pickMaterial = new THREE.MeshBasicMaterial({ visible: false });
    for (const axis of [0, 1, 2] as const) {
      const dir = new THREE.Vector3(axis === 0 ? 1 : 0, axis === 1 ? 1 : 0, axis === 2 ? 1 : 0);
      const material = () =>
        new THREE.MeshBasicMaterial({ color: AXIS_COLORS[axis], depthTest: false, depthWrite: false, transparent: true, opacity: 0.95 });
      // 輪（TorusGeometry は Z 軸の周り）。
      const ringQ = new THREE.Quaternion().setFromUnitVectors(Z_AXIS, dir);
      const ring = new THREE.Mesh(new THREE.TorusGeometry(1, 0.02, 8, 128), material());
      const ringPick = new THREE.Mesh(new THREE.TorusGeometry(1, 0.1, 6, 64), pickMaterial);
      for (const m of [ring, ringPick]) m.quaternion.copy(ringQ);
      this.group.add(ring, ringPick);
      this.parts.push({ handle: { kind: 'rotate', axis }, visuals: [ring], pick: ringPick });
      // 矢印（CylinderGeometry・ConeGeometry は Y 軸に沿う）。中心の近くは輪とつまみが重ならないよう空ける。
      const arrowQ = new THREE.Quaternion().setFromUnitVectors(Y_AXIS, dir);
      const shaft = new THREE.Mesh(new THREE.CylinderGeometry(0.025, 0.025, 1.2, 12), material());
      shaft.position.copy(dir).multiplyScalar(0.25 + 0.6);
      const head = new THREE.Mesh(new THREE.ConeGeometry(0.08, 0.25, 16), material());
      head.position.copy(dir).multiplyScalar(1.45 + 0.125);
      const arrowPick = new THREE.Mesh(new THREE.CylinderGeometry(0.11, 0.11, 1.5, 8), pickMaterial);
      arrowPick.position.copy(dir).multiplyScalar(0.25 + 0.75);
      for (const m of [shaft, head, arrowPick]) m.quaternion.copy(arrowQ);
      this.arrows.add(shaft, head, arrowPick);
      this.parts.push({ handle: { kind: 'move', axis }, visuals: [shaft, head], pick: arrowPick });
    }
    const dot = new THREE.Mesh(
      new THREE.SphereGeometry(0.06, 16, 8),
      new THREE.MeshBasicMaterial({ color: 0xffffff, depthTest: false, depthWrite: false, transparent: true })
    );
    this.group.add(this.arrows, dot);
    // モデル・照明の形より後に、隠れずに描く。
    this.group.traverse((o) => {
      o.renderOrder = 6;
      o.frustumCulled = false;
    });
    this.group.visible = false;
  }

  /** 中心・軸の向き・大きさ（輪の半径、ワールド）を合わせる。move が false なら矢印（移動）を出さない。 */
  update(pivot: THREE.Vector3, axes: THREE.Quaternion, size: number, move: boolean): void {
    this.group.position.copy(pivot);
    this.group.quaternion.copy(axes);
    this.group.scale.setScalar(size);
    this.arrows.visible = move;
  }

  /** 光線が当たるつまみと、つかんだ点（ワールド。輪では輪の上に寄せた点）。当たらなければ null。 */
  pick(raycaster: THREE.Raycaster): { handle: ZebraHandle; point: THREE.Vector3 } | null {
    if (!this.group.visible) return null;
    this.group.updateMatrixWorld(true);
    let best: { handle: ZebraHandle; point: THREE.Vector3; distance: number } | null = null;
    for (const part of this.parts) {
      if (part.handle.kind === 'move' && !this.arrows.visible) continue;
      const hit = raycaster.intersectObject(part.pick, false)[0];
      // 矢印は輪より優先する（中心の近くで重なるため、少しだけ手前とみなす）。
      const d = hit ? hit.distance - (part.handle.kind === 'move' ? this.group.scale.x * 0.2 : 0) : Infinity;
      if (hit && (!best || d < best.distance)) best = { handle: part.handle, point: hit.point.clone(), distance: d };
    }
    if (!best) return null;
    if (best.handle.kind === 'rotate') {
      // 輪の上の点にする（軸の向きの成分を除いて、半径にそろえる）。
      const axis = new THREE.Vector3(best.handle.axis === 0 ? 1 : 0, best.handle.axis === 1 ? 1 : 0, best.handle.axis === 2 ? 1 : 0).applyQuaternion(
        this.group.quaternion
      );
      const r = best.point.sub(this.group.position);
      r.addScaledVector(axis, -r.dot(axis));
      if (r.lengthSq() > 0) r.setLength(this.group.scale.x);
      best.point = r.add(this.group.position);
    }
    return { handle: best.handle, point: best.point };
  }

  /** マウスを乗せている・つかんでいるつまみを目立たせる（null で戻す）。変わったら true。 */
  setActive(handle: ZebraHandle | null): boolean {
    const same = handle && this.active ? handle.kind === this.active.kind && handle.axis === this.active.axis : handle === this.active;
    if (same) return false;
    this.active = handle;
    for (const part of this.parts) {
      const on = !!handle && part.handle.kind === handle.kind && part.handle.axis === handle.axis;
      for (const v of part.visuals) (v.material as THREE.MeshBasicMaterial).color.setHex(on ? ACTIVE_COLOR : AXIS_COLORS[part.handle.axis]);
    }
    return true;
  }

  dispose(): void {
    this.group.traverse((o) => {
      if (o instanceof THREE.Mesh) {
        o.geometry.dispose();
        (o.material as THREE.Material).dispose();
      }
    });
  }
}

/** 艶のキーライトの玉の半径（画面のピクセル）と、つかめる範囲の半径。 */
const GLOSS_BALL_PIXELS = 9;
const GLOSS_PICK_PIXELS = 16;
const GLOSS_COLOR = 0xffd166;
/** 外周の円の半径（3D 表示の短い方の辺に対する割合）。画面の上で一定の大きさにする。 */
export const GLOSS_ORBIT_SCREEN_RATIO = 0.35;
/**
 * 拡散光のつまみの縦線の位置（外周の円の半径に対する割合）。円の右横（中心から X 方向に GLOSS_DIFFUSE_X）に、
 * 縦に -GLOSS_DIFFUSE_HALF〜+GLOSS_DIFFUSE_HALF の長さで描く。下端 = 拡散光 0、上端 = 1。
 */
export const GLOSS_DIFFUSE_X = 1.2;
export const GLOSS_DIFFUSE_HALF = 0.8;
const GLOSS_DIFFUSE_COLOR = 0x9ad0ff;

/** 拡散光（0〜1）を、縦線の上の高さ（外周の円の半径に対する割合）にする。 */
export function glossDiffuseToY(diffuse: number): number {
  return -GLOSS_DIFFUSE_HALF + 2 * GLOSS_DIFFUSE_HALF * Math.min(1, Math.max(0, diffuse));
}

/** 縦線の上の高さ（外周の円の半径に対する割合）を、拡散光（0〜1）にする（縦線の外は端の値）。 */
export function glossYToDiffuse(y: number): number {
  return Math.min(1, Math.max(0, (y + GLOSS_DIFFUSE_HALF) / (2 * GLOSS_DIFFUSE_HALF)));
}

/** 艶の光源のギズモのつまみ（light = 光源の玉、diffuse = 拡散光の縦線のつまみ）。 */
export type GlossHandle = 'light' | 'diffuse';

/**
 * 艶のキーライト（視点に固定）を 3D ビュー上に描き、ドラッグで動かすギズモ（CadScene から使う）。
 * 画面の中央に、光源が動ける球を正面から見た外周の円（大きさは一定）を描き、キーライトの向きに球の半径だけ離れた点に光源の玉を描く。
 * 画面の上では、玉の中心からの向きが回転（glossLightDeg）、中心からの距離が視線からの傾き（glossLightTiltDeg。sin で円の半径に対応）になる
 * （トラックボールと同じ。中央 = 正面から当てる、外周に近いほど横から当てる）。玉をドラッグすると両方が変わる。
 * 円の右横の縦線のつまみ（向きとは別）を上下にドラッグすると、拡散光の強さ（glossDiffuse。下 = 0、上 = 1）が変わる。
 */
export class GlossLightGizmo {
  readonly group = new THREE.Group();
  private readonly orbit: THREE.LineLoop;
  private readonly ball: THREE.Mesh;
  private readonly pickBall: THREE.Mesh;
  private readonly diffTrack: THREE.Line;
  private readonly diffKnob: THREE.Mesh;
  private readonly diffPick: THREE.Mesh;
  private active: GlossHandle | null = null;

  constructor() {
    const pts: THREE.Vector3[] = [];
    for (let i = 0; i < 128; i++) {
      const a = (i / 128) * Math.PI * 2;
      pts.push(new THREE.Vector3(Math.cos(a), Math.sin(a), 0));
    }
    this.orbit = new THREE.LineLoop(
      new THREE.BufferGeometry().setFromPoints(pts),
      new THREE.LineBasicMaterial({ color: 0xffffff, depthTest: false, depthWrite: false, transparent: true, opacity: 0.75 })
    );
    this.ball = new THREE.Mesh(
      new THREE.SphereGeometry(1, 24, 12),
      new THREE.MeshBasicMaterial({ color: GLOSS_COLOR, depthTest: false, depthWrite: false, transparent: true })
    );
    this.pickBall = new THREE.Mesh(new THREE.SphereGeometry(1, 8, 6), new THREE.MeshBasicMaterial({ visible: false }));
    // 拡散光の縦線（外周の円の半径を 1 とした長さ。update で円と同じ大きさにする）とつまみ。
    this.diffTrack = new THREE.Line(
      new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(GLOSS_DIFFUSE_X, -GLOSS_DIFFUSE_HALF, 0), new THREE.Vector3(GLOSS_DIFFUSE_X, GLOSS_DIFFUSE_HALF, 0)]),
      new THREE.LineBasicMaterial({ color: 0xffffff, depthTest: false, depthWrite: false, transparent: true, opacity: 0.75 })
    );
    this.diffKnob = new THREE.Mesh(
      new THREE.SphereGeometry(1, 24, 12),
      new THREE.MeshBasicMaterial({ color: GLOSS_DIFFUSE_COLOR, depthTest: false, depthWrite: false, transparent: true })
    );
    this.diffPick = new THREE.Mesh(new THREE.SphereGeometry(1, 8, 6), new THREE.MeshBasicMaterial({ visible: false }));
    this.group.add(this.orbit, this.ball, this.pickBall, this.diffTrack, this.diffKnob, this.diffPick);
    this.group.traverse((o) => {
      o.renderOrder = 6;
      o.frustumCulled = false;
    });
    this.group.visible = false;
  }

  /**
   * 位置を合わせる。center = 画面の中央の点（ワールド）、camQ = カメラの姿勢、lightView = キーライトの向き（カメラの座標。単位ベクトル）、
   * radius = 球の半径（ワールド）、worldPerPixel = 画面の 1 ピクセルのワールドの長さ、diffuse = 拡散光の強さ（0〜1）。
   */
  update(center: THREE.Vector3, camQ: THREE.Quaternion, lightView: THREE.Vector3, radius: number, worldPerPixel: number, diffuse: number): void {
    // 外周の円: 画面の中央に、半径 radius で画面に平行に描く（傾きによらず同じ大きさ）。
    this.orbit.position.copy(center);
    this.orbit.quaternion.copy(camQ);
    this.orbit.scale.setScalar(radius);
    const pos = lightView.clone().multiplyScalar(radius).applyQuaternion(camQ).add(center);
    this.ball.position.copy(pos);
    this.ball.scale.setScalar(GLOSS_BALL_PIXELS * worldPerPixel * (this.active === 'light' ? 1.3 : 1));
    this.pickBall.position.copy(pos);
    this.pickBall.scale.setScalar(GLOSS_PICK_PIXELS * worldPerPixel);
    // 拡散光の縦線は円の右横に、画面に平行に描く。
    this.diffTrack.position.copy(center);
    this.diffTrack.quaternion.copy(camQ);
    this.diffTrack.scale.setScalar(radius);
    const knob = new THREE.Vector3(GLOSS_DIFFUSE_X * radius, glossDiffuseToY(diffuse) * radius, 0).applyQuaternion(camQ).add(center);
    this.diffKnob.position.copy(knob);
    this.diffKnob.scale.setScalar(GLOSS_BALL_PIXELS * worldPerPixel * (this.active === 'diffuse' ? 1.3 : 1));
    this.diffPick.position.copy(knob);
    this.diffPick.scale.setScalar(GLOSS_PICK_PIXELS * worldPerPixel);
  }

  /** 光線が当たるつまみ（光源の玉を優先）。当たらなければ null。 */
  pick(raycaster: THREE.Raycaster): GlossHandle | null {
    if (!this.group.visible) return null;
    this.group.updateMatrixWorld(true);
    if (raycaster.intersectObject(this.pickBall, false).length > 0) return 'light';
    if (raycaster.intersectObject(this.diffPick, false).length > 0) return 'diffuse';
    return null;
  }

  /** マウスを乗せている・つかんでいるつまみを目立たせる。変わったら true。 */
  setActive(handle: GlossHandle | null): boolean {
    if (handle === this.active) return false;
    this.active = handle;
    (this.ball.material as THREE.MeshBasicMaterial).color.setHex(handle === 'light' ? ACTIVE_COLOR : GLOSS_COLOR);
    (this.diffKnob.material as THREE.MeshBasicMaterial).color.setHex(handle === 'diffuse' ? ACTIVE_COLOR : GLOSS_DIFFUSE_COLOR);
    return true;
  }

  dispose(): void {
    for (const l of [this.orbit, this.diffTrack]) {
      l.geometry.dispose();
      (l.material as THREE.Material).dispose();
    }
    for (const m of [this.ball, this.pickBall, this.diffKnob, this.diffPick]) {
      m.geometry.dispose();
      (m.material as THREE.Material).dispose();
    }
  }
}
