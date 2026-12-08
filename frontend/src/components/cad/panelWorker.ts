/**
 * 3 点ゲージ・砥石の計算を行う Web Worker（panelInspection.ts の関数を画面の処理と別のスレッドで動かす）。
 * panelCompute.ts が複数立ち上げ、モデルごと・解析点の区切りごとに仕事を割り振る。
 *
 * メッセージ（すべて {id, op, ...}。返事は {id, result} か {id, error}）:
 * - load: 形（三角形・法線・面ごとの範囲）を読み、索引を作って key で覚える（同じ key は作り直さない）。
 * - prepare: 1 つのモデルを測る条件を job の番号で覚え、解析点を選ぶ。解析点の数と間隔を返す。
 * - curvPrepare: 曲率をならして求める仕事（半径 radius の 2 次曲面の当てはめ）を job の番号で覚え、解析点を選ぶ。
 * - run: 解析点の [start, end) の値を返す（曲率は点ごとに k1・k2 の 2 つ）。
 * - finish: 全解析点の値からすべての頂点の値を補って {values, patch} で返し、条件を忘れる（曲率は k1 の後に k2 を続けた配列）。
 *   CAD（B-rep）の ① は、大きな三角形を割った上掛け（buildPatch）の頂点も解析点の後ろに続けて求め、patch に値を入れて返す。
 * - drop: 条件を忘れる（キャンセル）。forget: keep に無い形を忘れる。
 */

import {
  SurfaceSampler,
  autoSpacing,
  buildPatch,
  curvatureSpacing,
  patchSize,
  faceMask,
  interpolate,
  makeContext,
  modelAxes,
  pickPoints,
  valueAt,
  valueAtPoint,
  type Matrix4Rows,
  type PanelPatch,
  type PanelCheckSettings,
  type PanelContext
} from './panelInspection';

interface Job {
  ctx: PanelContext;
  picked: Int32Array;
  spacing: number;
  mask: Uint8Array | null;
  crisp: boolean;
  /** 値を映す上掛け（解析点の後ろに、その頂点を続けて求める）。 */
  patch: PanelPatch | null;
}

/** 曲率をならして求める仕事。 */
interface CurvJob {
  sm: SurfaceSampler;
  radius: number;
  picked: Int32Array;
  spacing: number;
}

const samplers = new Map<string, SurfaceSampler>();
const jobs = new Map<number, Job>();
const curvJobs = new Map<number, CurvJob>();

type Msg =
  | { id: number; op: 'load'; key: string; positions: Float32Array; indices: Uint32Array; normals: Float32Array | null; faceRanges: [number, number][] | null; brep: boolean }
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
  | { id: number; op: 'curvPrepare'; job: number; model: string; radius: number }
  | { id: number; op: 'run'; job: number; start: number; end: number }
  | { id: number; op: 'finish'; job: number; pointValues: Float64Array }
  | { id: number; op: 'drop'; job: number }
  | { id: number; op: 'forget'; keep: string[] };

function handle(m: Msg): { result: unknown; transfer?: Transferable[] } {
  switch (m.op) {
    case 'load': {
      if (!samplers.has(m.key)) samplers.set(m.key, new SurfaceSampler({ positions: m.positions, indices: m.indices, normals: m.normals, faceRanges: m.faceRanges, brep: m.brep }));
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
      // ① との差では ① に値を出さないので、上掛けは「単体」の ① だけ。
      const patch = m.isBase && m.settings.reference !== 'deviation' ? buildPatch(sm, faces, patchSize(m.settings.length, spacing)) : null;
      jobs.set(m.job, { ctx, picked, spacing, mask, crisp: !!faces, patch });
      return { result: { count: picked.length + (patch ? patch.values.length : 0), spacing } };
    }
    case 'curvPrepare': {
      const sm = samplers.get(m.model);
      if (!sm) throw new Error(`model ${m.model} is not loaded`);
      const spacing = curvatureSpacing(m.radius, sm.area, sm.edge);
      const picked = pickPoints(sm, spacing, null);
      curvJobs.set(m.job, { sm, radius: m.radius, picked, spacing });
      return { result: { count: picked.length, spacing } };
    }
    case 'run': {
      const cj = curvJobs.get(m.job);
      if (cj) {
        const n = Math.max(0, m.end - m.start);
        const out = new Float64Array(n * 2).fill(NaN);
        const k = new Float64Array(2);
        for (let i = 0; i < n; i++) {
          if (!cj.sm.curvatureAt(cj.picked[m.start + i], cj.radius, k)) continue;
          out[i * 2] = k[0];
          out[i * 2 + 1] = k[1];
        }
        return { result: out, transfer: [out.buffer] };
      }
      const job = jobs.get(m.job);
      if (!job) throw new Error(`job ${m.job} is not prepared`);
      const out = new Float64Array(Math.max(0, m.end - m.start));
      const np = job.picked.length;
      const pp = job.patch;
      for (let k = m.start; k < m.end; k++) {
        if (k < np) out[k - m.start] = valueAt(job.ctx, job.picked[k]);
        else if (pp) {
          const v = (k - np) * 3;
          const P = pp.positions;
          const N = pp.normals;
          out[k - m.start] = valueAtPoint(job.ctx, [P[v], P[v + 1], P[v + 2]], [N[v], N[v + 1], N[v + 2]]);
        }
      }
      return { result: out, transfer: [out.buffer] };
    }
    case 'finish': {
      const cj = curvJobs.get(m.job);
      if (cj) {
        curvJobs.delete(m.job);
        const n = cj.picked.length;
        const k1 = new Float64Array(n);
        const k2 = new Float64Array(n);
        for (let i = 0; i < n; i++) {
          k1[i] = m.pointValues[i * 2];
          k2[i] = m.pointValues[i * 2 + 1];
        }
        const a = interpolate(cj.sm, cj.picked, k1, cj.spacing, null, false);
        const b = interpolate(cj.sm, cj.picked, k2, cj.spacing, null, false);
        const values = new Float32Array(a.length * 2);
        values.set(a, 0);
        values.set(b, a.length);
        return { result: { values, patch: null }, transfer: [values.buffer] };
      }
      const job = jobs.get(m.job);
      if (!job) throw new Error(`job ${m.job} is not prepared`);
      jobs.delete(m.job);
      const np = job.picked.length;
      const values = interpolate(job.ctx.sm, job.picked, m.pointValues.subarray(0, np), job.spacing, job.mask, job.crisp);
      const patch = job.patch;
      const transfer: Transferable[] = [values.buffer];
      if (patch) {
        for (let i = 0; i < patch.values.length; i++) patch.values[i] = m.pointValues[np + i];
        for (const a of [patch.positions, patch.normals, patch.indices, patch.values, patch.tris, patch.divs, patch.starts, patch.faces]) transfer.push(a.buffer);
      }
      return { result: { values, patch }, transfer };
    }
    case 'drop':
      jobs.delete(m.job);
      curvJobs.delete(m.job);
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
