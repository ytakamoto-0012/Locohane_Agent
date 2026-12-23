// 会話の通信と状態。サーバー側は src/ui/（通信の形式は src/ui/DESIGN.md）。
import { connectionState, actionState, askUserState, elementState, loadingState } from './state';
import { useValue } from './store';

export * from './types';
export * from './state';
export { useValue } from './store';
export { BACKEND_URL, chatApi } from './api';
export { useAuth, useConfig } from './auth';
export { addMessage } from './messages';
export { connect, replyMessage, sendMessage, setUserEnv, stopTask } from './connection';

export function useChatData() {
  const connection = useValue(connectionState);
  return {
    loading: useValue(loadingState),
    askUser: useValue(askUserState),
    actions: useValue(actionState),
    elements: useValue(elementState),
    connected: Boolean(connection?.socket.connected && !connection.error)
  };
}
