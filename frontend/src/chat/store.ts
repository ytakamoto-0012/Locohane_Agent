import { useSyncExternalStore } from 'react';

// コンポーネントの外に置く小さな状態。ソケットのイベントなど React の外からも読み書きする。

export interface State<T> {
  get: () => T;
  /** 新しい値、または今の値から新しい値を作る関数を渡す。同じ値なら何もしない。 */
  set: (next: T | ((current: T) => T)) => void;
  subscribe: (listener: () => void) => () => void;
}

// 知らせは次のタスクまで貯めてまとめて出す。応答のストリーミングでは 1 文字ごとにイベントが届き、そのたびに
// 描画すると、描画が追いつかず入力も固まるため。setTimeout は裏のタブで 1 秒に間引かれるので使わない。
const pending = new Set<() => void>();
const channel = new MessageChannel();
channel.port1.onmessage = () => {
  const listeners = [...pending];
  pending.clear();
  listeners.forEach((listener) => listener());
};

export function createState<T>(initial: T): State<T> {
  let value = initial;
  const listeners = new Set<() => void>();
  return {
    get: () => value,
    set: (next) => {
      const updated = typeof next === 'function' ? (next as (current: T) => T)(value) : next;
      if (Object.is(updated, value)) return;
      value = updated;
      if (listeners.size === 0) return;
      if (pending.size === 0) channel.port2.postMessage(null);
      listeners.forEach((listener) => pending.add(listener));
    },
    subscribe: (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
        pending.delete(listener);
      };
    }
  };
}

export function useValue<T>(state: State<T>): T {
  return useSyncExternalStore(state.subscribe, state.get);
}
