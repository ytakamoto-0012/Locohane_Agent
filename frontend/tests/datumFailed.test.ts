/**
 * 位置合わせで拘束できなかったデータムの判定（cadData.ts の datumFailed。ピン・クランプを赤にする条件）のテスト。
 *   node --test tests/datumFailed.test.ts（Node 22.6 以降）
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { datumFailed } from '../src/components/cad/cadData.ts';

test('a hole fails when no matching hole was found or the offset exceeds the clearance by more than the tolerance', () => {
  assert.equal(datumFailed({ type: 'hole', found: false }, 0.1), true);
  assert.equal(datumFailed({ type: 'hole', found: true, offset: 0.1, clearance: 0.1 }, 0.1), false);
  assert.equal(datumFailed({ type: 'hole', found: true, offset: 0.19, clearance: 0.1 }, 0.1), false);
  assert.equal(datumFailed({ type: 'hole', found: true, offset: 0.25, clearance: 0.1 }, 0.1), true);
  // 結果が古い版（found・offset が無い）なら赤にしない。
  assert.equal(datumFailed({ type: 'hole' }, 0.1), false);
});

test('a clamp fails when its pad floats or sinks beyond the tolerance', () => {
  assert.equal(datumFailed({ type: 'point', mean: 0.02 }, 0.1), false);
  assert.equal(datumFailed({ type: 'point', mean: -0.3 }, 0.1), true);
  assert.equal(datumFailed({ type: 'point', mean: 0.3 }, 0.1), true);
  assert.equal(datumFailed({ type: 'point' }, 0.1), false);
});
