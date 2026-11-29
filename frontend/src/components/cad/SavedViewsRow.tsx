/**
 * ゼブラの右のパネルの「保存した設定」の行: 一覧から選んで当てる・名前を付けて保存する・消す。
 * 一覧の取り寄せと保存は CadViewerBar.tsx（action "cad_viewer_views"）、中身の作り方と当て方は savedViews.ts。
 */
import { useState } from 'react';
import { useI18n } from '../../i18n';
import type { SavedView } from './savedViews';

export interface SavedViewsProps {
  /** 一覧（null = まだ読んでいない・読めなかった）。 */
  views: SavedView[] | null;
  /** 最後に当てた・保存した設定の名前（一覧で選んでおく）。 */
  current: string;
  busy: boolean;
  error: string;
  onApply: (name: string) => void;
  onSave: (name: string) => void;
  onDelete: (name: string) => void;
}

export function SavedViewsRow(p: SavedViewsProps) {
  const { t } = useI18n();
  const [name, setName] = useState('');
  const views = p.views ?? [];
  const selected = views.some((v) => v.name === p.current) ? p.current : '';
  const trimmed = name.trim().split(/\s+/).join(' ');
  const exists = views.some((v) => v.name === trimmed);
  const save = () => {
    if (!trimmed || p.busy) return;
    if (exists && !window.confirm(t('cad.views.overwriteConfirm', { name: trimmed }))) return;
    p.onSave(trimmed);
    setName('');
  };
  return (
    <>
      <span className="cad-viewer-row-label" title={t('cad.views.title')}>
        {t('cad.views.label')}
      </span>
      <select
        className="cad-viewer-chip cad-viewer-views-select"
        value={selected}
        title={t('cad.views.selectTitle')}
        aria-label={t('cad.views.label')}
        disabled={p.busy || !views.length}
        onChange={(e) => e.target.value && p.onApply(e.target.value)}
      >
        <option value="">{views.length ? t('cad.views.choose') : t('cad.views.none')}</option>
        {views.map((v) => (
          <option key={v.name} value={v.name} title={v.model}>
            {v.model ? `${v.name}（${v.model}）` : v.name}
          </option>
        ))}
      </select>
      <button type="button" className="cad-viewer-chip" disabled={p.busy || !selected} title={t('cad.views.applyTitle')} onClick={() => p.onApply(selected)}>
        {t('cad.views.apply')}
      </button>
      <button
        type="button"
        className="cad-viewer-chip"
        disabled={p.busy || !selected}
        title={t('cad.views.deleteTitle')}
        onClick={() => selected && window.confirm(t('cad.views.deleteConfirm', { name: selected })) && p.onDelete(selected)}
      >
        {t('cad.views.delete')}
      </button>
      <input
        type="text"
        className="cad-viewer-chip cad-viewer-views-name"
        value={name}
        maxLength={80}
        placeholder={t('cad.views.namePlaceholder')}
        aria-label={t('cad.views.namePlaceholder')}
        onChange={(e) => setName(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
            e.preventDefault();
            save();
          }
        }}
      />
      <button type="button" className="cad-viewer-chip" disabled={p.busy || !trimmed} title={t('cad.views.saveTitle')} onClick={save}>
        {exists ? t('cad.views.overwrite') : t('cad.views.save')}
      </button>
      {p.error && (
        <span className="cad-viewer-views-error" role="alert">
          {p.error}
        </span>
      )}
    </>
  );
}
