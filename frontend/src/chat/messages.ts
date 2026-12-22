import type { IStep } from './types';

// 会話は、Step（ツール呼び出しなど）を steps に入れ子で持つ木。変わったところと、その親だけを新しいオブジェクトに
// する（描画側は、同じオブジェクトなら計算をやり直さない）。

/** id の Step を update の結果に置き換える。見つからなければ、渡された一覧をそのまま返す。 */
function updateStep(steps: IStep[], id: string, update: (step: IStep) => IStep): IStep[] {
  // 変わるのは、ほとんどが最後のほう
  for (let i = steps.length - 1; i >= 0; i--) {
    const step = steps[i];
    let next = step;
    if (step.id === id) {
      next = update(step);
    } else if (step.steps?.length) {
      const children = updateStep(step.steps, id, update);
      if (children === step.steps) continue;
      next = { ...step, steps: children };
    } else {
      continue;
    }
    const copy = steps.slice();
    copy[i] = next;
    return copy;
  }
  return steps;
}

/** 同じ id があれば上書きし、無ければ親の下（親の指定が無ければ一番外）に足す。指定された親が無ければ捨てる。 */
export function addMessage(messages: IStep[], message: IStep): IStep[] {
  const updated = updateMessage(messages, message);
  if (updated !== messages) return updated;
  if (!message.parentId) return [...messages, message];
  return updateStep(messages, message.parentId, (parent) => ({ ...parent, steps: [...(parent.steps ?? []), message] }));
}

export function updateMessage(messages: IStep[], message: IStep): IStep[] {
  return updateStep(messages, message.id, (current) => ({ ...current, ...message }));
}

export function deleteMessage(messages: IStep[], id: string): IStep[] {
  const kept = messages.filter((message) => message.id !== id);
  if (kept.length !== messages.length) return kept;
  for (let i = messages.length - 1; i >= 0; i--) {
    const children = messages[i].steps;
    if (!children?.length) continue;
    const next = deleteMessage(children, id);
    if (next === children) continue;
    const copy = messages.slice();
    copy[i] = { ...messages[i], steps: next };
    return copy;
  }
  return messages;
}

export interface StreamToken {
  id: string;
  token: string;
  /** 追記ではなく置き換える */
  isSequence: boolean;
  isInput: boolean;
}

export function applyToken(messages: IStep[], { id, token, isSequence, isInput }: StreamToken): IStep[] {
  const key = isInput ? 'input' : 'output';
  return updateStep(messages, id, (step) => ({ ...step, [key]: isSequence ? token : (step[key] ?? '') + token }));
}
