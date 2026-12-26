/**
 * ビューアを開き直す（別のモデルを開く・モデルの並べ替え・前のモデルへ戻る）ときに、右のパネルの AI とのやり取りを
 * 前のビューアから次のビューアへ渡す。ビューアは要素ごとに作り直されるので、このタブのメモリーに 1 組だけ置き、
 * backend は ID だけを次のビューアの props（ai_carry）へ回す。ページを読み込み直すと消える（やり取りは空から始まる）。
 */
import type { AiLogEntry } from './aiOps';

export interface AiCarry {
  log: AiLogEntry[];
  /** サーバーが要約した先頭の件数（log_base）。 */
  logBase: number;
  /** 今の指示で済んだ周回の数（開き直しても上限を数え直さない）。 */
  round: number;
  /** 今の指示が、メインの AI が任せたもの（viewer_ai_instruction）か。 */
  from?: 'agent';
  /** 任された指示を終えたら、結果をメインの AI へ返すよう確かめるか。 */
  returnResult: boolean;
  /** 開き直したら AI が続ける（AI が開き直したとき。利用者が開き直したときは止める）。 */
  resume: boolean;
  /** 「確認せずに引き継ぐ」。 */
  autoHandoff: boolean;
  /** 拡大表示にしていたか（開き直しても表示の大きさを変えない）。 */
  expanded: boolean;
  /** 表示の状態（視点・解析の設定等）を引き継ぐ、前のモデルの記憶のキー（viewerMemory.ts）。別のモデルなら null。 */
  memoryKey: string | null;
}

let carried: { id: string; value: AiCarry } | null = null;

export function putAiCarry(value: AiCarry): string {
  const id = crypto.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  carried = { id, value };
  return id;
}

export function getAiCarry(id: string | undefined): AiCarry | null {
  return id && carried?.id === id ? carried.value : null;
}
