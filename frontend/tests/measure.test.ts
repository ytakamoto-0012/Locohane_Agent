/**
 * 3D ビューアの測定（measure.ts）のテスト。
 *   node --test tests/measure.test.ts（Node 22.6 以降）
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { measurePlanes, type MeasurePick, type Vec3 } from '../src/components/cad/measure.ts';

const pick = (point: Vec3, id: number, model?: number): MeasurePick => ({ point, item: { kind: 'face', id, ...(model ? { model } : {}) }, exact: true });
const plane = (z: number) => ({ id: 0, kind: 'face', geomType: 'PLANE', normal: [0, 0, 1], center: [0, 0, z] }) as never;

test('faces of two compared models with the same number are different faces', () => {
  const out = measurePlanes(plane(0), plane(5), pick([0, 0, 0], 3), pick([0, 0, 5], 3, 1));
  assert.ok(!('error' in out), JSON.stringify(out));
});

test('the same face picked twice is refused', () => {
  assert.deepEqual(measurePlanes(plane(0), plane(0), pick([0, 0, 0], 3), pick([1, 0, 0], 3)), { error: 'samePick' });
});
