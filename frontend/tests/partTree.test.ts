/**
 * 3D ビューアの構成ツリーの組み立て（partTree.ts の buildTree）のテスト。
 *   node --test tests/partTree.test.ts（Node 22.6 以降）
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { buildTree, type TreeNode } from '../src/components/cad/partTree.ts';

const part = (id: number, path: string, element = false) => ({ id, kind: 'part' as const, name: path.split('/').pop(), path, ...(element ? { element } : {}) });
const shape = (nodes: TreeNode[]): unknown[] => nodes.map((n) => (n.children.length ? [n.name, shape(n.children)] : n.name));

test('an assembly lists its parts, including copies of the same part', () => {
  const tree = buildTree([part(0, 'Top/A'), part(1, 'Top/Sub/B'), part(2, 'Top/Sub/B')], false);
  assert.deepEqual(shape(tree), [['Top', ['A', ['Sub', ['B', 'B']]]]]);
  assert.deepEqual(tree[0].ids, [0, 1, 2]);
});

test('surfaces are not listed, but the row of their assembly still shows and hides them', () => {
  const tree = buildTree([part(0, 'Top/A'), part(1, 'Top/face', true), part(2, 'Top/Set/S1/f1', true), part(3, 'Top/Set/S2/f2', true)], false);
  assert.deepEqual(shape(tree), [['Top', ['A', 'Set']]]);
  assert.deepEqual(tree[0].ids, [0, 1, 2, 3]);
  assert.deepEqual(tree[0].children[1].ids, [2, 3]);
});

test('a model that is not an assembly has no tree', () => {
  assert.deepEqual(buildTree([part(0, 'Body')], false), []);
  assert.deepEqual(buildTree([part(0, 'f1', true), part(1, 'f2', true)], false), []);
  assert.deepEqual(buildTree([part(0, 'Top/f1', true), part(1, 'Top/f2', true)], false), []);
  assert.deepEqual(buildTree([part(0, 'Body'), part(1, 'f1', true)], false), []);
  assert.deepEqual(buildTree([], false), []);
});

test('DXF layers are always listed', () => {
  assert.deepEqual(shape(buildTree([part(0, 'a/b')], true)), ['b']);
});
