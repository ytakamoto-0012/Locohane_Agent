import { useEffect } from 'react';
import { ApiError, chatApi } from './api';
import { createState, useValue } from './store';
import type { IAuthConfig, IUiSettings, IUser } from './types';

const authConfigState = createState<IAuthConfig | undefined>(undefined);
/** undefined: まだ分からない、null: ログインしていない */
const userState = createState<IUser | null | undefined>(undefined);
const settingsState = createState<IUiSettings | undefined>(undefined);

const RETRY_MAX_MS = 15_000;
const FOCUS_INTERVAL_MS = 5_000;

/** サーバーの起動待ち・通信の失敗のときは、間隔を延ばしながら取れるまで繰り返す。401 はすぐ投げる。 */
async function getWithRetry(path: string): Promise<any> {
  for (let wait = 1000; ; wait = Math.min(wait * 2, RETRY_MAX_MS)) {
    try {
      return await chatApi.get(path);
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) throw error;
      await new Promise((resolve) => setTimeout(resolve, wait));
    }
  }
}

let lastIdentifier: string | undefined;

/** ログイン中のユーザーを読み直す。 */
async function refreshUser(get: (path: string) => Promise<any> = chatApi.get): Promise<void> {
  try {
    const user: IUser = await get('/user');
    if (lastIdentifier !== undefined && user && user.identifier !== lastIdentifier) {
      // 別の利用者でログインし直した。前の利用者の会話を画面に残さず、セッションも新しくする
      window.location.replace(window.location.pathname);
      return;
    }
    lastIdentifier = user?.identifier;
    userState.set((current) => (JSON.stringify(current) === JSON.stringify(user) ? current : user));
  } catch (error) {
    // 一時的な通信の失敗でログイン画面に戻さない
    if (error instanceof ApiError && error.status === 401) userState.set(null);
  }
}

let started = false;

function start(): void {
  if (started) return;
  started = true;
  void (async () => {
    const config: IAuthConfig = await getWithRetry('/auth/config');
    if (config.requireLogin) await refreshUser(getWithRetry);
    authConfigState.set(config);
    if (!config.requireLogin) return;
    // 別のタブでのログアウトやユーザーの削除に、タブへ戻ったときに気付く
    let last = Date.now();
    window.addEventListener('focus', () => {
      if (Date.now() - last < FOCUS_INTERVAL_MS) return;
      last = Date.now();
      void refreshUser();
    });
  })();
}

async function logout(): Promise<void> {
  await chatApi.logout();
  window.location.reload();
}

export function useAuth() {
  const config = useValue(authConfigState);
  const user = useValue(userState);
  useEffect(start, []);
  return {
    isReady: Boolean(config),
    requireLogin: config?.requireLogin ?? false,
    isAuthenticated: Boolean(config && (!config.requireLogin || user)),
    user: config?.requireLogin ? (user ?? null) : null,
    refreshUser,
    logout
  };
}

let loadingSettings = false;

async function loadSettings(): Promise<void> {
  if (loadingSettings || settingsState.get()) return;
  loadingSettings = true;
  try {
    settingsState.set(await getWithRetry('/project/settings'));
  } catch {
    userState.set(null); // 401
  } finally {
    loadingSettings = false;
  }
}

/** サーバーの設定。ログインするまで・読み込むまでは undefined。 */
export function useConfig(): { config: IUiSettings | undefined } {
  const { isAuthenticated } = useAuth();
  const config = useValue(settingsState);
  useEffect(() => {
    if (isAuthenticated) void loadSettings();
  }, [isAuthenticated]);
  return { config };
}
