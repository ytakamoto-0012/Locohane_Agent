/**
 * 3D ビューアの状態（視点・解析の表示とその設定・画面分割・比較モデルの見せ方・位置合わせ等）を、モデルごとにブラウザに覚えておき、
 * 同じモデルをもう一度開いたときに戻す（誤って閉じても設定し直さずに済むように）。
 *
 * 置き場はブラウザの localStorage（このパソコンのこのブラウザだけ。サーバーには送らない）。キーは ① のファイルと
 * 比較モデル（②③④）のファイルの組。CadQuery のコードから作った形（ファイルが無い）は覚えない。
 * 覚える数は MAX_ENTRIES まで（使った時刻の古いものから消す）。
 *
 * 選択・色の変更・隠した要素は戻さない（確定すると AI への答えに入るので、前の操作が知らないうちに送られないように）。
 * データム・位置合わせ・範囲の面など形の要素を指すものは、形の要約（shape）が同じときだけ戻す。
 */

import type { CadData } from './cadData';
import type { CadCameraState } from './savedViews';

const PREFIX = 'locohane.cadViewer.state.';
const INDEX = 'locohane.cadViewer.index';
/** 拡大表示か縮小表示か（全モデル共通。最後に使った大きさ）。 */
const EXPANDED = 'locohane.cadViewer.expanded';
const MAX_ENTRIES = 40;
const VERSION = 1;

export interface ViewerMemory {
  version: number;
  savedAt: number;
  /** 形の要約（大きさ・要素の数）。形の要素を指すもの（データム・位置合わせ）はこれが同じときだけ戻す。 */
  shape: string;
  camera?: CadCameraState | null;
  /** 画面の状態（CadViewerBar.tsx の項目名のまま）。 */
  ui: Record<string, unknown>;
  /** 位置合わせ（比較モデルの位置 → そのモデル → ① の 4×4 と記録）。開いたときの位置と同じなら無し。 */
  alignment?: { transforms: Record<string, number[][]>; alignments: Record<string, unknown> } | null;
}

/** モデルの組のキー（① のファイルが無ければ null）。 */
export function viewerMemoryKey(data: CadData): string | null {
  const path = data.source?.kind === 'file' || data.source?.path ? data.source?.path : null;
  if (!path) return null;
  const others = (data.comparisons ?? []).map((c) => c.inputPath || c.source?.path || '');
  return [path, ...others].join('\n');
}

/** 形の要約（大きさ・要素の数）。 */
export function shapeSignature(data: CadData): string {
  const r = (v: number) => Number(v.toPrecision(6));
  const parts = [
    ...(data.bbox?.min ?? []).map(r),
    ...(data.bbox?.max ?? []).map(r),
    data.faces?.length ?? 0,
    data.edgeList?.length ?? 0,
    data.vertexList?.length ?? 0,
    ...(data.comparisons ?? []).map((c) => `${c.faces?.length ?? 0}/${(c.bbox?.max ?? []).map(r).join(',')}`)
  ];
  return parts.join('|');
}

function hash(text: string): string {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return (h >>> 0).toString(36);
}

function storage(): Storage | null {
  try {
    return typeof localStorage !== 'undefined' ? localStorage : null;
  } catch {
    return null;
  }
}

export function loadViewerMemory(key: string | null): ViewerMemory | null {
  const st = storage();
  if (!key || !st) return null;
  try {
    const raw = st.getItem(PREFIX + hash(key));
    if (!raw) return null;
    const m = JSON.parse(raw) as ViewerMemory & { key?: string };
    if (!m || m.version !== VERSION || m.key !== key || typeof m.ui !== 'object' || !m.ui) return null;
    return m;
  } catch {
    return null;
  }
}

export function saveViewerMemory(key: string | null, memory: Omit<ViewerMemory, 'version' | 'savedAt'>): void {
  const st = storage();
  if (!key || !st) return;
  const id = hash(key);
  try {
    st.setItem(PREFIX + id, JSON.stringify({ ...memory, version: VERSION, savedAt: Date.now(), key }));
    // 使った順の一覧を更新し、多すぎる分を古いものから消す。
    let index: string[] = [];
    try {
      const parsed = JSON.parse(st.getItem(INDEX) ?? '[]');
      if (Array.isArray(parsed)) index = parsed.filter((x): x is string => typeof x === 'string');
    } catch {
      index = [];
    }
    index = [id, ...index.filter((x) => x !== id)];
    for (const old of index.slice(MAX_ENTRIES)) st.removeItem(PREFIX + old);
    st.setItem(INDEX, JSON.stringify(index.slice(0, MAX_ENTRIES)));
  } catch {
    // 容量が足りない等。覚えられなくても動きは変わらない。
  }
}

/** 最後に使った大きさ（true: 拡大表示）。覚えが無ければ拡大表示。 */
export function loadExpanded(): boolean {
  try {
    return storage()?.getItem(EXPANDED) !== '0';
  } catch {
    return true;
  }
}

export function saveExpanded(expanded: boolean): void {
  try {
    storage()?.setItem(EXPANDED, expanded ? '1' : '0');
  } catch {
    // 覚えられなくても動きは変わらない。
  }
}

/** 保存した値が今の値と同じ型なら保存した値、違えば今の値（壊れた・古い形式の値を使わない）。 */
export function sameKind<T>(saved: unknown, current: T): T {
  if (saved === undefined || saved === null) return current;
  if (Array.isArray(current)) return (Array.isArray(saved) ? saved : current) as T;
  if (current !== null && typeof current === 'object') return (saved && typeof saved === 'object' && !Array.isArray(saved) ? { ...current, ...(saved as object) } : current) as T;
  if (typeof current === 'number') return (typeof saved === 'number' && Number.isFinite(saved) ? saved : current) as T;
  return (typeof saved === typeof current ? saved : current) as T;
}
