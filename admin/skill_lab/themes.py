"""研究テーマの置き場・ファイル操作・状態の管理。

テーマは対象インスタンス自身のデータフォルダ（`<common_data_dir>/skill_lab/themes/<テーマID>/`）に
置く。組織別・役割別のインスタンスごとに置き場そのものが分かれるため、テーマが混ざらない。

    theme.json          名前・状態・担当の研究室・資産の入手元・反復の記録・タスク
    spec.md             仕様（Purpose・When to use・Expected output・Must not do の見出しで書く）
    config_patch.json   評価と昇格で足す設定（evals/config_patch.py）
    assets/skills/<名前>/      開発中のスキル
    assets/agents/<名前>.md    開発中のサブエージェント
    cases/*.yaml               ケース（複数の資産にまたがってよい）
    cases/fixtures/<名前>/     ケースの入力ファイル（ケースの work_dir: fixtures/<名前>）
    baseline/                  取り込み・複製した時点の資産（レビューの差分の基準）
    runs/<n>/                  評価・AI 修正・AI judge の記録

管理ツール（HTTP リクエストごとのスレッド）とワーカー（別プロセス）が同じ theme.json を
書き換えるため、読み・変更・書き込みはテーマごとのロックファイルで排他し、書き込みは
一時ファイルからの置き換えで行う（update()）。
"""

from __future__ import annotations

import codecs
import contextlib
import hashlib
import json
import msvcrt
import os
import re
import secrets
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator

import yaml

from evals.case_schema import load_case
from evals.skill_tree import FIXTURES_DIRNAME, cases_sha256, copy_ignore_for, file_sha256, tree_sha256
from admin.i18n import t as _t

THEME_FILENAME = "theme.json"
SPEC_FILENAME = "spec.md"
CONFIG_PATCH_FILENAME = "config_patch.json"
ASSETS_DIRNAME = "assets"
CASES_DIRNAME = "cases"
BASELINE_DIRNAME = "baseline"
RUNS_DIRNAME = "runs"
_LOCK_FILENAME = "theme.lock"

ASSET_TYPES = ("skills", "agents")

# テーマの状態。
STATUS_DRAFT = "draft"  # 人が準備中（ループは動いていない）
STATUS_QUEUED = "queued"  # ループ（またはトライアウト）の開始待ち
STATUS_RUNNING = "running"
STATUS_REVIEW = "review"  # トライアウトに全回合格し、人の確認待ち
STATUS_EXHAUSTED = "exhausted"  # 反復回数・時間の上限に達した
STATUS_STALLED = "stalled"  # AI 修正が、この回のループで評価して不合格だった内容に戻した（同じ直しの繰り返し・行ったり来たり）
STATUS_BLOCKED = "blocked"  # AI 修正が研究対象の外の原因（ケース・仕様・環境）を指摘して止めた。人が見直す
STATUS_ERROR = "error"
STATUS_STOPPED = "stopped"  # 人が止めた
STATUS_PROMOTED = "promoted"
STATUS_RETURNED = "returned"  # 取り込み元のドラフトへ差し戻した
STATUS_CANCELLED = "cancelled"
ACTIVE_STATUSES = frozenset({STATUS_QUEUED, STATUS_RUNNING})
CLOSED_STATUSES = frozenset({STATUS_PROMOTED, STATUS_RETURNED, STATUS_CANCELLED})

# スキル・エージェント名の規則（src/skills.py・src/agent_types.py の _validate と同じ）。
NAME_RE = re.compile(r"^[a-z0-9]+([_-][a-z0-9]+)*$")
_CASE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_THEME_ID_RE = re.compile(r"^[0-9]{14}_[0-9a-f]{4}$")
_FIXTURE_PART_RE = re.compile(r"^[^\\/:*?\"<>|]+$")
# Windows の予約デバイス名（拡張子付きでもデバイスを指す）。
_RESERVED_NAME_RE = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?$", re.IGNORECASE)


class ThemeError(Exception):
    """研究テーマの操作失敗（不正な名前・パス・状態等）。"""


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# 置き場
# ---------------------------------------------------------------------------


def themes_root(common_data_dir: Path) -> Path:
    """インスタンスの研究テーマ置き場（`<common_data_dir>/skill_lab/themes`）。"""
    return common_data_dir / "skill_lab" / "themes"


def theme_dir(root: Path, theme_id: str) -> Path:
    """テーマ ID からフォルダを求める（ID の形式を確かめ、置き場の外を指させない）。"""
    if not _THEME_ID_RE.match(theme_id or ""):
        raise ThemeError(_t("テーマ ID が不正です: {0!r}", theme_id))
    path = root / theme_id
    if not (path / THEME_FILENAME).is_file():
        raise ThemeError(_t("テーマが見つかりません: {0}", theme_id))
    return path


def list_theme_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and _THEME_ID_RE.match(p.name) and (p / THEME_FILENAME).is_file())


# 削除中のテーマの一時的な名前の接頭辞（テーマ ID の形式に合わないため、一覧・ワーカーからは見えない）。
_DELETING_PREFIX = "_deleting_"
# テーマの削除（別名へ変える→後始末→消す）を1件ずつにする。並行して削除が走ると、片方が残骸の掃除で
# もう片方の作業中の別名フォルダを消し、後始末も元に戻すこともできなくなるため（API はスレッドプールで動く）。
DELETE_LOCK = threading.Lock()


def stage_theme_for_delete(directory: Path) -> Path:
    """削除のため、テーマのフォルダを一覧に出ない別名へ変え、その新しいパスを返す。DELETE_LOCK を持って呼ぶこと。

    ワーカー等がテーマのファイルを開いている間は Windows では名前を変えられず ThemeError になる
    （消しかけで中身が半分残ることを防ぐ）。取り込み元のドラフトの印を外す等の後始末は、
    この後（名前を変えられた＝削除できると分かってから）行い、失敗したら restore_staged_theme で戻す。
    前回までに消し損ねた別名フォルダ（残骸）はここで片付ける（DELETE_LOCK の下なので作業中のものは無い）。
    """
    for leftover in directory.parent.glob(f"{_DELETING_PREFIX}*"):
        shutil.rmtree(leftover, ignore_errors=True)
    staging = directory.parent / f"{_DELETING_PREFIX}{directory.name}_{secrets.token_hex(2)}"
    try:
        directory.rename(staging)
    except OSError as exc:
        raise ThemeError(_t("テーマのファイルが使用中のため削除できません（少し待ってからやり直してください）: {0}", exc)) from exc
    return staging


def restore_staged_theme(staging: Path, directory: Path) -> None:
    """stage_theme_for_delete で別名にしたフォルダを元の名前へ戻す。"""
    staging.rename(directory)


def remove_staged_theme(staging: Path) -> None:
    """別名にしたテーマのフォルダを消す。失敗しても一覧には出ない（次の削除で片付ける）。"""
    shutil.rmtree(staging, ignore_errors=True)


# ---------------------------------------------------------------------------
# theme.json の排他つき読み書き
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _locked(directory: Path) -> Iterator[None]:
    lock_path = directory / _LOCK_FILENAME
    if not lock_path.exists():
        lock_path.write_bytes(b"0")
    with open(lock_path, "r+b") as f:
        deadline = time.monotonic() + 30
        while True:
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise ThemeError(_t("テーマのロックを取得できません（他の処理が使用中）: {0}", directory.name)) from None
                time.sleep(0.05)
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(text, encoding="utf-8")
    # Windows では、他のプロセス（画面のポーリング等）が読んでいる間は置き換えられない
    # （PermissionError）。読み取りは一瞬なので、少し待って置き換え直す。
    for attempt in range(40):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 39:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.05)


def read(directory: Path) -> dict:
    path = directory / THEME_FILENAME
    # 置き換えの瞬間に読むと、Windows では開けない（PermissionError）ことがあるため少し待って読み直す。
    for attempt in range(40):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (PermissionError, json.JSONDecodeError):
            if attempt == 39:
                raise
            time.sleep(0.05)
    raise AssertionError("unreachable")


def read_or_none(directory: Path) -> dict | None:
    """一覧用の read()。theme.json が壊れていれば None（1件のために一覧全体を止めない）。"""
    try:
        return read(directory)
    except (OSError, ValueError):
        return None


def update(directory: Path, fn: Callable[[dict], object]) -> dict:
    """theme.json を排他して読み、fn(data) で書き換えて保存する（fn の戻り値は捨てる）。"""
    with _locked(directory):
        data = read(directory)
        fn(data)
        data["updated_at"] = now_iso()
        _atomic_write_text(directory / THEME_FILENAME, json.dumps(data, ensure_ascii=False, indent=2))
        return data


def add_history(data: dict, actor: str, action: str, detail: str = "") -> None:
    data.setdefault("history", []).append({"at": now_iso(), "actor": actor, "action": action, "detail": detail})


# ---------------------------------------------------------------------------
# 作成
# ---------------------------------------------------------------------------


def create_theme(root: Path, *, instance: str, title: str, lab: str | None, actor: str) -> Path:
    title = (title or "").strip()
    if not title:
        raise ThemeError(_t("テーマ名を入力してください。"))
    root.mkdir(parents=True, exist_ok=True)
    theme_id = f"{datetime.now():%Y%m%d%H%M%S}_{secrets.token_hex(2)}"
    directory = root / theme_id
    directory.mkdir()
    for sub in (f"{ASSETS_DIRNAME}/skills", f"{ASSETS_DIRNAME}/agents", f"{CASES_DIRNAME}/{FIXTURES_DIRNAME}", RUNS_DIRNAME):
        (directory / sub).mkdir(parents=True)
    (directory / SPEC_FILENAME).write_text(
        f"# {title}\n\n" + "\n".join(f"## {heading}\n" for heading in SPEC_HEADINGS),
        encoding="utf-8",
    )
    (directory / CONFIG_PATCH_FILENAME).write_text("{}\n", encoding="utf-8")
    data = {
        "id": theme_id,
        "title": title,
        "instance": instance,
        "lab": lab,
        "status": STATUS_DRAFT,
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "created_by": actor,
        "sources": {"skills": {}, "agents": {}},
        "iterations": [],
        "tryout": None,
        "loop": None,
        "tasks": [],
        "history": [],
    }
    add_history(data, actor, "create", title)
    _atomic_write_text(directory / THEME_FILENAME, json.dumps(data, ensure_ascii=False, indent=2))
    return directory


# ---------------------------------------------------------------------------
# パスの制限（テーマ内の決まった場所だけを読み書きさせる）
# ---------------------------------------------------------------------------


def _check_part(part: str) -> None:
    if part in ("", ".", "..") or not _FIXTURE_PART_RE.match(part) or part.endswith((".", " ")) or _RESERVED_NAME_RE.match(part):
        raise ThemeError(_t("パスに使えない名前が含まれています: {0!r}", part))


def resolve_path(directory: Path, rel: str, *, for_write: bool = False) -> Path:
    """テーマ内の相対パスを検証して絶対パスにする。

    読み書きできるのは spec.md・config_patch.json・assets/skills/<名前>/...・
    assets/agents/<名前>.md・cases/<ID>.yaml・cases/fixtures/... だけ。
    theme.json・baseline/・runs/ は API からは書き換えさせない（読み取りは別の関数で行う）。
    """
    rel = (rel or "").replace("\\", "/").strip().strip("/")
    if not rel or rel.startswith("/") or ":" in rel:
        raise ThemeError(_t("パスが不正です: {0!r}", rel))
    parts = rel.split("/")
    for part in parts:
        _check_part(part)
    ok = False
    if parts in (["spec.md"], ["config_patch.json"]):
        ok = True
    elif parts[0] == ASSETS_DIRNAME and len(parts) >= 3 and parts[1] == "skills":
        if len(parts) == 4 and parts[3].casefold() == "skill.md" and parts[3] != "SKILL.md":
            # Windows は大文字小文字を区別しないため、skill.md は SKILL.md そのものを指す。名前の比べ方
            # （検証・削除禁止）は区別するので、そのまま通すと SKILL.md の検証と削除禁止をすり抜けた。
            raise ThemeError(_t("SKILL.md は大文字で SKILL.md と指定してください: {0}", rel))
        ok = bool(NAME_RE.match(parts[2])) and "__pycache__" not in parts
    elif parts[0] == ASSETS_DIRNAME and len(parts) == 3 and parts[1] == "agents":
        ok = parts[2].endswith(".md") and bool(NAME_RE.match(parts[2][:-3]))
    elif parts[0] == CASES_DIRNAME and len(parts) == 2:
        ok = parts[1].endswith(".yaml") and bool(_CASE_ID_RE.match(parts[1][:-5]))
    elif parts[0] == CASES_DIRNAME and len(parts) >= 3 and parts[1] == FIXTURES_DIRNAME:
        ok = True
    if not ok:
        raise ThemeError(_t("このパスは扱えません: {0}", rel))
    path = (directory / Path(*parts)).resolve()
    if not path.is_relative_to(directory.resolve()):
        raise ThemeError(_t("テーマの外を指すパスです: {0}", rel))
    if for_write and parts[0] == ASSETS_DIRNAME and parts[1] == "skills" and len(parts) == 3:
        raise ThemeError(_t("スキルのフォルダそのものではなく、その中のファイルを指定してください。"))
    if for_write and parts[0] == CASES_DIRNAME and len(parts) == 3:
        # 入力ファイルはフォルダ（ケースの work_dir: fixtures/<フォルダ>）の中に置く。
        raise ThemeError(_t("入力ファイルは cases/fixtures/<フォルダ名>/ の中に置いてください。"))
    if for_write and path.is_dir():
        raise ThemeError(_t("同じ名前のフォルダがあります: {0}", rel))
    return path


# ---------------------------------------------------------------------------
# ファイル一覧・読み書き
# ---------------------------------------------------------------------------


def list_files(directory: Path) -> list[dict]:
    """編集できるファイルの一覧（相対パス・サイズ・テキストかどうか）。"""
    result = []
    candidates = [directory / SPEC_FILENAME, directory / CONFIG_PATCH_FILENAME]
    for sub in (f"{ASSETS_DIRNAME}/skills", f"{ASSETS_DIRNAME}/agents", CASES_DIRNAME):
        base = directory / sub
        if base.is_dir():
            candidates += sorted(p for p in base.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    for path in candidates:
        if not path.is_file():
            continue
        rel = path.relative_to(directory).as_posix()
        result.append({"path": rel, "size": path.stat().st_size, "text": _is_text(path)})
    return result


def _is_text(path: Path) -> bool:
    """先頭 4096 バイトが UTF-8 として読めるか。

    読んだ範囲の終わりが日本語などの文字の途中になっても、バイナリ扱いにしない。
    """
    with path.open("rb") as f:
        head = f.read(4097)
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head[:4096], final=len(head) <= 4096)
    except UnicodeDecodeError:
        return False
    return True


def read_text(directory: Path, rel: str) -> str:
    path = resolve_path(directory, rel)
    if not path.is_file():
        raise ThemeError(_t("ファイルが見つかりません: {0}", rel))
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise ThemeError(_t("テキストファイルではありません: {0}", rel)) from e


def write_text(directory: Path, rel: str, content: str, *, actor: str) -> None:
    """ファイルを書き、内容が変わったことを記録する（トライアウトの結果は無効になる）。"""
    path = resolve_path(directory, rel, for_write=True)
    validate_content(rel, content)
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(path, content)
    mark_changed(directory, actor, f"edit: {rel}")


def write_bytes(directory: Path, rel: str, content: bytes, *, actor: str) -> None:
    path = resolve_path(directory, rel, for_write=True)
    if not rel.replace("\\", "/").startswith(f"{CASES_DIRNAME}/{FIXTURES_DIRNAME}/"):
        raise ThemeError(_t("ファイルのアップロードは cases/fixtures/ 配下にだけできます。"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    mark_changed(directory, actor, f"input file: {rel}")


def delete_path(directory: Path, rel: str, *, actor: str) -> None:
    path = resolve_path(directory, rel)
    parts = rel.replace("\\", "/").strip().strip("/").split("/")
    if parts in (["spec.md"], ["config_patch.json"]):
        raise ThemeError(_t("{0} は削除できません（中身を空にして保存してください）。", rel))
    if parts[0] == ASSETS_DIRNAME and (parts[1] == "agents" or len(parts) == 3 or parts[3:] == ["SKILL.md"]):
        # 研究対象の本体だけを消すと、入手元の記録（取り込んだドラフト等）と食い違う。
        raise ThemeError(_t("研究対象そのものを除くには、研究対象の「外す」を使ってください。"))
    if not path.exists():
        raise ThemeError(_t("見つかりません: {0}", rel))
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()
    mark_changed(directory, actor, f"delete: {rel}")


def mark_changed(directory: Path, actor: str, detail: str) -> None:
    """資産・ケース・設定パッチが変わったら、それまでのトライアウトは根拠にならない（0回から）。"""

    def _apply(data: dict) -> None:
        if data.get("tryout"):
            data["tryout"] = None
        if data.get("status") == STATUS_REVIEW:
            data["status"] = STATUS_DRAFT
        add_history(data, actor, "change", detail)

    update(directory, _apply)


def validate_content(rel: str, content: str) -> None:
    """書き込む内容の形式を確かめる（SKILL.md・エージェント定義・ケース・設定パッチ・スクリプト）。

    壊れたものを保存すると評価が全件エラーになり、AI 修正の手がかりにもならないため、
    保存の時点で止める。
    """
    from evals.config_patch import ConfigPatchError, validate_patch

    parts = rel.replace("\\", "/").strip().strip("/").split("/")
    if parts[0] == ASSETS_DIRNAME and parts[1] == "skills" and parts[-1] == "SKILL.md" and len(parts) == 4:
        error = validate_skill_md(content, parts[2])
    elif parts[0] == ASSETS_DIRNAME and parts[1] == "agents":
        error = validate_agent_md(content, parts[2][:-3])
    elif parts[0] == CASES_DIRNAME and len(parts) == 2:
        error = validate_case_yaml(content, parts[1][:-5])
    elif parts == ["config_patch.json"]:
        try:
            validate_patch(json.loads(content or "{}"))
            error = None
        except (json.JSONDecodeError, ConfigPatchError) as e:
            error = f"config_patch.json: {e}"
    elif parts[0] == ASSETS_DIRNAME and parts[-1].endswith(".py"):
        # 入力ファイル（cases/fixtures/）の .py は「直させる題材」として壊れていてもよいため確かめない。
        error = validate_python(content, rel)
    else:
        error = None
    if error:
        raise ThemeError(error)


def validate_skill_md(content: str, dir_name: str) -> str | None:
    from src.skills import _parse_frontmatter, _validate

    fm = _parse_frontmatter(content)
    if fm is None:
        return "SKILL.md has no frontmatter (name and description enclosed in ---) at the top."
    error = _validate(fm.get("name"), fm.get("description"), dir_name)
    return f"SKILL.md: {error}" if error else None


def validate_agent_md(content: str, file_stem: str, known_tools: list[str] | None = None) -> str | None:
    from src.agent_types import _parse_frontmatter, _parse_tools_field, _validate

    parsed = _parse_frontmatter(content)  # (frontmatter, 本文) か None
    if parsed is None:
        return "The agent definition has no frontmatter (name, description and tools enclosed in ---) at the top."
    fm = parsed[0]
    error = _validate(fm.get("name"), fm.get("description"), file_stem)
    if error:
        return f"Agent definition: {error}"
    if known_tools is not None:
        tools = _parse_tools_field(fm.get("tools")) or []
        unknown = [t for t in tools if t not in known_tools]
        if unknown:
            return f"Agent definition: tools has tool names that do not exist: {unknown}"
    return None


def validate_case_yaml(content: str, case_id: str) -> str | None:
    from evals.case_schema import parse_case

    try:
        data = yaml.safe_load(content)
    except yaml.YAMLError as e:
        return f"Case {case_id}: cannot read it as YAML: {e}"
    if isinstance(data, dict) and data.get("id") is not None and not isinstance(data.get("id"), str):
        return f"Case {case_id}: make id a string (quote an id made only of digits, like '{case_id}')."
    if isinstance(data, dict) and data.get("id") not in (None, case_id):
        return f"Case {case_id}: make id ({data.get('id')}) the same as the file name."
    path = Path(f"{case_id}.yaml")
    try:
        case = parse_case(content, path)
    except (ValueError, TypeError) as e:
        return f"Case {case_id}: {str(e).replace(str(path), path.name)}"
    if not case_has_condition(case):
        # expect の項目がすべて空で judge も無いケースは何をしても合格になり、AI 修正の抜け道にもなる。
        return f"Case {case_id}: add at least one way to decide passing (a condition in expect, or judge)."
    return None


def impossible_conditions(case) -> list[str]:
    """どう答えても満たせない（互いに矛盾する）確認の条件の説明。

    採点の基準が満たせないケースは、研究対象をいくら直しても合格せず、反復の上限まで回り続けた
    （2026-11-13 ユーザー報告）。実行しなくても分かる矛盾は、開始前に知らせる。
    実行しないと分からないもの（指示にスキルを使う理由が無い等）は AI 修正が blockers で報告する。
    """
    problems = []
    if any(not str(t).strip() for t in case.turns):
        problems.append(_t("利用者の指示に空の行があります"))
    e = case.expect
    if e is None:
        return problems
    for required in e.response_contains:
        for forbidden in e.response_not_contains:
            if forbidden and forbidden in required:
                problems.append(_t("「{0}」は回答に必要なのに、その中の「{1}」は回答に入ってはいけないことになっています", required, forbidden))
    if e.tool_called_any and all(t in e.tool_not_called for t in e.tool_called_any):
        problems.append(_t("呼ぶべきツール（{0}）が、すべて呼んではいけないツールにも入っています", ", ".join(e.tool_called_any)))
    for tool in e.tool_call_args_contains:
        if tool in e.tool_not_called:
            problems.append(_t("引数を確かめるツール {0} が、呼んではいけないツールにも入っています", tool))
    for tool, args in e.tool_call_args_not_contains.items():
        want = e.tool_call_args_contains.get(tool)
        if isinstance(want, dict) and isinstance(args, dict) and all(want.get(k) == v for k, v in args.items()):
            problems.append(_t("{0} の同じ呼び出しが、必要な呼び出しにも、してはいけない呼び出しにも入っています", tool))
    return problems


def case_reference_problems(directory: Path, *, skills: set[str], agents: set[str], tools: set[str] | None) -> dict[str, list[str]]:
    """ケースが確かめるスキル名・サブエージェント名・ツール名のうち、存在しないもの（ケース ID → 説明）。

    綴り違い（hello_world と hellow_world）や、作り直し・改名で古くなった名前を期待するケースは、
    研究対象をいくら直しても合格しない（2026-11-13 ユーザー報告。evals/tuning_log.md の iter56 にも、
    今の作りでは呼ばれないツールを期待したままのケースがあった）。tools が None なら（ツール名の一覧を
    まだ求められていない）ツール名は確かめない。MCP の動的ツール（mcp__…）も確かめない。
    """
    problems: dict[str, list[str]] = {}
    for path in sorted((directory / CASES_DIRNAME).glob("*.yaml")):
        try:
            case = load_case(path)
        except Exception:  # noqa: BLE001 - 読めないケースは list_cases が理由を出す
            continue
        e = case.expect
        if e is None:
            continue
        found: list[str] = []
        for key, args in (("tool_call_args_contains", e.tool_call_args_contains), ("tool_call_args_not_contains", e.tool_call_args_not_contains)):
            skill = (args.get("read_skill") or {}).get("skill_name") if isinstance(args.get("read_skill"), dict) else None
            if skill and skill not in skills:
                found.append(_t("スキル {0} がありません（{1}）", skill, key))
            agent = (args.get("dispatch_agent") or {}).get("agent_type") if isinstance(args.get("dispatch_agent"), dict) else None
            if agent and agent not in agents:
                found.append(_t("サブエージェント {0} がありません（{1}）", agent, key))
        if tools is not None:
            named = [*e.tool_called_any, *e.tool_not_called, *e.tool_call_args_contains, *e.tool_call_args_not_contains]
            unknown = sorted({t for t in named if t not in tools and not t.startswith("mcp__")})
            if unknown:
                found.append(_t("ツール {0} がありません", ", ".join(unknown)))
        if found:
            problems[case.id] = found
    return problems


def case_has_condition(case) -> bool:
    """ケースに合否を決める条件が1つ以上あるか（evals.case_schema.EvalCase）。"""
    if (case.judge and case.judge.strip()) or getattr(case, "verify_script", None):
        return True
    e = case.expect
    if e is None:
        return False
    return bool(
        e.tool_called_any
        or e.tool_not_called
        or e.tool_call_args_contains
        or e.tool_call_args_not_contains
        or e.response_contains
        or e.response_not_contains
    )


def validate_python(content: str, rel: str) -> str | None:
    import ast

    try:
        ast.parse(content)
    except SyntaxError as e:
        return f"{rel}: Python syntax error (line {e.lineno}): {e.msg}"
    return None


# ---------------------------------------------------------------------------
# 資産
# ---------------------------------------------------------------------------


def asset_path(directory: Path, asset_type: str, name: str) -> Path:
    if asset_type not in ASSET_TYPES:
        raise ThemeError(_t("研究対象の種類が不正です: {0!r}", asset_type))
    if not NAME_RE.match(name or "") or len(name) > 64:
        raise ThemeError(_t("名前は小文字英数字・ハイフン・アンダースコアのみにしてください: {0!r}", name))
    base = directory / ASSETS_DIRNAME / asset_type
    return base / name if asset_type == "skills" else base / f"{name}.md"


def list_assets(directory: Path) -> dict[str, list[str]]:
    return assets_in(directory / ASSETS_DIRNAME)


def assets_in(base: Path) -> dict[str, list[str]]:
    """base（テーマの assets/ か、改良前の版の baseline/assets/）にあるスキル・エージェントの名前。"""
    skills = sorted(p.name for p in (base / "skills").iterdir() if (p / "SKILL.md").is_file()) if (base / "skills").is_dir() else []
    agents = sorted(p.stem for p in (base / "agents").glob("*.md")) if (base / "agents").is_dir() else []
    return {"skills": skills, "agents": agents}


def add_asset_copy(directory: Path, asset_type: str, name: str, origin: Path, *, source: dict, actor: str) -> None:
    """既存のスキル（フォルダ）・エージェント（.md）を複製して資産にする（baseline にも写す）。"""
    target = asset_path(directory, asset_type, name)
    if target.exists():
        raise ThemeError(_t("同じ名前の研究対象が既にあります: {0}", name))
    baseline = directory / BASELINE_DIRNAME / ASSETS_DIRNAME / asset_type / target.name
    if asset_type == "skills":
        if not (origin / "SKILL.md").is_file():
            raise ThemeError(_t("スキルが見つかりません: {0}", origin))
        shutil.copytree(origin, target, ignore=copy_ignore_for(origin))
        baseline.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(target, baseline, dirs_exist_ok=True)
        source = {**source, "origin_sha256": tree_sha256(origin)}
    else:
        if not origin.is_file():
            raise ThemeError(_t("エージェント定義が見つかりません: {0}", origin))
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(origin, target)
        baseline.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, baseline)
        source = {**source, "origin_sha256": file_sha256(origin)}

    def _apply(data: dict) -> None:
        data["sources"][asset_type][name] = source
        data["tryout"] = None
        add_history(data, actor, "add_asset", f"{asset_type}/{name}（{source.get('kind')}）")

    update(directory, _apply)


def add_asset_new(directory: Path, asset_type: str, name: str, content: str, *, actor: str, description: str = "") -> None:
    """新しいスキル（SKILL.md だけ）・エージェント（.md）を作る。"""
    target = asset_path(directory, asset_type, name)
    if target.exists():
        raise ThemeError(_t("同じ名前の研究対象が既にあります: {0}", name))
    if asset_type == "skills":
        error = validate_skill_md(content, name)
        if error:
            raise ThemeError(error)
        (target / "scripts").mkdir(parents=True)
        (target / "SKILL.md").write_text(content, encoding="utf-8")
    else:
        error = validate_agent_md(content, name)
        if error:
            raise ThemeError(error)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def _apply(data: dict) -> None:
        data["sources"][asset_type][name] = {"kind": "new", "description": description}
        data["tryout"] = None
        add_history(data, actor, "add_asset", f"{asset_type}/{name} (new)")

    update(directory, _apply)


def remove_asset(directory: Path, asset_type: str, name: str, *, actor: str) -> None:
    target = asset_path(directory, asset_type, name)
    if not target.exists():
        raise ThemeError(_t("研究対象が見つかりません: {0}", name))
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    baseline = directory / BASELINE_DIRNAME / ASSETS_DIRNAME / asset_type / target.name
    if baseline.is_dir():
        shutil.rmtree(baseline)
    elif baseline.is_file():
        baseline.unlink()

    def _apply(data: dict) -> None:
        data["sources"][asset_type].pop(name, None)
        data["tryout"] = None
        add_history(data, actor, "remove_asset", f"{asset_type}/{name}")

    update(directory, _apply)


# ---------------------------------------------------------------------------
# ケース
# ---------------------------------------------------------------------------


def list_cases(directory: Path) -> list[dict]:
    result = []
    for path in sorted((directory / CASES_DIRNAME).glob("*.yaml")):
        item = {"id": path.stem, "path": f"{CASES_DIRNAME}/{path.name}"}
        try:
            case = load_case(path)
            item.update(
                {
                    "turns": case.turns,
                    "judge": case.judge,
                    "has_expect": case.expect is not None,
                    "work_dir": case.work_dir,
                    "verify_script": case.verify_script,
                    "notes": case.notes,
                }
            )
            if not case_has_condition(case):
                item["error"] = "There is no way to decide passing (an expect condition or judge)"
            elif case.work_dir and not _work_dir_exists(directory, case.work_dir):
                item["error"] = f"The folder of files to use, {case.work_dir}, does not exist"
            elif case.verify_script and not (path.parent / case.verify_script).resolve().is_file():
                item["error"] = _t("確認スクリプト {0} がありません（入力ファイルのフォルダ fixtures/ に置いてください）", case.verify_script)
            elif impossible := impossible_conditions(case):
                item["error"] = _t("どう答えても合格できない条件があります: {0}", " / ".join(impossible))
        except Exception as e:  # noqa: BLE001 - 一覧では壊れたケースも理由付きで出す
            item["error"] = str(e)
        result.append(item)
    return result


# 仕様（spec.md）の決まった見出し。画面（skill_lab.js の SPEC_FIELDS）と AI の下書き（drafting.py）も同じ見出しを使う。
# 見出しと「TODO:」は英語圏でも打ちやすい半角にする。日本語の旧見出し・「要確認:」で書かれた仕様も読めるようにしている。
SPEC_HEADINGS = ("Purpose", "When to use", "Expected output", "Must not do")
_SPEC_PURPOSE_HEADINGS = ("Purpose", "目的")
_SPEC_HEADING = re.compile(r"^#{1,6}\s*(.*?)\s*$")
# AI の下書きが資料から読み取れなかった点の印（旧形式の「要確認:」も同じに扱う）。
_SPEC_UNSURE = re.compile(r"^(?:TODO\b|要確認)\s*[:：]?", re.IGNORECASE)
# 節の終わり（# か ## の見出し）。### 以下の小見出しは節の本文に含める。
_SPEC_SECTION_END = re.compile(r"^#{1,2}(?!#)")


def _spec_section_lines(text: str, heading_prefix: str) -> list[str] | None:
    """仕様の `## <見出し>` の本文の行（見出しが無ければ None）。"""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = _SPEC_HEADING.match(line)
        if line.startswith("##") and m and m.group(1).startswith(heading_prefix):
            body = []
            for rest in lines[i + 1 :]:
                if _SPEC_SECTION_END.match(rest):
                    break
                body.append(rest)
            return body
    return None


def spec_filled(directory: Path) -> bool:
    """仕様の Purpose（目的）が書かれているか。

    仕様は AI 修正と AI judge の正解の基準で、無いと AI がケースに通るだけの直し方をしても
    気づけないため、開始の条件にする。見出しだけ・AI の下書きが「TODO:」しか書けなかった行は
    書かれていないとみなす。Purpose の見出しが無い自由形式の仕様は、見出し以外の行があればよい。
    """
    try:
        text = (directory / SPEC_FILENAME).read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    body = next((b for h in _SPEC_PURPOSE_HEADINGS if (b := _spec_section_lines(text, h)) is not None), None)
    if body is None:
        body = [line for line in text.splitlines() if not line.startswith("#")]
    return any(line.strip() and not _SPEC_UNSURE.match(line.strip()) for line in body)


def start_missing(directory: Path) -> list[str]:
    """ループ・トライアウトを始めるのに足りないもの（画面の ①②③ の言葉で）。"""
    missing = []
    assets = list_assets(directory)
    if not assets["skills"] and not assets["agents"]:
        missing.append(_t("① 研究対象（スキルかサブエージェントを1つ以上）"))
    if not spec_filled(directory):
        missing.append(_t("② やってほしいことの「目的」"))
    cases = list_cases(directory)
    if not cases:
        missing.append(_t("③ ケース（1件以上）"))
    broken = [c["id"] for c in cases if c.get("error")]
    if broken:
        # 読めないケースがあると評価がエラーになり、AI 修正の手がかりにもならない。
        missing.append(_t("③ ケースの直し（読めない・条件や使うファイルが足りない・合格できない条件がある: {0}）", ', '.join(broken)))
    return missing


def _work_dir_exists(directory: Path, work_dir: str) -> bool:
    """ケースの work_dir（fixtures/<フォルダ>）がテーマの中にあるか。

    fixtures/ で始まらない書き方（プロジェクトルートからの相対パス・絶対パス）は確かめない。
    """
    raw = Path(work_dir)
    if raw.is_absolute() or raw.parts[:1] != (FIXTURES_DIRNAME,):
        return True
    return (directory / CASES_DIRNAME / raw).is_dir()


def list_fixtures(directory: Path) -> list[str]:
    """入力ファイルのフォルダ（ケースの work_dir に指定する `fixtures/<名前>`）の一覧。"""
    base = directory / CASES_DIRNAME / FIXTURES_DIRNAME
    return sorted(f"{FIXTURES_DIRNAME}/{p.name}" for p in base.iterdir() if p.is_dir()) if base.is_dir() else []


# ---------------------------------------------------------------------------
# ハッシュ（トライアウトと昇格の照合）
# ---------------------------------------------------------------------------


def content_hashes(directory: Path) -> dict:
    """今の資産・ケース・設定パッチのハッシュ。

    evals/run_all.py が tryout.json に残すもの（skill_overlays・agent_overlays・
    cases_sha256・config_patch）と同じ規則で求め、昇格時に照合する。
    """
    assets = list_assets(directory)
    base = directory / ASSETS_DIRNAME
    patch = directory / CONFIG_PATCH_FILENAME
    return {
        "skills": {n: tree_sha256(base / "skills" / n) for n in assets["skills"]},
        "agents": {n: file_sha256(base / "agents" / f"{n}.md") for n in assets["agents"]},
        "cases": cases_sha256(directory / CASES_DIRNAME),
        "config_patch": file_sha256(patch) if patch.is_file() else None,
    }


# 実行の記録を消したら「準備中」に戻す状態（記録が無いと、その結果の根拠が見られなくなるため）
_RESULT_STATUSES = frozenset({STATUS_REVIEW, STATUS_EXHAUSTED, STATUS_STALLED, STATUS_BLOCKED, STATUS_ERROR, STATUS_STOPPED})


def _clear_runs_problem(data: dict) -> str | None:
    """実行の記録を消してはいけない状態なら理由（ワーカーが runs/ に書いている・終わったテーマ）。"""
    if data.get("status") in ACTIVE_STATUSES:
        return _t("ループ・トライアウトの実行中・開始待ちの間は、実行の記録をクリアできません。先に停止してください。")
    if data.get("status") in CLOSED_STATUSES:
        return _t("終わったテーマの実行の記録はクリアできません（昇格・差し戻しの根拠のため）。「再開して編集」で再開してからクリアしてください。")
    if any(t.get("type") == "trial" and t.get("status") in ("queued", "running") for t in data.get("tasks") or []):
        return _t("1回試行の処理中は、実行の記録をクリアできません。終わってからクリアしてください。")
    return None


def _dir_size(path: Path) -> tuple[int, int]:
    """(ファイル数, バイト数)。"""
    files = size = 0
    for p in path.rglob("*") if path.is_dir() else []:
        try:
            if p.is_file():
                files += 1
                size += p.stat().st_size
        except OSError:
            continue
    return files, size


def runs_summary(directory: Path) -> dict:
    """実行の記録として消えるもの（確認画面に出す件数・容量）と、今クリアできるか。"""
    data = read(directory)
    files, size = _dir_size(directory / RUNS_DIRNAME)
    trials = [t for t in data.get("tasks") or [] if t.get("type") == "trial" and t.get("status") in ("done", "error")]
    return {
        "iterations": len(data.get("iterations") or []),
        "trials": len(trials),
        "baseline": bool(data.get("baseline_eval")),
        "report": bool((data.get("loop") or {}).get("report")),
        "tryout": bool(data.get("tryout")),
        "files": files,
        "bytes": size,
        "status": data.get("status"),
        "resets_status": data.get("status") in _RESULT_STATUSES,
        "blocked_reason": _clear_runs_problem(data),
    }


def clear_runs(directory: Path, *, actor: str) -> dict:
    """実行の記録（反復・1回試行・改良前の版の評価・ループの総括・トライアウトの合格記録と runs/ の中身）を消す。

    研究対象・仕様・ケース・入力ファイル・設定パッチ・履歴（theme.json の history）は残す。
    ワーカーが runs/ に書いている間（実行中・開始待ち・1回試行の処理中）と終わったテーマでは断る。確かめてから消し終わるまで
    テーマの排他（_locked）を持ち続け、その間にループの開始・1回試行の依頼が割り込まないようにする。

    Returns:
        {"iterations", "trials", "files", "bytes", "failed": [消せなかったパス]}

    Raises:
        ThemeError: 今は消せない状態。
    """
    result: dict = {}

    def _apply(data: dict) -> None:
        problem = _clear_runs_problem(data)
        if problem:
            raise ThemeError(problem)
        runs = directory / RUNS_DIRNAME
        files, size = _dir_size(runs)
        failed: list[str] = []
        if runs.is_dir():
            for child in list(runs.iterdir()):
                try:
                    shutil.rmtree(child) if child.is_dir() else child.unlink()
                except OSError:
                    failed.append(child.relative_to(directory).as_posix())
        runs.mkdir(parents=True, exist_ok=True)
        trials = [t for t in data.get("tasks") or [] if t.get("type") == "trial" and t.get("status") in ("done", "error")]
        result.update(
            {"iterations": len(data.get("iterations") or []), "trials": len(trials), "files": files, "bytes": size, "failed": failed}
        )
        data["iterations"] = []
        data["tryout"] = None
        data["loop"] = None
        data.pop("baseline_eval", None)
        data["tasks"] = [t for t in data.get("tasks") or [] if t not in trials]
        if data.get("status") in _RESULT_STATUSES:
            data["status"] = STATUS_DRAFT
        add_history(
            data,
            actor,
            "clear_runs",
            f"iterations={result['iterations']} trials={result['trials']} files={files} bytes={size}"
            + (f" failed={', '.join(failed)}" if failed else ""),
        )

    update(directory, _apply)
    return result


def tryout_repeats(data: dict, cfg) -> int:
    """このテーマのトライアウトの回数（テーマの設定。無ければ対象インスタンスの [skill_lab] tryout_repeats）。"""
    value = data.get("tryout_repeats")
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    return cfg.skill_lab_tryout_repeats


# テーマごとに変えられるループの設定（「テーマの設定」の上級者向け設定。theme.json の loop_settings）。
# キー: (種類, 最小値, 既定値の出どころ)。Config の属性名は "skill_lab_" + キー。
# 既定値は、ループの上限（max_iterations・max_hours）は対象インスタンスの [skill_lab]、ほかは担当のスキル調整ワーカーの [skill_lab_worker]。
# ワーカー全体に効く [skill_lab_worker] poll_interval_seconds は含めない。
LOOP_SETTING_INSTANCE = "instance"
LOOP_SETTING_WORKER = "worker"
LOOP_SETTINGS: dict[str, tuple[str, float, str]] = {
    "max_iterations": ("int", 1, LOOP_SETTING_INSTANCE),
    "max_hours": ("float", 0, LOOP_SETTING_INSTANCE),  # 0 で無制限
    "tryout_stop_on_first_failure": ("bool", 0, LOOP_SETTING_WORKER),
    "evaluate_baseline": ("bool", 0, LOOP_SETTING_WORKER),
    "restore_best_state": ("bool", 0, LOOP_SETTING_WORKER),
    "report_ai_summary": ("bool", 0, LOOP_SETTING_WORKER),
    "eval_parallel_runs": ("int", 1, LOOP_SETTING_WORKER),
    "fixer_agent": ("bool", 0, LOOP_SETTING_WORKER),
    "fixer_agent_max_steps": ("int", 1, LOOP_SETTING_WORKER),
    "fixer_agent_max_trials": ("int", 0, LOOP_SETTING_WORKER),
    "fixer_agent_trial_repeats": ("int", 1, LOOP_SETTING_WORKER),
    "fixer_agent_read_chars": ("int", 1000, LOOP_SETTING_WORKER),
    "fixer_agent_context_chars": ("int", 10000, LOOP_SETTING_WORKER),
    "fixer_max_files_per_fix": ("int", 0, LOOP_SETTING_WORKER),
    "fixer_max_reverts": ("int", 0, LOOP_SETTING_WORKER),
    "fixer_failed_runs_per_case": ("int", 0, LOOP_SETTING_WORKER),
    "fixer_history_iterations": ("int", 0, LOOP_SETTING_WORKER),
    "fixer_max_file_chars": ("int", 1, LOOP_SETTING_WORKER),
    "transcript_excerpt_chars": ("int", 1, LOOP_SETTING_WORKER),
    "excerpt_user_chars": ("int", 0, LOOP_SETTING_WORKER),
    "excerpt_thinking_chars": ("int", 0, LOOP_SETTING_WORKER),
    "excerpt_ai_text_chars": ("int", 0, LOOP_SETTING_WORKER),
    "excerpt_ai_note_chars": ("int", 0, LOOP_SETTING_WORKER),
    "excerpt_tool_args_chars": ("int", 0, LOOP_SETTING_WORKER),
    "excerpt_tool_result_chars": ("int", 0, LOOP_SETTING_WORKER),
    "excerpt_subagent_args_chars": ("int", 0, LOOP_SETTING_WORKER),
    "excerpt_subagent_result_chars": ("int", 0, LOOP_SETTING_WORKER),
    "judge_spec_chars": ("int", 0, LOOP_SETTING_WORKER),
    "judge_answer_chars": ("int", 0, LOOP_SETTING_WORKER),
    "judge_checks_chars": ("int", 0, LOOP_SETTING_WORKER),
    "judge_criteria_chars": ("int", 0, LOOP_SETTING_WORKER),
}


def validate_loop_settings(values: dict) -> tuple[dict, list[str]]:
    """画面から来たテーマのループ設定を確かめる。(使える値だけの dict, 問題の一覧)。None・空文字は「既定に戻す」で入れない。"""
    clean: dict = {}
    errors: list[str] = []
    for key, value in (values or {}).items():
        spec = LOOP_SETTINGS.get(key)
        if spec is None:
            errors.append(f"unknown setting: {key}")
            continue
        if value is None or value == "":
            continue
        kind, minimum, _ = spec
        if kind == "bool":
            if not isinstance(value, bool):
                errors.append(f"{key}: true or false")
                continue
            clean[key] = value
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or (kind == "int" and value != int(value)):
            errors.append(f"{key}: {'an integer' if kind == 'int' else 'a number'}")
            continue
        if value < minimum:
            errors.append(f"{key}: {minimum} or more")
            continue
        clean[key] = int(value) if kind == "int" else float(value)
    return clean, errors


def loop_settings(data: dict) -> dict:
    """テーマに保存されたループ設定（壊れた値は無視する）。"""
    clean, _ = validate_loop_settings({k: v for k, v in (data.get("loop_settings") or {}).items() if k in LOOP_SETTINGS})
    return clean


def loop_setting_defaults(target_cfg, lab_cfg) -> dict:
    """テーマの設定が空欄のときに使う値（ループの上限は対象インスタンス、ほかは担当ワーカーの設定。lab_cfg が None なら対象インスタンスの値）。"""
    result = {}
    for key, (_, _, source) in LOOP_SETTINGS.items():
        cfg = target_cfg if source == LOOP_SETTING_INSTANCE or lab_cfg is None else lab_cfg
        result[key] = getattr(cfg, f"skill_lab_{key}", None)
    return result


class LoopConfig:
    """ワーカーの設定に、ループの上限（対象インスタンス）とテーマのループ設定を重ねて見せる（ほかの属性はワーカーの設定のまま）。"""

    def __init__(self, base, overrides: dict):
        self._base = base
        self._overrides = overrides

    def __getattr__(self, name: str):
        overrides = self.__dict__.get("_overrides") or {}
        if name in overrides:
            return overrides[name]
        return getattr(self.__dict__["_base"], name)


def loop_config(lab_cfg, target_cfg, data: dict) -> LoopConfig:
    overrides = {f"skill_lab_{k}": getattr(target_cfg, f"skill_lab_{k}") for k, (_, _, src) in LOOP_SETTINGS.items() if src == LOOP_SETTING_INSTANCE}
    overrides.update({f"skill_lab_{k}": v for k, v in loop_settings(data).items()})
    return LoopConfig(lab_cfg, overrides)


def snapshot_targets(directory: Path, dest: Path) -> None:
    """AI 修正が直せるもの（assets/ と config_patch.json）を dest へ写す（一番よかった状態・直す前の状態の控え）。

    dest はテーマの runs/ の下に置く（runs/ は API から書き換えられず、評価にも使われない）。
    """
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    if (directory / ASSETS_DIRNAME).is_dir():
        shutil.copytree(directory / ASSETS_DIRNAME, dest / ASSETS_DIRNAME, ignore=shutil.ignore_patterns("__pycache__"))
    patch = directory / CONFIG_PATCH_FILENAME
    if patch.is_file():
        shutil.copy2(patch, dest / CONFIG_PATCH_FILENAME)
    # ケース（cases/*.yaml）も控える: AI 修正は評価中の質問への自動回答（scripted_*_answers）を書き換えられる。
    # 入力ファイル（cases/fixtures/）は AI が変えられないので控えない。
    cases = sorted((directory / CASES_DIRNAME).glob("*.yaml"))
    if cases:
        (dest / CASES_DIRNAME).mkdir()
        for case in cases:
            shutil.copy2(case, dest / CASES_DIRNAME / case.name)


def restore_targets(directory: Path, src: Path, *, actor: str, message: str) -> None:
    """snapshot_targets() で控えた状態へ assets/・config_patch.json・ケース（控えにあるもの）を戻す（仕様・入力ファイルは触らない）。"""
    if not (src / ASSETS_DIRNAME).is_dir():
        raise ThemeError(f"No saved state to restore: {src}")
    assets = directory / ASSETS_DIRNAME
    if assets.exists():
        shutil.rmtree(assets)
    shutil.copytree(src / ASSETS_DIRNAME, assets)
    patch = directory / CONFIG_PATCH_FILENAME
    if (src / CONFIG_PATCH_FILENAME).is_file():
        shutil.copy2(src / CONFIG_PATCH_FILENAME, patch)
    elif patch.is_file():
        patch.write_text("{}\n", encoding="utf-8")
    # 控えにあるケースだけ戻す（控えた後に人が足したケースは消さない。以前の控えにはケースが無い）
    if (src / CASES_DIRNAME).is_dir():
        for case in sorted((src / CASES_DIRNAME).glob("*.yaml")):
            shutil.copy2(case, directory / CASES_DIRNAME / case.name)
    mark_changed(directory, actor, message)


def state_sha256(directory: Path) -> str:
    """研究対象・ケース・設定パッチの今の内容をまとめた1つのハッシュ（同じ内容に戻ったかの判定用）。"""
    return hashlib.sha256(json.dumps(content_hashes(directory), sort_keys=True).encode("utf-8")).hexdigest()


def tryout_matches(directory: Path, tryout: dict | None) -> list[str]:
    """tryout（evals/run_all.py の tryout.json）が今の内容を評価したものか。食い違いの説明を返す。"""
    if not tryout:
        return ["There are no tryout results"]
    now = content_hashes(directory)
    problems = []
    if tryout.get("cases_sha256") != now["cases"]:
        problems.append("The cases (including input files) changed after the tryout")
    if sorted(tryout.get("case_files") or []) != sorted(p.stem for p in (directory / CASES_DIRNAME).glob("*.yaml")):
        problems.append("The cases in the tryout do not match all the current cases")
    evaluated_skills = {o.get("name"): o.get("sha256") for o in tryout.get("skill_overlays") or []}
    evaluated_agents = {o.get("name"): o.get("sha256") for o in tryout.get("agent_overlays") or []}
    if evaluated_skills != now["skills"]:
        problems.append("The skills changed after the tryout")
    if evaluated_agents != now["agents"]:
        problems.append("The sub-agents changed after the tryout")
    if ((tryout.get("config_patch") or {}).get("sha256")) != now["config_patch"]:
        problems.append("The settings patch (config_patch.json) changed after the tryout")
    return problems


# ---------------------------------------------------------------------------
# タスク（ワーカーが処理する依頼: 1回試行・AI による下書き等）
# ---------------------------------------------------------------------------

TASK_TYPES = ("trial", "draft_spec", "draft_cases", "draft_asset")


def pending_same_task(data: dict, task_type: str, params: dict) -> dict | None:
    """同じ依頼（同じ種類。1回試行は同じ問題、研究対象の下書きは同じ名前）が処理待ち・処理中ならその依頼。

    生成には数分かかり、その間にボタンを何度も押すと同じ依頼が積み重なっていた。
    """
    for task in data.get("tasks") or []:
        if task.get("type") != task_type or task.get("status") not in ("queued", "running"):
            continue
        other = task.get("params") or {}
        if task_type == "trial" and other.get("case_id") != params.get("case_id"):
            continue
        if task_type == "draft_asset" and (other.get("asset_type"), other.get("name")) != (params.get("asset_type"), params.get("name")):
            continue
        return task
    return None


def add_task(directory: Path, task_type: str, params: dict, *, actor: str, lang: str | None = None) -> str:
    """依頼を積む。

    lang: 依頼した時のダッシュボードの表示言語（インスタンスの [ui].default_language が auto のとき、
        AI に書かせる文章の言語にする。admin/i18n.py の output_language）。

    Raises:
        ThemeError: 不明な種類、または同じ依頼が処理待ち・処理中（テーマのロックの中で確かめるので、同時に押しても1件だけ積む）。
    """
    if task_type not in TASK_TYPES:
        raise ThemeError(_t("不明なタスクです: {0}", task_type))
    task_id = f"{datetime.now():%Y%m%d%H%M%S}_{secrets.token_hex(2)}"

    def _apply(data: dict) -> None:
        if pending_same_task(data, task_type, params) is not None:
            raise ThemeError(_t("同じ依頼を AI が処理しています。終わってから頼んでください。"))
        data.setdefault("tasks", []).append(
            {
                "id": task_id,
                "type": task_type,
                "params": params,
                "status": "queued",
                "created_at": now_iso(),
                "by": actor,
                **({"lang": lang} if lang else {}),
            }
        )
        # 古い完了済みタスクは残しすぎない（直近50件）。
        done = [t for t in data["tasks"] if t["status"] in ("done", "error")]
        if len(done) > 50:
            drop = {t["id"] for t in done[: len(done) - 50]}
            data["tasks"] = [t for t in data["tasks"] if t["id"] not in drop]

    update(directory, _apply)
    return task_id
