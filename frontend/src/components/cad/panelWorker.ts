/**
 * 3 点ゲージ・砥石の計算を行う Web Worker（panelInspection.ts の関数を画面の処理と別のスレッドで動かす）。
 * panelCompute.ts が複数立ち上げ、モデルごと・解析点の区切りごとに仕事を割り振る。
 *
 * メッセージ（すべて {id, op, ...}。返事は {id, result} か {id, error}）:
 * - load: 形（三角形・法線・面ごとの範囲）を読み、索引を作って key で覚える（同じ key は作り直さない）。
 * - prepare: 1 つのモデルを測る条件を job の番号で覚え、解析点を選ぶ。解析点の数と間隔を返す。
 * - run: 解析点の [start, end) の値を返す。
 * - finish: 全解析点の値からすべての頂点の値を補って返し、条件を忘れる。
 * - drop: 条件を忘れる（キャンセル）。forget: keep に無い形を忘れる。
 */

import {
  SurfaceSampler,
  autoSpacing,
  faceMask,
  interpolate,
  makeContext,
  modelAxes,
  pickPoints,
  valueAt,
  type Matrix4Rows,
  type PanelCheckSettings,
  type PanelContext
} from './panelInspection';

interface Job {
  ctx: PanelContext;
  picked: Int32Array;
  spacing: number;
  mask: Uint8Array | null;
  crisp: boolean;
}

const samplers = new Map<string, SurfaceSampler>();
const jobs = new Map<number, Job>();

type Msg =
  | { id: number; op: 'load'; key: string; positions: Float32Array; indices: Uint32Array; normals: Float32Array | null; faceRanges: [number, number][] | null }
  | {
      id: number;
      op: 'prepare';
      job: number;
      model: string;
      base: string | null;
      isBase: boolean;
      settings: PanelCheckSettings;
      axesRows: number[][] | null;
      toBase: Matrix4Rows | null;
      field: Float32Array | null;
      regionFaces: number[] | null;
    }
  | { id: number; op: 'run'; job: number; start: number; end: number }
  | { id: number; op: 'finish'; job: number; pointValues: Float64Array }
  | { id: number; op: 'drop'; job: number }
  | { id: number; op: 'forget'; keep: string[] };

function handle(m: Msg): { result: unknown; transfer?: Transferable[] } {
  switch (m.op) {
    case 'load': {
      if (!samplers.has(m.key)) samplers.set(m.key, new SurfaceSampler({ positions: m.positions, indices: m.indices, normals: m.normals, faceRanges: m.faceRanges }));
      return { result: true };
    }
    case 'prepare': {
      const sm = samplers.get(m.model);
      if (!sm) throw new Error(`model ${m.model} is not loaded`);
      const base = m.base ? (samplers.get(m.base) ?? null) : null;
      if (m.base && !base) throw new Error(`model ${m.base} is not loaded`);
      const axes = modelAxes(m.axesRows, m.settings);
      if (!axes) throw new Error('no direction');
      const faces = m.regionFaces ? new Set(m.regionFaces) : null;
      let mask: Uint8Array | null = null;
      let area = sm.area;
      if (faces) {
        // ① は選んだ面の頂点だけ、②③④ は ① の対応する点が選んだ面にある点だけ（面積は ① の選んだ面で見積もる）。
        const ref = m.isBase ? sm : base;
        if (ref) {
          const fm = faceMask(ref, faces);
          area = fm.area;
          if (m.isBase) mask = fm.vertices;
        }
      }
      const spacing = autoSpacing(m.settings.length, area, sm.edge);
      const ctx = makeContext(sm, m.settings, axes, m.isBase ? null : base, m.isBase ? null : m.toBase, m.field, m.isBase ? null : faces);
      const picked = pickPoints(sm, spacing, mask);
      jobs.set(m.job, { ctx, picked, spacing, mask, crisp: !!faces });
      return { result: { count: picked.length, spacing } };
    }
    case 'run': {
      const job = jobs.get(m.job);
      if (!job) throw new Error(`job ${m.job} is not prepared`);
      const out = new Float64Array(Math.max(0, m.end - m.start));
      for (let k = m.start; k < m.end; k++) out[k - m.start] = valueAt(job.ctx, job.picked[k]);
      return { result: out, transfer: [out.buffer] };
    }
    case 'finish': {
      const job = jobs.get(m.job);
      if (!job) throw new Error(`job ${m.job} is not prepared`);
      jobs.delete(m.job);
      const values = interpolate(job.ctx.sm, job.picked, m.pointValues, job.spacing, job.mask, job.crisp);
      return { result: values, transfer: [values.buffer] };
    }
    case 'drop':
      jobs.delete(m.job);
      return { result: true };
    case 'forget':
      for (const k of [...samplers.keys()]) if (!m.keep.includes(k)) samplers.delete(k);
      return { result: true };
  }
}

self.onmessage = (e: MessageEvent<Msg>) => {
  const m = e.data;
  try {
    const { result, transfer } = handle(m);
    (self as unknown as Worker).postMessage({ id: m.id, result }, transfer ?? []);
  } catch (err) {
    (self as unknown as Worker).postMessage({ id: m.id, error: err instanceof Error ? err.message : String(err) });
  }
};
