/**
 * 3D ビューアの右のパネルの「AI」: 会話の窓と指示の入力欄（CadViewerBar.tsx の中で使う）。
 * 指示を送ると、AI（app.py の cad_viewer_ai、src/cad/viewer_ai.py）が操作の並びを返し、CadViewerBar がそれを当てる。
 * 操作の結果は折りたたんで出す（AI へはそのまま送り返す）。
 */
import { useEffect, useRef, useState } from 'react';
import { useI18n } from '../../i18n';
import type { AiLogEntry } from './aiOps';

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
  onSend: (text: string) => void;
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
  const logRef = useRef<HTMLDivElement>(null);
  // 新しいやり取りが来たら一番下まで送る。
  useEffect(() => {
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [log, busy]);
  const send = () => {
    const s = text.trim();
    if (!s || busy || disabled) return;
    onSend(s);
    setText('');
  };
  return (
    <section className={`cad-ai${intro ? ' cad-ai-intro' : ''}`} onPointerDown={endIntro} onFocusCapture={endIntro}>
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
      <textarea
        className="cad-ai-input"
        rows={3}
        value={text}
        placeholder={t('cad.ai.placeholder')}
        aria-label={t('cad.ai.input')}
        disabled={disabled}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          // Enter で送信、Shift+Enter で改行（IME の変換確定の Enter は送らない）。
          if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            send();
          }
        }}
      />
      <div className="cad-ai-actions">
        <button type="button" className="cad-viewer-chip" disabled={!log.length || !!busy} onClick={onClear}>
          {t('cad.ai.clear')}
        </button>
        {busy ? (
          <button type="button" className="cad-viewer-chip active" onClick={onStop}>
            {t('cad.ai.stop')}
          </button>
        ) : (
          <button type="button" className="cad-viewer-chip active" disabled={!text.trim() || disabled} onClick={send}>
            {t('cad.ai.send')}
          </button>
        )}
      </div>
    </section>
  );
}
