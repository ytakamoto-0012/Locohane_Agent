import type { IAction, IFileRef } from './types';

// devサーバー（別ポート）からは、既定のポートで動いているサーバーへ接続する。ビルド後は同じオリジンで動く。
export const BACKEND_URL = import.meta.env.DEV ? 'http://localhost:8000' : window.location.origin;

export class ApiError extends Error {
  status: number;
  detail?: string;

  constructor(status: number, message: string, detail?: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }
}

async function request(method: string, path: string, body?: BodyInit, json = false): Promise<any> {
  const res = await fetch(BACKEND_URL + path, {
    method,
    credentials: 'include',
    headers: json ? { 'Content-Type': 'application/json' } : undefined,
    body
  });
  if (!res.ok) {
    const detail = await res
      .json()
      .then((data) => (typeof data?.detail === 'string' ? data.detail : undefined))
      .catch(() => undefined);
    throw new ApiError(res.status, detail ?? res.statusText, detail);
  }
  return res.json();
}

export interface Upload {
  xhr: XMLHttpRequest;
  promise: Promise<IFileRef>;
}

export const chatApi = {
  get: (path: string) => request('GET', path),
  login: (form: FormData) => request('POST', '/login', form),
  logout: () => request('POST', '/logout'),

  /** app.py の @cl.action_callback を呼ぶ。 */
  callAction: (action: IAction, sessionId: string): Promise<{ success: boolean; response?: any }> =>
    request('POST', '/project/action', JSON.stringify({ sessionId, action }), true),

  fileUrl: (fileId: string, sessionId: string) =>
    `${BACKEND_URL}/project/file/${encodeURIComponent(fileId)}?session_id=${encodeURIComponent(sessionId)}`,

  /** 進み具合を取るため fetch ではなく XMLHttpRequest を使う。 */
  uploadFile(file: File, onProgress: (percent: number) => void, sessionId: string, parentId?: string): Upload {
    const xhr = new XMLHttpRequest();
    const promise = new Promise<IFileRef>((resolve, reject) => {
      const query = new URLSearchParams({ session_id: sessionId });
      if (parentId) query.set('ask_parent_id', parentId);
      xhr.open('POST', `${BACKEND_URL}/project/file?${query}`);
      xhr.withCredentials = true;
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) onProgress((event.loaded / event.total) * 100);
      };
      xhr.onerror = () => reject(new ApiError(0, 'Upload error'));
      xhr.onload = () => {
        let data: any;
        try {
          data = JSON.parse(xhr.responseText);
        } catch {
          data = undefined;
        }
        if (xhr.status === 200 && data) resolve(data);
        else reject(new ApiError(xhr.status, data?.detail ?? 'Upload failed', data?.detail));
      };
      const form = new FormData();
      form.append('file', file);
      xhr.send(form);
    });
    return { xhr, promise };
  }
};
