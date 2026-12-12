/**
 * 3D ビューア（CadViewerBar）の three.js 部分。CadViewerBar から import() で遅延読み込みする
 * （three.js をチャット画面の本体バンドルに入れないため）。
 *
 * 面・エッジ・頂点はそれぞれ 1 つのジオメトリ（1 回の描画）にまとめ、ハイライトは頂点色の書き換えで行う
 * （面ごとに別のオブジェクトにすると、面の多い STL で描画回数が増えて重くなるため）。
 * 面 i の三角形は mesh の faceRanges[i]、エッジ j の線分は edges の ranges[j] の範囲に並ぶ
 * （src/cad/mesh_data.py）。描画は変化があったときだけ行う（常時のアニメーションループは回さない）。
 */
import * as THREE from 'three';
import { ArcballControls } from 'three/examples/jsm/controls/ArcballControls.js';
import { LineMaterial } from 'three/examples/jsm/lines/LineMaterial.js';
import { LineSegments2 } from 'three/examples/jsm/lines/LineSegments2.js';
import { LineSegmentsGeometry } from 'three/examples/jsm/lines/LineSegmentsGeometry.js';
import {
  datumProfileOf,
  decodeFloat32,
  decodeInt16,
  decodeUint32,
  decodeUint8,
  holeGroup,
  profileOutline2d,
  isMatrix4,
  overrideOf,
  splitGrid,
  selectionKey,
  type BoxMode,
  type CadColorOverrides,
  type CadData,
  type CadFeature,
  type CadKind,
  type CadLocalAxis,
  type CadLoopKind,
  type CadSelection,
  type CadVisibility,
  type DatumPick,
  MODEL_MARKS,
  type DatumScenePick,
  type SplitLayout
} from './cadData';
import { asVec3, onCircle, onSphere, unit, type MeasureDraw, type MeasurePick, type MeasureTool, type Vec3 } from './measure';
import type { CadCameraState } from './savedViews';
import {
  ZebraLightGuide,
  applySurfaceDisplay,
  createSurfaceMaterial,
  displayZebra,
  dragZebraLight,
  GLOSS_KEY_LIGHT_BASE_RAD,
  glossKeyLightView,
  MAX_GLOSS_LIGHT_TILT_DEG,
  normalizeGlossDiffuse,
  normalizeGlossLightDeg,
  normalizeGlossLightTiltDeg,
  updateSurfaceUniforms,
  ZebraBaseLines,
  type ZebraOverlay,
  type OutOfRangeColors,
  type SurfaceDisplay,
  zebraAxesQuaternion,
  zebraPivot,
  type ZebraHandle,
  type ZebraSettings
} from './surfaceShading';
import { patchEntry, patchValueAt, type PanelPatch } from './panelInspection';
import { GIZMO_PIXELS, GLOSS_ORBIT_SCREEN_RATIO, GlossLightGizmo, glossYToDiffuse, ZebraGizmo, type GlossHandle } from './zebraGizmo';
import {
  SectionPlaneVisual,
  type SectionHandle,
  type SectionSettings,
  sectionClipPlane,
  sectionAfterRotate,
  sectionArrowDistance,
  SECTION_LINE_COLORS,
  sectionViewDirection,
  sectionNormal,
  sectionOffsetAfterMove,
  sectionRingAngle,
  sectionSegments
} from './sectionPlane';

// 「裏面を色分け」の裏面の色（表は面の色のまま）。
const BACK_FACE_COLOR = '#8c8c8c';
/** 比較モデル（② ③ ④）を重ねて描くときの、色を決めてもらう前の色。 */
const COMPARISON_COLOR = '#e5484d';
// 一度に重ねられる比較モデルの数（② ③ ④。three.js のレイヤー 1〜3 に置く）。
const MAX_COMPARISONS = 3;

/**
 * 比較モデル 1 つ（data.comparisons の i 番目）。① と同じ仕組み（面・エッジ・頂点・穴・外周の描画・当たり判定・強調）を、
 * モデルごとの状態（ModelState。withModel で入れ替える）で動かす。group（レイヤー layer = i + 1）にまとめ、そのモデル → ① の
 * 変換 transform で動かして重ねる（① の座標は動かさない）。
 */
interface ComparisonLayer {
  layer: number;
  group: THREE.Group;
  transform: THREE.Matrix4;
  /** 頂点ごとの ① からの偏差（無ければ null）。 */
  values: Float32Array | null;
  /** 頂点ごとの曲率（曲率の表示中だけ。setComparisonCurvature）。 */
  curv: Float32Array | null;
  opacity: number;
}

/**
 * モデルごとに持つ状態（CadScene のフィールドの名前）。① の状態は CadScene のフィールドそのもので、②③④ の処理は
 * withModel でこれらを入れ替えて ① と同じメソッドを使う。
 */
const MODEL_FIELDS = [
  'data',
  'mesh',
  'meshPositions',
  'baseIndices',
  'lines',
  'edgeHighlight',
  'edgePositions',
  'points',
  'vertexPositions',
  'faceVertexRanges',
  'faceTriStarts',
  'edgeSegStarts',
  'baseFaceColors',
  'selectedKeys',
  'selectedParts',
  'hover',
  'externalHover',
  'visibility',
  'colorOverrides',
  'modelColor',
  'loops',
  'hoverHoles',
  'standardMaterial',
  'surfaceMaterial',
  'surfaceDisplay',
  'hlAttr',
  'scalarAttr',
  'scalarValues',
  'lastMeshHit'
] as const;
type ModelState = Record<(typeof MODEL_FIELDS)[number], unknown>;

/** 画面分割の 1 つの画面（ペイン）の位置と大きさ（CSS ピクセル、3D 表示の左上から）。 */
interface PaneRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface CadSceneColors {
  background: string;
  /** 非表示領域（隠したものだけを映す画面）の背景。省くと background と同じ。 */
  hiddenBackground?: string;
  face: string;
  edge: string;
  vertex: string;
  hover: string;
  selected: string;
  /** PMI（注記の図形・ラベル・引き出し線）の色。背景に対して読みやすい色（ダークは白、ライトは黒）。 */
  pmi: string;
}

export interface CadSceneCallbacks {
  onHover: (item: CadSelection | null) => void;
  onPick: (item: CadSelection) => void;
  /** 穴のモードでのクリック: その穴と同じ向き（法線の角度差がしきい値以内）の穴をまとめて選ぶ・外す。 */
  onPickGroup?: (items: CadSelection[]) => void;
  /** 範囲選択で囲んだ要素。remove は Ctrl（⌘）を押しながら囲んだとき（選択から外す）。 */
  onBoxPick: (items: CadSelection[], remove: boolean) => void;
  /** 「回転中心」でクリックした点を回転の中心にしたとき（ビューアは指定のモードを終える）。 */
  onPivotSet?: () => void;
  /** ゼブラの平面の光源の「基準点」でクリックした点（ワールド座標。ビューアは指定のモードを終える）。 */
  onZebraBasePick?: (p: [number, number, number]) => void;
  /** ゼブラの光源をドラッグで動かしたとき（setZebraLightDragging の間。動かした後の設定を、動かすたびに返す）。 */
  onZebraLightDrag?: (z: ZebraSettings) => void;
  /** 断面の平面をドラッグで動かしたとき（setSection の平面を出している間。動かした後の位置を、動かすたびに返す）。 */
  onSectionDrag?: (offset: number) => void;
  /** 断面の平面の輪をドラッグして傾けたとき（傾けた後の傾き。度）。 */
  onSectionRotate?: (next: Pick<SectionSettings, 'axis' | 'offset' | 'tiltU' | 'tiltV' | 'flip'>) => void;
  /** 曲率・偏差の表示中、マウスの下の面の上の値（面に当たらなければ null）。 */
  onScalarHover?: (value: number | null) => void;
  /** 計測のモード（setMeasureTool）でクリックした点・要素。選択はしない。 */
  onMeasurePick?: (pick: MeasurePick) => void;
  /** PMI の 3D ラベル（setPmiLabels）をクリックした。id は PMI の ID。 */
  onPmiClick?: (id: string) => void;
  /** データムを拾うモード（setDatumPicking）でクリックした点・穴。選択はしない。 */
  onDatumPick?: (pick: DatumScenePick) => void;
  /** 偏差の表示中、マウスの下の比較モデル（1〜3 = ② ③ ④）とその点の偏差（当たらなければ null）。 */
  onComparisonHover?: (hit: { model: number; value: number } | null) => void;
  /** 値の吹き出し（setValuePicking）の数が変わった（クリックで足した・吹き出しのクリックで消した・clearValueLabels）。 */
  onValueLabelsChange?: (count: number) => void;
}

/** カラーマップの上でクリックした点（そのモデルの三角形の頂点と重心座標。値と位置は描くたびに今のものから求める）。 */
interface ProbePoint {
  model: number;
  a: number;
  b: number;
  c: number;
  w: THREE.Vector3;
  /** 三角形の番号（① の上掛けの値を読むとき）。 */
  tri?: number;
}

/** 吹き出し 1 つの HTML（画面ごと、または 1 画面に重ねたときの 1 つ）。 */
interface ProbeView {
  el: HTMLDivElement;
  line: SVGLineElement;
  dot: SVGCircleElement;
  text: string;
}

/**
 * 値の吹き出し（クリック 1 回ぶん）。points[0] がクリックした点。linked（全モデルの値）なら同じ場所のほかのモデルの点も
 * 持つ。どう出すかは描くたびに今の画面の分け方で決める（1 画面に重ねているときは見えているモデルの値を 1 つの吹き出しに
 * 並べ、分けているときは点を持つモデルを映す画面ごとにそのモデルの値の吹き出しを出す）。views はその吹き出しの HTML。
 */
interface ValueProbe {
  points: ProbePoint[];
  /** 範囲の最大値の吹き出し（setValueRegion で枠を描いたとき）なら、枠に入った各モデルの頂点。points は空。 */
  regions?: ProbeRegion[];
  linked: boolean;
  views: Map<string, ProbeView>;
}

/** 範囲の最大値の吹き出しの、1 つのモデルの枠に入った頂点（値と位置は描くたびに今のものから求める）。 */
interface ProbeRegion {
  model: number;
  verts: Uint32Array;
}

/** 範囲の中の、＋側のいちばん大きい値と −側のいちばん小さい（絶対値の大きい）値の頂点。無い側は null。 */
interface RegionExtremes {
  pos: { v: number; vert: number } | null;
  neg: { v: number; vert: number } | null;
}

// 値の吹き出しの、指す点から文字の左下までのずれ（ピクセル）と、重なるときに上へずらす回数。
const VALUE_LEADER_PIXELS = 18;
const VALUE_LAYOUT_TRIES = 8;

/** 位置合わせのデータムの印（setDatumOverlay）。穴はピンの円も描く。 */
export interface DatumMark {
  name: string;
  datum: DatumPick;
  /** 位置合わせで拘束できなかった比較モデル（1〜3 = ② ③ ④）。そのモデルの画面ではピン・クランプを赤で描く。 */
  failed?: number[];
}

/** データムの印の出し方。fixtures: ピン・クランプを形で描くか。padRadius: クランプの当て面の半径（0 以下なら形の対角線の 1/50）。 */
export interface DatumOverlayOptions {
  fixtures?: boolean;
  padRadius?: number;
}

/** PMI の 3D ラベル（寸法・幾何公差・データム）。targets はそれが指す要素。 */
export interface PmiLabel {
  id: string;
  kind: 'dimension' | 'tolerance' | 'datum';
  text: string;
  targets: CadSelection[];
  /** 注釈の図形（文字・引き出し線）の線分の両端の座標 [x1, y1, z1, x2, y2, z2, ...]。ファイルに図形があるときだけ。 */
  graphic?: number[];
  /** 数値を持たない、図形だけの PMI。文字は graphic で描くので、HTML のラベルは出さない。 */
  graphicOnly?: boolean;
}

interface PmiLabelView extends PmiLabel {
  el: HTMLDivElement;
  line: SVGLineElement;
  anchor: THREE.Vector3;
  /** 指す点から文字までの長さ（画面上のピクセル）。 */
  reach: number;
  /** ラベルの大きさ（CSS ピクセル。初めて並べるときに測る）。 */
  w?: number;
  h?: number;
}

// PMI のラベルの引き出し線の長さ（ピクセル）。ほかのラベルに重なるときは PMI_LEADER_STEP_PIXELS ずつ
// 伸ばし、それでも重なれば横へずらす（PMI_LAYOUT_TRIES 通りまで試す）。
const PMI_LEADER_PIXELS = 36;
// 座標の計測の文字を点から離す距離（画面のピクセル。右へも上へもこの分）。
const MEASURE_LEADER_PIXELS = 28;
const PMI_LEADER_STEP_PIXELS = 18;
const PMI_LAYOUT_TRIES = 24;
const PMI_LABEL_GAP = 3;
// PMI の図形（ファイルに線分で書かれた文字・引き出し線）の線の幅（ピクセル）。
const PMI_GRAPHIC_LINE_WIDTH = 1.5;

// 開いた形の面の中の穴・外周の縁の色（そのモードのとき。選択・ホバーはそれぞれの色）と線の幅（ピクセル）。
const LOOP_COLORS: Record<CadLoopKind, string> = { hole: '#d6409f', outer: '#b08800' };
const HOLE_LINE_WIDTH = 2;
const LOOP_KINDS: CadLoopKind[] = ['hole', 'outer'];

interface LoopLayer {
  positions: Float32Array;
  ranges: [number, number][];
  lines: LineSegments2;
  highlight: LineSegments2;
}
// ローカル座標系の軸のラベル（ワールドの X・Y・Z と見分ける）。
const LOCAL_AXIS_LABELS = ["X'", "Y'", "Z'"];

// 計測の線・印の色（選択のオレンジ・ホバーの水色と見分けられる紫）。
const MEASURE_COLOR = '#8e4ec6';
const MEASURE_LINE_WIDTH = 2;
// 位置合わせのデータムの印・ピンの円の色と、円の分割数。
const DATUM_COLOR = '#0b7285';
const DATUM_CIRCLE_SEGMENTS = 48;
// ピン・クランプの形の色（拘束できたもの・まだ合わせていないもの / 拘束できなかったもの）。
const FIXTURE_COLOR = '#0b7285';
const FIXTURE_FAILED_COLOR = '#e03131';
// 1 画面で表示しているときのピン・クランプのレイヤー（モデルのレイヤー 0〜3 と別。画面分割ではモデルごとの組を出す）。
const FIXTURE_SUMMARY_LAYER = 7;
// クランプの当て面の半径の既定（形の対角線に対する割合。src/cad/align.py の PAD_RADIUS_RATIO と同じ）。
const FIXTURE_PAD_RATIO = 1 / 50;
const fmtLabel = (v: number): string => String(Number(v.toFixed(3)));

/** 視点。'xy+' は XY 平面を +Z 側から見る（X が右・Y が上）。'-' は裏側から見る（上の向きは同じ）。 */
export type ViewName = 'iso' | 'xy+' | 'yz+' | 'zx+' | 'xy-' | 'yz-' | 'zx-';

// 視点ごとの、中心からカメラへの向きと画面の上の向き。平面の 1 つめの軸が右、2 つめの軸が上になる。
const VIEW_DIRS: Record<ViewName, { dir: [number, number, number]; up: [number, number, number] }> = {
  iso: { dir: [1, -1, 0.8], up: [0, 0, 1] },
  'xy+': { dir: [0, 0, 1], up: [0, 1, 0] },
  'xy-': { dir: [0, 0, -1], up: [0, 1, 0] },
  'yz+': { dir: [1, 0, 0], up: [0, 0, 1] },
  'yz-': { dir: [-1, 0, 0], up: [0, 0, 1] },
  'zx+': { dir: [0, 1, 0], up: [1, 0, 0] },
  'zx-': { dir: [0, -1, 0], up: [1, 0, 0] }
};

// 当たり判定の許容（画面上のピクセル）。
const PICK_PIXELS_LINE = 6;
const PICK_PIXELS_POINT = 9;
// クリックとドラッグ（回転）を分けるしきい値（ピクセル）。
const CLICK_MOVE_PIXELS = 4;
/** 視点を動かしている間に解像度を下げる三角形の数（表示しているモデルの合計。解析の表示ではこの半分から）。 */
const INTERACTIVE_TRIANGLES = 1_500_000;
/** 視点が止まってから元の解像度に戻すまでの時間（ミリ秒）。 */
const INTERACTION_REST_MS = 200;
/** マウスを乗せたときの当たり判定がこれより遅ければ（ミリ秒）、マウスが止まってから HOVER_REST_MS 後に判定する。 */
const SLOW_HOVER_MS = 30;
const HOVER_REST_MS = 80;
/** 色の配列のうち GPU へ送り直す範囲の数の上限（超えたら 1 つにまとめる）。 */
const MAX_UPDATE_RANGES = 64;
// 選択・ホバー中のエッジを重ねて描く太線の幅（ピクセル。WebGL の通常の線は 1px 固定のため）。
const HIGHLIGHT_LINE_WIDTH = 3.5;
// 視点を合わせるとき、形がちょうど画面に収まる距離に掛ける余白。
const FIT_MARGIN = 1.12;
// 要素へ寄せるとき（fitItems）の拡大の上限の目安（全体表示の 1/ITEM_FIT_MIN_RATIO 倍まで寄れる）。
const ITEM_FIT_MIN_RATIO = 0.002;
// 平行投影のカメラを回転の中心から離す距離（モデルの半径の倍数）。見え方には影響せず、奥行きの切れ目にだけ効く。
const CAMERA_DISTANCE = 10;

type Range = [number, number];

const AXIS_LABELS = ['X', 'Y', 'Z'];
const AXIS_COLORS = ['#e5484d', '#30a46c', '#3e63dd'];

/** 軸のラベル（文字を描いたスプライト）。sizeAttenuation が false なら距離によらず画面上で同じ大きさ。 */
function axisLabel(text: string, color: string, sizeAttenuation: boolean): THREE.Sprite | null {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 64;
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;
  ctx.fillStyle = color;
  ctx.font = 'bold 44px sans-serif';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(text, 32, 34);
  return new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(canvas), depthTest: false, sizeAttenuation }));
}

export class CadScene {
  private readonly container: HTMLElement;
  // ① のデータ（②③④ の処理中は withModel でそのモデルのデータに入れ替わる）。
  private data: CadData;
  private readonly callbacks: CadSceneCallbacks;
  private colors: CadSceneColors;
  // 「裏面を色分け」の uniform（どのモデルのふつうの表示の材質も同じものを見る）。
  private readonly backFace = { on: { value: 0 }, color: { value: new THREE.Color(BACK_FACE_COLOR) } };
  private readonly renderer: THREE.WebGLRenderer;
  private readonly scene = new THREE.Scene();
  // 左下に出す XYZ 軸（本体のカメラの向きに合わせて回す）。
  private readonly gizmoScene = new THREE.Scene();
  private readonly gizmoCamera = new THREE.OrthographicCamera(-1.6, 1.6, 1.6, -1.6, 0.1, 10);
  // 平行投影（CAD と同じく、奥のものも同じ大きさに見える）。拡大縮小は camera.zoom で行う。
  private readonly camera: THREE.OrthographicCamera;
  private readonly controls: ArcballControls;
  private readonly raycaster = new THREE.Raycaster();
  private readonly resizeObserver: ResizeObserver;
  private readonly center = new THREE.Vector3();
  private readonly radius: number;

  private mesh: THREE.Mesh | null = null;
  private meshPositions: Float32Array | null = null;
  // 元の三角形の番号。部品を隠すときは、その面の三角形を潰した（面積 0 の）番号に置き換える。
  private baseIndices: Uint32Array | null = null;
  private lines: THREE.LineSegments | null = null;
  private edgeHighlight: LineSegments2 | null = null;
  private edgePositions: Float32Array | null = null;
  private points: THREE.Points | null = null;
  private vertexPositions: Float32Array | null = null;
  private faceVertexRanges: Range[] = [];
  private faceTriStarts: number[] = [];
  private edgeSegStarts: number[] = [];
  private baseFaceColors: Float32Array | null = null;

  private mode: CadKind = 'face';
  // 今の選択を引くための集合（"種類:ID"）と、選んだ部品の ID。setSelection で作り直す。
  private selectedKeys: Set<string> = new Set();
  private selectedParts: Set<number> = new Set();
  private hover: CadSelection | null = null;
  // サイドバー（部品のツリー）でマウスを乗せている要素。
  private externalHover: CadSelection | null = null;
  private visibility: CadVisibility = { face: true, edge: true, vertex: true, hiddenParts: new Set() };
  private colorOverrides: CadColorOverrides = { faces: new Map(), parts: new Map() };
  private modelColor: string | null = null;
  private boxMode: BoxMode = 'off';
  // true の間、① の面の範囲選択は枠の中の三角形だけを選ぶ（位置合わせの部分ベストフィット。setMeshBoxSelect）。
  private meshBoxSelect = false;
  // 面の一部だけを選んだもの（① だけ）の三角形を重ねて強調する上掛け。setSelection で作り直す。
  private partialOverlay: THREE.Mesh | null = null;
  private partialTris: number[] = [];
  private readonly boxEl: HTMLDivElement;
  private downAt: { x: number; y: number } | null = null;
  private boxing = false;
  private renderQueued = false;
  // true の間は、クリックした点を回転の中心にする（選択はしない）。
  private pivotPicking = false;
  private zebraBasePicking = false;
  /** true の間、ゼブラの光源を動かすギズモを出す（setZebraLightDragging）。 */
  private zebraLightDragging = false;
  private zebraGizmo: ZebraGizmo | null = null;
  // 艶のキーライトの光源と軌跡（艶がオンで、「光源を表示」か「ドラッグで調整」のとき）。
  private glossGizmo: GlossLightGizmo | null = null;
  // 艶の光源の玉をドラッグしている間の状態。
  private glossDrag: { pointerId: number; start: ZebraSettings; handle: GlossHandle } | null = null;
  /** ギズモのつまみをドラッグしている最中の、押した位置・始めたときの設定・つまみ・つかんだ点・中心・1 ピクセルのワールドでの長さ。 */
  // 断面（setSection）。平面はワールドの座標で、残す側が正（three.js のクリップ面）。
  private section: SectionSettings | null = null;
  private sectionPlane: THREE.Plane | null = null;
  // 材質の clippingPlanes に入れる並び（同じ物を使い続け、描くたびに入れ直さない）。
  private sectionPlanes: THREE.Plane[] | null = null;
  // クリップ面を当て直す（断面を消したとき・材質を入れ替えたとき）。
  private sectionClipDirty = false;
  private sectionVisual: SectionPlaneVisual | null = null;
  // モデルごとの切り口の線（① はシーン、②③④ はそのモデルの group に置く）。
  private sectionLines: (THREE.LineSegments | null)[] = [];
  private sectionLineMaterials: THREE.LineBasicMaterial[] = [];
  private sectionDrag: {
    pointerId: number;
    x: number;
    y: number;
    start: SectionSettings;
    grab: THREE.Vector3;
    worldPerPixel: number;
    handle: SectionHandle;
    /** つかんだときの光線と、輪の軸・中心（輪を回す角度を求める。回している間も、つかんだときの向きで求める）。 */
    ray: THREE.Ray;
    ringAxis: THREE.Vector3 | null;
    ringCenter: THREE.Vector3 | null;
  } | null = null;
  /** マウスを乗せている断面の平面のつかめる所（板・輪）。 */
  private sectionHover: SectionHandle | null = null;
  private lightDrag: {
    pointerId: number;
    x: number;
    y: number;
    start: ZebraSettings;
    handle: ZebraHandle;
    grab: THREE.Vector3;
    pivot: THREE.Vector3;
    worldPerPixel: number;
  } | null = null;
  // 指定した回転の中心の印（形の中心に戻したら隠す）。
  private pivotMarker: THREE.Points | null = null;
  // 「回転中心」（または Shift + 中ボタンのクリック）で指定した点。外す（clearPivot）まで、移動・拡大縮小・視点の切り替え・
  // 全体表示をしても回転の中心として残す。
  private fixedPivot: THREE.Vector3 | null = null;
  // 空間の原点 (0, 0, 0) に描く XYZ 軸（X 赤・Y 緑・Z 青、ラベル付き）。
  private originAxes: THREE.Group | null = null;
  private originAxesLine: LineSegments2 | null = null;
  // 開いた形の面の中の穴・外周の縁（穴 i の線分は holes.ranges[i]、外周は outers.ranges[i]）。
  // そのモードではすべて、ほかのモードでは選んだものだけ描く。
  private loops: Partial<Record<CadLoopKind, LoopLayer>> = {};
  // 穴にマウスを乗せたとき、同じ向きとしてまとめる法線の角度差（度）と、今まとめて浮かせている穴。
  private holeAngle = 3;
  // 穴をまとめるときの穴サイズ誤差（モデルの単位。null で使わない）。
  private holeSizeTol: number | null = null;
  private hoverHoles: Set<number> = new Set();
  // ローカル座標系（null ならワールド）。視点のボタン・左下の軸がこの向きになる。
  private localAxis: CadLocalAxis | null = null;
  private localAxes: THREE.Group | null = null;
  private localAxesLine: LineSegments2 | null = null;
  // 左下の XYZ 軸（ローカル座標系のときはその向きに回す）。
  private readonly gizmoAxes = new THREE.Group();
  // 前の版からの変化（緑 = 増えた部分、赤 = 削った部分）。選択・当たり判定の対象にはしない。
  private diffOverlay: THREE.Group | null = null;
  // 計測のモード（null なら計測しない）。クリックは選択でなく onMeasurePick になる。
  private measureTool: MeasureTool | null = null;
  // 今の計測で、これまでに拾った点の数（点とエッジの法線距離は、1 つめが点、2 つめがエッジ）。
  private measureStep = 0;
  // 計測の線（寸法線・半径・円）と点の印。選択・当たり判定の対象にはしない。
  private measureLines: LineSegments2 | null = null;
  private measurePoints: THREE.Points | null = null;
  // 計測でマウスを乗せている点（クリックすると拾う点）の印。
  private measureHoverMarker: THREE.Points | null = null;
  // 計測の値の文字（HTML。画面上で同じ大きさ・くっきり出すため、描くたびに位置を合わせる）。
  private readonly labelLayer: HTMLDivElement;
  private measureLabels: { el: HTMLDivElement; at: THREE.Vector3; text: string; color?: string; leader?: SVGLineElement }[] = [];
  // 計測の文字の引き出し線（座標など、点から離して文字を置くもの）。
  private readonly measureSvg: SVGSVGElement;
  // 位置合わせのデータムを拾うモード（null なら拾わない）。クリックは選択でなく onDatumPick になる。
  private datumPicking: 'point' | 'hole' | null = null;
  // データムの印（点・ピンの円）。文字は measureLabels と同じ層に datumLabels として出す。
  private datumLines: LineSegments2 | null = null;
  private datumPoints: THREE.Points | null = null;
  private datumLabels: { el: HTMLDivElement; at: THREE.Vector3; text: string; color?: string; leader?: SVGLineElement }[] = [];
  // ピン・クランプの形。[0〜3] はモデルのレイヤーごと（画面分割でその画面のモデルの結果の色）、[4] は 1 画面のとき
  // （どれかの比較モデルで拘束できなければ赤）。
  private fixtureGroups: THREE.Group[] = [];
  // PMI（寸法・幾何公差・データム）の 3D ラベル。指す要素の上の点（anchor）から引き出し線を引き、少し離して文字を出す。
  private readonly pmiLayer: HTMLDivElement;
  private readonly pmiSvg: SVGSVGElement;
  private pmiLabels: PmiLabelView[] = [];
  private pmiInput: PmiLabel[] = [];
  // PMI の図形（文字・引き出し線の線分）。形に隠れないよう手前に重ねる。
  private pmiGraphic: LineSegments2 | null = null;
  // 表面の解析表示（ゼブラ・曲率・偏差。surfaceShading.ts）。normal のときはふつうの材質で描く。
  private standardMaterial: THREE.Material | null = null;
  private surfaceMaterial: THREE.ShaderMaterial | null = null;
  private surfaceDisplay: SurfaceDisplay = { mode: 'normal' };
  // ゼブラの照明の形（showLights のときだけ見せる）。解析表示の材質と uniform を共有する。
  private lightGuide: ZebraLightGuide | null = null;
  // 頂点ごとの強調（0 = なし、1 = ホバー、2 = 選択）とスカラー（曲率・偏差）。解析表示の材質が読む。
  private hlAttr: THREE.BufferAttribute | null = null;
  private scalarAttr: THREE.BufferAttribute | null = null;
  private scalarValues: Float32Array | null = null;
  // 3 点ゲージ・砥石の値を映す上掛け（CAD の大きな三角形を割ったもの。① の mesh の子として重ねて描く。① だけなので
  // MODEL_FIELDS には入れず、使う所では active === 0 を確かめる）。上掛けの頂点は、値の吹き出しの範囲では
  // ① の頂点の数 + 上掛けの頂点の番号で表す。
  private patch: PanelPatch | null = null;
  private patchMesh: THREE.Mesh | null = null;
  private patchHlVersion = -1;
  // 比較モデル ② ③ ④（data.comparisons の i 番目。読めなかったものは null）。座標はそのモデルのまま、そのモデル → ① の
  // 変換で動かして重ねる（① の座標は動かさない）。レイヤー i + 1 に置き、画面分割ではそのモデルを映す画面だけに描く。
  private comparisons: (ComparisonLayer | null)[] = [];
  // 比較モデルを偏差の色で描く範囲・公差（null ならそれぞれの色の半透明で描く）。
  private deviationDisplay: {
    min: number;
    max: number;
    tolerance: number;
    outOfRange?: OutOfRangeColors | null;
    zebraOverlay?: ZebraOverlay | null;
  } | null = null;
  // ゼブラの投影を固定したときのカメラの姿勢（固定していなければ null）。縞の反射と視点に固定した照明はこの姿勢で計算する。
  private zebraFrozenQ: THREE.Quaternion | null = null;
  // 画面分割で ② ③ ④ の画面に重ねる ① の縞の境界線（使うときに作る）。
  private baseLines: ZebraBaseLines | null = null;
  // 画面分割で ② ③ ④ の画面に ① のエッジを重ねるか（setVisibility の baseEdges）と、そのときに ① の面の奥行きだけを書く物（使うときに作る）。
  private baseEdgesOnPanes = false;
  private baseEdgeDepth: { scene: THREE.Scene; mesh: THREE.Mesh } | null = null;
  // 画面分割（single は分けない）と、画面ごとに映すモデル（0 = ①、1〜3 = ② ③ ④）。
  private split: SplitLayout = 'single';
  private paneModels: number[] = [0];
  // ポインタを押した・乗せている画面（ArcballControls の回転・移動・拡大縮小の計算に使う）。
  private activePane = 0;
  // モデルごとの状態（0 = ①、1〜3 = ②③④）と、今フィールドに入っているモデル（withModel）。
  private models: ModelState[] = [];
  private active = 0;
  // マウスを乗せている要素があるモデル（0 = ①）。
  private hoverModel = 0;
  // 最後に計測でクリックした画面（計測の文字をその画面に重ねる。null なら ① を映す最初の画面）。
  private measurePane: number | null = null;
  // 最後に当たった面の三角形（マウスの下の値を出すため）。
  private lastMeshHit: THREE.Intersection | null = null;
  // カラーマップ（曲率・偏差）の上をクリックした点の値の吹き出し（setValuePicking で拾う。値は描くたびに今の値から読み直す）。
  private valuePicking = false;
  private valueProbes: ValueProbe[] = [];
  private valueLinked = false;
  // オンなら、値の吹き出しを出している間の左ドラッグは、枠の中の最大値の吹き出しになる（setValueRegion）。
  private valueRegion = false;
  private valueRegionLabels = { pos: 'max (+)', neg: 'max (−)' };
  private valueFormat: (model: number, value: number, marked: boolean) => string = (_m, v) => fmtLabel(v);
  private readonly valueLayer: HTMLDivElement;
  private readonly valueSvg: SVGSVGElement;

  constructor(container: HTMLElement, data: CadData, callbacks: CadSceneCallbacks, colors: CadSceneColors) {
    this.container = container;
    this.data = data;
    this.callbacks = callbacks;
    this.colors = colors;

    this.renderer = new THREE.WebGLRenderer({ antialias: true });
    this.renderer.setPixelRatio(window.devicePixelRatio || 1);
    this.renderer.domElement.className = 'cad-viewer-canvas';
    container.appendChild(this.renderer.domElement);
    this.boxEl = document.createElement('div');
    this.boxEl.className = 'cad-viewer-box';
    this.boxEl.hidden = true;
    container.appendChild(this.boxEl);
    this.pmiLayer = document.createElement('div');
    this.pmiLayer.className = 'cad-viewer-pmi-labels';
    this.pmiSvg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    this.pmiSvg.setAttribute('class', 'cad-viewer-pmi-leaders');
    this.pmiLayer.appendChild(this.pmiSvg);
    container.appendChild(this.pmiLayer);
    this.labelLayer = document.createElement('div');
    this.labelLayer.className = 'cad-viewer-measure-labels';
    this.measureSvg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    this.measureSvg.setAttribute('class', 'cad-viewer-measure-leaders');
    this.labelLayer.appendChild(this.measureSvg);
    container.appendChild(this.labelLayer);
    this.valueLayer = document.createElement('div');
    this.valueLayer.className = 'cad-viewer-value-labels';
    this.valueSvg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    this.valueSvg.setAttribute('class', 'cad-viewer-value-leaders');
    this.valueLayer.appendChild(this.valueSvg);
    container.appendChild(this.valueLayer);

    const min = new THREE.Vector3(...data.bbox.min);
    const max = new THREE.Vector3(...data.bbox.max);
    this.center.addVectors(min, max).multiplyScalar(0.5);
    this.radius = Math.max(max.distanceTo(min) / 2, 1e-6);

    // zoom = 1 のとき画面の縦の半分が radius。カメラは回転の中心から CAMERA_DISTANCE * radius 離して置き、
    // 形（中心から radius 以内）が near〜far に必ず入るようにする。
    const h = this.radius;
    this.camera = new THREE.OrthographicCamera(-h, h, h, -h, 0, this.radius * CAMERA_DISTANCE * 2);
    this.scene.add(this.camera);
    // 照明はどの画面（レイヤー）のモデルも照らす。
    const hemi = new THREE.HemisphereLight(0xffffff, 0x8a8a96, 1.6);
    hemi.layers.enableAll();
    this.scene.add(hemi);
    const light = new THREE.DirectionalLight(0xffffff, 1.4);
    light.position.set(1, 1.5, 2);
    light.layers.enableAll();
    this.camera.add(light);
    this.camera.layers.enableAll();

    this.buildMesh();
    this.buildLines();
    this.buildPoints();
    this.buildHoles();
    this.buildPivotMarker();
    this.buildOriginAxes();
    this.buildDiffOverlay();
    this.buildComparisons();
    this.buildMeasureOverlay();
    // 原点の軸と回転中心の印は、どの画面にも出す。
    this.originAxes?.traverse((o) => o.layers.enableAll());
    this.pivotMarker?.layers.enableAll();
    this.addAxes();

    // ArcballControls: 画面を基準に回す（縦ドラッグは常に画面の横軸まわりの回転になる）。CAD ソフトに近い操作感。
    // OrbitControls は上の向きを軸にした方位角・仰角で回すため、真上へのドラッグでも横に回ったり、真上・真下付近で詰まったりした。
    // scene を渡さないので回転の目安の円（ギズモ）は描かれない。
    this.controls = new ArcballControls(this.camera, this.renderer.domElement);
    // ダブルクリックでの注目点の移動は、クリックでの選択と重なるので使わない。
    this.controls.enableFocus = false;
    // 速く離したときに回り続ける動き（慣性）を付けない。
    this.controls.enableAnimations = false;
    // ホイールの拡大縮小はカーソルの位置に向かって行う。
    this.controls.cursorZoom = true;
    // Shift + ホイール・中ボタンの画角変更（めまい効果）は使わない。
    this.controls.unsetMouseAction('WHEEL', 'SHIFT');
    this.controls.unsetMouseAction(1, 'SHIFT');
    // CQ-Editor に近い操作: 左ドラッグで回転・中ボタンのドラッグで移動・ホイールで拡大縮小（Ctrl + 左ドラッグの移動も残す）。
    // 右ボタンには何も割り当てない（右ボタンの操作は、離した所がビューアの外だとブラウザのメニューが出ることがあるため）。
    // Shift + 中ボタンのクリックは回転の中心の指定（handlePivotShortcut。ArcballControls へは渡さない）。
    this.controls.unsetMouseAction(2);
    this.controls.unsetMouseAction(1);
    this.controls.setMouseAction('PAN', 1);
    this.controls.addEventListener('change', () => {
      this.noteInteraction();
      this.requestRender();
    });
    // ArcballControls は右ドラッグの移動・カーソル位置への拡大縮小で、カメラと一緒に回転の中心（内部のギズモ）も
    // 動かす。指定した回転中心があれば、操作が終わるたびにその点へ戻す（戻さないと移動で中心が外れる）。
    this.controls.addEventListener('end', () => this.restoreFixedPivot());
    // 画面分割のときは、ポインタを押した画面の中での位置で回転・移動・拡大縮小を計算させる（ArcballControls は canvas 全体を
    // 1 つの画面とみなすので、そのままでは分けた画面の大きさと合わず、移動の量やカーソルへの拡大がずれる）。
    const arc = this.controls as unknown as { getCursorNDC: (x: number, y: number, canvas: HTMLElement) => THREE.Vector2 };
    arc.getCursorNDC = (x: number, y: number, canvas: HTMLElement) => {
      const rect = canvas.getBoundingClientRect();
      const p = this.paneRects()[this.activePane] ?? { x: 0, y: 0, w: rect.width, h: rect.height };
      return new THREE.Vector2(((x - rect.left - p.x) / Math.max(p.w, 1)) * 2 - 1, ((rect.top + p.y + p.h - y) / Math.max(p.h, 1)) * 2 - 1);
    };
    // ArcballControls より先に、押した・乗せた画面を覚える（container の捕捉段階で受ける）。
    container.addEventListener('pointerdown', this.trackPane, true);
    container.addEventListener('wheel', this.trackPane, true);
    container.addEventListener('pointermove', this.trackPaneHover, true);
    // Shift + 中ボタンのクリックで回転の中心を指定する（押した画面を覚えた後に受ける）。
    container.addEventListener('pointerdown', this.handlePivotShortcut, true);
    // ゼブラの光源のギズモのつまみを押したときは捕捉段階で受け、ArcballControls・選択へは渡さない（視点が回らないように）。
    container.addEventListener('pointerdown', this.handleLightDragDown, true);
    container.addEventListener('pointermove', this.handleLightDragMove, true);
    container.addEventListener('pointerup', this.handleLightDragEnd, true);
    container.addEventListener('pointercancel', this.handleLightDragEnd, true);
    // 断面の平面をつかんだときも同じく捕捉段階で受ける。
    container.addEventListener('pointerdown', this.handleSectionDragDown, true);
    container.addEventListener('pointermove', this.handleSectionDragMove, true);
    container.addEventListener('pointerup', this.handleSectionDragEnd, true);
    container.addEventListener('pointercancel', this.handleSectionDragEnd, true);
    // 断面で切り取った側にある当たりは捨てる（描いていない所を選ばない）。光線の当たりの点は今のモデルの座標
    // （②③④ は withPick でそのモデルの座標で当てる）。
    const intersectObject = this.raycaster.intersectObject.bind(this.raycaster);
    this.raycaster.intersectObject = ((object: THREE.Object3D, recursive?: boolean, out?: THREE.Intersection[]) => {
      const hits = intersectObject(object, recursive, out);
      const plane = this.sectionPlaneLocal();
      return plane ? hits.filter((h) => plane.distanceToPoint(h.point) >= 0) : hits;
    }) as typeof this.raycaster.intersectObject;
    this.resize();
    this.setView('iso');

    const el = this.renderer.domElement;
    el.addEventListener('pointerdown', this.handlePointerDown);
    el.addEventListener('pointerup', this.handlePointerUp);
    el.addEventListener('pointermove', this.handlePointerMove);
    el.addEventListener('pointerleave', this.handlePointerLeave);
    // 中ボタンを押したときのブラウザの自動スクロールと、右クリックのメニューを出さない（どちらもビューアでは使わない）。
    el.addEventListener('mousedown', this.preventMiddleDefault);
    el.addEventListener('contextmenu', this.preventContextMenu);

    this.resizeObserver = new ResizeObserver(() => this.resize());
    this.resizeObserver.observe(container);
    this.applyTheme(colors);
    this.resize();
  }

  // ---------------------------------------------------------------------------
  // 組み立て
  // ---------------------------------------------------------------------------

  private buildMesh(): void {
    const positions = decodeFloat32(this.data.mesh.positions);
    const indices = decodeUint32(this.data.mesh.indices);
    if (!indices.length) return;
    this.meshPositions = positions;
    this.baseIndices = indices;
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    geometry.setIndex(new THREE.BufferAttribute(indices.slice(), 1));
    geometry.computeVertexNormals();

    // 面ごとの頂点の範囲（面の頂点は連続して並ぶ。src/cad/export_mesh.py・mesh_data.py）。
    this.faceTriStarts = this.data.mesh.faceRanges.map(([s]) => s);
    this.faceVertexRanges = this.data.mesh.faceRanges.map(([s, c]) => {
      if (c === 0) return [0, 0];
      let lo = Infinity;
      let hi = -Infinity;
      for (let k = s * 3; k < (s + c) * 3; k++) {
        const v = indices[k];
        if (v < lo) lo = v;
        if (v > hi) hi = v;
      }
      return [lo, hi + 1];
    });

    const vertexCount = positions.length / 3;
    const colors = new Float32Array(vertexCount * 3);
    const fileColors = decodeUint8(this.data.mesh.colors);
    if (fileColors) {
      for (let i = 0; i < colors.length; i++) colors[i] = srgbToLinear(fileColors[i] / 255);
      this.baseFaceColors = colors.slice();
    }
    geometry.setAttribute('color', new THREE.BufferAttribute(colors, 3));

    const material = new THREE.MeshStandardMaterial({
      vertexColors: true,
      roughness: 0.55,
      metalness: 0.05,
      side: THREE.DoubleSide,
      // エッジの線が面に埋もれないよう、面を少し奥へずらす。
      polygonOffset: true,
      polygonOffsetFactor: 1,
      polygonOffsetUnits: 1,
    });
    // 「裏面を色分け」: 三角形の裏側（法線と反対の側）から見える所を裏面の色にする（法線の向きを確かめる）。
    const backFace = this.backFace;
    material.onBeforeCompile = (shader) => {
      shader.uniforms.uBackTint = backFace.on;
      shader.uniforms.uBackColor = backFace.color;
      shader.fragmentShader = shader.fragmentShader
        .replace('void main() {', 'uniform float uBackTint;\nuniform vec3 uBackColor;\nvoid main() {')
        .replace(
          '#include <color_fragment>',
          '#include <color_fragment>\n  if (uBackTint > 0.5 && !gl_FrontFacing) diffuseColor.rgb = uBackColor;'
        );
    };
    this.mesh = new THREE.Mesh(geometry, material);
    this.standardMaterial = material;
    this.scene.add(this.mesh);

    // 解析表示（ゼブラ・曲率・偏差）用。法線は src/cad/analysis.py の正確な値（無ければ三角形から求めた法線）。
    const exact = decodeInt16(this.data.analysis?.normals);
    if (exact.length === positions.length) geometry.setAttribute('aNormal', new THREE.BufferAttribute(exact, 3, true));
    else geometry.setAttribute('aNormal', geometry.getAttribute('normal'));
    this.hlAttr = new THREE.BufferAttribute(new Float32Array(vertexCount), 1);
    geometry.setAttribute('hl', this.hlAttr);
    this.scalarAttr = new THREE.BufferAttribute(new Float32Array(vertexCount), 1);
    geometry.setAttribute('aScalar', this.scalarAttr);
  }

  /** 今のモデルの状態（MODEL_FIELDS の値）。 */
  private saveModel(): ModelState {
    const self = this as unknown as Record<string, unknown>;
    return Object.fromEntries(MODEL_FIELDS.map((k) => [k, self[k]])) as ModelState;
  }

  private loadModel(state: ModelState): void {
    const self = this as unknown as Record<string, unknown>;
    for (const k of MODEL_FIELDS) self[k] = state[k];
  }

  /** モデル k（0 = ①、1〜3 = ②③④）の状態をフィールドに入れて fn を呼び、元に戻す。 */
  private withModel<T>(k: number, fn: () => T): T {
    if (k === this.active) return fn();
    const prev = this.active;
    this.models[prev] = this.saveModel();
    this.loadModel(this.models[k]);
    this.active = k;
    try {
      return fn();
    } finally {
      this.models[k] = this.saveModel();
      this.loadModel(this.models[prev]);
      this.active = prev;
    }
  }

  /** モデル k の状態（フィールドに入っていればフィールドの値）。 */
  private stateOfModel(k: number): ModelState | undefined {
    return k === this.active ? this.saveModel() : this.models[k];
  }

  /**
   * モデル k の当たり判定を、そのモデルの座標で行う（②③④ は group の変換を外し、カメラをそのモデルの座標に置き直す。
   * 戻る点もそのモデルの座標なので、呼ぶ側で toBase で ① の座標にする）。
   */
  private withPick<T>(k: number, fn: () => T): T {
    const l = k > 0 ? this.comparisons[k - 1] : null;
    if (!l) return this.withModel(k, fn);
    const self = this as unknown as { camera: THREE.OrthographicCamera };
    const camera = self.camera;
    const local = new THREE.OrthographicCamera().copy(camera, false);
    const m = new THREE.Matrix4().copy(l.transform).invert().multiply(camera.matrixWorld);
    m.decompose(local.position, local.quaternion, local.scale);
    local.up.copy(camera.up);
    local.updateMatrixWorld(true);
    local.updateProjectionMatrix();
    const saved = l.group.matrix.clone();
    l.group.matrix.identity();
    l.group.updateMatrixWorld(true);
    self.camera = local;
    // そのモデルの面・線・点はレイヤー k にあるので、光線もそのレイヤーを見る。
    this.raycaster.layers.set(k);
    try {
      return this.withModel(k, fn);
    } finally {
      this.raycaster.layers.set(0);
      self.camera = camera;
      l.group.matrix.copy(saved);
      l.group.updateMatrixWorld(true);
    }
  }

  /** モデル k の座標の点を ① の座標にする。 */
  private toBase(k: number, p: THREE.Vector3): THREE.Vector3 {
    const l = k > 0 ? this.comparisons[k - 1] : null;
    return l ? p.applyMatrix4(l.transform) : p;
  }

  /** モデル k が今見えているか（① は丸ごと隠していないか、②③④ は重ね表示で出しているか）。 */
  private modelShown(k: number): boolean {
    if (k === 0) return (this.stateOfModel(0)?.visibility as CadVisibility | undefined)?.model !== false;
    return !!this.comparisons[k - 1]?.group.visible;
  }

  /**
   * その位置で当たり判定をするモデルの順（若い番号を優先）。分けた画面ではその画面のモデルだけ、重ねているときは見えている
   * すべて。
   */
  private pickModels(clientX: number, clientY: number): number[] {
    const m = this.paneModel(this.paneIndexAt(clientX, clientY));
    if (m >= 0) return m === 0 || this.comparisons[m - 1] ? [m] : [];
    return [0, ...this.comparisons.map((_, i) => i + 1)].filter((k) => (k === 0 || this.comparisons[k - 1]) && this.modelShown(k));
  }

  /** ②③④ の要素の選択に、モデルの番号を付ける（① は付けない）。 */
  private static tag(item: CadSelection, k: number): CadSelection {
    return k > 0 ? { ...item, model: k } : item;
  }

  /** 比較モデル ② ③ ④ を作る（setComparisonOverlay で見せる）。① と同じく面・エッジ・頂点・穴・外周を持ち、選べる。 */
  private buildComparisons(): void {
    this.models[0] = this.saveModel();
    const list = (this.data.comparisons ?? []).slice(0, MAX_COMPARISONS);
    this.comparisons = list.map((c, i) => {
      if (!c || c.error || !c.mesh?.indices || !c.mesh.positions) return null;
      const data = {
        ...c,
        edges: c.edges ?? { positions: '', ranges: [] },
        vertices: c.vertices ?? { positions: '' },
        faces: c.faces ?? [],
        edgeList: c.edgeList ?? [],
        vertexList: c.vertexList ?? []
      } as unknown as CadData;
      const k = i + 1;
      this.models[k] = {
        data,
        mesh: null,
        meshPositions: null,
        baseIndices: null,
        lines: null,
        edgeHighlight: null,
        edgePositions: null,
        points: null,
        vertexPositions: null,
        faceVertexRanges: [],
        faceTriStarts: [],
        edgeSegStarts: [],
        baseFaceColors: null,
        selectedKeys: new Set<string>(),
        selectedParts: new Set<number>(),
        hover: null,
        externalHover: null,
        visibility: { face: true, edge: true, vertex: true, hiddenParts: new Set<number>() },
        colorOverrides: { faces: new Map(), parts: new Map() },
        modelColor: COMPARISON_COLOR,
        loops: {},
        hoverHoles: new Set<number>(),
        standardMaterial: null,
        surfaceMaterial: null,
        surfaceDisplay: { mode: 'normal' },
        hlAttr: null,
        scalarAttr: null,
        scalarValues: null,
        lastMeshHit: null
      };
      const group = new THREE.Group();
      group.matrixAutoUpdate = false;
      group.visible = false;
      this.scene.add(group);
      const layer: ComparisonLayer = { layer: k, group, transform: new THREE.Matrix4(), values: null, curv: null, opacity: 0.35 };
      // ① と同じ作り方で、そのモデルの group の中に作る。
      this.withModel(k, () => {
        const self = this as unknown as { scene: THREE.Object3D };
        const scene = self.scene;
        self.scene = group;
        try {
          this.buildMesh();
          this.buildLines();
          this.buildPoints();
          this.buildHoles();
        } finally {
          self.scene = scene;
        }
        // 重ねて見せるので半透明にできるようにしておく（不透明度は applyComparisonLook）。
        const m = this.standardMaterial as THREE.MeshStandardMaterial | null;
        if (m) {
          m.transparent = true;
          m.needsUpdate = true;
        }
        if (this.mesh) this.mesh.renderOrder = 1;
        this.refreshColors();
      });
      group.traverse((o) => o.layers.set(k));
      const T = c.deviation?.transform;
      if (isMatrix4(T)) this.setLayerMatrix(layer, T);
      if (c.deviation?.values) layer.values = this.checkedValues(k, decodeFloat32(c.deviation.values));
      return layer;
    });
    this.comparisons.forEach((l, i) => l && this.applyComparisonLook(i));
  }

  private setLayerMatrix(l: ComparisonLayer, matrix: number[][]): void {
    const T = new THREE.Matrix4().set(...(matrix.flat() as [number, number, number, number, number, number, number, number, number, number, number, number, number, number, number, number]));
    l.transform.copy(T);
    l.group.matrix.copy(T);
    l.group.matrixWorldNeedsUpdate = true;
    // 比較モデルの切り口の線はそのモデルの座標で求めるので、動かしたら作り直す。
    if (this.section?.lines) this.rebuildSectionLines();
  }

  /** 頂点の数と合う値だけを使う（合わなければ null）。 */
  private checkedValues(k: number, values: Float32Array | null): Float32Array | null {
    const n = ((this.stateOfModel(k)?.meshPositions as Float32Array | null)?.length ?? -3) / 3;
    return values && values.length === n ? values : null;
  }

  /**
   * 比較モデル i（0 = ②）の見た目を今の設定に合わせる。偏差の表示中は偏差の色、ゼブラ・曲率は ① と同じ表示（曲率はそのモデルの値）、
   * そうでなければそのモデルの色の半透明。solo は画面分割でそのモデルだけを映す画面に描くとき（重ねないので不透明にする）。
   */
  private applyComparisonLook(i: number, solo = false): void {
    const l = this.comparisons[i];
    if (!l) return;
    const base = (this.stateOfModel(0)?.surfaceDisplay as SurfaceDisplay | undefined) ?? { mode: 'normal' };
    const d = this.deviationDisplay;
    let display: SurfaceDisplay = { mode: 'normal' };
    if (d && l.values)
      display = {
        mode: 'scalar',
        scalar: {
          values: l.values,
          min: d.min,
          max: d.max,
          tolerance: d.tolerance,
          scheme: 'deviation',
          outOfRange: d.outOfRange ?? null,
          zebraOverlay: d.zebraOverlay ?? null
        }
      };
    else if (base.mode === 'zebra') display = base;
    else if (base.mode === 'scalar' && l.curv) display = { mode: 'scalar', scalar: { ...base.scalar, values: l.curv, patch: null } };
    this.withModel(i + 1, () => {
      const cur = this.surfaceDisplay;
      const same =
        cur.mode === display.mode &&
        (cur.mode !== 'scalar' ||
          (display.mode === 'scalar' &&
            cur.scalar.values === display.scalar.values &&
            cur.scalar.min === display.scalar.min &&
            cur.scalar.max === display.scalar.max &&
            cur.scalar.tolerance === display.scalar.tolerance &&
            cur.scalar.scheme === display.scalar.scheme &&
            (cur.scalar.outOfRange ?? null) === (display.scalar.outOfRange ?? null) &&
            (cur.scalar.zebraOverlay ?? null) === (display.scalar.zebraOverlay ?? null))) &&
        (cur.mode !== 'zebra' || (display.mode === 'zebra' && cur.zebra === display.zebra));
      if (!same) this.applySurface(display);
      const m = this.standardMaterial as THREE.MeshStandardMaterial | null;
      if (m) {
        const opacity = solo ? 1 : l.opacity;
        m.opacity = opacity;
        m.depthWrite = opacity >= 0.99;
      }
    });
  }

  /** 比較モデル（② ③ ④）がいくつあるか（読めなかったものも数える。data.comparisons の長さ）。 */
  comparisonCount(): number {
    return this.comparisons.length;
  }

  /** 比較モデル i（0 = ②）が表示できるか。 */
  hasComparison(i: number): boolean {
    return !!this.comparisons[i];
  }

  /**
   * 比較モデル i（0 = ②）の重ね表示。matrix はそのモデル → ① の 4×4（行ごと）で、そのモデルをそれで動かして重ねる。
   * color はそのモデルの面の色（① の色と同じく、ファイルの色の代わりに付く）。省いた項目は変えない。
   */
  setComparisonOverlay(i: number, opts: { visible?: boolean; opacity?: number; color?: string; matrix?: number[][] }): void {
    const l = this.comparisons[i];
    if (!l) return;
    if (opts.visible !== undefined) l.group.visible = opts.visible;
    if (opts.color) this.withModel(i + 1, () => this.setModelColor(opts.color ?? null));
    if (opts.opacity !== undefined) l.opacity = Math.max(0.05, Math.min(1, opts.opacity));
    if (opts.matrix && isMatrix4(opts.matrix)) this.setLayerMatrix(l, opts.matrix);
    this.applyComparisonLook(i);
    this.requestRender();
  }

  /** 比較モデル i（0 = ②）の頂点ごとの曲率（曲率の表示中。null で消す）。範囲と色は ① の曲率の表示（setSurfaceDisplay）と同じ。 */
  setComparisonCurvature(i: number, values: Float32Array | null): void {
    const l = this.comparisons[i];
    if (!l) return;
    l.curv = this.checkedValues(i + 1, values);
    this.applyComparisonLook(i);
    this.requestRender();
  }

  /** 比較モデル i（0 = ②）の頂点ごとの偏差（位置を合わせ直したとき）。 */
  setComparisonValues(i: number, values: Float32Array | null): void {
    const l = this.comparisons[i];
    if (!l) return;
    l.values = this.checkedValues(i + 1, values);
    this.applyComparisonLook(i);
    this.requestRender();
  }

  /** 比較モデルを偏差の色で描く（null でそれぞれの色に戻す）。範囲と公差はすべての比較モデルで共通。 */
  setDeviationDisplay(
    display: { min: number; max: number; tolerance: number; outOfRange?: OutOfRangeColors | null; zebraOverlay?: ZebraOverlay | null } | null
  ): void {
    this.deviationDisplay = display;
    this.updateFrozen();
    this.comparisons.forEach((l, i) => l && this.applyComparisonLook(i));
    this.requestRender();
  }

  /** 比較モデルの要素 id のエッジの表示用の折れ線の点（① の座標。点とエッジの法線距離に使う）。 */
  edgePointsOf(model: number, id: number): Vec3[] {
    const pts = this.withModel(model, () => this.edgePoints(id));
    if (model === 0) return pts;
    return pts.map((p) => {
      const v = this.toBase(model, new THREE.Vector3(...p));
      return [v.x, v.y, v.z] as Vec3;
    });
  }

  /**
   * 画面分割。models は画面ごとに映すモデル（0 = ①、1〜3 = ② ③ ④）。画面の視点（回転・拡大）はすべての画面で同じ。
   * ① を映す画面では選択・計測などもできる（ほかの画面では回転・移動・拡大縮小と、偏差の値の表示だけ）。
   */
  setSplit(layout: SplitLayout, models: number[]): void {
    const { cols, rows } = splitGrid(layout);
    const n = cols * rows;
    this.split = n > 1 ? layout : 'single';
    this.paneModels = Array.from({ length: n }, (_, i) => {
      const m = models[i];
      return typeof m === 'number' && m >= 0 && m <= this.comparisons.length ? m : 0;
    });
    this.activePane = 0;
    this.measurePane = null;
    this.resize();
    this.render();
  }

  /** 画面（ペイン）の並び。分けないときは 3D 表示の全体が 1 つ。 */
  private paneRects(): PaneRect[] {
    const W = Math.max(this.container.clientWidth, 1);
    const H = Math.max(this.container.clientHeight, 1);
    if (this.split === 'single') return [{ x: 0, y: 0, w: W, h: H }];
    const { cols, rows } = splitGrid(this.split);
    const w = W / cols;
    const h = H / rows;
    return this.paneModels.map((_, i) => ({ x: (i % cols) * w, y: Math.floor(i / cols) * h, w, h }));
  }

  /** 1 つの画面の大きさ（分けた画面はどれも同じ大きさ）。カメラの縦横比・線の太さの基準にする。 */
  private viewSize(): { w: number; h: number } {
    const r = this.paneRects()[0];
    return { w: Math.max(r.w, 1), h: Math.max(r.h, 1) };
  }

  /** 画面 i に映すモデル（-1 = 分けていない＝すべて重ねる、0 = ①、1〜3 = ② ③ ④）。 */
  private paneModel(i: number): number {
    return this.split === 'single' ? -1 : (this.paneModels[i] ?? 0);
  }

  /** ブラウザの座標の点がある画面の番号。 */
  private paneIndexAt(clientX: number, clientY: number): number {
    if (this.split === 'single') return 0;
    const rect = this.renderer.domElement.getBoundingClientRect();
    const x = clientX - rect.left;
    const y = clientY - rect.top;
    const i = this.paneRects().findIndex((p) => x >= p.x && x < p.x + p.w && y >= p.y && y < p.y + p.h);
    return i >= 0 ? i : 0;
  }

  /** ブラウザの座標の点の、その点がある画面の中での位置（CSS ピクセル）と画面の番号。 */
  private paneLocal(clientX: number, clientY: number): { x: number; y: number; pane: number } {
    const rect = this.renderer.domElement.getBoundingClientRect();
    const pane = this.paneIndexAt(clientX, clientY);
    const p = this.paneRects()[pane];
    return { x: clientX - rect.left - p.x, y: clientY - rect.top - p.y, pane };
  }

  /** ブラウザの座標の点の、その画面の中での正規化座標。any でなければ ① を映していない画面では null（① に当てない）。 */
  private ndcAt(clientX: number, clientY: number, any = false): THREE.Vector2 | null {
    const { x, y, pane } = this.paneLocal(clientX, clientY);
    // 分けた画面では、その画面に映すモデル（今フィールドに入っているモデル）の当たり判定だけをする。
    if (!any && this.paneModel(pane) >= 0 && this.paneModel(pane) !== this.active) return null;
    const { w, h } = this.viewSize();
    return new THREE.Vector2((x / w) * 2 - 1, -(y / h) * 2 + 1);
  }

  /** ① の計測の文字・PMI のラベルを重ねる画面（① を映す最初の画面。どの画面にも ① が無ければ null）。 */
  private labelPane(): PaneRect | null {
    const rects = this.paneRects();
    if (this.split === 'single') return rects[0];
    const i = this.paneModels.indexOf(0);
    return i >= 0 ? rects[i] : null;
  }

  /** 計測の文字を重ねる画面（最後に計測でクリックした画面。まだなら ① を映す最初の画面）。 */
  private measureLabelPane(): PaneRect | null {
    if (this.split === 'single') return this.paneRects()[0];
    const rects = this.paneRects();
    return this.measurePane !== null && rects[this.measurePane] ? rects[this.measurePane] : this.labelPane();
  }

  private readonly trackPane = (e: PointerEvent | WheelEvent) => {
    this.activePane = this.paneIndexAt(e.clientX, e.clientY);
  };

  private readonly trackPaneHover = (e: PointerEvent) => {
    if (e.buttons === 0) this.trackPane(e);
  };

  /** マウスの下の比較モデルの点の値（偏差・曲率を映しているときだけ）。若い番号のモデルを優先。 */
  private comparisonValueAt(clientX: number, clientY: number): { model: number; value: number } | null {
    for (const k of this.pickModels(clientX, clientY)) {
      if (k === 0) continue;
      const v = this.withPick(k, () => {
        this.pickAt(clientX, clientY, 'face');
        return this.scalarAtLastHit();
      });
      if (v !== null) return { model: k, value: v };
    }
    return null;
  }

  /** ゼブラ・曲率の表示に使う法線・曲率があるか。 */
  hasSurfaceAnalysis(): boolean {
    return !!this.data.analysis?.k1;
  }

  /**
   * 表面の表示を変える（ふつう・ゼブラ・スカラー = 曲率や偏差の色）。スカラーの値は mesh の頂点と同じ並び。
   */
  setSurfaceDisplay(display: SurfaceDisplay): void {
    this.withModel(0, () => this.applySurface(display));
    this.updateFrozen();
    // 比較モデルにもゼブラ・曲率を映す（applyComparisonLook）。
    this.comparisons.forEach((l, i) => l && this.applyComparisonLook(i));
  }

  /** ゼブラの投影の固定を設定に合わせる（固定をオンにした瞬間のカメラの姿勢を覚え、オフで忘れる）。 */
  private updateFrozen(): void {
    // ① の表示（ゼブラ・カラーマップに重ねるゼブラ）か、比較モデルの偏差に重ねるゼブラ。
    const zebra =
      displayZebra(this.stateOfModel(0)?.surfaceDisplay as SurfaceDisplay | undefined) ?? this.deviationDisplay?.zebraOverlay?.zebra ?? null;
    if (!zebra?.frozen) this.zebraFrozenQ = null;
    else if (!this.zebraFrozenQ) this.zebraFrozenQ = this.camera.quaternion.clone();
  }

  /** ゼブラの照明・反射の計算に使うカメラの姿勢（投影を固定していれば固定したときの姿勢）。 */
  private zebraCamQ(): THREE.Quaternion {
    return this.zebraFrozenQ ?? this.camera.quaternion;
  }

  /** 今のモデル（withModel）の表面の表示を変える。 */
  private applySurface(display: SurfaceDisplay): void {
    this.surfaceDisplay = display;
    if (!this.mesh) return;
    if (this.active === 0 && !(display.mode === 'scalar' && display.scalar.patch)) this.applyPatch(null);
    if (this.lightGuide && this.active === 0) this.lightGuide.group.visible = display.mode === 'zebra' && display.zebra.showLights;
    if (display.mode === 'normal') {
      if (this.standardMaterial) this.mesh.material = this.standardMaterial;
      this.requestRender();
      return;
    }
    if (!this.surfaceMaterial) {
      this.surfaceMaterial = createSurfaceMaterial();
      // 「裏面を色分け」は解析表示（ゼブラ・曲率・偏差）の上でも優先して効かせる（同じ値を共有する）。
      this.surfaceMaterial.uniforms.uBackTint = this.backFace.on;
      this.surfaceMaterial.uniforms.uBackColor = this.backFace.color;
      this.applyHighlightColors();
    }
    const u = this.surfaceMaterial.uniforms;
    (u.uCenter.value as THREE.Vector3).copy(this.center);
    u.uRadius.value = this.radius;
    if (display.mode === 'scalar' && this.scalarAttr) {
      const values = display.scalar.values;
      if (values !== this.scalarValues) {
        const arr = this.scalarAttr.array as Float32Array;
        if (values.length === arr.length) arr.set(values);
        else arr.fill(NaN);
        this.scalarAttr.needsUpdate = true;
        this.scalarValues = values;
      }
    }
    applySurfaceDisplay(this.surfaceMaterial, display);
    if (this.active === 0 && display.mode === 'scalar') this.applyPatch(display.scalar.patch ?? null);
    if (this.active === 0 && display.mode === 'zebra' && display.zebra.showLights && !this.lightGuide) {
      this.lightGuide = new ZebraLightGuide(this.surfaceMaterial);
      this.lightGuide.group.visible = true;
      this.scene.add(this.lightGuide.group);
    }
    this.mesh.material = this.surfaceMaterial;
    this.requestRender();
  }

  private applyHighlightColors(): void {
    if (!this.surfaceMaterial) return;
    (this.surfaceMaterial.uniforms.uHover.value as THREE.Color).set(this.colors.hover);
    (this.surfaceMaterial.uniforms.uSelected.value as THREE.Color).set(this.colors.selected);
  }

  /** 今のモデルが ① なら、その上掛け（無ければ null）。 */
  private activePatch(): PanelPatch | null {
    return this.active === 0 && this.patchMesh ? this.patch : null;
  }

  /** 三角形 tri（頂点 a・b・c、重心座標 w）の上の点の値。① の上掛けで割った三角形なら上掛けの値で読む。 */
  private valueOnTri(values: Float32Array, a: number, b: number, c: number, w: THREE.Vector3, tri: number | undefined): number {
    const patch = this.activePatch();
    if (patch && tri !== undefined) {
      const e = patchEntry(patch, tri);
      if (e >= 0) return patchValueAt(patch, e, w.y, w.z);
    }
    return w.x * values[a] + w.y * values[b] + w.z * values[c];
  }

  /** 頂点 v の値（① の頂点の数以上なら上掛けの頂点）。 */
  private valueOfVertex(values: Float32Array, v: number): number {
    if (v < values.length) return values[v];
    const patch = this.activePatch();
    return patch ? (patch.values[v - values.length] ?? NaN) : NaN;
  }

  /** ① の上掛けを付け替える（同じものなら何もしない）。上掛けは ① の mesh の子として、面より少し手前に描く。 */
  private applyPatch(patch: PanelPatch | null): void {
    if (patch === this.patch && (!patch || this.patchMesh)) return;
    if (this.patchMesh) {
      this.patchMesh.removeFromParent();
      this.patchMesh.geometry.dispose();
      (this.patchMesh.material as THREE.Material).dispose();
      this.patchMesh = null;
    }
    this.patch = patch;
    if (!patch || !this.mesh || !this.surfaceMaterial) return;
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(patch.positions, 3));
    g.setAttribute('aNormal', new THREE.BufferAttribute(patch.normals, 3));
    g.setAttribute('aScalar', new THREE.BufferAttribute(patch.values, 1));
    g.setAttribute('hl', new THREE.BufferAttribute(new Float32Array(patch.values.length), 1));
    g.setIndex(new THREE.BufferAttribute(patch.indices.slice(), 1));
    g.computeBoundingSphere();
    const base = this.surfaceMaterial;
    // 同じ uniforms を使う（色の範囲・照明は ① の面と同じ）。面（polygonOffsetUnits 1）より 1 つ手前、エッジ（0）と同じ深さ。
    const material = new THREE.ShaderMaterial({
      vertexShader: base.vertexShader,
      fragmentShader: base.fragmentShader,
      uniforms: base.uniforms,
      clipping: true,
      side: THREE.DoubleSide,
      polygonOffset: true,
      polygonOffsetFactor: 1,
      polygonOffsetUnits: 0
    });
    this.patchMesh = new THREE.Mesh(g, material);
    // 当たり判定は下の ① の面で行う（値は valueOnTri で上掛けから読む）。
    this.patchMesh.raycast = () => {};
    this.mesh.add(this.patchMesh);
    this.patchHlVersion = -1;
    this.patchIndex();
    this.syncPatchHighlight();
  }

  /** 上掛けの、映さない面の三角形を潰す（① の面と同じ。applyVisibility）。 */
  private patchIndex(): void {
    const pm = this.patchMesh;
    const patch = this.patch;
    if (!pm || !patch) return;
    const index = pm.geometry.getIndex();
    if (!index) return;
    const arr = index.array as Uint32Array;
    arr.set(patch.indices);
    let t = 0;
    patch.tris.forEach((_, e) => {
      const nt = patch.divs[e] * patch.divs[e];
      if (!this.shown('face', patch.faces[e])) arr.fill(arr[t * 3], t * 3, (t + nt) * 3);
      t += nt;
    });
    index.needsUpdate = true;
  }

  /** 上掛けの選択・ホバーの強調を ① の面に合わせる（① の強調が変わったときだけ）。 */
  private syncPatchHighlight(): void {
    const pm = this.patchMesh;
    const patch = this.patch;
    const src = this.active === 0 ? this.hlAttr : null;
    const idx = this.active === 0 ? this.baseIndices : null;
    if (!pm || !patch || !src || !idx || src.version === this.patchHlVersion) return;
    this.patchHlVersion = src.version;
    const attr = pm.geometry.getAttribute('hl') as THREE.BufferAttribute;
    const dst = attr.array as Float32Array;
    const hl = src.array as Float32Array;
    patch.tris.forEach((tri, e) => {
      const n = patch.divs[e];
      dst.fill(hl[idx[tri * 3]], patch.starts[e], patch.starts[e] + ((n + 1) * (n + 2)) / 2);
    });
    attr.needsUpdate = true;
  }

  /** マウスの下（最後に当たった三角形の上の点）のスカラーの値。曲率・偏差を表示していなければ null。 */
  private scalarAtLastHit(): number | null {
    const h = this.lastMeshHit;
    const values = this.scalarValues;
    if (this.surfaceDisplay.mode !== 'scalar' || !h?.face || !values || !this.meshPositions) return null;
    // 値の数が頂点の数と合わない（setSurfaceDisplay は NaN で埋めて描く）ときは、値を出さない。
    if (values.length * 3 !== this.meshPositions.length) return null;
    const { a, b, c } = h.face;
    const p = this.meshPositions;
    const tri = new THREE.Triangle(
      new THREE.Vector3().fromArray(p, a * 3),
      new THREE.Vector3().fromArray(p, b * 3),
      new THREE.Vector3().fromArray(p, c * 3)
    );
    const w = new THREE.Vector3();
    if (!tri.getBarycoord(h.point, w)) w.set(1, 0, 0);
    const v = this.valueOnTri(values, a, b, c, w, h.faceIndex ?? undefined);
    return Number.isFinite(v) ? v : null;
  }

  /**
   * クリックでカラーマップ（曲率・偏差）の値の吹き出しを足すか。オンの間、色の付いた面の上のクリックは
   * 吹き出しになり、どこをクリックしても面などは選ばない（マウスを乗せても浮かせない）。
   */
  setValuePicking(on: boolean): void {
    this.valuePicking = on;
    if (on) this.setHover(null);
    this.applyLeftDrag();
  }

  /**
   * 値の吹き出しを出している間（setValuePicking）の左ドラッグを、枠を描いてその中の最大値を出す操作にするか。枠の中の
   * 色の付いた面の頂点のうち、＋側のいちばん大きい値と −側のいちばん小さい（絶対値の大きい）値を、それぞれの場所を指す
   * 吹き出しで出す（片側しか無ければその側だけ）。labels は吹き出しの 1 行目（＋側・−側）。
   */
  setValueRegion(on: boolean, labels?: { pos: string; neg: string }): void {
    this.valueRegion = on;
    if (labels) {
      this.valueRegionLabels = labels;
      for (const p of this.valueProbes) for (const v of p.views.values()) v.text = '';
      this.requestRender();
    }
    this.applyLeftDrag();
  }

  /** 枠を描いて範囲の最大値を出すか（左ドラッグを範囲選択より優先する）。 */
  private regionPicking(): boolean {
    return this.valuePicking && this.valueRegion;
  }

  /**
   * 吹き出しの文字の 1 行の作り方（model は 0 = ①、1〜3 = ②③④。marked はほかのモデルの値と並べるので ① にも番号を
   * 付けてほしいとき）。変えるとすべての吹き出しを書き直す。
   */
  setValueFormat(format: (model: number, value: number, marked: boolean) => string): void {
    this.valueFormat = format;
    for (const p of this.valueProbes) for (const v of p.views.values()) v.text = '';
    this.requestRender();
  }

  /** 値の吹き出しをすべて消す。 */
  clearValueLabels(): void {
    if (!this.valueProbes.length) return;
    for (const p of this.valueProbes) this.removeProbeViews(p);
    this.valueProbes = [];
    this.callbacks.onValueLabelsChange?.(0);
    this.requestRender();
  }

  /** 吹き出しの HTML を消す（keep に入っている分は残す）。 */
  private removeProbeViews(p: ValueProbe, keep?: Set<string>): void {
    for (const [key, v] of p.views) {
      if (keep?.has(key)) continue;
      v.el.remove();
      v.line.remove();
      v.dot.remove();
      p.views.delete(key);
    }
  }

  private removeValueProbe(p: ValueProbe): void {
    this.removeProbeViews(p);
    this.valueProbes = this.valueProbes.filter((x) => x !== p);
    this.callbacks.onValueLabelsChange?.(this.valueProbes.length);
    this.requestRender();
  }

  /**
   * クリックしたモデルだけでなく、ほかのモデルの同じ場所の値も出すか（全モデルの値）。
   * 同じ場所 = 同じ視線（どの画面もカメラは同じ）の上で、クリックした点（① の座標）にいちばん近いそのモデルの面の上の点。
   */
  setValueLinked(on: boolean): void {
    this.valueLinked = on;
  }

  /**
   * 今のモデル（withPick）の当たった三角形の上の点を、吹き出しの覚え方（頂点と重心座標）にする。needValue なら、今その点に
   * 値が無ければ null。
   */
  private probeHitOf(h: THREE.Intersection | null | undefined, needValue = true): Omit<ProbePoint, 'model'> | null {
    const p = this.meshPositions;
    if (!h?.face || !p) return null;
    const { a, b, c } = h.face;
    const w = new THREE.Vector3();
    const tri = new THREE.Triangle(
      new THREE.Vector3().fromArray(p, a * 3),
      new THREE.Vector3().fromArray(p, b * 3),
      new THREE.Vector3().fromArray(p, c * 3)
    );
    if (!tri.getBarycoord(h.point, w)) w.set(1, 0, 0);
    const t = h.faceIndex ?? undefined;
    if (!needValue) return { a, b, c, w, tri: t };
    const values = this.surfaceDisplay.mode === 'scalar' ? this.scalarValues : null;
    if (!values || values.length * 3 !== p.length) return null;
    const v = this.valueOnTri(values, a, b, c, w, t);
    return Number.isFinite(v) ? { a, b, c, w, tri: t } : null;
  }

  /**
   * モデル m の、正規化座標 ndc の視線の上で、点 at（① の座標）にいちばん近い面の上の点。今は値を映していない・見せていない
   * モデルでも求める（後で表示を変えたときに出せるように）。
   */
  private probeHitNear(m: number, ndc: THREE.Vector2, at: THREE.Vector3): Omit<ProbePoint, 'model'> | null {
    const l = m > 0 ? this.comparisons[m - 1] : null;
    if (m > 0 && !l) return null;
    const local = l ? at.clone().applyMatrix4(new THREE.Matrix4().copy(l.transform).invert()) : at.clone();
    return this.withPick(m, () => {
      if (!this.mesh) return null;
      this.raycaster.setFromCamera(ndc, this.camera);
      let best: THREE.Intersection | null = null;
      let bestD = Infinity;
      for (const h of this.raycaster.intersectObject(this.mesh, false)) {
        if (h.faceIndex == null) continue;
        const d = h.point.distanceTo(local);
        if (d < bestD) {
          bestD = d;
          best = h;
        }
      }
      return this.probeHitOf(best, false);
    });
  }

  /** 吹き出しの key の HTML（無ければ作る）。クリックでその吹き出し（同じクリックで足したものすべて）を消す。 */
  private probeView(p: ValueProbe, key: string): ProbeView {
    const cur = p.views.get(key);
    if (cur) return cur;
    const el = document.createElement('div');
    el.className = 'cad-viewer-value-label';
    const line = document.createElementNS('http://www.w3.org/2000/svg', 'line');
    line.setAttribute('class', 'cad-viewer-value-leader');
    const dot = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
    dot.setAttribute('class', 'cad-viewer-value-dot');
    dot.setAttribute('r', '3');
    // 下の形の選択・回転にはしない。
    el.addEventListener('pointerdown', (e) => e.stopPropagation());
    el.addEventListener('click', (e) => {
      e.stopPropagation();
      this.removeValueProbe(p);
    });
    this.valueSvg.append(line, dot);
    this.valueLayer.appendChild(el);
    const view = { el, line, dot, text: '' };
    p.views.set(key, view);
    return view;
  }

  /**
   * その位置の、値の付いた面の上の点を吹き出しにする（若い番号のモデルを優先）。全モデルの値（setValueLinked）なら、
   * 読み込んだほかのすべてのモデルの同じ場所の点も覚える。足せたら true。
   */
  private addValueProbeAt(clientX: number, clientY: number): boolean {
    for (const k of this.pickModels(clientX, clientY)) {
      const found = this.withPick(k, () => {
        this.pickAt(clientX, clientY, 'face');
        const hit = this.probeHitOf(this.lastMeshHit);
        return hit && this.lastMeshHit ? { hit, at: this.lastMeshHit.point.clone() } : null;
      });
      if (!found) continue;
      const points: ProbePoint[] = [{ model: k, ...found.hit }];
      const ndc = this.valueLinked ? this.ndcAt(clientX, clientY, true) : null;
      if (ndc) {
        const at = this.toBase(k, found.at);
        for (let m = 0; m <= this.comparisons.length; m++) {
          if (m === k || (m > 0 && !this.comparisons[m - 1])) continue;
          const hit = this.probeHitNear(m, ndc, at);
          if (hit) points.push({ model: m, ...hit });
        }
      }
      this.valueProbes.push({ points, linked: this.valueLinked, views: new Map() });
      this.callbacks.onValueLabelsChange?.(this.valueProbes.length);
      this.requestRender();
      return true;
    }
    return false;
  }

  /**
   * 今のモデル（withPick）の、枠 r（その画面の中のピクセル）に入る、見えている面の頂点。奥に隠れている頂点も含む（範囲選択
   * と同じ）。needValue なら、今値の付いている頂点が無ければ null。
   */
  private regionVertsIn(r: Rect, needValue: boolean): Uint32Array | null {
    const pos = this.meshPositions;
    if (!pos) return null;
    const p = this.project(pos);
    const out: number[] = [];
    this.data.mesh.faceRanges.forEach(([, c], id) => {
      if (!c || !this.visible('face', id)) return;
      const [lo, hi] = this.faceVertexRanges[id];
      for (let v = lo; v < hi; v++) {
        const x = p[v * 2];
        const y = p[v * 2 + 1];
        if (x >= r.x0 && x <= r.x1 && y >= r.y0 && y <= r.y1) out.push(v);
      }
    });
    // ① の上掛けの頂点（① の頂点の数 + 上掛けの番号）
    const patch = this.activePatch();
    if (patch) {
      const nBase = pos.length / 3;
      const pp = this.project(patch.positions);
      patch.tris.forEach((_, e) => {
        if (!this.visible('face', patch.faces[e])) return;
        const n = patch.divs[e];
        const s = patch.starts[e];
        for (let v = s; v < s + ((n + 1) * (n + 2)) / 2; v++) {
          const x = pp[v * 2];
          const y = pp[v * 2 + 1];
          if (x >= r.x0 && x <= r.x1 && y >= r.y0 && y <= r.y1) out.push(nBase + v);
        }
      });
    }
    const verts = Uint32Array.from(out);
    if (!needValue) return verts.length ? verts : null;
    const values = this.surfaceDisplay.mode === 'scalar' ? this.scalarValues : null;
    if (!values || values.length * 3 !== pos.length) return null;
    return verts.some((v) => Number.isFinite(this.valueOfVertex(values, v))) ? verts : null;
  }

  /**
   * 枠 rect（3D 表示の左上からの CSS ピクセル）を、押した点 down（ブラウザの座標）の画面で、範囲の最大値の吹き出しにする
   * （若い番号のモデルを優先。全モデルの値なら、読み込んだほかのすべてのモデルの同じ枠の頂点も覚える）。足せたら true。
   */
  private addValueRegionAt(rect: Rect, down: { x: number; y: number }): boolean {
    const pane = this.paneRects()[this.paneIndexAt(down.x, down.y)];
    const r = { x0: rect.x0 - pane.x, y0: rect.y0 - pane.y, x1: rect.x1 - pane.x, y1: rect.y1 - pane.y };
    for (const k of this.pickModels(down.x, down.y)) {
      const verts = this.withPick(k, () => this.regionVertsIn(r, true));
      if (!verts) continue;
      const regions: ProbeRegion[] = [{ model: k, verts }];
      if (this.valueLinked) {
        for (let m = 0; m <= this.comparisons.length; m++) {
          if (m === k || (m > 0 && !this.comparisons[m - 1])) continue;
          const v = this.withPick(m, () => this.regionVertsIn(r, false));
          if (v) regions.push({ model: m, verts: v });
        }
      }
      this.valueProbes.push({ points: [], regions, linked: this.valueLinked, views: new Map() });
      this.callbacks.onValueLabelsChange?.(this.valueProbes.length);
      this.requestRender();
      return true;
    }
    return false;
  }

  /** 範囲の頂点の今の値の、＋側の最大と −側の最大（いちばん小さい値）。0 は＋側に数える（値がすべて 0 のときに出すため）。 */
  private regionExtremes(g: ProbeRegion): RegionExtremes | null {
    return this.withModel(g.model, () => {
      const values = this.surfaceDisplay.mode === 'scalar' ? this.scalarValues : null;
      const pos = this.meshPositions;
      if (!values || !pos || values.length * 3 !== pos.length) return null;
      const out: RegionExtremes = { pos: null, neg: null };
      for (const vert of g.verts) {
        const v = this.valueOfVertex(values, vert);
        if (!Number.isFinite(v)) continue;
        if (v >= 0) {
          if (!out.pos || v > out.pos.v) out.pos = { v, vert };
        } else if (!out.neg || v < out.neg.v) out.neg = { v, vert };
      }
      // −側があるときの 0 は「＋側の最大」として出さない（プラスとマイナスが混ざっているときだけ両方を出す）。
      if (out.neg && out.pos && out.pos.v === 0) out.pos = null;
      return out.pos || out.neg ? out : null;
    });
  }

  /** モデル m の頂点 vert の今の位置（① の座標）。 */
  private vertexAt(m: number, vert: number): THREE.Vector3 | null {
    const at = this.withModel(m, () => {
      const pos = this.meshPositions;
      if (!pos) return null;
      if (vert * 3 + 2 < pos.length) return new THREE.Vector3().fromArray(pos, vert * 3);
      const patch = this.activePatch();
      const pv = vert - pos.length / 3;
      return patch && pv * 3 + 2 < patch.positions.length ? new THREE.Vector3().fromArray(patch.positions, pv * 3) : null;
    });
    return at ? this.toBase(m, at) : null;
  }

  /**
   * 範囲の最大値の吹き出し（＋側・−側それぞれ、その値の頂点を指す）。1 画面に重ねているときは見えているモデルの値を側ごとに
   * 1 つの吹き出しに並べ（若い番号のモデルの頂点を指す）、分けているときは画面ごとにそのモデルの値を出す。
   */
  private regionEntries(p: ValueProbe, rects: PaneRect[]): { probe: ValueProbe; key: string; pane: PaneRect; at: THREE.Vector3; text: string }[] {
    const out: { probe: ValueProbe; key: string; pane: PaneRect; at: THREE.Vector3; text: string }[] = [];
    const ext = (p.regions ?? []).map((g) => ({ g, e: this.regionExtremes(g) }));
    const sides = ['pos', 'neg'] as const;
    if (this.split === 'single') {
      const shown = ext
        .filter((x): x is { g: ProbeRegion; e: RegionExtremes } => !!x.e && this.modelShown(x.g.model))
        .sort((a, b) => a.g.model - b.g.model);
      for (const side of sides) {
        const rows = shown.filter((x) => x.e[side]);
        if (!rows.length) continue;
        const first = rows[0];
        const at = this.vertexAt(first.g.model, first.e[side]!.vert);
        const text = [this.valueRegionLabels[side], ...rows.map((x) => this.valueFormat(x.g.model, x.e[side]!.v, p.linked))].join('\n');
        if (at) out.push({ probe: p, key: `single-${side}`, pane: rects[0], at, text });
      }
      return out;
    }
    rects.forEach((r, i) => {
      const x = ext.find((y) => y.g.model === this.paneModels[i]);
      if (!x?.e) return;
      for (const side of sides) {
        const hit = x.e[side];
        const at = hit ? this.vertexAt(x.g.model, hit.vert) : null;
        if (hit && at) {
          const text = `${this.valueRegionLabels[side]}\n${this.valueFormat(x.g.model, hit.v, false)}`;
          out.push({ probe: p, key: `pane${i}-${side}`, pane: r, at, text });
        }
      }
    });
    return out;
  }

  /** 点の今の値（値が無ければ null）。 */
  private pointValue(p: ProbePoint): number | null {
    return this.withModel(p.model, () => {
      const values = this.surfaceDisplay.mode === 'scalar' ? this.scalarValues : null;
      const pos = this.meshPositions;
      if (!values || !pos || values.length * 3 !== pos.length) return null;
      const v = this.valueOnTri(values, p.a, p.b, p.c, p.w, p.tri);
      return Number.isFinite(v) ? v : null;
    });
  }

  /** 点の今の位置（① の座標）。 */
  private probePointAt(p: ProbePoint): THREE.Vector3 | null {
    const at = this.withModel(p.model, () => {
      const pos = this.meshPositions;
      if (!pos) return null;
      return new THREE.Vector3()
        .addScaledVector(new THREE.Vector3().fromArray(pos, p.a * 3), p.w.x)
        .addScaledVector(new THREE.Vector3().fromArray(pos, p.b * 3), p.w.y)
        .addScaledVector(new THREE.Vector3().fromArray(pos, p.c * 3), p.w.z);
    });
    return at ? this.toBase(p.model, at) : null;
  }

  /**
   * 今の画面の分け方で出す吹き出し（key は HTML を使い回す名前、pane は重ねる画面、at は指す点、text は文字）。
   * 1 画面に重ねているときは、見えているモデルの値を 1 つの吹き出しに並べ（全モデルの値でなければ値は 1 つ）、クリックした
   * 点を指す（そのモデルを隠していれば、値のある若い番号のモデルの点）。分けているときは、点を持つモデルを映す画面ごとに
   * そのモデルの値を出す。今の値が無いものは出さない。
   */
  private probeEntries(): { probe: ValueProbe; key: string; pane: PaneRect; at: THREE.Vector3; text: string }[] {
    const rects = this.paneRects();
    const out: { probe: ValueProbe; key: string; pane: PaneRect; at: THREE.Vector3; text: string }[] = [];
    for (const p of this.valueProbes) {
      if (p.regions) {
        out.push(...this.regionEntries(p, rects));
        continue;
      }
      if (this.split === 'single') {
        const shown = p.points
          .filter((q) => this.modelShown(q.model))
          .map((q) => ({ q, v: this.pointValue(q) }))
          .filter((x): x is { q: ProbePoint; v: number } => x.v !== null)
          .sort((x, y) => x.q.model - y.q.model);
        if (!shown.length) continue;
        const anchor = shown.some((x) => x.q === p.points[0]) ? p.points[0] : shown[0].q;
        const at = this.probePointAt(anchor);
        const text = shown.map((x) => this.valueFormat(x.q.model, x.v, p.linked)).join('\n');
        if (at) out.push({ probe: p, key: 'single', pane: rects[0], at, text });
        continue;
      }
      rects.forEach((r, i) => {
        const q = p.points.find((x) => x.model === this.paneModels[i]);
        const v = q ? this.pointValue(q) : null;
        const at = q && v !== null ? this.probePointAt(q) : null;
        if (q && v !== null && at) out.push({ probe: p, key: `pane${i}`, pane: r, at, text: this.valueFormat(q.model, v, false) });
      });
    }
    return out;
  }

  /**
   * 吹き出しの画面上の位置（CSS ピクセル、3D 表示の左上から）。ax, ay は指す点、x, y は文字の左下。
   * 先に置いた吹き出しに重なるときは上へずらす。今は出さない吹き出しの HTML は消す。
   */
  private valueLayout(): { view: ProbeView; text: string; ax: number; ay: number; x: number; y: number }[] {
    const placed: Rect[] = [];
    const out: { view: ProbeView; text: string; ax: number; ay: number; x: number; y: number }[] = [];
    const used = new Map<ValueProbe, Set<string>>();
    const v = new THREE.Vector3();
    for (const e of this.probeEntries()) {
      const view = this.probeView(e.probe, e.key);
      const keys = used.get(e.probe) ?? new Set<string>();
      keys.add(e.key);
      used.set(e.probe, keys);
      if (e.text !== view.text) {
        view.text = e.text;
        view.el.textContent = e.text;
        view.el.title = e.text;
      }
      v.copy(e.at).project(this.camera);
      const ax = e.pane.x + ((v.x + 1) / 2) * e.pane.w;
      const ay = e.pane.y + ((1 - v.y) / 2) * e.pane.h;
      const w = view.el.offsetWidth;
      const h = view.el.offsetHeight;
      const x = ax + VALUE_LEADER_PIXELS;
      let y = ay - VALUE_LEADER_PIXELS;
      for (let t = 0; t < VALUE_LAYOUT_TRIES; t++) {
        const r = { x0: x, y0: y - h, x1: x + w, y1: y };
        if (!placed.some((q) => r.x0 < q.x1 && r.x1 > q.x0 && r.y0 < q.y1 && r.y1 > q.y0)) break;
        y -= h + 2;
      }
      placed.push({ x0: x, y0: y - h, x1: x + w, y1: y });
      out.push({ view, text: e.text, ax, ay, x, y });
    }
    for (const p of this.valueProbes) this.removeProbeViews(p, used.get(p) ?? new Set());
    return out;
  }

  /** 値の吹き出しを、今の画面上の位置へ動かし、今の値・画面の分け方に合わせて書き直す（描くたびに呼ぶ）。 */
  private placeValueLabels(): void {
    this.valueLayer.style.display = this.valueProbes.length ? '' : 'none';
    if (!this.valueProbes.length) return;
    this.valueSvg.setAttribute('width', String(this.container.clientWidth));
    this.valueSvg.setAttribute('height', String(this.container.clientHeight));
    for (const l of this.valueLayout()) {
      l.view.el.style.transform = `translate(${l.x}px, ${l.y}px) translate(0, -100%)`;
      l.view.line.setAttribute('x1', String(l.ax));
      l.view.line.setAttribute('y1', String(l.ay));
      l.view.line.setAttribute('x2', String(l.x));
      l.view.line.setAttribute('y2', String(l.y));
      l.view.dot.setAttribute('cx', String(l.ax));
      l.view.dot.setAttribute('cy', String(l.ay));
    }
  }

  /** 値の吹き出しを撮った画面にも描く。k は CSS ピクセルからの倍率。 */
  private drawValueLabels(ctx: CanvasRenderingContext2D, k: number): void {
    if (!this.valueProbes.length) return;
    const size = Math.max(9, Math.round(12 * Math.max(k, 0.75)));
    ctx.save();
    ctx.font = `600 ${size}px sans-serif`;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    for (const l of this.valueLayout()) {
      ctx.strokeStyle = '#222';
      ctx.fillStyle = '#222';
      ctx.lineWidth = Math.max(1, k);
      ctx.beginPath();
      ctx.moveTo(l.ax * k, l.ay * k);
      ctx.lineTo(l.x * k, l.y * k);
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(l.ax * k, l.ay * k, 3 * k, 0, Math.PI * 2);
      ctx.fill();
      const rows = l.text.split('\n');
      const lh = size * 1.3;
      const tw = Math.max(...rows.map((r) => ctx.measureText(r).width)) + size * 0.8;
      const th = lh * rows.length + size * 0.2;
      ctx.fillStyle = 'rgba(255, 255, 255, 0.92)';
      ctx.fillRect(l.x * k, l.y * k - th, tw, th);
      ctx.strokeRect(l.x * k, l.y * k - th, tw, th);
      ctx.fillStyle = '#222';
      rows.forEach((r, i) => ctx.fillText(r, l.x * k + size * 0.4, l.y * k - th + size * 0.1 + lh * (i + 0.5)));
    }
    ctx.restore();
  }

  private buildLines(): void {
    const positions = decodeFloat32(this.data.edges.positions);
    if (!positions.length) return;
    const geometry = new THREE.BufferGeometry();
    // 描く位置は写しを使う（隠す部品のエッジは線分を 1 点に潰す）。元の位置は当たり判定と範囲選択に使う。
    geometry.setAttribute('position', new THREE.BufferAttribute(positions.slice(), 3));
    geometry.setAttribute('color', new THREE.BufferAttribute(new Float32Array(positions.length), 3));
    this.edgeSegStarts = this.data.edges.ranges.map(([s]) => s);
    this.edgePositions = positions;
    this.lines = new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({ vertexColors: true }));
    this.scene.add(this.lines);
    const material = new LineMaterial({ linewidth: HIGHLIGHT_LINE_WIDTH, vertexColors: true, depthTest: false });
    this.edgeHighlight = new LineSegments2(new LineSegmentsGeometry(), material);
    this.edgeHighlight.renderOrder = 3;
    this.edgeHighlight.visible = false;
    this.scene.add(this.edgeHighlight);
  }

  private buildPoints(): void {
    const positions = decodeFloat32(this.data.vertices.positions);
    if (!positions.length) return;
    this.vertexPositions = positions;
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    geometry.setAttribute('color', new THREE.BufferAttribute(new Float32Array((positions.length / 3) * 4), 4));
    const material = new THREE.PointsMaterial({ size: 8, sizeAttenuation: false, vertexColors: true, transparent: true, depthWrite: false });
    this.points = new THREE.Points(geometry, material);
    this.points.renderOrder = 1;
    this.scene.add(this.points);
  }

  /**
   * 穴・外周・面のまとまりが変わった（「縫合」で求め直した。cadData の replaceTopology で data を書き換えた後に呼ぶ）
   * ときに、縁の線を作り直す。穴・外周の ID が変わるので、ホバーはやめる。
   */
  reloadTopology(): void {
    for (const layer of Object.values(this.loops)) {
      for (const line of [layer.lines, layer.highlight]) {
        this.scene.remove(line);
        line.geometry.dispose();
        (line.material as LineMaterial).dispose();
      }
    }
    this.loops = {};
    this.buildHoles();
    if (this.hover?.kind === 'hole' || this.hover?.kind === 'outer') {
      this.hover = null;
      this.callbacks.onHover(null);
    }
    this.hoverHoles = new Set();
    this.resize();
    this.refreshColors();
  }

  /** 開いた形の面の中の穴・外周の縁を作る（色と中身は refreshColors で入れる）。 */
  private buildHoles(): void {
    const make = (depthTest: boolean, width: number, order: number) => {
      const line = new LineSegments2(new LineSegmentsGeometry(), new LineMaterial({ linewidth: width, vertexColors: true, depthTest }));
      line.renderOrder = order;
      line.visible = false;
      this.scene.add(line);
      return line;
    };
    for (const kind of LOOP_KINDS) {
      const geom = kind === 'hole' ? this.data.holes : this.data.outers;
      const positions = decodeFloat32(geom?.positions);
      if (!geom || !positions.length || !this.loopItems(kind).length) continue;
      // 縁はふつうに奥行きを見て描き、選択・ホバー中のものは形に隠れないよう手前に重ねる。
      this.loops[kind] = { positions, ranges: geom.ranges, lines: make(true, HOLE_LINE_WIDTH, 2), highlight: make(false, HIGHLIGHT_LINE_WIDTH, 3) };
    }
  }

  private loopItems(kind: CadLoopKind) {
    return (kind === 'hole' ? this.data.holeList : this.data.outerList) ?? [];
  }

  /** 穴にマウスを乗せたとき、同じ向きとしてまとめる法線の角度差（度）。 */
  setHoleAngle(deg: number): void {
    this.holeAngle = Number.isFinite(deg) ? Math.max(0, deg) : 3;
    this.forEachModel(() => {
      this.updateHoverHoles();
      this.refreshColors();
    });
  }

  /** 穴をまとめるときの穴サイズ誤差（モデルの単位。null で使わない。cadData の holeGroup）。 */
  setHoleSizeTolerance(tol: number | null): void {
    this.holeSizeTol = tol !== null && Number.isFinite(tol) && tol >= 0 ? tol : null;
    this.forEachModel(() => {
      this.updateHoverHoles();
      this.refreshColors();
    });
  }

  /** 穴 id と同じ向き（・穴サイズ誤差の範囲）の穴（隠しているものを除く）。 */
  holeGroupOf(id: number): number[] {
    return holeGroup(this.data, id, this.holeAngle, this.holeSizeTol).filter((i) => this.visible('hole', i));
  }

  /** エッジ id の表示用の折れ線の点（点とエッジの法線距離に使う）。 */
  edgePoints(id: number): Vec3[] {
    const range = this.data.edges.ranges[id];
    const pos = this.edgePositions;
    if (!range || !pos) return [];
    const [s, n] = range;
    const out: Vec3[] = [];
    for (let k = 0; k < n; k++) {
      const a = (s + k) * 6;
      const p: Vec3 = [pos[a], pos[a + 1], pos[a + 2]];
      const last = out[out.length - 1];
      if (!last || last[0] !== p[0] || last[1] !== p[1] || last[2] !== p[2]) out.push(p);
      out.push([pos[a + 3], pos[a + 4], pos[a + 5]]);
    }
    return out;
  }

  private updateHoverHoles(): void {
    const h = this.hover;
    this.hoverHoles = h && h.kind === 'hole' ? new Set(this.holeGroupOf(h.id)) : new Set();
  }

  /**
   * ローカル座標系にする（null でワールドに戻す）。視点のボタン・左下の軸がその向きになり、原点に X'・Y'・Z' の軸を描く。
   */
  setLocalAxis(axis: CadLocalAxis | null): void {
    this.localAxis = axis;
    if (this.localAxes) {
      this.scene.remove(this.localAxes);
      this.localAxes.traverse((o) => {
        const m = o as THREE.Mesh;
        m.geometry?.dispose();
        const mat = m.material as THREE.Material | undefined;
        (mat as THREE.SpriteMaterial | undefined)?.map?.dispose();
        mat?.dispose();
      });
      this.localAxes = null;
      this.localAxesLine = null;
    }
    this.gizmoAxes.matrixAutoUpdate = false;
    this.gizmoAxes.matrix.copy(this.basis());
    this.gizmoAxes.matrixWorldNeedsUpdate = true;
    if (axis) {
      const len = this.radius * 0.5;
      const o = new THREE.Vector3(...axis.origin);
      const dirs = [axis.x, axis.y, axis.z].map((d) => new THREE.Vector3(...d));
      const group = new THREE.Group();
      const geometry = new LineSegmentsGeometry();
      geometry.setPositions(dirs.flatMap((d) => [o.x, o.y, o.z, o.x + d.x * len, o.y + d.y * len, o.z + d.z * len]));
      const rgb = AXIS_COLORS.map((c) => new THREE.Color(c));
      geometry.setColors(rgb.flatMap((c) => [c.r, c.g, c.b, c.r, c.g, c.b]));
      const material = new LineMaterial({ linewidth: 3, vertexColors: true, depthTest: false, transparent: true, opacity: 0.95 });
      material.resolution.set(Math.max(this.container.clientWidth, 1), Math.max(this.container.clientHeight, 1));
      const line = new LineSegments2(geometry, material);
      line.renderOrder = 2;
      group.add(line);
      LOCAL_AXIS_LABELS.forEach((text, i) => {
        const sprite = axisLabel(text, AXIS_COLORS[i], false);
        if (!sprite) return;
        sprite.position.copy(o).addScaledVector(dirs[i], len * 1.1);
        sprite.scale.set(0.04, 0.04, 1);
        sprite.renderOrder = 2;
        group.add(sprite);
      });
      this.localAxes = group;
      this.localAxesLine = line;
      this.scene.add(group);
    }
    this.requestRender();
  }

  /** 今の座標系の向き（列がローカルの X・Y・Z のワールドでの向き）。ワールドなら単位行列。 */
  private basis(): THREE.Matrix4 {
    const a = this.localAxis;
    const m = new THREE.Matrix4();
    if (a) m.makeBasis(new THREE.Vector3(...a.x), new THREE.Vector3(...a.y), new THREE.Vector3(...a.z));
    return m;
  }

  private buildPivotMarker(): void {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(new Float32Array(3), 3));
    const material = new THREE.PointsMaterial({ size: 11, sizeAttenuation: false, color: 0xe5484d, depthTest: false, transparent: true });
    this.pivotMarker = new THREE.Points(geometry, material);
    this.pivotMarker.renderOrder = 4;
    this.pivotMarker.visible = false;
    this.scene.add(this.pivotMarker);
  }

  /**
   * 空間の原点に XYZ 軸を作る。長さはモデルの大きさの半分（原点がモデルから離れていても見える長さ）。
   * 線は太線（WebGL の通常の線は 1px 固定）、ラベルは距離によらず同じ大きさで描く。形に隠れないよう手前に重ねる。
   */
  private buildOriginAxes(): void {
    const len = this.radius * 0.5;
    const group = new THREE.Group();
    const geometry = new LineSegmentsGeometry();
    geometry.setPositions([0, 0, 0, len, 0, 0, 0, 0, 0, 0, len, 0, 0, 0, 0, 0, 0, len]);
    const rgb = AXIS_COLORS.map((c) => new THREE.Color(c));
    geometry.setColors(rgb.flatMap((c) => [c.r, c.g, c.b, c.r, c.g, c.b]));
    const line = new LineSegments2(geometry, new LineMaterial({ linewidth: 2, vertexColors: true, depthTest: false, transparent: true, opacity: 0.85 }));
    line.renderOrder = 2;
    group.add(line);
    const tips = [new THREE.Vector3(len * 1.08, 0, 0), new THREE.Vector3(0, len * 1.08, 0), new THREE.Vector3(0, 0, len * 1.08)];
    AXIS_LABELS.forEach((text, i) => {
      const sprite = axisLabel(text, AXIS_COLORS[i], false);
      if (!sprite) return;
      sprite.position.copy(tips[i]);
      sprite.scale.set(0.035, 0.035, 1);
      sprite.renderOrder = 2;
      group.add(sprite);
    });
    this.originAxes = group;
    this.originAxesLine = line;
    this.scene.add(group);
  }

  /**
   * 前の版からの変化を半透明で重ねる（緑 = 増えた部分、赤 = 削った部分）。削った部分は今の形の中や外にあるので、
   * 隠れないよう奥行きの判定をせず手前に重ねる。
   */
  private buildDiffOverlay(): void {
    const diff = this.data.diff;
    if (!diff) return;
    const group = new THREE.Group();
    for (const [tris, color] of [
      [diff.added, '#30a46c'],
      [diff.removed, '#e5484d']
    ] as const) {
      if (!tris) continue;
      const indices = decodeUint32(tris.indices);
      if (!indices.length) continue;
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.BufferAttribute(decodeFloat32(tris.positions), 3));
      geometry.setIndex(new THREE.BufferAttribute(indices, 1));
      const material = new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.45, depthTest: false, depthWrite: false, side: THREE.DoubleSide });
      const mesh = new THREE.Mesh(geometry, material);
      mesh.renderOrder = 2;
      group.add(mesh);
    }
    if (!group.children.length) return;
    this.diffOverlay = group;
    this.scene.add(group);
  }

  /** 前の版からの変化があるか（ビューアは「差分」ボタンを出す）。 */
  hasDiffOverlay(): boolean {
    return this.diffOverlay !== null;
  }

  /** 前の版からの変化の重ね表示を見せる・隠す。 */
  setDiffVisible(on: boolean): void {
    if (this.diffOverlay) this.diffOverlay.visible = on;
    this.requestRender();
  }

  /** 原点の XYZ 軸を見せる・隠す。 */
  setOriginAxesVisible(on: boolean): void {
    if (this.originAxes) this.originAxes.visible = on;
    this.requestRender();
  }

  /** 計測の線・点の印・マウスを乗せている点の印を作る（中身は setMeasureOverlay で入れる）。形に隠れないよう手前に重ねる。 */
  private buildMeasureOverlay(): void {
    const lineMaterial = new LineMaterial({ linewidth: MEASURE_LINE_WIDTH, color: MEASURE_COLOR, depthTest: false, transparent: true });
    this.measureLines = new LineSegments2(new LineSegmentsGeometry(), lineMaterial);
    this.measureLines.renderOrder = 5;
    this.measureLines.visible = false;
    this.scene.add(this.measureLines);
    const points = (size: number, color: string) => {
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.BufferAttribute(new Float32Array(3), 3));
      const p = new THREE.Points(geometry, new THREE.PointsMaterial({ size, sizeAttenuation: false, color, depthTest: false, transparent: true }));
      p.renderOrder = 5;
      p.visible = false;
      this.scene.add(p);
      return p;
    };
    this.measurePoints = points(7, MEASURE_COLOR);
    this.measureHoverMarker = points(10, this.colors.hover);
    // 計測は比較モデル（② ③ ④）の上でもできるので、線・点の印はどの画面にも出す。
    this.measureLines.layers.enableAll();
    this.measurePoints.layers.enableAll();
    this.measureHoverMarker.layers.enableAll();
    this.datumLines = new LineSegments2(
      new LineSegmentsGeometry(),
      new LineMaterial({ linewidth: MEASURE_LINE_WIDTH, color: DATUM_COLOR, depthTest: false, transparent: true })
    );
    this.datumLines.renderOrder = 5;
    this.datumLines.visible = false;
    this.scene.add(this.datumLines);
    this.datumPoints = points(9, DATUM_COLOR);
  }

  /** データムを拾うモードにする（null でやめる）。point はクリックした点、hole は穴（穴の縁・円のエッジ・円筒面）を拾う。 */
  setDatumPicking(kind: 'point' | 'hole' | null): void {
    this.datumPicking = kind;
    this.renderer.domElement.classList.toggle('cad-viewer-point-picking', kind !== null);
    if (kind !== null) this.setBoxMode('off');
    this.setHoverMarker(null);
  }

  /** 設定したデータムの印（点・穴の中心と、穴にはピンの直径の円）と名前を重ねて描く。 */
  setDatumOverlay(marks: DatumMark[], opts: DatumOverlayOptions = {}): void {
    const segs: number[] = [];
    const pts: number[] = [];
    for (const l of this.datumLabels) l.el.remove();
    this.datumLabels = [];
    this.buildFixtures(opts.fixtures ? marks : [], opts.padRadius ?? 0);
    for (const m of marks) {
      const d = m.datum;
      let at: Vec3;
      let text = m.name;
      if (d.type === 'point') {
        at = d.point;
      } else {
        at = d.center;
        text = `${m.name} ⌀${fmtLabel(d.pin)}`;
        const a = new THREE.Vector3(...d.axis).normalize();
        const h = Math.abs(a.x) < 0.9 ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(0, 1, 0);
        const u = new THREE.Vector3().crossVectors(a, h).normalize();
        const v = new THREE.Vector3().crossVectors(a, u);
        const c = new THREE.Vector3(...d.center);
        const r = d.pin / 2;
        const on = (k: number) => {
          const t = (2 * Math.PI * k) / DATUM_CIRCLE_SEGMENTS;
          return c.clone().addScaledVector(u, r * Math.cos(t)).addScaledVector(v, r * Math.sin(t));
        };
        for (let k = 0; k < DATUM_CIRCLE_SEGMENTS; k++) {
          const p = on(k);
          const q = on(k + 1);
          segs.push(p.x, p.y, p.z, q.x, q.y, q.z);
        }
        // 丸以外の穴は、ピンの円に加えて穴の形の輪郭も描く（ピンがどの向きにどれだけ動けるかが見える）。
        if (d.profile) {
          const px = new THREE.Vector3(...d.profile.xDirection);
          px.addScaledVector(a, -px.dot(a)).normalize();
          const py = new THREE.Vector3().crossVectors(a, px);
          const outline = profileOutline2d(d.profile).map(([x, y]) => c.clone().addScaledVector(px, x).addScaledVector(py, y));
          outline.forEach((p, k) => {
            const q = outline[(k + 1) % outline.length];
            segs.push(p.x, p.y, p.z, q.x, q.y, q.z);
          });
        }
      }
      pts.push(...at);
      const el = document.createElement('div');
      el.className = 'cad-viewer-measure-label cad-viewer-datum-label';
      // 拘束できなかった比較モデルを「✕②③」のように添える（1 画面ではピン・クランプの色だけではどのモデルか分からないので）。
      const failed = (m.failed ?? []).filter((k) => k >= 1 && k <= 3);
      if (failed.length) {
        text += ` ✕${failed.map((k) => MODEL_MARKS[k]).join('')}`;
        el.classList.add('failed');
      }
      el.textContent = text;
      this.labelLayer.appendChild(el);
      this.datumLabels.push({ el, at: new THREE.Vector3(...at), text, color: DATUM_COLOR });
    }
    if (this.datumLines) {
      this.datumLines.geometry.dispose();
      const g = new LineSegmentsGeometry();
      if (segs.length) g.setPositions(segs);
      this.datumLines.geometry = g;
      this.datumLines.visible = segs.length > 0;
    }
    if (this.datumPoints) {
      this.datumPoints.geometry.dispose();
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(pts.length ? pts : [0, 0, 0]), 3));
      this.datumPoints.geometry = g;
      this.datumPoints.visible = pts.length > 0;
    }
    this.requestRender();
  }

  /**
   * ピン・クランプを形で描く（marks が空なら消す）。座標は ① の座標（比較モデルは ① の座標へ合わせて描くので、
   * どの画面でも同じ所に出る）。レイヤー 0〜3 にモデルごとの組（その画面のモデルで拘束できなかったものを赤）、
   * FIXTURE_SUMMARY_LAYER に 1 画面のときの組（どれかの比較モデルで拘束できなかったものを赤）を作る。当たり判定はしない。
   */
  private buildFixtures(marks: DatumMark[], padRadius: number): void {
    for (const g of this.fixtureGroups) {
      this.scene.remove(g);
      g.traverse((o) => {
        const mesh = o as THREE.Mesh;
        if (mesh.isMesh) {
          mesh.geometry.dispose();
          (mesh.material as THREE.Material).dispose();
        }
      });
    }
    this.fixtureGroups = [];
    if (!marks.length) return;
    const R = padRadius > 0 ? padRadius : 2 * this.radius * FIXTURE_PAD_RATIO;
    const up = new THREE.Vector3(0, 1, 0);
    const layers = [0, 1, 2, 3, FIXTURE_SUMMARY_LAYER];
    for (const layer of layers) {
      const group = new THREE.Group();
      for (const m of marks) {
        const failed = (m.failed ?? []).filter((k) => k >= 1 && k <= 3);
        const red = layer === FIXTURE_SUMMARY_LAYER ? failed.length > 0 : failed.includes(layer);
        const material = new THREE.MeshStandardMaterial({
          color: red ? FIXTURE_FAILED_COLOR : FIXTURE_COLOR,
          roughness: 0.45,
          metalness: 0.2,
          transparent: true,
          opacity: 0.85
        });
        const add = (geometry: THREE.BufferGeometry, at: THREE.Vector3, dir: THREE.Vector3) => {
          const mesh = new THREE.Mesh(geometry, material.clone());
          mesh.quaternion.setFromUnitVectors(up, dir);
          mesh.position.copy(at);
          mesh.raycast = () => {};
          mesh.renderOrder = 4;
          mesh.layers.set(layer);
          group.add(mesh);
        };
        const d = m.datum;
        if (d.type === 'hole') {
          // 丸ピン: 穴の軸に沿って穴の中心を通る円柱と、片側のつば。
          const a = new THREE.Vector3(...d.axis).normalize();
          const c = new THREE.Vector3(...d.center);
          const r = Math.max(d.pin / 2, this.radius * 1e-4);
          const len = Math.max(6 * r, R * 1.5);
          add(new THREE.CylinderGeometry(r, r, len, 32), c, a);
          add(new THREE.CylinderGeometry(r * 1.8, r * 1.8, r * 0.5, 32), c.clone().addScaledVector(a, -len / 2), a);
        } else {
          // クランプ: 当て面（半径 R の円盤）を面の外側に置き、外へ向かう軸を付ける。
          const p = new THREE.Vector3(...d.point);
          const n = this.datumNormal(d.point, d.normal);
          const t = R * 0.15;
          add(new THREE.CylinderGeometry(R, R, t, 40), p.clone().addScaledVector(n, t / 2), n);
          add(new THREE.CylinderGeometry(R * 0.3, R * 0.3, R * 2, 24), p.clone().addScaledVector(n, t + R), n);
        }
        material.dispose();
      }
      group.visible = false;
      this.scene.add(group);
      this.fixtureGroups.push(group);
    }
  }

  /** 点のデータムのクランプの向き（① の面の外向きの法線）。拾ったときの法線が無ければ、いちばん近い頂点の法線。 */
  private datumNormal(point: Vec3, normal?: Vec3): THREE.Vector3 {
    if (normal && Math.hypot(...normal) > 0) return new THREE.Vector3(...normal).normalize();
    const g = this.mesh?.geometry as THREE.BufferGeometry | undefined;
    const pos = g?.getAttribute('position') as THREE.BufferAttribute | undefined;
    const nor = g?.getAttribute('normal') as THREE.BufferAttribute | undefined;
    if (pos && nor) {
      let best = -1;
      let bd = Infinity;
      for (let i = 0; i < pos.count; i++) {
        const dx = pos.getX(i) - point[0];
        const dy = pos.getY(i) - point[1];
        const dz = pos.getZ(i) - point[2];
        const dd = dx * dx + dy * dy + dz * dz;
        if (dd < bd) {
          bd = dd;
          best = i;
        }
      }
      if (best >= 0) {
        const v = new THREE.Vector3(nor.getX(best), nor.getY(best), nor.getZ(best));
        if (v.lengthSq() > 0) return v.normalize();
      }
    }
    return new THREE.Vector3(0, 0, 1);
  }

  /**
   * データムを拾うモードで、今の位置で拾うもの。点はクリックした面・エッジ・頂点の上の点。穴は、穴の縁（開いた形の
   * holeList）・円のエッジ・円筒面の順に探し、中心・軸・径を返す（円筒面の中心はクリックした点を軸へ写した点）。
   */
  private datumPickAt(clientX: number, clientY: number): DatumScenePick | null {
    if (this.datumPicking === 'point') {
      // データムは ① の上の点（呼ぶ側が withPick(0) で ① を入れている）。pointAt は重ねた ②③④ の点も返すので使わない。
      const p = this.basePointAt(clientX, clientY);
      if (!p) return null;
      // クランプの向き: クリックした面の法線（basePointAt が光線を置いたまま。面に当たらなければ近い頂点の法線を後で使う）。
      const hit = this.mesh ? this.raycaster.intersectObject(this.mesh, false).find((x) => x.face) : undefined;
      let normal: Vec3 | undefined;
      if (hit?.face && this.mesh) {
        const n = hit.face.normal.clone().transformDirection(this.mesh.matrixWorld);
        // 裏から見た面なら向きを返す（クランプは見ている側に出す）。
        if (n.dot(this.raycaster.ray.direction) > 0) n.negate();
        normal = [n.x, n.y, n.z];
      }
      return { type: 'point', point: [p.x, p.y, p.z], ...(normal ? { normal } : {}) };
    }
    const hole = this.data.holeList?.length ? this.pickAt(clientX, clientY, 'hole') : null;
    if (hole) {
      const info = this.data.holeList?.[hole.id];
      // 閉じた形の穴の口（src/cad/topology.py の _closed_loops）は、その穴（features）の形で拾う。
      const feat = typeof info?.feature === 'string' ? this.data.features?.find((f) => f.id === info.feature) : undefined;
      const got = feat ? this.featureDatum(feat, asVec3(info?.center) ? new THREE.Vector3(...asVec3(info!.center)!) : null) : null;
      if (got) return got;
      const c = asVec3(info?.center);
      const n = unit(asVec3(info?.normal) ?? [0, 0, 0]);
      const dia = typeof info?.diameter === 'number' ? info.diameter : null;
      if (c && n && dia) return { type: 'hole', center: c, axis: n, diameter: dia };
    }
    const edge = this.pickAt(clientX, clientY, 'edge');
    // 穴（src/cad/features.py・profile_holes.py）の壁の面・口の縁のエッジなら、その穴の形で拾う（四角・正多角形・メッシュの丸穴も）。
    const edgeInfo = edge ? this.data.edgeList[edge.id] : undefined;
    const edgeFaces = Array.isArray(edgeInfo?.faces) ? (edgeInfo.faces as number[]) : [];
    const face0 = this.pickAt(clientX, clientY, 'face');
    for (const fid of [...(face0 ? [face0.id] : []), ...edgeFaces]) {
      const featId = this.data.faces[fid]?.feature;
      const feat = typeof featId === 'string' ? this.data.features?.find((f) => f.id === featId) : undefined;
      const got = feat?.type === 'hole' ? this.featureDatum(feat, this.basePointAt(clientX, clientY)) : null;
      if (got) return got;
    }
    if (edge) {
      const info = this.data.edgeList[edge.id];
      const c = asVec3(info?.circleCenter);
      const a = unit(asVec3(info?.axisDirection) ?? [0, 0, 0]);
      if (info?.geomType === 'CIRCLE' && c && a && typeof info.radius === 'number') return { type: 'hole', center: c, axis: a, diameter: info.radius * 2 };
    }
    const face = face0;
    if (face) {
      const info = this.data.faces[face.id];
      const o = asVec3(info?.axisOrigin);
      const a = unit(asVec3(info?.axisDirection) ?? [0, 0, 0]);
      const p = this.basePointAt(clientX, clientY);
      if (info?.geomType === 'CYLINDER' && o && a && p && typeof info.radius === 'number') {
        const t = (p.x - o[0]) * a[0] + (p.y - o[1]) * a[1] + (p.z - o[2]) * a[2];
        return { type: 'hole', center: [o[0] + a[0] * t, o[1] + a[1] * t, o[2] + a[2] * t], axis: a, diameter: info.radius * 2 };
      }
    }
    return null;
  }

  /**
   * 穴の一覧（features）の穴を基準穴にする。中心はクリックした点を穴の軸へ写した点（点が無ければ口の中心）。
   * 丸以外は形（profile）を付け、径は中心に置ける一番大きい円の直径にする。
   */
  private featureDatum(feat: CadFeature, at: THREE.Vector3 | null): DatumScenePick | null {
    const s = asVec3(feat.axisStart);
    const a = unit(asVec3(feat.axisDirection) ?? [0, 0, 0]);
    if (!s || !a) return null;
    const t = at ? (at.x - s[0]) * a[0] + (at.y - s[1]) * a[1] + (at.z - s[2]) * a[2] : 0;
    const center: Vec3 = [s[0] + a[0] * t, s[1] + a[1] * t, s[2] + a[2] * t];
    const profile = datumProfileOf(feat);
    const dia = profile ? feat.inscribedDiameter : (feat.diameter ?? feat.inscribedDiameter);
    if (typeof dia !== 'number' || !(dia > 0)) return null;
    return profile ? { type: 'hole', center, axis: a, diameter: dia, profile } : { type: 'hole', center, axis: a, diameter: dia };
  }

  /**
   * 計測のモードにする（null でやめる）。計測の間は、クリックで選択せずに点・要素を onMeasurePick で返し、
   * 範囲選択もしない（左ドラッグは回転）。
   */
  /** 今の計測でこれまでに拾った点の数（何を拾うかが点ごとに違う計測のため。CadViewerBar が pending の数を渡す）。 */
  setMeasureStep(n: number): void {
    this.measureStep = Math.max(0, n);
  }

  /** 計測で、今の位置で拾うのが（要素でなく）点か。マウスを乗せた点に印を出すかに使う。 */
  private measureWantsPoint(): boolean {
    const tool = this.measureTool;
    return tool === 'point' || tool === 'distance' || tool === 'arc3' || (tool === 'pointEdge' && this.measureStep === 0);
  }

  setMeasureTool(tool: MeasureTool | null): void {
    this.measureTool = tool;
    this.renderer.domElement.classList.toggle('cad-viewer-measuring', tool !== null);
    if (tool !== null) this.setBoxMode('off');
    this.hover = null;
    this.hoverHoles = new Set();
    this.setHoverMarker(null);
    this.refreshColors();
  }

  /** 計測の結果（draws）と、計測の途中で拾った点（pending）を重ねて描く。文字には 1 から番号を付ける。 */
  setMeasureOverlay(draws: MeasureDraw[], pending: Vec3[]): void {
    const segs = draws.flatMap((d) => d.segments);
    if (this.measureLines) {
      this.measureLines.geometry.dispose();
      const g = new LineSegmentsGeometry();
      if (segs.length) g.setPositions(segs.flat());
      this.measureLines.geometry = g;
      this.measureLines.visible = segs.length > 0;
    }
    const pts = [...draws.flatMap((d) => d.points), ...pending];
    if (this.measurePoints) {
      this.measurePoints.geometry.dispose();
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(pts.length ? pts.flat() : [0, 0, 0]), 3));
      this.measurePoints.geometry = g;
      this.measurePoints.visible = pts.length > 0;
    }
    for (const l of this.measureLabels) {
      l.el.remove();
      l.leader?.remove();
    }
    this.measureLabels = draws.map((d, i) => {
      const el = document.createElement('div');
      el.className = 'cad-viewer-measure-label';
      const text = `${i + 1}: ${d.label}`;
      el.textContent = text;
      this.labelLayer.appendChild(el);
      let leader: SVGLineElement | undefined;
      if (d.leader) {
        leader = document.createElementNS('http://www.w3.org/2000/svg', 'line');
        leader.setAttribute('class', 'cad-viewer-measure-leader');
        this.measureSvg.appendChild(leader);
      }
      return { el, at: new THREE.Vector3(...d.labelAt), text, leader };
    });
    this.requestRender();
  }

  private setHoverMarker(p: Vec3 | null): void {
    const m = this.measureHoverMarker;
    if (!m) return;
    if (p) {
      const attr = m.geometry.getAttribute('position') as THREE.BufferAttribute;
      attr.setXYZ(0, p[0], p[1], p[2]);
      attr.needsUpdate = true;
      m.geometry.computeBoundingSphere();
    }
    if (m.visible !== !!p || p) {
      m.visible = !!p;
      this.requestRender();
    }
  }

  /** 計測の文字を、各点の今の画面上の位置へ動かす（描くたびに呼ぶ）。 */
  private placeMeasureLabels(): void {
    const pane = this.measureLabelPane();
    this.labelLayer.style.display = pane ? '' : 'none';
    if (!pane || (!this.measureLabels.length && !this.datumLabels.length)) return;
    const { x: ox, y: oy, w, h } = pane;
    this.measureSvg.setAttribute('width', String(this.container.clientWidth));
    this.measureSvg.setAttribute('height', String(this.container.clientHeight));
    const v = new THREE.Vector3();
    for (const l of [...this.measureLabels, ...this.datumLabels]) {
      v.copy(l.at).project(this.camera);
      const x = ox + ((v.x + 1) / 2) * w;
      const y = oy + ((1 - v.y) / 2) * h;
      const leader = l.leader;
      if (leader) {
        // 点の右上へ離して文字の左下の角を置き、点からそこまで引き出し線を引く。
        const ex = x + MEASURE_LEADER_PIXELS;
        const ey = y - MEASURE_LEADER_PIXELS;
        leader.setAttribute('x1', String(x));
        leader.setAttribute('y1', String(y));
        leader.setAttribute('x2', String(ex));
        leader.setAttribute('y2', String(ey));
        l.el.style.transform = `translate(${ex}px, ${ey}px) translate(0, -100%)`;
      } else {
        l.el.style.transform = `translate(${x}px, ${y}px) translate(-50%, -50%)`;
      }
    }
  }

  /**
   * PMI の 3D ラベルを出す（空の配列で消す）。ラベルは指す要素（面の中心・エッジの中ほど・部品の面の中心）の
   * 平均の点から、モデルの中心から外へ向かう向きに少し離して出し、引き出し線でつなぐ。指す要素がすべて隠れて
   * いるラベルは出さない。クリックすると onPmiClick（指す要素を選ぶ）。
   * ファイルに図形（線分で書かれた文字・引き出し線）がある PMI は、その線も描く（CAD で見えるのと同じ注記）。
   */
  setPmiLabels(labels: PmiLabel[]): void {
    this.pmiInput = labels;
    for (const l of this.pmiLabels) {
      l.el.remove();
      l.line.remove();
    }
    this.pmiLabels = [];
    const positions: number[] = [];
    const c = new THREE.Color(this.colors.pmi);
    labels.forEach((label) => {
      const anchor = this.anchorOf(label.targets);
      // 指す要素がすべて隠れた PMI は図形も出さない（何も指さない注記は出す）。
      if (label.graphic?.length && (anchor || !label.targets.length)) {
        const n = Math.floor(label.graphic.length / 3) * 3;
        for (let k = 0; k < n; k++) positions.push(label.graphic[k]);
      }
      if (!anchor || label.graphicOnly) return;
      const el = document.createElement('div');
      el.className = `cad-viewer-pmi-label cad-viewer-pmi-${label.kind}`;
      el.textContent = label.text;
      el.title = label.text;
      el.addEventListener('click', (e) => {
        e.stopPropagation();
        this.callbacks.onPmiClick?.(label.id);
      });
      el.addEventListener('pointerdown', (e) => e.stopPropagation());
      const line = document.createElementNS('http://www.w3.org/2000/svg', 'line');
      line.setAttribute('class', `cad-viewer-pmi-leader cad-viewer-pmi-${label.kind}`);
      this.pmiSvg.appendChild(line);
      this.pmiLayer.appendChild(el);
      this.pmiLabels.push({ ...label, el, line, anchor, reach: PMI_LEADER_PIXELS });
    });
    this.setPmiGraphic(positions, c);
    this.requestRender();
  }

  /** PMI の図形の線分を描き直す（空なら消す）。 */
  private setPmiGraphic(positions: number[], color: THREE.Color): void {
    if (this.pmiGraphic) {
      this.scene.remove(this.pmiGraphic);
      this.pmiGraphic.geometry.dispose();
      (this.pmiGraphic.material as LineMaterial).dispose();
      this.pmiGraphic = null;
    }
    if (positions.length < 6) return;
    const geometry = new LineSegmentsGeometry();
    geometry.setPositions(positions);
    const material = new LineMaterial({ linewidth: PMI_GRAPHIC_LINE_WIDTH, color, depthTest: false, transparent: true });
    material.resolution.set(Math.max(this.container.clientWidth, 1), Math.max(this.container.clientHeight, 1));
    this.pmiGraphic = new LineSegments2(geometry, material);
    this.pmiGraphic.renderOrder = 3;
    this.scene.add(this.pmiGraphic);
  }

  /** 要素の並びの上の代表の点（面は中心、エッジは折れ線の中ほど、部品はその面の中心の平均）。見えている要素だけ。 */
  private anchorOf(targets: CadSelection[]): THREE.Vector3 | null {
    const sum = new THREE.Vector3();
    let n = 0;
    const addFace = (id: number) => {
      const c = this.data.faces[id]?.center;
      if (Array.isArray(c) && c.length === 3) {
        sum.add(new THREE.Vector3(c[0], c[1], c[2]));
        n++;
      }
    };
    for (const t of targets) {
      if (t.kind !== 'part' && !this.shown(t.kind, t.id)) continue;
      if (t.kind === 'face') addFace(t.id);
      else if (t.kind === 'edge') {
        const pts = this.edgePoints(t.id);
        if (pts.length) {
          const m = pts[Math.floor(pts.length / 2)];
          sum.add(new THREE.Vector3(m[0], m[1], m[2]));
          n++;
        }
      } else if (t.kind === 'part' && !this.partHidden(t.id)) {
        this.data.faces.forEach((f, id) => {
          if (f.part === t.id) addFace(id);
        });
      }
    }
    return n ? sum.multiplyScalar(1 / n) : null;
  }

  /** PMI のラベルと引き出し線を、今の画面上の位置へ動かす（描くたびに呼ぶ）。 */
  private placePmiLabels(): void {
    const pane = this.labelPane();
    this.pmiLayer.style.display = pane ? '' : 'none';
    if (!pane || !this.pmiLabels.length) return;
    const { x: ox, y: oy, w, h } = pane;
    this.pmiSvg.setAttribute('width', String(this.container.clientWidth));
    this.pmiSvg.setAttribute('height', String(this.container.clientHeight));
    for (const l of this.pmiLayout(w, h)) {
      l.label.el.style.transform = `translate(${ox + l.x}px, ${oy + l.y}px) translate(-50%, -50%)`;
      l.label.line.setAttribute('x1', String(ox + l.ax));
      l.label.line.setAttribute('y1', String(oy + l.ay));
      l.label.line.setAttribute('x2', String(ox + l.x));
      l.label.line.setAttribute('y2', String(oy + l.y));
    }
  }

  /**
   * PMI のラベルの画面上の位置（CSS ピクセル）。ax, ay は指す点、x, y は文字の中心。
   * 先に置いたラベルに重なるときは、引き出しを伸ばし、それでも重なれば引き出しの向きと直角に左右へずらす。
   */
  private pmiLayout(w: number, h: number): { label: PmiLabelView; ax: number; ay: number; x: number; y: number }[] {
    const placed: { x0: number; y0: number; x1: number; y1: number }[] = [];
    const hits = (r: { x0: number; y0: number; x1: number; y1: number }) =>
      placed.some((p) => r.x0 < p.x1 && r.x1 > p.x0 && r.y0 < p.y1 && r.y1 > p.y0);
    return this.pmiPositions(w, h).map((p) => {
      const l = p.label;
      if (l.w === undefined || l.h === undefined || !l.w) {
        l.w = l.el.offsetWidth;
        l.h = l.el.offsetHeight;
      }
      const hw = (l.w ?? 0) / 2 + PMI_LABEL_GAP;
      const hh = (l.h ?? 0) / 2 + PMI_LABEL_GAP;
      const rect = (x: number, y: number) => ({ x0: x - hw, y0: y - hh, x1: x + hw, y1: y + hh });
      let best = { x: p.ax + p.dx * l.reach, y: p.ay + p.dy * l.reach };
      for (let t = 0; t < PMI_LAYOUT_TRIES; t++) {
        // t = 0, 1, 2 は同じ長さで「まっすぐ・左・右」、以降は長さを 1 段ずつ伸ばして繰り返す。
        const step = Math.floor(t / 3);
        const side = [0, 1, -1][t % 3] * (step + 1) * (hh * 2);
        const r = l.reach + step * PMI_LEADER_STEP_PIXELS;
        const cand = { x: p.ax + p.dx * r - p.dy * side, y: p.ay + p.dy * r + p.dx * side };
        if (!hits(rect(cand.x, cand.y))) {
          best = cand;
          break;
        }
      }
      placed.push(rect(best.x, best.y));
      return { label: l, ax: p.ax, ay: p.ay, x: best.x, y: best.y };
    });
  }

  /** PMI のラベルの指す点（画面上）と、引き出す向き（モデルの中心から外向き、単位ベクトル）。 */
  private pmiPositions(w: number, h: number): { label: PmiLabelView; ax: number; ay: number; dx: number; dy: number }[] {
    const v = new THREE.Vector3();
    const c = new THREE.Vector3().copy(this.center).project(this.camera);
    const cx = ((c.x + 1) / 2) * w;
    const cy = ((1 - c.y) / 2) * h;
    return this.pmiLabels.map((label, i) => {
      v.copy(label.anchor).project(this.camera);
      const ax = ((v.x + 1) / 2) * w;
      const ay = ((1 - v.y) / 2) * h;
      let dx = ax - cx;
      let dy = ay - cy;
      const len = Math.hypot(dx, dy);
      if (len < 1) {
        // モデルの中心に重なる点は、番号ごとに向きを変えて引き出す。
        const a = (i * 2.4) % (Math.PI * 2);
        dx = Math.cos(a);
        dy = Math.sin(a);
      } else {
        dx /= len;
        dy /= len;
      }
      return { label, ax, ay, dx, dy };
    });
  }

  /** PMI のラベル（HTML で重ねているので WebGL の画面には入らない）を、撮った画面にも描く。k は CSS ピクセルからの倍率。 */
  private drawPmiLabels(ctx: CanvasRenderingContext2D, k: number): void {
    const pane = this.labelPane();
    if (!pane || !this.pmiLabels.length) return;
    const { w, h } = pane;
    ctx.save();
    ctx.translate(pane.x * k, pane.y * k);
    const size = Math.max(9, Math.round(11 * Math.max(k, 0.75)));
    ctx.font = `600 ${size}px sans-serif`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    const color = this.colors.pmi;
    const bg = new THREE.Color(this.colors.background);
    // styles.css の .cad-viewer-pmi-label と同じ、背景色の薄い塗り。
    const fill = `rgba(${Math.round(bg.r * 255)}, ${Math.round(bg.g * 255)}, ${Math.round(bg.b * 255)}, 0.35)`;
    for (const l of this.pmiLayout(w, h)) {
      ctx.strokeStyle = color;
      ctx.lineWidth = Math.max(1, k);
      ctx.beginPath();
      ctx.moveTo(l.ax * k, l.ay * k);
      ctx.lineTo(l.x * k, l.y * k);
      ctx.stroke();
      const tw = ctx.measureText(l.label.text).width + size * 0.8;
      ctx.fillStyle = fill;
      ctx.fillRect(l.x * k - tw / 2, l.y * k - size * 0.75, tw, size * 1.5);
      ctx.strokeRect(l.x * k - tw / 2, l.y * k - size * 0.75, tw, size * 1.5);
      ctx.fillStyle = color;
      ctx.fillText(l.label.text, l.x * k, l.y * k);
    }
    ctx.restore();
  }

  /** 左下の XYZ 軸（X 赤・Y 緑・Z 青、ラベル付き）を作る。 */
  private addAxes(): void {
    this.gizmoScene.add(this.gizmoAxes);
    this.gizmoAxes.add(new THREE.AxesHelper(1));
    const pos = [new THREE.Vector3(1.3, 0, 0), new THREE.Vector3(0, 1.3, 0), new THREE.Vector3(0, 0, 1.3)];
    AXIS_LABELS.forEach((text, i) => {
      const sprite = axisLabel(text, AXIS_COLORS[i], true);
      if (!sprite) return;
      sprite.position.copy(pos[i]);
      sprite.scale.set(0.55, 0.55, 1);
      this.gizmoAxes.add(sprite);
    });
  }

  private renderGizmo(): void {
    const size = Math.round(Math.min(96, this.container.clientWidth / 4, this.container.clientHeight / 3));
    if (size < 32) return;
    // 本体のカメラと同じ向きで、原点を見る。
    // 回転中心は画面の中央とは限らないので、向きはカメラの姿勢から求める。
    const dir = new THREE.Vector3(0, 0, 1).applyQuaternion(this.camera.quaternion);
    this.gizmoCamera.position.copy(dir).multiplyScalar(4);
    this.gizmoCamera.up.set(0, 1, 0).applyQuaternion(this.camera.quaternion);
    this.gizmoCamera.lookAt(0, 0, 0);
    this.renderer.autoClear = false;
    this.renderer.clearDepth();
    this.renderer.setViewport(4, 4, size, size);
    this.renderer.render(this.gizmoScene, this.gizmoCamera);
    this.renderer.setViewport(0, 0, this.container.clientWidth, this.container.clientHeight);
    this.renderer.autoClear = true;
  }

  // ---------------------------------------------------------------------------
  // 公開する操作
  // ---------------------------------------------------------------------------

  setMode(mode: CadKind): void {
    this.mode = mode;
    // 穴・外周の縁の見せ方は種類で変わるので、比較モデル（②③④）も描き直す。
    this.forEachModel(() => {
      this.hover = null;
      this.hoverHoles = new Set();
      this.refreshColors();
    });
  }

  /** ① と、読めた比較モデル（②③④）のそれぞれで fn を呼ぶ（withModel）。 */
  private forEachModel(fn: () => void): void {
    for (let k = 0; k <= this.comparisons.length; k++) {
      if (k > 0 && !this.comparisons[k - 1]) continue;
      this.withModel(k, fn);
    }
  }

  setSelection(selection: CadSelection[]): void {
    // モデルごとに分けて、そのモデルの状態で強調する（②③④ の要素は model を持つ）。
    for (let k = 0; k <= this.comparisons.length; k++) {
      if (k > 0 && !this.comparisons[k - 1]) continue;
      const mine = selection.filter((s) => (s.model ?? 0) === k);
      this.withModel(k, () => {
        // 面の一部だけを選んだもの（tris）は面全体を強調せず、その三角形だけを上掛けで強調する。
        const keys = new Set(mine.filter((s) => !(s.kind === 'face' && s.tris)).map((s) => selectionKey(s.kind, s.id)));
        if (k === 0) this.setPartialTris(mine.flatMap((s) => (s.kind === 'face' && s.tris ? s.tris : [])));
        const same = keys.size === this.selectedKeys.size && [...keys].every((x) => this.selectedKeys.has(x));
        if (same && k > 0) return;
        this.selectedKeys = keys;
        this.selectedParts = new Set(mine.filter((s) => s.kind === 'part').map((s) => s.id));
        this.refreshColors();
      });
    }
  }

  /** true の間、① の面の範囲選択を枠の中の三角形だけにする（位置合わせのパネルを開いていて ① が CAD のとき）。 */
  setMeshBoxSelect(on: boolean): void {
    this.meshBoxSelect = on;
  }

  /** 面の一部だけを選んだ ① の三角形を上掛けで強調する（同じなら作り直さない）。 */
  private setPartialTris(tris: number[]): void {
    const same = tris.length === this.partialTris.length && tris.every((t, i) => t === this.partialTris[i]);
    if (same && (this.partialOverlay !== null) === tris.length > 0) return;
    this.partialTris = tris;
    this.buildPartialOverlay();
  }

  private disposePartialOverlay(): void {
    if (!this.partialOverlay) return;
    this.scene.remove(this.partialOverlay);
    // 頂点は ① の面と共有しているので外してから捨てる（そのまま捨てると ① の頂点の GPU のバッファまで消え、送り直しになる）。
    this.partialOverlay.geometry.deleteAttribute('position');
    this.partialOverlay.geometry.dispose();
    (this.partialOverlay.material as THREE.Material).dispose();
    this.partialOverlay = null;
  }

  private buildPartialOverlay(): void {
    this.disposePartialOverlay();
    const base = this.active === 0 ? this.mesh : null;
    const idx = this.baseIndices;
    if (!this.partialTris.length || !base || !idx) {
      this.requestRender();
      return;
    }
    const faceOf = (t: number) => {
      // 三角形が属する面（faceTriStarts は面の並びの先頭。昇順とは限らないので面の範囲で引く）。
      const ranges = this.data.mesh.faceRanges;
      for (let id = 0; id < ranges.length; id++) {
        const [s, c] = ranges[id];
        if (t >= s && t < s + c) return id;
      }
      return -1;
    };
    // 隠した面の三角形は描かない（面ごとに 1 回だけ引く）。
    const shownFace = new Map<number, boolean>();
    const out: number[] = [];
    let lastFace = -1;
    let lastRange: [number, number] = [0, 0];
    for (const t of this.partialTris) {
      if (t < lastRange[0] || t >= lastRange[0] + lastRange[1]) {
        lastFace = faceOf(t);
        lastRange = lastFace >= 0 ? (this.data.mesh.faceRanges[lastFace] as [number, number]) : [0, 0];
      }
      if (lastFace < 0) continue;
      let shown = shownFace.get(lastFace);
      if (shown === undefined) shownFace.set(lastFace, (shown = this.shown('face', lastFace)));
      if (!shown) continue;
      out.push(idx[t * 3], idx[t * 3 + 1], idx[t * 3 + 2]);
    }
    if (!out.length) {
      this.requestRender();
      return;
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', base.geometry.getAttribute('position'));
    geometry.setIndex(new THREE.BufferAttribute(new Uint32Array(out), 1));
    const material = new THREE.MeshBasicMaterial({
      color: new THREE.Color(this.colors.selected),
      transparent: true,
      opacity: 0.6,
      side: THREE.DoubleSide,
      depthWrite: false,
      // 面の上に重ねて描く（面は polygonOffset で奥へずらしてある）。
      polygonOffset: true,
      polygonOffsetFactor: -1,
      polygonOffsetUnits: -1
    });
    this.partialOverlay = new THREE.Mesh(geometry, material);
    this.partialOverlay.renderOrder = 2;
    this.scene.add(this.partialOverlay);
    this.requestRender();
  }

  /** 「裏面を色分け」（ふつうの表示で、三角形の裏側から見える所を裏面の色で描く）。 */
  setBackFaceTint(on: boolean): void {
    this.backFace.on.value = on ? 1 : 0;
    this.requestRender();
  }

  /**
   * モデル k（0 = ①、1〜3 = ②③④）の面の表裏を反転した（cadData の flipFacesInData でそのモデルのデータの三角形・法線を
   * 書き換えた後に呼ぶ）ときに、三角形の並び・法線を作り直す。
   */
  reloadNormals(k = 0): void {
    if (k > 0 && !this.comparisons[k - 1]) return;
    this.withModel(k, () => {
      if (!this.mesh) return;
      const indices = decodeUint32(this.data.mesh.indices);
      this.baseIndices = indices;
      const geometry = this.mesh.geometry;
      const index = geometry.getIndex();
      if (index) (index.array as Uint32Array).set(indices);
      geometry.computeVertexNormals();
      const exact = decodeInt16(this.data.analysis?.normals);
      if (exact.length === this.meshPositions?.length) geometry.setAttribute('aNormal', new THREE.BufferAttribute(exact, 3, true));
      else {
        geometry.setAttribute('aNormal', geometry.getAttribute('normal'));
        geometry.getAttribute('normal').needsUpdate = true;
      }
      this.applyVisibility(this.visibility);
    });
    this.requestRender();
  }

  applyTheme(colors: CadSceneColors): void {
    this.colors = colors;
    (this.partialOverlay?.material as THREE.MeshBasicMaterial | undefined)?.color.set(colors.selected);
    (this.measureHoverMarker?.material as THREE.PointsMaterial | undefined)?.color.set(colors.hover);
    this.applyHighlightColors();
    this.applyBackground();
    this.refreshColors();
    // 比較モデルの強調・エッジの色もテーマに合わせる。
    this.comparisons.forEach((l, i) =>
      l &&
      this.withModel(i + 1, () => {
        this.applyHighlightColors();
        this.refreshColors();
      })
    );
    // PMI の図形の色をテーマに合わせて描き直す（ラベルの色は styles.css がテーマで切り替える）。
    if (this.pmiInput.length) this.setPmiLabels(this.pmiInput);
  }

  /** サイドバーの部品にマウスを乗せたとき、その部品を浮かせて見せる（null で戻す）。 */
  setExternalHover(item: CadSelection | null): void {
    this.externalHover = item;
    this.refreshColors();
  }

  /**
   * 種類ごとの表示と、隠す部品・要素、非表示領域かを変える。映さないものは当たり判定・範囲選択の対象にもしない。
   * 非表示領域（swapped）では隠したものだけを映し、背景の色も変えて今どちらを見ているか分かるようにする。
   */
  setVisibility(visibility: CadVisibility): void {
    this.baseEdgesOnPanes = visibility.baseEdges === true;
    this.withModel(0, () => this.applyVisibility(visibility));
    // 比較モデルには、種類ごとの表示（面・エッジ・頂点）だけを当てる（隠す部品・要素は ① だけ）。
    // compareEdges が false なら、比較モデルのエッジは描かない（① のエッジだけ）。
    const edge = visibility.edge && visibility.compareEdges !== false;
    this.comparisons.forEach(
      (l, i) =>
        l && this.withModel(i + 1, () => this.applyVisibility({ face: visibility.face, edge, vertex: visibility.vertex, hiddenParts: new Set() }))
    );
    // 切り口の線は隠した面を除いて求めるので、表示を変えたら作り直す。
    if (this.section?.lines) this.rebuildSectionLines();
  }

  /** 今のモデル（withModel）の表示を変える。 */
  private applyVisibility(visibility: CadVisibility): void {
    // モデルを丸ごと隠す（基準モデルとの比較で ① を隠す）ときは、面・エッジ・頂点の表示も消したものとして扱う
    // （当たり判定は種類ごとの表示を見るので、それで隠したモデルに当たらなくなる）。
    if (visibility.model === false) visibility = { ...visibility, face: false, edge: false, vertex: false };
    this.visibility = visibility;
    if (this.mesh) {
      this.mesh.visible = visibility.face;
      const index = this.mesh.geometry.getIndex();
      if (index && this.baseIndices) {
        const arr = index.array as Uint32Array;
        arr.set(this.baseIndices);
        // 映さない面の三角形は、3 点とも同じ頂点にして潰す（描かれず、光線にも当たらない）。
        this.data.mesh.faceRanges.forEach(([s, c], id) => {
          if (c && !this.shown('face', id)) arr.fill(this.baseIndices![s * 3], s * 3, (s + c) * 3);
        });
        index.needsUpdate = true;
      }
      if (this.active === 0) this.patchIndex();
    }
    if (this.lines && this.edgePositions) {
      this.lines.visible = visibility.edge;
      const attr = this.lines.geometry.getAttribute('position') as THREE.BufferAttribute;
      const arr = attr.array as Float32Array;
      arr.set(this.edgePositions);
      this.data.edges.ranges.forEach(([s, n], id) => {
        if (!n || this.shown('edge', id)) return;
        for (let v = s * 2; v < (s + n) * 2; v++) arr.copyWithin(v * 3, s * 6, s * 6 + 3);
      });
      attr.needsUpdate = true;
      this.lines.geometry.computeBoundingSphere();
    }
    if (this.points) this.points.visible = visibility.vertex;
    this.hover = null;
    this.hoverHoles = new Set();
    if (this.active === 0) {
      this.applyBackground();
      // 面の一部の選択の上掛けも、隠した面の三角形を描かないよう作り直す。
      if (this.partialTris.length) this.buildPartialOverlay();
      // 隠した要素を指す PMI のラベルを出し直す（すべて隠れたものは出さない）。
      if (this.pmiInput.length) this.setPmiLabels(this.pmiInput);
    }
    this.refreshColors();
  }

  private applyBackground(): void {
    const c = this.visibility.swapped ? (this.colors.hiddenBackground ?? this.colors.background) : this.colors.background;
    this.renderer.setClearColor(new THREE.Color(c));
  }

  /** 範囲選択のしかたを変える。'off' 以外では左ドラッグが回転でなく範囲選択になる。 */
  setBoxMode(mode: BoxMode): void {
    this.boxMode = mode;
    this.applyLeftDrag();
  }

  /** 左ドラッグを回転にするか、枠を描く（範囲選択・範囲の最大値）かを今の設定に合わせる。 */
  private applyLeftDrag(): void {
    const mode = this.regionPicking() ? 'window' : this.boxMode;
    // 左ボタンを ArcballControls に渡さない（Ctrl + 左ドラッグの移動も含めて）。右ドラッグの移動・ホイールの拡大縮小はそのまま。
    if (mode === 'off') {
      this.controls.setMouseAction('ROTATE', 0);
      this.controls.setMouseAction('PAN', 0, 'CTRL');
    } else {
      this.controls.unsetMouseAction(0);
      this.controls.unsetMouseAction(0, 'CTRL');
    }
    this.boxEl.classList.toggle('crossing', mode === 'crossing');
  }

  /** 視点を変える。ローカル座標系のときは、その座標系の平面を見る（XY+ はローカルの +Z' 側から X' が右・Y' が上）。 */
  setView(view: ViewName): void {
    const { dir: d, up } = VIEW_DIRS[view];
    const basis = this.basis();
    this.camera.up.set(...up).transformDirection(basis);
    this.fitAlong(new THREE.Vector3(...d).transformDirection(basis).normalize(), this.data.bbox.min, this.data.bbox.max);
  }

  /** 断面に垂直な向きから見る（切り取った側から切り口を正面に見る）。断面を出していなければ何もせず false。 */
  viewSection(): boolean {
    if (!this.section) return false;
    const { dir, up } = sectionViewDirection(this.section);
    this.camera.up.copy(up);
    this.fitAlong(dir.normalize(), this.data.bbox.min, this.data.bbox.max);
    return true;
  }

  /**
   * 全体表示: 今の向きのまま、見えている部品（隠した部品を除く）が画面いっぱいに収まるよう寄せる。
   * 回転の中心もその中心に戻す（指定した回転中心があれば、それは外さずに残す）。
   */
  fitAll(): void {
    // ArcballControls は回転でカメラの up を書き換えないので、今の画面の上の向きを姿勢から求める。
    this.camera.up.set(0, 1, 0).applyQuaternion(this.camera.quaternion);
    // 回転中心は画面の中央とは限らないので、向きはカメラの姿勢から求める（画面の奥からカメラへの向き）。
    const dir = new THREE.Vector3(0, 0, 1).applyQuaternion(this.camera.quaternion);
    const box = this.visibleBox();
    this.fitAlong(dir, box.min, box.max);
  }

  /**
   * items（面・エッジ・頂点・部品）が画面いっぱいに収まるよう、今の向きのまま寄せる（PMI のクリック等）。
   * 回転の中心もその中心にする（指定した回転中心があれば、それは外さずに残す）。範囲が求まらなければ何もせず false。
   */
  fitItems(items: CadSelection[]): boolean {
    const min = [Infinity, Infinity, Infinity];
    const max = [-Infinity, -Infinity, -Infinity];
    const add = (arr: ArrayLike<number> | null, v: number) => {
      if (!arr || v * 3 + 2 >= arr.length) return;
      for (let k = 0; k < 3; k++) {
        const x = arr[v * 3 + k];
        if (x < min[k]) min[k] = x;
        if (x > max[k]) max[k] = x;
      }
    };
    for (const s of items) {
      if (s.kind === 'face') {
        // 面の頂点は連続して並ぶ（buildMesh の faceVertexRanges）。
        const [lo, hi] = this.faceVertexRanges[s.id] ?? [0, 0];
        for (let v = lo; v < hi; v++) add(this.meshPositions, v);
      } else if (s.kind === 'edge') {
        const [start, n] = this.data.edges.ranges[s.id] ?? [0, 0];
        for (let v = start * 2; v < (start + n) * 2; v++) add(this.edgePositions, v);
      } else if (s.kind === 'vertex') {
        add(this.vertexPositions, s.id);
      } else if (s.kind === 'hole' || s.kind === 'outer') {
        const layer = this.loops[s.kind];
        const [start, n] = layer?.ranges[s.id] ?? [0, 0];
        for (let v = start * 2; v < (start + n) * 2; v++) add(layer?.positions ?? null, v);
      } else {
        const bb = this.data.parts?.[s.id]?.bbox as { min: number[]; max: number[] } | undefined;
        if (bb) for (const p of [bb.min, bb.max]) add(p, 0);
      }
    }
    if (min[0] === Infinity) return false;
    // 点・直線だけだと箱が潰れて寄りすぎるので、モデルの大きさの 2% を最小の大きさにする。
    const least = this.radius * 0.02;
    for (let k = 0; k < 3; k++) {
      const grow = (least - (max[k] - min[k])) / 2;
      if (grow > 0) {
        min[k] -= grow;
        max[k] += grow;
      }
    }
    this.camera.up.set(0, 1, 0).applyQuaternion(this.camera.quaternion);
    const dir = new THREE.Vector3(0, 0, 1).applyQuaternion(this.camera.quaternion);
    this.fitAlong(dir, min, max, ITEM_FIT_MIN_RATIO);
    return true;
  }

  /** 見えている部品・要素のバウンディングボックス（何も隠していないならモデル全体）。 */
  private visibleBox(): { min: number[]; max: number[] } {
    const parts = this.data.parts ?? [];
    const hidden = this.visibility.hiddenParts;
    if (this.visibility.swapped || this.visibility.hiddenItems?.size) return this.shownBox() ?? this.data.bbox;
    if (!parts.length || !hidden.size) return this.data.bbox;
    const min = [Infinity, Infinity, Infinity];
    const max = [-Infinity, -Infinity, -Infinity];
    for (const p of parts) {
      const bb = p.bbox as { min: number[]; max: number[] } | undefined;
      if (hidden.has(p.id) || !bb) continue;
      for (let k = 0; k < 3; k++) {
        min[k] = Math.min(min[k], bb.min[k]);
        max[k] = Math.max(max[k], bb.max[k]);
      }
    }
    return min[0] === Infinity ? this.data.bbox : { min, max };
  }

  /** 今映している面・エッジ・頂点（種類の表示によらない）の頂点から求めた箱。何も映していなければ null。 */
  private shownBox(): { min: number[]; max: number[] } | null {
    const min = [Infinity, Infinity, Infinity];
    const max = [-Infinity, -Infinity, -Infinity];
    const add = (arr: ArrayLike<number> | null, lo: number, hi: number) => {
      if (!arr) return;
      for (let v = lo; v < hi && v * 3 + 2 < arr.length; v++)
        for (let k = 0; k < 3; k++) {
          const x = arr[v * 3 + k];
          if (x < min[k]) min[k] = x;
          if (x > max[k]) max[k] = x;
        }
    };
    this.faceVertexRanges.forEach(([lo, hi], id) => this.shown('face', id) && add(this.meshPositions, lo, hi));
    this.data.edges.ranges.forEach(([s, n], id) => n && this.shown('edge', id) && add(this.edgePositions, s * 2, (s + n) * 2));
    this.data.vertexList.forEach((_, id) => this.shown('vertex', id) && add(this.vertexPositions, id, id + 1));
    return min[0] === Infinity ? null : { min, max };
  }

  /**
   * dir の向き（中心からカメラへ）から、min〜max の箱がちょうど収まる位置にカメラを置き、回転の中心を箱の中心にする
   * （指定した回転中心があれば、そちらを中心のままにする）。
   */
  private fitAlong(dir: THREE.Vector3, min: number[], max: number[], minRatio = 0.1): void {
    const center = new THREE.Vector3(...min).add(new THREE.Vector3(...max)).multiplyScalar(0.5);
    this.camera.position.copy(center).addScaledVector(dir, this.radius * CAMERA_DISTANCE);
    this.camera.zoom = this.fitZoom(dir, min, max, center, minRatio);
    this.camera.updateProjectionMatrix();
    this.arcball().target.copy(center);
    // ArcballControls は操作の起点となるカメラの状態・回転の中心を内部に持つので、カメラを動かしたら読み直させる。
    this.controls.setCamera(this.camera);
    // 指定した回転中心は、視点のボタン・全体表示・項目へ寄せる等では外さない（外すのは利用者が外したときだけ。
    // clearPivot）。以前はここで外していたため、何かの操作のたびに中心が戻ってしまっていた。
    this.restoreFixedPivot();
    this.requestRender();
  }

  /** true の間、クリックした点（面・エッジ・頂点の上）を回転の中心にする。 */
  setPivotPicking(on: boolean): void {
    this.pivotPicking = on;
    this.renderer.domElement.classList.toggle('cad-viewer-pivot-picking', on);
  }

  /** true の間、クリックした点（面・エッジ・頂点の上）をゼブラの平面の光源の基準点として返す（onZebraBasePick）。 */
  setZebraBasePicking(on: boolean): void {
    this.zebraBasePicking = on;
    this.renderer.domElement.classList.toggle('cad-viewer-point-picking', on);
  }

  /**
   * 断面を出す（null で消す）。平面の片側（SectionSettings.flip）だけを描き、切り口の線（lines）と、ドラッグで動かす平面（plane）を出す。
   * ① ②③④ のすべてのモデルを同じワールドの平面で切る（②③④ は ① に合わせた位置で切る）。
   */
  setSection(s: SectionSettings | null): void {
    const prev = this.section;
    this.section = s;
    this.sectionPlane = s ? sectionClipPlane(s, this.sectionCenter()) : null;
    this.sectionPlanes = this.sectionPlane ? [this.sectionPlane] : null;
    this.renderer.localClippingEnabled = !!s;
    this.sectionClipDirty = true;
    const geometryChanged = !prev || !s || prev.axis !== s.axis ||
      prev.offset !== s.offset ||
      prev.tiltU !== s.tiltU ||
      prev.tiltV !== s.tiltV ||
      prev.flip !== s.flip ||
      prev.lines !== s.lines;
    if (geometryChanged) this.rebuildSectionLines();
    if (s?.plane && !this.sectionVisual) {
      this.sectionVisual = new SectionPlaneVisual();
      this.scene.add(this.sectionVisual.group);
    }
    if (this.sectionVisual) {
      this.sectionVisual.group.visible = !!s?.plane;
      if (s?.plane) {
        const base = (this.stateOfModel(0)?.data as CadData | undefined) ?? this.data;
        this.sectionVisual.update(s, new THREE.Vector3(...base.bbox.min), new THREE.Vector3(...base.bbox.max));
        // update で色を戻すので、つかんでいる・乗せている所をもう一度目立たせる。
        this.sectionVisual.setActive(this.sectionDrag?.handle ?? this.sectionHover);
      }
    }
    if (!s?.plane) {
      this.sectionDrag = null;
      this.setSectionActive(null);
    }
    this.requestRender();
  }

  /** 断面の平面を傾けるときの中心（① の外接箱の中心）。 */
  private sectionCenter(): THREE.Vector3 {
    const base = (this.stateOfModel(0)?.data as CadData | undefined) ?? this.data;
    return new THREE.Vector3(...base.bbox.min).add(new THREE.Vector3(...base.bbox.max)).multiplyScalar(0.5);
  }

  /** 今のモデル（withModel・withPick）の座標での断面の平面（残す側が正）。断面を出していなければ null。 */
  private sectionPlaneLocal(): THREE.Plane | null {
    if (!this.sectionPlane) return null;
    const l = this.active > 0 ? this.comparisons[this.active - 1] : null;
    return l ? this.sectionPlane.clone().applyMatrix4(new THREE.Matrix4().copy(l.transform).invert()) : this.sectionPlane;
  }

  /** モデルの面・線・点の材質に断面のクリップ面を当てる（断面が無ければ外す）。 */
  private applySectionClipping(): void {
    this.sectionClipDirty = false;
    const planes = this.sectionPlanes;
    const roots: THREE.Object3D[] = [];
    for (let k = 0; k <= this.comparisons.length; k++) {
      const st = this.stateOfModel(k) as Record<string, unknown> | undefined;
      if (!st) continue;
      for (const key of ['mesh', 'lines', 'edgeHighlight', 'points'] as const) {
        const o = st[key] as THREE.Object3D | null | undefined;
        if (o) roots.push(o);
      }
      for (const layer of Object.values((st.loops ?? {}) as Partial<Record<CadLoopKind, LoopLayer>>)) {
        if (layer) roots.push(layer.lines, layer.highlight);
      }
    }
    for (const l of this.comparisons) if (l) roots.push(l.group);
    if (this.partialOverlay) roots.push(this.partialOverlay);
    const cut = new Set(this.sectionLines);
    for (const root of roots) {
      root.traverse((o) => {
        if (cut.has(o as THREE.LineSegments)) return;
        const m = (o as THREE.Mesh).material as THREE.Material | THREE.Material[] | undefined;
        for (const x of Array.isArray(m) ? m : m ? [m] : []) {
          if (x.clippingPlanes === planes || (!planes && !x.clippingPlanes?.length)) continue;
          x.clippingPlanes = planes;
          const sm = x as THREE.ShaderMaterial;
          if (sm.isShaderMaterial && !sm.clipping) {
            sm.clipping = true;
            sm.needsUpdate = true;
          }
        }
      });
    }
  }

  private clearSectionLines(): void {
    for (const line of this.sectionLines) {
      if (!line) continue;
      line.parent?.remove(line);
      line.geometry.dispose();
    }
    this.sectionLines = [];
  }

  /** 切り口の線を、今の平面で作り直す（モデルごとにそのモデルの座標で求める。① は隠した面を除く）。 */
  private rebuildSectionLines(): void {
    this.clearSectionLines();
    if (!this.section?.lines || !this.sectionPlane) return;
    // モデルごとに色を変える（① ② ③ ④ の切り口を見分けられるように）。
    if (!this.sectionLineMaterials.length)
      this.sectionLineMaterials = SECTION_LINE_COLORS.map((c) => new THREE.LineBasicMaterial({ color: new THREE.Color(c), depthTest: true }));
    for (let k = 0; k <= this.comparisons.length; k++) {
      const l = k > 0 ? this.comparisons[k - 1] : null;
      if (k > 0 && !l) {
        this.sectionLines.push(null);
        continue;
      }
      const seg = this.withModel(k, () => {
        if (!this.meshPositions || !this.baseIndices) return null;
        const plane = l ? this.sectionPlane!.clone().applyMatrix4(new THREE.Matrix4().copy(l.transform).invert()) : this.sectionPlane!;
        const ranges = this.data.mesh.faceRanges.filter(([, c], id) => c > 0 && this.shown('face', id));
        return sectionSegments(this.meshPositions, this.baseIndices, plane, ranges);
      });
      if (!seg || !seg.length) {
        this.sectionLines.push(null);
        continue;
      }
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.BufferAttribute(seg, 3));
      const line = new THREE.LineSegments(g, this.sectionLineMaterials[k % this.sectionLineMaterials.length]);
      line.renderOrder = 3;
      line.raycast = () => {};
      if (l) {
        line.layers.set(l.layer);
        l.group.add(line);
      } else this.scene.add(line);
      this.sectionLines.push(line);
    }
  }

  private setSectionActive(handle: SectionHandle | null): void {
    this.sectionHover = handle;
    this.sectionVisual?.setActive(handle);
    this.renderer.domElement.classList.toggle('cad-viewer-light-dragging', !!handle);
    this.requestRender();
  }

  /** マウスの下の断面の平面のつかめる所（つかんだ点はワールド）。平面を出していなければ null。 */
  private sectionPickAt(clientX: number, clientY: number): { point: THREE.Vector3; handle: SectionHandle } | null {
    if (!this.section?.plane || !this.sectionVisual) return null;
    const ndc = this.ndcAt(clientX, clientY, true);
    if (!ndc) return null;
    this.raycaster.setFromCamera(ndc, this.camera);
    const hit = this.sectionVisual.pick(this.raycaster);
    // 矢印・輪は手前に描くので、面に隠れていてもつかむ（ゼブラの光源のギズモと同じ）。板はつかまない。
    return hit;
  }

  private readonly handleSectionDragDown = (e: PointerEvent) => {
    // 艶の光源のつまみ（同じ container の捕捉段階で先に受ける。stopPropagation では同じ要素のこのリスナーは止まらない）を
    // つかんだときは、重なっている断面のつまみはつかまない。
    if (e.button !== 0 || e.target !== this.renderer.domElement || !this.section?.plane || this.lightDrag || this.glossDrag) return;
    // 範囲選択・計測などのモードの間は平面をつかまない（ふつうの操作を優先する）。
    if (this.boxMode !== 'off' || this.measureTool || this.pivotPicking || this.datumPicking || this.valuePicking) return;
    const hit = this.sectionPickAt(e.clientX, e.clientY);
    if (!hit) return;
    e.stopPropagation();
    e.preventDefault();
    this.sectionDrag = {
      pointerId: e.pointerId,
      x: e.clientX,
      y: e.clientY,
      start: this.section,
      grab: hit.point,
      worldPerPixel: this.worldPerPixel(),
      handle: hit.handle,
      ray: this.raycaster.ray.clone(),
      ringAxis: hit.handle.kind === 'rotate' ? (this.sectionVisual?.ringAxis(hit.handle.ring) ?? null) : null,
      ringCenter: hit.handle.kind === 'rotate' ? (this.sectionVisual?.center() ?? null) : null
    };
    this.setSectionActive(hit.handle);
    this.container.setPointerCapture(e.pointerId);
  };

  private readonly handleSectionDragMove = (e: PointerEvent) => {
    const d = this.sectionDrag;
    if (!d) {
      if (e.buttons === 0 && this.section?.plane && !this.lightDrag && !this.glossDrag) {
        // 艶の光源のつまみが重なっている所では、押すとそちらをつかむので断面のつまみは目立たせない。
        const free = this.boxMode === 'off' && !this.measureTool && !this.glossPickAt(e.clientX, e.clientY);
        const hit = free ? this.sectionPickAt(e.clientX, e.clientY) : null;
        const handle = hit?.handle ?? null;
        if (JSON.stringify(handle) !== JSON.stringify(this.sectionHover)) {
          this.renderer.domElement.classList.toggle('cad-viewer-section-hover', !!handle);
          this.setSectionActive(handle);
        }
      }
      return;
    }
    if (e.pointerId !== d.pointerId) return;
    e.stopPropagation();
    const ndc = this.ndcAt(e.clientX, e.clientY, true);
    if (!ndc) return;
    this.raycaster.setFromCamera(ndc, this.camera);
    const n = sectionNormal(d.start);
    if (d.handle.kind === 'move') {
      // 矢印: 画面の上の矢印の向きに沿ったドラッグの量だけ、法線の向きに動かす（ゼブラの光源の矢印と同じ）。
      const t = sectionArrowDistance(n, this.camera.quaternion, e.clientX - d.x, e.clientY - d.y, d.worldPerPixel);
      this.callbacks.onSectionDrag?.(sectionOffsetAfterMove(d.start, t));
      return;
    }
    // 輪: つかんだ所からの回った角度だけ、輪の軸の周りに法線を回す（輪を真横から見ているときは、画面の左右の動き 1 ピクセルを 0.5 度）。
    const w = d.ringAxis;
    if (!w || !d.ringCenter) return;
    const angle = sectionRingAngle(d.ray, this.raycaster.ray, d.ringCenter, w) ?? ((e.clientX - d.x) * 0.5 * Math.PI) / 180;
    const rotated = n.applyAxisAngle(w, angle);
    this.callbacks.onSectionRotate?.(sectionAfterRotate(d.start, rotated, d.ringCenter, this.sectionCenter()));
  };

  private readonly handleSectionDragEnd = (e: PointerEvent) => {
    const d = this.sectionDrag;
    if (!d || e.pointerId !== d.pointerId) return;
    e.stopPropagation();
    this.sectionDrag = null;
    if (this.container.hasPointerCapture(e.pointerId)) this.container.releasePointerCapture(e.pointerId);
    this.setSectionActive(this.sectionPickAt(e.clientX, e.clientY)?.handle ?? null);
  };

  /**
   * true の間、ゼブラの光源を回す中心（平面は位置を合わせる点、ドーム・円筒はモデルの中心）に、回転・位置の欄と同じ X・Y・Z の
   * 軸のギズモを出す。輪をドラッグするとその軸の周りに回し、矢印（平面の光源だけ）をドラッグするとその軸に沿って動かす
   * （onZebraLightDrag で返す）。ギズモの外のドラッグ・クリックは、ふつうの視点の操作・選択になる。
   */
  setZebraLightDragging(on: boolean): void {
    this.zebraLightDragging = on;
    if (!on) {
      this.lightDrag = null;
      this.glossDrag = null;
    }
    if (on && !this.zebraGizmo) {
      this.zebraGizmo = new ZebraGizmo();
      this.scene.add(this.zebraGizmo.group);
    }
    if (!on) {
      this.setGizmoActive(null);
      // 艶の玉は「光源を表示」だけでも出るので、つかめなくなったら目立たせた色も戻す。
      this.setGlossActive(null);
    }
    this.requestRender();
  }

  /** ギズモを出しているか（ゼブラの表示中で、setZebraLightDragging がオン）。 */
  private gizmoShown(): boolean {
    const display = this.stateOfModel(0)?.surfaceDisplay as SurfaceDisplay | undefined;
    return this.zebraLightDragging && !!this.zebraGizmo && display?.mode === 'zebra';
  }

  /** 艶の光源を描くか（ゼブラの表示中で艶がオン、かつ「光源を表示」か「ドラッグで調整」）。 */
  private glossLightShown(): boolean {
    const display = this.stateOfModel(0)?.surfaceDisplay as SurfaceDisplay | undefined;
    return display?.mode === 'zebra' && display.zebra.gloss && (this.zebraLightDragging || display.zebra.showLights);
  }

  /** マウスの下の艶のギズモのつまみ（光源の玉・拡散光のつまみ。「ドラッグで調整」のときだけ。① を映す画面でだけ当てる）。 */
  private glossPickAt(clientX: number, clientY: number): GlossHandle | null {
    if (!this.zebraLightDragging || !this.glossGizmo || !this.glossLightShown()) return null;
    const ndc = this.ndcAt(clientX, clientY);
    if (!ndc) return null;
    this.raycaster.setFromCamera(ndc, this.camera);
    return this.glossGizmo.pick(this.raycaster);
  }

  /**
   * 艶の光源のギズモの中心（画面の中央。奥行きはモデルの中心と同じ）と球の半径（ワールドとピクセル）。
   * 光は視点に固定なので、モデルを動かしてもギズモは画面の中央に置く。
   */
  private glossFrame(): { center: THREE.Vector3; radius: number; radiusPx: number } {
    const p = this.center.clone().project(this.camera);
    p.x = 0;
    p.y = 0;
    const { w, h } = this.viewSize();
    const radiusPx = Math.max(Math.min(w, h) * GLOSS_ORBIT_SCREEN_RATIO, 20);
    return { center: p.unproject(this.camera), radius: radiusPx * this.worldPerPixel(), radiusPx };
  }

  /**
   * マウスの位置に合う艶の光源の回転と傾き（度）。画面の中央からマウスへの向きが回転、距離が傾き（外周の円の半径に対する割合が
   * sin。円の外は上限の傾き）。中央のごく近くでは回転を決めないので null（傾き 0 のまま回転は変えない）。
   */
  private glossAt(clientX: number, clientY: number): { deg: number | null; tilt: number } | null {
    const ndc = this.ndcAt(clientX, clientY, true);
    if (!ndc) return null;
    const { w, h } = this.viewSize();
    const dx = (ndc.x * w) / 2;
    const dy = (ndc.y * h) / 2;
    const r = Math.hypot(dx, dy);
    const s = Math.min(r / this.glossFrame().radiusPx, Math.sin((MAX_GLOSS_LIGHT_TILT_DEG * Math.PI) / 180));
    const tilt = normalizeGlossLightTiltDeg((Math.asin(s) * 180) / Math.PI);
    const deg = r < 1 ? null : normalizeGlossLightDeg(((Math.atan2(dy, dx) - GLOSS_KEY_LIGHT_BASE_RAD) * 180) / Math.PI);
    return { deg, tilt };
  }

  /** マウスの高さに合う拡散光の強さ（0〜1）。円の右横の縦線の下端 = 0、上端 = 1（画面の中央が縦線の真ん中）。 */
  private glossDiffuseAt(clientX: number, clientY: number): number | null {
    const ndc = this.ndcAt(clientX, clientY, true);
    if (!ndc) return null;
    const { h } = this.viewSize();
    return glossYToDiffuse((ndc.y * h) / 2 / this.glossFrame().radiusPx);
  }

  private setGlossActive(handle: GlossHandle | null): void {
    if (this.glossGizmo?.setActive(handle)) this.requestRender();
    this.renderer.domElement.classList.toggle('cad-viewer-light-dragging', !!handle);
  }

  /** マウスの下のギズモのつまみ（① を映す画面でだけ当てる）。 */
  private gizmoPickAt(clientX: number, clientY: number): { handle: ZebraHandle; point: THREE.Vector3 } | null {
    if (!this.gizmoShown()) return null;
    const ndc = this.ndcAt(clientX, clientY);
    if (!ndc) return null;
    this.raycaster.setFromCamera(ndc, this.camera);
    return this.zebraGizmo?.pick(this.raycaster) ?? null;
  }

  private setGizmoActive(handle: ZebraHandle | null): void {
    if (this.zebraGizmo?.setActive(handle)) this.requestRender();
    this.renderer.domElement.classList.toggle('cad-viewer-light-dragging', !!handle);
  }

  private readonly handleLightDragDown = (e: PointerEvent) => {
    if (e.button !== 0 || e.target !== this.renderer.domElement) return;
    const display = this.stateOfModel(0)?.surfaceDisplay as SurfaceDisplay | undefined;
    if (display?.mode !== 'zebra') return;
    const glossHandle = this.glossPickAt(e.clientX, e.clientY);
    if (glossHandle) {
      // 艶の光源の玉: 軌跡に沿って回す。拡散光のつまみ: 上下で強さを変える（視点の操作・選択には渡さない）。
      e.stopPropagation();
      e.preventDefault();
      this.glossDrag = { pointerId: e.pointerId, start: display.zebra, handle: glossHandle };
      this.setGlossActive(glossHandle);
      this.container.setPointerCapture(e.pointerId);
      return;
    }
    const hit = this.gizmoPickAt(e.clientX, e.clientY);
    if (!hit) return;
    // つまみを押したときだけ、視点の操作・選択に渡さずに光源を動かす。
    e.stopPropagation();
    e.preventDefault();
    this.lightDrag = {
      pointerId: e.pointerId,
      x: e.clientX,
      y: e.clientY,
      start: display.zebra,
      handle: hit.handle,
      grab: hit.point,
      pivot: zebraPivot(display.zebra, this.zebraCamQ(), this.center),
      worldPerPixel: this.worldPerPixel()
    };
    this.setGizmoActive(hit.handle);
    this.container.setPointerCapture(e.pointerId);
  };

  private readonly handleLightDragMove = (e: PointerEvent) => {
    const g = this.glossDrag;
    if (g) {
      if (e.pointerId !== g.pointerId) return;
      e.stopPropagation();
      if (g.handle === 'diffuse') {
        const diffuse = this.glossDiffuseAt(e.clientX, e.clientY);
        if (diffuse !== null) this.callbacks.onZebraLightDrag?.({ ...g.start, glossDiffuse: normalizeGlossDiffuse(Math.round(diffuse * 100) / 100) });
        return;
      }
      const at = this.glossAt(e.clientX, e.clientY);
      if (at) this.callbacks.onZebraLightDrag?.({ ...g.start, glossLightDeg: at.deg ?? g.start.glossLightDeg, glossLightTiltDeg: at.tilt });
      return;
    }
    const d = this.lightDrag;
    if (!d) {
      // ドラッグしていないときは、マウスの下のつまみを目立たせる（艶の光源の玉を優先）。
      if (e.buttons === 0 && this.zebraLightDragging) {
        const onGloss = this.glossPickAt(e.clientX, e.clientY);
        this.setGlossActive(onGloss);
        this.setGizmoActive(onGloss ? null : (this.gizmoPickAt(e.clientX, e.clientY)?.handle ?? null));
        if (onGloss) this.renderer.domElement.classList.add('cad-viewer-light-dragging');
      }
      return;
    }
    if (e.pointerId !== d.pointerId) return;
    e.stopPropagation();
    const next = dragZebraLight(d.start, this.camera.quaternion, d.handle, d.grab, d.pivot, e.clientX - d.x, e.clientY - d.y, d.worldPerPixel, this.zebraCamQ());
    this.callbacks.onZebraLightDrag?.(next);
  };

  private readonly handleLightDragEnd = (e: PointerEvent) => {
    const g = this.glossDrag;
    if (g && e.pointerId === g.pointerId) {
      e.stopPropagation();
      this.glossDrag = null;
      if (this.container.hasPointerCapture(e.pointerId)) this.container.releasePointerCapture(e.pointerId);
      this.setGlossActive(this.glossPickAt(e.clientX, e.clientY));
      return;
    }
    const d = this.lightDrag;
    if (!d || e.pointerId !== d.pointerId) return;
    e.stopPropagation();
    this.lightDrag = null;
    if (this.container.hasPointerCapture(e.pointerId)) this.container.releasePointerCapture(e.pointerId);
    this.setGizmoActive(this.gizmoPickAt(e.clientX, e.clientY)?.handle ?? null);
  };

  /** p を回転の中心にする。向きは変えずに平行移動して、p を画面の中央に寄せる（ArcballControls は常に中心を見るため）。 */
  private setPivot(p: THREE.Vector3): void {
    // 今の回転中心までの奥行きを保ったまま、p が画面の中央に来る位置へカメラを平行移動する
    // （移動の後は回転中心が画面の中央からずれていることがあるので、奥行き方向の距離で求める）。
    const forward = new THREE.Vector3(0, 0, -1).applyQuaternion(this.camera.quaternion);
    const depth = new THREE.Vector3().subVectors(this.pivot(), this.camera.position).dot(forward);
    this.camera.position.copy(p).addScaledVector(forward, -depth);
    this.camera.up.set(0, 1, 0).applyQuaternion(this.camera.quaternion);
    this.arcball().target.copy(p);
    this.controls.setCamera(this.camera);
    this.fixedPivot = p.clone();
    if (this.pivotMarker) {
      const attr = this.pivotMarker.geometry.getAttribute('position') as THREE.BufferAttribute;
      attr.setXYZ(0, p.x, p.y, p.z);
      attr.needsUpdate = true;
      this.pivotMarker.geometry.computeBoundingSphere();
      this.pivotMarker.visible = true;
    }
    this.requestRender();
  }

  /**
   * 回転の中心。ArcballControls は右ドラッグの移動で target でなく内部のギズモの位置を動かすので、そちらを読む。
   */
  private pivot(): THREE.Vector3 {
    const c = this.arcball();
    return c._gizmos?.position ?? c.target;
  }

  /**
   * 指定した回転中心へ内部のギズモを戻す（カメラは動かさない）。ArcballControls の回転はギズモの位置を中心に
   * カメラを回すので、中心が画面の中央から外れていても、その点を中心に回る（その点は画面上で止まって見える）。
   */
  private restoreFixedPivot(): void {
    const c = this.arcball();
    if (!this.fixedPivot || !c._gizmos || c._gizmos.position.equals(this.fixedPivot)) return;
    c._gizmos.position.copy(this.fixedPivot);
    c._gizmos.updateMatrix();
    c._gizmoMatrixState?.copy(c._gizmos.matrix);
  }

  /** 指定した回転中心を外す（カメラは動かさない。以後はこれまでどおり、移動・拡大縮小に合わせて中心が動く）。 */
  private clearPivot(): void {
    if (!this.fixedPivot) return;
    this.fixedPivot = null;
    if (this.pivotMarker) this.pivotMarker.visible = false;
    this.requestRender();
  }

  /**
   * Shift + 中ボタンのクリック: その点（面・エッジ・頂点の上）を回転の中心にする。何も無い所なら指定を外す。
   * ArcballControls（中ボタンのドラッグの移動）・選択へは渡さない。
   */
  private readonly handlePivotShortcut = (e: PointerEvent) => {
    if (e.button !== 1 || !e.shiftKey || e.target !== this.renderer.domElement) return;
    e.preventDefault();
    e.stopPropagation();
    const p = this.pointAt(e.clientX, e.clientY);
    if (p) this.setPivot(p);
    else this.clearPivot();
    this.callbacks.onPivotSet?.();
  };

  private readonly preventMiddleDefault = (e: MouseEvent) => {
    if (e.button === 1) e.preventDefault();
  };

  private readonly preventContextMenu = (e: MouseEvent) => {
    e.preventDefault();
  };

  /** 今の視点（ワールド座標。ゼブラの「保存した設定」で保存する。savedViews.ts）。 */
  getCameraState(): CadCameraState {
    return {
      position: this.camera.position.toArray() as [number, number, number],
      quaternion: this.camera.quaternion.toArray() as [number, number, number, number],
      zoom: this.camera.zoom,
      pivot: this.pivot().toArray() as [number, number, number],
      fixedPivot: this.fixedPivot ? (this.fixedPivot.toArray() as [number, number, number]) : null,
      frozenQ: this.zebraFrozenQ ? (this.zebraFrozenQ.toArray() as [number, number, number, number]) : null
    };
  }

  /**
   * モデルを回転中心のまわりに deg 度回して見せる（右のパネルの AI の rotate）。up = 画面の縦軸まわり（正で右へ回る）、
   * right = 画面の横軸まわり（正で手前へ倒れる）、view = 画面の奥行きの軸まわり（正で反時計回り）。実際にはカメラを逆に回す。
   */
  rotateView(axis: 'up' | 'right' | 'view', deg: number): void {
    if (!Number.isFinite(deg) || deg === 0) return;
    const s = this.getCameraState();
    const q = new THREE.Quaternion().fromArray(s.quaternion);
    const local = axis === 'up' ? new THREE.Vector3(0, 1, 0) : axis === 'right' ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(0, 0, 1);
    const worldAxis = local.applyQuaternion(q).normalize();
    const r = new THREE.Quaternion().setFromAxisAngle(worldAxis, THREE.MathUtils.degToRad(-deg));
    const pivot = new THREE.Vector3().fromArray(s.pivot);
    const position = new THREE.Vector3().fromArray(s.position).sub(pivot).applyQuaternion(r).add(pivot);
    const quaternion = r.multiply(q);
    this.setCameraState({
      ...s,
      position: position.toArray() as [number, number, number],
      quaternion: quaternion.toArray() as [number, number, number, number]
    });
  }

  /** getCameraState で取った視点に戻す（回転中心・指定した回転中心・ゼブラの投影を固定したときの姿勢も）。 */
  setCameraState(s: CadCameraState): void {
    const q = new THREE.Quaternion().fromArray(s.quaternion);
    if (!(q.lengthSq() > 0) || !s.position.every(Number.isFinite) || !s.pivot.every(Number.isFinite)) return;
    q.normalize();
    this.camera.position.fromArray(s.position);
    this.camera.quaternion.copy(q);
    this.camera.up.set(0, 1, 0).applyQuaternion(q);
    if (Number.isFinite(s.zoom) && s.zoom > 0) this.camera.zoom = s.zoom;
    this.camera.updateProjectionMatrix();
    // ArcballControls.setCamera は target の方を向かせるので、回転中心の奥行きにある画面の中央の点を target にして
    // 向きを変えずに読み直させ、その後で回転中心（右ドラッグで画面の中央から外れていることがある）を戻す。
    const pivot = new THREE.Vector3().fromArray(s.pivot);
    const forward = new THREE.Vector3(0, 0, -1).applyQuaternion(q);
    const depth = pivot.clone().sub(this.camera.position).dot(forward);
    this.arcball().target.copy(this.camera.position).addScaledVector(forward, depth > 0 ? depth : this.radius * CAMERA_DISTANCE);
    this.controls.setCamera(this.camera);
    const c = this.arcball();
    if (c._gizmos) {
      c._gizmos.position.copy(pivot);
      c._gizmos.updateMatrix();
      c._gizmoMatrixState?.copy(c._gizmos.matrix);
    }
    // 指定した回転中心を持たない視点（保存した設定等）を当てても、今指定している中心は外さない（fitAlong と同じ）。
    if (s.fixedPivot && s.fixedPivot.every(Number.isFinite)) this.fixedPivot = new THREE.Vector3().fromArray(s.fixedPivot);
    this.restoreFixedPivot();
    if (this.pivotMarker) {
      if (this.fixedPivot) {
        const attr = this.pivotMarker.geometry.getAttribute('position') as THREE.BufferAttribute;
        attr.setXYZ(0, this.fixedPivot.x, this.fixedPivot.y, this.fixedPivot.z);
        attr.needsUpdate = true;
        this.pivotMarker.geometry.computeBoundingSphere();
      }
      this.pivotMarker.visible = !!this.fixedPivot;
    }
    // 投影を固定した設定は、固定したときの姿勢ごと戻す（無ければ、ゼブラの設定を当てたときに今の姿勢で固定する。updateFrozen）。
    const fq = s.frozenQ ? new THREE.Quaternion().fromArray(s.frozenQ) : null;
    this.zebraFrozenQ = fq && fq.lengthSq() > 0 ? fq.normalize() : null;
    this.requestRender();
  }

  /** @types/three に無い ArcballControls のプロパティ（target は公開、_gizmos・_gizmoMatrixState は内部）。 */
  private arcball(): ArcballControls & { target: THREE.Vector3; _gizmos?: THREE.Object3D; _gizmoMatrixState?: THREE.Matrix4 } {
    return this.controls as ArcballControls & { target: THREE.Vector3; _gizmos?: THREE.Object3D; _gizmoMatrixState?: THREE.Matrix4 };
  }

  /** dir の向きから center を見たとき、min〜max の箱の 8 つの角が画面に収まる camera.zoom。 */
  private fitZoom(dir: THREE.Vector3, min: number[], max: number[], center: THREE.Vector3, minRatio: number): number {
    const halfV = this.camera.top;
    const halfH = this.camera.right;
    // カメラの右・上の向き（lookAt と同じ作り方）。
    const right = new THREE.Vector3().crossVectors(this.camera.up, dir);
    if (right.lengthSq() < 1e-12) right.set(1, 0, 0);
    right.normalize();
    const up = new THREE.Vector3().crossVectors(dir, right).normalize();
    const [x0, y0, z0] = min;
    const [x1, y1, z1] = max;
    // 画面の縦・横の半分に対して、角がどこまで出ているかの割合（平行投影なので奥行きは関係しない）。
    let ratio = 0;
    for (const x of [x0, x1])
      for (const y of [y0, y1])
        for (const z of [z0, z1]) {
          const p = new THREE.Vector3(x, y, z).sub(center);
          ratio = Math.max(ratio, Math.abs(p.dot(right)) / halfH, Math.abs(p.dot(up)) / halfV);
        }
    // minRatio は寄りすぎの上限（全体表示は 10 倍まで。PMI 等の要素へ寄せるときはモデルに比べて小さな穴にも寄れるようにする）。
    return 1 / (Math.max(ratio, minRatio) * FIT_MARGIN);
  }

  /**
   * 今の画面を、長辺 maxLongSide ピクセル以下に縮めた PNG の data URL にする（指示と一緒に AI へ見せる）。
   * WebGL の描画結果は次の描画で消えるので、描き直した直後に同じ処理の中で読む。撮れなければ null。
   */
  snapshot(maxLongSide: number): string | null {
    const src = this.renderer.domElement;
    if (maxLongSide <= 0 || !src.width || !src.height) return null;
    try {
      this.render();
      const scale = Math.min(1, maxLongSide / Math.max(src.width, src.height));
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(src.width * scale));
      canvas.height = Math.max(1, Math.round(src.height * scale));
      const ctx = canvas.getContext('2d');
      if (!ctx) return null;
      ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(src, 0, 0, canvas.width, canvas.height);
      this.drawPmiLabels(ctx, canvas.width / Math.max(this.container.clientWidth, 1));
      this.drawMeasureLabels(ctx, canvas.width / Math.max(this.container.clientWidth, 1));
      this.drawValueLabels(ctx, canvas.width / Math.max(this.container.clientWidth, 1));
      return canvas.toDataURL('image/png');
    } catch (err) {
      console.warn('Could not capture the 3D viewer', err);
      return null;
    }
  }

  /** 計測の文字（HTML で重ねているので WebGL の画面には入らない）を、撮った画面にも描く。k は CSS ピクセルからの倍率。 */
  private drawMeasureLabels(ctx: CanvasRenderingContext2D, k: number): void {
    const pane = this.measureLabelPane();
    if (!pane || (!this.measureLabels.length && !this.datumLabels.length)) return;
    const { x: ox, y: oy, w, h } = pane;
    const size = Math.max(9, Math.round(12 * Math.max(k, 0.75)));
    ctx.font = `600 ${size}px sans-serif`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    const v = new THREE.Vector3();
    for (const l of [...this.measureLabels, ...this.datumLabels]) {
      v.copy(l.at).project(this.camera);
      let x = (ox + ((v.x + 1) / 2) * w) * k;
      let y = (oy + ((1 - v.y) / 2) * h) * k;
      const tw = ctx.measureText(l.text).width + size * 0.8;
      if (l.leader) {
        // 画面と同じく、点の右上へ引き出し線を引いて、その先に文字の左下の角を置く。
        const ex = x + MEASURE_LEADER_PIXELS * k;
        const ey = y - MEASURE_LEADER_PIXELS * k;
        ctx.strokeStyle = l.color ?? MEASURE_COLOR;
        ctx.lineWidth = Math.max(1, k);
        ctx.beginPath();
        ctx.moveTo(x, y);
        ctx.lineTo(ex, ey);
        ctx.stroke();
        x = ex + tw / 2;
        y = ey - size * 0.75;
      }
      ctx.fillStyle = 'rgba(255, 255, 255, 0.88)';
      ctx.fillRect(x - tw / 2, y - size * 0.75, tw, size * 1.5);
      ctx.fillStyle = l.color ?? MEASURE_COLOR;
      ctx.fillText(l.text, x, y);
    }
  }

  resize(): void {
    // 解像度を下げて動かしている途中に大きさが変わっても、止まったときに元へ戻す（noteInteraction）。
    const w = Math.max(this.container.clientWidth, 1);
    const h = Math.max(this.container.clientHeight, 1);
    const size = this.renderer.getSize(new THREE.Vector2());
    const changed = size.x !== w || size.y !== h;
    // 大きさを変えると canvas の中身が消える。ResizeObserver は requestAnimationFrame の後に呼ばれるので、次のフレームで
    // 描くと消えた画面が 1 フレーム映り、大きさが行き来すると（下の行の折り返しなど）画面がちらつく。変わったときはすぐ描き直す。
    if (changed) this.renderer.setSize(w, h, false);
    // 縦の見える範囲はそのままで、横を画面（分けたときは 1 つの画面）の縦横比に合わせる。
    const view = this.viewSize();
    const halfV = this.radius;
    this.camera.top = halfV;
    this.camera.bottom = -halfV;
    this.camera.right = halfV * (view.w / view.h);
    this.camera.left = -halfV * (view.w / view.h);
    this.camera.updateProjectionMatrix();
    // 太線（LineMaterial）の太さは描く画面の大きさで決まる。
    const rw = view.w;
    const rh = view.h;
    // ① と比較モデル（②③④）の、強調のエッジ・穴・外周の縁。
    for (let k = 0; k < Math.max(1, this.models.length); k++) {
      if (k > 0 && !this.comparisons[k - 1]) continue;
      this.withModel(k, () => {
        (this.edgeHighlight?.material as LineMaterial | undefined)?.resolution.set(rw, rh);
        for (const layer of Object.values(this.loops)) {
          (layer.lines.material as LineMaterial).resolution.set(rw, rh);
          (layer.highlight.material as LineMaterial).resolution.set(rw, rh);
        }
      });
    }
    (this.originAxesLine?.material as LineMaterial | undefined)?.resolution.set(rw, rh);
    (this.measureLines?.material as LineMaterial | undefined)?.resolution.set(rw, rh);
    (this.datumLines?.material as LineMaterial | undefined)?.resolution.set(rw, rh);
    (this.pmiGraphic?.material as LineMaterial | undefined)?.resolution.set(rw, rh);
    (this.localAxesLine?.material as LineMaterial | undefined)?.resolution.set(rw, rh);
    if (changed) this.render();
    else this.requestRender();
  }

  dispose(): void {
    window.clearTimeout(this.interactionTimer);
    window.clearTimeout(this.hoverTimer);
    if (this.hoverRaf) cancelAnimationFrame(this.hoverRaf);
    this.resizeObserver.disconnect();
    this.controls.dispose();
    this.container.removeEventListener('pointerdown', this.trackPane, true);
    this.container.removeEventListener('wheel', this.trackPane, true);
    this.container.removeEventListener('pointermove', this.trackPaneHover, true);
    this.container.removeEventListener('pointerdown', this.handlePivotShortcut, true);
    this.container.removeEventListener('pointerdown', this.handleLightDragDown, true);
    this.container.removeEventListener('pointermove', this.handleLightDragMove, true);
    this.container.removeEventListener('pointerup', this.handleLightDragEnd, true);
    this.container.removeEventListener('pointercancel', this.handleLightDragEnd, true);
    this.container.removeEventListener('pointerdown', this.handleSectionDragDown, true);
    this.container.removeEventListener('pointermove', this.handleSectionDragMove, true);
    this.container.removeEventListener('pointerup', this.handleSectionDragEnd, true);
    this.container.removeEventListener('pointercancel', this.handleSectionDragEnd, true);
    this.clearSectionLines();
    for (const m of this.sectionLineMaterials) m.dispose();
    this.sectionVisual?.dispose();
    const el = this.renderer.domElement;
    el.removeEventListener('pointerdown', this.handlePointerDown);
    el.removeEventListener('pointerup', this.handlePointerUp);
    el.removeEventListener('pointermove', this.handlePointerMove);
    el.removeEventListener('pointerleave', this.handlePointerLeave);
    el.removeEventListener('mousedown', this.preventMiddleDefault);
    el.removeEventListener('contextmenu', this.preventContextMenu);
    this.boxEl.remove();
    this.labelLayer.remove();
    this.pmiLayer.remove();
    this.valueLayer.remove();
    this.disposePartialOverlay();
    const disposeObject = (obj: THREE.Object3D) => {
      const o = obj as THREE.Mesh;
      o.geometry?.dispose();
      const m = o.material as THREE.Material | THREE.Material[] | undefined;
      for (const x of Array.isArray(m) ? m : m ? [m] : []) {
        (x as THREE.SpriteMaterial).map?.dispose();
        x.dispose();
      }
    };
    this.scene.traverse(disposeObject);
    this.gizmoScene.traverse(disposeObject);
    // 面の材質は解析表示との切り替えで片方だけが付いているので、両方とも捨てる（2 回目の dispose は何もしない）。
    this.standardMaterial?.dispose();
    this.surfaceMaterial?.dispose();
    this.baseLines?.dispose();
    (this.baseEdgeDepth?.mesh.material as THREE.Material | undefined)?.dispose();
    for (const st of this.models.slice(1)) {
      (st?.standardMaterial as THREE.Material | null | undefined)?.dispose();
      (st?.surfaceMaterial as THREE.Material | null | undefined)?.dispose();
    }
    this.renderer.dispose();
    el.remove();
  }

  // ---------------------------------------------------------------------------
  // 色（ハイライト）
  // ---------------------------------------------------------------------------

  /** 選択・ホバーの状態から、その要素が今どの色か。 */
  private stateOf(kind: CadKind, id: number): 'hover' | 'selected' | null {
    const hit = (s: CadSelection | null) => !!s && this.covers(s, kind, id);
    if (kind === 'hole' && this.hoverHoles.has(id)) return 'hover';
    if (hit(this.hover) || hit(this.externalHover)) return 'hover';
    // 選択は集合で引く（refreshColors は全要素について呼ぶので、選択の配列を探すと「要素数 × 選択数」になり、
    // 全選択した大きなモデルではホバーのたびに固まっていた）。
    if (this.selectedKeys.has(selectionKey(kind, id))) return 'selected';
    if (kind !== 'part' && this.selectedParts.size) {
      const part = this.itemsOfKind(kind)?.[id]?.part;
      if (typeof part === 'number' && this.selectedParts.has(part)) return 'selected';
    }
    return null;
  }

  private itemsOfKind(kind: CadKind): ReadonlyArray<{ part?: number | null }> | null {
    return kind === 'face' ? this.data.faces : kind === 'edge' ? this.data.edgeList : kind === 'vertex' ? this.data.vertexList : null;
  }

  /** 選択 s が要素 (kind, id) を含むか（部品は、その部品の面・エッジを含む）。 */
  private covers(s: CadSelection, kind: CadKind, id: number): boolean {
    if (s.kind === kind) return s.id === id;
    if (s.kind === 'part') {
      const items = kind === 'face' ? this.data.faces : kind === 'edge' ? this.data.edgeList : kind === 'vertex' ? this.data.vertexList : null;
      return !!items && items[id]?.part === s.id;
    }
    return false;
  }

  /** 今の種類で選べる、見えている要素の ID（全選択に使う）。 */
  selectableIds(kind: CadKind): number[] {
    const n =
      kind === 'face'
        ? this.data.faces.length
        : kind === 'edge'
          ? this.data.edgeList.length
          : kind === 'vertex'
            ? this.data.vertexList.length
            : kind === 'hole' || kind === 'outer'
              ? this.loopItems(kind).length
              : (this.data.parts ?? []).length;
    const ids: number[] = [];
    for (let id = 0; id < n; id++) {
      if (kind === 'face' && !(this.data.mesh.faceRanges[id]?.[1] ?? 0)) continue;
      if (this.visible(kind, id)) ids.push(id);
    }
    return ids;
  }

  /** 利用者が変えた色（面ごと・部品ごと）。部品の色はその部品の面（DXF のレイヤーは線も）に付く。 */
  setColorOverrides(overrides: CadColorOverrides): void {
    this.colorOverrides = overrides;
    this.refreshColors();
  }

  /** モデル（基準モデルと比べるときの ①）の面の色（#rrggbb）。null でファイルの色・テーマの既定色に戻す。 */
  setModelColor(hex: string | null): void {
    if (hex === this.modelColor) return;
    this.modelColor = hex;
    this.refreshColors();
  }

  private partHidden(part: number | undefined): boolean {
    return part !== undefined && this.visibility.hiddenParts.has(part);
  }

  /** 要素を隠してあるか（その要素を「非表示」にしたか、属する部品を隠したか）。種類ごとの表示・非表示領域は見ない。 */
  private itemHidden(kind: CadKind, id: number): boolean {
    if (this.visibility.hiddenItems?.has(selectionKey(kind, id))) return true;
    switch (kind) {
      case 'face':
        return this.partHidden(this.data.faces[id]?.part);
      case 'edge':
        return this.partHidden(this.data.edgeList[id]?.part);
      case 'vertex': {
        const info = this.data.vertexList[id];
        if (info?.part !== undefined) return this.partHidden(info.part);
        // 部品の番号を持たない（前の版の）データは、つながるエッジがすべて隠れていれば隠す。
        const edges = info?.edges ?? [];
        return edges.length > 0 && edges.every((e) => this.partHidden(this.data.edgeList[e]?.part));
      }
      case 'part':
        return this.partHidden(id);
      case 'hole':
      case 'outer': {
        // 縁の周りの面がすべて隠れているなら隠す。
        const faces = this.loopItems(kind)[id]?.faces ?? [];
        return faces.length > 0 && faces.every((f) => this.itemHidden('face', f));
      }
    }
  }

  /** 要素を今映すか（非表示領域では隠したものだけを映す）。種類ごとの表示は見ない。 */
  private shown(kind: CadKind, id: number): boolean {
    return this.itemHidden(kind, id) === !!this.visibility.swapped;
  }

  /** 要素が今見えているか（種類の表示と、部品・要素を隠す設定、非表示領域か）。 */
  private visible(kind: CadKind, id: number): boolean {
    const v = this.visibility;
    if (v.model === false) return false;
    if ((kind === 'face' && !v.face) || (kind === 'edge' && !v.edge) || (kind === 'vertex' && !v.vertex)) return false;
    return this.shown(kind, id);
  }

  private refreshColors(): void {
    const face = new THREE.Color(this.colors.face);
    const edge = new THREE.Color(this.colors.edge);
    const vertex = new THREE.Color(this.colors.vertex);
    const hover = new THREE.Color(this.colors.hover);
    const selected = new THREE.Color(this.colors.selected);
    const pick = (state: 'hover' | 'selected' | null, base: THREE.Color) => (state === 'hover' ? hover : state === 'selected' ? selected : base);

    const overrides = this.colorOverrides;
    const colorCache = new Map<string, THREE.Color>();
    const colorOf = (hex: string) => {
      let c = colorCache.get(hex);
      if (!c) colorCache.set(hex, (c = new THREE.Color(hex)));
      return c;
    };
    const parts = this.data.parts ?? [];
    // 基準モデルと比べるときのモデル ① の色。ファイルの色・テーマの既定色の代わりに使う（面・部品ごとに変えた色はそのまま）。
    const modelColor = this.modelColor ? colorOf(this.modelColor) : null;
    const baseFace = modelColor ?? face;

    if (this.mesh) {
      const attr = this.mesh.geometry.getAttribute('color') as THREE.BufferAttribute;
      const arr = attr.array as Float32Array;
      // 面の頂点はどれも同じ色なので、先頭の頂点が同じなら書き換えない。GPU へは変わった範囲だけ送る
      // （マウスを乗せた面が変わるたびに 80 万頂点の色をすべて送り直すと、大きなモデルで画面が引っかかる）。
      const colorRanges = new DirtyRanges();
      this.faceVertexRanges.forEach(([lo, hi], id) => {
        if (hi <= lo) return;
        const state = this.stateOf('face', id);
        const part = this.data.faces[id]?.part;
        // 変えた色（null は「色なし」に戻した = テーマの既定色。undefined は変えていない）。
        let changed = overrideOf(overrides.faces, id);
        if (changed === undefined) changed = overrideOf(overrides.parts, part);
        // ファイルの色（頂点色）は、色を持つ面だけに使う（色の無い面はテーマの既定色）。
        if (state === null && changed === undefined && !modelColor && this.baseFaceColors && this.data.faces[id]?.color) {
          const b = this.baseFaceColors;
          if (arr[lo * 3] === b[lo * 3] && arr[lo * 3 + 1] === b[lo * 3 + 1] && arr[lo * 3 + 2] === b[lo * 3 + 2]) return;
          arr.set(b.subarray(lo * 3, hi * 3), lo * 3);
          colorRanges.add(lo * 3, hi * 3);
          return;
        }
        const c = pick(state, changed ? colorOf(changed) : baseFace);
        if (arr[lo * 3] === Math.fround(c.r) && arr[lo * 3 + 1] === Math.fround(c.g) && arr[lo * 3 + 2] === Math.fround(c.b)) return;
        for (let v = lo; v < hi; v++) {
          arr[v * 3] = c.r;
          arr[v * 3 + 1] = c.g;
          arr[v * 3 + 2] = c.b;
        }
        colorRanges.add(lo * 3, hi * 3);
      });
      colorRanges.apply(attr);
      // 解析表示（ゼブラ・曲率・偏差）での強調。頂点色は使わないので、状態だけを頂点ごとに持たせる。
      if (this.hlAttr) {
        const hl = this.hlAttr.array as Float32Array;
        const hlRanges = new DirtyRanges();
        this.faceVertexRanges.forEach(([lo, hi], id) => {
          if (hi <= lo) return;
          const state = this.stateOf('face', id);
          const value = state === 'selected' ? 2 : state === 'hover' ? 1 : 0;
          if (hl[lo] === value && hl[hi - 1] === value) return;
          hl.fill(value, lo, hi);
          hlRanges.add(lo, hi);
        });
        hlRanges.apply(this.hlAttr);
      }
    }
    if (this.lines && this.edgePositions) {
      const attr = this.lines.geometry.getAttribute('color') as THREE.BufferAttribute;
      const arr = attr.array as Float32Array;
      const wire = !this.visibility.face;
      // エッジの隣の面（映している面を優先）の、選択・ホバーを除いた色。面の無いエッジは null。
      const fileColor = new THREE.Color();
      const faceColorOf = (fid: number): THREE.Color => {
        let changed = overrideOf(overrides.faces, fid);
        if (changed === undefined) changed = overrideOf(overrides.parts, this.data.faces[fid]?.part);
        if (changed) return colorOf(changed);
        if (changed === undefined && !modelColor && this.baseFaceColors && this.data.faces[fid]?.color) {
          const lo = this.faceVertexRanges[fid]?.[0] ?? 0;
          return fileColor.fromArray(this.baseFaceColors, lo * 3);
        }
        return baseFace;
      };
      const wireColorOf = (id: number): THREE.Color | null => {
        const fs = this.data.edgeList[id]?.faces;
        if (!Array.isArray(fs) || !fs.length) return null;
        const fid = fs.find((f) => this.shown('face', f)) ?? fs[0];
        return faceColorOf(fid);
      };
      const hiPos: number[] = [];
      const hiCol: number[] = [];
      this.data.edges.ranges.forEach(([s, n], id) => {
        const state = this.stateOf('edge', id);
        // DXF のレイヤー（部品）の線は、レイヤーの色（変えたらその色）で描く。
        const pi = this.data.edgeList[id]?.part;
        const layerPart = pi !== undefined && parts[pi]?.layer ? parts[pi] : undefined;
        const layerOverride = overrideOf(overrides.parts, pi);
        const layerColor = layerPart ? (layerOverride !== undefined ? layerOverride : (layerPart.color ?? null)) : null;
        // 面を映さない（ワイヤー表示）ときは、エッジを隣の面の色で描く（面の色の違いが線で分かるように）。
        const base = layerColor ? colorOf(layerColor) : wire ? (wireColorOf(id) ?? edge) : edge;
        const c = pick(state, base);
        for (let v = s * 2; v < (s + n) * 2; v++) {
          arr[v * 3] = c.r;
          arr[v * 3 + 1] = c.g;
          arr[v * 3 + 2] = c.b;
        }
        // 選択・ホバー中のエッジ（部品の選択に含まれるものも）は太線でも重ねる（隠しているものは除く）。
        if (state !== null && this.visible('edge', id)) {
          for (let v = s * 2; v < (s + n) * 2; v++) {
            hiPos.push(this.edgePositions![v * 3], this.edgePositions![v * 3 + 1], this.edgePositions![v * 3 + 2]);
            hiCol.push(c.r, c.g, c.b);
          }
        }
      });
      attr.needsUpdate = true;
      if (this.edgeHighlight) {
        this.edgeHighlight.visible = hiPos.length > 0;
        if (hiPos.length) {
          this.edgeHighlight.geometry.dispose();
          const g = new LineSegmentsGeometry();
          g.setPositions(hiPos);
          g.setColors(hiCol);
          this.edgeHighlight.geometry = g;
        }
      }
    }
    if (this.points) {
      const attr = this.points.geometry.getAttribute('color') as THREE.BufferAttribute;
      const arr = attr.array as Float32Array;
      this.data.vertexList.forEach((info, id) => {
        const state = this.stateOf('vertex', id);
        const c = pick(state, vertex);
        // 頂点を選ぶとき以外は、単独の点（形の面・エッジに属さない点）と選択中の頂点だけを見せる。
        const visible = (this.mode === 'vertex' || info.free || state !== null) && this.visible('vertex', id);
        arr[id * 4] = c.r;
        arr[id * 4 + 1] = c.g;
        arr[id * 4 + 2] = c.b;
        arr[id * 4 + 3] = visible ? 1 : 0;
      });
      attr.needsUpdate = true;
    }
    for (const kind of LOOP_KINDS) this.refreshLoops(kind, hover, selected);
    this.requestRender();
  }

  /** 穴・外周の縁を描き直す。そのモードではすべて、ほかのモードでは選んだものだけ（選択・ホバー中は手前に太く重ねる）。 */
  private refreshLoops(kind: CadLoopKind, hover: THREE.Color, selected: THREE.Color): void {
    const layer = this.loops[kind];
    if (!layer) return;
    const { lines: base, highlight: top, positions: pos, ranges } = layer;
    const plain = new THREE.Color(LOOP_COLORS[kind]);
    const showAll = this.mode === kind && !this.measureTool;
    const bp: number[] = [];
    const bc: number[] = [];
    const hp: number[] = [];
    const hc: number[] = [];
    ranges.forEach(([s, n], id) => {
      if (!n || !this.visible(kind, id)) return;
      const state = this.stateOf(kind, id);
      if (!showAll && state === null) return;
      const c = state === 'hover' ? hover : state === 'selected' ? selected : plain;
      const P = state === null ? bp : hp;
      const C = state === null ? bc : hc;
      for (let v = s * 2; v < (s + n) * 2; v++) {
        P.push(pos[v * 3], pos[v * 3 + 1], pos[v * 3 + 2]);
        C.push(c.r, c.g, c.b);
      }
    });
    const fill = (line: LineSegments2, P: number[], C: number[]) => {
      line.geometry.dispose();
      const g = new LineSegmentsGeometry();
      if (P.length) {
        g.setPositions(P);
        g.setColors(C);
      }
      line.geometry = g;
      line.visible = P.length > 0;
    };
    fill(base, bp, bc);
    fill(top, hp, hc);
  }

  /**
   * 画面の位置（clientX, clientY）にある穴・外周。穴は縁で囲まれた中（画面上）か縁の線の近くにあり、手前の面に隠れていないもの
   * （中に入る穴が複数あれば画面上で小さいもの）。外周は縁の線の近くだけ（中は形そのものなので）。無ければ null。
   */
  private loopAt(kind: CadLoopKind, clientX: number, clientY: number, meshDistance: number): number | null {
    const layer = this.loops[kind];
    if (!layer) return null;
    const { positions: pos, ranges } = layer;
    const holes = this.loopItems(kind);
    // 画面上の位置は、その点がある画面の中で比べる（project も 1 つの画面の中の位置を返す）。
    const { x, y } = this.paneLocal(clientX, clientY);
    const p = this.project(pos);
    const forward = new THREE.Vector3(0, 0, -1).applyQuaternion(this.camera.quaternion);
    const tol2 = PICK_PIXELS_LINE * PICK_PIXELS_LINE;
    let bestId = -1;
    let bestScore = Infinity;
    let bestDepth = Infinity;
    ranges.forEach(([s, n], id) => {
      if (!n || !this.visible(kind, id)) return;
      // 手前の面に隠れている穴は当てない（穴の中を通る光線は奥の面に当たるので、穴の中心の方が手前になる）。
      const c = holes[id]?.center;
      const depth = c ? new THREE.Vector3(c[0], c[1], c[2]).sub(this.camera.position).dot(forward) : Infinity;
      if (kind === 'hole' && c && meshDistance < Infinity) {
        const h = holes[id];
        const size = typeof h?.diameter === 'number' ? h.diameter : typeof h?.width === 'number' ? (h.width as number) : 0;
        if (depth > meshDistance + Math.max(this.radius * 0.004, size * 0.5)) return;
      }
      let inside = false;
      let near = Infinity;
      let area = 0;
      for (let v = s * 2; v < (s + n) * 2; v += 2) {
        const ax = p[v * 2];
        const ay = p[v * 2 + 1];
        const bx = p[v * 2 + 2];
        const by = p[v * 2 + 3];
        if (Number.isNaN(ax) || Number.isNaN(bx)) continue;
        if (ay > y !== by > y && x < ((bx - ax) * (y - ay)) / (by - ay) + ax) inside = !inside;
        near = Math.min(near, segmentDistance2(x, y, ax, ay, bx, by));
        area += ax * by - bx * ay;
      }
      if (kind === 'outer') inside = false;
      if (!inside && near > tol2) return;
      // 中に入る穴は画面上で小さい順、線の近くだけの穴はその後（大きな値）。同じくらいの大きさなら手前のもの
      // （閉じた形の通し穴は表と裏の口が重なって見える）。
      const score = inside ? Math.abs(area) / 2 : Number.MAX_VALUE;
      const same = Math.abs(score - bestScore) <= Math.abs(bestScore) * 0.01;
      if (bestId < 0 || (score < bestScore && !same) || (same && depth < bestDepth)) {
        bestId = id;
        bestScore = score;
        bestDepth = depth;
      }
    });
    return bestId >= 0 ? bestId : null;
  }

  // ---------------------------------------------------------------------------
  // 当たり判定
  // ---------------------------------------------------------------------------

  /** 画面の 1 ピクセルがモデルの空間でどれだけの長さか（平行投影なので奥行きによらない）。 */
  private worldPerPixel(): number {
    const h = this.viewSize().h;
    return (this.camera.top - this.camera.bottom) / this.camera.zoom / h;
  }

  /** クリックした位置の、見えている面の上の点（面に当たらなければ手前のエッジ・頂点の点）。何も無ければ null。 */
  /**
   * クリックした位置の点（① の座標）。① と比較モデル（② ③ ④）のうち、若い番号のモデルの点を優先する（回転中心・ゼブラの基準点）。
   */
  private pointAt(clientX: number, clientY: number): THREE.Vector3 | null {
    for (const k of this.pickModels(clientX, clientY)) {
      const p = this.withPick(k, () => this.basePointAt(clientX, clientY));
      if (p) return this.toBase(k, p);
    }
    return null;
  }

  private basePointAt(clientX: number, clientY: number): THREE.Vector3 | null {
    const ndc = this.ndcAt(clientX, clientY);
    if (!ndc) return null;
    this.raycaster.setFromCamera(ndc, this.camera);
    const hits: { distance: number; point: THREE.Vector3 }[] = [];
    if (this.mesh && this.visibility.face) {
      // 隠した部品の三角形は面積 0 に潰してあるので当たらない。
      const h = this.raycaster.intersectObject(this.mesh, false).find((x) => x.faceIndex != null);
      if (h) hits.push(h);
    }
    const scale = this.worldPerPixel();
    if (this.lines && this.visibility.edge) {
      this.raycaster.params.Line = { threshold: scale * PICK_PIXELS_LINE };
      const h = this.raycaster
        .intersectObject(this.lines, false)
        .find((x) => x.index !== undefined && this.visible('edge', rangeIndex(this.edgeSegStarts, Math.floor(x.index / 2))));
      if (h) hits.push(h);
    }
    if (this.points && this.visibility.vertex) {
      this.raycaster.params.Points = { threshold: scale * PICK_PIXELS_POINT };
      const h = this.raycaster.intersectObject(this.points, false).find((x) => x.index !== undefined && this.visible('vertex', x.index));
      // 点の当たりは光線上の点なので、頂点そのものの位置を使う。
      if (h && h.index !== undefined && this.vertexPositions)
        hits.push({ distance: h.distance, point: new THREE.Vector3().fromArray(this.vertexPositions, h.index * 3) });
    }
    if (!hits.length) return null;
    return hits.reduce((a, b) => (b.distance < a.distance ? b : a)).point.clone();
  }

  /**
   * 計測で拾う点。手前にある頂点 → エッジ → 面の順に探し、形の上の正確な点に合わせる（exact）:
   * 頂点はその位置、直線のエッジは線の上、円のエッジは円の上、平面はクリックした点、円筒面・球面はその面の上。
   * それ以外の曲線・曲面は表示用の線・三角形の上の点なので exact = false。
   */
  private measurePointAt(clientX: number, clientY: number): MeasurePick | null {
    const ndc = this.ndcAt(clientX, clientY);
    if (!ndc) return null;
    this.raycaster.setFromCamera(ndc, this.camera);
    const meshHit =
      this.mesh && this.visibility.face ? this.raycaster.intersectObject(this.mesh, false).find((h) => h.faceIndex != null) : undefined;
    const meshDistance = meshHit?.distance ?? Infinity;
    const scale = this.worldPerPixel();
    const inFront = (d: number) => d <= meshDistance + this.radius * 0.004;
    const xyz = (v: THREE.Vector3): Vec3 => [v.x, v.y, v.z];

    if (this.points && this.visibility.vertex && this.vertexPositions) {
      // 頂点は（頂点モード以外では描いていないが）近くをクリックすれば角に合わせる。
      this.raycaster.params.Points = { threshold: scale * PICK_PIXELS_POINT };
      for (const h of this.raycaster.intersectObject(this.points, false)) {
        if (!inFront(h.distance)) break;
        if (h.index === undefined || !this.visible('vertex', h.index)) continue;
        const p = this.vertexPositions;
        return { point: [p[h.index * 3], p[h.index * 3 + 1], p[h.index * 3 + 2]], item: { kind: 'vertex', id: h.index }, exact: true };
      }
    }
    // 断面の切り口の線（このモデルのもの）。線の上の点に合わせる（表示用の三角形と平面の交わりなので概算）。
    const sectionLine = this.section?.lines ? this.sectionLines[this.active] : null;
    if (sectionLine) {
      this.raycaster.params.Line = { threshold: scale * PICK_PIXELS_LINE };
      // 線の raycast は選択に拾わないよう空にしてあるので、LineSegments の当たり判定を直接呼ぶ（レイヤーは見ない）。
      const hits: THREE.Intersection[] = [];
      THREE.LineSegments.prototype.raycast.call(sectionLine, this.raycaster, hits);
      const h = hits.sort((x, y) => x.distance - y.distance).find((x) => inFront(x.distance));
      if (h) return { point: xyz(h.point), item: null, exact: false, onSection: true };
    }
    if (this.lines && this.visibility.edge) {
      this.raycaster.params.Line = { threshold: scale * PICK_PIXELS_LINE };
      for (const h of this.raycaster.intersectObject(this.lines, false)) {
        if (!inFront(h.distance)) break;
        if (h.index === undefined) continue;
        const id = rangeIndex(this.edgeSegStarts, Math.floor(h.index / 2));
        if (!this.visible('edge', id)) continue;
        const info = this.data.edgeList[id];
        const p = xyz(h.point);
        const item: CadSelection = { kind: 'edge', id };
        if (info?.geomType === 'LINE' || info?.geomType === 'MESH_BOUNDARY') return { point: p, item, exact: true };
        const c = asVec3(info?.circleCenter);
        const d = unit(asVec3(info?.axisDirection) ?? [0, 0, 0]);
        const r = typeof info?.radius === 'number' ? info.radius : null;
        const snapped = info?.geomType === 'CIRCLE' && c && d && r ? onCircle(p, c, d, r) : null;
        return snapped ? { point: snapped, item, exact: true } : { point: p, item, exact: false };
      }
    }
    if (meshHit?.faceIndex != null) {
      const id = rangeIndex(this.faceTriStarts, meshHit.faceIndex);
      const info = this.data.faces[id];
      const p = xyz(meshHit.point);
      const item: CadSelection = { kind: 'face', id };
      const r = typeof info?.radius === 'number' ? info.radius : null;
      if (info?.geomType === 'PLANE') return { point: p, item, exact: true };
      if (info?.geomType === 'CYLINDER' && r) {
        const o = asVec3(info.axisOrigin);
        const d = unit(asVec3(info.axisDirection) ?? [0, 0, 0]);
        const snapped = o && d ? onCircle(p, o, d, r) : null;
        if (snapped) return { point: snapped, item, exact: true };
      }
      if (info?.geomType === 'SPHERE' && r) {
        const c = asVec3(info.sphereCenter);
        const snapped = c ? onSphere(p, c, r) : null;
        if (snapped) return { point: snapped, item, exact: true };
      }
      return { point: p, item, exact: false };
    }
    return null;
  }

  /**
   * 計測のモードで、今の位置で拾うもの。R・⌀ はエッジ（無ければ面）、平面どうしは面、点とエッジの法線距離は
   * 1 つめが点・2 つめがエッジ、それ以外は点。
   */
  /** 計測で拾う点・要素（① の座標）。① と比較モデルのうち、若い番号のモデルを優先する。②③④ の要素は model を持つ。 */
  private measurePickAt(clientX: number, clientY: number): MeasurePick | null {
    for (const k of this.pickModels(clientX, clientY)) {
      const pick = this.withPick(k, () => this.measurePickIn(clientX, clientY));
      if (!pick) continue;
      if (k === 0) return pick;
      const p = this.toBase(k, new THREE.Vector3(...pick.point));
      return { ...pick, point: [p.x, p.y, p.z], item: pick.item ? CadScene.tag(pick.item, k) : null, ...(pick.onSection ? { sectionModel: k } : {}) };
    }
    return null;
  }

  /** 今のモデル（withPick）で、計測で拾う点・要素（そのモデルの座標）。 */
  private measurePickIn(clientX: number, clientY: number): MeasurePick | null {
    const tool = this.measureTool;
    if (this.measureWantsPoint()) return this.measurePointAt(clientX, clientY);
    if (tool === 'pointEdge') {
      const edge = this.pickAt(clientX, clientY, 'edge');
      if (!edge) return null;
      const p = this.basePointAt(clientX, clientY);
      return { point: p ? [p.x, p.y, p.z] : [0, 0, 0], item: edge, exact: true };
    }
    const item = (tool === 'radius' ? this.pickAt(clientX, clientY, 'edge') : null) ?? this.pickAt(clientX, clientY, 'face');
    if (!item) return null;
    const p = this.basePointAt(clientX, clientY);
    return { point: p ? [p.x, p.y, p.z] : [0, 0, 0], item, exact: true };
  }

  /** クリック・ホバーで選ぶ要素。① と比較モデルのうち、若い番号のモデルを優先する（②③④ の要素は model を持つ）。 */
  private pickAny(clientX: number, clientY: number): CadSelection | null {
    for (const k of this.pickModels(clientX, clientY)) {
      const item = this.withPick(k, () => this.pickAt(clientX, clientY));
      if (item) return CadScene.tag(item, k);
    }
    return null;
  }

  private pickAt(clientX: number, clientY: number, mode: CadKind = this.mode): CadSelection | null {
    const ndc = this.ndcAt(clientX, clientY);
    if (!ndc) {
      this.lastMeshHit = null;
      return null;
    }
    this.raycaster.setFromCamera(ndc, this.camera);
    const meshHit =
      this.mesh && this.visibility.face ? this.raycaster.intersectObject(this.mesh, false).find((h) => h.faceIndex != null) : undefined;
    this.lastMeshHit = meshHit ?? null;
    const meshDistance = meshHit?.distance ?? Infinity;
    const scale = this.worldPerPixel();
    // 面の手前にあるもの（同じ面上の線・点を含む）だけを当てる。
    const inFront = (d: number) => d <= meshDistance + this.radius * 0.004;
    const edgeAt = (): number | null => {
      if (!this.lines || !this.visibility.edge) return null;
      this.raycaster.params.Line = { threshold: scale * PICK_PIXELS_LINE };
      for (const h of this.raycaster.intersectObject(this.lines, false)) {
        if (!inFront(h.distance)) break;
        if (h.index === undefined) continue;
        const id = rangeIndex(this.edgeSegStarts, Math.floor(h.index / 2));
        if (this.visible('edge', id)) return id;
      }
      return null;
    };
    const vertexAt = (): number | null => {
      if (!this.points || !this.visibility.vertex) return null;
      this.raycaster.params.Points = { threshold: scale * PICK_PIXELS_POINT };
      for (const h of this.raycaster.intersectObject(this.points, false)) {
        if (!inFront(h.distance)) break;
        if (h.index !== undefined && this.visible('vertex', h.index)) return h.index;
      }
      return null;
    };

    if (mode === 'edge') {
      const id = edgeAt();
      return id === null ? null : { kind: 'edge', id };
    }
    if (mode === 'vertex') {
      const id = vertexAt();
      return id === null ? null : { kind: 'vertex', id };
    }
    if (mode === 'hole' || mode === 'outer') {
      const id = this.loopAt(mode, clientX, clientY, meshDistance);
      return id === null ? null : { kind: mode, id };
    }
    const faceId = meshHit?.faceIndex != null ? rangeIndex(this.faceTriStarts, meshHit.faceIndex) : null;
    if (mode === 'part') {
      // 面が無い部品（DXF の線だけのレイヤー等）も選べるよう、面に当たらなければエッジ・点で探す。
      let part = faceId !== null ? this.data.faces[faceId]?.part : undefined;
      if (part === undefined) {
        const edge = edgeAt();
        part = edge !== null ? this.data.edgeList[edge]?.part : undefined;
      }
      if (part === undefined) {
        const vertex = vertexAt();
        part = vertex !== null ? this.data.vertexList[vertex]?.part : undefined;
      }
      return part === undefined ? null : { kind: 'part', id: part };
    }
    return mode === 'face' && faceId !== null ? { kind: 'face', id: faceId } : null;
  }

  // ---------------------------------------------------------------------------
  // 範囲選択
  // ---------------------------------------------------------------------------

  /** 点の並び（xyz の繰り返し）を画面上の位置（1 つの画面＝分けたときはその画面の中のピクセル）にする。カメラの後ろの点は NaN。 */
  private project(positions: Float32Array): Float32Array {
    const m = new THREE.Matrix4().multiplyMatrices(this.camera.projectionMatrix, this.camera.matrixWorldInverse).elements;
    const { w, h } = this.viewSize();
    const n = positions.length / 3;
    const out = new Float32Array(n * 2);
    // 断面で切り取った側の点は枠に入らないものとする（範囲選択で描いていない所を選ばない）。
    const plane = this.sectionPlaneLocal();
    for (let i = 0; i < n; i++) {
      const x = positions[i * 3];
      const y = positions[i * 3 + 1];
      const z = positions[i * 3 + 2];
      const cw = m[3] * x + m[7] * y + m[11] * z + m[15];
      if (cw <= 1e-9 || (plane && plane.normal.x * x + plane.normal.y * y + plane.normal.z * z + plane.constant < 0)) {
        out[i * 2] = out[i * 2 + 1] = NaN;
        continue;
      }
      out[i * 2] = (((m[0] * x + m[4] * y + m[8] * z + m[12]) / cw + 1) / 2) * w;
      out[i * 2 + 1] = ((1 - (m[1] * x + m[5] * y + m[9] * z + m[13]) / cw) / 2) * h;
    }
    return out;
  }

  /**
   * 枠 r（canvas 内のピクセル）で囲んだ、今の種類の要素。奥に隠れているものも含む（見えている形の裏側も選べる）。
   * window は要素の点がすべて枠の中、crossing は枠の中に点があるか、線・三角形が枠に掛かるもの。
   */
  private boxPick(r: Rect, crossing: boolean): CadSelection[] {
    const inside = (p: Float32Array, i: number) => {
      const x = p[i * 2];
      const y = p[i * 2 + 1];
      return x >= r.x0 && x <= r.x1 && y >= r.y0 && y <= r.y1;
    };
    // 0 = 掛からない、1 = 掛かる（一部が中）、2 = すべて中。
    const faceHits = (): Uint8Array => {
      const out = new Uint8Array(this.data.faces.length);
      if (!this.meshPositions || !this.baseIndices) return out;
      const p = this.project(this.meshPositions);
      const idx = this.baseIndices;
      this.data.mesh.faceRanges.forEach(([s, c], id) => {
        if (!c || !this.visible('face', id)) return;
        const [lo, hi] = this.faceVertexRanges[id];
        let all = true;
        let any = false;
        for (let v = lo; v < hi; v++) {
          if (inside(p, v)) any = true;
          else all = false;
        }
        if (all) out[id] = 2;
        else if (any) out[id] = 1;
        else if (crossing) {
          for (let t = s; t < s + c; t++) {
            const a = idx[t * 3];
            const b = idx[t * 3 + 1];
            const d = idx[t * 3 + 2];
            if (triangleCrossesRect(p[a * 2], p[a * 2 + 1], p[b * 2], p[b * 2 + 1], p[d * 2], p[d * 2 + 1], r)) {
              out[id] = 1;
              break;
            }
          }
        }
      });
      return out;
    };
    const edgeHits = (): Uint8Array => {
      const out = new Uint8Array(this.data.edgeList.length);
      if (!this.edgePositions) return out;
      const p = this.project(this.edgePositions);
      this.data.edges.ranges.forEach(([s, n], id) => {
        if (!n || !this.visible('edge', id)) return;
        let all = true;
        let any = false;
        for (let v = s * 2; v < (s + n) * 2; v++) {
          if (inside(p, v)) any = true;
          else all = false;
        }
        if (all) out[id] = 2;
        else if (any) out[id] = 1;
        else if (crossing) {
          for (let v = s * 2; v < (s + n) * 2; v += 2) {
            if (segmentCrossesRect(p[v * 2], p[v * 2 + 1], p[v * 2 + 2], p[v * 2 + 3], r)) {
              out[id] = 1;
              break;
            }
          }
        }
      });
      return out;
    };
    const vertexHits = (): Uint8Array => {
      const out = new Uint8Array(this.data.vertexList.length);
      if (!this.vertexPositions) return out;
      const p = this.project(this.vertexPositions);
      this.data.vertexList.forEach((info, id) => {
        // 頂点を選ぶとき以外は、見えている単独の点だけを数える（形の角の頂点は描いていないため）。
        const shown = this.mode === 'vertex' || info.free;
        if (shown && this.visible('vertex', id) && inside(p, id)) out[id] = 2;
      });
      return out;
    };
    const loopHits = (kind: CadLoopKind): Uint8Array => {
      const out = new Uint8Array(this.loopItems(kind).length);
      const layer = this.loops[kind];
      if (!layer) return out;
      const ranges = layer.ranges;
      const p = this.project(layer.positions);
      ranges.forEach(([s, n], id) => {
        if (!n || !this.visible(kind, id)) return;
        let all = true;
        let any = false;
        for (let v = s * 2; v < (s + n) * 2; v++) {
          if (inside(p, v)) any = true;
          else all = false;
        }
        if (all) out[id] = 2;
        else if (any) out[id] = 1;
        else if (crossing) {
          for (let v = s * 2; v < (s + n) * 2; v += 2) {
            if (segmentCrossesRect(p[v * 2], p[v * 2 + 1], p[v * 2 + 2], p[v * 2 + 3], r)) {
              out[id] = 1;
              break;
            }
          }
        }
      });
      return out;
    };
    const ok = (hit: number) => (crossing ? hit > 0 : hit === 2);
    const pickIds = (hits: Uint8Array) => Array.from(hits.keys()).filter((i) => ok(hits[i]));

    switch (this.mode) {
      case 'face':
        if (this.meshBoxSelect && this.active === 0) return this.boxPickTriangles(r, crossing);
        return pickIds(faceHits()).map((id) => ({ kind: 'face' as const, id }));
      case 'edge':
        return pickIds(edgeHits()).map((id) => ({ kind: 'edge' as const, id }));
      case 'vertex':
        return pickIds(vertexHits()).map((id) => ({ kind: 'vertex' as const, id }));
      case 'hole':
      case 'outer': {
        const kind = this.mode;
        return pickIds(loopHits(kind)).map((id) => ({ kind, id }));
      }
      case 'part': {
        // 部品は、見えている面・エッジ・単独の点をまとめて判定する（window はすべて中、crossing はどれか 1 つ）。
        const parts = this.data.parts ?? [];
        const all = new Array<boolean>(parts.length).fill(true);
        const any = new Array<boolean>(parts.length).fill(false);
        const has = new Array<boolean>(parts.length).fill(false);
        const add = (items: { part?: number }[], hits: Uint8Array, counted: (id: number) => boolean) => {
          items.forEach((info, id) => {
            const pi = info.part;
            if (pi === undefined || pi >= parts.length || !this.shown('part', pi) || !counted(id)) return;
            has[pi] = true;
            if (ok(hits[id])) any[pi] = true;
            if (hits[id] !== 2) all[pi] = false;
          });
        };
        if (this.visibility.face) add(this.data.faces, faceHits(), (id) => (this.data.mesh.faceRanges[id]?.[1] ?? 0) > 0);
        if (this.visibility.edge) add(this.data.edgeList, edgeHits(), (id) => (this.data.edges.ranges[id]?.[1] ?? 0) > 0);
        if (this.visibility.vertex) add(this.data.vertexList, vertexHits(), (id) => !!this.data.vertexList[id]?.free);
        return parts
          .map((_, id) => id)
          .filter((id) => has[id] && (crossing ? any[id] : all[id]))
          .map((id) => ({ kind: 'part' as const, id }));
      }
    }
  }

  /**
   * 枠 r で囲んだ ① の三角形を、面ごとにまとめた選択（位置合わせの部分ベストフィット）。window は 3 点とも枠の中、
   * crossing は枠に掛かる三角形。面の三角形がすべて入れば面全体（tris を付けない）。
   */
  private boxPickTriangles(r: Rect, crossing: boolean): CadSelection[] {
    if (!this.meshPositions || !this.baseIndices) return [];
    const p = this.project(this.meshPositions);
    const idx = this.baseIndices;
    const inside = (v: number) => {
      const x = p[v * 2];
      const y = p[v * 2 + 1];
      return x >= r.x0 && x <= r.x1 && y >= r.y0 && y <= r.y1;
    };
    const out: CadSelection[] = [];
    this.data.mesh.faceRanges.forEach(([s, c], id) => {
      if (!c || !this.visible('face', id)) return;
      const tris: number[] = [];
      for (let t = s; t < s + c; t++) {
        const a = idx[t * 3];
        const b = idx[t * 3 + 1];
        const d = idx[t * 3 + 2];
        const ia = inside(a);
        const ib = inside(b);
        const id2 = inside(d);
        const hit = crossing
          ? ia || ib || id2 || triangleCrossesRect(p[a * 2], p[a * 2 + 1], p[b * 2], p[b * 2 + 1], p[d * 2], p[d * 2 + 1], r)
          : ia && ib && id2;
        if (hit) tris.push(t);
      }
      if (!tris.length) return;
      out.push(tris.length === c ? { kind: 'face', id } : { kind: 'face', id, tris });
    });
    return out;
  }

  private localPoint(e: PointerEvent): { x: number; y: number } {
    const rect = this.renderer.domElement.getBoundingClientRect();
    return { x: e.clientX - rect.left, y: e.clientY - rect.top };
  }

  private boxRect(e: PointerEvent): Rect | null {
    if (!this.downAt) return null;
    const a = this.localPoint(e);
    const rect = this.renderer.domElement.getBoundingClientRect();
    const b = { x: this.downAt.x - rect.left, y: this.downAt.y - rect.top };
    return { x0: Math.min(a.x, b.x), y0: Math.min(a.y, b.y), x1: Math.max(a.x, b.x), y1: Math.max(a.y, b.y) };
  }

  private readonly handlePointerDown = (e: PointerEvent) => {
    this.downAt = { x: e.clientX, y: e.clientY };
    this.boxing = (this.boxMode !== 'off' || this.regionPicking()) && e.button === 0;
    if (this.boxing) this.renderer.domElement.setPointerCapture(e.pointerId);
  };

  private readonly handlePointerUp = (e: PointerEvent) => {
    const down = this.downAt;
    const boxing = this.boxing;
    const rect = boxing ? this.boxRect(e) : null;
    this.downAt = null;
    this.boxing = false;
    this.boxEl.hidden = true;
    if (!down || e.button !== 0) return;
    if (Math.hypot(e.clientX - down.x, e.clientY - down.y) > CLICK_MOVE_PIXELS) {
      // 枠は押した画面の中の位置にして比べる。重ねているときは若い番号のモデルから、要素が枠に入ったモデルのものを選ぶ。
      // 範囲の最大値を出している間は、枠は選択でなく最大値の吹き出しにする（色の無い所だけを囲んだときは何もしない）。
      if (boxing && rect && this.regionPicking()) {
        this.addValueRegionAt(rect, down);
        return;
      }
      const pane = this.paneIndexAt(down.x, down.y);
      if (boxing && rect) {
        const p = this.paneRects()[pane];
        const r = { x0: rect.x0 - p.x, y0: rect.y0 - p.y, x1: rect.x1 - p.x, y1: rect.y1 - p.y };
        let items: CadSelection[] = [];
        for (const k of this.pickModels(down.x, down.y)) {
          items = this.withPick(k, () => this.boxPick(r, this.boxMode === 'crossing')).map((x) => CadScene.tag(x, k));
          if (items.length) break;
        }
        this.callbacks.onBoxPick(items, e.ctrlKey || e.metaKey);
      }
      return;
    }
    if (this.zebraBasePicking) {
      const p = this.pointAt(e.clientX, e.clientY);
      if (p) this.callbacks.onZebraBasePick?.([p.x, p.y, p.z]);
      return;
    }
    if (this.datumPicking) {
      // データムは ① の上で拾う。
      const pick = this.pickModels(e.clientX, e.clientY).includes(0) ? this.withPick(0, () => this.datumPickAt(e.clientX, e.clientY)) : null;
      if (pick) this.callbacks.onDatumPick?.(pick);
      return;
    }
    if (this.pivotPicking) {
      const p = this.pointAt(e.clientX, e.clientY);
      if (p) this.setPivot(p);
      else this.clearPivot();
      this.callbacks.onPivotSet?.();
      return;
    }
    if (this.measureTool) {
      const pick = this.measurePickAt(e.clientX, e.clientY);
      if (pick) {
        this.measurePane = this.paneIndexAt(e.clientX, e.clientY);
        this.callbacks.onMeasurePick?.(pick);
      }
      return;
    }
    // 値の吹き出しのモードでは、クリックはその点の値の吹き出しにするだけで、面などを選ばない（モードの間は選択をしない。
    // 色の無い所のクリックで選択が変わると、値を見ている途中で選択が崩れるため）。
    if (this.valuePicking) {
      this.addValueProbeAt(e.clientX, e.clientY);
      return;
    }
    const item = this.pickAny(e.clientX, e.clientY);
    if (item?.kind === 'hole' && this.callbacks.onPickGroup) {
      const k = item.model ?? 0;
      this.callbacks.onPickGroup(this.withModel(k, () => this.holeGroupOf(item.id)).map((id) => CadScene.tag({ kind: 'hole' as const, id }, k)));
      return;
    }
    if (item) this.callbacks.onPick(item);
  };

  private readonly handlePointerMove = (e: PointerEvent) => {
    if (this.boxing) {
      const r = this.boxRect(e);
      if (r && Math.max(r.x1 - r.x0, r.y1 - r.y0) > CLICK_MOVE_PIXELS) {
        Object.assign(this.boxEl.style, { left: `${r.x0}px`, top: `${r.y0}px`, width: `${r.x1 - r.x0}px`, height: `${r.y1 - r.y0}px` });
        this.boxEl.hidden = false;
      }
      return;
    }
    // ドラッグ（回転・移動）中は当たり判定をしない（重いモデルで操作が引っかかるため）。
    if (e.buttons !== 0) return;
    // 当たり判定（三角形をすべて調べる）は重いので、マウスが動くたびではなく 1 フレームに 1 回、最後の位置だけで行う。
    // 前の判定が遅かった（大きなモデル）ときは、マウスが止まってから行う（動かしている間に画面が引っかからないように）。
    this.hoverPoint = { x: e.clientX, y: e.clientY };
    if (this.lastHoverMs > SLOW_HOVER_MS) {
      window.clearTimeout(this.hoverTimer);
      this.hoverTimer = window.setTimeout(() => this.processHover(), HOVER_REST_MS);
      return;
    }
    if (!this.hoverRaf)
      this.hoverRaf = requestAnimationFrame(() => {
        this.hoverRaf = 0;
        this.processHover();
      });
  };

  private hoverPoint: { x: number; y: number } | null = null;
  private hoverRaf = 0;
  private hoverTimer = 0;
  private lastHoverMs = 0;

  /** 最後にマウスを乗せた位置の当たり判定（handlePointerMove が 1 フレームに 1 回・止まってから呼ぶ）。 */
  private processHover(): void {
    const p = this.hoverPoint;
    if (!p) return;
    const started = performance.now();
    this.hoverAt(p.x, p.y);
    this.lastHoverMs = performance.now() - started;
  }

  private hoverAt(clientX: number, clientY: number): void {
    const e = { clientX, clientY };
    if (this.datumPicking) {
      // データムを拾うモードでは、拾う点（穴なら穴の中心）に印を出す。
      const pick = this.pickModels(e.clientX, e.clientY).includes(0) ? this.withPick(0, () => this.datumPickAt(e.clientX, e.clientY)) : null;
      this.setHoverMarker(pick ? (pick.type === 'point' ? pick.point : pick.center) : null);
      return;
    }
    // 偏差・曲率の表示中は、マウスの下の比較モデルの値を出す（分けた画面では、その画面に映すモデル）。
    const scalarShown = !!this.deviationDisplay || this.surfaceDisplay.mode === 'scalar';
    this.callbacks.onComparisonHover?.(scalarShown && this.comparisons.some(Boolean) ? this.comparisonValueAt(e.clientX, e.clientY) : null);
    let item: CadSelection | null;
    if (this.measureTool) {
      // 計測では、拾う要素を浮かせ、点を使う計測は拾う点（角・円の上などに合わせた点）に印を出す。
      const pick = this.measurePickAt(e.clientX, e.clientY);
      item = pick?.item ?? null;
      this.setHoverMarker(pick && this.measureWantsPoint() ? pick.point : null);
    } else {
      item = this.pickAny(e.clientX, e.clientY);
      if (this.surfaceDisplay.mode === 'scalar') this.callbacks.onScalarHover?.(this.scalarAtLastHit());
      // 値の吹き出しのモードでは選ばないので、要素を浮かせない。
      if (this.valuePicking) item = null;
    }
    this.setHover(item);
  }

  /** マウスを乗せている要素を変える（そのモデルの状態で浮かせ、前のモデルの浮かせを消す）。 */
  private setHover(item: CadSelection | null): void {
    const k = item?.model ?? 0;
    const local = item ? { kind: item.kind, id: item.id } : null;
    const cur = this.withModel(this.hoverModel, () => this.hover);
    const same = this.hoverModel === k && (local && cur ? local.kind === cur.kind && local.id === cur.id : local === cur);
    if (same) return;
    if (this.hoverModel !== k) {
      this.withModel(this.hoverModel, () => {
        this.hover = null;
        this.hoverHoles = new Set();
        this.refreshColors();
      });
    }
    this.hoverModel = k;
    this.withModel(k, () => {
      this.hover = local;
      this.updateHoverHoles();
      this.refreshColors();
    });
    this.callbacks.onHover(item);
  }

  private readonly handlePointerLeave = () => {
    // 待っている当たり判定は捨てる（離れた後に浮かせが戻らないように）。
    this.hoverPoint = null;
    window.clearTimeout(this.hoverTimer);
    this.setHoverMarker(null);
    this.callbacks.onScalarHover?.(null);
    this.callbacks.onComparisonHover?.(null);
    this.setHover(null);
  };

  /**
   * 視点を動かしている間（回転・移動・拡大縮小）は、三角形の多い表示で描画の解像度（ピクセル比）を下げて軽くし、
   * 止まって INTERACTION_REST_MS 経ったら元に戻して描き直す（80 万三角形 × 数モデルのゼブラでも回せるように）。
   */
  private noteInteraction(): void {
    const low = this.interactivePixelRatio();
    if (low === null) return;
    if (this.renderer.getPixelRatio() !== low) this.renderer.setPixelRatio(low);
    window.clearTimeout(this.interactionTimer);
    this.interactionTimer = window.setTimeout(() => {
      const full = window.devicePixelRatio || 1;
      if (this.renderer.getPixelRatio() !== full) {
        this.renderer.setPixelRatio(full);
        this.render();
      }
    }, INTERACTION_REST_MS);
  }

  /** 視点を動かしている間のピクセル比（下げなくてよい軽い表示なら null）。 */
  private interactivePixelRatio(): number | null {
    const full = window.devicePixelRatio || 1;
    let tris = 0;
    for (let k = 0; k < Math.max(1, this.models.length); k++) {
      const st = this.stateOfModel(k);
      const idx = st?.baseIndices as Uint32Array | null | undefined;
      const mesh = st?.mesh as THREE.Mesh | null | undefined;
      if (idx && mesh && (k === 0 || this.comparisons[k - 1]?.group.visible || this.split !== 'single')) tris += idx.length / 3;
    }
    // 解析の表示（ゼブラ・カラーマップ）は 1 ピクセルごとの計算が重いので、少ない三角形から下げる。
    const heavyShading = this.surfaceDisplay.mode !== 'normal' || !!this.deviationDisplay;
    const limit = heavyShading ? INTERACTIVE_TRIANGLES / 2 : INTERACTIVE_TRIANGLES;
    if (tris < limit) return null;
    const ratio = Math.min(full, tris >= limit * 4 ? 0.75 : 1);
    return ratio < full ? ratio : null;
  }

  private interactionTimer = 0;

  private requestRender(): void {
    if (this.renderQueued) return;
    this.renderQueued = true;
    requestAnimationFrame(() => {
      this.renderQueued = false;
      this.render();
    });
  }

  /**
   * 画面分割で ② ③ ④ の画面に重ねる ① の縞の境界線（① がゼブラの表示で「① の境界線を重ねる」がオン、① の面が見えているとき）。
   * ① の解析表示の材質と uniform を共有するので、その材質が変わったら作り直す。
   */
  private baseLinesSource(): { lines: ZebraBaseLines; mesh: THREE.Mesh; color: string } | null {
    if (this.split === 'single') return null;
    const st = this.stateOfModel(0);
    const display = st?.surfaceDisplay as SurfaceDisplay | undefined;
    const mesh = st?.mesh as THREE.Mesh | null | undefined;
    const material = st?.surfaceMaterial as THREE.ShaderMaterial | null | undefined;
    if (display?.mode !== 'zebra' || !display.zebra.baseLines || !mesh?.visible || !material || mesh.material !== material) return null;
    if (this.baseLines?.surface !== material) {
      this.baseLines?.dispose();
      this.baseLines = new ZebraBaseLines(material);
    }
    return { lines: this.baseLines, mesh, color: display.zebra.baseLineColor };
  }

  /**
   * 今の画面（ビューポート）に ① のエッジを重ねる（画面分割の ② ③ ④ の画面用）。奥行きを消して ① の面で奥行きだけを書き、
   * ① の画面と同じように ① の面の裏に回ったエッジは隠す（① の面を映していなければすべて描く）。
   */
  private renderBaseEdges(): void {
    const st = this.stateOfModel(0);
    const lines = st?.lines as THREE.LineSegments | null | undefined;
    const mesh = st?.mesh as THREE.Mesh | null | undefined;
    if (!lines?.visible) return;
    const autoClear = this.renderer.autoClear;
    const layers = this.camera.layers.mask;
    this.renderer.autoClear = false;
    this.camera.layers.enableAll();
    try {
      this.renderer.clearDepth();
      if (mesh?.visible) {
        if (!this.baseEdgeDepth) {
          // ① の面と同じ polygonOffset にして、エッジが面に埋もれないようにする。
          const material = new THREE.MeshBasicMaterial({
            colorWrite: false,
            side: THREE.DoubleSide,
            polygonOffset: true,
            polygonOffsetFactor: 1,
            polygonOffsetUnits: 1
          });
          const depth = new THREE.Mesh(mesh.geometry, material);
          depth.matrixAutoUpdate = false;
          this.baseEdgeDepth = { scene: new THREE.Scene(), mesh: depth };
          this.baseEdgeDepth.scene.add(depth);
        }
        const depth = this.baseEdgeDepth.mesh;
        depth.geometry = mesh.geometry;
        depth.matrix.copy(mesh.matrixWorld);
        depth.matrixWorld.copy(mesh.matrixWorld);
        this.renderer.render(this.baseEdgeDepth.scene, this.camera);
      }
      // ① の線をそのまま描く（線だけを根にして描くので、ほかの物は描かれない）。
      this.renderer.render(lines, this.camera);
    } finally {
      this.renderer.autoClear = autoClear;
      this.camera.layers.mask = layers;
    }
  }

  private render(): void {
    this.syncPatchHighlight();
    // 断面のクリップ面は、解析表示などで材質が入れ替わっても効くよう、描くたびに当て直す（物の数は数十なので軽い）。
    if (this.sectionPlane || this.sectionClipDirty) this.applySectionClipping();
    if (this.surfaceMaterial && this.mesh?.material === this.surfaceMaterial) {
      // 視点に固定した照明・陰影の向きは、カメラが動くたびに合わせる。
      updateSurfaceUniforms(this.surfaceMaterial, this.camera, displayZebra(this.surfaceDisplay), this.zebraFrozenQ);
      if (this.lightGuide?.group.visible && this.surfaceDisplay.mode === 'zebra') {
        this.lightGuide.update(this.surfaceDisplay.zebra, this.center, this.radius);
      }
    }
    {
      // 艶のキーライトの光源と軌跡。視点に固定した光なので、今のカメラの向きで描く。
      const shown = this.glossLightShown();
      if (shown && !this.glossGizmo) {
        this.glossGizmo = new GlossLightGizmo();
        this.scene.add(this.glossGizmo.group);
      }
      if (this.glossGizmo) {
        this.glossGizmo.group.visible = shown;
        const display = this.stateOfModel(0)?.surfaceDisplay as SurfaceDisplay | undefined;
        if (shown && display?.mode === 'zebra') {
          const frame = this.glossFrame();
          this.glossGizmo.update(
            frame.center,
            this.camera.quaternion,
            glossKeyLightView(display.zebra.glossLightDeg ?? 0, undefined, display.zebra.glossLightTiltDeg),
            frame.radius,
            this.worldPerPixel(),
            normalizeGlossDiffuse(display.zebra.glossDiffuse)
          );
        }
      }
    }
    // 断面の平面の矢印・輪は、ゼブラの光源のギズモと同じく画面の上で同じ大きさに描く。
    if (this.sectionVisual?.group.visible) this.sectionVisual.setHandleSize(GIZMO_PIXELS * this.worldPerPixel());
    if (this.zebraGizmo) {
      // 光源のギズモは、回す中心に回転・位置の欄と同じ軸で、画面の上で同じ大きさに描く。
      const shown = this.gizmoShown();
      this.zebraGizmo.group.visible = shown;
      const display = this.stateOfModel(0)?.surfaceDisplay as SurfaceDisplay | undefined;
      if (shown && display?.mode === 'zebra') {
        const z = display.zebra;
        const q = this.zebraCamQ();
        this.zebraGizmo.update(zebraPivot(z, q, this.center), zebraAxesQuaternion(z, q), GIZMO_PIXELS * this.worldPerPixel(), z.light === 'plane');
      }
    }
    this.comparisons.forEach((l, i) => {
      const st = l ? this.stateOfModel(i + 1) : undefined;
      const m = st?.surfaceMaterial as THREE.ShaderMaterial | null | undefined;
      const disp = st?.surfaceDisplay as SurfaceDisplay | undefined;
      if (m && (st?.mesh as THREE.Mesh | null)?.material === m) updateSurfaceUniforms(m, this.camera, displayZebra(disp), this.zebraFrozenQ);
    });
    const baseLines = this.baseLinesSource();
    // ピン・クランプ: 1 画面では全モデルの結果をまとめた組、画面分割ではモデルごとの組（レイヤーで画面ごとに描き分ける）。
    this.fixtureGroups.forEach((g, i) => (g.visible = this.split === 'single' ? i === 4 : i < 4));
    if (this.split === 'single') {
      // 偏差の色で比較モデルを重ねているときは、① の面を描かない（① の内側に入った部分 = 負の偏差が隠れないように。
      // エッジは描く。当たり判定は面を描かなくても効く）。
      const hideBase = !!this.deviationDisplay && this.comparisons.some((l) => !!l && !!l.values && l.group.visible);
      const meshVisible = this.mesh?.visible ?? false;
      if (hideBase && this.mesh) this.mesh.visible = false;
      this.camera.layers.enableAll();
      this.renderer.render(this.scene, this.camera);
      if (this.mesh) this.mesh.visible = meshVisible;
    } else {
      // 画面分割: 同じカメラで、画面ごとにそのモデルのレイヤーだけを描く（比較モデルは重ねないので不透明にする）。
      const H = Math.max(this.container.clientHeight, 1);
      this.renderer.setScissorTest(true);
      this.paneRects().forEach((r, i) => {
        const model = this.paneModel(i);
        const y = H - r.y - r.h;
        this.renderer.setViewport(r.x, y, r.w, r.h);
        this.renderer.setScissor(r.x, y, r.w, r.h);
        this.camera.layers.set(Math.max(0, model));
        const l = model > 0 ? this.comparisons[model - 1] : null;
        const shown = l?.group.visible ?? false;
        if (l) {
          l.group.visible = true;
          this.applyComparisonLook(model - 1, true);
        }
        this.renderer.render(this.scene, this.camera);
        if (l) {
          l.group.visible = shown;
          this.applyComparisonLook(model - 1);
          // ② ③ ④ の画面に ① の縞の白と黒の境界線を重ねる。
          if (baseLines) baseLines.lines.render(this.renderer, this.camera, baseLines.mesh, baseLines.color);
          // ② ③ ④ の画面に ① のエッジを重ねる。
          if (this.baseEdgesOnPanes) this.renderBaseEdges();
        }
      });
      this.renderer.setScissorTest(false);
      this.renderer.setViewport(0, 0, this.container.clientWidth, this.container.clientHeight);
      this.camera.layers.enableAll();
    }
    this.renderGizmo();
    this.placeMeasureLabels();
    this.placePmiLabels();
    this.placeValueLabels();
  }
}

interface Rect {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

function pointInRect(x: number, y: number, r: Rect): boolean {
  return x >= r.x0 && x <= r.x1 && y >= r.y0 && y <= r.y1;
}

/** 点 (x, y) から線分 ab までの距離の 2 乗（画面上）。 */
function segmentDistance2(x: number, y: number, ax: number, ay: number, bx: number, by: number): number {
  const dx = bx - ax;
  const dy = by - ay;
  const ll = dx * dx + dy * dy;
  const t = ll > 0 ? Math.max(0, Math.min(1, ((x - ax) * dx + (y - ay) * dy) / ll)) : 0;
  const qx = ax + dx * t - x;
  const qy = ay + dy * t - y;
  return qx * qx + qy * qy;
}

/** 線分 ab と線分 cd が交わるか。 */
function segmentsCross(ax: number, ay: number, bx: number, by: number, cx: number, cy: number, dx: number, dy: number): boolean {
  const o = (px: number, py: number, qx: number, qy: number, rx: number, ry: number) => (qx - px) * (ry - py) - (qy - py) * (rx - px);
  const d1 = o(cx, cy, dx, dy, ax, ay);
  const d2 = o(cx, cy, dx, dy, bx, by);
  const d3 = o(ax, ay, bx, by, cx, cy);
  const d4 = o(ax, ay, bx, by, dx, dy);
  return ((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0)) && ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0));
}

/** 画面上の線分が枠に掛かるか（カメラの後ろの点 = NaN を含む線分は掛からないとする）。 */
function segmentCrossesRect(ax: number, ay: number, bx: number, by: number, r: Rect): boolean {
  if (Number.isNaN(ax) || Number.isNaN(bx)) return false;
  if (pointInRect(ax, ay, r) || pointInRect(bx, by, r)) return true;
  return (
    segmentsCross(ax, ay, bx, by, r.x0, r.y0, r.x1, r.y0) ||
    segmentsCross(ax, ay, bx, by, r.x1, r.y0, r.x1, r.y1) ||
    segmentsCross(ax, ay, bx, by, r.x1, r.y1, r.x0, r.y1) ||
    segmentsCross(ax, ay, bx, by, r.x0, r.y1, r.x0, r.y0)
  );
}

/** 画面上の三角形が枠に掛かるか（辺が枠と交わるか、枠が三角形の中にある）。 */
function triangleCrossesRect(ax: number, ay: number, bx: number, by: number, cx: number, cy: number, r: Rect): boolean {
  if (Number.isNaN(ax) || Number.isNaN(bx) || Number.isNaN(cx)) return false;
  if (segmentCrossesRect(ax, ay, bx, by, r) || segmentCrossesRect(bx, by, cx, cy, r) || segmentCrossesRect(cx, cy, ax, ay, r)) return true;
  // 枠が三角形より小さく、三角形の中にすっぽり入っている場合（枠の中心で調べる）。
  const px = (r.x0 + r.x1) / 2;
  const py = (r.y0 + r.y1) / 2;
  const s1 = (bx - ax) * (py - ay) - (by - ay) * (px - ax);
  const s2 = (cx - bx) * (py - by) - (cy - by) * (px - bx);
  const s3 = (ax - cx) * (py - cy) - (ay - cy) * (px - cx);
  return (s1 >= 0 && s2 >= 0 && s3 >= 0) || (s1 <= 0 && s2 <= 0 && s3 <= 0);
}

/**
 * 書き換えた配列の範囲を集め、GPU へはその範囲だけを送る（範囲が多すぎるときは、まとめて 1 つの範囲にする）。
 * 何も変わっていなければ送らない。
 */
class DirtyRanges {
  private readonly list: [number, number][] = [];

  add(start: number, end: number): void {
    const last = this.list[this.list.length - 1];
    // 直前の範囲に続く・重なるときだけまとめる（前へ戻る範囲は別に持つ。まとめると範囲の頭が抜ける）。
    if (last && start >= last[0] && start <= last[1]) last[1] = Math.max(last[1], end);
    else this.list.push([start, end]);
  }

  apply(attr: THREE.BufferAttribute): void {
    if (!this.list.length) return;
    // 前の範囲は消さずに足す（three.js は描くときまで範囲を溜めて送り、送ったら自分で消す。同じフレームで 2 回書き換えたとき
    // ここで消すと、先に書き換えた範囲が GPU へ送られず、古い色が残る）。
    if (this.list.length > MAX_UPDATE_RANGES) {
      const lo = Math.min(...this.list.map((r) => r[0]));
      const hi = Math.max(...this.list.map((r) => r[1]));
      attr.addUpdateRange(lo, hi - lo);
    } else for (const [a, b] of this.list) attr.addUpdateRange(a, b - a);
    attr.needsUpdate = true;
  }
}

/** starts（昇順）のうち value 以下で最大のものの位置（範囲の番号）。空の範囲（同じ starts が続く）は後ろを選ぶ。 */
function rangeIndex(starts: number[], value: number): number {
  let lo = 0;
  let hi = starts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (starts[mid] <= value) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}

function srgbToLinear(c: number): number {
  return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
}
