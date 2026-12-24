import { useLayoutEffect, useRef, type ReactNode } from 'react';
import { useChatData } from '../chat';
import { useI18n } from '../i18n';
import { AskActionBar } from './AskActionBar';
import { AskChoiceFormBar } from './AskChoiceFormBar';
import { AskFormBar } from './AskFormBar';
import { Icon } from './Icon';

type AskPanelKind = 'approval' | 'choice' | 'multiChoice' | 'form';

/**
 * 入力欄に重ねて出す質問（選択肢・フォーム・計画の承認）の種類。出ていなければ null。
 * 判定は、中に描く AskActionBar / AskFormBar / AskChoiceFormBar が何かを描画する条件と一致させる。
 */
function useAskPanelKind(): AskPanelKind | null {
  const { askUser, actions, elements } = useChatData();
  if (!askUser) return null;
  const { spec } = askUser;
  if (spec.type === 'action') {
    const relevant = actions.filter((a) => a.forId === spec.step_id && spec.keys?.includes(a.id));
    if (relevant.length === 0) return null;
    // 計画の承認も選択肢の質問と同じ 'action' で届くため、ボタンの name で見分ける（notify.ts と同じ）
    return relevant.some((a) => a.name === 'approve') ? 'approval' : 'choice';
  }
  if (spec.type === 'element') {
    const element = elements.find((e) => e.type === 'custom' && e.id === spec.element_id);
    const props = element?.type === 'custom' ? (element.props as { labels?: string[]; choices?: string[] }) : undefined;
    if (props?.choices?.length) return 'multiChoice';
    if (props?.labels?.length) return 'form';
  }
  return null;
}

/**
 * 質問のパネル。会話欄を縮めないよう入力欄に重ねて出す代わりに、見出し・枠・出たときの動きで
 * 「ここに質問が出た」ことを示す。会話欄に重なった高さは CSS 変数 --ask-overlap で会話欄へ伝え、
 * 会話の末尾にその分の余白を作る（styles.css の .ask-overlap-spacer）。
 */
export function AskPanel({ flash }: { flash: number }) {
  const kind = useAskPanelKind();
  const { askUser } = useChatData();
  const { t } = useI18n();
  const overlayRef = useRef<HTMLDivElement>(null);
  const open = kind !== null;

  useLayoutEffect(() => {
    const overlay = overlayRef.current;
    const column = overlay?.closest<HTMLElement>('.main-column');
    const pane = column?.querySelector<HTMLElement>('.messages-scroll-wrapper');
    if (!open || !overlay || !column || !pane) return;
    // 動きの transform は中のパネルに付くので、overlay の位置は動きの途中でも変わらない
    const measure = () => {
      const overlap = pane.getBoundingClientRect().bottom - overlay.getBoundingClientRect().top;
      column.style.setProperty('--ask-overlap', `${Math.max(0, Math.round(overlap))}px`);
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(overlay);
    ro.observe(pane);
    return () => {
      ro.disconnect();
      column.style.removeProperty('--ask-overlap');
    };
  }, [open]);

  let body: ReactNode = null;
  if (kind && askUser) {
    body = (
      // 繋ぎ直しで同じ質問が届き直しても、動きを繰り返さず入力も残るよう、質問の ID を key にする
      <section key={askUser.spec.step_id} className="ask-panel" aria-label={t(`ask.title.${kind}`)}>
        <div className="ask-panel-header" role="alert">
          <Icon name="message-question" size={18} />
          <span>{t(`ask.title.${kind}`)}</span>
        </div>
        {/* 計画の承認は、質問文が計画の全文なので出さない（会話欄と計画カードで読める） */}
        {kind === 'choice' && askUser.question ? <div className="ask-panel-question">{askUser.question}</div> : null}
        <AskActionBar />
        <AskFormBar />
        <AskChoiceFormBar />
        {/* 枠の光。key を変えて作り直すと、フォームの入力を残したまま光り直す */}
        <div key={flash} className="ask-panel-glow" aria-hidden="true" />
      </section>
    );
  }

  return (
    <div className="ask-overlay" ref={overlayRef}>
      {body}
    </div>
  );
}

/** 会話の末尾に出す「下のパネルで回答してください」と、パネルに隠れる分の余白。 */
export function AskPanelHint({ onClick }: { onClick: () => void }) {
  const kind = useAskPanelKind();
  const { t } = useI18n();
  if (!kind) return null;
  return (
    <div className="ask-hint-row">
      <button type="button" className="ask-hint" onClick={onClick}>
        <Icon name="arrow-down" size={14} />
        <span>{t(kind === 'approval' ? 'ask.hintApproval' : 'ask.hint')}</span>
      </button>
      <div className="ask-overlap-spacer" />
    </div>
  );
}
