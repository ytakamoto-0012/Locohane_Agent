/**
 * 会話の木の更新（src/chat/messages.ts）の回帰テスト。
 *   node --test frontend/tests/chatMessages.test.ts
 * （Node 22.6 以降。tests/test_frontend_chat_messages_node.py が pytest から呼ぶ）
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { addMessage, applyToken, deleteMessage, updateMessage } from '../src/chat/messages.ts';

const step = (id: string, parentId?: string, output = ''): any => ({ id, parentId, output, name: id, type: 'run', createdAt: 0 });
const tree = () => [step('a'), step('b'), step('c', 'b'), step('d', 'c')].reduce<any[]>(addMessage, []);

test('親の下に入れ子で足す', () => {
  const t = tree();
  assert.deepEqual(t.map((m) => m.id), ['a', 'b']);
  assert.equal(t[1].steps[0].steps[0].id, 'd');
});

test('同じ id は足さずに上書きし、子は残す', () => {
  const t = addMessage(tree(), step('c', 'b', 'new'));
  assert.equal(t[1].steps.length, 1);
  assert.equal(t[1].steps[0].output, 'new');
  assert.equal(t[1].steps[0].steps[0].id, 'd');
});

test('親が見つからないもの・知らない id の更新は、一覧を変えない', () => {
  const t = tree();
  assert.equal(addMessage(t, step('x', 'none')), t);
  assert.equal(updateMessage(t, step('none')), t);
  assert.equal(deleteMessage(t, 'none'), t);
  assert.equal(applyToken(t, { id: 'none', token: 'x', isSequence: false, isInput: false }), t);
});

test('変わったものと、その親だけが新しいオブジェクトになる', () => {
  const t = tree();
  const u = applyToken(applyToken(t, { id: 'd', token: 'あ', isSequence: false, isInput: false }), {
    id: 'd', token: 'い', isSequence: false, isInput: false
  });
  assert.equal(u[1].steps![0].steps![0].output, 'あい');
  assert.equal(u[0], t[0]);
  assert.notEqual(u[1], t[1]);
  assert.equal(t[1].steps[0].steps[0].output, '');
});

test('置き換えの指定と、入力への追記', () => {
  let t = addMessage([], step('a', undefined, 'old'));
  t = applyToken(t, { id: 'a', token: 'new', isSequence: true, isInput: false });
  t = applyToken(t, { id: 'a', token: 'in', isSequence: false, isInput: true });
  assert.equal(t[0].output, 'new');
  assert.equal(t[0].input, 'in');
});

test('入れ子の中のものを消す', () => {
  const t = deleteMessage(tree(), 'c');
  assert.deepEqual(t[1].steps, []);
  assert.deepEqual(deleteMessage(t, 'a').map((m) => m.id), ['b']);
});
