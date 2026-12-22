import type { Socket } from 'socket.io-client';
import { v4 as uuidv4 } from 'uuid';
import { createState } from './store';
import type { IAction, IAsk, IMessageElement, IStep, ITasklistElement } from './types';

/** この画面（タブ）のセッション ID。ページを読み込むたびに新しくなり、ソケットの繋ぎ直しでは変わらない。 */
export const sessionIdState = createState<string>(uuidv4());
/** error: 接続に失敗している（自動で繋ぎ直しを続けている） */
export const connectionState = createState<{ socket: Socket; error?: boolean } | undefined>(undefined);
/** 会話一覧から開いた会話の ID。新しい会話では undefined。 */
export const threadIdToResumeState = createState<string | undefined>(undefined);
export const resumeThreadErrorState = createState<string | undefined>(undefined);
/** 開いている会話の ID。新しい会話では、最初の発言をするまで undefined。 */
export const currentThreadIdState = createState<string | undefined>(undefined);
export const firstUserInteraction = createState<string | undefined>(undefined);
export const messagesState = createState<IStep[]>([]);
export const elementState = createState<IMessageElement[]>([]);
export const tasklistState = createState<ITasklistElement[]>([]);
export const actionState = createState<IAction[]>([]);
/** 生成中 */
export const loadingState = createState<boolean>(false);
/** 回答を待っている質問 */
export const askUserState = createState<IAsk | undefined>(undefined);
