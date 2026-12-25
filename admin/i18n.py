"""設定ダッシュボード（admin/）のサーバー側の表示言語（日本語 / 英語）。

画面に出るエラーメッセージ（HTTPException の detail・入力検証の例外）だけを訳す。
フロントエンド（admin/static/i18n.js）と同じく日本語の原文をキーにし、可変部分は
{0}・{1}… で書く（t("インスタンス {0!r} が見つかりません。", name)）。

言語はリクエストの X-Locohane-Lang ヘッダー（admin.js の api() が付ける）で決まり、
LanguageMiddleware が contextvar に入れる。リクエストの外（ワーカー・CLI・テスト）や
ヘッダーが無いときは日本語。
"""

from __future__ import annotations

from contextvars import ContextVar, Token

HEADER = "X-Locohane-Lang"
_LANG: ContextVar[str] = ContextVar("locohane_admin_lang", default="ja")


def normalize(value: object) -> str:
    """言語コードを "ja" / "en" へ正規化する（不明なら "ja"）。"""
    if not isinstance(value, str):
        return "ja"
    code = value.strip().lower().split("-", 1)[0].split("_", 1)[0]
    return "en" if code == "en" else "ja"


def current_lang() -> str:
    """このリクエストの表示言語。"""
    return _LANG.get()


def set_request_lang(value: object) -> Token:
    """このリクエストの表示言語を設定する（戻り値は reset_request_lang に渡す）。"""
    return _LANG.set(normalize(value))


def reset_request_lang(token: Token) -> None:
    _LANG.reset(token)


def t(text: str, *args: object) -> str:
    """表示文言を引く。英語なら EN の訳（無ければ原文）、日本語なら原文。args は str.format で埋める。"""
    translated = EN.get(text) if _LANG.get() == "en" else None
    result = translated if translated is not None else text
    return result.format(*args) if args else result


def response_language_instruction() -> str:
    """管理アシスタントのシステムプロンプト末尾に足す応答言語の指示（プロンプト本体は英語）。"""
    language = "English" if _LANG.get() == "en" else "Japanese"
    return (
        "\n\n## Response language\n"
        f"The administrator is using the dashboard in {language}. Always answer in {language}, whatever the "
        "language of the instructions and reference material above. Keep config keys, section names, screen "
        "names and file paths exactly as they are."
    )


# LLM に書かせる文章の言語コード → プロンプトで伝える言語名。
LLM_LANGUAGE_NAMES = {"ja": "Japanese", "en": "English"}


def output_language(instance_setting: object, fallback: object = None) -> str:
    """LLM に書かせる文章（下書き・判定の理由・要因分析等）の言語コード（"ja" / "en"）。

    インスタンスの [ui].default_language が ja / en ならそれに合わせる（利用者が読む言語・
    評価でアシスタントが答える言語と揃えるため）。auto なら fallback（依頼した時の
    ダッシュボードの表示言語）、それも無ければ日本語。以前はプロンプトが英語のまま言語を
    指定しておらず、インスタンスの設定に関係なく英語で書かれていた。
    """
    if isinstance(instance_setting, str) and instance_setting.strip().lower() in LLM_LANGUAGE_NAMES:
        return instance_setting.strip().lower()
    return normalize(fallback) if isinstance(fallback, str) and fallback.strip() else "ja"


def output_language_rule(lang: str) -> str:
    """英語で書いたシステムプロンプトの末尾に足す、出力言語の指示。"""
    name = LLM_LANGUAGE_NAMES.get(lang, "Japanese")
    return (
        "\n\n## Output language\n"
        f"Write every piece of natural-language text you output in {name} (prose, explanations, reasons, analyses, "
        "Markdown body text, the user instructions and judging viewpoints of test cases, notes), even though these "
        "instructions and the material are written in English. Do not translate code, commands, file paths, URLs, "
        "config keys, tool names, skill and agent names (ASCII slugs), case IDs, JSON keys, or headings you are told "
        "to keep exactly as shown."
    )


class LanguageMiddleware:
    """X-Locohane-Lang ヘッダーをリクエストの表示言語として contextvar に入れる ASGI ミドルウェア。

    BaseHTTPMiddleware ではなく素の ASGI にするのは、管理アシスタントのストリーミング応答
    （NDJSON）の生成中も同じコンテキストで値を読めるようにするため。
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        header = HEADER.lower().encode("latin-1")
        value = next((v.decode("latin-1") for k, v in scope.get("headers", []) if k == header), "")
        token = set_request_lang(value)
        try:
            await self.app(scope, receive, send)
        finally:
            reset_request_lang(token)


# 英訳（キーは日本語の原文）。画面向けのメッセージを足したら、ここにも英訳を足す（無ければ日本語のまま）。
EN: dict[str, str] = {
    "スキル研究室のインスタンスには研究テーマを置けません。": "Research themes cannot be placed on a skill lab instance.",
    "テーマ {0} の theme.json を読めません（手で直すか、テーマのフォルダを退避してください）。": "Cannot read theme.json of theme {0} (fix it by hand, or move the theme folder aside).",
    "このインスタンスのテーマではありません。": "This theme does not belong to this instance.",
    "スキル研究室 {0} が見つかりません。": "Skill lab {0} not found.",
    "このテーマは終了しています（{0}）。": "This theme has ended ({0}).",
    "ループ・トライアウトの実行中は編集できません。先に停止してください。": "Cannot edit while a loop or tryout is running. Stop it first.",
    "このテーマは終了しています。": "This theme has ended.",
    "ループ・トライアウトの実行中・開始待ちの間は担当のワーカーを変えられません。先に停止してください。": "The assigned worker cannot be changed while a loop or tryout is running or waiting to start. Stop it first.",
    "同じ名前のケース（{0}）が既にあります。別の名前にしてください。": "A case with the same name ({0}) already exists. Use a different name.",
    "ファイルが大きすぎます（上限 {0}MB）。": "The file is too large (limit {0}MB).",
    "フォルダ名とファイル名を指定してください。": "Specify a folder name and a file name.",
    "ループ・トライアウトの実行中は下書きを頼めません。": "Cannot request a draft while a loop or tryout is running.",
    "試すケースを選んでください。": "Choose the cases to try.",
    "mode は loop か tryout にしてください。": "mode must be loop or tryout.",
    "開始するには次を入れてください: {0}": "Fill in the following before starting: {0}",
    "担当のスキル調整ワーカー {0} が見つかりません。「テーマの設定」で選び直してください。": "The assigned skill tuning worker {0} was not found. Choose again with \"Theme settings\".",
    "担当のスキル調整ワーカーを選んでください（「テーマの設定」）。": "Choose the assigned skill tuning worker (\"Theme settings\").",
    "スキル調整ワーカーがありません。先にインスタンス一覧で作成してください。": "There is no skill tuning worker. Create one in the instance list first.",
    "AI への依頼（下書き）が終わるまで待ってから開始してください。": "Wait until the request to the AI (draft) finishes before starting.",
    "テーマの状態が変わったため開始できませんでした。画面を更新してください。": "Could not start because the theme's state changed. Refresh the page.",
    "テーマの状態が変わったため取りやめられませんでした。画面を更新してください。": "Could not cancel because the theme's state changed. Refresh the page.",
    "反復が見つかりません。": "Iteration not found.",
    "タスクが見つかりません。": "Task not found.",
    "インスタンス {0} の設定を読めません: {1}": "Cannot read the settings of instance {0}: {1}",
    "ファイルの内容を読めません。": "Cannot read the file contents.",
    "同じ名前の研究対象が既にあります: {0}": "A research target with the same name already exists: {0}",
    "何をさせたいかを書いてください。": "Describe what it should do.",
    "ドラフトの取り込みにはドラフトのフォルダを指定してください。": "Specify the draft folder to import a draft.",
    "このインスタンスのドラフトではありません。": "This draft does not belong to this instance.",
    "このドラフトは別のテーマ（{0}）に取り込み済みです。そのテーマで続けるか、取りやめてから取り込んでください。": "This draft is already imported into another theme ({0}). Continue in that theme, or cancel it before importing.",
    "正式の {0} が見つかりません。": "Official {0} not found.",
    "不明な追加方法です: {0}": "Unknown way to add: {0}",
    "管理アシスタントは無効です（[admin] assistant_enabled）。": "The admin assistant is disabled ([admin] assistant_enabled).",
    "最後のメッセージは相談内容（role=user）にしてください。": "The last message must be your question (role=user).",
    "{0} は専用のエンドポイントから操作してください。": "Use the dedicated endpoint for {0}.",
    "{0} の値は .env に書けません（末尾が \\ のときは、改行・前後の空白・先頭の引用符や # を含められません）。": "The value of {0} cannot be written to .env (a value ending with \\ cannot contain line breaks, leading or trailing spaces, or start with a quote or #).",
    "環境変数名として不正です: {0!r}": "Invalid environment variable name: {0!r}",
    "{0} はインスタンスの .env では設定できません（管理ツールの重複チェック・稼働判定と食い違うため）。データ保存先は設定画面の [paths] から変更してください。": "{0} cannot be set in an instance's .env (it would conflict with the admin tool's duplicate check and status detection). Change the data location from [paths] on the settings screen.",
    "インスタンス名は半角英数字・アンダースコア・ハイフンのみ、1〜32文字にしてください: {0!r}": "Instance names may contain only letters, digits, underscores and hyphens, 1 to 32 characters: {0!r}",
    "インスタンス名は{0}文字以内にしてください（データ保存先のパスが長くなりすぎるため）: {1!r}": "Instance names must be at most {0} characters (otherwise the data paths become too long): {1!r}",
    "インスタンス {0!r} が見つかりません。": "Instance {0!r} not found.",
    "インスタンスの種類が不正です: {0!r}（{1} のいずれか）": "Invalid instance type: {0!r} (one of {1})",
    "インスタンス {0!r} は既に存在します。": "Instance {0!r} already exists.",
    "複製先のインスタンス専用ディレクトリに既にあります: {0}": "Already present in the target instance's dedicated directory: {0}",
    "既定インスタンス(default)は削除できません。": "The default instance (default) cannot be deleted.",
    "空いているポートが見つかりませんでした。": "No free port was found.",
    "データ保存先がインスタンス {0!r} と重複しています（{1}）。[paths].common_data_dir を分けてください。": "The data location overlaps with instance {0!r} ({1}). Use separate [paths].common_data_dir values.",
    "ポート {0}:{1} は既にインスタンス {2!r} が使用しています。": "Port {0}:{1} is already used by instance {2!r}.",
    "複製元のインスタンス {0!r} が見つかりません。": "Source instance {0!r} not found.",
    "ナレッジの参照（[vector_db] dir が複製元と同じ場所のため、参照も含めて共有しています）": "Knowledge references ([vector_db] dir is the same place as the source instance, so the references are shared as well)",
    "ナレッジの参照 {0}（{1}）": "Knowledge reference {0} ({1})",
    "[{0}] {1}（インスタンスごとの上書きが効かない設定のため）": "[{0}] {1} (it cannot be overridden per instance)",
    "[{0}] {1}（スキル調整ワーカーでは使わない設定のため）": "[{0}] {1} (not used by a skill tuning worker)",
    "[{0}] {1}（Locohane 本体では使わない設定のため）": "[{0}] {1} (not used by a Locohane instance)",
    "[paths] common_data_dir = {0}（${{instance}} を含まない固定パスで、複製元と同じデータフォルダを指すため。config.ini の既定値を使います）": "[paths] common_data_dir = {0} (a fixed path without ${{instance}} points to the same data folder as the source; the config.ini default is used instead)",
    "[paths] common_data_dir = {0}（コピー先の会話履歴・メモリー等の保存先が変わってしまうため。コピー先の値をそのまま使います）": "[paths] common_data_dir = {0} (it would move the target's conversation history, memories and other data; the target keeps its own value)",
    "コピー元と同じ値か、コピーの対象外のキーです（画面を開き直してください）: {0}": "These keys already match the source or cannot be copied (reopen the dialog): {0}",
    "コピー元とコピー先が同じインスタンスです。": "The source and target are the same instance.",
    "表示設定 settings/（スキル調整ワーカーはチャット画面を持たないため）":"Display settings settings/ (a skill tuning worker has no chat screen)",
    "インスタンス {0!r} の設定を読み込めないため、データの保存先を特定できません: {1}": "Cannot read the settings of instance {0!r}, so its data location cannot be determined: {1}",
    "データを削除するには config.ini のパスが必要です。": "The config.ini path is required to delete data.",
    "不明なデータ項目です: {0!r}": "Unknown data item: {0!r}",
    "{0} は削除できません（{1}）: {2}": "{0} cannot be deleted ({1}): {2}",
    "データの削除に失敗しました（インスタンス自体は削除していません）: {0}: {1}": "Failed to delete data (the instance itself was not deleted): {0}: {1}",
    "取り込み元フォルダは絶対パスで指定してください。": "Specify the source folder as an absolute path.",
    "取り込み元フォルダがありません（管理ツールのPCから見えるパスを指定してください）: {0}": "The source folder does not exist (specify a path visible from the admin tool's PC): {0}",
    "取り込み元フォルダを指定してください。": "Specify the source folder.",
    "取り込み元フォルダ {0} は {1} の中にあります（サブフォルダも含めるときは、外側のフォルダだけを指定してください）。": "The source folder {0} is inside {1} (when including subfolders, specify only the outer folder).",
    "スキル研究室のインスタンスにはナレッジを置けません。": "Knowledge cannot be placed on a skill lab instance.",
    "取り込み中のコレクションは削除できません。先に停止してください。": "A collection being ingested cannot be deleted. Stop it first.",
    "このインスタンスの [vector_db] enabled が false です。config.ini タブで有効にしてください。": "[vector_db] enabled is false for this instance. Enable it in the config.ini tab.",
    "このコレクションは取り込み中です。": "This collection is being ingested.",
    "取り込み中ではありません。": "Not ingesting.",
    "ベクターを削除できませんでした: {0}": "Could not delete the vectors: {0}",
    "[{0}].{1} は {2} 以上にしてください。": "[{0}].{1} must be {2} or more.",
    "[{0}].{1} は整数にしてください。": "[{0}].{1} must be an integer.",
    "[{0}].{1} は数値にしてください。": "[{0}].{1} must be a number.",
    "[{0}].{1} は 0 より大きい数にしてください。": "[{0}].{1} must be greater than 0.",
    "[{0}].{1} には ${{common_data_dir}}・${{instance}} を使えません（全インスタンス共通の設定のため）。": "[{0}].{1} cannot use ${{common_data_dir}} or ${{instance}} (it is shared by all instances).",
    "[{0}].{1} の {2} はフォルダではありません。": "{2} in [{0}].{1} is not a folder.",
    "設定を読めません: {0}": "Cannot read the settings: {0}",
    "（「管理者設定」の「回答に使う LLM」で、LLM に接続できるインスタンスを選べます）": " (you can select an instance whose LLM can be reached in \"LLM used for answers\" under \"Admin settings\")",
    "[{0}].{1} は全インスタンス共通の設定のため、インスタンス別には変更できません（「管理者設定」画面で変更してください）。": "[{0}].{1} is shared by all instances and cannot be changed per instance (change it on the \"Admin settings\" screen).",
    "[{0}].{1} の config.ini の既定値の項目は、インスタンス別には消したり変えたりできません（足すことだけができます）: {2}": "The config.ini default entries of [{0}].{1} cannot be removed or changed per instance (you can only add entries): {2}",
    "残す世代数は 1 以上の整数にしてください。": "The number of generations to keep must be an integer of 1 or more.",
    "保存先は絶対パスで指定してください: {0}": "Specify the destination as an absolute path: {0}",
    "自動バックアップを有効にするときは時刻を1つ以上指定してください。": "Specify at least one time when enabling scheduled backup.",
    "保存先が設定されていません。": "No destination is set.",
    "自動バックアップの時刻・曜日が正しくありません: {0}": "The scheduled backup times or days are invalid: {0}",
    "保存先 {0} はバックアップ元 {1} の中にあります。別の場所を指定してください。": "The destination {0} is inside the backup source {1}. Specify another location.",
    "保存先に書き込めません: {0}: {1}": "Cannot write to the destination: {0}: {1}",
    "インスタンス {0} の設定を読めないため、そのデータはバックアップしていません: {1}": "The data of instance {0} was not backed up because its settings cannot be read: {1}",
    "バックアップは実行中です。": "A backup is already running.",
    "保存先を読めません: {0}": "Cannot read the destination: {0}",
    "{0} を読めません（画面で保存し直すか、ファイルを削除してください）: {1}": "Cannot read {0} (save the settings again on the screen, or delete the file): {1}",
    "{0} を読めません（バックアップから復元するか、ファイルを直してください）: {1}": "Cannot read {0} (restore it from a backup, or fix the file): {1}",
    "バックアップは実行中ではありません。": "No backup is running.",
    "[{0}] セクションは全インスタンス共通の設定です。「データバックアップ」画面で変更してください。": "The [{0}] section is shared by all instances. Change it on the \"Data backup\" screen.",
    "削除の処理中です。": "The deletion is in progress.",
    "このコレクションは削除の処理中です。": "This collection is being deleted.",
    "削除は始まっているため止められません。": "The deletion has already started and cannot be stopped.",
    "削除できませんでした: {0}": "Could not delete: {0}",
    "[{0}].{1} は全インスタンス共通の設定のため、インスタンス別には変更できません（config.ini を直接編集してください）。": "[{0}].{1} is shared by all instances and cannot be changed per instance (edit config.ini directly).",
    "{0}: トップレベルはオブジェクトである必要があります。": "{0}: the top level must be an object.",
    "バックアップが見つかりません: {0}": "Backup not found: {0}",
    "[admin] セクションは管理ツールからは変更できません（config.ini を直接編集してください）。": "The [admin] section cannot be changed from the admin tool (edit config.ini directly).",
    "[{0}].{1} は config.ini に存在しないキーです。": "[{0}].{1} is not a key in config.ini.",
    "他のセッション/ブラウザタブで既に保存されています。画面を再読み込みしてから編集し直してください。": "Someone already saved in another session/browser tab. Reload the page and edit again.",
    "設定の検証に失敗しました: {0}": "Settings validation failed: {0}",
    "バックアップの検証に失敗しました: {0}": "Backup validation failed: {0}",
    "config.ini に [{0}].{1} がありません。": "[{0}].{1} is missing from config.ini.",
    "ほかの昇格・差し戻しを処理中です。終わってからやり直してください。": "Another promotion or return is in progress. Try again after it finishes.",
    "昇格できません: {0}": "Cannot promote: {0}",
    "確認が必要です: {0}": "Confirmation required: {0}",
    "差し戻しの理由を書いてください（作成者の skill-creator に表示されます）。": "Write the reason for returning it (shown in the author's skill-creator).",
    "このテーマは既に終了しています（{0}）": "This theme has already ended ({0})",
    "ループ・トライアウトの実行中は差し戻せません（先に停止してください）": "Cannot return it while a loop or tryout is running (stop it first)",
    "差し戻せる取り込み元のドラフトがありません（テーマを終えるには「取りやめ」を使ってください）。": "There is no source draft to return it to (use \"Cancel\" to end the theme).",
    "昇格に失敗したため、置いたファイルを元に戻しました（設定を保存済みのインスタンス: {0}）: {1}": "Promotion failed, so the placed files were restored (instances whose settings were saved: {0}): {1}",
    "ドラフト {0}/{1} へ修正を写せませんでした（ドラフトは元のままです。作成者がファイルを開いていないか確かめてください。差し戻し済み: {2}）: {3}": "Could not copy the fixes to draft {0}/{1} (the draft is unchanged; check that the author does not have the files open. Already returned: {2}): {3}",
    "ログインが必要です。": "Sign-in required.",
    "CSRFヘッダ（X-Locohane-Admin: 1）がありません。": "The CSRF header (X-Locohane-Admin: 1) is missing.",
    "ログイン試行回数が上限を超えました。しばらく待ってから再試行してください。": "Too many sign-in attempts. Wait a while and try again.",
    "ユーザー名またはパスワードが違います。": "Incorrect username or password.",
    "稼働中のインスタンスは削除できません。先に停止してください。": "A running instance cannot be deleted. Stop it first.",
    "{0}では効かない設定のため変更できません: {1}": "These settings have no effect on {0}, so they cannot be changed: {1}",
    "不正なファイル名です。": "Invalid file name.",
    "既に存在するユーザー名です。": "That username already exists.",
    "プロジェクト直下 .env のユーザー（管理者設定）はこの画面から変更・削除できません。": "Users in the project's .env (administrator setting) cannot be changed or deleted here.",
    "ユーザーが見つかりません（継承中の場合は先にユーザーを追加してください）。": "User not found (if users are inherited, add a user first).",
    "ユーザーが見つかりません。": "User not found.",
    "ユーザーが見つかりません: {0}": "Users not found: {0}",
    "削除するユーザーを選択してください。": "Select the users to delete.",
    "不正な種別です: {0}": "Invalid kind: {0}",
    "スレッドが見つかりません。": "Thread not found.",
    "resets の要素は [section, key] の2要素にしてください: {0!r}": "Each element of resets must be a two-element [section, key]: {0!r}",
    "base64のデコードに失敗しました: {0}": "Failed to decode base64: {0}",
    "{0} が見つかりません。": "{0} not found.",
    "{0} は編集できません。": "{0} cannot be edited.",
    "許可されていない拡張子です（{0} のいずれか）: {1!r}": "Extension not allowed (must be one of {0}): {1!r}",
    "ファイルサイズが大きすぎます（上限 {0}MB）。": "The file is too large (limit {0}MB).",
    "{0} は削除できません。": "{0} cannot be deleted.",
    "テーマ ID が不正です: {0!r}": "Invalid theme ID: {0!r}",
    "テーマが見つかりません: {0}": "Theme not found: {0}",
    "テーマ名を入力してください。": "Enter a theme name.",
    "パスに使えない名前が含まれています: {0!r}": "The path contains a name that cannot be used: {0!r}",
    "パスが不正です: {0!r}": "Invalid path: {0!r}",
    "このパスは扱えません: {0}": "This path cannot be handled: {0}",
    "テーマの外を指すパスです: {0}": "The path points outside the theme: {0}",
    "SKILL.md は大文字で SKILL.md と指定してください: {0}": "Write SKILL.md in capitals exactly as SKILL.md: {0}",
    "スキルのフォルダそのものではなく、その中のファイルを指定してください。": "Specify a file inside the skill folder, not the folder itself.",
    "入力ファイルは cases/fixtures/<フォルダ名>/ の中に置いてください。": "Put input files inside cases/fixtures/<folder name>/.",
    "同じ名前のフォルダがあります: {0}": "A folder with the same name exists: {0}",
    "ファイルが見つかりません: {0}": "File not found: {0}",
    "ファイルのアップロードは cases/fixtures/ 配下にだけできます。": "Files can only be uploaded under cases/fixtures/.",
    "{0} は削除できません（中身を空にして保存してください）。": "{0} cannot be deleted (empty its contents and save instead).",
    "研究対象そのものを除くには、研究対象の「外す」を使ってください。": "To remove a research target itself, use \"Remove\" on the research target.",
    "見つかりません: {0}": "Not found: {0}",
    "研究対象の種類が不正です: {0!r}": "Invalid research target type: {0!r}",
    "名前は小文字英数字・ハイフン・アンダースコアのみにしてください: {0!r}": "Names may contain only lowercase letters, digits, hyphens and underscores: {0!r}",
    "研究対象が見つかりません: {0}": "Research target not found: {0}",
    "不明なタスクです: {0}": "Unknown task: {0}",
    "同じ依頼を AI が処理しています。終わってから頼んでください。": "The AI is already working on the same request. Ask again after it finishes.",
    "テキストファイルではありません: {0}": "Not a text file: {0}",
    "スキルが見つかりません: {0}": "Skill not found: {0}",
    "エージェント定義が見つかりません: {0}": "Agent definition not found: {0}",
    "テーマのロックを取得できません（他の処理が使用中）: {0}": "Cannot get the theme lock (in use by another process): {0}",
    "関係する設定・説明を探しています…": "Looking for related settings and docs…",
    "関係する設定・説明を検索できませんでした: {0}": "Could not search related settings and docs: {0}",
    "回答を考えています…": "Thinking about the answer…",
    "LLM（インスタンス {0!r} の [llm] 接続先）から応答を得られませんでした: {1}": "Got no response from the LLM (the [llm] endpoints of instance {0!r}): {1}",
    "LLM の応答が空でした。": "The LLM returned an empty response.",
    "清書する文章がありません。": "There is no text to polish.",
    "ランクは0以上の整数で指定してください。": "Enter the rank as an integer of 0 or more.",
    "環境変数 MEMORY_USER_RANKS が設定されているため、ここで変えたランクは使われません（環境変数を外してください）。": "The environment variable MEMORY_USER_RANKS is set, so ranks changed here are not used (remove the environment variable).",
    'インスタンス {0!r} 自身の共有パス': 'the shared paths of instance {0!r} itself',
    '存在しません': 'Does not exist',
    'ドライブのルート・ホーム・プロジェクト等の上位ディレクトリのため削除できません': 'Cannot be deleted because it is a top-level directory such as a drive root, the home folder or the project',
    'プロジェクト内の data/{0}/ 配下ではないため削除できません': 'Cannot be deleted because it is inside the project but not under data/{0}/',
    'インスタンス {0} の設定を読み込めず、重複を確認できないため削除できません': 'Cannot be deleted because the settings of instance {0} cannot be read, so overlaps cannot be checked',
    '{0} と重複しているため削除できません': 'Cannot be deleted because it overlaps with {0}',
    'インスタンス {0!r} の共有パス': 'the shared paths of instance {0!r}',
    'インスタンス {0!r} の {1}': '{1} of instance {0!r}',
    '自動取り込みを有効にするときは時刻を1つ以上指定してください。': 'Specify at least one time when enabling automatic ingestion.',
    '（不明）': '(unknown)',
    'スレッドDBがありません: {0}（[thread_store] enabled=false、または未使用）': 'There is no thread DB: {0} ([thread_store] enabled=false, or not used yet)',
    'インスタンス {0!r} の設定を読み込めません: {1}': 'Cannot load the settings of instance {0!r}: {1}',
    'GET /slots が HTTP {0} のためスロット使用状況は不明': 'Slot usage is unknown because GET /slots returned HTTP {0}',
    'スキル調整ワーカー': 'a skill tuning worker',
    '本体のインスタンス': 'a main instance',
    'インスタンス {0!r} は既に稼働中です。': 'Instance {0!r} is already running.',
    'インスタンス {0!r} は管理ツール以外のプロセスで起動中のため、ここからは操作できません。先にそちらを終了してください。': 'Instance {0!r} was started by a process other than the admin tool, so it cannot be operated from here. Stop that process first.',
    'インスタンス {0!r} の設定を解決できないため起動できません。config_overrides.json を確認してください。': 'Cannot start instance {0!r} because its settings cannot be resolved. Check config_overrides.json.',
    '① 研究対象（スキルかサブエージェントを1つ以上）': '① Research targets (one or more skills or sub-agents)',
    '② やってほしいことの「目的」': '② The "purpose" of what you want it to do',
    '③ ケース（1件以上）': '③ Cases (one or more)',
    '③ ケースの直し（読めない・条件や使うファイルが足りない・合格できない条件がある: {0}）': '③ Fix the cases (unreadable, missing conditions or files, or conditions that can never pass: {0})',
    'どう答えても合格できない条件があります: {0}': 'There are conditions that no answer can pass: {0}',
    '利用者の指示に空の行があります': 'The user instructions have an empty line',
    '「{0}」は回答に必要なのに、その中の「{1}」は回答に入ってはいけないことになっています': 'The answer must contain "{0}", but "{1}" inside it must not appear in the answer',
    '呼ぶべきツール（{0}）が、すべて呼んではいけないツールにも入っています': 'All the tools that must be called ({0}) are also tools that must not be called',
    '引数を確かめるツール {0} が、呼んではいけないツールにも入っています': 'The tool {0} whose arguments are checked is also a tool that must not be called',
    '{0} の同じ呼び出しが、必要な呼び出しにも、してはいけない呼び出しにも入っています': 'The same call of {0} is both required and forbidden',
    'トライアウトの回数は 1〜1000 の整数にしてください（空欄なら既定の回数）。': 'Make the number of tryout runs an integer from 1 to 1000 (leave it empty for the default).',
    'ループ・トライアウトの実行中・開始待ちの間はトライアウトの回数を変えられません。先に停止してください。': 'The number of tryout runs cannot be changed while a loop or tryout is running or waiting to start. Stop it first.',
    'ループ・トライアウトの実行中・開始待ちの間は上級者向け設定を変えられません。先に停止してください。': 'The advanced settings cannot be changed while a loop or tryout is running or waiting to start. Stop it first.',
    '上級者向け設定の値が正しくありません: {0}': 'Invalid value in the advanced settings: {0}',
    '適用できる提案がありません。画面を更新してください。': 'There is no proposal to apply. Reload the page.',
    'この指摘には、直した指示の案がありません。': 'This finding has no proposed instruction.',
    'ループ・トライアウトの実行中・開始待ちの間は、実行の記録をクリアできません。先に停止してください。': 'The run records cannot be cleared while a loop or tryout is running or waiting to start. Stop it first.',
    '終わったテーマの実行の記録はクリアできません（昇格・差し戻しの根拠のため）。「再開して編集」で再開してからクリアしてください。': 'The run records of an ended theme cannot be cleared (they are the grounds for the promotion or return). Reopen it with "Reopen to edit" first.',
    '1回試行の処理中は、実行の記録をクリアできません。終わってからクリアしてください。': 'The run records cannot be cleared while a single trial is being processed. Clear them after it finishes.',
    'スキル {0} がありません（{1}）': 'There is no skill {0} ({1})',
    'サブエージェント {0} がありません（{1}）': 'There is no sub-agent {0} ({1})',
    'ツール {0} がありません': 'There is no tool {0}',
    '③ ケースの直し（存在しない名前を確かめている: {0}）': '③ Fix the cases (they check names that do not exist: {0})',
    '確認スクリプト {0} がありません（入力ファイルのフォルダ fixtures/ に置いてください）': 'The verify script {0} does not exist (put it in the input file folder fixtures/)',
    '[paths] common_data_dir（データディレクトリ全体）': '[paths] common_data_dir (the whole data directory)',
    '[paths] checkpoint_db（会話状態）': '[paths] checkpoint_db (conversation state)',
    '[thread_store] db（スレッド一覧）': '[thread_store] db (thread list)',
    '[paths] memory_dir（永続メモリー）': '[paths] memory_dir (persistent memory)',
    '[paths] plans_dir（実行計画）': '[paths] plans_dir (execution plans)',
    '[log] dir（アプリログ）': '[log] dir (app logs)',
    '[chat_log] dir（会話ログ）': '[chat_log] dir (conversation logs)',
    '[elements] dir（添付・埋め込み画像）': '[elements] dir (attachments and embedded images)',
    '[path_memory] dir（パスメモリー）': '[path_memory] dir (path memory)',
    '[vector_db] dir（ベクターDB。Qdrant 上のベクターは別途 Qdrant 側で削除）': '[vector_db] dir (vector DB; delete vectors on Qdrant separately on the Qdrant side)',
    '[default_workdir] dir（既定の作業ディレクトリ）': '[default_workdir] dir (default working directory)',
    'スキル調整ワーカーの設定は、LLM の接続先（[llm] main_url・sub_url・routing_strategy）、ループの進め方（[skill_lab_worker]）、ワーカー自身のログ（[log]）だけです。評価・AI 修正・judge・下書きとループの上限（[skill_lab] max_iterations・max_hours）は、研究テーマの対象インスタンスの設定をそのまま使います。': "The settings of a skill tuning worker are only the LLM endpoints ([llm] main_url, sub_url, routing_strategy), how the loop runs ([skill_lab_worker]) and the worker's own logs ([log]). Evaluations, AI fixes, judging, drafting and the loop limits ([skill_lab] max_iterations, max_hours) use the settings of the research theme's target instance as they are.",
    'スキル名': 'Skill name',
    '例: excel-read': 'e.g. excel-read',
    'スクリプトファイル名': 'Script file name',
    '例: read_excel.py': 'e.g. read_excel.py',
    'ツール名': 'Tool name',
    '例: dispatch_agent': 'e.g. dispatch_agent',
    'スキルのスクリプト': 'Skill script',
    '例: http://localhost:8080/v1': 'e.g. http://localhost:8080/v1',
    'llama-server の --alias と同じ名前': 'Same name as --alias of llama-server',
    '使用開始時刻 0〜24（常時使用なら空欄）': 'Start hour 0-24 (empty if always used)',
    '使用終了時刻 0〜24（常時使用なら空欄）': 'End hour 0-24 (empty if always used)',
    '例: http://localhost:12440/v1': 'e.g. http://localhost:12440/v1',
    '埋め込みモデル名（全接続先で同じにする）': 'Embedding model name (the same for all endpoints)',
    '例: explore': 'e.g. explore',
    'スキル全体': 'Whole skill',
    'スクリプト指定': 'Specific script',
    '対象': 'Target',
    'max_calls（-1=無制限）': 'max_calls (-1 = unlimited)',
    'ディレクトリのみ': 'Directory only',
    '例: ./.locohane': 'e.g. ./.locohane',
    '専用Python環境あり': 'With a dedicated Python environment',
    '例: ./.locohane_team': 'e.g. ./.locohane_team',
    '例: ./.locohane_team/.venv/Scripts/python.exe': 'e.g. ./.locohane_team/.venv/Scripts/python.exe',
    '例: E:/shared_output': 'e.g. E:/shared_output',
    'なし': 'none',
    '{0}（スキル研究室: {1}）': '{0} (Skill Lab: {1})',
    '自分自身のインスタンスは参照できません。': 'An instance cannot reference itself.',
    'インスタンス {0} がありません。': 'Instance {0} does not exist.',
    'スキル研究室のインスタンスにはナレッジがありません。': 'Skill Lab instances have no knowledge.',
    'インスタンス {0} の設定を読めません。': 'Cannot read the settings of instance {0}.',
    'インスタンス {0} にコレクション {1} がありません。': 'Collection {1} does not exist in instance {0}.',
    '参照元の [vector_db] enabled が false です': '[vector_db] enabled is false in the source instance',
    '埋め込みモデルが違います（参照元 {0}、このインスタンス {1}）': 'The embedding model differs (source {0}, this instance {1})',
    'document_prefix が違います（参照元 {0}、このインスタンス {1}）': 'document_prefix differs (source {0}, this instance {1})',
    '、': ', ',
    'コピー中のコレクションは削除できません。コピーが終わってから削除してください。': 'A collection being copied cannot be deleted. Delete it after the copy finishes.',
    'このコレクションはコピー中です。コピーが終わってから取り込んでください。': 'This collection is being copied. Ingest it after the copy finishes.',
    'インスタンス {0} には {1} という名前のコレクション（または参照）が既にあります。別の名前を指定してください。': 'Instance {0} already has a collection (or reference) named {1}. Specify another name.',
    'コピー先ではこのベクターを使えないため、ベクターごとはコピーできません（{0}）。定義だけをコピーしてコピー先で取り込んでください。': 'The vectors cannot be used in the destination, so they cannot be copied ({0}). Copy only the definition and ingest it in the destination.',
    'コピー元かコピー先のコレクションが取り込み中です。終わってからコピーしてください。': 'The source or destination collection is being ingested. Copy it after that finishes.',
    '種類が不正です: {0!r}': 'Invalid type: {0!r}',
    '説明を入力してください。': 'Enter a description.',
    '本文を入力してください。': 'Enter the content.',
    '名前は半角英数字・-・_ の64文字以内で指定してください: {0!r}': 'The name must be up to 64 ASCII letters, digits, - and _: {0!r}',
    'メモリーが見つかりません: {0}': 'Memory not found: {0}',
    '同じ名前のメモリーが既にあります: {0}': 'A memory with the same name already exists: {0}',
    '公開範囲が不正です: {0!r}': 'Invalid visibility: {0!r}',
    '変更する種類か公開範囲を指定してください。': 'Specify the type or visibility to change.',
    '変更するメモリーを選択してください。': 'Select the memories to change.',
    '翻訳する説明・本文がありません。': 'There is no description or content to translate.',
    '削除するメモリーを選択してください。': 'Select the memories to delete.',
    'このインスタンスにはドラフトスキルの置き場（[skill_creator] draft_dir）がありません。': 'This instance has no draft skill location ([skill_creator] draft_dir).',
    'ループ・トライアウトの実行中・開始待ちのテーマは削除できません。先に停止してください。': 'A theme whose loop or tryout is running or waiting to start cannot be deleted. Stop it first.',
    'AI への依頼を処理中のテーマは削除できません。終わってから削除してください。': 'A theme with AI requests in progress cannot be deleted. Delete it after they finish.',
    '取り込み元のドラフトから研究室の印を外せませんでした: {0}': 'Could not remove the lab mark from the source draft: {0}',
    'テーマのファイルが使用中のため削除できません（少し待ってからやり直してください）: {0}': 'The theme cannot be deleted because its files are in use (wait a moment and try again): {0}',
    'コピー先にはコピー元と別のインスタンスを指定してください。': 'Specify an instance other than the source as the copy destination.',
    'コピーするメモリーを選択してください。': 'Select the memories to copy.',
    '{0}: コピー元に見つかりません': '{0}: not found in the source',
    '{0}: 個人用のメモリーは同じ所有者へしかコピーできません': '{0}: a private memory can be copied only to the same owner',
    'ドラフトスキルにするメモリーを選択してください。': 'Select the memories to turn into a draft skill.',
    '一度に選べるメモリーは {0} 件までです（{1} 件選択されています）。': 'You can select up to {0} memories at a time ({1} selected).',
    'スキル名が不正です（{0}）: {1!r}': 'Invalid skill name ({0}): {1!r}',
    '正式スキルと同じ名前は使えません: {0}（別の名前を指定してください）': 'The name of an official skill cannot be used: {0} (specify another name)',
    '同じ名前のドラフトスキルが既にあります: {0}/{1}': 'A draft skill with the same name already exists: {0}/{1}',
    '選択したメモリーの本文が長すぎます（{0} 文字。上限 {1} 文字）。選ぶメモリーを減らしてください。': 'The selected memories are too long ({0} characters; the limit is {1}). Select fewer memories.',
    'LLM の応答を SKILL.md として読めませんでした: {0}': 'Could not read the LLM response as a SKILL.md: {0}',
    '（共通）': '(common)',
    '{0} には数値を入れてください。': 'Enter a number for {0}.',
    '{0} には0以上の数値を入れてください。': 'Enter a number of 0 or more for {0}.',
    '料金設定の形式が正しくありません。': 'The cost settings are malformed.',
    '料金形態は {0} のいずれかにしてください。': 'The pricing model must be one of {0}.',
    '月は YYYY-MM の形式で指定してください: {0}': 'Specify the month as YYYY-MM: {0}',
    '{0} の稼働時間が1か月の時間数を超えています。': 'The running hours for {0} exceed the hours in a month.',
    '{0} の「うち埋め込み」が請求額を超えています。': 'The embedding part for {0} exceeds the bill.',
    '{0} を読めません: {1}': 'Cannot read {0}: {1}',
    'instance.json を読めません。': 'Cannot read instance.json.',
    'インスタンス {0!r} の instance.json を読めません: {1}': 'Cannot read instance.json of instance {0!r}: {1}',
    'インスタンス {0} のコレクション {1} は既に参照 {2} として参照しています。': 'Collection {1} of instance {0} is already referenced as {2}.',
    'このテーマは終わっていないため、再開する必要はありません。': 'This theme has not ended, so there is no need to reopen it.',
    '取り込み元のドラフト {0}/{1} は別のテーマ（{2}）に取り込まれているため、再開できません。そのテーマで続けるか、そのテーマを取りやめてから再開してください。': 'Cannot reopen because the source draft {0}/{1} is imported into another theme ({2}). Continue in that theme, or cancel that theme and then reopen.',
    'テーマの状態が変わったため再開できませんでした。画面を更新してください。': "Could not reopen because the theme's state changed. Refresh the screen.",
    '{0}（スキル研究室）': '{0} (Skill Lab)',
    '管理アシスタント（AIに相談）': 'Admin assistant (Ask AI)',
    '{0}（スキル研究室・削除済み）': '{0} (Skill Lab, deleted)',
    'ドラフトの指定が不正です: {0}': 'Invalid draft: {0}',
    'ドラフトが見つかりません: {0}': 'Draft not found: {0}',
    'このドラフトは研究テーマ {0} に取り込まれているため削除できません。先にそのテーマを削除してください。': 'This draft cannot be deleted because it is imported into the research theme {0}. Delete that theme first.',
    'ドラフトを移せませんでした（ファイルを開いていないか確かめてください）: {0}': 'Could not move the draft (check that none of its files are open): {0}',
    '変更する種類・公開範囲・「システムプロンプトに表示」のどれかを指定してください。': 'Specify the type, the visibility or "Show in the system prompt" to change.',
    '参照元にできません: {0}': 'Cannot use as the source: {0}',
    '操作: {0}': 'Operations: {0}',
    '（ツールの呼び出しのみ）': '(tool calls only)',
    '翻訳先の言語が不正です: {0!r}': 'Invalid target language: {0!r}',
    '翻訳する定型文がありません。': 'There are no starter prompts to translate.',
    'LLM の応答を読み取れませんでした。もう一度試してください。': 'Could not read the LLM response. Try again.',
    'AI のアイコンはインスタンスごとに設定してください。': 'Set the AI icon for each instance.',
}
