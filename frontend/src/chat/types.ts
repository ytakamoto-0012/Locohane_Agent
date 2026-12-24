// サーバー（src/ui/）とやり取りするデータの型。

export interface IAction {
  id: string;
  name: string;
  payload: Record<string, unknown>;
  label: string;
  tooltip: string;
  forId: string;
  icon?: string;
}

export interface IStep {
  id: string;
  name: string;
  type: 'assistant_message' | 'user_message' | 'system_message' | 'run' | 'tool' | 'llm' | 'undefined';
  threadId?: string;
  parentId?: string;
  isError?: boolean;
  showInput?: boolean | string;
  waitForAnswer?: boolean;
  input?: string;
  output: string;
  createdAt: number | string;
  start?: number | string;
  end?: number | string;
  language?: string;
  defaultOpen?: boolean;
  autoCollapse?: boolean;
  streaming?: boolean;
  steps?: IStep[];
  metadata?: Record<string, any>;
}

interface ElementBase {
  id: string;
  forId: string;
  threadId?: string;
  mime?: string;
  url?: string;
  chainlitKey?: string;
}

interface NamedElement extends ElementBase {
  name: string;
  display: 'inline' | 'side' | 'page';
}

export type IMessageElement =
  | (NamedElement & { type: 'image' | 'file' | 'text' })
  | (NamedElement & { type: 'custom'; props: Record<string, unknown> });
export type ITasklistElement = ElementBase & { type: 'tasklist' };
export type IElement = IMessageElement | ITasklistElement;

export interface IFileRef {
  id: string;
}

export interface IAskElementResponse {
  submitted: boolean;
  [key: string]: unknown;
}

export interface IAsk {
  callback: (payload: IStep | IFileRef[] | IAction | IAskElementResponse) => void;
  spec: {
    type: 'text' | 'file' | 'action' | 'element';
    step_id: string;
    timeout: number;
    element_id?: string;
    keys?: string[];
    accept?: string[] | Record<string, string[]>;
    max_size_mb?: number;
    max_files?: number;
  };
  parentId?: string;
  /** 質問のメッセージ本文 */
  question?: string;
}

export interface IThread {
  id: string;
  createdAt: number | string;
  name?: string;
  metadata?: Record<string, any>;
  steps: IStep[];
  elements?: IElement[];
}

export interface IUser {
  id: string;
  identifier: string;
  display_name?: string;
  metadata: Record<string, any>;
}

export interface IAuthConfig {
  requireLogin: boolean;
  passwordAuth: boolean;
}

export interface IUiSettings {
  dataPersistence: boolean;
  /** 添付1件の大きさの上限（MB）。null は無制限。 */
  maxUploadMb?: number | null;
  threadResumable: boolean;
}
