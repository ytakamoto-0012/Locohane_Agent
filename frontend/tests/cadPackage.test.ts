/**
 * ブラウザへ送るパッケージ（src/cad/viewer_package.py の write_package）を parseCadPackage（cadData.ts）で読めるかのテスト。
 *   pytest tests/test_cad_package_node.py
 * pytest がパッケージ（縮めない版 1・縮めた版 2）と、Python の read_package で読み戻した期待値（バイト列は base64）を
 * 環境変数 CAD_PACKAGE_DIR のフォルダに書いてから呼ぶ（Node 22.6 以降）。
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { parseCadPackage } from '../src/components/cad/cadData.ts';

const dir = process.env.CAD_PACKAGE_DIR ?? '';

/** パッケージのバイト列（Uint8Array）を base64 にして、Python の read_package と同じ形にそろえる。 */
function normalize(value: unknown): unknown {
  if (value instanceof Uint8Array) return Buffer.from(value.buffer, value.byteOffset, value.byteLength).toString('base64');
  if (Array.isArray(value)) return value.map(normalize);
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, normalize(v)]));
  return value;
}

function load(name: string): ArrayBuffer {
  const raw = readFileSync(join(dir, name));
  return raw.buffer.slice(raw.byteOffset, raw.byteOffset + raw.byteLength) as ArrayBuffer;
}

for (const name of ['plain.lcvd', 'compressed.lcvd']) {
  test(`parseCadPackage reads ${name} like read_package`, { skip: !dir }, async () => {
    const expected = JSON.parse(readFileSync(join(dir, 'expected.json'), 'utf-8'));
    const data = await parseCadPackage(load(name));
    assert.deepEqual(normalize(data), expected);
  });
}

test('the compressed package really has deflated blobs', { skip: !dir }, () => {
  const buffer = load('compressed.lcvd');
  assert.equal(new DataView(buffer).getUint32(4, true), 2);
});

test('a broken package is rejected', async () => {
  await assert.rejects(parseCadPackage(new TextEncoder().encode('{}').buffer as ArrayBuffer), /not a 3D viewer package/);
});
