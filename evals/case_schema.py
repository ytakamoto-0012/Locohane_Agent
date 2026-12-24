"""eval ケース（yaml）の読み込みと検証。

ケース1件 = 1つの会話スレッドに対する期待動作の定義。判定は2種類:
- expect: ツール呼び出しの有無・引数・最終回答文字列に対するルールベース判定
  （run_case.py がその場で pass/fail を出す）。
- judge: 自由記述の判定基準。ClaudeCode が transcript を読んで合否判定する
  （run_case.py 側では判定せず、指示文をそのまま結果 JSON に含めて返す）。
両方を併用してもよいし、どちらか一方だけでもよい（両方無いケースは無効）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Expect:
    """ルールベース判定の期待値。すべて省略可（空リスト/空dictなら該当ルールをスキップ）。

    Attributes:
        tool_called_any: このいずれかのツール名が1回以上呼ばれていれば合格。
        tool_not_called: これらのツール名が1回も呼ばれていなければ合格。
        tool_call_args_contains: {ツール名: {引数キー: 期待値}}。該当ツールの
            いずれかの呼び出しで、指定した引数キーがすべて期待値と一致すれば合格。
        tool_call_args_not_contains: {ツール名: {引数キー: 値}}。該当ツールのどの呼び出しも
            （委譲先のサブエージェントの中の呼び出しも含めて）指定した引数キーがすべてその値に
            一致しなければ合格。「このスキルを読まないこと」等、使ってはいけない場面の確認に使う
            （例: {"read_skill": {"skill_name": "my-skill"}}）。
        response_contains: 最終回答にすべて含まれていれば合格。
        response_not_contains: 最終回答にどれも含まれていなければ合格。
    """

    tool_called_any: list[str] = field(default_factory=list)
    tool_not_called: list[str] = field(default_factory=list)
    tool_call_args_contains: dict[str, dict] = field(default_factory=dict)
    tool_call_args_not_contains: dict[str, dict] = field(default_factory=dict)
    response_contains: list[str] = field(default_factory=list)
    response_not_contains: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class EvalCase:
    """1つの eval ケース。load_case() によってのみ構築される。

    Attributes:
        id: ケースの一意な識別子（yaml の id）。
        target: チューニング対象カテゴリ（例: "system_prompt"）。
            evals/cases/<target>/ のディレクトリ名と一致させる運用。
        turns: 1スレッドの中でユーザーが順に送るメッセージ本文のリスト。
        expect: ルールベース判定の期待値。未指定なら None。
        judge: ClaudeCode が transcript を読んで判定するための自由記述の指示文。
            未指定なら None。
        auto_approve: run_script/execute_python_code/approve_plan の
            承認ダイアログを自動承認するか拒否するか
            （evals/headless_ui.install に渡す）。
        scripted_choice_answers: ask_user_choice（選択肢の質問）が呼ばれるたびに1件ずつ消費し、
            ラベルが一致（無ければ含む）する選択肢を選ぶ回答のリスト。尽きたら・合うものが無ければ先頭を選ぶ
            （以前からの動き）。スキル研究室の AI 修正も、評価中の質問で止まったときにここへ書ける。
        scripted_text_answers: AskUserQuestion が labels 省略（単一質問）で
            呼ばれるたびに1件ずつ消費して返す回答のリスト。
        work_dir: run_script/execute_python_code/view_image が使う作業
            ディレクトリ（_resolve_workdir）をこのケース専用に固定したい
            場合のプロジェクトルート相対パス（例:
            "evals/fixtures/annual_schedule"）。未指定なら config.ini の
            [default_workdir].dir をそのまま使う。
        env: run_case.py がケース実行前に os.environ へ設定する追加の
            環境変数（{"KEY": "value"} の形式）。config.ini の値を
            ${変数名} で参照する設定（expand_config_vars）や
            src/config.py が読む環境変数を、ケースごとに上書きしたい
            場合に使う。未指定なら何も設定しない。
        memory_seed: ケース開始時に使い捨てのメモリーディレクトリへ写すメモリー一式
            （<type>/<name>.md を並べたフォルダ。work_dir と同じくケースのファイルからの
            相対パス、無ければプロジェクトルート相対）。過去の会話で記録したメモリーが
            ある状態から始めるケース用。未指定なら空のメモリーから始める。
        timeout_seconds: run_all.py がこのケースをサブプロセス実行する際の
            タイムアウト秒数。未指定なら run_all.py の既定値
            （CASE_TIMEOUT_SECONDS）を使う。大量ファイルを扱う重量級ケース
            など、既定値では完走できないケース専用の上書き。0 なら制限なし。
        notes: 人間向けの補足メモ（判定には使わない）。
        source_path: 読み込み元の yaml ファイルパス。
        verify_script: 会話の後に作業フォルダを確かめる Python スクリプト（work_dir と同じくケースの
            ファイルからの相対パス、無ければプロジェクトルート相対）。run_case.py が
            `python <script> <作業フォルダ> <情報の JSON>` で実行し、終了コード 0 なら合格。
            作られたファイルの中身を機械的に確かめる（AI の「作成しました」の自己申告を信じない）ために使う。
    """

    id: str
    target: str
    turns: list[str]
    expect: Expect | None
    judge: str | None
    auto_approve: bool
    scripted_text_answers: list[str]
    scripted_choice_answers: list[str]
    work_dir: str | None
    env: dict[str, str]
    timeout_seconds: int | None
    notes: str
    source_path: Path
    memory_seed: str | None = None
    verify_script: str | None = None


def _str_list(raw: dict, key: str, path: Path) -> list[str]:
    """raw[key] を文字列のリストにする。1件だけなら文字列・数値のままの書き方も認める。

    list("合計") は ["合", "計"] になり、1文字ずつの緩い判定で合格していた。数値の項目は
    文字列にしないと、回答との照合（`in`）が型エラーで止まる。
    """
    value = raw.get(key)
    if value is None or value == "":
        return []
    items = value if isinstance(value, list) else [value]
    if any(item is None or isinstance(item, (dict, list)) for item in items):
        raise ValueError(f"{path}: {key} は文字列のリストである必要があります")
    return [str(item) for item in items]


def _args_by_tool(raw: dict, key: str, path: Path) -> dict[str, dict]:
    """raw[key] を {ツール名: {引数キー: 値}} として検証して返す。"""
    value = raw.get(key) or {}
    if not isinstance(value, dict) or any(not isinstance(args, dict) for args in value.values()):
        raise ValueError(f"{path}: {key} は {{ツール名: {{引数: 値}}}} の形である必要があります")
    return dict(value)


def load_case(path: Path) -> EvalCase:
    """yaml ファイルを読み込み、検証した上で EvalCase を返す。

    Args:
        path: eval ケースの yaml ファイルパス。

    Returns:
        検証済みの EvalCase。

    Raises:
        ValueError: yaml がオブジェクトでない、id/target/turns が無い、
            expect と judge のどちらも無い、のいずれか。
        FileNotFoundError: path が存在しない場合。
    """
    return parse_case(path.read_text(encoding="utf-8"), path)


def parse_case(text: str, path: Path) -> EvalCase:
    """yaml の文字列を検証して EvalCase を返す（path はエラー文言と source_path に使うだけで、読まない）。

    保存前の内容を検証する（admin/skill_lab/themes.py の validate_case_yaml）ために、一時ファイルを
    書かずに使えるよう load_case から分けた。

    Raises:
        ValueError: load_case と同じ。
    """
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ValueError(f"{path}: YAML として読めません: {e}") from e
    if not isinstance(data, dict):
        raise ValueError(f"{path}: yaml のトップレベルがオブジェクトではありません")

    case_id = data.get("id")
    if not case_id or not isinstance(case_id, str):
        raise ValueError(f"{path}: id（文字列）が必須です")

    target = data.get("target")
    if not target or not isinstance(target, str):
        raise ValueError(f"{path}: target（文字列）が必須です")

    turns = data.get("turns")
    if not turns or not isinstance(turns, list):
        raise ValueError(f"{path}: turns は1件以上の文字列リストが必須です")

    expect_raw = data.get("expect")
    expect: Expect | None = None
    if expect_raw:
        if not isinstance(expect_raw, dict):
            raise ValueError(f"{path}: expect はオブジェクトである必要があります")
        expect = Expect(
            tool_called_any=_str_list(expect_raw, "tool_called_any", path),
            tool_not_called=_str_list(expect_raw, "tool_not_called", path),
            tool_call_args_contains=_args_by_tool(expect_raw, "tool_call_args_contains", path),
            tool_call_args_not_contains=_args_by_tool(expect_raw, "tool_call_args_not_contains", path),
            response_contains=_str_list(expect_raw, "response_contains", path),
            response_not_contains=_str_list(expect_raw, "response_not_contains", path),
        )

    judge = data.get("judge")
    if judge is not None and not isinstance(judge, str):
        raise ValueError(f"{path}: judge は文字列である必要があります")

    verify_script = data.get("verify_script")
    if verify_script is not None and not isinstance(verify_script, str):
        raise ValueError(f"{path}: verify_script はパスの文字列である必要があります")

    if expect is None and not judge and not verify_script:
        raise ValueError(f"{path}: expect・judge・verify_script のどれも無いケースは無効です")

    env_raw = data.get("env")
    if env_raw is not None and not isinstance(env_raw, dict):
        raise ValueError(f"{path}: env はオブジェクトである必要があります")
    env = {str(k): str(v) for k, v in (env_raw or {}).items()}

    return EvalCase(
        id=case_id,
        target=target,
        turns=[str(t) for t in turns],
        expect=expect,
        judge=judge,
        auto_approve=bool(data.get("auto_approve", True)),
        scripted_text_answers=_str_list(data, "scripted_text_answers", path),
        scripted_choice_answers=_str_list(data, "scripted_choice_answers", path),
        work_dir=str(data["work_dir"]) if data.get("work_dir") else None,
        env=env,
        timeout_seconds=int(data["timeout_seconds"]) if data.get("timeout_seconds") not in (None, "") else None,
        notes=str(data.get("notes", "")),
        source_path=path,
        memory_seed=str(data["memory_seed"]) if data.get("memory_seed") else None,
        verify_script=verify_script or None,
    )
