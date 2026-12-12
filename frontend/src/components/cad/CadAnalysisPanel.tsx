/**
 * 3D ビューアの表面の解析（ゼブラ・曲率・偏差）の設定の行と凡例、基準モデルとの位置合わせの行。
 * 状態は CadViewerBar.tsx の CadViewerPanel が持ち、ここは表示と入力だけ（three.js は使わない）。
 */
import { useI18n, type Translate } from '../../i18n';
import type { MessageKey } from '../../i18n/messages';
import {
  DATUM_NAMES,
  HOLE_DATUM_NAMES,
  POINT_DATUM_NAMES,
  isHoleDatum,
  datumFailed,
  featureSizeLabel,
  type CadAlignmentInfo,
  type CadDeviationStats,
  type DatumMode,
  type BestfitSide,
  BESTFIT_SIDES,
  type DatumName,
  type Datums
} from './cadData';
import { fmtNum, fmtScalar } from './measure';
import { NumberInput } from './NumberInput';
import { SavedViewsRow, type SavedViewsProps } from './SavedViewsRow';
import { PANEL_DIRECTIONS, STONING_SIDES, type PanelCheckSettings } from './panelInspection';
import { CURVATURE_KINDS, MAX_DOME_PITCH_DEG, MAX_LINE_WIDTH, MIN_DOME_PITCH_DEG, MIN_LINE_WIDTH, ZEBRA_OVERLAY_KINDS, clampLineWidth, legendGradient, MAX_GLOSS_LIGHT_TILT_DEG, normalizeGlossLightDeg, normalizeGlossLightTiltDeg, normalizeGlossDiffuse, type ZebraOverlayKind, type CurvatureKind, type OutOfRangeColors, type ScalarScheme, type ZebraLight, type ZebraOrientation, type ZebraPlaneAnchor, type ZebraSettings } from './surfaceShading';

export type AnalysisMode = 'normal' | 'zebra' | 'curvature' | 'deviation' | 'gauge' | 'stoning';
/** 外板の面ひずみの解析（3 点ゲージ・砥石。panelInspection.ts）か。 */
export function isPanelMode(m: AnalysisMode): m is 'gauge' | 'stoning' {
  return m === 'gauge' || m === 'stoning';
}
/** データムごとに決める自由度（src/cad/align.py の DATUM_DOF と同じ。D は優先なら最後の段に低い重みで加わる）。 */
const DATUM_DOF: Record<Exclude<DatumName, 'D'>, number> = { A: 3, H1: 2, H2: 1, B: 2, C: 1 };

/** データムの表示名（H1・H2 は「穴1」「穴2」）。 */
export function datumLabel(n: DatumName, t: Translate): string {
  return isHoleDatum(n) ? t('cad.align.holeName', { n: n.slice(1) }) : n;
}
const DATUM_MODES: DatumMode[] = ['priority', 'average'];
const ZEBRA_LIGHTS: ZebraLight[] = ['dome', 'cylinder', 'plane'];
const ZEBRA_ORIENTATIONS: ZebraOrientation[] = ['horizontal', 'vertical'];
/** 平面の光源の、位置を合わせるパネルの点。 */
const ZEBRA_ANCHORS: ZebraPlaneAnchor[] = ['center', 'bottom'];
const ZEBRA_ROT_AXES: [string, 'rotXDeg' | 'rotYDeg' | 'rotZDeg'][] = [
  ['X', 'rotXDeg'],
  ['Y', 'rotYDeg'],
  ['Z', 'rotZDeg']
];
/** 平面の光源の、基準点からの距離の欄（ZebraSettings.planeOffset の順）。 */
const ZEBRA_OFFSET_AXES = ['X', 'Y', 'Z'] as const;

/** 基準点からの距離の欄の刻み（今の距離の大きさのおよそ 1/10 の 1・10・100…）。 */
function offsetStep(off: number[]): number {
  const m = Math.max(...off.map(Math.abs));
  return m > 0 ? 10 ** Math.floor(Math.log10(m / 10)) : 1;
}

/** 数の入力欄（打ちかけの文字は書き換えず、範囲への丸めは確定時。NumberInput.tsx）。 */
function NumberField({
  label,
  title,
  value,
  step,
  min,
  max,
  wide,
  narrow,
  inline,
  unit,
  onChange
}: {
  label: string;
  title?: string;
  value: number;
  step: number;
  min?: number;
  max?: number;
  /** 指数で書く小さな値（曲率の範囲等）も読めるよう、欄を広くする。 */
  wide?: boolean;
  /** 2 つを右のパネルの 1 行に並べられるよう、欄を狭くする（光源の幅・高さ）。 */
  narrow?: boolean;
  /** 右のパネルでも 1 行を占めず、続く欄と横に並べる（光源の位置の X・Y・Z）。 */
  inline?: boolean;
  /** 欄の右に添える単位。 */
  unit?: string;
  onChange: (v: number) => void;
}) {
  return (
    <label className={`cad-viewer-chip cad-viewer-num${narrow ? ' cad-viewer-num-half' : ''}${inline ? ' cad-viewer-num-inline' : ''}`} title={title ?? label}>
      {label}
      <NumberInput
        value={value}
        step={step}
        min={min}
        max={max}
        aria-label={title ?? label}
        style={wide ? { width: '8em' } : narrow ? { width: '4.5em' } : undefined}
        onChange={onChange}
      />
      {unit && <span className="cad-viewer-unit">{unit}</span>}
    </label>
  );
}

export interface RangeState {
  min: number;
  max: number;
  /** true なら値の分布から自動で決めた範囲。 */
  auto: boolean;
}

interface SettingsProps {
  mode: AnalysisMode;
  zebra: ZebraSettings;
  onZebra: (z: ZebraSettings) => void;
  /** 平面の光源の基準点をクリックで選んでいる最中か。 */
  basePicking: boolean;
  onBasePicking: (on: boolean) => void;
  /** 3D ビューの左ドラッグで光源の向き・位置を動かしている最中か。 */
  lightDrag: boolean;
  onLightDrag: (on: boolean) => void;
  /** 光源の回転・基準点・位置を既定値に戻す。lightAtDefault なら既定値のまま（押せない）。 */
  onResetLight: () => void;
  lightAtDefault: boolean;
  curvatureKind: CurvatureKind;
  onCurvatureKind: (k: CurvatureKind) => void;
  /** 曲率の「① との差」（②③④ の曲率 − 対応する ① の表面の曲率）を出すか・選べるか・① の曲率を取っている最中か。 */
  curvDiff: boolean;
  canCurvDiff: boolean;
  curvDiffState: { kind: 'idle' } | { kind: 'busy' } | { kind: 'error'; message: string };
  onCurvDiff: (on: boolean) => void;
  /** 曲率の平滑化半径（0 = 読み込み時の値のまま）と、求め直している最中か。 */
  curvSmooth: number;
  onCurvSmooth: (r: number) => void;
  curvSmoothState: { kind: 'idle' } | { kind: 'busy'; progress: number; perModel: (number | null)[] } | { kind: 'error'; message: string };
  range: RangeState;
  onRange: (r: RangeState) => void;
  onAutoRange: () => void;
  /** 0 を中心にそろえる値か（曲率の大きさ以外の曲率・偏差）。true のときだけ「連動」を出す。 */
  linkable: boolean;
  /** 連動: 最小・最大の片方を変えると、もう片方を 0 を挟んで同じ大きさ（±）にそろえる。 */
  linked: boolean;
  onLinked: (v: boolean) => void;
  tolerance: number;
  onTolerance: (v: number) => void;
  units: string;
  /** 範囲外の値を別の色で塗るか・その色（すべてのカラーマップで共通）。 */
  outOfRange: OutOfRangeState;
  onOutOfRange: (s: OutOfRangeState) => void;
  /** 画面分割で ② ③ ④ のどれかを映しているか（「① の境界線を重ねる」を出す）。 */
  splitCompare: boolean;
  /** カラーマップに重ねるゼブラ（off なら重ねない）。 */
  zebraOverlay: ZebraOverlayKind | 'off';
  onZebraOverlay: (k: ZebraOverlayKind | 'off') => void;
  /** ゼブラの「保存した設定」（視点と光源・縞の設定。SavedViewsRow.tsx）。 */
  savedViews: SavedViewsProps;
}

/** 範囲外の色の設定（on なら最大を超える値を over、最小を下回る値を under で塗る）。 */
export interface OutOfRangeState extends OutOfRangeColors {
  on: boolean;
}

/** 選んだ解析表示の設定の行（ゼブラの照明・縞、曲率の種類と範囲、偏差の公差と範囲）。 */
export function AnalysisSettingsRow(p: SettingsProps) {
  const { t } = useI18n();
  if (p.mode === 'normal') return null;
  if (p.mode === 'zebra') {
    const z = p.zebra;
    return (
      <div className="cad-viewer-measure-bar cad-viewer-analysis-bar" role="group" aria-label={t('cad.analysis.zebra')}>
        <SavedViewsRow {...p.savedViews} />
        <span className="cad-viewer-sep" />
        {ZEBRA_LIGHTS.map((l) => (
          <button
            key={l}
            type="button"
            role="radio"
            aria-checked={z.light === l}
            title={t(`cad.zebra.light.${l}Title` as MessageKey)}
            className={`cad-viewer-chip${z.light === l ? ' active' : ''}`}
            onClick={() => p.onZebra({ ...z, light: l })}
          >
            {t(`cad.zebra.light.${l}` as MessageKey)}
          </button>
        ))}
        {z.light !== 'dome' && (
          <>
            <span className="cad-viewer-sep" />
            {ZEBRA_ORIENTATIONS.map((o) => (
              <button
                key={o}
                type="button"
                role="radio"
                aria-checked={z.orientation === o}
                title={t(`cad.zebra.orient.${o}Title` as MessageKey)}
                className={`cad-viewer-chip${z.orientation === o ? ' active' : ''}`}
                onClick={() => p.onZebra({ ...z, orientation: o })}
              >
                {t(`cad.zebra.orient.${o}` as MessageKey)}
              </button>
            ))}
            {/* 光源の大きさ（円筒は軸に沿った長さ、平面はパネルの幅・高さ。モデルの単位。正の数だけ受け付ける）。
                向きのボタンと混ざって折り返さないよう、小見出しを付けて 1 行にまとめる。 */}
            <span className="cad-viewer-row-label" title={t(z.light === 'cylinder' ? 'cad.zebra.tubeLengthTitle' : 'cad.zebra.planeWidthTitle')}>
              {t('cad.zebra.size')}
              {p.units !== 'unknown' ? ` (${p.units})` : ''}
            </span>
            {(z.light === 'cylinder'
              ? ([['tubeLength', 'cad.zebra.tubeLength', 'cad.zebra.tubeLengthTitle']] as const)
              : ([
                  ['planeWidth', 'cad.zebra.planeWidth', 'cad.zebra.planeWidthTitle'],
                  ['planeHeight', 'cad.zebra.planeHeight', 'cad.zebra.planeHeightTitle']
                ] as const)
            ).map(([key, label, title]) => (
              <NumberField
                key={key}
                label={t(label)}
                title={t(title)}
                value={z[key]}
                step={offsetStep([z[key]])}
                narrow
                onChange={(v) => {
                  if (v > 0) p.onZebra({ ...z, [key]: v });
                }}
              />
            ))}
          </>
        )}
        <span className="cad-viewer-sep" />
        {z.light === 'dome' ? (
          <NumberField
            label={t('cad.zebra.domePitch')}
            title={t('cad.zebra.domePitchTitle')}
            value={z.domePitchDeg}
            step={1}
            min={MIN_DOME_PITCH_DEG}
            max={MAX_DOME_PITCH_DEG}
            onChange={(v) => v > 0 && p.onZebra({ ...z, domePitchDeg: Math.max(MIN_DOME_PITCH_DEG, Math.min(MAX_DOME_PITCH_DEG, v)) })}
          />
        ) : (
          <NumberField
            label={t('cad.zebra.pitch')}
            title={t(z.light === 'cylinder' ? 'cad.zebra.pitchCylinderTitle' : 'cad.zebra.pitchPlaneTitle')}
            value={z.pitch}
            step={offsetStep([z.pitch])}
            min={0}
            onChange={(v) => v > 0 && p.onZebra({ ...z, pitch: v })}
          />
        )}
        <NumberField label={t('cad.zebra.width')} title={t('cad.zebra.widthTitle')} value={z.width} step={0.05} min={0.05} max={0.95} onChange={(v) => p.onZebra({ ...z, width: v })} />
        <button
          type="button"
          className={`cad-viewer-chip${z.soft ? ' active' : ''}`}
          aria-pressed={z.soft}
          title={t('cad.zebra.softTitle')}
          onClick={() => p.onZebra({ ...z, soft: !z.soft })}
        >
          {t('cad.zebra.soft')}
        </button>
        {z.soft && (
          <NumberField
            label={t('cad.zebra.softness')}
            title={t('cad.zebra.softnessTitle')}
            value={z.softness}
            step={0.1}
            min={0.05}
            max={1}
            onChange={(v) => p.onZebra({ ...z, softness: v })}
          />
        )}
        <span className="cad-viewer-sep" />
        {/* ボタンに埋もれないよう、光源の表示はチェックボックスにして「ドラッグで調整」の上の行に置く。 */}
        <label className="cad-viewer-check" title={t('cad.zebra.showLightsTitle')}>
          <input type="checkbox" checked={z.showLights} onChange={(e) => p.onZebra({ ...z, showLights: e.target.checked })} />
          {t('cad.zebra.showLights')}
        </label>
        <span className="cad-viewer-sep" />
        <button
          type="button"
          className={`cad-viewer-chip${p.lightDrag ? ' active' : ''}`}
          aria-pressed={p.lightDrag}
          title={t(z.light === 'plane' ? 'cad.zebra.dragPlaneTitle' : 'cad.zebra.dragTitle')}
          onClick={() => p.onLightDrag(!p.lightDrag)}
        >
          {t('cad.zebra.drag')}
        </button>
        <button type="button" className="cad-viewer-chip" disabled={p.lightAtDefault} title={t('cad.zebra.resetLightTitle')} onClick={p.onResetLight}>
          {t('cad.zebra.resetLight')}
        </button>
        {/* 平面の光源の位置（X・Y・Z）は「ドラッグで調整」のすぐ下、回転の上に置く。 */}
        {z.light === 'plane' && (
          <>
            <span className="cad-viewer-row-break" />
            {ZEBRA_OFFSET_AXES.map((axis, i) => (
              <NumberField
                key={axis}
                label={axis}
                inline
                title={t('cad.zebra.offsetTitle', { axis })}
                value={z.planeOffset[i]}
                step={offsetStep(z.planeOffset)}
                onChange={(v) => {
                  const off: [number, number, number] = [...z.planeOffset];
                  off[i] = v;
                  p.onZebra({ ...z, planeOffset: off });
                }}
              />
            ))}
            {p.units !== 'unknown' && <span className="cad-viewer-unit">{p.units}</span>}
          </>
        )}
        {ZEBRA_ROT_AXES.map(([axis, key]) => (
          <NumberField
            key={key}
            label={t('cad.zebra.rot', { axis })}
            title={t('cad.zebra.rotTitle', { axis })}
            value={z[key]}
            step={15}
            min={-180}
            max={180}
            onChange={(v) => p.onZebra({ ...z, [key]: v })}
          />
        ))}
        {z.light === 'plane' && (
          <>
            <button
              type="button"
              className={`cad-viewer-chip${p.basePicking ? ' active' : ''}`}
              aria-pressed={p.basePicking}
              title={t('cad.zebra.baseTitle')}
              onClick={() => p.onBasePicking(!p.basePicking)}
            >
              {t('cad.zebra.base')}: ({z.planeBase.map((v) => fmtNum(v)).join(', ')})
            </button>
            <button
              type="button"
              className="cad-viewer-chip"
              disabled={z.planeBase.every((v) => v === 0)}
              title={t('cad.zebra.baseOriginTitle')}
              onClick={() => p.onZebra({ ...z, planeBase: [0, 0, 0] })}
            >
              {t('cad.zebra.baseOrigin')}
            </button>
            <span className="cad-viewer-row-label" title={t('cad.zebra.anchorTitle')}>
              {t('cad.zebra.anchor')}
            </span>
            <span role="radiogroup" aria-label={t('cad.zebra.anchor')} title={t('cad.zebra.anchorTitle')} style={{ display: 'contents' }}>
              {ZEBRA_ANCHORS.map((a) => (
                <button
                  key={a}
                  type="button"
                  role="radio"
                  aria-checked={z.planeAnchor === a}
                  className={`cad-viewer-chip${z.planeAnchor === a ? ' active' : ''}`}
                  onClick={() => p.onZebra({ ...z, planeAnchor: a })}
                >
                  {t(a === 'bottom' ? 'cad.zebra.anchorBottom' : 'cad.zebra.anchorCenter')}
                </button>
              ))}
            </span>
          </>
        )}
        <span className="cad-viewer-sep" />
        <span className="cad-viewer-row-label" title={t('cad.zebra.fixedTitle')}>
          {t('cad.zebra.fixed')}
        </span>
        <span role="radiogroup" aria-label={t('cad.zebra.fixed')} title={t('cad.zebra.fixedTitle')} style={{ display: 'contents' }}>
          {[false, true].map((view) => (
            <button
              key={String(view)}
              type="button"
              role="radio"
              aria-checked={z.viewFixed === view}
              className={`cad-viewer-chip${z.viewFixed === view ? ' active' : ''}`}
              onClick={() => p.onZebra({ ...z, viewFixed: view })}
            >
              {t(view ? 'cad.zebra.fixedView' : 'cad.zebra.fixedModel')}
            </button>
          ))}
        </span>
        <button
          type="button"
          className={`cad-viewer-chip${z.gloss ? ' active' : ''}`}
          aria-pressed={z.gloss}
          title={t('cad.zebra.glossTitle')}
          onClick={() => p.onZebra({ ...z, gloss: !z.gloss })}
        >
          {t('cad.zebra.gloss')}
        </button>
        {z.gloss && (
          <NumberField
            label={t('cad.zebra.glossLight')}
            title={t('cad.zebra.glossLightTitle')}
            value={z.glossLightDeg ?? 0}
            step={5}
            min={-180}
            max={180}
            onChange={(v) => p.onZebra({ ...z, glossLightDeg: normalizeGlossLightDeg(v) })}
          />
        )}
        {z.gloss && (
          <NumberField
            label={t('cad.zebra.glossTilt')}
            title={t('cad.zebra.glossTiltTitle')}
            value={normalizeGlossLightTiltDeg(z.glossLightTiltDeg)}
            step={5}
            min={0}
            max={MAX_GLOSS_LIGHT_TILT_DEG}
            onChange={(v) => p.onZebra({ ...z, glossLightTiltDeg: normalizeGlossLightTiltDeg(v) })}
          />
        )}
        {z.gloss && (
          <NumberField
            label={t('cad.zebra.glossDiffuse')}
            title={t('cad.zebra.glossDiffuseTitle')}
            value={normalizeGlossDiffuse(z.glossDiffuse)}
            step={0.1}
            min={0}
            max={1}
            onChange={(v) => p.onZebra({ ...z, glossDiffuse: normalizeGlossDiffuse(v) })}
          />
        )}
        <FreezeButton zebra={z} onZebra={p.onZebra} />
        {p.splitCompare && (
          <>
            <span className="cad-viewer-sep" />
            <button
              type="button"
              className={`cad-viewer-chip${z.baseLines ? ' active' : ''}`}
              aria-pressed={z.baseLines}
              title={t('cad.zebra.baseLinesTitle')}
              onClick={() => p.onZebra({ ...z, baseLines: !z.baseLines })}
            >
              {t('cad.zebra.baseLines')}
            </button>
            {z.baseLines && (
              <>
                <label className="cad-viewer-chip cad-viewer-num" title={t('cad.zebra.baseLineColorTitle')}>
                  {t('cad.zebra.baseLineColor')}
                  <input
                    type="color"
                    value={z.baseLineColor}
                    aria-label={t('cad.zebra.baseLineColorTitle')}
                    onChange={(e) => p.onZebra({ ...z, baseLineColor: e.target.value })}
                  />
                </label>
                <LineWidthField zebra={z} onZebra={p.onZebra} />
              </>
            )}
          </>
        )}
      </div>
    );
  }
  const rangeUnit = p.units !== 'unknown' && p.units ? (p.mode === 'curvature' ? `1/${p.units}` : p.units) : undefined;
  return (
    <div className="cad-viewer-measure-bar cad-viewer-analysis-bar" role="group" aria-label={t(`cad.analysis.${p.mode}` as MessageKey)}>
      {p.mode === 'curvature' ? (
        <>
          {p.canCurvDiff &&
            ([false, true] as const).map((diff) => (
              <button
                key={String(diff)}
                type="button"
                role="radio"
                aria-checked={p.curvDiff === diff}
                title={t(diff ? 'cad.curvature.diffTitle' : 'cad.curvature.ownTitle')}
                className={`cad-viewer-chip${p.curvDiff === diff ? ' active' : ''}`}
                onClick={() => p.onCurvDiff(diff)}
              >
                {t(diff ? 'cad.curvature.diff' : 'cad.curvature.own')}
              </button>
            ))}
          {p.canCurvDiff && <span className="cad-viewer-sep" />}
          <label className="cad-viewer-chip" title={t('cad.curvature.kindTitle')}>
            {t('cad.curvature.kind')}
            <select value={p.curvatureKind} aria-label={t('cad.curvature.kind')} onChange={(e) => p.onCurvatureKind(e.target.value as CurvatureKind)}>
              {CURVATURE_KINDS.map((k) => (
                <option key={k} value={k}>
                  {t(`cad.curvature.${k}` as MessageKey)}
                </option>
              ))}
            </select>
          </label>
          <NumberField
            label={t('cad.curvature.smooth')}
            title={t('cad.curvature.smoothTitle')}
            value={p.curvSmooth}
            step={1}
            min={0}
            unit={p.units !== 'unknown' && p.units ? p.units : undefined}
            onChange={(v) => p.onCurvSmooth(Math.max(0, v))}
          />
          {p.curvSmoothState.kind === 'busy' && (
            <span className="cad-viewer-unit" role="status">
              <span className="cad-viewer-spinner" aria-hidden="true" />
              {t('cad.curvature.smoothBusy', { pct: Math.round(p.curvSmoothState.progress * 100) })}
            </span>
          )}
          {p.curvSmoothState.kind === 'error' && (
            <span className="cad-viewer-align-error" role="status">
              {t('cad.curvature.smoothFailed', { error: p.curvSmoothState.message })}
            </span>
          )}
          {p.curvDiff && p.curvDiffState.kind === 'busy' && (
            <span className="cad-viewer-unit" role="status">
              <span className="cad-viewer-spinner" aria-hidden="true" />
              {t('cad.curvature.diffLoading')}
            </span>
          )}
          {p.curvDiff && p.curvDiffState.kind === 'error' && (
            <span className="cad-viewer-align-error" role="status">
              {t('cad.curvature.diffFailed', { error: p.curvDiffState.message })}
            </span>
          )}
        </>
      ) : isPanelMode(p.mode) ? (
        <NumberField
          label={t('cad.panel.threshold')}
          title={t('cad.panel.thresholdTitle')}
          value={p.tolerance}
          step={0.005}
          min={0}
          onChange={(v) => p.onTolerance(Math.max(0, v))}
        />
      ) : (
        <NumberField
          label={t('cad.deviation.tolerance')}
          title={t('cad.deviation.toleranceTitle')}
          value={p.tolerance}
          step={0.01}
          min={0}
          onChange={(v) => p.onTolerance(Math.max(0, v))}
        />
      )}
      <span className="cad-viewer-sep" />
      <NumberField label={t('cad.range.min')} value={p.range.min} step={rangeStep(p.range)} wide unit={rangeUnit} onChange={(v) => p.onRange(changeRange(p, 'min', v))} />
      <NumberField label={t('cad.range.max')} value={p.range.max} step={rangeStep(p.range)} wide unit={rangeUnit} onChange={(v) => p.onRange(changeRange(p, 'max', v))} />
      {p.linkable && (
        <button
          type="button"
          className={`cad-viewer-chip${p.linked ? ' active' : ''}`}
          aria-pressed={p.linked}
          title={t('cad.range.linkTitle')}
          onClick={() => {
            const next = !p.linked;
            p.onLinked(next);
            // 連動にしたら、今の範囲の大きい方の側に合わせて ± にそろえる。
            if (next) {
              const m = Math.max(Math.abs(p.range.min), Math.abs(p.range.max));
              if (p.range.min !== -m || p.range.max !== m) p.onRange({ min: -m, max: m, auto: p.range.auto });
            }
          }}
        >
          {t('cad.range.link')}
        </button>
      )}
      <button type="button" className={`cad-viewer-chip${p.range.auto ? ' active' : ''}`} title={t('cad.range.autoTitle')} onClick={p.onAutoRange}>
        {t('cad.range.auto')}
      </button>
      <span className="cad-viewer-sep" />
      <label className="cad-viewer-chip" title={t('cad.range.outTitle')}>
        <input type="checkbox" checked={p.outOfRange.on} onChange={(e) => p.onOutOfRange({ ...p.outOfRange, on: e.target.checked })} />
        {t('cad.range.out')}
      </label>
      {p.outOfRange.on && (
        <>
          <label className="cad-viewer-chip cad-viewer-num" title={t('cad.range.outUnderTitle')}>
            {t('cad.range.outUnder')}
            <input type="color" value={p.outOfRange.under} aria-label={t('cad.range.outUnderTitle')} onChange={(e) => p.onOutOfRange({ ...p.outOfRange, under: e.target.value })} />
          </label>
          <label className="cad-viewer-chip cad-viewer-num" title={t('cad.range.outOverTitle')}>
            {t('cad.range.outOver')}
            <input type="color" value={p.outOfRange.over} aria-label={t('cad.range.outOverTitle')} onChange={(e) => p.onOutOfRange({ ...p.outOfRange, over: e.target.value })} />
          </label>
        </>
      )}
      <span className="cad-viewer-sep" />
      <span className="cad-viewer-row-label" title={t('cad.zebraOverlay.title')}>
        {t('cad.zebraOverlay')}
      </span>
      <span role="radiogroup" aria-label={t('cad.zebraOverlay')} title={t('cad.zebraOverlay.title')} style={{ display: 'contents' }}>
        {(['off', ...ZEBRA_OVERLAY_KINDS] as const).map((k) => (
          <button
            key={k}
            type="button"
            role="radio"
            aria-checked={p.zebraOverlay === k}
            title={t(`cad.zebraOverlay.${k}Title` as MessageKey)}
            className={`cad-viewer-chip${p.zebraOverlay === k ? ' active' : ''}`}
            onClick={() => p.onZebraOverlay(k)}
          >
            {t(`cad.zebraOverlay.${k}` as MessageKey)}
          </button>
        ))}
      </span>
      {p.zebraOverlay === 'lines' && <LineWidthField zebra={p.zebra} onZebra={p.onZebra} />}
      {p.zebraOverlay !== 'off' && <FreezeButton zebra={p.zebra} onZebra={p.onZebra} />}
    </div>
  );
}

/** 境界線の太さ（px）の欄（① の境界線の重ね描きと、カラーマップに重ねる境界線で共通）。 */
function LineWidthField({ zebra, onZebra }: { zebra: ZebraSettings; onZebra: (z: ZebraSettings) => void }) {
  const { t } = useI18n();
  return (
    <NumberField
      label={t('cad.zebra.lineWidth')}
      title={t('cad.zebra.lineWidthTitle')}
      value={zebra.lineWidth}
      step={0.5}
      min={MIN_LINE_WIDTH}
      max={MAX_LINE_WIDTH}
      onChange={(v) => onZebra({ ...zebra, lineWidth: clampLineWidth(v) })}
    />
  );
}

/** ゼブラの投影を固定するボタン（ゼブラの表示と、カラーマップに重ねたゼブラで共通）。 */
function FreezeButton({ zebra, onZebra }: { zebra: ZebraSettings; onZebra: (z: ZebraSettings) => void }) {
  const { t } = useI18n();
  return (
    <button
      type="button"
      className={`cad-viewer-chip${zebra.frozen ? ' active' : ''}`}
      aria-pressed={zebra.frozen}
      title={t('cad.zebra.frozenTitle')}
      onClick={() => onZebra({ ...zebra, frozen: !zebra.frozen })}
    >
      {t('cad.zebra.frozen')}
    </button>
  );
}

export type PanelCheckState =
  | { kind: 'idle' }
  | { kind: 'busy'; progress: number }
  | { kind: 'done'; points: number; spacing: number; seconds: number | null }
  | { kind: 'cancelled' }
  | { kind: 'error'; message: string };

/**
 * 3 点ゲージ・砥石の設定の行（単体か基準との差・長さ・幅・向き・調べる側・縁で縮めるか・選択した面のみ）と、
 * 「適用」「キャンセル」・計算の状態。設定を変えても計算はせず、「適用」で求める。
 */
export function PanelCheckRow(p: {
  settings: PanelCheckSettings;
  onSettings: (s: PanelCheckSettings) => void;
  /** 比較モデルに ① からの偏差があり、基準との差を選べるか。 */
  canDiff: boolean;
  /** 2 点指定の向きをクリックで拾っている最中か・拾った点の数。 */
  linePicking: boolean;
  linePoints: number;
  onLinePicking: (on: boolean) => void;
  /** ① の選んだ面だけで求めるか・選んでいる ① の面の数。 */
  selectedOnly: boolean;
  selectedFaces: number;
  onSelectedOnly: (on: boolean) => void;
  /** 今の設定の結果をまだ出していない（「適用」で求める）。 */
  needsApply: boolean;
  onApply: () => void;
  onCancel: () => void;
  state: PanelCheckState;
  units: string;
}) {
  const { t } = useI18n();
  const s = p.settings;
  const gauge = s.kind === 'gauge';
  const unit = p.units !== 'unknown' ? p.units : '';
  const busy = p.state.kind === 'busy';
  return (
    <div className="cad-viewer-measure-bar cad-viewer-analysis-bar" role="group" aria-label={t(`cad.analysis.${s.kind}` as MessageKey)}>
      {(['shape', 'deviation'] as const).map((r) => (
        <button
          key={r}
          type="button"
          role="radio"
          aria-checked={s.reference === r}
          disabled={r === 'deviation' && !p.canDiff}
          title={t(`cad.panel.ref.${r}Title` as MessageKey)}
          className={`cad-viewer-chip${s.reference === r ? ' active' : ''}`}
          onClick={() => p.onSettings({ ...s, reference: r })}
        >
          {t(`cad.panel.ref.${r}` as MessageKey)}
        </button>
      ))}
      <span className="cad-viewer-sep" />
      <NumberField
        label={t(gauge ? 'cad.panel.pitch' : 'cad.panel.length')}
        title={t(gauge ? 'cad.panel.pitchTitle' : 'cad.panel.lengthTitle')}
        value={s.length}
        step={10}
        min={0.001}
        unit={unit || undefined}
        onChange={(v) => v > 0 && p.onSettings({ ...s, length: v })}
      />
      {!gauge && (
        <NumberField
          label={t('cad.panel.width')}
          title={t('cad.panel.widthTitle')}
          value={s.width}
          step={5}
          min={0}
          unit={unit || undefined}
          onChange={(v) => p.onSettings({ ...s, width: Math.max(0, v) })}
        />
      )}
      <NumberField
        label={t('cad.panel.smoothRadius')}
        title={t('cad.panel.smoothRadiusTitle')}
        value={s.smoothRadius ?? 0}
        step={1}
        min={0}
        unit={unit || undefined}
        onChange={(v) => p.onSettings({ ...s, smoothRadius: Math.max(0, v) })}
      />
      <span className="cad-viewer-sep" />
      <label className="cad-viewer-chip" title={t('cad.panel.directionTitle')}>
        {t('cad.panel.direction')}
        <select value={s.direction} aria-label={t('cad.panel.direction')} onChange={(e) => p.onSettings({ ...s, direction: e.target.value as PanelCheckSettings['direction'] })}>
          {PANEL_DIRECTIONS.map((d) => (
            <option key={d} value={d}>
              {t(`cad.panel.dir.${d}` as MessageKey)}
            </option>
          ))}
        </select>
      </label>
      {s.direction === 'line' && (
        <button
          type="button"
          className={`cad-viewer-chip${p.linePicking ? ' active' : ''}`}
          aria-pressed={p.linePicking}
          title={t('cad.panel.pickLineTitle')}
          onClick={() => p.onLinePicking(!p.linePicking)}
        >
          {s.lineDirection
            ? t('cad.panel.pickLineDone', { dir: s.lineDirection.map((v) => fmtNum(v)).join(', ') })
            : p.linePicking
              ? t('cad.panel.pickLineN', { n: p.linePoints + 1 })
              : t('cad.panel.pickLine')}
        </button>
      )}
      {!gauge && (
        <label className="cad-viewer-chip" title={t('cad.panel.sideTitle')}>
          {t('cad.panel.side')}
          <select value={s.side} aria-label={t('cad.panel.side')} onChange={(e) => p.onSettings({ ...s, side: e.target.value as PanelCheckSettings['side'] })}>
            {STONING_SIDES.map((d) => (
              <option key={d} value={d}>
                {t(`cad.panel.side.${d}` as MessageKey)}
              </option>
            ))}
          </select>
        </label>
      )}
      <label className="cad-viewer-chip" title={t('cad.panel.edgeShrinkTitle')}>
        <input type="checkbox" checked={s.edgeShrink !== false} onChange={(e) => p.onSettings({ ...s, edgeShrink: e.target.checked })} />
        {t('cad.panel.edgeShrink')}
      </label>
      <label className="cad-viewer-chip" title={t('cad.panel.selectedOnlyTitle')}>
        <input type="checkbox" checked={p.selectedOnly} onChange={(e) => p.onSelectedOnly(e.target.checked)} />
        {t('cad.panel.selectedOnly', { count: p.selectedFaces })}
      </label>
      <span className="cad-viewer-sep" />
      <button
        type="button"
        className={`cad-viewer-chip cad-viewer-apply${p.needsApply && !busy ? ' attention' : ''}`}
        disabled={busy}
        title={t('cad.panel.applyTitle')}
        onClick={p.onApply}
      >
        {t('cad.panel.apply')}
      </button>
      {busy && (
        <button type="button" className="cad-viewer-chip" title={t('cad.panel.cancelTitle')} onClick={p.onCancel}>
          {t('cad.panel.cancel')}
        </button>
      )}
      <span className="cad-viewer-unit" role="status">
        {p.state.kind === 'busy'
          ? t('cad.panel.computing', { pct: Math.round(p.state.progress * 100) })
          : p.needsApply && p.state.kind !== 'error'
            ? t('cad.panel.needsApply')
            : p.state.kind === 'done'
              ? p.state.seconds === null
                ? t('cad.panel.doneCached', { points: p.state.points, spacing: fmtNum(p.state.spacing) })
                : t('cad.panel.done', { points: p.state.points, spacing: fmtNum(p.state.spacing), seconds: p.state.seconds.toFixed(1) })
              : p.state.kind === 'cancelled'
                ? t('cad.panel.cancelled')
                : p.state.kind === 'error'
                  ? p.state.message
                  : ''}
      </span>
    </div>
  );
}

/**
 * 範囲の最小・最大の片方を変えた後の範囲。連動していれば、もう片方を 0 を挟んで同じ大きさにする
 * （最小に正の値・最大に負の値を入れたときは、その大きさで ± にそろえる）。
 */
function changeRange(p: { range: RangeState; linkable: boolean; linked: boolean }, side: 'min' | 'max', v: number): RangeState {
  if (p.linkable && p.linked) {
    const m = Math.abs(v);
    return { min: -m, max: m, auto: false };
  }
  return side === 'min' ? { ...p.range, min: v, auto: false } : { ...p.range, max: v, auto: false };
}

function rangeStep(r: RangeState): number {
  const span = Math.abs(r.max - r.min) || 1;
  return Number((10 ** Math.floor(Math.log10(span / 20))).toPrecision(1));
}

/** 色の凡例（3D 表示の右下に重ねる）。 */
export function ScalarLegend({
  title,
  min,
  max,
  tolerance,
  scheme,
  outOfRange
}: {
  title: string;
  min: number;
  max: number;
  tolerance: number;
  scheme: ScalarScheme;
  /** 範囲外の色（あれば凡例の両端に小さな色の箱を付ける）。 */
  outOfRange?: OutOfRangeColors | null;
}) {
  const mid = scheme === 'deviation' ? 0 : (min + max) / 2;
  return (
    <div className="cad-viewer-legend-box" aria-hidden="true">
      <div className="cad-viewer-legend-title">{title}</div>
      <div className="cad-viewer-legend-row">
        {outOfRange && <span className="cad-viewer-legend-out" style={{ background: outOfRange.under }} />}
        <div className="cad-viewer-legend-bar" style={{ background: legendGradient({ min, max, tolerance, scheme }) }} />
        {outOfRange && <span className="cad-viewer-legend-out" style={{ background: outOfRange.over }} />}
      </div>
      <div className="cad-viewer-legend-ticks">
        <span>{fmtScalar(min)}</span>
        <span>{scheme === 'deviation' && tolerance > 0 ? `±${fmtScalar(tolerance)}` : fmtScalar(mid)}</span>
        <span>{fmtScalar(max)}</span>
      </div>
    </div>
  );
}

/** 位置合わせの状態。busy の progress は進み具合（0〜1。まだ分からなければ null）、stage は "prepare"（索引を作っている）か "align"。 */
export type AlignState =
  | { kind: 'idle' }
  | { kind: 'busy'; progress: number | null; stage: string; method: string; models: number[] }
  | { kind: 'cancelled' }
  | { kind: 'error'; message: string };

/** 比較モデル 1 つの、位置合わせの結果（mark は ②③④）。 */
export interface AlignResult {
  mark: string;
  info: CadAlignmentInfo | null;
  stats: CadDeviationStats | null;
}

interface AlignProps {
  canAlign: boolean;
  state: AlignState;
  /** 比較モデルごとの結果（②③④ の順。偏差の無いモデルは省く）。 */
  results: AlignResult[];
  /** 合わせ直せる比較モデル（model は data.comparisons の位置、0 = ②）と、合わせ直すモデル（-1 = すべて）。 */
  targets: { model: number; mark: string; name: string }[];
  target: number;
  onTarget: (model: number) => void;
  datums: Datums;
  selectedFaces: number;
  overlayVisible: boolean;
  onOverlayVisible: (v: boolean) => void;
  overlayOpacity: number;
  onOverlayOpacity: (v: number) => void;
  /** 次にクリックして拾うデータム（null なら拾っていない）。A〜D は点、H1・H2 は基準穴を拾う。 */
  datumPicking: DatumName | null;
  onPickDatum: (name: DatumName | null) => void;
  onPin: (name: DatumName, diameter: number) => void;
  datumMode: DatumMode;
  onDatumMode: (m: DatumMode) => void;
  bestfitSide: BestfitSide;
  onBestfitSide: (s: BestfitSide) => void;
  padRadius: number;
  onPadRadius: (v: number) => void;
  /** 基準穴の縁の位置の係数（0 = 先端〜1 = いちばん奥）と、縁の当てはめに使う点（標準偏差の倍数、0 で全点）。 */
  holeEdgeFit: number;
  onHoleEdgeFit: (v: number) => void;
  holeEdgeSigma: number;
  onHoleEdgeSigma: (v: number) => void;
  onClearDatums: () => void;
  /** 設定したデータムを 1 つだけ外す（設定済みのデータムのボタンを押したとき）。 */
  onClearDatum: (name: DatumName) => void;
  /** 基準穴のピン・データムのクランプを形で出すか。 */
  fixturesOn: boolean;
  onFixtures: (on: boolean) => void;
  /** 偏差の公差（±）。データムが理想の位置から公差を超えて離れたら「拘束できなかった」とする。 */
  tolerance: number;
  onAlign: (method: 'bestfit' | 'faces' | 'datum' | 'reset' | 'initial') => void;
  /** 計算中の位置合わせを止める。 */
  onCancel: () => void;
}

/** 比較モデルの重ね表示と、① への位置合わせの行、合わせた結果（比較モデルごとの RMS・偏差の統計）。 */
export function AlignRow(p: AlignProps) {
  const { t } = useI18n();
  const busy = p.state.kind === 'busy';
  const hasDatum = DATUM_NAMES.some((n) => p.datums[n]);
  const pct = (v: number | undefined) => (typeof v === 'number' ? `${(v * 100).toFixed(1)}%` : '—');
  return (
    <div className="cad-viewer-align">
      <div className="cad-viewer-measure-bar cad-viewer-analysis-bar" role="group" aria-label={t('cad.align')}>
        {p.canAlign && p.targets.length > 1 && (
          <>
            <span className="cad-viewer-row-label" title={t('cad.align.targetTitle')}>
              {t('cad.align.target')}
            </span>
            {[{ model: -1, mark: t('cad.align.targetAll'), name: '' }, ...p.targets].map((x) => (
              <button
                key={x.model}
                type="button"
                className={`cad-viewer-chip${p.target === x.model ? ' active' : ''}`}
                aria-pressed={p.target === x.model}
                disabled={busy}
                title={x.name || t('cad.align.targetTitle')}
                onClick={() => p.onTarget(x.model)}
              >
                {x.mark}
              </button>
            ))}
            <span className="cad-viewer-sep" />
          </>
        )}
        <button
          type="button"
          className={`cad-viewer-chip${p.overlayVisible ? ' active' : ''}`}
          aria-pressed={p.overlayVisible}
          title={t('cad.align.overlayTitle')}
          onClick={() => p.onOverlayVisible(!p.overlayVisible)}
        >
          {t('cad.align.overlay')}
        </button>
        {p.overlayVisible && (
          <NumberField label={t('cad.align.opacity')} value={p.overlayOpacity} step={0.05} min={0.05} max={1} onChange={p.onOverlayOpacity} />
        )}
        {p.canAlign && (
          <>
            <span className="cad-viewer-sep" />
            <button type="button" className="cad-viewer-chip" disabled={busy} title={t('cad.align.bestfitTitle')} onClick={() => p.onAlign('bestfit')}>
              {t('cad.align.bestfit')}
            </button>
            <span className="cad-viewer-unit" title={t('cad.align.side.title')}>
              {t('cad.align.side.label')}
            </span>
            {BESTFIT_SIDES.map((s) => (
                <button
                  key={s}
                  type="button"
                  className={`cad-viewer-chip${p.bestfitSide === s ? ' active' : ''}`}
                  aria-pressed={p.bestfitSide === s}
                  disabled={busy}
                  title={t(`cad.align.side.${s}Title` as MessageKey)}
                  onClick={() => p.onBestfitSide(s)}
                >
                  {t(`cad.align.side.${s}` as MessageKey)}
                </button>
              ))}
            <button
              type="button"
              className="cad-viewer-chip"
              disabled={busy || p.selectedFaces === 0}
              title={t('cad.align.facesTitle')}
              onClick={() => p.onAlign('faces')}
            >
              {t('cad.align.faces', { count: p.selectedFaces })}
            </button>
            {/* 合わせ方の続き（位置を戻す）。データムの設定とはここで区切る。 */}
            <span className="cad-viewer-row-break" />
            <button type="button" className="cad-viewer-chip" disabled={busy} title={t('cad.align.initialTitle')} onClick={() => p.onAlign('initial')}>
              {t('cad.align.initial')}
            </button>
            <button type="button" className="cad-viewer-chip" disabled={busy} title={t('cad.align.resetTitle')} onClick={() => p.onAlign('reset')}>
              {t('cad.align.reset')}
            </button>
            <span className="cad-viewer-sep" />
          </>
        )}
      </div>
      {p.canAlign && (
        <div className="cad-viewer-measure-bar cad-viewer-analysis-bar" role="group" aria-label={t('cad.align.datums')}>
          <span className="cad-viewer-row-label">{t('cad.align.datums')}</span>
          {POINT_DATUM_NAMES.map((n) => {
            const d = p.datums[n];
            const picking = p.datumPicking === n;
            return (
              <button
                key={n}
                type="button"
                className={`cad-viewer-chip${d ? ' active' : ''}${picking ? ' picking' : ''}`}
                aria-pressed={picking}
                disabled={busy}
                title={d && !picking ? t('cad.align.clearDatumTitle', { name: n === 'D' ? t('cad.align.datumD') : n }) : n === 'D' ? t('cad.align.setDatumDTitle') : t('cad.align.setDatumTitle', { name: n, dof: DATUM_DOF[n] })}
                onClick={() => (d && !picking ? p.onClearDatum(n) : p.onPickDatum(picking ? null : n))}
              >
                {n === 'D' ? t('cad.align.datumD') : n}
                {d ? ' ●' : ''}
              </button>
            );
          })}
          <span className="cad-viewer-sep" />
          <span className="cad-viewer-row-label" title={t('cad.align.holesTitle')}>
            {t('cad.align.holes')}
          </span>
          {HOLE_DATUM_NAMES.map((n) => {
            const d = p.datums[n];
            const picking = p.datumPicking === n;
            return (
              <span key={n} className="cad-viewer-datum-hole">
                <button
                  type="button"
                  className={`cad-viewer-chip${d ? ' active' : ''}${picking ? ' picking' : ''}`}
                  aria-pressed={picking}
                  disabled={busy}
                  title={d && !picking ? t('cad.align.clearDatumTitle', { name: datumLabel(n, t) }) : t('cad.align.setHoleTitle', { name: datumLabel(n, t), dof: DATUM_DOF[n] })}
                  onClick={() => (d && !picking ? p.onClearDatum(n) : p.onPickDatum(picking ? null : n))}
                >
                  {datumLabel(n, t)}
                  {d?.type === 'hole' ? ` ${d.profile ? featureSizeLabel(d.profile) : `⌀${fmtNum(d.diameter)}`}` : ''}
                </button>
                {d?.type === 'hole' && (
                  <NumberField
                    label={t('cad.align.pin')}
                    title={
                      d.profile
                        ? t('cad.align.pinProfileTitle', { name: datumLabel(n, t), shape: featureSizeLabel(d.profile), hole: fmtNum(d.diameter) })
                        : t('cad.align.pinTitle', { name: datumLabel(n, t), hole: fmtNum(d.diameter) })
                    }
                    value={d.pin}
                    step={0.01}
                    min={0.001}
                    onChange={(v) => p.onPin(n, v)}
                  />
                )}
              </span>
            );
          })}
          <span className="cad-viewer-row-break" />
          <NumberField label={t('cad.align.holeEdgeFit')} title={t('cad.align.holeEdgeFitTitle')} value={p.holeEdgeFit} step={0.1} min={0} max={1} narrow onChange={p.onHoleEdgeFit} />
          <NumberField label={t('cad.align.holeEdgeSigma')} title={t('cad.align.holeEdgeSigmaTitle')} value={p.holeEdgeSigma} step={1} min={0} narrow onChange={p.onHoleEdgeSigma} />
          <span className="cad-viewer-sep" />
          <NumberField label={t('cad.align.padRadius')} title={t('cad.align.padRadiusTitle')} value={p.padRadius} step={0.5} min={0.001} onChange={p.onPadRadius} />
          <span className="cad-viewer-sep" />
          {DATUM_MODES.map((m) => (
            <button
              key={m}
              type="button"
              className={`cad-viewer-chip${p.datumMode === m ? ' active' : ''}`}
              aria-pressed={p.datumMode === m}
              disabled={busy}
              title={t(`cad.align.mode.${m}Title` as MessageKey)}
              onClick={() => p.onDatumMode(m)}
            >
              {t(`cad.align.mode.${m}` as MessageKey)}
            </button>
          ))}
          <span className="cad-viewer-vsep" aria-hidden="true" />
          <button
            type="button"
            className={`cad-viewer-chip${p.fixturesOn ? ' active' : ''}`}
            aria-pressed={p.fixturesOn}
            title={t('cad.align.fixturesTitle')}
            onClick={() => p.onFixtures(!p.fixturesOn)}
          >
            {t('cad.align.fixtures')}
          </button>
          {/* データムで合わせる「適用」と「解除」は、データムの設定の一番下に置く。 */}
          <span className="cad-viewer-sep" />
          <button type="button" className="cad-viewer-chip" disabled={busy || !hasDatum} title={t('cad.align.datumTitle')} onClick={() => p.onAlign('datum')}>
            {t('cad.align.datum')}
          </button>
          <button type="button" className="cad-viewer-chip" disabled={busy || !hasDatum} title={t('cad.align.clearDatumsTitle')} onClick={p.onClearDatums}>
            {t('cad.align.clearDatums')}
          </button>
        </div>
      )}
      <div className="cad-viewer-align-result" role="status">
        {p.state.kind === 'busy' ? (
          <>
            <span className="cad-viewer-spinner" aria-hidden="true" />
            {p.state.stage === 'prepare' || p.state.progress === null
              ? t('cad.align.preparing')
              : t('cad.align.runningPct', { pct: Math.round(p.state.progress * 100) })}
            <button type="button" className="cad-viewer-chip" title={t('cad.align.cancelTitle')} onClick={p.onCancel}>
              {t('cad.panel.cancel')}
            </button>
          </>
        ) : p.state.kind === 'cancelled' ? (
          <span>{t('cad.align.cancelled')}</span>
        ) : p.state.kind === 'error' ? (
          <span className="cad-viewer-align-error">{t('cad.align.failed', { error: p.state.message })}</span>
        ) : (
          <>
            {p.results.map(({ mark, info, stats: s }) => {
              const reports = info?.method === 'datum' ? (info.datums ?? {}) : {};
              return (
                <span key={mark} className="cad-viewer-align-model">
                  {info && (
                    <span>
                      {mark} {t(`cad.align.method.${info.method}` as MessageKey)}
                      {info.method === 'datum' && info.datum_mode ? ` (${t(`cad.align.mode.${info.datum_mode}` as MessageKey)})` : ''}
                      {typeof info.rms === 'number' ? `  RMS ${fmtNum(info.rms)}` : ''}
                    </span>
                  )}
                  {DATUM_NAMES.map((n) => {
                    const r = reports[n];
                    if (!r) return null;
                    const name = datumLabel(n, t);
                    if (r.type === 'hole' && r.found === false)
                      return (
                        <span key={`hole-${n}`} className="cad-viewer-align-error">
                          {t('cad.align.holeNotFound', { name, search: fmtNum(r.search ?? NaN) })}
                        </span>
                      );
                    if (r.type !== 'hole') {
                      if (!datumFailed(r, p.tolerance)) return null;
                      return (
                        <span key={`pad-${n}`} className="cad-viewer-align-error">
                          {t('cad.align.padFailed', { name, mean: fmtNum(r.mean ?? NaN), tolerance: fmtNum(p.tolerance) })}
                        </span>
                      );
                    }
                    return (
                      <span key={`hole-${n}`} className={r.pin_larger_than_hole || datumFailed(r, p.tolerance) ? 'cad-viewer-align-error' : undefined}>
                        {r.pin_larger_than_hole
                          ? t('cad.align.holePinLarger', { name, pin: fmtNum(r.pin ?? NaN), hole: fmtNum(r.diameter ?? NaN) })
                          : typeof r.interference === 'number'
                          ? t(typeof r.nominal_diameter === 'number' ? 'cad.align.holeResultEdgeRound' : 'cad.align.holeResultEdge', {
                              name,
                              offset: fmtNum(r.offset ?? NaN),
                              clearance: fmtNum(r.clearance ?? NaN),
                              interference: fmtNum(r.interference),
                              nominal: fmtNum(r.nominal_diameter ?? NaN),
                              range: fmtNum(r.edge_range ?? NaN)
                            })
                          : r.shape
                          ? t('cad.align.holeResultProfile', { name, offset: fmtNum(r.offset ?? NaN), clearance: fmtNum(r.clearance ?? NaN) })
                          : t('cad.align.holeResult', {
                              name,
                              offset: fmtNum(r.offset ?? NaN),
                              clearance: fmtNum(r.clearance ?? NaN),
                              nominal: fmtNum(r.nominal_diameter ?? NaN)
                            })}
                      </span>
                    );
                  })}
                  {s && (
                    <span>
                      {info ? '' : `${mark} `}
                      {t('cad.align.stats', {
                        mean: fmtNum(s.mean ?? NaN),
                        std: fmtNum(s.std ?? NaN),
                        min: fmtNum(s.min ?? NaN),
                        max: fmtNum(s.max ?? NaN),
                        within: pct(s.within_tolerance_ratio)
                      })}
                    </span>
                  )}
                </span>
              );
            })}
          </>
        )}
      </div>
    </div>
  );
}
