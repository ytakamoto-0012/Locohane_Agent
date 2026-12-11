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
/** 軌跡の円の半径（モデルの半径に対する割合）。光源は中心からこの距離に描く。 */
export const GLOSS_ORBIT_RATIO = 1.25;

/**
 * 艶のキーライト（視点に固定）を 3D ビュー上に描き、ドラッグで回すギズモ（CadScene から使う）。
 * モデルの中心から、キーライトの向きに軌跡の半径だけ離れた点に光源の玉を描き、画面の中心を通る視線の軸の周りの
 * 円（光源が動ける軌跡）を重ねる。玉をドラッグすると、軌跡に沿って回る（手前への傾き = 距離は変えない）。
 */
export class GlossLightGizmo {
  readonly group = new THREE.Group();
  private readonly orbit: THREE.LineLoop;
  private readonly ball: THREE.Mesh;
  private readonly pickBall: THREE.Mesh;
  private active = false;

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
    this.group.add(this.orbit, this.ball, this.pickBall);
    this.group.traverse((o) => {
      o.renderOrder = 6;
      o.frustumCulled = false;
    });
    this.group.visible = false;
  }

  /**
   * 位置を合わせる。center = モデルの中心、camQ = カメラの姿勢、lightView = キーライトの向き（カメラの座標。単位ベクトル）、
   * radius = 中心から光源までの距離（ワールド）、worldPerPixel = 画面の 1 ピクセルのワールドの長さ。
   */
  update(center: THREE.Vector3, camQ: THREE.Quaternion, lightView: THREE.Vector3, radius: number, worldPerPixel: number): void {
    const rxy = Math.hypot(lightView.x, lightView.y);
    // 軌跡の円: 視線の軸の上、中心から手前へ radius × z の点を中心に、半径 radius × rxy で画面に平行に描く。
    this.orbit.position.set(0, 0, radius * lightView.z).applyQuaternion(camQ).add(center);
    this.orbit.quaternion.copy(camQ);
    this.orbit.scale.setScalar(radius * rxy);
    const pos = lightView.clone().multiplyScalar(radius).applyQuaternion(camQ).add(center);
    this.ball.position.copy(pos);
    this.ball.scale.setScalar(GLOSS_BALL_PIXELS * worldPerPixel * (this.active ? 1.3 : 1));
    this.pickBall.position.copy(pos);
    this.pickBall.scale.setScalar(GLOSS_PICK_PIXELS * worldPerPixel);
  }

  /** 光線が光源の玉に当たるか。 */
  pick(raycaster: THREE.Raycaster): boolean {
    if (!this.group.visible) return false;
    this.group.updateMatrixWorld(true);
    return raycaster.intersectObject(this.pickBall, false).length > 0;
  }

  /** マウスを乗せている・つかんでいるときに目立たせる。変わったら true。 */
  setActive(on: boolean): boolean {
    if (on === this.active) return false;
    this.active = on;
    (this.ball.material as THREE.MeshBasicMaterial).color.setHex(on ? ACTIVE_COLOR : GLOSS_COLOR);
    return true;
  }

  dispose(): void {
    this.orbit.geometry.dispose();
    (this.orbit.material as THREE.Material).dispose();
    for (const m of [this.ball, this.pickBall]) {
      m.geometry.dispose();
      (m.material as THREE.Material).dispose();
    }
  }
}
