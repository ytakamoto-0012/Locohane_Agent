/**
 * 3D ビューアの右のパネルの「AI」: 会話の窓と指示の入力欄（CadViewerBar.tsx の中で使う）。
 * 指示を送ると、AI（app.py の cad_viewer_ai、src/cad/viewer_ai.py）が操作の並びを返し、CadViewerBar がそれを当てる。
 * 操作の結果は折りたたんで出す（AI へはそのまま送り返す）。
 * ファイルはメインのチャットの入力欄と同じく、クリップのボタン・Ctrl+V の画像の貼り付け・ドラッグ＆ドロップで添付できる
 * （アップロードしたものを、送るときに CadViewerBar が会話の作業フォルダへ保存させ、保存先を指示に付ける）。
 */
import { useEffect, useRef, useState, type DragEvent } from 'react';
import { useChatInteract } from '@chainlit/react-client';
import { useI18n } from '../../i18n';
import { Icon } from '../Icon';
import { dragHasFiles, droppedFiles, pastedImageFiles } from '../../utils/fileDrop';
import type { AiLogEntry } from './aiOps';

/** 送る指示に添えるファイル（アップロード済み。id は Chainlit の uploadFile が返したもの）。 */
export interface CadAiFile {
  id: string;
  name: string;
}

/** 入力欄の添付（アップロード中は id が無い）。 */
interface PendingFile {
  key: number;
  name: string;
  id: string | null;
}

export interface CadAiBusy {
  /** 何回目の手か（1 始まり）。 */
  round: number;
  /** 'thinking' = AI の答えを待っている、'running' = 操作を当てている。 */
  phase: 'thinking' | 'running';
}

interface Props {
  log: AiLogEntry[];
  busy: CadAiBusy | null;
  maxRounds: number;
  disabled: boolean;
  onSend: (text: string, files: CadAiFile[]) => void;
  onStop: () => void;
  onClear: () => void;
  onClose: () => void;
  /** ビューアを開いた当初は true: チュートリアルのように光らせて目に留まるようにする。 */
  intro: boolean;
  /** パネルに触れたら呼ぶ（光らせるのをやめる）。 */
  onIntroEnd: () => void;
}

export function CadAiPanel({ log, busy, maxRounds, disabled, onSend, onStop, onClear, onClose, intro, onIntroEnd }: Props) {
  const endIntro = () => {
    if (intro) onIntroEnd();
  };
  const { t } = useI18n();
  const [text, setText] = useState('');
  const [files, setFiles] = useState<PendingFile[]>([]);
  const [attachError, setAttachError] = useState('');
  const [dropping, setDropping] = useState(false);
  const fileKey = useRef(0);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const { uploadFile } = useChatInteract();
  const logRef = useRef<HTMLDivElement>(null);
  // 新しいやり取りが来たら一番下まで送る。
  useEffect(() => {
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [log, busy]);
  const uploading = files.some((f) => f.id === null);
  const attach = (list: FileList | File[] | null) => {
    if (!list || disabled) return;
    setAttachError('');
    for (const file of Array.from(list)) {
      const key = ++fileKey.current;
      setFiles((cur) => [...cur, { key, name: file.name, id: null }]);
      uploadFile(file, () => {})
        .promise.then((ref) => setFiles((cur) => cur.map((f) => (f.key === key ? { ...f, id: ref.id } : f))))
        .catch(() => {
          setFiles((cur) => cur.filter((f) => f.key !== key));
          setAttachError(t('cad.ai.uploadFailed', { name: file.name }));
        });
    }
    if (fileInputRef.current) fileInputRef.current.value = '';
  };
  const send = () => {
    const s = text.trim();
    if ((!s && !files.length) || busy || disabled || uploading) return;
    onSend(s, files.flatMap((f) => (f.id ? [{ id: f.id, name: f.name }] : [])));
    setText('');
    setFiles([]);
    setAttachError('');
  };
  // ドロップは自分で受け、チャット欄の入力欄（Composer.tsx がウィンドウで受ける）へは渡さない。
  const onDragOver = (e: DragEvent<HTMLElement>) => {
    if (!dragHasFiles(e.dataTransfer)) return;
    e.preventDefault();
    e.stopPropagation();
    e.dataTransfer.dropEffect = disabled ? 'none' : 'copy';
    if (!disabled) setDropping(true);
  };
  const onDragLeave = (e: DragEvent<HTMLElement>) => {
    if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDropping(false);
  };
  const onDrop = (e: DragEvent<HTMLElement>) => {
    if (!dragHasFiles(e.dataTransfer)) return;
    e.preventDefault();
    e.stopPropagation();
    setDropping(false);
    attach(droppedFiles(e.dataTransfer));
  };
  return (
    <section
      className={`cad-ai${intro ? ' cad-ai-intro' : ''}${dropping ? ' cad-ai-dropping' : ''}`}
      onPointerDown={endIntro}
      onFocusCapture={endIntro}
      onDragOver={onDragOver}
      onDragLeave={onDragLeave}
      onDrop={onDrop}
    >
      <h4>
        {t('cad.ai')}
        <button type="button" className="cad-tools-close" aria-label={t('cad.tools.close')} title={t('cad.tools.close')} onClick={onClose}>
          ×
        </button>
      </h4>
      <div className="cad-ai-log" ref={logRef} role="log" aria-live="polite">
        {log.length === 0 && <div className="cad-ai-empty">{t('cad.ai.empty')}</div>}
        {log.map((e, i) =>
          e.role === 'result' ? (
            <details key={i} className="cad-ai-result">
              <summary>{t('cad.ai.results', { count: e.text.split('\n').filter(Boolean).length })}</summary>
              <pre>{e.text}</pre>
            </details>
          ) : (
            <div key={i} className={`cad-ai-msg cad-ai-${e.role}`}>
              {e.role !== 'error' && <span className="cad-ai-who">{e.role === 'user' ? (e.from === 'agent' ? t('cad.ai.agent') : t('cad.ai.you')) : t('cad.ai')}</span>}
              <span className="cad-ai-text">{e.text || (e.role === 'ai' ? t('cad.ai.noReply') : '')}</span>
              {e.role === 'user' && e.files?.length ? (
                <span className="cad-ai-files">
                  {e.files.map((name, j) => (
                    <span key={j} className="cad-ai-file">
                      <Icon name="paperclip" size={11} />
                      {name}
                    </span>
                  ))}
                </span>
              ) : null}
            </div>
          )
        )}
        {busy && (
          <div className="cad-ai-busy" role="status">
            <span className="cad-viewer-spinner" aria-hidden="true" />
            {busy.phase === 'thinking' ? t('cad.ai.thinking', { round: busy.round, max: maxRounds }) : t('cad.ai.running')}
          </div>
        )}
      </div>
      {files.length > 0 && (
        <div className="cad-ai-attachments">
          {files.map((f) => (
            <span key={f.key} className="cad-ai-file">
              {f.id === null ? <span className="attachment-chip-spinner" /> : <Icon name="paperclip" size={11} />}
              {f.name}
              <button
                type="button"
                className="composer-attachment-remove"
                title={t('composer.removeAttachment')}
                aria-label={t('composer.removeAttachment')}
                onClick={() => setFiles((cur) => cur.filter((x) => x.key !== f.key))}
              >
                <Icon name="x" size={10} />
              </button>
            </span>
          ))}
        </div>
      )}
      {attachError && <div className="cad-ai-attach-error">{attachError}</div>}
      <textarea
        className="cad-ai-input"
        rows={3}
        value={text}
        placeholder={t('cad.ai.placeholder')}
        aria-label={t('cad.ai.input')}
        disabled={disabled}
        onChange={(e) => setText(e.target.value)}
        onPaste={(e) => {
          // 画像（スクリーンショット等）の貼り付けは添付にする（文字の貼り付けはそのまま入力欄へ）。
          const images = pastedImageFiles(e.clipboardData);
          if (!images.length) return;
          e.preventDefault();
          attach(images);
        }}
        onKeyDown={(e) => {
          // Enter で送信、Shift+Enter で改行（IME の変換確定の Enter は送らない）。
          if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            send();
          }
        }}
      />
      <div className="cad-ai-actions">
        <button
          type="button"
          className="cad-viewer-chip cad-ai-attach"
          title={t('cad.ai.attachTitle')}
          aria-label={t('composer.attachFile')}
          disabled={disabled}
          onClick={() => fileInputRef.current?.click()}
        >
          <Icon name="paperclip" size={13} />
        </button>
        <input ref={fileInputRef} type="file" multiple hidden onChange={(e) => attach(e.target.files)} />
        <button type="button" className="cad-viewer-chip" disabled={!log.length || !!busy} onClick={onClear}>
          {t('cad.ai.clear')}
        </button>
        {busy ? (
          <button type="button" className="cad-viewer-chip active" onClick={onStop}>
            {t('cad.ai.stop')}
          </button>
        ) : (
          <button type="button" className="cad-viewer-chip active" disabled={(!text.trim() && !files.length) || disabled || uploading} onClick={send}>
            {t('cad.ai.send')}
          </button>
        )}
      </div>
    </section>
  );
}
