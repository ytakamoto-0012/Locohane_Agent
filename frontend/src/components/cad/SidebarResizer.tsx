/**
 * 3D ビューアの左のパネルの幅を変えるつまみ（パネルと 3D 表示の境目）。ドラッグか左右の矢印キーで変え、ダブルクリックで既定に戻す。
 * 幅はこのブラウザに覚えておき、どのモデルでも同じ幅で開く。スマホの配置では出さない（styles.css）。
 */
import { useRef, useState, type KeyboardEvent, type PointerEvent } from 'react';
import { useI18n } from '../../i18n';

const KEY = 'locohane.cadViewer.sidebarWidth';
// styles.css の .cad-sidebar の幅と同じ値。
const DEFAULT_WIDTH = 230;
const MIN_WIDTH = 180;
// ビューアの幅に対する上限（styles.css の .cad-sidebar-left の max-width と同じ値）。
const MAX_RATIO = 0.5;
const KEY_STEP = 16;

function load(): number {
  try {
    const v = Number(localStorage.getItem(KEY));
    return Number.isFinite(v) && v >= MIN_WIDTH ? v : DEFAULT_WIDTH;
  } catch {
    return DEFAULT_WIDTH;
  }
}

function store(width: number): void {
  try {
    localStorage.setItem(KEY, String(width));
  } catch {
    // 保存できないブラウザ設定では、開いている間だけ効く。
  }
}

export function useSidebarWidth(): [number, (width: number) => void] {
  const [width, setWidth] = useState(load);
  return [
    width,
    (w) => {
      setWidth(w);
      store(w);
    }
  ];
}

export function SidebarResizer({ width, onWidth }: { width: number; onWidth: (width: number) => void }) {
  const { t } = useI18n();
  const drag = useRef<{ x: number; width: number } | null>(null);

  const clamp = (el: HTMLElement, w: number) => {
    const max = (el.parentElement?.clientWidth ?? Infinity) * MAX_RATIO;
    return Math.round(Math.max(MIN_WIDTH, Math.min(max, w)));
  };
  // 画面を狭めた後は覚えた幅より細く表示されているので、今の表示の幅から変える。
  const shownWidth = (el: HTMLElement) => el.previousElementSibling?.getBoundingClientRect().width ?? width;

  const onPointerDown = (e: PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { x: e.clientX, width: shownWidth(e.currentTarget) };
  };
  const onPointerMove = (e: PointerEvent<HTMLDivElement>) => {
    if (drag.current) onWidth(clamp(e.currentTarget, drag.current.width + e.clientX - drag.current.x));
  };
  const endDrag = () => {
    drag.current = null;
  };
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const step = e.key === 'ArrowLeft' ? -KEY_STEP : e.key === 'ArrowRight' ? KEY_STEP : 0;
    if (!step) return;
    e.preventDefault();
    e.stopPropagation();
    onWidth(clamp(e.currentTarget, shownWidth(e.currentTarget) + step));
  };

  return (
    <div
      className="cad-sidebar-resizer"
      role="separator"
      aria-orientation="vertical"
      aria-label={t('cad.side.resize')}
      aria-valuenow={width}
      aria-valuemin={MIN_WIDTH}
      title={t('cad.side.resizeTitle')}
      tabIndex={0}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onLostPointerCapture={endDrag}
      onDoubleClick={() => onWidth(DEFAULT_WIDTH)}
      onKeyDown={onKeyDown}
    />
  );
}
