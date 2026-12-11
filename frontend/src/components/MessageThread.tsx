import { memo, useContext, useEffect, useState, type ReactNode } from 'react';
import { useRecoilValue } from 'recoil';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import rehypeRaw from 'rehype-raw';
import rehypeSanitize, { defaultSchema } from 'rehype-sanitize';
import {
  ChainlitContext,
  currentThreadIdState,
  elementState,
  resumeThreadErrorState,
  sessionIdState,
  threadIdToResumeState,
  type IStep
} from '@chainlit/react-client';
import type { IMessageElement } from '@chainlit/react-client';
import { useI18n } from '../i18n';
import { FileLink } from './FileLink';
import { stepDisplayLabel } from '../utils/stepLabel';
import { SUBAGENT_MESSAGE_AUTHOR } from '../utils/messageTree';
import { useAssistantAvatar, useAssistantName } from '../utils/uiConfig';

function MessageElements({ messageId }: { messageId: string }) {
  const elements = useRecoilValue(elementState);
  const client = useContext(ChainlitContext);
  const sessionId = useRecoilValue(sessionIdState);
  const messageElements = elements.filter(
    (e): e is IMessageElement & { type: 'file' | 'image' } =>
      e.forId === messageId && (e.type === 'file' || e.type === 'image')
  );
  if (messageElements.length === 0) return null;

  const resolveUrl = (e: IMessageElement) =>
    e.url || (e.chainlitKey ? client.getElementUrl(e.chainlitKey, sessionId) : undefined);

  const imageElements = messageElements.filter((e) => e.type === 'image');
  const fileElements = messageElements.filter((e) => e.type === 'file');

  return (
    <>
      {imageElements.length > 0 ? (
        <div className="message-images">
          {imageElements.map((e) => (
            <img key={e.id} src={resolveUrl(e)} alt={e.name} className="message-image" />
          ))}
        </div>
      ) : null}
      {fileElements.length > 0 ? (
        <div className="message-files">
          {fileElements.map((e) => (
            <FileLink key={e.id} href={resolveUrl(e)} name={e.name} />
          ))}
        </div>
      ) : null}
    </>
  );
}

/** メッセージの表示カテゴリ。ユーザー発言 / メインエージェントの回答 /
 *  システムメッセージ / サブエージェント（dispatch_agent）由来、の4種。 */
function messageCategory(step: IStep): 'user' | 'system' | 'subagent' | 'assistant' {
  if (step.type === 'user_message') return 'user';
  if (step.type === 'system_message') return 'system';
  if (step.name === SUBAGENT_MESSAGE_AUTHOR) return 'subagent';
  return 'assistant';
}

const AVATAR_LABEL: Record<'assistant' | 'system' | 'subagent', string> = {
  assistant: 'AI',
  system: 'SYS',
  subagent: 'SUB'
};

/** GFMのタスクリスト（- [ ] 項目）が生成する <input type="checkbox"> を
 *  rehype-sanitizeのデフォルトスキーマは許可しないため、明示的に追加する。 */
const markdownSanitizeSchema = {
  ...defaultSchema,
  tagNames: [...(defaultSchema.tagNames ?? []), 'input'],
  attributes: {
    ...defaultSchema.attributes,
    input: ['type', 'checked', 'disabled']
  }
};

// ストリーミング中は1トークンごとに会話全体が描き直され、表示中の全メッセージの Markdown を毎回
// 解析し直していた。@chainlit/react-client は変わったメッセージだけを新しいオブジェクトにするため、
// step が同じなら描き直さない（memo）。
// assistantName: メインエージェントの回答の上に出す AI の名前（config.ini [persona] name）。未設定のとき・
// /locohane/ui-config が取れるまでは空で、名前の行を出さない（従来の見た目のまま）。
// assistantAvatar: メインエージェントの回答の横の丸アイコンの画像（表示設定の avatar.*）。空なら「AI」の文字のまま。
const MessageBubble = memo(function MessageBubble({
  step,
  assistantName,
  assistantAvatar
}: {
  step: IStep;
  assistantName: string;
  assistantAvatar: string;
}) {
  const category = messageCategory(step);
  const isUser = category === 'user';
  const author = category === 'assistant' ? assistantName : '';
  return (
    <div
      className={`message-row ${isUser ? 'message-row--user' : 'message-row--assistant'}`}
      // MessagePane が、スクロールで上に隠れたユーザー指示を上端に固定表示するための目印。
      data-user-message-id={isUser ? step.id : undefined}
      // 前の会話を上に読み足したとき、読んでいた位置を保つ目印（MessagePane）。
      data-message-id={step.id}
    >
      {!isUser ? (
        <div
          className={`avatar avatar--${category}${category === 'assistant' && assistantAvatar ? ' avatar--image' : ''}`}
          title={author || undefined}
        >
          {category === 'assistant' && assistantAvatar ? <img src={assistantAvatar} alt="" /> : AVATAR_LABEL[category]}
        </div>
      ) : null}
      <MessageAuthor name={author}>
      <div className={`message-bubble ${isUser ? 'message-bubble--user' : `message-bubble--${category}`}`}>
        <div className="message-bubble-content">
          <ReactMarkdown
            remarkPlugins={[remarkGfm]}
            rehypePlugins={[rehypeRaw, [rehypeSanitize, markdownSanitizeSchema]]}
            components={{
              a: ({ node: _node, ...props }) => <a {...props} target="_blank" rel="noopener noreferrer" />
            }}
          >
            {step.output || ''}
          </ReactMarkdown>
          {step.streaming ? <span className="streaming-cursor" /> : null}
        </div>
        <MessageElements messageId={step.id} />
      </div>
      </MessageAuthor>
      {isUser ? <div className="avatar avatar--user">You</div> : null}
    </div>
  );
});

/** 名前があれば吹き出しの上に名前の行を足す（無ければ吹き出しをそのまま置き、従来の並びを変えない）。 */
function MessageAuthor({ name, children }: { name: string; children: ReactNode }) {
  if (!name) return <>{children}</>;
  return (
    <div className="message-body">
      <div className="message-author">{name}</div>
      {children}
    </div>
  );
}

/** 応答待ちの「...」。横に今している処理（サイドパネルの実行中Stepと同じ表記）を出す。
 *  サブエージェント実行中は「SUB: explore › ツール: Read」のように外側と一番内側の処理を並べる。 */
function TypingIndicator({
  runningSteps,
  assistantName,
  assistantAvatar
}: {
  runningSteps: IStep[];
  assistantName: string;
  assistantAvatar: string;
}) {
  const { t } = useI18n();
  const outer = runningSteps[0];
  const inner = runningSteps[runningSteps.length - 1];
  const activity = outer
    ? inner === outer
      ? stepDisplayLabel(outer, t)
      : `${stepDisplayLabel(outer, t)} › ${stepDisplayLabel(inner, t)}`
    : '';
  return (
    <div className="message-row message-row--assistant">
      <div className={`avatar avatar--assistant${assistantAvatar ? ' avatar--image' : ''}`} title={assistantName || undefined}>
        {assistantAvatar ? <img src={assistantAvatar} alt="" /> : 'AI'}
      </div>
      <MessageAuthor name={assistantName}>
      <div className="message-bubble message-bubble--assistant message-bubble--typing">
        <span className="typing-dots">
          <span />
          <span />
          <span />
        </span>
        {activity ? (
          <span className="typing-activity" title={activity}>
            {activity}
          </span>
        ) : null}
      </div>
      </MessageAuthor>
    </div>
  );
}

// 再開の応答（resume_thread）が来ないまま待ち続けないための上限。過ぎたら「まだメッセージはありません」に戻す。
const RESUME_WAIT_MS = 60_000;

/**
 * 会話一覧から開いた会話（?thread=<id>）を読み込んでいる最中か。@chainlit/react-client は resume_thread を
 * 受け取ると currentThreadId を入れ、失敗すると resumeThreadError を入れるので、どちらも無い間を読み込み中とする
 * （読み込み中に「まだメッセージはありません」と出さないため）。
 */
function useResumingThread(): boolean {
  const idToResume = useRecoilValue(threadIdToResumeState);
  const currentThreadId = useRecoilValue(currentThreadIdState);
  const resumeError = useRecoilValue(resumeThreadErrorState);
  const waiting = !!idToResume && !currentThreadId && !resumeError;
  const [timedOut, setTimedOut] = useState(false);
  useEffect(() => {
    setTimedOut(false);
    if (!waiting) return;
    const timer = window.setTimeout(() => setTimedOut(true), RESUME_WAIT_MS);
    return () => window.clearTimeout(timer);
  }, [waiting, idToResume]);
  return waiting && !timedOut;
}

/** 前の会話の読み足しの状態（MessagePane）。loading: 読み込み中 / done: これより前は無い / null: 何も出さない。 */
export type OlderStatus = 'loading' | 'done' | 'error' | null;

export function MessageThread({
  messages,
  showTyping,
  runningSteps,
  olderStatus = null
}: {
  messages: IStep[];
  showTyping: boolean;
  runningSteps: IStep[];
  olderStatus?: OlderStatus;
}) {
  const { t } = useI18n();
  const resuming = useResumingThread();
  const assistantName = useAssistantName();
  const assistantAvatar = useAssistantAvatar();
  if (messages.length === 0 && !showTyping) {
    return <div className="message-thread-empty">{t(resuming ? 'messages.resuming' : 'messages.empty')}</div>;
  }

  return (
    <div className="message-thread">
      {olderStatus ? (
        <div className="message-thread-older">
          {olderStatus === 'loading'
            ? t('messages.olderLoading')
            : olderStatus === 'error'
              ? t('messages.olderError')
              : t('messages.olderNone')}
        </div>
      ) : null}
      {messages.map((step) => (
        <MessageBubble key={step.id} step={step} assistantName={assistantName} assistantAvatar={assistantAvatar} />
      ))}
      {showTyping ? <TypingIndicator runningSteps={runningSteps} assistantName={assistantName} assistantAvatar={assistantAvatar} /> : null}
    </div>
  );
}
