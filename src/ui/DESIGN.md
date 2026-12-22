# Chainlit からの移行の設計

対象の読者: Locohane の開発者。

## なぜ移行するか

- Chainlit は 2026-10-15 にリポジトリがアーカイブされ、2.12.0 が最終版になった。今後の不具合・脆弱性は直らない。
- Chainlit 2.12.0 は `mcp<2.0.0` を要求するため、MCP Python SDK 2.x を入れられない。
- 画面は自前の React（`frontend/`）で、Chainlit から使っているのは通信・セッション管理・ログイン・保存の呼び出しだけになっている。
  `app.py` には、その挙動を直すパッチが 6 個ある。

既知の脆弱性 CVE-2026-120492 は Chainlit 自身の MCP 機能のもので、この機能は `.chainlit/config.toml` で無効にしてある。
移行が終わるまで有効にしないこと。

## 進め方

各段階の終わりで、いつでもリリースできる状態を保つ。画面の見た目と会話データの形式は変えない。

| 段階 | 内容 | 状態 |
|---|---|---|
| 1 | Chainlit の参照を `src/ui/` に集める。動作は変えない | 済み |
| 2 | サーバー側（通信・セッション・Step・質問・HTTP ルート・ログイン）を FastAPI と python-socketio で自前に実装する。通信の形式は今と同じにし、画面は変えない | 済み（既定。`[ui].backend = chainlit` で旧実装へ戻せる） |
| 3 | 画面側の `@chainlit/react-client`（30 ファイル）を自前の `frontend/src/chat/` に置き換える（状態管理の `recoil` も外す） | 済み |
| 4 | 起動コマンド（`app.bat`・`admin/supervisor.py` の `chainlit run`）と依存から Chainlit を外し、`mcp` 2.x と、それに対応する `fastmcp` へ上げる | 未着手 |

段階 4 までは、`config.ini` の `[ui].backend = chainlit` で旧実装へ戻せる（`src/ui/backend.py`）。起動コマンドはどちらも `python -m src.ui app.py`。

## 段階 1: 窓口

| ファイル | 置くもの |
|---|---|
| `__init__.py` | ツールや `app.py` が普通に使うもの（`Message`・`Step`・`Ask*`・`user_session`・`on_message` など） |
| `data.py` | `src/thread_store.py` が使う基底クラスと型 |
| `internals.py` | 実装の内部に踏み込む参照（パッチとテストが使う）。両方の実装で同じ名前を返す |

- `src/ui/` の外で `chainlit` を import しない（`tests/test_ui_facade.py` が確かめる。テストコードは対象外）。
- 使う側は `cl.Message` のように属性で参照する。テストと `evals/headless_chainlit.py` が、このモジュールの属性を差し替えるため。

## 段階 2: 自前で実装する範囲

### Socket.IO（パス `/ws/socket.io`）

接続時の `auth`: `sessionId`・`clientType`・`threadId`・`userEnv`・`chatProfile`。同じ `sessionId` の再接続は、既存のセッションに戻す。

| 向き | イベント |
|---|---|
| 画面 → サーバー | `connection_successful`・`client_message`・`stop`・`clear_session`・`chat_settings_change` |
| サーバー → 画面 | `new_message`・`update_message`・`delete_message`・`stream_start`・`stream_token`・`task_start`・`task_end`・`first_interaction`・`resume_thread`・`resume_thread_error`・`element`・`remove_element`・`action`・`remove_action`・`chat_settings`・`ask_timeout`・`clear_ask`・`clear_call_fn`・`toast` |
| サーバー → 画面（返事を待つ） | `ask` |

音声・コパイロット・お気に入り・Slack / Teams 連携・Chainlit の MCP は、使っていないので作らない。

### HTTP

`/login`・`/logout`・`/auth/config`・`/user`・`/project/settings`・`/project/action`・`/project/file`・`/health`・`/public/*`・`/assets/*` と、
画面を返す catch-all（`src/ui/native/server.py`）。`/locohane/*` は `app.py` にあり、そのまま使う。

Chainlit にあって画面が使っていないルート（翻訳・スレッド一覧・フィードバック・共有・MCP・OAuth など）は無い。Chainlit とわざと変えた点:

- `/project/settings` と `/auth/config` は、画面が使うキーだけを返す。
- 他人のセッションのファイルは 401 ではなく 404（無いものと同じ応答）。
- 接続時のセッション ID は英数字・`-`・`_` だけを受け付ける。ID がファイル置き場のフォルダ名になり、終了時にそのフォルダを消すため、
  Chainlit では `..` のような ID で置き場の外を消せた。
- 終了時は自分のセッションのファイルだけを消す。Chainlit は `.files/` 全体を消すので、同時に動く別インスタンスの分も消えた。

## 段階 3: 画面側（`frontend/src/chat/`）

| ファイル | 内容 |
|---|---|
| `connection.ts` | Socket.IO の接続とイベント、発言・質問への回答・停止 |
| `messages.ts` | 会話の木（Step の入れ子）の更新。変わったものとその親だけを新しいオブジェクトにする |
| `state.ts`・`store.ts` | 会話の状態と、それを React の外から読み書きするための小さな仕組み。知らせはまとめて出す |
| `auth.ts` | ログインの状態と `/project/settings` |
| `api.ts` | HTTP（アップロード・`/project/action`・ファイルの URL） |

## 変えてはいけない動作

- 応答の途中で切断しても処理は続き、再接続すると続きが表示される。
- 質問への回答待ちは、再接続後も、別のセッションで同じ会話を開いたときも引き継がれる（`src/ask_reconnect.py`・`src/ask_relay.py`）。
- 会話を開いただけでは `updated_at` が動かない。
- 削除されたユーザー・パスワードを変えたユーザーのログインは、HTTP でも WebSocket でも使えなくなる。
- 他人の会話・ファイルは、無いものと同じ応答になる。
- 既存の `chat_threads.sqlite` をそのまま読める。

`app.py` のパッチは、両方の実装で同じ動作を保つため段階 4 まで残し、Chainlit を外すときに自前の実装へ折り込む。

## 確認の方法

1. `python -m pytest -n auto --dist worksteal`
2. `python tools/ui_wire_compare.py <旧版> <新版> <作業フォルダ>`。フォルダの後に `@native`・`@chainlit` を付けると実装を選べる。旧版と新版を別々のデータフォルダで同時に起動し、模擬の LLM サーバーと Socket.IO クライアントで同じ操作をして、
   届くイベントの種類・形・順序と HTTP の応答を比べる。場面は、通常の返答・選択肢の質問と回答・応答途中の切断と再接続・
   停止・会話の再開・ファイルのアップロード・選択肢を出している間の再接続・2 つのタブと割り込みの指示・ログインあり（他人の会話やファイルを含む）。質問を出すときの `new_message` と `action` は並行に送られるため、旧版だけでも
   順序が揺れる。ここは件数と形で比べる。
3. ブラウザで、ログイン・返答・選択肢・停止・履歴から開く・ログアウトを操作し、コンソールと HTTP のエラーが無いことを見る。

## クライアント PC の操作との関係

利用者の PC を操作する機能は、段階 2 の後に作る。「ログイン中のユーザー」と「その人の PC」の結び付け、操作の承認画面、切断の扱いが、
自前のセッション管理の上に載るため。今の MCP 接続（`src/mcp_client.py`）は全ユーザーで共有されるので、PC の操作には使わない。
