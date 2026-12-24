import { io } from 'socket.io-client';
import { BACKEND_URL, chatApi } from './api';
import { addMessage, applyToken, deleteMessage, updateMessage, type StreamToken } from './messages';
import {
  actionState,
  askUserState,
  connectionState,
  currentThreadIdState,
  elementState,
  firstUserInteraction,
  loadingState,
  messagesState,
  resumeThreadErrorState,
  sessionIdState,
  tasklistState,
  threadIdToResumeState
} from './state';
import type { State } from './store';
import type { IAction, IAsk, IElement, IMessageElement, IStep, IThread, ITasklistElement } from './types';

function upsert<T extends { id: string }>(state: State<T[]>, item: T): void {
  state.set((list) => {
    const index = list.findIndex((current) => current.id === item.id);
    if (index === -1) return [...list, item];
    const copy = list.slice();
    copy[index] = item;
    return copy;
  });
}

function remove<T extends { id: string }>(state: State<T[]>, id: string): void {
  state.set((list) => (list.some((item) => item.id === id) ? list.filter((item) => item.id !== id) : list));
}

let userEnv: Record<string, string> = {};

/** 接続時に送る値（表示言語など）を入れ替える。次に繋ぎ直すときから使う。 */
export function setUserEnv(next: Record<string, string>): void {
  userEnv = next;
}

function open(): void {
  const previous = connectionState.get()?.socket;
  previous?.removeAllListeners();
  previous?.close();

  const socket = io(BACKEND_URL, {
    path: '/ws/socket.io',
    withCredentials: true,
    // 繋ぎ直すたびに呼ばれる。サーバーのセッションが時間切れで消えていても、今の会話を開き直せるようにする
    auth: (send) =>
      send({
        clientType: 'webapp',
        sessionId: sessionIdState.get(),
        threadId: currentThreadIdState.get() ?? threadIdToResumeState.get() ?? '',
        userEnv: JSON.stringify(userEnv),
        chatProfile: ''
      })
  });
  connectionState.set({ socket });

  socket.on('connect', () => {
    socket.emit('connection_successful');
    connectionState.set({ socket, error: false });
  });
  socket.on('connect_error', () => connectionState.set({ socket, error: true }));
  // 開発時（--watch）に、サーバーがアプリを読み直した
  socket.on('reload', () => {
    socket.emit('clear_session');
    window.location.reload();
  });

  socket.on('task_start', () => loadingState.set(true));
  socket.on('task_end', () => loadingState.set(false));

  socket.on('first_interaction', (event: { interaction: string; thread_id: string }) => {
    firstUserInteraction.set(event.interaction);
    currentThreadIdState.set(event.thread_id);
  });
  socket.on('resume_thread', (thread: IThread) => {
    if (threadIdToResumeState.get()) currentThreadIdState.set(thread.id);
    messagesState.set(thread.steps.reduce<IStep[]>(addMessage, []));
    const elements = thread.elements ?? [];
    tasklistState.set(elements.filter((e): e is ITasklistElement => e.type === 'tasklist'));
    elementState.set(elements.filter((e): e is IMessageElement => e.type !== 'tasklist'));
  });
  socket.on('resume_thread_error', (error?: string) => resumeThreadErrorState.set(error));

  socket.on('new_message', (message: IStep) => messagesState.set((list) => addMessage(list, message)));
  socket.on('stream_start', (message: IStep) => messagesState.set((list) => addMessage(list, message)));
  socket.on('stream_token', (token: StreamToken) => messagesState.set((list) => applyToken(list, token)));
  socket.on('update_message', (message: IStep) => messagesState.set((list) => updateMessage(list, message)));
  socket.on('delete_message', (message: IStep) => messagesState.set((list) => deleteMessage(list, message.id)));

  socket.on('ask', ({ msg, spec }: { msg: IStep; spec: IAsk['spec'] }, callback: IAsk['callback']) => {
    askUserState.set({ spec, callback, parentId: msg.parentId, question: msg.output });
    messagesState.set((list) => addMessage(list, msg));
    loadingState.set(false);
  });
  socket.on('ask_timeout', () => {
    askUserState.set(undefined);
    loadingState.set(false);
  });
  socket.on('clear_ask', () => askUserState.set(undefined));

  socket.on('element', (element: IElement) => {
    if (!element.url && element.chainlitKey) element.url = chatApi.fileUrl(element.chainlitKey, sessionIdState.get());
    if (element.type === 'tasklist') upsert(tasklistState, element);
    else upsert(elementState, element);
  });
  socket.on('remove_element', ({ id }: { id: string }) => {
    remove(elementState, id);
    remove(tasklistState, id);
  });
  socket.on('action', (action: IAction) => actionState.set((list) => [...list, action]));
  socket.on('remove_action', ({ id }: { id: string }) => remove(actionState, id));
}

let timer: number | undefined;

/** サーバーへ接続する。続けて呼ばれたら最後の 1 回だけ（開発時の StrictMode は effect を 2 回呼ぶ）。 */
export function connect(options: { userEnv: Record<string, string> }): void {
  setUserEnv(options.userEnv);
  window.clearTimeout(timer);
  timer = window.setTimeout(open, 50);
}

export function sendMessage(message: IStep, fileReferences: { id: string }[] = []): void {
  messagesState.set((list) => addMessage(list, message));
  connectionState.get()?.socket.emit('client_message', { message, fileReferences });
}

/** 自由記述の質問に答える。 */
export function replyMessage(message: IStep): void {
  const ask = askUserState.get();
  if (!ask) return;
  const reply = ask.parentId ? { ...message, parentId: ask.parentId } : message;
  messagesState.set((list) => addMessage(list, reply));
  ask.callback(reply);
}

export function stopTask(): void {
  messagesState.set((list) => list.map((message) => (message.streaming ? { ...message, streaming: false } : message)));
  loadingState.set(false);
  connectionState.get()?.socket.emit('stop');
}
