import { useEffect, useState } from 'react';
import { BACKEND_URL } from '../chat';

/** /locohane/ui-config の応答（app.py の _serve_ui_config）。ログイン前でも取れる表示用の設定。 */
export interface UiConfig {
  default_language?: string;
  /** 会話欄で AI の回答の上に出す名前（config.ini [persona] name。未設定なら空で、名前の行を出さない）。 */
  assistant_name?: string;
  /** AI の回答の横の丸アイコンの画像の URL（設定ダッシュボードの表示設定の avatar.*。未設定なら空で「AI」の文字のまま）。 */
  assistant_avatar?: string;
  /** ヘッダーのアイコンの画像の URL（表示設定の icon.*。差し替えで変わる ?v= 付き。無ければ空）。 */
  header_icon?: string;
  /** 定型文をボタンで並べる上限（config.ini [chat_starters] max_buttons）。超えたら一覧から選ぶ。0 以下なら常にボタン。 */
  starter_max_buttons?: number;
}

/** 起動中は変わらない値のため、1回だけ取りに行き、使う所で同じ結果を共有する。 */
let uiConfigPromise: Promise<UiConfig> | null = null;

export function fetchUiConfig(): Promise<UiConfig> {
  if (!uiConfigPromise) {
    uiConfigPromise = fetch(`${BACKEND_URL}/locohane/ui-config`)
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(res.statusText))))
      .catch((e) => {
        uiConfigPromise = null; // 失敗したら次に使うときに取り直す
        throw e;
      });
  }
  return uiConfigPromise;
}

/** AI の名前（取れるまで・取れなければ空文字。空なら名前の行を出さない）。 */
export function useAssistantName(): string {
  const [name, setName] = useState('');
  useEffect(() => {
    let alive = true;
    fetchUiConfig()
      .then((config) => {
        if (alive && typeof config.assistant_name === 'string') setName(config.assistant_name.trim());
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, []);
  return name;
}

/** ui-config の AI のアイコンの画像を、ブラウザから取れる URL にする（未設定なら空文字）。 */
export function assistantAvatarUrl(config: UiConfig): string {
  const value = typeof config.assistant_avatar === 'string' ? config.assistant_avatar.trim() : '';
  return value.startsWith('/') ? `${BACKEND_URL}${value}` : value;
}

/** ヘッダーに出すアイコンの URL（無ければ空文字）。 */
export function headerIconUrl(config: UiConfig): string {
  return config.header_icon ? `${BACKEND_URL}${config.header_icon}` : '';
}

/** AI のアイコンの画像の URL（取れるまで・取れなければ・未設定なら空文字。空なら「AI」の文字を出す）。 */
export function useAssistantAvatar(): string {
  const [url, setUrl] = useState('');
  useEffect(() => {
    let alive = true;
    fetchUiConfig()
      .then((config) => {
        const value = assistantAvatarUrl(config);
        if (alive && value) setUrl(value);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, []);
  return url;
}

/** 定型文をボタンで並べる上限（取れるまでは既定の 4。取れなければ既定のまま）。 */
export const DEFAULT_STARTER_MAX_BUTTONS = 4;

export function useStarterMaxButtons(): number {
  const [max, setMax] = useState(DEFAULT_STARTER_MAX_BUTTONS);
  useEffect(() => {
    let alive = true;
    fetchUiConfig()
      .then((config) => {
        if (alive && typeof config.starter_max_buttons === 'number') setMax(config.starter_max_buttons);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, []);
  return max;
}
