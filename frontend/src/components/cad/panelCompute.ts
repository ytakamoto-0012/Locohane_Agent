/**
 * 3 点ゲージ・砥石（と、ならした曲率）の計算を複数の Web Worker（panelWorker.ts）で並列に回す仕組みと、計算結果のキャッシュ。
 *
 * - 並列: Worker をいくつか立ち上げ（CPU の数 − 1、最大 MAX_WORKERS）、測るモデル（① ② ③ ④）ごとに Worker の組を割り当てる。
 *   ② ③ ④ は同時に進み、1 つのモデルの解析点も CHUNK 点ずつ組の中の Worker に配る。Worker は形の索引を覚えておくので、
 *   2 回目からは索引を作り直さない（ビューアを閉じるか解析を閉じると Worker を止めてメモリーを返す）。
 * - キャンセル: 次の区切りを配らずに止める（配った区切りは小さいので、すぐに止まる）。
 * - キャッシュ: 結果を形・位置合わせ・設定・範囲の組で覚える（ブラウザのメモリーと IndexedDB）。同じ組なら計算しない。
 *   IndexedDB に置くので、ビューアを閉じて開き直しても同じモデル・同じ設定なら読み直すだけで出る。
 */

import type { Matrix4Rows, PanelCheckSettings, PanelMeshInput, PanelPatch } from './panelInspection';

/** Worker の数の上限（1 つの Worker が形の索引を持つので、多すぎるとメモリーを使いすぎる）。 */
const MAX_WORKERS = 6;
/** 1 回に Worker へ配る解析点の数（小さいほどキャンセル・進み具合が細かくなる）。 */
const CHUNK = 1500;
/** 計算の中身を変えたら上げる（古いキャッシュを使わないように）。 */
const ALGO_VERSION = 4;

export interface PanelModelMesh extends PanelMeshInput {
  /** 形の識別（中身から作る。同じ形なら同じ値）。 */
  key: string;
}

export interface PanelJobSpec {
  /** 0 = ①、1〜3 = ②③④。 */
  model: number;
  /** ワールドの X・Y・Z のこのモデルでの向き（行ごと。null なら単位行列）。 */
  axesRows: number[][] | null;
  /** このモデル → ① の変換（②③④）。 */
  toBase: Matrix4Rows | null;
  /** このモデルの頂点ごとの ① からの偏差（① の対応点を探す手がかり）。 */
  field: Float32Array | null;
}

export interface PanelResult {
  values: Float32Array;
  points: number;
  spacing: number;
  /** CAD（B-rep）の ① で、大きな三角形を割って値を映す上掛け（panelInspection.ts の buildPatch）。無ければ null。 */
  patch?: PanelPatch | null;
}

/** 結果の大きさ（バイト。キャッシュの上限に使う）。 */
function resultBytes(r: PanelResult): number {
  const p = r.patch;
  return r.values.byteLength + (p ? p.positions.byteLength + p.normals.byteLength + p.indices.byteLength + p.values.byteLength + p.tris.byteLength * 4 : 0);
}

/** IndexedDB に置く上掛け（配列はそのまま入る）。 */
type StoredPatch = { [K in keyof PanelPatch]: ArrayBuffer };

const PATCH_ARRAYS = { positions: Float32Array, normals: Float32Array, indices: Uint32Array, values: Float32Array, tris: Int32Array, divs: Int32Array, starts: Int32Array, faces: Int32Array } as const;

function storePatch(p: PanelPatch): StoredPatch {
  return Object.fromEntries(Object.keys(PATCH_ARRAYS).map((k) => [k, (p[k as keyof PanelPatch] as ArrayLike<number> & { slice(): { buffer: ArrayBuffer } }).slice().buffer])) as StoredPatch;
}

function loadPatch(p: StoredPatch): PanelPatch {
  return Object.fromEntries(Object.entries(PATCH_ARRAYS).map(([k, T]) => [k, new T(p[k as keyof PanelPatch])])) as unknown as PanelPatch;
}

interface Slot {
  worker: Worker;
  loaded: Set<string>;
  pending: Map<number, { resolve: (v: unknown) => void; reject: (e: Error) => void }>;
}

/** 使う Worker の数（CPU の数 − 1。メモリーの少ない端末は 3 まで）。 */
export function defaultPoolSize(): number {
  const nav = typeof navigator !== 'undefined' ? (navigator as Navigator & { deviceMemory?: number }) : null;
  const hc = nav?.hardwareConcurrency || 4;
  let size = Math.max(1, Math.min(MAX_WORKERS, hc - 1));
  if (nav?.deviceMemory && nav.deviceMemory <= 4) size = Math.min(size, 3);
  return size;
}

function abortError(): DOMException {
  return new DOMException('aborted', 'AbortError');
}

let nextId = 1;

export class PanelComputePool {
  private readonly slots: Slot[] = [];
  private disposed = false;

  constructor(size = defaultPoolSize()) {
    for (let i = 0; i < size; i++) {
      const worker = new Worker(new URL('./panelWorker.ts', import.meta.url), { type: 'module' });
      const slot: Slot = { worker, loaded: new Set(), pending: new Map() };
      worker.onmessage = (e: MessageEvent<{ id: number; result?: unknown; error?: string }>) => {
        const p = slot.pending.get(e.data.id);
        if (!p) return;
        slot.pending.delete(e.data.id);
        if (e.data.error !== undefined) p.reject(new Error(e.data.error));
        else p.resolve(e.data.result);
      };
      worker.onerror = (e) => {
        const err = new Error(e.message || 'worker error');
        for (const p of slot.pending.values()) p.reject(err);
        slot.pending.clear();
      };
      this.slots.push(slot);
    }
  }

  get size(): number {
    return this.slots.length;
  }

  private call<T>(slot: Slot, msg: Record<string, unknown>, transfer: Transferable[] = []): Promise<T> {
    if (this.disposed) return Promise.reject(abortError());
    const id = nextId++;
    return new Promise<T>((resolve, reject) => {
      slot.pending.set(id, { resolve: resolve as (v: unknown) => void, reject });
      slot.worker.postMessage({ ...msg, id }, transfer);
    });
  }

  private async ensureLoaded(slot: Slot, mesh: PanelModelMesh): Promise<void> {
    if (slot.loaded.has(mesh.key)) return;
    slot.loaded.add(mesh.key);
    try {
      await this.call(slot, {
        op: 'load',
        key: mesh.key,
        positions: mesh.positions,
        indices: mesh.indices,
        normals: mesh.normals,
        faceRanges: mesh.faceRanges ?? null,
        brep: !!mesh.brep
      });
    } catch (e) {
      slot.loaded.delete(mesh.key);
      throw e;
    }
  }

  /**
   * jobs のモデルを測る。meshes はモデルの番号（0 = ①）ごとの形。① との差・範囲の絞り込みでは ②③④ の Worker に ① も読ませる。
   * onProgress はモデルごとの進み具合（0〜1）。signal で止めると AbortError で終わる。
   */
  async run(
    meshes: (PanelModelMesh | null)[],
    jobs: PanelJobSpec[],
    settings: PanelCheckSettings,
    regionFaces: number[] | null,
    opts: { signal?: AbortSignal; onProgress?: (model: number, fraction: number) => void } = {}
  ): Promise<Map<number, PanelResult>> {
    const needBase = settings.reference === 'deviation' || !!regionFaces;
    return this.runJobs(
      meshes,
      jobs.map((job) => {
        const mesh = meshes[job.model];
        const base = job.model > 0 && needBase ? meshes[0] : null;
        return {
          model: job.model,
          base,
          prepare: {
            op: 'prepare',
            model: mesh?.key,
            base: base?.key ?? null,
            isBase: job.model === 0,
            settings,
            axesRows: job.axesRows,
            toBase: job.toBase,
            field: base ? job.field : null,
            regionFaces
          }
        };
      }),
      1,
      opts
    );
  }

  /**
   * models のモデルの主曲率を、頂点ごとに半径 radius の 2 次曲面を当てはめて求める（スキャンのノイズ・FEM の節点の凹凸を
   * ならす）。結果の values は k1（頂点の数）の後に k2 を続けた配列。求まらない頂点は NaN。
   */
  async curvature(
    meshes: (PanelModelMesh | null)[],
    models: number[],
    radius: number,
    opts: { signal?: AbortSignal; onProgress?: (model: number, fraction: number) => void } = {}
  ): Promise<Map<number, PanelResult>> {
    return this.runJobs(
      meshes,
      models.map((model) => ({ model, base: null, prepare: { op: 'curvPrepare', model: meshes[model]?.key, radius } })),
      2,
      opts
    );
  }

  /** モデルごとの仕事を Worker の組に分けて回す（stride は解析点 1 つあたりの値の数）。 */
  private async runJobs(
    meshes: (PanelModelMesh | null)[],
    jobs: { model: number; base: PanelModelMesh | null; prepare: Record<string, unknown> }[],
    stride: number,
    opts: { signal?: AbortSignal; onProgress?: (model: number, fraction: number) => void }
  ): Promise<Map<number, PanelResult>> {
    const W = this.slots.length;
    const J = jobs.length;
    // モデルごとの Worker の組（Worker が足りなければ 1 つの Worker が複数のモデルを順に受け持つ）。
    const groups: Slot[][] = jobs.map(() => []);
    if (W >= J) this.slots.forEach((s, i) => groups[i % J].push(s));
    else jobs.forEach((_, j) => groups[j].push(this.slots[j % W]));
    const out = new Map<number, PanelResult>();
    const signal = opts.signal;
    // 止めたらすぐに終える（Worker が準備・1 区切りの計算の途中でも待たない。Worker の後片付けは下の finally が後で行う）。
    let onAbort: (() => void) | null = null;
    const aborted = new Promise<never>((_, reject) => {
      if (signal?.aborted) reject(abortError());
      onAbort = () => reject(abortError());
      signal?.addEventListener('abort', onAbort, { once: true });
    });
    aborted.catch(() => {});
    const work = Promise.all(
      jobs.map(async (job, j) => {
        const mesh = meshes[job.model];
        if (!mesh) return;
        const base = job.base;
        const group = groups[j];
        const jobId = nextId++;
        await Promise.all(group.map(async (s) => {
          await this.ensureLoaded(s, mesh);
          if (base) await this.ensureLoaded(s, base);
        }));
        if (signal?.aborted) throw abortError();
        let finished = false;
        try {
          // prepare も try の中（一部の Worker だけ prepare に成功して失敗したときも、下の finally で条件を捨てる）。
          const prep = await Promise.all(group.map((s) => this.call<{ count: number; spacing: number }>(s, { ...job.prepare, job: jobId })));
          const count = prep[0].count;
          const pointValues = new Float64Array(count * stride);
          let next = 0;
          let done = 0;
          await Promise.all(
            group.map(async (s) => {
              for (;;) {
                if (signal?.aborted) throw abortError();
                if (next >= count) return;
                const start = next;
                const end = Math.min(count, start + CHUNK);
                next = end;
                const part = await this.call<Float64Array>(s, { op: 'run', job: jobId, start, end });
                // 止めた後に届いた結果では進み具合を知らせない（呼ぶ側が「キャンセルしました」を「計算中」に戻さないよう）。
                if (signal?.aborted) throw abortError();
                pointValues.set(part, start * stride);
                done += end - start;
                opts.onProgress?.(job.model, (done / Math.max(1, count)) * 0.95);
              }
            })
          );
          if (signal?.aborted) throw abortError();
          const fin = await this.call<{ values: Float32Array; patch: PanelPatch | null }>(group[0], { op: 'finish', job: jobId, pointValues }, [pointValues.buffer]);
          finished = true;
          opts.onProgress?.(job.model, 1);
          out.set(job.model, { values: fin.values, points: count, spacing: prep[0].spacing, patch: fin.patch });
        } finally {
          // 計算の条件を Worker に残さない（finish した Worker は自分で忘れている）。
          for (const s of finished ? group.slice(1) : group) void this.call(s, { op: 'drop', job: jobId }).catch(() => {});
        }
      })
    );
    work.catch(() => {});
    try {
      await Promise.race([work, aborted]);
    } finally {
      if (onAbort) signal?.removeEventListener('abort', onAbort);
    }
    return out;
  }

  dispose(): void {
    this.disposed = true;
    for (const s of this.slots) {
      s.worker.terminate();
      for (const p of s.pending.values()) p.reject(abortError());
      s.pending.clear();
    }
  }
}

/** 形の中身から作る識別（頂点・三角形の数と、間引いた座標のハッシュ）。 */
export function meshFingerprint(positions: Float32Array, indices: Uint32Array): string {
  let h = 0x811c9dc5;
  const mix = (x: number) => {
    h ^= x;
    h = Math.imul(h, 0x01000193);
  };
  const bits = new Uint32Array(positions.buffer, positions.byteOffset, positions.length);
  const step = Math.max(1, Math.floor(bits.length / 65536));
  for (let i = 0; i < bits.length; i += step) mix(bits[i]);
  const istep = Math.max(1, Math.floor(indices.length / 16384));
  for (let i = 0; i < indices.length; i += istep) mix(indices[i]);
  return `${positions.length}.${indices.length}.${(h >>> 0).toString(36)}`;
}

/** 計算結果に効く設定だけの文字列（キャッシュのキー）。 */
export function settingsKey(s: PanelCheckSettings): string {
  const stone = s.kind === 'stoning';
  return JSON.stringify([
    ALGO_VERSION,
    s.kind,
    s.length,
    stone ? s.width : 0,
    s.direction,
    s.direction === 'line' ? s.lineDirection : null,
    stone ? s.side : '',
    s.reference,
    s.edgeShrink !== false,
    s.smoothRadius && s.smoothRadius > 0 ? s.smoothRadius : 0
  ]);
}

/** 変換の文字列（丸めて。キャッシュのキー）。 */
export function transformKey(M: Matrix4Rows | null): string {
  return M ? M.map((r) => r.map((v) => Number(v.toPrecision(9))).join(',')).join(';') : '';
}

const DB_NAME = 'locohane-cad-panel';
const STORE = 'results';
/** 結果ごとの使った時刻と大きさ（古いものを消すとき、結果の本体を読まずに済むよう分ける）。 */
const META = 'meta';
/** IndexedDB に残す結果の合計の上限（バイト）。超えたら使った時刻の古いものから消す。 */
const DB_MAX_BYTES = 512 * 1024 * 1024;
/** ブラウザのメモリーに残す結果の合計の上限（バイト）。 */
const MEM_MAX_BYTES = 256 * 1024 * 1024;

interface StoredResult {
  key: string;
  values: ArrayBuffer;
  points: number;
  spacing: number;
  patch?: StoredPatch | null;
}

interface StoredMeta {
  key: string;
  at: number;
  bytes: number;
}

function openDb(): Promise<IDBDatabase | null> {
  if (typeof indexedDB === 'undefined') return Promise.resolve(null);
  return new Promise((resolve) => {
    try {
      const req = indexedDB.open(DB_NAME, 1);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(STORE)) db.createObjectStore(STORE, { keyPath: 'key' });
        if (!db.objectStoreNames.contains(META)) db.createObjectStore(META, { keyPath: 'key' });
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => resolve(null);
      req.onblocked = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
}

let dbPromise: Promise<IDBDatabase | null> | null = null;
function db(): Promise<IDBDatabase | null> {
  dbPromise ??= openDb();
  return dbPromise;
}

/** 計算結果のキャッシュ（メモリー + IndexedDB。IndexedDB が使えなければメモリーだけ）。 */
export class PanelResultCache {
  private readonly mem = new Map<string, PanelResult>();
  private memBytes = 0;

  async get(key: string): Promise<PanelResult | null> {
    const hit = this.mem.get(key);
    if (hit) {
      this.mem.delete(key);
      this.mem.set(key, hit);
      return hit;
    }
    const d = await db();
    if (!d) return null;
    const rec = await new Promise<StoredResult | null>((resolve) => {
      try {
        const req = d.transaction(STORE, 'readonly').objectStore(STORE).get(key);
        req.onsuccess = () => resolve((req.result as StoredResult) ?? null);
        req.onerror = () => resolve(null);
      } catch {
        resolve(null);
      }
    });
    if (!rec) return null;
    const result: PanelResult = { values: new Float32Array(rec.values), points: rec.points, spacing: rec.spacing, patch: rec.patch ? loadPatch(rec.patch) : null };
    this.remember(key, result);
    // 使った時刻を更新する（古いものから消すため）。
    void this.touch(d, key, resultBytes(result));
    return result;
  }

  /** すぐに読める（メモリーにある）結果。 */
  peek(key: string): PanelResult | null {
    return this.mem.get(key) ?? null;
  }

  async set(key: string, result: PanelResult): Promise<void> {
    this.remember(key, result);
    await this.store(key, result);
  }

  private remember(key: string, result: PanelResult): void {
    const old = this.mem.get(key);
    if (old) this.memBytes -= resultBytes(old);
    this.mem.delete(key);
    this.mem.set(key, result);
    this.memBytes += resultBytes(result);
    for (const [k, v] of this.mem) {
      if (this.memBytes <= MEM_MAX_BYTES || k === key) break;
      this.mem.delete(k);
      this.memBytes -= resultBytes(v);
    }
  }

  private async store(key: string, result: PanelResult): Promise<void> {
    const d = await db();
    if (!d) return;
    const values = result.values.slice().buffer;
    const rec: StoredResult = { key, values, points: result.points, spacing: result.spacing, patch: result.patch ? storePatch(result.patch) : null };
    await new Promise<void>((resolve) => {
      try {
        const tx = d.transaction([STORE, META], 'readwrite');
        tx.objectStore(STORE).put(rec);
        tx.objectStore(META).put({ key, at: Date.now(), bytes: resultBytes(result) } satisfies StoredMeta);
        tx.oncomplete = () => resolve();
        tx.onerror = () => resolve();
        tx.onabort = () => resolve();
      } catch {
        resolve();
      }
    });
    await this.trim(d);
  }

  private async touch(d: IDBDatabase, key: string, bytes: number): Promise<void> {
    await new Promise<void>((resolve) => {
      try {
        const tx = d.transaction(META, 'readwrite');
        tx.objectStore(META).put({ key, at: Date.now(), bytes } satisfies StoredMeta);
        tx.oncomplete = () => resolve();
        tx.onerror = () => resolve();
        tx.onabort = () => resolve();
      } catch {
        resolve();
      }
    });
  }

  /** 合計が上限を超えたら、使った時刻の古いものから消す。 */
  private async trim(d: IDBDatabase): Promise<void> {
    await new Promise<void>((resolve) => {
      try {
        const tx = d.transaction([STORE, META], 'readwrite');
        const store = tx.objectStore(STORE);
        const meta = tx.objectStore(META);
        const list: StoredMeta[] = [];
        const req = meta.openCursor();
        req.onsuccess = () => {
          const cur = req.result;
          if (cur) {
            const v = cur.value as StoredMeta;
            list.push({ key: v.key, at: v.at, bytes: v.bytes });
            cur.continue();
            return;
          }
          let total = list.reduce((n, x) => n + x.bytes, 0);
          list.sort((a, b) => a.at - b.at);
          for (const x of list) {
            if (total <= DB_MAX_BYTES) break;
            store.delete(x.key);
            meta.delete(x.key);
            total -= x.bytes;
          }
        };
        tx.oncomplete = () => resolve();
        tx.onerror = () => resolve();
        tx.onabort = () => resolve();
      } catch {
        resolve();
      }
    });
  }
}

/** ビューアをまたいで使う 1 つのキャッシュ。 */
export const panelResultCache = new PanelResultCache();
