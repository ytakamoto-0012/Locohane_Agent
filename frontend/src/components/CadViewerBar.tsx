import { useCallback, useEffect, useMemo, useRef, useState, type FocusEvent as ReactFocusEvent, type MutableRefObject, type PointerEvent as ReactPointerEvent, type ReactElement } from 'react';
import { BACKEND_URL, chatApi, sessionIdState, useChatData, useValue, type IAction } from '../chat';
import { useI18n } from '../i18n';
import type { MessageKey } from '../i18n/messages';
import {
  CAD_DATA_FORMAT,
  attributeColor,
  connectedFaces,
  decodeFloat32,
  decodeInt16,
  decodeUint32,
  fetchCadFloat32,
  fetchCadPackage,
  hasFaceAngles,
  isMatrix4,
  dropUnchangedPartColors,
  effectiveColor,
  featureSizeLabel,
  holeGroup,
  itemsOf,
  partOf,
  pmiById,
  pmiTargets,
  replaceTopology,
  rgbText,
  sameSelection,
  selectionKey,
  toLocalPoint,
  toLocalVector,
  type BoxMode,
  type CadAlignmentInfo,
  type CadBuffer,
  type CadColorOverrides,
  type CadData,
  type CadDeviationStats,
  type CadItemInfo,
  type CadKind,
  type CadLocalAxis,
  type CadSavedHistory,
  type CadSelection,
  type CadTopology,
  type CadViewerProps,
  DATUM_NAMES,
  isHoleDatum,
  datumFailed,
  type DatumMode,
  type BestfitSide,
  type DatumName,
  type Datums,
  type DatumScenePick,
  MODEL_MARKS,
  splitGrid,
  splitLayoutsFor,
  type SplitLayout,
  flipFacesInData
} from './cad/cadData';
import type { CadScene, CadSceneColors, ViewName } from './cad/CadScene';
import { applyView, captureView, type SavedView } from './cad/savedViews';
import {
  MEASURE_TOOLS,
  PICKS_NEEDED,
  fmtNum,
  fmtScalar,
  isPlane,
  measure,
  measureLabel,
  type CadMeasurement,
  type MeasureError,
  type MeasurePick,
  type MeasureResult,
  type MeasureTool,
  type Vec3
} from './cad/measure';
import { CadSidebar } from './cad/CadSidebar';
import { CadAiPanel, type CadAiBusy, type CadAiFile, type CadAiHandoff } from './cad/CadAiPanel';
import { getAiCarry, putAiCarry } from './cad/aiCarry';
import {
  buildAiContext,
  CLIENT_OPS,
  featureMatches,
  featureSummary,
  filterIds,
  itemSummary,
  logForAi,
  panelForAi,
  toHex,
  zebraForAi,
  type AiAction,
  type AiLogEntry,
  type AiMatchContext,
  type AiStep,
  type AiWhere
} from './cad/aiOps';
import { NumberInput } from './cad/NumberInput';
import { MAX_SECTION_TILT, SECTION_LINE_COLORS, sectionInPlaneAxes, sectionOffsetRange, type SectionSettings } from './cad/sectionPlane';
import type { CadAttributeEdits } from './cad/CadStepPanel';
import { restoreHistory, serializeHistory, type EditSnapshot } from './cad/editHistory';
import {
  AlignRow,
  AnalysisSettingsRow,
  datumLabel,
  isPanelMode,
  PanelCheckRow,
  ScalarLegend,
  type AlignState,
  type AnalysisMode,
  type OutOfRangeState,
  type PanelCheckState,
  type RangeState
} from './cad/CadAnalysisPanel';
import { normalsFromInt16, type PanelCheckKind, type PanelCheckSettings, type PanelPatch } from './cad/panelInspection';
import { loadExpanded, loadViewerMemory, sameKind, saveExpanded, saveViewerMemory, shapeSignature, viewerMemoryKey, type ViewerMemory } from './cad/viewerMemory';
import { PanelComputePool, meshFingerprint, panelResultCache, settingsKey, transformKey, type PanelJobSpec, type PanelModelMesh, type PanelResult } from './cad/panelCompute';
import { autoRange, BACK_FACE_COLOR, clampLineWidth, CURVATURE_KINDS, defaultZebra, defaultZebraLightPlacement, defaultZebraLightSize, curvatureValues, DEFAULT_OUT_OF_RANGE, MAX_DOME_PITCH_DEG, migrateZebra, MIN_DOME_PITCH_DEG, normalizeGlossLightDeg, normalizeGlossLightTiltDeg, normalizeGlossDiffuse, ZEBRA_OVERLAY_KINDS, type CurvatureKind, type SurfaceDisplay, type ZebraOverlay, type ZebraOverlayKind, type ZebraSettings } from './cad/surfaceShading';

const KIND_LABEL: Record<CadKind, MessageKey> = {
  face: 'cad.kind.face',
  edge: 'cad.kind.edge',
  vertex: 'cad.kind.vertex',
  part: 'cad.kind.part',
  hole: 'cad.kind.hole',
  outer: 'cad.kind.outer'
};
// 平面の 1 つめの軸が右・2 つめの軸が上。'+' は平面の法線（1 つめ × 2 つめ）の正の側から、'-' は裏側から見る。
const VIEWS: ViewName[] = ['xy+', 'yz+', 'zx+', 'xy-', 'yz-', 'zx-'];
const BOX_MODES: { id: BoxMode; label: MessageKey; title: MessageKey }[] = [
  { id: 'off', label: 'cad.box.off', title: 'cad.box.offTitle' },
  { id: 'window', label: 'cad.box.window', title: 'cad.box.windowTitle' },
  { id: 'crossing', label: 'cad.box.crossing', title: 'cad.box.crossingTitle' }
];

// 覚えておく計測の数の上限（古いものから消す。src/tools/cad_viewer.py の _MEASUREMENTS_MAX と同じ）。
const MEASUREMENTS_MAX = 50;
// 「スクリーンショット」で撮る画面の長辺の上限（ピクセル。画面がこれより小さければ画面の大きさのまま）。
const SCREENSHOT_MAX_LONG_SIDE = 4096;

// 要素の情報のうち、点（位置）と向きの項目（比較モデルの要素を ① の座標にするとき変換する）。
// （円錐の apex・球の sphereCenter も計測の R に使うので変換する。動かさないと位置合わせ後の値が狂う。）
const INFO_POINT_KEYS = ['center', 'axisOrigin', 'circleCenter', 'sphereCenter', 'apex', 'axisStart', 'axisEnd', 'start', 'end', 'point', 'location'];
const INFO_VECTOR_KEYS = ['normal', 'axisDirection', 'direction', 'xDirection'];

/** 要素の情報の点・向きを、4×4 の変換 T（行ごと）で動かした写し。 */
function transformInfo(info: CadItemInfo, T: number[][]): CadItemInfo {
  const out: Record<string, unknown> = { ...info };
  const apply = (v: unknown, w: number): number[] | null => {
    if (!Array.isArray(v) || v.length !== 3 || !v.every((x) => typeof x === 'number')) return null;
    return [0, 1, 2].map((r) => T[r][0] * v[0] + T[r][1] * v[1] + T[r][2] * v[2] + T[r][3] * w);
  };
  for (const k of INFO_POINT_KEYS) {
    const p = apply(out[k], 1);
    if (p) out[k] = p;
  }
  for (const k of INFO_VECTOR_KEYS) {
    const p = apply(out[k], 0);
    if (p) out[k] = p;
  }
  return out as unknown as CadItemInfo;
}

/** 計測の一覧に出す説明（ツールチップ。距離は各軸の成分も。座標・成分はローカル座標系のときはその軸の値）。 */
function measureTitle(m: CadMeasurement, t: (k: MessageKey) => string, axis: CadLocalAxis | null): string {
  const parts = [`${t(`cad.measure.tool.${m.tool}` as MessageKey)}  ${measureLabel(m, axis)}`];
  const delta = m.result.delta;
  if (Array.isArray(delta)) {
    const d = toLocalVector(axis, delta.map(Number));
    const names = axis ? ["ΔX'", "ΔY'", "ΔZ'"] : ['ΔX', 'ΔY', 'ΔZ'];
    parts.push(names.map((k, i) => `${k} ${fmtNum(d[i])}`).join('  '));
  }
  if (m.approximate) parts.push(t('cad.measure.approx'));
  return parts.join('\n');
}

/** 確定時に返す、変えた色（キーは ID の文字列）。 */
export interface CadColorChanges {
  faces: Record<string, string | null>;
  parts: Record<string, string | null>;
}

/** 画面のテーマ（ライト / ダーク）から 3D 表示の色を決める。 */
function sceneColors(): CadSceneColors {
  const dark = document.documentElement.dataset.theme === 'dark';
  return {
    background: dark ? '#17171a' : '#f7f7f9',
    // 非表示領域は青みのある背景にして、ふだんの画面と見分けられるようにする。
    hiddenBackground: dark ? '#14202e' : '#e3ecf7',
    face: dark ? '#8d93a0' : '#b9bfcb',
    edge: dark ? '#e4e4ea' : '#2b2c31',
    vertex: dark ? '#f0f0f4' : '#1f2023',
    // 選択はオレンジで目立たせ、ホバーはそれと見分けられる水色にする。
    hover: '#1fb6d4',
    selected: SELECTED_COLOR,
    // PMI は CAD の注記と同じく背景に対して最も読みやすい色（styles.css の .cad-viewer-pmi-* と同じ）。
    pmi: dark ? '#ffffff' : '#000000'
  };
}

/**
 * 比較するときの、① 基準モデルと ②③④ 比較モデルの初めの色（① 緑・② 赤・③ 青・④ 黄）。選択のオレンジ・ホバーの水色・
 * 計測の紫と見分けられ、重ねても区別しやすい色にしてある。
 */
const COMPARE_COLORS = ['#2fa84f', '#e5484d', '#3e7bfa', '#e0b000'];

/** 選んだ要素の色（3D 表示・選択中タグ・部品ツリーで共通。styles.css の --cad-selected と同じ値）。 */
const SELECTED_COLOR = '#ff7a00';

/** スマホなど狭い画面の条件（styles.css の 3D ビューアのスマホ向け @media と同じ境目。横向きの低い画面も含む）。 */
const NARROW_QUERY = '(max-width: 768px), (max-height: 500px) and (orientation: landscape)';

type ToolbarGroup = 'select' | 'view';
/** 上のメニューのまとまりを、マウスを乗せてから開く・外れてから閉じるまでの時間（ミリ秒）。 */
const HOVER_OPEN_MS = 100;
const HOVER_CLOSE_MS = 350;

function isNarrowScreen(): boolean {
  return typeof window !== 'undefined' && window.matchMedia?.(NARROW_QUERY).matches === true;
}

/** 狭い画面か。画面の回転などで変わったら描き直す。 */
function useNarrowScreen(): boolean {
  const [narrow, setNarrow] = useState(isNarrowScreen);
  useEffect(() => {
    const mq = window.matchMedia?.(NARROW_QUERY);
    if (!mq) return;
    const onChange = () => setNarrow(mq.matches);
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);
  return narrow;
}

function fmt(n: unknown): string {
  return typeof n === 'number' ? String(Math.round(n * 1000) / 1000) : '';
}

/** 面の属する穴・ボスと、付いた PMI の短い説明（例: 「穴 ⌀5 通し」「⌀10 +0.1/-0.05」）。 */
function extraInfo(item: CadItemInfo, data: CadData | undefined, t: (k: MessageKey) => string): string[] {
  if (!data) return [];
  const out: string[] = [];
  const feat = typeof item.feature === 'string' ? data.features?.find((f) => f.id === item.feature) : undefined;
  if (feat) {
    const kind = feat.type === 'hole' ? t('cad.info.feature') : t('cad.info.boss');
    const extra = feat.type === 'hole' ? ` ${feat.through ? t('cad.info.through') : `${t('cad.info.blind')} ${fmt(feat.depth)}`}` : '';
    out.push(`${kind} ${featureSizeLabel(feat)}${extra}`);
  }
  const ids = Array.isArray(item.pmi) ? (item.pmi as string[]) : [];
  if (ids.length) {
    const byId = pmiById(data);
    out.push(...ids.slice(0, 3).map((id) => byId.get(id)?.text ?? id));
  }
  return out;
}

/**
 * ホバー中・選択中の要素の短い説明（例: 「面 #3 PLANE 面積 600 RGB(200, 0, 0) >Z」）。
 * axis（ローカル座標系）を渡すと、点・穴の中心と法線をその座標系で出す。
 */
function describe(
  item: CadItemInfo | undefined,
  label: string,
  color: string | null,
  t: (k: MessageKey) => string,
  data?: CadData,
  axis: CadLocalAxis | null = null
): string {
  if (!item) return label;
  const parts = [label];
  const xyz = (v: number[]) => `(${v.map(fmt).join(', ')})`;
  if (item.kind === 'part') parts.push(item.path ?? item.name ?? '');
  else if (item.geomType && item.kind !== 'hole' && item.kind !== 'outer') parts.push(item.geomType);
  if (item.kind === 'outer') {
    if (typeof item.perimeter === 'number') parts.push(`${t('cad.info.length')} ${fmt(item.perimeter)}`);
    if (item.center) parts.push(xyz(toLocalPoint(axis, item.center)));
    return parts.filter(Boolean).join('  ');
  }
  if (item.kind === 'hole') {
    // 閉じた形の穴の口は形と大きさ（□20×10 等）と、通し・止まり。
    if (typeof item.shape === 'string') parts.push(featureSizeLabel(item as Parameters<typeof featureSizeLabel>[0]));
    else if (typeof item.diameter === 'number') parts.push(`${t('cad.info.diameter')}${fmt(item.diameter)}`);
    if (typeof item.through === 'boolean') parts.push(item.through ? t('cad.info.through') : t('cad.info.blind'));
    if (item.center) parts.push(xyz(toLocalPoint(axis, item.center)));
    if (item.normal) parts.push(`${t('cad.info.normal')} ${xyz(toLocalVector(axis, item.normal))}`);
    return parts.filter(Boolean).join('  ');
  }
  if (item.area !== undefined) parts.push(`${t('cad.info.area')} ${fmt(item.area)}`);
  if (item.length !== undefined) parts.push(`${t('cad.info.length')} ${fmt(item.length)}`);
  if (item.radius !== undefined) parts.push(`R ${fmt(item.radius)}`);
  if (item.point) parts.push(xyz(toLocalPoint(axis, item.point)));
  if (item.free) parts.push(t('cad.info.free'));
  if (color) parts.push(rgbText(color));
  const sel = item.selectors?.[0] ?? item.meshHints?.[0];
  if (sel) parts.push(sel);
  parts.push(...extraInfo(item, data, t));
  return parts.filter(Boolean).join('  ');
}

/**
 * show_cad_viewer（src/tools/cad_viewer.py）専用の表示コンポーネント。
 * backend では cl.AskElementMessage（spec.type === 'element'）として届く。name が "CadViewer" の
 * カスタム要素の props（question / select / data）から 3D ビューアを描き、確定時に askUser.callback へ
 * { submitted: true, selected: [{ kind, id }], colors: { faces, parts } }、閉じたときは { submitted: false } を返す。
 * AskFormBar（labels）・AskChoiceFormBar（choices）とは props の形で排他になる。
 */
export function CadViewerBar() {
  const { askUser, elements } = useChatData();
  const element =
    askUser?.spec.type === 'element'
      ? elements.find((e) => e.type === 'custom' && e.id === askUser.spec.element_id && e.name === 'CadViewer')
      : undefined;
  const props = element?.type === 'custom' ? (element.props as CadViewerProps) : undefined;
  // 答えを待つ期限（backend の [cad_viewer] timeout_seconds）は、要素が届いた時点から数える（backend は送った時点から
  // 待ち始める）。ビューア用データを読み終えてから数えると、大きなモデルでは読み込みの時間だけ残り時間が長く出ていた。
  // 出し直したとき（要素の ID が変わる）はそこから数え直す。
  const timeoutSeconds = props?.timeout_seconds ?? 0;
  const deadlineAt = useMemo(
    () => (timeoutSeconds > 0 ? Date.now() + timeoutSeconds * 1000 : 0),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 要素が変わったときだけ数え直す
    [element?.id]
  );
  if (!askUser || !element || !props) return null;
  const panel = (data: CadData) => (
    <CadViewerPanel
      key={element.id}
      question={props.question ?? ''}
      kinds={props.select?.length ? props.select : ['face']}
      initialKind={props.initial_kind}
      data={data}
      dataId={props.data_id ?? ''}
      saveId={props.save_id ?? ''}
      screenshotLongSide={props.screenshot_long_side ?? 0}
      holeAngleDefault={props.hole_normal_angle_deg ?? 3}
      holeSizeDefault={props.hole_size_tolerance ?? 0.3}
      connectedAngleDefault={props.connected_face_angle_deg ?? 0}
      sewDefault={props.sew_tolerance ?? 0.5}
      deadlineAt={deadlineAt}
      canAlign={!!props.can_align}
      deviationToleranceDefault={props.deviation_tolerance ?? data.comparisons?.find((c) => c.deviation?.tolerance)?.deviation?.tolerance ?? 0.1}
      datumPadRadiusDefault={defaultPadRadius(props.datum_pad_radius, data)}
      holeEdgeFitDefault={Math.min(1, Math.max(0, props.datum_hole_edge_fit ?? 0))}
      holeEdgeSigmaDefault={Math.max(0, props.datum_hole_edge_sigma ?? 3)}
      stepSchemaDefault={asStepSchema(props.step_write_schema)}
      aiEnabled={!!props.ai_enabled && !!props.save_id}
      aiMaxRounds={Math.max(1, props.ai_max_rounds ?? 100)}
      aiInstruction={props.ai_instruction?.trim() ?? ''}
      aiReturnResult={!!props.ai_return_result}
      aiCarryId={props.ai_carry}
      aiNote={props.ai_note ?? ''}
      canGoBack={!!props.can_go_back && !!props.save_id}
      onSubmit={(selected, colors, message, view, screenshot, measurements) =>
        askUser.callback({
          submitted: true,
          // 面の一部の三角形（tris）は位置合わせだけに使うので、AI へは要素の ID だけを返す（数万件になりうる）。
          selected: selected.map((s) => ({ kind: s.kind, id: s.id, ...(s.model ? { model: s.model } : {}) })),
          colors,
          message,
          ...view,
          ...(screenshot ? { screenshot } : {}),
          ...(measurements.length ? { measurements } : {})
        })
      }
      onSwap={(model, carryId) => askUser.callback({ submitted: false, selected: [], swap_models: model, ai_carry: carryId })}
      onOpenModel={(openId, colors, view, carryId) =>
        askUser.callback({ submitted: false, selected: [], open_model: openId, colors, ...view, ai_carry: carryId })
      }
    />
  );
  if (props.data_id) {
    // ビューア用データは props に入っておらず、HTTP で取りに行く（src/tools/cad_viewer.py の _VIEWER_PACKAGES）。
    // 読み込めなかった・読み込み中に閉じたときは、表示の状態を返さない（backend は自動保存をせずに LLM へ伝える）。
    return (
      <CadViewerLoader
        key={element.id}
        dataId={props.data_id}
        question={props.question ?? ''}
        onClose={(loadError) =>
          askUser.callback(
            loadError ? { submitted: false, selected: [], load_error: loadError } : { submitted: false, selected: [], load_cancelled: true }
          )
        }
      >
        {panel}
      </CadViewerLoader>
    );
  }
  if (!props.data || props.data.format !== CAD_DATA_FORMAT) return null;
  return panel(props.data);
}

type LoadState = { kind: 'loading' } | { kind: 'ready'; data: CadData } | { kind: 'error'; error: string };

/** ビューア用データ（app.py の GET /locohane/cad/data/{id}）を取ってきてから、ビューアを出す。 */
function CadViewerLoader({
  dataId,
  question,
  onClose,
  children
}: {
  dataId: string;
  question: string;
  /** loadError: 読み込めなかった理由（読み込み中にキャンセルしたときは null）。 */
  onClose: (loadError: string | null) => void;
  children: (data: CadData) => ReactElement;
}) {
  const { t } = useI18n();
  const [state, setState] = useState<LoadState>({ kind: 'loading' });
  useEffect(() => {
    const controller = new AbortController();
    setState({ kind: 'loading' });
    fetchCadPackage(BACKEND_URL, dataId, controller.signal)
      .then((data) => {
        if (data.format !== CAD_DATA_FORMAT) throw new Error(`unexpected viewer data format ${String(data.format)}`);
        setState({ kind: 'ready', data });
      })
      .catch((e: unknown) => {
        if (controller.signal.aborted) return;
        setState({ kind: 'error', error: e instanceof Error ? `${e.name}: ${e.message}` : String(e) });
      });
    return () => controller.abort();
  }, [dataId]);
  if (state.kind === 'ready') return children(state.data);
  return (
    <div className="ask-form-bar cad-viewer-bar">
      {question && <div className="ask-form-question">{question}</div>}
      <div className="cad-viewer-host">
        <div className="cad-viewer-overlay" role="status">
          {state.kind === 'loading' ? t('cad.loadingData') : t('cad.loadFailed', { error: state.error })}
        </div>
      </div>
      <div className="ask-form-actions">
        <button type="button" className="ask-form-cancel" onClick={() => onClose(state.kind === 'error' ? state.error : null)}>
          {t('cad.close')}
        </button>
      </div>
    </div>
  );
}

interface PanelProps {
  question: string;
  kinds: CadKind[];
  /** 開いたときに選んでおく種類（無ければ kinds の先頭）。 */
  initialKind?: CadKind;
  data: CadData;
  /** ビューア用データの ID（app.py の GET /locohane/cad/data/{id}）。ゼブラ・曲率のデータを後から作ったら取り直す。 */
  dataId: string;
  saveId: string;
  screenshotLongSide: number;
  /** 穴にマウスを乗せたとき、同じ向きとしてまとめる法線の角度差の初めの値（度）。 */
  holeAngleDefault: number;
  /** 穴をまとめるときの穴サイズ誤差の初めの値（モデルの単位。0 以下なら初めは条件を外す）。 */
  holeSizeDefault: number;
  /** 「連続面」の折れ角の上限の初めの値（度。0 以下なら初めは条件を外す）。 */
  connectedAngleDefault: number;
  /** 「縫合」の欄の初めの値（モデルの単位）。 */
  sewDefault: number;
  /** backend が答えを待つ期限（Date.now() の値。0 = 無期限）。残りが少なくなったら残り時間を出す。 */
  deadlineAt: number;
  /** 基準モデルとの位置合わせをやり直せるか（app.py の cad_viewer_align）。 */
  canAlign: boolean;
  /** 偏差の公差（±）の初めの値。 */
  deviationToleranceDefault: number;
  /** 点のデータムの当て面の半径の初めの値（モデルの単位）。 */
  datumPadRadiusDefault: number;
  /** 基準穴の縁の位置の係数（0 = 先端〜1 = いちばん奥）と、縁の当てはめに使う点（標準偏差の倍数、0 で全点）の初めの値。 */
  holeEdgeFitDefault: number;
  holeEdgeSigmaDefault: number;
  /** 「保存」の STEP のバージョンの初めの値。 */
  stepSchemaDefault: StepSchema;
  /** 右のパネルの AI（app.py の cad_viewer_ai）を出すか。 */
  aiEnabled: boolean;
  /** 1 回の指示で AI が「操作 → 結果を見る」を繰り返す上限。 */
  aiMaxRounds: number;
  /** メインの AI が任せた指示（空でなければ、ビューアの準備ができたらすぐ AI に実行させる）。 */
  aiInstruction: string;
  /** aiInstruction を AI が終えたら、結果をメインの AI へ返すよう利用者に確かめるか。 */
  aiReturnResult: boolean;
  /** 開き直したビューア: 前のビューアから続けるやり取り（cad/aiCarry.ts）と、その後ろに足す結果。 */
  aiCarryId?: string;
  aiNote: string;
  /** 「前のモデル」で戻れるか。 */
  canGoBack: boolean;
  /**
   * message: 利用者がメインの AI へ引き継いだ依頼（ビューアの AI の handoff 操作。無ければ空）。screenshot: 指示があるときだけ撮った今の画面
   * （PNG の data URL）。measurements: ビューアで測った結果。
   */
  onSubmit: (
    selected: CadSelection[],
    colors: CadColorChanges,
    message: string,
    view: CadViewState,
    screenshot: string | null,
    measurements: MeasureResult[]
  ) => void;
  /** 比較モデル model（0 = ②）を ① にして開き直す（backend が役割を入れ替えたビューア用データを作り、ビューアを出し直す）。 */
  /** model: 「① にする」で選んだ比較モデルの位置（0 = ②）。配列はビューアの AI の reorder_models の新しい並び（0 = ①）。 */
  /** carryId: 開き直したビューアへ渡す AI とのやり取り（cad/aiCarry.ts）。 */
  onSwap: (model: number | number[], carryId: string) => void;
  /** backend が読み込んでおいたモデル（openId）で開き直す。colors・view は今のモデルを「前のモデル」として残すために渡す。 */
  onOpenModel: (openId: string, colors: CadColorChanges, view: CadViewState, carryId: string) => void;
}

/** 確定・閉じる・保存のときに返す表示の状態（backend は変更があればビューア用データに反映して自動で保存する）。 */
interface CadViewState {
  hidden_parts: number[];
  visible: { face: boolean; edge: boolean; vertex: boolean };
  /** STEP の属性を編集した製品（製品名 → 編集後の一覧）。編集が無ければ入れない。 */
  attributes?: CadAttributeEdits;
  /** 元に戻す・やり直すの履歴（backend はビューア用データの viewState.history に入れる）。戻れる時点が無ければ入れない。 */
  history?: CadSavedHistory;
  /** 「座標系」で選んでいたローカル座標系（data.localAxes の ID）。ワールドなら入れない。 */
  local_axis?: number;
  /** local_axis が比較モデル（②③④）の座標系のとき、① の座標に動かしたもの。 */
  local_axis_def?: CadLocalAxis;
  /** 「縫合」で穴・外周を求め直した（backend は求め直したデータを自動で保存する）。 */
  sewn?: boolean;
  /** 「法線を反転」「法線をそろえる」で面の表裏を変えた（backend は変えたデータを自動で保存する）。 */
  normals_changed?: boolean;
  /** 基準モデルとの偏差の公差（±）。基準モデルがあるときだけ（backend は統計をこの公差で求める）。 */
  deviation_tolerance?: number;
  /** 右のパネルの AI とのやり取り（確定のときだけ。backend はメインの AI へ伝える）。 */
  ai_log?: { role: 'user' | 'ai' | 'result'; text: string }[];
  /** メインの AI が任せた指示を AI が終え、利用者が結果を返すのを認めた。 */
  ai_task_done?: boolean;
}

/** 点のデータムの当て面の半径の初めの値。設定が 0 以下なら形の対角線の 1/50（src/cad/align.py の PAD_RADIUS_RATIO）を 2 桁に丸める。 */
function defaultPadRadius(setting: number | undefined, data: CadData): number {
  if (typeof setting === 'number' && setting > 0) return setting;
  const s = data.bbox?.size ?? [];
  const diag = Math.hypot(s[0] ?? 0, s[1] ?? 0, s[2] ?? 0) || 1;
  return Number((diag / 50).toPrecision(2));
}

// 残り時間を出し始める秒数（3D ビューア専用のタイムアウトの残りがこれを切ったら出す）。
const TIMEOUT_WARN_SECONDS = 300;

/**
 * 範囲選択で選んだ面の一部（tris）を今の選択に足す・引く。同じ ① の面は三角形を合わせ、面の三角形がすべてそろえば面全体にする
 * （tris を外す）。引いて三角形が残らなければ選択から外す。
 */
function mergePartialFaces(cur: CadSelection[], items: CadSelection[], remove: boolean, faceRanges: [number, number][]): CadSelection[] {
  const isBaseFace = (s: CadSelection) => s.kind === 'face' && !s.model;
  const trisOf = (s: CadSelection): number[] => {
    if (s.tris) return s.tris;
    const [start, count] = faceRanges[s.id] ?? [0, 0];
    return Array.from({ length: count }, (_, k) => start + k);
  };
  const picked = new Map<number, CadSelection>();
  for (const i of items) if (isBaseFace(i)) picked.set(i.id, i);
  const done = new Set<number>();
  const out: CadSelection[] = [];
  for (const s of cur) {
    const p = isBaseFace(s) ? picked.get(s.id) : undefined;
    if (!p) {
      out.push(s);
      continue;
    }
    done.add(s.id);
    const count = faceRanges[s.id]?.[1] ?? 0;
    let tris: Set<number>;
    if (remove) {
      if (!p.tris) continue; // 面全体を引いた
      tris = new Set(trisOf(s));
      for (const t of p.tris) tris.delete(t);
    } else {
      if (!s.tris || !p.tris) {
        out.push({ kind: 'face', id: s.id });
        continue;
      }
      tris = new Set([...s.tris, ...p.tris]);
    }
    if (!tris.size) continue;
    out.push(tris.size >= count ? { kind: 'face', id: s.id } : { kind: 'face', id: s.id, tris: [...tris].sort((a, b) => a - b) });
  }
  if (!remove) for (const i of items) if (!isBaseFace(i) || !done.has(i.id)) out.push(i);
  return out;
}

/** 選んだ ① の面の三角形を、[先頭, 数] の連続した並びにする（src/tools/cad_viewer.py の _triangle_runs）。面の一部が無ければ null。 */
function triangleRuns(selection: CadSelection[], faceRanges: [number, number][]): [number, number][] | null {
  const faces = selection.filter((s) => s.kind === 'face' && !s.model);
  if (!faces.some((s) => s.tris)) return null;
  const runs: [number, number][] = [];
  for (const s of faces) {
    if (!s.tris) {
      const [start, count] = faceRanges[s.id] ?? [0, 0];
      if (count) runs.push([start, count]);
      continue;
    }
    for (const t of s.tris) {
      const last = runs[runs.length - 1];
      if (last && last[0] + last[1] === t) last[1]++;
      else runs.push([t, 1]);
    }
  }
  return runs;
}

function initialHiddenParts(data: CadData): Set<number> {
  // 「保存」したデータは保存したときの表示に戻す。それ以外は、DXF で非表示・フリーズのレイヤーを
  // 最初から隠す（CAD で開いたときと同じ見え方）。
  if (data.viewState?.hiddenParts) return new Set(data.viewState.hiddenParts);
  return new Set((data.parts ?? []).filter((p) => p.layer && (p.layer.off || p.layer.frozen)).map((p) => p.id));
}

/** 元に戻す・やり直すの対象（選択・変えた色・隠した部品・種類ごとの表示・属性の編集）。カメラの向きは含めない。 */
// 覚えておく変更の数の上限（古いものから捨てる）。
const HISTORY_LIMIT = 200;
// 属性の入力欄を続けて打った変更は、この時間（ミリ秒）内なら 1 回の変更にまとめる（1 文字ずつ戻らないように）。
const HISTORY_MERGE_MS = 1000;

function changedKeys(a: EditSnapshot, b: EditSnapshot): string {
  return (Object.keys(a) as (keyof EditSnapshot)[]).filter((k) => a[k] !== b[k]).join(',');
}

/**
 * 編集の履歴。state が変わるたびに変わる前の状態を積み、undo / redo で apply に渡して戻す。
 * 各 state は変更のたびに新しいオブジェクトになる（React の state の作法）ので、参照の違いで変更を見分ける。
 */
function useEditHistory(state: EditSnapshot, apply: (s: EditSnapshot) => void, initial?: () => { past: EditSnapshot[]; future: EditSnapshot[] }) {
  // 自動保存・保存したデータを開き直したときは、前に開いていたときの履歴から始める（editHistory.ts の restoreHistory）。
  const seeded = useRef<{ past: EditSnapshot[]; future: EditSnapshot[] } | null>(null);
  if (seeded.current === null) seeded.current = initial?.() ?? { past: [], future: [] };
  const past = useRef<EditSnapshot[]>(seeded.current.past);
  const future = useRef<EditSnapshot[]>(seeded.current.future);
  const last = useRef<EditSnapshot>(state);
  const lastChange = useRef({ keys: '', at: 0 });
  const applyRef = useRef(apply);
  applyRef.current = apply;
  const [, setVersion] = useState(0);
  const { selection, colors, hiddenParts, hiddenItems, kindVisible, attributeEdits } = state;

  useEffect(() => {
    const cur: EditSnapshot = { selection, colors, hiddenParts, hiddenItems, kindVisible, attributeEdits };
    const keys = changedKeys(cur, last.current);
    // 変更なし、または undo / redo で戻した状態そのもの（last を先に書き換えてある）。
    if (!keys) return;
    const now = Date.now();
    const merge = keys === 'attributeEdits' && lastChange.current.keys === keys && now - lastChange.current.at < HISTORY_MERGE_MS;
    if (!merge) {
      past.current.push(last.current);
      if (past.current.length > HISTORY_LIMIT) past.current.shift();
    }
    future.current = [];
    last.current = cur;
    lastChange.current = { keys, at: now };
    setVersion((v) => v + 1);
  }, [selection, colors, hiddenParts, hiddenItems, kindVisible, attributeEdits]);

  const step = useCallback((from: MutableRefObject<EditSnapshot[]>, to: MutableRefObject<EditSnapshot[]>) => {
    const target = from.current.pop();
    if (!target) return;
    to.current.push(last.current);
    last.current = target;
    lastChange.current = { keys: '', at: 0 };
    applyRef.current(target);
    setVersion((v) => v + 1);
  }, []);
  const undo = useCallback(() => step(past, future), [step]);
  const redo = useCallback(() => step(future, past), [step]);
  // 保存するときに履歴を読む（ビューア用データの viewState.history に入れる）。
  const entries = useCallback(() => ({ past: past.current, future: future.current, current: last.current }), []);
  // 履歴の各時点を書き換える（「縫合」で穴・外周の ID が変わったとき、古い ID の穴・外周を外す）。
  // 今の状態（last）も書き換えるので、呼んだ側は state を同じ fn で書き換えること（変更として積まないため）。
  const rewrite = useCallback((fn: (s: EditSnapshot) => EditSnapshot) => {
    past.current = past.current.map(fn);
    future.current = future.current.map(fn);
    last.current = fn(last.current);
    return last.current;
  }, []);
  const canUndo = past.current.length > 0;
  const canRedo = future.current.length > 0;
  return useMemo(() => ({ undo, redo, canUndo, canRedo, entries, rewrite }), [undo, redo, canUndo, canRedo, entries, rewrite]);
}

/** 穴・外周（ID が「縫合」で変わる）を選択・隠した要素から外した時点。 */
function withoutLoops(s: EditSnapshot): EditSnapshot {
  const loop = (k: string) => k === 'hole' || k === 'outer';
  const selection = s.selection.some((x) => loop(x.kind)) ? s.selection.filter((x) => !loop(x.kind)) : s.selection;
  const hiddenItems = [...s.hiddenItems].some((k) => loop(k.split(':')[0]))
    ? new Set([...s.hiddenItems].filter((k) => !loop(k.split(':')[0])))
    : s.hiddenItems;
  return selection === s.selection && hiddenItems === s.hiddenItems ? s : { ...s, selection, hiddenItems };
}

type SaveState ={ kind: 'idle' } | { kind: 'saving' } | { kind: 'saved'; path: string; notes: string[] } | { kind: 'error'; message: string };

/** CAD（B-rep）の形式（面が CAD の面。STL 等のメッシュの面は平らな領域のまとまり）。 */
const BREP_FORMATS = ['STEP', 'IGES', 'BREP', 'BIN', 'CADQUERY'];

/** 書き出せる形式（src/cad/export_model.py の export_formats と同じ。先頭が既定）。 */
type ExportFormat = 'step' | 'iges' | 'stl' | 'dxf';
function exportFormatsOf(d: { source?: { format?: string }; mesh?: { indices?: CadBuffer } } | null): ExportFormat[] {
  if (!d) return [];
  const fmt = d.source?.format ?? '';
  const mesh = !!d.mesh?.indices;
  if (BREP_FORMATS.includes(fmt)) return mesh ? ['step', 'iges', 'stl'] : ['step', 'iges'];
  if (fmt === 'DXF') return mesh ? ['dxf', 'stl'] : ['dxf'];
  return mesh || fmt === 'STL' ? ['stl'] : [];
}

/** 断面の位置を動かせる範囲（① の外接箱のその軸の範囲を、両側に 5% 広げたもの）。 */
/**
 * 断面で切るモデルをすべて含む外接箱（① と、読めた比較モデル ②③④ の外接箱の角を開いたときの位置合わせで ① の座標に移したもの）。
 * ビューアで位置を合わせ直した分は含まないので、範囲には少し余裕を持たせる（sectionRange）。
 */
function sectionBox(data: CadData): { min: number[]; max: number[] } {
  const min = [...(data.bbox?.min ?? [0, 0, 0])];
  const max = [...(data.bbox?.max ?? [0, 0, 0])];
  for (const c of data.comparisons ?? []) {
    const bb = c.error ? null : c.bbox;
    if (!bb?.min || !bb.max) continue;
    const T = c.deviation?.transform;
    for (let k = 0; k < 8; k++) {
      const p = [k & 1 ? bb.max[0] : bb.min[0], k & 2 ? bb.max[1] : bb.min[1], k & 4 ? bb.max[2] : bb.min[2]];
      const q = T?.length === 4 ? [0, 1, 2].map((r) => T[r][0] * p[0] + T[r][1] * p[1] + T[r][2] * p[2] + T[r][3]) : p;
      for (let i = 0; i < 3; i++) {
        if (Number.isFinite(q[i])) {
          min[i] = Math.min(min[i], q[i]);
          max[i] = Math.max(max[i], q[i]);
        }
      }
    }
  }
  return { min, max };
}

/** 断面の位置のスライダー・ドラッグの範囲（傾けた平面が、切るモデルすべての外接箱の角に触れるまで。少し外まで動かせる）。 */
function sectionRange(data: CadData, s: Pick<SectionSettings, 'axis' | 'tiltU' | 'tiltV'>): [number, number] {
  const box = sectionBox(data);
  const [lo, hi] = sectionOffsetRange(s, box.min, box.max);
  const pad = Math.max((hi - lo) * 0.05, 1e-6);
  return [lo - pad, hi + pad];
}

function clampSection(data: CadData, s: Pick<SectionSettings, 'axis' | 'tiltU' | 'tiltV'>, v: number): number {
  const [lo, hi] = sectionRange(data, s);
  return Math.min(hi, Math.max(lo, v));
}

/** STEP で書くときのスキーマ（src/tools/cad_viewer.py の _STEP_SCHEMAS。auto は元と同じ、元が STEP でない・版が分からなければ AP214）。 */
type StepSchema = 'auto' | 'AP203' | 'AP214' | 'AP242';
const STEP_SCHEMAS: StepSchema[] = ['auto', 'AP203', 'AP214', 'AP242'];
function asStepSchema(v: string | undefined): StepSchema {
  const hit = STEP_SCHEMAS.find((s) => s.toUpperCase() === (v ?? '').trim().toUpperCase());
  return hit ?? 'auto';
}

/** 3 点ゲージ・砥石のしきい値（±。この内側を緑で描く）の既定値（モデルの単位。外板の面ひずみはおよそ 0.01〜0.05mm で見える）。 */
// 位置合わせの計算中に進み具合を問い合わせる間隔（ミリ秒。app.py の cad_viewer_align_status）。
const ALIGN_POLL_MS = 400;

/** 位置合わせの進み具合の問い合わせ（cancel: true なら計算を止める）。 */
function alignStatusAction(payload: { save_id: string; cancel?: boolean }): IAction {
  return { id: '', name: 'cad_viewer_align_status', payload, label: '', tooltip: '', forId: '' };
}

const PANEL_THRESHOLD_DEFAULT = 0.01;

/** 単位行列（位置合わせの変換の無い比較モデル）。 */
const IDENTITY4 = [
  [1, 0, 0, 0],
  [0, 1, 0, 0],
  [0, 0, 1, 0],
  [0, 0, 0, 1]
];

/**
 * 3 点ゲージ・砥石・曲率の平滑化に渡す形（三角形・法線・形の識別）。faces なら面ごとの範囲も付ける。
 * format はビューア用データの source.format（B-rep の形式なら面を CAD の面として扱う。PanelMeshInput.brep）。
 */
function readPanelMesh(
  mesh: { positions: CadBuffer; indices: CadBuffer; faceRanges?: [number, number][] } | undefined,
  normals: CadBuffer | undefined,
  faces: boolean,
  format?: string
): PanelModelMesh | null {
  if (!mesh?.positions || !mesh.indices) return null;
  const positions = decodeFloat32(mesh.positions);
  const indices = decodeUint32(mesh.indices);
  return {
    positions,
    indices,
    normals: normalsFromInt16(decodeInt16(normals), positions.length / 3),
    faceRanges: faces ? (mesh.faceRanges ?? null) : null,
    brep: faces && BREP_FORMATS.includes(format ?? ''),
    key: meshFingerprint(positions, indices)
  };
}

/** 平滑化した曲率の結果（半径と形の組 → モデルごとの k1・k2。ビューアを開き直しても同じ組なら求め直さない。数は少しだけ覚える）。 */
const smoothedCurvatureCache = {
  map: new Map<string, (Float32Array | null)[]>(),
  get(key: string) {
    const v = this.map.get(key);
    if (v) {
      this.map.delete(key);
      this.map.set(key, v);
    }
    return v;
  },
  set(key: string, v: (Float32Array | null)[]) {
    this.map.delete(key);
    this.map.set(key, v);
    while (this.map.size > 6) this.map.delete(this.map.keys().next().value!);
  }
};

/** 3 点ゲージ・砥石の初めの設定（長さは 100。小さいモデルは対角線の 1/4。比較モデルに偏差があれば基準との差）。 */
function defaultPanelSettings(bbox: { min: number[]; max: number[] }, diff: boolean): Record<PanelCheckKind, PanelCheckSettings> {
  const d = Math.hypot(...bbox.max.map((v, i) => v - (bbox.min[i] ?? 0)));
  const length = Number.isFinite(d) && d > 0 && d < 400 ? Number((d / 4).toPrecision(1)) : 100;
  const common = {
    length,
    width: 0,
    side: 'low' as const,
    reference: diff ? ('deviation' as const) : ('shape' as const),
    lineDirection: null,
    edgeShrink: true,
    smoothRadius: 0
  };
  // 3 点ゲージのピッチはモデルの大きさによらず 25（砥石の長さはモデルの大きさから決める）。
  return { gauge: { ...common, length: 25, kind: 'gauge', direction: 'x' }, stoning: { ...common, kind: 'stoning', direction: 'auto' } };
}

/** 3D 表示に重ねる計算の進み具合（3 点ゲージ・砥石・位置合わせ・曲率の平滑化）。value が null なら準備中（バーは 0）。 */
type ProgressItem = { key: string; label: string; value: number | null };

function PanelProgress({ label, value }: { label: string; value: number | null }) {
  const { t } = useI18n();
  const pct = value === null ? 0 : Math.round(Math.max(0, Math.min(1, value)) * 100);
  return (
    <div className="cad-viewer-progress" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct}>
      <div className="cad-viewer-progress-text">{value === null ? t('cad.panel.preparing', { name: label }) : t('cad.panel.busy', { name: label, pct })}</div>
      <div className="cad-viewer-progress-track">
        <div className="cad-viewer-progress-fill" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

/** 値の並びをつなぐ（範囲の自動を全モデルの値で決めるため）。 */
function joinValues(list: (Float32Array | null)[]): Float32Array | null {
  const items = list.filter((v): v is Float32Array => !!v);
  if (items.length <= 1) return items[0] ?? null;
  const out = new Float32Array(items.reduce((n, v) => n + v.length, 0));
  let at = 0;
  for (const v of items) {
    out.set(v, at);
    at += v.length;
  }
  return out;
}

function CadViewerPanel({
  question,
  kinds,
  initialKind,
  data: initialData,
  dataId,
  saveId,
  screenshotLongSide,
  holeAngleDefault,
  holeSizeDefault,
  connectedAngleDefault,
  sewDefault,
  deadlineAt,
  canAlign,
  deviationToleranceDefault,
  datumPadRadiusDefault,
  holeEdgeFitDefault,
  holeEdgeSigmaDefault,
  stepSchemaDefault,
  aiEnabled,
  aiMaxRounds,
  aiInstruction,
  aiReturnResult,
  aiCarryId,
  aiNote,
  canGoBack,
  onSubmit,
  onSwap,
  onOpenModel
}: PanelProps) {
  const { t } = useI18n();
  const sessionId = useValue(sessionIdState);
  // ビューア用データ。CAD のゼブラ・曲率のデータを開くときに作らなかったとき（analysisDeferred）は、ゼブラ・曲率等を選んだら
  // backend に作らせて取り直したデータに置き換える（面・エッジ・頂点・部品の ID は同じ。loadSurfaceAnalysis）。
  const [data, setData] = useState(initialData);
  const [saveState, setSaveState] = useState<SaveState>({ kind: 'idle' });
  // 確定・キャンセル・入れ替えを押した後、backend がビューアを閉じるまでの間（二度押しを防ぎ、処理中と分かるようにする）。
  const [closing, setClosing] = useState<'submit' | 'swap' | 'open' | null>(null);
  // 選択と一緒に AI へ返す指示（「この面に φ5 の穴を開けて」等）。
  const hostRef = useRef<HTMLDivElement>(null);
  const sceneRef = useRef<CadScene | null>(null);
  const [mode, setMode] = useState<CadKind>(initialKind && kinds.includes(initialKind) ? initialKind : kinds[0]);
  const [selection, setSelection] = useState<CadSelection[]>([]);
  // ① の要素だけの選択（サイドバーの色・部品ツリー等、① にしか無い機能で使う）。
  const baseSelection = useMemo(() => selection.filter((s) => !s.model), [selection]);
  const [hover, setHover] = useState<CadSelection | null>(null);
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>('loading');
  // 拡大表示（既定）か、チャットの中に収める縮小表示か。最後に使った大きさ（全モデル共通。cad/viewerMemory.ts）で始める。
  const [expanded, setExpanded] = useState(loadExpanded);
  useEffect(() => saveExpanded(expanded), [expanded]);
  // スマホ（縦向き・横向き）では、チャットの中に収めると 3D 表示が小さすぎるので常に全画面にする。
  // 画面を回すと当てはまるかが変わるので、matchMedia の変化を追う。
  const narrow = useNarrowScreen();
  const fullScreen = expanded || narrow;
  const [boxMode, setBoxMode] = useState<BoxMode>('off');
  // 「回転中心」: 次にクリックした点を回転の中心にする（その 1 回だけ）。
  const [pivotPicking, setPivotPicking] = useState(false);
  // 空間の原点 (0, 0, 0) の XYZ 軸の表示。
  const [originAxes, setOriginAxes] = useState(true);
  // 穴にマウスを乗せたとき、同じ向きとしてまとめる法線の角度差（度）。
  const [holeAngle, setHoleAngle] = useState(Math.min(holeAngleDefault, 90));
  // 穴をまとめるときの穴サイズ誤差（使うか・値）。
  const [holeSizeOn, setHoleSizeOn] = useState(holeSizeDefault > 0);
  const [holeSize, setHoleSize] = useState(holeSizeDefault > 0 ? holeSizeDefault : 0.3);
  const holeSizeTol = holeSizeOn ? holeSize : null;
  // 「連続面」で隣の面へ広げる境目の折れ角の上限（使うか・値。度）。
  const [connectedAngleOn, setConnectedAngleOn] = useState(connectedAngleDefault > 0);
  const [connectedAngle, setConnectedAngle] = useState(connectedAngleDefault > 0 ? Math.min(connectedAngleDefault, 180) : 10);
  // 「縫合」: 縫合トレランス、求め直しの状態、このビューアで縫合したか（確定・閉じるときに backend へ伝える）。
  // 縫合で穴・外周が無くなっても欄は残す（縫合をやめて戻せるように）。
  const [canSew, setCanSew] = useState(() => !!saveId && !!(data.holes || data.holeList?.length || data.outerList?.length));
  const [sewTol, setSewTol] = useState(data.holes?.sewTolerance || sewDefault);
  const [sewState, setSewState] = useState<{ kind: 'idle' } | { kind: 'sewing' } | { kind: 'error'; message: string }>({ kind: 'idle' });
  const [appliedSew, setAppliedSew] = useState(data.holes?.sewTolerance ?? 0);
  const sewnRef = useRef(false);
  // 「法線を反転」「法線をそろえる」で面の表裏を変えたか（確定・閉じたときに backend へ伝える）と、変えた回数
  // （data の三角形・法線・曲率を置き換えたので、それを読む memo を作り直す）。
  const normalsChangedRef = useRef(false);
  const [normalsVersion, setNormalsVersion] = useState(0);
  const [normalsState, setNormalsState] = useState<{ kind: 'idle' } | { kind: 'busy' } | { kind: 'done'; count: number } | { kind: 'error'; message: string }>({
    kind: 'idle'
  });
  // 「裏面を色分け」（三角形の裏側から見える所を裏面の色で描く）。
  const [backFaces, setBackFaces] = useState(false);
  // 「スクリーンショット」の状態（保存した @N と数、または失敗の理由）。
  const [shotState, setShotState] = useState<{ kind: 'idle' } | { kind: 'busy' } | { kind: 'saved'; token: string; count: number } | { kind: 'error'; message: string }>({
    kind: 'idle'
  });
  // 縫合で data の穴・外周を書き換えたら増やす（穴・外周の一覧を使う表示を描き直すため）。
  const [topologyVersion, setTopologyVersion] = useState(0);
  // PMI の 3D ラベルを出すか（既定でオン。PMI の無いモデルでは何も出ない。モデルの組ごとに前回の状態を戻す）。
  const pmiItems = useMemo(() => [...pmiById(data).values()], [data]);
  const [pmiLabels, setPmiLabels] = useState(true);
  // 3D ビューア専用のタイムアウト（[cad_viewer] timeout_seconds）の残り秒数。
  const deadline = useRef(deadlineAt);
  const [remaining, setRemaining] = useState<number | null>(null);
  // 「座標系」で選んだローカル座標系（null ならワールド）。
  const [localAxisId, setLocalAxisId] = useState<number | null>(null);
  // 計測: 計測の行を開いているか、今の計測の種類（null なら計測しない = クリックで選択）、途中で拾った点、測った結果。
  const [measureOpen, setMeasureOpen] = useState(false);
  const [measureTool, setMeasureTool] = useState<MeasureTool | null>(null);
  const [pending, setPending] = useState<MeasurePick[]>([]);
  const [measurements, setMeasurements] = useState<CadMeasurement[]>([]);
  const [measureError, setMeasureError] = useState<MeasureError | null>(null);
  // CadScene のコールバックは作ったときのものが残るので、今の状態は ref で読む。
  const measureRef = useRef({ tool: measureTool, pending });
  measureRef.current = { tool: measureTool, pending };
  const hasParts = (data.parts?.length ?? 0) > 0;
  // 狭い画面ではサイドバーが 3D 表示の場所を取るため、最初は閉じておく（ボタンで開ける）。
  // サイドバーには選択中の要素の一覧（「選択」タブ）もあるので、広い画面では部品の有無にかかわらず開いておく。
  // 比較モデル ②③④（compare_models）があれば、① 基準モデルと一緒にアセンブリのように並べて表示・非表示と色を変えられる。
  const comparisons = useMemo(() => (data.comparisons ?? []).slice(0, 3), [data]);
  const usable = useMemo(() => comparisons.map((c) => !c.error && !!c.mesh?.indices && !!c.mesh.positions), [comparisons]);
  const hasRefModel = usable.some(Boolean);
  const [sidebarOpen, setSidebarOpen] = useState(() => !isNarrowScreen());
  // 上のメニューで開いているまとまり。menuGroup はボタンを押して開いたもの（もう一度押すまで開いたまま）、hoverGroup は
  // 3D 表示に重ねたメニュー（スマホ以外）でマウスを乗せている間だけ開くもの。
  const [menuGroup, setMenuGroup] = useState<ToolbarGroup | null>(null);
  const [hoverGroup, setHoverGroup] = useState<ToolbarGroup | null>(null);
  const hoverTimer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(hoverTimer.current), []);
  const openGroup = (narrow ? null : hoverGroup) ?? menuGroup;
  const enterGroup = (g: ToolbarGroup, e: ReactPointerEvent) => {
    // 視点のドラッグ中に通り過ぎたとき・タッチでは開かない（タッチは押して開く）。
    if (narrow || e.buttons || e.pointerType === 'touch') return;
    window.clearTimeout(hoverTimer.current);
    hoverTimer.current = window.setTimeout(() => setHoverGroup(g), HOVER_OPEN_MS);
  };
  const leaveGroup = () => {
    window.clearTimeout(hoverTimer.current);
    hoverTimer.current = window.setTimeout(() => {
      // 選択肢の一覧を開いている・数値を入力している間は、マウスが外れても閉じない（フォーカスが外れたら閉じる）。
      const el = document.activeElement;
      const typing = el instanceof HTMLSelectElement || (el instanceof HTMLInputElement && el.type !== 'checkbox');
      if (typing && el.closest('.cad-viewer-group-open') && barRef.current?.contains(el)) return;
      setHoverGroup(null);
    }, HOVER_CLOSE_MS);
  };
  const blurGroup = (e: ReactFocusEvent<HTMLElement>) => {
    if (!e.currentTarget.contains(e.relatedTarget) && !e.currentTarget.matches(':hover')) leaveGroup();
  };
  const pressGroup = (g: ToolbarGroup) => {
    window.clearTimeout(hoverTimer.current);
    setHoverGroup(null);
    setMenuGroup((cur) => (cur === g ? null : g));
  };
  // STEP の属性の編集（製品名 → 編集後の一覧）。
  const [attributeEdits, setAttributeEdits] = useState<CadAttributeEdits>({});
  // 前の版からの変化の重ね表示（compare_with で比べたときだけ）。
  const hasDiff = !!(data.diff?.added || data.diff?.removed);
  const [diffVisible, setDiffVisible] = useState(true);
  // 表面の解析表示（ゼブラ・曲率・偏差）。曲率は src/cad/analysis.py の主曲率、偏差は基準モデルとの符号付き距離。
  // 後回しにした（analysisDeferred）ときも、選べば作るので出しておく。
  const hasCurvature = !!data.analysis?.k1 || !!data.analysisDeferred || (data.comparisons ?? []).some((c) => !c.error && !!c.analysis?.k1);
  // ① からの偏差を持つ比較モデルがあるか（偏差の表示・位置合わせ）。
  const hasReference = comparisons.some((c, i) => usable[i] && !!c.deviation?.values);
  const [analysisMode, setAnalysisMode] = useState<AnalysisMode>('normal');
  const [zebra, setZebra] = useState<ZebraSettings>(() => defaultZebra(data.bbox));
  // ゼブラの「保存した設定」（視点と光源・縞の設定。サーバーのユーザー別ファイル。savedViews.ts・src/cad/saved_views.py）。
  const [savedViews, setSavedViews] = useState<SavedView[] | null>(null);
  const [savedViewName, setSavedViewName] = useState('');
  const [savedViewsBusy, setSavedViewsBusy] = useState(false);
  const [savedViewsError, setSavedViewsError] = useState('');
  const callViews = async (payload: Record<string, unknown>): Promise<boolean> => {
    setSavedViewsBusy(true);
    setSavedViewsError('');
    const action: IAction = { id: '', name: 'cad_viewer_views', payload, label: '', tooltip: '', forId: '' };
    try {
      const r = (await chatApi.callAction(action, sessionId))?.response;
      if (!r?.ok) {
        setSavedViewsError(String(r?.error ?? t('cad.views.failed')));
        return false;
      }
      setSavedViews(Array.isArray(r.views) ? (r.views as SavedView[]) : []);
      return true;
    } catch (e) {
      setSavedViewsError(e instanceof Error ? e.message : String(e));
      return false;
    } finally {
      setSavedViewsBusy(false);
    }
  };
  const applySavedView = (name: string) => {
    const v = savedViews?.find((x) => x.name === name);
    const applied = v ? applyView(v.view, data.bbox, zebra) : null;
    if (!applied) {
      setSavedViewsError(t('cad.views.broken'));
      return;
    }
    setSavedViewsError('');
    setSavedViewName(name);
    // 視点（投影を固定した姿勢を含む）を先に戻してから、ゼブラの設定を当てる（固定の姿勢を今の姿勢で上書きしないように）。
    sceneRef.current?.setCameraState(applied.camera);
    setZebra(applied.zebra);
  };
  /** 今の視点とゼブラの設定を name で保存する。保存できたら true（視点が取れない・サーバーで失敗したら false）。 */
  const saveCurrentView = async (name: string): Promise<boolean> => {
    const camera = sceneRef.current?.getCameraState();
    if (!camera) return false;
    const model = (data.source?.path ?? '').split(/[\\/]/).pop() ?? '';
    const ok = await callViews({ op: 'save', name, model, view: captureView(data.bbox, camera, zebra) });
    if (ok) setSavedViewName(name);
    return ok;
  };
  // ゼブラを初めて開いたときに一覧を読む（読めなかったら、次に開いたときにもう一度読む）。
  useEffect(() => {
    if (analysisMode === 'zebra' && savedViews === null && !savedViewsBusy) void callViews({ op: 'list' });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [analysisMode]);
  // ゼブラの平面の光源の「基準点」: 次にクリックした点を基準点にする（その 1 回だけ）。
  const [zebraBasePicking, setZebraBasePicking] = useState(false);
  // ゼブラの「ドラッグで調整」: 光源の中心に X・Y・Z の軸のギズモを出し、輪・矢印のドラッグで光源の向き・位置を動かす。
  const [zebraLightDrag, setZebraLightDrag] = useState(false);
  const [curvatureKind, setCurvatureKind] = useState<CurvatureKind>('mean');
  const [curvRange, setCurvRange] = useState<RangeState | null>(null);
  // 範囲外の値の色（曲率・偏差・3 点ゲージ・砥石で共通）。既定でオン。
  const [outRange, setOutRange] = useState<OutOfRangeState>({ on: true, ...DEFAULT_OUT_OF_RANGE });
  const outOfRange = useMemo(() => (outRange.on ? { over: outRange.over, under: outRange.under } : null), [outRange]);
  // カラーマップ（曲率・偏差・3 点ゲージ・砥石）に重ねるゼブラ（off なら重ねない）。照明・縞の設定はゼブラの表示と同じ zebra。
  const [zebraOverlayKind, setZebraOverlayKind] = useState<ZebraOverlayKind | 'off'>('off');
  const zebraOverlay = useMemo<ZebraOverlay | null>(() => (zebraOverlayKind === 'off' ? null : { kind: zebraOverlayKind, zebra }), [zebraOverlayKind, zebra]);
  const [devRange, setDevRange] = useState<RangeState | null>(null);
  // 範囲の最小・最大を 0 を挟んで連動させるか（曲率の大きさ以外の曲率・偏差）。
  const [rangeLinked, setRangeLinked] = useState(true);
  const [tolerance, setTolerance] = useState(deviationToleranceDefault);
  const [scalarHover, setScalarHover] = useState<number | null>(null);
  // 偏差の表示中、マウスの下の比較モデル（1〜3 = ②③④）とその点の偏差。
  const [compareHover, setCompareHover] = useState<{ model: number; value: number } | null>(null);
  // カラーマップ（曲率・偏差）の上のクリックで、その点の値の吹き出しを出すか（オフならふつうの選択）と、出している数。
  const [valuePins, setValuePins] = useState(true);
  const [valueLabelCount, setValueLabelCount] = useState(0);
  // 値の吹き出しを出している間、左ドラッグで枠を描いてその中の最大値（＋側・−側）を出すか（オフなら左ドラッグはふつうの操作）。
  const [valueRegion, setValueRegion] = useState(false);
  // 比較モデルがあるとき、クリックした点と同じ場所のほかのモデルの値も出すか（分けた画面はそれぞれの画面に、重ねているときは
  // 1 つの吹き出しにまとめて）。オフならクリックしたモデルの値だけ。
  const [valueLinked, setValueLinked] = useState(false);
  // 比較モデルの ① への位置合わせ。偏差の値は位置を合わせ直すたびに backend から取り直す。
  const [alignOpen, setAlignOpen] = useState(false);
  // 断面（右のパネル「断面」を開いている間だけ切る）。初めは Z に垂直な、① の外接箱の真ん中の平面。
  const [sectionOpen, setSectionOpen] = useState(false);
  // 右のパネルの「法線」（面の向きの反転・そろえる・裏面の色分け）を開いているか。
  const [normalsOpen, setNormalsOpen] = useState(false);
  const [section, setSection] = useState<SectionSettings>(() => ({
    axis: 2,
    offset: ((data.bbox?.min?.[2] ?? 0) + (data.bbox?.max?.[2] ?? 0)) / 2,
    flip: false,
    lines: true,
    plane: true
  }));
  // 比べるときはすべてを最初から見せる（① 緑・② 赤・③ 青・④ 黄。②③④ は半透明。色はサイドバーの「比較モデル」で変えられる）。
  const [compareVisible, setCompareVisible] = useState<boolean[]>(() => usable.slice());
  const [compareOpacity, setCompareOpacity] = useState(0.35);
  // false なら ② ③ ④ のエッジを描かず、① のエッジだけにする。
  const [compareEdges, setCompareEdges] = useState(true);
  // 画面分割で ② ③ ④ の画面に ① のエッジを重ねるか。オンにするときは ② ③ ④ のエッジを非表示にする。
  const [compareBaseEdges, setCompareBaseEdges] = useState(false);
  // ① のエッジをオンにする前の ② ③ ④ のエッジの表示（オフに戻したらこれに戻す。null = オンにしてから自分で変えた）。
  const edgesBeforeBase = useRef<boolean | null>(null);
  const changeCompareBaseEdges = useCallback((on: boolean) => {
    setCompareBaseEdges(on);
    if (on) {
      setCompareEdges((prev) => {
        edgesBeforeBase.current = prev;
        return false;
      });
    } else if (edgesBeforeBase.current !== null) {
      setCompareEdges(edgesBeforeBase.current);
      edgesBeforeBase.current = null;
    }
  }, []);
  const [compareColors, setCompareColors] = useState<string[]>(() => COMPARE_COLORS.slice(1));
  const [modelVisible, setModelVisible] = useState(true);
  const [modelColor, setModelColor] = useState(COMPARE_COLORS[0]);
  // 比較モデルごとの、頂点ごとの ① からの偏差と、位置合わせの記録・偏差の統計（②③④ の順）。
  const [deviationValues, setDeviationValues] = useState<(Float32Array | null)[]>(() =>
    comparisons.map((c, i) => (usable[i] && c.deviation?.values ? decodeFloat32(c.deviation.values) : null))
  );
  const [alignInfos, setAlignInfos] = useState<(CadAlignmentInfo | null)[]>(() => comparisons.map((c) => c.deviation?.alignment ?? null));
  const [alignStatsList, setAlignStatsList] = useState<(CadDeviationStats | null)[]>(() => comparisons.map((c) => c.deviation?.stats ?? null));
  const [alignState, setAlignState] = useState<AlignState>({ kind: 'idle' });
  // 位置を合わせ直す比較モデル（data.comparisons の位置、-1 = すべて）。
  const [alignTarget, setAlignTarget] = useState(-1);
  // 比較モデルごとの、そのモデル → ① の変換（位置を合わせ直すと変わる）。②③④ の要素の情報を ① の座標にして計測に使う。
  const compareTransforms = useRef<(number[][] | null)[]>(comparisons.map((c) => (isMatrix4(c.deviation?.transform) ? c.deviation!.transform! : null)));
  // 「座標系」に出すローカル座標系: ① のもの（data.localAxes。ID はそのまま）の後ろに、②③④ の中の線で決まるものを
  // ① の座標に動かして並べる（比較モードで、直交する線が比較モデルの側にあっても使えるように）。位置を合わせ直すと
  // compareTransforms と deviationValues が一緒に変わるので、deviationValues で作り直す。
  const localAxes = useMemo<CadLocalAxis[]>(() => {
    const out: CadLocalAxis[] = [...(data.localAxes ?? [])];
    comparisons.forEach((c, i) => {
      // 変換が無い（偏差を求めていない）モデルは、描くときと同じくそのままの位置（単位行列）。飛ばすと、後ろのモデルの
      // 座標系の ID が位置合わせの前後で変わってしまう。
      const T = compareTransforms.current[i] ?? IDENTITY4;
      if (!usable[i]) return;
      for (const a of c.localAxes ?? []) {
        const move = (v: number[], w: number) => [0, 1, 2].map((r) => T[r][0] * v[0] + T[r][1] * v[1] + T[r][2] * v[2] + T[r][3] * w);
        const unit = (v: number[]) => {
          const m = move(v, 0);
          const len = Math.hypot(m[0], m[1], m[2]) || 1;
          return m.map((x) => x / len);
        };
        out.push({ ...a, id: out.length, origin: move(a.origin, 1), x: unit(a.x), y: unit(a.y), z: unit(a.z), model: i + 1, sourceId: a.id });
      }
    });
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data, comparisons, usable, deviationValues, topologyVersion]);
  const localAxis = localAxisId === null ? null : (localAxes[localAxisId] ?? null);
  // 画面分割と、画面ごとに映すモデル（0 = ①、1〜3 = ②③④）。初めは ①②③④ の順。
  const shownModels = useMemo(() => [0, ...usable.flatMap((u, i) => (u ? [i + 1] : []))], [usable]);
  const splitLayouts = useMemo(() => splitLayoutsFor(shownModels.length), [shownModels]);
  const [split, setSplit] = useState<SplitLayout>('single');
  const [paneModels, setPaneModels] = useState<number[]>(() => [...shownModels, ...[0, 0, 0, 0]].slice(0, 4));
  // データム（A〜D は点、H1・H2 は基準穴。D・穴は任意）と、次にクリックして拾うデータム・D の扱い・点の当て面の半径。
  // 拾うもの（点・穴）は枠で決まる。
  const [datums, setDatums] = useState<Datums>({});
  const [datumPicking, setDatumPicking] = useState<DatumName | null>(null);
  const datumKind = datumPicking && isHoleDatum(datumPicking) ? 'hole' : 'point';
  const [datumMode, setDatumMode] = useState<DatumMode>('priority');
  const [bestfitSide, setBestfitSide] = useState<BestfitSide>('auto');
  const [padRadius, setPadRadius] = useState(datumPadRadiusDefault);
  // 基準穴の縁に当てはめた形の、ピンの相手にする縁の位置（0 = 先端〜1 = いちばん奥）と、当てはめに使う点（標準偏差の倍数）。
  const [holeEdgeFit, setHoleEdgeFit] = useState(holeEdgeFitDefault);
  const [holeEdgeSigma, setHoleEdgeSigma] = useState(holeEdgeSigmaDefault);
  // 基準穴のピン・データムのクランプを形で出すか（位置合わせの欄の「ピン・クランプ」）。
  const [fixturesOn, setFixturesOn] = useState(true);
  const loadedCurvature = useMemo(() => {
    if (!data.analysis?.k1 || !data.analysis.k2) return null;
    return { k1: decodeFloat32(data.analysis.k1), k2: decodeFloat32(data.analysis.k2) };
    // normalsVersion: 面の表裏を反転すると data.analysis の曲率を置き換える。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data, normalsVersion]);
  // 比較モデル ②③④ の曲率（① と同じ読み込みで求めた主曲率から。曲率の表示中だけ）。
  const loadedCompareCurvature = useMemo(
    () => comparisons.map((c, i) => (usable[i] && c.analysis?.k1 && c.analysis.k2 ? { k1: decodeFloat32(c.analysis.k1), k2: decodeFloat32(c.analysis.k2) } : null)),
    // normalsVersion: ②③④ の面の表裏を反転すると c.analysis の曲率を置き換える。
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [comparisons, usable, normalsVersion]
  );
  // 曲率の平滑化半径（0 = 読み込み時の値のまま）。0 より大きければ、頂点ごとに周りの面に 2 次曲面を当てはめて主曲率を
  // 求め直す（スキャンのノイズ・FEM の節点の凹凸をならす。panelInspection.ts の curvatureAt を Worker で並列に回す）。
  // 頂点が足りず求まらない頂点（要素の大きい所）は読み込み時の値を使う。
  const [curvSmooth, setCurvSmooth] = useState(0);
  const [curvSmoothed, setCurvSmoothed] = useState<{ key: string; values: (Float32Array | null)[] } | null>(null);
  const [curvSmoothState, setCurvSmoothState] = useState<
    { kind: 'idle' } | { kind: 'busy'; progress: number; perModel: (number | null)[] } | { kind: 'error'; message: string }
  >({ kind: 'idle' });
  const curvSmoothOn = analysisMode === 'curvature' && curvSmooth > 0;
  const curvMeshes = useMemo<(PanelModelMesh | null)[] | null>(() => {
    if (!curvSmoothOn) return null;
    return [
      loadedCurvature ? readPanelMesh(data.mesh, data.analysis?.normals, false) : null,
      ...comparisons.map((c, i) => (loadedCompareCurvature[i] ? readPanelMesh(c.mesh, c.analysis?.normals, false) : null))
    ];
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [curvSmoothOn, data, comparisons, loadedCurvature, loadedCompareCurvature, normalsVersion]);
  const curvSmoothKey = curvMeshes ? `${curvSmooth}|${curvMeshes.map((m) => m?.key ?? '').join('#')}` : '';
  const curvPool = useRef<PanelComputePool | null>(null);
  useEffect(() => {
    if (!curvMeshes) {
      setCurvSmoothState({ kind: 'idle' });
      return;
    }
    const key = curvSmoothKey;
    const hit = smoothedCurvatureCache.get(key);
    if (hit) {
      setCurvSmoothed({ key, values: hit });
      setCurvSmoothState({ kind: 'idle' });
      return;
    }
    const ctrl = new AbortController();
    const models = curvMeshes.flatMap((m, k) => (m ? [k] : []));
    const fractions = new Map(models.map((k) => [k, 0]));
    // perModel はモデル（①〜④）ごとの進み具合（画面分割で各画面に出す。終わったか対象外なら null）。
    const perModel = () => [0, 1, 2, 3].map((k) => (fractions.has(k) && (fractions.get(k) as number) < 1 ? (fractions.get(k) as number) : null));
    setCurvSmoothState({ kind: 'busy', progress: 0, perModel: perModel() });
    const pool = (curvPool.current ??= new PanelComputePool());
    void pool
      .curvature(curvMeshes, models, curvSmooth, {
        signal: ctrl.signal,
        onProgress: (model, f) => {
          if (ctrl.signal.aborted) return;
          fractions.set(model, f);
          const all = [...fractions.values()];
          setCurvSmoothState({ kind: 'busy', progress: all.reduce((a, b) => a + b, 0) / all.length, perModel: perModel() });
        }
      })
      .then((out) => {
        if (ctrl.signal.aborted) return;
        const values = [0, 1, 2, 3].map((k) => out.get(k)?.values ?? null);
        smoothedCurvatureCache.set(key, values);
        setCurvSmoothed({ key, values });
        setCurvSmoothState({ kind: 'idle' });
      })
      .catch((err) => {
        if (ctrl.signal.aborted) return;
        setCurvSmoothState({ kind: 'error', message: err instanceof Error ? err.message : String(err) });
      });
    return () => ctrl.abort();
    // curvSmoothKey は curvMeshes と curvSmooth から作る。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [curvSmoothKey]);
  // 曲率の表示を閉じたら Worker を止めてメモリーを返す（結果は smoothedCurvatureCache に残る）。
  useEffect(() => {
    if (analysisMode === 'curvature') return;
    curvPool.current?.dispose();
    curvPool.current = null;
  }, [analysisMode]);
  useEffect(
    () => () => {
      curvPool.current?.dispose();
      curvPool.current = null;
    },
    []
  );
  // 表示に使う曲率（平滑化していて求め終わっていれば、その値。求まらない頂点は読み込み時の値）。
  const smoothedFor = useCallback(
    (k: number, loaded: { k1: Float32Array; k2: Float32Array } | null) => {
      const s = curvSmoothOn && curvSmoothed?.key === curvSmoothKey ? curvSmoothed.values[k] : null;
      if (!loaded || !s || s.length !== loaded.k1.length * 2) return loaded;
      const n = loaded.k1.length;
      const k1 = new Float32Array(n);
      const k2 = new Float32Array(n);
      for (let v = 0; v < n; v++) {
        const a = s[v];
        const b = s[n + v];
        const ok = Number.isFinite(a) && Number.isFinite(b);
        k1[v] = ok ? a : loaded.k1[v];
        k2[v] = ok ? b : loaded.k2[v];
      }
      return { k1, k2 };
    },
    [curvSmoothOn, curvSmoothed, curvSmoothKey]
  );
  const curvature = useMemo(() => smoothedFor(0, loadedCurvature), [smoothedFor, loadedCurvature]);
  const compareCurvature = useMemo(() => loadedCompareCurvature.map((c, i) => smoothedFor(i + 1, c)), [smoothedFor, loadedCompareCurvature]);
  // 曲率の「① との差」: ②③④ の各頂点の曲率から、位置合わせした位置で対応する ① の表面の曲率を引いて見せる（① は灰色）。
  // ② ③ ④ の頂点に対応する ① の表面の点（三角形の角と重み）は backend（cad_viewer_curvature_ref）が求め、位置を合わせ直すと
  // 取り直す。① の曲率はその点でブラウザが補う（平滑化した ① の曲率でも同じ点で比べられるように）。
  const canCurvDiff = canAlign && !!saveId && hasReference && !!curvature && compareCurvature.some(Boolean);
  const [curvDiff, setCurvDiff] = useState(false);
  const curvDiffOn = curvDiff && canCurvDiff && analysisMode === 'curvature';
  const [baseCurvAt, setBaseCurvAt] = useState<(Float32Array | null)[]>([]);
  const [curvDiffState, setCurvDiffState] = useState<{ kind: 'idle' } | { kind: 'busy' } | { kind: 'error'; message: string }>({ kind: 'idle' });
  const curvValues = useMemo(
    () => (curvature && analysisMode === 'curvature' && !curvDiffOn ? curvatureValues(curvature.k1, curvature.k2, curvatureKind) : null),
    [curvature, curvatureKind, analysisMode, curvDiffOn]
  );
  const compareCurvValues = useMemo(
    () =>
      compareCurvature.map((c, i) => {
        if (!c || analysisMode !== 'curvature') return null;
        const own = curvatureValues(c.k1, c.k2, curvatureKind);
        if (!curvDiffOn) return own;
        // ref: 頂点ごとに対応する ① の三角形の角（int32 × 3）の後に重み（float32 × 3）。① の曲率（平滑化していれば
        // 平滑化した値）をその重みで補う（① と ②③④ を同じ平滑化で比べるため、backend では補わない）。
        const ref = baseCurvAt[i];
        const n = own.length;
        if (!ref || !curvature || ref.length !== n * 6) return null;
        const corner = new Int32Array(ref.buffer, ref.byteOffset, n * 3);
        const weight = ref.subarray(n * 3);
        const nb = curvature.k1.length;
        const bk1 = new Float32Array(n);
        const bk2 = new Float32Array(n);
        for (let v = 0; v < n; v++) {
          let a = 0;
          let b = 0;
          for (let k = 0; k < 3; k++) {
            const j = corner[v * 3 + k];
            const w = weight[v * 3 + k];
            if (j < 0 || j >= nb) {
              a = NaN;
              b = NaN;
              break;
            }
            a += w * curvature.k1[j];
            b += w * curvature.k2[j];
          }
          bk1[v] = a;
          bk2[v] = b;
        }
        const base = curvatureValues(bk1, bk2, curvatureKind);
        const out = new Float32Array(n);
        for (let v = 0; v < n; v++) out[v] = own[v] - base[v];
        return out;
      }),
    [compareCurvature, curvature, curvatureKind, analysisMode, curvDiffOn, baseCurvAt]
  );
  // 範囲を自動にしているときは、値の分布から決める（曲率は平均・ガウス・k1・k2 を 0 中心、偏差も 0 中心）。
  // 曲率は ① と ②③④ の値をまとめて見る（色の意味をそろえるため、範囲は共通）。
  const allCurv = useMemo(() => {
    const list = [curvValues, ...compareCurvValues].filter((v): v is Float32Array => !!v);
    if (list.length <= 1) return list[0] ?? null;
    const out = new Float32Array(list.reduce((n, v) => n + v.length, 0));
    let at = 0;
    for (const v of list) {
      out.set(v, at);
      at += v.length;
    }
    return out;
  }, [curvValues, compareCurvValues]);
  const effCurvRange = useMemo<RangeState>(() => {
    if (curvRange && !curvRange.auto) return curvRange;
    if (!allCurv) return { min: -1, max: 1, auto: true };
    // 差は 0 を挟んで正負に出る（曲率の大きさの差も）。
    const signed = curvDiffOn || curvatureKind !== 'absmax';
    const [min, max] = autoRange(allCurv, signed);
    return { min: signed ? min : 0, max, auto: true };
  }, [curvRange, allCurv, curvatureKind, curvDiffOn]);
  // 偏差の範囲を自動で決めるときは、すべての比較モデルの値をまとめて見る（色の意味をそろえるため、範囲は共通）。
  const allDeviation = useMemo(() => {
    const list = deviationValues.filter((v): v is Float32Array => !!v);
    if (list.length <= 1) return list[0] ?? null;
    const out = new Float32Array(list.reduce((n, v) => n + v.length, 0));
    let at = 0;
    for (const v of list) {
      out.set(v, at);
      at += v.length;
    }
    return out;
  }, [deviationValues]);
  const effDevRange = useMemo<RangeState>(() => {
    if (devRange && !devRange.auto) return devRange;
    if (!allDeviation) return { min: -1, max: 1, auto: true };
    const [min, max] = autoRange(allDeviation, true, 0.01, 0.99);
    const m = Math.max(max, tolerance * 3);
    return { min: Math.min(min, -m), max: m, auto: true };
  }, [devRange, allDeviation, tolerance]);
  // 外板の面ひずみ（3 点ゲージ・砥石。cad/panelInspection.ts の計算を cad/panelCompute.ts の Worker で並列に回す）。
  // 設定は種類ごと、値はモデルごと（0 = ①、1〜3 = ②③④）。① との差は ②③④ だけに値が出る（① は灰色）。
  // 設定を変えても計算はせず、「適用」で求める（同じ形・位置・設定・範囲の結果はキャッシュから読み、計算しない）。
  const panelMode = isPanelMode(analysisMode) ? analysisMode : null;
  const [panelSettings, setPanelSettings] = useState<Record<PanelCheckKind, PanelCheckSettings>>(() => defaultPanelSettings(data.bbox, hasReference));
  const panel = panelMode ? panelSettings[panelMode] : null;
  const [panelThreshold, setPanelThreshold] = useState(PANEL_THRESHOLD_DEFAULT);
  const [panelRange, setPanelRange] = useState<RangeState | null>(null);
  const [panelValues, setPanelValues] = useState<(Float32Array | null)[]>([]);
  /** ① の値を映す上掛け（CAD の大きな三角形を割ったもの。PanelResult.patch）。 */
  const [panelPatch, setPanelPatch] = useState<PanelPatch | null>(null);
  const [panelState, setPanelState] = useState<PanelCheckState>({ kind: 'idle' });
  // 計算中のモデルごとの進み具合（0〜1。null = 計算しない・済んだ）。3D 表示の左上（画面分割では各画面のファイル名の下）にバーで出す。
  const [panelProgress, setPanelProgress] = useState<(number | null)[]>([]);
  // 「選択した面のみ」: ① の選んだ面だけで求め、②③④ も ① のその面に対応する範囲だけで求める。
  const [panelSelectedOnly, setPanelSelectedOnly] = useState(false);
  const panelFaces = useMemo(
    () => [...new Set(baseSelection.filter((s) => s.kind === 'face').map((s) => s.id))].sort((a, b) => a - b),
    [baseSelection]
  );
  const panelFacesRef = useRef(panelFaces);
  panelFacesRef.current = panelFaces;
  // 「選択した面のみ」で一度求めた面（その後で選択を外しても、チェックを外すか 3 点ゲージ・砥石を切り替える・閉じるまで覚えておく）。
  // 面を選んでいればその面で求め、選んでいなければ覚えた面で求める。
  const [panelRegion, setPanelRegion] = useState<number[] | null>(null);
  const panelRegionFaces = useMemo(() => (panelFaces.length ? panelFaces : (panelRegion ?? [])), [panelFaces, panelRegion]);
  // 今出している値を求めたときの要求（今の要求と違えば「適用」を促す）。
  const [panelShownKey, setPanelShownKey] = useState('');
  const panelAbort = useRef<AbortController | null>(null);
  const panelPool = useRef<PanelComputePool | null>(null);
  // AI が panel_check を当てたら増やす（設定を反映した後で「適用」する）。
  const [panelApplyTick, setPanelApplyTick] = useState(0);
  // 向きの 2 点指定: クリックで拾っている最中か・拾った点（① の座標）。
  const [linePicking, setLinePicking] = useState(false);
  const [linePoints, setLinePoints] = useState<Vec3[]>([]);
  const linePickingOn = linePicking && panel?.direction === 'line';
  const panelOpen = panelMode !== null;
  // 三角形・法線・形の識別は開いたときに 1 回だけ作る。
  const panelMeshes = useMemo<(PanelModelMesh | null)[] | null>(() => {
    if (!panelOpen) return null;
    return [readPanelMesh(data.mesh, data.analysis?.normals, true, data.source?.format), ...comparisons.map((c, i) => (usable[i] ? readPanelMesh(c.mesh, c.analysis?.normals, false) : null))];
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [panelOpen, data, comparisons, usable, normalsVersion]);
  // 今の設定で求めるもの（モデルごとの仕事とキャッシュのキー）。求められないときはその理由。
  const panelRequest = useMemo(() => {
    if (!panel || !panelMeshes) return null;
    if (panel.direction === 'line' && !panel.lineDirection) return { error: t('cad.panel.needLine') };
    const region = panelSelectedOnly ? panelRegionFaces : null;
    if (region && !region.length) return { error: t('cad.panel.needFaces') };
    const diff = panel.reference === 'deviation';
    const models = panelMeshes.flatMap((m, k) => (m && (!diff || (k > 0 && deviationValues[k - 1])) ? [k] : []));
    if (!models.length) return { error: t('cad.panel.noTarget') };
    const sk = settingsKey(panel);
    const rk = region ? region.join(',') : '';
    const jobs: PanelJobSpec[] = models.map((k) => {
      const T = k > 0 ? (compareTransforms.current[k - 1] ?? IDENTITY4) : null;
      return { model: k, axesRows: T ? [0, 1, 2].map((i) => [T[i][0], T[i][1], T[i][2]]) : null, toBase: T, field: k > 0 ? deviationValues[k - 1] : null };
    });
    const keys = jobs.map((j) =>
      [panelMeshes[j.model]!.key, j.model > 0 && (diff || region) ? panelMeshes[0]!.key : '', transformKey(j.toBase), sk, rk].join('|')
    );
    return { jobs, keys, settings: panel, region, key: keys.join('#') };
    // compareTransforms は位置を合わせ直すと deviationValues と一緒に変わる。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [panel, panelMeshes, panelSelectedOnly, panelRegionFaces, deviationValues, t]);
  const panelRequestRef = useRef(panelRequest);
  panelRequestRef.current = panelRequest;
  /** 求めた（キャッシュから読んだ）値を出す。 */
  const showPanel = useCallback((req: { jobs: PanelJobSpec[]; key: string; region: number[] | null }, results: PanelResult[], seconds: number | null) => {
    if (req.region?.length) setPanelRegion(req.region);
    const vals: (Float32Array | null)[] = [null, null, null, null];
    req.jobs.forEach((j, i) => (vals[j.model] = results[i].values));
    setPanelValues(vals);
    setPanelPatch(results[req.jobs.findIndex((j) => j.model === 0)]?.patch ?? null);
    setPanelShownKey(req.key);
    setPanelState({
      kind: 'done',
      points: results.reduce((n, r) => n + r.points, 0),
      spacing: Math.max(...results.map((r) => r.spacing)),
      seconds
    });
  }, []);
  // 種類（3 点ゲージ・砥石）を切り替えたら前の値は消す（同じ設定の結果がキャッシュにあれば下で出す）。
  useEffect(() => {
    setPanelValues([]);
    setPanelPatch(null);
    setPanelShownKey('');
    setPanelRange(null);
    setPanelState({ kind: 'idle' });
    // 「選択した面のみ」の間は覚えた面を残す（ON にしたときに選択は解除しているので、消すと切り替えた先で面が無くなる）。
    if (!panelSelectedOnly) setPanelRegion(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 種類を切り替えたときだけ
  }, [panelMode]);
  // 「選択した面のみ」を外したら、覚えた面も忘れる。
  useEffect(() => {
    if (!panelSelectedOnly) setPanelRegion(null);
  }, [panelSelectedOnly]);
  // 設定・位置・範囲が変わったら、その結果がキャッシュにあれば計算せずに出す（無ければ「適用」を待つ）。
  useEffect(() => {
    if (!panelRequest || 'error' in panelRequest || panelRequest.key === panelShownKey) return;
    let alive = true;
    void (async () => {
      const hits = await Promise.all(panelRequest.keys.map((k) => panelResultCache.get(k)));
      if (!alive || hits.some((h) => !h)) return;
      showPanel(panelRequest, hits as PanelResult[], null);
    })();
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [panelRequest]);
  /** 「適用」: 今の設定で求める（キャッシュにあるモデルは読むだけ）。 */
  const applyPanel = useCallback(async () => {
    const req = panelRequestRef.current;
    if (!req) return;
    if ('error' in req) {
      setPanelState({ kind: 'error', message: req.error ?? '' });
      return;
    }
    const meshes = panelMeshes;
    if (!meshes) return;
    // 「選択した面のみ」を ON にした後で面を選んで当てたときも、その面を覚えてから ① の面の選択を外す
    // （選択の色でカラーマップが隠れないように。範囲選択のままだと次のドラッグで選び直してしまうので通常に戻す）。
    // 覚えた面で求めるので要求のキーは変わらない。
    if (req.region?.length && panelFacesRef.current.length) {
      setPanelRegion(req.region);
      setSelection((cur) => cur.filter((s) => s.kind !== 'face' || !!s.model));
      setBoxMode('off');
    }
    panelAbort.current?.abort();
    const ctrl = new AbortController();
    panelAbort.current = ctrl;
    const cached = await Promise.all(req.keys.map((k) => panelResultCache.get(k)));
    if (ctrl.signal.aborted) return;
    const todo = req.jobs.filter((_, i) => !cached[i]);
    const results = cached.slice();
    const started = performance.now();
    if (todo.length) {
      const pool = (panelPool.current ??= new PanelComputePool());
      const fractions = new Map(todo.map((j) => [j.model, 0]));
      setPanelProgress([0, 1, 2, 3].map((k) => (fractions.has(k) ? 0 : null)));
      setPanelState({ kind: 'busy', progress: 0 });
      try {
        const out = await pool.run(meshes, todo, req.settings, req.region, {
          signal: ctrl.signal,
          onProgress: (model, f) => {
            // 止めた後・次の「適用」に置き換えられた後に、まだ動いていたほかのモデルの進み具合が届いても、
            // 「キャンセルしました」を「計算中」に戻さない（戻すと「適用」が押せないままになっていた）。
            if (ctrl.signal.aborted || panelAbort.current !== ctrl) return;
            fractions.set(model, f);
            const all = [...fractions.values()];
            setPanelProgress((cur) => cur.map((x, i) => (i === model ? (f >= 1 ? null : f) : x)));
            setPanelState({ kind: 'busy', progress: all.reduce((a, b) => a + b, 0) / all.length });
          }
        });
        req.jobs.forEach((j, i) => {
          const r = out.get(j.model);
          if (!r || results[i]) return;
          results[i] = r;
          void panelResultCache.set(req.keys[i], r);
        });
      } catch (err) {
        // 次の「適用」（AI の panel_check 等）に置き換えられて止まったときは、新しい計算の表示を上書きしない。
        if (panelAbort.current !== ctrl) return;
        setPanelProgress([]);
        if (ctrl.signal.aborted) setPanelState({ kind: 'cancelled' });
        else setPanelState({ kind: 'error', message: err instanceof Error ? err.message : String(err) });
        return;
      } finally {
        if (panelAbort.current === ctrl) panelAbort.current = null;
      }
      // 止めた後に計算が終わっていたら、結果はキャッシュに入れたまま出さない（次の「適用」に置き換えられたときは何も変えない）。
      if (ctrl.signal.aborted) {
        if (panelAbort.current === null) {
          setPanelProgress([]);
          setPanelState({ kind: 'cancelled' });
        }
        return;
      }
      setPanelProgress([]);
    }
    if (results.some((r) => !r)) {
      setPanelState({ kind: 'error', message: t('cad.panel.noTarget') });
      return;
    }
    showPanel(req, results as PanelResult[], todo.length ? (performance.now() - started) / 1000 : null);
  }, [panelMeshes, showPanel, t]);
  const cancelPanel = useCallback(() => panelAbort.current?.abort(), []);
  // AI が設定を当てたら、反映した後で求める。
  useEffect(() => {
    if (panelApplyTick) void applyPanel();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [panelApplyTick]);
  // 解析を閉じたら計算を止め、Worker を止めてメモリーを返す（結果はキャッシュに残る）。
  useEffect(() => {
    if (panelOpen) return;
    panelAbort.current?.abort();
    panelPool.current?.dispose();
    panelPool.current = null;
    setPanelProgress([]);
  }, [panelOpen]);
  useEffect(
    () => () => {
      panelAbort.current?.abort();
      panelPool.current?.dispose();
      panelPool.current = null;
    },
    []
  );
  const panelNeedsApply = !!panelRequest && !('error' in panelRequest) && panelRequest.key !== panelShownKey;
  const panelBusy = panelState.kind === 'busy' && panelProgress.some((x) => x !== null);
  // 色の範囲は上掛けの値も含めて決める（CAD の面の中ほどの値は上掛けにしか無い）。
  const allPanel = useMemo(() => joinValues([...panelValues, panelPatch?.values ?? null]), [panelValues, panelPatch]);
  const effPanelRange = useMemo<RangeState>(() => {
    if (panelRange && !panelRange.auto) return panelRange;
    if (!allPanel) return { min: -panelThreshold * 5, max: panelThreshold * 5, auto: true };
    const [min, max] = autoRange(allPanel, true, 0.01, 0.99);
    const m = Math.max(max, panelThreshold * 3);
    return { min: Math.min(min, -m), max: m, auto: true };
  }, [panelRange, allPanel, panelThreshold]);
  const panelLabel = panelMode
    ? t(panel?.reference === 'deviation' ? 'cad.panel.legendDiff' : 'cad.panel.legend', { name: t(`cad.analysis.${panelMode}` as MessageKey) })
    : '';
  // 3D 表示に重ねる進み具合。model が null なら 1 画面（全体の値）、数なら画面分割のその画面に映すモデルの分。
  const progressItems = (model: number | null): ProgressItem[] => {
    const items: ProgressItem[] = [];
    if (panelMode && panelBusy && panelState.kind === 'busy') {
      const v = model === null ? panelState.progress : panelProgress[model];
      if (typeof v === 'number') items.push({ key: 'panel', label: panelLabel, value: v });
    }
    if (alignState.kind === 'busy' && (model === null || alignState.models.includes(model))) {
      items.push({
        key: 'align',
        label: t(alignState.method === 'bestfit' ? 'cad.align.bestfit' : 'cad.align.progressName'),
        value: alignState.stage === 'prepare' ? null : alignState.progress
      });
    }
    if (curvSmoothState.kind === 'busy') {
      const v = model === null ? curvSmoothState.progress : curvSmoothState.perModel[model];
      if (typeof v === 'number') items.push({ key: 'curv', label: t('cad.curvature.smoothName'), value: v });
    }
    return items;
  };
  const surfaceDisplay = useMemo<SurfaceDisplay>(() => {
    if (analysisMode === 'zebra') return { mode: 'zebra', zebra };
    // 3 点ゲージ・砥石: 凹 = 負（水色〜青）、凸 = 正（黄〜赤）、しきい値の内側は緑。
    if (panelMode)
      return {
        mode: 'scalar',
        scalar: {
          values: panelValues[0] ?? new Float32Array(0),
          patch: panelPatch,
          min: effPanelRange.min,
          max: effPanelRange.max,
          tolerance: panelThreshold,
          scheme: 'deviation',
          outOfRange,
          zebraOverlay
        }
      };
    // ① に曲率が無く ②③④ にだけあるときも、②③④ に映すため曲率の表示にする（① は値が無いので灰色）。
    if (analysisMode === 'curvature' && (curvValues || compareCurvValues.some(Boolean)))
      return {
        mode: 'scalar',
        scalar: {
          values: curvValues ?? new Float32Array(0),
          min: effCurvRange.min,
          max: effCurvRange.max,
          tolerance: 0,
          scheme: 'rainbow',
          outOfRange,
          zebraOverlay
        }
      };
    // 偏差は ① でなく比較モデルの上に描く（setDeviationDisplay）。① はふつうの表示。
    return { mode: 'normal' };
  }, [analysisMode, zebra, curvValues, compareCurvValues, effCurvRange, panelMode, panelValues, panelPatch, effPanelRange, panelThreshold, outOfRange, zebraOverlay]);
  const deviationOn = analysisMode === 'deviation' && hasReference;
  const [kindVisible, setKindVisible] = useState({ face: true, edge: true, vertex: true, ...data.viewState?.visible });
  const [hiddenParts, setHiddenParts] = useState<Set<number>>(() => initialHiddenParts(data));
  // 「非表示」で 1 つずつ隠した面・エッジ・頂点・穴・外周（selectionKey の集合）。部品は hiddenParts に入れる。
  const [hiddenItems, setHiddenItems] = useState<Set<string>>(() => new Set());
  // 非表示領域: 隠したものだけを映す画面（CAD の「表示/非表示空間の切り替え」）。入る前の選択は取っておき、戻るときに戻す。
  const [hiddenSpace, setHiddenSpace] = useState(false);
  const stashedSelection = useRef<CadSelection[]>([]);
  const [colors, setColors] = useState<CadColorOverrides>({ faces: new Map(), parts: new Map() });
  const history = useEditHistory(
    { selection, colors, hiddenParts, hiddenItems, kindVisible, attributeEdits },
    (s) => {
      setSelection(s.selection);
      setColors(s.colors);
      setHiddenParts(s.hiddenParts);
      setHiddenItems(s.hiddenItems);
      setKindVisible(s.kindVisible);
      setAttributeEdits(s.attributeEdits);
    },
    () => restoreHistory(data)
  );
  const barRef = useRef<HTMLDivElement>(null);
  // Ctrl+Z / Ctrl+Y（Ctrl+Shift+Z）: ポインタがビューアの上にあるか、ビューアの中にフォーカスがあるときだけ
  // （チャットの入力欄など、ほかの場所の元に戻すを横取りしない）。文字の入力欄の中ではブラウザに任せる。
  const pointerInside = useRef(false);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.altKey) return;
      const key = e.key.toLowerCase();
      const isUndo = key === 'z' && !e.shiftKey;
      const isRedo = key === 'y' || (key === 'z' && e.shiftKey);
      if (!isUndo && !isRedo) return;
      const bar = barRef.current;
      const target = e.target as HTMLElement | null;
      if (!bar || !(pointerInside.current || (target && bar.contains(target)))) return;
      if (target && (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName))) return;
      e.preventDefault();
      if (isUndo) history.undo();
      else history.redo();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [history]);

  /** 要素が属するモデルのデータ（② ③ ④ の要素は model を持つ）。 */
  const dataOf = useCallback(
    (s: CadSelection): CadData => (s.model ? ((comparisons[s.model - 1] as unknown as CadData | undefined) ?? data) : data),
    [comparisons, data]
  );
  const label = useCallback(
    (s: CadSelection) => {
      const base = `${s.model ? `${MODEL_MARKS[s.model]} ` : ''}${t(KIND_LABEL[s.kind])} #${s.id}${s.tris ? t('cad.partialFace', { count: s.tris.length }) : ''}`;
      const name = s.kind === 'part' ? dataOf(s).parts?.[s.id]?.name : undefined;
      return name ? `${base} ${name}` : base;
    },
    [t, dataOf]
  );
  /** 要素の説明（ツールチップ・下の行）。②③④ の要素はそのモデルのデータで、色の変更・ローカル座標系は ① だけ。 */
  const describeItem = useCallback(
    (s: CadSelection) =>
      s.model
        ? describe(itemsOf(dataOf(s), s.kind)[s.id], label(s), null, t, dataOf(s), null)
        : describe(itemsOf(data, s.kind)[s.id], label(s), effectiveColor(data, colors, s), t, data, localAxis),
    [dataOf, label, t, data, colors, localAxis]
  );
  const toggle = useCallback((item: CadSelection) => {
    setSelection((cur) => (cur.some((s) => sameSelection(s, item)) ? cur.filter((s) => !sameSelection(s, item)) : [...cur, item]));
  }, []);
  // 穴のクリック: 同じ向きの穴をまとめて選ぶ（すべて選んであれば、まとめて外す）。
  const pickGroup = useCallback((items: CadSelection[]) => {
    if (!items.length) return;
    setSelection((cur) => {
      const have = new Set(cur.map((s) => selectionKey(s.kind, s.id, s.model)));
      if (items.every((i) => have.has(selectionKey(i.kind, i.id, i.model)))) {
        const drop = new Set(items.map((i) => selectionKey(i.kind, i.id, i.model)));
        return cur.filter((s) => !drop.has(selectionKey(s.kind, s.id, s.model)));
      }
      return [...cur, ...items.filter((i) => !have.has(selectionKey(i.kind, i.id, i.model)))];
    });
  }, []);
  const boxPick = useCallback((items: CadSelection[], remove: boolean) => {
    // 面の一部（枠の中の三角形。位置合わせの部分ベストフィット）を含むときは、同じ面の三角形を足し引きする。
    if (items.some((i) => i.tris)) {
      setSelection((cur) => mergePartialFaces(cur, items, remove, data.mesh.faceRanges));
      return;
    }
    // 枠で囲んだ要素・今の選択はどちらも数万件になりうるので、集合で引く（配列どうしを探すと 2 乗の時間がかかる）。
    setSelection((cur) => {
      if (remove) {
        const drop = new Set(items.map((i) => selectionKey(i.kind, i.id, i.model)));
        const kept = cur.filter((s) => !drop.has(selectionKey(s.kind, s.id, s.model)));
        return kept.length === cur.length ? cur : kept;
      }
      const have = new Set(cur.map((s) => selectionKey(s.kind, s.id, s.model)));
      const added: CadSelection[] = [];
      for (const i of items) {
        const key = selectionKey(i.kind, i.id, i.model);
        if (have.has(key)) continue;
        have.add(key);
        added.push(i);
      }
      return added.length ? [...cur, ...added] : cur;
    });
  }, [data]);

  // 計測に使う要素の情報。②③④ の要素は点・向きをそのモデル → ① の変換で ① の座標にする（計測は ① の座標で行う）。
  const infoOf = useCallback(
    (s: CadSelection | null) => {
      if (!s) return undefined;
      const info = itemsOf(dataOf(s), s.kind)[s.id];
      const T = s.model ? compareTransforms.current[s.model - 1] : null;
      return info && T ? transformInfo(info, T) : info;
    },
    [dataOf]
  );
  // 計測のモードでクリックした点・要素。要る数だけ集まったら測る（平面どうしは平面以外をその場で断る）。
  const measurePick = useCallback(
    (pick: MeasurePick) => {
      const { tool, pending: cur } = measureRef.current;
      if (!tool) return;
      setMeasureError(null);
      if (tool === 'planes' && !isPlane(infoOf(pick.item))) {
        setMeasureError('notPlane');
        return;
      }
      const picks = [...cur, pick];
      if (picks.length < PICKS_NEEDED[tool]) {
        setPending(picks);
        return;
      }
      setPending([]);
      const out = measure(tool, picks, infoOf, (id, model) => sceneRef.current?.edgePointsOf(model, id) ?? []);
      if ('error' in out) setMeasureError(out.error);
      else setMeasurements((list) => [...list, out.ok].slice(-MEASUREMENTS_MAX));
    },
    [infoOf]
  );
  // PMI（3D ラベル・パネルの一覧）のクリック: 指す要素を選び、そこへ寄せる（選べない種類の要素も、寄せる範囲には含める）。
  // データムを拾うモードでクリックした点・穴を、拾っているデータムにする（穴のピンの直径は初めは穴の径）。
  // 点の枠（A〜D）には点、穴の枠（H1・H2）には穴だけを入れる（シーンは枠に合わせて拾うものを変えている）。
  const datumPickRef = useRef<(p: DatumScenePick) => void>(() => {});
  datumPickRef.current = (p: DatumScenePick) => {
    const name = datumPicking;
    if (!name || (p.type === 'hole') !== isHoleDatum(name)) return;
    setDatums((cur) => ({ ...cur, [name]: p.type === 'hole' ? { ...p, pin: Number(p.diameter.toFixed(3)) } : p }));
    setDatumPicking(null);
  };
  const selectPmiRef = useRef<(id: string) => void>(() => {});
  selectPmiRef.current = (id: string) => {
    const item = pmiById(data).get(id);
    if (!item) return;
    const items = pmiTargets(item);
    boxPick(
      items.filter((s) => kinds.includes(s.kind)),
      false
    );
    sceneRef.current?.fitItems(items);
  };
  const chooseMeasureTool = (tool: MeasureTool | null) => {
    setMeasureTool(tool);
    setPending([]);
    setMeasureError(null);
    if (tool) {
      setBoxMode('off');
      setPivotPicking(false);
      setDatumPicking(null);
    }
  };

  // 閉じる（確定・キャンセル・入れ替え）ときに今の状態を覚える。three.js の後片付け（下の effect）より前に呼ばれるよう、ここに置く。
  useEffect(
    () => () => {
      memoryFlush.current();
    },
    []
  );
  // three.js は import() で必要になったときだけ読む。
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    let disposed = false;
    // データを置き換えたとき（loadSurfaceAnalysis）は作り直したシーンに選択・表示等を当て直すので、いったん準備中に戻す
    // （status を見る effect がもう一度動く）。
    setStatus('loading');
    import('./cad/CadScene')
      .then(({ CadScene }) => {
        if (disposed) return;
        sceneRef.current = new CadScene(
          host,
          data,
          {
            onHover: setHover,
            onPick: toggle,
            onPickGroup: pickGroup,
            onBoxPick: boxPick,
            onPivotSet: () => setPivotPicking(false),
            onZebraBasePick: (p) => pointPickRef.current(p),
            onZebraLightDrag: setZebra,
            // 平面をドラッグしたら位置を変える（① の外接箱の少し外まで）。
            onSectionDrag: (offset) => setSection((cur) => ({ ...cur, offset: clampSection(data, cur, offset) })),
            // 平面の輪をドラッグしたら傾ける。
            // 輪で回すと、傾きの上限を超える向きでは軸を持ち替える（位置・残す側も合わせて変わる）。
            onSectionRotate: (next) => setSection((cur) => ({ ...cur, ...next })),
            onMeasurePick: measurePick,
            onPmiClick: (id) => selectPmiRef.current(id),
            onDatumPick: (p) => datumPickRef.current(p),
            onScalarHover: setScalarHover,
            onComparisonHover: setCompareHover,
            onValueLabelsChange: setValueLabelCount
          },
          sceneColors()
        );
        sceneRef.current.setMode(kinds[0]);
        setStatus('ready');
      })
      .catch((err) => {
        console.error('Could not start the 3D viewer', err);
        if (!disposed) setStatus('error');
      });
    return () => {
      disposed = true;
      sceneRef.current?.dispose();
      sceneRef.current = null;
    };
    // data・kinds は要素ごとに固定（key={element.id} で作り直す）。
  }, [data, kinds, toggle, pickGroup, boxPick, measurePick]);

  useEffect(() => {
    sceneRef.current?.setMode(mode);
  }, [mode, status]);
  useEffect(() => {
    sceneRef.current?.setSelection(selection);
  }, [selection, status]);
  useEffect(() => {
    sceneRef.current?.setBoxMode(boxMode);
  }, [boxMode, status]);
  useEffect(() => {
    sceneRef.current?.setSection(sectionOpen ? section : null);
  }, [sectionOpen, section, status]);
  // 位置合わせのパネルを開いていて ① が CAD（B-rep）のときは、① の面の範囲選択を枠の中の三角形（表示用のメッシュ）だけにする
  // （部分ベストフィットで大きな面の一部だけを使えるように）。クリックは面全体の三角形。
  const meshBoxSelect = alignOpen && hasReference && BREP_FORMATS.includes(data.source?.format ?? '');
  useEffect(() => {
    sceneRef.current?.setMeshBoxSelect(meshBoxSelect);
  }, [meshBoxSelect, status]);
  useEffect(() => {
    sceneRef.current?.setPivotPicking(pivotPicking);
  }, [pivotPicking, status]);
  // 基準点を選べるのはゼブラの平面の光源を表示しているときだけ。
  const basePickingOn = zebraBasePicking && analysisMode === 'zebra' && zebra.light === 'plane';
  useEffect(() => {
    // 3 点ゲージ・砥石の向きの 2 点も、同じ「クリックした点を返す」しくみで拾う（pointPickRef で振り分ける）。
    sceneRef.current?.setZebraBasePicking(basePickingOn || linePickingOn);
  }, [basePickingOn, linePickingOn, status]);
  // 光源をドラッグで動かせるのはゼブラの表示中だけ。範囲選択・回転中心・計測を後から選んだら、そちらを優先する
  // （どちらも左ボタンの操作なので、重ねない）。
  const lightDragOn = zebraLightDrag && analysisMode === 'zebra' && boxMode === 'off' && !pivotPicking && !measureTool;
  useEffect(() => {
    sceneRef.current?.setZebraLightDragging(lightDragOn);
  }, [lightDragOn, status]);
  useEffect(() => {
    // ほかの操作を選んだら、光源のドラッグは終える（やめた後に勝手に戻らないように）。
    if (boxMode !== 'off' || pivotPicking || measureTool) setZebraLightDrag(false);
  }, [boxMode, pivotPicking, measureTool]);
  const pointPickRef = useRef<(p: Vec3) => void>(() => {});
  pointPickRef.current = (p) => {
    if (!linePickingOn) {
      setZebra((z) => ({ ...z, planeBase: p }));
      setZebraBasePicking(false);
      return;
    }
    if (linePoints.length !== 1) {
      setLinePoints([p]);
      return;
    }
    const a = linePoints[0];
    const d = [p[0] - a[0], p[1] - a[1], p[2] - a[2]];
    const l = Math.hypot(d[0], d[1], d[2]);
    if (!(l > 0)) return;
    const dir: Vec3 = [d[0] / l, d[1] / l, d[2] / l];
    setLinePoints([a, p]);
    setPanelSettings((s) => ({ gauge: { ...s.gauge, lineDirection: dir }, stoning: { ...s.stoning, lineDirection: dir } }));
    setLinePicking(false);
  };
  // データムを拾えるのは位置合わせの欄を開いているときだけ。印も開いているときだけ出す。
  const datumPickingOn = alignOpen && datumPicking !== null;
  useEffect(() => {
    sceneRef.current?.setDatumPicking(datumPickingOn ? datumKind : null);
  }, [datumPickingOn, datumKind, status]);
  // データムごとの、位置合わせで拘束できなかった比較モデル（1〜3 = ② ③ ④）。偏差の公差（±）を理想の位置からの許容にする。
  const datumFailures = useMemo(() => {
    const out: Partial<Record<DatumName, number[]>> = {};
    alignInfos.forEach((info, i) => {
      if (info?.method !== 'datum' || !info.datums) return;
      for (const n of DATUM_NAMES) {
        const r = info.datums[n];
        if (r && datumFailed(r, tolerance)) (out[n] ??= []).push(i + 1);
      }
    });
    return out;
  }, [alignInfos, tolerance]);
  useEffect(() => {
    sceneRef.current?.setDatumOverlay(
      alignOpen ? DATUM_NAMES.flatMap((n) => (datums[n] ? [{ name: datumLabel(n, t), datum: datums[n]!, failed: datumFailures[n] }] : [])) : [],
      { fixtures: fixturesOn, padRadius }
    );
  }, [alignOpen, datums, datumFailures, fixturesOn, padRadius, status, t]);
  useEffect(() => {
    sceneRef.current?.setOriginAxesVisible(originAxes);
  }, [originAxes, status]);
  useEffect(() => {
    sceneRef.current?.setHoleAngle(holeAngle);
  }, [holeAngle, status]);
  useEffect(() => {
    sceneRef.current?.setHoleSizeTolerance(holeSizeTol);
  }, [holeSizeTol, status]);
  useEffect(() => {
    sceneRef.current?.setMeasureStep(pending.length);
  }, [pending, status]);
  useEffect(() => {
    sceneRef.current?.setPmiLabels(
      pmiLabels
        ? pmiItems.map((p) => ({ id: p.id, kind: p.kind, text: p.text, targets: pmiTargets(p), graphic: p.graphic, graphicOnly: p.graphicOnly }))
        : []
    );
  }, [pmiLabels, pmiItems, status]);
  // タイムアウトの残り（残りが TIMEOUT_WARN_SECONDS を切ったら出す。過ぎると backend がビューアを閉じる）。
  useEffect(() => {
    if (!deadline.current) return;
    const tick = () => {
      const left = Math.max(0, Math.round((deadline.current - Date.now()) / 1000));
      setRemaining(left <= TIMEOUT_WARN_SECONDS ? left : null);
    };
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, []);
  useEffect(() => {
    sceneRef.current?.setLocalAxis(localAxis);
  }, [localAxis, status]);
  useEffect(() => {
    sceneRef.current?.setVisibility({ ...kindVisible, hiddenParts, hiddenItems, swapped: hiddenSpace, model: modelVisible, compareEdges, baseEdges: compareBaseEdges });
  }, [kindVisible, hiddenParts, hiddenItems, hiddenSpace, modelVisible, compareEdges, compareBaseEdges, status]);
  useEffect(() => {
    sceneRef.current?.setColorOverrides(colors);
  }, [colors, status]);
  useEffect(() => {
    sceneRef.current?.setModelColor(hasRefModel ? modelColor : null);
  }, [hasRefModel, modelColor, status]);
  useEffect(() => {
    sceneRef.current?.setDiffVisible(diffVisible);
  }, [diffVisible, status]);
  useEffect(() => {
    sceneRef.current?.setSurfaceDisplay(surfaceDisplay);
    if (surfaceDisplay.mode !== 'scalar') setScalarHover(null);
  }, [surfaceDisplay, status]);
  useEffect(() => {
    // 「面」のチェックを外したら ②③④ もワイヤー表示（それぞれの色の線）にし、「エッジ」の表示に合わせて折れ目の線も描く。
    comparisons.forEach((_, i) =>
      sceneRef.current?.setComparisonOverlay(i, { visible: compareVisible[i], opacity: compareOpacity, color: compareColors[i] })
    );
  }, [comparisons, compareVisible, compareOpacity, compareColors, status]);
  useEffect(() => {
    sceneRef.current?.setDeviationDisplay(deviationOn ? { min: effDevRange.min, max: effDevRange.max, tolerance, outOfRange, zebraOverlay } : null);
    if (!deviationOn) setCompareHover(null);
  }, [deviationOn, effDevRange, tolerance, outOfRange, zebraOverlay, status]);
  // カラーマップを出している間だけ、クリックで値の吹き出しを足す。カラーマップを消したら吹き出しも消す。
  const colormapOn = deviationOn || surfaceDisplay.mode === 'scalar';
  // 左ドラッグで枠を描くモード（範囲の最大値が範囲選択より優先。CadScene と同じ）。カーソルと 3D 表示の上端の印で知らせる。
  const dragBoxMode: 'region' | 'window' | 'crossing' | null = colormapOn && valueRegion ? 'region' : boxMode !== 'off' ? boxMode : null;
  // 「クリックで値を表示」の間は面などを選ばない（CadScene.setValuePicking）。カーソル・枠・下端の印でモードを知らせる。
  const valueClickMode = colormapOn && valuePins && !dragBoxMode;
  // 値の吹き出しのモード（クリックで値を表示・範囲の最大値）がオンか。オンの間は選択モード（通常・範囲選択）は効かないので、
  // 選択モードの行ではどちらか片方だけを光らせる（値のモードを選ぶと範囲選択を切り、選択モードを選ぶと値のモードを切る）。
  const valueModeOn = colormapOn && (valuePins || valueRegion);
  const leaveValueMode = () => {
    if (!colormapOn) return;
    setValuePins(false);
    setValueRegion(false);
  };
  const enterValueMode = (kind: 'pins' | 'region') => {
    setValuePins(kind === 'pins');
    setValueRegion(kind === 'region');
    setBoxMode('off');
    chooseMeasureTool(null);
  };
  useEffect(() => {
    // 「範囲の最大値」でも吹き出しを出す（2 つは切り替え。どちらかがオンなら値を出す）。
    sceneRef.current?.setValuePicking(colormapOn && (valuePins || valueRegion));
    if (!colormapOn) sceneRef.current?.clearValueLabels();
  }, [colormapOn, valuePins, valueRegion, status]);
  useEffect(() => {
    sceneRef.current?.setValueRegion(valueRegion, { pos: t('cad.valueLabel.regionPos'), neg: t('cad.valueLabel.regionNeg') });
  }, [valueRegion, t, status]);
  const hasComparisonModel = usable.some(Boolean);
  useEffect(() => {
    sceneRef.current?.setValueLinked(hasComparisonModel && valueLinked);
  }, [hasComparisonModel, valueLinked, status]);
  useEffect(() => {
    // 吹き出しの文字は、マウスを乗せたときの値の表示と同じ書き方にする（曲率は曲率半径も）。
    sceneRef.current?.setValueFormat((model, v, marked) => {
      const mark = MODEL_MARKS[model] ?? '';
      if (deviationOn) return t('cad.deviation.value', { mark, value: `${v > 0 ? '+' : ''}${fmtScalar(v)}` }).trim();
      if (panelMode) {
        const text = t('cad.panel.value', { name: panelLabel, value: `${v > 0 ? '+' : ''}${fmtScalar(v)}` });
        return model > 0 || marked ? `${mark} ${text}` : text;
      }
      const text = curvDiffOn
        ? t('cad.curvature.diffValue', { value: `${v > 0 ? '+' : ''}${fmtScalar(v)}` })
        : t('cad.curvature.value', {
            value: fmtScalar(v),
            radius: Math.abs(v) > 1e-9 && curvatureKind !== 'gauss' ? fmtNum(1 / Math.abs(v)) : '∞'
          });
      return model > 0 || marked ? `${mark} ${text}` : text;
    });
  }, [deviationOn, curvatureKind, curvDiffOn, t, status, panelMode, panelLabel]);
  useEffect(() => {
    sceneRef.current?.setSplit(split, paneModels);
  }, [split, paneModels, status]);
  // ②③④ に映す値（曲率か、3 点ゲージ・砥石）。範囲と色は ① の表示と同じ。
  const compareScalarValues = useMemo(
    () => (panelMode ? comparisons.map((_, i) => panelValues[i + 1] ?? null) : compareCurvValues),
    [panelMode, comparisons, panelValues, compareCurvValues]
  );
  useEffect(() => {
    compareScalarValues.forEach((v, i) => sceneRef.current?.setComparisonCurvature(i, v));
  }, [compareScalarValues, status]);
  useEffect(() => {
    sceneRef.current?.setMeasureTool(measureTool);
  }, [measureTool, status]);
  useEffect(() => {
    // 3 点ゲージ・砥石の向きを 2 点で指定しているときは、その直線も重ねる。
    const showLine = panel?.direction === 'line' && linePoints.length > 0;
    const line =
      showLine && linePoints.length === 2
        ? [{ segments: [linePoints[0], linePoints[1]], points: [linePoints[0], linePoints[1]], labelAt: linePoints[1], label: t('cad.panel.lineLabel') }]
        : [];
    sceneRef.current?.setMeasureOverlay(
      // 座標の計測は今の座標系の値を出す（座標系を切り替えたら描き直す）。
      // 座標は点そのものに文字が重なって場所が分からなくなるので、点から引き出し線を出して横に置く。
      [...measurements.map((m) => ({ ...m.draw, label: measureLabel(m, localAxis), leader: m.tool === 'point' })), ...line],
      [...pending.map((p) => p.point), ...(showLine && linePoints.length === 1 ? linePoints : [])]
    );
  }, [measurements, pending, status, panel, linePoints, t, localAxis]);
  // 計測の途中なら Esc で拾った点を捨ててやり直す（ポインタがビューアの上にあるときだけ。拡大表示の Esc より先に効かせる）。
  useEffect(() => {
    if (!pending.length && !measureError) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || !pointerInside.current) return;
      e.stopImmediatePropagation();
      setPending([]);
      setMeasureError(null);
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [pending, measureError]);

  // 保存した後に色・表示を変えたら「保存しました」を消す（保存したファイルは前の内容のまま）。
  useEffect(() => {
    setSaveState((s) => (s.kind === 'saved' ? { kind: 'idle' } : s));
  }, [colors, hiddenParts, kindVisible, attributeEdits]);

  // テーマ（ライト / ダーク・アクセント色）の切り替えに追従する。
  useEffect(() => {
    const observer = new MutationObserver(() => {
      sceneRef.current?.applyTheme(sceneColors());
    });
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'style', 'class'] });
    return () => observer.disconnect();
  }, []);

  const hoverText = useMemo(() => {
    // 縫合で穴・外周の一覧が変わったら（topologyVersion）描き直す。
    void topologyVersion;
    if (pivotPicking) return t('cad.hintPivot');
    if (basePickingOn) return t('cad.hintZebraBase');
    if (lightDragOn) return t(zebra.light === 'plane' ? 'cad.hintZebraDragPlane' : 'cad.hintZebraDrag');
    if (datumPickingOn && datumPicking) return t(datumKind === 'hole' ? 'cad.hintDatumHole' : 'cad.hintDatumPoint', { name: datumLabel(datumPicking, t) });
    if (linePickingOn) return t('cad.hintPanelLine', { n: linePoints.length + 1 });
    let item = hover ? describeItem(hover) : '';
    if (hover?.kind === 'hole') {
      const n = hover.model
        ? holeGroup(dataOf(hover), hover.id, holeAngle, holeSizeTol).length
        : (sceneRef.current?.holeGroupOf(hover.id).length ?? holeGroup(data, hover.id, holeAngle, holeSizeTol).length);
      item +=
        holeSizeTol === null
          ? `  ${t('cad.holeGroup', { count: n, deg: fmt(holeAngle) })}`
          : `  ${t('cad.holeGroupSize', { count: n, deg: fmt(holeAngle), size: fmt(holeSizeTol) })}`;
    }
    if (measureTool) {
      if (measureError) return t(`cad.measure.error.${measureError}` as MessageKey);
      const hint = t(`cad.measure.hint.${measureTool}` as MessageKey, { n: pending.length + 1 });
      return item ? `${hint}  ${item}` : hint;
    }
    if (!item && mode === 'hole' && boxMode === 'off') return t('cad.hintHole', { deg: fmt(holeAngle) });
    if (!item && mode === 'outer' && boxMode === 'off') return t('cad.hintOuter');
    // 曲率・偏差の表示中は、マウスの下の値（曲率は曲率半径も）を先に出す。
    if (compareHover && analysisMode === 'curvature') {
      const v = compareHover.value;
      const value = `${MODEL_MARKS[compareHover.model] ?? ''} ${
        curvDiffOn
          ? t('cad.curvature.diffValue', { value: `${v > 0 ? '+' : ''}${fmtScalar(v)}` })
          : t('cad.curvature.value', {
              value: fmtScalar(v),
              radius: Math.abs(v) > 1e-9 && curvatureKind !== 'gauss' ? fmtNum(1 / Math.abs(v)) : '∞'
            })
      }`;
      return item ? `${value}  ${item}` : value;
    }
    if (panelMode && (compareHover || scalarHover !== null)) {
      const v = compareHover ? compareHover.value : (scalarHover ?? 0);
      const text = t('cad.panel.value', { name: panelLabel, value: `${v > 0 ? '+' : ''}${fmtScalar(v)}` });
      const value = compareHover ? `${MODEL_MARKS[compareHover.model] ?? ''} ${text}` : text;
      return item ? `${value}  ${item}` : value;
    }
    if (compareHover && deviationOn) {
      const v = compareHover.value;
      const value = t('cad.deviation.value', { mark: MODEL_MARKS[compareHover.model] ?? '', value: `${v > 0 ? '+' : ''}${fmtScalar(v)}` });
      return item ? `${value}  ${item}` : value;
    }
    if (scalarHover !== null && analysisMode === 'curvature') {
      const value = t('cad.curvature.value', {
        value: fmtScalar(scalarHover),
        radius: Math.abs(scalarHover) > 1e-9 && curvatureKind !== 'gauss' ? fmtNum(1 / Math.abs(scalarHover)) : '∞'
      });
      return item ? `${value}  ${item}` : value;
    }
    if (!item && colormapOn && valueRegion) return t('cad.valueLabel.regionHint');
    return item || t(boxMode === 'off' ? 'cad.hint' : 'cad.hintBox');
  }, [hover, data, dataOf, describeItem, t, boxMode, pivotPicking, basePickingOn, lightDragOn, zebra.light, datumPickingOn, datumPicking, datumKind, measureTool, measureError, pending, holeAngle, holeSizeTol, mode, topologyVersion, scalarHover, analysisMode, curvatureKind, curvDiffOn, compareHover, deviationOn, panelMode, panelLabel, linePickingOn, linePoints, colormapOn, valueRegion]);

  const selectAll = () => {
    const ids = sceneRef.current?.selectableIds(mode) ?? [];
    boxPick(
      ids.map((id) => ({ kind: mode, id })),
      false
    );
  };

  // 選んでいる要素（種類を問わない）と同じ色・同じ部品（レイヤー）の、今の種類の見えている要素をまとめて選ぶ。
  const sameKeys = useMemo(() => {
    const colorSet = new Set<string>();
    const partSet = new Set<number>();
    for (const s of selection) {
      // 同じ色・同じ部品は ① の要素で選ぶ。
      if (s.model) continue;
      const c = attributeColor(data, colors, s);
      if (c) colorSet.add(c);
      const p = partOf(data, s);
      if (p !== null) partSet.add(p);
    }
    return { colors: colorSet, parts: partSet };
  }, [selection, data, colors]);
  const canSameColor = sameKeys.colors.size > 0;
  const canSamePart = sameKeys.parts.size > 0 && mode !== 'part';
  const selectSame = (by: 'color' | 'part') => {
    const ids = (sceneRef.current?.selectableIds(mode) ?? []).filter((id) => {
      const s = { kind: mode, id };
      if (by === 'part') {
        const p = partOf(data, s);
        return p !== null && sameKeys.parts.has(p);
      }
      const c = attributeColor(data, colors, s);
      return c !== null && sameKeys.colors.has(c);
    });
    boxPick(
      ids.map((id) => ({ kind: mode, id })),
      false
    );
  };

  // 連続する面: 選んでいる面（穴・外周を選んでいればその周りの面、部品ならその面）とつながった面（面のまとまり。
  // 縫合・トポロジートレランスでの突き合わせを含む）の、見えている面をすべて選ぶ。
  const startFaces = useMemo(() => {
    // 縫合で穴・外周の周りの面が変わったら（topologyVersion）求め直す。
    void topologyVersion;
    const out = new Set<number>();
    for (const s of selection) {
      if (s.model) continue;
      if (s.kind === 'face') out.add(s.id);
      else if (s.kind === 'hole' || s.kind === 'outer') {
        const fs = itemsOf(data, s.kind)[s.id]?.faces;
        if (Array.isArray(fs)) for (const f of fs as number[]) out.add(f);
      } else if (s.kind === 'part') data.faces.forEach((f, i) => f.part === s.id && out.add(i));
    }
    return out;
  }, [selection, data, topologyVersion]);
  const canConnected = mode === 'face' && startFaces.size > 0;
  // 折れ角の閾値は、隣り合う面の折れ角があるデータ（縫合で求め直しても入る）のときだけ使える。
  const faceAngles = hasFaceAngles(data);
  const selectConnected = () => {
    const visible = new Set(sceneRef.current?.selectableIds('face') ?? []);
    boxPick(
      connectedFaces(data, startFaces, faceAngles && connectedAngleOn ? connectedAngle : null)
        .filter((id) => visible.has(id))
        .map((id) => ({ kind: 'face' as const, id })),
      false
    );
  };

  // 縫合: 縫合トレランスで穴・外周・面のまとまりを求め直す（app.py の cad_viewer_sew）。穴・外周の ID が変わるので、
  // 選んでいた・隠していた穴・外周は外す（元に戻すの履歴からも）。
  const sew = async (tolerance: number) => {
    if (!saveId || sewState.kind === 'sewing' || !Number.isFinite(tolerance) || tolerance < 0) return;
    setSewState({ kind: 'sewing' });
    const action: IAction = {
      id: '',
      name: 'cad_viewer_sew',
      payload: { save_id: saveId, tolerance },
      label: '',
      tooltip: '',
      forId: ''
    };
    try {
      const res = await chatApi.callAction(action, sessionId);
      const r = res?.response;
      if (!r?.ok) {
        setSewState({ kind: 'error', message: String(r?.error ?? t('cad.sewFailed')) });
        return;
      }
      replaceTopology(data, r as CadTopology);
      const cur = history.rewrite(withoutLoops);
      setSelection(cur.selection);
      setHiddenItems(cur.hiddenItems);
      // 非表示領域に入っている間に縫合したときは、入る前の選択（戻るときに戻す）からも古い ID の穴・外周を外す。
      stashedSelection.current = stashedSelection.current.filter((s) => s.kind !== 'hole' && s.kind !== 'outer');
      setHover(null);
      sceneRef.current?.reloadTopology();
      sewnRef.current = true;
      setAppliedSew(data.holes?.sewTolerance ?? 0);
      setTopologyVersion((v) => v + 1);
      setSewState({ kind: 'idle' });
      if ((mode === 'hole' && !data.holeList?.length) || (mode === 'outer' && !data.outerList?.length))
        setMode(kinds.includes('face') ? 'face' : kinds[0]);
    } catch (err) {
      setSewState({ kind: 'error', message: err instanceof Error ? err.message : t('cad.sewFailed') });
    }
  };
  // 面の多い CAD は、穴・外周・面のまとまり・ローカル座標系を求める前に開く（data.topologyDeferred）。backend が求め終わるのを
  // 待って受け取り、縫合と同じくデータに入れて縁の線だけ作り直す（シーン・選択・視点はそのまま）。
  const [topologyLoad, setTopologyLoad] = useState<{ kind: 'idle' } | { kind: 'busy' } | { kind: 'error'; message: string }>({ kind: 'idle' });
  const dataRef = useRef(data);
  dataRef.current = data;
  useEffect(() => {
    if (!saveId || !dataRef.current.topologyDeferred) return;
    let disposed = false;
    setTopologyLoad({ kind: 'busy' });
    const action: IAction = { id: '', name: 'cad_viewer_topology', payload: { save_id: saveId }, label: '', tooltip: '', forId: '' };
    void (async () => {
      let error = '';
      try {
        const res = await chatApi.callAction(action, sessionId);
        const r = res?.response;
        const cur = dataRef.current;
        if (disposed) return;
        if (!r?.ok) error = String(r?.error ?? t('cad.topologyLoadFailed'));
        else if (cur.topologyDeferred) {
          // 待つ間にゼブラ・曲率のデータ（穴・外周も入っている）に置き換わっていれば、そのまま使う。
          error = r.topologyError ? String(r.topologyError) : '';
          replaceTopology(cur, r as CadTopology);
          cur.localAxes = (r as CadTopology).localAxes;
          delete cur.topologyDeferred;
          sceneRef.current?.reloadTopology();
          setAppliedSew(cur.holes?.sewTolerance ?? 0);
        }
      } catch (err) {
        error = err instanceof Error ? err.message : t('cad.topologyLoadFailed');
      }
      if (disposed) return;
      const cur = dataRef.current;
      setCanSew(!!(cur.holes || cur.holeList?.length || cur.outerList?.length));
      setTopologyVersion((v) => v + 1);
      setTopologyLoad(error ? { kind: 'error', message: error } : { kind: 'idle' });
      setMode((m) => ((m === 'hole' && !cur.holeList?.length) || (m === 'outer' && !cur.outerList?.length) ? (kinds.includes('face') ? 'face' : kinds[0]) : m));
    })();
    return () => {
      disposed = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 開いたときに 1 回だけ受け取る
  }, []);
  // 後から求めた結果、穴・外周が無かったら、そのボタンは出さない（kinds はシーンを作り直さないよう変えない）。
  const kindFound = (k: 'hole' | 'outer') => !!data.topologyDeferred || [data, ...comparisons].some((d) => !!(k === 'hole' ? d.holeList : d.outerList)?.length);
  const shownKinds = kinds.filter((k) => (k !== 'hole' && k !== 'outer') || mode === k || appliedSew > 0 || kindFound(k));
  const topologyLoadText =
    topologyLoad.kind === 'busy' ? t('cad.topologyLoading') : topologyLoad.kind === 'error' ? `${t('cad.topologyLoadFailed')} ${topologyLoad.message}` : '';
  // ゼブラ・曲率のデータを後から作る（app.py の cad_viewer_analysis。開くときに作らなかったとき = data.analysisDeferred）。
  // backend が元の CAD ファイルをゼブラ用の細かさで三角形に分け直し、法線・主曲率を足したデータでパッケージを書き直すので、
  // 同じ data_id で取り直してデータを置き換える（シーンは作り直す）。穴・外周は三角形から求めるので ID が変わることがあり、
  // 縫合と同じく選んでいた・隠していた穴・外周を外す。法線の反転・縫合は backend が新しいデータにも当てる。
  const [analysisLoad, setAnalysisLoad] = useState<{ kind: 'idle' } | { kind: 'busy' } | { kind: 'error'; message: string }>({ kind: 'idle' });
  const analysisLoading = useRef(false);
  const loadSurfaceAnalysis = async () => {
    if (!saveId || !dataId || analysisLoading.current) return;
    analysisLoading.current = true;
    setAnalysisLoad({ kind: 'busy' });
    const action: IAction = {
      id: '',
      name: 'cad_viewer_analysis',
      payload: { save_id: saveId },
      label: '',
      tooltip: '',
      forId: ''
    };
    try {
      const res = await chatApi.callAction(action, sessionId);
      const r = res?.response;
      if (!r?.ok) {
        setAnalysisLoad({ kind: 'error', message: String(r?.error ?? t('cad.analysisLoadFailed')) });
        return;
      }
      if (r.reloaded) {
        const next = await fetchCadPackage(BACKEND_URL, dataId);
        const cur = history.rewrite(withoutLoops);
        setSelection(cur.selection);
        setHiddenItems(cur.hiddenItems);
        stashedSelection.current = stashedSelection.current.filter((s) => s.kind !== 'hole' && s.kind !== 'outer');
        setHover(null);
        setData(next);
        if ((mode === 'hole' && !next.holeList?.length) || (mode === 'outer' && !next.outerList?.length))
          setMode(kinds.includes('face') ? 'face' : kinds[0]);
      } else {
        // backend ではもう作ってあった（別の画面で作らせた等）。取り直さずに、もう頼まないようにする。
        setData((d) => ({ ...d, analysisDeferred: false }));
      }
      setAnalysisLoad({ kind: 'idle' });
    } catch (err) {
      setAnalysisLoad({ kind: 'error', message: err instanceof Error ? err.message : t('cad.analysisLoadFailed') });
    } finally {
      analysisLoading.current = false;
    }
  };
  const loadSurfaceAnalysisRef = useRef(loadSurfaceAnalysis);
  loadSurfaceAnalysisRef.current = loadSurfaceAnalysis;
  // ゼブラ・曲率・パネルの検査（どれも頂点ごとの正確な法線を使う）を選んだら作らせる（ボタン・ビューアの AI・前回の状態の復元のどれでも）。
  // 失敗したら、選び直すまでは頼み直さない。
  useEffect(() => {
    if (!data.analysisDeferred || analysisMode === 'normal' || analysisMode === 'deviation' || analysisLoad.kind !== 'idle') return;
    void loadSurfaceAnalysisRef.current();
  }, [analysisMode, data, analysisLoad.kind]);
  useEffect(() => {
    if (analysisLoad.kind === 'error') setAnalysisLoad({ kind: 'idle' });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 選び直したときだけ頼み直せるようにする
  }, [analysisMode]);
  const analysisLoadText =
    analysisLoad.kind === 'busy'
      ? t('cad.analysisLoading')
      : analysisLoad.kind === 'error'
        ? `${t('cad.analysisLoadFailed')} ${analysisLoad.message}`
        : '';

  const sewText =
    sewState.kind === 'sewing'
      ? t('cad.sewing')
      : sewState.kind === 'error'
        ? `${t('cad.sewFailed')} ${sewState.message}`
        : appliedSew > 0
          ? t('cad.sewn', { tol: fmt(appliedSew), holes: data.holeList?.length ?? 0, outers: data.outerList?.length ?? 0 })
          : '';

  // 法線（面の表裏）: 反転・そろえ（app.py の cad_viewer_normals、src/cad/normals.py）。データ（① ②③④）単位で変える。
  // backend が反転した面をモデルごとに返すので、同じ書き換えをそのモデルのデータにも当て（flipFacesInData）、三角形・法線を
  // 作り直す。反転の対象は、クリックで選んだ要素（面・エッジ・部品など）が属するデータ。
  const selectedNormalModels = useMemo(() => [...new Set(selection.map((s) => s.model ?? 0))].sort((a, b) => a - b), [selection]);
  const changeNormals = async (
    op: 'flip' | 'unify',
    models?: number[]
  ): Promise<{ ok: boolean; count: number; message?: string }> => {
    if (!saveId || normalsState.kind === 'busy') return { ok: false, count: 0, message: 'busy' };
    // そろえるは選択を使わず、すべてのデータに当てる（閉じた形は外向き・開いた形は面積の多い側。逆なら続けてそのデータを「反転」する）。
    const targets = op === 'flip' ? (models ?? selectedNormalModels) : [];
    if (op === 'flip' && !targets.length) return { ok: false, count: 0, message: t('cad.normalsNoModels') };
    setNormalsState({ kind: 'busy' });
    const action: IAction = {
      id: '',
      name: 'cad_viewer_normals',
      payload: { save_id: saveId, op, models: targets },
      label: '',
      tooltip: '',
      forId: ''
    };
    try {
      const r = (await chatApi.callAction(action, sessionId))?.response;
      if (!r?.ok) {
        const message = String(r?.error ?? t('cad.normalsFailed'));
        setNormalsState({ kind: 'error', message });
        return { ok: false, count: 0, message };
      }
      let count = 0;
      for (const res of Array.isArray(r.results) ? r.results : []) {
        const k = typeof res?.model === 'number' ? res.model : -1;
        const flipped = (Array.isArray(res?.flipped) ? res.flipped : []).filter((x: unknown): x is number => typeof x === 'number');
        const target = k === 0 ? data : k > 0 ? data.comparisons?.[k - 1] : undefined;
        if (!target?.mesh || !flipped.length) continue;
        flipFacesInData(target as CadData, flipped);
        sceneRef.current?.reloadNormals(k);
        count += flipped.length;
      }
      if (count) {
        normalsChangedRef.current = true;
        setNormalsVersion((v) => v + 1);
      }
      setNormalsState({ kind: 'done', count });
      return { ok: true, count };
    } catch (err) {
      const message = err instanceof Error ? err.message : t('cad.normalsFailed');
      setNormalsState({ kind: 'error', message });
      return { ok: false, count: 0, message };
    }
  };
  const normalsText =
    normalsState.kind === 'busy'
      ? t('cad.normalsBusy')
      : normalsState.kind === 'error'
        ? `${t('cad.normalsFailed')} ${normalsState.message}`
        : normalsState.kind === 'done'
          ? t('cad.normalsDone', { count: normalsState.count })
          : '';
  useEffect(() => {
    sceneRef.current?.setBackFaceTint(backFaces);
  }, [backFaces, status]);

  // スクリーンショット（app.py の cad_viewer_screenshot）: 今の画面を画面の大きさのまま PNG にして保存し、@N に登録する
  // （チャットにダウンロードボタンが出る。確定・閉じたときにメインの AI へ一覧を伝える）。label は何を撮ったかのメモ。
  const takeScreenshot = async (label = ''): Promise<{ ok: boolean; token?: string; message?: string }> => {
    if (!saveId || shotState.kind === 'busy') return { ok: false, message: 'busy' };
    const image = sceneRef.current?.snapshot(SCREENSHOT_MAX_LONG_SIDE) ?? null;
    if (!image) {
      setShotState({ kind: 'error', message: t('cad.screenshotFailed') });
      return { ok: false, message: t('cad.screenshotFailed') };
    }
    setShotState({ kind: 'busy' });
    const action: IAction = { id: '', name: 'cad_viewer_screenshot', payload: { save_id: saveId, image, label }, label: '', tooltip: '', forId: '' };
    try {
      const r = (await chatApi.callAction(action, sessionId))?.response;
      if (!r?.ok) {
        const message = String(r?.error ?? t('cad.screenshotFailed'));
        setShotState({ kind: 'error', message });
        return { ok: false, message };
      }
      setShotState({ kind: 'saved', token: String(r.token ?? r.path ?? ''), count: Number(r.count ?? 1) });
      return { ok: true, token: String(r.token ?? r.path ?? '') };
    } catch (err) {
      const message = err instanceof Error ? err.message : t('cad.screenshotFailed');
      setShotState({ kind: 'error', message });
      return { ok: false, message };
    }
  };
  const shotText =
    shotState.kind === 'saved'
      ? t('cad.screenshotSaved', { token: shotState.token, count: shotState.count })
      : shotState.kind === 'error'
        ? `${t('cad.screenshotFailed')} ${shotState.message}`
        : '';

  // 表示・非表示（CAD の「表示/非表示」と「表示/非表示空間の切り替え」）。
  const hiddenCount = hiddenItems.size + hiddenParts.size;
  /** 選んでいる要素を隠す（部品は部品ごと、ほかは要素ごと）。隠したものは選択から外す。 */
  const hideSelected = () => {
    if (!selection.length) return;
    const parts = new Set(hiddenParts);
    const items = new Set(hiddenItems);
    for (const s of selection) {
      // 隠せるのは ① の要素だけ（②③④ はサイドバーの「比較モデル」でモデルごとに隠す）。
      if (s.model) continue;
      if (s.kind === 'part') parts.add(s.id);
      else items.add(selectionKey(s.kind, s.id));
    }
    if (parts.size !== hiddenParts.size) setHiddenParts(parts);
    if (items.size !== hiddenItems.size) setHiddenItems(items);
    setSelection([]);
  };
  const enterHiddenSpace = () => {
    stashedSelection.current = selection;
    setSelection([]);
    setHiddenSpace(true);
    setMeasureOpen(false);
    chooseMeasureTool(null);
    setPivotPicking(false);
  };
  /** 元の画面に戻る。入る前の選択に、表示に戻した要素（shown）を加えて選ぶ。 */
  const leaveHiddenSpace = (shown: CadSelection[] = []) => {
    const keep = stashedSelection.current;
    stashedSelection.current = [];
    const have = new Set(keep.map((s) => selectionKey(s.kind, s.id, s.model)));
    setSelection([...keep, ...shown.filter((s) => !have.has(selectionKey(s.kind, s.id, s.model)))]);
    setHiddenSpace(false);
  };
  /**
   * 非表示領域で選んだ要素を表示に戻して、元の画面に戻る。部品ごと隠した要素は、その部品ごと表示に戻す。
   * 穴・外周は周りの面がすべて隠れていると隠れるので、周りの面も戻す。
   */
  const showSelected = () => {
    const parts = new Set(hiddenParts);
    const items = new Set(hiddenItems);
    const unhide = (s: CadSelection) => {
      if (s.kind === 'part') {
        parts.delete(s.id);
        return;
      }
      items.delete(selectionKey(s.kind, s.id, s.model));
      const p = partOf(data, s);
      if (p !== null) parts.delete(p);
      const info = itemsOf(data, s.kind)[s.id];
      if ((s.kind === 'hole' || s.kind === 'outer') && Array.isArray(info?.faces))
        for (const f of info.faces as number[]) unhide({ kind: 'face', id: f });
      // 部品の番号を持たない頂点は、つながるエッジの部品で隠れる。
      if (s.kind === 'vertex' && p === null && Array.isArray(info?.edges))
        for (const e of info.edges as number[]) {
          const ep = partOf(data, { kind: 'edge', id: e });
          if (ep !== null) parts.delete(ep);
        }
    };
    selection.forEach(unhide);
    if (parts.size !== hiddenParts.size) setHiddenParts(parts);
    if (items.size !== hiddenItems.size) setHiddenItems(items);
    leaveHiddenSpace(selection);
  };
  const showAll = () => {
    if (hiddenParts.size) setHiddenParts(new Set());
    if (hiddenItems.size) setHiddenItems(new Set());
    leaveHiddenSpace();
  };

  // Esc: 通常以外のモード（非表示領域・計測・回転中心・範囲選択）なら通常に戻し、通常のときは全選択解除。
  // 拡大表示は戻さない（「戻す」ボタンだけ）。ポインタがビューアの上にあるか、ビューアの中にフォーカスがあるとき
  // （拡大表示中はいつでも）だけ効き、文字の入力欄の中では何もしない。計測の途中の点を捨てる Esc は先に効く（上の capture）。
  const onEscape = useRef<(e: KeyboardEvent) => void>(() => {});
  onEscape.current = (e: KeyboardEvent) => {
    const bar = barRef.current;
    const target = e.target as HTMLElement | null;
    if (!bar || closing) return;
    if (!(fullScreen || pointerInside.current || (target && bar.contains(target)))) return;
    if (target && (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName))) return;
    if (hiddenSpace) leaveHiddenSpace();
    else if (measureOpen || measureTool) {
      setMeasureOpen(false);
      chooseMeasureTool(null);
    } else if (pivotPicking) setPivotPicking(false);
    else if (basePickingOn) setZebraBasePicking(false);
    else if (lightDragOn) setZebraLightDrag(false);
    else if (linePickingOn) setLinePicking(false);
    else if (datumPickingOn) setDatumPicking(null);
    else if (boxMode !== 'off') setBoxMode('off');
    else if (selection.length) setSelection([]);
    // 拡大表示は Esc では戻さない（モードや選択を解除するつもりで押した Esc で拡大が解けると邪魔なため。「戻す」ボタンで戻す）。
    else return;
    e.preventDefault();
  };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !e.isComposing) onEscape.current(e);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const colorChanges = (): CadColorChanges => {
    const changes: CadColorChanges = { faces: {}, parts: {} };
    colors.faces.forEach((hex, id) => (changes.faces[String(id)] = hex));
    colors.parts.forEach((hex, id) => (changes.parts[String(id)] = hex));
    return changes;
  };
  const viewState = (): CadViewState => {
    const h = history.entries();
    const saved = serializeHistory(data, h.past, h.future, { selection, colors, hiddenParts, hiddenItems, kindVisible, attributeEdits });
    return {
      hidden_parts: [...hiddenParts],
      visible: kindVisible,
      ...(Object.keys(attributeEdits).length ? { attributes: attributeEdits } : {}),
      ...(saved ? { history: saved } : {}),
      // ②③④ の座標系は ① のビューア用データに無いので、① の座標に動かした向き・原点も渡す（backend の _valid_local_axis）。
      ...(localAxis ? { local_axis: localAxis.id, ...(localAxis.model ? { local_axis_def: localAxis } : {}) } : {}),
      ...(sewnRef.current ? { sewn: true } : {}),
      ...(normalsChangedRef.current ? { normals_changed: true } : {}),
      ...(hasReference ? { deviation_tolerance: tolerance } : {})
    };
  };
  /**
   * 開き直すビューアへ、AI とのやり取りを渡す。task: AI が今の指示の途中で開き直した（開き直したビューアで続ける）。
   * 利用者が開き直したときは続けない。keepView: 視点・解析の設定も引き継ぐ（同じ形の別の版のとき）。
   */
  const carryAi = (task: { round: number; from?: 'agent' } | null, keepView: boolean): string =>
    putAiCarry({
      log: aiLogRef.current,
      logBase: aiLogBase.current,
      round: task?.round ?? 0,
      from: task?.from,
      returnResult,
      resume: !!task,
      autoHandoff: autoHandoffRef.current,
      memoryKey: keepView ? memoryKey : null
    });
  const swap = (model: number | number[], task: { round: number; from?: 'agent' } | null = null): boolean => {
    if (closing) return false;
    setClosing('swap');
    aiRun.current++;
    onSwap(model, carryAi(task, false));
    return true;
  };
  /** 読み込み済みのモデル（openId）で開き直す。 */
  const openPrepared = (openId: string, task: { round: number; from?: 'agent' } | null, keepView: boolean) => {
    setClosing('open');
    aiRun.current++;
    onOpenModel(openId, colorChanges(), viewState(), carryAi(task, keepView));
  };
  /** 「前のモデル」: backend に読み込ませてから開き直す（読めなければ今のまま）。 */
  const goBack = async () => {
    if (closing || aiBusy) return;
    setClosing('open');
    const action: IAction = { id: '', name: 'cad_viewer_previous', payload: { save_id: saveId }, label: '', tooltip: '', forId: '' };
    let error = '';
    try {
      const r = (await chatApi.callAction(action, sessionId))?.response;
      if (r?.ok && typeof r.open_id === 'string') {
        openPrepared(r.open_id, null, true);
        return;
      }
      error = String(r?.error ?? t('cad.ai.failedUnknown'));
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
    }
    setClosing(null);
    setAiOpen(true);
    pushAi({ role: 'error', text: t('cad.previousFailed', { error }) });
  };
  /**
   * ビューアを閉じ、選択・色・表示・測った値をメインの AI へ返す（「閉じる」ボタン・引き継ぎのカード）。
   * taskDone: メインの AI が任せた指示をビューアの AI が終え、利用者が結果を返すのを認めた。
   * byAi: ビューアの AI が提案した引き継ぎ（taskDone も含めて closed_by_ai を付ける）。付いていない＝利用者が「閉じる」を押したときは、
   * メインの AI への指示が無いので、backend がメインの AI を呼ばずにそのターンを終える（src/tools/cad_viewer.py の _closed_without_request）。
   * message: メインの AI への依頼（ビューアの AI の handoff 操作。利用者がカードで直したもの）。
   */
  const submit = (opts: { taskDone?: boolean; byAi?: boolean; message?: string } = {}) => {
    if (closing) return;
    setClosing('submit');
    const taskDone = !!opts.taskDone;
    const byAi = taskDone || !!opts.byAi;
    const text = (opts.message ?? '').trim();
    // 指示があるときだけ、今の画面（選んだ要素の強調を含む）を低解像度で撮って AI へ一緒に見せる。
    const screenshot = text ? (sceneRef.current?.snapshot(screenshotLongSide) ?? null) : null;
    // 右のパネルの AI のループは止め、そのやり取りをメインの AI へ一緒に伝える（ビューアの中で何をしたかの文脈）。
    aiRun.current++;
    const aiEntries = logForAi(aiLogRef.current);
    onSubmit(
      selection,
      colorChanges(),
      text,
      {
        ...viewState(),
        ...(aiEntries.length ? { ai_log: aiEntries } : {}),
        ...(taskDone ? { ai_task_done: true } : {}),
        ...(byAi ? { closed_by_ai: true } : {})
      },
      screenshot,
      measurements.map((m) => m.result)
    );
  };

  // 変えた色・隠した部品を反映した 3D モデルを書き出す（app.py の cad_viewer_save）。書き出すモデル（① か ②③④）と
  // 形式（STEP・IGES・STL・DXF。元の形式で選べるものが変わる）を選び、②③④ は ① に位置合わせした位置で書ける。
  // ダウンロードボタンは backend がチャットに出す。ビューアは閉じない。
  const [saveModel, setSaveModel] = useState(0);
  const [saveAligned, setSaveAligned] = useState(true);
  const saveSource = saveModel === 0 ? data : comparisons[saveModel - 1];
  const saveFormats = useMemo(() => exportFormatsOf(saveSource ?? null), [saveSource]);
  const [saveFormat, setSaveFormat] = useState<ExportFormat | null>(null);
  const saveFormatNow = saveFormat && saveFormats.includes(saveFormat) ? saveFormat : (saveFormats[0] ?? null);
  const [stepSchema, setStepSchema] = useState<StepSchema>(stepSchemaDefault);
  const [saveMenu, setSaveMenu] = useState(false);
  const saveWrapRef = useRef<HTMLSpanElement>(null);
  // 書き出しの窓は、外側をクリック・Esc でも閉じる（やめたいとき）。
  useEffect(() => {
    if (!saveMenu) return;
    const onDown = (e: PointerEvent) => {
      if (saveWrapRef.current && !saveWrapRef.current.contains(e.target as Node)) setSaveMenu(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        setSaveMenu(false);
      }
    };
    document.addEventListener('pointerdown', onDown, true);
    document.addEventListener('keydown', onKey, true);
    return () => {
      document.removeEventListener('pointerdown', onDown, true);
      document.removeEventListener('keydown', onKey, true);
    };
  }, [saveMenu]);
  const save = async () => {
    if (!saveId || saveState.kind === 'saving' || !saveFormatNow) return;
    setSaveState({ kind: 'saving' });
    setSaveMenu(false);
    const action: IAction = {
      id: '',
      name: 'cad_viewer_save',
      payload: { save_id: saveId, colors: colorChanges(), ...viewState(), format: saveFormatNow, model: saveModel, aligned: saveAligned, step_schema: stepSchema },
      label: '',
      tooltip: '',
      forId: ''
    };
    try {
      const res = await chatApi.callAction(action, sessionId);
      const r = res?.response;
      if (r?.ok)
        setSaveState({
          kind: 'saved',
          path: String(r.path ?? ''),
          // 書き出しの注意書き（PMI を書けなかった・DXF では面の色を書けない等）。黙って欠けたファイルにしないよう出す。
          notes: Array.isArray(r.notes) ? r.notes.map((n: unknown) => String(n)).filter(Boolean) : []
        });
      else setSaveState({ kind: 'error', message: String(r?.error ?? t('cad.saveFailed')) });
    } catch (err) {
      setSaveState({ kind: 'error', message: err instanceof Error ? err.message : t('cad.saveFailed') });
    }
  };
  // 比較モデルの ① への位置合わせをやり直す（app.py の cad_viewer_align）。偏差の値は返ってきた ID で取りに行く。
  const selectedFaceIds = useMemo(() => selection.filter((s) => s.kind === 'face' && !s.model).map((s) => s.id), [selection]);
  const alignModels = useMemo(
    () => comparisons.flatMap((c, i) => (usable[i] && c.deviation?.values ? [i] : [])),
    [comparisons, usable]
  );
  // extra は前に開いたときの位置合わせを戻すとき（method "transform"。合わせるモデルと変換を渡し、解析の表示は変えない）。
  const runAlign = async (
    method: 'bestfit' | 'faces' | 'datum' | 'reset' | 'initial' | 'transform',
    extra?: { models: number[]; transforms: Record<string, number[][]>; alignments: Record<string, unknown> }
  ) => {
    if (!saveId || alignState.kind === 'busy') return;
    const models = extra?.models ?? (alignTarget >= 0 ? [alignTarget] : alignModels);
    setAlignState({ kind: 'busy', progress: null, stage: 'prepare', method, models: models.map((i) => i + 1) });
    // 計算の進み具合を問い合わせる（backend は比較モデルごとに並べて合わせ、その平均を返す）。答えが返るまで続ける。
    let polling = true;
    const poll = async () => {
      while (polling) {
        await new Promise((r) => setTimeout(r, ALIGN_POLL_MS));
        if (!polling) return;
        try {
          const st = (await chatApi.callAction(alignStatusAction({ save_id: saveId }), sessionId))?.response;
          // 計算を終えて結果を書いている間（running のまま段階が空）は、表示を「準備中」に戻さない。
          if (polling && st?.ok && st.running && st.stage)
            setAlignState((cur) =>
              cur.kind === 'busy' ? { ...cur, progress: typeof st.progress === 'number' ? st.progress : null, stage: String(st.stage ?? '') } : cur
            );
        } catch {
          // 問い合わせに失敗しても計算は続いている（次の問い合わせで出す）。
        }
      }
    };
    void poll();
    const action: IAction = {
      id: '',
      name: 'cad_viewer_align',
      payload: {
        save_id: saveId,
        models,
        method,
        faces: selectedFaceIds,
        // 範囲選択で面の一部だけを選んだときは、その三角形で合わせる（クリックで選んだ面は面全体の三角形）。
        ...(method === 'faces' ? { triangles: triangleRuns(selection, data.mesh.faceRanges) ?? undefined } : {}),
        datums,
        datum_mode: datumMode,
        pad_radius: padRadius,
        hole_edge_fit: holeEdgeFit,
        hole_edge_sigma: holeEdgeSigma,
        bestfit_side: bestfitSide,
        tolerance,
        ...(extra ? { transforms: extra.transforms, alignments: extra.alignments } : {})
      },
      label: '',
      tooltip: '',
      forId: ''
    };
    try {
      const res = await chatApi.callAction(action, sessionId);
      polling = false;
      const r = res?.response;
      if (r?.cancelled) {
        setAlignState({ kind: 'cancelled' });
        return;
      }
      if (!r?.ok) {
        setAlignState({ kind: 'error', message: String(r?.error ?? t('cad.align.failedUnknown')) });
        return;
      }
      type AlignResultPayload = { model: number; values_id: string; transform?: { matrix?: unknown }; alignment?: CadAlignmentInfo; stats?: CadDeviationStats };
      const results = (Array.isArray(r.results) ? r.results : []) as AlignResultPayload[];
      const fetched = await Promise.all(results.map((x) => fetchCadFloat32(BACKEND_URL, String(x.values_id))));
      const valuesNext = [...deviationValues];
      const infosNext = [...alignInfos];
      const statsNext = [...alignStatsList];
      results.forEach((x, k) => {
        if (!(x.model >= 0 && x.model < comparisons.length)) return;
        valuesNext[x.model] = fetched[k];
        infosNext[x.model] = x.alignment ?? null;
        statsNext[x.model] = x.stats ?? null;
        sceneRef.current?.setComparisonValues(x.model, fetched[k]);
        const matrix = x.transform?.matrix;
        if (isMatrix4(matrix)) {
          sceneRef.current?.setComparisonOverlay(x.model, { matrix });
          compareTransforms.current[x.model] = matrix;
        }
      });
      setDeviationValues(valuesNext);
      setAlignInfos(infosNext);
      setAlignStatsList(statsNext);
      // 一部のモデルだけ合わせられなかったときは、その理由を出す（止めたモデルは理由に出さない）。
      const errors = ((Array.isArray(r.errors) ? r.errors : []) as { model: number; error: string; cancelled?: boolean }[]).filter((e) => !e.cancelled);
      setAlignState(
        errors.length
          ? { kind: 'error', message: errors.map((e) => `${MODEL_MARKS[e.model + 1] ?? ''} ${e.error}`).join(' / ') }
          : { kind: 'idle' }
      );
      // 合わせたら偏差の色を見せる（前の位置合わせを戻したときは、戻した解析の表示のまま）。
      if (!extra) setAnalysisMode('deviation');
    } catch (err) {
      setAlignState({ kind: 'error', message: err instanceof Error ? err.message : t('cad.align.failedUnknown') });
    } finally {
      polling = false;
    }
  };
  // 曲率の「① との差」を開いたら・位置を合わせ直したら、②③④ の頂点に対応する ① の曲率を取り直す。
  useEffect(() => {
    if (!curvDiffOn) return;
    const models = compareCurvature.flatMap((c, i) => (c && deviationValues[i] ? [i] : []));
    if (!models.length) return;
    let alive = true;
    setCurvDiffState({ kind: 'busy' });
    // 前の位置で求めた ① の曲率で差を描かない（取り直す間は ②③④ も灰色）。
    setBaseCurvAt([]);
    const action: IAction = { id: '', name: 'cad_viewer_curvature_ref', payload: { save_id: saveId, models }, label: '', tooltip: '', forId: '' };
    void (async () => {
      try {
        const r = (await chatApi.callAction(action, sessionId))?.response;
        if (!alive) return;
        if (!r?.ok) {
          setCurvDiffState({ kind: 'error', message: String(r?.error ?? t('cad.align.failedUnknown')) });
          return;
        }
        const results = (Array.isArray(r.results) ? r.results : []) as { model: number; values_id: string }[];
        const fetched = await Promise.all(results.map((x) => fetchCadFloat32(BACKEND_URL, String(x.values_id))));
        if (!alive) return;
        const next: (Float32Array | null)[] = comparisons.map(() => null);
        results.forEach((x, k) => {
          if (x.model >= 0 && x.model < next.length) next[x.model] = fetched[k];
        });
        setBaseCurvAt(next);
        setCurvDiffState({ kind: 'idle' });
      } catch (err) {
        if (alive) setCurvDiffState({ kind: 'error', message: err instanceof Error ? err.message : t('cad.align.failedUnknown') });
      }
    })();
    return () => {
      alive = false;
    };
    // deviationValues は位置を合わせ直すと変わる（そのときの位置で取り直す）。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [curvDiffOn, deviationValues, normalsVersion]);
  // 位置合わせの「キャンセル」: backend の計算を止める（止まると cad_viewer_align が cancelled を返す）。
  const cancelAlign = () => {
    if (!saveId) return;
    void chatApi.callAction(alignStatusAction({ save_id: saveId, cancel: true }), sessionId).catch(() => {});
  };
  // データムを拾い始める（null でやめる）。ほかのクリックで点を拾うモード（計測・回転中心・ゼブラの基準点）はやめる。
  const pickDatum = (name: DatumName | null) => {
    setDatumPicking(name);
    if (name) {
      chooseMeasureTool(null);
      setPivotPicking(false);
      setZebraBasePicking(false);
      setZebraLightDrag(false);
      setLinePicking(false);
    }
  };
  const setPin = (name: DatumName, pin: number) =>
    setDatums((cur) => {
      const d = cur[name];
      return d?.type === 'hole' ? { ...cur, [name]: { ...d, pin } } : cur;
    });

  const saveText =
    saveState.kind === 'saved'
      ? saveState.notes.length
        ? t('cad.savedWithNotes', { path: saveState.path, notes: saveState.notes.join(' / ') })
        : t('cad.saved', { path: saveState.path })
      : saveState.kind === 'error'
        ? `${t('cad.saveFailed')} ${saveState.message}`
        : '';

  const summary = `${data.source.format ?? ''}${data.source.path ? ' ' + data.source.path.split(/[\\/]/).pop() : ''}  ${data.bbox.size
    .map(fmt)
    .join(' × ')}${data.units !== 'unknown' ? ' ' + data.units : ''}`;

  // 左のサイドバーの「選択」タブ: 選んでいる要素のタグ（数万件になりうるので、3D 表示の下ではなくパネルに出す）。
  const selectionPanel = (
    <div className="cad-viewer-selected">
      {selection.length === 0 ? (
        <span className="cad-viewer-empty">{t('cad.noneSelected')}</span>
      ) : (
        <>
          <button type="button" className="cad-viewer-clear" onClick={() => setSelection([])}>
            {t('cad.clear')}
          </button>
          {selection.map((s) => (
            <span
              key={`${s.model ?? 0}-${s.kind}-${s.id}`}
              className="cad-viewer-tag"
              title={describeItem(s)}
            >
              {label(s)}
              <button type="button" aria-label={t('cad.remove')} onClick={() => toggle(s)}>
                ×
              </button>
            </span>
          ))}
        </>
      )}
    </div>
  );
  // 右のパネル（計測・解析表示・位置合わせの設定）は、どれかを開いているときだけ出す。
  // 「法線」は保存先があり面を持つデータで、隠した要素を表示している間（選択が隠した要素になる）以外に使える。
  const normalsAvailable = !!saveId && kinds.includes('face') && !hiddenSpace;
  const toolsOpen = measureOpen || analysisMode !== 'normal' || (alignOpen && hasReference) || sectionOpen || (normalsOpen && normalsAvailable);
  const closeMeasure = () => {
    setMeasureOpen(false);
    chooseMeasureTool(null);
  };

  // ---- 右のパネルの AI（指示した操作をビューアで実行する。app.py の cad_viewer_ai、src/cad/viewer_ai.py、cad/aiOps.ts） ----
  // ループはここで回す: 指示とモデルの概要を送る → AI が操作の並びを返す → ここで当てて結果をやり取りに足す → 終わるまで繰り返す。
  // 既定で開いておく（AI が使えるとき＝aiEnabled のときだけ表示される）。
  const [aiOpen, setAiOpen] = useState(true);
  // 開き直したビューアなら、前のビューアから渡されたやり取り。
  const [carry] = useState(() => getAiCarry(aiCarryId));
  const returnResult = aiReturnResult || !!carry?.returnResult;

  // ---- 前に開いたときの状態を戻す・覚える（cad/viewerMemory.ts。ブラウザの localStorage に、モデルの組ごと） ----
  // 視点・解析の表示とその設定・画面分割・比較モデルの見せ方・位置合わせ等を覚え、同じモデルをもう一度開いたら戻す
  // （誤って閉じても設定し直さずに済むように）。選択・色の変更・隠した要素は戻さない。
  const memoryKey = useMemo(() => viewerMemoryKey(data), [data]);
  const memoryShape = useMemo(() => shapeSignature(data), [data]);
  // 戻すのを試したか（試す前に覚えると、初めの既定値で前の状態を上書きしてしまう）。
  const memoryRestored = useRef(false);
  const memoryUi = {
    analysisMode,
    zebra,
    curvatureKind,
    curvSmooth,
    curvRange,
    devRange,
    tolerance,
    rangeLinked,
    outRange,
    zebraOverlayKind,
    valuePins,
    valueRegion,
    valueLinked,
    panelSettings,
    panelThreshold,
    panelRange,
    panelSelectedOnly,
    split,
    paneModels,
    compareVisible,
    compareOpacity,
    compareEdges,
    compareBaseEdges,
    compareColors,
    modelVisible,
    modelColor,
    kindVisible,
    originAxes,
    pmiLabels,
    sidebarOpen,
    alignOpen,
    alignTarget,
    datumMode,
    bestfitSide,
    padRadius,
    holeEdgeFit,
    holeEdgeSigma,
    fixturesOn,
    holeAngle,
    holeSizeOn,
    holeSize,
    connectedAngleOn,
    connectedAngle,
    mode,
    aiOpen,
    localAxisId,
    datums
  };
  const memorySnapshot = (): Omit<ViewerMemory, 'version' | 'savedAt'> => {
    // 位置合わせは、開いたときの位置と違うモデルだけ覚える。
    const transforms: Record<string, number[][]> = {};
    const alignments: Record<string, unknown> = {};
    compareTransforms.current.forEach((T, i) => {
      const initial = comparisons[i]?.deviation?.transform;
      if (T && JSON.stringify(T) !== JSON.stringify(initial ?? null)) {
        transforms[String(i)] = T;
        alignments[String(i)] = alignInfos[i] ?? null;
      }
    });
    return {
      shape: memoryShape,
      camera: sceneRef.current?.getCameraState() ?? null,
      ui: memoryUi,
      alignment: Object.keys(transforms).length ? { transforms, alignments } : null
    };
  };
  const memoryFlush = useRef<() => void>(() => {});
  memoryFlush.current = () => {
    if (memoryRestored.current) saveViewerMemory(memoryKey, memorySnapshot());
  };
  // 描けるようになったら 1 回だけ戻す。
  useEffect(() => {
    if (status !== 'ready' || memoryRestored.current) return;
    memoryRestored.current = true;
    // 形を変えた新しい版を開いたとき（open_model の compare）は、前の版の視点・設定で始める。
    const m = loadViewerMemory(memoryKey) ?? loadViewerMemory(carry?.memoryKey ?? null);
    if (!m) return;
    const ui = m.ui;
    const sameShape = m.shape === memoryShape;
    if (m.camera) sceneRef.current?.setCameraState(m.camera);
    const modes: AnalysisMode[] = ['normal', 'zebra', ...(hasCurvature ? (['curvature'] as const) : []), ...(hasReference ? (['deviation'] as const) : []), ...(data.mesh?.indices ? (['gauge', 'stoning'] as const) : [])];
    if (typeof ui.analysisMode === 'string' && modes.includes(ui.analysisMode as AnalysisMode)) setAnalysisMode(ui.analysisMode as AnalysisMode);
    setZebra((z) => ({ ...z, ...(migrateZebra(sameKind(ui.zebra, z), Math.hypot(...data.bbox.size) / 2) as Partial<ZebraSettings>) }));
    if (typeof ui.curvatureKind === 'string' && (CURVATURE_KINDS as string[]).includes(ui.curvatureKind)) setCurvatureKind(ui.curvatureKind as CurvatureKind);
    if (typeof ui.curvSmooth === 'number' && ui.curvSmooth >= 0) setCurvSmooth(ui.curvSmooth);
    const range = (v: unknown): RangeState | null =>
      v && typeof v === 'object' && Number.isFinite((v as RangeState).min) && Number.isFinite((v as RangeState).max) ? { ...(v as RangeState) } : null;
    setCurvRange(range(ui.curvRange));
    setDevRange(range(ui.devRange));
    setPanelRange(range(ui.panelRange));
    setTolerance((x) => sameKind(ui.tolerance, x));
    setRangeLinked((x) => sameKind(ui.rangeLinked, x));
    setOutRange((x) => sameKind(ui.outRange, x));
    if (ui.zebraOverlayKind === 'off' || (ZEBRA_OVERLAY_KINDS as unknown[]).includes(ui.zebraOverlayKind)) setZebraOverlayKind(ui.zebraOverlayKind as ZebraOverlayKind | 'off');
    setValuePins((x) => sameKind(ui.valuePins, x));
    setValueRegion((x) => sameKind(ui.valueRegion, x));
    setValueLinked((x) => sameKind(ui.valueLinked, x));
    const savedPanel = ui.panelSettings as Partial<Record<PanelCheckKind, Partial<PanelCheckSettings> & { pinRadius?: unknown }>> | undefined;
    if (savedPanel && typeof savedPanel === 'object')
      // 以前の名前（pinRadius）で保存した平滑化半径を読み替える。
      for (const k of ['gauge', 'stoning'] as const) {
        const sp = savedPanel[k];
        if (sp && typeof sp === 'object' && sp.smoothRadius === undefined && typeof sp.pinRadius === 'number') sp.smoothRadius = sp.pinRadius;
        if (sp && typeof sp === 'object') delete sp.pinRadius;
      }
    if (savedPanel && typeof savedPanel === 'object')
      setPanelSettings((s) => ({
        gauge: { ...sameKind(savedPanel.gauge, s.gauge), kind: 'gauge', reference: savedPanel.gauge?.reference === 'deviation' && !hasReference ? 'shape' : sameKind(savedPanel.gauge?.reference, s.gauge.reference) },
        stoning: { ...sameKind(savedPanel.stoning, s.stoning), kind: 'stoning', reference: savedPanel.stoning?.reference === 'deviation' && !hasReference ? 'shape' : sameKind(savedPanel.stoning?.reference, s.stoning.reference) }
      }));
    setPanelThreshold((x) => sameKind(ui.panelThreshold, x));
    if (sameShape) setPanelSelectedOnly((x) => sameKind(ui.panelSelectedOnly, x));
    if (typeof ui.split === 'string' && (splitLayouts as string[]).includes(ui.split)) setSplit(ui.split as SplitLayout);
    if (Array.isArray(ui.paneModels) && ui.paneModels.every((m) => typeof m === 'number' && shownModels.includes(m))) setPaneModels([...(ui.paneModels as number[]), 0, 0, 0, 0].slice(0, 4));
    if (Array.isArray(ui.compareVisible) && ui.compareVisible.length === usable.length)
      setCompareVisible((ui.compareVisible as unknown[]).map((v, i) => usable[i] && v === true));
    setCompareOpacity((x) => sameKind(ui.compareOpacity, x));
    setCompareEdges((x) => sameKind(ui.compareEdges, x));
    setCompareBaseEdges((x) => sameKind(ui.compareBaseEdges, x));
    // 数が違う・色でない値は使わない（足りない色は描くときに undefined になる）。
    if (
      Array.isArray(ui.compareColors) &&
      ui.compareColors.length === compareColors.length &&
      ui.compareColors.every((c) => typeof c === 'string' && /^#[0-9a-f]{6}$/i.test(c))
    )
      setCompareColors(ui.compareColors as string[]);
    setModelVisible((x) => sameKind(ui.modelVisible, x));
    setModelColor((x) => sameKind(ui.modelColor, x));
    setKindVisible((x) => sameKind(ui.kindVisible, x));
    setOriginAxes((x) => sameKind(ui.originAxes, x));
    if (pmiItems.length) setPmiLabels((x) => sameKind(ui.pmiLabels, x));
    if (!isNarrowScreen()) setSidebarOpen((x) => sameKind(ui.sidebarOpen, x));
    if (hasReference) setAlignOpen((x) => sameKind(ui.alignOpen, x));
    if (typeof ui.alignTarget === 'number' && ui.alignTarget >= -1 && ui.alignTarget < comparisons.length) setAlignTarget(ui.alignTarget);
    if (ui.datumMode === 'priority' || ui.datumMode === 'average') setDatumMode(ui.datumMode);
    if (ui.bestfitSide === 'auto' || ui.bestfitSide === 'both') setBestfitSide(ui.bestfitSide);
    setPadRadius((x) => sameKind(ui.padRadius, x));
    setHoleEdgeFit((x) => sameKind(ui.holeEdgeFit, x));
    setHoleEdgeSigma((x) => sameKind(ui.holeEdgeSigma, x));
    setFixturesOn((x) => sameKind(ui.fixturesOn, x));
    setHoleAngle((x) => sameKind(ui.holeAngle, x));
    setHoleSizeOn((x) => sameKind(ui.holeSizeOn, x));
    setHoleSize((x) => sameKind(ui.holeSize, x));
    setConnectedAngleOn((x) => sameKind(ui.connectedAngleOn, x));
    setConnectedAngle((x) => sameKind(ui.connectedAngle, x));
    if (typeof ui.mode === 'string' && kinds.includes(ui.mode as CadKind)) setMode(ui.mode as CadKind);
    setAiOpen((x) => sameKind(ui.aiOpen, x));
    if (sameShape) {
      if (ui.localAxisId === null || (typeof ui.localAxisId === 'number' && ui.localAxisId < localAxes.length)) setLocalAxisId(ui.localAxisId as number | null);
      if (ui.datums && typeof ui.datums === 'object') setDatums(ui.datums as Datums);
      // 前に合わせ直した位置へ戻す（偏差もその位置で求め直す）。
      const a = m.alignment;
      if (a && canAlign && saveId && hasReference) {
        const models = Object.keys(a.transforms)
          .map(Number)
          .filter((i) => i >= 0 && i < comparisons.length && usable[i] && isMatrix4(a.transforms[String(i)]));
        if (models.length) void runAlign('transform', { models, transforms: a.transforms, alignments: a.alignments ?? {} });
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status]);
  // 変えたら少し待って覚える（視点は描き直しで React の状態が変わらないので、定期的にも覚える）。
  useEffect(() => {
    if (!memoryRestored.current) return;
    const timer = window.setTimeout(() => memoryFlush.current(), 600);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...Object.values(memoryUi), alignInfos]);
  useEffect(() => {
    const timer = window.setInterval(() => memoryFlush.current(), 3000);
    const onHide = () => memoryFlush.current();
    window.addEventListener('pagehide', onHide);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener('pagehide', onHide);
    };
  }, []);
  // 開いた当初だけ AI のパネルをチュートリアルのように光らせる（パネルに触れる・閉じると消え、以後は出さない）。
  const [aiIntro, setAiIntro] = useState(!carry);
  const [aiLog, setAiLog] = useState<AiLogEntry[]>(() => (carry ? [...carry.log, ...(aiNote ? [{ role: 'result' as const, text: aiNote }] : [])] : []));
  const [aiBusy, setAiBusy] = useState<CadAiBusy | null>(null);
  const aiLogRef = useRef<AiLogEntry[]>(aiLog);
  // サーバーが要約した、AI へ送るやり取り（logForAi）の先頭の件数（log_base）。次からはその後ろだけを送る。
  const aiLogBase = useRef(carry?.logBase ?? 0);
  // 「会話を消す」の回数（消す前に頼んだ答えの log_base を使わないため）。
  const aiClears = useRef(0);
  // 走っているループの番号（停止・会話を消す・確定で進め、古いループの答えを捨てる）。
  const aiRun = useRef(0);
  // ビューアの AI の handoff 操作の依頼（runAi がその手の結果を残してからカードを出す）。
  const aiHandoffRef = useRef<string | null>(null);
  // ビューアの AI が open_model 操作で別のモデルを開くよう頼んだ（runAi がその手の結果を残してから開き直す）。
  const aiOpenRef = useRef<{ keepView: boolean } | null>(null);
  // メインの AI への引き継ぎの提案（カードを出している間）。閉じるのは利用者がカードで認めたときだけ。
  const [handoff, setHandoff] = useState<CadAiHandoff | null>(null);
  // 「確認せずに引き継ぐ」（利用者が自分で選んだときだけ。このビューアの間だけで、覚えない）。
  const [autoHandoff, setAutoHandoff] = useState(carry?.autoHandoff ?? false);
  const autoHandoffRef = useRef(autoHandoff);
  autoHandoffRef.current = autoHandoff;
  // ビューアの AI の reorder_models 操作の新しい並び（[k] = 新しい k 番目に置く今のモデル。0 = ①）。runAi がこの手の結果を残してから開き直す。
  const aiReorderRef = useRef<number[] | null>(null);
  const pushAi = (e: AiLogEntry) => {
    aiLogRef.current = [...aiLogRef.current, e];
    setAiLog(aiLogRef.current);
  };
  const analysisAvailable = [
    'zebra',
    ...(hasCurvature ? ['curvature'] : []),
    ...(hasReference ? ['deviation'] : []),
    ...(data.mesh?.indices ? ['gauge', 'stoning'] : [])
  ];
  // 操作を当てる途中の await の後は、最新の描画の値・関数を読む（このレンダーの値は古くなる）。
  const aiLive = {
    changeNormals,
    takeScreenshot,
    selection,
    colors,
    hiddenParts,
    hiddenItems,
    kindVisible,
    mode,
    hiddenSpace,
    zebra,
    savedViews,
    measurements,
    history,
    analysisMode,
    curvatureKind,
    curvSmooth,
    localAxisId,
    expanded,
    split,
    sew,
    sewState,
    save,
    saveState,
    runAlign,
    alignState,
    alignTarget,
    datumMode,
    padRadius,
    effCurvRange,
    effDevRange,
    effPanelRange,
    rangeLinked,
    tolerance,
    panelSettings,
    curvDiffOn,
    panelSelectedOnly,
    panelFaces,
    panelRegionFaces,
    panelThreshold,
    outRange,
    zebraOverlayKind,
    valuePins,
    valueRegion,
    valueLinked,
    holeAngle,
    holeSizeOn,
    holeSize,
    connectedAngleOn,
    connectedAngle,
    boxMode,
    sewTol,
    diffVisible,
    sidebarOpen,
    alignOpen,
    compareVisible,
    compareOpacity,
    compareEdges,
    compareBaseEdges,
    compareColors,
    modelVisible,
    modelColor,
    paneModels,
    saveCurrentView,
    callViews,
    savedViewsError,
    chooseMeasureTool,
    closeMeasure
  };
  const aiLiveRef = useRef(aiLive);
  aiLiveRef.current = aiLive;
  // AI の操作の途中で見る、今のローカル座標系（null ならワールド）。
  const aiAxis = (): CadLocalAxis | null => {
    const id = aiLiveRef.current.localAxisId;
    return id === null ? null : (localAxes[id] ?? null);
  };
  // 描いた回数（状態を当てた後、React が描き直して CadScene へ反映したかを見分ける）。
  const renderCount = useRef(0);
  renderCount.current++;
  // waitRender が必ず描き直させるための値（変わらない値だけを当てたときも、待たずに次へ進めるように）。
  const [, setRenderTick] = useState(0);
  /**
   * 状態を当てた後、描き直し（CadScene への反映は描いた後の effect）を待つ。大きなモデルでは描き直しに時間がかかるので、
   * 決まった時間ではなく描いた回数が増えるのを待つ。描き直しは必ず起こす（setRenderTick）ので、上限の約 2 秒は
   * 描けないときの保険。
   */
  const waitRender = async () => {
    const start = renderCount.current;
    setRenderTick((x) => x + 1);
    const sleep = (ms: number) => new Promise<void>((resolve) => window.setTimeout(resolve, ms));
    for (let k = 0; k < 100 && renderCount.current === start; k++) await sleep(20);
    await sleep(20);
  };

  /** AI の操作の並びを順に当て、操作ごとの結果（AI へ送り返す 1 行）を返す。 */
  const runAiActions = async (actions: AiAction[], runId: number): Promise<string[]> => {
    const lines: string[] = [];
    const fresh = () => {
      const L = aiLiveRef.current;
      return { selection: L.selection, colors: L.colors, hiddenParts: L.hiddenParts, hiddenItems: L.hiddenItems, kindVisible: L.kindVisible, mode: L.mode };
    };
    // 選択・色・表示は手元の写しに当ててまとめて反映する（元に戻すの 1 回分になるように）。視点・サーバーの処理・元に戻すの前には
    // 反映して描き直しを待つ。
    let w = fresh();
    let dirty = false;
    const commit = async () => {
      if (!dirty) return;
      setSelection(w.selection);
      setColors(w.colors);
      setHiddenParts(w.hiddenParts);
      setHiddenItems(w.hiddenItems);
      setKindVisible(w.kindVisible);
      setMode(w.mode);
      dirty = false;
      // 手元の写しは当てた値そのものなので読み直さない（ほかで状態が変わる元に戻す・縫合の後だけ fresh で読み直す）。
      await waitRender();
    };
    const key = (s: CadSelection) => selectionKey(s.kind, s.id, s.model);
    const matchCtx = (): AiMatchContext => ({ data, colors: w.colors, selected: new Set(w.selection.map(key)) });
    const hiddenByPart = (kind: CadKind, id: number) => {
      if (kind === 'part') return w.hiddenParts.has(id);
      const p = partOf(data, { kind, id });
      return p !== null && w.hiddenParts.has(p);
    };
    // 見えている要素（CadScene は反映済みの表示で答えるので、手元の写しで隠したものも除く。非表示領域では隠したものが見えている）。
    const visibleIds = (kind: CadKind) => {
      const ids = sceneRef.current?.selectableIds(kind) ?? itemsOf(data, kind).map((_, i) => i);
      return aiLiveRef.current.hiddenSpace ? ids : ids.filter((id) => !w.hiddenItems.has(selectionKey(kind, id)) && !hiddenByPart(kind, id));
    };
    const applySelection = (items: CadSelection[], how: unknown) => {
      if (how === 'remove') {
        const drop = new Set(items.map(key));
        w.selection = w.selection.filter((s) => !drop.has(key(s)));
      } else if (how === 'add') {
        const have = new Set(w.selection.map(key));
        w.selection = [...w.selection, ...items.filter((i) => !have.has(key(i)))];
      } else w.selection = items;
      dirty = true;
    };
    const byKind = () => {
      const out: Record<string, number> = {};
      for (const s of w.selection) out[s.kind] = (out[s.kind] ?? 0) + 1;
      return JSON.stringify(out);
    };
    const examples = (kind: CadKind, ids: number[]) =>
      ids.length ? ` e.g. ${JSON.stringify(ids.slice(0, 3).map((id) => itemSummary(kind, id, itemsOf(data, kind)[id], matchCtx())))}` : '';
    const partIds = (names: unknown): { ids: number[]; missing: string[] } => {
      const ids: number[] = [];
      const missing: string[] = [];
      const parts = data.parts ?? [];
      for (const n of Array.isArray(names) ? names.map(String) : []) {
        const q = n.trim().toLowerCase();
        if (!q) continue;
        // 名前（・パスの最後）がぴったり合う部品を先に探す。部分一致だけだと "Part1" で Part10〜Part19 まで巻き込む。
        const exact = parts.flatMap((p, i) => {
          const labels = [p.name, p.path, p.path?.split(/[\\/]/).pop()].filter((x): x is string => !!x).map((x) => x.trim().toLowerCase());
          return labels.includes(q) ? [i] : [];
        });
        const hit = exact.length ? exact : parts.flatMap((p, i) => (`${p.name ?? ''} ${p.path ?? ''}`.toLowerCase().includes(q) ? [i] : []));
        if (hit.length) ids.push(...hit);
        else missing.push(n);
      }
      return { ids: [...new Set(ids)], missing };
    };
    const kindOk = (k: unknown): k is CadKind => typeof k === 'string' && (kinds as string[]).includes(k);
    const pointOf = (s: CadSelection): Vec3 | null => {
      const info = infoOf(s);
      const vec = (v: unknown): Vec3 | null =>
        Array.isArray(v) && v.length === 3 && v.every((x) => typeof x === 'number' && Number.isFinite(x)) ? [v[0], v[1], v[2]] : null;
      for (const k of ['point', 'center', 'circleCenter', 'sphereCenter']) {
        const v = vec(info?.[k]);
        if (v) return v;
      }
      // 中心の無いエッジ（直線等）は両端の中点（AI へは「要素どうしは中心で測る」と伝えている）。
      const a0 = vec(info?.start);
      const a1 = vec(info?.end);
      if (a0 && a1) return [(a0[0] + a1[0]) / 2, (a0[1] + a1[1]) / 2, (a0[2] + a1[2]) / 2];
      return a0;
    };
    // 選択・色・表示（手元の写し w）以外の状態を set する操作の後は、次の操作の前に描き直しを待つ。描き直すまで
    // aiLiveRef は前の値のままなので、続けて同じ設定を変える（zebra を 2 回・zebra の後に save_view 等）と前の変更が消えるため。
    const W_ONLY = new Set(['select', 'select_features', 'select_all', 'clear_selection', 'select_same', 'select_connected', 'set_mode', 'hide', 'isolate', 'show_parts', 'color', 'reset_colors', 'visibility', 'query']);
    let settle = false;
    let closeAsked = false;

    for (let i = 0; i < actions.length; i++) {
      if (aiRun.current !== runId || closeAsked) break;
      const a = actions[i];
      if (settle) {
        settle = false;
        await waitRender();
        if (aiRun.current !== runId) break;
      }
      if (!W_ONLY.has(a.op)) settle = true;
      const n = `${i + 1}. ${a.op}`;
      try {
        switch (a.op) {
          case 'select': {
            if (!kindOk(a.kind)) {
              lines.push(`${n}: error: this model has no ${String(a.kind)} to select (available: ${kinds.join(', ')})`);
              break;
            }
            const where = a.where as AiWhere | undefined;
            let ids = filterIds(a.kind, visibleIds(a.kind), where, matchCtx());
            if (typeof a.limit === 'number') ids = ids.slice(0, a.limit);
            applySelection(
              ids.map((id) => ({ kind: a.kind as CadKind, id })),
              a.how
            );
            w.mode = a.kind;
            lines.push(`${n} ${a.kind}: ${ids.length} matched; selection now ${w.selection.length} ${byKind()}${examples(a.kind, ids)}`);
            break;
          }
          case 'select_features': {
            const type = a.type === 'boss' ? 'boss' : 'hole';
            if (!kindOk('face')) {
              lines.push(`${n}: error: this model has no faces`);
              break;
            }
            const feats = (data.features ?? []).filter((f) => featureMatches(f, type, a.where as AiWhere | undefined));
            const visible = new Set(visibleIds('face'));
            const faces = [...new Set(feats.flatMap((f) => f.faces))].filter((f) => visible.has(f));
            applySelection(
              faces.map((id) => ({ kind: 'face' as const, id })),
              a.how
            );
            w.mode = 'face';
            const sample = feats.slice(0, 3).map(featureSummary);
            lines.push(`${n}: ${feats.length} ${type}(s) matched (${faces.length} faces); selection now ${w.selection.length}${sample.length ? ` e.g. ${JSON.stringify(sample)}` : ''}`);
            break;
          }
          case 'select_all': {
            const kind = kindOk(a.kind) ? a.kind : w.mode;
            const ids = visibleIds(kind);
            applySelection(
              ids.map((id) => ({ kind, id })),
              'add'
            );
            w.mode = kind;
            lines.push(`${n} ${kind}: selection now ${w.selection.length} ${byKind()}`);
            break;
          }
          case 'clear_selection':
            applySelection([], 'replace');
            lines.push(`${n}: selection cleared`);
            break;
          case 'select_same': {
            const by = a.by === 'part' ? 'part' : 'color';
            const colorSet = new Set<string>();
            const partSet = new Set<number>();
            for (const s of w.selection) {
              if (s.model) continue;
              const c = attributeColor(data, w.colors, s);
              if (c) colorSet.add(c);
              const p = partOf(data, s);
              if (p !== null) partSet.add(p);
            }
            if (by === 'color' ? !colorSet.size : !partSet.size) {
              lines.push(`${n}: error: nothing selected that has a ${by}`);
              break;
            }
            const ids = visibleIds(w.mode).filter((id) => {
              const s = { kind: w.mode, id };
              if (by === 'part') {
                const p = partOf(data, s);
                return p !== null && partSet.has(p);
              }
              const c = attributeColor(data, w.colors, s);
              return c !== null && colorSet.has(c);
            });
            applySelection(
              ids.map((id) => ({ kind: w.mode, id })),
              'add'
            );
            lines.push(`${n} ${by}: ${ids.length} ${w.mode}(s) matched; selection now ${w.selection.length}`);
            break;
          }
          case 'select_connected': {
            const start = new Set<number>();
            for (const s of w.selection) {
              if (s.model) continue;
              if (s.kind === 'face') start.add(s.id);
              else if (s.kind === 'hole' || s.kind === 'outer') {
                const fs = itemsOf(data, s.kind)[s.id]?.faces;
                if (Array.isArray(fs)) for (const f of fs as number[]) start.add(f);
              } else if (s.kind === 'part') data.faces.forEach((f, k) => f.part === s.id && start.add(k));
            }
            if (!start.size) {
              lines.push(`${n}: error: select a face (or hole / outer / part) first`);
              break;
            }
            // 折れ角の設定は今の値を読む（同じ指示の中で selection_settings で変えたときのため）。折れ角があるかも、縫合で
            // data が書き換わるのでその場で確かめる。
            const L = aiLiveRef.current;
            const angle = typeof a.max_angle_deg === 'number' ? a.max_angle_deg : L.connectedAngleOn ? L.connectedAngle : null;
            const visible = new Set(visibleIds('face'));
            const ids = connectedFaces(data, start, hasFaceAngles(data) ? angle : null).filter((id) => visible.has(id));
            applySelection(
              ids.map((id) => ({ kind: 'face' as const, id })),
              'add'
            );
            w.mode = 'face';
            lines.push(`${n}: ${ids.length} connected faces; selection now ${w.selection.length}`);
            break;
          }
          case 'set_mode':
            if (!kindOk(a.kind)) lines.push(`${n}: error: available kinds are ${kinds.join(', ')}`);
            else {
              w.mode = a.kind;
              dirty = true;
              lines.push(`${n}: clicks now select ${a.kind}`);
            }
            break;
          case 'hide': {
            if (Array.isArray(a.parts) && a.parts.length) {
              const { ids, missing } = partIds(a.parts);
              w.hiddenParts = new Set([...w.hiddenParts, ...ids]);
              dirty = true;
              lines.push(`${n}: hid ${ids.length} part(s)${missing.length ? `; not found: ${missing.join(', ')}` : ''}`);
              break;
            }
            if (!w.selection.length) {
              lines.push(`${n}: error: nothing is selected`);
              break;
            }
            const parts = new Set(w.hiddenParts);
            const items = new Set(w.hiddenItems);
            for (const s of w.selection) {
              if (s.model) continue;
              if (s.kind === 'part') parts.add(s.id);
              else items.add(selectionKey(s.kind, s.id));
            }
            const count = parts.size - w.hiddenParts.size + items.size - w.hiddenItems.size;
            w.hiddenParts = parts;
            w.hiddenItems = items;
            w.selection = [];
            dirty = true;
            lines.push(`${n}: hid ${count} selected element(s)`);
            break;
          }
          case 'isolate': {
            const base = w.selection.filter((s) => !s.model);
            if (!base.length) {
              lines.push(`${n}: error: select what to keep first`);
              break;
            }
            const owners = base.map((s) => partOf(data, s));
            const keepParts = new Set(owners.filter((p): p is number => p !== null));
            if ((data.parts?.length ?? 0) > 1 && owners.every((p) => p !== null)) {
              // 部品のあるモデル: 選んだ要素を含む部品だけを残す。
              const hide = (data.parts ?? []).flatMap((_, k) => (keepParts.has(k) ? [] : [k]));
              w.hiddenParts = new Set([...w.hiddenParts, ...hide]);
              dirty = true;
              lines.push(`${n}: kept ${keepParts.size} part(s), hid ${hide.length}`);
            } else {
              // 部品が無ければ、選んでいない面を隠す。
              const keep = new Set(base.filter((s) => s.kind === 'face').map((s) => s.id));
              if (!keep.size) {
                lines.push(`${n}: error: select faces or parts to keep`);
                break;
              }
              const hide = visibleIds('face').filter((id) => !keep.has(id));
              w.hiddenItems = new Set([...w.hiddenItems, ...hide.map((id) => selectionKey('face', id))]);
              dirty = true;
              lines.push(`${n}: kept ${keep.size} face(s), hid ${hide.length}`);
            }
            break;
          }
          case 'show_parts': {
            const { ids, missing } = partIds(a.parts);
            const parts = new Set(w.hiddenParts);
            ids.forEach((id) => parts.delete(id));
            w.hiddenParts = parts;
            dirty = true;
            // 表示に戻したものを、続く選択の操作で選べるように反映しておく（CadScene の selectableIds は反映済みの表示で答える）。
            await commit();
            lines.push(`${n}: showed ${ids.length} part(s)${missing.length ? `; not found: ${missing.join(', ')}` : ''}`);
            break;
          }
          case 'show_all':
            w.hiddenParts = new Set();
            w.hiddenItems = new Set();
            // 非表示領域にいたら元の画面に戻り、入る前の選択に戻す（leaveHiddenSpace が戻した選択を commit が
            // 非表示領域の中の選択で上書きしないよう、手元の写しに入れる）。
            if (aiLiveRef.current.hiddenSpace) {
              w.selection = stashedSelection.current;
              stashedSelection.current = [];
              setHiddenSpace(false);
            }
            dirty = true;
            await commit();
            lines.push(`${n}: everything is shown`);
            break;
          case 'color': {
            const hex = toHex(a.color);
            if (!hex) {
              lines.push(`${n}: error: unknown color ${JSON.stringify(a.color)} (use #rrggbb)`);
              break;
            }
            const faces = new Map(w.colors.faces);
            const parts = new Map(w.colors.parts);
            let count = 0;
            if (Array.isArray(a.parts) && a.parts.length) {
              const { ids, missing } = partIds(a.parts);
              ids.forEach((id) => parts.set(id, hex));
              count = ids.length;
              if (missing.length) lines.push(`${n}: not found: ${missing.join(', ')}`);
            } else
              for (const s of w.selection) {
                if (s.model) continue;
                if (s.kind === 'face') faces.set(s.id, hex);
                else if (s.kind === 'part') parts.set(s.id, hex);
                else continue;
                count++;
              }
            if (!count) {
              lines.push(`${n}: error: select faces or parts (or give parts) to color`);
              break;
            }
            w.colors = dropUnchangedPartColors(data, { faces, parts });
            dirty = true;
            lines.push(`${n}: colored ${count} element(s) ${hex}`);
            break;
          }
          case 'reset_colors':
            w.colors = { faces: new Map(), parts: new Map() };
            dirty = true;
            lines.push(`${n}: colors reset to the file's colors`);
            break;
          case 'visibility': {
            const next = { ...w.kindVisible };
            for (const k of ['face', 'edge', 'vertex'] as const) if (typeof a[k] === 'boolean') next[k] = a[k] as boolean;
            w.kindVisible = next;
            dirty = true;
            lines.push(`${n}: ${JSON.stringify(next)}`);
            break;
          }
          case 'view':
            await commit();
            sceneRef.current?.setView(a.name as ViewName);
            lines.push(`${n}: ${String(a.name)}`);
            break;
          case 'fit':
            await commit();
            if (a.target === 'selection') {
              const ok = sceneRef.current?.fitItems(w.selection.filter((s) => !s.model)) ?? false;
              lines.push(ok ? `${n}: zoomed to the selection` : `${n}: error: nothing selected to zoom to`);
            } else {
              sceneRef.current?.fitAll();
              lines.push(`${n}: zoomed to the whole model`);
            }
            break;
          case 'rotate': {
            await commit();
            const axis = a.axis === 'right' || a.axis === 'view' ? a.axis : 'up';
            sceneRef.current?.rotateView(axis, Number(a.deg));
            lines.push(`${n}: rotated ${Number(a.deg)}° about the screen ${axis} axis`);
            break;
          }
          case 'expand':
            setExpanded(a.on !== false);
            lines.push(`${n}: ${a.on !== false ? 'expanded' : 'normal size'}`);
            break;
          case 'origin_axes':
            setOriginAxes(a.on !== false);
            lines.push(`${n}: ${a.on !== false ? 'on' : 'off'}`);
            break;
          case 'local_axis': {
            const id = typeof a.id === 'number' ? a.id : null;
            if (id !== null && !localAxes[id]) {
              lines.push(`${n}: error: there are ${localAxes.length} local axes (ids 0..${localAxes.length - 1})`);
              break;
            }
            await commit();
            setLocalAxisId(id);
            sceneRef.current?.setLocalAxis(id === null ? null : localAxes[id]);
            sceneRef.current?.setView('iso');
            lines.push(`${n}: ${id === null ? 'world coordinates' : `local axis ${id}`}`);
            break;
          }
          case 'pmi_labels':
            if (!pmiItems.length) lines.push(`${n}: error: this model has no PMI`);
            else {
              setPmiLabels(a.on !== false);
              lines.push(`${n}: ${a.on !== false ? 'on' : 'off'}`);
            }
            break;
          case 'analysis': {
            const m = String(a.mode) as AnalysisMode;
            if (m !== 'normal' && !analysisAvailable.includes(m)) {
              lines.push(`${n}: error: ${m} is not available for this model (available: ${analysisAvailable.join(', ')})`);
              break;
            }
            setAnalysisMode(m);
            if (typeof a.curvature === 'string') {
              setCurvatureKind(a.curvature as CurvatureKind);
              setCurvRange(null);
            }
            lines.push(`${n}: ${m}${m === 'curvature' && typeof a.curvature === 'string' ? ` (${a.curvature})` : ''}`);
            break;
          }
          case 'saved_view': {
            await commit();
            const action: IAction = { id: '', name: 'cad_viewer_views', payload: { op: 'list' }, label: '', tooltip: '', forId: '' };
            const r = (await chatApi.callAction(action, sessionId))?.response;
            if (!r?.ok) {
              // 読めなかったときは今の一覧を空で上書きせず、「保存した設定が無い」とも言わない（読めなかったと返す）。
              lines.push(`${n}: error: could not read the saved views (${String(r?.error ?? 'no answer')})`);
              break;
            }
            const views = Array.isArray(r.views) ? (r.views as SavedView[]) : [];
            setSavedViews(views);
            const want = String(a.name ?? '').trim().toLowerCase();
            const v = want ? (views.find((x) => x.name.toLowerCase() === want) ?? views.find((x) => x.name.toLowerCase().includes(want))) : undefined;
            const applied = v ? applyView(v.view, data.bbox, aiLiveRef.current.zebra) : null;
            if (!v || !applied) {
              lines.push(`${n}: error: no saved view named ${JSON.stringify(a.name)} (saved: ${views.map((x) => x.name).join(', ') || 'none'})`);
              break;
            }
            setAnalysisMode('zebra');
            await waitRender();
            sceneRef.current?.setCameraState(applied.camera);
            setZebra(applied.zebra);
            setSavedViewName(v.name);
            lines.push(`${n}: applied ${v.name}`);
            break;
          }
          case 'measure': {
            const tool = a.tool as MeasureTool;
            const given = Array.isArray(a.items) ? (a.items as CadSelection[]) : w.selection.filter((s) => !s.model);
            const need = PICKS_NEEDED[tool];
            if (given.length < need) {
              lines.push(`${n} ${tool}: error: needs ${need} element(s), got ${given.length}`);
              break;
            }
            const picks: MeasurePick[] = [];
            for (const s of given.slice(0, need)) {
              const p = pointOf(s);
              if (!p) break;
              picks.push({ point: p, item: s, exact: true });
            }
            if (picks.length < need) {
              lines.push(`${n} ${tool}: error: an element has no point to measure from`);
              break;
            }
            if (tool === 'planes' && !picks.every((p) => isPlane(infoOf(p.item)))) {
              lines.push(`${n} planes: error: both elements must be planar faces`);
              break;
            }
            const out = measure(tool, picks, infoOf, (id, model) => sceneRef.current?.edgePointsOf(model, id) ?? []);
            if ('error' in out) {
              lines.push(`${n} ${tool}: error: ${out.error}`);
              break;
            }
            setMeasurements((list) => [...list, out.ok].slice(-MEASUREMENTS_MAX));
            setMeasureOpen(true);
            // 要素の参照・拾った点は AI が渡したものなので、値だけを返す。
            const values = Object.fromEntries(Object.entries(out.ok.result).filter(([k]) => k !== 'items' && k !== 'points'));
            // 座標は表示（label）が今の座標系、values はワールドの値。ローカル座標系なら local にもその値を添える。
            const axisNow = aiAxis();
            if (tool === 'point' && axisNow) values.local = toLocalPoint(axisNow, out.ok.result.point as number[]).map((v) => Number(fmtNum(v)));
            lines.push(`${n} ${tool}: ${measureLabel(out.ok, axisNow)} ${JSON.stringify(values)}`);
            break;
          }
          case 'measure_mode':
            if (a.tool === null || a.tool === undefined) {
              aiLiveRef.current.closeMeasure();
              lines.push(`${n}: measuring off`);
            } else {
              setMeasureOpen(true);
              aiLiveRef.current.chooseMeasureTool(a.tool as MeasureTool);
              lines.push(`${n}: the user can now measure ${String(a.tool)} by clicking`);
            }
            break;
          case 'clear_measurements':
            setMeasurements([]);
            setPending([]);
            lines.push(`${n}: measurements cleared`);
            break;
          case 'query': {
            const limit = Math.min(50, typeof a.limit === 'number' ? a.limit : 20);
            const where = a.where as AiWhere | undefined;
            const target = String(a.target);
            const kindOf: Record<string, CadKind> = { faces: 'face', edges: 'edge', vertices: 'vertex', parts: 'part', holes: 'hole', outers: 'outer' };
            if (kindOf[target]) {
              const kind = kindOf[target];
              const all = itemsOf(data, kind).map((_, k) => k);
              const ids = filterIds(kind, all, where, matchCtx());
              const hidden = ids.filter((id) => w.hiddenItems.has(selectionKey(kind, id)) || hiddenByPart(kind, id)).length;
              lines.push(
                `${n} ${target}: ${ids.length} match${hidden ? ` (${hidden} hidden)` : ''}: ${JSON.stringify(ids.slice(0, limit).map((id) => itemSummary(kind, id, itemsOf(data, kind)[id], matchCtx())))}`
              );
            } else if (target === 'features') {
              const feats = (data.features ?? []).filter((f) => (where ? featureMatches(f, f.type, where) : true));
              lines.push(`${n} features: ${feats.length} match: ${JSON.stringify(feats.slice(0, limit).map(featureSummary))}`);
            } else if (target === 'selection') {
              const sel = w.selection.slice(0, limit).map((s) => (s.model ? { model: s.model, kind: s.kind, id: s.id } : itemSummary(s.kind, s.id, itemsOf(data, s.kind)[s.id], matchCtx())));
              lines.push(`${n} selection: ${w.selection.length} ${byKind()}: ${JSON.stringify(sel)}`);
            } else if (target === 'measurements') {
              const list = aiLiveRef.current.measurements.map((m, k) => `${k + 1}: ${m.tool} ${measureLabel(m, aiAxis())}`);
              lines.push(`${n} measurements: ${list.length ? list.join(' / ') : 'none'}`);
            } else {
              const counts = new Map<string, number>();
              data.faces.forEach((_, k) => {
                const c = attributeColor(data, w.colors, { kind: 'face', id: k }) ?? 'none';
                counts.set(c, (counts.get(c) ?? 0) + 1);
              });
              lines.push(`${n} colors: ${JSON.stringify([...counts.entries()].sort((x, y) => y[1] - x[1]).slice(0, limit).map(([color, faces]) => ({ color, faces })))}`);
            }
            break;
          }
          case 'undo':
          case 'redo': {
            await commit();
            const steps = Math.min(50, typeof a.steps === 'number' ? a.steps : 1);
            let done = 0;
            for (let k = 0; k < steps; k++) {
              const h = aiLiveRef.current.history;
              if (a.op === 'undo' ? !h.canUndo : !h.canRedo) break;
              if (a.op === 'undo') h.undo();
              else h.redo();
              done++;
              await waitRender();
            }
            w = fresh();
            lines.push(`${n}: ${done} step(s)`);
            break;
          }
          case 'sew': {
            if (!canSew) {
              lines.push(`${n}: error: sewing is only for open surfaces / meshes with holes or outer boundaries`);
              break;
            }
            await commit();
            // 省いたら今の縫合トレランス（送信した時点の値ではなく、前の手で変えた値も含む今の値）。
            const tol = typeof a.tolerance === 'number' ? a.tolerance : aiLiveRef.current.sewTol;
            // sew は負・無限のトレランスを黙って受け付けない（その場合、前の状態のまま「縫合した」と報告してしまう）。
            if (!Number.isFinite(tol) || tol < 0) {
              lines.push(`${n}: error: tolerance must be 0 or more (got ${tol})`);
              break;
            }
            if (aiLiveRef.current.sewState.kind === 'sewing') {
              lines.push(`${n}: error: sewing is already running; try again after it finishes`);
              break;
            }
            setSewTol(tol);
            await aiLiveRef.current.sew(tol);
            await waitRender();
            const st = aiLiveRef.current.sewState;
            w = fresh();
            lines.push(st.kind === 'error' ? `${n}: error: ${st.message}` : `${n}: tolerance ${tol}: ${data.holeList?.length ?? 0} holes, ${data.outerList?.length ?? 0} outers`);
            break;
          }
          case 'align': {
            if (!(canAlign && saveId && hasReference)) {
              lines.push(`${n}: error: there is no compared model to align`);
              break;
            }
            // 設定（合わせ直すモデル・データムの扱い・当て面の半径）だけのときは合わせ直さない。
            const notes: string[] = [];
            if ('target' in a) {
              const target = typeof a.target === 'number' ? a.target : -1;
              if (target >= 0 && !alignModels.includes(target)) notes.push(`target ${target} not available (${alignModels.join(', ')})`);
              else {
                setAlignTarget(target);
                notes.push(`target ${target < 0 ? 'all' : MODEL_MARKS[target + 1]}`);
              }
            }
            if (a.datum_mode === 'priority' || a.datum_mode === 'average') {
              setDatumMode(a.datum_mode);
              notes.push(`datum_mode ${a.datum_mode}`);
            }
            if (typeof a.pad_radius === 'number' && a.pad_radius > 0) {
              setPadRadius(a.pad_radius);
              notes.push(`pad_radius ${a.pad_radius}`);
            }
            setAlignOpen(true);
            if (a.method === undefined && notes.length) {
              lines.push(`${n}: ${notes.join(', ')} (not re-aligned; give method to align)`);
              break;
            }
            await commit();
            await waitRender();
            await aiLiveRef.current.runAlign(a.method === 'faces' || a.method === 'reset' ? a.method : 'bestfit');
            await waitRender();
            const st = aiLiveRef.current.alignState;
            lines.push(
              st.kind === 'error'
                ? `${n}: error: ${st.message}`
                : st.kind === 'cancelled'
                  ? `${n}: cancelled by the user (position unchanged)`
                  : `${n}: aligned (${String(a.method ?? 'bestfit')})${notes.length ? ` with ${notes.join(', ')}` : ''}; deviation colors shown`
            );
            break;
          }
          case 'compare': {
            if (!hasRefModel) {
              lines.push(`${n}: error: there are no compared models`);
              break;
            }
            const parts: string[] = [];
            if (typeof a.opacity === 'number') {
              const o = Math.max(0, Math.min(1, a.opacity));
              setCompareOpacity(o);
              parts.push(`opacity ${o}`);
            }
            if (typeof a.split === 'string') {
              if (splitLayouts.includes(a.split as SplitLayout)) {
                setSplit(a.split as SplitLayout);
                parts.push(`split ${a.split}`);
              } else parts.push(`split ${a.split} not available (${splitLayouts.join(', ')})`);
            }
            if (Array.isArray(a.visible)) {
              const vis = a.visible as boolean[];
              setCompareVisible((cur) => cur.map((x, k) => (usable[k] ? (vis[k] ?? x) : x)));
              parts.push(`visible ${JSON.stringify(vis)}`);
            }
            // base_edges をオンにすると ② ③ ④ のエッジは非表示になる（edges も渡されていれば、そちらを後で当てる）。
            if (typeof a.base_edges === 'boolean') {
              changeCompareBaseEdges(a.base_edges);
              parts.push(`① edges on ②③④ panes ${a.base_edges}`);
            }
            if (typeof a.edges === 'boolean') {
              setCompareEdges(a.edges);
              parts.push(`edges ${a.edges}`);
            }
            if (typeof a.model_visible === 'boolean') {
              setModelVisible(a.model_visible);
              parts.push(`① visible ${a.model_visible}`);
            }
            if (a.model_color !== undefined) {
              const hex = toHex(a.model_color);
              if (hex) {
                setModelColor(hex);
                parts.push(`① color ${hex}`);
              } else parts.push(`unknown color ${JSON.stringify(a.model_color)}`);
            }
            if (Array.isArray(a.colors)) {
              const hexes = (a.colors as unknown[]).map(toHex);
              setCompareColors((cur) => cur.map((x, k) => hexes[k] ?? x));
              parts.push(`colors ${JSON.stringify(hexes)}`);
            }
            if (Array.isArray(a.panes)) {
              // 画面ごとに確かめる（使えない番号を捨てて詰めると、後ろの画面の割り当てがずれるため）。使えない画面は今のまま。
              const want = a.panes as unknown[];
              const ok = (m: unknown): m is number => typeof m === 'number' && shownModels.includes(m);
              const bad = want.flatMap((m, k) => (ok(m) ? [] : [`pane ${k + 1}: ${JSON.stringify(m)}`]));
              if (want.some(ok)) {
                setPaneModels((cur) => cur.map((x, k) => (ok(want[k]) ? (want[k] as number) : x)));
                parts.push(`panes ${JSON.stringify(want.map((m) => (ok(m) ? m : null)))}`);
              }
              if (bad.length) parts.push(`ignored ${bad.join(', ')} (panes must be among ${shownModels.join(', ')})`);
            }
            lines.push(`${n}: ${parts.join(', ') || 'nothing changed'}`);
            break;
          }
          case 'save': {
            if (!saveId) {
              lines.push(`${n}: error: saving is not available`);
              break;
            }
            await commit();
            await aiLiveRef.current.save();
            await waitRender();
            const st = aiLiveRef.current.saveState;
            lines.push(st.kind === 'saved' ? `${n}: saved ${st.path}${st.notes.length ? ` (${st.notes.join(' / ')})` : ''}` : st.kind === 'error' ? `${n}: error: ${st.message}` : `${n}: done`);
            break;
          }
          case 'screenshot': {
            if (!saveId) {
              lines.push(`${n}: error: screenshots are not available`);
              break;
            }
            await commit();
            await waitRender();
            const r = await aiLiveRef.current.takeScreenshot(typeof a.label === 'string' ? a.label : '');
            lines.push(r.ok ? `${n}: saved screenshot ${r.token}` : `${n}: error: ${r.message}`);
            break;
          }
          case 'normals': {
            if (!saveId) {
              lines.push(`${n}: error: changing normals is not available`);
              break;
            }
            await commit();
            await waitRender();
            // 省いた・空の models は、選んでいる要素が属するデータ（ボタンと同じ）。
            const aiPicked = Array.isArray(a.models)
              ? a.models.filter((m: unknown): m is number => typeof m === 'number' && Number.isInteger(m) && m >= 0 && m <= 3)
              : [];
            const aiModels = Array.isArray(a.models) && a.models.length ? aiPicked : undefined;
            const r = await aiLiveRef.current.changeNormals(a.mode === 'flip' ? 'flip' : 'unify', aiModels);
            lines.push(r.ok ? `${n}: ${a.mode === 'flip' ? 'reversed' : 'unified, reversed'} ${r.count} face(s)` : `${n}: error: ${r.message}`);
            break;
          }
          case 'back_faces': {
            setBackFaces(a.on === true);
            lines.push(`${n}: back faces ${a.on === true ? 'colored' : 'not colored'}`);
            break;
          }
          case 'zebra': {
            const L = aiLiveRef.current;
            let z: ZebraSettings = { ...L.zebra };
            const viewFixed = typeof a.view_fixed === 'boolean' ? a.view_fixed : z.viewFixed;
            if (a.reset_light === true) z = { ...z, ...defaultZebraLightPlacement(data.bbox, viewFixed), ...defaultZebraLightSize(data.bbox) };
            const clamp = (v: unknown, lo: number, hi: number) => (typeof v === 'number' ? Math.max(lo, Math.min(hi, v)) : undefined);
            const vec = (v: unknown) => (Array.isArray(v) && v.length === 3 && v.every((x) => typeof x === 'number') ? ([v[0], v[1], v[2]] as [number, number, number]) : undefined);
            const nonNeg = (v: unknown) => (typeof v === 'number' ? Math.max(0, v) : undefined);
            const color = a.base_line_color === undefined ? undefined : toHex(a.base_line_color);
            const patch: Partial<ZebraSettings> = {
              light: a.light as ZebraSettings['light'] | undefined,
              orientation: a.orientation as ZebraSettings['orientation'] | undefined,
              pitch: typeof a.pitch === 'number' && a.pitch > 0 ? a.pitch : undefined,
              domePitchDeg: clamp(a.dome_pitch_deg, MIN_DOME_PITCH_DEG, MAX_DOME_PITCH_DEG),
              width: clamp(a.width, 0.05, 0.95),
              rotXDeg: typeof a.rot_x_deg === 'number' ? a.rot_x_deg : undefined,
              rotYDeg: typeof a.rot_y_deg === 'number' ? a.rot_y_deg : undefined,
              rotZDeg: typeof a.rot_z_deg === 'number' ? a.rot_z_deg : undefined,
              planeBase: vec(a.plane_base),
              planeOffset: vec(a.plane_offset),
              planeAnchor: a.plane_anchor as ZebraSettings['planeAnchor'] | undefined,
              tubeLength: nonNeg(a.tube_length),
              planeWidth: nonNeg(a.plane_width),
              planeHeight: nonNeg(a.plane_height),
              viewFixed: typeof a.view_fixed === 'boolean' ? a.view_fixed : undefined,
              showLights: typeof a.show_lights === 'boolean' ? a.show_lights : undefined,
              gloss: typeof a.gloss === 'boolean' ? a.gloss : undefined,
              glossLightDeg: typeof a.gloss_light_deg === 'number' ? normalizeGlossLightDeg(a.gloss_light_deg) : undefined,
              glossLightTiltDeg: typeof a.gloss_light_tilt_deg === 'number' ? normalizeGlossLightTiltDeg(a.gloss_light_tilt_deg) : undefined,
              glossDiffuse: typeof a.gloss_diffuse === 'number' ? normalizeGlossDiffuse(a.gloss_diffuse) : undefined,
              soft: typeof a.soft === 'boolean' ? a.soft : undefined,
              softness: clamp(a.softness, 0.05, 1),
              frozen: typeof a.frozen === 'boolean' ? a.frozen : undefined,
              baseLines: typeof a.base_lines === 'boolean' ? a.base_lines : undefined,
              baseLineColor: color ?? undefined,
              lineWidth: typeof a.line_width === 'number' ? clampLineWidth(a.line_width) : undefined
            };
            const set = Object.fromEntries(Object.entries(patch).filter(([, v]) => v !== undefined)) as Partial<ZebraSettings>;
            z = { ...z, ...set };
            setZebra(z);
            // show: false はカラーマップに重ねるゼブラの設定だけを変えるとき（表示はそのまま）。
            const show = a.show !== false;
            if (show) setAnalysisMode('zebra');
            if (color === null) lines.push(`${n}: unknown base_line_color ${JSON.stringify(a.base_line_color)}`);
            lines.push(`${n}: zebra settings now ${JSON.stringify(zebraForAi(z))}${show ? '; zebra shown' : ''}`);
            break;
          }
          case 'curvature': {
            if (!hasCurvature) {
              lines.push(`${n}: error: this model has no curvature data`);
              break;
            }
            const L = aiLiveRef.current;
            if (typeof a.kind === 'string') setCurvatureKind(a.kind as CurvatureKind);
            if (typeof a.smooth_radius === 'number' && a.smooth_radius >= 0) setCurvSmooth(a.smooth_radius);
            if (a.range === 'auto' || (typeof a.kind === 'string' && a.range === undefined)) setCurvRange(null);
            else if (a.range && typeof a.range === 'object') {
              const r = a.range as { min?: number; max?: number };
              setCurvRange({ min: r.min ?? L.effCurvRange.min, max: r.max ?? L.effCurvRange.max, auto: false });
            }
            if (typeof a.linked === 'boolean') setRangeLinked(a.linked);
            let diffNote = '';
            if (typeof a.diff === 'boolean') {
              if (a.diff && !canCurvDiff) diffNote = ' (diff needs a compared model aligned to ① with curvature; kept off)';
              else {
                setCurvDiff(a.diff);
                if (a.range === undefined) setCurvRange(null);
                diffNote = a.diff ? ' diff from ①' : '';
              }
            }
            setAnalysisMode('curvature');
            lines.push(`${n}: curvature ${String(a.kind ?? L.curvatureKind)}${typeof a.smooth_radius === 'number' ? `, smooth radius ${a.smooth_radius}` : ''}${diffNote}${a.range ? ` range ${JSON.stringify(a.range)}` : ''}`);
            break;
          }
          case 'deviation': {
            if (!hasReference) {
              lines.push(`${n}: error: there is no compared model with deviations`);
              break;
            }
            const L = aiLiveRef.current;
            if (typeof a.tolerance === 'number' && a.tolerance > 0) setTolerance(a.tolerance);
            if (a.range === 'auto') setDevRange(null);
            else if (a.range && typeof a.range === 'object') {
              const r = a.range as { min?: number; max?: number };
              setDevRange({ min: r.min ?? L.effDevRange.min, max: r.max ?? L.effDevRange.max, auto: false });
            }
            if (typeof a.linked === 'boolean') setRangeLinked(a.linked);
            setAnalysisMode('deviation');
            lines.push(`${n}: deviation shown${typeof a.tolerance === 'number' ? `, tolerance ±${a.tolerance}` : ''}${a.range ? `, range ${JSON.stringify(a.range)}` : ''}`);
            break;
          }
          case 'panel_check': {
            const kind = a.kind === 'stoning' ? 'stoning' : 'gauge';
            if (!data.mesh?.indices) {
              lines.push(`${n}: error: this model has no surface mesh for ${kind}`);
              break;
            }
            const L = aiLiveRef.current;
            const cur = L.panelSettings[kind];
            const notes: string[] = [];
            const next: PanelCheckSettings = { ...cur };
            if (typeof a.length === 'number' && a.length > 0) next.length = a.length;
            if (typeof a.width === 'number' && a.width >= 0) next.width = a.width;
            if (typeof a.edge_shrink === 'boolean') next.edgeShrink = a.edge_shrink;
            // smooth_radius（曲率と同じ名前）。以前の名前 pin_radius も受ける。
            const smooth = typeof a.smooth_radius === 'number' ? a.smooth_radius : a.pin_radius;
            if (typeof smooth === 'number' && smooth >= 0) next.smoothRadius = smooth;
            let selectedOnly = L.panelSelectedOnly;
            if (typeof a.selected_only === 'boolean') {
              selectedOnly = a.selected_only;
              setPanelSelectedOnly(selectedOnly);
              if (selectedOnly && !L.panelRegionFaces.length) notes.push('selected_only needs faces of ① selected first (select them, then apply)');
            }
            if (a.side === 'low' || a.side === 'high' || a.side === 'both') next.side = a.side;
            if (a.reference === 'deviation' && !hasReference) notes.push('reference deviation needs a compared model; kept shape');
            else if (a.reference === 'shape' || a.reference === 'deviation') next.reference = a.reference;
            let lineDir: [number, number, number] | null = null;
            if (Array.isArray(a.line_direction)) {
              const d = a.line_direction as number[];
              const len = Math.hypot(d[0], d[1], d[2]);
              if (len > 0) lineDir = [d[0] / len, d[1] / len, d[2] / len];
            }
            if (typeof a.direction === 'string') next.direction = a.direction as PanelCheckSettings['direction'];
            else if (lineDir) next.direction = 'line';
            if (lineDir) next.lineDirection = lineDir;
            if (next.direction === 'line' && !next.lineDirection) notes.push('direction line needs line_direction [x, y, z]');
            setPanelSettings((s) => {
              const both = lineDir ? { gauge: { ...s.gauge, lineDirection: lineDir }, stoning: { ...s.stoning, lineDirection: lineDir } } : s;
              return { ...both, [kind]: next };
            });
            if (typeof a.threshold === 'number' && a.threshold > 0) setPanelThreshold(a.threshold);
            if (a.range === 'auto') setPanelRange(null);
            else if (a.range && typeof a.range === 'object') {
              const r = a.range as { min?: number; max?: number };
              setPanelRange({ min: r.min ?? L.effPanelRange.min, max: r.max ?? L.effPanelRange.max, auto: false });
            }
            setAnalysisMode(kind);
            setPanelApplyTick((x) => x + 1);
            lines.push(
              `${n}: ${kind} settings now ${JSON.stringify(panelForAi(next, selectedOnly))}${notes.length ? `; ${notes.join('; ')}` : ''} (computing the map now; a result for the same settings is reused)`
            );
            break;
          }
          case 'colormap': {
            const L = aiLiveRef.current;
            const notes: string[] = [];
            const over = a.over_color === undefined ? undefined : toHex(a.over_color);
            const under = a.under_color === undefined ? undefined : toHex(a.under_color);
            if (over === null || under === null) notes.push('unknown color (use #rrggbb)');
            if (typeof a.out_of_range === 'boolean' || over || under)
              setOutRange({ on: typeof a.out_of_range === 'boolean' ? a.out_of_range : L.outRange.on, over: over ?? L.outRange.over, under: under ?? L.outRange.under });
            if (a.zebra_overlay === 'off' || a.zebra_overlay === 'stripes' || a.zebra_overlay === 'lines') setZebraOverlayKind(a.zebra_overlay);
            // 「クリックで値を表示」と「範囲の最大値」は切り替え（片方をオンにするともう片方はオフ）。
            if (a.value_region === true) {
              setValueRegion(true);
              setValuePins(false);
            } else if (a.value_pins === true) {
              setValuePins(true);
              setValueRegion(false);
            } else {
              if (a.value_pins === false) setValuePins(false);
              if (a.value_region === false) setValueRegion(false);
            }
            if (typeof a.value_linked === 'boolean') setValueLinked(a.value_linked);
            if (a.clear_value_labels === true) sceneRef.current?.clearValueLabels();
            const shown = L.analysisMode === 'curvature' || L.analysisMode === 'deviation' || isPanelMode(L.analysisMode);
            if (!shown) notes.push('no color map is shown now (use curvature / deviation / panel_check to show one)');
            const changed = Object.keys(a).filter((k) => k !== 'op');
            lines.push(`${n}: set ${changed.join(', ') || 'nothing'}${notes.length ? `; ${notes.join('; ')}` : ''}`);
            break;
          }
          case 'selection_settings': {
            const notes: string[] = [];
            if (typeof a.hole_angle_deg === 'number') {
              setHoleAngle(Math.max(0, Math.min(90, a.hole_angle_deg)));
              notes.push(`hole_angle_deg ${Math.max(0, Math.min(90, a.hole_angle_deg))}`);
            }
            if ('hole_size_tol' in a) {
              if (typeof a.hole_size_tol === 'number' && a.hole_size_tol > 0) {
                setHoleSizeOn(true);
                setHoleSize(a.hole_size_tol);
                notes.push(`hole_size_tol ${a.hole_size_tol}`);
              } else {
                setHoleSizeOn(false);
                notes.push('hole_size_tol off');
              }
            }
            if ('connected_angle_deg' in a) {
              if (typeof a.connected_angle_deg === 'number') {
                const v = Math.max(0, Math.min(180, a.connected_angle_deg));
                setConnectedAngleOn(true);
                setConnectedAngle(v);
                notes.push(`connected_angle_deg ${v}${faceAngles ? '' : ' (this model has no bend angles between faces, so it is not used)'}`);
              } else {
                setConnectedAngleOn(false);
                notes.push('connected_angle_deg off');
              }
            }
            if (a.box_mode === 'off' || a.box_mode === 'window' || a.box_mode === 'crossing') {
              setBoxMode(a.box_mode);
              if (a.box_mode !== 'off') aiLiveRef.current.chooseMeasureTool(null);
              notes.push(`box_mode ${a.box_mode}`);
            }
            lines.push(`${n}: ${notes.join(', ') || 'nothing changed'}`);
            break;
          }
          case 'display': {
            const notes: string[] = [];
            if (typeof a.diff === 'boolean') {
              if (hasDiff) {
                setDiffVisible(a.diff);
                notes.push(`diff ${a.diff}`);
              } else notes.push('diff: there is no compare_with difference');
            }
            if (typeof a.sidebar === 'boolean') {
              setSidebarOpen(a.sidebar);
              notes.push(`sidebar ${a.sidebar}`);
            }
            if (typeof a.align_panel === 'boolean') {
              if (hasReference) {
                setAlignOpen(a.align_panel);
                notes.push(`align_panel ${a.align_panel}`);
              } else notes.push('align_panel: there is no compared model');
            }
            lines.push(`${n}: ${notes.join(', ') || 'nothing changed'}`);
            break;
          }
          case 'save_view': {
            await commit();
            const saved = await aiLiveRef.current.saveCurrentView(String(a.name));
            await waitRender();
            lines.push(
              saved
                ? `${n}: saved the current view and zebra settings as ${String(a.name)}`
                : `${n}: error: ${aiLiveRef.current.savedViewsError || 'could not read the current view'}`
            );
            break;
          }
          case 'delete_view': {
            const ok = await aiLiveRef.current.callViews({ op: 'delete', name: String(a.name) });
            await waitRender();
            lines.push(ok ? `${n}: deleted ${String(a.name)}` : `${n}: error: ${aiLiveRef.current.savedViewsError || 'could not delete'}`);
            break;
          }
          case 'reorder_models': {
            const order = Array.isArray(a.order) ? (a.order as unknown[]) : [];
            const count = 1 + comparisons.length;
            const valid = order.length === count && [...order].sort().every((x, k) => x === k);
            if (!hasRefModel) {
              lines.push(`${n}: error: there are no compared models`);
              break;
            }
            if (!valid) {
              lines.push(`${n}: error: order must list each of the ${count} models once (0 = ①, 1..${count - 1} = ${MODEL_MARKS.slice(1, count).join('')})`);
              break;
            }
            const moved = (order as number[]).filter((j, k) => j !== k && j > 0);
            const broken = moved.filter((j) => !usable[j - 1]);
            if (broken.length) {
              lines.push(`${n}: error: ${broken.map((j) => MODEL_MARKS[j]).join(', ')} could not be opened, so it cannot be moved`);
              break;
            }
            if (!canAlign || !saveId) {
              lines.push(`${n}: error: changing the order of the models is not available in this viewer`);
              break;
            }
            if (!moved.length && (order as number[]).every((j, k) => j === k)) {
              lines.push(`${n}: the order is unchanged`);
              break;
            }
            // 開き直すのは runAi がこの手の結果を残してから。後ろの操作は当てない。
            aiReorderRef.current = order as number[];
            closeAsked = true;
            const skipped = actions.length - i - 1;
            lines.push(
              `${n}: reopening the viewer with the models in the order ${(order as number[]).map((j) => MODEL_MARKS[j]).join(' ')}${skipped ? ` (${skipped} operation(s) after it were not run)` : ''}`
            );
            break;
          }
          case 'open_model': {
            // backend が読み込みを済ませてある（開けなければこの操作は来ない）。後ろの操作は当てない。
            aiOpenRef.current = { keepView: a.compare === true };
            closeAsked = true;
            const skipped = actions.length - i - 1;
            lines.push(`${n}: reopening the viewer with ${String(a.path)}${skipped ? ` (${skipped} operation(s) after it were not run)` : ''}`);
            break;
          }
          case 'handoff': {
            // ビューアは閉じない。カードを出して利用者に決めてもらう。後ろの操作は当てない。
            aiHandoffRef.current = String(a.message ?? '');
            closeAsked = true;
            const skipped = actions.length - i - 1;
            lines.push(`${n}: proposed to the user to pass this to the main assistant; the user decides${skipped ? ` (${skipped} operation(s) after it were not run)` : ''}`);
            break;
          }
          default:
            lines.push(`${n}: error: unknown operation`);
        }
      } catch (err) {
        lines.push(`${n}: error: ${err instanceof Error ? err.message : String(err)}`);
      }
    }
    await commit();
    return lines;
  };

  /** AI へ渡す今の設定（開いているパネルの値だけ。項目名は src/cad/viewer_ai.py の操作の引数と同じ）。 */
  const aiSettings = (L: typeof aiLive): Record<string, unknown> => {
    const range = (r: RangeState) => ({ min: r.min, max: r.max, auto: r.auto });
    const colormapShown = L.analysisMode === 'curvature' || L.analysisMode === 'deviation' || isPanelMode(L.analysisMode);
    const out: Record<string, unknown> = {
      selection_settings: {
        hole_angle_deg: L.holeAngle,
        hole_size_tol: L.holeSizeOn ? L.holeSize : null,
        connected_angle_deg: L.connectedAngleOn ? L.connectedAngle : null,
        box_mode: L.boxMode
      },
      // 縫合トレランスは sew 操作の tolerance（selection_settings の項目ではないので、そこに置くと AI が
      // selection_settings で変えようとして捨てられる）。
      ...(canSew ? { sew: { tolerance: L.sewTol } } : {}),
      display: {
        sidebar: L.sidebarOpen,
        ...(hasDiff ? { diff: L.diffVisible } : {}),
        ...(hasReference ? { align_panel: L.alignOpen } : {})
      }
    };
    if (L.analysisMode === 'zebra' || (colormapShown && L.zebraOverlayKind !== 'off')) out.zebra = zebraForAi(L.zebra);
    if (L.analysisMode === 'curvature') out.curvature = { kind: L.curvatureKind, smooth_radius: L.curvSmooth, diff: L.curvDiffOn, range: range(L.effCurvRange), linked: L.rangeLinked };
    if (L.analysisMode === 'deviation') out.deviation = { tolerance: L.tolerance, range: range(L.effDevRange), linked: L.rangeLinked };
    if (isPanelMode(L.analysisMode))
      out.panel_check = { ...panelForAi(L.panelSettings[L.analysisMode], L.panelSelectedOnly), selected_faces: L.panelSelectedOnly ? L.panelRegionFaces.length : L.panelFaces.length, threshold: L.panelThreshold, range: range(L.effPanelRange) };
    if (colormapShown)
      out.colormap = {
        out_of_range: L.outRange.on,
        over_color: L.outRange.over,
        under_color: L.outRange.under,
        zebra_overlay: L.zebraOverlayKind,
        value_pins: L.valuePins,
        value_region: L.valueRegion,
        value_linked: L.valueLinked
      };
    if (hasRefModel)
      out.compare = {
        opacity: L.compareOpacity,
        visible: L.compareVisible,
        edges: L.compareEdges,
        base_edges: L.compareBaseEdges,
        model_visible: L.modelVisible,
        model_color: L.modelColor,
        colors: L.compareColors,
        split: L.split,
        panes: L.paneModels
      };
    if (hasReference) out.align = { target: L.alignTarget < 0 ? null : L.alignTarget, datum_mode: L.datumMode, pad_radius: L.padRadius };
    return out;
  };

  /** AI へ 1 手を頼む（app.py の cad_viewer_ai）。 */
  const callAi = async (): Promise<{ ok: true; step: AiStep } | { ok: false; error: string }> => {
    const L = aiLiveRef.current;
    const context = buildAiContext(data, {
      kinds,
      mode: L.mode,
      selection: L.selection,
      colors: L.colors,
      hiddenParts: L.hiddenParts,
      hiddenItems: L.hiddenItems,
      kindVisible: L.kindVisible,
      hiddenSpace: L.hiddenSpace,
      analysisMode: L.analysisMode,
      analysisAvailable,
      curvatureKind: L.curvatureKind,
      localAxisId: L.localAxisId,
      localAxes,
      measurements: L.measurements.map((m) => `${m.tool} ${measureLabel(m, aiAxis())}`),
      savedViews: L.savedViews ? L.savedViews.map((v) => v.name) : null,
      canUndo: L.history.canUndo,
      canRedo: L.history.canRedo,
      expanded: L.expanded,
      split: L.split,
      splitLayouts,
      comparisons: comparisons.map((c, i) => ({
        mark: MODEL_MARKS[i + 1],
        name: (c.source?.path ?? c.inputPath ?? '').split(/[\\/]/).pop() ?? '',
        ...(c.error ? { error: c.error } : {})
      })),
      pmiCount: pmiItems.length,
      canSew,
      canAlign: canAlign && !!saveId && hasReference,
      canSave: !!saveId,
      settings: aiSettings(L)
    });
    const action: IAction = {
      id: '',
      name: 'cad_viewer_ai',
      payload: {
        save_id: saveId,
        log: logForAi(aiLogRef.current).slice(aiLogBase.current),
        log_base: aiLogBase.current,
        context,
        client_ops: CLIENT_OPS
      },
      label: '',
      tooltip: '',
      forId: ''
    };
    const clears = aiClears.current;
    try {
      const r = (await chatApi.callAction(action, sessionId))?.response;
      // 要約した件数は失敗の答えにも付く（要約した後で AI を呼べなかったとき）。
      if (typeof r?.log_base === 'number' && r.log_base >= 0 && aiClears.current === clears) aiLogBase.current = r.log_base;
      if (!r?.ok) return { ok: false, error: String(r?.error ?? t('cad.ai.failedUnknown')) };
      return {
        ok: true,
        step: {
          actions: Array.isArray(r.actions) ? (r.actions as AiAction[]) : [],
          reply: typeof r.reply === 'string' ? r.reply : '',
          done: r.done !== false,
          dropped: Array.isArray(r.dropped) ? r.dropped.map((d: unknown) => String(d)) : [],
          found: typeof r.found === 'string' ? r.found : '',
          openId: typeof r.open_id === 'string' ? r.open_id : ''
        }
      };
    } catch (err) {
      return { ok: false, error: err instanceof Error ? err.message : String(err) };
    }
  };

  /** 入力欄に添付したファイルを会話の作業フォルダへ保存させ、AI へ添える本文（保存先と @N）を受け取る。 */
  const attachAiFiles = async (ids: string[]): Promise<{ ok: true; text: string } | { ok: false; error: string }> => {
    const action: IAction = {
      id: '',
      name: 'cad_viewer_ai_attach',
      payload: { files: ids },
      label: '',
      tooltip: '',
      forId: ''
    };
    try {
      const r = (await chatApi.callAction(action, sessionId))?.response;
      if (!r?.ok || typeof r.text !== 'string') return { ok: false, error: String(r?.error ?? t('cad.ai.failedUnknown')) };
      return { ok: true, text: r.text };
    } catch (err) {
      return { ok: false, error: err instanceof Error ? err.message : String(err) };
    }
  };

  /** runAi の終わり方: done = AI が終えた、handoff = 引き継ぎを提案した、reopened = 開き直す、failed = AI を呼べなかった、stopped = 止まった、max = 上限。 */
  type AiOutcome = 'done' | 'handoff' | 'reopened' | 'failed' | 'stopped' | 'max';

  /** 引き継ぎのカードを出す（「確認せずに引き継ぐ」なら、そのまま引き継いで閉じる）。 */
  const proposeHandoff = async (h: CadAiHandoff, runId: number) => {
    if (!autoHandoffRef.current) {
      setAiOpen(true);
      setHandoff(h);
      return;
    }
    // 最後の手で当てた選択・表示を描き直してから閉じる（submit は最新の描画の値を読む）。
    await waitRender();
    if (aiRun.current !== runId) return;
    submitRef.current(h.taskDone ? { taskDone: true } : { byAi: true, message: h.message });
  };

  /** 今のやり取りの続きから、AI が終わるまで（上限の回数まで）「AI に頼む → 操作を当てる」を繰り返す。 */
  const runAi = async (firstRound: number, from: 'agent' | undefined, runId: number): Promise<AiOutcome> => {
    aiHandoffRef.current = null;
    aiOpenRef.current = null;
    aiReorderRef.current = null;
    for (let round = firstRound; round <= aiMaxRounds; round++) {
      setAiBusy({ round, phase: 'thinking' });
      const r = await callAi();
      if (aiRun.current !== runId) return 'stopped';
      if (!r.ok) {
        pushAi({ role: 'error', text: t('cad.ai.failed', { error: r.error }) });
        return 'failed';
      }
      const { actions, reply, done, dropped, found, openId } = r.step;
      pushAi({ role: 'ai', text: reply, actions });
      // AI が呼んだツール（backend がその手の中で実行したもの）の結果は、AI の発言の後に結果として残す（次の周回の AI が見る）。
      if (found) pushAi({ role: 'result', text: found });
      const lines = dropped.map((d) => `ignored: ${d}`);
      if (actions.length) {
        setAiBusy({ round, phase: 'running' });
        lines.push(...(await runAiActions(actions, runId)));
        if (aiRun.current !== runId) return 'stopped';
      }
      if (lines.length) pushAi({ role: 'result', text: lines.join('\n') });
      // runAiActions の中で入れるので、ここでは null と決めつけない（先頭で空にしたことで型が null に絞られるため）。
      const message = aiHandoffRef.current as string | null;
      if (message !== null) {
        await proposeHandoff({ message, taskDone: false }, runId);
        return 'handoff';
      }
      const open = aiOpenRef.current as { keepView: boolean } | null;
      if (open && openId) {
        // 当てた選択・色を描き直してから開き直す（今のモデルを「前のモデル」として残すため、最新の描画の値を読む）。
        await waitRender();
        if (aiRun.current !== runId) return 'stopped';
        openPreparedRef.current(openId, { round, from }, open.keepView);
        return 'reopened';
      }
      const reorder = aiReorderRef.current as number[] | null;
      // reorder_models 操作: 右のパネルの「① にする」と同じく、backend がモデルを並べ直して開き直す。
      if (reorder) return swap(reorder, { round, from }) ? 'reopened' : 'stopped';
      if (done) return 'done';
    }
    pushAi({ role: 'error', text: t('cad.ai.maxRounds', { max: aiMaxRounds }) });
    return 'max';
  };

  /** 指示をやり取りに足して AI に実行させる。from: 'agent' = メインの AI が viewer_ai_instruction で任せた指示。 */
  const askAi = async (text: string, from?: 'agent', files?: CadAiFile[]): Promise<void> => {
    if (aiBusy || closing) return;
    const runId = ++aiRun.current;
    setHandoff(null);
    try {
      // 添付は、メインのチャットと同じく会話の作業フォルダへ保存し、保存先（@N）を指示の後ろに付けて送る（app.py の cad_viewer_ai_attach）。
      if (files?.length) {
        setAiBusy({ round: 1, phase: 'thinking' });
        const res = await attachAiFiles(files.map((f) => f.id));
        if (aiRun.current !== runId) return;
        pushAi({ role: 'user', text, files: files.map((f) => f.name), ...(res.ok ? { attached: res.text } : {}) });
        if (!res.ok) {
          pushAi({ role: 'error', text: t('cad.ai.attachFailed', { error: res.error }) });
          return;
        }
      } else {
        pushAi({ role: 'user', text, ...(from ? { from } : {}) });
      }
      await finishRun(await runAi(1, from, runId), from, runId);
    } finally {
      if (aiRun.current === runId) setAiBusy(null);
    }
  };
  /** 任された指示を終えたら、結果をメインの AI へ返すか利用者に確かめる（失敗・停止・上限のときは、利用者が続きを決める）。 */
  const finishRun = async (outcome: AiOutcome, from: 'agent' | undefined, runId: number) => {
    if (outcome === 'done' && from === 'agent' && returnResult) await proposeHandoff({ message: '', taskDone: true }, runId);
  };
  /** 開き直したビューアで、AI が今の指示の続きをする。 */
  const resumeAi = async (from: 'agent' | undefined, round: number) => {
    const runId = ++aiRun.current;
    try {
      await finishRun(await runAi(round, from, runId), from, runId);
    } finally {
      if (aiRun.current === runId) setAiBusy(null);
    }
  };
  // メインの AI が任せた指示（viewer_ai_instruction）は、ビューアの準備ができたらすぐ実行する（サブエージェントへの委譲と同じ）。
  // 開き直したビューアでは、AI の指示の続きを始める。どちらもビューアごとに 1 回だけ。
  const started = useRef(false);
  const submitRef = useRef(submit);
  submitRef.current = submit;
  const openPreparedRef = useRef(openPrepared);
  openPreparedRef.current = openPrepared;
  const startAiRef = useRef<() => void>(() => {});
  startAiRef.current = () => {
    if (carry) {
      if (carry.resume) void resumeAi(carry.from, carry.round + 1);
    } else if (aiInstruction) {
      void askAi(aiInstruction, 'agent');
    }
  };
  useEffect(() => {
    if (started.current || status !== 'ready' || !aiEnabled) return;
    started.current = true;
    if (!carry?.resume && !aiInstruction) return;
    setAiOpen(true);
    startAiRef.current();
  }, [status, aiEnabled, aiInstruction, carry]);
  const keepViewer = () => {
    setHandoff(null);
    pushAi({ role: 'result', text: 'The user chose to keep the viewer open: nothing was passed to the main assistant. Do not propose it again unless the user asks.' });
  };
  /** AI が裏で動かしている長いスクリプトがあれば止める（backend の _stop_viewer_ai_job）。止められなくても、閉じたときに止まる。 */
  const stopAiJob = () => {
    const action: IAction = { id: '', name: 'cad_viewer_ai', payload: { save_id: saveId, stop: true }, label: '', tooltip: '', forId: '' };
    void chatApi.callAction(action, sessionId).catch(() => undefined);
  };
  const stopAi = () => {
    aiRun.current++;
    stopAiJob();
    setAiBusy(null);
    pushAi({ role: 'error', text: t('cad.ai.stopped') });
  };
  const clearAi = () => {
    aiRun.current++;
    if (aiBusy) stopAiJob();
    aiLogRef.current = [];
    aiLogBase.current = 0;
    aiClears.current++;
    setAiLog([]);
    setAiBusy(null);
    setHandoff(null);
  };

  // 上のメニュー・状態の行・下のボタン列。スマホでは 3D 表示の上下に並べ、それ以外では 3D 表示を広く取るため、その上に重ねる。
  const toolActive = measureOpen || sectionOpen || normalsOpen || alignOpen || analysisMode !== 'normal';
  const selectMenuLabel = valueModeOn
    ? t('cad.group.valueLabel')
    : t('cad.menu.selectNow', { kind: t(KIND_LABEL[mode]), box: t(BOX_MODES.find((b) => b.id === boxMode)?.label ?? BOX_MODES[0].label) });
  const visibilityGroup = (
    <div className="cad-viewer-group" role="group" aria-label={t('cad.group.visibility')}>
      {hiddenSpace ? (
        <>
          <button type="button" className="cad-viewer-chip active" title={t('cad.showSelectedTitle')} disabled={selection.length === 0} onClick={showSelected}>
            {t('cad.show')}
          </button>
          <button type="button" className="cad-viewer-chip" title={t('cad.showAllTitle')} disabled={hiddenCount === 0} onClick={showAll}>
            {t('cad.showAll')}
          </button>
          <button type="button" className="cad-viewer-chip" title={t('cad.showBackTitle')} onClick={() => leaveHiddenSpace()}>
            {t('cad.showBack')}
          </button>
        </>
      ) : (
        <>
          <button type="button" className="cad-viewer-chip" title={t('cad.hideTitle')} disabled={selection.length === 0} onClick={hideSelected}>
            {t('cad.hide')}
          </button>
          <button type="button" className="cad-viewer-chip" title={t('cad.showTitle')} disabled={hiddenCount === 0} onClick={enterHiddenSpace}>
            {t('cad.show')}
          </button>
        </>
      )}
    </div>
  );
  const toolbar = (
    <div className="cad-viewer-toolbar">
      {/* 元に戻す・やり直すは左上に置く。 */}
      <div className="cad-viewer-history cad-viewer-group">
        <button type="button" className="cad-viewer-chip" title={t('cad.undoTitle')} aria-label={t('cad.undo')} disabled={!history.canUndo} onClick={history.undo}>
          ↶<span className="cad-viewer-chip-text"> {t('cad.undo')}</span>
        </button>
        <button type="button" className="cad-viewer-chip" title={t('cad.redoTitle')} aria-label={t('cad.redo')} disabled={!history.canRedo} onClick={history.redo}>
          ↷<span className="cad-viewer-chip-text"> {t('cad.redo')}</span>
        </button>
        {canGoBack && (
          <button type="button" className="cad-viewer-chip" title={t('cad.previousTitle')} disabled={!!closing || !!aiBusy} onClick={() => void goBack()}>
            {t('cad.previous')}
          </button>
        )}
      </div>
      {!narrow && visibilityGroup}
      {/* ボタンのまとまりを 1 つずつ開いて、上のメニューを 1 段に収める（スマホ以外ではマウスを乗せても開く）。 */}
      <div className="cad-viewer-menu">
        {(['select', 'view'] as const).map((g) => (
          <button
            key={g}
            type="button"
            className={`cad-viewer-chip${openGroup === g ? ' active' : ''}`}
            aria-expanded={openGroup === g}
            title={t(narrow ? 'cad.menu.title' : menuGroup === g ? 'cad.menu.unpinTitle' : 'cad.menu.pinTitle')}
            onPointerEnter={(e) => enterGroup(g, e)}
            onPointerLeave={leaveGroup}
            onClick={() => pressGroup(g)}
          >
            {g === 'select' ? (narrow ? t('cad.menu.select') : selectMenuLabel) : t('cad.menu.view')}
            {g === 'view' && toolActive && <span className="cad-viewer-menu-dot" aria-hidden="true" />}{' '}
            {!narrow && menuGroup === g ? '📌' : openGroup === g ? '▴' : '▾'}
          </button>
        ))}
      </div>
      {/* 1 段目: 選択。ボタンは役割ごとに枠で囲んだまとまり（.cad-viewer-group）に分ける。
          数値ラベル（カラーマップの間だけ）と選択モード（種類・範囲選択）は切り替えなので、使っていない側は 1 つのボタンに畳む。 */}
      <div
        className={`cad-viewer-modes${openGroup === 'select' ? ' cad-viewer-group-open' : ''}`}
        onPointerEnter={(e) => enterGroup('select', e)}
        onPointerLeave={leaveGroup}
        onBlur={blurGroup}
      >
        {valueModeOn ? (
          <div className="cad-viewer-group cad-viewer-group-folded">
            <button type="button" className="cad-viewer-chip" title={t('cad.group.selectTitle')} onClick={leaveValueMode}>
              {t('cad.group.selectFolded', { kind: t(KIND_LABEL[mode]), box: t(BOX_MODES.find((b) => b.id === boxMode)?.label ?? BOX_MODES[0].label) })}
            </button>
          </div>
        ) : (
          <>
            {/* 選ぶ要素の種類。穴・外周の条件（法線の角度差・大きさ・縫合）は、そのボタンのすぐ右に同じ枠の中で出す。 */}
            <div className="cad-viewer-group">
              <span className="cad-viewer-group-items" role="radiogroup" aria-label={t('cad.selectKind')}>
                {shownKinds.map((k) => (
                  <button
                    key={k}
                    type="button"
                    role="radio"
                    aria-checked={mode === k}
                    className={`cad-viewer-chip${mode === k && !measureTool && !valueModeOn ? ' active' : ''}`}
                    onClick={() => {
                      setMode(k);
                      chooseMeasureTool(null);
                      leaveValueMode();
                    }}
                  >
                    {t(KIND_LABEL[k])}
                  </button>
                ))}
              </span>
              {(mode === 'hole' || (canSew && mode === 'outer')) && (
                <span className="cad-viewer-group-context" role="group" aria-label={t(mode === 'hole' ? 'cad.group.holeOptions' : 'cad.group.outerOptions')}>
                  {mode === 'hole' && (
                    <label className="cad-viewer-chip cad-viewer-hole-angle" title={t('cad.holeAngleTitle')}>
                      {t('cad.holeAngle')}
                      <NumberInput min={0} max={90} step={0.5} value={holeAngle} aria-label={t('cad.holeAngleTitle')} onChange={setHoleAngle} />°
                    </label>
                  )}
                  {mode === 'hole' && (
                    <label className="cad-viewer-chip cad-viewer-hole-size" title={t('cad.holeSizeTitle')}>
                      <input type="checkbox" checked={holeSizeOn} aria-label={t('cad.holeSizeToggle')} onChange={(e) => setHoleSizeOn(e.target.checked)} />
                      {t('cad.holeSize')}
                      <NumberInput min={0} step={0.1} value={holeSize} disabled={!holeSizeOn} aria-label={t('cad.holeSizeTitle')} onChange={setHoleSize} />
                    </label>
                  )}
                  {canSew && (
                    <span className="cad-viewer-chip cad-viewer-sew" title={sewText || t('cad.sewTitle')}>
                      {t('cad.sewTol')}
                      <NumberInput
                        min={0}
                        step={0.1}
                        value={sewTol}
                        aria-label={t('cad.sewTitle')}
                        disabled={sewState.kind === 'sewing' || !!closing}
                        onChange={setSewTol}
                        onEnter={(v) => void sew(v)}
                      />
                      <button type="button" className="cad-viewer-chip" disabled={sewState.kind === 'sewing' || !!closing} onClick={() => void sew(sewTol)}>
                        {sewState.kind === 'sewing' ? t('cad.sewing') : t('cad.sew')}
                      </button>
                      {appliedSew > 0 && (
                        <button
                          type="button"
                          className="cad-viewer-chip"
                          title={t('cad.unsewTitle')}
                          disabled={sewState.kind === 'sewing' || !!closing}
                          onClick={() => void sew(0)}
                        >
                          {t('cad.unsew')}
                        </button>
                      )}
                    </span>
                  )}
                </span>
              )}
            </div>
            {/* 選び方（通常・範囲選択）と、選択の操作（全選択・全選択解除・同じ色・同じ部品・連続面）は同じ枠にまとめる。 */}
            <div className="cad-viewer-group">
              <span className="cad-viewer-group-items" role="radiogroup" aria-label={t('cad.group.boxMode')}>
              {BOX_MODES.map((b) => (
                <button
                  key={b.id}
                  type="button"
                  role="radio"
                  aria-checked={boxMode === b.id}
                  title={t(b.title)}
                  className={`cad-viewer-chip${boxMode === b.id && !measureTool && !valueModeOn ? ' active' : ''}`}
                  onClick={() => {
                    setBoxMode(b.id);
                    chooseMeasureTool(null);
                    leaveValueMode();
                  }}
                >
                  {t(b.label)}
                </button>
              ))}
              </span>
              <button type="button" className="cad-viewer-chip" title={t('cad.selectAllTitle')} onClick={selectAll}>
                {t('cad.selectAll')}
              </button>
              <button type="button" className="cad-viewer-chip" title={t('cad.deselectAllTitle')} disabled={selection.length === 0} onClick={() => setSelection([])}>
                {t('cad.deselectAll')}
              </button>
              <button type="button" className="cad-viewer-chip" title={t('cad.sameColorTitle')} disabled={!canSameColor} onClick={() => selectSame('color')}>
                {t('cad.sameColor')}
              </button>
              {hasParts && (
                <button type="button" className="cad-viewer-chip" title={t('cad.samePartTitle')} disabled={!canSamePart} onClick={() => selectSame('part')}>
                  {t('cad.samePart')}
                </button>
              )}
              {kinds.includes('face') && (
                <button type="button" className="cad-viewer-chip" title={t('cad.connectedFacesTitle')} disabled={!canConnected} onClick={selectConnected}>
                  {t('cad.connectedFaces')}
                </button>
              )}
              {kinds.includes('face') && faceAngles && (
                <label className="cad-viewer-chip cad-viewer-hole-size" title={t('cad.connectedAngleTitle')}>
                  <input type="checkbox" checked={connectedAngleOn} aria-label={t('cad.connectedAngleToggle')} onChange={(e) => setConnectedAngleOn(e.target.checked)} />
                  {t('cad.connectedAngle')}
                  <NumberInput
                    min={0}
                    max={180}
                    step={1}
                    value={connectedAngle}
                    disabled={!connectedAngleOn}
                    aria-label={t('cad.connectedAngleTitle')}
                    onChange={setConnectedAngle}
                  />
                  °
                </label>
              )}
            </div>
          </>
        )}
        {colormapOn &&
          (valueModeOn ? (
            <div className="cad-viewer-group" role="group" aria-label={t('cad.group.valueLabel')}>
                <button
                  type="button"
                  role="radio"
                  aria-checked={valuePins}
                  title={t('cad.valueLabel.pinTitle')}
                  className={`cad-viewer-chip${valuePins && !measureTool ? ' active' : ''}`}
                  onClick={() => enterValueMode('pins')}
                >
                  {t('cad.valueLabel.pin')}
                </button>
                <button
                  type="button"
                  role="radio"
                  aria-checked={valueRegion}
                  title={t('cad.valueLabel.regionTitle')}
                  className={`cad-viewer-chip${valueRegion && !measureTool ? ' active' : ''}`}
                  onClick={() => enterValueMode('region')}
                >
                  {t('cad.valueLabel.region')}
                </button>
                {hasComparisonModel && (
                  <label className="cad-viewer-chip" title={t('cad.valueLabel.linkTitle')}>
                    <input type="checkbox" checked={valueLinked} disabled={!valueModeOn} onChange={(e) => setValueLinked(e.target.checked)} />
                    {t('cad.valueLabel.link')}
                  </label>
                )}
                <button
                  type="button"
                  className="cad-viewer-chip"
                  disabled={!valueLabelCount}
                  title={t('cad.valueLabel.clearTitle')}
                  onClick={() => sceneRef.current?.clearValueLabels()}
                >
                  {t('cad.valueLabel.clear', { count: valueLabelCount })}
                </button>
            </div>
          ) : (
            <div className="cad-viewer-group cad-viewer-group-folded">
              <button type="button" className="cad-viewer-chip" title={t('cad.valueLabel.pinTitle')} onClick={() => enterValueMode('pins')}>
                {t('cad.group.valueLabel')} ▸
              </button>
            </div>
          ))}
      </div>
      <span className="cad-viewer-break" aria-hidden="true" />
      {/* 2 段目: 表示・非表示・視点・ツール・表面の解析。 */}
      <div
        className={`cad-viewer-views${openGroup === 'view' ? ' cad-viewer-group-open' : ''}`}
        onPointerEnter={(e) => enterGroup('view', e)}
        onPointerLeave={leaveGroup}
        onBlur={blurGroup}
      >
        {narrow && visibilityGroup}
        <div className="cad-viewer-group" role="group" aria-label={t('cad.group.camera')}>
          {localAxes.length > 0 && (
            <label className="cad-viewer-chip cad-viewer-coords" title={t('cad.coordsTitle')}>
              {t('cad.coords')}
              <select
                value={localAxisId === null ? '' : String(localAxisId)}
                aria-label={t('cad.coords')}
                onChange={(e) => {
                  const id = e.target.value === '' ? null : Number(e.target.value);
                  setLocalAxisId(id);
                  // 切り替えたら、その座標系の斜めの向きから見る（視点のボタンもその座標系になる）。
                  const axis = id === null ? null : (localAxes[id] ?? null);
                  sceneRef.current?.setLocalAxis(axis);
                  sceneRef.current?.setView('iso');
                }}
              >
                <option value="">{t('cad.coords.world')}</option>
                {localAxes.map((a) => (
                  <option key={a.id} value={String(a.id)}>
                    {a.model ? t('cad.coords.localOf', { mark: MODEL_MARKS[a.model], id: (a.sourceId ?? 0) + 1 }) : t('cad.coords.local', { id: a.id + 1 })}
                    {a.rightHanded === false ? t('cad.coords.leftHanded') : ''}
                  </option>
                ))}
              </select>
            </label>
          )}
          {VIEWS.map((v) => (
            <button
              key={v}
              type="button"
              className="cad-viewer-chip cad-viewer-view"
              title={t(`cad.view.${v}` as MessageKey) + (localAxis ? " (X' Y' Z')" : '')}
              onClick={() => sceneRef.current?.setView(v)}
            >
              {localAxis ? `${v.toUpperCase()}'` : v.toUpperCase()}
            </button>
          ))}
          <button type="button" className="cad-viewer-chip" title={t('cad.fitTitle')} onClick={() => sceneRef.current?.fitAll()}>
            {t('cad.fit')}
          </button>
          <button
            type="button"
            className={`cad-viewer-chip${pivotPicking ? ' active' : ''}`}
            aria-pressed={pivotPicking}
            title={t('cad.pivotTitle')}
            onClick={() => {
              setPivotPicking((x) => !x);
              setZebraBasePicking(false);
              setLinePicking(false);
              setDatumPicking(null);
            }}
          >
            {t('cad.pivot')}
          </button>
          <button
            type="button"
            className={`cad-viewer-chip${originAxes ? ' active' : ''}`}
            aria-pressed={originAxes}
            title={t('cad.originAxesTitle')}
            onClick={() => setOriginAxes((x) => !x)}
          >
            {t('cad.originAxes')}
          </button>
        </div>
        <div className="cad-viewer-group" role="group" aria-label={t('cad.group.tools')}>
          <button
            type="button"
            className={`cad-viewer-chip${measureOpen ? ' active' : ''}`}
            aria-pressed={measureOpen}
            title={t('cad.measureTitle')}
            onClick={() => {
              const open = !measureOpen;
              setMeasureOpen(open);
              chooseMeasureTool(open ? (measureTool ?? MEASURE_TOOLS[0]) : null);
            }}
          >
            {t('cad.measure')}
          </button>
          <button
            type="button"
            className={`cad-viewer-chip${sectionOpen ? ' active' : ''}`}
            aria-pressed={sectionOpen}
            title={t('cad.sectionTitle')}
            onClick={() => setSectionOpen((x) => !x)}
          >
            {t('cad.section')}
          </button>
          {normalsAvailable && (
            <button
              type="button"
              className={`cad-viewer-chip${normalsOpen ? ' active' : ''}`}
              aria-pressed={normalsOpen}
              title={t('cad.normalsTitle')}
              onClick={() => setNormalsOpen((x) => !x)}
            >
              {t('cad.normals')}
            </button>
          )}
          {hasReference && (
            <button
              type="button"
              className={`cad-viewer-chip${alignOpen ? ' active' : ''}`}
              aria-pressed={alignOpen}
              title={t('cad.alignTitle')}
              onClick={() => setAlignOpen((x) => !x)}
            >
              {t('cad.align')}
            </button>
          )}
        </div>
        <div className="cad-viewer-group" role="group" aria-label={t('cad.group.analysis')}>
          {pmiItems.length > 0 && (
            <button
              type="button"
              className={`cad-viewer-chip${pmiLabels ? ' active' : ''}`}
              aria-pressed={pmiLabels}
              title={t('cad.pmiLabelsTitle')}
              onClick={() => setPmiLabels((x) => !x)}
            >
              {t('cad.pmiLabels')}
            </button>
          )}
          {hasDiff && (
            <button
              type="button"
              className={`cad-viewer-chip${diffVisible ? ' active' : ''}`}
              aria-pressed={diffVisible}
              title={t('cad.diffTitle')}
              onClick={() => setDiffVisible((x) => !x)}
            >
              {t('cad.diff')}
            </button>
          )}
          {(['zebra', 'curvature', 'deviation', 'gauge', 'stoning'] as const).map((m) =>
            m === 'curvature' && !hasCurvature ? null : m === 'deviation' && !hasReference ? null : isPanelMode(m) && !data.mesh?.indices ? null : (
              <button
                key={m}
                type="button"
                className={`cad-viewer-chip${analysisMode === m ? ' active' : ''}`}
                aria-pressed={analysisMode === m}
                title={t(`cad.analysis.${m}Title` as MessageKey)}
                onClick={() => setAnalysisMode((cur) => (cur === m ? 'normal' : m))}
              >
                {t(`cad.analysis.${m}` as MessageKey)}
              </button>
            )
          )}
        </div>
        {splitLayouts.length > 1 && (
          <select
            className="cad-viewer-chip cad-viewer-split-select"
            value={split}
            title={t('cad.splitTitle')}
            aria-label={t('cad.split')}
            onChange={(e) => setSplit(e.target.value as SplitLayout)}
          >
            {splitLayouts.map((l) => (
              <option key={l} value={l}>
                {l === 'single' ? `${t('cad.split')}: ${t('cad.split.single')}` : t(`cad.split.${l}` as MessageKey)}
              </option>
            ))}
          </select>
        )}
      </div>
      <div className="cad-viewer-panels">
        {aiEnabled && (
          <button
            type="button"
            className={`cad-viewer-chip cad-viewer-ai-toggle${aiOpen ? ' active' : ''}`}
            aria-pressed={aiOpen}
            title={t('cad.aiTitle')}
            onClick={() => setAiOpen((x) => !x)}
          >
            {t('cad.ai')}
            {aiBusy && <span className="cad-viewer-spinner" aria-hidden="true" />}
          </button>
        )}
        <button
          type="button"
          className={`cad-viewer-chip${sidebarOpen ? ' active' : ''}`}
          aria-pressed={sidebarOpen}
          onClick={() => setSidebarOpen((x) => !x)}
        >
          {t('cad.sidebar')}
        </button>
        <button type="button" className="cad-viewer-chip cad-viewer-expand-toggle" onClick={() => setExpanded((x) => !x)}>
          {expanded ? t('cad.shrink') : t('cad.expand')}
        </button>
      </div>
    </div>
  );
  const statusLine = (
    <div className="cad-viewer-status">
      {remaining !== null && !closing && (
        <span className="cad-viewer-timeout" role="status">
          {t('cad.timeoutLeft', { min: Math.floor(remaining / 60), sec: String(remaining % 60).padStart(2, '0') })}
        </span>
      )}
      {topologyLoadText && (
        <span className="cad-viewer-legend" role="status" title={topologyLoadText}>
          {topologyLoadText}
        </span>
      )}
      {analysisLoadText && (
        <span className="cad-viewer-legend" role="status" title={analysisLoadText}>
          {analysisLoadText}
        </span>
      )}
      {sewText && (mode === 'hole' || mode === 'outer') && (
        <span className="cad-viewer-legend" title={sewText}>
          {sewText}
        </span>
      )}
      <span className="cad-viewer-hover" title={hoverText || undefined}>
        {hoverText}
      </span>
      {hasDiff && diffVisible && (
        <span className="cad-viewer-legend" title={t('cad.diffLegend')}>
          {t('cad.diffLegend')}
        </span>
      )}
      {comparisons.map((c, i) =>
        c.error ? (
          <span key={`cmp-error-${i}`} className="cad-viewer-legend cad-viewer-align-error" title={c.error}>
            {t('cad.deviation.error', { mark: MODEL_MARKS[i + 1], error: c.error })}
          </span>
        ) : null
      )}
      <span className="cad-viewer-summary">{summary}</span>
    </div>
  );
  const actions = (
    <div className="ask-form-actions">
      {/* 撮影・保存・閉じるは右にまとめる。閉じると選択・測った値をメインの AI へ返す（キャンセルは無い）。 */}
      <div className="cad-viewer-actions-right">
        {(shotText || normalsText) && (
          <span className={`cad-viewer-save-status${shotState.kind === 'error' || normalsState.kind === 'error' ? ' error' : ''}`} title={[normalsText, shotText].filter(Boolean).join(' / ')}>
            {[normalsText, shotText].filter(Boolean).join(' / ')}
          </span>
        )}
        {saveId && (
          <button type="button" className="ask-form-cancel" title={t('cad.screenshotTitle')} disabled={shotState.kind === 'busy' || !!closing} onClick={() => void takeScreenshot()}>
            {shotState.kind === 'busy' ? t('cad.screenshotBusy') : t('cad.screenshot')}
          </button>
        )}
        {saveText && (
          <span className={`cad-viewer-save-status${saveState.kind === 'error' || (saveState.kind === 'saved' && saveState.notes.length) ? ' error' : ''}`} title={saveText}>
            {saveText}
          </span>
        )}
        {saveId && (
          <span className="cad-viewer-save-wrap" ref={saveWrapRef}>
            <button
              type="button"
              className="ask-form-cancel"
              title={t('cad.saveTitle')}
              aria-expanded={saveMenu}
              disabled={saveState.kind === 'saving' || !!closing}
              onClick={() => setSaveMenu((v) => !v)}
            >
              {saveState.kind === 'saving' ? t('cad.saving') : t('cad.save')}
            </button>
            {saveMenu && (
              <div className="cad-viewer-save-menu" role="dialog" aria-label={t('cad.save')}>
                {comparisons.some((_, i) => usable[i]) && (
                  <label>
                    {t('cad.saveModel')}
                    <select value={saveModel} onChange={(e) => setSaveModel(Number(e.target.value))}>
                      {[0, ...comparisons.flatMap((_, i) => (usable[i] ? [i + 1] : []))].map((m) => {
                        const src = m === 0 ? data.source.path : comparisons[m - 1]?.source?.path;
                        return (
                          <option key={m} value={m}>
                            {MODEL_MARKS[m]} {(src ?? '').split(/[\\/]/).pop()}
                          </option>
                        );
                      })}
                    </select>
                  </label>
                )}
                <label>
                  {t('cad.saveFormat')}
                  <select value={saveFormatNow ?? ''} onChange={(e) => setSaveFormat(e.target.value as ExportFormat)}>
                    {saveFormats.map((f) => (
                      <option key={f} value={f}>
                        {t(`cad.saveFormat.${f}` as MessageKey)}
                      </option>
                    ))}
                  </select>
                </label>
                {saveFormatNow === 'step' && (
                  <label title={t('cad.saveStepSchemaTitle')}>
                    {t('cad.saveStepSchema')}
                    <select value={stepSchema} onChange={(e) => setStepSchema(e.target.value as StepSchema)}>
                      {STEP_SCHEMAS.map((s) => (
                        <option key={s} value={s}>
                          {t(`cad.saveStepSchema.${s}` as MessageKey)}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
                {saveModel > 0 && (
                  <label title={t('cad.saveAlignedTitle')}>
                    <input type="checkbox" checked={saveAligned} onChange={(e) => setSaveAligned(e.target.checked)} />
                    {t('cad.saveAligned')}
                  </label>
                )}
                {!saveFormats.length && <span className="cad-viewer-save-note">{t('cad.saveNoFormat')}</span>}
                <div className="cad-viewer-save-note">{t(saveModel === 0 ? 'cad.saveNoteBase' : 'cad.saveNoteCompare')}</div>
                <div className="cad-viewer-save-buttons">
                  <button type="button" className="ask-form-cancel" onClick={() => setSaveMenu(false)}>
                    {t('cad.saveCancel')}
                  </button>
                  <button type="button" className="ask-form-submit" disabled={!saveFormatNow} onClick={() => void save()}>
                    {t('cad.saveRun')}
                  </button>
                </div>
              </div>
            )}
          </span>
        )}
        <button type="button" className="ask-form-submit" title={t('cad.confirmTitle')} disabled={!!closing} onClick={() => submit()}>
          {closing === 'submit' && <span className="cad-viewer-spinner" aria-hidden="true" />}
          {closing === 'submit' ? t('cad.submitting') : t('cad.confirm')}
        </button>
      </div>
    </div>
  );

  return (
    <div
      ref={barRef}
      className={`ask-form-bar cad-viewer-bar${fullScreen ? ' cad-viewer-expanded' : ''}${closing ? ' cad-viewer-busy' : ''}`}
      aria-busy={!!closing}
      onPointerEnter={() => (pointerInside.current = true)}
      onPointerLeave={() => (pointerInside.current = false)}
    >
      {question && <div className="ask-form-question">{question}</div>}
      {narrow && toolbar}
      <div className="cad-viewer-body">
        {sidebarOpen && (
          <CadSidebar
            data={data}
            kinds={kinds}
            selection={baseSelection}
            selectionPanel={selectionPanel}
            kindVisible={kindVisible}
            onKindVisible={(k, v) => setKindVisible((cur) => ({ ...cur, [k]: v }))}
            hiddenParts={hiddenParts}
            onHiddenParts={setHiddenParts}
            colors={colors}
            onColors={(c) => setColors(dropUnchangedPartColors(data, c))}
            onTogglePart={(id) => toggle({ kind: 'part', id })}
            onHoverPart={(id) => sceneRef.current?.setExternalHover(id === null ? null : { kind: 'part', id })}
            attributeEdits={attributeEdits}
            onAttributeEdits={setAttributeEdits}
            compare={
              hasRefModel
                ? {
                    modelName: data.source.path ?? data.source.format ?? '',
                    modelVisible,
                    onModelVisible: setModelVisible,
                    modelColor,
                    onModelColor: setModelColor,
                    others: comparisons.map((c, i) => ({
                      name: c.source?.path ?? c.source?.format ?? '',
                      visible: compareVisible[i],
                      onVisible: (v: boolean) => setCompareVisible((cur) => cur.map((x, k) => (k === i ? v : x))),
                      color: compareColors[i],
                      onColor: (hex: string) => setCompareColors((cur) => cur.map((x, k) => (k === i ? hex : x))),
                      ...(usable[i] ? {} : { error: c.error ?? '' })
                    })),
                    opacity: compareOpacity,
                    onOpacity: setCompareOpacity,
                    edges: compareEdges,
                    onEdges: (on: boolean) => {
                      edgesBeforeBase.current = null;
                      setCompareEdges(on);
                    },
                    baseEdges: compareBaseEdges,
                    onBaseEdges: split !== 'single' ? changeCompareBaseEdges : undefined,
                    // 入れ替えは backend で作り直すので、位置合わせを受け付けるビューア（① からの偏差がある）だけ。
                    onSwap: canAlign && saveId && !closing ? (i) => void swap(i) : undefined
                  }
                : undefined
            }
            onSelectItems={(items) => {
              // PMI のクリック: 指す要素を選び、そこへ寄せる（選べない種類の要素も、寄せる範囲には含める）。
              boxPick(items.filter((s) => kinds.includes(s.kind)), false);
              sceneRef.current?.fitItems(items);
            }}
          />
        )}
        <div className={`cad-viewer-stage${narrow ? '' : ' cad-viewer-overlaid'}`}>
          <div
            className={`cad-viewer-host${hiddenSpace ? ' cad-viewer-hidden-space' : ''}${dragBoxMode ? ' cad-viewer-box-mode' : ''}${valueClickMode ? ' cad-viewer-value-mode' : ''}`}
            ref={hostRef}
          >
            {dragBoxMode && status === 'ready' && !hiddenSpace && (
              <div className={`cad-viewer-mode-badge${dragBoxMode === 'region' ? ' region' : ''}`} role="status">
                {t(dragBoxMode === 'region' ? 'cad.modeBadge.region' : dragBoxMode === 'crossing' ? 'cad.modeBadge.crossing' : 'cad.modeBadge.window')}
              </div>
            )}
            {valueClickMode && status === 'ready' && !hiddenSpace && (
              <div className="cad-viewer-mode-badge value" role="status">
                {t('cad.modeBadge.value')}
              </div>
            )}
            {hiddenSpace && status === 'ready' && (
              <div className="cad-viewer-hidden-banner" role="status">
                {hiddenCount ? t('cad.hiddenSpace', { count: hiddenCount }) : t('cad.hiddenSpaceEmpty')}
              </div>
            )}
            {status === 'ready' && split === 'single' && progressItems(null).length > 0 && (
              <div className="cad-viewer-progress-stack cad-viewer-progress-single">
                {progressItems(null).map((p) => (
                  <PanelProgress key={p.key} label={p.label} value={p.value} />
                ))}
              </div>
            )}
            {status === 'ready' && split !== 'single' && (
              // 画面分割の枠と、画面ごとに映すモデルの選択（3D 表示は CadScene が 1 つの canvas に分けて描く）。
              <div
                className="cad-viewer-panes"
                style={{
                  gridTemplateColumns: `repeat(${splitGrid(split).cols}, 1fr)`,
                  gridTemplateRows: `repeat(${splitGrid(split).rows}, 1fr)`
                }}
              >
                {Array.from({ length: splitGrid(split).cols * splitGrid(split).rows }, (_, i) => (
                  <div key={i} className="cad-viewer-pane">
                    <select
                      className="cad-viewer-pane-model"
                      value={paneModels[i] ?? 0}
                      title={t('cad.split.paneModel')}
                      aria-label={t('cad.split.paneModel')}
                      style={{ borderColor: (paneModels[i] ?? 0) === 0 ? modelColor : compareColors[(paneModels[i] ?? 1) - 1] }}
                      onChange={(e) => {
                        const m = Number(e.target.value);
                        setPaneModels((cur) => cur.map((x, k) => (k === i ? m : x)));
                      }}
                    >
                      {shownModels.map((m) => {
                        const src = m === 0 ? data.source.path : comparisons[m - 1]?.source?.path;
                        const name = (src ?? '').split(/[\\/]/).pop() || t(m === 0 ? 'cad.side.compareModel' : 'cad.side.compareReference', { mark: MODEL_MARKS[m] });
                        return (
                          <option key={m} value={m}>
                            {MODEL_MARKS[m]} {name}
                          </option>
                        );
                      })}
                    </select>
                    {progressItems(paneModels[i] ?? 0).length > 0 && (
                      <div className="cad-viewer-progress-stack">
                        {progressItems(paneModels[i] ?? 0).map((p) => (
                          <PanelProgress key={p.key} label={p.label} value={p.value} />
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
            {status === 'ready' && (deviationOn || surfaceDisplay.mode === 'scalar') && (
              <ScalarLegend
                title={
                  deviationOn
                    ? t('cad.deviation.legend')
                    : panelMode
                      ? panelLabel
                      : curvDiffOn
                        ? t('cad.curvature.legendDiff', { name: t(`cad.curvature.${curvatureKind}` as MessageKey) })
                        : t(`cad.curvature.${curvatureKind}` as MessageKey)
                }
                min={deviationOn ? effDevRange.min : surfaceDisplay.mode === 'scalar' ? surfaceDisplay.scalar.min : 0}
                max={deviationOn ? effDevRange.max : surfaceDisplay.mode === 'scalar' ? surfaceDisplay.scalar.max : 1}
                tolerance={deviationOn ? tolerance : surfaceDisplay.mode === 'scalar' ? surfaceDisplay.scalar.tolerance : 0}
                scheme={deviationOn ? 'deviation' : surfaceDisplay.mode === 'scalar' ? surfaceDisplay.scalar.scheme : 'rainbow'}
                outOfRange={outOfRange}
              />
            )}
            {status === 'loading' && <div className="cad-viewer-overlay">{t('cad.loading')}</div>}
            {status === 'error' && <div className="cad-viewer-overlay">{t('cad.webglError')}</div>}
            {closing && (
              <div className="cad-viewer-overlay cad-viewer-closing" role="status">
                <span className="cad-viewer-spinner" aria-hidden="true" />
                {t(closing === 'submit' ? 'cad.submitting' : closing === 'swap' ? 'cad.side.swapping' : 'cad.opening')}
              </div>
            )}
          </div>
          {!narrow && toolbar}
          {!narrow && (
            <div className="cad-viewer-bottom">
              {statusLine}
              {actions}
            </div>
          )}
        </div>
        {(toolsOpen || (aiEnabled && aiOpen)) && (
          // 右のパネル: AI（会話の窓と指示の入力欄）・計測・解析表示（ゼブラ・曲率・偏差）・位置合わせの設定。開いているものだけを縦に並べる。
          <aside className={`cad-sidebar cad-tools-panel${aiEnabled && aiOpen ? ' cad-tools-panel-ai' : ''}`} aria-label={t('cad.tools')}>
            {aiEnabled && aiOpen && (
              <CadAiPanel
                log={aiLog}
                busy={aiBusy}
                maxRounds={aiMaxRounds}
                disabled={!!closing}
                onSend={(text, files) => void askAi(text, undefined, files)}
                onStop={stopAi}
                onClear={clearAi}
                onClose={() => {
                  setAiOpen(false);
                  setAiIntro(false);
                }}
                intro={aiIntro}
                onIntroEnd={() => setAiIntro(false)}
                handoff={handoff}
                handoffTarget={t('cad.handoff.target', { count: selection.length, measured: measurements.length })}
                onHandoff={(message) => submit(handoff?.taskDone ? { taskDone: true } : { byAi: true, message })}
                onKeep={keepViewer}
                autoHandoff={autoHandoff}
                onAutoHandoff={setAutoHandoff}
              />
            )}
            {measureOpen && (
              <section>
                <h4>
                  {t('cad.measure')}
                  <button type="button" className="cad-tools-close" aria-label={t('cad.tools.close')} title={t('cad.tools.close')} onClick={closeMeasure}>
                    ×
                  </button>
                </h4>
                <div className="cad-viewer-measure-bar" role="radiogroup" aria-label={t('cad.measure')}>
                  {MEASURE_TOOLS.map((m) => (
                    <button
                      key={m}
                      type="button"
                      role="radio"
                      aria-checked={measureTool === m}
                      title={t(`cad.measure.tool.${m}Title` as MessageKey)}
                      className={`cad-viewer-chip${measureTool === m ? ' active' : ''}`}
                      onClick={() => chooseMeasureTool(m)}
                    >
                      {t(`cad.measure.tool.${m}` as MessageKey)}
                    </button>
                  ))}
                  <button
                    type="button"
                    className="cad-viewer-chip"
                    title={t('cad.measure.clearTitle')}
                    disabled={!measurements.length && !pending.length}
                    onClick={() => {
                      setMeasurements([]);
                      setPending([]);
                      setMeasureError(null);
                    }}
                  >
                    {t('cad.measure.clear')}
                  </button>
                </div>
                {measurements.length > 0 && (
                  <div className="cad-viewer-measures">
                    {measurements.map((m, i) => (
                      <span key={i} className="cad-viewer-measure-tag" title={measureTitle(m, t, localAxis)}>
                        {`${i + 1}: ${m.tool === 'planes' && m.result.type === 'plane_angle' ? t('cad.measure.angle') : t(`cad.measure.tool.${m.tool}` as MessageKey)} ${measureLabel(m, localAxis)}`}
                        <button
                          type="button"
                          aria-label={t('cad.measure.remove')}
                          onClick={() => setMeasurements((list) => list.filter((_, j) => j !== i))}
                        >
                          ×
                        </button>
                      </span>
                    ))}
                  </div>
                )}
              </section>
            )}
            {sectionOpen && (
              <section>
                <h4>
                  {t('cad.section')}
                  <button
                    type="button"
                    className="cad-tools-close"
                    aria-label={t('cad.tools.close')}
                    title={t('cad.tools.close')}
                    onClick={() => setSectionOpen(false)}
                  >
                    ×
                  </button>
                </h4>
                <div className="cad-viewer-measure-bar" role="radiogroup" aria-label={t('cad.section.axis')}>
                  {([0, 1, 2] as const).map((a) => (
                    <button
                      key={a}
                      type="button"
                      role="radio"
                      aria-checked={section.axis === a}
                      title={t('cad.section.axisTitle', { axis: 'XYZ'[a] })}
                      className={`cad-viewer-chip${section.axis === a ? ' active' : ''}`}
                      onClick={() =>
                        setSection((cur) =>
                          cur.axis === a ? cur : { ...cur, axis: a, offset: ((data.bbox?.min?.[a] ?? 0) + (data.bbox?.max?.[a] ?? 0)) / 2, tiltU: 0, tiltV: 0 }
                        )
                      }
                    >
                      {'XYZ'[a]}
                    </button>
                  ))}
                  <button
                    type="button"
                    className={`cad-viewer-chip${section.flip ? ' active' : ''}`}
                    aria-pressed={section.flip}
                    title={t('cad.section.flipTitle')}
                    onClick={() => setSection((cur) => ({ ...cur, flip: !cur.flip }))}
                  >
                    {t('cad.section.flip')}
                  </button>
                  <button type="button" className="cad-viewer-chip" title={t('cad.section.viewTitle')} onClick={() => sceneRef.current?.viewSection()}>
                    {t('cad.section.view')}
                  </button>
                </div>
                <label className="cad-viewer-section-pos" title={t('cad.section.positionTitle')}>
                  {t('cad.section.position', { axis: 'XYZ'[section.axis] })}
                  <input
                    type="range"
                    min={sectionRange(data, section)[0]}
                    max={sectionRange(data, section)[1]}
                    step={(sectionRange(data, section)[1] - sectionRange(data, section)[0]) / 1000 || 1}
                    value={section.offset}
                    onChange={(e) => setSection((cur) => ({ ...cur, offset: Number(e.target.value) }))}
                  />
                  <NumberInput
                    className="cad-viewer-num"
                    value={section.offset}
                    onChange={(v) => setSection((cur) => ({ ...cur, offset: v }))}
                  />
                </label>
                {/* 傾き（3D 表示の板の中心の輪をドラッグしても変わる）。 */}
                <div className="cad-viewer-measure-bar" role="group" aria-label={t('cad.section.tilt')}>
                  {(['tiltU', 'tiltV'] as const).map((key, k) => {
                    const axisName = 'XYZ'[sectionInPlaneAxes(section.axis)[k]];
                    return (
                      <label key={key} className="cad-viewer-chip cad-viewer-num cad-viewer-num-half" title={t('cad.section.tiltTitle', { axis: axisName })}>
                        {t('cad.section.tiltLabel', { axis: axisName })}
                        <NumberInput
                          min={-MAX_SECTION_TILT}
                          max={MAX_SECTION_TILT}
                          step={5}
                          value={section[key] ?? 0}
                          aria-label={t('cad.section.tiltTitle', { axis: axisName })}
                          style={{ width: '4.5em' }}
                          onChange={(v) => setSection((cur) => ({ ...cur, [key]: Math.max(-MAX_SECTION_TILT, Math.min(MAX_SECTION_TILT, v)) }))}
                        />
                      </label>
                    );
                  })}
                  <button
                    type="button"
                    className="cad-viewer-chip"
                    title={t('cad.section.tiltResetTitle')}
                    disabled={!section.tiltU && !section.tiltV}
                    onClick={() => setSection((cur) => ({ ...cur, tiltU: 0, tiltV: 0 }))}
                  >
                    {t('cad.section.tiltReset')}
                  </button>
                </div>
                <div className="cad-viewer-measure-bar">
                  <label className="cad-viewer-chip" title={t('cad.section.linesTitle')}>
                    <input type="checkbox" checked={section.lines} onChange={(e) => setSection((cur) => ({ ...cur, lines: e.target.checked }))} />
                    {t('cad.section.lines')}
                    {/* 比較モデルがあるときは、モデルごとの線の色を印と一緒に出す。 */}
                    {comparisons.length > 0 &&
                      SECTION_LINE_COLORS.slice(0, comparisons.length + 1).map((c, i) => (
                        <span key={i} className="cad-viewer-section-swatch" style={{ color: c }} title={MODEL_MARKS[i]}>
                          {MODEL_MARKS[i]}
                        </span>
                      ))}
                  </label>
                  <label className="cad-viewer-chip" title={t('cad.section.planeTitle')}>
                    <input type="checkbox" checked={section.plane} onChange={(e) => setSection((cur) => ({ ...cur, plane: e.target.checked }))} />
                    {t('cad.section.plane')}
                  </label>
                </div>
              </section>
            )}
            {normalsOpen && normalsAvailable && (
              <section>
                <h4>
                  {t('cad.normals')}
                  <button
                    type="button"
                    className="cad-tools-close"
                    aria-label={t('cad.tools.close')}
                    title={t('cad.tools.close')}
                    onClick={() => setNormalsOpen(false)}
                  >
                    ×
                  </button>
                </h4>
                <div className="cad-viewer-measure-bar" role="group" aria-label={t('cad.group.normals')}>
                <button
                  type="button"
                  className="cad-viewer-chip"
                  title={t('cad.normalsFlipTitle')}
                  disabled={normalsState.kind === 'busy' || !!closing}
                  onClick={() => void changeNormals('flip')}
                >
                  {t('cad.normalsFlip')}
                </button>
                <button
                  type="button"
                  className="cad-viewer-chip"
                  title={t('cad.normalsUnifyTitle')}
                  disabled={normalsState.kind === 'busy' || !!closing}
                  onClick={() => void changeNormals('unify')}
                >
                  {normalsState.kind === 'busy' ? t('cad.normalsBusy') : t('cad.normalsUnify')}
                </button>
                <label className="cad-viewer-chip" title={t('cad.backFacesTitle')}>
                  <input type="checkbox" checked={backFaces} onChange={(e) => setBackFaces(e.target.checked)} />
                  {t('cad.backFaces')}
                  <span className="cad-viewer-backface-swatch" style={{ background: BACK_FACE_COLOR }} aria-hidden="true" />
                </label>
                </div>
                <div className="cad-sidebar-hint">{normalsText || t('cad.normalsTitle')}</div>
              </section>
            )}
            {analysisMode !== 'normal' && (
              <section>
                <h4>
                  {t(`cad.analysis.${analysisMode}` as MessageKey)}
                  <button
                    type="button"
                    className="cad-tools-close"
                    aria-label={t('cad.tools.close')}
                    title={t('cad.tools.close')}
                    onClick={() => setAnalysisMode('normal')}
                  >
                    ×
                  </button>
                </h4>
                {panelMode && panel && (
                  <PanelCheckRow
                    settings={panel}
                    onSettings={(next) => setPanelSettings((s) => ({ ...s, [panelMode]: next }))}
                    canDiff={hasReference}
                    linePicking={linePickingOn}
                    linePoints={linePoints.length}
                    onLinePicking={(on) => {
                      setLinePicking(on);
                      if (on) {
                        setLinePoints([]);
                        setPanelSettings((s) => ({ gauge: { ...s.gauge, lineDirection: null }, stoning: { ...s.stoning, lineDirection: null } }));
                        setPivotPicking(false);
                        setZebraBasePicking(false);
                        setDatumPicking(null);
                        chooseMeasureTool(null);
                        setBoxMode('off');
                      }
                    }}
                    selectedOnly={panelSelectedOnly}
                    selectedFaces={panelSelectedOnly ? panelRegionFaces.length : panelFaces.length}
                    onSelectedOnly={(on) => {
                      setPanelSelectedOnly(on);
                      // ON にしたら、選んでいる ① の面を覚えてから選択を解除し、選択モードを「通常」に戻す
                      // （選択の色でカラーマップが隠れないように。範囲選択のままだと次のドラッグで選び直してしまう）。
                      if (on && panelFaces.length) {
                        setPanelRegion(panelFaces);
                        setSelection([]);
                        setBoxMode('off');
                        chooseMeasureTool(null);
                        leaveValueMode();
                      }
                    }}
                    needsApply={panelNeedsApply}
                    onApply={() => void applyPanel()}
                    onCancel={cancelPanel}
                    state={panelState}
                    units={data.units}
                  />
                )}
                <AnalysisSettingsRow
                  mode={analysisMode}
                  zebra={zebra}
                  onZebra={setZebra}
                  savedViews={{
                    views: savedViews,
                    current: savedViewName,
                    busy: savedViewsBusy,
                    error: savedViewsError,
                    onApply: applySavedView,
                    onSave: (name) => void saveCurrentView(name),
                    onDelete: (name) => void callViews({ op: 'delete', name })
                  }}
                  basePicking={basePickingOn}
                  onBasePicking={(on) => {
                    setZebraBasePicking(on);
                    if (on) {
                      setZebraLightDrag(false);
                      setPivotPicking(false);
                      setDatumPicking(null);
                      chooseMeasureTool(null);
                      setBoxMode('off');
                    }
                  }}
                  onResetLight={() =>
                    setZebra((z) => ({ ...z, ...defaultZebraLightPlacement(data.bbox, z.viewFixed), ...defaultZebraLightSize(data.bbox) }))
                  }
                  lightAtDefault={(() => {
                    const d = defaultZebraLightPlacement(data.bbox, zebra.viewFixed);
                    const s = defaultZebraLightSize(data.bbox);
                    return (
                      zebra.tubeLength === s.tubeLength &&
                      zebra.planeWidth === s.planeWidth &&
                      zebra.planeHeight === s.planeHeight &&
                      zebra.rotXDeg === d.rotXDeg &&
                      zebra.rotYDeg === d.rotYDeg &&
                      zebra.rotZDeg === d.rotZDeg &&
                      zebra.planeBase.every((v, i) => v === d.planeBase[i]) &&
                      zebra.planeOffset.every((v, i) => v === d.planeOffset[i])
                    );
                  })()}
                  lightDrag={lightDragOn}
                  onLightDrag={(on) => {
                    setZebraLightDrag(on);
                    if (on) {
                      // 動かす光源が見えるよう、光源の表示もオンにする。
                      setZebra((z) => (z.showLights ? z : { ...z, showLights: true }));
                      setZebraBasePicking(false);
                      setPivotPicking(false);
                      setDatumPicking(null);
                      chooseMeasureTool(null);
                      setBoxMode('off');
                    }
                  }}
                  curvatureKind={curvatureKind}
                  curvDiff={curvDiff}
                  canCurvDiff={canCurvDiff}
                  curvDiffState={curvDiffState}
                  curvSmooth={curvSmooth}
                  onCurvSmooth={(r) => {
                    setCurvSmooth(r);
                    setCurvRange(null);
                  }}
                  curvSmoothState={curvSmoothState}
                  onCurvDiff={(on) => {
                    setCurvDiff(on);
                    setCurvRange(null);
                  }}
                  onCurvatureKind={(k) => {
                    setCurvatureKind(k);
                    setCurvRange(null);
                  }}
                  range={analysisMode === 'deviation' ? effDevRange : panelMode ? effPanelRange : effCurvRange}
                  onRange={(r) => (analysisMode === 'deviation' ? setDevRange(r) : panelMode ? setPanelRange(r) : setCurvRange(r))}
                  onAutoRange={() => (analysisMode === 'deviation' ? setDevRange(null) : panelMode ? setPanelRange(null) : setCurvRange(null))}
                  linkable={analysisMode === 'deviation' || !!panelMode || curvDiffOn || curvatureKind !== 'absmax'}
                  linked={rangeLinked}
                  onLinked={setRangeLinked}
                  tolerance={panelMode ? panelThreshold : tolerance}
                  onTolerance={panelMode ? setPanelThreshold : setTolerance}
                  units={data.units}
                  outOfRange={outRange}
                  onOutOfRange={setOutRange}
                  splitCompare={split !== 'single' && paneModels.slice(0, splitGrid(split).cols * splitGrid(split).rows).some((m) => m > 0)}
                  zebraOverlay={zebraOverlayKind}
                  onZebraOverlay={setZebraOverlayKind}
                />
              </section>
            )}
            {alignOpen && hasReference && (
              <section>
                <h4>
                  {t('cad.align')}
                  <button type="button" className="cad-tools-close" aria-label={t('cad.tools.close')} title={t('cad.tools.close')} onClick={() => setAlignOpen(false)}>
                    ×
                  </button>
                </h4>
                <AlignRow
                  canAlign={canAlign && !!saveId}
                  state={alignState}
                  results={alignModels.map((i) => ({ mark: MODEL_MARKS[i + 1], info: alignInfos[i], stats: alignStatsList[i] }))}
                  targets={alignModels.map((i) => ({ model: i, mark: MODEL_MARKS[i + 1], name: comparisons[i]?.source?.path ?? '' }))}
                  target={alignTarget}
                  onTarget={setAlignTarget}
                  datums={datums}
                  selectedFaces={selectedFaceIds.length}
                  overlayVisible={compareVisible.some((v, i) => v && usable[i])}
                  onOverlayVisible={(v) => setCompareVisible(usable.map((u) => u && v))}
                  overlayOpacity={compareOpacity}
                  onOverlayOpacity={setCompareOpacity}
                  datumPicking={datumPickingOn ? datumPicking : null}
                  onPickDatum={pickDatum}
                  onPin={setPin}
                  datumMode={datumMode}
                  onDatumMode={setDatumMode}
                  bestfitSide={bestfitSide}
                  onBestfitSide={setBestfitSide}
                  padRadius={padRadius}
                  onPadRadius={setPadRadius}
                  holeEdgeFit={holeEdgeFit}
                  onHoleEdgeFit={(v) => setHoleEdgeFit(Math.min(1, Math.max(0, v)))}
                  holeEdgeSigma={holeEdgeSigma}
                  onHoleEdgeSigma={(v) => setHoleEdgeSigma(Math.max(0, v))}
                  onClearDatums={() => {
                    setDatums({});
                    setDatumPicking(null);
                  }}
                  onClearDatum={(n) =>
                    setDatums((cur) => {
                      const next = { ...cur };
                      delete next[n];
                      return next;
                    })
                  }
                  fixturesOn={fixturesOn}
                  onFixtures={setFixturesOn}
                  tolerance={tolerance}
                  onAlign={(m) => void runAlign(m)}
                  onCancel={cancelAlign}
                />
              </section>
            )}
          </aside>
        )}
      </div>
      {narrow && statusLine}
      {narrow && actions}
    </div>
  );
}
