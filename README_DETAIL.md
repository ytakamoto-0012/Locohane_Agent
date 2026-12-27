# Locohane-Agent 詳細ドキュメント（ローカルAIエージェント基盤 / SKILL.md 標準準拠）

> 概要・かんたんな導入手順・基本的な使い方は [README.md](README.md) を参照。
> 本書は設計・ディレクトリ構成・設定項目・運用の詳細をまとめた、管理者・開発者向けの資料。

完全オフラインで動作する AI エージェント基盤。スキル定義は Anthropic 公開の
**Agent Skills 標準（SKILL.md 形式）** に準拠する。
仕様: <https://agentskills.io/specification>

設計方針は「薄く・透明に」。賢い仕掛け（動的 import・ホットリロード・メタクラス）は使わない。
起動時に `skills/` を走査して読む、それだけ。ファイルの保存・削除のパスとタイミングが
コードから明確に追える状態を最優先する。

![Locohane](public/settings/icon.png)

名前の由来：**Lo**cal（ローカル環境）+ 小羽（**cohane** / 和名）

## このプロジェクトの目的

このプロジェクトは、セルフホストによるサーバー駆動で職場やグループ単位で複数のユーザーが同時に使えて、
高性能な大規模パラメータモデルではなく、低パラメータモデルでも安定して Agent がタスクをこなせるようにすることを目指す。

想定する用途は、設計業務のようにミスが許されない専門業務である。そのため、性能の伸びよりも
結果の再現性（ばらつきの小ささ）を優先する。スキル・プロンプトの育成も、エージェントが自分の
スキルを自動で書き換える「自己進化」型は採らない。製造の量産立ち上げで同じ工程を何十〜百回と
繰り返して安定性を確かめるのと同じ考え方で、変更のたびに実際のローカルLLMで同じ評価を繰り返し
回し（**スキル安定化トライアウト**）、全回通ることを確かめてから取り込む
（「プロンプト資産の自動チューニングループ（evals/）」参照）。エージェント自身が行うのは
永続メモリーへの記録（課題と対策）と、作成者本人だけが使えるドラフトスキルの作成までで、
それを正式な手順へ反映するかどうかは、外側の評価とスキル開発者の承認を通して判断する
（「ドラフトスキル（ユーザー別）と昇格」参照）。

- **パスメモリー機能**（`src/path_memory.py`、`system_prompt.md` の
  Tool Usage Guidelines）: `Glob`/`Grep`/`Read` の結果に短い参照番号 `@N`
  を自動付与し、LLM が長い絶対パスを自分で組み立て直して失敗を繰り返すことを防ぐ。
  フォルダの `@N` の後ろに子パスを続けた `@N/photo_01.png`（`\` 区切りも可）は、そのフォルダ内のパスとして解決する
  （ファイルの `@N` に子パスを続けるとエラー）。
- **ループ検知・ガード・リトライ**（`config.ini` の `[thinking_loop_guard]`、
  `src/llm/chat_model.py` の `ChatLlamaCpp`、`src/llm/loop_guard.py` の
  `ThinkingLoopDetected`）: 応答が反復ループに
  陥ったことを検知してナッジメッセージを注入・自動リトライする。上限を超えても
  フリーズしないよう、`app.py` 側で打ち切りメッセージを出して終了する。
- **glob 機能の拡張**（`src/tools/glob_tool.py` の `Glob`、共通ロジックは
  `src/tools/_file_tools_common.py`）:
  通常の glob 結果に加え、一致件数・ディレクトリ一覧・パスメモリー参照を返し、
  LLM が探索範囲を自己修正しやすくする。
- **read-only 権限境界と explore サブエージェントへの強制委譲**（`src/tools/registry.py`
  の `_SUBAGENT_TOOLS`、`agents/explore.md`、`system_prompt.md` の
  Task Delegation）: 探索作業を読み取り専用のサブエージェントへ切り出し、
  リクエスト1回あたりのトークン使用量を分散させて安定化する。加えて
  `config.ini` の `[main_agent_tool_guard]` が、メインエージェント自身による
  `Read`/`Grep`/`analyze_image` 等トークン消費の大きい重量系ツール・スキル
  スクリプトの直接呼び出しをホワイトリストで制限し、委譲を事実上強制する。
- **メインエージェントのトークン量上限設計**（`agents/worker.md`、
  `src/main_token_guard.py`、`src/context_compaction.py`、`config.ini` の
  `[graph] token_guard_*`）: メインエージェントは司令塔であり、不安定化すると
  タスク全体が破綻するため「1リクエストあたりのトークン数を目安128,000以下に
  保つ」ことを設計原則としている（当初は64,000未満を目安としていたが、以下の
  対策の改善が進み128,000まで安定して扱えるようになった）。大量ファイル処理でサブエージェントの読み取り
  結果をメインへ全文返させると、トークン量が単調増加し無応答のまま停止する
  （実測: 297枚の画像処理で1リクエストあたり24,833→128,000トークンまで増加し、
  当時のコンテキスト上限に達して停止した事例あり。目安の128,000はこの事例の
  停止点ではなく、現在の構成（`--ctx-size 256000`）で安定して扱える範囲として
  決めたもの。`[graph] token_guard_soft_threshold` は目安ではなく、それを超えて
  増え続けた場合の安全装置として、コンテキスト長から余裕を引いた値にしている）。対策として、読み取りから書き出しまでを内部で完結させ
  メインへは処理件数・失敗分のみ返す書き込み可能サブエージェント `worker` を
  用意している。`worker`が正常終了する前提の対策のため、途中でトークン上限に
  達して打ち切られた場合の保険として `write_scratch_note` があり、サブエー
  ジェントが調査の節目ごとに分かった内容をスクラッチファイルへ追記しておく
  ことで、打ち切り時も委譲元へファイルのパスだけ引き継げば続きを判断できる。
  加えて `context_compaction` による会話履歴の要約と `main_token_guard` による引継ぎ
  プロンプト自動生成で多重に補強している。
- **bash/npm 相当のツールを持たせない設計**（`src/tools/` の `run_script`
  系ツール、`create_plan`/`approve_plan`、`_GUARD_BLOCKED_CMDS`）: 低パラメータ
  モデルに任意コマンド実行を許すと暴走・誤操作のリスクが高いため、汎用シェル・
  bash・npm に相当するツールは一切公開しない。コマンド実行はスキル配下に
  事前定義された `run_script`（ホワイトリスト方式）のみに限定し、書き込み系
  ツールはすべて `create_plan`→`approve_plan` で計画が承認されるまで
  実行をブロックする（承認は既定では自動。`[plan] auto_approve = false` でユーザーによる
  手動承認にできる。どちらでも、計画が未承認の間は書き込めない）。任意コード実行が可能な `execute_python_code` でも
  git/npm/pip の起動とプロジェクト外への書き込みをガードで遮断し、最低限の
  破壊的操作を防いでいる。
- **文書生成スキルの「ops JSON DSL」設計**（`skills/pptx-create`・`skills/docx-create` の
  `scripts/_*.py`）: 上記「bash/npm相当のツールを持たせない
  設計」を pptx/docx 生成にも一貫して適用したもの。`python-pptx`/
  `python-docx` の生コードを LLM に書かせるのではなく、有限個の `op`（`set_range`/
  `add_chart`/`format_table` 等）と JSON スキーマへ閉じ込めることで、低パラメータ
  モデルでも構文エラーやファイル破損なく確実に動く操作だけに絞っている（Anthropic
  公式の `skills/pptx`・`skills/xlsx` 等は逆に、Claude自身の事前知識に頼って
  `python-pptx`/`openpyxl` の生コードを直接書かせる設計で、SKILL.md はライブラリ
  API そのものではなく「落とし穴」だけを補足する差分ドキュメントになっている）。
  xlsx はこの設計の例外で、`skills/excel-edit` は openpyxl のコードを直接書かせる
  （同じ内容が1セル1命令のop列より小さいpayloadになるため。見た目の統一と保存時の
  点検は補助モジュール `xlkit` が引き受ける）。
  見た目の一貫性のため、`pptx-create`/`excel-edit`/`docx-create`/`pdf-tools` は
  同じ8色の配色テーマ（`charcoal`/`navy` 等、Anthropic公式pptxスキルのDesign
  Ideas準拠）を共有している。`pdf-tools`（`create_pdf.py`）だけは例外的に
  セマンティックHTML（自前パーサーで`reportlab`のFlowableへ変換、JS実行なし）を LLM に直接書かせている —
  HTML は xlsx/pptx/docx の XMLベース形式と違い多少崩れても致命的にファイルが
  壊れないため、この原則の範囲内で安全に表現力を確保できる。
- **設定ダッシュボードによる複数インスタンス運用**（`admin/` パッケージ、
  `admin.bat`）: 「職場やグループ単位で複数のユーザーが同時に使える」を
  設定面でも支える独立した管理ツール。`config.ini`・`public/settings/`・
  ログインユーザーをテキストエディタなしでブラウザUIから変更できるのに加え、
  Locohane本体を**複数のインスタンスとして同時に起動・停止・再起動**できる
  （例: 別のモデル・別の接続先で動く2つ目のインスタンスを追加する等）。
  各インスタンスは会話履歴・永続メモリー・アップロード等のデータ、設定の
  上書き差分（`instances/<名前>/config_overrides.json`）、ログインユーザーが
  完全に分離され、多重起動によるデータ破損は排他ロック（`src/instance_lock.py`）
  で防いでいる。詳細は「設定ダッシュボード（管理ツール）」を参照。

---

## アーキテクチャ

```
                 ┌──────────────────────────────────────────────┐
   ブラウザ ───▶ │  app.py（チャット画面）                      │
                 │   - @cl.on_message でユーザー入力を受ける      │
                 │   - astream_events でトークンをストリーム表示  │
                 │   - ツールコールを cl.Step で可視化            │
                 │   - approve_plan は既定で自動承認。手動承認の  │
                 │     設定なら cl.AskActionMessage で確認        │
                 └───────────────┬──────────────────────────────┘
                                 │ 実行
                 ┌───────────────▼──────────────────────────────┐
                 │  src/graph.py  ReAct ループ（実装2種を切替）   │
                 │                                               │
                 │  handwritten: START→[agent]⇄[tools]→END       │
                 │    （手書き StateGraph。挙動を自前配線）        │
                 │  prebuilt   : create_react_agent に委譲        │
                 │    （config.ini [graph] implementation で選択）│
                 └───┬───────────────────────────┬──────────────┘
                     │ モデル呼び出し             │ ツール実行
       ┌─────────────▼───────────┐   ┌───────────▼──────────────────────┐
       │ ChatOpenAI              │   │ src/tools/ (42ツール)               │
       │  → llama-server /v1     │   │  read_skill / read_skill_file /    │
       │  (OpenAI 互換)          │   │  run_script / execute_python_code /│
       └─────────────────────────┘   │  get_tool_source / check_work_dir_status /│
                                      │  Read / Glob / Grep / json_query / │
                                      │  search_path_memory / analyze_image /│
                                      │  dispatch_agent / create_plan /    │
                                      │  approve_plan / update_task_progress/│
                                      │  get_plan_status / lock_plan_mode /│
                                      │  AskUserQuestion / ask_user_choice /│
                                      │  provide_download /                │
                                      │  create_memory / update_memory /   │
                                      │  delete_memory / read_memory /     │
                                      │  search_memory / list_memories /   │
                                      │  list_document_collections /       │
                                      │  search_documents /                │
                                      │  search_document_paths / help      │
                                      │  （skills/ ファイル操作は配下限定、 │
                                      │   Read/Glob/Grep は任意の絶対パス） │
                                      └───────┬───────────────┬──────────┘
                                              │ 走査/読込/実行  │ 読み書き
       起動時 ┌─────────────────────────────┐  │   ┌────────────▼───────────┐
   Discovery │ src/skills.py                │◀─┘   │ src/memory.py           │
    (第1段階) │  skills/ を走査し             │      │  data/memory/ 配下に    │
             │  name+description を          │      │  User/Feedback/Project/│
             │  システムプロンプトへ注入      │      │  Reference の4種を保存 │
             └─────────────────────────────┘      │  MEMORY.md 索引を       │
                                                    │  {{memory}} へ差し込み │
   会話状態 ┌──────────────────────────────┐      └────────────────────────┘
           │ AsyncSqliteSaver              │   ┌────────────────────┐
           │  → data/checkpoints.sqlite   │   │ skills/            │
           └──────────────────────────────┘   │  <name>/SKILL.md   │
                                                │  <name>/scripts/   │
                                                │  <name>/references/│
                                                │  <name>/assets/    │
                                                └────────────────────┘
```

`dispatch_agent` のみ、`src/subagent.py` 内で独立した ReAct ループを回す特殊なツールで、
その内部のツール呼び出し（`read_skill`/`read_skill_file`/`run_script`/`execute_python_code` 等、
`agent_type` で選んだ種別が持つツールに限る）は親の会話履歴・グラフトレースには乗らない
（コンテキスト節約のため意図的な設計）。種別定義は `agents/*.md`（`name`/`description`/`tools`/`model`
の frontmatter、ClaudeCode の `.claude/agents/*.md` 相当）を起動時に走査して読み込む。

`model`（任意）には `[llm].sub_url` の接続先の `model` 名を書く。指定するとその種別のサブエージェントは、
`sub_url` のうち `model` が一致する（大文字小文字は区別しない）接続先だけを候補にして `sub_routing_strategy` に従って接続先を選ぶ
（`sub_url` 未指定でメインの接続先を継承する場合も、継承先が指定モデルでなければ指定モデルの接続先から選ぶ）。
`model: inherit`（ClaudeCode の定義ファイル由来）と空文字は指定なしとして扱う。
一致する接続先が無い（または全て `start`/`end` の時間帯外の）場合は下記 `[llm].sub_default_model`、それも使えなければ指定を無視し、通常のルーティング規則に従う。
`dispatch_agent`/`dispatch_agent_batch` の `model` 引数でも1回の委譲ごとに指定でき、frontmatter より優先される。
どちらも無い（または指定モデルが使えない）場合は `[llm].sub_default_model`（空欄なら従来どおりモデル名を見ずに選ぶ）が同じ扱いで使われる。
`sub_url` 未指定でメインの接続先を引き継ぐ設定でも `sub_default_model` は有効なため、メインが別モデルの接続先を
使っていると引き継がず、`main_url` のうち `sub_default_model` のモデルの接続先から選ぶ点に注意
（メインと同じ接続先を使わせたいなら空欄にする）。
ジョブ内の再構築・圧縮用のモデル構築にも同じ指定が適用される（`src/llm/routing.py` の `_PREFERRED_SUB_MODEL`）。

```markdown
---
name: explore
description: ...
tools: read_skill, Read, Grep
model: Qwen3.6-35B-A3B
---
```

起動時に `[paths].project_locohane_dir`（既定 `.locohane`）配下の `LOCOHANE.md`
（存在すれば）も読み込まれ、システムプロンプトの `{{project_instructions}}` へ
差し込まれる（ClaudeCode の CLAUDE.md 相当、`src/project_instructions.py` 参照）。

### progressive disclosure（3 段階）の実装場所

| 段階 | 内容 | 実装 |
|------|------|------|
| 1. Discovery | 起動時に各 `SKILL.md` の frontmatter（name/description）のみ注入 | `src/skills.py` |
| 2. Read | LLM がスキルを選び、`read_skill` で本文全体を読む | `src/tools/read_skill.py` |
| 3. Execute | 本文の指示に従い `read_skill_file`/`run_script` で必要時のみ読む・実行 | `src/tools/read_skill_file.py`/`src/tools/run_script.py` |

第2段階の `read_skill` まわりの補足:

- **スキル名の選択肢制約**: 起動時に `init_tools(skill_names=...)` が `read_skill` の `skill_name` 引数を
  実在スキル名の `Literal` 型へ差し替える（`apply_skill_name_enum`）。LLM へ送る tools スキーマに
  `"enum": [...]` が載り、一覧外の名前はツール本体に届く前に検証エラーとして LLM へ返る。
- **返す内容**: frontmatter を除いた本文を `<skill_content name="...">` で囲み、`references/` があれば
  ファイル一覧を `@N`（パスメモリー）付きで末尾に添える（中身は読まない）。`read_skill_file` は
  この `@N` をそのまま受け付ける（skills ルート外を指す `@N` は拒否）。フォルダの `@N` に子パスを続けた
  `@N/xxx.md` も受け付ける。
- **コンテキスト削減からの保護**: `[context_compaction]` で要約対象に入った `read_skill` 結果（スキル本文）は要約させず、
  要約の後ろへ原文のまま再添付する（`src/context_compaction.py` の `_render_reattached_skills`、
  上限は `skill_reattach_max_chars_per_skill`/`skill_reattach_total_max_chars`）。

スキル読み込みは **すべて LangGraph のツールコール** として実装しており、グラフのトレースに乗り
チャット画面で「今このスキルを読んでいます」等のステップとして可視化される。

### ビルトインツール一覧とLLMへの公開方法

「ビルトインツール」とは、スキル本文とは独立して常時 LLM に公開される、状態を持たない
関数群を指す（対して SKILL.md は「知識・手順書」であり、それ自体はツールではない。
LLM は `read_skill`/`read_skill_file`/`run_script` という**ビルトインツール**を経由して
間接的にスキル本文やスクリプトへアクセスする）。

**LLM への認識のさせ方**: system_prompt.md 等のテキストへツールの説明を埋め込む
方式（プロンプトベース）では**ない**。OpenAI 互換 API の `tools` パラメータとして
リクエストのたびに構造化データで送信する方式を取る。

1. 各ツールは `src/tools/` パッケージ配下（ツール1つにつき原則1ファイル）で LangChain の
   `@tool` デコレータ付き関数として定義する。関数の docstring が `description`、
   型ヒント付き引数が JSON Schema の `parameters` に自動変換される
   （`langchain_core.tools.tool` の標準機能。本プロジェクト側に独自の変換コードはない）。
2. `get_all_tools()`（`src/tools/registry.py`）がビルトインツールと MCP 由来の動的ツールを
   合流させたリストを返す。
3. `src/graph.py` の `build_model(config).bind_tools(get_all_tools())`（サブエージェント側は
   `src/subagent.py`）が、このリストを `ChatOpenAI` 系クラス（`src/llm/chat_model.py` の
   `ChatLlamaCpp`）に紐付ける。
4. 実際の HTTP リクエスト送信時、`bind_tools` で渡した関数群が OpenAI Function Calling
   形式の `tools` 配列へ変換され、`base_url`（llama-server の `/v1` エンドポイント）
   宛のリクエストボディに含まれる。LLM 側の応答に含まれる `tool_calls` を
   LangGraph が受け取り、対応する Python 関数を実行する。

つまり LLM が「どんなツールが使えるか」を知る手がかりは、システムプロンプトの文章では
なく、**リクエストごとに送られる `tools` フィールドそのもの**である
（`name`/`description`/`parameters` 込みで、モデルの Function Calling 機能が解釈する）。
スキルの frontmatter（name/description）だけはこれとは別に、`src/skills.py` が
起動時にシステムプロンプトへテキスト注入する（Discovery 段階、こちらはプロンプトベース）。

上記3段階に加えて、スキルの読み込みとは独立したツールが以下の42個ある（いずれも `src/tools/` パッケージ配下、ツール1つにつき原則1ファイル）。

| ツール | 役割 |
|--------|------|
| `read_skill` | スキルの SKILL.md 本文全体を読み込む（progressive disclosure 第2段階） |
| `read_skill_file` | skills ディレクトリ配下のファイルを読み込む（references/assets 等。progressive disclosure 第3段階） |
| `run_script` | スキルの scripts/ 配下のスクリプトを実行する（計画の承認が必要。承認は既定では自動で、`config.ini` で手動に切替可）。完了までブロックするため、タイムアウトに近い長時間実行が見込まれる場合は `run_script_background` を使う |
| `run_script_background` | `run_script` と同じスクリプトを起動する（要承認は同様）。完了までの間、進捗（経過秒数・途中出力）をチャットへ直接通知しながら待つため、LLM自身がポーリングする必要は無い。設定した安全上限（`[scripts].background_inline_wait_max_seconds`）を超えてもなお完了しない場合のみ `job_id` を返してターンを終える |
| `check_script_job` / `stop_script_job` | 上記の安全上限超過フォールバック時のみ使う、ジョブの状況確認・強制終了。実行中ジョブへの連続 `check_script_job` 呼び出しは `[scripts].background_min_poll_interval_seconds` 未満の間隔だとサーバー側で拒否される |
| `execute_python_code` | LLMが生成したPythonコードをその場で実行（要承認。`config.ini` で無効化可）。完了までブロックするため、タイムアウトに近い長時間実行が見込まれる場合は `execute_python_code_background` を使う。code内で `@N`（パスメモリ）を参照する場合は `AGENT_SRC_DIR` 環境変数経由で `path_memory.resolve()` を呼んで実パスへ展開する必要がある。実行前ガードにより `src/`・`app.py`・`config.ini`・`skills/` 等プロジェクトフォルダ配下への書き込み・削除・改名はブロックされる。書き込み先は、ユーザーが作業フォルダ（後述「作業ディレクトリの切り替え」参照）を指定していればそのフォルダ、未指定なら `default_workdir` 配下でも自セッション専用の一時領域 `_tmp_<name>` に限られる（`default_workdir` 直下への書き込みは、別セッションの誤動作を防ぐため許可しない） |
| `execute_python_code_background` | `execute_python_code` と同じコードを起動する（要承認・`config.ini` での無効化・パスメモリ展開・プロジェクトフォルダ保護ガードは同様）。`run_script_background` と同じく完了まで進捗通知しながら待ち、状況確認・停止（安全上限超過時のみ）は共通の `check_script_job`/`stop_script_job` を使う |
| `execute_python_code_readonly` | `execute_python_code` の読み取り専用版（ファイル書き込み不可、承認不要）。`explore` 等の読み取り専用サブエージェント種別（`agents/*.md` の `tools:`）にのみ付与され、メインエージェントは持たない |
| `write_scratch_note` | 調査中に分かった内容をスクラッチファイルへ追記する。計画未承認でも常に呼べ、書き込み先はツール自身が決めるため任意パスには書けない。トークン上限打ち切り時の引き継ぎ用途 |
| `write_thread_note` / `list_thread_notes` / `read_thread_note` | 同一スレッド内に閉じたスレッド共有ノート（後述「スレッド共有ノートとの違い」参照）。委譲元・委譲先間で調査結果の詳細を引き継ぐための、`write_scratch_note`とは別系統のメモ機構。主エージェント・全サブエージェントが読み書き可能 |
| `get_tool_source` | `run_script` がエラーになった際、原因調査用にスクリプトの絶対パスを返す（中身は返さない） |
| `check_work_dir_status` | 現在の作業ディレクトリの実際のアクセス状況を確認する |
| `Read` / `Glob` / `Grep` | ローカルファイルシステム上の任意の絶対パスに対する読込・ファイル名検索・全文検索（ClaudeCode の同名ツールに合わせた名前。読み取り専用のため計画未承認でも常に呼べる。ロジックは `src/tools/read_tool.py`/`glob_tool.py`/`grep_tool.py`、共通処理は `_file_tools_common.py`） |
| `Write` / `Edit` | テキストファイルの作成・部分置換（ClaudeCode の同名ツールに合わせた名前）。サブエージェント（`worker`）専用で、メインエージェントには渡さない。計画承認が必要で、書き込めるのは作業ディレクトリとそのセッションの `_tmp_` フォルダだけ（`execute_python_code` と同じ範囲）。相対パスは `execute_python_code` の cwd（`_tmp_`）基準。長いスクリプトを一度ファイルに置き、修正は該当箇所だけ置き換えることで、修正のたびに全文を出し直す時間とコンテキストを省く。Write は既存ファイルを `overwrite` なしでは上書きせず、Edit は一意に一致した箇所だけを置き換え、文字コードと改行を保って変更箇所を行番号付きで返す（`src/tools/file_edit_tools.py`） |
| `json_query` | JSON/dict に対する JMESPath クエリ（読み取り専用） |
| `search_path_memory` | 現在の会話のパスメモリー（`@N`）から、ファイル名等に似たパスを類似検索する（文字bigram＋コサイン類似度、読み取り専用）。パスを受け取る各ツールは `@N` 単体に加え、フォルダの `@N` に子パスを続けた `@N/ファイル名` も解決する |
| `provide_download` | 既存のファイルをチャット画面にダウンロードボタンとして提示する |
| `analyze_image` | 画像ファイルをLLMへ視覚情報として見せ、LLM自身が内容を解析・説明・判断する（Vision対応モデル向け）。`show_in_chat=True` を指定すると、解析と同時にチャット画面へもプレビュー表示する（「表示して」「見せて」にはこちらを使う。表示だけして中身を見ない、という呼び方はできない）。回答本文（Markdownテーブルのセル等）の中に画像を組み込みたい場合は、ツールを使わず回答テキストへ直接 `![説明](絶対パス)` と書けばよい（送信直前に自動でブラウザから取得可能なURLへ変換される。`app.py` の `_embed_local_images_as_session_urls`） |
| `analyze_media` | 動画・音声ファイルをLLMへそのまま渡し、LLM自身が見て・聞いて解析する（動画・音声に対応したモデルと推論サーバー向け）。会話履歴にはファイルの参照だけを残し、リクエストを送る直前に動画は `video_url`、音声は `input_audio` へ展開する（`src/media.py`）。サーバーが `/v1/models` で対応する入力を申告していてそこに無い種類は送らず、サーバーに拒否されたファイルは理由の文に置き換えて送り直す（置き換えた理由はLLMがユーザーへ伝える）。大きさの上限は `[media] max_file_mb` |
| `dispatch_agent` | タスクをサブエージェント（`src/subagent.py`）へ委譲し最終回答のみ受け取る。`agent_type` 引数でサブエージェントの種別を必ず指定する（暗黙の既定値は無い）。種別定義は `agents/*.md`（ClaudeCode の `.claude/agents/*.md` 相当）。`.locohane/agents/*.md` ともマージ走査され、同名は `.locohane/agents` 側が優先される。任意の `orchestrator_skill` 引数（複数SKILLを横断的に使うオーケストレーター役SKILL.mdのスキル名）を指定すると、そのSKILL.md本文全体がtaskの先頭へ機械的に注入され、必須ルール・禁止事項の要約時の脱落を防ぐ（詳細は `skills/SKILLS_README.md` 7節）。任意の `model` 引数で `[llm].sub_url` のモデル名を指定でき、`agents/*.md` の frontmatter `model` より優先される（存在しないモデル名は無視）。完了までの間、進捗（経過時間・反復回数）をチャットへ直接通知しながら待つため、LLM自身がポーリングする必要は無い。設定した安全上限（`[subagent].background_inline_wait_max_seconds`）を超えてもなお完了しない場合のみ `job_id` を返してターンを終える |
| `dispatch_agent_batch` | フォルダ内の多数のファイルへ同じ処理を行う作業を、複数のサブエージェントへ並列に委譲する。`pattern`（`path`からの相対。`/`を含まなければ直下のみ、`*/ocr_md/*.md`・`**/*.jpg`のように階層を含めればサブフォルダも探索。`{a,b}`展開可。`..`等で`path`の外に出るファイルは対象外）に一致するファイルを`path`からの相対パス順に取得し、`group_size`件ずつに分けて各グループの task 末尾へ担当ファイルの絶対パスを機械的に付け足し、`dispatch_agent` と同じジョブ基盤（`[subagent].max_parallel` のセマフォ・進捗通知・停止ボタン対応）で並列実行する。`pattern` の代わりに `files`（`@N`・絶対パスのリスト。前段の explore が検索で見つけた、複数フォルダに散らばるファイル）を渡すこともでき、その場合は渡された順に分け、各グループには「担当ファイルだけを開き、確認した事実を出典付きで返す」指示を付ける（情報探索の2段階目。`[subagent].lookup_files_per_agent` 参照）。LLMは1回呼ぶだけでよく、1応答で複数の `dispatch_agent` を並べる必要が無い（低パラメータモデルでは並列発行が安定しないため）。戻り値はグループごとの状態と最終回答の先頭400文字（`files` 指定時は1500文字）のみで、全文は thread note に保存する。「エラー」「打ち切り」「強制終了」「未実行」のグループには再委任用に担当ファイルの一覧も載せる。進捗通知はグループごとではなく全グループを集約した1件のみ。1回あたりのグループ数は `[subagent].batch_max_groups` まで（既定50、0以下で無制限。超える場合は起動前にエラー）。安全上限（`background_inline_wait_max_seconds`）超過時は完了済みグループの結果と実行中グループの `job_id` を返す（実行中グループのStepは「バックグラウンド」バッジで閉じる）。LLMのタイムアウト・通信エラーで打ち切られたグループが `[subagent].batch_stop_after_unreachable_groups` 件に達すると、残りのグループは起動せず「未実行」として返す。停止ボタンで中断した場合は、完了済みグループの結果と未完了グループの担当ファイルを thread note に保存し、次のターンの案内にその topic を載せる |
| `check_dispatch_agent_job` / `stop_dispatch_agent_job` | 上記の安全上限超過フォールバック時のみ使う、ジョブの状況確認・強制終了 |
| `create_plan` / `approve_plan` / `update_task_progress` | 複数ステップの実行計画を作成・承認・進捗更新（承認後は`run_script`の個別確認をスキップ）。各ステップは `content`（内容）と `activeForm`（実行中表示用の現在進行形）を持つ |
| `get_plan_status` / `lock_plan_mode` | 現在 Plan Mode（書き込み系ツールがブロックされたロック状態）か Edit Automatically（承認済み計画を実行できる状態）かを確認し、後者から前者へユーザー承認なしに手動で戻す |
| `AskUserQuestion` / `ask_user_choice` | 会話継続に必要な追加情報をユーザーへ質問（`AskUserQuestion` は自由記述。`labels` 省略時は単一入力、指定時は複数項目をまとめて提示。`ask_user_choice` は選択肢形式で、表示される選択肢には常に「✏️ その他（自由入力）」「❌ キャンセル」が自動で追加される） |
| `show_cad_viewer` | チャット内の 3D ビューアで形（CAD ファイル・CadQuery コード）を回転・拡大して見せ、利用者がクリックで選んで確定した面・エッジ・頂点・部品の幾何情報（種類・面積・法線・半径・CadQuery セレクタ等）を返す。ビューア内蔵の AI が書き込み・スキルを使うので、ファイルを見せるだけでも計画の承認（`create_plan`/`approve_plan`）の後だけ開く（後述「3D ビューア（CAD）」参照） |
| `create_memory` / `update_memory` / `delete_memory` / `read_memory` / `search_memory` / `list_memories` | スレッドをまたぐ永続メモリー（`src/memory.py`）の保存・更新・削除・全文読込・検索・一覧。主エージェントは全6ツールを持つ。`dispatch_agent` のサブエージェントには種別ごとに絞って委譲し、`explore`・`worker` は全6ツールと `save_glossary_term` を持ち（`explore` が書き込めるのはメモリーだけ。調べた結果を `worker` へ渡し直さずにその場で記録するため）、`verifier` は読み込み系だけを持つ（`agents/*.md` の `tools:` 参照）。用語集（`glossary`）は `create_memory`/`update_memory` では保存できない |
| `save_glossary_term` | 用語集へ1語1ファイルで登録する（`src/glossary.py`）。意味（ファイルを指すだけの書き方は拒否）と出典は必須。名前は用語から自動で作る。同じ用語・別名の登録があればそれへまとめ、関連用語は互いの本文に載せる。保存後、ナレッジでその用語が出てくる箇所を数件返す（「永続メモリー」の「用語集」参照） |
| `list_document_collections` / `search_documents` / `search_document_paths` | ベクターDB（`src/vector_db/`）に取り込んだ社内文書のコレクション一覧と意味検索（読み取り専用。`search_document_paths` はファイル名・フォルダ名で探す）。検索結果には出典のパス（`@N`）・ページ等を添え、全体を `[vector_db] max_result_chars` で切り詰める。`[vector_db] enabled = false` の間は「無効です」を返す（「ベクターDB（文書の意味検索）」参照） |
| `help` | ユーザー向けヘルプ本文（`system_prompt/help.md`）をそのまま返す |

`run_script`（`run_script_background` 含む）と `execute_python_code`（`execute_python_code_background`
含む）は書き込み系ツールのため、`create_plan`/`approve_plan` で計画が承認済み
（`cl.user_session["plan_approved"]` が True）でない限り実行できず、
未承認の場合はエラーを返す（Plan Mode）。承認自体は、既定（`config.ini` の
`[plan] auto_approve = true`）では `approve_plan` が呼ばれた時点で自動的に行われ、そのまま実行に進む。
`false` に変えると、`cl.AskActionMessage` による✅承認/🚫拒否ボタンでユーザーが手動で承認する形になり、
タイムアウト時は安全側（未承認）に倒す。自動承認でも「計画を立ててから書き込む」手順へ
ツール側のブロックで導くため、低パラメータモデルが計画なしにいきなり書き込みを始めるのを防げる。`execute_python_code`
（`execute_python_code_background` 含む）は `config.ini` の `[scripts] code_execution_enabled`
でツール自体を無効化できる。

上記の42ツール・スキルすべてがメインエージェントから直接呼べるわけではない。
`config.ini` の `[main_agent_tool_guard]`（既定 `mode = all`）が、メインエージェント
自身によるビルトインツール・`run_script` 配下スキルスクリプトの直接呼び出しを
`allow_entries` のホワイトリストで制限する（`dispatch_agent` 配下のサブエージェントは
対象外）。`Read`/`Grep`/`json_query`/`analyze_image`/`execute_python_code` 系や
大半のスキルスクリプトはこのリストに含めておらず、未登録＝呼び出し不可という
形で事実上 `dispatch_agent` への委譲を強制する（トークン消費の大きい重量系ツールの
連打によるトークン上限到達を防ぐ狙い。詳細は `config.ini` 内コメント参照）。

---

## ファイル構成

```
Locohane/
├── config.ini              # 全設定（LLM接続・保存先パス・スクリプト実行・グラフ実装・サブエージェント）
├── requirements.txt        # pip 依存（バージョン固定）
├── app.py                  # アプリのエントリ
├── app.bat                 # Windows用起動バッチ（instances/default/のホスト/ポートに追従）
├── admin.bat               # 設定ダッシュボード（管理ツール）起動バッチ
├── python_env.bat.example  # Python 環境の指定の例（python_env.bat にコピーして PYTHON_DIR を直す。python_env.bat は git 管理外）
├── admin/                  # 設定ダッシュボード本体（詳細は「設定ダッシュボード」節）
│   ├── server.py            # FastAPIエントリー（`python -m admin.server`）
│   ├── auth.py               # 管理ツール自身のログイン・セッション・CSRF
│   ├── instances.py          # instances/ の作成・削除・複製・整合性チェック
│   ├── supervisor.py         # インスタンスごとの子プロセス起動・停止・再起動
│   ├── ini_catalog.py        # config.ini の読み取り専用パーサー（書き換えない）
│   ├── ini_catalog_en.py     # config.ini の説明の英訳カタログ（ダッシュボードの英語表示用）
│   ├── overrides.py          # config_overrides.json の検証・保存・バックアップ・監査記録
│   ├── env_files.py          # instances/<name>/.env の読み書き
│   ├── env_overrides.py      # 環境変数で上書き中のキーの検出
│   ├── settings_files.py     # 表示設定（public/settings/・instances/<name>/settings/）の読み書き
│   ├── audit.py              # 変更履歴ログ（JSON Lines）
│   ├── monitor.py            # モニター画面の読み取り処理（稼働状況・会話・トークン推移・ログ・LLM接続先）
│   ├── knowledge.py          # ナレッジ画面の HTTP API（ベクターDB のコレクション管理・取り込みジョブ）
│   ├── ingest_worker.py      # 取り込み・コピーを動かす子プロセス（取り込みワーカー）と管理ツール側のクライアント
│   ├── memories.py           # メモリー画面の HTTP API（インスタンスの永続メモリーの閲覧・編集）
│   ├── assistant.py          # 管理アシスタント（右上の「AIに相談」。設定を読んで助言するだけ）の HTTP API
│   ├── assistant_index.py    # 管理アシスタントの検索（config.ini・README_DETAIL.md・API リファレンスの簡易 RAG）
│   ├── i18n.py               # サーバー側の表示言語（エラーメッセージの英訳・X-Locohane-Lang を読むミドルウェア）
│   ├── ASSISTANT_GUIDE.md    # 管理アシスタントが毎回読み直す画面ガイド（編集すれば再起動不要で反映）
│   ├── skill_lab/            # スキル研究室（「設定ダッシュボード」の「スキル研究室」節）
│   │   ├── api.py             # 研究室の HTTP API（/api/instances/{name}/skill-lab/...）
│   │   ├── themes.py          # 研究テーマの置き場・ファイル操作・状態（対象インスタンスの data/<名前>/skill_lab/themes/）
│   │   ├── sources.py         # 取り込める利用者のドラフト・正式スキル・正式エージェントの一覧
│   │   ├── evaluation.py      # テーマの評価（evals/run_all.py に資産を重ね、研究室の LLM 接続先で実行）
│   │   ├── llm.py / fixer.py / judge.py / drafting.py  # 研究室の LLM による AI 修正・AI judge・下書き
│   │   ├── worker.py          # スキル調整ワーカーとして起動されるワーカー（評価 → AI 修正 → 再評価 → トライアウト）
│   │   └── promotion.py       # 昇格（インスタンス専用の置き場へ）・差し戻し・ドラフトのアーカイブ
│   └── static/                # フロントエンド（ビルド不要の素のHTML/JS。研究室の画面は skill_lab.js、ナレッジ画面は knowledge.js、表示言語は i18n.js・英訳は i18n_en.js）
├── instances/               # 管理ツールが管理するインスタンス別ディレクトリ（.gitignore済み、実行時生成）
│   └── <name>/               # インスタンス別の設定フォルダ。既定ではインスタンス専用の拡張ディレクトリ（[skill_lab] instance_locohane_dir。研究室で昇格した skills/・agents/・回帰テスト用の evals/）も兼ねる
├── README.en.md            # README.md の英語版
├── README_DETAIL.en.md     # README_DETAIL.md（本書）の英語版
├── CLAUDE.md               # プロジェクト固有の追加指示（Claude Code 形式）
├── QWEN.md                 # プロジェクト固有の追加指示（Qwen Code 形式、内容はCLAUDE.md参照の1行）
├── VERSION                 # バージョン番号の正本（1行。「バージョン管理とリリース手順」節）
├── CHANGELOG.md            # 変更履歴（Keep a Changelog 形式）
├── LICENSE                 # 本プロジェクトのライセンス（MIT）
├── THIRD_PARTY_LICENSES.md # 依存OSSライセンス一覧（tools/gen_licenses.pyで再生成）
├── memo.md                 # 開発者向けメモ
├── issue.md                # 既知の課題メモ（手動管理）
├── issue/                  # monitor-app-log スキルが app_*.log の異常検知時に自動起票するケース別Markdown
├── pytest.ini              # pytest設定
├── .env.example            # 環境変数サンプル
├── .gitignore              # Git除外設定
├── .mcp.json.example        # 独自スキル群をMCPサーバーとして配布する`mcp_server/`への接続設定の例（Claude Code等のMCPクライアント向け、project scope。`.mcp.json` にコピーしてパスを直す。`.mcp.json` はgit管理外）
├── .claude/
│   └── skills/             # Claude Code用スキル（開発支援。アプリ実行時には使わない）
│       ├── tune-prompt/           # system_prompt.md等のプロンプト資産自動チューニング
│       ├── create-eval-case/      # evals/cases/ へのevalケース新規作成
│       ├── consolidate-memory/    # 全インスタンスの永続メモリーの重複統合（日次）
│       ├── apply-memory-to-skills/ # 指定インスタンスのメモリーをSKILL.mdへ反映しtune-prompt実行
│       ├── promote-skill/         # ドラフトスキル1件をスキル安定化トライアウトに通してインスタンス専用の置き場へ昇格（通常は管理ツールのスキル研究室を使う）
│       └── monitor-app-log/       # app_*.log を定期監視し issue/ へ自動起票
├── .qwen/                  # Qwen Code用の `.claude/` 相当ディレクトリ（settings.json・skills/等）
├── .locohane/                # project_locohane_dir（既定）。配下を起動時に自動検知
│   ├── LOCOHANE.md.example  # LOCOHANE.md のサンプル（配置するとプロジェクト固有指示になる）
│   ├── settings.json.example # MCPサーバー接続設定のサンプル（settings.json にコピーして使う。settings.json は git 管理外）
│   ├── skills/              # skills_dir にマージ走査される追加スキル置き場（同名は優先。現状は README.md のみで中身は空）
│   └── agents/              # agents_dir にマージ走査される追加エージェント種別置き場（同名は優先。現状は README.txt のみで中身は空）
├── frontend/                # カスタムReactフロントエンド
│   ├── src/
│   │   ├── chat/            # サーバーとの通信と会話の状態（接続・発言・質問・ログイン。サーバー側は src/ui/）
│   │   ├── components/      # UIコンポーネント（AskFormBar, PlanCard, SidePanel等。CadViewerBar と cad/ は 3D ビューア、three.js は cad/CadScene.ts だけが遅延読み込みする）
│   │   ├── i18n/            # 表示言語（日本語/英語の文言・LanguageProvider・useI18n）
│   │   └── utils/           # ユーティリティ
│   └── public/
├── public/                  # 画面へ配信するファイル
│   ├── build/               # フロントエンドビルド成果物
│   ├── settings/            # ヘッダー・アイコン・ウェルカム文言の設定
│   ├── icons/                # UIアイコン画像
│   ├── custom.css           # カスタムCSS
│   └── UI変更ガイド.md      # UIカスタマイズガイド
├── system_prompt/
│   ├── system_prompt.md     # メインエージェント用システムプロンプト
│   ├── help.md              # help ツールが返すユーザー向けヘルプ（英語。LLM が利用者の言語で伝える）
│   ├── compaction_prompt.md # 会話履歴の自動要約指示
│   ├── subagent_common.md   # サブエージェント共通プロンプト
│   ├── memory_review.md     # 記録の見直しの記録係のプロンプト
│   ├── cad_viewer_ai.md     # 3D ビューアの右のパネルの AI のシステムプロンプト
│   ├── cad_viewer_ai_tools.md # その AI にツール（検索・書き込み）を持たせるときに足す説明（{{tools}} 等を差し込む）
│   ├── handoff_prompt.md    # トークン上限接近時にLLMへ注入する打ち切り・引き継ぎ指示
│   └── compressing_test/    # プロンプト圧縮の効果検証用ワークスペース（開発時の実験、tune-prompt関連）
├── tools/
│   ├── gen_licenses.py      # THIRD_PARTY_LICENSES.md 再生成スクリプト
│   ├── panel_gauge_diag.ts  # 3 点ゲージが実データでおかしいときの診断（STL の状態と値の分布。node で動かす）
│   ├── make_panel_samples.py # 3 点ゲージ・砥石を試すドア外板のサンプル STL（公称・FEM・スキャン）を作る
│   └── make_datum_samples.py # 基準穴のデータム位置合わせを試す板金ブラケットのサンプル（公称 STEP・FEM・スキャン・正解）を作る
├── mcp_server/               # skills/ をMCPサーバーとして外部（Claude Code等）へ配布する側の実装（`.mcp.json`から起動。詳細は`mcp_server/MCP_README.md`）
│   ├── MCP_README.md         # 配布方式・クライアント接続設定の詳細ガイド
│   ├── server.py              # エントリーポイント（FastMCPインスタンス生成、Resources/Tools登録）
│   ├── config.py              # 設定値の集約（SKILLS_SRC/WORKDIR/タイムアウト秒数/除外ファイル名。環境変数で上書き可）
│   ├── publish.py              # Resources配布用の一時コピー作成（.env等の機密ファイルを除外）
│   └── skill_tools.py          # Tools方式の3ツール本体（list_skills/read_skill/run_skill_script）
├── evals/                   # プロンプト資産の自動評価・チューニングループ
│   ├── README.md            # 実行方法・ケースの書き方
│   ├── run_all.py           # 全ケース一括実行
│   ├── run_case.py          # 1ケース実行（画面のサーバー不要）
│   ├── case_schema.py       # ケースYAMLのスキーマ
│   ├── headless_ui.py # src/ui のスタブ
│   ├── timing_callbacks.py  # config_timeouts用の実測タイミング計測コールバック
│   ├── analyze_timing.py    # 実測タイミング結果の集計・分析
│   ├── analyze_investigation_order.py # チューニング検証用の一時的な集計スクリプト
│   ├── tuning_log.md        # チューニング履歴
│   ├── handoff_prompt.md    # tune-prompt再開時の引き継ぎメモ
│   ├── handoff_config_timeouts_skill.md # config_timeoutsターゲット開発時の引き継ぎメモ
│   ├── cases/               # 評価ケース（YAML）
│   │   ├── system_prompt/   # システムプロンプト用ケース
│   │   ├── system_prompt_scale/ # スケーリング用ケース
│   │   ├── config_timeouts/ # timeout系設定チューニング用ケース
│   │   └── excel-skills/    # Excel系スキル用ケース
│   ├── fixtures/            # 評価用フィクスチャデータ（work_dir に指定するデータ一式）
│   │   └── answer/<target>/ # cases/<target> 用の正解データ・フィクスチャ生成スクリプト
│   ├── history/             # チューニング前スナップショット
│   └── results/             # 実行結果（再生成可能、.gitignore済み）
├── src/
│   ├── config.py            # config.ini ローダー（frozen dataclass）
│   ├── version.py           # VERSION ファイルからバージョン番号を読む（__version__）
│   ├── skills.py            # スキル発見ミドルウェア（第1段階 Discovery）
│   ├── agent_types.py       # エージェント種別発見（agents/*.md）
│   ├── tools/                # LangGraph ツール42種（第2・第3段階＋独立ツール）。ツール1つにつき原則1ファイル
│   │   ├── registry.py       # get_all_tools()・MCPツール登録・_BASE_TOOLS/_SUBAGENT_TOOLS一覧
│   │   ├── tool_node.py      # ImageAwareToolNode・メインエージェント向けツールのフィルタリング
│   │   ├── _state.py         # モジュール共有状態（config値・セマフォ・レジストリ等）の一元管理
│   │   ├── _file_tools_common.py # Read/Glob/Grep の共通ロジック
│   │   └── （read_skill.py/run_script.py/dispatch_agent.py 等、ツールごとに1ファイル）
│   ├── path_memory.py       # パスメモリー（@N）レジストリの読み書き
│   ├── memory.py            # 永続メモリーの読み書き・索引再構築
│   ├── memory_recall.py     # 会話の始めの自動メモリー検索
│   ├── memory_review.py     # タスクの終わりの記録の見直し（記録係）
│   ├── vector_db/            # ベクターDB（文書の意味検索。「ベクターDB（文書の意味検索）」節）
│   │   ├── extract.py / chunking.py # 文書からのテキスト抽出・チャンク分割
│   │   ├── render.py         # image_input 時のページ・画像ファイルの画像化（Office は COM で PDF 経由）
│   │   ├── embeddings.py     # /v1/embeddings による埋め込み計算
│   │   ├── catalog.py        # コレクション定義・取り込み済みファイルの記録（catalog.sqlite）
│   │   ├── store.py / sqlite_vec_store.py / qdrant_store.py # ベクターの保存先（sqlite-vec / Qdrant）
│   │   ├── keyword_index.py  # 本文のキーワード索引（keywords/<コレクション名>.sqlite、SQLite FTS5 の BM25）
│   │   ├── sqlite_batch.py   # SQLite の書き込みのまとめコミット（取り込み用。WAL・synchronous=NORMAL）
│   │   ├── journal.py        # 取り込みジャーナル（ingest_journal.sqlite。強制終了で書きかけになったファイルの片付け用）
│   │   ├── gc_pacer.py       # 取り込み・コピー中の循環参照のゴミ（httpx の応答）の定期回収
│   │   └── ingest.py / search.py # 差分取り込み（CLI: python -m src.vector_db.ingest）・検索
│   ├── cad/                  # 3D ビューア（show_cad_viewer）の形の処理。サブプロセスで動く（「3D ビューア（CAD）」節）
│   │   ├── run_cad.py         # サブプロセスの入口（ファイルの読み込み・CadQuery コードの前後に付ける部分）
│   │   ├── export_mesh.py     # B-rep（STEP/IGES/BREP/BIN/DXF・コードの結果）→ ビューア用データ（cadquery が要る）
│   │   ├── export_model.py    # ビューアの「保存」: 色・隠した部品を反映した 3D モデルを STEP / DXF / 色付き STL に書き出す
│   │   ├── stl_reader.py / mesh_data.py # STL（色付き含む）の読み込み・平面領域へのまとめ・ビューア用データの組み立て（numpy のみ）
│   │   ├── timing.py         # CAD の変換の工程ごとの時間（ログに出す）
│   │   ├── fastjson.py / unique_rows.py # 大きな JSON の速い読み書き（meteorjson、無ければ json）・np.unique(axis=0) の速い代わり
│   │   └── formats.py         # 対応する拡張子
│   ├── project_instructions.py # .locohane/LOCOHANE.md の読込
│   ├── graph.py             # ReAct ループ（handwritten / prebuilt を切替）
│   ├── llm/                  # ChatOpenAI（llama-server接続）の構築
│   │   ├── chat_model.py     # ChatLlamaCpp・build_model()
│   │   ├── loop_guard.py     # 反復ループ検知（ThinkingLoopDetected）
│   │   ├── thinking_control.py # ステップごとの思考レベル切り替え（[thinking_control]）
│   │   ├── routing.py        # 接続先ルーティング（round_robin/random/priority_failover）
│   │   └── diagnostics.py    # 診断用ロギング
│   ├── message_history.py   # 会話履歴の共通処理（安全な切断点の探索・直近のトークン数。context_compaction が使う）
│   ├── context_compaction.py # 会話履歴の自動要約・圧縮
│   ├── main_token_guard.py  # メインエージェントのトークン量ガード・引継ぎプロンプト自動生成
│   ├── tool_loop_guard.py   # 全く同じ応答を連続で繰り返すループの検知（[tool_loop_guard]）
│   ├── subagent.py          # dispatch_agent の内部ReActループ
│   ├── mcp_client.py        # MCPサーバー接続（stdio）・ツール変換
│   ├── chat_log.py          # 会話ログのテキストファイル記録
│   ├── thread_store.py      # 会話スレッド一覧（左サイドバー）・再開用の軽量ストア
│   ├── ui/                  # チャット画面のサーバー（通信・セッション・ログイン。設計は ui/DESIGN.md、設定は ui/config.toml）
│   ├── plan_persist.py      # plan/plan_approved変更をターン完了を待たず即座にthread_storeへ永続化
│   ├── ask_relay.py         # approve_plan/AskUserQuestion/ask_user_choice応答待ちをスレッド切替後の別セッションへ引き継ぐ状態
│   ├── ask_reconnect.py     # 同じセッションのWebSocket再接続後に、回答待ちの質問（ボタン・入力欄）を新しい接続へ送り直すパッチ
│   ├── user_injection.py    # 生成中に送られたユーザーの追加指示（割り込み）のスレッド別キュー
│   ├── instance_lock.py     # 同一データディレクトリへの多重起動を防ぐプロセス排他ロック
│   ├── cleanup.py           # 不要ファイルの自動削除
│   ├── files.py             # ファイルアップロード処理
│   ├── images.py            # 画像処理・Data URL変換
│   ├── media.py             # 動画・音声をLLMへ渡す（送信直前の展開・未対応時の置き換え）
│   ├── tool_labels.py       # ツールの表示名（UIのStepバッジとサブエージェントの進捗表示で共有）
│   ├── i18n.py              # チャット画面向けの表示言語（システム通知・ボタン等の文言、応答言語の指示）
│   ├── log_rotation.py      # app.log の日時ローテーション
├── agents/
│   ├── README/AGENTS_README.md # エージェント種別定義（frontmatter）の書き方ガイド（*.mdスキャン時の警告を避けるためREADME/配下に退避）
│   ├── explore.md           # 読み取り専用の汎用調査・オフィス文書/PDF調査エージェント種別
│   ├── worker.md            # 承認済み計画に沿って読取り→書込みを内部完結させる書き込み可能エージェント種別
│   └── verifier.md          # 成果物検証用エージェント種別
├── skills/
│   ├── SKILLS_README.md    # スキル開発者向けガイド
│   ├── skill-creator/       # ユーザー別ドラフトスキルの作成・改善案の作成・内容の検証を行うメタスキル
│   ├── image-measure/       # 画像・動画から寸法を割り出す（箱形・任意の点・平面。CADには依存しない）
│   ├── cad-create/          # 寸法のJSONからSTEP/STLを作成
│   ├── mesh-create/         # 写真・動画から、形を限定しない色付きメッシュ（STL）を作成（CPUの小型モデルを使う）
│   ├── image-model-check/   # 3Dモデルを画像と同じ向き・色・光で描き、画像そのものと比べて合否判定
│   ├── archive-tools/       # zip/tar等の圧縮・解凍・中身の一覧（標準ライブラリのみ）
│   ├── docx-read/           # docx読込専用（段落・表・文書プロパティ・Track Changes有無）
│   ├── docx-create/         # docx新規生成（見出し/段落/表/画像/ページ設定等）
│   ├── docx-edit/           # 既存docxの編集（検索置換・Track Changes・段落追加削除）
│   ├── docx-render/         # Word文書ページの画像化
│   ├── excel-read/          # xlsx/xls/xlsm読込専用（シート一覧・セルデータ）
│   ├── excel-edit/          # xlsx/xlsm新規作成・編集（openpyxl直書き＋補助モジュールxlkit）
│   ├── excel-recalc/        # xlsx/xlsm/xls数式再計算・エラーセル検出
│   ├── excel-vba-read/      # xlsm/xls VBAマクロコード読込専用
│   ├── excel-vba-edit/      # xlsm VBAマクロコード追加/上書き/削除・実行
│   ├── excel-render/        # Excelシートの画像化
│   ├── pdf-tools/           # PDF読込・ページ画像化・PDF生成
│   ├── pptx-read/           # pptx読込専用（テキスト・表・発表者ノート抽出）
│   ├── pptx-create/         # pptx新規生成（16:9テンプレート方式）
│   ├── pptx-inspect/        # 既存pptxテンプレートの構造読取（shape_index把握）
│   ├── pptx-edit/           # 既存pptxテンプレートの部分編集（デザイン保持）
│   ├── pptx-render/         # PowerPointスライドの画像化
│   ├── office_shared/       # docx/excel/pptx各スキルのscripts/が共有するPython共通処理（SKILL.mdを持たずLLMには公開されない）
│   └── web-search/          # Tavily APIによるWeb検索（要APIキー設定）
│       # Read/Glob/Grep/json_query/search_path_memory はネイティブツール化済み
│       # （src/tools/read_tool.py 等、src/path_memory.py）。
├── tests/                   # pytestテストケース
│   ├── conftest.py
│   ├── fixtures/
│   └── test_*.py            # 各モジュールのテスト
└── data/                    # 実行時生成（.gitignore 済み）
    ├── checkpoints.sqlite   # LangGraph の会話状態
    ├── logs/                # アプリ動作ログ（日時ローテーション）
    ├── logs_chat/           # 会話ログ（ユーザー発言＋AI応答）
    ├── memory/              # 永続メモリー（type別サブフォルダ＋MEMORY.md）
    ├── path_memory/         # パスメモリーレジストリ（.json）
    ├── plans/               # create_plan が detail_markdown を渡した際の詳細計画Markdown
    └── temp/                # 既定の作業ディレクトリ（スレッド専用フォルダ _tmp_*/。アップロードしたファイルもここ）
```

各モジュール冒頭に「そのファイルが仕様のどの段階を実装するか」をコメントで記載している。

---

## Agent Skills 仕様への準拠範囲

仕様: <https://agentskills.io/specification>

### 準拠している範囲

- **SKILL.md frontmatter**: `name`・`description`（必須）を検証。
  `license`・`compatibility`・`metadata`・`allowed-tools`（任意）は読み取り可能。
- **`name` 検証ルール**: 1〜64 文字 / 小文字英数字・ハイフン・アンダースコアのみ /
  先頭末尾は区切り文字不可 / 区切り文字の連続不可 / **親ディレクトリ名と一致**。
- **`description` 検証**: 非空・1024 文字以内。
- **ディレクトリ構造**: `scripts/`・`references/`・`assets/` を想定した読み込み・実行。
- **progressive disclosure の 3 段階**（Discovery / Read / Execute）。
- **SKILL.md本文の呼び出し例はコマンドライン形式で統一**: `scripts/` 配下の
  スクリプトを呼ぶ例は、Locohane固有の `run_script` JSON引数形式
  （`{"skill_name":..., "script_filename":..., "script_args":[...]}`）ではなく、
  他のAgent Skills対応環境（Claude Code等）と共通の `python <script>.py <args...>`
  形式で書く（`skills/SKILLS_README.md` 4-0節参照）。これにより `skills/<name>/`
  フォルダは他環境へそのまま持ち出せるだけでなく、逆にGitHub等で公開されている
  `python <script>.py <args...>` 形式のサードパーティ製Agent Skills（他環境向けに
  書かれたSKILL.md）も、呼び出し記法の差異という障壁なくLocohaneへ導入できる
  （依存ライブラリの導入等、環境固有の準備は別途必要）。この形式からLocohane
  固有の `run_script` 呼び出しへの変換は、SKILL.md側にもコード側にも実装を持たず、
  LLM側の共通プロンプト指示（`system_prompt/system_prompt.md`・
  `system_prompt/subagent_common.md` の「SKILL.md呼び出し例の変換ルール」節）が
  ツール呼び出し時に行う。
- 仕様違反の SKILL.md は **スキップし警告ログ** を出す（全体は落とさない）。
- **ドラフトスキル（Locohane 独自の拡張）**: skill-creator が作るドラフトも同じ SKILL.md 形式だが、
  起動時の走査対象ではなく、作成者本人の会話でだけ `ユーザー名/スキル名` として一覧に出る
  （「ドラフトスキル（ユーザー別）と昇格」参照）。昇格後のスキルは通常のスキルと同じ扱いになる。

### 範囲外（実装していない）

- **`allowed-tools`**: フィールドは読み取れるが、それに基づく自動承認は未実装（仕様上も実験的）。
- **公式バリデータ（skills-ref）非統合**: 自前の最小検証のみ。厳密検証が必要なら
  `skills-ref validate ./skills/<name>` を別途利用のこと。
- **深いネスト参照**: reference 参照は SKILL.md から 1 階層を想定。

---

## データの保存場所と手動削除の手順

すべて `data/` 配下（`config.ini` の `[paths]`/`[elements]`/`[log]`/`[default_workdir]` 等の `dir` 系キーで変更可）。既定では、データはリポジトリと同じ階層の `../Locohane_Agent-Settings/` に置く（リポジトリの外なので、clone し直したり作業ツリーを消したりしても残る。リポジトリ内に置く場合も `data/`・`instances/` は `.gitignore` 済み）。保存先ルートをまとめて変更したい場合は、各キーを個別に書き換える代わりに `[paths] common_data_dir`（既定 `../Locohane_Agent-Settings/data/${instance}`）だけを変更すればよい（対応するキーの値は `${common_data_dir}` を参照する形で書かれている）。`${instance}` は起動中のインスタンス名（`app.bat` で直接起動した場合は `default`）に置換されるため、既定ではインスタンスごとに `../Locohane_Agent-Settings/data/<インスタンス名>/` へ分かれる。下表の `data/` は、既定設定では `../Locohane_Agent-Settings/data/<インスタンス名>/`（例: `../Locohane_Agent-Settings/data/default/`）を指す。

**ネットワーク上には置けない:** `[admin] instances_dir`・`[paths] common_data_dir`・`checkpoint_db`・`[thread_store] db`・`[vector_db] dir`
（SQLite を置く場所）は、ローカルディスクに限る。UNC パス（`\\server\share\…`）・ネットワークドライブ（Z: 等）を指定すると、起動時と
設定ダッシュボードの保存時にエラーになる（ファイル共有上の SQLite はロックが遅く不確実で、「database is locked」で処理が失敗しやすく、WAL も使えないため）。
ファイル共有へは「データのバックアップ」（設定ダッシュボード節）で退避する。

**旧バージョン（データを `data/` 直下に保存していた版）からの移行:** 既定の保存先が `./data` から `./data/${instance}` に変わったため、そのまま起動すると過去のスレッド・永続メモリー等が見えなくなる（消えてはいない）。アプリ停止中に、`data/` 直下のファイル・フォルダ（`checkpoints.sqlite`・`chat_threads.sqlite`・`memory/`・`logs/`・`elements/`・`plans/`・`path_memory/`・`logs_chat/`・`temp/`・`app.lock` 等）を `data/default/` へ移動すれば引き継げる。移動せず旧来の場所を使い続けたい場合は、管理ツールの設定画面で default インスタンスの `[paths] common_data_dir` を `./data` にする。

**旧バージョン（データをリポジトリ内の `data/`・`instances/` に保存していた版）からの移行:** 既定の保存先が `./data/${instance}`・`./instances` から `../Locohane_Agent-Settings/data/${instance}`・`../Locohane_Agent-Settings/instances` に変わった。アプリと管理ツールを停止した状態で、リポジトリ直下の `data/` と `instances/` を、フォルダごと `../Locohane_Agent-Settings/` の下へ移動すれば引き継げる（`instances/` を先に移すこと。インスタンス別の `config_overrides.json` は `instances_dir` の下から読まれるため）。移動せず旧来の場所を使い続けたい場合は、環境変数 `COMMON_DATA_DIR=./data/${instance}`・`INSTANCES_DIR=./instances` を指定する。

| パス | 中身 | 削除してよいタイミング | 削除方法 |
|------|------|------------------------|----------|
| `data/checkpoints.sqlite` | LangGraph の会話状態（全スレッドの履歴） | 過去の会話履歴が不要になったとき | ファイルを削除（アプリ停止中に） |
| `data/chat_threads.sqlite` | 会話スレッド一覧（画面左サイドバー）・再開用のメタデータ（スレッド名・所有者・Step 履歴）と、月別・ユーザー別のトークン使用量の台帳（生成の `token_usage_monthly`・埋め込みの `embedding_usage_monthly`。設定ダッシュボードの「利用量・料金」用）。`checkpoints.sqlite` とは別ファイル（`[thread_store]`参照） | 一覧・再開機能が不要になったとき | ファイルを削除（アプリ停止中に。`checkpoints.sqlite` 自体は消えないため会話状態は失われない） |
| `data/logs/app.log` | アプリの動作ログ | いつでも | ファイルを削除 |
| `data/memory/` | 永続メモリー（共通の `user`/`feedback`/`project`/`reference` サブフォルダ＋`MEMORY.md`索引、ユーザー別の `users/<ユーザー>/`、読み込み結果のカタログ `users/_catalog/`） | 蓄積した記憶が不要になったとき | フォルダ内を削除（`MEMORY.md`は次回保存時、`users/_catalog/` は次に使うときに再生成される）。特定のユーザーの分だけなら `users/<ユーザー>/` を削除 |
| `data/<インスタンス名>/memory_sandbox/` | 別のインスタンスのメモリーを参照しているときの、会話スレッドごとのメモリーの写し（「永続メモリー」参照） | 通常は不要（スレッドの削除・保持期間で自動で消える） | 設定ダッシュボードの「メモリー」の「スレッドの写しをすべて削除」、または本体を止めてフォルダごと削除 |
| `data/vector_db/` | ベクターDB の `catalog.sqlite`（コレクション定義・取り込み済みファイルの記録）と、`backend = sqlite_vec` 時のベクター `vectors.sqlite`、本文のキーワード索引 `keywords/<コレクション名>.sqlite`（コレクションごとに1ファイル）、強制終了で書きかけになったファイルを記録する取り込みジャーナル `ingest_journal.sqlite`（`[vector_db] dir`）。`catalog.sqlite` には別のインスタンスのコレクションの参照（`collection_refs` 表）も入る。取り込み元の文書そのものは複製しない | コレクションが不要になったとき | 設定ダッシュボードのナレッジ画面でコレクションを削除する（フォルダごと消す場合はアプリと管理ツールの取り込みを止めてから。`backend = qdrant` のベクターは Qdrant 側に残る） |
| `data/plans/` | `create_plan` が `detail_markdown` 引数を渡した場合の詳細計画Markdown（`[paths] plans_dir`） | 古い計画が不要になったとき | フォルダ内を削除 |
| `data/skill_drafts/<ユーザー名>/` | skill-creator が作ったユーザー別ドラフトスキル（`<スキル名>/`）と、その評価結果（`_workspace/`）。`[skill_creator] draft_dir`。不採用のドラフトも記録として残る（一覧には出ない） | 不要なドラフトがあるとき | ドラフトのフォルダを削除（作成者は skill-creator の `delete_draft.py` でも消せる）。自動削除はされない |
| `data/<インスタンス名>/skill_drafts_archive/<ユーザー名>/<スキル名>_<日時>/` | 昇格したドラフトの退避先（`_workspace/` ごと移る。`[skill_creator] archive_dir`） | 記録が不要になったとき | フォルダを削除 |
| `data/skill_lab/themes/<テーマID>/` | スキル研究室の研究テーマ（仕様・開発中の資産・ケース・入力ファイル・評価と AI 修正の記録 `runs/`）。対象インスタンスごとに分かれる | テーマが終わり、記録が不要になったとき | スキル研究室のテーマ一覧・テーマ詳細の「削除」（下記「スキル研究室」）。手で消す場合はテーマのフォルダを削除（実行中でないこと） |
| `data/<インスタンス名>/evals_temp/` | 評価（スキル研究室のループ・1回試行・トライアウト、`evals/run_all.py`）が実行中に使う一時フォルダ（ケースの作業フォルダ・隔離したメモリー／パスメモリー／計画の詳細／ドラフトスキルの置き場・スキルとケースの写し・AI 修正のバックアップ）。評価対象インスタンスの `[skill_lab] temp_dir`。OS の一時フォルダは使わない | 通常は終わると自動で消える。強制終了で残ったものは、最後の更新から `[skill_lab] temp_retention_hours`（既定24時間）を過ぎると自動で消える（評価の開始時・本体の起動時と `temp_cleanup_interval_hours` ごと・スキル調整ワーカーの同じ間隔ごと） | 評価が動いていないときにフォルダ内を削除 |
| `data/mcp_publish/` | MCP サーバー（`mcp_server/`）が Resources として配布する、機密ファイルを除いたスキル一式のコピー（サーバーごとに `skills_*/` と `skills_*.lock`）。環境変数 `LOCOHANE_MCP_SKILLS_PUBLISH_DIR`。OS の一時フォルダは使わない | サーバーの終了時に消える。強制終了で残ったものは次にサーバーが起動したときに消える | MCP サーバーが動いていないときにフォルダ内を削除 |
| `data/<インスタンス名>/script_guard_temp/` | `run_script`/`run_script_background` の実行中だけ置く書き込みガード（`sitecustomize.py`）。`[scripts] guard_temp_dir`。OS の一時フォルダは使わない | スクリプトが終わると消える。強制終了で残ったものは本体の起動時に消える（`[scripts]` の `timeout` と `background_max_runtime_seconds` の長い方＋10分を過ぎたもの） | 本体・評価が動いていないときにフォルダ内を削除 |
| `data/<インスタンス名>/cad_cache/` | 3D ビューア（`show_cad_viewer`）が CAD ファイルから作ったビューア用データ（JSON）のキャッシュ。`[cad_viewer] cache_dir`。データのバックアップには入れない | いつでも（次に開くときに作り直す） | 合計が `[cad_viewer] cache_max_mb`（既定 2048）を超えると使った時刻の古いものから自動で消える（0 以下にすると本体の起動時に全部消える）。書きかけの一時ファイル（`.tmp_*`）は 1 時間を過ぎると本体の起動時に消える。手で消すならフォルダ内を削除 |
| `data/<インスタンス名>/cad_views/<ユーザー>.json` | 3D ビューアのゼブラの「保存した設定」（視点とゼブラの光源・縞の設定に付けた名前の一覧）。`[cad_viewer] views_dir`。データのバックアップに入る | 保存した設定が要らなくなったとき | ビューアの「削除」で 1 件ずつ消す。全部消すならそのユーザーのファイルを削除 |
| ブラウザの IndexedDB `locohane-cad-panel`・localStorage `locohane.cadViewer.*` | 3D ビューアの 3 点ゲージ・砥石の計算結果のキャッシュ（IndexedDB）と、モデルの組ごとのビューアの状態（視点・解析の設定等。localStorage）。サーバーには置かず、使ったブラウザの中だけにある | いつでも（結果は次に「適用」すると求め直す。状態は既定に戻る） | 結果は合計 512MB、状態は 40 組を超えると古いものから自動で消える。手で消すならブラウザの「サイトデータの削除」（この画面のサイトの Cookie とサイトデータ） |
| `data/temp/_tmp_<作成時刻>_<短縮ID>/` | `execute_python_code`/`run_script` の中間生成物・`write_scratch_note`/`write_thread_note` の書き出し先。チャットでアップロードしたファイル（`uploads/<送信日時>/`。作業フォルダを指定していてもここ）。自セッション専用（`[default_workdir]` 参照）。フォルダ名先頭の作成時刻（`YYMMDDHHMMSS`）はファイラー上で作成順に並べるためのもの。短縮IDは thread_id の SHA-1 先頭10桁（パス長上限 260文字を超えにくくするため、thread_id をそのまま使わない。旧形式 `_tmp_<作成時刻>_<thread_id>` のフォルダも再開時にそのまま使われる） | セッション終了後、不要になったとき | フォルダ内を削除（`[default_workdir] retention_days`/`cleanup_interval_hours` により自動削除もされる） |
| `data/elements/<thread_id>/` | 添付ファイル（`provide_download`/`analyze_image`の`show_in_chat=True`等）・回答本文への画像埋め込みの永続化先。スレッド再開・プロセス再起動後も表示できるようここへ実体をコピー保存する（`[elements]`参照、`src/thread_store.py`） | 添付ファイルが不要になったとき | フォルダ内を削除 |
| `instances/_assistant_index/` | 管理ツールの「AIに相談」が検索に使う、config.ini・README_DETAIL.md・API リファレンスの段落の埋め込みのキャッシュ（埋め込みの接続先・モデルごとに1ファイル。`data/` 配下ではない） | いつでも（次の相談で作り直す。初回は数十秒かかる） | フォルダを削除 |
| `.files/` | チャット画面のセッションファイル配信ディレクトリ（送信直後のライブ表示にのみ使う一時配信。プロジェクト直下、`data/`配下ではない） | いつでも | フォルダ内を削除 |
| `data/app.lock` | 同一データディレクトリへの多重起動を防ぐプロセス排他ロック（`src/instance_lock.py`）。空ファイルにOSのファイルロックをかけるだけで中身は使わない | アプリ停止中、削除しても実害はない | ファイルを削除（アプリ起動中は削除不可） |
| `data/runtime_status.json` | 接続中セッション・生成中スレッドのスナップショット（設定ダッシュボードのモニター表示用、`src/runtime_status.py`）。本体が数秒ごとに更新し、正常終了時に削除する | 異常終了で残った場合 | ファイルを削除（次回起動時に作り直される） |
| `instances/<name>/` | 設定ダッシュボード（管理ツール）が管理するインスタンス別ディレクトリ（`config_overrides.json`・`.env`・`settings/`・`backups/`・`app_stdout.log`・スキル研究室で昇格したそのインスタンス専用のスキル・サブエージェント `skills/`・`agents/`・回帰テスト用の `evals/`。データ本体は`data/<name>/`） | インスタンス自体が不要になったとき | 管理ツールの削除機能を使う（稼働中・`default`は不可。ログ・スレッド・default_workdir 等の永続データは、削除ダイアログで選択したものだけ一緒に削除される。詳細は「設定ダッシュボード」節） |

`data/temp/_tmp_*/` は `config.ini` の `[default_workdir] retention_days`（既定7日）を過ぎたフォルダを
アップロードしたファイルごと `cleanup_interval_hours`（既定1時間）おきに自動削除する。`retention_days` を0以下にすると
自動削除は無効化される。アップロードした画像は会話へ直接埋め込まず保存先のパス（`@N`）だけを LLM へ渡すため、
この日数を過ぎてから古いスレッドを再開すると、そのスレッドでアップロードしたファイルはもう開けない（再度アップロードする）。
旧版の `data/uploads/`（`[uploads]` は廃止）は使われなくなったため、不要ならフォルダごと削除してよい。
`data/elements/` も `[elements] retention_days`（既定7日）・
`cleanup_interval_hours`（既定1時間）で同様に自動削除される。`.files/` も `[locohane_files]
retention_days`（既定7日）・`cleanup_interval_hours`（既定1時間）で同様に自動削除される
（場所は固定のため `dir` キーは無い。ディレクトリ単位＝セッションIDごとに
削除する点が他と異なる）。

手動全削除（PowerShell / cmd、アプリ停止中に実行）:

```powershell
Remove-Item -Recurse -Force .\data\*
```

「孤児ファイル」を作らない設計: 保存は `app.py` の `_save_uploads()`（`data/temp/_tmp_*/uploads/` へ）、
会話履歴は `AsyncSqliteSaver`（`data/checkpoints.sqlite`）に限定される。
どこに何が書かれるかはコード上で一意に追える。

---

## セットアップと起動

### 1. Python 環境の指定と依存インストール

**かんたんセットアップ（`setup.bat`）**

`setup.bat` をダブルクリックすると、手順1と3をまとめて行う。必要なのは Windows だけ（git・npm・Python・管理者権限は不要）。
利用者向けの説明（入力すること・ダウンロードされるもの）は `SETUP_README.md`。

| 順 | すること | 実装 |
|---|---|---|
| 1 | Python 3.12.10（公式の NuGet 版）を `runtime/python/` に置く。SHA-256 と署名を確かめる | `tools/get_python.ps1` |
| 2 | 仮想環境 `runtime/env/` を作り、依存パッケージを入れて `python_env.bat` を書く | `tools/setup_locohane.py` |
| 3 | AI モデル（ナレッジ用・`mesh-create` 用）を、1 つずつ同意を得て取得する | 同上（`tools/download_*_model*.py`） |
| 4 | 管理者のパスワード（`.env` の `ADMIN_USERS`）と LLM の接続先を聞いて保存し、部品が読めるか確かめる | `tools/configure_locohane.py` |

- 取得するものは、名前・作った人・入手元・大きさを見せ、同意を得てから取得する。
- 接続先は設定ダッシュボードと同じ場所（`default` インスタンスの `config_overrides.json`）に保存するので、後から画面で変えられる。
- 何度実行してもよく、済んだところは飛ばす。フォルダを移したときも、もう一度実行すれば環境を作り直す。
- `python_env.bat` が別の動く Python を指しているときは、その環境をそのまま使う（依存パッケージは入れない）。
- `onnxruntime` が使う Microsoft Visual C++ ランタイム（`msvcp140.dll` 等）は、入っていない PC でも動くよう `python.exe` の隣に置く。
- フォルダのパスは 85 文字まで（長いと依存パッケージのパスが Windows の上限を超える）。

**インターネットに接続できない PC へ入れる場合（`make_offline_kit.bat`）**

1. 接続できる PC（Windows だけでよい）で、GitHub の ZIP を展開したフォルダの `make_offline_kit.bat` を実行する。
   `dist/Locohane-<版>-offline/` に、アプリ・Python・依存パッケージの wheel・AI モデルがまとまる（約 1.2GB）。
   AI モデルは 1 種類ずつ入れるかどうかを選べる（`--no-models` なら聞かずに入れない）。更新用の一式には要らない。
2. ウイルス対策ソフトでスキャンし、フォルダごと接続できない PC の短い場所へコピーする（USB メモリーやネットワーク上のままでは使えない）。
3. コピー先の `Locohane_Agent/setup.bat` を実行する。コピーで壊れていないかを SHA-256 で確かめ、通信せずにセットアップする。

中身の一覧（名前・版・ライセンス・入手元）は `offline/CONTENTS.md` にある。一式に入れるのは `tools/make_offline_kit.py` の `APP_ITEMS` にあるものだけで、
`.env`・会話・接続先などこの PC のデータや、評価のケースは入れない。推論サーバーと LLM も入らない。
新しい版に入れ替えるときは、古い `Locohane_Agent` の名前を変え（名前は自由）、同じ場所に新しいものを置いて `setup.bat` を実行する。引き継ぎ元を聞くので選び（隣は自動で候補に出る。別の場所も指定できる）、そこから `.env`・AI モデルと、`config.ini` の変えた項目・`header.md`・`tab_title.md`・`welcome.md` を引き継ぐ。変えた項目は、`setup.bat` が最初に控えた
配布時の設定（`runtime/defaults/<版>/`）との違いで見分け、控えが無い版では一覧から選ばせる。記録は `runtime/take_over.txt`。実装は `tools/_take_over.py`
（会話・設定・ナレッジは隣の `Locohane_Agent-Settings` に残る）。

以下は、自分で用意した Python を使って手作業で設定する場合の手順。

プロジェクトで使う Python 仮想環境は、プロジェクト直下の `python_env.bat` の
`PYTHON_DIR` **1か所だけ**で指定する。最初に `python_env.bat.example` を `python_env.bat` に
コピーし、ここを実際の環境に書き換える（`python_env.bat` はこのマシンのパスを含むため git 管理外。
無いまま `admin.bat`・`app.bat`・`mcp_server.bat` を起動すると、コピーするよう案内して止まる）。
VS Code でデバッグする場合は、同じように `.vscode/launch.json.example` を `.vscode/launch.json` に
コピーし、`python` のパスを直す。

```bat
set PYTHON_DIR=C:\work\venv_locohane
```

| 変数 | 設定する値 |
|---|---|
| `PYTHON_DIR` | Locohane を実行する Python 仮想環境のディレクトリ。`admin.bat`・`app.bat`・`mcp_server.bat`（`.mcp.json` から起動）はこのファイルを `call` して使う。**管理ツールから起動する各インスタンスも同じ Python（`sys.executable`）で起動され**（`admin/supervisor.py` 参照）、`config.ini` の `[scripts].python` が空欄（既定）なら `run_script`/`execute_python_code` もこの Python を使う |

`python_env.bat` は `PYTHONUTF8=1` も設定し、英語版など日本語以外の Windows でも標準入出力と `open()` の既定を UTF-8 にする。

続けて、その環境に依存パッケージをインストールする（コマンドプロンプトで実行）。

```cmd
call python_env.bat
python -m pip install -r requirements.txt
```

Python は 3.11 と 3.12（どちらも 64bit）に対応する。Windows 用の公式インストーラーがある最後の 3.12 は 3.12.10。

**インターネットに接続できない PC へ、依存パッケージだけを手作業で移す場合**

接続できる PC で依存パッケージの wheel をまとめて作り、フォルダごと移す。両方の PC で
**Python のマイナーバージョン（3.11 か 3.12）と 64bit Windows を揃える**。

1. 接続できる PC で、プロジェクト直下から実行する:

   ```cmd
   call python_env.bat
   python -m pip wheel -r requirements.txt -w wheels
   ```

2. `wheels` フォルダを、接続できない PC のプロジェクト直下へコピーして実行する:

   ```cmd
   call python_env.bat
   python -m pip install --no-index --find-links wheels -r requirements.txt
   ```

`pip download` は使わない。oletools が使う `win_unicode_console` は PyPI にソース（zip）しか無いため、
`--only-binary=:all:` を付けると依存を解決できずに止まり、付けないと zip のまま保存されて、接続できない PC で
ビルドに必要な setuptools を取得できずに失敗する。`pip wheel` はこれも wheel に変換して保存する。

### 2. 推論サーバー（llama.cpp / vLLM）の起動例

LLM接続先はOpenAI互換エンドポイントであれば何でもよいが、`config.ini`の
`[llm] main_url`/`sub_url`内の`provider`（`llama_cpp`/`vllm`/未指定＝
`openai_compatible`）を実際のサーバー種別と揃えると、拡張パラメータ
（`repeat_penalty`/`dry_*`/`reasoning_budget`等）の名称・送信可否を
サーバーごとの方言に自動で合わせてくれる（`src/llm/dialect.py`）。

**llama-server（llama.cpp）**

OpenAI 互換エンドポイントを `http://localhost:8080/v1` で公開する:

```bash
llama-server --model C:\path\to\model.gguf --alias local-model --host 127.0.0.1 --port 8080 -c 8192
```

- `--alias` はモデル名。`config.ini` の `[llm] main_url` 内の `model` と揃える。
- サンプリング（`top_p`/`top_k`/`repeat_penalty`/`frequency_penalty`/`presence_penalty`/`max_tokens`）は
  `--repeat-penalty` 等の起動時 CLI オプションでも既定値を指定できるが、`config.ini` の
  `[llm]` 側で値を指定した場合はリクエストごとにその値が優先される（未指定＝空欄の項目のみ
  llama-server 起動時の既定値が使われる）。

#### 推奨スペックとモデルのお勧め設定

Locohane を動かす PC のスペックと、それに合うモデルの目安（開発時に使用している GPU は RTX 5060 Ti 16GB）。
35B-A3B のモデルは unsloth の GGUF を使う。

| 構成 | RAM | VRAM（GPU の専用メモリ） | 推論サーバー | モデル |
|------|-----|-------------------------|--------------|--------|
| 最低 | 32GB | 16GB | llama.cpp | Qwen3.6-35B-A3B-UD-IQ2_XXS |
| 推奨 | 48GB | 16GB | llama.cpp | Qwen4-35B-A3B-UD-IQ3_XXS |
| 推奨 | 64GB | 8GB | llama.cpp | Qwen4-35B-A3B-UD-IQ3_XXS |
| 推奨（ナレッジも使う） | 64GB | 16GB | Strata | Qwen4-35B-A3B-UD-IQ3_XXS |
| 推奨（Qwen3.8-Flash-Next を使う） | 96GB | 16GB | Strata | Qwen3.8-Flash-Next |

Strata を使う 2 つの構成では、チャット用のモデルに加えて、埋め込みモデル Nemotron-3.5-Embed-1B-Q8_0（mmproj 付き）を
llama-server ですべて CPU で動かせる。文書のページを画像としても検索できる（Vision 対応の）高精度なナレッジを使える。
RAM 96GB の構成なら、3D ビューアで CAD モデルも余裕をもって扱える。

```cmd
llama-server.exe --port 12440 --model D:\models\Nemotron-3.5-Embed-1B-Q8_0.gguf --mmproj D:\models\mmproj-Nemotron-3.5-Embed-1B-BF16.gguf --alias nemotron-3.5-embed-1b --embedding --pooling mean --device none --n-gpu-layers 0 --parallel 4 --kv-unified --ctx-size 8192 --batch-size 8192 --ubatch-size 8192
```

- `--device none --n-gpu-layers 0` で GPU を使わず、VRAM をチャット用のモデルに残す。
- `config.ini` の設定は「ベクターDB」の「埋め込みサーバーの準備と設定」「ページを画像として取り込む（image_input）」を参照。

llama.cpp で Qwen3.6-35B-A3B-UD-IQ2_XXS（最低構成）を動かすときのお勧め設定は次のとおり。Qwen4-35B-A3B-UD-IQ3_XXS では、
`--model` と `--mmproj` を Qwen4 のファイルに替える（分割された GGUF は `-00001-of-` のファイルを指定する）。

```
  --port 8080
  --model .\llama_cpp\models\unsloth\Qwen3.6-35B-A3B-GGUF\Qwen3.6-35B-A3B-UD-IQ2_XXS.gguf
  --mmproj .\llama_cpp\models\unsloth\Qwen3.6-35B-A3B-GGUF\mmproj-F16.gguf
  --n-cpu-moe 99
  --n-gpu-layers 99
  --threads 10
  --threads-batch 10
  --threads-http 4
  --models-max 1
  --parallel 1
  --batch-size 2048
  --ubatch-size 2048
  --ctx-size 128000
  --temp 1.0
  --top-p 0.95
  --top-k 20
  --min-p 0.0
  --presence-penalty 0
  --repeat-penalty 1.0
  --cache-type-k q8_0
  --cache-type-v q8_0
  --cache-reuse 256
  --cache-ram 8192
  --flash-attn on
  --jinja
  --load-mode none
  --reasoning-budget 4096
  --reasoning-budget-message "**Excuse me!** You have a limited reasoning budget. Prioritize the key steps and stop reasoning once you have enough evidence to answer."
  --chat-template-kwargs {"preserve_thinking": true, "reasoning_effort": "low"}
```

- `--n-cpu-moe 99` で MoE のエキスパートをすべて CPU 側（RAM）に置き、`--n-gpu-layers 99` で残りの層を GPU に載せる。
  VRAM が少なくても動く代わりに、RAM を多く使う。
- `--mmproj` は画像・動画・音声の入力用。使わないなら外してよい。
- 動画を読ませる（`analyze_media`）には、動画に対応した版の llama-server と、`ffmpeg`・`ffprobe` が要る（PATH に置くか `--video-ffmpeg-dir` で指定する）。
  音声は wav・mp3・flac を読める。対応している入力は `/v1/models` の `architecture.input_modalities` で確かめられる。
- `--parallel 1` で同時に処理するリクエストを 1 件にする。メインとサブエージェントや複数の利用者からのリクエストは、
  順番待ちになる。
- `--threads`/`--threads-batch` は CPU のコア数に合わせて変える。
- `--model`/`--mmproj` のパスは、モデルファイルを置いた場所に合わせる。
- `--chat-template-kwargs` の JSON は、コマンドプロンプト（`.bat`）で書くときは全体を `"` で囲み、中の `"` を `\"` にする
  （例: `--chat-template-kwargs "{\"preserve_thinking\": true, \"reasoning_effort\": \"low\"}"`）。
- サンプリングや thinking の値を `config.ini` の `[llm]` 側やツールバーの「推論の深さ」で指定した場合は、
  リクエストごとにそちらが優先される（上の値は未指定の項目の既定値になる）。

**vLLM**

OpenAI 互換エンドポイントを `http://localhost:8000/v1` で公開する:

```bash
vllm serve /path/to/model --served-model-name local-model --host 127.0.0.1 --port 8000
```

- `--served-model-name` はモデル名。`config.ini` の `[llm] main_url` 内の `model` と揃える。
- thinking（`<think>`ブロック）モデルを使う場合は、`--reasoning-parser`
  （例: `deepseek_r1`）を起動時に指定する必要がある（vLLMはllama-serverと
  異なり `reasoning_format` をリクエストでは切り替えられない）。
- `dry_*`（DRYサンプラー）・`reasoning_format`・`reasoning_budget_message`は
  vLLMには送られない（`src/llm/dialect.py`が自動で除外する）。

接続先・モデル名は `config.ini`（または環境変数 `LLM_MAIN_URL` / `LLM_SUB_URL`）で切り替え可能。
どちらのサーバーも、接続先・拡張パラメータは起動後に設定ダッシュボード
（管理ツール）のUIから変更できる（「設定ダッシュボード（管理ツール）」節参照）。

> **⚠️ 商用利用時のモデルライセンス**
> llama.cpp・vLLM自体はいずれもMITベースのライセンスですが、**動かすモデルの
> ライセンスはモデルごとに異なります**（基盤コードには含まれません）。
> 商用利用時は必ず確認してください。
> - Qwen2.5 系 / Mistral 系 → Apache 2.0（商用可・推奨）
> - Llama 系 → Meta Llama Community License（商用可だが月間7億MAU条項など独自制約あり）
> - Gemma 系 → 独自の Gemma Terms of Use
> 迷ったら Apache 2.0 のモデル（Qwen2.5 等）を選ぶのが安全です。

### 3. 環境依存パスの最低限の設定

推論サーバー（llama-server/vLLM）を起動したら、環境依存で必ず実際の値に合わせる必要がある
パス設定を行う。設定ダッシュボード（管理ツール）を使う場合、
**LLM接続先（`[llm] main_url`/`sub_url`）はログイン後にUIから設定できる**ため、
起動前に `config.ini` を直接編集する必要はない。Python 環境は手順1の
`python_env.bat` で指定済みなので、ここで事前にテキストで用意しておく
必要があるのは次の2ファイルだけ。

**`.env`（管理ツールのログイン情報）**

| キー | 設定する値 |
|---|---|
| `ADMIN_USERS` | 管理ツールへログインするユーザー名/パスワードの組。`.env.example` をコピーして `.env` を作成し設定する（未設定だと管理ツールは起動を拒否する） |

**`admin.bat`（管理ツール自身の起動設定）**

| 変数 | 設定する値 |
|---|---|
| `ADMIN_HOST` / `ADMIN_PORT` | 管理ツール自身の待受ホスト・ポート（既定 `127.0.0.1:8001` 相当）。ポートが他と競合する場合のみ変更する |

ここまで設定すれば `admin.bat` を起動でき、ログイン後はダッシュボードの
「インスタンス」→ 対象インスタンスの「設定」→ `config.ini` タブから
`main_url`/`sub_url` を検索して設定・保存し、インスタンスを
再起動すれば反映される（詳細は「設定ダッシュボード（管理ツール）」節）。
`run_script`/`execute_python_code` だけ別の Python で動かしたい場合は、
同じ画面で `[scripts].python` を指定する（空欄なら `python_env.bat` の環境）。

**Claude Code・Qwen Code でこのプロジェクトを開発・テストする場合の実行環境（アプリの実行には不要）**

マシンごとのパスは `CLAUDE.md`・`QWEN.md`（公開リポジトリにコミットされる）には書かず、git 管理外の
`python_env.bat` だけに書く。スキルや動作確認のコマンドは `<PYTHON_DIR>\Scripts\python.exe` を使う。

| 変数（`python_env.bat`） | 設定する値 |
|---|---|
| `PYTHON_DIR` | 手順1と同じ。開発・テストでも同じ仮想環境を使う |
| `NODE_DIR` | `frontend/`（package.json あり）をビルド・テストするときだけ、Node.js のディレクトリ。空欄なら PATH に足さない（`public/build` は同梱済みなので通常は不要） |

**管理ツールを使わず、テキストエディタで直接設定する場合**

`config.ini` の `[llm] main_url`/`sub_url` を直接書き換えれば（Python 環境は
手順1の `python_env.bat` で指定済み）、管理ツールを介さず
`app.bat` で単体起動できる（各項目の意味は後述の「設定リファレンス
（config.ini）」参照）。

### 4. アプリ起動

```cmd
admin.bat
```

管理ツール（設定ダッシュボード）が起動し、`default` インスタンス
（Locohane本体）を自動起動する。詳細は「設定ダッシュボード
（管理ツール）」節を参照。

開発時にホットリロードしながら単体で動かしたい場合は次のいずれか。

```cmd
rem 方法A: 直接起動（python_env.bat の環境を読み込んでから）
cd C:\work\Locohane_Agent
call python_env.bat
python -m src.ui app.py -w

rem 方法B: app.bat（instances/default/instance.json のホスト・ポートに追従）
app.bat
```

ブラウザで開き、例えば「この Excel ファイルの中身を要約して」と送ると、
`read_skill`（excel-read の本文読込）→ `run_script`（`read_excel.py` 実行）が
**ステップとして可視化** され、結果がストリーミング表示される。

### 5. HTTPS で待ち受ける（任意）

LAN 上の他端末やスマホから使う場合など、通信を暗号化したいときは
`config.ini` の `[admin]` にサーバー証明書と秘密鍵（どちらも PEM 形式）の
パスを両方指定する（環境変数 `SSL_CERTFILE` / `SSL_KEYFILE` でも可）。

```ini
[admin]
ssl_certfile = ./certs/server.crt
ssl_keyfile = ./certs/server.key
```

- 管理ツール（uvicorn の `ssl_certfile`/`ssl_keyfile`）と、管理ツールから起動する
  本体インスタンス・`app.bat`（`python -m src.ui` の `--ssl-cert`/`--ssl-key`）が、
  同じ証明書で HTTPS 待ち受けになる（インスタンスごとの切り替えはできない）。
  URL は `https://<ホスト>:<ポート>` になり、HTTP では接続できなくなる。
- 片方だけの指定や、ファイルが見つからない場合は起動を拒否する
  （HTTP へ黙ってフォールバックしない）。判定は `src/config.py` の `resolve_ssl_files()`。
- 管理ツールのセッションクッキーには HTTPS 時に `Secure` 属性が付く。
- 変更後は `admin.bat`（または `app.bat`）を起動し直す。管理画面からの
  インスタンス再起動だけでは、管理ツール自身は HTTPS にならない。

証明書は、社内 CA があればそこで発行したものを使うのが望ましい。検証用に
自己署名証明書を作る場合の例（Git for Windows 同梱の openssl。接続に使う
ホスト名・IP アドレスを `subjectAltName` に含めること）:

```cmd
openssl req -x509 -newkey rsa:2048 -nodes -days 365 ^
  -keyout certs\server.key -out certs\server.crt -subj "/CN=locohane" ^
  -addext "subjectAltName=DNS:localhost,IP:127.0.0.1,IP:192.168.1.10"
```

自己署名証明書ではブラウザに警告が出るため、利用する端末に証明書を
信頼済みとして登録する（スマホの「ホーム画面に追加」等も、信頼されて
いない証明書では正しく動かないことがある）。秘密鍵はリポジトリへ
コミットしないこと（プロジェクト直下の `certs/` は `.gitignore` 対象）。

---

## 開発環境

本プロジェクトの開発・動作検証に実際に使用している環境の一例。

### コーディングAgentツール

| ツール | 内容 |
|--------|------|
| ClaudeCode | Claude Pro Plan |
| QwenCode | Strata（ローカル）+ Qwen4-35B-A3B-UD-IQ3_XXS |

### OS / ハードウェア

- OS: Windows 11
- CPU: Intel(R) Core(TM) Ultra 5 225（10コア / 10論理プロセッサ、ベース3.30GHz）
- メモリ: 96GB
- GPU: NVIDIA GeForce RTX 5060 Ti（専用GPUメモリ 16.0GB）

### llama-server 起動コマンド例

以前、上記の GPU で Qwen3.6-35B-A3B を `llama-server` で動かしていたときの引数。

```
  --model .\models\unsloth\Qwen3.6-35B-A3B-GGUF\Qwen3.6-35B-A3B-UD-Q4_K_M.gguf
  --mmproj .\models\unsloth\Qwen3.6-35B-A3B-GGUF\mmproj-F16.gguf
  --n-cpu-moe 25
  --n-gpu-layers 99
  --threads 10
  --threads-batch 10
  --threads-http 4
  --models-max 1
  --parallel 2
  --batch-size 4096
  --ubatch-size 2048
  --ctx-size 256000
  --n-predict 32000
  --temp 0.6
  --top-p 0.95
  --top-k 20
  --min-p 0.0
  --presence-penalty 0
  --repeat-penalty 1.0
  --cache-reuse 256
  --cache-ram -1
  --swa-full
  --cache-type-k q8_0
  --cache-type-v q8_0
  --flash-attn on
  --jinja
  --no-mmap
  --mlock
  --reasoning-format deepseek
  --reasoning-budget 8192
  --reasoning-budget-message "**Wait, I am overthinking this. I should answer now.**"
```

- `n-cpu-moe`/`n-gpu-layers` はGPUの専用メモリ容量（16GB）に収まるよう調整したMoEオフロード設定。
- `ctx-size`/`cache-type-k`/`cache-type-v` はコンテキスト長とKVキャッシュ量子化のバランスをとった値。

---

## 同梱スキル

| スキル | 配置場所 | 種別 | 内容 |
|--------|----------|------|------|
| `skill-creator` | `skills/` | スクリプト実行を伴う | 自分専用のドラフトスキル（SKILL.md だけの短い最初の版）の作成・既存スキルの改善案の作成・本文の書き込み・内容の検証を行うメタスキル。評価と育成はスキル研究室で行う。正式スキルは書き換えない（下記「ドラフトスキル（ユーザー別）と昇格」）。 |
| `pdf-tools` | `skills/` | スクリプト実行を伴う | PDFのテキスト抽出・ページ画像化（レイアウト/図表/スキャン内容の視覚把握）・PDF生成（日本語対応）。 |
| `docx-read` | `skills/` | スクリプト実行を伴う | docxの読込専用（段落・表・文書プロパティ・Track Changes有無・画像有無の取得）。 |
| `docx-create` | `skills/` | スクリプト実行を伴う | docxの新規生成（見出し/段落/箇条書き/表/画像/ページ設定/ヘッダーフッター等）。 |
| `docx-edit` | `skills/` | スクリプト実行を伴う | 既存docxの編集（検索置換、画像挿入・サイズ変更、Track Changes/変更履歴の付与・確定・却下を含む。画像トリミングは非対応）。 |
| `docx-render` | `skills/` | スクリプト実行を伴う | Word文書ページの画像化（レイアウト・表・画像配置・強調表現の視覚把握）。 |
| `excel-read` | `skills/` | スクリプト実行を伴う | xlsx/xls/xlsmの読込専用（シート一覧・セルデータ・画像有無）。 |
| `excel-edit` | `skills/` | コード実行を伴う | xlsx/xlsmの新規作成・編集。`execute_python_code` で openpyxl を直接書き、補助モジュール `xlkit`（見出し・罫線・縞模様・値の種類に合わせた配置・合計行・列幅・折り返し・グループ列の結合、グラフの作成と体裁、保存時のフォント名と行の高さ、バックアップと点検）を import する。画像追加・条件付き書式・データ検証も openpyxl で書く（画像トリミングは非対応）。 |
| `excel-recalc` | `skills/` | スクリプト実行を伴う | xlsx/xlsm/xlsの数式再計算・エラーセル検出。 |
| `excel-vba-read` | `skills/` | スクリプト実行を伴う | xlsm/xlsのVBAマクロコードの読み込み専用。 |
| `excel-vba-edit` | `skills/` | スクリプト実行を伴う | xlsmのVBAマクロコードの追加/上書き/削除・実行。 |
| `excel-render` | `skills/` | スクリプト実行を伴う | Excelシートの画像化（罫線・書式・グラフ・レイアウトの視覚把握）。 |
| `pptx-read` | `skills/` | スクリプト実行を伴う | pptxの読込専用（スライドのタイトル・本文・表・発表者ノートの抽出）。 |
| `pptx-create` | `skills/` | スクリプト実行を伴う | pptxの新規生成（16:9テンプレート方式）。 |
| `pptx-inspect` | `skills/` | スクリプト実行を伴う | 既存pptxテンプレートの構造読取専用（`pptx-edit`前の`shape_index`把握）。 |
| `pptx-edit` | `skills/` | スクリプト実行を伴う | 既存pptxテンプレートの部分編集（デザインを保った差し替え・複製・削除・並び替え・画像/グラフの新規追加・画像トリミング）。 |
| `pptx-render` | `skills/` | スクリプト実行を伴う | PowerPointスライドの画像化（レイアウト・図表・画像配置・強調表現の視覚把握）。 |
| `image-measure` | `skills/` | スクリプト実行を伴う | 画像（写真・スクリーンショットなど）や動画から寸法を割り出す。動画は、ぶれの少ないコマをカメラの動きに合わせて選び、画像にして使う。箱形・くさび形（3枚以上）、形を限定しない任意の点どうしの距離（3枚以上）、大きさの分かる物を基準にした平面上の長さ（1枚）。箱形の製品は、面の上の細かい部品（ロゴ・窓・くぼみなど）も測れ、面を真正面に直してmmの目盛りを重ねた画像も作れる。底の台座の段、くぼみのまわりの斜面、くぼみの深さ（概算）、側面から出ているプラグ・ケーブルの位置と大きさも調べる。測り終えてから実寸の幅が分かったときは、結果の拡大縮小だけで済む。物が小さすぎる・ぼけている画像は使わず、足りなければ撮り方を伝えてすぐ止まる。LLMには点の位置だけを何回か聞き、寸法は全画像に合うように計算で求める（会話と同じ `[llm]` の接続先を使う。画像を扱えるモデルが必要）。 |
| `cad-create` | `skills/` | スクリプト実行を伴う | 寸法のJSON（`image-measure` の結果、または手書き）からSTEP/STLを作成。画像で見えたプラグとケーブルも加えられる（`--with-cable`）。画像から測った寸法のときは、続けて `image-model-check` で画像と比べ、合否も返す（`--model-only` なら作るだけ）。画像に合わなかった測定・手で書き換えた測定・ほかの会話の画像の測定からは作らない。 |
| `mesh-create` | `skills/` | スクリプト実行を伴う | 写真（4枚以上）や動画から、形を限定しない物の色付きメッシュ（STL）を1コマンドで作る。LLMには物を囲む四角だけを聞き、カメラの位置・切り抜き・形は、CPUで動く画像用の小型モデル（Depth Anything 3 Base・SAM 2.1 small）と計算で求める。合わない写真は自動で外し、できたモデルを写真と比べて合否・重ねた画像・確かめていない所を返す。実寸は1か所分かれば合わせられ、後から変えることもできる。モデルは管理者が `python tools\download_vision_models.py` で1回だけ取得する（約310MB、`models/vision/`。場所は環境変数 `LOCOHANE_MESH_MODEL_DIR` で変えられる）。読み込みと質問は `image-measure` のスクリプトを使う。仕組みは `skills/mesh-create/README.md` |
| `image-model-check` | `skills/` | スクリプト実行を伴う | 3Dモデル（STEP/STL。作り方は問わない）を画像と同じ向き・色・光で描き、写真そのものの輪郭とのずれ（%）と、台座の段・くぼみの斜面の有無、プラグ・ケーブルの付いている面・位置・幅で合否を判定する。何を比べ、何を比べていないかも返す。写真とモデルを並べた画像も出す。カメラの位置は `image-measure`（`measure_box.py`）の結果を使う。 |
| `archive-tools` | `skills/` | スクリプト実行を伴う | ファイル・フォルダの圧縮（zip/tar/tar.gz/tar.bz2/tar.xz）、アーカイブの中身の一覧、解凍（左記に加え単体の .gz/.bz2/.xz）。日本語版Windowsで作った cp932 名の zip も文字化けせずに展開し、展開先の外へ書き出すエントリ（Zip Slip）は展開しない。7z/RAR・AES暗号化zipは非対応。 |
| `web-search` | `skills/` | スクリプト実行を伴う | Tavily APIによるWeb検索。スキル専用の`scripts/.env`にTAVILY_API_KEY設定時のみ動作（既定では通信なし）。 |

`.locohane/skills/` はユーザー独自スキルの置き場（`skills/` とマージ走査、同名は優先）で、現状は使い方を示す `README.md` のみを含む。
`.locohane/` は全インスタンス共通のため、組織・役割ごとに分けたいスキル・サブエージェントは、インスタンス専用の
`instances/<インスタンス名>/skills/`・`agents/`（`[skill_lab] instance_locohane_dir`、最優先で走査）に置く。
管理ツールのスキル研究室で昇格したものは、ここへ置かれる。

スキル開発の詳細な手順・規約は [`skills/SKILLS_README.md`](skills/SKILLS_README.md) を参照。

処理時間が `[scripts].timeout`（既定300秒）に近づく、または超えうるスクリプトを持つスキルは、
SKILL.md 側にその旨（実行に時間がかかりうる）を明記する（`run_script`/`run_script_background`
といったLocohane固有のツール名はSKILL.md本文には書かない。4-0節参照）。長時間化しうる
スクリプトかどうかを踏まえて `run_script` と `run_script_background` のどちらを使うかは、
LLM側の共通変換ルール（`system_prompt/system_prompt.md`・`system_prompt/subagent_common.md`
の「SKILL.md呼び出し例の変換ルール」節）が判断する。`run_script_background` は
（`[scripts].background_inline_wait_max_seconds` の安全上限に達しない限り）完了まで
自動的に待ち、`run_script` と同じ最終結果を直接返す（進捗は人間向けにチャットへ自動で
通知されるため、SKILL.md 側でポーリング手順を指示する必要は無い）。安全上限を超える
ごく長時間のスクリプトに限り `job_id` を含む案内が返るので、その場合のみ
`check_script_job`/`stop_script_job` の使い方をSKILL.md に明記すればよい。

### ドラフトスキル（ユーザー別）と昇格

利用者（スキル開発の専門家とは限らない）がチャットから skill-creator で作るスキルは、
正式スキルではなく**ドラフト**として `[skill_creator] draft_dir`（既定 `data/<インスタンス名>/skill_drafts/`）の
`<ユーザー名>/<スキル名>/` に置かれる。設計の要点:

- **ドラフトは小さく作り、評価で育てる**: チャット側の skill-creator は、SKILL.md だけの短い最初の版（目安30行程度）を書き、
  形式の検証（`validate_skill.py`）と読み直しで内容を確かめるところまでを行う。ローカルLLMでの評価ループは回さない。
  最初から詳しく書いたものを後から削るのは難しく、使われないスクリプトや長い注意書きが残りやすいため、
  繰り返し評価と「失敗したところだけ直す・必要になったらスクリプトを足す」育成はスキル研究室で行う。
  雛形（`scaffold_skill.py`）は `references/` を作らず、`scripts/` は `--with-script` 指定時だけ作る。
  新規ドラフトの本文が長い・スクリプトや references/ がある場合、`validate_skill.py` の `warnings` に出る（合否には使わない）。

- **本番への混入を構造的に防ぐ**: `draft_dir` は起動時のスキル走査対象（`skills_dir`・`agents_dir`・
  `project_locohane_dir`）と同一・包含関係にすると起動時にエラーになる（`src/config.py` の `_validate_skill_draft_dir`）。
  skill-creator が書き込めるのは、`skills/` 配下の skill-creator 本体の実行に限り、自分のドラフトフォルダだけ
  （`src/tools/_subprocess_env.py` の `_skill_creator_draft_roots`）。正式スキルを直したいときは
  `fork_skill.py` で改善案のドラフトを作り、元のハッシュを記録する。
- **作成者本人の会話でだけ使える**: ドラフトはセッションごとに、スキル名 `ユーザー名/スキル名` として
  システムプロンプトのスキル一覧と `read_skill` の選択肢に足される（`app.py` の `_apply_session_draft_skills`、
  `src/tools/session_tools.py`）。ドラフトを作成・削除・description 変更した次のメッセージから反映される
  （`app.py` の `on_message` が毎回ドラフトの状態を前回と比べ、変わっていればグラフを組み直す）。
  ユーザーの判定はログインユーザー名をフォルダ名にしたもの（`src/skill_drafts.py` の `draft_owner_name()`。
  会話ログと同じ置換に加え、小文字化・末尾のドット/空白の除去・`..` や予約デバイス名の回避を行う）で行うため、
  認証を無効にしている場合は全員が同じ `anonymous` のドラフトを共有する点に注意。
- **他ユーザーのドラフトの扱いは4段階**（`[skill_creator] other_users_drafts`）: `hidden`（既定。一覧に出ず、
  Read/Glob/Grep/execute_python_code 等からも読めない）／`listed`（一覧にだけ出る）／`readable`（読み取りまで）／
  `full`（実行・書き込み・評価まで）。判定は `src/skill_drafts.py` に集約し、`_safe_path`・`Read` 系のパス解決・
  Grep の再帰検索・Python 実行の書き込みガード（読み取り・一覧取得も禁止するルートと、作業ディレクトリが
  `draft_dir` を含んでいても書き込みを禁止するルート）の各所から呼ぶ。
- **ドラフトは承認なしで直接使える**: ドラフトのスクリプトと skill-creator 本体のスクリプトは、
  `[plan] plan_approval_exempt_scripts`・`[main_agent_tool_guard]` の設定に関係なく、計画承認なし・
  メインエージェントからの直接実行ができる（作成者は config.ini を編集できないため）。名前ではなく
  スクリプトの実体の場所で判定するため、同名スキルの偽装では免除されない。書き込み先は通常どおり作業ディレクトリに限られる。
  `[main_agent_tool_guard]` 有効時、メインエージェントへ渡す `run_script`/`run_script_background` は、
  `skill_name` を直接実行できるスキル（allow_entries 登録分・skill-creator・実行できるドラフト）の選択肢に
  制約した複製になる（呼べないスキルを試して拒否される往復を防ぐ）。
- **評価は本番の構成の上にドラフトを重ねて行う**: skill-creator の `run_isolated_eval.py` は
  `evals/run_all.py --cases-dir <ドラフト>/evals --skill-overlay <ドラフト>` を実行する。会社専用の
  `project_locohane_dir` を含む本番のスキル構成を残したまま、ドラフトだけを最優先で重ねる。
  重ねたスキルのスクリプトは、昇格時に登録されるのと同じく計画承認・`[main_agent_tool_guard]` を免除した設定で
  評価する（会話で試した挙動・評価した挙動・昇格後の挙動を揃える）。`--repeat N` でスキル安定化トライアウトになる。
- **修正が入ったら合格回数は0から**: トライアウトは開始時のドラフトとケースを一時フォルダに固定して全回を評価し、
  その内容のハッシュを `tryout.json` に残す（`evals/skill_tree.py`）。ドラフトを1か所でも直すと、`_draft_meta.json` の
  トライアウト記録は空になり、昇格時もハッシュが一致しないトライアウト結果は使えない。
- **正式化はスキル開発者が管理ツールのスキル研究室で行う**（下記「設定ダッシュボード」の「スキル研究室」）。
  開発者はドラフトを研究テーマに取り込み（取り込んだ時点の複製で作業するため、作成者は引き続き編集できる）、
  仕様とケースを整え、研究室の AI に不具合を自己修正させて、トライアウト（`[skill_lab] tryout_repeats` 回、既定10回。テーマごとに変えられる）に
  全回合格させる。人は確認・軽い手修正・承認／否認をする。承認すると、ドラフトを作ったインスタンス専用の置き場
  （`[skill_lab] instance_locohane_dir`、既定 `instances/<インスタンス名>/skills/`）へ昇格し、元のドラフトは
  `[skill_creator] archive_dir`（既定 `data/<インスタンス名>/skill_drafts_archive/`）へ `_workspace` ごと移る。
  差し戻すと、理由が作成者の skill-creator（`list_drafts.py` の `returned_reason`）に出る（研究室での修正をドラフトへ写すこともできる）。
- **昇格先はインスタンス専用の置き場だけ**: 同梱の `skills/`・`agents/` や、全インスタンス共通の `project_locohane_dir`
  （`.locohane/` 等）には置かない。組織別・役割別に分けたほかのインスタンスへ混ざるのを防ぐため。同梱・共有のスキルを
  改善したものも専用の置き場に同じ名前で置き、そのインスタンスでだけ置き換わる（元のファイルと他のインスタンスは変わらない）。
  スクリプトを持つスキルの免除設定（`[plan] plan_approval_exempt_scripts`・`[main_agent_tool_guard] allow_entries`）も、
  そのインスタンスの `config_overrides.json` にだけ登録する（管理ツールと同じ検証・バックアップ・変更履歴つき）。
  昇格したスキルと設定が効くのは再起動後。
- **ドラフトの削除**: 設定ダッシュボードのスキル研究室の「利用者のドラフト（このインスタンス）」の「削除」で消せる
  （`POST /api/instances/<name>/skill-lab/drafts/delete`）。消さずに `[skill_creator] archive_dir/<ユーザー>/<スキル名>_<日時>/` へ
  `_workspace` ごと移し、`_draft_meta.json` に `status: deleted` を残す（必要なら手で戻せる）。研究テーマに取り込み中のドラフトは、
  差し戻しの行き先が無くなるため消せない（先にテーマを削除する）。変更履歴には `skill_lab_draft_delete` で残る。
- **Claude Code の promote-skill も残している**: ドラフト1件をそのまま判定して昇格させたいときの経路。昇格先・アーカイブ・
  設定の登録は研究室と同じ規則（`promote_helper.py install` は `--instance` 専用の置き場にだけ置く）。記録はどちらも `evals/promotion_log.md`。

### 新しいスキルの追加方法

`skills/<name>/SKILL.md` を作るだけ（`<name>` はフォルダ名 = frontmatter の `name`）。
ビルトイン一式を汚したくない場合は `.locohane/skills/<name>/SKILL.md` に置いてもよい
（`skills/` とマージ走査され、同名スキルがあれば `.locohane/skills` 側が優先される）。
最小の SKILL.md:

```markdown
---
name: my-skill
description: 何をするスキルか、いつ使うかを具体的に書く。
---

# my-skill

ここに手順を書く。必要なら scripts/ references/ assets/ を追加する。
```

`scripts/` 配下のスクリプトを呼び出す例を本文に書く場合は、Locohane固有の
`run_script` JSON引数形式ではなく `python <script>.py <args...>` というコマンド
ライン形式で書く（詳細は [`skills/SKILLS_README.md`](skills/SKILLS_README.md) 4-0節参照）。
実際の`run_script`呼び出しへの変換はLLM側の共通指示が行う。

アプリを再起動すると起動時走査で自動的に発見される（動的リロードはしない）。

---

## MCPサーバー接続

Anthropic公式のModel Context Protocol（[仕様](https://modelcontextprotocol.io/specification)）に
準拠し、外部のMCPサーバー（stdioトランスポートのみ対応）をLLMのツールとして動的に
利用できる。実装は `src/mcp_client.py`（公式Python SDK、PyPI: `mcp` を直接使用）。

- **設定ファイル**: プロジェクト直下 `.locohane/settings.json`（このマシンのパスを含むため git 管理外。
  無ければ `.locohane/settings.json.example` をコピーして作る。ファイルが無い場合は MCP 接続をしないだけで起動は続く）。
  Claude Code / Qwen Code の `mcpServers` 設定形式を参考にしている。
  ```jsonc
  {
    "mcpServers": {
      "my-server": {
        "command": "npx",
        "args": ["-y", "@some/mcp-server"],
        "env": { "API_KEY": "${MY_SERVER_API_KEY}" },
        "cwd": null,
        "disabled": false
      }
    },
    "mcp": {
      "enabled": true,
      "connectTimeoutSeconds": 15,
      "callTimeoutSeconds": 60
    }
  }
  ```
  トップレベルの `"mcp"` ブロックは `config.ini` の `[mcp]` セクション（既定値）を
  上書きする任意項目。`env` の値に `${ENV_VAR_NAME}` と書くと、接続時に
  `os.environ` から展開される。**`.locohane/settings.json` は git 管理外だが、バックアップや共有で
  人の目に触れることがあるため、APIキー等の機密情報を直接書かず、必ずこの `${ENV_VAR_NAME}` 形式で参照すること。**
  未解決の環境変数がある場合、そのサーバーのみ接続をスキップする（警告ログ）。
- **接続方式**: アプリ起動時（`@cl.on_app_startup`）に `mcpServers` の全件へ自動
  接続する。画面から都度追加する機能は提供しない。
- **使う AI（`scope`）**: サーバーごとに `"scope"` でツールを持たせる AI を選べる。省略または `"main"` ならメインの AI
  （とサブエージェント）のツール、`"cad_viewer"` なら 3D ビューアの右のパネルの AI だけのツールになり、メインの AI には見せない
  （CAD とつなぐ MCP サーバー等、ビューアの操作と一緒に使うもの向け。`src/tools/registry.py` の `get_cad_viewer_mcp_tools`）。
  ビューアの AI は Read 等と同じく 1 周に 1 回呼んで結果を次の周回で見る。それ以外の値のサーバーは「設定不正」でスキップする。
  モニター画面の「MCPサーバー接続」の「使う AI」列に出る。
- **ツール名の命名規則**: 衝突を避けるため `mcp__<サーバー名>__<ツール名>`
  （64文字以内に正規化）としてLLMに公開する。
- **エラー時の挙動**: 個別サーバーへの接続失敗・タイムアウトはそのサーバーのみ
  警告ログを出してスキップし、アプリ全体の起動は継続する。ツール呼び出し自体の
  失敗も例外を送出せず `"Error: ..."` 形式の文字列として返す。
- **接続状況の確認**: 設定ダッシュボードのインスタンスの「モニター」画面の「MCPサーバー接続」に、
  サーバーごとの状態（接続済み／接続中／接続失敗／切断／スキップ）・ツール数（カーソルを合わせると名前）・
  接続日時・呼び出し回数と失敗回数・最後の呼び出し・エラーの内容が出る。インスタンス一覧のカードには、
  サーバーが設定されているときだけ「MCP 接続 接続済み数 / 全体」のタイルが出て、接続失敗・切断・
  設定不正・環境変数未設定のサーバーがあれば名前を出して枠を警告色にする（`disabled: true` のものは数えない）。
  状態は本体が `src/mcp_client.py` の `get_mcp_status()` で集め、`runtime_status.json` に書き出したものを
  管理ツールが読む（本体と管理ツールは直接通信しない）。
- **既知の限界**: 接続後にサーバープロセスがクラッシュした場合の自動再接続は
  行わない（次のツール呼び出しで接続切れを検知すると、上の画面で「切断」になる。直すにはインスタンスを再起動する）。
  応答はテキストブロックのみ抽出する（画像等のリソースは未対応）。
- **`[main_agent_tool_guard]`との関係**: MCP動的ツールは名前が実行時にしか
  分からず`allow_entries`へ事前登録できないため、既定の`mode=all`のままだと
  メインエージェントから一切呼び出せない。事前登録なしで常に許可したい場合は
  `mode=tools_skills_only`を使う（詳細は`config.ini`内コメント参照）。

**MCPサーバー接続は、実装のみで動作テストしていないのでまともに動くか保証できません**

### 逆方向：Locohaneのスキルを配布する側（サーバー）

上記は Locohane が外部 MCP サーバーのツールを**使う側**（クライアント）の話。
逆に、Locohane の `skills/` に溜めた SKILL.md 群を Claude Code / Claude Desktop
等の外部 MCP クライアントから発見・取得・**実行**できるよう配布する側（サーバー）
の実装は `mcp_server/` パッケージにあり、こちらは動作確認済み。設定ファイルは
プロジェクト直下 `.mcp.json`（`command`/`args` にこのマシンのフルパスが書かれる
ため git 管理外。`.mcp.json.example` をコピーして `mcp_server.bat` のパスを直す）。詳細な仕組み・クライアント接続手順は
[`mcp_server/MCP_README.md`](mcp_server/MCP_README.md) を参照。

---

## 永続メモリー（スレッドをまたぐ記憶）

ClaudeCode のメモリー機能相当。会話（スレッド）が変わっても引き継ぎたい事実を、
`data/memory/`（`config.ini` の `[paths] memory_dir` で変更可）配下に
YAML frontmatter 付き Markdown ファイルとして保存する。ロジックは `src/memory.py`
に集約し、`src/tools/memory_tools.py` の6ツール（`create_memory`/`update_memory`/`delete_memory`/
`read_memory`/`search_memory`/`list_memories`）が薄いラッパーとして公開する。

- **5種類の type**: `user`（ユーザーの役割・選好）／`feedback`（訂正・確認済みの
  アプローチ）／`project`（進行中の作業の背景）／`reference`（外部リソースの所在）／
  `glossary`（専門用語辞書。社内の専門用語・略語・社内名称を知ったときに、1語1メモリーで意味・使われる場面・出典を残す。
  既定は `shared` で、`[memory] glossary_visibility` で変えられる。保存は専用の `save_glossary_term` だけで行う。下の「用語集」参照）。
  それぞれ `<name>.md` として1ファイル保存される（置き場所は次の「ユーザー別のメモリー」）。
  `name` はファイル名になるため ASCII のスラッグ（英数字・`-`・`_`、64文字まで）に限る。日本語は `description` に書く
  （ツールの docstring とエラー文に例を載せている。日本語の名前で呼ばれてもエラー文で気付き、次の呼び出しで直る）。
  説明・本文は会話の表示言語で書かせる（`src/i18n.py` の `response_language_directive`。プロンプトが英語のため、
  指示しないと英語と日本語が混ざる）。言語が混ざった既存のメモリーは、設定ダッシュボードの「AIで翻訳」で揃えられる。
- **ユーザー別のメモリー**: 新しく保存するメモリーは、会話のログインユーザーのものとして
  `data/memory/users/<ユーザー>/<type>/<name>.md` に置かれる（`<ユーザー>` はスキルのドラフトと同じ規則で
  整えたフォルダ名。`[auth] enabled = false` なら全員 `anonymous`）。ユーザー別になる前からある
  `data/memory/<type>/<name>.md` は**共通**のメモリーとして残り、全ユーザーが検索・読み取り・更新できる。
  `name` は所有者ごとに一意（自分と共通・他のユーザーで同じ名前があってもよい）。
- **公開範囲（`visibility`）**: ユーザーのメモリーは frontmatter に `private`（本人だけ）か `shared`（全ユーザーが
  検索・読み取りできる。書き換え・削除は本人だけ）を持つ。決め方は `config.ini` の `[memory]` で変えられる
  （設定ダッシュボードの「メモリー」グループ。インスタンスごと）。社内のローカル運用が前提のため、既定は
  「本人・家族のことだけ個人用、ほかは共有」。
  - **LLM は選ばない**: `create_memory`/`update_memory`/`save_glossary_term` に `visibility` の引数は無い。
    LLM が保存・更新するたびに、下の種類ごとの公開範囲と目印で決める（更新でも今の値を引き継がない。LLM が
    `private` で保存したメモリーも、次の更新から設定どおりになる）。ただし設定ダッシュボードで人が個人用にした
    メモリーは frontmatter に `visibility_pinned: true` が付き、LLM が更新しても個人用のまま（一覧に「個人用（固定）」と出る。
    人が共有にすると印が外れる）。個人用のメモリーには `visibility_pinned` を必ず書き、記録の無い個人用（印の仕組みより
    前に保存されたもの）は、人が選んだか区別できないため固定とみなす。ダッシュボードの編集画面は、公開範囲を変えたとき
    だけ送る（内容を直しただけでは固定の印を付け外ししない）。用語のまとめでは、個人用の用語と他の人から見える用語を1件にまとめない。システムプロンプトの Memory System 節
    （`{{memory_visibility}}` を `src/memory.py` の `render_visibility_block` が組み立てる）では、どの種類が
    個人用・共有かを伝え、振り分け基準（`shared_criteria` / `private_criteria`）を「どの種類で保存するか」の基準として
    渡す（個人用にしたい内容は `private` の種類＝既定 `user` で保存させる。`private` の種類が無ければ「保存しないもの」
    として伝える）。基準は言語を問わず、改行して複数の条件を書ける。設定画面の「AIで清書」で、下書きを
    LLM にダッシュボードの表示言語の箇条書きへ整えさせられる（`admin/memories.py` の `polish-criteria`。「AIに相談」と
    同じく「管理者設定」の「回答に使う LLM」の接続先を使い、保存はしない）。
  - **種類ごとの公開範囲**（`<type>_visibility`）: `private` の種類は常に `private`（既定は `user` だけ）、
    `shared` の種類は `shared`（下の目印に当たれば `private`）。
  - **強制的に private にする目印**（`force_private_checks`）: 有効にした目印が説明・本文・元ファイルのパスにあれば、
    種類の設定に関係なく `private` で保存する。`email`（メールアドレス）・`phone`（電話番号）・`card_id`（カード／ID 番号）・
    `credential`（パスワード・口座番号・マイナンバー等の語）・`confidential_label`（社外秘等の表示）・
    `personal_path`（`C:\Users\<名前>\` の個人フォルダのパス）から選ぶ（`src/memory.py` の `_SENSITIVE_PATTERNS`）。
    既定は `card_id` と `credential` だけ。
  - **目印を見ない種類**（`force_private_exempt_types`、既定 `glossary`）: ここに書いた種類は目印を見ず、公開範囲は
    `<type>_visibility` だけで決まる。用語集は社内用語の定義なので「パスワード」「API Key」等の語や番号の例が普通に
    出てくる。以前は目印で用語が `private` に倒れ、`glossary_visibility = shared` にしても個人用になり、設定ダッシュボードで
    共有に直しても戻されていた。
  - **設定ダッシュボードで人が選ぶ**: 「メモリー」画面の編集・まとめて変更では、人が選んだ公開範囲を使う（`private` の
    種類・目印に当たるものは共有を選んでも `private`。保存後のメッセージに理由が出る）。AI がそのメモリーを次に更新すると、
    公開範囲は設定どおりに戻る。
  - 規則は `load_config()` が `memory_dir` ごとに登録し（`memory.set_policy`）、ツール・索引・設定ダッシュボードの
    編集が同じ規則を使う。変更はインスタンスの再起動後に効く（設定ダッシュボードの編集には保存直後から効く）。
    保存済みのメモリーの `visibility` は書き換えないが、`private` にした
    種類・有効にした目印に当たる `shared` のメモリーは、他のユーザーには見せなくなる。
  - `visibility` が無い・壊れているユーザーのメモリーも `private` とみなす。ログ（`create_memory: ... visibility=...`）には
    実際に保存した値が出る。
- **検索と優先順位**: `search_memory`/`list_memories`/索引は、自分のメモリー → 共通 → 他のユーザーの `shared` の
  メモリーの順に並べる（`(mine, ...)`・`(common)`・`(user: <ユーザー>)` を付ける）。他のユーザーの `private` の
  メモリーは LLM に一切渡さない（LLM の判断に任せず、`src/memory.py` の `is_visible_to` で機械的に除く）。
  `shared` でも、今の内容に個人情報・機密の目印があれば他のユーザーには見せない（保存後に手で書き換えられた場合の
  備え）。`read_memory(name)` は同じ名前なら自分のものを読み、他のユーザーのものには食い違ったときの従い方を添える
  （ランクを使っていなければ「自分のものに従う」、使っていれば下の「ユーザーのランク」の規則）。`update_memory`/`delete_memory` は自分のもの（無ければ共通のもの）だけが対象で、
  他のユーザーのものは拒否する（ランクが上でも他のユーザーのメモリーは書き換えられない）。
- **ユーザーのランク**（`[memory] user_ranks`・`default_rank`）: 組織で使うときに、上司のメモリーを部下のものより
  優先させるための数字（0以上の整数。大きいほど上位）。設定ダッシュボードの「ユーザー」画面のランクの列でも設定でき、
  `[memory] user_ranks` に `{"ユーザー名": ランク}` として保存される（パスワードと違い機密ではないため、プロジェクト
  直下 `.env` から継承中のユーザーにも設定できる）。再起動は要らず、本体が送信のたびに `config_overrides.json` の
  更新日時を確かめ、変わっていればランクだけを読み直す（`src/live_settings.py`。一覧の並び・`read_memory` の注記は次の送信から、
  システムプロンプトの説明は次に始めた会話から効く）。ランクを1人でも設定すると、
  一覧・索引は所有者のランクが高い順に並び（同じランクの中は上の 自分 → 共通 → 他のユーザー の順）、各行に
  `rank N` が付く。共通のメモリーと、`user_ranks` に無いユーザーのランクは `default_rank`（既定1）。
  内容が食い違うメモリーは、所有者のランクが高い方に従う（同じなら自分のもの）よう、システムプロンプトと
  `read_memory` の注記（相手と自分のランクを示す）で LLM に指示する。`user_ranks` が空なら従来どおり自分の
  メモリーを優先し、ランクは表示しない。
- **作成者・更新者の記録**: メモリーの frontmatter に、作ったユーザー（`author`）と、`update_memory` で最後に本文を
  書き換えたユーザー（`updated_by`）を残す（共通のメモリーをだれが直したか分かるように）。`read_memory` は、
  所有者と違う作成者・更新者がいれば `Author:`・`Last updated by:` として表示する。`author` の無い既存の
  ユーザーのメモリーは所有者が作ったものとみなす。
- **ファイルを直接開かせない**: 他のユーザーのメモリーフォルダ（`data/memory/users/<他のユーザー>/`）は、
  `Read`/`Grep`/`Glob`/`execute_python_code` 等からも読めない（`src/skill_drafts.py` の `access_error`・
  `unreadable_dirs` 等。他のユーザーのドラフトスキルを隠す仕組みと同じ）。
- **索引 `MEMORY.md`**: 共通の分は `data/memory/MEMORY.md`、ユーザーの分は `data/memory/users/<ユーザー>/MEMORY.md`。
  create/update/delete のたびに全再構築される（差分更新はしない設計）。索引はシステムプロンプトには載せない
  （以前は `{{memory}}` に一覧を差し込んでいたが、件数が増えるとプロンプトが膨らみ、会話を開く・最初の応答が遅くなっていた）。
- **会話の始めの自動検索**（`[memory] recall_enabled`、既定 true）: 会話の最初の発言を受けたとき、ハーネスがその本文で
  関係しそうなメモリーを探し（`src/memory.py` の `relevant_memories`。ASCII の語と日本語等の文字 bigram の重なりを、珍しさ（IDF）で
  重み付けして数える。名前・説明は本文の2倍。ひらがなだけの bigram と英語の機能語は手がかりにしない）、結果を発言の直後に入れる
  （`src/memory_recall.py`）。LLM が検索を怠っても、覚えている訂正・やり方が必ず目に入る。同じ会話の2通目以降・作業中の追加指示・
  スレッドを開き直して続けたとき（チェックポイントに履歴がある会話）は入れない（最初の結果が会話に残っているため。毎回入れると
  関係の無いメモリーが会話に積み上がっていた）。入れ方は `recall_mode` で選ぶ。
  - `explore`（既定）: 検索の候補（説明だけ）と依頼文を explore サブエージェントへ強制的に委譲し（`dispatch_agent` ツールをそのまま呼ぶ。
    進捗表示・同時実行数の制限も通常の委譲と同じ）、explore が `read_memory` で読んで依頼に当てはまるものの要点だけを返す。
    会話へは「`dispatch_agent(explore)` を呼んで結果が返った」形で入れる（tool_call の task は短い説明だけで、候補の一覧は会話に残さない）。
    候補が1件も無ければ委譲しない（LLM を余分に動かさない）。委譲に失敗したら何も入れずに続ける。委譲のぶん最初の応答が遅くなる。
  - `direct`: 「`search_memory` を呼んで結果が返った」形（AIMessage の tool_call ＋ ToolMessage）で検索結果をそのまま入れる
    （チャット欄には「メモリー検索」のステップが出る）。本文の先頭の抜粋は `recall_excerpt_chars`
    （既定300文字。「システムプロンプトに表示」のメモリーは本文が既に載っているので抜粋を付けない）。

  件数は `recall_max_results`（既定8。0で自動検索をしない。explore では候補の数）。自動検索のメッセージはモデルの
  応答ではないため、トークン上限の判定・思考レベルの切り替え・ツール呼び出しのループ検知では数えない。
  評価（`evals/run_case.py`）も同じ関数で入れ、トランスクリプトでは `HarnessMemoryRecall` として区別する（`tool_called_*` で数えない）。`search_memory` は空白区切りの語をすべて含むものを返し（全角・半角は無視）、
  完全に当たらなければ似た語のメモリーを「近いもの」として返す。
- **タスクの終わりの記録の見直し**（`[memory] review_enabled`、既定 true）: ツールを使ったタスク（メインのツール呼び出しが
  `review_min_tool_calls` 回以上。自動検索は数えない）が最終回答で終わり、そのターンの間にメモリーが1件も保存・更新されていなければ
  （サブエージェントの保存も含め、このターンの処理が書いたかで判定。`src/memory.py` の `start_write_tracking`。管理画面の操作や
  他の会話の書き込みは数えない）、ハーネスが記録係を動かす
  （`src/memory_review.py`。システムプロンプトは `system_prompt/memory_review.md`）。記録係はメモリー系のツール（`search_memory`/
  `read_memory`/`create_memory`/`update_memory`/`save_glossary_term`）だけを持つ小さなループで、ターンの記録（依頼・追加指示・
  ツール呼び出しと結果の要約・最終回答）と関係しそうな既存のメモリーを見て、残すべきものだけを保存・更新する（重複は作らず更新）。
  `[llm] sub_url` の接続先を使い、`review_max_iterations`（既定4）回・`review_timeout_seconds`（既定300秒）まで。ターンの後始末（最終回答の表示・
  会話ログ・スナップショット・圧縮）が終わった後に別のタスクで動き（ターンを「生成中」のまま待たせない。停止ボタンでは止まらない）、チャット欄に「📝 メモリーに記録しました: …」等の system_message が出る。記録係のやり取りは会話の履歴に足さない。
  失敗してもターンの結果には影響しない。トークンは会話累計と月別の利用量に足す。
- **システムプロンプトに表示するメモリー**: 設定ダッシュボードの「メモリー」で選んだメモリー（frontmatter の `in_system_prompt: true`）
  だけは、本文がシステムプロンプトの `{{memory}}` に毎回載り、AI が常に従う（`src/memory.py` の `render_system_prompt_memories`。
  見えるユーザーの会話だけ。合計 `[memory] system_prompt_max_chars`（既定6000文字）を超えた分は名前だけ挙げて `read_memory` させる）。
  AI の更新・種類の変更・コピーでも印は残る。会話の開始（グラフの組み立て）ごとに組み立てるため、変更は次の会話から。
  どれに印があるかは下のカタログから引く（手でファイルを書き換えて `in_system_prompt: true` を足しても、次の会話から載る）。
- **メモリーのカタログ**（`src/memory.py` の `_Catalog`）: 全メモリーの読み込み結果を本体のプロセスに持ち、使うたびにフォルダを
  走査して更新日時・サイズの変わったファイルだけを読み直す（手での書き換え・削除もすぐ反映される）。読み込み結果は
  `data/memory/users/_catalog/catalog.pickle` にも保存し、再起動後はそれを使う（無い・壊れているときは全件を読み直して作る）。
  本体の起動直後に裏で読み込んでおく。数万件でも快適に使うためのもので、手元の 3 万件で、再起動後の全メモリーの読み込みが約 0.4 秒
  （カタログ無しで全件を読むと約 10 秒）、使うたびのフォルダの確かめが約 0.1 秒、自動検索 1 回が約 0.3 秒（再起動後の最初の 1 回は
  検索の下ごしらえで約 1.3 秒。起動直後に裏で済ませる）、チャットを開くときのシステムプロンプトの組み立てが約 0.1 秒。
- **元ファイル付きのメモリー（`source_files`）**: ファイルから読んだ値・表の行・ページ付きの要点を
  記録するときは、`create_memory`/`update_memory` の `source_files` に元ファイル（絶対パスまたは `@N`）を
  渡す。ツールがその時点の sha256 とサイズを frontmatter の `sources` に記録する（最大10ファイル、
  本文は4000文字まで）。`read_memory` は本文の後ろに「[Source files]」として元ファイルごとの照合結果
  （`unchanged`／`CHANGED`／`MISSING`）を付ける。サイズが違えば変わったとみなし、同じなら sha256 を
  計算して比べる（更新日時は見ない）。全部 `unchanged` なら、LLM は元ファイルを開き直さずに内容を使い、
  そのファイルを出典として答える。ナレッジで一度調べた値を、次から explore に委譲せずに答えるための仕組み。
  `update_memory` で `source_files` を省くと記録済みの `sources` をそのまま残し、`[]` を渡すと外す。
  ハッシュが保証するのは「元ファイルが記録した時点から変わっていない」ことだけで、記録した内容の
  読み取りが正しいことは保証しない（間違って記録した内容は、ファイルが変わるまで信用され続ける。
  気づいたら該当のメモリーファイルを直すか消す）。
- `dispatch_agent` のサブエージェントは、種別ごとに絞ったメモリー系ツールを持つ（`verifier` は読み取り系だけ、
  `explore`・`worker` は6つすべてと `save_glossary_term`。`agents/*.md` の `tools:`）。サブエージェントも会話のユーザーとして動く。
- **設定ダッシュボードでの編集**: インスタンス詳細の「メモリー」サブタブで、全ユーザー・共通のメモリーを公開範囲に関係なく
  一覧・閲覧・作成・編集（説明・種類・本文・公開範囲）・削除できる（`admin/memories.py`。書き換えは `src/memory.py` の
  `edit_memory` で、`created` と `sources` は残し、索引も再構築する。公開範囲の規則は上と同じで、そのインスタンスの
  `[memory]` の設定を使う）。所有者・種類・文字（名前・説明・本文）で絞り込め、見出しを押すと並べ替えられる。一覧には本文の先頭
  120文字も出す。件数が多くても扱えるよう、1ページの表示件数（50/100/200/500、既定100）を選んでページ送りする。
  編集・新規作成・コピー・ドラフトスキル作成の入力欄はポップアップで開く（Esc で閉じる）。
  一覧のチェックボックスで選んだメモリーをまとめて削除できる（1件でも見つからなければ何も削除しない。
  選択はページ・並べ替えをまたいで残り、「絞り込み結果をすべて選択」で全ページ分を選べる。絞り込みを変えると選択は外れる）。
  件数に上限は無い（`src/memory.py` の `delete_memories` が索引 MEMORY.md の作り直しを所有者ごとに最後の1回にまとめる。
  以前は1件ごとに作り直していたため数百件で固まった）。変更履歴にはまとめて1件で残す。
  種類の絞り込みを選ぶと「この種類のメモリーをすべて削除」で、その種類のメモリーを全件消せる（所有者の絞り込みは効き、
  名前・説明・本文の絞り込みは効かない。`POST /api/instances/<name>/memories/delete-by-type`）。
  「選択したメモリーの種類・公開範囲・システムプロンプトへの表示を変更」で、選んだメモリーの種類・公開範囲・「システムプロンプトに表示」を
  まとめて変えられる（説明・本文はそのまま。公開範囲は共通のメモリーには効かず、`private` の種類・目印に当たるものは個人用のまま理由を表示。
  `POST /api/instances/<name>/memories/change` の `type`・`visibility`・`in_system_prompt`）。「システムプロンプトに表示」のメモリーは
  一覧の名前の横に「📌システムプロンプト」と出る。
  同じく選んだメモリー（最大20件）から**ドラフトスキルを作成**できる（「選択したメモリーからドラフトスキルを作成」。
  `admin/memories.py` の `draft-skill`）。LLM（下の「AIで翻訳」と同じ接続先）がメモリーの内容を1つの SKILL.md に
  まとめ、作成先ユーザーのドラフト置き場 `[skill_creator] draft_dir/<ユーザー>/<スキル名>/` へ skill-creator の
  `scaffold_skill.py` と同じ構成（`evals/`・`_draft_meta.json`。元のメモリーは `source_memories` に記録）で保存する。
  作成先ユーザーは既定 `anonymous` で、ログインユーザー・既存のドラフト／メモリーの所有者から選べる。スキル名は
  空欄なら LLM が決める（正式スキル・既存のドラフトと同じ名前は拒否）。ドラフトはそのユーザーの次のメッセージから
  会話で使え、正式化はほかのドラフトと同じくスキル研究室で行う。他のユーザーの個人用のメモリーを選ぶと、その内容が
  作成先ユーザーのドラフトに入る（作成後に件名を表示する）。変更履歴には `memory_draft_skill` で残る。
  同じく選んだメモリーを**別のインスタンスへコピー**できる（「選択したメモリーを別のインスタンスへコピー」。
  `admin/memories.py` の `copy`、書き込みは `src/memory.py` の `copy_memory`）。コピー先の所有者は「コピー元と同じ」・
  「共通」・「指定したユーザー」から選ぶ。説明・種類・本文・元ファイルの指紋（`sources`）・作成者は引き継ぎ、公開範囲は
  コピー先インスタンスの `[memory]` の規則で決め直す。個人用のメモリー（他のユーザーから見えないもの）は、同じ所有者へ
  しかコピーしない（共通や別のユーザーへは移さない）。コピー先に同名のメモリー（種類は問わない）があるものは置き換えずに
  飛ばす（置き換えたいときは先にコピー先で削除する）。コピー元に無いもの・個人用を別の所有者へ移そうとしたもの・
  書き込めなかったものは理由を付けて失敗として報告し、残りのコピーは続ける。コピー元は変わらない。
  コピー先の変更履歴に `memory_copy`（`source_instance` 付き）で残り、
  コピー先は再起動しなくても次の会話から使える。
- **別のインスタンスのメモリーを参照**（`src/memory_reference.py`）: テスト用のインスタンスで、別のインスタンス（本番等）のメモリーを使って試し、
  テストでの保存は残さないための設定。設定ダッシュボードの「メモリー」の「別のインスタンスのメモリーを参照（テスト用）」で参照元を選ぶ
  （設定は `${common_data_dir}/memory_reference.json`。すぐ効き、再起動はいらない）。
  - 会話スレッドごとに、そのスレッドで最初にメモリーを使った時点の参照元の内容を固定した写しを使う（あとから参照元が変わっても、
    そのスレッドの写しは変わらない。新しいスレッドは新しい内容から始まる）。写しは `${common_data_dir}/memory_sandbox/<スレッドID>/` に置く。
    ファイルを丸ごと写すのではなく、参照元のメモリーの一覧（`users/_catalog/snapshot.pickle`）だけを保存し、そのスレッドで保存・更新した
    メモリーだけをファイルとして書く（消したものは `tombstones.json` で隠す）。3万件でも写しを作るのは 1 秒前後。
  - そのスレッドでの保存・更新・削除（AI の `create_memory` 等・記録係の見直し）は写しにだけ入り、参照元とこのインスタンス自身の
    `memory_dir` は変わらない。あとから同じスレッドを開いて続けると、そのスレッドの写しを引き続き使う。
  - 写しはスレッドを削除すると一緒に消える。参照中はスレッドの保持期間（`[thread_store] retention_days`）を 1 日に固定するので、
    1 日より前のスレッドと写しは自動で消える（参照をやめると元の保持期間に戻る）。参照元を変える・参照をやめると、今ある写しはすべて消す。
    「スレッドの写しをすべて削除」ボタンでも消せる。
  - 公開範囲・ランクの規則はこのインスタンスのもの。参照元と写しの置き場は、AI の Read・Grep 等からは読めない（他のユーザーの個人用を含むため）。
  - 設定ダッシュボードの一覧・編集は、このインスタンス自身のメモリー（参照中の会話では使わない）。
  編集画面の「AIで翻訳」は、説明と本文をダッシュボードの表示言語（日本語 / English）へ LLM に訳させて入力欄へ
  入れるだけで、保存はしない（確かめてから「保存」を押す）。LLM は「AIに相談」と同じく「管理者設定」の「回答に使う LLM」
  （空なら対象インスタンス自身）の `[llm]` 接続先を使う。編集・削除の前の内容は
  `instances/<インスタンス名>/backups/memory/<所有者（共通は _common）>/<メモリー名>/` に `[admin] backup_keep` 世代まで残り、
  変更履歴に `memory_create`／`memory_update`／`memory_delete` として記録される。変更は次の会話から反映される
  （稼働中でも再起動は要らない）。

- **用語集（`save_glossary_term`）**: 辞書ファイル（xlsx/csv 等）を「学習して」と頼むと、LLM が `create_memory` で
  `reference` に1件でまとめ、用語の意味を書かずにファイルを指すだけの記録にしていたため、用語は専用ツールで保存させる
  （`src/tools/glossary_tools.py`、ロジックは `src/glossary.py`。`create_memory`/`update_memory` に `glossary` を渡すとエラーで誘導する）。
  - 1語1ファイル。名前は用語から自動で作る（ASCII だけの用語は `glossary-<用語>`、日本語の用語はハッシュ）。
  - 本文は決まった見出し（`**Term:**`・`**Aliases:**`・`**Translations:**`・`**Meaning:**`・`**Usage:**`・`**Related terms:**`・`**Sources:**`）。
    説明（索引に載る一行）は「用語 (別名): 意味の先頭」。別名・関連用語・出典は1行1件の箇条書き（カンマを含む別名が
    読み戻しで割れないため。以前のカンマ区切りの本文も読める）。
  - 他の言語の訳語（`translations`。例 `{"English": ["order backlog"], "German": ["Auftragsbestand"]}`）は、
    `**Translations:**` の下に1言語1行で「`- English: order backlog / backlog`」と書く（以前は別名に混ざり、
    何語か分からない単語の羅列になった）。言語名は「英語」「en」等を英語の名前（English）にそろえ
    （`src/glossary.py` の `_LANGUAGE_NAMES`。無い言語は渡された名前のまま）、登録し直すと言語ごとに足す。
    訳語として書いた語は別名から外す。同じ用語かは用語・別名で判定し、訳語どうしが同じなだけの用語はまとめない
    （辞書では別の用語が同じ訳語を持つことがよくあるため。結果で「同じ訳語の別の用語」として知らせる）。
    登録する用語・別名が既存の用語の訳語と一致し、それが1件だけならその用語へまとめる。
    訳語の区切りは前後に空白のある「 / 」（と「／」「;」「；」）だけ（`I/O`・`TCP/IP` は1語のまま）。
  - 意味（`meaning`）は必須。パス・`@N`・ファイル名・「参照」等の言い回しを除くとほとんど何も残らない（ファイルを指すだけの）
    書き方は拒否する。ファイル名は拡張子の前の ASCII の並び（日本語のファイル名なら区切りまで、最大12文字）だけを除く
    （ファイル名の前に書いた定義まで消さないため）。出典（`sources`）も1つ以上要る（ファイルとシート・行・ページ、
    ナレッジの文書、「ユーザーの説明（日付）」）。
    出典のうち実在するファイル（絶対パス・`@N`）は `source_files` と同じく sha256 を記録する。パスに空白・括弧があっても、
    区切り（空白・括弧・カンマ）の位置ごとに長い方から試し、実在するファイルになった所までをパスとする。
    用語を更新するとき、記録済みの元ファイルの指紋は記録した時のまま残し（変わった・無くなったファイルが「変わっていない」
    扱いにならないため）、今回渡したファイルだけ取り直す。
  - 同じ意味の用語はまとめる: 用語・別名（NFKC・大文字小文字・空白を無視して比べる）が登録済みの用語（自分・共通）と
    一致すれば、新しく作らずにその用語を更新し、渡した用語は別名に足す（自分の用語があればそれを、無ければ共通の用語を更新する）。
    一致した登録が複数あれば、まとめ先と同じ所有者のものだけを1件にまとめて残りは消す（自分の用語に共通の用語を取り込んで
    消すと、他の全員から見えなくなるため。共通の用語はそのまま残し、結果で知らせる）。個人用の重複をまとめたら、
    まとめた用語も個人用にする。`visibility` を渡せば、既にある自分の用語にも反映する。他のユーザーの用語は書き換えず、結果で知らせる。
  - 関連用語（`related_terms`）は互いの本文に載せる: 相手が登録済みなら、相手の `Related terms` にもこの用語を足す。
    ただし個人用の用語は、自分の個人用の用語にだけ書き込む（個人用の用語の名前を、他の人から見える用語に載せないため）。
    未登録・書き込まなかった関連用語は結果で知らせる。
  - 同じ用語を何度登録し直しても本文が上限（元ファイル付きは4000文字）を超えないよう、出典は新しい10件、関連用語は30件、
    `Notes` は1000文字まで残し、それでも超えれば `Notes` → 古い出典の順に切り詰める。
  - サブエージェントは1応答内のツール呼び出しを並列に実行するため、登録はメモリーのルートごとのロックで1件ずつ行う
    （同じ名前を同時に選んで上書きする・重複の削除が重なるのを防ぐ。同じプロセスの中だけ）。
  - 用語もターンの始めの自動検索の対象になる（依頼文に出てくる用語が当たる）。当たらなかった用語は
    `search_memory(query, memory_type="glossary")` で探させる。
  - 保存後、ナレッジ（ベクターDB）でその用語が出てくる箇所を最大3件（前後160文字）返し、意味・使われ方が違えば
    同じ用語で呼び直して直させる。登録の前にも、`explore` にナレッジでの使われ方を調べさせるようシステムプロンプトで指示する。
  - 見出しの無い（このツールより前の）用語メモリーは、説明の先頭を用語とみなして一致を判定し、更新時に見出し付きへ
    書き直す（元の本文は `Notes` に残す）。

保存・削除の判断基準（何を保存すべきで何を保存すべきでないか）は
`system_prompt/system_prompt.md` の「Memory System」セクションに記載している。

### スレッド共有ノート（thread notes）との違い

上記の永続メモリーはスレッドをまたぐ長期記憶用だが、これとは別に
**同一スレッド内に閉じた一時的な共有メモ**として `write_thread_note`/
`list_thread_notes`/`read_thread_note` の3ツールがある（主エージェント・
サブエージェント（`dispatch_agent`の全 agent_type）の両方が読み書き可能）。

- 保存先は `data/memory/` ではなく、作業ディレクトリ配下の
  `_tmp_<name>/_thread_notes.md`（`execute_python_code`/`run_script`の
  中間生成物と同じ一時領域。`write_scratch_note` が使う
  `_scratch_notes_<run_id>.md` の隣に置かれる）。
- 用途は「委譲先サブエージェントの調査結果を、最終回答を肥大化させずに
  他のエージェント（委譲元や以降の別のサブエージェント）へ引き継ぐ」こと。
  永続メモリーのように次回以降のスレッドへは引き継がれない。
- スレッド共有ノートは自動索引化されず、システムプロンプトにも差し込まれない
  （`list_thread_notes`で都度トピック一覧・文字数を確認してから読む設計。
  詳細は `system_prompt/subagent_common.md`・`system_prompt/system_prompt.md`
  参照）。
- ライフサイクルは `_tmp_<name>` 全体と同じで、`[default_workdir]`の
  `retention_days`/`cleanup_interval_hours`（本ドキュメント「設定リファレンス」
  参照）による自動削除の対象、または手動削除も可能。
- コンテキスト圧縮（要約）が発生すると、要約LLMが書き出し済みのトピックを
  要約に残すとは限らないため、`src/context_compaction.py` の `maybe_compact`
  がトピック一覧（`list_thread_notes`相当）を要約結果とは無関係に機械的に
  再注入する。これにより圧縮後もモデルはthread noteの存在・トピック名を
  見失わない（承認済み実行計画の再注入と同じ仕組み）。

---

## ベクターDB（文書の意味検索）

規程・手順書・仕様書等の社内文書をインスタンス単位で取り込み、LLM が意味の近い箇所を検索して回答に使えるようにする機能
（RAG）。既定では無効（`[vector_db] enabled = false`）。ロジックは `src/vector_db/` に集約し、LLM 向けには
`src/tools/vector_db_tools.py` の3ツール（`list_document_collections`/`search_documents`/`search_document_paths`、読み取り専用）を公開する。
文書の取り込みは利用者ではなく管理者が設定ダッシュボードから行う。
メインエージェントのシステムプロンプト（`system_prompt.md` の「Knowledge」節）には、会話のグラフを組み立てるたび
（新しい会話・再開時。`app.py` の `_rebuild_graph`）にコレクションの名前・説明・文書数の一覧を `{{document_collections}}` へ差し込み、
事実・数値・文書の内容を探すときは作業フォルダやWeb検索より先にナレッジを検索するよう指示している
（無効・未取り込みのときは「(none: ...)」が入る）。既定の `[main_agent_tool_guard] allow_entries` では、検索結果で
メインエージェントの会話履歴が膨らまないよう `search_documents`/`search_document_paths` をメインエージェントに渡さず
（`list_document_collections` だけを渡す）、検索は `dispatch_agent(agent_type="explore")` に任せるよう指示している
（explore・worker・verifier は3ツールとも持つ）。モデルがそれでも渡していないツールを本文に `<tool_call>` の書式で書いた場合は、
`src/llm/undeclared_tool_call.py` が tool_call に組み直し、ガードの「メインエージェントは呼べない。dispatch_agent へ委譲」の
エラーを返して委譲へ切り替えさせる（推論サーバーは渡していないツールの呼び出しを tool_calls にせず本文のまま返すため、
そのままでは `<tool_call>…` が最終回答として画面に出てターンが終わる）。
ナレッジは必要なファイルを素早く見つけるための索引であって、出典ではない。検索結果（チャンクの抜粋）でファイル・ページを
見つけたら元のファイルを開いて値を確かめ、回答の出典には元のファイル（フルパス・ページ等）を書くよう指示している。
検索結果にはコレクション名を載せない（載せるとモデルが「出典: <コレクション名>」と書き写すため）。

- **コレクション**: 取り込み元フォルダ1つに対応する文書群。インスタンス内の全ユーザーが検索できる。名前は半角英数字・`_`・`-`
  （48文字以内）で、日本語の説明は「説明」欄に書く（`list_document_collections` で LLM にも見せる）。
  定義（自動取り込みの時刻・曜日を含む）と取り込み済みファイルの記録（サイズ・更新日時・SHA-256・チャンク数）は、保存先によらず
  `[vector_db] dir`（既定 `data/<インスタンス名>/vector_db/`）の `catalog.sqlite` に置く（`src/vector_db/catalog.py`）。
- **保存先**（`[vector_db] backend`）: `sqlite_vec`（既定。同じフォルダの `vectors.sqlite` に sqlite-vec の `vec0` 仮想テーブルで
  保存、サーバー不要、`src/vector_db/sqlite_vec_store.py`）か `qdrant`（Qdrant サーバー、`src/vector_db/qdrant_store.py`）。
  対応できるチャンク件数の目安（インスタンス内の合計、1024 次元の bge-m3 の場合）は、sqlite-vec が **〜10万件で快適・
  〜30万件が実用の上限**（索引を持たず検索のたびに全件と比べるため、30万件で検索1回が1秒前後）、Qdrant が
  `qdrant_preset = none` で **〜100万件**、`1m`〜`10m` で **100万〜1000万件**（「Qdrant を使う」参照）。チャンクは
  `chunk_size = 800` なら文字の詰まった A4 1ページあたり 1〜2件で、`image_input = true` のページ画像は1ページ1件が、ファイルパス（`search_document_paths` 用）は1ファイル1件が別に加わる。
  どちらもコサイン類似度で比べる。本文のチャンクは保存先によらず、同じフォルダの `keywords/<コレクション名>.sqlite`（SQLite FTS5。コレクションごとに1ファイルで、
  検索・書き込みがほかのコレクションの大きさに左右されない）にもキーワード検索用に入れる（`src/vector_db/keyword_index.py`）。
  0.4.8 以前の全コレクションで1ファイルの `keywords.sqlite` は読まないため、更新後は各コレクションを「再構築」する（再構築後は `keywords.sqlite` を手で消してよい）。
- **取り込み**（`src/vector_db/ingest.py`）: 対応形式は `.pdf`（ページ単位）・`.docx`・`.xlsx`/`.xlsm`（シート単位）・`.pptx`
  （スライド単位、ノート含む）・`.md`/`.txt`/`.csv`（`[vector_db] include_extensions` で絞れる。Office の一時ファイル `~$*` は除く）。
  アプリ専用の拡張子でも中身がテキストの形式（`.step`・`.igs`・AutoForm の材料ファイル `.mat` 等）は、`[vector_db] text_extensions` に書くと
  `.txt` と同じくテキストとして取り込める（`include_extensions` にも書く。中身がバイナリ（NUL を含む）ならファイルパスだけを登録する）。
  Office ファイルは本文の段落・セル・図形の文字に加えて、次のものも本文として取り出す（`src/vector_db/extract.py`）:
  - `.docx`: テキストボックス・ヘッダー/フッター・脚注/文末脚注・コメント（本文の後ろに `[Text box]`・`[Header]` 等の見出しを付けて並べる）。
    本文は段落と表を文書の順に読み、コンテンツコントロールの中の文字・変更履歴で挿入した文字も含める（削除した文字は含めない）。
  - `.xlsx`/`.xlsm`: 図形（テキストボックス・オートシェイプ・グループ内の図形）の文字・グラフのタイトル（セルを参照するタイトルはセルの値）・
    コメント（スレッド形式のコメントと、従来形式の「メモ」の両方）。
    図形はアンカー（左上が乗っているセル）の行、コメントは付いているセルの行の後ろに `[Shape C5] …`・`[Comment B3] …` の形で差し込み、
    近くのセルと同じチャンクに入るようにする（セルではなく位置で置いた図形・位置の読めない図形はシートの末尾）。グラフシートは
    グラフのタイトルを1シートの区切りとして取り込む。古い形式のフォームのボタン（VML）は読まない。
    表の中に縦に並ぶ数値のセル（同じ列の真上か真下も数値のもの。月別の数量・金額等）は、検索の手がかりにならずチャンクを増やすだけのため
    取り込まない。見出し・品名などの文字、見出しが No・ID・番号・品番・コード等の列の数値、1行だけの「項目名＋値」、日付・時刻は取り込む。
  - `.csv`: 行・列に分けて読み、`.xlsx` と同じく表の中に縦に並ぶ数値のセルを除いて、1行ずつセルをタブでつないだ本文にする
    （CSV として読めないファイルはテキストのまま取り込む）。
  - `.pptx`: グループ化した図形の中の文字（入れ子のグループも）・グラフのタイトル。
  本文を `chunk_size` 文字以内のチャンクに分け（段落・改行の切れ目を優先し、隣と `chunk_overlap` 文字重ねる）、
  チャンクごとの埋め込みを保存する。2回目以降は**差分だけ**を処理する（サイズ・更新日時が同じファイルは読み直さず、
  内容が同じなら埋め込み直さない。フォルダから消えたファイルのチャンクは削除する）。読めないファイル（壊れている・パスワード付き等）・
  `max_file_mb` を超えるファイルは失敗一覧に載せて続行する（`max_file_mb` は llama-server ではなく Locohane 側の上限で、超えたファイルがあるとナレッジ画面に「`max_file_mb` を大きくして取り込み直す」案内を出す。失敗したファイルは次の取り込みでやり直す）。
  中身を埋め込めないファイル（本文の無い画像だけの PDF 等と、`image_input = false` の画像ファイル `.png`・`.jpg`・`.heic` 等）は、
  失敗にせず**ファイルパスだけを登録**し（中身は読まない・埋め込まない）、`search_document_paths` でファイル名・フォルダ名から
  探せるようにする（ナレッジ画面の結果に件数を出す。チャンクは0件として記録し、`image_input` を切り替えると取り込み直す）。
  `[vector_db] image_input = true` なら PDF・Office ファイルは本文に加えてページ画像も埋め込み、画像ファイルも画像として埋め込む
  （「ページを画像として取り込む（image_input）」参照）。
  取り込み元のフォルダの中のシンボリックリンク・ジャンクションのフォルダもたどるが、取り込み元の中・取り込み元を含むフォルダ・
  既にたどったリンクと同じ実体を指すものはたどらない（ループ・同じファイルの重複を避けるため）。
- **埋め込みモデルの固定**: コレクションには作成時の埋め込みモデル名と次元を記録する。`embedding_url` のモデルを変えると
  ベクターを比べられなくなるため、そのコレクションは検索対象から外れ（理由を LLM に返す）、取り込みも「再構築」
  （全ベクターを消して取り込み直す）を求めるエラーになる。取り込みに使った `document_prefix` も同じく記録し、設定と違えば
  同じ扱いにする（記録の無い旧版のコレクションは確かめない）。
- **検索**（`search_documents`、`src/vector_db/search.py`）: `collection` 省略時は全コレクションを横断する。次の検索を
  コレクションごとに別々に行い、点数ではなく順位で統合して上位 `top_k` 件返す（Reciprocal Rank Fusion。各一覧での順位 r に
  `重み / (60 + r)` を足した合計の高い順。重みは `rrf_weight_text`・`rrf_weight_keyword`・`rrf_weight_image`、0 で無効）。
  - **本文の埋め込み**: 意味の近いチャンク（類似度 `min_score` 以上）。
  - **本文のキーワード**: 検索語の語句を含むチャンクを BM25 の高い順に。埋め込みが苦手な型番・品番・数値の完全一致を拾う。
    日本語は単語に分けずに、漢字・かな等の連続を2文字ずつ（バイグラム）に区切って索引にし（ひらがなだけの2文字は助詞・
    語尾として除く）、英数字は語ごとに小文字で、全角・半角は NFKC でそろえる。
  - **ページ画像**: `image_input = true` のとき（「ページを画像として取り込む（image_input）」参照）。

  各一覧は `top_k` の4倍の候補を取る。結果は**同じファイル・同じ位置（ページ・シート・スライド。`.md`/`.txt`/`.csv` は
  ファイル全体）ごとに1件にまとめる**。1つの一覧の中では同じ位置のチャンクは最上位の1つだけを数えるため、1ページに
  大量のチャンクがあっても点数はチャンク数で増えず、複数の検索（本文・キーワード・画像）で一致した位置が上に来る。
  埋め込み・索引はチャンク（`chunk_size`）単位のままで、抜粋には最も一致したチャンクを使い、同じ位置で他に一致した
  チャンクは数だけ添える。各結果にはどの検索で一致したか（`matched: text/keyword` 等）を載せ、出典のファイルパスをパスメモリー（`@N`）付きで添えるため、原文は
  `@N` を `Read`（メインエージェントは `explore` への委譲）に渡して確認できる。結果全体は `max_result_chars` 文字で切り詰める。
  結果が小さく抑えられるため、メインエージェント自身も直接呼べる（`[main_agent_tool_guard] allow_entries` に登録済み）。
  サブエージェントは `explore`・`worker`・`verifier` が持つ。
- **ファイル名・フォルダ名での検索**（`search_document_paths`、`src/vector_db/search.py` の `search_paths()`）: 写真・図面・
  スキャン画像のように中身から内容を読み取れないファイルでも、ファイル名やフォルダ名に内容が書かれていることが多いため、
  取り込みでは各ファイルの**取り込み元フォルダからの相対パス**（例: `製品A/外観写真/溶接部_NG例.jpg`。取り込み元より上は
  全ファイル共通で手がかりにならないため含めない）を1ファイル1件で埋め込み（`document_prefix` を付け、本文のチャンクと同じ
  リクエストの末尾で送る）、別のコレクション `<コレクション名>.path` に入れる。同じ相対パスはキーワード索引
  （`keywords/<コレクション名>.sqlite` の、本文とは別の表。本文のキーワード検索には混ざらない）にも入れる
  （拡張子は `pdf`・`jpg` 等が同じ形式の全ファイルに一致してしまうため索引の語に含めない。結果の相対パスは拡張子付き）。
  検索ではパスの埋め込み（類似度 `path_min_score` 以上）とパスのキーワード（BM25。型番・品番・日付等の完全一致を拾う。
  語の区切り方は本文のキーワード検索と同じ）を別々に探し、`search_documents` と同じ式で順位を統合して（重みは埋め込みが 1.0、
  キーワードが `rrf_weight_path_keyword`。0 でキーワードを使わない）上位 `top_k` 件を、どちらで一致したか
  （`matched: meaning/keyword` 等）・出典のパス（`@N`）・相対パスを添えて返す（`search_documents` の結果には混ぜない）。パスが変わる（ファイル・フォルダの名前の変更・移動）と別のファイルとして
  取り込み直されるため、パスのベクターも追従する。取り込みの対象は対応形式のファイルで、本文の無い PDF・`image_input = false` の
  画像ファイルもパスだけは入る（読めずに失敗一覧に載ったファイルは入らない）。本文のチャンクが無くてもファイルがあれば
  検索の対象にする（画像ファイルだけのコレクションでも探せる。`search_documents` はそのコレクションを「本文のある文書がありません」として外す）。この機能の導入前に取り込んだコレクションは、次の「取り込み（差分）」で内容を埋め込み直さずに
  パスだけを埋め込む（取り込み済みファイルの記録 `path_indexed` で判定。キーワード索引に無いパスも同じ取り込みで補う）。

### 内蔵の埋め込み（CPU）

外部の埋め込みサーバーを起動しなくても、`[vector_db] embedding_url` を空（`[]`、既定）にしておけば、Locohane のプロセスの中で
ONNX の埋め込みモデルを CPU で動かす（`src/vector_db/local_embeddings.py`。onnxruntime + tokenizers で計算し、
`1_Pooling/config.json` に従って CLS / 平均でまとめて L2 正規化する。通信はしない）。モデルはリポジトリに含めないため、
最初に1回だけ取得する（`models/` は `.gitignore` 済み）:

```cmd
call python_env.bat
python tools\download_embedding_model.py
```

既定のモデルは [ibm-granite/granite-embedding-97m-multilingual-r2](https://huggingface.co/ibm-granite/granite-embedding-97m-multilingual-r2)
（Apache 2.0、97M パラメータ、384 次元、最大 32,768 トークン、日本語を含む多言語。fp32 の ONNX で約 400MB）を
`models/embedding/granite-embedding-97m-multilingual-r2/` に保存し、`local_embedding_model` の既定もこのフォルダを指す。
多言語の検索の評価（Multilingual MTEB Retrieval、18タスク）は 60.3 で、同じ大きさの `multilingual-e5-small`（50.9）より高い。
精度を優先するなら `--model 311m`（granite-embedding-311m-multilingual-r2、768 次元・約 1.2GB、65.2。CPU ではその分遅い）を取得し、
`local_embedding_model` をそのフォルダにする。そのほかの sentence-transformers 形式で `onnx/model.onnx` と `tokenizer.json` のあるモデルも
`--model <組織>/<モデル>` で取得して使える（ライセンスはフォルダの `README.md` で確かめる）。
完全オフラインの環境では、通信できる PC で取得したフォルダを同じ場所へコピーする。

- `embedding_url` を書くとそちらを使う（内蔵は使わない）。`enabled = true` で `embedding_url` も内蔵のモデルも無いと起動時にエラーになる。
- 埋め込みの接続先は `local://<フォルダ名>` の1件として扱い、コレクションにはフォルダ名を埋め込みモデル名として記録する
  （モデルを変えたらコレクションを「再構築」する）。接頭辞の `auto` もフォルダ名で判定する（granite は接頭辞なし）。
- テキストのみに対応する。`image_input = true` とは併用できない（起動時にエラー）。
- **計算する場所**（`local_embedding_device`）: `cpu`（既定）・`cuda`（NVIDIA）・`directml`（Windows の DirectX 12 の GPU。NVIDIA・AMD・Intel）・
  `auto`（cuda → directml → cpu の順に使えるもの）。GPU は onnxruntime の別のパッケージが要り、1つの環境に1つしか入れられない
  （`onnxruntime`・`onnxruntime-gpu`・`onnxruntime-directml` は同じ `onnxruntime` モジュールを入れる）:

  ```cmd
  :: cuda（約 2GB。CUDA・cuDNN の DLL も pip で入る）
  python -m pip uninstall -y onnxruntime onnxruntime-directml
  python -m pip install "onnxruntime-gpu[cuda,cudnn]==1.31.1"
  :: directml
  python -m pip uninstall -y onnxruntime onnxruntime-gpu
  python -m pip install onnxruntime-directml==1.24.4
  ```

  GPU 版を入れた後に `pip install -r requirements.txt` を実行すると CPU 版が上書きされるため、そのときは上の2行をもう一度実行する。
  `cuda`・`directml` を選んだのに使えない（パッケージが違う・ドライバーや CUDA の DLL を読めない）ときは、CPU に黙って切り替えずに
  エラーにする（CPU は1桁遅く、気付かないまま取り込みが長引くため。`auto` だけは CPU に切り替えてログに残す）。GPU が複数あるときは
  `local_embedding_device_id` で選ぶ。開発環境（Core Ultra 5 225・RTX 5060 Ti）での実測（fp32 の 97m、約 600〜700 トークンのチャンク）:

  | 計算する場所 | 速さ | ベクター |
  |---|---|---|
  | `cpu`（5スレッド＝既定 / 10スレッド） | 毎秒 約 9 件 / 約 11 件 | — |
  | `directml`（RTX 5060 Ti） | 毎秒 約 80〜90 件 | CPU と一致（コサイン 1.00000） |
  | `cuda`（RTX 5060 Ti） | 毎秒 約 130 件 | CPU と一致（コサイン 1.00000） |

- **CPU のスレッド数**（`local_embedding_threads`）: 0（既定）なら物理コア数の半分（切り上げ）。取り込みの準備（PDF・Office の読み取り）や
  チャットの応答と CPU を分け合うため。10 コアの実測で、半分で全コアの約 8 割の速さが出て、それ以上はほとんど伸びない。
- **並列数**: 1つのモデルで同時には1件ずつ計算する（同時に来たものは順番待ち）。`ingest_embed_requests` を増やしても速くならない。
  実測で、CUDA は同時に計算しても速くならず（1回で GPU を使い切る）、CPU は4本で約 17% しか速くならず、DirectML は同時に計算すると
  プロセスが落ちたため。1つずつなので、メモリーのピークも1回の計算の分で決まる（下のメモリーの上限がそのまま効く）。
- **メモリーの上限**（`local_embedding_ram_limit_mb`＝cpu の RAM、`local_embedding_vram_limit_mb`＝cuda・directml の VRAM。既定 4096、0 は上限なし。0 は、長い文が混ざると数十 GB 使うことがあるため勧めない）:
  1回の計算のメモリーは「モデルの重み ＋ 件数 × トークン数²」（ModernBERT の注意機構がトークン数の2乗で増える）でほぼ決まる。
  モデルの `config.json`（ヘッド数・幅）と重みの大きさから見積もり（`estimate_memory()`）、上限に収まるよう長すぎる文を切り詰め
  （1件で上限を超えない長さまで）、長さの近い文をまとめて上限に収まる件数ずつ計算する（`plan_batches()`。パディングも減る）。
  見積もりの係数は 97m で実測したピークより少し大きめにしてある。
  - CUDA は onnxruntime にも上限（`gpu_mem_limit`）を渡し、見積もりが外れても VRAM からあふれて共有メモリー（RAM）で数十倍遅く
    動き続けるのではなく、エラーで止める（実測で、16件 × 4096 トークンを上限なしで流すと VRAM 16GB からあふれ、RAM を 21GB 使って約 40 倍遅くなった）。
  - DirectML は確保した VRAM を入力の形（件数 × トークン数）ごとに持ち続ける（同じ形では増えず、違う長さが来るたびに積み上がる）ため、
    長さを 512 トークン単位にそろえ、上限の半分で計画する（その分、CUDA より1回の件数が少なく遅い）。
  - GPU で動かしても RAM は onnxruntime 等で 1〜2GB ほど使う。
  - 最悪の入力（8192 トークンを超える長文 16 件と、約 700 トークンのチャンク 64 件）での実測のピーク:

    | 計算する場所 | 上限 | 1件の上限トークン数 | ピーク |
    |---|---|---|---|
    | `cpu` | 2048 / 4096 MB | 約 3,000 / 約 4,900 | RAM 約 1,700〜1,900 / 3,500 MB（プロセス全体） |
    | `cuda` | 2048 / 4096 MB | 約 2,900 / 約 4,800 | VRAM 約 1,600 / 3,200 MB |
    | `directml` | 2048 / 4096 MB | 1,536 / 2,560 | VRAM 約 900 / 2,400 MB |

  チャットの推論サーバーと同じ GPU を使うときは、そちらが使う VRAM を残した値にする。
- 量子化版（`onnx/model_quint8_avx2.onnx`）は fp32 版とのコサインが 0.96 前後までずれ、同じ文でもバッチの組み方で結果が変わるため、
  既定では fp32 版（`onnx/model.onnx`）を使う（`onnx/model.onnx` が無いときだけほかの `*.onnx` を使う）。
- 料金がかからないため、「利用量・料金」の埋め込みトークンには数えない。

### 埋め込みサーバーの準備と設定

埋め込みはチャット用とは別の埋め込みモデルを llama-server で起動し、OpenAI 互換の `/v1/embeddings` で計算する
（`src/vector_db/embeddings.py`）。日本語を含む文書には多言語モデル（例: `bge-m3`・`multilingual-e5-large`）を使う。

```cmd
llama-server.exe -m D:\models\bge-m3-Q8_0.gguf --alias bge-m3 --embedding --pooling cls --port 12440 -c 8192 -b 8192 -ub 8192
```

- `--pooling` はモデルに合わせる（`bge-m3` は `cls`、`multilingual-e5` 系は `mean`）。`none` だとトークンごとのベクターが返り、
  取り込み時に「--pooling を none 以外にして起動してください」というエラーになる。
- 埋め込みは1チャンクを1回で処理するため、`-ub`（物理バッチ）を1チャンクのトークン数より大きくする。

`config.ini`（またはダッシュボードの config.ini タブ。「ベクターDB」プリセットで関係キーだけを表示できる）で有効にする:

```ini
[vector_db]
enabled = true
embedding_url = [{"base_url": "http://localhost:12440/v1", "api_key": "dummy-not-used", "model": "bge-m3", "provider": "llama_cpp"},]
```

`embedding_url` は `[llm] main_url` と同じ形式で、接続先ごとにベクターが変わらないよう、すべて同じ `model` にする必要があり、
`start`/`end` は指定できない。複数書いたときの選び方は `embedding_routing_strategy`（`[llm] main_routing_strategy` と同じ
`round_robin`（既定）・`random`・`priority_failover`）で決める。`round_robin`・`priority_failover` では、送る前に接続先の空きを確かめ、
埋まっていれば次の接続先へ回す（`provider = "llama_cpp"` は GET /slots の空きスロット数（このプロセスから送信中の分を差し引く）、
`provider = "vllm"` は GET /metrics の `vllm:num_requests_waiting` が 0 かで判断し、その他の provider・確かめられない場合は空きとみなす）。
全接続先が埋まっていれば、取り込みは空きが出るまで待ち（「停止」で止められる。待ち始めた順に空きを使い、このプロセスの送信が返ったらすぐ、
それ以外は `[llm] round_robin_busy_poll_interval_seconds` 秒（埋め込みは1回が短いため最大0.5秒）ごとに確かめ直す）、
検索は待たずに並び順の先頭へ送る。確かめのタイムアウトは `[llm] round_robin_slots_probe_timeout_seconds`。どの戦略でも、接続できない・
HTTP 200 以外が返ったときは同じリクエストを次の接続先へ送り直し、`priority_failover` ではエラーが返った接続先を60秒間後回しにする。
すべての接続先でエラーになったら `embedding_retry_interval_seconds`（既定10）秒待って全接続先を試し直し、これを
取り込みでは `embedding_max_retries`（既定3）回まで繰り返す。`embedding_max_retries = 0` なら成功するまで無制限に繰り返す
（埋め込みサーバーの再起動を待つ用途。ナレッジ画面の「停止」で止められ、待っていたファイルは記録せずに次回の取り込みへ回す）。
検索（`search_documents` の検索語の埋め込み）は止める手段が無いため、別の `search_embedding_max_retries`（既定2）回までとし、
こちらの `0` は「試し直さない」（無制限は指定できない）。408・429 以外の 4xx（入力・設定の誤りで待っても直らない）しか返らなかったときは
試し直さずにエラーにする（`src/vector_db/embeddings.py` の `_embed_batch()`）。

一部の埋め込みモデルは、検索語と文書の先頭に決まった目印（接頭辞）を付けないと精度が落ちる。`query_prefix`・`document_prefix` が
既定の `auto` なら `model` の名前から自動で決める（`src/config.py` の `auto_embedding_prefixes()`）。実際に付ける値はナレッジ画面に出る。

| `model` の名前 | 検索語（`query_prefix`） | 文書（`document_prefix`） |
| --- | --- | --- |
| `multilingual-e5` 系（`e5` を含む） | `query: ` | `passage: ` |
| `multilingual-e5-*-instruct` | `Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery: ` | なし |
| `ruri-v3` 系 | `検索クエリ: ` | `検索文書: ` |
| `ruri`（v1・v2）系 | `クエリ: ` | `文章: ` |
| `nomic-embed` 系 | `search_query: ` | `search_document: ` |
| Nemotron の埋め込み系（`nemotron` と `embed` を含む） | `query: ` | `passage: ` |
| それ以外（`bge-m3` 等） | なし | なし |

表に無いモデル、または `model` に別名を付けていて自動判定が当たらない場合は、値を直接書く（空欄なら付けない。
末尾の空白を残すにはダブルクォートで囲む。例: `query_prefix = "query: "`）。`document_prefix` が変わると、既存の
コレクションは検索対象から外れて「再構築」を求める（`query_prefix` だけなら再構築は要らない）。

ベクター同士の近さの測り方（距離関数）は `distance` で選ぶ（`Cosine` 既定 / `Euclid` / `Manhattan` / `Dot`）。
sqlite-vec では `Euclid` が vec0 の `l2`、`Manhattan` が `l1` に当たり、`Dot` は対応していない（`Qdrant` のみ）。
`Euclid`・`Manhattan` は値が小さいほど近いため、検索結果の類似度を `1 / (1 + 距離)` に換算してから
`min_score`・`image_min_score`・`path_min_score` と比べる（`Cosine` とは値の出方が違うので下限を調整する）。
**距離関数はコレクションを作るときに決まるため、変えた後は既存のコレクションをすべて「再構築」する**
（再構築前の差分取り込みは「距離関数が違います」のエラーになり、検索は作ったときの距離関数のまま行う）。

### ページを画像として取り込む（image_input）

`[vector_db] image_input = true` にすると、`[vector_db] image_input_extensions` の形式（既定 `.pdf`。
`.docx`・`.pptx`・`.xlsx`/`.xlsm` も選べる）は本文のチャンクに加えて1ページずつの画像も埋め込む（`src/vector_db/render.py`）。
本文は型番・数値等の細かい語句に、画像は図・表・写真・スキャンした PDF のように文字を取り出せない内容に強いため、
両方を持たせて補い合う。`image_input_extensions` に含めない Office ファイル（既定 `.docx`・`.pptx`・`.xlsx`/`.xlsm`）は、
本文のチャンクに加えてファイルの中の画像（写真・図）を1枚ずつ埋め込む（`embedded_images`。下の「Office ファイルの中の画像」）。
`.md`/`.txt`/`.csv` は従来どおり本文だけを埋め込む。

Office を既定でページ画像にしないのは、取り込みで一番時間がかかるため。Office で PDF に書き出すので1ファイル数秒かかり
（Excel は実測で1シート0.2〜1秒）、Office を並列に増やしても3つ程度で頭打ちになる（Office の PDF 書き出しが
並列に伸びないため。子プロセス（`ingest_processes`）に分けても変わらない）。Windows と Microsoft Office も要る。
Office ファイルは本文・図形の文字・グラフのタイトル・コメントを文字として取り出せ、文字で探せない写真・図は
中の画像として埋め込めるため、ページ画像が無くても探せる（大きい Excel のシートは1ページに縮めると文字が潰れ、
ページ画像はもともと役に立ちにくい）。
画像ファイル（`.png`・`.jpg`/`.jpeg`・`.gif`・`.bmp`・`.webp`・`.tif`/`.tiff`・`.heic`/`.heif`）も画像として埋め込む
（`image_input = false` のときは中身を読まず、ファイルパスだけを登録する）。

- **画像化の方法**: render 系スキル（`docx-render`・`pptx-render`・`excel-render`）と同じく、Office ファイルは OLE（COM）で
  Word / PowerPoint / Excel をヘッドレス起動して PDF に書き出し、PDF のページを pypdfium2 で `image_dpi`（既定100）の
  PNG にする。Excel は表示中のシートごとに横1×縦1ページのフィット印刷で書き出し（印刷設定の変更は保存しない。
  非表示シート・空のシートは除く）、PowerPoint の非表示スライドは含めない。Office ファイルの画像化には Windows と
  Microsoft Office が必要で、使えない環境ではそのファイルが失敗一覧に載る。
  A0 の図面・横長のページ・Excel の大きいシートを1ページに収めたもの等、`image_dpi` で画像にすると長辺が A4 を
  `image_dpi` で画像化したときの長辺（100 DPI なら 1169px）を超えるページは、画像ファイルと同じくその長辺まで縮小する
  （縮めないと1辺が数万 px になり、埋め込みサーバー（llama-server）が画像を展開できずにエラーを返すため）。
  取り込み元のファイルのマクロ（`.xlsm` の `Workbook_Open` 等）は実行しない（`AutomationSecurity` を
  `msoAutomationSecurityForceDisable` にし、Excel はイベントも止める）。パスワード付きのファイルはダミーのパスワードを渡して
  入力画面で止めずに失敗一覧へ載せる（PowerPoint はそれでも止まることがある）。見えない確認画面（パスワード入力・
  「前回開いた時に重大なエラーが発生しました」等）で止まったときに備え、PDF への書き出しが `office_timeout_seconds`
  （既定180秒）を過ぎたらその Office のプロセスを終了し、そのファイルを失敗一覧に載せる（PowerPoint は PC で1プロセスのため、
  同時に変換していた他のファイルは新しく起動し直して1回やり直す）。
- **画像ファイル**: Pillow（HEIC/HEIF は pillow-heif）で開き、EXIF の回転を反映して PNG にそろえる（透過部分は白で埋める）。
  長辺は A4 の文書を `image_dpi` で画像化したときの長辺（100 DPI なら 1169px）まで縮小し、それより小さい画像は拡大しない。
  1枚が1チャンクで出典の位置は `画像`。複数ページの TIFF はページごとに分けて `p.N`、アニメーション GIF は先頭のコマだけを使う。
- **Office ファイルの中の画像**（`embedded_images = true`、既定）: Office を起動せず、ファイル（ZIP）の中の画像のパーツ
  （`word/media/image1.png` 等）を直接読み、画像ファイルと同じく PNG にそろえて1枚を1チャンクで埋め込む（`src/vector_db/embedded_images.py`）。
  Word は本文（表・テキストボックスの中も）、PowerPoint はスライド（図形の塗りつぶし・背景の画像も）、Excel はシートに置いた
  画像だけを読み、スライドマスター・レイアウト・ヘッダーの画像（ロゴ等）は読まない。幅か高さが `embedded_image_min_px`
  （既定 128px）より小さい画像（アイコン・箇条書きの記号等）と、同じ中身の画像の2枚目以降は埋め込まない。外部のファイルへの
  リンクの画像と、Pillow で開けない形式（SVG 等。SVG には PNG の代替が入っているのでそちらを読む）は飛ばす。
  出典の位置は PowerPoint が `Slide N image (ppt/media/image2.png)`、Excel が `Sheet: 名前 C5 image (xl/media/image1.png)`
  （画像の左上が乗っているセル）、Word が `image (word/media/image1.png)`。結果の本文抜粋には、画像の代替テキスト（`[Image] …`）と
  周りの文字（PowerPoint はそのスライドの文字、Word は画像のある段落とその前後の文字のある段落）を入れる。中身を確かめるときは、
  Office ファイルが ZIP なのでそのパーツを取り出して `analyze_image` で見るか、render 系スキルでそのスライド・シートを画像にする。
- **画像の代替テキスト**: `image_input` に関係なく、Word は画像の位置に `[Image: 代替テキスト]`、PowerPoint は `[Image] 代替テキスト`、
  Excel は置かれたセルの行に `[Image C5] 代替テキスト` として本文に入れる（代替テキストの無い画像は何も入れない）。
- **チャンク**: 本文は `image_input = false` のときと同じチャンクにする。ページ画像は1ページ（Excel は1シート）が1チャンクで、
  出典の位置は PDF・Word が `p.N`、PowerPoint が `スライドN`、Excel が `シート: 名前`。ページ画像の結果の本文抜粋には、
  PDF のテキスト層から取ったそのページの文字（`chunk_size` 文字まで）を使う。
- **保存先**: 本文と画像は類似度の出方が違う（検索語はテキストのため、画像との類似度は低めに出る）ので、ページ画像の
  ベクターは別のコレクション `<コレクション名>.image`（Qdrant では接頭辞付き）に入れる。ページ画像の PNG は取り込みの間だけ
  一時フォルダ（`[vector_db] ingest_temp_dir`。既定は `%TEMP%`。その下の `locohane_vdb_pages_*`）に書き出し、埋め込むときに1枚ずつ読んで、ファイルを書き込んだら消す
  （400ページの PDF 等でも全ページの画像をメモリーに持たないため。停止・エラーで終わったときも取り込みの最後に消す）。
  出典は元のファイルとページ位置だけで、図表の中身を確かめるときは render 系スキル（`pdf-tools`・`docx-render` 等）で
  そのページを画像にしてから `analyze_image` で見る（画像ファイルは出典の `@N` をそのまま `analyze_image` に渡す）。
- **検索の統合**: ページ画像は `image_min_score` 以上のものを、本文の埋め込み・キーワードの結果と順位で統合する
  （「ベクターDB（文書の意味検索）」の「検索」参照）。同じページが本文と画像の両方で一致すれば1件にまとめて合算する。
- **埋め込みモデル**: 画像入力に対応したマルチモーダルの埋め込みモデル（例: Qwen3-VL-Embedding）を、llama-server に
  `--mmproj` を付けて起動する。画像は llama-server の `/v1/embeddings` の画像入力形式
  （`{"input": [{"content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}}]}]}`）で、
  `embedding_batch_size` によらず1枚ずつ送る（`document_prefix` は付けない）。検索語はテキストのまま埋め込むため、
  同じモデルが文字と画像を同じベクター空間に埋め込める必要がある。テキスト専用のモデル（`bge-m3` 等）では使えない。

```cmd
llama-server.exe -m D:\models\Qwen3-VL-Embedding-2B-Q8_0.gguf --mmproj D:\models\mmproj-Qwen3-VL-Embedding-2B-f16.gguf --alias qwen3-vl-embedding --embedding --pooling last --port 12440 -c 8192 -b 8192 -ub 8192
```

- **切り替え**: 取り込み済みファイルの記録には埋め込み方（`text` / `text+image` / `text+embedded`）も残すため、`image_input`・`image_input_extensions`・`embedded_images` を切り替えて
  「取り込み（差分）」を押すと、内容が変わっていなくても該当する形式のファイルだけを新しい方式で取り込み直す
  （false に戻すとページ画像のベクターは消え、画像ファイルはファイルパスだけの登録になる）。
  埋め込みモデルも変えた場合は、これまでどおり「再構築」が必要。

### 文書の取り込み（設定ダッシュボードの「ナレッジ」）

インスタンスのカードの「ナレッジ」ボタン（またはインスタンス詳細の「ナレッジ」サブタブ）から操作する
（`admin/knowledge.py`・`admin/static/knowledge.js`）。

1. 「コレクションを追加」にコレクション名・説明・取り込み元フォルダ（管理ツールの PC から見える絶対パス。共有フォルダの
   UNC パスも可）を入れて追加する。取り込み元フォルダは1行に1つずつ書けば複数指定でき、すべてのフォルダの文書を
   1つのコレクションに取り込む（`catalog.sqlite` の `source_folder` 列に改行区切りで保存）。「サブフォルダも取り込む」ときは、
   別の取り込み元フォルダの中にあるフォルダは指定できない（同じファイルを2回取り込まないため）。取り込み元フォルダが
   1つでも見えない（共有フォルダに接続できない等）ときは、そのフォルダの文書を消さないよう取り込みを始めずにエラーにする。
   名前が `.` で始まる、または Windows の隠し属性が付いたファイル・フォルダ（`.git` 等）は
   取り込み対象外（取り込み元フォルダ自身は隠しでも可）。
   「取り込み除外キーワード」（1行に1つ。`catalog.sqlite` の `exclude_keywords` 列に改行区切りで保存）を書くと、
   取り込み元フォルダより下のパス（フォルダ名・ファイル名を含む）にそのキーワードを含むものを取り込まない
   （大文字小文字と、半角カナ・全角英数字・互換漢字の違いは区別しない（NFKC でそろえて比べる。ファイル名の全角「／」だけは
   区切りの `/` と区別する）。当てはまるフォルダの中はたどらない）。`/old/` のように `/` で囲むと名前がちょうど `old` の
   フォルダだけを除外できる（区切りは `\` でも可）。`*.xlsx` のように `*.` で始めると拡張子の指定になり、
   ファイル名がそれで終わるファイルだけを除外する（名前の途中に `.xlsx` を含むもの・フォルダには当てない）。取り込み元フォルダ自身のパスは比べない。キーワードを足すと、
   当てはまるようになった取り込み済みのファイルは次の取り込みで「削除」として消える。
   逆に「取り込み対象キーワード」（1行に1つ。`include_keywords` 列）を書くと、取り込み元フォルダより下のパスにどれかを含む
   ファイルだけを取り込む（空ならすべて）。書き方（大文字小文字・`/` で囲む・`*.pdf` の拡張子指定）は除外キーワードと同じ。
   ファイルにだけ当てる（フォルダ名に含めばその中のファイルが当てはまる。フォルダは絞らずにたどる）。除外キーワードにも
   当てはまるファイルは取り込まない（除外が優先）。対象から外れた取り込み済みのファイルも次の取り込みで消える。
2. 「取り込み（差分）」を押すと、取り込みワーカー（後述）で取り込みが始まり、進捗（処理済みファイル数・処理中のファイル）・
   結果（追加・更新・変更なし・削除・失敗の件数と失敗理由）が表に出る。取り込み中は「停止」で中断できる
   （未処理のファイルは次回の取り込みで処理され、削除扱いにはならない）。取り込み中はインスタンス一覧のカードにも
   コレクション名・処理済みファイル数・進捗バーが出る（クリックでナレッジ画面を開く）。処理済みファイル数は
   ファイルの記録（埋め込みまで終わって保存した時点）ごとに進む（変更なし・失敗のファイルも数える）。
   取り込み中の画面は5秒ごとに、ジョブと取り込みの枠の状態だけを返す `GET /api/instances/{name}/knowledge/jobs` で更新する
   （大量の取り込みを同時に動かしても重くならないよう、設定・`catalog.sqlite` の件数の集計・ほかのインスタンスの参照は読まない）。
   「文書」の件数・最終取り込み等は、取り込みが始まった・終わったときに一覧を取り直して更新する。
   取り込み・コピーは、管理ツールが最初の取り込みのときに起動する子プロセス（取り込みワーカー。`admin/ingest_worker.py`、
   `python -m admin.ingest_worker`）で、全インスタンス・全コレクションの分をまとめて動かす。取り込みは CPU を使うスレッドを
   多く動かすため、管理ツールと同じプロセスだと Python の GIL を取り合ってダッシュボードの応答が数秒遅れる（多くのコレクションを
   同時に取り込んだとき）。管理ツールのプロセスには、ジョブの記録・順番待ち・時間指定の自動取り込み・削除だけを残し、
   取り込みワーカーとは名前付きパイプ（起動ごとの認証キー付き）で進捗・停止・枠の状態・ログをやり取りする（ワーカーのログは
   管理ツールのログにスレッド名 `ingest-worker/…` で出る）。取り込みワーカーが異常終了したときは、動いていたジョブを
   エラーにし（管理ツールは落ちない）、次の取り込みで起動し直す。管理ツールを終了すると取り込みワーカーも終わる。
   コレクションの一覧は、列の見出し（コレクション・取り込み元フォルダ・文書・埋め込みモデル・最終取り込み・自動取り込み・状態）
   を押すと並べ替えられる（同じ見出しを押すたびに昇順 → 降順 → 登録順。選んだ並びはブラウザに保存する）。
3. 文書を追加・更新したら、もう一度「取り込み（差分）」を押すか、下記の自動取り込みを設定しておく。埋め込みモデル・`document_prefix` を変えたときは「再構築」。

#### 時間指定の自動取り込み

コレクションの追加フォーム・「編集」ダイアログで「時間指定で自動取り込み（差分）を行う」にチェックを入れ、時刻（24時間表記、
`02:00` や `07:30, 19:00` のようにカンマ区切りで最大24個）と曜日（選ばなければ毎日）を指定すると、その時刻に
「取り込み（差分）」と同じ処理が自動で始まる。一覧の「自動取り込み」列に設定と次回の予定日時が出て、自動で始まった取り込みは
状態が「完了（自動）」のように表示される。

- 実行するのは管理ツール（`admin.bat`）のプロセス内のスケジューラー（`admin/knowledge.py` の `IngestScheduler`）で、
  管理ツールが起動している間だけ動く。管理ツールが止まっていた間の時刻の分は、起動後にさかのぼって実行しない
  （PC のスリープ等で確認が遅れたときは、10分以内の遅れなら実行する）。
- その時刻にそのコレクションが取り込み中（手動・自動とも）なら、その回は実行しない。
- `[vector_db] enabled = false` のインスタンスでは実行しない。再構築は自動では行わない。
- 設定は `catalog.sqlite` の `collections` 表（`schedule_enabled`・`schedule_times`・`schedule_weekdays`）に保存する
  （旧版の `catalog.sqlite` には列を自動で追加する）。自動取り込みの開始は変更履歴（監査ログ）に操作者 `scheduler` で残る。

取り込みは `src/vector_db/ingest.py` の `_Pipeline` で、走査 → 準備 → 埋め込み → 書き込みの流れで進める。

- **走査**: 差分取り込みでは毎回、取り込み元の全フォルダを読んで変わったファイルを探す。`[vector_db] scan_workers`（既定8）個の
  スレッドで複数のフォルダを同時に読む（ファイルサーバー上のフォルダは1フォルダごとの往復の待ち時間が大きいため）。
  見つかったファイルが `max_files_per_collection`（既定100万）を超えたら、上限までのファイルだけを取り込み、ナレッジ画面に
  警告（見つかった件数・取り込まなかった件数と、「管理者設定」の `max_files_per_collection` で上限を変えられること）を出す。
  `scan_workers`・`max_files_per_collection` は全インスタンス共通で「管理者設定」で変える（`max_file_mb`・`office_timeout_seconds`・`ingest_temp_dir` も同じ）。
  選ぶファイルは取り込み済みのものを優先し、残りの枠は新しいファイルのパス順の先頭から埋めるため、取り込みのたびに入れ替わらない。
  上限を超えて取り込まなかったファイルは、フォルダにある限り削除扱いにしない。取り込み中は対象のファイル・取り込み済みの
  記録をメモリーに持つため（100万件で数 GB 程度）、大きな文書群はコレクションを取り込み元のフォルダごとに分けるとよい。
- **準備**（ファイルの読み取り・本文の抽出・ページの画像化）: `[vector_db] ingest_workers`（既定1）個のスレッドで並列に行う。
  `ingest_processes`（既定0）を1以上にすると、その数の子プロセスで行う（抽出・画像化は CPU を使い、Python のスレッドでは
  同時に1つしか進まないため、PDF・Excel 等が多く CPU のコアに余裕があるときに速くなる。子プロセスの起動に数秒かかる）。
  子プロセスが異常終了した（壊れた PDF で PDFium が落ちた等）ときは、そのとき準備中だったファイルを新しい子プロセスで
  1つずつ準備し直し、1つだけでも落ちるファイルを失敗一覧に載せて続ける（スレッドで準備しているとき＝`ingest_processes = 0`
  では取り込みワーカーごと落ちて動いていた取り込みがすべてエラーになるため、出どころの分からないファイルが多い取り込み元では1以上にしておくと安全）。
  サイズ・更新日時が前回と同じファイルは読まずに済ませ、変わったファイルは中身を1回だけ読んで SHA-256 の計算と本文の抽出に使う。
  ファイルは並列数によらず小さいものから始める（多くのファイルを早く検索できるようにするため）。PDF の本文・ページの画像化は pypdfium2 で行い、
  同じプロセスの中では1つずつ行う（PDFium は複数スレッドから同時に呼べない）。`image_input = true` の Office ファイルは、
  スレッド（子プロセス）ごとに Word / PowerPoint / Excel を1つずつ起動して取り込みの間使い回し、終わったら終了する。
- **埋め込み**: 複数のファイルのテキスト（本文のチャンクとファイルパス）を `embedding_batch_size` 件ずつにまとめ、
  `ingest_embed_requests` 個（既定0＝`ingest_workers` と同じ）まで同時に送る（大きいファイルのチャンクも複数のバッチを
  同時に送る。画像は1枚ずつ。1ファイルは複数のリクエストに分かれるため、ファイル数より多くしてよい）。枠が空いていれば
  件数が足りなくても空いている枠へ均等に分けて送るため、埋め込みサーバーを遊ばせず、埋め込みが追いつかないときほど
  まとまったバッチになる。埋め込みサーバーへの接続は同時に送る数だけ閉じずに使い回す（閉じて作り直し続けると、Windows で
  ソケットのバッファーが尽きて WinError 10055 になるため）。同時に送って速くなるのは推論サーバーが同時に複数の
  リクエストを処理できる場合だけで、llama-server なら `--parallel`（`-np`）を `ingest_embed_requests` 以上にして起動する。
  埋め込みは `embedding_encoding_format = base64`（既定）で float32 のバイト列として受け取る（数値の JSON より小さく解析が速い。
  対応しない接続先は自動で数値の配列に切り替える）。
- **書き込み**: カタログ・ベクター（sqlite-vec / Qdrant）・キーワード索引への書き込みは書き込みの専用のスレッドで1ファイルずつ行い
  （メインスレッドは書き込み・Qdrant の応答を待たずに次の埋め込みを送る。書き込みが追いつかないときは256ファイル分までためて待つ）、
  約2秒（または500ファイル）ごとにまとめてコミットする（SQLite は WAL・`synchronous=NORMAL`。Qdrant は `points/batch` で
  削除と追加をまとめて送る）。ベクター → キーワード索引 → カタログの順にコミットするため、途中で止まってもカタログに
  記録されたファイルのベクターは必ず保存されている（記録されていないファイルは次回の取り込みで処理する）。
  SQLite（カタログ・キーワード索引・sqlite-vec）へはその場では書かず、コミットのときに DB ごとに1つの短いトランザクションで
  まとめて書く。書き込みのロックを持つのは書いている間だけで、Qdrant への送信・埋め込みを待つ間は持たない（同時に動く別の
  コレクションの取り込みや、設定ダッシュボードでのコレクションの編集が「database is locked」で失敗しないように）。
  同じインスタンスの DB への書き込みはプロセス内で順番に並べ（`src/vector_db/sqlite_batch.py` の `instance_write_lock`）、
  SQLite の待ち時間（busy timeout）は 120 秒。別のプロセスのロックで失敗したときは、間隔を空けて最大 10 分やり直す。
- **チャンクの多いファイル**: 本文のチャンクが256件を超えるファイル（業務データの数十万行の CSV・ログ等）は、全部の
  ベクターがそろうのを待たず、番号順にそろった分から保存先へ足していく（`src/vector_db/ingest.py` の `_Job.stream`）。
  ベクターをメモリーにためないため、20万チャンクの1ファイルでもメモリーはファイルの大きさにほぼよらない（ためるのは
  番号のそろわないベクター 1024件程度まで。前の番号のバッチが再試行等で返らない間は、そのファイルの先のバッチを送らない）。
  古いチャンクは書き始めに消すため、取り込みの間はそのファイルの書きかけのチャンクが検索に出る。256件以下のファイルは
  従来どおり全部そろってから1回で入れ替える。コピー（「インスタンス間のコピー」）も、ベクター・キーワード索引を数百件ずつ
  読んで書く。本文の抽出・チャンク分割はファイル全体で行うため、本文の文字列（20万チャンクで数百 MB 程度）はメモリーに持つ。
- **強制終了の後の整合性**: Qdrant はコミットを待たずに256件ごとに送り、チャンクの多いファイルは分けて書くため、
  プロセスの強制終了・PC の停止で、保存先には書きかけ（または書き換えた）チャンクがあるのにカタログは前の記録のまま
  （新しいファイルなら記録が無い）、ということが起こりうる。そこで保存先へ書く前にファイルを取り込みジャーナル
  （`[vector_db] dir` の `ingest_journal.sqlite`、`src/vector_db/journal.py`）へ即時に記録し、カタログへの記録までコミットしたら消す。
  次の取り込みの開始時に残っているファイルは、カタログに記録があれば必ず取り込み直し（内容を元に戻したファイルも
  「内容が同じ」として書きかけのまま残さない）、記録が無ければ保存先・キーワード索引から消す（フォルダから消えていても残らない）。
  再構築・コレクションの削除も、保存先を消す前に「消している途中」と記録し、カタログまで消し終えたら外す。途中で止まった
  コレクションは、次の「取り込み（差分）」が再構築として作り直す（削除はやり直せば消える）。
- **Qdrant への送り直し**: Qdrant へ接続できない・接続を切られた・タイムアウトした・一時的なエラー（5xx・408・429）が
  返ったときは、`[vector_db] qdrant_retry_interval_seconds`（既定10）秒待って同じリクエストを送り直す。回数は
  `qdrant_max_retries`（既定5。`-1` なら成功するまで無制限、`0` なら送り直さない。回数・間隔とも全インスタンス共通で「管理者設定」で変える）。
  送り直しを待つ間も「停止」で止められ、そのときはエラーにせずコミットしていない分を捨てて止まる（次回の取り込みで処理する）。
  送り直しても結果が変わらないよう、Qdrant への更新は冪等にしている（ポイントの ID はファイルのパスとチャンクの番号から決まり、
  削除はファイルのパスで絞り込む。コレクションの作成は、タイムアウトの後に送り直して「既にある」と返ったら作成済みを確かめる）。
  検索とコレクションの削除は止める手段が無く応答が返らなくなるため、この設定によらず最大1回（間隔は最大1秒）だけ送り直す。
  検索の1リクエストのタイムアウトは `qdrant_timeout_seconds` によらず最大30秒、接続のタイムアウトは最大10秒。
  コレクションの削除は始まると止められないため、`-1` のときは Qdrant が戻るまで待ち続ける（管理ツールを止めても上記のとおり整合は保たれる）。
- **停止**: 「停止」を押すと新しいファイル・バッチを始めず（全ファイルの準備を始めた後でも、残りの埋め込みを送らない）、
  送信中の埋め込みが返るのを待って、埋め込みまで終わったファイルだけを記録して止まる（ボタンは押した時点で「停止中…」になる）。
- **並列数の共有**: `ingest_workers`・`ingest_processes`・`ingest_embed_requests` は全インスタンス共通の設定で（インスタンス別の上書きはできず、
  設定ダッシュボードの「管理者設定」か `config.ini` で変える）、設定ダッシュボードの取り込みは全インスタンス・全コレクションの**合計で**この並列数までしか
  準備・埋め込みを動かさない（複数のコレクションを同時に取り込んでも、埋め込みサーバー・PC への負荷は1つのときと同じ）。
  超える分は空きを待ち、空いた枠はその種類（準備・埋め込み）の枠を使っている数の少ない取り込みから使う（取り込み中のコレクションに
  均等に分ける。空きを待つ取り込みが無ければ1つの取り込みが全部を使える。`src/vector_db/ingest.py` の `IngestSlots`）。
  並列数の変更は次に始める取り込みから反映する（管理ツールの再起動は不要）。
- **ワーカーの表示**: ナレッジ画面の上部に、全インスタンス共通の取り込みの状態を「準備」「埋め込み」ごとに出す。
  アイコンは1つが1ファイル（準備の空き＝灰の輪、準備中＝回る青の輪、空き待ち＝点滅する点線の輪。ほかのインスタンスの
  取り込みの分は薄く出す。アイコンにマウスを載せると処理中のファイルが出る）。埋め込み中のファイルは、埋め込み済みの割合
  だけ緑で塗った点で、リクエストを送信中なら脈打つ。送信中なのに60秒以上進まないファイルは黄色で点滅させ、
  ほかのファイルより優先してアイコンに出す（詰まっているファイルを見つけるため）。
  埋め込みのアイコンの数は取り込みの並列数（`ingest_workers`）で、空きは灰の輪。あわせて、送信中の埋め込みのリクエスト数（「リクエスト 7/32」）を出す。
  各コレクションの「状態」欄とインスタンス一覧のカードには、その取り込みの分だけを出す。
- **削除の順番待ち**: コレクションの削除は、同じインスタンスで取り込み・コピーが動いている間は「削除待ち」にして、
  それらが終わってから行う（キーワード索引・カタログ等は同じインスタンスのコレクションで共有するため、取り込み中に消すと
  「database is locked」になる）。削除待ちの間に始めた同じインスタンスの取り込みは、削除の後に始める（「待機中」）。
  削除待ちは「削除を取りやめ」で取りやめられる。

取り込みは対象インスタンスの設定（`config_overrides.json` を重ねたもの）で行う（並列数だけは全インスタンス共通の `config.ini` の値）。
本体インスタンスが起動中でも取り込みと検索は同時に行え、本体の再起動は不要。コレクションの作成・取り込み・削除は変更履歴（監査ログ）に残り、
取り込み・削除の経過（開始・終了・件数・失敗したファイル・エラーの詳細）は管理ツールのログ `instances/_admin_logs/admin_*.log` に出る。
同じ操作はコマンドラインからも行える（コレクションの作成はダッシュボードで行っておく。コマンドラインの取り込みは
管理ツールの取り込みとは枠を共有せず、それだけで config.ini の並列数まで動く）:

```cmd
python -m src.vector_db.ingest --instance default --collection manuals
python -m src.vector_db.ingest --instance default --collection manuals --rebuild
```

#### インスタンス間のコピーと参照

別のインスタンスでも同じ文書群を使いたいときは、取り込み直さずに次のどちらかを使える（スキル研究室のインスタンスは対象外）。

- **コピー**（コレクションの「コピー」ボタン）: コピー先のインスタンスとコレクション名（既定はコピー元と同じ名前。コピー先の
  コレクション・参照と同じ名前は不可）を選ぶと、ベクター（本文・ページ画像・ファイルパス）・キーワード索引・取り込み済みファイルの
  記録までを複製する（`src/vector_db/collection_copy.py`）。コピー先では埋め込み直さず、そのまま検索でき、以後の
  「取り込み（差分）」も変わったファイルだけを処理する。保存先（`sqlite_vec` / `qdrant`）はコピー元と違ってもよい。
  - ベクターを使えるのは、コピー先の埋め込みモデル（`embedding_url` の `model`）・`document_prefix`・`distance` がコピー元の
    コレクションと同じ場合だけ。違うときは定義（説明・取り込み元フォルダ・サブフォルダの有無）だけをコピーし、
    コピー先で「取り込み（差分）」を実行する（ダイアログに理由が出る）。
  - 自動取り込みの設定は既定では引き継がない（同じフォルダを2つのインスタンスで自動取り込みしないため。ダイアログで選べる）。
  - コピーはコピー先のコレクションのジョブとして取り込みワーカーで動き、進捗はコピー先のナレッジ画面に出る。
    コピー中はコピー元のコレクションの取り込み（手動・自動とも）・削除はできない。「停止」で止めると、そこまでのファイルを
    残して終わる（残りはコピー先での「取り込み（差分）」で補われる）。変更履歴には `knowledge_collection_copy` で残る。
- **参照**（ナレッジ画面の下の「他のインスタンスのナレッジを参照」）: 別のインスタンスのコレクションを、複製せずに
  このインスタンスの検索対象に加える。参照名（このインスタンスでのコレクション名で、LLM にもこの名前で見せる）は
  このインスタンスのコレクション・他の参照と同じ名前にできない。同じ参照元のコレクションを別の名前で二重に参照することもできない
  （検索結果が重なるだけのため。追加の欄の候補にも、参照済みのコレクションは出さない）。参照の定義は自分の `catalog.sqlite` の `collection_refs` 表に置き、
  検索のたびに参照元のインスタンスの設定（config.ini＋`instances/<参照元>/config_overrides.json`）の保存先・キーワード索引を
  直接読む（`src/vector_db/references.py`・`src/vector_db/search.py`）。
  参照元のコレクション一覧（ファイル数・チャンク数の集計つき）は、参照元の `catalog.sqlite`（と `-wal`）の更新日時・サイズが変わるまで
  プロセスの中で使い回す（`src/vector_db/catalog.py` の `list_collections_cached`。ナレッジ画面と共通）。集計は files 表の全行を読むため、
  以前は参照ごと・チャットを開くたびに参照元の全コレクションを集計し直し、大きなコレクション（1 つ数百万件）を 10 個参照するだけで
  チャットの読み込みが参照元の 10 倍ほど遅くなっていた。
  - 取り込み・更新は参照元のインスタンスで行い、参照する側は読むだけ。参照元の再取り込みは参照する側にもそのまま反映される。
  - 検索語はこのインスタンスの埋め込みモデルで埋め込むため、参照元のコレクションもこのインスタンスと同じ埋め込みモデル・
    `document_prefix` で取り込まれている必要がある。違う・参照元のインスタンスやコレクションが無い・参照元の
    `[vector_db] enabled = false` のときは、その参照を検索から外して理由を LLM に返す（ナレッジ画面の状態列にも出る）。
    閾値（`min_score` 等）・RRF の重み・`top_k` はこのインスタンスの設定を使う。
  - 参照元の Qdrant の API キーは、参照元の `instances/<参照元>/.env` に `QDRANT_API_KEY` があればそれを使う。
    それ以外の環境変数（`VECTOR_DB_DIR` 等）による上書きは参照する側のプロセスのものが効くため、参照元の保存先は
    環境変数ではなく config.ini・設定画面で指定しておく。
  - 参照されているコレクションを削除するときは、確認ダイアログに参照しているインスタンスが出る（削除はでき、
    参照している側では「参照元がありません」として検索から外れる）。参照の追加・削除は変更履歴に
    `knowledge_reference_add`・`knowledge_reference_delete` で残る。

### Qdrant を使う

`[vector_db] backend = qdrant`・`qdrant_url = http://localhost:6333` にすると、ベクターを Qdrant サーバーに保存する
（REST API を httpx で直接呼ぶため、追加のパッケージは不要）。API キーが必要なサーバーは、そのインスタンスの `.env`
（ダッシュボードの「環境変数」）に `QDRANT_API_KEY` を書く。

- Qdrant 上のコレクション名は `qdrant_collection_prefix`（既定 `locohane_${instance}_`）＋コレクション名になる。
  この接頭辞で始まらないコレクションには一切触れないため、他の用途と同じ Qdrant サーバーを共有できる。
  インスタンスごとに接頭辞が変わるため、インスタンス同士の文書も混ざらない。
- コレクションの定義と取り込み済みファイルの記録は Qdrant ではなく `[vector_db] dir` の `catalog.sqlite` に置く。
  `backend` を切り替えた場合は、各コレクションを「再構築」して新しい保存先へ取り込み直す。
- `[vector_db] distance = Dot`（内積）は Qdrant でだけ使える（sqlite-vec は未対応）。距離関数の選び方は
  距離関数の選び方は「埋め込みサーバーの準備と設定」を参照。
- `[vector_db] qdrant_preset` で、想定するチャンク件数（1コレクションの本文または画像）の規模に合わせたコレクションの設定を選べる
  （中身は `src/vector_db/qdrant_store.py` の `QDRANT_PRESETS`）。既定の `none` は何も指定しない（Qdrant の既定。ベクターを
  すべて RAM に置く）。`1m`〜`10m` はどれもベクターを int8 にスカラー量子化した複製を RAM に置いて探し、上位の候補を元の
  ベクターで再採点する（チャンク本文の payload はディスク）。RAM の目安は 1024 次元の場合で、次元に比例して増える。
  ディスクは 100万件あたり約 8GB（SSD 推奨）。

  | `qdrant_preset` | 想定件数 | HNSW `m` / `ef_construct` | 検索時 `hnsw_ef` | 元のベクター | セグメント数 | 再採点の oversampling | RAM の目安（サーバーの推奨） |
  | --- | --- | --- | --- | --- | --- | --- | --- |
  | `none` | 〜100万件 | Qdrant の既定（16 / 100） | Qdrant の既定 | RAM | Qdrant の既定 | なし（量子化しない） | 100万件あたり約 4GB＋索引 |
  | `1m` | 〜100万件 | 16 / 128 | 128 | RAM | 4 | 1.5 | 約 6GB（8GB 以上） |
  | `2m` | 〜200万件 | 16 / 200 | 160 | ディスク（mmap） | 6 | 2.0 | 約 3GB＋ディスクキャッシュ（8GB 以上） |
  | `3m` | 〜300万件 | 24 / 256 | 200 | ディスク（mmap） | 8 | 2.0 | 約 4GB＋ディスクキャッシュ（16GB 以上） |
  | `4m` | 〜400万件 | 32 / 256 | 256 | ディスク（mmap） | 8 | 2.5 | 約 5GB＋ディスクキャッシュ（16GB 以上） |
  | `5m` | 〜500万件 | 32 / 320 | 288 | ディスク（mmap） | 10 | 2.5 | 約 6GB＋ディスクキャッシュ（16GB 以上） |
  | `6m` | 〜600万件 | 40 / 320 | 320 | ディスク（mmap） | 10 | 2.5 | 約 8GB＋ディスクキャッシュ（32GB 以上） |
  | `7m` | 〜700万件 | 40 / 384 | 352 | ディスク（mmap） | 12 | 3.0 | 約 9GB＋ディスクキャッシュ（32GB 以上） |
  | `8m` | 〜800万件 | 48 / 384 | 384 | ディスク（mmap） | 12 | 3.0 | 約 11GB＋ディスクキャッシュ（32GB 以上） |
  | `9m` | 〜900万件 | 48 / 448 | 416 | ディスク（mmap） | 16 | 3.0 | 約 13GB＋ディスクキャッシュ（32GB 以上） |
  | `10m` | 〜1000万件 | 64 / 512 | 448 | ディスク（mmap） | 16 | 3.0 | 約 15GB＋ディスクキャッシュ（32GB 以上） |

  新しく作るコレクションには作るときに、既存のコレクションには次の「取り込み（差分）」の開始時に（変わったファイルが
  無くても）設定を更新する（`PATCH /collections/{name}`。埋め込み直しは要らず、Qdrant が裏で索引・量子化を作り直す間も
  検索できる）。`none` に戻しても既存のコレクションの設定は戻らない（戻すには再構築する）。1000万件を超える場合は
  Qdrant のクラスター（シャーディング）を検討する（Locohane 側の設定は無い）。
- インスタンスを削除してもデータフォルダの `catalog.sqlite` が消えるだけで、Qdrant 上のコレクションは残る。
  不要なら先にナレッジ画面でコレクションを削除するか、Qdrant 側で `locohane_<インスタンス名>_*` を削除する。

---

## 3D ビューア（CAD）

チャットの中に 3D ビューアを出し、形を回転・拡大して見せ、利用者がクリックで選んだ面・エッジ・頂点・部品の情報を
LLM へ返すツール `show_cad_viewer`（`src/tools/cad_viewer.py`）がある。「この面に穴を開けて」「この辺を丸めて」のように
形の一部を指して指示したいときや、CAD ファイルの中身を見たいときに使う。

**計画の承認**: ビューアは計画の承認（`create_plan`/`approve_plan`。既定では自動承認）の後だけ開く（ファイルを見せるだけでも）。右のパネルの AI が
`Write`・`Edit`・スキル（`run_script` 等）を使うので、開いてから「Plan Mode なので書けない」で止まらないようにするため。承認が無いと
`Error: the 3D viewer opens only after the plan has been approved ...` を返し、メインの AI は「3D ビューアを開いて〜する」計画を出して承認を得る。

**形の出どころ**（どちらか 1 つ）:

- `file_path`: CAD ファイル（絶対パスか `@N`）。
- `code`: CadQuery の Python コード。形を `result` 変数に入れるか `show_object(形)` を呼ぶ（CQ-editor と同じ書き方。複数回呼ぶとまとめて表示）。
  任意のコードを実行するため `execute_python_code` と同じ扱いで、`[scripts] code_execution_enabled` が要り、
  書き込めるのは作業ディレクトリとそのセッションの `_tmp_` フォルダだけ。コードが書き出したファイル（`.step` 等）は `@N` に登録される。

**対応ファイル形式**（拡張子で判定、大文字小文字は区別しない）:

| 形式 | 拡張子 | 読み込み方法 | 選べる要素 |
|------|--------|-------------|-----------|
| STEP | `.step` `.stp` | OCP の XCAF（`STEPCAFControl_Reader`）。アセンブリの部品・名前・配置・色を残す | 面・エッジ・頂点・部品 |
| IGES | `.iges` `.igs` | OCP の XCAF（`IGESCAFControl_Reader`。CadQuery 本体は IGES を読めない）。面どうしを縫い合わせる | 面・エッジ・頂点・部品 |
| BREP | `.brep` `.brp` | CadQuery `importers.importBrep` | 面・エッジ・頂点 |
| バイナリ BREP | `.bin` | CadQuery `importers.importBin` | 面・エッジ・頂点 |
| DXF（2D） | `.dxf` | ezdxf + CadQuery の DXF 変換。閉じた輪郭は面、開いた線は単独のカーブ、POINT は単独の点、レイヤーは部品。ブロック参照は中の要素に開く | 面・エッジ・頂点・部品 |
| STL | `.stl` | 自前の読み込み（numpy のみ。ASCII・バイナリ・色付きバイナリ）。B-rep を持たないので、隣り合い向きと色が同じ三角形を「面」（平面領域）、面の境目を「エッジ」にする | 面・エッジ |
| ビューア用データ | `.json` | このツールが前に書き出したもの。同じ形を作り直さずにもう一度選ばせる | 元と同じ |

色付き STL は、バイナリ STL の三角形ごとの属性 2 バイトに入った色を読む。VisCAM / SolidView 方式（bit15=1 で色あり、赤が上位）と
Materialise Magics 方式（ヘッダーの `COLOR=` が既定色、bit15=0 で色あり、赤が下位）の両方を扱う。
STL は cadquery が無くても表示できる（それ以外の形式とコードの実行には cadquery が要る）。
STL を選んだ結果の `id_note` には、三角形がいくら多くても読む方法は必ずあること、依頼が戻り値に無い値や情報を要るときだけ
サブエージェント `explore` に委譲させることを書き、LLM が「読めない」と思い込んで断らないようにしている。委譲先には、小さい selection_file は
`json_query` で読み、数百 MB になりうる viewer_data（`faces`・`edgeList`）や STL は、`json_query` を何度も呼ばず（呼ぶたびにファイル全体を読み直す）
`execute_python_code_readonly` で 1 回だけ読んで計算するよう伝えさせる。

**LLM へ返す情報**: 確定した要素ごとに、種類（`PLANE`/`CYLINDER`/`LINE`/`CIRCLE` 等）・面積や長さ・中心・法線・半径・軸・バウンディングボックス・
隣り合う要素の ID、部品（アセンブリ）のパスと色、単独のカーブ・点かどうか（`free`）、円筒等の継ぎ目か（`seam`）、
そしてその要素 1 つだけを選ぶと実際に確かめた CadQuery のセレクタ（`>Z`・`%CYLINDER`・`>Z[1]` 等）を返す。
ID は CadQuery の `Workplane().add(shape).faces().vals()` の順（0 始まり、エッジ・頂点も同様）なので、コードでそのまま参照できる。
大きな CAD データは面が数千・三角形が数十万になり、全選択・範囲選択で大量に選べるので、選んだ要素は ID の一覧も含めて戻り値に入れない。
すべてそのセッションの `_tmp_` フォルダの `cad_selection_*.json`（`selected` の下に要素ごと、色の変更は `color_changes`）に書き出して `@N` に登録する。
戻り値は選んだ要素の数によらず大きさが一定の JSON の概要だけで、選んだ数（`selected_count`・種類別の `selected_by_kind`）、色の変更の数
（`color_change_count`）、選択結果ファイルの `@N`（`selection_file`。LLM は `json_query` で必要な項目だけ読む）、形の概要（`model`）を返す。
`model` には形式・大きさ・要素の数のほか、形の検査（`check`）・穴とボスの要約（`features`）・ダイジェスト（`digest`）・STEP の概要（`step`）が入る（下記）。
チャットに残す答え（ユーザー発言として会話に保存される）も「面 12 件を選択」のような種類ごとの件数だけにする。
あわせてビューア用データの `@N`（`viewer_data`）を返し、`file_path` に渡せば同じ形をすぐ出し直せる。

**仕組み**: 形の読み込み・三角形化・情報の計算は、アプリ本体ではなくサブプロセス（`src/cad/run_cad.py`、Python は `[scripts] python`）で行い、
結果のビューア用データ（JSON）をそのセッションの `_tmp_` フォルダに置く。ビューアは `ask_user_choice` の複数選択と同じく
`cl.AskElementMessage` + `CustomElement`（名前 `CadViewer`）で出し、フロントエンドの `frontend/src/components/CadViewerBar.tsx` が描く。
three.js はビューアを開いたときだけ読み込む（`frontend/src/components/cad/CadScene.ts`、チャット画面の本体には含めない）。
ビューアでは、左ドラッグで回転・中ボタンのドラッグ（または Ctrl + 左ドラッグ）で移動・ホイールでカーソルの位置へ拡大縮小（CQ-Editor に近い操作。右ボタンには何も割り当てず、ビューアの上では右クリックのメニューも出さない）・Shift + 中ボタンのクリックで回転の中心の指定、クリックで選択／解除、上部のボタンで選ぶ要素の種類を切り替え（ボタンはモデルが持つ種類をすべて出す。AI がツールの `select` で種類を絞っても、
それは開いたときのモードと AI が欲しい種類の目安になるだけで、利用者はほかの種類にも切り替えられる）、
開いたときは画面いっぱいの拡大表示で、「戻す」でチャットの中に収まる縮小表示に、「拡大」で拡大表示に切り替える（Esc では戻らない）。
次からは、最後に使った大きさ（拡大・縮小。全モデル共通で、ブラウザの localStorage に覚える）で開く。ビューアはチャット画面の中で前面に置く（`.cad-viewer-bar` の z-index。
メッセージ欄の上端に固定表示するユーザー指示がビューアに重ならないように）。会話の切り替えをまたいでも、ほかの質問ツールと同じく戻ってきた画面で答えられる。
ビューア用データは要素の props に入れない（曲面の多い STL では数百 MB になり、1 通のメッセージ・1 本の文字列として送ると
ブラウザが扱える文字列の長さを超えるため）。ブラウザへ送る形のパッケージ（`src/cad/viewer_package.py`。`[cad_viewer] package_compression`（既定 true）なら
ヘッダーと 64KB 以上の塊を zlib の deflate（強さ 1、塊ごとに並列）で縮めた版 2 にし、ブラウザは `DecompressionStream` で戻す。75 万三角形の STL で
約 290MB → 約 90MB になり、別の PC から LAN 越しに開くときの転送が短くなる。三角形の座標・番号は
バイト列のまま、面・エッジの一覧は 2 万件ずつの JSON に分ける）を `_tmp_` フォルダに書き、props には `data_id` だけを入れる。
ブラウザは `GET /locohane/cad/data/{data_id}`（`app.py`）で取りに来て、`frontend/src/components/cad/cadData.ts` の `parseCadPackage` で読む
（1 本の巨大な文字列は作らない）。返すのはビューアを出している間、同じ所有者が生成中のスレッドのものだけで、答えを受け取ったら
パッケージは消す。ブラウザが読み込めなかったときは、その理由を LLM へ返す（自動保存はしない）。LLM が読む `viewer_data` の JSON はこれまでどおり。
ビューアの要素は会話の履歴（`chat_threads.sqlite`・`elements/`）に保存しない
（`src/thread_store.py` の `EPHEMERAL_CUSTOM_ELEMENTS`。前の版が残したものは起動時に `purge_ephemeral_elements` が消して VACUUM する）。
「閉じる」を押すとすぐに処理中の表示を出して操作を止め、backend は閉じる合図を先に送ってから、自動保存・選択結果の書き出しを別スレッドで行う。
回転は three.js の `ArcballControls` で、CAD ソフトと同じく画面を基準に回す（縦のドラッグは画面の横軸まわりにだけ回り、真上・真下でも止まらない。
代わりに上の向きは保たれず、画面の端寄りをドラッグすると画面の奥行き方向の軸まわりにも回る）。ホイールの拡大縮小はカーソルの位置に向かう。

- **視点**: `XY+` `YZ+` `ZX+` `XY-` `YZ-` `ZX-`。平面の 1 つめの軸が右・2 つめの軸が上で、`+` は法線（1 つめ × 2 つめ）の正の側から、
  `-` は裏側から見る（例: `XY+` は +Z 側から X が右・Y が上、`ZX+` は +Y 側から Z が右・X が上）。開いたときは斜めから見る。
- **範囲選択**: 選び方は「通常」（クリックで 1 つずつ選ぶ・左ドラッグで回転）と範囲選択の 2 つ。「範囲：完全包囲」は左ドラッグの枠に完全に入る要素、「範囲：包囲＋交差」は枠に入る要素と枠に掛かる要素を選ぶ（枠は実線／破線で区別）。
  範囲選択と「範囲の最大値」（左ドラッグで枠を描くモード）の間は、3D 表示の上のカーソルを十字にし、3D 表示の縁を破線で囲み、下端の中央にモードと操作の説明を出す（範囲の最大値は橙色。上端は画面分割のモデルの欄と重なるため）。
  奥に隠れている要素も含む。Ctrl（⌘）を押しながら囲むと選択から外す。範囲選択のモードでも中ボタンのドラッグの移動・ホイールの拡大縮小は使える。
- **全選択／全選択解除**: 全選択は今の種類の、見えている要素をすべて選ぶ。全選択解除は種類を問わず選択をすべて外す。
- **非表示／表示**: 「非表示」で選んでいる要素を隠す（部品は `hiddenParts` に、面・エッジ・頂点・穴・外周は要素ごとに）。
  「表示」を押すと、隠した要素だけを映す非表示領域（CATIA 等の「表示/非表示空間の切り替え」と同じ考え方）に切り替わり、
  背景を青みのある色・3D 表示の枠を破線にして、上端に隠した件数と操作の説明を出す。非表示領域で要素を選んで「表示」を押すと
  表示に戻して元の画面に戻る（入る前の選択に、戻した要素を加えて選ぶ）。部品ごと隠した要素は部品ごと、穴・外周は周りの面も一緒に戻す。
  「すべて表示」で隠したものをすべて戻し、「元の画面に戻る」か Esc で何も戻さずに戻る。隠したものはクリック・範囲選択・全選択・
  全体表示の対象にならない。要素ごとに隠したものは元に戻す・やり直すの対象だが、ビューアを開いている間だけのもので、
  確定・保存のときの表示の状態（`hidden_parts`）・保存する履歴には入れない（部品を隠したものは入る）。
- **Esc**: 通常以外のモード（非表示領域・計測・回転中心・範囲選択）のときは通常のモードに戻し、通常のときは全選択解除にする
  （拡大表示は Esc では戻さない。モードや選択を解除するつもりの Esc で拡大が解けないように）。計測の途中まで拾った点があるときは、先にその点を捨てる。ポインタがビューアの上にあるか、
  ビューアの中にフォーカスがあるとき（拡大表示中はいつでも）だけ効き、文字の入力欄の中では効かない。
- **同じ色／同じ部品・レイヤー**: 選んでいる要素（種類を問わない）と同じ色、または同じ部品（DXF ではレイヤー）に属する、今の種類の見えている要素を
  選択に加える（例: 面を 1 つクリック →「同じ色」で同じ色の面をすべて選ぶ。エッジモードに切り替えて「同じ部品・レイヤー」でそのレイヤーのエッジをすべて選ぶ）。
  色は変えた後の色で比べ、自身の色を持たないエッジ・頂点は属する部品・レイヤーの色で比べる。「同じ部品・レイヤー」は部品のあるモデルだけに出る。
- **パネル（左のサイドバー）**: 「表示」と「選択」のタブに分かれる（広い画面では最初から開く）。「選択」タブには選んでいる要素のタグ
  （× で 1 つずつ外す・「すべて外す」。マウスを乗せると要素の説明）を並べる。「表示」タブは
  面・エッジ・頂点の表示／非表示、選んだ面・部品の色（RGB）の表示と変更、部品の構成ツリー（STEP/IGES のアセンブリ）
  またはレイヤー（DXF。色・線種・非表示／フリーズ／ロック）。部品・レイヤーごとに表示／非表示と色を変えられ、名前のクリックで部品を選ぶ。
  幅は 3D 表示との境目のドラッグ（か矢印キー）で変えられ、ダブルクリックで元に戻る（`SidebarResizer.tsx`。ブラウザに覚える。スマホの配置では変えられない）。
  構成ツリーに並べるのは部品だけで、サーフェース 1 枚・カーブ・点だけの要素（IGES で面ごとに分かれたもの等）は出さない。要素だけの組立は 1 行にまとめ、
  部品が 1 つだけでアセンブリでないモデルではツリー自体を出さない（`partTree.ts`。要素は 3D 表示で選んで隠す・色を変える）。
  DXF で非表示・フリーズのレイヤーは最初から隠す。隠したものはクリック・範囲選択・全選択の対象にならない。
  変えた色は元の CAD ファイルには書かず、選択結果ファイルの `color_changes`（`{kind, id, from, to}`）で LLM へ伝える（戻り値には件数だけ）。
- **閉じる**: ビューアの下の「閉じる」で、選択・色の変更・測った値をメインの AI へ返してビューアを閉じる（エラーにはならない。キャンセルは無い）。
  **ビューアを閉じるのは利用者だけ**で、AI が勝手に閉じることは無い。右のパネルの AI にできない依頼は、その AI が対象を選んでから `handoff` 操作で
  メインの AI への引き継ぎを提案し、パネルにカードを出す（依頼の文はカードで直せる）。「引き継いで閉じる」で選択と一緒にメインの AI へ渡して閉じ、
  「このまま続ける」でビューアを開いたまま続ける（文言は `messages.ts` の `cad.handoff.*`）。パネルの下の「確認せずに引き継ぐ」をオンにすると、
  カードを出さずに引き継ぐ（既定オフ。そのビューアを閉じるまでで、モデルを開き直しても保つ）。
  依頼は戻り値の先頭に `user_instruction` として入り、チャットにも選択と一緒に残る（4000 文字まで）。
  `message` があるときは（`[cad_viewer].screenshot_enabled` が true のとき）、閉じた瞬間のビューアの画面（選んだ要素の強調を含む）を長辺 `[cad_viewer].screenshot_long_side_pixels`（既定 512）の
  PNG に縮めて撮り、このスレッドの `_tmp_` フォルダの `cad_screenshot_<日時>.png` に保存して `@N` に登録する。戻り値の `screenshot` にその `@N` が入り、
  画像は `analyze_image` と同じ経路（ツール結果の直後の画像付きメッセージ）で LLM へ見せる。`message` が無いとき・0 以下の設定のときは撮らない。
  利用者が「閉じる」ボタンで閉じたときは、指示の欄が無いのでメインの AI への指示は無い。選択があっても、メインの AI を呼ばずにそのターンを終える
  （メインの AI が選択を求めて開いたときも同じ。選んだ要素で何かしてほしいときは、ビューアの AI に頼むか、閉じてから次のメッセージで頼む）。
  ツールの結果は会話に残り（`next_step` に「「閉じる」で閉じたのでターンを終えた。次の依頼が触れたら文脈に使う」と書く）、次の依頼でメインの AI が使える。
  利用者が引き継ぎの提案を受けて閉じたとき（ブラウザが `closed_by_ai` を付ける。任せた指示の結果を返すカードなら `ai_task_done`）・
  データを読み込めなかったときは、メインの AI が続ける。
  仕組みは、`src/tools/cad_viewer.py` の `_closed_without_request` が結果の artifact に `end_turn` の印を付け、`app.py` の on_tool_end
  （`_ends_turn_after_tool`）が計画の却下と同じ経路（ToolMessage をチェックポイントへ確定してからストリームを閉じる）で終える。
  データの読み込み中に「閉じる」を押したときは、何も選ばれていないことを（エラーでなく）結果に残して、同じくターンを終える。
- **3D 表示に重ねるメニュー**（スマホ以外）: 3D 表示を広く取るため、上のメニュー・操作方法と選択の説明・下のボタン列を 3D 表示の中に重ねる
  （`CadViewerBar.tsx` の `.cad-viewer-stage` / `.cad-viewer-overlaid`）。上端に常に出すのは、左の元に戻す・やり直す／非表示・表示／「選択: 面・通常」／
  「表示・解析」と、右の AI・パネル・拡大だけ。「選択」「表示・解析」はマウスを乗せると下に開き、外すと閉じる。クリックすると 📌 が付いて
  開いたままになり、もう一度クリックすると閉じる（視点のドラッグ中に通り過ぎても開かない。中の選択肢・入力欄を使っている間は閉じない）。
  計測・断面・法線・位置合わせ・表面の解析を使っている間は「表示・解析」に点が付く。左下の軸の右に操作方法とモデルの大きさ、右下にスクショ・保存・閉じるを出す。
- **上のメニューの並び**: 「選択」は（選ぶ要素の種類／範囲選択のしかた／数値ラベル／全選択・同じ色・
  連続面などの操作）。「表示・解析」は視点（視点のボタン・全体表示・回転中心・原点の軸）／計測・断面・法線・位置合わせ／
  表面の解析（PMI・差分・ゼブラ・曲率・偏差・3 点ゲージ・砥石）／分割。役割ごとのまとまりは枠で囲む。
  数値ラベル（カラーマップの間だけ）と選択モード（種類・範囲選択）は切り替えなので、使っていない側は 1 つのボタン（「数値ラベル ▸」
  「選択（穴・通常） ▸」）に畳み、押すとそちらに切り替えて開く。
  「穴」「外周」の条件（法線 ±・サイズ ±・縫合 ±）は、種類のボタンと同じ枠の中のすぐ右に色を付けて出す。右のパネルの入力欄・チェックボックスは
  1 行 1 項目（名前は左、欄は右）に並べ、設定のまとまりは細い線で分ける。
- **元に戻す・やり直す**: 選択・変えた色・隠した部品・種類ごとの表示・属性の編集を 1 操作ずつ戻す／やり直す（ボタンと Ctrl+Z / Ctrl+Y・Ctrl+Shift+Z。
  キーはポインタがビューアの上にあるか、ビューアの中にフォーカスがあるときだけ効き、文字の入力欄の中ではブラウザの元に戻すに任せる）。
  属性の入力欄を続けて打った変更は 1 秒以内なら 1 回にまとめる。視点（回転・拡大）は戻さない。履歴は最大 200 件で、ブラウザのメモリーに
  各時点の状態への参照を持つだけ（形のデータは写さない）なので小さい。
  確定・キャンセルで自動保存（または「保存」）するビューア用データには、選択を除いた履歴も `viewState.history` に入れるので、
  その `viewer_data` を開き直すと、前に開いていたときの操作まで続けて戻せる（`frontend/src/components/cad/editHistory.ts`）。
  保存したデータは色・属性の変更を焼き込んであるため、履歴には変えた面・部品の元の色（`null` = 色なし）と属性を `base` に残し、
  開き直したときに各時点を新しいデータに対する上書きへ直す（色の上書きの `null` は「色なしに戻す」で、AI へは `to: null` と伝わる）。
  履歴の JSON は約 2 MB を超えたら古い時点から捨てる。元の CAD ファイルから開き直したときは履歴は空から始まる。
- **全体表示**: 今の向きのまま、見えているモデル全体（隠した部品を除く）が画面に収まるように寄せる。回転の中心もその中心に戻す（「回転中心」で指定した点があれば、それは外さない）。
- **回転中心**: 押した後にクリックした面・エッジ・頂点の上の点を回転の中心にする（1 回だけ。もう一度押すとやめる。何も無い所をクリックすると指定を外す）。
  ボタンを押さずに **Shift + 中ボタンのクリック** でも同じように指定・解除できる（`CadScene.handlePivotShortcut`）。向きは変えずに平行移動して
  その点を画面の中央に寄せ、赤い点で示す。指定した中心は外すまで残る: 移動・拡大縮小（ArcballControls はこれらの操作で内部のギズモ＝回転の中心も
  カメラと一緒に動かすので、操作が終わるたびに指定した点へ戻す。`CadScene.restoreFixedPivot`）だけでなく、視点のボタン・「全体表示」・PMI や一覧の
  項目へ寄せる・座標系の切り替え・保存した設定（中心を持たないもの）を当てても外さない（以前はこれらの操作で中心がモデルの中心に戻っていた）。
- **右のパネル（計測・解析の設定）**: 計測・ゼブラ・曲率・偏差・3点ゲージ・砥石・位置合わせのどれかを開いている間だけ、3D 表示の右に出す。
  開いているものを見出し付きで縦に並べ、見出しの × でそれぞれを閉じる（ツールバーのボタンをもう一度押しても閉じる）。
- **AI（右のパネル）**: 右のパネルの一番上に会話の窓と指示の入力欄がビューアを開いた時点で表示される。ツールバーの「AI」で閉じる・開くを切り替える（Enter で送信、Shift+Enter で改行）。
  入力欄にはメインのチャットと同じくファイルを添付できる（クリップのボタン・Ctrl+V の画像の貼り付け・パネルへのドラッグ＆ドロップ。添付だけでも送れる）。
  送るときに action_callback `cad_viewer_ai_attach`（`app.py`）がメインのチャットの添付と同じ会話の作業フォルダの `uploads/<送信日時>/` へ保存し、
  保存先と `@N`（`_build_user_llm_text`）を指示の後ろに付けて AI へ送る（AI は Read・analyze_image で開く。会話の窓には添付の名前だけを出す）。
  「φ5 の穴をすべて赤くして上から見せて」のように書くと、AI がビューアの操作を実行する。ビューアを出している間メインの AI は
  `show_cad_viewer` の答えを待って止まっているので、この AI はビューアから action_callback `cad_viewer_ai`（`src/tools/cad_viewer.py` の
  `viewer_ai_step`、プロンプトの組み立てと検証は `src/cad/viewer_ai.py`）で LLM を単発で呼ぶ（接続先は `[cad_viewer] ai_model_role`）。
  システムプロンプトは `system_prompt/cad_viewer_ai.md`、ツール（検索・書き込み）の説明は `system_prompt/cad_viewer_ai_tools.md`
  （`[paths] system_prompt_path` と同じフォルダにあればそちら、無ければ同梱のもの。呼ぶたびに読むので、書き換えは再起動なしで効く）。
  - **ループ**: ブラウザが回す。指示・モデルの概要・これまでのやり取りを送る → LLM が関数 `viewer_step` を 1 回呼んで操作の並び（`actions`）・
    利用者への返事（`reply`）・終わったか（`done`）を返す → ブラウザが操作を当て、操作ごとの結果（選んだ数・測った値・エラー）を 1 行ずつ
    やり取りに足す → `done` でなければもう一度送る。上限は `[cad_viewer] max_iterations`（既定 100。数え方はサブエージェントの `[subagent] max_iterations` と同じ）。「停止」でいつでも止められ、
    曖昧な指示には質問を返して終える。llama-server は関数名を指す `tool_choice` を無視するので、関数を 1 つに絞って `tool_choice="required"` にする
    （関数を呼ばずに本文へ JSON を書いたときは本文から読む）。
  - **要素の一覧は渡さない**: 面は数千〜数十万になるので、LLM にはモデルの概要（形式・大きさ・要素の数・面とエッジの種類の内訳・色の内訳・部品の名前
    （60 件まで）・穴とボスを形と大きさでまとめたもの・ローカル座標系）と今の状態（選択の数と先頭数件・隠した数・解析表示・計測・保存した設定の名前）
    だけを渡す（`frontend/src/components/cad/aiOps.ts` の `buildAiContext`）。LLM は「何を選ぶか」の条件（`where`: 面の種類・半径・直径・面積・長さ・
    深さ・法線・軸の向き・部品名・色・穴の形・通し・ID・大きい順／小さい順 N 個）を返し、要素の特定はブラウザが決まった手順で行う（`filterIds`）。
    細かく見たいときは `query` で、条件に合う要素の値を 50 件まで結果として受け取る。
  - **できる操作**: 条件での選択（`select`・ソリッドの穴やボスの面を選ぶ `select_features`）・全選択・解除・同じ色／同じ部品・連続面・クリックで選ぶ種類、
    非表示（選択・部品名）・選択以外を隠す・すべて表示、色（`#rrggbb` か色の名前）・色を戻す、面／エッジ／頂点の表示、視点・全体表示・選択へ寄せる・
    画面の軸まわりの回転・拡大表示、原点の軸・ローカル座標系・PMI のラベル、ゼブラ・曲率・偏差・3 点ゲージ・砥石、保存した設定（ゼブラ）、
    要素での計測（R・2 要素の距離・点とエッジ・平面どうし）と計測モードを開く、元に戻す／やり直す、縫合・位置合わせ・比較モデルの表示・保存。
  - **撮った画面を見て視点を直す**: AI が `screenshot` で撮った画像は、次の手番（`done` が false のとき）に画像として LLM へ見せる
    （直前の手で撮った新しい 3 枚まで。長辺 `[cad_viewer] ai_screenshot_long_side_pixels`、既定 768。0 で見せない）。AI は見た目を確かめて
    視点・表示を直し、撮り直せる。結果の行 `N: saved screenshot @N` から `@N` を拾い、保存した PNG を縮めて添える（`latest_screenshot_tokens`）。
    接続先のモデルが画像付きの呼び出しを断ったら（llama-server を `--mmproj` なしで起動した等）画像なしでやり直し、そのビューアでは以後添えない。
  - **ファイル・ナレッジ（検索・書き込み）**: AI はメインの AI と同じ `Read`・`Glob`・`Grep`（作業ディレクトリ、または利用者が指定した任意のフォルダ）・
    `Write`・`Edit`（`[cad_viewer] ai_write_enabled`、既定 true）と、`[vector_db] enabled = true` ならナレッジの `search_documents`・
    `search_document_paths`・`list_document_collections` を呼べる。仕様書の公差や図面などを調べたり、測った値をファイルに書いたりしてから
    ビューアを操作できる。`Write`・`Edit` が書けるのは作業ディレクトリの下だけ。ビューア自体が計画の承認の後だけ開くので、そのまま書ける
    （開いた後で承認が取り消されたときだけ、ツールのエラーをビューア向けの文面＝利用者に Plan Mode であることを伝える、に言い換える）。
    サブエージェントの ReAct ループと同じく、1 周（1 手）は LLM 1 回: ツールを呼んだらサーバーがその場で実行し、結果（ツール・引数・結果。
    1 回 8000 文字まで）を答えの `found` で返して `done` を false にする。ブラウザはそれを `tool ...` の結果の行としてやり取りに足し、
    次の周回で AI が見る。ツールの回数の制限は無い（周回の上限 `[cad_viewer] max_iterations` だけ）。画像は `analyze_image` で見られる（メインの AI と
    同じ読み込み。読み込んだ画像は次の周回に添える。重複のガードは通さない。画像を読めないモデルでは画像なしでやり直し、以後は読み込まない）。
  - **メモリー**: `[cad_viewer] ai_memory_enabled`（既定 true）なら、メインの AI と同じ永続メモリーの `search_memory`・`read_memory`・
    `list_memories`・`create_memory`・`update_memory` を持つ（`delete_memory` は持たない）。利用者の好み（いつもの表示・色・視点・光源・
    公差の決まり等）や「いつもの」「前と同じ」に関わる指示では先に検索し、「覚えておいて」と言われたら残す（`system_prompt/cad_viewer_ai_tools.md`
    の `{{memory}}`）。action_callback はメッセージの処理とは別の文脈で動くので、`app.py` の `on_cad_viewer_ai` が `_bind_memory_root` で
    この会話のメモリーのルート（別のインスタンスを参照しているならスレッドの写し）を決めてから呼ぶ。
  - **MCP（ビューアの AI 専用）**: `.locohane/settings.json` で `"scope": "cad_viewer"` にした MCP サーバーのツール（`mcp__<サーバー>__<ツール>`）を
    持つ（「MCPサーバー接続」節）。CAD とつなぐ等の将来の連携向け。説明は `{{mcp}}`。
  - **会話の記録**: 1 手番ごとに、新しい指示・その手番の操作（op の並び・引数）・ツールの結果・返事・`done`・失敗を、スレッドの保存先
    （`chat_threads.sqlite`）の `viewer_ai_log` 表に残す（`src/tools/cad_viewer.py` の `_record_viewer_ai_step`、`src/thread_store.py` の
    `add_viewer_ai_log`）。チャットの画面には出さない（Step にすると会話を開き直したときに再生されるため別の表）。設定ダッシュボードの会話の表示
    （`admin/monitor.py` の `thread_detail`）が時刻順に混ぜ、指示を「3Dビューアへの指示」、終わった手番の返事を「3Dビューアの AI」として出す
    （途中の手番と操作の中身は「ツール実行・思考・UI制御メッセージも表示」のとき）。スレッドを消すと一緒に消える。
  - **スキル（ビューアの AI 専用の拡張）**: `[cad_viewer] ai_skills_dir`（既定 `${common_data_dir}/cad_viewer_skills`。`[paths] project_locohane_dir` と同じリスト形式で複数指定でき、同じ名前はリストの後方を優先）に置いたスキルと、
    同梱スキル（`[paths] skills_dir` = `skills/`。無条件ですべて）を使える。メインの AI のスキル（`.locohane/skills/`・インスタンス専用・
    ドラフト）は使わず、ビューアの AI のスキルはメインの AI には出ない。同じ名前なら専用の置き場のものを使う。一覧（名前と説明）は
    `system_prompt/cad_viewer_ai_tools.md` の `{{skills}}` に入り、`read_skill`（名前の選択肢をこの AI のスキルに絞った複製）・
    `read_skill_file`・`run_script`（コードの実行が有効なら `execute_python_code` も）で使う。ツールはメインの AI と同じもので、
    手番の間だけスキルの置き場を `_state._SKILL_SCOPE`（ContextVar）で差し替える（モジュールの設定は書き換えないので、同じ時に
    動いているメインの会話には影響しない）。重複呼び出しのガードの記録は、サブエージェントの 1 回の実行と同じく 1 つの指示の間だけ効かせる（`_state._GUARD_SCOPE`。指示が変わったら・ビューアを閉じたら消す）。スキルは手番ごとに
    走査するので、置いたらすぐ使える。`run_script`・`Write` 等の書き込みに計画の承認が要るのもメインの AI と同じ。
  - **時間のかかるスクリプト**: `run_script_background` も持つ。スクリプトが終わるまで、サーバーは LLM を呼ばずに途中の応答だけを返し、
    ブラウザが待ち直す（1 回の応答は最長 `_AI_JOB_WAIT_SECONDS` 秒）。終わったら結果をその手番のツールの結果として AI へ渡す。上限は
    `[scripts] background_max_runtime_seconds`。「停止」・新しい指示・ビューアを閉じる操作で、スクリプトも止める。
  - **チャットの内容の引き継ぎ**: この AI はメインの会話を見られないので、利用者がチャットで書いた文（最初の依頼と新しいもの、8 件まで）・
    添付したファイルのパス・`image-measure` の測定の JSON・スレッド共有ノートの見出しと場所を、`system_prompt/cad_viewer_ai_tools.md` の
    `{{chat}}` で渡す（`src/cad/viewer_ai.py` の `chat_note`）。「写真に合わせて」のような指示で、元の写真や測定を探し回らずに済む。
  - **画像との照合の表示**: 画像・動画を添付した会話で作ったモデルを開くときは、ビューアを出す前に、照合の結果（合格・不合格・未実施）と
    重ねた画像をチャットに出す（`src/tools/cad_viewer.py` の `_show_image_check`）。AI が照合を省いても、伝え忘れても分かる。結果は
    `image-model-check` が書く `<モデル>_check.json` から読み、照合した後にモデルが変わっていれば「未実施」とする。
  - **やり取りの圧縮**: やり取りが長くなったら、メインの AI と同じ `src/context_compaction.py` の `maybe_compact` で古い部分を要約する
    （閾値・直近に残す反復数・要約の指示は `[context_compaction.subagent]` の値。直前の呼び出しのトークン数で判定し、今の指示は原文のまま
    要約の先頭に付ける）。サブエージェントと同じく、やり取りの長さの上限は持たず、この圧縮だけで収める。要約はビューアごとにサーバーが覚え、
    要約した先頭の件数を答えの `log_base` で返す。ブラウザは次からその後ろだけを `log` として `log_base` と一緒に送る（記録が
    大きくなり続けないように）。「会話を消す」では `log_base` を 0 に戻し、サーバーは前の要約を捨てる。
    パネルとツールバーの数値・オン／オフ・選択肢もすべて設定できる: ゼブラ（`zebra`: 光源の種類・向き・ピッチ（ドームは度）と幅・回転・平面の光源の基準点と位置・
    大きさ・視点／モデルに固定・艶・ぼかし・投影の固定・境界線・光源のリセット）、曲率（`curvature`: 種類・範囲）、偏差（`deviation`: 公差・範囲）、
    3 点ゲージ・砥石（`panel_check`: 長さ・幅・向き（2 点の代わりに向きのベクトルでも）・調べる側・基準・選択した面のみ・縁で縮めるか・平滑化半径・しきい値・範囲。当てた後で計算する）、
    カラーマップ共通（`colormap`: 範囲外の色・重ねるゼブラ・値の吹き出し）、選択の設定（`selection_settings`: 穴をまとめる角度とサイズ誤差・連続面の
    折れ角・範囲選択のモード）、表示（`display`: 前の版との差・左のパネル・位置合わせの欄）、比較モデル（`compare`: 透明度・分割・表示・エッジ・色・
    画面ごとのモデル）、位置合わせの設定（`align`: 合わせるモデル・データムの扱い・当て面 R）、保存した設定の保存・削除。省いた項目は今の値のまま。
    今の設定値は概要の `state.settings` に入れるので、「縞を倍に」のように今の値から変えられる。モデルの上の点のクリックが要るもの
    （回転中心・データムの点・ゲージの向きの 2 点）だけは、AI がモードを開いて利用者にクリックを頼む。
    関数の定義（`tool_schema`）は操作ごとに受け付ける項目と型を並べた `anyOf` にしてあり、llama-server がこれで出力を縛るので、
    小さいモデルでも操作と項目を取り違えにくい。知らない項目・型の違う値は捨て、その理由を結果に入れて AI へ返す。
    LLM が返した操作は backend（`validate_actions`。知らない操作・必須の引数が無い操作は捨て、捨てた理由は結果に入れて LLM へ返す）とブラウザの両方で確かめる。
    操作の中でコードは実行しない。
  - **形の変更（`open_model {path, compare}`）**: 穴あけ等を頼まれたら、この AI が `execute_python_code`（または自分のスキル）で変えたモデルを
    新しいファイルに書き、`open_model` で同じビューアの ① として開き直す。`compare=true` なら前の版との差も出す（STEP・IGES・BREP・BIN のとき）。
    コードの実行が無効のときは、`handoff` でメインの AI へ渡す（`viewer_ai.py` の `_EDIT_NOTE`・`_NO_EDIT_NOTE`）。
    - モデルはビューアを閉じる前に読み込み（`_prepare_open_model`）、読めなければ今のモデルのまま理由を AI へ返す。
    - 会話はそのまま続く。やり取りはブラウザが手元に残し（`frontend/src/components/cad/aiCarry.ts`）、要約などサーバーの状態は `_Reopen` で写す。
      開き直した結果（形の検査・差の数値）を AI に伝え、残りの作業を続けさせる。`reorder_models` で並べ替えたときも同じ。
    - 比較モデル ②③④ は、元のファイルが残っていれば引き継ぐ。選択は消える（面の番号が変わるため）。
    - ツールバーの「前のモデル」で、開き直す前のモデルに色・表示ごと戻れる（20 個前まで。`open_previous_model`）。
  - **古い画面の検出**: アプリを更新・再起動した後、開いていたタブは読み込み直さずに通信だけつなぎ直すので、古い画面が新しい操作を当てられないことがある。
    ブラウザは当てられる操作の一覧（`aiOps.ts` の `CLIENT_OPS`）を送り、`_OPS` の操作が足りなければ AI を呼ばずに「再読み込み（F5）してください」と返す。
  - 選択・色・表示の変更は 1 手の中でまとめて当てるので、ほとんどの場合「元に戻す」1 回で戻る（視点・サーバーの処理・元に戻すを挟むと、そこで区切る）。
  - **閉じるとの関係**: 「閉じる」または引き継ぎで閉じると、AI とのやり取り（30 件まで・1 件 600 文字まで）を `viewer_ai_log` としてメインの AI へ返し、
    「選択・表示はその操作を含む今の状態で、やり直さない」と伝える。`open_model`・`handoff` は操作の並びの最後に置く（後ろの操作は当てない）。
  - **メインの AI からの委譲**: メインの AI は `show_cad_viewer` の `viewer_ai_instruction` に指示を書いて、ビューアの操作をこの AI に任せられる
    （サブエージェントへの委譲と同じ）。指示は props の `ai_instruction` でブラウザへ渡り、ビューアの準備ができた時点で 1 回だけ、利用者が送ったときと
    同じループで実行する（会話の窓には「メイン AI」の発言として出る）。`viewer_ai_return_result=true` なら、AI が `done` で終えたところで
    「結果をメイン AI へ返しますか？」のカードを出し、利用者が認めたら閉じて（`ai_task_done`）、戻り値は `status: "done_by_viewer_ai"` と、結果を確かめて続ける旨の
    `next_step` になる。指定しなければカードは出さず、ビューアは利用者が閉じるまで開いたままになる。
    AI を呼べない・停止・上限に達したときはカードを出さず、利用者が続きを指示するか閉じる。`[cad_viewer] ai_enabled=false` のときに指示を渡すと、
    ビューアを出さずにエラーを返す。①と比較モデルの入れ替えで開き直したビューアでは、指示を繰り返さない。
- **計測（📏）**: 押すと右のパネルに計測の設定が開き、クリックで選択する代わりに次の 6 つを測る（計算は `frontend/src/components/cad/measure.ts`）。
  - **座標**: 点を 1 回クリックし、その点の XYZ 座標を出す（下の点の吸着と同じく、頂点・エッジ・円・平面・円筒面・球面の上では正確な点）。
    値はツールバーの「座標系」に従い、ローカル座標系を選んでいればその座標系の X'・Y'・Z'（座標系を切り替えると表示も描き直す）。
    結果はワールドの点で持ち、AI へは `point`（ワールドの `point`。ローカル座標系なら `local.point` も添える）で返す。
  - **R / ⌀**: 円筒面・球面・円錐面（クリックした点の高さの半径）・丸め（トーラス面。管の半径）か、円・円弧のエッジを 1 回クリック。
  - **2点間距離**: 2 点をクリックし、距離と ΔX・ΔY・ΔZ を出す。
  - **点-エッジ距離**: 点をクリックしてからエッジをクリックし、点からエッジへの法線距離（垂線の長さ）を出す。直線は B-rep の始点・終点を通る直線、
    円・円弧は円へ下ろした垂線で正確な値（足が線分・円弧の外なら `on_extension: true`。延長線・円の上の足）。それ以外の曲線と STL の境目は
    表示用の折れ線の上で一番近い点（「≈」）。AI へは `point_edge_distance`（距離・垂線の足 `foot`・`delta`）で返す。
  - **面間距離**: 平面を 2 つクリックし、平行なら距離（1 つめの面の法線の向き）、平行でなければなす角（0〜90°）を出す。
  - **3点円弧**: 円弧の上の 3 点をクリックし、3 点を通る円の半径・直径を出す（B-rep の半径を持たない STL や DXF の円弧にも使える）。

  半径・平面の向きはメッシュでなく B-rep の値（ビューア用データの `radius`・`axisOrigin`・`axisDirection`・`circleCenter`・`normal` 等）を使う。
  点は手前の頂点 → 断面の切り口の線（断面線を表示しているとき。① ② ③ ④ どれの線でも。表示用の三角形と平面の交わりなので「≈」、
  AI へは使った要素を `{kind: "section_line"}`（② 以降は `model` の印付き）で返す）→ エッジ → 面の順に拾い、頂点・直線のエッジ・円のエッジ・平面・円筒面・球面の上では形の上の正確な点に吸着する
  （`CadScene.measurePointAt`。マウスを乗せると拾う点に水色の印を出す）。それ以外の曲線・曲面の点は表示用の三角形の上の点なので、
  その点を使った値には「≈」（概算）を付ける。寸法線・点は紫で形に隠れないよう手前に重ね、値は番号付きの文字で重ねる（指示付きの確定で撮る画面にも入る）。
  測った結果は右のパネルの計測の欄に一覧で出し（× で 1 件ずつ、「計測を消す」で全部消す）、Esc で途中まで拾った点を捨てる。
  確定すると、戻り値の `measurements`（最大 50 件。種類ごとに値・中心・軸・点・使った要素の `{kind, id}`・`approximate`）として AI へ返し、
  チャットの答えには「計測 N 件」とだけ残す。計測は元に戻す・やり直すの対象にしない。
- **色**: 選んだ要素はオレンジ（`#ff7a00`。選択中のタグ・部品ツリーも同じ色）、マウスを乗せた要素は水色で示す。
- **スマホ（幅 768px 以下、または横向きで高さ 500px 以下）**: 3D 表示を大きく取るため、ビューアは常に全画面で開く（「拡大」ボタンは出さない）。
  上のメニューは 1 段（元に戻す・やり直し／「選択」「表示・解析」／パネル）にまとめ、「選択」「表示・解析」を押すとそのまとまりのボタンだけを
  下に出す。左のパネルは最初は閉じて（「パネル」で開ける）おり、縦向きでは左右のパネルを 3D 表示の下に並べて（ビューアの中でスクロール）、
  横向きでは 3D 表示の左右に置く。画面を回すとそれに合わせて切り替わる。回転・移動・拡大縮小は 1 本指・2 本指のタッチ操作で行う。
- **断面**（ツールバーの「断面」、`frontend/src/components/cad/sectionPlane.ts`）: X・Y・Z のどれかに垂直な（傾けられる）仮想の平面でモデルを切り、片側だけを描く
  （three.js のクリップ面。① も ② ③ ④ も、面・エッジ・カラーマップも同じ平面で切る）。平面は半透明の板で出し、板の中心にゼブラの光源（蛍光灯）の
  ギズモと同じつまみ（画面の上で一定の大きさ。手前に重ねて描き、面に隠れていてもつかめる）を出す: 法線の向きの矢印（色はその軸の色）を左ドラッグすると、
  画面の上の矢印の向きに沿ったドラッグの量だけ法線の向きに動く（矢印が画面の奥を向いているときは上下のドラッグ）。板そのものはつかまない
  （板の上のクリック・ドラッグはふつうの選択・視点の操作）。右のパネルで向き（X/Y/Z。切り替えるとモデルの中央に戻す）・位置（スライダーと数値）・
  「反転」（残す側を逆にする）・「垂直に見る」（切り取った側から、断面に垂直な向きで切り口を正面に見る。全体が収まるよう寄せる）・
  「断面線」（切り口の線。モデルごとに色を変え、① マゼンタ・② 水色・③ 橙・④ 紫。比較モデルがあるときは欄に色付きの印を出す）・「平面を表示」を変えられる。
  平面は傾けられる: 板の中心の 2 本の輪（板の面内の 2 つの軸の周り。色はその軸の色）を左ドラッグするとその輪の軸の周りに傾き、右のパネルの
  「X 周り（°）」などの欄（軸の順に回す。±80 度まで）と「傾きを戻す」でも変えられる。傾けた平面は ① の外接箱の中心を通る軸に平行な直線と
  「位置」で交わり（傾きの中心）、矢印をドラッグすると傾けた法線の向きに動く。輪では止まらずに一回りでき、今の軸から 60 度を超えて傾くと、
  法線に一番近い軸に持ち替える（向き・位置・残す側の表し方が変わるだけで、平面と残す側はそのまま。`sectionAfterRotate`）。
  位置の範囲（スライダー・矢印のドラッグ）は、傾けた平面が ① と比較モデル（開いたときの位置合わせで ① の座標に移した外接箱）の角に触れるまで（`sectionOffsetRange`）。
  つまみの当たり判定は、切り取った側の当たりを捨てる処理（`raycaster.intersectObject` の差し替え）を通さずに直接調べる（`gizmoHits`）。向きを切り替えると傾きは 0 に戻す。
  切られて描かない側の面は選択・計測・値の吹き出しでも当たらない。表示だけの機能で、モデルのデータは変えない。
- **原点の軸**: 空間の原点 (0, 0, 0) に XYZ 軸（X 赤・Y 緑・Z 青、ラベル付き）を描く（既定で表示。ボタンで表示／非表示）。長さはモデルの大きさの半分で、
  形に隠れないよう手前に重ねる。左下の小さな軸は向きだけを示すもので、こちらは原点の位置を示す。
- **穴（開いたサーフェース・メッシュ）**: 面が閉じていない形（開いたシェル・面だけの IGES・DXF の面・開いた STL）では、面の中の穴を探し、
  選ぶ種類に「穴」を出す（穴が 1 つも無ければ出さない）。「穴」のモードでは穴の縁をピンクで描き、穴（縁の線の近くか、縁で囲まれた中）に
  マウスを乗せると、その穴と法線の向きの差が「法線 ±」の欄の角度（既定 `[cad_viewer] hole_normal_angle_deg` = 3 度、上限 90 度）以内の穴をまとめて水色にし、
  クリックでまとめて選ぶ（すべて選んであればまとめて外す）。法線は穴の縁の面の表側を向くが、縫い合わせていない面は面ごとに表裏がそろって
  いないことがあるので、向きは表裏を問わずに比べる（`cadData.ts` の `holeGroup`。見た目は同じ向きなのに 180° 逆の法線でまとまらないことがあった）。
  「サイズ ±」（穴サイズ誤差。既定 ±0.3、`[cad_viewer] hole_size_tolerance`。チェックで外せる）を使うと、マウスを乗せた穴の法線の向きから見た
  周りの穴の縁が、その穴自身の法線の向きから見た縁と比べてその範囲に収まる穴だけをまとめる（縁の各点の、中心からの距離の差の最大。
  半径 R の穴が角度 θ 傾いていると R(1 − cos θ) ずれるので、大きい穴ほど小さい傾きで外れる）。範囲選択・全選択も使え、
  ほかのモードに切り替えても選んだ穴の縁はオレンジで残す。選んだ穴は選択結果ファイルの `selected`（`kind: "hole"`）に中心・法線・直径（平均）・
  面積・周長・円らしさ（`circularity`、円で 1）・平面からのずれ（`planarity`）・周りの面と、B-rep では縁のエッジの ID（`edges`）で入る。
  検出（`src/cad/topology.py`、サブプロセスの `run_cad.py` が形をビューア用データにした後に呼ぶ）は表示用の三角形から行う:
  辺ごとに両側の三角形を組にし（同じ面の中は頂点の番号で、面をまたぐところは同じ位置の辺で、三角形が辺の反対側にあるものだけ）、
  組にならない辺を境界とする。ほぼ同じ面が 2 枚重なっている（フィレット無しのデータとフィレット後のデータが重なっている等）ところは三角形が
  辺の同じ側にあるので組にせず、重なった面はそれぞれの縁を持つ（以前はすべてつながったとみなされ、外周も穴も見つからなかった）。
  トポロジートレランス（`[cad_viewer] hole_topology_tolerance`、既定 0.1mm）以内で平行に向かい合い、面が反対側にある境界の辺どうしは
  「つながっている」とみなして除く（縫い合わせていない面の境目・分け方の違う境目。許容差より細い切れ込み・小さい穴も穴にしない）。
  残った境界をループにつなぎ（途切れた端が許容差以内なら橋渡し。同じ点から何本も出るときは同じ面の辺を先にたどる）、
  面のまとまり（上の組と突き合わせでつながった面。B-rep のエッジの共有は使わない）ごとに、まとまりの外接箱の端（厚みのある向きの 2 か所以上）に
  届くループのうち、届く端が多く外接箱の大きいものを外周として除き、残りを穴とする（両端の開いた筒では片方の口が外周になる。
  外周の線が途切れて閉じないとき・箱の 1 面に穴があるだけの形では外周を作らず、穴を外周にしない）。`model.holes` に穴の数・許容差・外周の数と、
  直径・法線でまとめた件数（12 グループまで）を返す。ビューア用データでは `holeList`（穴の情報）と `holes`（縁の線分・`ranges`）、
  面ごとのまとまりの番号 `faceComponents`（閉じた形にも入る。「連続面」に使う）と、隣り合う面の組とその境目の折れ角 `faceAdjacency`
  （`{"faces": [面a, 面b, …], "angles": [度, …]}`。頂点の法線〔`analysis.normals`〕があればその向きの差、無ければ境目の三角形の向きから求め、
  面の組ごとに境目の辺の中央値にする。「連続面」の「折れ角 ≤」に使う）。
- **外周**: 上の検出で外周とした縁（つながった面のまとまりごとに 1 本）は、選ぶ種類「外周」（「穴」の隣）で確かめられる。
  「外周」のモードでは外周を濃い黄色で描き、線の近くにマウスを乗せると水色、クリックで 1 本ずつ選ぶ・外す（向きでまとめる動きは無い）。
  隙間がトポロジートレランス以下の面どうしは 1 本の外周で囲まれるので、つながったと判定されたかを目で確かめられる。選んだ外周は
  選択結果ファイルに `kind: "outer"` で、穴と同じ項目（中心・周長・周りの面・B-rep では縁のエッジ等）で入る。ビューア用データでは
  `outerList` と `outers`。
- **ソリッド・閉じたメッシュの穴・外周**: 境界の辺の無い閉じた形でも、認識した穴（`features`。下の「丸以外の穴・閉じたメッシュの穴」）の
  口の縁を「穴」、穴の口がある平らな面の外側の輪郭を「外周」として、同じ「穴」「外周」のモードで選べる（`closedShape: true`。開いた形の
  穴・外周の後ろに並ぶ）。通し穴は表と裏の 2 つの口があり、重なって見えるときは手前の口を拾う。穴の口は形と大きさ（丸は `diameter`、
  丸以外は `shape`・`width`・`height` 等）・`feature`（穴の ID）・`through` を持ち、マウスを乗せると「穴 □20×10 通し」のように出す。
  B-rep では口・外周の上のエッジ（`edges`）も付く。基準穴に拾うと、その穴の形で取る。
- **縫合**: 「穴」「外周」のモードの「縫合 ±」に縫合トレランス（既定 `[cad_viewer] sew_tolerance` = 0.5mm）を入れて「縫合」を押すと、
  上の突き合わせを、別の面の境界の辺どうしに限って縫合トレランス以内まで広げて穴・外周・面のまとまりを求め直す（縫い合わせていない面の
  離れが穴・外周になるのを防ぐ。1 つの面の中の穴・細い切れ込みは縫合トレランスより小さくても消さない。複数の面にまたがり幅が縫合トレランス
  以下で残ったループは隙間として除く）。形のファイル自体は縫い合わせない（面・エッジの ID と「保存」で書き出す形は変わらない）。
  求め直しはアプリの action_callback `cad_viewer_sew`（`src/tools/cad_viewer.py` の `sew_viewer_data`）が、開いたときのビューア用データを
  サブプロセス（`src/cad/run_cad.py --topology`）に渡して行い、結果の穴・外周・面のまとまりだけをブラウザへ返す。穴・外周の ID が変わるので、
  選んでいた・隠していた穴・外周は外す（元に戻すの履歴からも）。「縫合を解除」で縫合トレランス 0 に戻す。縫合すると確定・閉じるときに
  ビューア用データを自動で保存し（`viewer_data`）、`model.holes` に `sew_tolerance` が入る。トレランスはモデルの対角線の 1/10 まで。
  `[cad_viewer] sew_on_open = true` なら開いたときに縫合しておく（キャッシュのキーにも入る）。
- **連続面**: 面のモードで「連続面」を押すと、選んでいる面（穴・外周・部品を選んでいればその周りの面・その部品の面）とつながっている面
  （`faceComponents` が同じ面。エッジ・トポロジートレランス・縫合でつながる面）の、見えている面をすべて選ぶ。`faceComponents` の無い
  前の版のビューア用データでは、エッジを共有する面をたどる。「折れ角 ≤」にチェックを入れると、境目の折れ角（度。0 = 滑らかにつながる、
  90 = 直角に折れる。`faceAdjacency`）がその角度以下の隣の面だけをたどる（フィレット・接する曲面のつながりだけを選ぶとき等）。初めの値は
  `[cad_viewer] connected_face_angle_deg`（既定 0 = 初めはチェックを外し、角度によらずつながった面をすべて選ぶ）。`faceAdjacency` の無い前の版の
  ビューア用データでは欄を出さない。
- **PMI 表示**: STEP の PMI があるとき「PMI 表示」（既定でオン。モデルの組ごとに前回の状態を戻す）で、寸法・幾何公差・データムを 3D のラベル（寸法は青、幾何公差は緑、データムは茶）で出す。
  ラベルは指す面の中心・エッジの中ほど・部品の面の中心の平均の点から、モデルの中心から外へ向かう向きに引き出し線で離して出し、回転・拡大に
  ついていく（`CadScene.setPmiLabels`。HTML の文字と SVG の線を重ねる）。指す要素がすべて隠れているラベルは出さない。ラベルのクリックで
  パネルの PMI の一覧と同じく指す要素を選んで寄せる。指示付きで確定したときの画面にも入る。寸法線・矢印の形（PMI の表示用の形状）は描かない。
  数値を持たない図形だけの PMI（NX が AP214 で書く注記等。文字も引き出し線も POLYLINE の線分）は、その線分を描く。POLYLINE は OCCT では
  次数 1 の B-spline の 1 本のエッジになるので、節点（＝元の頂点）を必ず通して折れ線にする（`src/cad/step_xcaf.py` の `_graphic_params`。
  以前は 16 等分していたため頂点を通らず、字形の角が丸まって潰れ、文字として読めなかった）。
- **座標系（ローカル AXIS）**: モデルの中に、1 点から互いに直交して伸びる長さ 100・200・300 の直線（`[cad_viewer] local_axis_lengths`。X・Y・Z の順）が
  あれば、それをローカル座標系として見つけ（共有する端点が原点、各線の先への向きが X'・Y'・Z'）、ツールバーの「座標系」でワールドと切り替えられる。
  長さと端点の一致は `local_axis_length_tolerance`（既定 0.1）、直交は `local_axis_angle_tolerance_deg`（既定 0.5 度）以内で見る。直線のエッジから
  探すので B-rep（STEP・IGES・BREP・DXF・CadQuery コード）で使える（STL には線が無い）。同じ直線の上で端と端がつながる線も 1 本とみなす
  （IGES の面の縫い合わせで、重なった別の線の端点の位置で 100 の線が 50 + 50 に分かれていても見つける）。ローカルにすると、原点に X'・Y'・Z' の軸を描き、
  視点のボタン（`XY+'` 等）・左下の軸・ホバーや選択中の座標・計測の ΔX'・ΔY'・ΔZ' がその座標系になる。確定すると戻り値に `local_axis`
  （原点と単位ベクトル、変換式 local = [x·(p−o), y·(p−o), z·(p−o)]）が入り、選択結果ファイルの各要素と計測に、点・向きをローカル座標にした
  `local` を添える（元のワールド座標の値はそのまま）。3 本が左手系なら選択肢に「（左手系）」と出し、AI へも注意を返す。見つかった座標系は
  `model.local_axes`（5 件まで）にも入る。比較モードでは、比較モデル（② ③ ④）の中の 3 本の線で決まる座標系も、位置合わせ後の ① の座標に動かして
  「座標系」の一覧の後ろに「② ローカル #1」のように並べる（確定すると `local_axis` に `model` が入る。ビューアは動かした原点・向きを `local_axis_def` で送る）。
- **保存（💾）**: 押すと小さな窓が開き、書き出すモデル（① か比較モデル ②③④）と形式を選んで「書き出す」（「キャンセル」・Esc・窓の外のクリックで書き出さずに閉じる）。作業フォルダ（書き込めなければ
  このスレッドの `_tmp_` フォルダ）の `<元のファイル名>_edited_<日時>.<拡張子>`（②③④ は `_aligned_`。位置合わせしない書き出しは `_export_`）に
  書き出して `@N` に登録し、チャットにそのダウンロードボタンを出す（LLM の `provide_download` を待たない。`cl.File` は送った時点の中身を持つため、
  上書きのたびに出し直す）。ビューアは閉じず、同じビューアで同じ組（モデル・形式・位置合わせ）を何度押しても同じファイルを上書きする。
  形式が STEP のときは「STEP の版」（自動・AP203・AP214・AP242。既定は `[cad_viewer] step_write_schema`）を選べ、自動以外ならファイル名の末尾に版を付ける
  （例 `_edited_<日時>_AP214.step`。版ごとに別のファイルになる）。
  形式は元の形式で選べるものが決まる（`src/cad/export_model.py` の `export_formats`。サブプロセス `src/cad/run_cad.py --export` で動かす）:
  B-rep（STEP・IGES・BREP・BIN・CadQuery コード）は STEP・IGES・STL、DXF は DXF・STL、STL は STL だけ（メッシュは正確な曲面を持たないので
  STEP・IGES にはできない。頼まれたら理由を返す）。IGES は XCAF の文書を `IGESCAFControl_Writer` で書く（色・名前付き。PMI は書かない）。
  STL は表示用の三角形（隠した部品の三角形は入れない。面の色を VisCAM / SolidView 方式で付ける）。
  ②③④ は「位置合わせ後の位置で書く」（既定でオン）なら、今の位置合わせの変換（そのモデル → ①）で動かした位置で書く（STEP・IGES は
  全体を 1 つの配置で動かし、STL は頂点を動かす。DXF は動かせない）。②③④ の色・表示の変更は書かない。既定の形式（形式を選ばないとき・AI の `save`）:
  - STEP・IGES・BREP・バイナリ BREP・CadQuery コード → **STEP**。形は元のファイル（コードのときはビューア用データを作ったときに隣に書いた
    `.brep`）から読み直し、部品の名前・部品の色・面の色（部品の色と違う面だけ）を付ける。隠した部品は含めない。
  - DXF → **DXF**。元のファイルの写しのレイヤーの色を変え、隠したレイヤーを非表示（見せたレイヤーは表示・フリーズ解除）にする。DXF は面ごとの色を持てないので、面の色の変更は書かない。
  - STL → **色付きバイナリ STL**（VisCAM / SolidView 方式。面＝平面領域ごとの色。色の無い面は色なし）。
  書き出したファイルの `@N` はツールの戻り値の `notes` で LLM へ伝える。書き出したファイルはそのまま `file_path` に渡して開き直せる。
  ボタンはアプリの action_callback `cad_viewer_save`（`src/tools/cad_viewer.py` の `save_viewer_edits`）を呼び、そのビューアが回答待ちの間だけ受け付ける。
- **法線（面の表裏）**: ツールバーの「法線」を押すと右のパネルに「反転」「そろえる」「裏面を色分け」が出て、これでデータ（① 基準モデルと比較モデル ②③④）の面の表裏を変える（B-rep の面・STL の平面領域が単位）。
  「反転」はクリックで選んだデータ（そのデータの面・エッジ・部品などを 1 つでも選んでいれば、そのデータ）の面すべての表裏を逆にする。
  「そろえる」は読めたデータすべて（① ②③④ それぞれ）で、隣り合う面と表裏がそろうように面を反転する: 面の境目の辺を、両側の三角形がどちら向きに回るかで
  比べ（そろっていれば共有する辺を逆向きに回る。トポロジートレランスと、縫合していればその縫合トレランス以内の隙間の辺どうしも組にする）、辺の長さで
  重みを付けた投票で面の組ごとに「同じ／逆」を決め、確かな組から順に面のまとまりの向きを決める（`src/cad/normals.py`）。面の選択は使わず、
  閉じた形は外向き（符号付き体積が正）、開いた形は面積の多い側に合わせる。逆向きにそろったデータは、そのデータをクリックして「反転」を押す。
  「裏面を色分け」をオンにすると、面の裏側（法線と反対の側）から見える所を灰色で描く（ビューアは両面を描くので、法線の向きを
  目で確かめるため）。ゼブラ・曲率・偏差などの解析の表示中も、裏面はこの灰色を優先する。反転は三角形の回り方・頂点の法線・主曲率（符号と大小）・面の情報の法線・円柱面の `concave` に当て、ビューア用データの
  `edits.normal_flips`（元のファイルに対して反転している面の ID）に残す。「保存」は STL なら三角形の回り方のまま、STEP・IGES なら B-rep の面の
  向き（`TopAbs_Orientation`）を逆にして書く（元が STEP のときは XCAF の部品の定義の形を置き換える。何回も使う部品はすべての配置に効く）。
  閉じた立体や縫い合わせた殻の一部の面だけを逆向きにしたファイルは、読み込む側（Open CASCADE を含む多くの CAD）の修復で向きがそろえ直される
  ことがある（殻全体の反転・向きのそろえはそのまま残る）。反転した後の偏差・曲率の「① との差」は、次に位置合わせ・計算をしたときに新しい向きで
  求める。ボタンはアプリの action_callback `cad_viewer_normals`（`src/tools/cad_viewer.py` の `normals_viewer_data`）を呼ぶ。右のパネルの AI は
  `normals {mode: flip|unify, models: [0〜3]}`（models は反転するデータ。0 = ①、1〜3 = ②③④。省くと選択中の要素のデータ）・`back_faces {on}` で同じことができる。
- **スクリーンショット**: 下の「スクショ」で、今の画面（PMI・計測・値の吹き出しの文字を含む）を画面の大きさのまま（長辺 4096 ピクセルまで）PNG にし、
  作業フォルダ（書き込めなければこのスレッドの `_tmp_` フォルダ）の `<元のファイル名>_screenshot_<日時>.png` に保存して `@N` に登録し、
  チャットにダウンロードボタンを出す（ビューアは閉じない）。撮ったものは確定・閉じたときにツールの戻り値の `notes` で一覧（`@N` とメモ）を
  LLM へ伝えるので、レポートや説明の画像に使える。右のパネルの AI は `screenshot {label}` で視点・表示を整えてから撮れる（label は何を撮ったかのメモ）。
  ボタンはアプリの action_callback `cad_viewer_screenshot`（`src/tools/cad_viewer.py` の `save_viewer_screenshot`）を呼ぶ。1 つのビューアで 200 枚まで。
- **前に開いたときの状態を戻す**（`frontend/src/components/cad/viewerMemory.ts`）: 視点・解析の表示とその設定（ゼブラ・曲率・偏差・
  3 点ゲージ・砥石・カラーマップ・値の吹き出しの設定）・画面分割と画面ごとのモデル・比較モデルの表示と色と不透明度・面／エッジ／頂点の表示・
  原点の軸・PMI・左のパネル・選ぶ種類・穴や連続面の設定・位置合わせの欄の設定・AI のパネルを、モデルの組（① と ②③④ のファイル）ごとに
  ブラウザの localStorage に覚え（変えて 0.6 秒後・3 秒ごと・閉じるとき・ページを離れるとき）、同じ組をもう一度開いたら描けた時点で戻す
  （誤って閉じても設定し直さずに済む）。形の要約（大きさ・要素の数）が同じときは、データム・座標系・選択した面のみ・位置合わせ（開いたときの
  位置と違うモデルだけ。backend の `cad_viewer_align` の method `transform` でその変換に置いて偏差を求め直す）も戻す。選択・色の変更・
  隠した要素は戻さない（確定すると AI への答えに入るため）。40 組まで（古いものから消す）。CadQuery のコードから作った形は覚えない。
- **大きなモデルの描画**: 描くのは視点・表示が変わったときだけ。表示しているモデルの三角形が合計 150 万（ゼブラ・カラーマップでは 75 万）を
  超えると、視点を動かしている間だけ描画の解像度（ピクセル比）を 1（600 万超は 0.75）に下げ、止まって 0.2 秒後に元へ戻して描き直す。
  マウスを乗せたときの当たり判定（three.js の Raycaster はすべての三角形を調べる）は 1 フレームに 1 回・最後の位置だけで行い、前の判定が
  30ms を超えたときはマウスが止まってから 80ms 後に行う。浮かせ・選択で変わった色は、変わった面の頂点の範囲だけを GPU へ送り直す
  （`CadScene.ts` の `DirtyRanges`。以前はそのたびに 80 万頂点の色をすべて送っていた）。
- **ビューア用データの自動保存**: 色・隠した部品・種類ごとの表示を変えて「閉じる」と、変更を反映したビューア用データを
  このスレッドの `_tmp_` フォルダの `cad_view_edited_<日時>.json` に自動で書き、戻り値の `viewer_data`（閉じたときはエラー文の後ろ）で LLM へ渡す。
  色は面の `color` と三角形の頂点色の両方、隠した部品は `viewState`、変更の一覧は `edits.color_changes` に入るので、`file_path` に渡すと閉じたときの見た目で開き直せる。

**形を数値で確かめる**: AI CAD の先行事例（agentcad・build123d-mcp 等と、その比較調査）では、「形が違うのに成功と報告する」失敗が最も危険で、
画像での確認は B-rep の厳密な検査より人の判断と一致しにくく、トークンも多く使うとされた。そこで B-rep の形には、絵より先に数値を返す。

- **形の検査**（`model.check`、`src/cad/export_mesh.py` の `check_shape`）: ソリッド・シェルの数、正しい B-rep か（`BRepCheck_Analyzer`）、
  面 1 つにしか属さないエッジの数（`openEdges`。閉じたソリッドなら 0。退化したエッジ・継ぎ目は数えない）、体積・表面積、気づいた点（`warnings`。
  正しくない B-rep、閉じていないソリッド、部品が 1 つなのにソリッドが複数＝ union でつながっていない、等）。
  正しい B-rep かの検査は、読み込んだ CAD ファイルの面が 5000（`BREP_CHECK_MAX_FILE_FACES`）を超えると省き、`valid: null` と
  `validSkipped`（理由）を返す（1 万面あたり 10 秒ほどかかるため。CadQuery のコードで作った形は面の数によらず検査する）。
- **大きなファイルの読み込み時間**: 変換はサブプロセス（`src/cad/run_cad.py`）で行い、その間チャットに「3D ビューアのデータを準備しています…」を出して、
  ビューアを出す前に消す。部品 190・面 1.7 万の STEP（65MB）で約 70 秒（うち STEP の読み込み〔OCCT の Transfer〕が約 30 秒）。
  時間のかかる処理は、エッジ・頂点の隣接（面・エッジごとの小さな索引から逆に引く。`_adjacency`）、面の面積と重心（1 回の積分で両方）、
  分割の細かさの目安にする大きさ（面が 2000 を超えると頂点の外接箱。`_diag`）、表面積（面ごとの合計）、PMI の対象の照合（指す形の中身の一覧を 1 回だけ作る）を
  速い方法にしてある。STL（スキャンのような面の多いメッシュ）は、頂点の溶接（`np.unique(axis=0)` の代わりに列ごとの lexsort。`src/cad/unique_rows.py`）・
  平面領域分け・数値の丸め・境目の集計をまとめて計算する。数百 MB になるビューア用データの JSON の読み書き（サブプロセスの書き出し・アプリの読み直し・
  パッケージ作成）は、meteorjson（orjson の互換フォーク）があれば使う（`src/cad/fastjson.py`。無い Python では標準の json で同じ値を書く）。75 万三角形のスキャン STL で、
  変換が約 30 秒 → 約 20 秒、パッケージ作成が約 3.5 秒 → 約 1 秒。変換中に画面を再読み込みすると、出てきたビューアが新しい画面に届かないことがある。
- **キャッシュ**（`src/cad/viewer_cache.py`）: CAD ファイルから作ったビューア用データを `[cad_viewer] cache_dir`（既定 `${common_data_dir}/cad_cache`）に
  取っておき、同じファイルを同じ設定でもう一度開くときは形を読み直さずに使う（会話の `_tmp_` フォルダへ写してから使うので、自動保存が
  キャッシュを書き換えることはない）。キーはファイルの絶対パス・サイズ・更新時刻、三角形化の設定、`compare_with` のファイルの同じ情報
  （ビューア用データなら、それが指すモデルファイルの情報も）、変換のコード（`src/cad/*.py`）の中身のハッシュで、どれかが変われば作り直す。
  合計が `cache_max_mb`（既定 2048）を超えたら使った時刻の古いものから消す（0 以下でキャッシュを使わず、溜まっていた分は本体の起動時に消す）。CadQuery コードから作る形はキャッシュしない。
  比較モデルのある表示で偏差を測る ① の細かい三角形（下の「比較モデルとの偏差」）も、同じ置き場に `.npz` で取っておく。
  比較モデルのある表示では、① ② ③ ④ を合わせて位置合わせ・偏差まで足したビューア用データも同じ置き場に取っておき（キーは ① のキーに、
  比較モデルのファイルのパス・サイズ・更新時刻、位置合わせの方法、偏差の設定を足したもの）、同じ組をもう一度開くときはサブプロセスを 1 つも動かさない。
  キーはファイルの中身のハッシュではなくサイズ・更新時刻で見る（数百 MB のファイルの中身を毎回読むと、それだけで数秒かかるため。
  中身が変われば普通は更新時刻が変わる）。
  エッジの線は、曲線を細かさの目安（`min_mesh_size`）より短い線分には分けない（`GCPnts_TangentialDeflection` の最小の長さ）。
  穴の多い板（面 692・穴 682）で、ビューア用データが 162MB → 5.2MB、初めの変換が 17 秒 → 9 秒になった（以前はエッジの座標が 157MB あった）。
- **穴・ボス**（`model.features`、`src/cad/features.py`）: 円柱面の内向き・外向き（面の情報の `concave`）から、内向きの円柱を穴、外向きをボスとし、
  同じ軸・同じ半径でエッジを共有する面を 1 つにまとめる（1 周を覆うものだけ。フィレットは数えない）。穴の端の円の先の面がその円に収まれば
  （底面・ドリルの先）止まり穴、両端とも開いていれば通し穴。要約は種類・直径・深さ・通しかどうかでまとめた件数（12 グループまで）で、
  1 つずつの軸・面はビューア用データの `features`、面の情報には属する特徴の ID（`feature`、例 `hole:3`）が入る。ビューアは面にマウスを乗せると
  「穴 ⌀5 通し」のように出す。座ぐりの大きい方の穴は、深さ＝座ぐりの深さの止まり穴として出る。
- **丸以外の穴・閉じたメッシュの穴**（`src/cad/profile_holes.py`）: ソリッド（B-rep）と閉じた STL の両方で、平らな面の内側の輪郭を
  穴の口とし、口の法線に平行な壁をたどって穴にする（壁の法線が軸の方を向くものだけ。ボスは出さない）。口の輪郭の形は
  丸（`circle`・`diameter`）・四角（`rectangle`・`width` ≥ `height`）・角 R の四角（`roundedRectangle`・`cornerRadius`）・
  正 5〜8 角形（`polygon`・`sides`・`acrossFlats` 対辺・`acrossCorners` 対角）・その他（`other`・外接長方形の大きさ）に分け、
  `shape`・`xDirection`（形の x の向き）・`inscribedDiameter`（中心に置ける一番大きい円の直径）を持つ。底（口の輪郭の中に収まる面）が
  あれば止まり穴。B-rep の丸穴は上の円柱面の認識のまま（重ねて出さない）。要約は形と大きさごとにまとめ、ビューアは「穴 □20×10 通し」
  「穴 ⬡6 S13.856 通し」のように出す。面取り・テーパーのある口（壁が軸に平行でない）は扱わない。
- **ダイジェスト**（`model.digest`）: 面・エッジ・頂点の並びと形の要約から作る 16 桁の値。要素の ID は並び順なので、形が変わると同じ ID が
  別の要素を指す。LLM には、ID はこのダイジェストの形でだけ有効で、形が変わったら形の情報やセレクタで探し直すよう伝える。

**前の版との比較**（`compare_with`、`src/cad/compare.py`）: 前の版（STEP・IGES・BREP・BIN、またはそれらのビューア用データ。CadQuery コードの
ビューア用データは隣に残した `.brep`）を渡すと、戻り値に `diff` が入る。閉じたソリッドどうしなら B-rep のブール演算で共通の体積・増えた体積
（新 − 旧）・削った体積（旧 − 新）を求め（共通 + 増えた分 = 新、が成り立たなければ注意を付ける）、穴・ボスの数の増減（変わったグループだけ）、
ソリッドの数・大きさ・要素の数の変化、ID がそのまま使えるか（`ids_unchanged`）、気づいた点（体積がまったく同じ＝変更が効いていない、
ソリッドの数が変わった、新しい形が正しくない B-rep、等）を返す。ビューアでは増えた部分を緑・削った部分を赤の半透明で重ね
（「差分」ボタンで切り替え）、重ね表示の三角形は LLM への戻り値に入れない。STL・DXF とは比べられない。
ツールの説明で LLM に、(1) 寸法が足りなければ推測せず `ask_user_choice` で聞く、(2) コードで形を変えたら `compare_with` で前の版と比べ、
`model.check` と `diff` の数値で確かめてから完了と言う、(3) 意図しない変化は 2 回まで直し、それでもだめなら利用者に相談する、を指示している。

**表面の解析（ゼブラ・曲率）**（`src/cad/analysis.py`・`frontend/src/components/cad/surfaceShading.ts`）: ツールバーの「ゼブラ」「曲率」で
面の表示を切り替える（もう一度押すと通常の表示）。表示はブラウザのシェーダーで行い、AI への戻り値は変わらない（`model.curvature` に概要だけ）。

- **ゼブラ**: 視線の反射の向きが仮想の照明のどこに当たるかで白黒の縞を描く。照明は「ドーム」（球のドームに描いた平行な縞。一般的なゼブラ）、
  「円筒」（モデルを囲む半径＝モデル半径の 3 倍の筒の内側に並んだ蛍光灯）、「平面」（一辺＝モデル半径の 8 倍の正方形のパネルに平行に並んだ蛍光灯）。
  円筒・平面は「水平」「垂直」で蛍光灯の並べ方を切り替える。水平の円筒は横向きのトンネルの天井と壁（外観検査の蛍光灯の映り込み。真下 ±30 度は床で暗い）、
  垂直の円筒はモデルを囲む縦の筒。筒の中からの反射は必ずどこかに当たるので、どの向きの面にも縞が出る。平面はパネルに当たらない反射は暗い。
  縞が画面の 1 ピクセルより細かく詰まるところは、ちらつかないよう平均の明るさに寄せる。
  「ぼかし」を押すと白と黒の境界をなだらかな明暗にする（すりガラス越しの蛍光灯のような見え方。縞の位置は変わらない）。「ぼかし量」（0.05〜1）は
  境界ごとの移り変わりの幅を、明るい帯と暗い帯の狭い方の幅に対する割合で決める（1 で帯の真ん中まで移り変わり、幅 0.5 なら正弦波に近い明暗）。
  ピッチ・幅（明るい部分の割合）・X／Y／Z 回転（度。X → Y → Z の順。ドーム・円筒はモデルの中心、平面は合わせる点（パネル中央か最下段の蛍光灯）の周りに回る）を変えられ、
  照明を「モデルに固定」（既定。ワールドの +Z を上、−Y を手前にした部屋の照明。回転の軸はワールドの X・Y・Z）か「視点に固定」（回すと縞が流れる。
  回転の軸は画面の右・上・手前）にできる。平面は、パネルの「合わせる点」を基準点からの X・Y・Z の距離（モデルの単位。軸は回転と同じ）の位置に置く。基準点は既定で原点で、
  「基準点」を押してモデルの面・エッジ・頂点の上をクリックすると、その点に変わる（回転中心の指定と同じ操作。「原点」で戻す。Esc でやめる）。
  合わせる点は「パネル中央」（既定）と「最下段の蛍光灯」（いちばん下の蛍光灯の中央。垂直に並べたときは蛍光灯の下端＝パネルの下辺の中央）の 2 択（ラジオ）から選べ、
  最下段にすると床からの高さで置きやすい。蛍光灯の並びは本数でなくピッチ（間隔）で決める: 平面・円筒はモデルの単位で、基準の 1 本
  （平面は合わせる点 = パネル中央か最下段の蛍光灯。最下段のときはパネルの下辺からピッチの半分の高さ。円筒は水平なら天井、垂直なら手前の向き）
  からその間隔で並べ（円筒は筒〔半径 3R〕の周りに沿って測る）、ドームは緯度の度で赤道に 1 本を置いて並べる。既定は平面のパネルの高さの
  既定を 12 等分した間隔、ドームは 15°。前の版で保存した設定（本数）は読むときに間隔に直す（`surfaceShading.ts` の `migrateZebra`）。
  「ドラッグで調整」を押している間は、光源を回す中心（平面は位置を合わせる点、ドーム・円筒はモデルの中心）に、回転・位置の欄と同じ
  X・Y・Z の軸（赤・緑・青）のギズモを出す（押すと「光源を表示」もオンになる。Esc でやめる）。輪をドラッグするとその軸の周りに回し
  （X／Y／Z 回転の欄に入る）、平面の光源では矢印をドラッグするとその軸に沿って動かす（基準点からの X・Y・Z の欄に入る）。つかんだ点が
  マウスに付いてくるように量を決める。ギズモの外のドラッグ・クリックはふつうの視点の操作・選択になる。範囲選択・回転中心・計測を選ぶと終わる
  （`frontend/src/components/cad/zebraGizmo.ts`・`CadScene.setZebraLightDragging`・`surfaceShading.dragZebraLight`）。
  距離の既定は手前（モデルに固定なら −Y、視点に固定なら Z）にモデル半径の 3 倍。パネルは照明の手前の向きを法線にして向く。
  「光源をリセット」で、回転・基準点・距離をこの既定値に戻す（照明の形・縞の設定はそのまま）。
  **保存した設定**（ゼブラの設定の先頭の行）: 今の視点（カメラの向き・位置・拡大・回転中心・「回転中心」で指定した点・投影を固定したときの姿勢）と
  ゼブラの設定一式（照明の形・縞・回転・基準点・距離・大きさ・固定・艶・ぼかし・境界線）に名前を付けて「保存」し、一覧から選ぶとその状態に戻す
  （「適用」で選んでいるものにもう一度戻す、「削除」で消す。同じ名前で保存すると確かめてから上書きする）。ビューアの要素は会話の履歴に残らないので、
  設定はチャットのファイルや作業フォルダではなく、サーバーのユーザーごとのファイル `[cad_viewer] views_dir`（既定 `${common_data_dir}/cad_views`）の
  `<ユーザー>.json` に置く。ブラウザはアクション `cad_viewer_views`（`app.py` → `src/tools/cad_viewer.py` の `viewer_views`、保存は `src/cad/saved_views.py`）で
  一覧・保存・削除し、AI は通さない（ダウンロードも要らない）。一覧は自分だけのもので、会話・作業フォルダをまたいで使える（1 人 200 件・名前 80 文字まで）。
  位置と長さは保存したときのモデルの中心と半径と一緒に持ち、当てるときに今のモデルの中心と半径に直す（`frontend/src/components/cad/savedViews.ts`）。
  同じモデルならそのまま戻り、別のモデルでは大きさの比で同じ向き・同じ照明の当たり方になる（基準点も中心からの比で移る）。一覧にはモデルのファイル名も出す。
  縞が切れる＝段差（G0 の不連続）、折れる＝接線の不連続（G1）、曲がり方が急に変わる＝曲率の不連続（G2）。
  「光源を表示」（「ドラッグで調整」の上の行のチェックボックス）をオンにすると、照明の形（ドームは半径 3R の球、円筒は半径 3R・軸に沿って ±4R の筒、平面は一辺 8R のパネル。R はモデル半径。形そのものはごく薄く）と、
  その上の蛍光灯（明るい縞）の中心線・軸の向き（矢印。平面はパネルからモデルへ。平面は基準点の印と、基準点からパネルの中心への線も）を 3D 空間に重ねて描く（`ZebraLightGuide`。線はモデルと同じシェーダーの式
  （`ZEBRA_LINES` を定義して帯の代わりに中心線にする）で描くので、ピッチ・幅・回転・位置・固定の切り替えがそのまま映る。幅のある帯はモデルを隠すので描かない）。
  全体は縮小すると見える。モデルの縞が隠れないよう、手前側の線は薄く、奥側の線は濃く描く。
  「投影を固定」を押すと、押したときのカメラの姿勢を覚え、縞の反射（と視点に固定した照明）をその姿勢で計算し続ける。視点を回しても縞は面に
  貼り付いたまま動かない（陰影・艶のハイライトは今の視点のまま。`updateSurfaceUniforms` の `frozenQ`・シェーダーの `uReflEye`）。切ると今の視点に戻る。
  「艶」のキーライト（視点に固定。既定は左上手前）は「艶の光源 °」で、画面の中心を通る視線の軸の周りに回せる（既定の位置から反時計回りの角度。
  -180〜180。モデルの中心からの距離・手前への傾きは変えない）。視線からの傾きは「艶の光源の傾き °」（0〜85、既定 49）で変える。
  艶のハイライトは光の向きと視線の中間を向いた面に出るので、回転では画面の正面を向いた面の光り方は変わらない。正面を向いた平らな面に
  ハイライトを出すには傾きを小さくする（0 で見ている人の後ろから正面に当てる）。AI は `gloss_light_tilt_deg`。
  「艶の拡散光」（0〜1、既定 0.4。AI は `gloss_diffuse`）で、光源の側を向いた面ほどランプで照らしたようになだらかに明るくする（鏡のハイライトは
  光を目に跳ね返す向きの面にしか出ないため、斜めを向いた広い面はこちらで明るさが変わる。縞の明暗を潰さないよう暗い所ほど多く足す。0 で鏡のハイライトだけ）。艶がオンで「光源を表示」か「ドラッグで調整」のとき、画面の中央（光は視点に
  固定なのでモデルには付いて行かない）に外周の円（3D 表示の短い辺の 35%。傾きによらず同じ大きさ。橙の 2px の帯に暗い縁取りを敷き、明るい背景でもモデルの上でも見えるようにする）と光源（黄色の玉）を描く。玉は光源が動ける球の上にあり、
  画面の上では中央からの向きが回転、中央からの距離が傾き（外周の円の半径に対する割合が sin）を表す。「ドラッグで調整」の間は玉をドラッグすると
  回転と傾きが両方変わる（トラックボールと同じ。中央 = 正面から当てる、外周に近いほど横から当てる。`GlossLightGizmo`）。
  外周の円の右横には拡散光の縦線（青の帯）と青い玉（下端 = 0、上端 = 1）を描き、「ドラッグで調整」の間は玉を上下にドラッグすると、向きとは別に拡散光の強さが変わる。ビューアの AI は `zebra` 操作の `gloss_light_deg` で同じ角度を指定する。
  画面分割で ② ③ ④ を映す画面があるときは「① の境界線を重ねる」が出る。オンにすると、その画面を描いた後に奥行きを消して ① の面の奥行きだけを描き、
  同じ奥行きのところに ① の縞の白と黒の境界線（「線の色」で変えられる。既定は赤。「線の太さ (px)」は画面の CSS ピクセルで 0.5〜10、既定 0.5。
カラーマップに重ねる境界線と共通）を重ねる（`ZebraBaseLines`。シェーダーは `ZEBRA_EDGES` を定義して
  帯の代わりに境界線にする）。① の面が ② ③ ④ の奥でも手前でも、① の見える面の線が出るので、線と縞のずれで面の違いが分かる。
- **ゼブラ重ね**: 曲率・偏差・3 点ゲージ・砥石のカラーマップの設定の行の「ゼブラ重ね」で、カラーマップにゼブラを重ねる。「縞」は暗い帯を暗くし
  （色は明るい帯で読む）、「境界線」は白と黒の境界に黒い線を引く。照明・ピッチ・幅・回転・固定などはゼブラの表示の設定を使う（`ScalarDisplay.zebraOverlay`）。
  重ねている間は「投影を固定」も出る。
- **曲率**: 平均曲率・ガウス曲率・最大／最小主曲率・曲率の大きさ（|k| の最大）を虹色のカラーマップで描き、右下に凡例を出す。符号は
  「外向きの法線に対して凸 = 正」（球の外面 +1/R、穴の内面 −1/R）。範囲は最小・最大の欄で変えられ、「自動」で値の分布の 2〜98% から決め直す
  （曲率の大きさ以外は 0 を中心にそろえる）。「±連動」（既定でオン。曲率の大きさ以外と偏差で出る）にしておくと、最小・最大の片方を
  変えたときにもう片方を 0 を挟んで同じ大きさにそろえる。マウスを乗せた点の値と曲率半径を下の行に出す。
  比較モデル（②③④）に ① からの偏差と曲率があるときは「単体」「① との差」を選べる。「① との差」は ② ③ ④ の各頂点の曲率から、
  今の位置合わせでその頂点に対応する ① の表面の点（① の表示用の三角形の最近点。三角形の中は頂点の主曲率を重心座標で補う）の曲率を
  引いた値を描く（① は灰色。範囲の「自動」は 0 を中心にそろえる）。対応する点（① の三角形の角 3 つと重心座標）は backend の
  action_callback `cad_viewer_curvature_ref`（`src/tools/cad_viewer.py` の `curvature_reference`、`src/cad/align.py` の `surface_corners_at`）が
  比較モデルごとに求め、位置を合わせ直すと取り直す（同じ位置なら前の結果を使う）。① の曲率はブラウザがその点で補うので、平滑化半径を
  入れたときも ① と ②③④ を同じ平滑化で比べる。AI の `curvature` は `diff` で切り替える。
  値（凡例・吹き出し・マウスの下の値）は有効 4 桁で、0.0001 未満は指数（`2.5e-7`）で書く（面ひずみレベルの曲率が 0 に丸まらないように）。
- **平滑化半径**（曲率の設定の行。既定 0 = 読み込み時の値のまま）: 0 より大きくすると、頂点ごとにその半径の中の面（法線が cos 0.7 以上
  そろう頂点）に 2 次曲面を重み付きの最小二乗で当てはめ、その曲面の主曲率で描き直す（3 点ゲージのピンと同じ当てはめ。外れ値を 1 回除く。
  `SurfaceSampler.curvatureAt`）。読み込み時の値は頂点の法線の差から求めるので、スキャン（ATOS 等）のノイズや FEM の結果の節点ごとの凹凸を
  そのまま拾い、2 階微分なので面全体が砂嵐のようになる（サンプルのスキャンで、平らな所の平均曲率のばらつきが ±95e-4 → 半径 5 で ±3e-4 ほど）。
  大きいほどならすが、小さな R や面ひずみもなまる（スキャンで 3〜8 程度）。値は解析点（半径の半分の間隔、面が大きいときは 12 万点ほどに収まる
  間隔）で求めてほかの頂点は補い、3 点ゲージと同じ Web Worker の組（`PanelComputePool.curvature`）で並列に回す（224 万頂点のスキャンで
  1 Worker 約 0.4 秒）。半径の中の頂点が 10 未満の頂点（要素の大きい所）は読み込み時の値のまま。結果は半径と形の組で 6 組まで覚える。
  ①②③④ のそれぞれに掛かる。「① との差」の ① 側（backend が ② の頂点ごとに求める ① の曲率）はならさないので、① がノイズの多い
  形のときは差にも残る。AI の `curvature` は `smooth_radius` で変える。半径はビューアの状態として覚える。
- **範囲外の色**: 曲率・偏差・3 点ゲージ・砥石のどのカラーマップでも、設定の行の「範囲外の色」（既定でオン）で、最大を超える値を明るいマゼンタ、
  最小を下回る値をかなり暗い青で塗る（色は「下」「上」で変えられる。オフなら範囲の端の色のまま）。凡例の両端にもその色の小さな箱を付ける。
- **値の吹き出し**: 曲率・偏差のカラーマップを出している間、色の付いた面をクリックすると、その点の値（曲率は曲率半径も、②③④ は
  モデルの番号付き）を引き出し線付きの吹き出しで 3D 表示に重ねる（`CadScene.setValuePicking`）。吹き出しは三角形と重心座標で覚え、描くたびに
  今の値・位置から読み直すので、曲率の種類の切り替えや位置合わせのやり直しにも追従する（値の無い表示では隠れる）。吹き出しのクリックで 1 つ、
  「吹き出しを消す」ですべて消し、カラーマップを消すとすべて消える。値の吹き出しのボタン（「数値ラベル」「範囲の最大値」「全モデルの値」
  「吹き出しを消す」）は、カラーマップを出している間だけ、上の選択モードの行（「連続面」「折れ角」の右に区切り線を挟んで）に出る。
  「数値ラベル」（既定でオン）「範囲の最大値」と選択モード（「通常」などの選択の種類・範囲選択）は 1 つの切り替えとして光り、
  値のモードを選ぶと範囲選択は切れ、選択モードのボタンを押すと値のモードが切れてクリックはふつうの選択に戻る。
  「数値ラベル」「範囲の最大値」の間は、どこをクリックしても面などを選ばず、マウスを乗せても要素を浮かせない（値を見ている途中で選択が
  崩れないように）。「数値ラベル」の間は 3D 表示の上のカーソルを値を拾う形（`cell`）にし、3D 表示の縁を青緑の破線で囲んで、下端の中央に
  モードの説明を出す（範囲の最大値は橙色の枠と十字のカーソル）。
  撮った画面（AI へ見せる画像）にも描く。
  比較モデル（②③④）があるときは「全モデルの値」（チェックボックス、既定でオフ）で、クリックした点と同じ場所のほかのモデルの値も出す（`CadScene.setValueLinked`）。
  同じ場所は、同じ視線（どの画面もカメラは同じ）の上で、クリックした点（① の座標）にいちばん近いそのモデルの面の上の点とする。画面分割では
  ほかの画面にもそれぞれ吹き出しを出し（1 つをクリックすると同じ場所の吹き出しをまとめて消す）、1 画面に重ねているときは見えているモデルの値を
  1 つの吹き出しに ①②③④ の順で 1 行ずつ並べる。オフならクリックしたモデルの値だけ（今までどおり）。
  クリックしたときに読み込んだすべてのモデルの同じ場所を覚え、出し方は描くたびに今の画面の分け方で決めるので、重ね表示と画面分割を
  切り替えると吹き出しもそれに合わせて出し直す（隠していたモデルを出したときもその値が加わる）。
  「範囲の最大値」（既定でオフ）をオンにすると（「数値ラベル」とは切り替えで、片方をオンにするともう片方はオフになる。
  どちらもオフならクリックはふつうの選択。範囲の最大値の間もクリックで値は出る）、左ドラッグが回転でなく枠を描く
  操作になり（範囲選択より優先。中ボタンのドラッグ・ホイールはそのまま）、枠に入った見えている面の頂点（奥に隠れたものも含む。範囲選択と同じ）を覚えて、
  ＋側（0 以上）のいちばん大きい値と −側のいちばん小さい（絶対値の大きい）値を、それぞれの頂点を指す吹き出しで出す（`CadScene.setValueRegion`）。
  片側しか無ければその側だけ（すべて 0 なら ＋側の 0）。値は描くたびに覚えた頂点の今の値から求め直す。「全モデルの値」がオンなら、ほかのモデルも
  同じ枠（同じカメラ）で頂点を覚え、重ね表示では側ごとに 1 つの吹き出しにモデルの値を並べ（若い番号のモデルの頂点を指す）、画面分割では画面ごとに出す。
- **値の求め方**: サブプロセスでビューア用データを作るとき、頂点ごとの法線（int16）と主曲率 k1 ≥ k2（float32）を `analysis` に入れる
  （頂点 1 つあたり 14 バイト）。B-rep は面ごとに OCP の `BRepLProp_SLProps` で三角形の頂点の UV での正確な値を求め（反転した面は法線と曲率の符号を
  反転）、求まらない特異点（球の極など）だけメッシュから推定する（`method` が `exact` / `mixed`）。STL は同じ位置の頂点をまとめ、三角形の頂点の
  法線の差から推定する（Rusinkiewicz 2004、`method: mesh`）。STL の表示用の法線は、つながる三角形のうち向きの差が 40 度以内のものだけを
  面積で平均する（箱の角のような折れ目は平らなまま）。`[cad_viewer] surface_analysis = false` で求めない（ボタンも出ない）。
  三角形 100 万個の STL で約 6 秒、B-rep は三角形化が 1〜2 割遅くなる。
- **大きなアセンブリを早く開く**: 同じ部品（同じ形を配置だけ変えたもの）の面・エッジの情報、三角形、体積は 1 個目だけ計算し、2 個目以降は
  配置の分だけ動かす（`src/cad/export_mesh.py` の `_Repeats`。拡大・鏡映の配置は直接求める）。STEP の製品の属性は、本文を正規表現で走査して
  要る実体だけを読む（`src/cad/step_p21.py` の `_ProductEntities`）。面が 2,000 以上の CAD（`src/tools/cad_viewer.py` の `_DEFER_TOPOLOGY_FACES`。
  比較モデル・`compare_with` の無い表示）は、穴・外周・面のまとまり・ローカル座標系（`src/cad/topology.py`）を求める前に開き（ビューア用データに
  `topologyDeferred`）、開いた直後に別のプロセス（`run_cad.py --topology` の `complete`）で求めて `cad_viewer_topology` でビューアへ渡す。求まるまで
  下の帯に検出中と出て、穴・外周の選択、「縫合」、「連続面」、ローカル座標系は使えない（ほかの操作はできる）。確定したときは終わるのを待って LLM へ
  返し、閉じたときは止める。そろったデータはキャッシュに残すので、次からは初めからそろっている。`select` に穴・外周があるときは求めてから開く。
  変換にかかった時間は工程ごとにログ（`converted a … MB file in … s (seconds per step: …)`、`src/cad/timing.py`）に出る。`transfer` は OCCT が
  形を作る時間、`mesh_retry` は三角形が `max_triangles` を超えて粗く分け直した時間。
- **CAD は選んだときに作る**（`[cad_viewer] surface_analysis_on_open = false`、既定）: CAD（STEP・IGES・BREP・BIN）は、ゼブラ用の細かい三角形
  （`analysis_angular_deflection_deg`）と頂点ごとの法線・主曲率を開くときに作らず、表示用の細かさ（`angular_deflection_deg`）だけで三角形に分けて開く
  （ビューア用データに `analysisDeferred`）。部品の多いアセンブリでは、細かい三角形が表示用の数倍〜十倍になり、その分の法線・曲率の計算、
  穴の検出、ビューア用データの書き出し・ブラウザへの転送が開く時間の大半だったため（面 8,800・部品 800 のアセンブリで、三角形 210 万 → 30 万、
  変換のサブプロセス 36 秒 → 15 秒、ビューア用データ 101MB → 28MB）。ビューアでゼブラ・曲率・3点ゲージ・砥石を初めて選ぶと（ボタン・ビューアの AI・
  前回の状態の復元のどれでも）、`cad_viewer_analysis`（`src/tools/cad_viewer.py` の `surface_analysis_viewer_data`）が元のファイルを細かく分け直した
  ビューア用データを作り（キャッシュに残すので次からはすぐ）、ビューアを出している間のデータとパッケージを置き換え、ブラウザは同じ `data_id` で取り直して
  シーンを作り直す。その間もビューアは操作でき、下の帯に作成中と出る（ゼブラは届くまで表示用の三角形の法線で描く）。面・エッジ・頂点・部品の ID は
  三角形の細かさによらず同じなので、選択・色・非表示・属性の変更はそのまま残り、法線の反転（`edits.normal_flips`）と縫合トレランスは新しいデータにも当てる。
  穴・外周は三角形から求めるので ID が変わることがあり、縫合と同じく選んでいた・隠していた穴・外周は外す。比較モデル（`compare_models`）・前の版との
  比較（`compare_with`）のある表示と STL（表示用の三角形のまま求める）は、開くときに作る。`surface_analysis_on_open = true` で全部開くときに作る（以前の動き）。

**外板の面ひずみ（3点ゲージ・砥石）**（`frontend/src/components/cad/panelInspection.ts`）: 自動車のドア・フード等の外板で、プレス品を
3 点ゲージや砥石でなぞる外観検査を、表示用の三角形の上で再現する（ZEISS INSPECT〔旧 GOM Inspect〕の Surface Defect Map、AutoForm・JSTAMP の
Three Point Gauging・仮想ストーニングと同じ考え方）。ツールバーの「3点ゲージ」「砥石」で開き、値はカラーマップ（しきい値 ± の内側を緑、
凹 = 負を水色〜青、凸 = 正を黄〜赤）で描く。AI への戻り値は変わらない（指示付きで確定したときの画面には映る）。範囲・値の吹き出し・
全モデルの値は曲率・偏差と同じ。

- **適用・キャンセル**: 設定を変えても計算はせず、「適用」を押したときに求める（設定を変えて未計算のときは「適用」が目立ち、
  「設定が変わりました」と出る。それまでは前の結果のまま）。計算中は「キャンセル」で止められる。AI の `panel_check` は設定を当てた後で自動で適用する。
- **並列の計算**（`frontend/src/components/cad/panelCompute.ts`・`panelWorker.ts`）: 計算は Web Worker で画面と別のスレッドで行い、
  CPU の数 − 1（最大 6、メモリーの少ない端末は 3）の Worker を ① ② ③ ④ に分けて割り当て、② ③ ④ を同時に求める。1 つのモデルの解析点も
  1500 点ずつ組の中の Worker に配る（キャンセルは次の区切りを配らずに止める）。Worker は形の索引を覚えておくので 2 回目からは作り直さず、
  解析を閉じると Worker を止めてメモリーを返す。
- **キャッシュ**: 結果を、形（頂点・三角形から作る識別）・位置合わせの変換・設定・範囲の面の組で、ブラウザのメモリーと IndexedDB
  （`locohane-cad-panel`、合計 512MB を超えたら使った時刻の古いものから消す）に覚える。同じ組なら計算せずに読み、種類の切り替え・設定を戻した
  とき・ビューアを開き直したときもすぐ出る（状態の表示に「保存した結果」と出る）。
- **選択した面のみ**: オンにすると、① の選んでいる面だけで求め、② ③ ④ は ① の対応する点（下の「① との差」と同じ探し方）がその面にある
  所だけで求める（全面を求めるより速い）。面を選んでいないと「① の面を選んでから適用」と出る。一度求めた面は覚えておき、その後で選択を
  外しても、チェックを外すか 3 点ゲージ・砥石を切り替える・閉じるまではその面で求める（面を選んでいればその面を使い、求めたら覚え直す）。
  以前は面を選び続けていないと使えなかった。面を選んだ状態でオンにすると、その面を覚えたうえで選択を解除し、選択モードを「通常」に戻す
  （選択の色でカラーマップが隠れないように）。面を選んだまま「適用」したときも同じく、その面を覚えて選択を解除する。
- **キャンセルの後**: 計算を止めると、まだ計算していたほかのモデルの区切りを待たずにすぐ「キャンセルしました」にし、その後に届いた
  進み具合では「計算中」に戻さない（以前は ② ③ ④ を同時に求めているときに止めると、遅れて届いた進み具合で「計算中」に戻り、
  「適用」が押せないままになることがあった）。

- **3 点ゲージ**: ピッチ（両端の 2 本のピンの間隔）の定規を面に当て、値 = 真ん中の高さ − 両端の高さの平均（外向きの法線の向きが正）。
  凸 = 正、凹（面落ち）= 負。半径 R の球なら ピッチ² / 8R。
- **砥石**: 長さ・幅の平らな砥石を、その点を中心に外から当てたとき、砥石に触れない深さ（凹み。断面の上側の凸包の中心での高さとの差）を
  負の値で出す。「検出」の「凸」は裏から当てた高さ（正）、「両方」は大きい方。幅があれば向きに直交する ±幅/2 の線も読み、表からは高い方・
  裏からは低い方に載せる（幅方向の傾きは考えない近似）。凸に曲がった面では、本物の砥石と同じく、浅い凹みは面の曲率に隠れて当たる。
- **向き**: X・Y・Z（ワールドの軸）、「2点指定」（「2点をクリック」でモデルの上の 2 点を拾い、その直線の向き。Esc でやめる。直線は紫で重ねる）、
  「自動（最悪）」（0・45・90・135 度の 4 方向。砥石は前後対称なので 8 方向と同じ。3 点ゲージは最も凹、砥石は最も深い値を採る）。
  どの向きも各点の接平面に写して使い、比較モデルには位置合わせの回転を掛けて ① と同じ向きにする。法線とほぼ平行な軸では値が出ない。
  初めは 3 点ゲージが X、砥石が自動。
- **単体 / ① との差**: 「単体」はそのモデルの形をそのまま測る（設計の曲率も値に入る）。「① との差」（比較モデルに ① からの偏差があるときに選べ、
  そのときの初めの選択）は、比較モデルの点 p ごとに ① の上の対応する点 q を探し、② と ① の両方の形に同じ向き・同じ長さで定規・砥石を当てて、
  断面の高さの差（② − ①）で値を出す。q は、p を ① の座標に移し、① からの偏差の分だけ戻った所を通る p の法線の線を ① の三角形に当てて求める
  （法線が逆向きのメッシュなら反対向きでも探し、法線の向きが cos 0.7 以上そろう点だけ。① に対応する点が無い所は値なし）。① の上の向きは
  ② の向きを ① の座標に移して ① の接平面に写したもの。3 点ゲージは「実物 − 公称」のゲージ値と同じになり、砥石は公称の形を平らに伸ばした
  面に当てたのと同じになるので、設計の曲率に左右されない（① には値が出ず灰色）。2 つのモデルの離れ（平行なずれ・傾き）は断面の差の中で
  打ち消される。以前は ② の頂点ごとの最近点の偏差をそのまま断面の高さにしていたため、② が ① の縁の外へはみ出した所（最近点が縁に張り付き、
  縁までの斜めの距離になる）・板厚のある ① の表と裏の間・① の三角形の弦の誤差で値が乱れ、スプリングバックの前後のように離れのある
  モデルでは面ひずみと違う模様が出ていた。縁で縮めるときは ② と ① の短い方に合わせる。位置合わせのやり直しに追従する。
  なお、形の全体が曲がり直した差（スプリングバックで曲率が変わった分）は本当の形の違いなので値に残る。面の局所的なへこみだけを
  見たいときは「単体」の砥石（凸の面では浅い曲がりは当たらない）を使う。
- **断面の読み方**: 点 p・法線 n・向き d に対し、p から d へ少しずつ進み（3 点ゲージは片側 4 歩、砥石は 12 歩）、前の 2 点の高さから次の高さを
  予想した点を通る n に平行な線と、近くの頂点（一様格子のハッシュで引く）を共有する三角形との交点の高さを読む（曲がった面でも外れない）。
  法線が n と 72 度以上違う三角形（薄板の裏側・立った壁）は使わない。面の縁を越えた点は読めない。表示用のデータは面ごと（STL は平面領域ごと）に
  頂点を持ち、境目で同じ位置の頂点が複製されているので、計算の中で辺の長さの 1e-4 倍より近く法線の向きが近い頂点を 1 つにまとめてから辿る
  （まとめないと境目の向こうの三角形に届かない）。近い頂点の三角形に当たらないときは、三角形を外接箱が重なる格子のセルに登録した索引で
  探し直す（FEM の適応細分化で 8mm と 1mm の要素が接する所では、近い頂点がすべて細かい側になり、点を含む大きな三角形の角が候補に入らない。
  以前はそこで面を見失い、断面が途中で切れて「縁で縮める」でピッチが勝手に短くなったり、自動で曲がった向きだけが残って 0.1〜0.4 のまだらが出ていた）。
  CAD（B-rep。面の番号を持つ STEP・IGES 等）では、前の点から連続した面だけを読む: 予想の高さとの差が歩幅の 0.35 倍（と辺の長さの半分の
  大きい方）以下で、当たった三角形の法線が前の点の法線と 40 度以内のもの（`panelInspection.ts` の `TRACE_JUMP`・`TRACE_NORMAL_DOT`）。
  読めない歩（縫い合わされていない面どうしの隙間）は 2 歩まで飛び越し、その高さは前後の点から直線で補う（`TRACE_MAX_MISS`）。
  以前は面の小さい・隙間のある IGES（199 面・面積の中央値 120mm²、境界の半分近くが 0.5mm 以上離れている等）で、線が自分の面を外れて隙間の
  向こうの別の面・横の壁・裏の面に当たり、曲率ではなく面どうしの高さの段差を読んで、カラーマップが曲率と噛み合わなかった（メッシュは連続面なので
  起きない）。値から頂点への補いも、B-rep では同じ面の解析点があればそれだけを使う（隣の関係ない面の値がにじまないように）。
  CAD の平らな面・ゆるい曲面は角にしか頂点の無い大きな三角形（板 1 枚が 2 枚の三角形等）で表示されるので、近くに頂点が無くても三角形の索引で
  探す（大きな三角形は辺の長さの中央値 × 1.5 の 16 倍の粗いセルに登録）。近い頂点を角に持つ大きな斜めの三角形を延ばした遠い所（`heightAt` の
  「近い」範囲の外）に当たったときも、点の近くの面を探し直す。値を映すため、① を「単体」で測るときは、測る面（「選択した面のみ」ならその面）の
  辺がピッチの 1/8（と解析点の間隔の大きい方）より長い三角形を n × n に割った上掛け（`buildPatch`。頂点 6 万ほどまで）を作り、その頂点でも
  値を求めて、ビューアは ① の面の上に重ねて描く（値の吹き出し・範囲の最大値も上掛けの値を読む）。以前は解析点・色が頂点ごとだったため、
  平らな面の中ほどに値が無く、角（曲がりの際）で読んだ大きな値が面全体の色になっていた。
- **平滑化半径**（既定 0 = 自動。曲率の平滑化半径と同じ当てはめ）: 断面の各点（真ん中のピンを含む）の高さは、その点の周り半径 r の頂点に 2 次曲面を重み付きの最小二乗で
  当てはめた値で読む（GOM の面の平滑化に当たる）。AutoForm・PAM-STAMP の結果の節点ごとの細かい凹凸や
  スキャン（ATOS 等）のノイズを 1 点で読むと、その凹凸がほぼそのまま値のばらつきになり（凹凸 ±0.02 なら値も ±0.02）、しきい値 0.01 程度の
  面ひずみが埋もれる。2 次曲面なので形の曲率は崩さない。法線の向きが cos 0.7 未満の頂点（小径 R の向こう側）は使わず、当てはめから
  残差の 3 倍以上外れた頂点（メッシュエラーの尖り・スキャンの外れ点）は 1 回除いて当てはめ直す。自動は長さの 5%（要素の大きいメッシュは
  辺の長さの中央値の 2 倍。長さの 8% まで）。半径の中の頂点が 10 未満（要素の大きい所）は当てはめず、三角形の中を頂点の法線で曲面に補って
  読む（Phong tessellation、係数 1/2。三角形は曲面の弦なので、そのままでは 8mm の要素・R500 の面で端のピンが 0.013 低く読めた）。
  細かいスキャンは半径の中の頂点が 150 ほどになるよう間引いて当てはめる。1mm の FEM メッシュ・凹凸 ±0.02 で値のばらつきは ±0.007 ほどになる
  （大きくするほどならすが、面ひずみの広がりより小さく）。
- **縁で縮める**（既定でオン）: 外板の検査は縁の近くを見たいことが多いので、定規・砥石が縁からはみ出す向きは、縁までの距離（左右それぞれ、
  切れた歩と前の歩の間を 6 回二分して求める）の短い方の 98% に合わせて、ピッチ・長さを中心のまま左右対称に縮めて当てる。設定の長さの 10% 未満に
  なる縁の際（ピッチ 100 なら縁から 5mm 以内）は値を出さない。「単体」では短いピッチの分だけ値が小さくなる（球なら ピッチ² / 8R）が、
  「① との差」ではそのまま比べられる。オフなら、3 点ゲージは両端が面に載らない向きを使わず、砥石は片側が長さの 1/4 まで届けば届いた所までで求める。
- **進み具合**: 計算中は 3D 表示の左上（画面分割では各画面のファイル名の下に、その画面のモデルの分）にプログレスバーを出す。
  終わると状態の欄に解析点の数・間隔・かかった秒数を出す。
- **間隔（自動）**: 値は間隔の格子のセル（と法線のおおまかな向き）ごとに 1 頂点で求め、ほかの頂点は 1.5 間隔以内の点から距離の重みで補う
  （範囲を選んだ面に絞ったときは、いちばん近い解析点に値の無い頂点は値なしにして境目をはっきりさせる）。間隔は入力せず自動で決める:
  長さの 1/25 を基本に、測る面積が大きいときは解析点が 1 モデル 6 万点ほどに収まるよう広げる（辺の長さの半分より細かくしない）。
  索引（同じ位置の頂点をまとめる・格子）は文字列のキーを使わない整数のハッシュ表で作る。しきい値の既定は 0.01、3 点ゲージのピッチの既定は 25、砥石の長さの既定は
  100（対角線が 400 未満のモデルは対角線の 1/4）。80 万頂点の面（1 スレッド）で、3 点ゲージ（X）が約 1 秒、砥石（自動・幅 20）が約 24 秒
  （Worker の数で割った時間になる。平滑化の当てはめで、細かいメッシュでは 1 点あたり 10〜25 倍かかる）。
- **実データで値がおかしいとき**: `node tools/panel_gauge_diag.ts <file.stl> [ピッチ] [点の数]` が、ビューアと同じ計算を STL に当てて、
  辺の長さの分布・三角形の向きの混在・ファイルの法線と巻き方向の食い違い（表裏）・潰れた／折り返した三角形・開いた辺・面の読み落ちの割合・
  向き／ピッチ／平滑化の当てはめを変えたときの値の分布を出す。試すためのサンプル（公称・FEM のスプリングバック・スキャンのつもりのドア外板と、
  入れた面ひずみの位置・大きさの README）は `python tools/make_panel_samples.py <出力フォルダ>` で作る。
  回帰テストは `frontend/tests/panelInspection.test.ts`（`node --test`。pytest の `tests/test_cad_panel_inspection.py` が呼ぶ）。

**比較モデルとの偏差・位置合わせ・画面分割**（`compare_models`・`align`、`src/cad/reference.py`・`src/cad/align.py`）: `file_path`（または `code`）の形を
**① 基準モデル**（公称の CAD 等）とし、比べるモデル（スキャンした STL・別の版。STEP・IGES・BREP・BIN・STL・ビューア用データ）を `compare_models` に
最大 3 つ（**② ③ ④**）渡すと、② ③ ④ それぞれの各頂点から ① の表面までの符号付き距離（偏差。① の外向きの法線の側 = 肉が多いが正）を求め、
ツールバーに「偏差」「位置合わせ」を出す。比較が要る機能（偏差・位置合わせ・選んだ面ごとの偏差）は、モデルがいくつあっても必ず ① を基準にし、
② ③ ④ どうしは比べない。`compare_with`（前の版との B-rep のブール演算）と違い、STL どうし・STL と CAD でも使える。

- **読み込み**: ① ② ③ ④ のビューア用データと、偏差を測る ① の細かい三角形（① が STEP・IGES・BREP・BIN のファイルのとき。
  `[cad_viewer] reference_deflection_ratio` で分ける。`run_cad.py --base-surface`）を、別々のサブプロセスで `[cad_viewer] parallel_loads`（既定 3）個まで
  同時に作る（待ち時間はおよそ一番遅いものの分になる）。① の細かい三角形もキャッシュに取っておき、偏差・位置合わせ（`run_cad.py --compare`）へ
  `base_surface_file` で渡すので、① の CAD ファイルを 2 回読まない（以前は ① ② ③ ④ を順に読み、偏差の計算の中で ① をもう一度読み直していた）。
  渡されなかったとき（① が CadQuery のコード等）は `--compare` の中で作る。① が STEP（1,940 面）・② が IGES の初回で約 147 秒 → 約 70 秒。
  大きな IGES・STEP は 1 つで数 GB のメモリーを使うことがあるので、足りなければ `parallel_loads` を下げる（1 で以前と同じく 1 つずつ）。

- **偏差の表示**: 「偏差」で、② ③ ④ の上に、公差（±、`[cad_viewer] deviation_tolerance` 既定 0.1。欄で変更）内を緑、外側に出ている部分を黄〜赤、
  内側に入っている部分を水色〜青で描く（範囲・公差は全モデル共通）。範囲は最小・最大の欄か「自動」（全モデルの値の分布の 1〜99%、公差の 3 倍以上）。
  重ねて表示しているときは ① の面を描かず（① の内側に入った部分が隠れないように。エッジは描く）、マウスを乗せた点の偏差を「② 偏差 +0.12」のように出す。
- **画面分割**: ツールバーの「画面分割」で、左右 2〜4 分割・上下 2〜4 分割・上下左右 4 分割を選べる（画面の数がモデルの数以下のものだけ出す）。
  各画面の左上の欄で、その画面に出すモデル（① ② ③ ④）を選ぶ（初めは ①②③④ の順）。視点（回転・移動・拡大縮小・視点のボタン）はすべての画面で同じで、
  どの画面をドラッグしても全画面が一緒に動く。
  ② ③ ④ も ① と同じく、面・エッジ・頂点・穴・外周（・部品）をクリック・範囲選択で選べ、計測（R・距離・面間・3 点円弧。値は ① の座標）・回転中心・
  ゼブラの基準点の点も拾える。分けた画面ではその画面のモデル、重ねて表示しているときは番号の若いモデル（① → ② → ③ → ④）を優先する
  （その位置に若いモデルの要素が無ければ次のモデル。範囲選択は枠に要素が入った最初のモデル。隠したモデルは対象外）。選んだ要素のタグ・説明には
  ②③④ の印が付く。データムの指定・要素ごとの非表示・色の変更・同じ色／部品・連続面・全選択は ① だけ。計測の文字は最後に計測でクリックした画面に重ねる。
  しくみ: ② ③ ④ は ① と同じ描画・当たり判定・強調の処理を使い、モデルごとの状態（`CadScene` の `MODEL_FIELDS`）を `withModel` で入れ替えて動かす。
  当たり判定はそのモデルの座標で行う（`withPick`。group の変換を外し、カメラをそのモデルの座標に置き直す）。選んだ要素は `model`（1〜3）を持つ。ゼブラ・曲率も ② ③ ④ に ① と同じ照明・範囲・色で映す（曲率は各モデルの主曲率から。範囲の「自動」は全モデルの値で決める）。
  分けた画面では比較モデルを不透明で描く。描画は 1 つの canvas を画面ごとに区切って（シザー）、three.js のレイヤー（① = 0、② ③ ④ = 1〜3）で
  モデルを描き分ける（`CadScene.setSplit`）。ArcballControls には、ポインタを押した画面の中での位置を渡す（`getCursorNDC` を差し替え）。
  計測の文字・PMI のラベルは ① を出している最初の画面に重ねる。
- **位置合わせ**: `align` が `none`（既定。座標のまま）か `bestfit`（開くときに ② ③ ④ をそれぞれ ① にベストフィット）。ビューアの「位置合わせ」（右のパネル）で、
  「合わせる」（すべて・② ・③ ・④）を選んでから、「ベストフィット」（比較モデル全体を ① の表面に point-to-plane の ICP で最小二乗。今の位置と、
  重心・主軸を合わせた 4 通りを試して合いの良いものから詰める）、「選んだ面で合わせる」（① の選んだ面だけを使う部分ベストフィット。今の位置から。① が CAD〔STEP・IGES・BREP 等〕のときは、面のサーフェースではなく
  ビューアが作った ① のメッシュの三角形で選ぶ: 通常のクリックはその面の範囲の三角形をすべて、範囲選択は枠の中の三角形だけを選び、選んだ三角形を選択の色で重ねて示す。
  合わせるときは選んだ三角形〔`triangles`〕だけを使う）、
  データム A・B・C と任意の D による「データム」の行の「適用」（先にベストフィットで大まかに合わせておく。「解除」で設定したデータムをすべて外す）、
  ベストフィットの ICP は減衰（`ICP_DAMPING`）と 1 回に動かす量の上限を持ち、断面が一定の部品の長さの向きのように形がほとんど決めない向きへは
  大きく動かない（以前はほぼ 0 の固有値で割って桁違いに飛ぶことがあった）。初めの位置の候補は、外れた点の影響を抑えた合いの良さ
  （点ごとの距離を対角の 2% で頭打ちにした平均。向きの合わない当たりも頭打ちの値）で比べ、今の位置が最良の候補とほぼ同じ（1 割以内）なら
  今の位置を使う（対称に近い形で 180° 回った候補へ飛ばない）。ベストフィットの横の「① の面」で、比較モデルを当てる ① の面を選べる。
  「向きで判別」（既定。リクエストの `bestfit_side: "auto"`）は比較モデルの面と向きの合う ① の面だけに当てる（位置と法線を並べた 6 次元の
  索引で探し、法線の内積 0.5 以上だけ）。スキャン・FEM のような片面のデータが、板の裏側の面へ吸い付かずに表側へ合う。比較モデルの面の
  表裏は、今の位置で ① の表面の近く（対角の 1%）にある点の 7 割以上が同じ向き（または逆向き）ならそれに、決まらなければファイルの三角形の
  巻き方向に従う。向きを見て当たる点が 3 割未満なら両面に戻す。「両面」（`"both"`）は向きを見ない従来の動作。結果の `surface_side`
  （`front`・`back`・`both`）と `side_by`（`current`・`file`・`fallback`）に、使った面と決め方が入る。比較モデルが ① の裏側の近くから
  始まると、裏の面と向きが合うものとして表裏を逆に判定する（大まかに合わせた位置から始める）。開くときの `align: bestfit` も「向きで判別」。
  「開いたときの位置」（開くときに合わせていればその位置）「ファイルの座標」（ファイルに書かれたままの座標）で合わせ直す。
  ① の座標は動かさず、比較モデルの方をそのモデル → ① の変換で動かす（選択・計測・範囲選択の座標が変わらないように）。
  選んだ面・データムは ① の上で指定するので、その 2 つは ① を比較モデルの表面に当てた変換を求めて逆にする。
  - データムは点の A〜D（D は任意）と、それとは別の枠の基準穴「穴1」「穴2」（任意。2 本まで）。ボタンを押してから ① をクリックして設定する
    （A〜D は点、穴1・穴2 は穴を拾う。Esc でやめる。設定した点・穴は名前付きの印で出る）。設定済みのデータムのボタンを押すと、そのデータムだけを外す。**点**はクリックした点の周り（「当て面 R」の半径。既定 `[cad_viewer] datum_pad_radius`、0 なら形の対角線の 1/50）のうち、
    点が載る表面とつながった部分を比較モデルの表面に当てる（検査具の当て面）。**基準穴**は穴の縁（開いた形の穴）・円のエッジ・円筒面を
    クリックして穴の中心・軸・実測の径を取り、比較モデルの同じ穴の軸に丸ピン（「ピン⌀」で直径を指定。
    初めは穴の径）を立てる。穴とピンの隙間（(穴径 − ピン径) / 2）の中では穴は動け、はみ出す分だけ穴の縁をピンに当てる。ピンが穴より太いときは
    隙間なしで中心を合わせる。結果にはピンの軸からの穴の中心のずれ・隙間・比較モデルの穴の径を出す。
    **比較モデルの穴の一覧（穴検知。`src/cad/topology.py` の `holeList`・`holes`）があれば、対応穴はその中から選び、穴の縁の線で測る**
    （`src/cad/align.py` の `HoleLoopSet`・`fit_hole_edge`・`_fitted_rows`）: ピンの位置の近く（下の探す範囲）にあり、穴の法線とピンの軸の
    なす角が 30° 以内で大きさの近い穴のうち、中心が最も近い穴を位置合わせの初めに 1 回だけ選び、以後は変えない。スキャンのガタガタな縁・
    CAE の多角形の縁はそのまま使わず（内側へ出たトゲ 1 本でピンが止まる）、縁の点に基準穴の形を当てはめる: 丸穴は円（中心・径）、四角・
    長方形・長穴・正多角形は ① の形・大きさのまま中心と向き（回転）を、外れ値に強く当てはめてから、ずれが標準偏差の
    `[cad_viewer] datum_hole_edge_sigma` 倍（既定 3。GOM の「使う点 3σ・2σ・1σ」と同じ。0 で全点）以内の点だけで最小二乗にし直す。
    ピンの相手にする縁は、使った点の残差の範囲で輪郭をずらして決める（`[cad_viewer] datum_hole_edge_fit`、ビューアの「縁」の欄。既定 0）:
    0 = 内側へいちばん出た点（先端。最大内接に相当し、ISO 5459 の基準穴の既定。ピンが入るかの判定に合う）、0.5 = 当てはめた形そのもの
    （Gauss best-fit）、1 = いちばん奥（最小外接に相当）、間は線形。ピンは、その輪郭をピンの半径だけ内側へ縮めた範囲から出る分だけ押し戻す
    （丸穴でピンが穴と同じか太ければ中心を合わせる）。隙間は ① の径ではなく比較モデルの穴で決まる。結果には、ピンの軸からの穴の中心のずれ・
    穴の中心での隙間・「縁への食い込み」（`interference`。偏差の公差を超えると赤）・丸穴の径・縁のガタつき（使った点の残差の幅）を出す。
    形を当てはめられないときは、縁の線そのものとピンの距離で測る（`_loop_rows`）。
    穴検知は許容差以内で平行に並ぶ境界の辺を「つながった境目」として除くので、CAE の STL（アダプティブメッシュのハンギングノード）の継ぎ目の辺や
    潰れた三角形の跡が穴の縁につながっても穴を見失わない（以前の下の方法では、継ぎ目の輪に円が当てはまって「対応する穴が見つからない」になっていた）。
    ただし頂点を共有する辺どうしは、ほぼ一直線（10° 以内）のときだけ突き合わせる。スキャンの縁のトゲ（細い三角形）の両側の辺は先端の頂点を
    共有して許容差以内に並ぶが、開いているので除かない（以前は除いて長穴の縁が途切れ、穴にならないことがあった）。
    一覧に対応する穴が無い（穴検知をしていない・縁が欠けて穴にならなかった等）ときだけ、次の方法で表面の点から探す。
    その方法では、比較モデルの同じ穴（対応穴）は、比較モデルの側でも穴を 1 つずつ見つけてから選ぶ（`src/cad/align.py` の
    `find_hole_candidates`・`fit_reference_hole`）: 予想の中心の周り（軸に直交する向きに径の 3 倍とモデルの大きさの 2% の大きい方）の、
    つながった開いた縁（壁の無い開口。板金のサーフェース・スキャンの STL）ごと・軸に平行な壁の点の近いまとまりごとに、外れ値に強い円
    （Tukey の重みの幾何の当てはめ。`_robust_circle`）を当てはめ、径の差が 25% 以内・残差が半径の 12% 以内・8 つの向きのうち 6 つ以上を囲む
    ものを候補にし、そのうち中心が最も近い穴を対応穴にする。ATOS 等のスキャンのガタガタな縁・スキャンの欠け（小さい開口）が混ざっても
    中心がずれない。以前は予想の中心から 2.5 × 半径以内の壁・縁の点をまとめて 1 つの円を当てはめていたため、近くの別の開口・縁が混ざって
    中心が数 mm（ピンとの隙間より大きく）ずれ、位置合わせが大きく回転・ずれることがあった。
    四角・角 R の四角・正多角形の穴（と閉じたメッシュの丸穴）は、穴の壁か縁をクリックすると穴の形ごと取る。ピンの初めの直径は
    中に入る一番太いピン（四角は短い辺、正多角形は対辺）で、穴の形をピンの半径だけ縮めた範囲の中では動け（向きごとに隙間が違う）、
    はみ出す分だけ押し戻す。片側に直線のある長穴（楕円ではない）は角 R が幅の半分の角 R の四角として取り、幅と同じ太さの丸ピンなら
    幅の向きだけを決めて長い向きには動ける（丸穴＋長穴の 2 本ピンでは、長穴のピンが z まわりの回転だけを決める）。比較モデルの穴の中心は、
    丸穴と同じく周りの穴を 1 つずつ見つけ、同じ形（向きは対象の穴）を外れ値に強く当てはめて（`_robust_profile_center`）形が合うもののうち
    中心が最も近い穴にする（見つからなければまわりの点をまとめた当てはめに戻る）。印はピンの円と穴の輪郭を描く。
  - 「優先」（既定）: 穴1（丸ピン）で 2・穴2（2 本目のピン）で 1 自由度を決めてから、当て面 A・B・C をこの順にそれぞれ 1 点で法線の向きに押す
    （各 1 自由度。検査具・GOM Inspect の RPS と同じく、ピンで位置を決めてからクランプに載せる）。そのあと自由度が余っていれば、A の当て面の傾きで 2・
    B の傾きで 1 を決める（A で最大 3・B で 2・C で 1）。先の段が決めた向きは後の段で動かさない優先度付きの最小二乗。穴 2 本と 3 点のクランプなら
    3 点がすべて面に載り（以前は A の当て面の局所的な傾きで 3 自由度を決めたため、反った部品では B・C が浮いた）、穴が無く A・B・C が別の面にあれば
    A の面・B の線・C の点の 3-2-1、A・B・C が同じ面で穴が無ければ面内の残りは今の位置のまま。D は最後の段に低い重み
    （`[cad_viewer] datum_d_weight`、既定 0.3）で加わり、先の段で決めた向きは動かさない。各段では、その段の行だけで見た一番強い向きの 1% に満たない
    向き（先の段で決まった向きにほぼ重なる行の残りかす。穴 2 本と A の後の B、長穴の長い向きにピンが当たった行等）は決めない
    （`PRIORITY_MIN_SHARE`。以前はこれをほぼ 0 の固有値で割って大きく回り、穴が探す範囲から外れて「穴が見つからない」エラーになっていた）。
    1 回の繰り返しで動かす量にも上限がある（回転 0.05 rad・移動は形の対角線の 2%）。
    丸ピンが穴の縁に当たっている間は、押し戻す向きに加えて縁に沿う向きにも動かさない（`_pin_lock_rows`）。押し戻す向きだけを決めると、
    縁に沿う向きを後の段（穴 2・当て面）が使い、隙間の小さい丸穴では縁に沿って少し動くだけで大きく食い込む。以前はこれを繰り返して
    収まらず、当て面 A・B は合っているのに穴 1 が赤になることがあった。穴 2 では、押し戻す量を回転で動かせる分の最小二乗にする
    （穴の間の距離が合わないとき回り過ぎない）。「平均」: すべてのデータムを同じ重みにして
    1 段（6 自由度）の最小二乗で合わせる（平均化）。各データムの重みは点の数によらない。
  - 比較モデルに対応する穴が見つからない基準穴は、エラーにせず使わずに残りのデータムで合わせ（優先順にできる限り）、結果の欄に「対応する穴が
    見つからず（ピンの位置から N 以内）、使わずに合わせました」と出す（`unused_datums`、各穴の `found`・`search`）。どのデータムも使えないときだけ
    エラー（どの穴が、ピンの位置からどれだけの範囲で見つからなかったか）。
  - **ピン・クランプ**: 「ピン・クランプ」（既定でオン。モデルの組ごとに覚える）で、基準穴に刺す丸ピン（ピン径の円柱とつば）とデータムの
    クランプ（当て面 R の円盤と、① の面の外向きの法線の向きの軸）を ① の座標に形で描く。位置合わせで拘束できなかったもの（穴は対応する穴が無いか、
    ピンの軸からの穴の中心のずれが隙間より偏差の公差を超えて大きい。点は当て面の偏差の平均が公差を超える。`cadData.ts` の `datumFailed`）は赤。
    画面分割では各画面にそのモデルの結果（① の画面は色を付けない）、1 画面ではどれかの比較モデルで拘束できなければ赤にし、名前に
    「✕②③」のようにそのモデルを添える（`CadScene.buildFixtures`。モデルごとの組をレイヤー 0〜3、1 画面の組をレイヤー 7 に置く）。
    結果の欄にも拘束できなかったデータムを赤で出す。
  計算は app.py の action_callback `cad_viewer_align`（`align_viewer_model`。payload の `models` で合わせるモデルを選ぶ。numpy と scipy の cKDTree でアプリの中のスレッドで行う）。
  - **並列・速さ**: ② ③ ④ はモデルごとに別のスレッドで同時に合わせる。ベストフィットの初めの位置の候補（今の位置と主軸の 4 通り）も並べて詰め、
    偏差（全頂点の最近点）・ICP の最近点は点を区切ってスレッド（CPU の数、最大 16）で求める（numpy・scipy は GIL を外すので速くなる。
    65 万点の最近点で約 3 倍）。位置合わせに使う ① の表面の索引と比較モデルの三角形は、ビューアを開いた直後に裏で作っておく
    （`[cad_viewer] align_prewarm`、既定 true。初めて押したときに待たない）。
  - **進み具合・キャンセル**: 計算中はブラウザが action_callback `cad_viewer_align_status`（`align_viewer_status`）で 0.4 秒ごとに進み具合
    （モデルの平均。索引を作っている間は「準備」）を問い合わせ、位置合わせの欄にバーと % を出す。「キャンセル」で同じ action に `cancel: true` を
    送ると計算の区切り（ICP の 1 回・最近点の 1 区切り）で止め、位置は合わせる前のまま `cancelled` を返す。
  偏差の値はモデルごとに float32 の並びを `_tmp_` に書き、ブラウザが `GET /locohane/cad/data/{id}` で取りに来る（ビューアを閉じたら消す）。
  外れた対応（測定の抜け・治具の写り込み等）は残差の中央値の 3 倍（MAD 換算）を超えたものを外す。
- **重ね表示**: 比較モデルは開いたときから ① に半透明で重ねて見せる（右のパネルの「位置合わせ」の「比較モデルを重ねる」でも切り替えられ、不透明度を変えられる）。
- **比較モデル（サイドバー）**: ① 基準モデルと ② ③ ④ 比較モデルを、アセンブリの部品のように並べて表示・非表示（まとめての切り替えも）と色を
  変える。初めは ① 緑・② 赤・③ 青・④ 黄。① の色はファイルの色・既定色の代わりに付き、面・部品ごとに変えた色と選択・ホバーの色はそのまま出る。
  ① を隠すと当たり判定・範囲選択の対象にもしない。読めなかった比較モデルは理由を付けて ⚠ で出す。色と表示は AI への戻り値に入れない（`CadSidebar.tsx` の `CompareSection`）。
  ② ③ ④ は三角形しか無いので、隣の三角形と 20 度以上折れる所と外周をエッジの線として描く（表示の「エッジ」がオンなら、面を表示しているときも ① のエッジと同じ
  テーマのエッジ色の線で重ねる）。表示の「面」のチェックを外すと ② ③ ④ もワイヤー表示（そのモデルの色の線だけ）になる。
  比較モデルを表示しているときにサイドバーに出る「② ③ ④ のエッジを非表示」をチェックすると、② ③ ④ のエッジを描かず ① のエッジだけにする
  （初めは外れている。画面分割の各画面も同じ。`CadVisibility.compareEdges`）。
  画面分割のときは「② ③ ④ の画面に ① のエッジを表示」も出て、チェックすると ② ③ ④ の画面に ① のエッジを重ねる（① の面の裏に回ったエッジは
  ① の画面と同じく隠す。オンにすると「② ③ ④ のエッジを非表示」もオンになる。`CadVisibility.baseEdges`、ビューア内の AI は `compare {base_edges}`）。
  比較モデルの行の「① にする」は、そのモデルを ① 基準モデルに、今の ① をそのモデルの位置（② ③ ④ のどれか）の比較モデルにして開き直す（偏差は新しい ① を基準に
  計算し直す。位置を合わせていたらベストフィットで合わせ直す。選択・色の変更はやり直し）。① の元のファイルが無い（CadQuery のコード等）ときは
  ① のビューア用データを比較モデルにする。AI への戻り値には入れ替えたことと今の ① ② ③ ④ が入る（`cad_viewer.py` の `swap_models`。ビューアは比較モデルの位置 0〜2 を送る）。
  ビューア内の AI は `reorder_models {order}` で、①②③④ を指定した順番に並べ替えて開き直せる（order[k] = 新しい k 番目に置く今のモデル、0 = ①。
  例: [1, 0, 2] で ① と ② を入れ替え、[2, 0, 1] で ③・①・② の順。ビューアは並びを `swap_models` に配列で送る）。
- **ワイヤー表示のエッジの色**: 「面」のチェックを外したときは、エッジを隣の面の色（ファイルの色・変えた色・① の色）で描く。
- **最近点**: ① の三角形の上に見本の点（対角線の 1/400 間隔、400 万点まで）を置いた KD-tree で 8 点の候補を引き、その三角形への正確な
  最近点（Ericson の方法）で距離を求める。最近点が稜線・角の上なら、ずれの向きと法線がそろう三角形、それでも決まらなければ角の擬似法線で符号を決める。
  ① が CAD（元のファイル、CadQuery のコードなら隣の `.brep`）のときは、偏差を測る ① の表面を表示用より細かく三角形に分け直し（`[cad_viewer] reference_deflection_ratio`、
  既定は対角線の 0.0002 倍。弦と曲面の差が偏差の誤差になる）、ビューア用データの `baseSurface` に残す（ブラウザへは送らない）。比較モデルの偏差は、
  そのモデルの表示用の三角形の頂点で測る（頂点は形の上の点。戻り値の `base_chord_tolerance`）。三角形 100 万個で、索引 2.5 秒・ベストフィット 2 秒・全頂点の偏差 3 秒ほど。
- **②③④ で選んだ要素**: 戻り値の `selected_count` は全モデルの合計、`selected_by_kind` は ① の分で、②③④ の上でも選んでいれば
  `selected_by_model`（`{"①": {...}, "②": {"face": 2}}`）が入る。選択結果ファイルの `selected` には ②③④ の要素も `model`（②③④）付きで並び、
  情報（中心・法線等）はそのモデル自身の座標、`to_base_transform` はそれを ① の座標にする 4×4。計測の `items` も ②③④ の要素には `model` が付く。
- **AI へ返すもの**: 戻り値の `comparison` に、① のファイル（`base`）・公差と、比較モデルごとの `models`（`model` = ②③④・ファイル・位置合わせ
  〔方法・RMS・対応の割合・移動量・回転角・4×4 の変換 = そのモデル → ①〕・偏差の統計〔面積で重み付けした最小・最大・平均・σ・RMS・|偏差| の 95% 点、
  公差内・外側・内側の面積の割合。公差はビューアの欄の値〕・① の選んだ面ごとの偏差の統計〔50 面まで。比較モデルの三角形の重心のうち、① の最近点がその面に載るもの〕。
  読めなかったモデルは `error`）。合わせ直した位置と偏差は自動保存するビューア用データの `comparisons[i].deviation` にも残る（開き直すとその位置から始まる）。
- **しくみ**: 比較モデルは ① と同じ読み込み（`_viewer_data_from_file`。サブプロセス `run_cad.py --file` とキャッシュ）でそれぞれビューア用データにし、
  ① の形をビューア用データにした後に別のサブプロセス（`run_cad.py --compare`）で、① に合わせた位置と偏差を足す（足した結果も上の「キャッシュ」に取っておき、
  同じ組・同じ設定でもう一度開くときはそれを使う。① がビューア用データ・CadQuery コードのときと、読めなかったモデルがあるときは取っておかない）。
  ビューア用データの `comparisons`（② ③ ④ の順。読めなかったものは `{source, inputPath, error}`）には、そのモデルのビューア用データ（mesh・edges・vertices・
  faces・edgeList・vertexList・parts・holes・outers・analysis 等。① と同じ形）と、渡されたファイル `inputPath`、`deviation`（値・変換・記録・統計）が入る。
  CAD の比較モデルは ① と同じく B-rep の正確な法線・主曲率を持つ。ブラウザへのパッケージでは、比較モデルの配列・一覧も ① と同じくバイト列・塊に分ける。
  比較モデルが読めなくても形は表示し、そのモデルの `error` で伝える。DXF（2D）は比較モデルにできない。前の版の `reference`・`deviation`
  （① の頂点の偏差。向きが逆）を持つビューア用データを開いたときは、それを使わない。

**STEP の属性・PMI**（`src/cad/step_xcaf.py`・`src/cad/step_p21.py`）: STEP ファイルはビューア用データの `step` に次を入れ、`model.step` に概要
（AP と版・作成システム・PMI の件数と文 20 件まで・属性の件数と名前・材料・レイヤー・気づいた点）を返す。

- **ヘッダー**: `FILE_SCHEMA` から AP203（`CONFIG_CONTROL_DESIGN`）・AP203 第 2 版・AP214（`AUTOMOTIVE_DESIGN`）・AP242 と、AP242 の版
  （スキーマの番号 1 → 第 1 版、3 → 第 2 版、4 → 第 3 版）。`FILE_NAME` の作成者・組織・作成システム等。
- **製品と属性**: 製品（`PRODUCT`）の品番・名前・説明と、その `PRODUCT_DEFINITION` に付いた `PROPERTY_DEFINITION`（CAx-IF の User Defined Attributes の
  書き方。文字列・数値・単位付きの数値）、材料（`material property`）、検証プロパティ（`geometric validation property`。書かれた体積と形の体積が違えば
  `step.warnings` で知らせる）。アセンブリでは部品の情報（`parts[].product`・`attributes`・`material`）にも写す。
  OCCT はユーザー定義属性を Python から一覧できず書き出しもせず、材料は製品に付いた文字列の属性を名前によらず材料とみなしてしまうため、
  これらは OCCT を使わず P21 の本文を直接読む（標準ライブラリだけ）。
- **PMI**: OCCT の XCAF（`SetGDTMode`）で寸法（種類・値・上下の公差・はめあいの公差域クラス）・幾何公差（種類・値・材料条件・データム）・データムを読み、
  それが指す面・エッジ・部品をビューアの ID に直す（面の情報の `pmi` に `dim:0` 等）。文は `⌀10 +0.1/-0.05` のように作る。値の無い表示だけの寸法は
  その旨の文にする。OCCT 7.9 は長さの単位がインチ等の STEP で寸法の値だけを換算しない（公差は換算する）ため、円柱・球を指す直径・半径の寸法と
  形の大きさの比がそろっていれば、長さの寸法を mm にそろえる（`step.pmi_units_note`。確かめられる寸法が無ければ換算しない）。
- **レイヤー**: レイヤーの名前と、それに属する部品・面。
- **文字**: `\X2\`・`\X4\`・`\X\`・`\S\` の符号を解く（日本語の名前・属性）。ASCII 以外を UTF-8 のまま書いたファイルも読む。
  CadQuery が書いた STEP の日本語名（二重の UTF-8）は直して読む。

ビューアの左のパネルには、STEP の AP と版・作成システム・気づいた点、PMI の一覧（クリックでその寸法・公差が指す面等を選び、今の向きのままそこへ拡大する。回転の中心もそこにする）、
選んだ部品の製品（部品が 1 つならその製品）の属性と材料を出す。属性は名前・値を書き換え・追加・削除でき、確定・閉じる・保存で返す
（戻り値に `attribute_change_count`、選択結果ファイルに `attribute_changes`〔`{product, name, from, to}`〕、自動で保存するビューア用データにも反映）。

**STEP の保存**: 元が STEP なら、元のファイルを同じ設定で読み直した XCAF の文書に、変えた色・隠した部品を当てて書く
（隠した部品はインスタンスを外し、使われなくなった定義も消す）。OCCT が PMI・レイヤー・検証プロパティを書き、OCCT が書かないユーザー定義属性
（編集後のもの）・材料と、元のヘッダーの作成者・組織・作成システム・承認は P21 の本文に足す（前処理系は `Locohane 3D viewer (Open CASCADE)`）。
ASCII 以外の文字は `\X2\` で書き、本文を ASCII だけにする。スキーマは `[cad_viewer] step_write_schema`（`auto` = 元と同じ、元が STEP でない・版が分からなければ AP214）。
PMI は AP242 でだけ書け、AP203・AP214 で書くときや、OCCT が PMI を書けなかったとき（NIST の CTC-01 等、実際の CAD が書いた PMI の一部）は、
PMI を除いて書きその旨を `notes` で伝える（元のファイルの PMI はそのまま）。STEP 以外（IGES・BREP・CadQuery コード）の保存も同じスキーマの設定に従う。

**参考: 穴・縁の当てはめ方と規格**（基準穴の縁の当てはめ〔`datum_hole_edge_fit`・`datum_hole_edge_sigma`〕を決めたときに調べたこと。規格の本文ではなく、
解説・計測ソフトの資料からまとめたもの。正確な条文は規格そのものを確かめる）:

- **円の当てはめ方（ISO 12181-1 の 4 つの基準円）**: 最小二乗（LS。GOM・ZEISS Inspect の Gauss best-fit。点のばらつきの真ん中を通る。
  いちばんよく使われる）、最大内接（MI。すべての点の内側に入るいちばん大きい円）、最小外接（MC。すべての点を囲むいちばん小さい円）、
  最小領域（MZ・Chebyshev。真円度の評価用）。スキャンの穴の縁で言えば、最大内接が内側へ出た「先端」、最小外接が「いちばん奥」に当たる。
- **基準穴（データム）の既定は最大内接（ISO 5459）**: 穴から作るデータムは、穴の中に入るいちばん太い円筒（軸の外の穴なら最小外接）が既定。
  ピンが入るかどうかと同じ考え方で、`datum_hole_edge_fit` の既定 0（先端）はこれに合わせた。ZEISS Inspect の解説も「ピンを差し込む穴なら
  最大内接、そうでなければ Gauss」としている。半周に満たない円筒では、内接円がどこまでも大きくなるので、GOM は軸が点の凸包の中にある
  いちばん大きい円にしている。
- **スキャンでは先に点を絞る**: 最大内接・最小外接は端の点だけで決まり外れ値に弱いので、当てはめる前にトゲ・欠けを除くのが普通
  （PC-DMIS はへこみ・欠けを除くフィルターをかけてから最大内接・最小外接を当てはめる。GOM は当てはめに使う点を全点・3σ・2σ・1σ から選び、既定は 3σ）。
  `datum_hole_edge_sigma` はこれと同じ考え方。
- **平面のデータムは 2024 年版で変わった（ISO 5459:2024）**: 単独の平面のデータムの既定は、2011 年版の「材料の外側に拘束した最小最大
  （Chebyshev）」から「材料の外側に拘束した最小二乗（Gauss）」に変わった。複数の平面の共通データムは最小最大のまま。当てはめ方は
  データムの記号の後ろの角括弧で指定できる（例 `A[G+]`）。古い測定プログラムは前の既定のままのことがある。
- **ガタガタの縁のどこを取るかは、用途で決まる**（スキャンの穴の縁も外周のトリムエッジも同じくガタガタになる）:

  | 用途 | ガタガタの扱い |
  |---|---|
  | 基準穴（ピンを通す） | 内側へ出た先端に当てる（最大内接。ISO 5459 のサイズ形体のデータムの既定） |
  | トリムエッジを位置決めの基準（突き当て・当て面のデータム）に使う | 外へ出た先端に接する理想の直線・平面に置き換える（材料の外側に拘束。傾きは 2011 年版が最小最大、2024 年版が最小二乗） |
  | トリムエッジ自体の検査（線・面の輪郭度、ISO 1101） | 理想形に置き換えず、すべての点の公称からの偏差を見る（トゲの先端も欠けの奥もそのまま偏差に出て、いちばん外れた点で合否が決まる）。ノイズは評価の前のフィルター（ISO 16610 等）で除き、どこまで除くかは図面・取り決めで決める |

  位置決めに使うときは、穴でもトリムエッジでも「先端（材料がいちばん出ているところ）に当てる」が規格の考え方。検査では「どこを取るか」の既定は無い。
- 資料: [ISO 12181-1:2011 プレビュー](https://cdn.standards.iteh.ai/samples/53620/8707a715cd944f0f8d2454be731995bd/ISO-12181-1-2011.pdf)・
  [Wikipedia: Roundness](https://en.wikipedia.org/wiki/Roundness)・[QXCMM: Fitting Algorithms](https://support.qxcmm.com/portal/en/kb/articles/fitting-algorithms)・
  [CETISO ハンドブック](https://cetiso.fr/wp-content/uploads/Livret_de_cotation_iso/Handbook-ISO-GPS-Dimensioning-Cetiso-EN.pdf?v=1.20)・
  [Mikroniek 2026-1「Understanding datums」](https://www.dspe.nl/wp-content/uploads/2026/02/Mikroniek_2026-1_-_Understanding_datums1.pdf)・
  [CSL-IMT: Association](https://www.csl-imt.ch/en/knowledge/association-integral-line/)・
  [PC-DMIS: How PC-DMIS Solves Datums](https://docs.hexagonmi.com/pcdmis/2023.2/en/helpcenter/mergedprojects/core/geometric_tolerances/How_PC-DMIS_Solves_Datums.htm)・
  [PC-DMIS フォーラム: circle evaluation](https://nexus.hexagon.com/community/public/pc-dmis/f/pc-dmis-for-cmms/100099/circle-evaluation)・
  [ZEISS Qualityforum: 半周に満たない円筒のデータム](https://qualityforum.zeiss.com/topic/2819-which-association-criterion-is-used-by-gom-to-find-a-datum-line-for-a-cylinder-which-covers-less-than-180%C2%B0/)・
  [TriMech: ZEISS Inspect](https://video.trimech.com/zeiss-inspect-formerly-gom-inspect)・[ScanRuler のマニュアル（GOM の「使う点」）](https://github.com/CNCKitchen/ScanRuler/blob/main/docs/manual.md)

**設定**: `[cad_viewer]`（`enabled`・`timeout_seconds`・`max_triangles`・`linear_deflection_ratio`・`angular_deflection_deg`・`min_mesh_size`・`analysis_angular_deflection_deg`・`stl_region_angle_deg`・`screenshot_enabled`・`screenshot_long_side_pixels`・`step_write_schema`・`cache_dir`・`cache_max_mb`・`hole_topology_tolerance`・`sew_tolerance`・`sew_on_open`・`hole_normal_angle_deg`・`hole_size_tolerance`・`local_axis_lengths`・`local_axis_length_tolerance`・`local_axis_angle_tolerance_deg`・`surface_analysis`・`surface_analysis_on_open`・`reference_deflection_ratio`・`deviation_tolerance`・`datum_pad_radius`・`datum_d_weight`・`datum_hole_edge_fit`・`datum_hole_edge_sigma`・`align_prewarm`・`package_compression`・`parallel_loads`）。
メインエージェントから直接呼べるよう `[main_agent_tool_guard] allow_entries` に登録済み。

**タイムアウト**: 3D ビューア専用の `[cad_viewer] timeout_seconds`（既定 43200 秒 = 12 時間）だけ「閉じる」を待ち、過ぎるとビューアを閉じて AI へ時間切れを返す
（色・表示の変更は自動で保存しない）。ビューアを閉じずにブラウザを閉じると、待っている会話の生成がこの秒数まで残るため、無期限（0 以下）は勧めない
（以前の既定は無期限で、待機中の処理が溜まっていた）。ビューアは残りが 5 分を切ると下に残り時間を出す。会話を切り替えて戻ってきた画面へ出し直したときは、
出し直した時点から最大でもう一度この秒数だけ待つ（`_ask_relay_helper.py`）。ビューアを開くまでの変換（ビューア用データを作るサブプロセス）と「保存」の書き出しも、この秒数で打ち切る（`[scripts] timeout` より短くはしない）。以前の `[user_response_timeouts] show_cad_viewer_seconds` は、
`timeout_seconds` が無いときだけ使う。
サブエージェントには渡さない（画面に出すツールのため）。

**対象外**: CadQuery 独自のアセンブリファイル（`.xml`・`.xbf`）、OBJ・glTF・PLY・3MF 等のほかのメッシュ形式、STL の頂点の選択、
STEP AP242 の XML 形式（ISO 10303-3001。JAMA の標準属性はこの形式で定義されている。OCCT が読めない）、圧縮した STEP（`.stpZ`）、
PMI の寸法線・矢印・注記の枠の形（STEP の PMI の表示用の形状。ビューアは文字のラベルだけを出す）と PMI の編集、面（形状の一部）に付いたユーザー定義属性、同じ部品を何度も使うアセンブリでの
インスタンスごとの面の色（定義に付くので全部の配置に効く）。

## プロンプト資産の自動チューニングループ（evals/）

`system_prompt.md`・`SKILL.md`・ツール docstring などの「LLM に渡すプロンプト資産」を、
実際のローカル LLM（llama.cpp server）を動かして自動評価し、失敗があれば修正して
再評価する仕組み。`.claude/skills/tune-prompt/SKILL.md` の手順書に沿って
Claude Code から `/tune-prompt system_prompt` のように実行する。

- 評価ケースは `evals/cases/<target>/*.yaml`（現状 `system_prompt` に1件、`system_prompt_scale` に1件）。
  ルールベース判定（`expect`: 特定ツールの呼び出し有無・応答文字列の含有等）と、
  自由記述の `judge`（transcript を読んで合否判断させる）を併用できる。
- `python evals/run_all.py system_prompt` で全ケースを直列実行し、結果は
  `evals/results/<target>/<timestamp>/`（`.gitignore` 対象、再生成可能なデータ）へ出力。
- `--instance <インスタンス名>` を付けると、設定ダッシュボードのインスタンス
  （`config_overrides.json` とインスタンス別 `.env`）の設定で評価する（省略時は `default`）。
- **スキル安定化トライアウト**: `--repeat N` を付けると各ケースを N 回ずつ直列に実行し、
  サマリ末尾と `tryout.json` にケースごとの合格回数と判定（全ケース N/N で合格。judge 付きのケースは
  全回の judge を読んで判断する）を出す。1回の合格が偶然でないかを確かめるためのもので、
  ドラフトスキルの昇格（promote-skill）では必須。ケースと `--skill-overlay` のスキルは開始時に一時フォルダへ
  写して固定し、そのハッシュ（`cases_sha256`・`skill_overlays[].sha256`）も `tryout.json` に残す
  （`tryout.json` は `--repeat 1` でも出力する）。
- `--cases-dir <フォルダ>` で `evals/cases/<target>/` 以外のケース（ドラフトの `evals/` 等）を、
  `--skill-overlay <スキルフォルダ>` で本番のスキル構成の上にスキルを最優先で重ねて、
  `--results-dir` で結果の出力先を変えて実行できる。
- `evals/run_case.py` はチャット画面の呼び出しを `evals/headless_ui.py` で
  スタブに差し替え、`src/graph.py` のグラフを直接 `ainvoke` する（画面のサーバーの起動は不要）。
- チューニング時は編集前スナップショットを `evals/history/<target>/` に退避し、
  変更内容と理由を `evals/tuning_log.md` に追記する。git へのコミットは行わない。
- 同じ仕組みを流用し、`config.ini` の timeout系設定（`request_timeout_seconds`
  等）を実行環境のスペックに応じて実測チューニングする `config_timeouts`
  ターゲットもある（`evals/analyze_timing.py` で推奨値を算出し、適用は手動）。

詳細は [`evals/README.md`](evals/README.md) を参照。

---

## 設定リファレンス（config.ini）

| セクション | キー | 意味 | 対応する環境変数 |
|-----------|------|------|------------------|
| `[llm]` | `main_url` | メインエージェント用のLLM接続先リスト（`[{"base_url":...,"api_key":...,"model":...}]` のJSON/Python風リスト形式、複数指定可。各要素に任意で `start`/`end`（使用可能時間帯、単位は時間、分は小数、必ずセットで指定）、`provider`（`openai_compatible`既定/`llama_cpp`/`vllm`。推論サーバーの種類で、拡張パラメータ名とthinkingのフィールド名をサーバーに合わせる（`src/llm/dialect.py`）。`llama_cpp`は`round_robin`/`priority_failover`戦略が選ぶ前にGET /slotsで空き確認する対象にもなる）を追加でき、リスト全体で最低1件は`start`/`end`両方省略した常時使用可能な接続先が必要） | `LLM_MAIN_URL` |
| `[llm]` | `main_routing_strategy` | `main_url` が複数件のときの選び方（`round_robin`/`random`/`priority_failover`。`round_robin`/`priority_failover`はprovider="llama_cpp"の接続先を選ぶ前にGET /slotsで空きを確認し、無ければスキップして次点へ、全滅なら待機する。選択から最初の送信までは同時に選択中の他の呼び出しが同じ空きを使わないよう予約する） | `LLM_MAIN_ROUTING_STRATEGY` |
| `[llm]` | `sub_url` | サブエージェント（`dispatch_agent`）用のLLM接続先リスト。形式は `main_url` と同じ。既定は空（`main_url` をそのまま使う） | `LLM_SUB_URL` |
| `[llm]` | `sub_routing_strategy` | `sub_url` が複数件のときの選び方。形式は `main_routing_strategy` と同じ。サブエージェントにモデル指定（`agents/*.md` の `model` / `dispatch_agent` の `model` 引数）がある場合は、そのモデルの接続先だけを候補にこの規則で選ぶ（一致する接続先が無ければ `sub_default_model`、それも無ければ指定は無視） | `LLM_SUB_ROUTING_STRATEGY` |
| `[llm]` | `sub_default_model` | サブエージェントにモデル指定が無い（または指定モデルの接続先が無い・全て時間帯外の）場合に使うモデル名（`sub_url` の `model` と大文字小文字を区別せず照合）。`sub_url` に軽量・高性能モデルを混在させる場合に、未指定の委譲が無作為に振られるのを防ぐ。空欄なら従来どおりモデル名を見ずに選ぶ（一致する接続先が無い・全て時間帯外なら無視。名前の誤りは起動時に WARNING を1回出す）。**`sub_url` 未指定（メインの接続先を引き継ぐ設定）でも有効で、メインが別モデルの接続先を使っていると引き継がず、`main_url` のうちこのモデルの接続先から選ぶ** | `LLM_SUB_DEFAULT_MODEL` |
| `[llm]` | `temperature` | 生成のばらつき | `LLM_TEMPERATURE` |
| `[llm]` | `top_p` | 累積確率上位のみサンプリング（空欄で未指定） | `LLM_TOP_P` |
| `[llm]` | `top_k` | 上位k候補のみサンプリング（llama.cpp/vLLM拡張、空欄で未指定） | `LLM_TOP_K` |
| `[llm]` | `repeat_penalty` | 直近トークンの再出現抑制（llama.cpp拡張、`provider=vllm`へは`repetition_penalty`として送信、空欄で未指定）。thinking内の同一文言ループ抑制に有効 | `LLM_REPEAT_PENALTY` |
| `[llm]` | `frequency_penalty` | 出現済みトークン全体への一律ペナルティ（空欄で未指定） | `LLM_FREQUENCY_PENALTY` |
| `[llm]` | `presence_penalty` | 一度でも出現したトークンへの一律ペナルティ（空欄で未指定） | `LLM_PRESENCE_PENALTY` |
| `[llm]` | `max_tokens` | 1リクエストあたりの最大生成トークン数（空欄で無制限） | `LLM_MAX_TOKENS` |
| `[llm]` | `dry_multiplier` | DRYサンプラーの強度（llama.cpp拡張、`dry_*`は`provider=vllm`へは送らない、空欄で無効）。フレーズ単位の反復に効く | `LLM_DRY_MULTIPLIER` |
| `[llm]` | `dry_base` | DRYサンプラーの反復長に対するペナルティ指数増加率（空欄で未指定） | `LLM_DRY_BASE` |
| `[llm]` | `dry_allowed_length` | DRYサンプラーがこの文字数以下の反復を許容する閾値（空欄で未指定） | `LLM_DRY_ALLOWED_LENGTH` |
| `[llm]` | `dry_penalty_last_n` | DRYサンプラーが反復検出に遡って見るトークン数（空欄で未指定） | `LLM_DRY_PENALTY_LAST_N` |
| `[llm]` | `dry_sequence_breakers` | DRYサンプラーの反復検出リセット区切り文字（リスト形式、空リスト`[]`で既定値） | `LLM_DRY_SEQUENCE_BREAKERS` |
| `[llm]` | `enable_thinking` | Qwen3系モデルのthinking（reasoning、`<think>`ブロック）モードのON/OFF（llama.cpp/vLLM共通、`chat_template_kwargs`で送信、空欄なら未指定でモデル・llama-server既定に委ねる） | `LLM_ENABLE_THINKING` |
| `[llm]` | `reasoning_format` | thinkingブロックの出力形式（`none`/`deepseek`/`deepseek-legacy`。llama.cpp拡張、`provider=vllm`へは送らない。空欄なら未指定でllama-server既定の`auto`に委ねる） | `LLM_REASONING_FORMAT` |
| `[llm]` | `reasoning_budget` | thinkingに使えるトークン数上限（`-1`=無制限・`N>0`=上限。llama-serverへは`reasoning_budget_tokens`、vLLMへは`thinking_token_budget`として送信。llama-serverはリクエストでの`0`を無視するため、thinkingを止めるなら`reasoning_effort=none`か`enable_thinking=false`を使う。空欄なら未指定でllama-server既定の`-1`に委ねる） | `LLM_REASONING_BUDGET` |
| `[llm]` | `reasoning_budget_message` | 上記`reasoning_budget`を使い切った際にthinking終了タグ直前へ挿入するメッセージ（`provider=vllm`へは送らない。空欄なら挿入しない） | `LLM_REASONING_BUDGET_MESSAGE` |
| `[llm]` | `reasoning_effort` | chat templateへ渡す推論努力レベル（`none`/`default`/`minimal`/`low`/`medium`/`high`/`xhigh`/`max`。llama.cpp拡張、llama.cpp/vLLM共通、`none`はthinking無効化（`enable_thinking=true`より優先して`enable_thinking=false`も送る）、`default`は送らないのと同じ。受け付ける値はモデルのテンプレート次第で対応外はリクエストエラー。空欄なら未指定でサーバー既定に委ねる） | `LLM_REASONING_EFFORT` |
| `[llm]` | `reasoning_preserve` | 過去のassistantメッセージのthinkingを履歴に残して送るか（`chat_template_kwargs`の`preserve_reasoning`/`preserve_thinking`で送信。`true`時は保持中の過去応答のthinkingもリクエストに含める（フィールド名は`llama_cpp`=`reasoning_content`、`vllm`=`reasoning`、`openai_compatible`=両方）。空欄なら未指定でllama-server既定に委ねる） | `LLM_REASONING_PRESERVE` |
| `[llm]` | `track_token_usage` | トークン使用量の取得を有効にする（チャット画面の表示・eval結果に反映） | `LLM_TRACK_TOKEN_USAGE` |
| `[llm]` | `request_timeout_seconds` | LLMサーバーへの応答待ちタイムアウト秒数（read/write/pool） | `LLM_REQUEST_TIMEOUT_SECONDS` |
| `[llm]` | `stream_chunk_timeout_seconds` | ストリーミング中にチャンクが届かない場合のタイムアウト秒数 | `LLM_STREAM_CHUNK_TIMEOUT_SECONDS` |
| `[llm]` | `max_concurrent_requests` | 推論サーバーへの同時リクエスト数上限。1以上でSemaphore(N)ガード（既定1＝完全直列化）、0以下で無制限。全セッション合算で数え、生成1回の間だけ枠を占有する。`[graph]`/`[subagent]` の `max_parallel` がこの値より大きくても、超えた分はLLM呼び出しの直前で待つだけで、エラーにはならない（待ち時間はタイムアウトに数えない） | `LLM_MAX_CONCURRENT_REQUESTS` |
| `[llm]` | `round_robin_slots_probe_timeout_seconds` | `round_robin`/`priority_failover`戦略がprovider="llama_cpp"の接続先を選ぶ前に送るGET /slots問い合わせ自体のタイムアウト秒数（既定3、確認できなければ空きありとみなすfail-safe） | `LLM_ROUND_ROBIN_SLOTS_PROBE_TIMEOUT_SECONDS` |
| `[llm]` | `round_robin_busy_poll_interval_seconds` | `round_robin`/`priority_failover`戦略で候補の全接続先に空きスロットが無かった場合、再確認までに待機する秒数（既定2） | `LLM_ROUND_ROBIN_BUSY_POLL_INTERVAL_SECONDS` |
| `[llm]` | `retry_slot_wait_max_seconds` | LLMとの通信エラー・タイムアウト後の再試行で、空きスロットを待つ上限秒数（既定300。0以下は無期限）。超えると再試行をやめてエラーを表示する。通常の順番待ちには効かない | `LLM_RETRY_SLOT_WAIT_MAX_SECONDS` |
| `[paths]` | `common_data_dir` | 各種データ保存先パスの共通ベースディレクトリ（既定 `../Locohane_Agent-Settings/data/${instance}`）。本セクションの`checkpoint_db`/`memory_dir`/`plans_dir`、および`[log]`/`[default_workdir]`/`[path_memory]`/`[chat_log]`の`dir`系キーの値に`${common_data_dir}`と書くとここで指定した値に置換される（configparser標準の補間ではなくconfig.py側の独自置換）。`common_data_dir`自身とこれらのキーでは`${instance}`がインスタンス名（環境変数`LOCOHANE_INSTANCE`、未設定なら`default`）に置換される。ローカルディスクのみ（UNC パス・ネットワークドライブは不可） | `COMMON_DATA_DIR` |
| `[paths]` | `skills_dir` | スキルフォルダ | `SKILLS_DIR` |
| `[paths]` | `agents_dir` | エージェント種別定義フォルダ（`dispatch_agent` の `agent_type`） | `AGENTS_DIR` |
| `[paths]` | `project_locohane_dir` | プロジェクト固有の拡張ディレクトリ（ClaudeCode の `.claude/` 相当）。配下の `skills/`（`skills_dir` にマージ走査、同名は優先）・`agents/`（`agents_dir` にマージ走査、同名は優先）・`LOCOHANE.md`（プロジェクト固有指示、存在しなくてもエラーにならない）を自動検知する。`nudge_messages` と同じリスト形式で複数ディレクトリ指定可。要素を `{"dir": ..., "python": ...}` の辞書で書くと、そのディレクトリの `skills/` 配下の `.py` スクリプトだけを専用のPython環境で起動する（`[scripts].python` より優先） | `PROJECT_LOCOHANE_DIR` |
| `[paths]` | `system_prompt_path` | メインエージェント用システムプロンプトのテンプレート | `SYSTEM_PROMPT_PATH` |
| `[paths]` | `bin_path` | 外部バイナリ実行ファイルの配置先ディレクトリ一覧（`project_locohane_dir`と同じリスト形式）。コマンド名を素の状態で叩くスキルがOS側PATH未登録でも呼び出せるようにする（`src/tools/_subprocess_env.py`参照） | `BIN_PATH` |
| `[paths]` | `checkpoint_db` | 会話状態 SQLite | `CHECKPOINT_DB` |
| `[paths]` | `memory_dir` | 永続メモリーの保存先ルート | `MEMORY_DIR` |
| `[paths]` | `plans_dir` | `create_plan` が `detail_markdown` を渡した際の詳細計画Markdownの保存先 | `PLANS_DIR` |
| `[paths]` | `help_path` | `help` ツールが返すヘルプ本文Markdownのパス | `HELP_PATH` |
| `[locohane_files]` | `retention_days` | チャット画面のセッションファイルディレクトリ（`.files/<セッションID>/`）の保持日数（0以下で自動削除無効）。ディレクトリ単位で削除 | `LOCOHANE_FILES_RETENTION_DAYS` |
| `[locohane_files]` | `cleanup_interval_hours` | 自動削除チェックの実行間隔（時間） | `LOCOHANE_FILES_CLEANUP_INTERVAL_HOURS` |
| `[elements]` | `dir` | 添付ファイル・回答本文への画像埋め込みの永続化先（スレッド再開・プロセス再起動後も表示するため） | `ELEMENTS_DIR` |
| `[elements]` | `retention_days` | 上記の保持日数（0以下で自動削除無効） | `ELEMENTS_RETENTION_DAYS` |
| `[elements]` | `cleanup_interval_hours` | 自動削除チェックの実行間隔（時間） | `ELEMENTS_CLEANUP_INTERVAL_HOURS` |
| `[images]` | `max_long_side_pixels` | LLMへ渡す前に画像を縮小する長辺ピクセル数の上限（`0`で縮小なし） | `IMAGE_MAX_LONG_SIDE_PIXELS` |
| `[images]` | `jpeg_quality` | 縮小後に再エンコードするJPEG品質（1-95） | `IMAGE_JPEG_QUALITY` |
| `[images]` | `inline_preview_max_long_side_pixels` | 回答本文（Markdownテーブルのセル等）へ直接埋め込む画像プレビューの長辺ピクセル数の上限。`analyze_image`の`show_in_chat=True`と同じセッションファイル配信経路で渡すためVision向け設定より小さくても差し支えなく、表示帯域・ディスク使用量を抑える目的で別に小さい値を使う | `IMAGE_INLINE_PREVIEW_MAX_LONG_SIDE_PIXELS` |
| `[images]` | `inline_preview_jpeg_quality` | 上記プレビューの再エンコード品質（1-95） | `IMAGE_INLINE_PREVIEW_JPEG_QUALITY` |
| `[images]` | `inline_preview_min_long_side_pixels` | 上記プレビューの長辺ピクセル数の下限。これより小さい画像はこの値まで拡大してから埋め込む（`0`で拡大なし） | `IMAGE_INLINE_PREVIEW_MIN_LONG_SIDE_PIXELS` |
| `[media]` | `max_file_mb` | `analyze_media` でLLMへ渡す動画・音声ファイル1件の大きさの上限（MB、既定50。`0`以下で無制限） | `MEDIA_MAX_FILE_MB` |
| `[scripts]` | `timeout` | `run_script`/`execute_python_code` 共通のタイムアウト秒 | `SCRIPT_TIMEOUT` |
| `[scripts]` | `python` | `.py` 実行に使う Python。空欄なら本体を起動している Python（`python_env.bat` の `PYTHON_DIR`） | `SCRIPT_PYTHON` |
| `[scripts]` | `code_execution_enabled` | `execute_python_code` ツール自体の有効/無効 | `CODE_EXECUTION_ENABLED` |
| `[scripts]` | `guard_temp_dir` | `run_script`/`run_script_background` の書き込みガード（`sitecustomize.py`）を実行の間だけ置くフォルダ（既定 `${common_data_dir}/script_guard_temp`）。終わると消え、強制終了で残ったものは本体の起動時に消える（`timeout` と `background_max_runtime_seconds` の長い方＋10分を過ぎたもの）。OS の一時フォルダは使わない | `SCRIPT_GUARD_TEMP_DIR` |
| `[scripts]` | `background_max_runtime_seconds` | `run_script_background` のジョブを強制終了するまでの上限秒 | `SCRIPT_BACKGROUND_MAX_RUNTIME_SECONDS` |
| `[scripts]` | `background_job_retention_seconds` | `run_script_background` の完了済みジョブが `check_script_job` で未回収のまま残ってよい秒数 | `SCRIPT_BACKGROUND_JOB_RETENTION_SECONDS` |
| `[scripts]` | `background_min_poll_interval_seconds` | `check_script_job` を同一ジョブへ再度呼べるまでの最短間隔秒（0以下で無効化） | `SCRIPT_BACKGROUND_MIN_POLL_INTERVAL_SECONDS` |
| `[scripts]` | `background_min_poll_message` | 上記間隔未満で呼ばれた際にLLMへ返すメッセージのテンプレート（`{wait_remaining}`/`{job_id}`/`{min_interval}` を埋め込み可）。空欄なら既定文言 | `SCRIPT_BACKGROUND_MIN_POLL_MESSAGE` |
| `[scripts]` | `background_inline_wait_max_seconds` | `run_script_background`/`execute_python_code_background` がジョブ完了をLLMを介さずコード側で待つ上限秒数。超過時のみ `job_id` を返してLLMへ制御を戻す | `SCRIPT_BACKGROUND_INLINE_WAIT_MAX_SECONDS` |
| `[scripts]` | `background_progress_push_interval_seconds` | 待機中、人間向けに経過秒数・標準出力/標準エラー末尾をチャットへ直接送る間隔（秒） | `SCRIPT_BACKGROUND_PROGRESS_PUSH_INTERVAL_SECONDS` |
| `[scripts]` | `background_job_output_tail_chars` | 進捗表示・`check_script_job`/`stop_script_job`/`read_thread_note`が末尾のみ表示する際の標準出力/標準エラー/進捗メモの最大文字数（`[subagent]`配下の同種表示も共有） | `SCRIPT_BACKGROUND_JOB_OUTPUT_TAIL_CHARS` |
| `[file_tools_limits]` | `search_time_limit_seconds` | Glob・Grep・Read（大きなファイルの逐次読み）・dispatch_agent_batch の pattern でのファイル一覧作成、1回あたりの処理時間の上限（秒）。超えたら走査を打ち切り、途中までの結果に「打ち切った」旨（`scan_stopped`）を添えて返す（既定120） | `FILE_TOOLS_SEARCH_TIME_LIMIT_SECONDS` |
| `[file_tools_limits]` | `grep_max_files` | Grep 1回あたりに中身を調べるファイル数の上限（既定20000） | `FILE_TOOLS_GREP_MAX_FILES` |
| `[file_tools_limits]` | `grep_max_file_mb` | Grep が中身を調べる1ファイルのサイズ上限（MB）。超えるファイルは飛ばし、件数と例を結果に載せる（既定10） | `FILE_TOOLS_GREP_MAX_FILE_MB` |
| `[file_tools_limits]` | `regex_timeout_seconds` | Grep の正規表現が1行の検索にかけてよい時間の上限（秒）。超えたらそのファイルを飛ばす（既定2） | `FILE_TOOLS_REGEX_TIMEOUT_SECONDS` |
| `[file_tools_limits]` | `full_read_max_mb` | Read が全体を読み込み、Glob が行数を数えるファイルのサイズ上限（MB）。超えると Read は必要な行まで逐次読み（1回に返す本文は100万文字まで、処理時間は search_time_limit_seconds まで）、Glob は行数を数えない（既定20） | `FILE_TOOLS_FULL_READ_MAX_MB` |
| `[file_tools_duplicate_guard]` | `enabled` | Read/Glob/Grep/json_query ツールの同一引数繰り返し呼び出しを防止するガードの有効/無効 | `FILE_TOOLS_DUPLICATE_GUARD_ENABLED` |
| `[file_tools_duplicate_guard]` | `max_calls` | 同一シグネチャの呼び出しを許可する回数（既定1回） | `FILE_TOOLS_DUPLICATE_GUARD_MAX_CALLS` |
| `[file_tools_duplicate_guard]` | `carry_over_to_main` | サブエージェント内の呼び出し履歴をメイン判定へ持ち越すかどうか | `FILE_TOOLS_DUPLICATE_GUARD_CARRY_OVER` |
| `[main_agent_tool_guard]` | `mode` | メインエージェント自身がビルトインツール・`run_script`配下のスキルスクリプトを直接呼び出せる回数を制限するガードのモード（`dispatch_agent`配下のサブエージェントは対象外）。`false`=無効、`tools_skills_only`=MCP動的ツール（`mcp__server__tool`形式）のみ常に許可しそれ以外は制限、`all`（既定）=MCP動的ツールも含め全て制限。トークン消費の大きい重量系ツールの連打によるトークン上限到達を防ぐ | `MAIN_AGENT_TOOL_GUARD_MODE` |
| `[main_agent_tool_guard]` | `visibility_mode` | `mode!=false`時の可視化モード。対象はスキル一覧とビルトインツールの呼べない名前案内（`mode=all`時はMCP動的ツール名も混ざりうる）。`strict`（既定）は呼び出せないツール・スキルを一覧から完全除外（除外したスキルがあれば「explore に目録から選ばせ、実行は worker へ委譲する」指示を一覧の末尾に足し、目録＝除外したスキルの名前と説明は explore のプロンプトの `{{skill_catalog}}` にだけ載せる。スキルが多くてもメインのプロンプトは増えない）、`hint`は一覧に出しつつ、直接実行不可のものは説明の最初の1文だけにして`dispatch_agentへ委譲`という注記を付ける（何のスキルかが分からないと、使うべき場面で気づけないため） | `MAIN_AGENT_TOOL_GUARD_VISIBILITY_MODE` |
| `[main_agent_tool_guard]` | `allow_entries` | 許可リスト（ホワイトリスト）。`["ツール名", max_calls]`または`[["スキル名","スクリプトファイル名"], max_calls]`の要素からなるリスト形式で、未登録のツール・スキルスクリプトは`mode=all`（または`tools_skills_only`時のMCP以外）の間メインエージェントから一切呼び出せない。`max_calls`は`0`=登録のみで完全ブロック、`-1`=無制限、`1`以上=その回数まで許可（他のガードと0/-1の意味が逆なので注意） | `MAIN_AGENT_TOOL_GUARD_ALLOW_ENTRIES` |
| `[graph]` | `implementation` | ReAct ループの実装（`handwritten` または `prebuilt`） | `GRAPH_IMPL` |
| `[graph]` | `recursion_limit` | メインReActループ（agent→tools遷移）の最大反復回数。超過時は打ち切りメッセージを表示 | `GRAPH_RECURSION_LIMIT` |
| `[graph]` | `connection_error_max_retries` | LLMサーバーとの通信エラー（接続失敗・5xx等）検知時、直近接続先を一時クールダウンした上でグラフを再構築し同じ反復を自動リトライする回数（メインエージェント用。`0`でリトライせず通信エラーを通知して中断） | `GRAPH_CONNECTION_ERROR_MAX_RETRIES` |
| `[graph]` | `max_parallel` | メインエージェントのツール呼び出し（ImageAwareToolNode）の同時実行数上限。1以上でSemaphore(N)ガード、0以下でガード無効化。`dispatch_agent`/`dispatch_agent_batch` はこの枠を使わない（`[subagent].max_parallel` がガードし、待っている間も画面に「順番待ち」として表示される） | `GRAPH_TOOL_MAX_PARALLEL` |
| `[graph]` | `token_guard_enabled` | メインエージェントのトークン量ガード（直近1回の応答が閾値到達で引継ぎプロンプトへ差し替え）の有効/無効 | `GRAPH_TOKEN_GUARD_ENABLED` |
| `[graph]` | `token_guard_soft_threshold` | 上記ガードが発動するトークン数閾値。実測: この仕組みが無い状態では1リクエストあたり24,833→128,000まで単調増加しコンテキスト上限で停止した事例あり | `GRAPH_TOKEN_GUARD_SOFT_THRESHOLD` |
| `[graph]` | `handoff_prompt_path` | 上記ガード発動時に差し込む、新しいチャットへの引継ぎ手順を指示するMarkdownファイルのパス | `GRAPH_HANDOFF_PROMPT_PATH` |
| `[subagent]` | `max_iterations` | `dispatch_agent` の内部ReActループの最大反復回数 | `SUBAGENT_MAX_ITERATIONS` |
| `[subagent]` | `max_parallel` | `dispatch_agent` の実LLM呼び出しの同時実行数上限。1以上でSemaphore(N)ガード、0以下でガード無効化 | `SUBAGENT_MAX_PARALLEL` |
| `[subagent]` | `batch_max_groups` | `dispatch_agent_batch` が1回で起動してよいグループ（サブエージェント）数の上限。超える場合はジョブを起動せずエラー。同時実行数ではない。0以下で無制限 | `SUBAGENT_BATCH_MAX_GROUPS` |
| `[subagent]` | `batch_stop_after_unreachable_groups` | `dispatch_agent_batch` で、LLMのタイムアウト・通信エラーが再試行後も続いて打ち切られたグループがこの数に達したら、未起動のグループを起動せず「未実行」として返す。0以下で無効 | `SUBAGENT_BATCH_STOP_AFTER_UNREACHABLE_GROUPS` |
| `[subagent]` | `lookup_files_per_agent` | 情報探索（質問に答えるためにファイルを開いて確かめる調査）で、1つのサブエージェントが自分で開いてよい元ファイル数（既定2、1未満は1）。ナレッジ検索・Grep 等で開くべきファイルがこれを超えたら、サブエージェントは読まずにファイル一覧を返し、メインが `dispatch_agent_batch(files=...)` でこの数ずつ別の explore へ割り振る。プロンプトから `${subagent_lookup_files_per_agent}` で参照 | `SUBAGENT_LOOKUP_FILES_PER_AGENT` |
| `[subagent]` | `token_guard_enabled` | サブエージェントのトークン使用量ガードの有効/無効 | `SUBAGENT_TOKEN_GUARD_ENABLED` |
| `[subagent]` | `token_guard_soft_threshold` | ソフト警告（注意メッセージ注入）のトークン閾値 | `SUBAGENT_TOKEN_GUARD_SOFT_THRESHOLD` |
| `[subagent]` | `token_guard_hard_threshold` | ハード打ち切りのトークン閾値 | `SUBAGENT_TOKEN_GUARD_HARD_THRESHOLD` |
| `[subagent]` | `token_guard_soft_warning_text` | ソフト警告到達時に注入する注意メッセージの文言（`write_thread_note`への書き出しを促しつつ、ツール呼び出し自体は禁止しない） | `SUBAGENT_TOKEN_GUARD_SOFT_WARNING_TEXT` |
| `[subagent]` | `empty_response_max_retries` | 空応答の再試行回数 | `SUBAGENT_EMPTY_RESPONSE_MAX_RETRIES` |
| `[subagent]` | `background_job_retention_seconds` | `dispatch_agent` のジョブが終了後、`check_dispatch_agent_job` で一度も取得されないまま残ってよい秒数 | `SUBAGENT_BACKGROUND_JOB_RETENTION_SECONDS` |
| `[subagent]` | `background_min_poll_interval_seconds` | `check_dispatch_agent_job` を連続で呼べる最短間隔秒数。0以下で無効化 | `SUBAGENT_BACKGROUND_MIN_POLL_INTERVAL_SECONDS` |
| `[subagent]` | `background_min_poll_message` | 上記間隔未満で呼ばれた際にLLMへ返すメッセージのテンプレート（`{wait_remaining}`/`{job_id}`/`{min_interval}` を埋め込み可）。空欄なら既定文言 | `SUBAGENT_BACKGROUND_MIN_POLL_MESSAGE` |
| `[subagent]` | `background_inline_wait_max_seconds` | `dispatch_agent` がジョブ完了をLLMを介さずコード側で待つ上限秒数。超過時のみ `job_id` を返してLLMへ制御を戻す | `SUBAGENT_BACKGROUND_INLINE_WAIT_MAX_SECONDS` |
| `[subagent]` | `background_progress_push_interval_seconds` | 待機中、人間向けに経過秒数・反復回数・進捗メモをチャットへ直接送る間隔（秒）。最初の表示以後は、今している動作（【思考中】等）が変わったら間隔を待たずに書き換える（最短1秒空ける） | `SUBAGENT_BACKGROUND_PROGRESS_PUSH_INTERVAL_SECONDS` |
| `[subagent]` | `background_llm_timeout_max_retries` | 実行中のLLM呼び出しがタイムアウトした場合、モデルを再構築して同じ反復を再試行する最大回数 | `SUBAGENT_BACKGROUND_LLM_TIMEOUT_MAX_RETRIES` |
| `[subagent]` | `agent_type_run_script_allowlist` | `dispatch_agent`の`agent_type`ごとに`run_script`で呼べるスキル/スクリプトを絞り込むホワイトリスト（`[[agent_type, 対象], ...]`形式、対象は`"スキル名"`または`["スキル名","スクリプトファイル名"]`、空欄なら既定19件。登録がある`agent_type`は`{{skills}}`の一覧も登録スキルのみに絞られる（絞り込みたくない場合は`{{skills}}`の代わりに`{{all_skills}}`を使う）） | `SUBAGENT_AGENT_TYPE_RUN_SCRIPT_ALLOWLIST` |
| `[user_response_timeouts]` | `approval_seconds` | `approve_plan`／`run_script`・`execute_python_code`の個別実行確認でユーザー応答を待つ秒数。`0`で無期限待ち。`approve_plan`については`[plan] auto_approve = false`（手動承認）のときだけ使う | `APPROVAL_TIMEOUT_SECONDS` |
| `[user_response_timeouts]` | `ask_user_question_seconds` | `AskUserQuestion`（自由記述質問。`labels`省略時は単一入力、指定時は複数項目フォーム）でユーザー応答を待つ秒数。`0`で無期限待ち | `ASK_USER_QUESTION_TIMEOUT_SECONDS` |
| `[user_response_timeouts]` | `ask_user_choice_seconds` | `ask_user_choice`（選択肢質問）でユーザー応答を待つ秒数。`0`で無期限待ち | `ASK_USER_CHOICE_TIMEOUT_SECONDS` |
| `[user_response_timeouts]` | `show_cad_viewer_seconds` | 以前の 3D ビューアの待ち時間。`[cad_viewer] timeout_seconds` が無いときだけ使う（config.ini からは外した）。環境変数 `SHOW_CAD_VIEWER_TIMEOUT_SECONDS` は、`CAD_VIEWER_TIMEOUT_SECONDS` が無ければ config.ini の `timeout_seconds` より優先する | `SHOW_CAD_VIEWER_TIMEOUT_SECONDS` |
| `[cad_viewer]` | `enabled` | 3D ビューア（`show_cad_viewer`）を使えるようにするか。`false` ならツールはエラーを返す | `CAD_VIEWER_ENABLED` |
| `[cad_viewer]` | `timeout_seconds` | 3D ビューア専用のタイムアウト。ビューアの「閉じる」を待つ秒数（既定 43200 = 12 時間）。過ぎるとビューアを閉じる。開くまでの変換・「保存」の書き出し（サブプロセス）の上限にも使う（`[scripts] timeout` より短くはしない）。ブラウザを閉じたまま待ち続けないよう、0 以下（無期限）は勧めない | `CAD_VIEWER_TIMEOUT_SECONDS` |
| `[cad_viewer]` | `max_triangles` | ビューアへ送る三角形の上限（既定 3000000）。B-rep は超えたら粗く作り直し、それでも超えれば（STL は超えた時点で）エラー。0 以下で無制限。曲面の多い STL は三角形 100 万個でデータ約 500MB・変換に約 40 秒・メモリ 3〜4GB を使う。増やす場合は変換の時間（`timeout_seconds` で打ち切る）とメモリの余裕を確かめる | `CAD_VIEWER_MAX_TRIANGLES` |
| `[cad_viewer]` | `linear_deflection_ratio` | 曲面を三角形に分けるときの許容差（形の対角線の長さに対する割合、既定 0.005） | `CAD_VIEWER_LINEAR_DEFLECTION_RATIO` |
| `[cad_viewer]` | `angular_deflection_deg` | 曲面を三角形に分けるときの角度の許容差（度、既定 20）。面の大きさによらず効くので `min_mesh_size` と組で使う | `CAD_VIEWER_ANGULAR_DEFLECTION_DEG` |
| `[cad_viewer]` | `min_mesh_size` | CAD を三角形に分けるときの三角形の辺の最小の長さ（モデルの単位、既定 1）。細かい角度で小さい穴・フィレットの三角形が爆発的に増えるのを防ぐ。モデルの対角の 1% を上限にする（小さい部品の穴がつぶれないように）。0 以下で使わない | `CAD_VIEWER_MIN_MESH_SIZE` |
| `[cad_viewer]` | `surface_analysis_on_open` | `surface_analysis = true` のとき、CAD（STEP・IGES・BREP・BIN）のゼブラ・曲率のデータ（`analysis_angular_deflection_deg` の細かい三角形と頂点ごとの法線・主曲率）を開くときに作るか（既定 false）。false なら表示用の細かさだけで早く開き、ビューアでゼブラ・曲率を初めて選んだときに作ってビューアのデータを置き換える（キャッシュに残す）。比較モデルのある表示は開くときに作る | `CAD_VIEWER_SURFACE_ANALYSIS_ON_OPEN` |
| `[cad_viewer]` | `analysis_angular_deflection_deg` | `surface_analysis = true` のとき、CAD の曲面を三角形に分ける角度の許容差（度、既定 0.1）。表示用の `angular_deflection_deg` を粗くしたまま、ゼブラの縞が三角形の辺で折れないよう細かく分ける。`angular_deflection_deg` 以上なら効かない。`max_triangles` を超えるときは `angular_deflection_deg` に戻す | `CAD_VIEWER_ANALYSIS_ANGULAR_DEFLECTION_DEG` |
| `[cad_viewer]` | `stl_region_angle_deg` | STL の三角形を 1 つの面（平面領域）にまとめる法線の角度差の上限（度、既定 1） | `CAD_VIEWER_STL_REGION_ANGLE_DEG` |
| `[cad_viewer]` | `screenshot_enabled` | 指示付きで確定したときにビューアの画面を撮って LLM へ見せるか（既定 `true`。画像を読めないモデル・数値だけで足りるときは `false`） | `CAD_VIEWER_SCREENSHOT_ENABLED` |
| `[cad_viewer]` | `screenshot_long_side_pixels` | 指示付きで確定したときに撮って LLM へ見せるビューアの画面の長辺（ピクセル、既定 512。0 以下で撮らない） | `CAD_VIEWER_SCREENSHOT_LONG_SIDE_PIXELS` |
| `[cad_viewer]` | `step_write_schema` | 「保存」で書く STEP のスキーマ。`auto`（元の STEP と同じ、元が STEP でない・版が分からなければ AP214・既定）・`AP203`・`AP214`・`AP242`。PMI は AP242 でだけ書ける | `CAD_VIEWER_STEP_WRITE_SCHEMA` |
| `[cad_viewer]` | `cache_dir` | CAD ファイルから作ったビューア用データのキャッシュの置き場（既定 `${common_data_dir}/cad_cache`）。同じファイル・同じ設定なら形を読み直さずに使う | `CAD_VIEWER_CACHE_DIR` |
| `[cad_viewer]` | `cache_max_mb` | そのキャッシュの合計の上限（MB、既定 2048）。超えたら使った時刻の古いものから消す。0 以下で使わない（溜まっていた分は本体の起動時に消す） | `CAD_VIEWER_CACHE_MAX_MB` |
| `[cad_viewer]` | `hole_topology_tolerance` | 開いたサーフェース・メッシュの穴を探すトポロジートレランス（モデルの単位、既定 0.1）。隙間がこれ以下の境目はつながっているとみなす。0 以下で探さない | `CAD_VIEWER_HOLE_TOPOLOGY_TOLERANCE` |
| `[cad_viewer]` | `sew_tolerance` | 面の縫合の縫合トレランス（モデルの単位、既定 0.5）。別の面どうしの縁がこれ以下で並んでいれば縫い合わせる。ビューアの「縫合」の初めの値 | `CAD_VIEWER_SEW_TOLERANCE` |
| `[cad_viewer]` | `sew_on_open` | 開いたときに `sew_tolerance` で縫合しておくか（既定 `false`。ビューアの「縫合」で後から縫合できる） | `CAD_VIEWER_SEW_ON_OPEN` |
| `[cad_viewer]` | `hole_normal_angle_deg` | 穴にマウスを乗せたとき、同じ向きとしてまとめる法線の角度差（度、既定 3。表裏は問わない。ビューアで変えられる） | `CAD_VIEWER_HOLE_NORMAL_ANGLE_DEG` |
| `[cad_viewer]` | `hole_size_tolerance` | 穴をまとめるときの穴サイズ誤差（モデルの単位、既定 0.3。0 以下なら初めは外す。ビューアの「サイズ ±」で変えられる） | `CAD_VIEWER_HOLE_SIZE_TOLERANCE` |
| `[cad_viewer]` | `connected_face_angle_deg` | 「連続面」で隣の面へ広げる境目の折れ角の上限（度、既定 0、上限 180。0 以下なら初めは外す。ビューアの「折れ角 ≤」で変えられる） | `CAD_VIEWER_CONNECTED_FACE_ANGLE_DEG` |
| `[cad_viewer]` | `datum_pad_radius` | データムで合わせるとき ① の上の点のデータムを比較モデルの表面に当てる範囲（クリックした点の周りの半径、モデルの単位、既定 5。0 = 形の対角線の 1/50。ビューアの「当て面 R」で変えられる） | `CAD_VIEWER_DATUM_PAD_RADIUS` |
| `[cad_viewer]` | `datum_d_weight` | データム D を「優先」で使うときの D の重み（A・B・C を 1 として、既定 0.3。「平均」では使わない） | `CAD_VIEWER_DATUM_D_WEIGHT` |
| `[cad_viewer]` | `datum_hole_edge_fit` | 基準穴の縁に当てはめた形の、ピンの相手にする縁の位置（0 = 先端・0.5 = 当てはめた形・1 = いちばん奥。既定 0。ビューアの「縁」で変えられる） | `CAD_VIEWER_DATUM_HOLE_EDGE_FIT` |
| `[cad_viewer]` | `datum_hole_edge_sigma` | 基準穴の縁の当てはめに使う点（当てはめからのずれが標準偏差のこの倍以内。既定 3、0 で全点。ビューアで変えられる） | `CAD_VIEWER_DATUM_HOLE_EDGE_SIGMA` |
| `[cad_viewer]` | `align_prewarm` | 比較モデル（②③④）のあるビューアを開いた直後に、位置合わせに使う ① の表面の索引と比較モデルの三角形を裏で作っておくか（既定 true。false なら初めて位置合わせしたときに作る） | `CAD_VIEWER_ALIGN_PREWARM` |
| `[cad_viewer]` | `package_compression` | ブラウザへ送る 3D データを deflate で縮めるか（既定 true。全体で 1/3 ほどになり、LAN 越しの転送が短くなる。同じ PC でしか開かないなら false でもよい） | `CAD_VIEWER_PACKAGE_COMPRESSION` |
| `[cad_viewer]` | `parallel_loads` | 比較モデルのあるビューアで、① ② ③ ④ と偏差を測る ① の細かい三角形を同時に作る数の上限（既定 3。メモリーが足りなければ下げる。1 で 1 つずつ） | `CAD_VIEWER_PARALLEL_LOADS` |
| `[cad_viewer]` | `ai_enabled` | ビューアの右のパネルの「AI」（指示した操作を AI がビューアで実行する）を出すか（既定 true） | `CAD_VIEWER_AI_ENABLED` |
| `[cad_viewer]` | `ai_model_role` | その AI が使う接続先（`main` = `[llm] url`、`sub` = `[llm] sub_url`。無ければ url と同じ。既定 sub） | `CAD_VIEWER_AI_MODEL_ROLE` |
| `[cad_viewer]` | `max_iterations` | 右のパネルの AI が 1 回の指示で回す周回の上限（1 周は AI を 1 回呼んで、ビューアを操作するかツールを使う。サブエージェントの ReAct ループの 1 周と同じ数え方。`[subagent] max_iterations` はプロンプトのバッチサイズも兼ねるので分けている。1 以上、既定 100） | `CAD_VIEWER_MAX_ITERATIONS` |
| `[cad_viewer]` | `ai_screenshot_long_side_pixels` | その AI が `screenshot` で撮った画面を、次の手番に画像として見せるときの長辺（既定 768。0 で見せない。画像を読めないモデルではそうする） | `CAD_VIEWER_AI_SCREENSHOT_LONG_SIDE_PIXELS` |
| `[cad_viewer]` | `ai_skills_dir` | その AI 専用のスキルの置き場（既定 `["${common_data_dir}/cad_viewer_skills"]`。`project_locohane_dir` と同じリスト形式で複数指定でき、同じ名前はリストの後方を優先。存在しないフォルダは無視。空で使わない）。同梱スキル（`skills/`）は無条件ですべて使え、同じ名前ならこちらが優先 | `CAD_VIEWER_AI_SKILLS_DIR` |
| `[cad_viewer]` | `ai_write_enabled` | その AI に Write・Edit を持たせるか（既定 true。書けるのは作業ディレクトリの下だけ。ビューアは計画の承認の後だけ開くので、承認のための中断は無い） | `CAD_VIEWER_AI_WRITE_ENABLED` |
| `[cad_viewer]` | `ai_memory_enabled` | その AI に永続メモリー（メインの AI と同じ。search_memory・read_memory・list_memories・create_memory・update_memory）を持たせるか（既定 true） | `CAD_VIEWER_AI_MEMORY_ENABLED` |
| `[plan]` | `allow_badge_unlock` | Plan Mode バッジの双方向切り替えを許可するか | `PLAN_ALLOW_BADGE_UNLOCK` |
| `[plan]` | `reset_approval_on_recreate` | 承認済み（Edit Automatically）状態で`create_plan`を再度呼んだ際、`plan_approved`を無条件でリセットしてPlan Modeへ戻すか。`false`なら承認状態を維持したままstepsだけ差し替える | `PLAN_RESET_APPROVAL_ON_RECREATE` |
| `[plan]` | `reset_approval_on_new_message` | 新しいユーザーメッセージを受け取るたびに`plan_approved`を無条件でリセットしてPlan Modeへ戻すか。`false`なら承認状態をメッセージをまたいで維持する（`thinking_loop_guard`のリトライ上限到達後、ユーザーが続行メッセージを送っても再承認が不要になる） | `PLAN_RESET_APPROVAL_ON_NEW_MESSAGE` |
| `[plan]` | `auto_approve` | `approve_plan`呼び出し時に計画を自動承認するか。`true`（同梱の`config.ini`の既定）なら確認を挟まずそのまま実行に進む。`false`にすると承認/拒否ボタンを表示し、ユーザーが手動で承認するまで書き込み系ツールを実行しない。どちらでも、計画が未承認の間は書き込み系ツールがブロックされる（キー自体が無いときは`false`として扱う） | `PLAN_AUTO_APPROVE` |
| `[plan]` | `plan_approval_exempt_scripts` | `run_script`/`run_script_background`の計画承認（Plan Mode）を免除する読み取り専用スクリプトのホワイトリスト（`[["スキル名","スクリプトファイル名"], ...]`形式、空欄なら既定7件）。免除は承認のみで、`[main_agent_tool_guard]`によるメインエージェントからの直接呼び出し制限は別枠 | `PLAN_APPROVAL_EXEMPT_SCRIPTS` |
| `[default_workdir]` | `dir` | エージェントの既定の作業ディレクトリのベース。実際の書き込み・`run_script`のcwdはこの配下の自セッション専用サブディレクトリ`_tmp_<name>`に限定される（`dir`直下への書き込みは許可されない） | `DEFAULT_WORKDIR` |
| `[default_workdir]` | `allow_sandbox_dir` | セッション分離の外側で常時書き込みを許可する追加ディレクトリのリスト（`[{"dir": "パス", "allow_entries": [["スキル名","スクリプトファイル名"], "execute_python_code", ...]}, ...]`形式）。対象は書き込みサンドボックスガードを持つ `run_script`/`run_script_background`・`execute_python_code`/`execute_python_code_background`・`Write`/`Edit`（以前は `run_script` 系だけで、`execute_python_code` 等は登録しても止められていた）。`allow_entries` にはツール名（同期版の名前はバックグラウンド版にも効く）か `[スキル名, スクリプトファイル名]`（そのスクリプトだけ）を書く。各要素の`allow_entries`を空リストにすると、対象を問わずそのディレクトリへ無制限に書き込み可能になる。登録したディレクトリはスレッドを問わず常時書き込み可能になる点に注意（既定は空リストで無効） | `ALLOW_SANDBOX_DIR` |
| `[default_workdir]` | `retention_days` | 上記 `dir` 配下のファイル保持日数（0以下で自動削除無効） | `DEFAULT_WORKDIR_RETENTION_DAYS` |
| `[skill_creator]` | `draft_dir` | ユーザー別ドラフトスキルの置き場（既定 `${common_data_dir}/skill_drafts`）。スキル走査対象と重なると起動時エラー | `SKILL_DRAFT_DIR` |
| `[skill_creator]` | `other_users_drafts` | 他ユーザーのドラフトの扱い。`hidden`（既定）／`listed`／`readable`／`full`（「ドラフトスキル（ユーザー別）と昇格」参照） | `SKILL_OTHER_USERS_DRAFTS` |
| `[skill_creator]` | `archive_dir` | 昇格したドラフトの退避先（既定 `${common_data_dir}/skill_drafts_archive`）。スキル走査対象・`draft_dir` と重なると起動時エラー | `SKILL_ARCHIVE_DIR` |
| `[skill_lab]` | `tryout_repeats` | スキル安定化トライアウトの回数の既定値（正式スキルへの昇格（スキル研究室・promote-skill）で各ケースをこの回数だけ繰り返し、全回合格で合格。既定10）。スキル研究室ではテーマごとに「テーマの設定」で変えられる（空欄ならこの値）。以前は `[skill_creator]` にあった（旧い `config_overrides.json` の書き方・環境変数 `SKILL_TRYOUT_REPEATS` も読む） | `SKILL_LAB_TRYOUT_REPEATS` |
| `[skill_lab]` | `instance_locohane_dir` | インスタンス専用の拡張ディレクトリで、スキル研究室・promote-skill の昇格先（既定 `${instance_dir}` = `instances/<インスタンス名>`。`skills/`・`agents/`・回帰テスト用の `evals/<テーマID>/` を置く）。昇格先（対象）のインスタンスの値が使われる。本体も `project_locohane_dir` と同じく `skills/`・`agents/`・`LOCOHANE.md` を検知し、そのどれよりも後方（最優先）で常に走査する（`project_locohane_dir` を上書きしても外れない） | `INSTANCE_LOCOHANE_DIR` |
| `[skill_lab]` | `max_iterations` | スキル調整ループの最大反復回数（既定8）。研究テーマの対象インスタンスの値が使われる（担当ワーカーの設定ではない）。再開すると数え直す。テーマごとに「上級者向け設定」で上書きできる | `SKILL_LAB_MAX_ITERATIONS` |
| `[skill_lab]` | `max_hours` | 反復1回（評価1回 + 失敗時の修正1回）に使ってよい最大時間（既定0 = 無制限。時間がかかっても完遂させる。設定すると評価の途中で超えたら打ち切る）。対象インスタンスの値が使われ、テーマごとに上書きできる | `SKILL_LAB_MAX_HOURS` |
| `[skill_lab]` | `case_timeout_seconds` | 評価の1ケースの会話に使ってよい秒数（既定14400 = 4時間、0で無制限）。本当に止まったときの保険で、ケースの `timeout_seconds` が長ければそちら（短くはしない）。過ぎたらそこまでの記録付きで「時間切れ」 | `SKILL_LAB_CASE_TIMEOUT_SECONDS` |
| `[skill_lab_worker]` | `poll_interval_seconds` | ワーカーが処理待ちのテーマを探す間隔（既定10秒）。このセクションはスキル調整ワーカーの設定画面にだけ出る（本体には出ない）。これ以外の項目は、スキル研究室の「テーマの設定」→「上級者向け設定」でテーマごとに上書きできる（空欄ならワーカーの値） | `SKILL_LAB_POLL_INTERVAL_SECONDS` |
| `[skill_lab_worker]` | `fixer_max_file_chars` | AI に渡す資産ファイル1つあたりの最大文字数（既定20000） | `SKILL_LAB_FIXER_MAX_FILE_CHARS` |
| `[skill_lab_worker]` | `transcript_excerpt_chars` | AI に渡す実行の記録の抜粋の最大文字数（1回分、既定20000） | `SKILL_LAB_TRANSCRIPT_EXCERPT_CHARS` |
| `[skill_lab_worker]` | `excerpt_user_chars` / `excerpt_thinking_chars` / `excerpt_ai_text_chars` / `excerpt_ai_note_chars` / `excerpt_tool_args_chars` / `excerpt_tool_result_chars` / `excerpt_subagent_args_chars` / `excerpt_subagent_result_chars` | 上の抜粋の項目ごとの最大文字数（利用者の指示2048・思考4000（末尾から。0で渡さない）・最終本文4000・ツールを呼ぶときの本文1000・ツールの引数2000・結果3000・サブエージェントの中の引数1000・結果1000） | `SKILL_LAB_EXCERPT_*` |
| `[skill_lab_worker]` | `judge_spec_chars` / `judge_answer_chars` / `judge_checks_chars` / `judge_criteria_chars` | AI judge・機械判定の見直しに渡す仕様12000・最終回答8000・落ちた照合6000・ケースの judge 4000 の最大文字数 | `SKILL_LAB_JUDGE_*` |
| `[skill_lab_worker]` | `eval_parallel_runs` | 評価（ループ・トライアウト・AI 修正の試し）で同時に流す回の数（既定1）。推論サーバーの同時処理枠（llama.cpp の `-np` 等）に合わせると、回数の多い評価が速く終わる（`evals/run_all.py --jobs`） | `SKILL_LAB_EVAL_PARALLEL_RUNS` |
| `[skill_lab_worker]` | `fixer_agent` / `fixer_agent_max_steps` / `fixer_agent_max_trials` / `fixer_agent_trial_repeats` / `fixer_agent_read_chars` / `fixer_agent_context_chars` | AI 修正を Agent（記録を調べ、修正案を試してから直す）で行うか（既定 true。false で1回の LLM 呼び出し）、Agent の手数の上限（既定40）、修正案を試しに評価できる回数（1回の修正あたり、既定3。0で試さない）、試しで各ケースを実行する回数（既定3）、1回で読める文字数（既定12000）、会話がこの文字数を超えたら古い結果から短くする（既定150000） | `SKILL_LAB_FIXER_AGENT` 等 |
| `[skill_lab_worker]` | `fixer_max_files_per_fix` / `fixer_max_reverts` | 1回の AI 修正で変えてよいファイルの数（既定2。0で制限なし）と、合格していたケースを壊した直しの取り消しが何回に達したら止めるか（既定3。0で止めない） | `SKILL_LAB_FIXER_MAX_FILES_PER_FIX` / `SKILL_LAB_FIXER_MAX_REVERTS` |
| `[skill_lab_worker]` | `tryout_stop_on_first_failure` / `evaluate_baseline` / `restore_best_state` / `report_ai_summary` | トライアウトを最初の不合格で打ち切る・改良前の版を最初に評価する・止まったとき一番よかった内容に戻す・終わったとき AI に総括を書かせる（どれも既定 true） | `SKILL_LAB_TRYOUT_STOP_ON_FIRST_FAILURE` 等 |
| `[skill_lab_worker]` | `fixer_failed_runs_per_case` / `fixer_history_iterations` | 修正を頼むときに見せる、ケースごとの落ちた回の数（既定2）と、これまでの反復の数（試した直しの中身・その後も落ちたケース。既定6） | `SKILL_LAB_FIXER_FAILED_RUNS_PER_CASE` / `SKILL_LAB_FIXER_HISTORY_ITERATIONS` |
| `[skill_lab]` | `temp_dir` | 評価（`evals/run_all.py`・`run_case.py`、スキル研究室のループ・1回試行・トライアウトを含む）が実行中に使う一時フォルダの置き場（既定 `${common_data_dir}/evals_temp`）。評価対象インスタンスの値が使われる。OS の一時フォルダは使わない。`[data_backup]` の対象外 | `SKILL_LAB_TEMP_DIR` |
| `[skill_lab]` | `temp_retention_hours` | 強制終了等で残った一時フォルダを、最後の更新（中のファイルを含む）からこの時間を過ぎたら自動削除する（既定24。評価中のフォルダは更新され続けるので消えない。0以下で削除しない）。評価の開始時、本体の起動時と下記の間隔ごと、スキル調整ワーカーの下記の間隔ごとに行う | `SKILL_LAB_TEMP_RETENTION_HOURS` |
| `[skill_lab]` | `temp_cleanup_interval_hours` | 上記の自動削除のチェック間隔（時間、既定1） | `SKILL_LAB_TEMP_CLEANUP_INTERVAL_HOURS` |
| `[skill_lab]` | `copy_memory_types` | 評価の開始時に本番のメモリーから写す種類（カンマ区切り、既定 `glossary`）。評価のメモリーは毎回空から始まる（カンニング防止）が、社内の用語辞書が無いと本番と同じように言葉を解釈できないため。写すのは本番でも誰でも読めるもの（共通・各ユーザーの共有のもの。個人用・機密の目印があるものは除く）だけ。空欄なら写さない | `SKILL_LAB_COPY_MEMORY_TYPES` |
| `[skill_lab]` | `verify_timeout_seconds` | ケースの `verify_script`（会話の後に作業フォルダの生成物を確かめるスクリプト）の制限時間（秒、既定120） | `SKILL_LAB_VERIFY_TIMEOUT_SECONDS` |
| `[skill_lab]` | `record_thinking_chars` | 評価の記録（results.json）に残すアシスタントの思考の最大文字数（1回の LLM 呼び出し分、既定4000。0で残さない）。スキル研究室の AI 修正・judge が判断の理由を分析するのに使う | `SKILL_LAB_RECORD_THINKING_CHARS` |
| `[default_workdir]` | `cleanup_interval_hours` | default_workdir 自動削除チェック間隔（時間） | `DEFAULT_WORKDIR_CLEANUP_INTERVAL_HOURS` |
| `[log]` | `dir` | ログ出力先 | `LOG_DIR` |
| `[log]` | `level` | ログの詳細度。`info`（現行仕様、ツール呼び出しの概要のみ）／`debug`（ツール呼び出しの全引数・全結果・LLM応答本文・thinkingまで記録）／`none`（ログを一切生成しない） | `LOG_LEVEL` |
| `[log]` | `clear_on_startup` | 起動のたびに `app.log` を空にしてから書き始めるか（`false`＝従来通り追記） | `LOG_CLEAR_ON_STARTUP` |
| `[log]` | `max_lines` | app_*.log の最大行数（超過時にローテーション） | `LOG_MAX_LINES` |
| `[log]` | `retention_days` | ローテーション済み app_*.log の保持日数 | `LOG_RETENTION_DAYS` |
| `[log]` | `cleanup_interval_hours` | app_*.log 自動削除チェック間隔（時間） | `LOG_CLEANUP_INTERVAL_HOURS` |
| `[thinking_loop_guard]` | `enabled` | ループ検知＆ループガード＆リトライ機能の有効/無効 | `THINKING_LOOP_GUARD_ENABLED` |
| `[thinking_loop_guard]` | `target` | ループ検知の監視対象（`all`: 思考と本文の両方 / `content_only`: 本文だけを監視し、思考のループは`[llm].reasoning_budget`での打ち切りに任せる。`thinking_only`: 思考だけを監視し、本文は対象外。`content_only`で思考予算が無制限なら起動時に警告）。比較は同じチャネル（思考／本文）の中で行うため、思考の内容を本文へそのまま書き写してもループとは判定しない | `THINKING_LOOP_GUARD_TARGET` |
| `[thinking_loop_guard]` | `window_chars` | ループ判定対象とする直近テキストのウィンドウ文字数 | `THINKING_LOOP_GUARD_WINDOW_CHARS` |
| `[thinking_loop_guard]` | `check_interval_chars` | 何文字増えるごとに再チェックするか | `THINKING_LOOP_GUARD_CHECK_INTERVAL_CHARS` |
| `[thinking_loop_guard]` | `confirm_count` | ループ確定と判定するまでの連続成立回数（誤検知防止） | `THINKING_LOOP_GUARD_CONFIRM_COUNT` |
| `[thinking_loop_guard]` | `max_history_chars` | 反復検知で比較対象とする過去履歴の上限文字数 | `THINKING_LOOP_GUARD_MAX_HISTORY_CHARS` |
| `[thinking_loop_guard]` | `match_ratio_threshold` | 直近ウィンドウとの最長一致率がこの値を超えたらループ候補とみなす閾値 | `THINKING_LOOP_GUARD_MATCH_RATIO_THRESHOLD` |
| `[thinking_loop_guard]` | `max_retries` | ループ検知後、注意メッセージを注入して再試行する最大回数 | `THINKING_LOOP_GUARD_MAX_RETRIES` |
| `[thinking_loop_guard]` | `empty_response_max_retries` | メインエージェントの空応答（tool_callsもcontentも無い応答）を検知した際の再試行最大回数 | `THINKING_LOOP_GUARD_EMPTY_RESPONSE_MAX_RETRIES` |
| `[thinking_loop_guard]` | `nudge_messages` | ループ検知後に注入する注意メッセージ（複数指定可） | `THINKING_LOOP_GUARD_NUDGE_MESSAGES` |
| `[read_volume_guard]` | `enabled` | 作業ディレクトリに読み取り対象のファイル（画像・PDF・Office・md/txt/csv/json。セッションの一時フォルダ `_tmp_…` の下は除く）が多いとき、何も読む前に、時間がかかることを伝えて（所要時間の数字は出さない）「全部読む／フォルダごとに代表だけ読む／中止」をユーザーに確認する（`src/tools/_read_volume_guard.py`）。聞くのは、構造調査の explore が終わった直後（その explore が Glob で調べたフォルダの下を数え、答えを結果に付けてメインへ返す）か、構造調査を経ずに読み取りの委譲（同じ応答に並んだ2本以上の explore/worker、または `dispatch_agent_batch`）が来たときの実行前の、早いほう。コードがセッションにつき1回だけ聞き、答えは使い回す。応答がタイムアウトしたら代表だけ読んで（ラフ読み）続ける | `READ_VOLUME_GUARD_ENABLED` |
| `[read_volume_guard]` | `threshold_files` | このファイル数を超えたら確認する（既定 30） | `READ_VOLUME_GUARD_THRESHOLD_FILES` |
| `[read_volume_guard]` | `ask_timeout_seconds` | この確認の応答待ちの秒数（既定 30）。過ぎたら代表だけ読んで続ける。`[user_response_timeouts] ask_user_choice_seconds` が 0（無期限）でも、この確認だけはこの秒数で切る。0 で無期限待ち | `READ_VOLUME_GUARD_ASK_TIMEOUT_SECONDS` |
| `[read_volume_guard]` | `sample_files_per_folder` | 「代表だけ読む」で1フォルダから読むファイル数（既定 2） | `READ_VOLUME_GUARD_SAMPLE_FILES_PER_FOLDER` |
| `[tool_loop_guard]` | `enabled` | 全く同じ応答（本文とツール呼び出しの名前・引数）を連続で繰り返すループを検知する機能の有効/無効（`src/tool_loop_guard.py`）。ツールの結果やエラーかどうかは比べない。検知したら`[thinking_loop_guard]`と同じ仕組みで、繰り返した応答とその結果を会話履歴から取り除いたうえで（残すとモデルが同じ呼び出しを書き写し続けるため）、注意メッセージに「何を繰り返したか」を添えて再試行し、`max_retries`（思考のループと合算）で停止してユーザーに通知する。サブエージェントは上限でそこまでの経過を返して打ち切る。モデルにツール呼び出しを強制する`tool_choice`はQwen3.6では効かないため使わない | `TOOL_LOOP_GUARD_ENABLED` |
| `[tool_loop_guard]` | `max_repeats` | 全く同じ応答が何回連続したらループとみなすか（1以下で無効） | `TOOL_LOOP_GUARD_MAX_REPEATS` |
| `[tool_loop_guard]` | `nudge_messages` | ループ検知後に注入する注意メッセージ（複数指定可。思考のループとは別に数えた回数の順に使い、末尾に何を繰り返したかが自動で添えられる） | `TOOL_LOOP_GUARD_NUDGE_MESSAGES` |
| `[tool_loop_guard]` | `exclude_tools` | このツールだけを呼ぶ応答は数えない（状態確認のポーリング等。リスト形式、既定`["check_script_job", "check_dispatch_agent_job"]`） | `TOOL_LOOP_GUARD_EXCLUDE_TOOLS` |
| `[thinking_control]` | `enabled` | ReActループの各ステップで、直前の履歴の形から思考レベル（`off`/`low`/`medium`/`high`/`xhigh`）をルールで選び、リクエストごとに切り替える機能全体の有効/無効（`src/llm/thinking_control.py`）。`off`は`enable_thinking=false`、それ以外は思考予算の大小で表すため、プロンプトの先頭部分は変わらずKVキャッシュは外れない（`reasoning_effort`はテンプレート次第でシステムプロンプトが変わるため切り替えに使わない）。`false`なら従来と全く同じリクエスト。`[llm]`側で思考が無効なら働かない。判定はアプリログの`thinking_control:`行（レベル・判定理由・直前ステップの思考文字数・予算での打ち切り・本文への漏れ）で確認できる | `THINKING_CONTROL_ENABLED` |
| `[thinking_control]` | `apply_to_main` / `apply_to_sub` | メインエージェント / サブエージェントのループに適用するか（要約・圧縮のLLM呼び出しには常に適用しない） | `THINKING_CONTROL_APPLY_TO_MAIN` / `THINKING_CONTROL_APPLY_TO_SUB` |
| `[thinking_control]` | `rule_user_turn` / `rule_tool_error` / `rule_consecutive_cap` / `rule_after_tools` | 判定ルール1〜4それぞれに当てはまったときのレベル（`off`〜`xhigh`、`false`でそのルールを無効化。1: 末尾がユーザー発言・ナッジ（画像のフォローアップは除く）、2: 直前のツールがエラー、3: 直前`max_consecutive_reduced`回が全てこのレベル未満、4: 直前に呼んだツールが全て`after_tools`にある）。ルール1→4の順で最初に当てはまったものを使い、どれにも当たらなければ`default_level`。既定は`high`/`high`/`high`/`low` | `THINKING_CONTROL_RULE_USER_TURN` 等 |
| `[thinking_control]` | `default_level` | どのルールにも当たらないときのレベル | `THINKING_CONTROL_DEFAULT_LEVEL` |
| `[thinking_control]` | `budget_low` / `budget_medium` / `budget_high` / `budget_xhigh` | 各レベルの思考予算（-1=無制限、空欄なら`[llm].reasoning_budget`）。小さくするほど予算での打ち切りが増え、思考が本文へ漏れやすくなる | `THINKING_CONTROL_BUDGET_LOW` 等 |
| `[thinking_control]` | `after_tools` | ルール4の対象ツール一覧（リスト形式`["Read", "Grep"]`）。起動時に存在しないツール名を警告する | `THINKING_CONTROL_AFTER_TOOLS` |
| `[thinking_control]` | `error_prefixes` | ルール2でエラーとみなすツール結果の先頭文字列（リスト形式。`ToolMessage.status="error"`も対象） | `THINKING_CONTROL_ERROR_PREFIXES` |
| `[thinking_control]` | `max_consecutive_reduced` | ルール3が働くまでの連続回数（0以下で無効） | `THINKING_CONTROL_MAX_CONSECUTIVE_REDUCED` |
| `[context_compaction]` | `enabled` | 会話履歴の自動要約・圧縮機能（ClaudeCodeのcompact相当）の有効/無効 | `CONTEXT_COMPACTION_ENABLED` |
| `[context_compaction]` | `token_threshold` | メインエージェントの累積トークン数（圧縮発火のたびに0へリセット）がこの値を超えたら圧縮する条件（1リクエストあたりの上限ではない） | `CONTEXT_COMPACTION_TOKEN_THRESHOLD` |
| `[context_compaction]` | `single_request_token_threshold` | 直近1回のLLM呼び出しのtotal_tokensがこの値を超えたら圧縮する条件（累積条件とのOR判定） | `CONTEXT_COMPACTION_SINGLE_REQUEST_TOKEN_THRESHOLD` |
| `[context_compaction]` | `keep_recent_iterations` | 圧縮時に丸ごと保持する直近の反復数（1反復＝ReActループ1周＝LLM呼び出し1回）。これとは別に「末尾の`HumanMessage`以降は必ず原文のまま残す」上限も内部で被せる（適用すると要約対象が空になる場合は圧縮の機会自体が失われるため適用しない） | `CONTEXT_COMPACTION_KEEP_RECENT_ITERATIONS` |
| `[context_compaction]` | `min_messages_to_compact` | 会話全体のメッセージ数がこの件数未満なら圧縮しない安全弁 | `CONTEXT_COMPACTION_MIN_MESSAGES_TO_COMPACT` |
| `[context_compaction]` | `compaction_prompt_path` | 要約を指示するプロンプト本文（Markdown）のパス | `CONTEXT_COMPACTION_PROMPT_PATH` |
| `[context_compaction]` | `summary_source_max_chars` | 要約対象の古い`ToolMessage`を要約LLMへ渡す前に切り詰める文字数 | `CONTEXT_COMPACTION_SUMMARY_SOURCE_MAX_CHARS` |
| `[context_compaction]` | `skill_reattach_max_chars_per_skill` | 要約対象に入った`read_skill`結果（スキル本文）を要約の後ろへ再添付する際の1スキルあたりの最大文字数（サブエージェントも共有） | `CONTEXT_COMPACTION_SKILL_REATTACH_MAX_CHARS_PER_SKILL` |
| `[context_compaction]` | `skill_reattach_total_max_chars` | 上記の再添付全体の最大文字数。収まらない古いスキルは名前だけを列挙する | `CONTEXT_COMPACTION_SKILL_REATTACH_TOTAL_MAX_CHARS` |
| `[context_compaction]` | `pre_note_threshold` | 圧縮発火前に`write_thread_note`への書き出しを促す注意メッセージを注入する、直近1回のLLM呼び出しのtotal_tokens閾値（0以下で無効化） | `CONTEXT_COMPACTION_PRE_NOTE_THRESHOLD` |
| `[context_compaction]` | `pre_note_warning_text` | 上記閾値到達時に注入する注意メッセージの文言 | `CONTEXT_COMPACTION_PRE_NOTE_WARNING_TEXT` |
| `[token_ratio]` | `enabled` | 設定ダッシュボード専用（アプリ本体は読まない）。基準値`[graph] token_guard_soft_threshold`や比率を変更したときに、各閾値へ「基準値×比率」を自動入力するか | - |
| `[token_ratio]` | `<セクション>.<キー>`（例: `subagent.token_guard_soft_threshold`） | 自動入力先の閾値の、基準値に対する比率（空欄なら連動させない） | - |
| `[memory]` | `user_visibility` / `feedback_visibility` / `project_visibility` / `reference_visibility` / `glossary_visibility` | 種類ごとの永続メモリーの公開範囲。`private` の種類は常に個人用、`shared` の種類は LLM が振り分け基準で選ぶ（既定は `user` だけ `private`。「永続メモリー」参照） | `MEMORY_<TYPE>_VISIBILITY` |
| `[memory]` | `shared_criteria` / `private_criteria` | LLM に渡す「どの種類で保存するか」の基準（公開範囲は種類で決まり LLM は選ばない。言語は問わず、改行可。空欄なら既定の文言。設定ダッシュボードの「AIで清書」で表示言語の箇条書きに整えられる） | `MEMORY_SHARED_CRITERIA` / `MEMORY_PRIVATE_CRITERIA` |
| `[memory]` | `recall_enabled` / `recall_mode` / `recall_max_results` / `recall_excerpt_chars` | 会話の始め（最初の発言だけ）の自動メモリー検索の有効/無効（既定 true）・入れ方（既定 `explore` = explore サブエージェントに委譲して要点だけ入れる、`direct` = 検索結果をそのまま入れる）・最大件数（既定8）・本文の抜粋の文字数（既定300、0で説明だけ。direct のみ）。「永続メモリー」参照 | `MEMORY_RECALL_ENABLED` / `MEMORY_RECALL_MODE` / `MEMORY_RECALL_MAX_RESULTS` / `MEMORY_RECALL_EXCERPT_CHARS` |
| `[memory]` | `review_enabled` / `review_min_tool_calls` / `review_max_iterations` / `review_timeout_seconds` | タスクの終わりの記録の見直しの有効/無効（既定 true）・見直す最小のツール呼び出し回数（既定1、0で毎ターン）・記録係のモデル呼び出しの上限（既定4）・時間の上限（既定300秒、0以下で無制限）。「永続メモリー」参照 | `MEMORY_REVIEW_ENABLED` / `MEMORY_REVIEW_MIN_TOOL_CALLS` / `MEMORY_REVIEW_MAX_ITERATIONS` / `MEMORY_REVIEW_TIMEOUT_SECONDS` |
| `[memory]` | `system_prompt_max_chars` | 設定ダッシュボードで「システムプロンプトに表示」にしたメモリーの本文を載せる合計の上限（既定6000文字）| `MEMORY_SYSTEM_PROMPT_MAX_CHARS` |
| `[memory]` | `user_ranks` / `default_rank` | メモリーの優先順位に使うユーザーのランク（`{"ユーザー名": ランク}`。0以上の整数で大きいほど上位。食い違うメモリーはランクの高い方に従う。設定ダッシュボードの「ユーザー」画面でも設定できる）と、未設定のユーザー・共通のメモリーのランク（既定1）。「永続メモリー」参照 | `MEMORY_USER_RANKS` / `MEMORY_DEFAULT_RANK` |
| `[memory]` | `force_private_checks` | 種類の設定に関係なく `private` にする目印のリスト（`email`／`phone`／`card_id`／`credential`／`confidential_label`／`personal_path`。既定 `["card_id", "credential"]`） | `MEMORY_FORCE_PRIVATE_CHECKS` |
| `[memory]` | `force_private_exempt_types` | `force_private_checks` を見ない種類（カンマ区切り。既定 `glossary`。空欄なら全種類で見る） | `MEMORY_FORCE_PRIVATE_EXEMPT_TYPES` |
| `[path_memory]` | `dir` | パスメモリー機能のレジストリファイル（`<thread_id>.json`）保存先 | `PATH_MEMORY_DIR` |
| `[path_memory]` | `retention_days` | パスメモリーのレジストリファイル保持日数 | `PATH_MEMORY_RETENTION_DAYS` |
| `[path_memory]` | `cleanup_interval_hours` | パスメモリーの自動削除チェック間隔（時間） | `PATH_MEMORY_CLEANUP_INTERVAL_HOURS` |
| `[path_memory]` | `max_entries` | 1会話あたりのパスメモリー登録上限件数 | `PATH_MEMORY_MAX_ENTRIES` |
| `[path_memory]` | `search_min_score` | パスメモリー類似検索（`search_path_memory`・「見つかりません」エラー時の候補提示）で結果に出す類似度（0.0〜1.0）の下限（既定0.3） | `PATH_MEMORY_SEARCH_MIN_SCORE` |
| `[vector_db]` | `enabled` | ベクターDB（文書の意味検索）の有効/無効（既定 false）。false の間は `search_documents`/`list_document_collections` が「無効です」を返し、ダッシュボードからの取り込みもできない（「ベクターDB（文書の意味検索）」参照） | `VECTOR_DB_ENABLED` |
| `[vector_db]` | `backend` | ベクターの保存先（`sqlite_vec` 既定 / `qdrant`） | `VECTOR_DB_BACKEND` |
| `[vector_db]` | `distance` | コレクションの距離関数（`Cosine` 既定 / `Euclid` / `Manhattan` / `Dot`。`Dot` は `backend = qdrant` のみ）。**変えた後は既存のコレクションの再構築が必要**。`Euclid`・`Manhattan` の類似度は `1 / (1 + 距離)` に換算 | `VECTOR_DB_DISTANCE` |
| `[vector_db]` | `dir` | `catalog.sqlite`（コレクション定義・取り込み済みファイルの記録）と、`sqlite_vec` 時の `vectors.sqlite`、キーワード索引 `keywords/`（コレクションごとの `.sqlite`）の保存先（既定 `${common_data_dir}/vector_db`） | `VECTOR_DB_DIR` |
| `[vector_db]` | `qdrant_url` | `backend = qdrant` 時の Qdrant サーバー URL（例 `http://localhost:6333`）。API キーは `.env` の `QDRANT_API_KEY` | `VECTOR_DB_QDRANT_URL` |
| `[vector_db]` | `qdrant_collection_prefix` | Qdrant 上のコレクション名の接頭辞（既定 `locohane_${instance}_`）。この接頭辞以外のコレクションには触れない | `VECTOR_DB_QDRANT_COLLECTION_PREFIX` |
| `[vector_db]` | `qdrant_timeout_seconds` | Qdrant への1リクエストのタイムアウト秒数（既定120。検索は最大30秒、接続は最大10秒） | `VECTOR_DB_QDRANT_TIMEOUT_SECONDS` |
| `[vector_db]` | `qdrant_max_retries` | Qdrant へ接続できない・接続を切られた・タイムアウトした・5xx・408・429 が返ったときに送り直す回数（既定5。`-1` は無制限、`0` は送り直さない。取り込み・コピーは送り直しの待ち中も「停止」で止められる。検索はこの値によらず最大1回）。**全インスタンス共通**（インスタンス別に上書きできない。設定ダッシュボードの「管理者設定」で変えられる） | `VECTOR_DB_QDRANT_MAX_RETRIES` |
| `[vector_db]` | `qdrant_retry_interval_seconds` | 上記の送り直しの間隔（秒。既定10。検索は最大1秒）。**全インスタンス共通**（インスタンス別に上書きできない。設定ダッシュボードの「管理者設定」で変えられる） | `VECTOR_DB_QDRANT_RETRY_INTERVAL_SECONDS` |
| `[vector_db]` | `qdrant_preset` | Qdrant のコレクションのチャンク件数の規模別の設定（`none` 既定＝Qdrant の既定 / `1m` / `2m` / … / `10m`＝〜100万〜1000万件向け。HNSW・int8 量子化・ベクターのディスク配置・セグメント数・検索時の `hnsw_ef`）。既存のコレクションには次の取り込み時に反映（再構築不要）。「Qdrant を使う」参照 | `VECTOR_DB_QDRANT_PRESET` |
| `[vector_db]` | `embedding_url` | 埋め込みを計算する接続先（`/v1/embeddings`）。`[llm] main_url` と同じ形式で、全要素同じ `model`・`start`/`end` 指定不可。空（`[]`）なら内蔵の埋め込み（`local_embedding_model`）を使い、`enabled = true` でどちらも無ければエラー | `VECTOR_DB_EMBEDDING_URL` |
| `[vector_db]` | `local_embedding_model` | `embedding_url` が空のときの内蔵の埋め込み（CPU）のモデルのフォルダ（`onnx/model.onnx`・`tokenizer.json`。既定 `models/embedding/granite-embedding-97m-multilingual-r2`。空なら使わない。「内蔵の埋め込み（CPU）」参照） | `VECTOR_DB_LOCAL_EMBEDDING_MODEL` |
| `[vector_db]` | `local_embedding_device` | 内蔵の埋め込みを計算する場所（`cpu` 既定 / `cuda` / `directml` / `auto`。GPU は onnxruntime の別パッケージが要る） | `VECTOR_DB_LOCAL_EMBEDDING_DEVICE` |
| `[vector_db]` | `local_embedding_device_id` | `cuda`・`directml` で使う GPU の番号（既定0） | `VECTOR_DB_LOCAL_EMBEDDING_DEVICE_ID` |
| `[vector_db]` | `local_embedding_threads` | 内蔵の埋め込みの CPU スレッド数（既定0＝物理コア数の半分。`cpu` のとき） | `VECTOR_DB_LOCAL_EMBEDDING_THREADS` |
| `[vector_db]` | `local_embedding_ram_limit_mb` | `cpu` で1回の計算に使う RAM の上限（MB、既定4096、0 は上限なし）。収まるよう長い文を切り詰め、件数を分ける | `VECTOR_DB_LOCAL_EMBEDDING_RAM_LIMIT_MB` |
| `[vector_db]` | `local_embedding_vram_limit_mb` | `cuda`・`directml` で1回の計算に使う VRAM の上限（MB、既定4096、0 は上限なし） | `VECTOR_DB_LOCAL_EMBEDDING_VRAM_LIMIT_MB` |
| `[vector_db]` | `local_embedding_max_tokens` | 内蔵の埋め込みで1チャンクを切り詰めるトークン数（既定8192） | `VECTOR_DB_LOCAL_EMBEDDING_MAX_TOKENS` |
| `[vector_db]` | `embedding_routing_strategy` | `embedding_url` が複数件のときの選び方（`round_robin` 既定 / `random` / `priority_failover`。`round_robin`・`priority_failover` は llama_cpp なら GET /slots、vllm なら GET /metrics で空きを確かめ、埋まっている接続先を飛ばす）。どの戦略でもエラーが返れば次の接続先へ送り直す（「埋め込みサーバーの準備と設定」参照） | `VECTOR_DB_EMBEDDING_ROUTING_STRATEGY` |
| `[vector_db]` | `embedding_max_retries` | 取り込みで全接続先がエラーになったとき試し直す回数（既定3）。`0` なら成功するまで無制限。408・429 以外の 4xx だけなら試し直さない | `VECTOR_DB_EMBEDDING_MAX_RETRIES` |
| `[vector_db]` | `search_embedding_max_retries` | 検索（`search_documents`）で同じく試し直す回数（既定2）。`0` は試し直さない（無制限は指定できない） | `VECTOR_DB_SEARCH_EMBEDDING_MAX_RETRIES` |
| `[vector_db]` | `embedding_retry_interval_seconds` | 上記の試し直しの間隔（秒、既定10。取り込み・検索で共通） | `VECTOR_DB_EMBEDDING_RETRY_INTERVAL_SECONDS` |
| `[vector_db]` | `embedding_batch_size` | 埋め込み1リクエストあたりのチャンク数（既定16。取り込みでは複数のファイルのチャンクをまとめる） | `VECTOR_DB_EMBEDDING_BATCH_SIZE` |
| `[vector_db]` | `embedding_encoding_format` | 埋め込みの受け取り方（`base64` 既定・`float`）。`base64` は応答が小さく解析が速い。対応しない接続先（400・422 を返す）は自動で `float` に切り替える | `VECTOR_DB_EMBEDDING_ENCODING_FORMAT` |
| `[vector_db]` | `embedding_timeout_seconds` | 埋め込み1リクエストのタイムアウト秒数（既定120） | `VECTOR_DB_EMBEDDING_TIMEOUT_SECONDS` |
| `[vector_db]` | `query_prefix` / `document_prefix` | 検索語・文書の先頭に付ける文字列（既定 `auto` で `model` の名前から決める。空欄で付けない、それ以外はその値。末尾の空白を残すならダブルクォートで囲む。`document_prefix` を変えたら再構築が必要。「埋め込みサーバーの準備と設定」参照） | `VECTOR_DB_QUERY_PREFIX` / `VECTOR_DB_DOCUMENT_PREFIX` |
| `[vector_db]` | `chunk_size` / `chunk_overlap` | チャンク1つの最大文字数（既定800）と、隣り合うチャンクで重ねる文字数（既定100、`chunk_size` 未満） | `VECTOR_DB_CHUNK_SIZE` / `VECTOR_DB_CHUNK_OVERLAP` |
| `[vector_db]` | `include_extensions` | 取り込む拡張子（カンマ区切り。対応形式は `.pdf .docx .xlsx .xlsm .pptx .md .txt .csv` と画像ファイル `.png .jpg .jpeg .gif .bmp .webp .tif .tiff .heic .heif`。画像ファイルは `image_input = false` ならファイルパスだけを登録する） | `VECTOR_DB_INCLUDE_EXTENSIONS` |
| `[vector_db]` | `text_extensions` | 対応形式のほかに、`.txt` と同じくテキストとして読む拡張子（カンマ区切り。既定は空。例: `.step, .igs, .mat`）。取り込むには `include_extensions` にも書く。中身がバイナリ（NUL を含む）のファイルはファイルパスだけを登録する。対応形式・画像ファイルの拡張子はその形式の読み方が優先 | `VECTOR_DB_TEXT_EXTENSIONS` |
| `[vector_db]` | `max_file_mb` | 取り込む1ファイルの上限サイズ（MB、既定50。超えると失敗一覧に載る）。**全インスタンス共通**（インスタンス別に上書きできない。設定ダッシュボードの「管理者設定」で変えられる） | `VECTOR_DB_MAX_FILE_MB` |
| `[vector_db]` | `image_input` | 埋め込みに画像を入力するか（既定 false）。true なら `image_input_extensions` の形式（既定 `.pdf`）は本文に加えてページごとの画像も埋め込み、それ以外の Office ファイルは中の画像を埋め込み（`embedded_images`）、画像ファイル（`.png .jpg .heic` 等）も画像として埋め込む。画像入力に対応した埋め込みモデルと、Office ファイルには Windows・Microsoft Office が必要（「ページを画像として取り込む（image_input）」参照） | `VECTOR_DB_IMAGE_INPUT` |
| `[vector_db]` | `image_input_extensions` | `image_input = true` のときにページ画像も埋め込む文書の形式（既定 `.pdf`。`.pdf .docx .pptx .xlsx .xlsm` から選ぶ。空ならどれも画像にしない）。含めない Office ファイルは本文と中の画像（`embedded_images`）で埋め込む。画像ファイルはこの設定に関係なく画像で埋め込む | `VECTOR_DB_IMAGE_INPUT_EXTENSIONS` |
| `[vector_db]` | `embedded_images` | `image_input = true` で、ページ画像にしない Office ファイル（`.docx .pptx .xlsx .xlsm`）の中の画像（写真・図）を取り出して1枚ずつ画像で埋め込むか（既定 true。Office は起動しない。「ページを画像として取り込む（image_input）」参照） | `VECTOR_DB_EMBEDDED_IMAGES` |
| `[vector_db]` | `embedded_image_min_px` | `embedded_images` で取り出す画像の幅・高さの下限（px、既定 128）。どちらかが下回る画像（アイコン等）は埋め込まない。0 なら大きさで除かない | `VECTOR_DB_EMBEDDED_IMAGE_MIN_PX` |
| `[vector_db]` | `image_dpi` | `image_input = true` のときにページを画像にする解像度（DPI、既定100） | `VECTOR_DB_IMAGE_DPI` |
| `[vector_db]` | `office_timeout_seconds` | `image_input = true` で Office ファイルを PDF に書き出す1回の上限秒数（既定180）。超えたら（見えない確認画面で止まった等）その Office のプロセスを終了し、そのファイルを失敗一覧に載せる。**全インスタンス共通**（インスタンス別に上書きできない。設定ダッシュボードの「管理者設定」で変えられる） | `VECTOR_DB_OFFICE_TIMEOUT_SECONDS` |
| `[vector_db]` | `ingest_temp_dir` | 取り込みの間だけ使う一時ファイル（ページ画像の PNG・ファイルの中から取り出した画像・Office から書き出した PDF）を置くフォルダ。空（既定）ならシステムの一時フォルダ（`%TEMP%`）。相対パスはプロジェクトルート基準（`${common_data_dir}`・`${instance}` は使えない）。無ければ作り、その下に取り込み1回ごとのフォルダ（`locohane_vdb_pages_*`）を作って終わったら消す。システムドライブの空きが少ないときに別のドライブを指定する。**全インスタンス共通**（インスタンス別に上書きできない。設定ダッシュボードの「管理者設定」で変えられる） | `VECTOR_DB_INGEST_TEMP_DIR` |
| `[vector_db]` | `ingest_workers` | 取り込みの並列数（既定1）。並列に準備するファイル数（`ingest_processes` が1以上ならそちらの値）。同時に送る埋め込みのリクエスト数は `ingest_embed_requests`（「文書の取り込み」参照）。**全インスタンス共通**（インスタンス別に上書きできない。設定ダッシュボードの「管理者設定」で変えられる。設定ダッシュボードの取り込みは全インスタンス・全コレクションの合計でこの並列数まで） | `VECTOR_DB_INGEST_WORKERS` |
| `[vector_db]` | `scan_workers` | 取り込み元フォルダの走査で同時に読むフォルダの数（スレッド数、既定8）。ファイルサーバー上のフォルダで効く。**全インスタンス共通**（インスタンス別に上書きできない。設定ダッシュボードの「管理者設定」で変えられる） | `VECTOR_DB_SCAN_WORKERS` |
| `[vector_db]` | `max_files_per_collection` | 1コレクションで取り込む最大ファイル数（既定1000000）。超えた分は取り込まず、ナレッジ画面に警告を出す（取り込み済みのファイルを優先し、残りはパス順の先頭から選ぶ。「文書の取り込み」参照）。**全インスタンス共通**（インスタンス別に上書きできない。設定ダッシュボードの「管理者設定」で変えられる） | `VECTOR_DB_MAX_FILES_PER_COLLECTION` |
| `[vector_db]` | `ingest_processes` | 取り込みで本文の抽出・ページの画像化を行う子プロセスの数（既定0＝子プロセスを使わず `ingest_workers` のスレッドで行う）。CPU のコアに余裕があり PDF・Excel 等が多いときに 2 以上にする。**全インスタンス共通**（インスタンス別に上書きできない） | `VECTOR_DB_INGEST_PROCESSES` |
| `[vector_db]` | `ingest_embed_requests` | 取り込みで同時に送る埋め込みのリクエスト数（既定0＝`ingest_workers` と同じ）。1ファイルは複数のリクエストに分けて送るため、ファイル数より多くしてよい。推論サーバー側も同時処理（llama-server の `--parallel`）が必要。**全インスタンス共通**（インスタンス別に上書きできない。設定ダッシュボードの「管理者設定」で変えられる） | `VECTOR_DB_INGEST_EMBED_REQUESTS` |
| `[vector_db]` | `top_k` | `search_documents`・`search_document_paths` が既定で返す件数（既定5） | `VECTOR_DB_TOP_K` |
| `[vector_db]` | `max_result_chars` | `search_documents`・`search_document_paths` の結果全体の最大文字数（既定6000） | `VECTOR_DB_MAX_RESULT_CHARS` |
| `[vector_db]` | `min_score` | 結果に出す本文のチャンクの類似度（0.0〜1.0、コサイン類似度）の下限（既定0.3） | `VECTOR_DB_MIN_SCORE` |
| `[vector_db]` | `image_min_score` | `image_input` で埋め込んだページ画像の類似度の下限（既定0.1）。検索語と画像の類似度は本文より低めに出るため `min_score` と別に持つ | `VECTOR_DB_IMAGE_MIN_SCORE` |
| `[vector_db]` | `path_min_score` | `search_document_paths` の結果に出すファイルパスの類似度の下限（既定0.3）。パスは短い文字列のため、本文と値の出方が違えば `min_score` と別に調整する | `VECTOR_DB_PATH_MIN_SCORE` |
| `[vector_db]` | `rrf_weight_text` | 検索結果を順位で統合するときの、本文の埋め込みの結果の重み（既定1.0、0 で使わない） | `VECTOR_DB_RRF_WEIGHT_TEXT` |
| `[vector_db]` | `rrf_weight_keyword` | 同じく本文のキーワード検索（BM25）の結果の重み（既定1.0、0 で使わない） | `VECTOR_DB_RRF_WEIGHT_KEYWORD` |
| `[vector_db]` | `rrf_weight_path_keyword` | `search_document_paths` で、ファイルパスのキーワード検索（BM25）の結果を、ファイルパスの埋め込みの結果（重み 1.0）と順位で統合するときの重み（既定1.0、0 で使わない） | `VECTOR_DB_RRF_WEIGHT_PATH_KEYWORD` |
| `[vector_db]` | `rrf_weight_image` | 同じくページ画像（`image_input`）の結果の重み（既定1.0、0 で使わない） | `VECTOR_DB_RRF_WEIGHT_IMAGE` |
| `[path_memory]` | `search_filename_weight` | 検索語がフルパスの場合に、類似度計算でファイル名部分を重視する割合（既定0.7、残りはフォルダ部分同士の類似度） | `PATH_MEMORY_SEARCH_FILENAME_WEIGHT` |
| `[auth]` | `enabled` | ログイン認証機能のON/OFF（`false`＝現状通りログイン不要） | `AUTH_ENABLED` |
| `[auth]` | `require_password` | 認証ON時、パスワード一致を必須にするか（`false`＝ユーザー名のみで通す） | `AUTH_REQUIRE_PASSWORD` |
| `[chat_log]` | `enabled` | 会話ログ（ユーザー発言・AI最終応答）のテキストファイル記録の有効/無効 | `CHAT_LOG_ENABLED` |
| `[chat_log]` | `dir` | 会話ログの保存先ルートディレクトリ | `CHAT_LOG_DIR` |
| `[thread_store]` | `enabled` | 会話スレッド一覧（画面左サイドバー）・再開機能の有効/無効 | `THREAD_STORE_ENABLED` |
| `[thread_store]` | `db` | スレッド一覧・Step履歴の保存先SQLiteファイル（`data/checkpoints.sqlite`とは別ファイル） | `THREAD_STORE_DB` |
| `[thread_store]` | `retention_days` | スレッド一覧の保持日数（既定 90。0以下で無期限保持）。同じスレッドのLangGraph側の会話状態（checkpoints.sqlite）と添付ファイルも一緒に消す | `THREAD_STORE_RETENTION_DAYS` |
| `[thread_store]` | `cleanup_interval_hours` | 上記の自動削除チェックの実行間隔（時間） | `THREAD_STORE_CLEANUP_INTERVAL_HOURS` |
| `[chat_starters]` | `prompts` | チャット開始時に表示する定型文ボタン（クリックでそのまま送信、複数指定可） | `CHAT_STARTER_PROMPTS` |
| `[chat_starters]` | `prompts_en` | 英語表示のセッションで使う定型文ボタン（書式は `prompts` と同じ。空なら `prompts` を使う） | `CHAT_STARTER_PROMPTS_EN` |
| `[chat_starters]` | `max_buttons` | 定型文をボタンで並べる上限（既定 4）。表示する言語の件数がこれを超えたら、ボタンを並べず「定型文から選ぶ（N件）」ボタンを押して開く一覧から選ぶ形にする（`frontend/src/components/StarterPrompts.tsx`。値は `/locohane/ui-config` の `starter_max_buttons` で渡す）。0 以下なら常にボタンで並べる | `CHAT_STARTER_MAX_BUTTONS` |
| `[checkpointer]` | `op_timeout_seconds` | LangGraphの会話状態SQLite（`[paths].checkpoint_db`）に対する1回あたりの操作（aget_tuple/aput_writes等）タイムアウト秒数。超過時はcheckpointer再構築へフォールバック | `CHECKPOINTER_OP_TIMEOUT_SECONDS` |
| `[checkpointer]` | `close_timeout_seconds` | checkpointer再構築時に旧DB接続をクローズする際のタイムアウト秒数 | `CHECKPOINTER_CLOSE_TIMEOUT_SECONDS` |
| `[checkpointer]` | `shutdown_drain_timeout_seconds` | アプリシャットダウン時、保留中の非同期タスクの完了を待つ最大秒数 | `CHECKPOINTER_SHUTDOWN_DRAIN_TIMEOUT_SECONDS` |
| `[mcp]` | `enabled` | MCPサーバー自動接続機能の有効/無効（既定値。`.locohane/settings.json` の `"mcp"."enabled"` があればそちらが優先） | `MCP_ENABLED` |
| `[mcp]` | `settings_path` | `.locohane/settings.json` のパス | `MCP_SETTINGS_PATH` |
| `[mcp]` | `connect_timeout_seconds` | 1サーバーあたりの起動（プロセス起動+initialize+tools/list）のタイムアウト秒数 | `MCP_CONNECT_TIMEOUT_SECONDS` |
| `[mcp]` | `call_timeout_seconds` | MCPツール（tools/call）1回あたりのタイムアウト秒数 | `MCP_CALL_TIMEOUT_SECONDS` |
| `[admin]` | `host` | 設定ダッシュボード（管理ツール）自身の待受ホスト。`instances/<name>/config_overrides.json` の上書き対象外 | `ADMIN_HOST` |
| `[admin]` | `port` | 管理ツール自身の待受ポート | `ADMIN_PORT` |
| `[admin]` | `ssl_certfile` / `ssl_keyfile` | HTTPS 用のサーバー証明書・秘密鍵（PEM）のパス。両方指定すると管理ツールと本体インスタンスが HTTPS で待ち受ける。両方空なら HTTP（既定）。「5. HTTPS で待ち受ける（任意）」参照 | `SSL_CERTFILE` / `SSL_KEYFILE` |
| `[admin]` | `session_timeout_minutes` | 管理ツールへのログインセッションの有効時間（分） | `ADMIN_SESSION_TIMEOUT_MINUTES` |
| `[admin]` | `backup_keep` | インスタンスごとの設定バックアップの保持世代数 | `ADMIN_BACKUP_KEEP` |
| `[admin]` | `stop_apps_on_exit` | 管理ツール終了時に、子プロセスとして起動した本体インスタンスも道連れで停止するか | `ADMIN_STOP_APPS_ON_EXIT` |
| `[admin]` | `user_summary_refresh_time` | モニターの「会話」の「ユーザー別の利用状況」を毎日集計し直す時刻（HH:MM、既定 03:00）。空欄で自動集計しない（「集計・更新」ボタンでだけ集計する） | `ADMIN_USER_SUMMARY_REFRESH_TIME` |
| `[admin]` | `assistant_enabled` | ダッシュボード右上の「AIに相談」（管理アシスタント）を有効にするか。false でボタンを出さず API も 404 | `ADMIN_ASSISTANT_ENABLED` |
| `[admin]` | `assistant_llm_instance` | 管理アシスタントの回答に使う LLM 接続先を取るインスタンス名。空欄なら相談対象インスタンス自身の `[llm]`。設定ダッシュボードの「管理者設定」で変えられる（インスタンス別には変更できない） | `ADMIN_ASSISTANT_LLM_INSTANCE` |
| `[admin]` | `assistant_max_keys` | 相談内容に近い config.ini のキーを AI に渡す最大件数 | `ADMIN_ASSISTANT_MAX_KEYS` |
| `[admin]` | `assistant_max_docs` | 相談内容に近い README_DETAIL.md・API リファレンスの段落を AI に渡す最大件数（0 で渡さない） | `ADMIN_ASSISTANT_MAX_DOCS` |
| `[admin]` | `assistant_use_embedding` | 相談内容に近いキー・段落を選ぶのに埋め込み（`[vector_db] embedding_url`）を使うか。false なら文字2-gram だけ | `ADMIN_ASSISTANT_USE_EMBEDDING` |
| `[admin]` | `assistant_embedding_instance` | 埋め込みの接続先を取るインスタンス名。空欄なら自動で探す | `ADMIN_ASSISTANT_EMBEDDING_INSTANCE` |
| `[admin]` | `assistant_max_history_messages` | AI に渡す直近の会話の最大メッセージ数 | `ADMIN_ASSISTANT_MAX_HISTORY_MESSAGES` |
| `[admin]` | `assistant_reasoning_effort` | 「AIに相談」の回答で使う推論の深さ（`[llm] reasoning_effort` と同じ値。既定 `low`）。相談は探した設定・説明をもとに助言するだけなので浅く考えて速く答える。空欄なら回答に使う LLM のインスタンスの `[llm] reasoning_effort` のまま。インスタンスの設定より浅いときだけ使う（インスタンスが `none`・`enable_thinking=false`・`default`・空、またはここより浅い値ならインスタンスの設定のまま）。対応外の値はモデルによってはエラーになる | `ADMIN_ASSISTANT_REASONING_EFFORT` |
| `[admin]` | `instances_dir` | インスタンス別ディレクトリのルート（既定 `../Locohane_Agent-Settings/instances`）。app.bat直接起動時のdefaultインスタンスの`.env`・`config_overrides.json`の読み込み先にも使われる。変更時は既存の中身を手動で移動する | `INSTANCES_DIR` |
| `[data_backup]` | `enabled`・`dest_dir`・`times`・`weekdays`・`keep`・`exclude_workdir`・`exclude_logs`・`exclude` | データのバックアップ（「データバックアップ」節）の既定値。全インスタンス共通（インスタンス別に上書きできない）。設定ダッシュボードで保存した値（`<instances_dir>/data_backup.json`）が優先する | - |
| `[ui]` | `default_language` | 表示言語の既定値（`auto`＝ブラウザの言語 / `ja` / `en`）。利用者が画面で言語を選ぶとそちらが優先される。AI も選んだ言語で回答する（「言語切り替え（日本語 / 英語）」節） | `UI_DEFAULT_LANGUAGE` |
| `[ui]` | `max_display_messages` | チャット画面に描画するメッセージの最大件数（表示専用の間引き、`0`で無制限） | `UI_MAX_DISPLAY_MESSAGES` |
| `[ui]` | `max_display_side_steps` | サイドパネルに描画するツール呼び出し等のStepの最大件数（表示専用の間引き、`0`で無制限）。会話履歴を開いたときも `max_display_messages` とこの件数ぶんだけを送り（`src/thread_display.py`）、生成中も画面側で同じ件数まで間引く。会話欄を一番上までスクロールすると、それより前の会話を `max_display_messages` 件ずつ読み足す（`GET /locohane/threads/{id}/older`。読み足した分は画面の外を描かない） | `UI_MAX_DISPLAY_SIDE_STEPS` |
| `[ui]` | `max_step_content_chars` | サイドパネルのStepの入力・出力1つあたりの最大文字数。超えた分は画面へ送らず、会話履歴にも保存しない（既定 `20000`、`0`で切らない。LLMへ渡す内容・会話ログは切らない） | `UI_MAX_STEP_CONTENT_CHARS` |
| `[ui]` | `paste_as_attachment_threshold_chars` | 入力欄へこの文字数以上のテキストを貼り付けると、入力欄へ展開せず「貼り付けテキスト」カード（`pasted-text-*.txt` 添付）にする。送信時はパスではなく本文としてLLMへ渡す（`0`以下で無効） | `UI_PASTE_AS_ATTACHMENT_THRESHOLD_CHARS` |
| `[ui]` | `max_input_chars` | 1回の送信の最大文字数（入力欄＋貼り付けテキストの合計）。超過中は送信不可、バックエンドも拒否する（`0`以下で無制限） | `UI_MAX_INPUT_CHARS` |
| `[ui]` | `token_usage_warn_threshold` | トークン使用量カードの「リクエスト1回あたり」行（メインと実行中のサブエージェント/一括委譲のグループごとに1行。コンテキスト圧縮の要約呼び出しは「圧縮処理（直近1回）」行として出し、会話累計にも加算する。行ごとに判定）の合計トークン数がこの値以上でオレンジ太字表示（`0`以下で無効） | `UI_TOKEN_USAGE_WARN_THRESHOLD` |
| `[ui]` | `token_usage_alert_threshold` | 同上、この値以上で赤太字表示（`token_usage_warn_threshold`より優先、`0`以下で無効） | `UI_TOKEN_USAGE_ALERT_THRESHOLD` |
| `[persona]` | `name` | このインスタンスの AI の名前。システムプロンプトの Identity（`system_prompt.md` の `{{persona}}`、`src/config.py` の `render_persona_block`）に差し込み、名乗るときに使わせる。空欄なら差し込まない（3つとも空欄の既定では従来どおり Locohane として振る舞う）。設定ダッシュボードのインスタンスの「表示設定」タブでも変えられる（「表示設定（共通 + インスタンス別）」節）。変更は再起動後に効く | `PERSONA_NAME` |
| `[persona]` | `gender` | 同上、AI の性別（空欄なら差し込まない） | `PERSONA_GENDER` |
| `[persona]` | `personality` | 同上、AI の性格・話し方（複数行可）。口調・言葉づかいだけでなく態度・反応（やる気が無い・納得するまで進めない・怒りっぽい等）にも反映させ、丁寧な既定の話し方に戻さないよう指示する。システムプロンプトの末尾にも念押し（`render_persona_reminder`）を足す。話し方・態度については、システムプロンプトの他の指示・LOCOHANE.md・スキル・メモリーより優先させる（例外はサイバー攻撃等の安全上の禁止事項だけで、どんな性格でも守らせる。断るときも人物設定の口調のまま）。設定を「設定」として説明させず、作業の途中報告の一言まで人物設定の口調で話させる。作業を進めるときの手順・委譲ルール・承認フローは省かせない | `PERSONA_PERSONALITY` |
| `[websocket]` | `ping_interval_seconds` | ブラウザ⇔サーバー間WebSocket（Socket.IO）の生存確認ping送信間隔秒数。`[llm].stream_chunk_timeout_seconds`（LLMサーバーとの通信）とは別レイヤー | `WEBSOCKET_PING_INTERVAL_SECONDS` |
| `[websocket]` | `ping_timeout_seconds` | 直近pingへの応答をこの秒数待っても受信できない場合に切断とみなす。LLM応答待ちでイベントループがブロッキング気味の時間帯（`dispatch_agent`の長時間実行中等）に短すぎると誤切断しやすい | `WEBSOCKET_PING_TIMEOUT_SECONDS` |

環境変数が設定されていれば `config.ini` の値より優先される（詳細は `src/config.py` を参照）。

`provider` ごとの reasoning 系パラメータの対応表は `src/llm/dialect.py` の `build_extra_body()` を参照。対応表は `tools/probe_reasoning_dialect.py` で実測済み（llama-server b10437 / Qwen3.8、vLLM 0.30.0 / Qwen3.5-9B-AWQ）。サーバーのバージョンやモデルを変えたときは、`python tools/probe_reasoning_dialect.py --base-url <URL>/v1 --model <モデル名> --provider <llama_cpp|vllm>` で確認できる。

## ログイン認証の設定

`[auth] enabled = true` にするとログイン画面が表示され、ユーザー名/パスワードでの
ログインが必須になる。ユーザー名・パスワードの実体、および JWT 署名鍵は
**機密情報のため config.ini には置かず、`.env`（環境変数）で管理する**。

1. `python -m src.ui create-secret` を実行し、出力された値を `.env` の
   `LOCOHANE_AUTH_SECRET` に設定する（`[auth] enabled = true` の場合は必須。
   未設定だと起動時にエラーで止まる）。
2. `.env` の `AUTH_USERS` にログイン可能なユーザー名/パスワードの組を
   `[["ユーザー名","パスワード"], ...]` の Python リスト形式で登録する
   （書式・記入例は `.env.example` を参照）。複数行に分けて見やすく書きたい
   場合は、値全体をシングルクォート(`'`)で囲むこと（python-dotenv の仕様上、
   クォート無しの値は複数行にできない）。例:
   ```
   AUTH_USERS='[
       ["alice", "password1"],
       ["bob", "password2"]
   ]'
   ```
3. `config.ini` の `[auth]` で `enabled` / `require_password` を設定する。
   `require_password = false` の場合、`AUTH_USERS` に登録済みのユーザー名で
   あればパスワードの内容は問われない。
4. 独自フロントエンド（`frontend/`）にログインフォームを実装しているため、
   フロントエンドを変更した場合は `cd frontend && npm run build` で
   再ビルドし `public/build` へ反映する。

**`.env` は絶対にコミットしないこと**（`.gitignore` 済みだが、値の取り扱いに注意）。

## 会話ログの記録

`[chat_log] enabled = true` にすると、ユーザー発言とAIの最終応答（ツール実行の
詳細・thinkingは含まない）を、データベースを使わずテキストファイルへ記録する。

- 保存先: `[chat_log].dir`（既定 `./data/logs_chat`）配下に
  `<ユーザー名>/<日時>_<thread_id>.log`（日時は秒単位まで含む）の構成で書き出す。
- ユーザー名はログイン中のユーザー識別子（`[auth]` 参照）。`[auth] enabled = false`
  で未ログインの場合は `anonymous` にまとめる。
- 1つの会話（thread_id）につき1ファイルへ追記し続ける（日をまたいでも
  ファイルは変わらない）。左サイドバーからスレッドを再開した場合も、同じ
  thread_id の既存ファイルへ追記を継続する（新規ファイルには分割しない）。
  再開したタイミングは `----- resumed YYYY-MM-DD HH:MM:SS -----` という区切り行で
  ファイル内に記録される。

## 使い方のチュートリアル（チャット画面）

ユーザーが初めてチャット画面を開くと（チュートリアルが入る前の版から使っていて会話がすでにあるユーザーにも1回）、使い方のチュートリアルが出る（`frontend/src/components/ChatTutorial.tsx`）。
説明のカードは、強調している場所の近く（下・上・右・左のうち、画面に収まって対象と重ならない側）に出す。対象の無い最初の手順（ようこそ）は画面の中央に、どこにも収まらない手順では画面の右下に出す。スマホ幅（768px 以下）では、左右いっぱいの帯にして、強調している場所と反対側の端（上端か下端）に寄せ、高さを空いている側に収める（本文はカードの中でスクロールする。会話の欄全体のように大きい対象では上端）。会話の一覧・実行の詳細のような引き出しの中の場所は、スマホではそれを開くボタンを強調し、説明もスマホ向けの文に替える。
説明のカードに沿って「次へ」で進めると、ようこそ → 入力欄 → 添付 → 作業フォルダ → 推論の深さ → 定型文のボタン（あるときだけ）→
実行の詳細 → 表示設定 の順に、その場所を強調して説明する。続けて入力欄に例の指示を入れ、利用者が「送信」を押すと自動で
「AI が考えています」の説明へ進み、回答が届くと回答の直し方の説明になる（ハローワールド）。続けて会話の一覧を実際に操作してもらう:
「新規チャット」を押す → 新しい会話の画面で、会話の一覧から今の会話を開く → 会話が開きました（会話の欄全体を囲む。名前の変更と削除）→
会話の続きから頼める（入力欄を囲む）→ もう一度「新規チャット」を押す →
新しい会話の画面で締めの説明（画面の中央）。「新規チャット」と会話の一覧のクリックはページを読み込み直すため、続きの手順を sessionStorage
（`la-chat-tutorial-resume`。このタブだけ）に残し、読み込み直した後にそこから再開する。会話の一覧の操作の手順は `[thread_store] enabled = true` のときだけ出す。
定型文の手順を出すかは始めた時点で決める（送信で定型文のボタンが消えても、手順の番号がずれないように）。
送信を待つ手順・回答を待つ手順・ボタンのクリックを待つ手順は、送信した・回答が出始めた・押したときに自動で進み、その間は「次へ」「戻る」を押せない（ボタンには「『送信』を押すと進みます」等と出す）。
回答が出始めると「回答が届きました」の手順に切り替わり、回答を書き終えるまでは「次へ」を押せない（ボタンには「回答が終わると押せます」と出す）。送信を待つ手順のカードは入力欄全体の上に出し、入れた例の指示を隠さない。
画面は覆わないので、説明を読みながらそのまま操作できる。チュートリアルの文言にはアプリの名前を書かない（表示設定で社内の AI の名前にしていることがあるため）。
最初の見出しも名前を入れず「ようこそ」だけにする。

- **自動で出す条件**: 新規チャットを開いている（URL に会話の指定が無い）、この画面でまだ送信していない、まだ終えていない。
  会話の件数は見ない（会話がすでにあるユーザーにも1回は出す）。`[thread_store] enabled = false` でも出す（会話の一覧の手順を除く）。
- 「完了」または「スキップする」で終えると、次からは自動で出さない。終えた印はユーザー単位でサーバーに持つ
  （会話履歴の DB `[thread_store] db` の `users` テーブルの `metadata_json` の `chat_tutorial_done_at`。
  `GET /locohane/tutorial`・`POST /locohane/tutorial/done`）ので、別のブラウザ・PC でも出ない。匿名モードでは全員で1つの印になる。
  `[thread_store] enabled = false` のときだけ、ブラウザの localStorage（`la-chat-tutorial-done:<ユーザー名>`）で見る。
  起動直後でサーバーの準備がまだのとき（503）は少し待って聞き直し、聞けなければ自動では出さない。途中でページを閉じたときは、次に開いたときにもう一度出る。
- 表示設定（パレットアイコン）の「使い方のチュートリアルを始める」から、いつでも始められる。
- スマホ幅で引き出しが閉じている部分（会話の一覧・実行の詳細）は強調せず、説明だけを出す。

### ファイルの添付

チャットの添付は、入力欄のクリップのボタン・入力欄への Ctrl+V の画像の貼り付けのほか、チャットの画面（会話の欄・入力欄のある列）への
ファイルのドラッグ＆ドロップでもできる（`frontend/src/components/Composer.tsx`。ドラッグしている間は列全体を破線で囲んで示す）。
会話の一覧・実行の詳細・3D ビューアの上では受けない（3D ビューアの AI の入力欄は自分で受ける）。そこへ落としても、ブラウザがファイルを開いて
画面が移らないよう止める。フォルダは添付しない。AI の質問でファイルを求められている間など、入力欄が使えない間は受けない。

1 件の大きさの上限は `src/ui/config.toml` の `[features.spontaneous_file_upload]` の `max_size_mb`（既定 500。変更は再起動で反映）。超えるファイルは
送る前に断り、添付できなかったファイルの名前と理由を入力欄の上に出す。

## 会話スレッド一覧・再開（左サイドバー）

`[thread_store] enabled = true`（既定）にすると、画面左に過去の会話一覧が
サイドバー表示され、選ぶとLangGraphの会話状態ごとその続きを再開できる
（ChatGPT/Claude 同様）。実装は `src/thread_store.py`（`src/ui` の
`BaseDataLayer` を実装した軽量な独自ストア、`data/chat_threads.sqlite`）と
`frontend/src/components/Sidebar.tsx`。

- **所有者の分け方**: `[auth] enabled = false`（既定）では全会話を
  `anonymous` という1つのバケットにまとめ、単一の一覧として表示する
  （`[chat_log]` と同じ挙動）。`[auth] enabled = true` ではログインユーザー
  ごとに自分のスレッドのみが見える。
- **一覧・リネーム・削除**: 独自の `GET/PUT/DELETE /locohane/threads*`
  エンドポイント（`app.py`）を使う。
- **再開の仕組み**: 画面のセッションが持つスレッドID（`cl.context.session.thread_id`）
  をそのままLangGraphのチェックポイント分離キーとして使う（`on_chat_start`）。
  再開時は同じIDが渡されるため、LangGraph側の会話状態が自動的に引き継がれる。
  `@cl.on_chat_resume` は `on_chat_start` の軽量版で、ウェルカムメッセージ等は
  再送しない（過去のメッセージは resume 時に自動再生されるため）。
- **読み込み中の表示**: 開いた会話（`?thread=<id>`）の `resume_thread` が届くまでは、会話欄に「まだメッセージはありません」ではなく
  「会話を読み込んでいます…」を出す（`frontend/src/components/MessageThread.tsx` の `useResumingThread`。
  `frontend/src/chat/connection.ts` が resume_thread で `currentThreadId`、失敗で `resumeThreadError` を入れるまでを読み込み中とし、60 秒で打ち切る）。
- **匿名モードでの再開有効化**: `src/ui/socket.py` の `resume_thread()` が、匿名モードでは
  全員共通の `anonymous` ユーザーの会話として再開する。
- **添付ファイル・埋め込み画像の永続化**: `provide_download`/`analyze_image`の
  `show_in_chat=True` 等の添付ファイル、および回答本文へ直接埋め込まれた画像は、
  `data/elements/`（`[elements]`参照）へ実体をコピー保存し、再開したスレッドや
  プロセス再起動後も表示できる（`src/thread_store.py` の `create_element`/
  `get_element`/`delete_element`、`app.py` の
  `_embed_local_images_as_session_urls`）。ただし `analyze_image` を
  `show_in_chat=False`（既定）で呼んだ場合はチャットUIへ表示しないため、
  この永続化とは無関係。
- **生成中の表示の更新（ポーリング）**: 他のタブ・PCで生成中かどうかはライブで届かないため、開いているタブごとに
  サーバーへ問い合わせる（サイドバーの一覧・開いている会話の状態・同じユーザーの別の会話の生成中の3つ）。利用者が多いと
  件数がそのままサーバーの負荷になるので、間隔を状況で変える（`frontend/src/utils/adaptivePolling.ts`）。
  何も生成中でなければ 20 秒、生成中を見つけたら 3 秒から始めて、生成中が続くほど延ばし 15 秒で止める（承認待ち・質問待ち・
  3D ビューアの待機のように、生成中のまま長く待つことがあるため）。サイドバーの一覧では、応答待ち（`isWaitingForUser`）の
  スレッドは生成中に数えない。タブが見えていない間は問い合わせず、見えるようになったらすぐ1回問い合わせる。
  他で生成が始まったと気づくのが最大 20 秒遅れるが、同じユーザーの並列送信は本体（`on_message`）が断る。
- **会話のDBの同時アクセス**: `[thread_store] db` はジャーナルを WAL にして開く（`src/thread_store.py` の `init_db`）。
  管理ツールの集計などの読み取りが、本体の書き込み（メッセージの保存）を待たせない。書き込み同士がぶつかったときは
  10 秒まで待つ（`BUSY_TIMEOUT_MS`）。本体はこの DB への接続をプロセス全体で1本共有しているため、待っている間は
  全員の一覧・会話の読み込みが止まる。
- **保存期間**: `[thread_store] retention_days`（既定 90 日）の間更新が無いスレッドは自動で消え、同じスレッドの
  LangGraph の会話状態（`checkpoints.sqlite`）と添付ファイルも一緒に消える。利用者が一覧から削除したときも同じ
  （`app.py` の `_delete_thread_checkpoints`）。

---

## 作業ディレクトリの切り替え（ツールバー）

`run_script`/`execute_python_code` が読み書きする作業ディレクトリは、既定では
サンドボックス化された `[default_workdir]` 配下の `_tmp_<name>`
（前述「データの保存場所」参照）だが、チャット入力欄ツールバーの
フォルダアイコン（`frontend/src/components/WorkDirButton.tsx`）から、
会話（スレッド）単位でユーザー自身の実プロジェクトフォルダ等へ絶対パスで
切り替えられる。

- **入力方式**: OSネイティブのフォルダ選択ダイアログではなく、絶対パス文字列を
  直接入力するポップオーバー方式（サーバーとブラウザが別マシンの構成だと
  ネイティブダイアログがサーバー側にしか表示されずクライアントが固まって
  見える問題があったため）。「既定値に戻す」で `config.ini` の
  `[default_workdir].dir` ベースの設定へ戻せる。
- **変更可能なタイミング**: 新規チャットで一度もメッセージを送信していない間、
  または未送信のまま再開したスレッドに限る。送信済みのチャットではアイコンが
  無効化される（送信後に作業フォルダを変えると挙動が分かりにくくなるため）。
- **検証とフォールバック**: 設定時にサーバー側で実際にディレクトリ一覧
  取得・一時ファイルの作成/書き込み/削除を試みて読み書き可否を判定する
  （`src/tools/check_work_dir_status.py` の `probe_workdir_access`）。存在しない・
  読み取り不可・（書き込みが必要な場面では）書き込み不可と判定された場合は、LLMが確認を
  怠っても安全側に倒れるよう自動的に `default_workdir` へフォールバックする。
  判定結果は `check_work_dir_status` ツールでも確認できる。
- **スコープ**: `cl.user_session`（会話単位）に保存されるだけで、
  `config.ini` 自体は変更されない。他の会話・他ユーザーには影響しない。

---

## 推論の深さの切り替え（ツールバー）

チャット入力欄ツールバーのメーターアイコン（`frontend/src/components/ReasoningEffortButton.tsx`）から、
`[llm].reasoning_effort` を利用者ごとに上書きできる。

- **選択肢**: 「config.ini の設定」（既定。`[llm].reasoning_effort` をそのまま使う）・`none`・`minimal`・`low`・
  `medium`・`high`・`xhigh`・`max`。受け付ける値はモデルのテンプレート次第で、対応外の値はリクエストがエラーになる
  （「設定リファレンス」の `reasoning_effort` 参照）。
- **反映のしかた**: 選んだ値はブラウザの localStorage（`la-reasoning-effort`）に保存し、送信のたびにメッセージの
  metadata（`reasoning_effort`）で送る。`app.py` の `on_message` が値の変化を検知してグラフを組み直す
  （`src/config.py` の `with_reasoning_effort()`）。メインエージェントと `dispatch_agent` のサブエージェントに効き、
  コンテキスト圧縮の要約には効かない。
- **変更可能なタイミング**: 生成中（`askUser` の応答待ちを含む）はアイコンが無効化される。送信時点の値でそのターンが
  確定するため、ターンの途中で切り替わることはない。
- **スコープ**: ブラウザ単位で保存され、`config.ini` 自体は変更されない。

---

## 作業中の追加指示（割り込み）

AI が作業している間も入力欄に入力でき、送信すると作業を止めずに追加の指示として伝わる（ClaudeCode で処理中に
指示を入力した場合と同じ動き）。生成中は送信ボタンの代わりに「指示を追加」ボタンが停止ボタンの横に出る（Enter でも送れる）。

- **伝わるタイミング**: 次にメインエージェントのモデルを呼ぶ直前（実行中のツール呼び出しの結果がすべて揃った区切り）。
  実行中のツール・`dispatch_agent` のサブエージェントは中断せず、その完了を待ってから伝わる（サブエージェントには
  直接は届かない）。最終回答の生成中に送った指示は、回答の後にそのまま次の発言として続けて処理される。
  計画の承認待ち（`approve_plan` のボタン）の間に送った指示は、承認・却下の後の次のステップで伝わる。
- **画面の見え方**: 送信すると入力欄の上に「次のステップで伝えます」と表示され、会話へ入った時点でチャット欄に
  ユーザー発言として表示される（スレッドを再開しても残る）。ターンが終わりかけで受け付けられなかった指示は
  「作業の終了後に送ります」と表示され、ターンの終了後に通常のメッセージとして送られる。停止ボタンでターンを
  止めたときは、まだ伝わっていない指示を入力欄へ戻さず、停止の後始末の後に通常のメッセージとして送って続ける
  （サブエージェントの実行中は指示が完了まで伝わらないので、停止すれば指示を先に伝えられる）。停止の直後（送り直す前）に
  自分で発言を送ったときは、伝わっていない指示をその発言の前に入れて一緒に送る。送り直した指示が受け付けられなかった
  （後始末の待ちが `_STOP_WAIT_SECONDS` を過ぎた・別の会話が生成中）ときは、入力欄へ戻す（断った知らせの metadata に
  断ったメッセージの ID が入る。`app.py` の `REJECTED_MESSAGE_METADATA_KEY`）。エラーでターンが
  中断して伝わらなかった指示と、通信エラーで受け付けられたか分からない指示は入力欄へ戻る。
  伝わらずに捨てた指示の、受け付けた時点で作った添付のコピーは消す（`app.py` の `_discard_injection_files`）。
- **送れるもの**: 本文と添付ファイル（添付だけでもよい）。長さの上限は `[ui] max_input_chars`（貼り付けテキストを含む）。
  添付は受け付けた時点で、通常の送信と同じスレッド専用フォルダ（`_tmp_<…>/uploads/<送信日時>/`）へコピーし、
  LLM へ渡す本文（保存先と `@N`・貼り付けテキストの展開）もその時点で組み立てる（`app.py` の `_build_injection`）。
  会話へ入るのは後になるが、そのときアップロードしたセッションが無くなって一時ファイルが消えていても
  影響しない。チャット欄には本文と添付を一緒に表示する。添付は呼び出し元と同じ所有者・同じ会話のセッションで
  アップロードしたものに限る。
  生成中に別の会話へ移って戻ってきた画面（生成しているのは元のセッション）からも送れる。
  まとめて届いた複数の指示は、LLM へは1件の発言にまとめて渡す（画面には1件ずつ出す）。
- **サブエージェントとの関係**: 指示を取り出すのはメインエージェントのグラフだけで、サブエージェントの
  ループ（`src/subagent.py`）には入らない。`dispatch_agent` の実行中に送った指示は、その結果がメインへ返った後に入る。
- **停止・異常時**: 停止ボタン（自分の画面・戻ってきた画面のどちらでも）を押した時点で受付を閉じ、まだ会話へ入っていない
  指示はバックエンドでは捨てる（画面がターンの終了後に通常のメッセージとして送り直す。`Composer.tsx` の
  `stopWithPending`）。画面に出ないまま会話へ入っていた指示は取り除く。ループ検知・通信エラーでの
  再試行やターン内のコンテキスト圧縮では、既に入った指示は失われず、二重にもならない（`tests/test_user_injection_failures.py`）。
  同じ会話がまだ生成中の間に通常のメッセージが届いた場合は、処理せずにその旨を返す
  （2本目のターンを並行して走らせない）。ただし停止ボタンの直後（伝わっていなかった指示を送り直した等）は、停止した古いターンと
  停止の後始末（サブエージェント・バックグラウンドジョブの強制終了、LLM 接続の強制クローズ、グラフの組み直し）が終わるのを
  最大120秒待ってから始める（「停止した処理の後始末が終わるのを待ってから始めます…」と出る。`app.py` の `_wait_for_stopped_turn`）。
  以前は後始末が新しいターンの LLM 接続・サブエージェントまで閉じて生成が失敗したり、古いターンの終わりの合図が新しいターンの
  開始の後に届いて画面の更新が止まったように見えたりしていた。待った後は「生成中」の表示を送り直す。
- **コンテキスト圧縮との関係**: 圧縮は「最後のユーザー発話以降は要約しない」保護をするが、ターン途中の追加指示は
  その起点にしない（起点にすると依頼文そのものが要約に飲まれるため。`src/message_history.py` の
  `find_last_user_message_cut_index`）。追加指示は依頼文より後ろにあるので原文のまま残る。
- **仕組み**: フロントエンド（`frontend/src/components/Composer.tsx`）が `POST /locohane/threads/{id}/inject` へ送り
  （他の `/locohane/threads*` と違い、`[thread_store] enabled = false` でも登録される）、
  `src/user_injection.py` がスレッドごとのキューへ積む（受付はターンの間だけ開いており、閉じていれば 409）。
  グラフのモデル呼び出しの直前（手書き実装は `agent` の前の `inject` ノード、prebuilt 実装は `pre_model_hook`）で
  取り出して `HumanMessage` として会話履歴へ追加し（LLM には作業中に届いた指示である旨の前置きを付ける）、
  custom event `user_injection_applied` で `app.py` へ知らせてチャット欄へ表示する。最終回答の後に残っていた分は
  `app.py` の `_on_message_impl` がターンの最後に取り出す。会話ログ（`[chat_log]`）には `[additional instruction]` として残る。

---

## 言語切り替え（日本語 / 英語）

チャット画面・設定ダッシュボード・AI の応答を、利用者ごとに日本語と英語で切り替えられる。

- **選び方**: チャット画面は右上の表示設定（パレットアイコン）→「言語 / Language」、またはログイン画面の下部。
  設定ダッシュボードは右上（ログイン画面は下部）の選択欄（切り替えると再読み込みする）。選んだ言語はブラウザの
  localStorage（`la-language`）に保存される。チャット画面と設定ダッシュボードはポートが違う（別オリジン）ため、
  それぞれで選ぶ。
- **既定値**: まだ選んでいない利用者は `[ui] default_language`（`auto` ならブラウザの言語。英語なら英語、それ以外は日本語）。
  設定ダッシュボードの config.ini 画面では選択式で変更できる。
- **LLM 向けの文言は英語ベース**: `system_prompt/` 配下のプロンプト・`agents/*.md`・ツールの docstring と戻り値
  （エラーの接頭辞は `Error:`、スクリプトの出力は `[exit code]`・`[stdout]`・`[stderr]`）・同梱スキル（SKILL.md・
  references・スクリプトのメッセージ）・管理アシスタントとスキル研究室のプロンプトは英語で書く。
- **AI の応答言語**: セッションの表示言語に合わせ、`system_prompt.md` の末尾に応答言語の指示（`src/i18n.py` の
  `response_language_directive()`。日本語・英語とも付ける）を足してグラフを組み直す。会話の途中で切り替えた場合は、
  次の送信から切り替わる（生成中の応答はそのまま）。管理アシスタントも同様に、ダッシュボードの表示言語で回答する
  （`admin/i18n.py` の `response_language_instruction()`）。evals はセッション外で動くため、既定の言語（日本語）の指示が付く。
- **ログは英語**: アプリログ（`app_*.log`）・管理ツールのログは英語で出す。モニターはローテーション前の日本語のログ形式も読める。
- **config.ini の説明**: 正本は config.ini の日本語コメント。設定ダッシュボードを英語で表示すると、英訳カタログ
  （`admin/ini_catalog_en.py`）の説明・グループ見出しを返す。config.ini のキーを追加・説明を変更したら、カタログも
  合わせて更新する（`tests/test_admin_ini_catalog_en.py` が全キーの英訳の有無を確かめる）。
- **翻訳されないもの**: 送信済みのメッセージ（送った時点の言語のまま残る）、開発者向けのコードコメントと Python の
  docstring、`skills/SKILLS_README.md` などの開発者向けドキュメント。
- **ウェルカムメッセージとヘルプ**: `public/settings/welcome.md`・`system_prompt/help.md` は言語別のファイルを持たず、
  英語の1本だけ（help は LLM が利用者の言語で伝える）。日本語にしたい場合は設定ダッシュボードの「表示設定」で
  welcome.md を書き換える。英語の定型文ボタンは `[chat_starters] prompts_en`。

### 文言の置き場所と翻訳の追加方法

| 対象 | 置き場所 | 書き方 |
|------|----------|--------|
| チャット画面（React） | `frontend/src/i18n/messages.ts` | キー（`'composer.placeholder'` 等）ごとに `ja`・`en` を書き、コンポーネントで `useI18n().t('キー')`。変更後は `npm run build` |
| チャットのシステム通知・ボタン・Step 名（Python） | `src/i18n.py` の `MESSAGES` | キーごとに `ja`・`en` を書き、`i18n.t("キー")`。セッションの言語は `cl.user_session` の `lang` |
| 設定ダッシュボード（画面） | `admin/static/i18n_en.js` | 日本語の原文をそのままキーにする。JS では `_t("原文")`（可変部分は `_t("{0} を停止します", name)`）、`index.html` のテンプレートは `clone()` が自動で訳す |
| 設定ダッシュボード（サーバーのエラー） | `admin/i18n.py` の `EN` | 日本語の原文をキーにし、`_t("インスタンス {0!r} が見つかりません。", name)`。言語は `X-Locohane-Lang` ヘッダー（`admin.js` の `api()` が付ける） |

訳を書き忘れた文言は日本語のまま表示される（落ちはしない）。`tests/test_i18n.py`・`tests/test_admin_i18n.py`・`tests/test_admin_ini_catalog_en.py` が、
キーの英訳の有無とプレースホルダー（`{0}` 等）の一致を確かめる。

`🔢 トークン使用量` などのメッセージの接頭辞（`app.py` の `*_PREFIX` と `frontend/src/utils/messageTree.ts`）や
`SUBAGENT_MESSAGE_AUTHOR` は、メッセージの種類を見分ける目印なので翻訳しない（表示はフロントエンドで訳す）。

---

## 設定ダッシュボード（管理ツール）

`config.ini`（`[admin]` を除く全セクション）・`public/settings/`（ヘッダー・
タブタイトル・ウェルカムメッセージ・アイコン）・ログインユーザーを、
テキストエディタを使わずブラウザのUIから変更できる独立した管理ツール
（`admin/` パッケージ、既定で `http://127.0.0.1:8001`）。Locohane本体
（`app.py`、既定で `http://127.0.0.1:8000`）とは別プロセス・別ポートで動く。

さらに、Locohane本体を**複数のインスタンスとして同時に起動・停止・
再起動**できる（例: 別のモデル・別の接続先で動く2つ目のインスタンスを
追加する等）。各インスタンスは会話履歴・永続メモリー・アップロード等の
データ、設定の上書き差分、ログインユーザーが完全に分離される。

![Dashboad](admin/Dashboad_01.png)

`config.ini` タブの左サイドバーには、よく変更するキーだけを絞り込んで
表示するプリセットボタンがある（もう一度押すと解除）。対象キーは
`admin/static/admin.js` の `CONFIG_PRESETS` で定義している。

- **並列数**: `[llm] max_concurrent_requests`・`[graph] max_parallel`・`[subagent] max_parallel`
- **トークン制御**: `[graph] token_guard_soft_threshold`・`[subagent] token_guard_soft_threshold`・`token_guard_hard_threshold`・`[context_compaction] enabled`・`token_threshold`・`single_request_token_threshold`・`pre_note_threshold`・`[token_ratio]` の各キー
- **チャットスターター**: `[chat_starters]` の `prompts`（日本語）・`prompts_en`（英語）・`max_buttons`。先頭に日本語と英語の定型文を
  同じ位置どうしで並べた対応表を出し、片方にしか無い行は「AI翻訳」（行ごと）・「足りない側をすべてAI翻訳」でもう片方の言語へ訳して
  足せる（`admin/memories.py` の `POST /api/instances/{name}/config/translate-starters`。訳に使う LLM はメモリーの翻訳と同じ
  「管理者設定」の「回答に使う LLM」。入力欄へ入れるだけで保存はしない）
- **スキル関係**: `[paths] project_locohane_dir`・`[subagent] agent_type_run_script_allowlist`・`[main_agent_tool_guard] allow_entries`・`[plan] plan_approval_exempt_scripts`・`[skill_creator]` の各キー・`[skill_lab] instance_locohane_dir`
- **ベクターDB**: `[vector_db]` の `enabled`・`backend`・`distance`・`qdrant_url`・`qdrant_preset`・`embedding_url`・`local_embedding_model`・`local_embedding_device`・`local_embedding_device_id`・`local_embedding_ram_limit_mb`・`local_embedding_vram_limit_mb`・`local_embedding_threads`・`local_embedding_max_tokens`・`embedding_routing_strategy`・`embedding_max_retries`・`search_embedding_max_retries`・`embedding_retry_interval_seconds`・`embedding_encoding_format`・`query_prefix`・`document_prefix`・`image_input`・`image_input_extensions`・`embedded_images`・`embedded_image_min_px`・`image_dpi`・`office_timeout_seconds`・`ingest_temp_dir`・`ingest_workers`・`ingest_processes`・`ingest_embed_requests`・`scan_workers`・`max_files_per_collection`・`chunk_size`・`chunk_overlap`・`max_file_mb`・`top_k`・`max_result_chars`・`min_score`・`image_min_score`・`path_min_score`・`rrf_weight_text`・`rrf_weight_keyword`・`rrf_weight_image`・`rrf_weight_path_keyword`

その種類のインスタンスに出していないキーだけのプリセットは出さない（スキル調整ワーカーは出すキーが少ないため、プリセットは出ない）。

トークン制御系の閾値は、`[graph] token_guard_soft_threshold` を基準値とした相対比で連動させられる。
比率は `config.ini` の `[token_ratio]`（キー名＝自動入力先の `セクション.キー`、値＝比率。空欄なら連動させない）に
置き、他の設定と同じくインスタンスごとに変更できる。`[token_ratio] enabled = true` の間は、ダッシュボードで
基準値（または比率）を変更すると「基準値×比率」（整数に四捨五入）が各閾値へ自動入力され、通常の変更と同じく
「変更を確認」→「保存」で保存される。「トークン制御」プリセットの先頭にある「比率で再計算」ボタンは、
`enabled = false` でも今の基準値と比率で一括入力する。`[token_ratio]` はダッシュボード専用で、アプリ本体は
読まない（起動時に使われるのは各閾値に保存された値そのもの）。

### 起動方法

```cmd
admin.bat
```

起動すると `instances/default/` が無ければ自動的に作られ（`app.bat` と
同じ `127.0.0.1:8000`）、`autostart=true` のインスタンス（既定では
`default` のみ）を子プロセスとして起動する。管理ツールへは
`http://127.0.0.1:8001` からログインする（下記「ログイン」参照）。

管理ツール自身の待受ホスト・ポートは `admin.bat` 内の `ADMIN_HOST`/
`ADMIN_PORT` で指定する（`config.ini` の `[admin]` セクションより優先。
変更したい場合は `admin.bat` をテキストエディタで開いてこの2行を書き換える）。

#### はじめてのチュートリアル

初回起動（`instances/` が無く `default` を作ったとき）と、本体（チャット）のインスタンスを新しく作ったときは、
ダッシュボードにはじめてのチュートリアルが出る（`admin/static/setup_guide.js`）。説明のカード（強調している場所の近く。下・上・右・左のうち画面に収まって重ならない側に出し、対象の無い手順は画面の中央、
どこにも収まらないときは右下。幅の狭い画面（900px 以下）では、左右いっぱいの帯にして対象と反対側の上端か下端に寄せ、対象は画面の上の方へスクロールする。ダイアログが開いていて対象がその中に無いときは、ダイアログの横、収まらなければダイアログの後ろ）に沿って「次へ」で進めると、
チュートリアルが画面を開き、対象の場所を強調する。config.ini の手順では、その手順の設定だけを絞り込んで表示する。

1. インスタンス一覧: ようこそ → インスタンスの一覧（インスタンスとは）→ カード（表示名・アドレス・状態）→ カードの稼働状況 → カードのボタン →
   「＋ インスタンス追加」→ そのインスタンスのカードの「設定」を押す（設定画面が開くと進む）→ config.ini の画面の見方
2. config.ini: `[llm] main_url` → `[graph] token_guard_soft_threshold` → 「並列数」プリセットの3つ → `[paths] common_data_dir` →
   `[paths] project_locohane_dir` → `[subagent] agent_type_run_script_allowlist` → `[main_agent_tool_guard] allow_entries` →
   `[plan] plan_approval_exempt_scripts` → `[vector_db] enabled` → `backend`・`qdrant_url`・`qdrant_preset` →
   `include_extensions`・`text_extensions`・`image_input_extensions` → `embedding_url` → `embedded_images` →
   `[auth] enabled`・`require_password` → 変更の保存（「変更を確認」→「この内容で保存」。保存していない変更があれば先へ進む前に確かめる）
3. 「ユーザー」タブ → 「表示設定」タブ → 「ナレッジ」タブ → 「メモリー」タブ → 上部の「管理者設定」タブ（取り込みの並列数 → 本文の抽出・画像化の子プロセス数 →
   埋め込みのリクエストの並列数 → 取り込み元フォルダの走査の並列数 → 1コレクションの最大ファイル数 → 1ファイルの上限サイズ →
   Office の PDF 書き出しの上限秒数 → 取り込みの一時ファイルの置き場所 → Qdrant への送り直しの回数 → AIに相談の「回答に使う LLM」 →
   「default」を選ぶ（選ぶと進む）→「接続を確認」を押す（結果が出ると進む）→ ✗ ならつながらないときの見直し点（✓ になると進む）／✓ なら接続できました →
   「関係する設定を探す埋め込み」の順に1項目ずつ強調し、最後に「保存」。保存していない変更があれば先へ進む前に確かめる）
4. インスタンス一覧に戻り、そのインスタンスのカードの「再起動」（停止中なら「起動」）を押して保存した設定を効かせるよう促す
5. 「AIに相談」を実際に使う: 右上の「AIに相談」を押す（パネルが開くと進む）→ 相談の対象（このインスタンスを選ぶ）→ 入力欄に例の相談を入れて送信
   （送るまで「次へ」は押せない）→ 回答を待つ（終わると進む）→ 回答の読み方 → 「会話をクリア」を押す（相談が消えると進む）。回答が得られなかったときは、管理者設定の「回答に使う LLM」の
   直し方（選び直す → 接続を確認 → 保存 → もう一度送る）を案内し、回答が届くと進む。この間、説明のカードは相談のパネルの左に出す。
   「AIに相談」が無効な環境では飛ばす
6. そのインスタンスのカードの「開く」を押すよう促す（押すと終わる）

「スキップする」でいつでも終えられる。終える・スキップすると次からは自動で出さない。インスタンス一覧の見出しの行の真ん中の
「はじめてのチュートリアル」で、いつでもやり直せる（default、無ければ最初の本体インスタンスで案内する）。出すかどうかは `instances/<インスタンス名>/.tutorial_pending` の有無で決め
（`admin/instances.py`。一覧 API の `tutorial_pending`）、終える・スキップすると `POST /api/instances/{name}/tutorial/done`
で消す（変更履歴に `tutorial_done`）。スキル調整ワーカーには出さない。

従来通り `app.bat` で `default` インスタンスを単体起動することもできる
（`instances/default/instance.json` のホスト/ポートに追従する）。ただし
その場合、管理ツールからは「外部で起動中」と表示され、そこからの
再起動・停止はできない（多重起動によるデータ破損を防ぐ排他ロック
`src/instance_lock.py` の制約による）。

### ログイン

管理ツールへのログインは、Locohane本体のログインユーザー（後述）とは
別の名前空間で、**常にパスワード必須**（本体の `[auth].require_password`
の設定には左右されない）。プロジェクト直下の `.env` に

```
ADMIN_USERS=[["admin", "変更してください"]]
```

の形式（`AUTH_USERS` と同じ `[["ユーザー名","パスワード"], ...]` 形式）で
設定する（`.env.example` 参照）。未設定のままだと管理ツールは起動を拒否
する。同一IPからのログイン失敗が既定5回に達すると一時的にロックアウトする。

### 設定値の優先度と保存先

**config.ini は既定値として扱い、管理ツールは config.ini 自体を一切
書き換えない。** UIで変更した値は、インスタンスごとの
`instances/<インスタンス名>/config_overrides.json`
（`{"<セクション>": {"<キー>": "<config.iniに書くのと同じ形式の文字列>"}}`
のJSON。管理ツールで一度も保存していない間は存在しない）に記録する。

優先度（高い順）: **環境変数 > `config_overrides.json` > config.ini（既定値）**

（`.locohane/settings.json` の `"mcp"` ブロックは、これとは別に
`[mcp]` セクションの実効値をさらに上書きする、従来からの最優先設定）

`src/config.py` の `load_config()` が起動時にこの優先度で解決する
（`CONFIG_OVERRIDES_PATH` 環境変数で `config_overrides.json` のパスを
明示的に指定することもできる。省略時は `instances/default/
config_overrides.json`）。`[admin]` セクション（管理ツール自身の設定）・
`[data_backup]` セクション（「データのバックアップ」節）・「管理者設定」節の
全インスタンス共通のキーは上書き対象外で、config.ini（と管理者設定・環境変数）の
値だけを使う。これらはインスタンスの設定画面（config.ini タブ）にも表示しない
（`admin/instances.py` の `config_key_applies()`、`src/config.py` の
`is_instance_overridable()`）。

スキルの登録系のリスト（`[plan] plan_approval_exempt_scripts`・`[subagent]
agent_type_run_script_allowlist`・`[main_agent_tool_guard] allow_entries`）は、
`config_overrides.json` の値で config.ini を置き換えず、既定値に無い項目だけを
足す（`src/config.py` の `ADDITIVE_OVERRIDE_KEYS`）。アップデートで既定値に足された
新しいスキルを、保存済みの値でつぶさないため。既定値の項目は消せず、`allow_entries`
の上限回数も既定値のままになる（環境変数は従来どおり値全体を置き換える）。
設定画面では既定値と足した項目を合わせたリストを表示・編集し、保存時に既定値に無い
項目だけを `config_overrides.json` へ記録する（既定値の項目を消した・変えた場合は
保存時にエラー。`admin/overrides.py`）。

「管理者設定」へ移した全インスタンス共通のキー（`ADMIN_SETTING_KEYS`）に、以前
インスタンス別に保存した値が残っている場合は、設定画面に「効かない値」として表示し、
「既定値に戻す」で消せる。

保存前には `load_config()` 本体の型変換・バリデーションで実際に検証し、
失敗する値は保存されない。保存のたびに変更前の内容を
`instances/<name>/backups/` へバックアップし（`[admin].backup_keep`
世代まで保持）、UIから復元できる。

### インスタンス

`[admin] instances_dir`（既定 `../Locohane_Agent-Settings/instances`。以下 `instances/` と書く）の
`<インスタンス名>/` 配下に、インスタンスごとの以下を持つ。

```
instances/
├── default/                     # 既定インスタンス（削除不可）
│   ├── instance.json            # 表示名・ホスト・ポート・自動起動の有無
│   ├── config_overrides.json    # config.iniとの差分（初回保存時に生成）
│   ├── .env                     # インスタンス専用のログインユーザー等（任意）
│   ├── settings/                # インスタンス専用の表示設定（任意。下記参照）
│   ├── backups/                 # 保存・復元前のスナップショット
│   ├── .tutorial_pending     # はじめてのチュートリアルをまだ終えていない印（終える・スキップすると消える）
│   └── app_stdout.log           # 本体プロセスの標準出力
├── <他のインスタンス名>/
│   └── ...（同上）
├── aws_cost.json                # 設定ダッシュボードの「利用量・料金」で入力した全インスタンス共通の AWS 利用料金の設定（「利用量・料金」節）
├── admin_ai_usage.sqlite       # 管理ツール側の AI 利用（スキル研究室・AIに相談）の月別トークン使用量（「利用量・料金」参照）
├── admin_settings.json          # 設定ダッシュボードの「管理者設定」で保存した全インスタンス共通の設定（「管理者設定」節）
├── data_backup.json             # 設定ダッシュボードで保存したデータのバックアップの設定（「データのバックアップ」節）
├── _admin_logs/                 # 管理ツールの動作ログ（admin_*.log。ナレッジの取り込み・削除の経過等。[log] max_lines 行で切り替え）
└── admin_changes.log            # 全インスタンス共通の変更履歴（JSON Lines）
```

データ本体（会話履歴 `checkpoints.sqlite`・スレッド一覧・永続メモリー・
アップロード・ログ等。「データの保存場所と手動削除の手順」参照）は、
config.ini 既定の `[paths] common_data_dir = ../Locohane_Agent-Settings/data/${instance}` により
`../Locohane_Agent-Settings/data/<インスタンス名>/` へ自動的に分かれる。管理ツールは子プロセス起動時に
環境変数 `LOCOHANE_INSTANCE=<インスタンス名>` を渡し、`app.bat` で直接
起動した場合は `default` になる。永続メモリーだけ全インスタンスで共有したい
場合は、`memory_dir` を `${instance}` を含まない固定パスに上書きすればよい。
新しく作るインスタンスの名前（表示名ではない方）は半角英数字・`_`・`-` の
**6文字以内**に制限している。名前がそのまま `data/<インスタンス名>/`・
`instances/<インスタンス名>/` 等のパスに入るため、長いと配下のスキル生成物等で
Windows のパス長上限（260文字）を超えやすいため（制限導入前に作った
`default` 等の既存インスタンスはそのまま使える）。作成時に既存インスタンスの設定を複製することもできる（設定の上書き・
`.env`・表示設定 `instances/<name>/settings/` を写す。`common_data_dir` の上書きは
`D:/data/${instance}` のように `${instance}` を含む場合だけ引き継ぎ、固定パスなら
複製元と同じ場所になるため引き継がない。引き継がなかった設定は、作成後にその名前と理由を表示する）。
本体のインスタンスを複製するときは、ナレッジの参照設定も引き継げる（作成ダイアログのチェック。`admin/instances.py` の
`_inherit_knowledge_references()`）。「複製元のナレッジの参照設定を引き継ぐ」（既定オン）は、複製元の「他のインスタンスのナレッジを参照」
（`catalog.sqlite` の `collection_refs`）を同じ参照名・参照元で写す。「複製元のナレッジ（コレクション）を参照する」（既定オフ）は、
複製元自身のコレクションを同じ名前の参照として加え、取り込み直さずに同じ文書を検索できるようにする（「インスタンス間のコピーと参照」節）。
どちらも参照の定義だけでベクターは複製しない。同じ参照元のコレクションは二重に加えず、`[vector_db] dir` が複製元と同じ場所
（`${instance}` を含まない固定パス）のときはカタログごと共有しているため何もしない（作成後に理由を表示する）。
作成済みのインスタンスへも、設定画面（config.ini タブ）の「他のインスタンスからコピー」で別のインスタンスの設定を写せる
（`admin/overrides.py` の `copy_from_instance()`）。コピー元と値が違う設定を一覧にし、選んだものだけを写す（コピー元で
既定値のままの設定は既定値に戻る）。`[paths] common_data_dir`（変えると会話履歴等の保存先が変わるため）と、コピー先の
種類で効かない設定はコピー先の値のまま。`.env`・表示設定は写さない。保存と同じ検証をし、前の内容は `backups/` へ退避する
（変更履歴には `config_copy` で残る）。ポート・
データ保存先が他インスタンスと重複する場合は、作成・起動時と、設定画面での
保存・バックアップ復元時にエラーとして拒否される。

インスタンスの削除では `instances/<name>/` を削除し、あわせて削除する
永続データを削除ダイアログで選択できる。候補はそのインスタンスの実効設定
（config.ini＋上書き）で解決した `common_data_dir`（データディレクトリ全体）・
`checkpoint_db`・`[thread_store] db`・`memory_dir`・`plans_dir`・`[log] dir`・
`[chat_log] dir`・`[elements] dir`・`[path_memory] dir`・
`[default_workdir] dir` で、パスごとにチェックボックスで選ぶ（SQLite は
`-wal`/`-shm` も一緒に消す）。`data/<そのインスタンス名>/` 配下は初期状態で
選択済み、プロジェクト外のパスは未選択で表示される。次のパスは誤削除防止の
ため選択できない: 存在しないパス、ドライブのルート・ホーム・プロジェクト・
`instances/` やその上位、プロジェクト内で `data/<そのインスタンス名>/` 配下
ではないパス、他インスタンスのデータパスや自他の `skills_dir`・`agents_dir`・
`project_locohane_dir`・`bin_path`・`allow_sandbox_dir` と同一・包含関係に
あるパス（他インスタンスの設定が読めない場合も確認できないため不可）。
データの削除に失敗した場合はインスタンス自体を残す。稼働中の
インスタンスと `default` は削除できない。設定（`config_overrides.json`）が
壊れていて状態を解決できないインスタンスは「設定エラー」と表示される。

表示名・ホスト・ポート・自動起動の有無・下記の `headless`/`watch` は、
作成後もインスタンスカードの「編集」から変更できる（ホスト・ポートの
変更は、稼働中の場合は再起動後に反映される）。

- **ヘッドレス**（起動コマンドの `--headless`。既定で有効）:
  管理ツール経由でインスタンスを起動するたびにブラウザタブが自動で
  開かないようにする。無効にすると起動のたびにブラウザが開く。
- **自動リロード**（`-w`/`--watch`。既定で無効）: ファイル変更を検知して
  自動リロードする開発用オプション。本番運用では無効のままにすること。

### ユーザー管理（.env）

| ファイル | 用途 | 管理ツールでの編集 |
|---|---|---|
| プロジェクト直下 `.env` | 管理ツール自身のログイン情報（`ADMIN_USERS`）と、全インスタンス共通の環境変数 | 不可（手動編集） |
| `instances/<name>/.env` | そのインスタンスのログインユーザー（`AUTH_USERS`）・JWT署名鍵（`LOCOHANE_AUTH_SECRET`）・任意の環境変数 | 可（「ユーザー」「環境変数」タブ） |

優先度は **`instances/<name>/.env` > OS環境変数 > プロジェクト直下 `.env`**。
`app.py` の先頭で、環境変数 `LOCOHANE_INSTANCE_ENV`（管理ツールが子プロセス
起動時に設定。未設定時は `instances/default/.env`）が指す `.env` を
`override=True` で読み込んでから、`src/ui` がプロジェクト直下 `.env` を
`override=False` で読む（後から読む方が「未設定のキーだけ補う」動作になる
`python-dotenv` の挙動を利用している）。そのため `app.bat` で直接起動して
も `default` インスタンスの `.env` が使われ、管理ツール経由の起動と同じ
挙動になる。

「環境変数」タブでは、`LOCOHANE_INSTANCE`・`LOCOHANE_INSTANCE_ENV`・
`CONFIG_OVERRIDES_PATH`・`COMMON_DATA_DIR`・`CHECKPOINT_DB` は設定できない
（管理ツールは重複チェックや稼働判定の際にインスタンスの `.env` を読まない
ため、これらで保存先やインスタンス名を変えると判定と食い違う。データ保存先は
設定画面の `[paths]` から変更する）。値は常に引用符付きで書き込むため、
空白や `#` を含むパスワード・値もそのまま保存できる。

ユーザーの追加・削除・パスワードの変更は、インスタンスを再起動しなくても次のログインから効く。本体はログインのたびに
インスタンスの `.env` とプロジェクト直下の `.env` の更新日時を確かめ、変わっていれば `AUTH_USERS` を読み直す
（優先度は起動時と同じ。書き間違いで読めないときは前の一覧のまま WARNING を出す。`src/auth_users.py`）。
ログイン中の画面にも効く: 削除したユーザーと、パスワードを変える前のログインは、次の送信・画面の再読み込み・
API の呼び出しで拒まれ、ログインし直しになる（ログインの JWT の発行時刻と、パスワードを変えた時刻を比べる。
本体を起動する前に変えた分は分からないので、起動後の変更だけが対象）。
ログイン済みのユーザーを削除しても、そのブラウザのログイン（JWT）は有効期限まで残る。JWT署名鍵（`LOCOHANE_AUTH_SECRET`）の生成し直しは、再起動後に効く。

インスタンス専用のユーザーを1人も設定していない間は、プロジェクト直下
`.env` の `AUTH_USERS` を継承しているものとしてUIに表示される。ユーザーを
追加すると、そのインスタンス専用の設定に切り替わる（以後は継承しない）。
継承中のユーザーは管理者設定扱いのため、「プロジェクト直下 .env（管理者設定）」
バッジ付きでグレーアウト表示され、パスワード変更・削除はできない（API も 403 で
拒否する）。変更する場合はプロジェクト直下の `.env` を直接編集する。

### 表示設定（共通 + インスタンス別）

header.md・tab_title.md・welcome.md・icon・favicon は、トップの「表示設定」
タブで **共通**（`public/settings/`）を、インスタンス詳細画面の「表示設定」
サブタブで **そのインスタンス専用**（`instances/<name>/settings/`）を
編集する。各インスタンスは、自分の `settings/` にあるファイルを優先し、
無い項目は共通設定を使う（icon・favicon は拡張子違いを1組として扱い、
インスタンス側に1つでもあれば共通側は使わない）。インスタンス専用の設定は
「共通に戻す」で削除できる。

`app.py` が `/public/settings/{ファイル名}` を `src/ui` の静的配信より
手前で処理して、この優先順位で返す。変更は **再起動不要** で、ブラウザの
再読み込み（welcome.md は次のチャット開始）で反映される。

welcome.md には次の差し込み口を書ける（`src/config.py` の `fill_welcome_template`。これ以外の `{ }` はそのまま表示する）。

| 差し込み口 | 置き換わる内容 |
|---|---|
| `{skills}` | 起動時に読み込んだスキルの一覧 |
| `{ai_name}` | AI の名前（`[persona] name`。空欄なら `Locohane`） |
| `{ai_gender}` | AI の性別（`[persona] gender`。空欄なら空文字） |
| `{ai_personality}` | AI の性格・話し方（`[persona] personality`。空欄なら空文字） |

header.md（ヘッダー文言）・tab_title.md（タブのタイトル）にも `{ai_name}`・`{ai_gender}`・`{ai_personality}` を書ける（`{skills}` は無い）。
`app.py` が `/public/settings/` で返すときに埋める（`src/config.py` の `fill_persona_template`。例: header.md に `{ai_name} AI Agent`）。
人物設定の値は起動時のものなので、名前を変えたらインスタンスの再起動の後にブラウザを再読み込みする。

インスタンスの「表示設定」サブタブの先頭には **AI の人物設定**（名前・性別・性格・話し方）の欄もある。
これは上のファイルとは違い config.ini の `[persona]` セクション（`name`・`gender`・`personality`）の値で、
保存すると config.ini タブと同じく `instances/<name>/config_overrides.json` に記録する（同じ
`PUT /api/instances/{name}/config` を使うため、検証・バックアップ・変更履歴も同じ）。config.ini の既定値と同じ値に
すると上書きを消し、「config.ini の既定値に戻す」で3つまとめて消せる。環境変数（`PERSONA_NAME` 等）で指定している項目は
変更できない。値はシステムプロンプトの Identity に差し込む（`system_prompt.md` の `{{persona}}`。空欄の項目は差し込まず、
3つとも空欄なら何も足さない。話し方・態度については LOCOHANE.md を含む他のどの指示よりも優先し、例外はサイバー攻撃等の安全上の禁止事項だけ）。名前を設定すると、チャット画面の AI の回答（と応答待ちの表示）の上にも名前を出す
（`/locohane/ui-config` の `assistant_name` を `frontend/src/components/MessageThread.tsx` が読む。空欄なら名前の行を出さず
従来の見た目のまま。サブエージェント・システムのメッセージには出さない）。上の表の `{ai_name}` 等でウェルカムメッセージにも
差し込める。どれも起動時の値を使うため、反映には **インスタンスの再起動が要る**（画面はその後のブラウザの再読み込み）。トップの「表示設定」タブ（共通）には
置き場が無い（管理ツールは config.ini を書き換えない）ので、案内だけを出す。`[paths] system_prompt_path` で
独自のシステムプロンプトを使っている場合は、そのファイルに `{{persona}}` を書いた所にだけ差し込まれる。

性格・話し方の欄の **AIで下書き** は、名前・性別と欄に書いたメモ（空でもよい）から、LLM に性格・話し方の文案（3〜6 行の箇条書き。
ダッシュボードの表示言語）を作らせて欄へ入れる（`POST /api/instances/{name}/persona/draft-personality`、`admin/memories.py`。
LLM はメモリーの「AIで翻訳」と同じく `[admin] assistant_llm_instance` のインスタンスの接続先）。保存はしないので、確かめてから「保存」を押す。

人物設定の下の **AI のアイコン（avatar.*）** に画像（png・svg・jpg・jpeg・webp・gif、2MB まで）を上げると、チャット画面の AI の回答の横の
丸いアイコン（応答待ちの表示も）を「AI」の文字の代わりにその画像にし、画面左上のヘッダーのアイコン（`icon.*`）もその画像（丸く切り抜く）に、ブラウザのタブの favicon（`favicon.*`）もその画像に替える（`Header.tsx`。favicon は `app.py` が `/public/settings/favicon.*` の代わりに avatar.* を返す。`instances/<name>/settings/avatar.*`。`/locohane/ui-config` の
`assistant_avatar` を `MessageThread.tsx` が読む）。人物設定と同じくインスタンスごとの設定で、共通の表示設定には置き場が無い。
「アイコンを外す」で消すと「AI」の文字に戻る。反映はブラウザの再読み込みで（再起動は要らない）。サブエージェント・システムのアイコンは変えない。

### モニター（稼働状況・会話閲覧・トークン推移・ログ）

インスタンスカードに接続中のセッション数・ユーザー名・生成中スレッド数を
表示し、生成中のスレッドがあれば今回の生成開始以降の LLM リクエストごとの
入力トークン（コンテキスト長。メインとサブエージェントのうち最大の値）を
スレッドごとに色分けした折れ線グラフで表示する。「モニター」ボタン（またはインスタンス詳細の「モニター」「会話」
「ログ」サブタブ）から次を閲覧できる。すべて読み取り専用で、本体の動作には
影響しない。

- **モニター**: 接続中のユーザー・セッション（ブラウザタブ）、生成中の
  スレッド（経過時間・ユーザーの応答待ちか）、直近24時間の WARNING/ERROR
  件数、MCPサーバーごとの接続状況（「MCPサーバー接続」節参照）（5秒ごとに自動更新）。LLM接続先（`[llm] main_url`/`sub_url`）の
  到達確認と、`provider="llama_cpp"` ならスロット使用状況。
- **会話**: ユーザー別のスレッド数・トークン累計・最終利用日時、スレッド一覧
  （ユーザー・名前で絞り込み）。ユーザー別の集計は全スレッドを読むため、開くたびには集計せず、保存した結果
  （`<[thread_store] db>.user_summary.json`、`admin/user_summary.py`）と集計日時を表示する。集計し直すのは
  「集計・更新」ボタンと、毎日 `[admin] user_summary_refresh_time`（既定 03:00、空欄で自動集計しない）の時刻。スレッドを選ぶと会話内容と、その会話の
  累積トークン使用量の推移グラフ（全体＝サブエージェント・圧縮処理を含む／
  メインエージェントのみ）・LLMリクエストごとの入力トークン（コンテキスト長）
  のグラフを表示する。コンテキスト圧縮の実行位置は破線で示す。累計はログの
  各呼び出しを管理ツール側で足し上げた値で、本体のセッション内カウンタ
  （生成中に切断したスレッドを再開すると0から数え直し、圧縮のたびに
  メイン分を0に戻す）とは独立している。会話内容は既定で
  ユーザー発言とAIの応答のみで、ツール実行・思考も表示に切り替えられる。
  **会話内容を開くたびに、閲覧した事実（閲覧者・対象スレッド・所有者）を
  変更履歴へ `conversation_view` として記録する。**
- **ログ**: `[log] dir` の `app_*.log` をレベル・文字列・thread_id で絞り込んで
  新しい順に表示する。

データの取得元:

| 表示 | 取得元 |
|---|---|
| 接続中セッション・生成中スレッド | `<common_data_dir>/runtime_status.json`（本体が3秒ごとに変化があれば書き出し、終了時に削除。`src/runtime_status.py`） |
| スレッド一覧・会話内容 | `[thread_store] db`（`[thread_store] enabled=false` だと閲覧できない） |
| トークン推移 | `app_*.log` の `token usage thread_id=...` 行（会話本体の呼び出し）、`compaction token usage` 行（要約・write_thread_note 強制実行。`src/context_compaction.py`）、`context compacted` 行（破線の位置）。ローテーション前の日本語の行（`トークン使用量`・`圧縮処理トークン使用量`・`コンテキスト圧縮を実行しました`）も読む。`[llm] track_token_usage=true` の場合のみ出力され、ログがローテーション・削除された分は表示されない |

本体と HTTP で通信せずファイルを読む方式にしているのは、`app.bat` で直接
起動した（管理ツールが起動に関与しない）インスタンスでも同じように見える
ようにするためと、管理ツールと本体の間に認証用の秘密を共有する仕組みが
無いため（本体は `0.0.0.0` で公開されうる）。

### 利用量・料金（月別トークン使用量と AWS 利用料金）

累計使用トークンを月別に集計して表示し、手入力した AWS の利用料金から金額を計算する（`admin/usage_cost.py`）。
画面は2つある。

- **上部の「利用量・料金」タブ（全インスタンス）**: 全インスタンスの合計（`GET /api/usage/overview`）。
  管理ツール側の AI 利用も、スキル調整ワーカーごとの行（「〈ワーカー名〉（スキル研究室）」）と「管理アシスタント（AIに相談）」の行として含める（下記）。月別のトークン使用量をインスタンス別・ユーザー別の積み上げ棒グラフで、料金を
  インスタンス別の積み上げ棒グラフで示し、月別の集計表・インスタンス別の集計表（全期間）・ユーザー別の使用量と料金の表を出す。
  **AWS 利用料金の設定（全インスタンス共通）はこの画面の下で入力する。**
- **インスタンス詳細の「利用量・料金」サブタブ**: そのインスタンスだけの月別使用量（ユーザー別の積み上げ）と、
  共通の料金からこのインスタンスへ按分した金額、全インスタンスに占める割合、ユーザー別の内訳。料金の入力欄は無い。

グラフの色は全期間の使用量が多い順に上位7件（インスタンス・ユーザー）へ割り当て、8件目以降は「その他」にまとめる。
使用量は入力＋出力の合計（サブエージェント・圧縮処理を含む）。

埋め込み（`/v1/embeddings`。ナレッジの検索語・取り込み、管理アシスタントの索引）は、生成より単価がずっと安い
（例: Bedrock の Titan Text Embeddings V2 は 100万トークンあたり約 $0.02）ため、生成の「合計トークン」とは分けて
「埋め込みトークン」として表示し、料金も別に計算する（下記「埋め込みの料金」）。課金は入力トークンだけのため、
埋め込みサーバーの応答の `usage.prompt_tokens`（無ければ `total_tokens`）を数える。`usage` を返さない接続先では
リクエスト数だけが記録される。検索語の埋め込みは会話のユーザーの行、取り込み・索引は特定のユーザーに結び付かないため
「（取り込み・索引）」の行（owner `_system`）に入る。

料金の設定では、料金形態を次から選んで手入力する。金額は入力値からの試算で、AWS の請求額そのものではない。

| 料金形態 | 想定する使い方 | 入力するもの |
|---|---|---|
| 月額の請求額（`monthly_bill`） | AWS の請求書・Cost Explorer の実績額をそのまま使う | 月ごとの請求額 |
| 時間課金（`hourly`） | EC2 の GPU インスタンス等で推論サーバー（llama.cpp / vLLM）を動かす。料金は起動している時間に比例し、トークン数には比例しない（オンデマンド・Savings Plans・リザーブド・スポットで単価が変わる） | 時間単価（米ドル/時間）、月ごとの稼働時間（空欄ならその月の全時間＝常時起動） |
| トークン課金（`per_token`） | Amazon Bedrock のオンデマンド等、入力・出力トークン数で課金される | 入力・出力それぞれの 100万トークン単価（米ドル） |

時間課金・トークン課金では、EBS・データ転送・ロードバランサー等の月額固定費を足せる。為替レート（1米ドルあたりの円）を
入れると円換算も表示する。保存のたびに変更履歴へ `usage_cost_settings_update` を記録する。

按分の仕方:

- 請求額・時間課金の金額・固定費は、**全インスタンスで1つの金額**として扱う（インスタンスごとに数えない）。
  インスタンス別・ユーザー別には、その月の全インスタンス合計のトークンに占める割合で按分する。
- トークン課金の従量分だけは、インスタンス・ユーザーそれぞれの入力・出力トークン×単価で求める（固定費は割合で按分）。
- トークン使用量が0の月の料金（会話の無かった月の請求額・固定費等）は、割合を出せないため誰にも按分せず
  「未配分」として表示する。インスタンス別・ユーザー別の合計は、その分だけ料金の合計より少なくなる。
- ユーザーは、インスタンスが違っても同じユーザー名を同じユーザーとして合算する（ログインユーザーは
  インスタンスごとに別管理のため、別人が同じ名前を使っていると混ざる）。
- スレッドDBや設定を読めないインスタンスは、全インスタンスの画面の上部にエラーとして表示し、使用量は0として扱う
  （按分の分母にも入らない）。

埋め込みの料金（料金設定の「埋め込み 100万トークンあたり」・月ごとの「うち埋め込み」・按分に含めるかのチェック）:

| 料金形態 | 埋め込みの金額 |
|---|---|
| 月額の請求額 | 請求額に埋め込みの分も含まれている前提で、そのうちの埋め込みの分を切り分ける。月ごとの「うち埋め込み」（Cost Explorer で埋め込みモデルの使用タイプに絞った額等）を入れた月はその額、無ければ埋め込みの単価×埋め込みトークンの見積もり（請求額を超えない） |
| 時間課金 | 埋め込みの単価×埋め込みトークンを時間課金の金額に足す（埋め込みだけ Bedrock を使う場合等。生成と同じサーバーで動かすなら単価は空欄） |
| トークン課金 | 埋め込みの単価×埋め込みトークンを足す（Bedrock の埋め込みモデルの単価。出力の単価は無い） |

- 埋め込みの金額は、インスタンス別・ユーザー別に**埋め込みのトークンの割合**で按分する。残りの金額は生成のトークンで按分する。
- 埋め込みの金額が決まらない月（単価も「うち埋め込み」も無い）は、既定では埋め込みのトークンを按分に使わない
  （生成と同じ GPU で動かしている等、埋め込みの負担が無視できる場合）。「埋め込みのトークンも按分の割合に含める」を
  オンにすると、埋め込みのトークンを生成のトークンと同じ重みで按分の分母に足す。

データの取得元と保存先:

| 項目 | 場所 |
|---|---|
| 月別の使用量 | `[thread_store] db` の `token_usage_monthly` テーブル。本体が LLM 呼び出しのたびに、その月（本体のローカル時刻）・そのユーザーの行へ加算する（`src/thread_store.py` の `add_monthly_usage`）。スレッドを削除しても減らない。`[thread_store] enabled=false` または `[llm] track_token_usage=false` だと記録されない |
| 台帳の導入前の分 | このテーブルを作った最初の起動時に1回だけ、既存スレッドの累計（`token_usage_cumulative`）を各スレッドの最終更新月へまとめて計上する。月をまたいだ会話は最終更新月に寄るため概算（表に「概算を含む」と表示）。本体を更新後まだ起動していない場合は、同じ方法の概算をその場で計算して表示する |
| 管理ツール側の AI 利用 | 全インスタンス共通の `instances/admin_ai_usage.sqlite` の `ai_usage_monthly` テーブル（`admin/ai_usage.py`）。スキル研究室（スキル調整ワーカーが行う評価の全ケース・AI judge・AI 修正・下書き。source はワーカーのインスタンス名、ユーザーはループ・トライアウトを開始した人／AI への依頼をした人）と、管理アシスタント（source は `_admin_assistant`、ユーザーは相談した管理者）を、月・source・ユーザー別に加算する。評価の分は `evals/run_case.py` の `token_usage_total`（サブエージェントを含む）、それ以外は LLM の応答の `usage_metadata`。LLM の接続先の設定が `[llm] track_token_usage = false` だと使用量が返らず記録されない。途中で停止した評価の分は記録されない（相談は停止・失敗しても、それまでの分を記録する）。削除したワーカーの分も「（スキル研究室・削除済み）」として残る。インスタンス詳細の「利用量・料金」サブタブをスキル調整ワーカーで開くと、ここに記録した分を出す |
| 埋め込みの使用量 | 本体インスタンスは `[thread_store] db` の `embedding_usage_monthly` テーブル（`src/embedding_usage.py`）。月・用途（`search`＝検索語、`ingest`＝ナレッジの取り込み）・ユーザー別に、トークン数とリクエスト数を加算する。検索は本体が検索のたびに、取り込みは取り込みワーカーが取り込みの終わりにまとめて書く（取り込みワーカーが異常終了した回の分は残らない）。管理アシスタントの索引・検索語の埋め込みは `instances/admin_ai_usage.sqlite` の同じ名前のテーブル（source `_admin_assistant`）。`[thread_store] enabled=false` のインスタンスは記録しない。この機能の導入前の埋め込みは記録されていない |
| 料金の設定 | 全インスタンス共通の `instances/aws_cost.json`（`[admin] instances_dir` の直下。管理ツールで初めて保存したときに作る） |

### 管理者設定

上部の「管理者設定」タブで、インスタンス別には変えられない全インスタンス共通の設定を変える（`admin/admin_settings.py`）。
保存した値は `<instances_dir>/admin_settings.json` に持ち、`config.ini` より優先する（`load_config()` が config.ini の後・
インスタンス別の `config_overrides.json` の前に重ねる。各項目に「この画面で設定」「config.ini の値」「環境変数で上書き中」の
どれかを出し、環境変数で上書きされている項目は編集できない）。「config.ini の値に戻す」で画面の値を消す。
管理ツールを再起動しなくても、次の取り込み・次の相談から効く。変更は変更履歴（`admin_settings_save`）に残る。

| 項目 | キー | 内容 |
|---|---|---|
| 取り込みの並列数 | `[vector_db] ingest_workers` | 全インスタンス・全コレクションの取り込みの合計で、同時に準備するファイル数（「文書の取り込み」参照） |
| 本文の抽出・画像化の子プロセス数 | `[vector_db] ingest_processes` | 0 ならスレッドで行う。1 以上なら同時に準備するファイル数もこの値。画面にこの PC のコア数を出す |
| 埋め込みのリクエストの並列数 | `[vector_db] ingest_embed_requests` | 全インスタンス・全コレクションの取り込みの合計で、同時に送る埋め込みのリクエスト数。0 なら取り込みの並列数と同じ |
| 取り込み元フォルダの走査の並列数 | `[vector_db] scan_workers` | 取り込み元フォルダを走査するときに同時に読むフォルダの数（ファイルサーバー上のフォルダで効く） |
| 1コレクションの最大ファイル数 | `[vector_db] max_files_per_collection` | 超えた分は取り込まず、ナレッジ画面に警告を出す（管理ツールのメモリーを使いすぎないための上限） |
| 1ファイルの上限サイズ（MB） | `[vector_db] max_file_mb` | 超えるファイルは取り込まず、失敗一覧に理由を載せる |
| Office の PDF 書き出しの上限秒数 | `[vector_db] office_timeout_seconds` | `image_input = true` で Office ファイルを PDF に書き出す1回の上限秒数。超えたら Office のプロセスを終了し、そのファイルを失敗一覧に載せる |
| 取り込みの一時ファイルの置き場所 | `[vector_db] ingest_temp_dir` | 取り込みの間だけ使う一時ファイル（ページ画像・取り出した画像・Office から書き出した PDF）を置くフォルダ。空ならシステムの一時フォルダ（`%TEMP%`） |
| Qdrant への送り直しの回数 | `[vector_db] qdrant_max_retries` | `backend = qdrant` で接続できない・接続を切られた・タイムアウトした・一時的なエラーが返ったときに送り直す回数。`-1` なら無制限（取り込み・コピーは「停止」で止められる）、`0` なら送り直さない。検索は最大1回 |
| Qdrant への送り直しの間隔（秒） | `[vector_db] qdrant_retry_interval_seconds` | 上記の送り直しで次に送るまで待つ秒数（0 より大きい数）。検索は最大1秒 |
| 回答に使う LLM | `[admin] assistant_llm_instance` | 「AIに相談」の回答を作る LLM を、どのインスタンスの `[llm] main_url` から取るか。空なら相談対象のインスタンス自身。インスタンスを選んで「接続を確認」を押すと、その `main_url` の各接続先へ `GET /models` を送ってつながるかを確かめる（モデルは動かさない） |
| 関係する設定を探す埋め込み | `[admin] assistant_embedding_instance` | 相談内容に近い設定・説明を選ぶ埋め込みサーバーを、どのインスタンスの `[vector_db] embedding_url` から取るか。空なら自動 |

「AIに相談」で「LLM から応答を得られませんでした」となるとき（最初のセットアップで、相談対象のインスタンスの LLM が
止まっている・未設定のとき等）は、ここで「回答に使う LLM」に動いている LLM を持つインスタンスを選ぶ。

### データのバックアップ

上部の「データバックアップ」タブで、`[admin] instances_dir` と全インスタンスの `[paths] common_data_dir` を、日時つきの zip
（`locohane_backup_YYYYMMDD_HHMMSS.zip`）にまとめて保存先へ退避する（`admin/data_backup.py`）。データ本体（SQLite）は
ローカルディスクに置く必要があるため（下記）、ファイル共有へはこのバックアップで退避する。

- **設定**: `config.ini` の `[data_backup]`（保存先 `dest_dir`・自動バックアップ `enabled`・時刻 `times`・曜日 `weekdays`・残す世代数 `keep`・
  除外 `exclude_workdir`／`exclude_logs`／`exclude`）が既定値で、画面で保存した値は `<instances_dir>/data_backup.json` に持ち、そちらを
  優先する（各項目にどちらの値かを表示する。「config.ini の既定に戻す」で画面の値を消す）。全インスタンス共通の設定で、インスタンス別の
  `config_overrides.json` では上書きできない。保存先は絶対パス（UNC パス可）で、バックアップ元の中は指定できない。
- **中身**: zip の中は `instances/…`・`data/<インスタンス名>/…` と `manifest.json`（版・元の場所・件数・バックアップできなかったファイル）。
  `common_data_dir` の外に置いた `checkpoint_db`・`[thread_store] db`・`[vector_db] dir` は `data/<インスタンス名>/_external/<キー名>/` に入る。
  既定では作業フォルダ（`[default_workdir] dir`）とログ（`[log] dir`・`[chat_log] dir`・`instances/_admin_logs/`・`app_stdout.log`）を除く。
  SQLite（会話履歴・スレッド一覧・ナレッジ等）は使用中でも壊れないよう SQLite のバックアップ機能で写し、`-wal`・`-shm`・`-journal` は入れない。
  Qdrant のデータ（Qdrant サーバー側）は含まない（Qdrant のスナップショット機能で別に退避する）。
- **実行**: 自動バックアップは管理ツールが起動している間だけ、指定の時刻・曜日に動く（止まっていた間の分は後から実行しない）。
  「今すぐバックアップ」で手動でも実行でき、実行中は進捗と「停止」が出る。作成中は `.partial` に書き、完了したら改名する
  （途中で止めた・失敗した zip は残らない）。`keep` 世代を超えた古い zip は消す。経過は管理ツールのログ（`instances/_admin_logs/admin_*.log`）と
  変更履歴（`data_backup_start`・`data_backup_end`）に残る。
- **復元**: 管理ツールとインスタンスを止めてから zip を展開し、`instances/` を `[admin] instances_dir` へ、`data/<インスタンス名>/` を
  各インスタンスの `common_data_dir` へ戻す（元の場所は `manifest.json` にある）。

### 管理アシスタント（AIに相談）

ダッシュボード右上の「AIに相談」から、管理者の困りごと（「2人同時に使うと待たされる」「チャット画面にログインできない」等）を
相談すると、**どの画面のどこを開き、どの設定キーをどう変えればよいか**を AI が助言する（`admin/assistant.py`・`admin/static/assistant.js`）。

- **AI は設定を読むだけ**で、保存・起動停止・ユーザー操作などは一切行わない（そのための API を AI に渡していない）。操作は管理者が画面で行う。
- 回答に出てきた設定キーには「`[section] key` を開く」ボタンが付き、押すとそのインスタンスの config.ini 画面を、検索欄にキーを入れた状態で開く。
- パネル上部の「対象」で相談対象のインスタンスを選ぶ（開いた時点でインスタンス詳細を見ていればそのインスタンス、無ければ前回の選択か `default`）。
- 会話履歴はブラウザのタブ（sessionStorage）にだけ残り、サーバーには保存しない。変更履歴（監査ログ）にも記録しない。
- AI へのプロンプトと画面ガイドは英語で書き、末尾の応答言語の指示（`admin/i18n.py` の `response_language_instruction()`）でダッシュボードの表示言語に合わせて回答させる。

AI に渡すもの（回答のたびに組み立て直す）:

| 内容 | 出どころ |
|---|---|
| 画面ガイド（タブ・サブタブの役割、よくある困りごとと見る場所） | `admin/ASSISTANT_GUIDE.md`（毎回読み直すため、編集すれば再起動不要で反映） |
| 相談内容に近い config.ini のキー（説明・既定値・現在値・選べる値・環境変数で上書き中か） | 相談対象インスタンスの実効値。`[admin] assistant_max_keys` 件まで（下の検索で選ぶ。会話中で `[section] key` と名指しされたキーは必ず含める） |
| 相談内容に近いドキュメントの段落 | README_DETAIL.md（ライセンス・ファイル構成など管理の相談に関係しない節は除く）と API リファレンスを見出しごと（最大1200文字程度）に分けたもの。`[admin] assistant_max_docs` 件まで。回答の下の「参考にした説明」に一覧が出る |
| 管理者が今開いている画面、インスタンス一覧（種類・稼働状態） | 画面の状態 |

config.ini の説明文やドキュメントは全部で数十万字あり、ローカルの小さめのモデルにそのまま渡すと入力が長すぎるため、
相談内容で検索して絞って渡す（簡易 RAG、`admin/assistant_index.py`）。索引は config.ini の全キー（キーの説明に、
セクション冒頭の説明と「設定リファレンス」表の説明も付ける）と上の段落で、元のファイルが変われば次の相談で作り直す。
ダッシュボードを英語で表示しているときは、英語の相談と文字・意味が重なるよう、`README_DETAIL.en.md`・`admin/API_REFERENCE.en.md`・
キーの説明の英訳（`admin/ini_catalog_en.py`）で作った別の索引を使う（埋め込みのキャッシュも言語ごとに別ファイル）。

- **埋め込み**（既定）: ナレッジと同じ埋め込みサーバー（`[vector_db] embedding_url`）で相談内容と各キー・段落の意味の近さを測り、
  文字2-gram の類似度（下記）を 0.2 倍して足す。「ナレッジのファイル容量」と `[vector_db] max_file_mb`（1ファイルあたりの最大サイズ）の
  ように、言い回しが違って文字が重ならない相談にも当たる。接続先は `[admin] assistant_embedding_instance` のインスタンスの
  `embedding_url`（空欄なら、回答に使う LLM のインスタンス → 相談対象 → それ以外の名前順で、`embedding_url` が設定されている最初のもの。
  `[vector_db] enabled` が false でも `embedding_url` があれば使う）。文書側の埋め込みは `instances/_assistant_index/` に保存し、
  変わった段落だけを埋め込み直す。足りない段落が多いとき（初回・文書を大きく書き換えた後。内蔵の埋め込み（CPU）では全段落で2分ほど）は、
  相談を待たせずにその相談は文字2-gram だけで答え、埋め込みは裏のスレッドで作る（揃った次の相談から埋め込みで探す。足りない段落が
  24 以下なら、その場で埋め込む）。管理ツールの起動時にも、日本語・英語の索引の埋め込みを裏で作り始める。
- **文字2-gram**（埋め込みサーバーが無い・接続できない・`[admin] assistant_use_embedding = false` のとき）: パスメモリーの類似度検索
  （`src/path_memory.py`）と同じく、文字を2文字ずつに分けた出現頻度のコサイン類似度で選ぶ（多くの段落に出る2文字ほど軽くする TF-IDF の重み付き）。
  言い回しが違う相談は漏れやすい。

困りごと→正解のキーの評価（開発用33問・作成時に見ていない20問）では、上位12件に正解が入った割合が、
文字2-gram だけで 27/33・16/20、埋め込みで 31/33・20/20 だった。

AI には「キーの一覧は検索で選んだ一部なので、一覧に無いことを理由に『その設定は無い』と言い切らない」
「相談内容とキーの意味（例: ファイルの容量と件数）が合っているかを説明で確かめる」よう指示している。
`[llm] main_url`/`sub_url` や `api_key`・`password`・`secret`・`token` を含むキーの値は、変更履歴と同じ規則でマスクしてから渡す。

回答に使う LLM は、既定では相談対象インスタンスの `[llm]` 接続先（メイン）。`[admin] assistant_llm_instance` にインスタンス名を
指定すると、常にそのインスタンスの接続先を使う（相談対象の LLM が止まっていても相談できるようにしたい場合や、本番の利用者を
待たせたくない場合に、スキル調整ワーカー等を指定する）。思考（thinking）を有効にしたモデルでは、最初の文字が出るまで数分かかることがある
（待っている間は経過秒数を表示し、「停止」で打ち切れる）。思考部分（`<think>…</think>`）は表示しない。

使わない場合は `[admin] assistant_enabled = false` にすると、ボタンを出さず API も 404 を返す（`[admin]` は config.ini か環境変数で変え、管理ツールを再起動する）。

### スキル研究室

利用者のドラフトや、開発者が新しく作るスキル・**サブエージェント**を、AI に不具合を自己修正させて本番運用に耐えるものに
仕上げ、承認したものをインスタンスへ昇格させる画面（トップの「スキル研究室」タブ。`admin/skill_lab/`・`admin/static/skill_lab.js`）。

見出しの横の「スキル研究室チュートリアル」（`admin/static/skill_lab_tutorial.js`。はじめてのチュートリアルと同じ説明のカードと強調を使う）は、
どれかのインスタンスに利用者のドラフトがあるときだけ押せる。ドラフトを題材に、スキル調整ワーカー（まだ無ければ、作成のダイアログの
種類・インスタンス名・表示名・自動起動・複製元・作成 → ワーカーの `[llm] main_url` の設定と保存 → 起動 までを1つずつ。あれば省く）→ 対象インスタンス →
ドラフトからテーマを作る → テーマの見出し・タブ → 「テーマの設定」の各項目（テーマ名・担当のスキル調整ワーカー・トライアウトの回数・
上級者向け設定・保存・① 研究対象とその追加の方法・② やってほしいことと AI の下書き・③ ケースの一覧／自分で作る／AI に作らせる／
ケースで使うファイル・設定パッチ・AI への依頼）→ スキル調整ループの開始 → 実行の記録 → レビュー・昇格 → 履歴 の順に1つずつ案内する。
テーマの画面を開かずに進めると、説明だけを読める（強調はしない）。終えても何も記録せず、何度でも始められる。

画面上の入口と役割は次のとおり（「研究室」と付くのは作業画面、実際に AI を動かすのは スキル調整ワーカー）。

| 場所 | 役割 |
|---|---|
| 上部タブ「スキル研究室」 | 作業画面。左で対象インスタンスを選び、そのインスタンスの研究テーマを作る・ケースを作る・結果を見る・昇格する |
| インスタンスカードの「研究テーマ」ボタン・詳細の「スキル研究室」サブタブ | 上と同じ作業画面を、そのインスタンスを選んだ状態で開く近道 |
| インスタンス一覧の スキル調整ワーカー（種類 `skill_lab`） | 作業画面で頼んだ評価・AI 修正・判定・下書きを裏で処理する実行役。研究テーマは持たない。カードには処理中のテーマ・待ち件数・LLM 接続先が出る |

**スキル調整ワーカー**: 「＋ インスタンス追加」で種類「スキル調整ワーカー」を選んで作る（`instance.json` の `kind: skill_lab`）。
チャット画面・ポートを持たず、「起動」でワーカーのプロセス（`python -m admin.skill_lab.worker --lab <名前>`）が動く。ログは詳細画面の「ログ」タブで見られる。
評価・AI 修正・judge・下書きは、研究テーマの対象インスタンスの設定（スキル・ガード・タイムアウト・`[llm]` の推論パラメータ等）を
そのまま引き継ぐ。スキル調整ワーカーが独自に持つ設定は次の3つだけで、ワーカーの config.ini 画面にもこれだけが出る
（ほかのキーは API からも保存できない。逆に `[skill_lab_worker]` は本体インスタンスの画面には出ない。判定は `admin/instances.py` の `config_key_applies()`）。

- LLM の接続先: `[llm] main_url`・`sub_url`・`main_routing_strategy`・`sub_routing_strategy`（モデルは本番と同じものを想定。
  本番と別の接続先にすれば、研究室の処理が本番の利用者を待たせない）
- ループの進め方: `[skill_lab_worker]`（待ち間隔・AI に渡す文字数・修正の回し方）
- ワーカー自身のログ: `[log]`

ループの上限（反復回数・反復1回の時間）は、スキルが属する対象インスタンスの `[skill_lab] max_iterations`・`max_hours`。
ループの上限と `[skill_lab_worker]` の各項目（`poll_interval_seconds` を除く）は、「テーマの設定」→「上級者向け設定」でテーマごとに上書きできる
（空欄なら上の値。theme.json の `loop_settings` に保存し、ループ・1回試行・下書きの開始時に読む。実行中・開始待ちの間は変えられない）。

本体インスタンスを複製してワーカーを作った場合も、複製元の設定のうち上の3つ以外は持ち込まない。ワーカーが複数あるときは、テーマごとに担当を選ぶ。

**研究テーマはインスタンスごと**: 組織別・役割別のインスタンスごとに、画面左の一覧でインスタンスを選ぶと、そのインスタンスの
ドラフト・テーマだけが出る（インスタンス詳細の「スキル研究室」サブタブ、カードの「研究テーマ」ボタンからも開ける）。
テーマは対象インスタンスのデータフォルダ（`data/<インスタンス名>/skill_lab/themes/<テーマID>/`）に置かれ、API も
`/api/instances/{name}/skill-lab/...` の下にあるため、他のインスタンスのテーマ・ドラフトには触れない。
1つのテーマは、複数のスキル・サブエージェントと、それらにまたがるケースのまとまり。

| 画面（テーマの詳細） | できること |
|---|---|
| テーマの設定 | 先頭の「テーマの設定」の節（テーマ名・担当のスキル調整ワーカー・トライアウトの回数）と、上から順に埋めれば開始できる1ページ（【必須】は ①②③、足りない間は開始ボタンを押せず、足りないものを見出しの下に表示）。**① 研究対象**（スキルかサブエージェントを1つ以上）：A. 利用者のドラフトの取り込み／B. 正式スキル・正式サブエージェントの複製（改善）／C. 新規作成（注文文から AI が作る／白紙のひな形）、ファイルの編集・追加・削除。サブエージェントは frontmatter（説明・tools の選択・model）と本文、run_script で呼んでよいスキル（`[subagent] agent_type_run_script_allowlist` へ足す分）をフォームで編集できる。**② やってほしいこと**（`spec.md`、必須は「目的」）：目的・使う場面・期待する出力・やってはいけないことを欄ごとに書く採点の基準。AI judge の判定と AI 修正の基準で、AI は変えない。③ の試験問題は例にすぎないため、② が無いと AI が試験にだけ通る直し方をしても見分けられない。spec.md の見出しは英語圏でも打ちやすい半角の `## Purpose`（目的）・`## When to use`（使う場面）・`## Expected output`（期待する出力）・`## Must not do`（やってはいけないこと）で、AI が資料から読み取れなかった点は `TODO:` で始まる行になる（日本語の旧見出し・「要確認:」で書かれた spec.md も読め、画面で保存すると英語の見出しに揃う）。見出しだけ・`TODO:` だけの Purpose は未記入とみなす。決まった見出し以外を含む spec.md はそのまま編集する。AI による下書き（① の一覧・入手元・注文と中身を読んで書き、人が書いた所は残して空いている所を埋める）。**③ 試験問題**（ケース、1問以上）：② を実際に試す問題。必須は利用者の指示と合格の決め方（回答に入るべき・入ってはいけない言葉、AI が判断する点のどれか）で、問題の名前は空欄なら `case_001` 等を自動で付け、ほかは「細かい設定」に折りたたむ。YAML の直接編集、AI による下書き（① の中身と ② をもとに、期待する出力を合格の条件、やってはいけないことを不合格の条件にする）、試験で使うファイルのアップロード（`cases/fixtures/<フォルダ>/`。ケースの `work_dir: fixtures/<フォルダ>`）、1回試行。**設定パッチ**（`config_patch.json`、折りたたみ）の編集、**AI への依頼**の状況 |
| 実行の記録 | 反復ごとのケース別合格数、AI の分析と直したファイル、各回の最終回答・実行の記録・AI judge の理由 |
| レビュー・昇格 | トライアウトの結果、取り込み・複製した時点からの差分（スクリプトの変更・AI によるケースの変更は強調）、昇格前の確認（配置先・登録する設定・同梱スキルの置き換え）、承認して昇格、差し戻し・不採用 |
| 履歴 | 人・AI の操作の記録 |

**スキル調整ループ**（「スキル調整ループを開始」）: スキル調整ワーカーが、対象インスタンスの構成（会社専用のスキル・ガード設定を含む）に
テーマの全資産（`--skill-overlay`・`--agent-overlay`）と設定パッチ（`--config-patch`）を重ね、LLM の接続先と並列数（`[llm] max_concurrent_requests`・`[graph] max_parallel`・`[subagent] max_parallel`）だけを研究室のものにして
（`--llm-from-instance`）全ケースを評価する。judge 付きのケースは AI judge が仕様と judge の観点で判定する
（言い回し・表記の違いでは落とさず、観点が求める事実・数値・操作が欠けている・違っているときに不合格にする）。
不合格にしてよいのは、判断の観点を満たさないとき・仕様の「期待する出力」が欠けているとき・「やってはいけないこと」をしたときだけで、
不合格にするときは反した項目を引用させる（引用できない不合格は合格扱い。最終的な合否は人がレビューで確認する）。
AI judge・AI 修正には、委譲先のサブエージェントの中のツール呼び出しも見せる。
研究室の AI が書く文章（仕様・ケース・スキルの下書き、判定の理由、要因分析、総括）は、対象インスタンスの `[ui] default_language` の
言語で書く（auto なら依頼・開始した時のダッシュボードの言語）。

ケースの機械判定（`expect`）のうち、文字列・引数の照合（`response_contains`・`response_not_contains`・`tool_call_args_contains`）は
完全一致のため、「1,234円」と「1234円」のような表記の違いだけで落ちることがある。研究室では、この照合だけで落ちた回を
次の順で見直す（`admin/skill_lab/judge.py`。`evals/run_all.py` 自体の判定は変えない）。

- まず全角半角・空白・桁区切り・パス区切り（`/` と `\`）・大文字小文字をそろえて照合し直す。さらに、文字と数字の間などの
  区切り記号の違い（`ver_57` と `ver.57`・`ver: 57`）もそろえる（数字どうしの間の区切りは残すので `1.5` と `15` は別）。合えば合格扱い。
- それでも合わなければ、研究室の LLM が「表記は違っても中身が同じか」を判定する。ケースに「AI が判断する点」（`judge`）があれば、
  作成者の判定基準としてこの見直しにも渡す。LLM が使えないときは不合格のまま。
- 見直しでも合わず、ケースに「AI が判断する点」があるときは、落ちた照合を添えて AI judge まで進め、その判断で合否を決める
  （「意味が同じなら合格」などの観点が、言葉の照合で落ちた回にも効く）。
- どのツールを呼んだか（`tool_called_any`）・引数の照合（`tool_call_args_contains`）は、まず委譲先のサブエージェントの中の
  呼び出しも数えて照合し直す（委譲先が研究対象のスキルを読んでいれば読んだことになる）。
- 呼んではいけないツール（`tool_not_called`）・使ってはいけない呼び出し（`tool_call_args_not_contains`）・確認スクリプト
  （`verify_script`）で落ちた回は見直さない。

AI judge と見直しには、ツール呼び出しの抜粋・最終回答に加えて、作業フォルダに作られたファイルの一覧（`[output file]` の行。
Excel は見た目の要約付き）を渡す。試験問題で「使うファイル」を指定しなくても、評価は空の一時フォルダを作業フォルダにして
作られたファイルを記録する（ファイルを作るスキルが「記録で確認できない」として落とされないように）。研究室の LLM の応答に
思考（`<think>…</think>`）が混ざる接続先でも、思考を除いてから判定の JSON を読む。

研究室の「AI に依頼」系のボタン（仕様・試験問題・研究対象の下書き、1回試す）は、同じ依頼が処理待ち・処理中の間は押せない
（サーバーも同じ依頼を2件目として積まない）。生成が終わると自動で押せるようになる。

判定は、スキル調整ワーカーの `[llm] max_concurrent_requests` の数まで同時に行う（1 なら1件ずつ）。
見直しの結果は各回の結果に「機械判定の見直し」として出る。LLM が見直して合格にした回は、AI judge と同じく
昇格の承認で人が確認する対象になる。

0. 取り込んだ資産（正式スキル・ドラフトの複製）があれば、最初に改良前の版（`baseline/`）を1回評価し、改良前後の比較を
   テーマ詳細と総括に出す（`[skill_lab_worker] evaluate_baseline`。ケースが変わらなければ評価し直さない）。
1. 失敗があれば、AI が失敗の記録（満たさなかった判定・アシスタントの思考の末尾・ツールを呼ぶときの本文・ツール呼び出しと結果・
   サブエージェントの中の呼び出し・最終回答・評価環境の注記（ループ検知などでの打ち切り・所要時間・ガードや計画承認による拒否・
   ライブラリ不足・スクリプトの時間切れ））と仕様、これまでの反復（試した直しの中身・その後も落ちたケース・トライアウトの合格回数・
   取り消した直し）を読んで原因を分析し、資産（SKILL.md・scripts/・references/・サブエージェント定義）・設定パッチを直して、
   もう一度評価する。1回の反復で直すのは原因1つ（触るファイルは `[skill_lab_worker] fixer_max_files_per_fix` 個まで。
   多すぎる・適用できない提案は、評価し直さずに1回だけ出し直させる）。小さいモデル向けの書き方（短い文・ルールと代わりの行動・
   箇条書き）と、文章で直らない機械的な作業はスクリプトへ移す方針を AI に指示している。
   直せる場所はテーマ内に限られ、frontmatter・tools 名・Python の構文に1つでも違反があれば修正は全部取り消し、
   その理由を次の反復に渡す。試験に通るだけの直し方を防ぐため、AI はケース・入力ファイル（`cases/fixtures/`）の変更、
   研究対象そのもの（SKILL.md・エージェント定義）の削除、研究対象に無いスキル・サブエージェントの新規作成はできない。
   評価で使う LLM に接続できない（`llm_unreachable`）ときは、AI 修正に回さず「エラー」で止める。
   - AI 修正は既定で Agent が行う（`[skill_lab_worker] fixer_agent`、`admin/skill_lab/fixer_agent.py`）。1回の LLM 呼び出しで
     直し方を出させるのではなく、人が原因を調べる手順どおりにツールで調べてから結論を出す: 評価の各回の流れの一覧と1回分の全文
     （合格した回と落ちた回の比較）、全部の回からの言葉の出現回数、アシスタントが実際に受け取ったシステムプロンプト
     （評価の記録 `results.json` の `system_prompt`。スキル一覧の説明文・規則）、研究対象以外のスキル・サブエージェント（取り違えの相手）、
     テーマのファイル。仮説を、修正案を研究対象の写し（`runs/<反復>/agent/`）に当てて落ちたケースを数回だけ評価して確かめ
     （`fixer_agent_max_trials` 回まで、各 `fixer_agent_trial_repeats` 回）、ケースの不備が疑わしいときは指示だけを変えた写しで評価して
     裏付けを取る。調べた手順は `runs/<反復>/fixer_agent.json` に残る。手数（`fixer_agent_max_steps`）を使い切ったらその時点の結論を出させ、
     結論を出せなかったときは1回呼び出しの修正で続ける。
   - 評価中にアシスタントが利用者に質問したら（選択肢の `ask_user_choice`・自由記述の `AskUserQuestion`）、ケースの自動回答
     （`scripted_choice_answers`・`scripted_text_answers`）で答える（無ければ選択肢は先頭、自由記述は応答なし）。質問で評価が
     おかしくなったときは、AI 修正がケースの自動回答だけを書き換えられる（実際の利用者が答える内容に限る。指示・採点の条件は変えられない）。
     質問が不要なら研究対象を直して質問させないようにする。
   - 研究対象を直しても合格しない原因（ケース: 利用者の指示にスキルを使う理由が無い・名前の綴り違い・採点の条件が満たせない、
     仕様: 自己矛盾、環境: ライブラリが無い・毎回時間切れ等）を AI が見つけたら、研究対象を書き換えずに「人の見直しが必要」で
     止め、原因の種類・問題点・直し方の提案を表示する（指摘が誤りならそのまま開始し直せる）。ケースの指示が原因のときは、
     AI が直した指示の案（試しの評価で確かめた結果つき）を添え、テーマ詳細の「この指示でケースを直して再開」で、人の承認のうえ
     ケースに書き込んでループを再開できる（AI は自分ではケースの指示を変えない）。止まるときも、AI が変えてよいケースの設定
     （制限時間 `timeout_seconds`・自動回答）で試して必要と分かったものは適用しておく。
   - AI 修正の後の内容が、このループで評価して不合格だった内容と同じに戻ったら（同じ直しの繰り返し・行ったり来たり・
     直せないまま2回続いた・取り消した直しをまた入れた）、「修正が行き詰まり」で止める。
   - 直しで、それまで全回合格していたケースが落ちたら、その直しを取り消し（直す前の内容を `runs/<反復>/before_fix/` に控えている）、
     直す前の記録で直し直させる。取り消しが `[skill_lab_worker] fixer_max_reverts` 回に達したら「修正が行き詰まり」で止める
     （ケースどうしの矛盾・答えのゆらぎの見込み）。
2. 全ケースに合格したら、テーマのトライアウトの回数（「テーマの設定」。空欄なら対象インスタンスの `[skill_lab] tryout_repeats`）ずつ
   トライアウトを行い、全回合格で「レビュー待ち」にする
   （不合格の回が出たら残りを回さずに打ち切る。`[skill_lab_worker] tryout_stop_on_first_failure`）。
3. `[skill_lab] max_iterations`（反復の回数。対象インスタンスの設定、テーマごとに上書き可）に達するか、反復1回が `max_hours` を超えたら「上限到達」で止まる（手で直して再開できる。再開すると回数は数え直す。最後の評価で落ちた
   ケースと、トライアウトなら何回中何回合格したかを添える）。上限到達・行き詰まり・人の見直しが必要で止まったときは、研究対象を
   このループで一番合格の多かった内容（`runs/best/`）に戻す（`[skill_lab_worker] restore_best_state`）。
   終わったときは総括（反復ごとの結果・直したファイル・取り消し・改良前との比較と、AI のまとめ）をテーマ詳細に出す
   （`[skill_lab_worker] report_ai_summary`）。研究室を停止した場合は、
   次に起動したときに続きから再開する（異常終了で「実行中」のまま残った AI への依頼も、起動時に待ちへ戻す）。
   テーマの「停止」は、担当のワーカーが動いていなければその場で停止になり、ワーカーが止まっている間に押した停止が
   再起動時に打ち消されることはない。

開始すると担当のスキル調整ワーカーが決まる（ワーカーが1つで「自動」の場合もそのワーカーに決める）。担当はテーマ詳細の
「テーマの設定」で変えられる（実行中・開始待ちの間は停止してから）。AI への下書きの依頼が残っている間は開始できない
（ループの途中で仕様・ケースが書き換わらないように）。合格の決め方（expect の条件か judge）が無いケース・`work_dir` の
入力フォルダが無いケース・どう答えても満たせない条件のケース（含むべき言葉の中に禁止の言葉がある、呼ぶべきツールを禁止している、
同じ呼び出しを必要とも禁止ともしている、指示が空の行等）・確認スクリプトが無いケース・対象インスタンスに無いスキル名・
サブエージェント名・ツール名を確かめているケース（綴り違い・古い名前）があると、開始の条件（③）を満たさない。
ケースには、使ってはいけない場面の確認（「このスキルを使ってはいけない」= `tool_call_args_not_contains`。委譲先の中の呼び出しも
数える）と、作ったファイルを確かめるスクリプト（`verify_script`。入力ファイルのフォルダに置いた .py で、AI 修正は書き換えられない）も
書ける。AI が作るケースには、使ってはいけない場面の問題を1つ以上入れさせる（説明文を「何でも拾う」方向へ直して合格させないため）。
試験問題は一覧の「削除」で消せる（入力ファイルは残る。ループの実行中・開始待ちは消せない）。
実行中・開始待ちの間は、「実行の記録」と見出しに、いまの段階（評価・トライアウト・AI の判定・AI の修正・総括）と何問目か・
いつからかを出す（結果が出るまで何も出なかったため。`loop.progress`）。
「実行の記録」の「実行の記録をクリア」で、反復・1回試行・改良前の版の評価・ループの総括・トライアウトの合格記録と `runs/` の中身を消せる
（研究対象・仕様・試験問題・入力ファイル・設定パッチ・履歴は残る。結果の状態は「準備中」に戻る）。押す前に、消える件数・容量を確認画面に出す。
ワーカーが `runs/` に書いている間（実行中・開始待ち・1回試行の処理中）と、終わったテーマでは、ボタンを押せず、押せてもサーバーが断る
（確かめるのと消すのはテーマの排他の中で行う。`themes.clear_runs`）。変更履歴・監査ログには `clear_runs`・`skill_lab_runs_clear` で残る。1つのドラフトを取り込めるのは、終わっていないテーマ1つだけ。
テーマはテーマ一覧・テーマ詳細の「削除」でフォルダごと消せる（元に戻せない。`admin/skill_lab/api.py` の `delete_theme`）。
ループ・トライアウトの実行中・開始待ちと、AI への依頼（下書き・1回試行）の処理中は消せない（先に停止する）。終わっていない
テーマを消すと、取り込み元のドラフトは利用者のもとに残り、研究室の印だけが外れる（また別のテーマに取り込める）。昇格済みの
テーマを消しても、昇格したスキル・サブエージェントと `instances/<名前>/evals/<テーマID>/` のケースは残る。theme.json が
壊れて開けないテーマも消せる。変更履歴には `skill_lab_theme_delete` で残る。
研究対象そのもの（スキルのフォルダ・SKILL.md・エージェント定義）はファイルの削除では消せず、「外す」で除く（取り込んだドラフトの印も外れる）。

研究対象・ケース・設定パッチ・入力ファイルを1か所でも変えると、それまでのトライアウトは無効になる（0回から）。

**終わったテーマの再開**（テーマ詳細の「再開して編集」）: 取りやめ・差し戻し・昇格済みのテーマを「準備中」に戻し、研究内容を
直してスキル調整ループ・トライアウトをもう一度実行できるようにする（`admin/skill_lab/api.py` の `reopen`。変更履歴は `skill_lab_reopen`）。

- 取り込み元のドラフトが残っていれば、研究室の印を付け直す。そのドラフトを別の終わっていないテーマが取り込んでいるときは再開できない
  （そのテーマで続けるか、そのテーマを取りやめてから再開する）。昇格でアーカイブ済みのドラフトは戻さない（研究対象のコピーはテーマに残っている）。
- 昇格の記録は `previous_promotions`、差し戻しの記録は `previous_returns` へ移す（「レビュー・昇格」に折りたたんで出る）。
- 昇格済みのテーマを再開してもう一度昇格すると、前の昇格でこのテーマが置いたスキル・サブエージェント（配布先を含む）を
  同名の資産として断らずに置き換える（置き換え前のものは通常どおり `evals/history/promote/` に退避）。昇格時に置いたもののハッシュを
  記録しておき（`placed_sha256`）、その後に別のところで変えられていれば置き換えずに事前確認で止める。

**昇格**（「承認して昇格する」）: 事前確認（トライアウトが今の内容を規定回数で評価して全回合格したものか、複製元の正式資産が
変わっていないか、取り込み元のドラフトが作成者によって変わっていないか、配置先の同名資産、設定の登録が環境変数に邪魔されないか）を
通ったテーマ全体を、対象インスタンス専用の置き場（`instances/<名前>/skills/`・`agents/`）へ置く。

- スキルのスクリプトの免除設定と設定パッチを、そのインスタンスの `config_overrides.json` へ登録する（評価で足したのと同じ値）。
- ケース一式（仕様・設定パッチ・入力ファイルを含む）は `instances/<名前>/evals/<テーマID>/` に残る
  （回帰テストは `python evals/run_all.py --cases-dir <そこ> --instance <名前>`）。
- 取り込み元のドラフトはアーカイブへ移り、作成者の一覧から消える。
- 置き換えたものは `evals/history/promote/` に退避し、記録は `evals/promotion_log.md` と変更履歴に残る。
- 任意で「他のインスタンスにも配布する」を選ぶと、選んだインスタンスごとに、それぞれの専用置き場へ複製して設定も登録する。
- 設定の保存に失敗した場合は、置いたファイルを元に戻す。昇格したものが使えるのは、配置先のインスタンスの再起動後。

インスタンスを削除すると `instances/<名前>/` 配下の `skills/`・`agents/` も消えるため、削除ダイアログに専用のスキル・サブエージェントの一覧を出して警告する。
インスタンスを複製して作るときは、専用の置き場も複製するかを選べる。

### ボタンの処理中表示

ダッシュボードのボタンは、押した処理が終わるまで「保存中…」「追加中…」「削除中…」等の表示と回転する印を出し、二度押しを受け付けない
（`admin/static/admin.js` の `installBusyButtons`）。画面ごとに書かなくても全ボタンに効くよう、ボタンの click・フォームの submit の
リスナー登録を包み、処理が Promise を返したとき・クリックから直接 `api()` を呼んだときに、それが終わるまで処理中にする。

- 文言はボタンの名前から決める（「保存」→「保存中…」等。当てはまらなければ「処理中…」）。タブ・リンク風のボタンは文言を変えず、印だけ出す。
- 処理が自分でボタンの文言・`disabled` を変える（独自に処理中を表示する）場合は何もしない。処理中に処理側がボタンを書き換えたら、その表示を優先する。
- `.onclick` への代入には効かないため、その場合は `withBusy(btn, fn)` で包む。

### 変更履歴（監査ログ）

`instances/admin_changes.log`（JSON Lines）に、設定変更・インスタンスの
作成/削除/起動/停止/再起動・ユーザー操作等を1操作1行で記録する。日時・
実行者・接続元IP・操作種別・（設定変更なら）変更前後の値を記録するが、
キー名に `api_key`/`password`/`secret`/`token` を含む値、および
`[llm].main_url`/`sub_url`（`api_key` をネストしたJSONとして含みうる）は
マスクして記録する。管理ツールの「変更履歴」タブから閲覧できる。

### 管理ツールログ

管理ツール自身の動作ログ（ナレッジの取り込み・削除、バックアップ、インスタンスの起動・停止の失敗等）は
`<instances_dir>/_admin_logs/admin_*.log` に書く（行数でのローテーションは `[log] max_lines`、`[log] level = none` なら
書かない）。上部の「管理ツールログ」タブで、レベル・文字列で絞り込んで新しい順に最大500件表示する（読み取り専用）。
各行の `[ ]` 内は会話の thread_id ではなく Python のスレッド名のため、thread_id での絞り込みは無い。
インスタンスごとの本体のログ（`app_*.log`）は、インスタンス詳細の「ログ」サブタブで見る。

### APIリファレンス（curl での直接操作）

画面の操作はすべて HTTP API（`/api/...`）でも行える。curl での呼び出し方は
[admin/API_REFERENCE.md](admin/API_REFERENCE.md) にまとめてあり、同じ内容を
管理ツールの「APIリファレンス」タブでも表示する（表示のたびに md を読み直すため、
md を編集すれば管理ツールを再起動せずに反映される）。表示言語が英語のときは英訳の
[admin/API_REFERENCE.en.md](admin/API_REFERENCE.en.md) を表示する。API を追加・変更した場合は
この md（日本語版が正本）と英訳の両方を更新すること。

### セキュリティ上の注意

既定では管理ツールはHTTPで待ち受ける。`[admin].host` を `0.0.0.0` にしてLAN上に
公開する場合は、`[admin].ssl_certfile`/`ssl_keyfile` を設定してHTTPS化すること
（「5. HTTPS で待ち受ける（任意）」参照）。HTTPのままだと、ログインパスワードや
設定値が平文でネットワークを流れる（社内LAN等、経路上の盗聴リスクを許容できる
場合を除きHTTPのまま公開しないこと）。
また `[scripts].python` や `[llm]` の接続先を変更できることは、実質的に
任意のコード実行・任意のLLMサーバーへの接続を許可することと同義であり、
管理ツールへログインできる人（`ADMIN_USERS`）の範囲には注意すること。

---

## バージョン管理とリリース手順

バージョン番号は [セマンティックバージョニング](https://semver.org/lang/ja/)（`MAJOR.MINOR.PATCH`）で付け、
正本はプロジェクト直下の `VERSION` ファイル（1 行）の 1 か所だけに置く。
`src/version.py` の `__version__` がこれを読み、次の場所に表示される（手で書き換える箇所は他に無い）。

| 表示先 | 内容 |
| --- | --- |
| チャット画面 | ヘッダーのタイトルにマウスを乗せたときのツールチップ（`GET /locohane/version`） |
| 設定ダッシュボード | 上部バーのタイトル横（`GET /api/me`・`POST /api/login` の `version`） |
| MCP サーバー | `initialize` 応答の `serverInfo.version` |
| ログ | 本体起動時の `app_*.log` に `Locohane vX.Y.Z started.` |

### 番号の上げ方

- **1.0.0 になるまで（0.x）**: `config.ini` のキーの移動・改名、データ配置の変更、ツール・スキル・
  サブエージェントの廃止など、既存の設定やデータのままでは動かなくなる変更を含む場合は **MINOR** を上げる。
  機能追加も MINOR。不具合修正と互換性を保った小さな改善だけなら **PATCH** を上げる。
- **1.0.0 以降**: 互換性のない変更で MAJOR、互換性のある機能追加で MINOR、不具合修正で PATCH を上げる。
- `system_prompt/`・`agents/`・`skills/` のプロンプトのチューニングだけの変更は PATCH とする。
- **プレリリース**（正式版の前に試してもらう版）は、次の番号に `-rc.N` を付ける（例: `0.5.1-rc.1`）。`VERSION` とタグ
  （`v0.5.1-rc.1`）にこの番号を使い、GitHub Release は Pre-release として作る。本文は `CHANGELOG.md` の
  `## [Unreleased]` の内容を使い、`CHANGELOG.md` は正式版を出すまで `## [Unreleased]` のままにする。

### 変更履歴（CHANGELOG.md）

日々のコミットでは、利用者・運用者に関係する変更を `CHANGELOG.md` の `## [Unreleased]` に
「追加」「変更」「廃止」「修正」「移行時の注意」の見出しで追記しておく。
設定キーの移動・改名やデータ配置の変更は、旧キー → 新キーが分かるように必ず「移行時の注意」に書く。

### リリース手順

`main` ブランチで、作業ツリーがクリーンかつテストが通る状態から行う。

1. `CHANGELOG.md` の `## [Unreleased]` の内容を `## [X.Y.Z] - YYYY-MM-DD` へ移し、空の `## [Unreleased]` を残す。
   末尾の比較リンク（`[Unreleased]`・`[X.Y.Z]`）も追加・更新する。
2. `VERSION` を `X.Y.Z` に書き換える。
3. フロントエンドを変更していれば `frontend/` で `npm run build` し、`public/build/` を更新する。
4. `python -m pytest -n auto` を実行して全件成功を確認する（`-n auto` は pytest-xdist による CPU コア数での並列実行）。
5. 「Release vX.Y.Z」の 1 コミットにまとめ、注釈付きタグを付けて push する。

   ```bash
   git commit -am "Release vX.Y.Z"
   git tag -a vX.Y.Z -m "Locohane vX.Y.Z"
   git push origin main vX.Y.Z
   ```

6. GitHub Release を作成する（本文は `CHANGELOG.md` の該当版の節）。

   ```bash
   gh release create vX.Y.Z --title "Locohane vX.Y.Z" --notes-file <該当版の節を書き出したファイル>
   ```

Claude Code からは `/release` スキル（`.claude/skills/release/`）でこの手順を対話的に実行できる。

---

## ライセンスと商用利用

### 本プロジェクトのライセンス

本ソフトウェアは **MIT License** です。詳細は [LICENSE](LICENSE) を参照。

### 依存パッケージ（商用利用可）

`requirements.txt`（pip）の直接依存から到達する実行時の推移的依存、全 143 パッケージの
ライセンス内訳:

| ライセンス種別 | 数 | 商用利用 |
|---|---:|---|
| Apache 2.0 | 38 | ✅ |
| MIT | 64 | ✅ |
| BSD | 34 | ✅ |
| PSF | 4 | ✅ |
| MPL 2.0 | 2 | ✅（改変せず利用する限り） |
| LGPL | 1 | ✅（改変せず、別のライブラリとして利用する限り） |

**GPL / AGPL は含まれません。** 寛容ライセンス、ファイル単位の弱いコピーレフト（MPL 2.0）、
ライブラリ単位の弱いコピーレフト（LGPL）だけであり、改変せず依存として利用する限り本ソフトウェアへの
組み込み・商用配布が可能です。

**改変禁止のパッケージ**: 次のものはコピーレフト（LGPL / MPL 2.0）のため、商用利用の条件を簡単に保つよう**改変しない**こと。

| パッケージ | ライセンス | 入る理由 |
|---|---|---|
| `casadi` | LGPL-3.0+ | 3D ビューア（`show_cad_viewer`）の `cadquery` の依存 |
| `cadquery-ocp` に同梱の OpenCASCADE Technology（OCCT）本体の DLL | LGPL-2.1 + Open CASCADE Exception | 同上（パッケージのメタデータは Apache 2.0 のため、上の表では Apache 2.0 に数えている） |
| `opencv-python-headless` に同梱の FFmpeg の DLL | LGPL-2.1 | `image-measure` スキルの動画の読み込み（OpenCV 本体は Apache 2.0） |
| `bidict` | MPL 2.0 | python-socketio の依存 |
| `certifi` | MPL 2.0 | httpx・httpcore・requests の依存 |
| `orjson` | MPL-2.0 AND (Apache-2.0 OR MIT) | langsmith の依存 |
| `meteorjson` | MPL-2.0 AND (Apache-2.0 OR MIT) | 3D ビューア用データの読み書き、langgraph-sdk の依存 |
| `tqdm` | MPL-2.0 AND MIT | huggingface-hub・openai の依存 |

「改変しない」とは次のことを指す（本プロジェクトのコードはいずれも守っている）。

- インストールされたパッケージのファイル（`.py`・`.pyd`・`.dll` 等）を書き換えない・パッチを当てない。フォークした版に差し替えない。
- LGPL のもの（`casadi`・OCCT）は、pip で入れた別のライブラリとして動的に読み込むだけにする。本体の実行ファイルへ静的にリンクしない。
  PyInstaller 等で 1 つにまとめて配布する場合は、利用者が LGPL のライブラリを差し替えられる形（別ファイルの DLL・パッケージのまま）にし、
  ライセンス文と入手先（`THIRD_PARTY_LICENSES.md`）を添える。

やむを得ず改変する場合は、改変したファイルのソースを各ライセンスの条項どおりに公開する義務が生じる（LGPL はライブラリ単位、MPL 2.0 はファイル単位）。
LGPL のものを入れたくない場合は `cadquery` を入れなければよい（3D ビューアは STL だけ表示でき、ほかの形式と CadQuery コードはエラーを返す）。全パッケージの完全な一覧と帰属表示は
[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) に記載しています（依存追加時は
`tools/gen_licenses.py` で再生成）。

上記は pip 依存のみが対象です。`frontend/` の npm 依存（react、
socket.io-client、vite、three（3D ビューア）等、いずれも MIT / Apache 2.0）は別途手動確認済みで
GPL / AGPL / LGPL 系は含まれませんが、`tools/gen_licenses.py` の自動集計・
THIRD_PARTY_LICENSES.md には含まれていません。npm 依存を追加・更新した場合は
`frontend/package-lock.json` のライセンスも別途確認してください。

なお `frontend/public/favicon.svg`（`public/build/favicon.svg` に配布）は
[Chainlit](https://github.com/Chainlit/chainlit)（Apache 2.0）が同梱するデフォルトの
favicon をそのまま使用しています。`src/ui/` は Chainlit 2.12.0 の一部を元に書き直したものです
（ライセンスは `src/ui/LICENSE-chainlit.txt`）。

内蔵の埋め込み（CPU）のモデルはリポジトリに含めず、管理者が `tools/download_embedding_model.py` で Hugging Face から取得する。
既定の [granite-embedding-97m-multilingual-r2](https://huggingface.co/ibm-granite/granite-embedding-97m-multilingual-r2)・`--model 311m` の granite-embedding-311m-multilingual-r2 はどちらも Apache 2.0（IBM）で商用利用できる。`--model <組織>/<モデル>` でほかのモデルを使うときは、そのモデルのライセンス（取得したフォルダの `README.md`）を確かめること。

`mesh-create` スキルの画像用モデルもリポジトリに含めず、管理者が `tools/download_vision_models.py` で Hugging Face から取得する（スキルの実行時には通信しない）。
[Depth Anything 3 Base](https://huggingface.co/depth-anything/DA3-BASE)（Apache 2.0。ONNX への変換は第三者による [lachiewelsh/image-complex-da3](https://huggingface.co/lachiewelsh/image-complex-da3)、Apache 2.0）と、[SAM 2.1 small](https://huggingface.co/facebook/sam2.1-hiera-small)（Apache 2.0。変換は [onnx-community](https://huggingface.co/onnx-community/sam2.1-hiera-small-ONNX)）。取得するコミットと SHA-256 は固定してある。

### 外部通信について（完全オフライン保証）

本スタックの外部送信はすべて **opt-in**（API キー設定時のみ）で、既定では発生しません。
`app.py` 冒頭で以下を明示的に無効化しています:

- LangChain の LangSmith トレーシング（`LANGCHAIN_TRACING_V2` / `LANGSMITH_TRACING` を false 化）

唯一の外部通信は `config.ini` の `base_url`（既定 `http://localhost:8080` = ローカルの
llama-server。vLLMを使う場合も同様にローカルのエンドポイントを指す）への LLM 呼び出しのみです。

MCPサーバー機能（`.locohane/settings.json`、上記「MCPサーバー接続」参照）を有効化した
場合、そこに定義したコマンド（例: `npx` 経由のサードパーティ製MCPサーバー）が
ローカルサブプロセスとして起動されます。既定状態（`.locohane/settings.json` が
無い、または空の `mcpServers` のみ、または `[mcp] enabled = false`）では何も起動されず、
オフライン保証は変わりません。ただし、ユーザー自身が追加したMCPサーバーが内部で
ネットワーク通信を行うかどうかは各MCPサーバーの実装次第であり、本プロジェクトの
管理範囲外です。

ベクターDB（`[vector_db]`、既定は無効）を有効にした場合、埋め込みは `embedding_url` の推論サーバー（空なら内蔵の埋め込み（CPU）で計算し、送らない。モデルを取得する `tools/download_embedding_model.py` だけは、管理者が実行したときに Hugging Face へ接続する）、
`backend = qdrant` 時のベクターは `qdrant_url` の Qdrant サーバーへ送る（取り込んだ文書のチャンク本文を含む）。
どちらもローカルまたは LAN 内のサーバーを指定する前提で、既定の `backend = sqlite_vec` ではローカルファイルにだけ保存する。

管理ツールの「AIに相談」（管理アシスタント）は、インスタンスの `[llm]` 接続先（上と同じ LLM サーバー）へ、相談内容と
関係する設定キーの説明・値（機密値はマスク済み）・ドキュメントの段落を送り、検索のために相談内容とドキュメントの段落を
`[vector_db] embedding_url` の埋め込みサーバーへ送るだけで、それ以外の外部通信は行わない。

`web-search` スキル（Tavily APIによるWeb検索）は、スキル専用の
`skills/web-search/scripts/.env` に `TAVILY_API_KEY` を設定した場合のみ、
ユーザーがこのスキルを実行した時に限り `https://api.tavily.com` へ通信します。
未設定（`.env` 自体が無い、または空）の場合は一切通信せず、設定手順を示す
エラーメッセージを返すだけです。

### サードパーティ製Agent Skillsのライセンス

`skills/`・`.locohane/skills/` 配下にGitHub等で公開されているサードパーティ製の
Agent Skills（SKILL.md一式）を追加導入した場合、そのスキル自体のライセンス・
著作権表示は本プロジェクトのMIT Licenseとは別に、そのスキルの配布元が定める
条件に従います。ユーザーが任意に追加する外部コンテンツであり、本プロジェクトの
同梱物ではないため、`THIRD_PARTY_LICENSES.md`の自動集計・本プロジェクトの
ライセンス保証（上記「依存パッケージ」節）の対象外です。導入前に配布元の
LICENSEファイル・SKILL.mdのfrontmatter（`license`キー）を確認し、商用利用の
可否・帰属表示義務の有無を個別にチェックしてください。スキルが追加で外部
パッケージに依存する場合、そのパッケージのライセンスも別途確認が必要です
（`requirements.txt`への追加は本リポジトリ直下 `CLAUDE.md`「修正・実装時
ルール」に従うこと）。

### 商用利用時のチェックリスト

- [ ] 使用するモデル（GGUF/vLLM対応形式）の**ライセンス**を確認する（→ 上記「推論サーバー（llama.cpp / vLLM）の起動例」の注記）
- [ ] 依存を追加・更新したら `tools/gen_licenses.py` で告知ファイルを再生成する
- [ ] 上記「依存パッケージ」の**改変禁止のパッケージ**（`casadi`・OCCT・`bidict`・`certifi`・`meteorjson`・`orjson`・`tqdm`）を改変していない、
      LGPL のものを静的にリンクしていないことを確かめる
- [ ] サードパーティ製Agent Skillsを追加した場合、そのスキル自体と追加依存
      パッケージのライセンスを個別に確認する（上記「サードパーティ製Agent
      Skillsのライセンス」参照）

---

## 免責事項

本ソフトウェアは「現状のまま」（as-is）で提供され、明示的または黙示的な保証はありません。
著作者または著作権者は、本ソフトウェアの使用またはそれ以外の行為について、本ソフトウェアに
起因するかぎり一切の責任を負いません。いかなる状況下においても、本ソフトウェアの使用により
直接・間接的に生じたいかなる損害（データ消失、システム障害、ビジネス損失、機会損失を含む）
について、著作者または著作権者は責任を負いません。

上記は本ソフトウェアに適用される [LICENSE](LICENSE)（MIT License）の無保証・免責条項の
要約です。詳細な法的文言は LICENSE 本文が優先します。

## README_DETAIL.md更新時の注意 

見出し（`##`/`###`）を追加・変更・削除した場合は、`CLAUDE.md`・`QWEN.md` の「ClaudeCode実行時ルール」に記載している README_DETAIL.md 見出し一覧も必ず合わせて更新すること。
利用者の操作手順や画面の見え方が変わる変更は、利用者向けの [README.md](README.md) にも反映すること（README.md には設定キーやディレクトリ構造の詳細は書かず、本書へのリンクで済ませる）。
本書を更新したら、英語版の [README_DETAIL.en.md](README_DETAIL.en.md) も合わせて更新すること（日本語版が正本）。README.md を更新したら [README.en.md](README.en.md) も同様に更新する。

