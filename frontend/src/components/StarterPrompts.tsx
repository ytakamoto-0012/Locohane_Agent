import { useEffect, useRef, useState } from 'react';
import { v4 as uuidv4 } from 'uuid';
import { useChatInteract } from '@chainlit/react-client';
import type { IStep } from '@chainlit/react-client';
import type { PendingAttachment } from './Composer';
import { getStoredReasoningEffort } from './ReasoningEffortButton';
import { useI18n } from '../i18n';
import { useStarterMaxButtons } from '../utils/uiConfig';

/**
 * チャット開始時のみ表示する定型文ボタン列。クリックすると即座にそのテキストを
 * ユーザー発言として送信する（Composer.tsx の submit() と同じ IStep 組み立て方式）。
 * 添付ファイルはApp.tsx側で保持するstateをComposerと共有し、クリック時に
 * アップロード済みの分だけ一緒に送信する。
 *
 * 件数が config.ini [chat_starters] max_buttons を超えたら、ボタンを並べずに
 * 「定型文から選ぶ」ボタン1つにまとめ、押すと開く一覧から選ばせる（ボタンが増えすぎて
 * 入力欄の上を埋めないように）。一覧の項目を押したときだけ送る（キー操作の途中で送らない）。
 */
export function StarterPrompts({
  prompts,
  attachments,
  onAttachmentsSent
}: {
  prompts: string[];
  attachments: PendingAttachment[];
  onAttachmentsSent: () => void;
}) {
  const { sendMessage } = useChatInteract();
  const { t } = useI18n();
  const maxButtons = useStarterMaxButtons();
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  // 一覧の外を押す・Esc で閉じる
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  if (prompts.length === 0) return null;

  const handleClick = (text: string) => {
    setOpen(false);
    const message: IStep = {
      threadId: '',
      id: uuidv4(),
      name: 'あなた',
      type: 'user_message',
      output: text,
      createdAt: new Date().toISOString(),
      metadata: { reasoning_effort: getStoredReasoningEffort() }
    };
    const fileReferences = attachments.filter((a) => a.fileRef).map((a) => ({ id: a.fileRef!.id }));
    sendMessage(message, fileReferences);
    onAttachmentsSent();
  };

  if (maxButtons > 0 && prompts.length > maxButtons) {
    return (
      <div className="starter-prompts starter-prompts-list-mode" ref={rootRef}>
        <button
          type="button"
          className="starter-prompt-button starter-prompt-toggle"
          aria-haspopup="listbox"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
        >
          {t('starters.choose', { count: prompts.length })} {open ? '▴' : '▾'}
        </button>
        {open && (
          <ul className="starter-prompt-list" role="listbox" aria-label={t('starters.listLabel')}>
            {prompts.map((text, i) => (
              <li key={i} role="option" aria-selected={false}>
                <button type="button" className="starter-prompt-list-item" onClick={() => handleClick(text)}>
                  {text}
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    );
  }

  return (
    <div className="starter-prompts">
      {prompts.map((text, i) => (
        <button
          key={i}
          type="button"
          className="starter-prompt-button"
          onClick={() => handleClick(text)}
        >
          {text}
        </button>
      ))}
    </div>
  );
}
