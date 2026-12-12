/**
 * 断面表示（sectionPlane.ts）の切り口の線・クリップ面・ドラッグの移動量のテスト。
 *   node --test tests/sectionPlane.test.ts（Node 22.6 以降）
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as THREE from 'three';
import {
  MAX_SECTION_TILT,
  sectionArrowDistance,
  sectionClipPlane,
  sectionDragDistance,
  sectionNormal,
  sectionOffsetAfterMove,
  sectionRingAngle,
  sectionSegments,
  sectionTiltsOf,
  sectionViewDirection,
  type SectionSettings
} from '../src/components/cad/sectionPlane.ts';

/** 原点を角にした 1 辺 1 の立方体（12 三角形）。 */
function cube(): { positions: Float32Array; indices: Uint32Array } {
  const g = new THREE.BoxGeometry(1, 1, 1).toNonIndexed();
  g.translate(0.5, 0.5, 0.5);
  const positions = g.getAttribute('position').array as Float32Array;
  return { positions, indices: Uint32Array.from({ length: positions.length / 3 }, (_, i) => i) };
}

function settings(over: Partial<SectionSettings>): SectionSettings {
  return { axis: 2, offset: 0.5, flip: false, lines: true, plane: true, ...over };
}

test('the clip plane keeps the side at or below the offset, and the other side when flipped', () => {
  const keep = sectionClipPlane(settings({}));
  assert.ok(keep.distanceToPoint(new THREE.Vector3(0, 0, 0.2)) > 0);
  assert.ok(keep.distanceToPoint(new THREE.Vector3(0, 0, 0.8)) < 0);
  const flipped = sectionClipPlane(settings({ flip: true, axis: 0, offset: 0.3 }));
  assert.ok(flipped.distanceToPoint(new THREE.Vector3(0.8, 0, 0)) > 0);
  assert.ok(flipped.distanceToPoint(new THREE.Vector3(0.1, 0, 0)) < 0);
});

test('section segments of a cube trace its square outline', () => {
  const { positions, indices } = cube();
  const seg = sectionSegments(positions, indices, sectionClipPlane(settings({})));
  let length = 0;
  for (let i = 0; i < seg.length; i += 6) {
    assert.ok(Math.abs(seg[i + 2] - 0.5) < 1e-6 && Math.abs(seg[i + 5] - 0.5) < 1e-6);
    length += Math.hypot(seg[i + 3] - seg[i], seg[i + 4] - seg[i + 1]);
  }
  assert.ok(Math.abs(length - 4) < 1e-6);
  // 三角形の範囲を絞れば、その三角形だけを調べる（範囲外なら線は無い）。
  assert.equal(sectionSegments(positions, indices, sectionClipPlane(settings({ offset: 2 }))).length, 0);
  assert.equal(sectionSegments(positions, indices, sectionClipPlane(settings({})), [[0, 0]]).length, 0);
});

test('dragging moves the plane along its normal to the closest point on the mouse ray', () => {
  const ray = new THREE.Ray(new THREE.Vector3(5, 0, 1.7), new THREE.Vector3(-1, 0, 0));
  const d = sectionDragDistance(ray, new THREE.Vector3(0, 0, 0), new THREE.Vector3(0, 0, 1), 0, 0.01);
  assert.ok(Math.abs(d - 1.7) < 1e-9);
  // 視線が法線と平行なら画面の上下の動きで動かす（上へ動かすと正）。
  const along = new THREE.Ray(new THREE.Vector3(0, 0, 5), new THREE.Vector3(0, 0, -1));
  assert.equal(sectionDragDistance(along, new THREE.Vector3(), new THREE.Vector3(0, 0, 1), -20, 0.01), 0.2);
});

test('tilts rotate the normal and convert back from the normal', () => {
  const s = settings({ tiltU: 20, tiltV: -35 });
  const n = sectionNormal(s);
  assert.ok(Math.abs(n.length() - 1) < 1e-9);
  const back = sectionTiltsOf(2, n);
  assert.ok(Math.abs(back.tiltU - 20) < 0.01 && Math.abs(back.tiltV + 35) < 0.01);
  // 傾きが 0 なら軸の向き。上限を超える傾きは ±MAX_SECTION_TILT に収める。
  assert.ok(sectionNormal(settings({})).distanceTo(new THREE.Vector3(0, 0, 1)) < 1e-12);
  const steep = sectionTiltsOf(2, new THREE.Vector3(1, 0, 0.01).normalize());
  assert.equal(steep.tiltV, MAX_SECTION_TILT);
});

test('a tilted clip plane passes through the pivot on the center line and moves along its normal', () => {
  const center = new THREE.Vector3(1, 2, 0);
  const s = settings({ offset: 0.5, tiltV: 30 });
  const plane = sectionClipPlane(s, center);
  assert.ok(Math.abs(plane.distanceToPoint(new THREE.Vector3(1, 2, 0.5))) < 1e-9);
  // 法線の向きに t 動かした平面は、元の平面から t 離れる。
  const moved = sectionClipPlane({ ...s, offset: sectionOffsetAfterMove(s, 0.2) }, center);
  assert.ok(Math.abs(Math.abs(moved.distanceToPoint(new THREE.Vector3(1, 2, 0.5))) - 0.2) < 1e-9);
});

test('dragging a ring gives the angle turned about its axis', () => {
  const c = new THREE.Vector3();
  const w = new THREE.Vector3(0, 0, 1);
  const down = new THREE.Ray(new THREE.Vector3(1, 0, 5), new THREE.Vector3(0, 0, -1));
  const now = new THREE.Ray(new THREE.Vector3(0, 1, 5), new THREE.Vector3(0, 0, -1));
  assert.ok(Math.abs((sectionRingAngle(down, now, c, w) ?? 0) - Math.PI / 2) < 1e-9);
  // 輪を真横から見ているときは角度を求めない。
  const side = new THREE.Ray(new THREE.Vector3(5, 0, 0), new THREE.Vector3(-1, 0, 0));
  assert.equal(sectionRingAngle(side, side, c, w), null);
});

test('dragging the arrow moves along the arrow as drawn on the screen (same as the zebra light arrows)', () => {
  const q = new THREE.Quaternion(); // 正面（+Z の側）から見る: 画面の右 = +X、上 = +Y
  // +X の矢印を右へ 100 ピクセル（1 ピクセル = 0.01）ドラッグすると +1。
  assert.ok(Math.abs(sectionArrowDistance(new THREE.Vector3(1, 0, 0), q, 100, 0, 0.01) - 1) < 1e-9);
  // +Y の矢印は上へのドラッグ（dy が負）で正。
  assert.ok(Math.abs(sectionArrowDistance(new THREE.Vector3(0, 1, 0), q, 0, -50, 0.01) - 0.5) < 1e-9);
  // 矢印が画面の奥を向いているときは、画面の上下の動きで動かす（上 = 正）。
  assert.ok(Math.abs(sectionArrowDistance(new THREE.Vector3(0, 0, 1), q, 30, -20, 0.01) - 0.2) < 1e-9);
});

test('viewing the section looks at the cut from the removed side', () => {
  const s: SectionSettings = { axis: 2, offset: 0, flip: false, lines: true, plane: true };
  const v = sectionViewDirection(s);
  // flip でなければ Z <= offset を残すので、+Z の側（切り取った側）から見る。上は Y。
  assert.deepEqual(v.dir.toArray().map((x) => Math.round(x)), [0, 0, 1]);
  assert.deepEqual(v.up.toArray().map((x) => Math.round(x)), [0, 1, 0]);
  assert.deepEqual(sectionViewDirection({ ...s, flip: true }).dir.toArray().map((x) => Math.round(x) || 0), [0, 0, -1]);
  // 傾けた平面では、法線の向きから見る（上は法線に垂直）。
  const tilted = sectionViewDirection({ ...s, tiltU: 30 });
  assert.ok(Math.abs(tilted.dir.dot(sectionNormal({ ...s, tiltU: 30 })) - 1) < 1e-9);
  assert.ok(Math.abs(tilted.up.dot(tilted.dir)) < 1e-9);
});
