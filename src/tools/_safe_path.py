"""skills ディレクトリ配下へのパス解決・file tools 系のパス解決ヘルパー。"""

from __future__ import annotations

from pathlib import Path
import os

from .. import skill_drafts
from . import _state
from ._path_memory_helpers import _resolve_path_memory_token
from ._workdir import _foreign_tmp_dir_error, _resolve_workdir


def _resolve_file_tools_path(raw: str) -> tuple[Path | None, str | None]:
    """Read/Glob/Grep/json_query の path 系引数を解決する。

    `@N` 形式のパスメモリー参照を解決したのち、絶対パスはそのまま、
    相対パス（空文字含む）は作業ディレクトリ基準（_resolve_workdir()）で
    解決する。旧 run_script はサブプロセスの cwd=workdir により暗黙に
    作業ディレクトリ基準になっていたため、ネイティブツール化後もこの挙動を
    明示的に再現する（Path.cwd() 等プロセス自身のcwdは使わない）。

    Args:
        raw: file_path/path 引数の生値（空文字・相対パス・絶対パス・`@N`）。

    Returns:
        (解決済み絶対パス, エラーメッセージ) のタプル。`@N` が未登録等で
        解決できない場合は (None, エラー文字列)。
    """
    resolved, error = _resolve_path_memory_token(raw) if raw else (raw, None)
    if error:
        return None, error
    p = Path(resolved) if resolved else _resolve_workdir()
    if not p.is_absolute():
        p = _resolve_workdir() / p
    tmp_error = _foreign_tmp_dir_error(p)
    if tmp_error:
        return None, tmp_error
    draft_error = skill_drafts.access_error(p, "read", _state._LLM_CONFIG, skill_drafts.current_draft_user())
    if draft_error:
        return None, draft_error
    return p, None

def _safe_path(relative: str, op: skill_drafts.DraftOp = "read") -> Path:
    """skills ルート配下に限定した絶対パスを返す。境界外なら ValueError。

    ディレクトリトラバーサル対策の中核。relative に ".." やシンボリック
    リンク経由の脱出が含まれていても、resolve() で正規化した上で
    is_relative_to() により境界を検証するため、skills ルート外への
    アクセスは常に拒否される。

    _state._SKILLS_ROOTS は複数ディレクトリを保持しうる（例: [*locohane_skills_dirs,
    skills_dir]）。前方から順に候補を解決し、実在する最初の候補を返す。
    どのルートにも実在しない場合は先頭ルート基準の候補を返す（呼び出し側の
    「見つかりません」エラーへ自然に流すため）。

    最後尾のルートはユーザー別ドラフト置き場（[skill_creator].draft_dir）で、
    `<ユーザー名>/<スキル名>/...` で参照される。そこへ解決された場合は、
    会話のユーザーに op が許されているかを src/skill_drafts.py で判定する
    （他ユーザーのドラフトは [skill_creator].other_users_drafts 次第で拒否）。

    Args:
        relative: skills ルートからの相対パス（例: "excel-vba-read/SKILL.md"）。
        op: ドラフトへの操作の種類（read_skill/read_skill_file 等は "read"、
            run_script 系のスクリプト解決は "exec"）。正式スキルには影響しない。

    Returns:
        skills ルート配下に解決された絶対パス（Path）。

    Raises:
        RuntimeError: init_tools() が未実行で _state._SKILLS_ROOTS が空の場合。
        ValueError: 解決後のパスがいずれかの skills ルート配下に収まらない
            場合（ディレクトリトラバーサルの試行とみなす）、または他ユーザーの
            ドラフトへの op が許されていない場合。
    """
    if not _state.current_skills_roots():
        raise RuntimeError("init_tools() has not been run")
    candidates: list[Path] = []
    for root in _state.current_skills_roots():
        # resolve() でシンボリックリンクや .. を正規化した上で境界を検証する。
        candidate = (root / relative).resolve()
        if not candidate.is_relative_to(root):
            raise ValueError(f"Access outside the skills directory is not allowed: {relative}")
        candidates.append(candidate)
    candidates = _pin_to_discovered_skill(candidates)
    for candidate in candidates:
        if candidate.exists():
            draft_error = skill_drafts.access_error(candidate, op, _state._LLM_CONFIG, skill_drafts.current_draft_user())
            if draft_error:
                raise ValueError(draft_error.removeprefix("Error: "))
            return candidate
    return candidates[0]


def _pin_to_discovered_skill(candidates: list[Path]) -> list[Path]:
    """正式スキル名で始まるパスを、Discovery（scan_skills）で採用した版のフォルダへ固定する。

    ルートを前方から「ファイル単位で」探すと、.locohane 側の上書き版の SKILL.md が
    仕様違反で一覧から外れていても read_skill はその本文を読み、上書き版に無い
    references/ のファイルは黙って正式版から読む、という食い違いが起きる。
    スキル名が発見済みなら、その版のフォルダの中だけを候補にする（ドラフト置き場は
    `<ユーザー名>/<スキル名>` で参照され、ユーザー名がスキル名と同じ場合もあるため残す）。
    発見済みスキルの一覧が無い（init_tools に skills を渡していない）場合は従来どおり。
    """
    skill_dirs = _state.current_skill_dirs()
    if not skill_dirs:
        return candidates
    root = _state.current_skills_roots()[0]
    parts = candidates[0].relative_to(root).parts
    skill_dir = skill_dirs.get(parts[0]) if parts else None
    if skill_dir is None:
        return candidates
    pinned = skill_dir.joinpath(*parts[1:]).resolve()
    if not pinned.is_relative_to(skill_dir.parent):
        raise ValueError(f"Access outside the skills directory is not allowed: {'/'.join(parts)}")
    draft_root = _state.current_skill_draft_root()
    drafts = [c for c in candidates if draft_root is not None and c.is_relative_to(draft_root)]
    return [pinned, *drafts]


def find_script_files(scripts_root: Path, basename: str) -> list[Path]:
    """scripts_root 配下から、ファイル名が basename に一致するファイルを浅い順に返す。

    rglob(basename) は `*`・`?`・`[` をワイルドカードとして解釈し、"*.py" のような
    値で内部モジュール（_ 始まり）等の意図しないファイルを実行してしまうため、
    名前を文字列として比べる（Windows に合わせて大文字小文字は区別しない）。
    """
    target = basename.casefold()
    matches = [p for p in scripts_root.rglob("*") if p.name.casefold() == target and p.is_file()]
    matches.sort(key=lambda p: (len(p.relative_to(scripts_root).parts), str(p)))
    return matches


def find_script_entry(entries, skill_name: object, script_filename: object):
    """entries（許可リスト等）から、(skill_name, script_filename) の呼び出しに当たる [スキル名, スクリプト名] の要素を返す。

    run_script はスクリプトを「ファイル名部分だけ・大文字小文字を区別せず」探す（_resolve_script_filename /
    find_script_files）。許可・免除の判定がそのまま文字列で比べると、"scripts/x.py" や "X.py" で同じスクリプトが
    動くのに許可リストでは断られるため、ここでも同じ規則で比べる。script_filename が空の要素（スキル一覧に
    載せるためだけのダミー）は対象にしない。見つからなければ None。
    """
    if not isinstance(skill_name, str) or not isinstance(script_filename, str):
        return None
    basename = os.path.basename(script_filename.replace("\\", "/")).casefold()
    if not basename:
        return None
    for entry in entries:
        if (
            isinstance(entry, tuple)
            and len(entry) == 2
            and entry[0] == skill_name
            and isinstance(entry[1], str)
            and entry[1]
            and entry[1].casefold() == basename
        ):
            return entry
    return None


def _missing_skill_prefix_hint(relative_path: str) -> str:
    """read_skill_file が見つからなかった際、スキル名プレフィックス漏れを疑うヒントを返す。

    read_skill(skill_name) を呼んだ直後のサブエージェントが、以後のパスを
    「そのスキルフォルダの中にいる」前提で書いてしまい、relative_path の
    先頭にスキルフォルダ名を付け忘れる（例: "excel-knowledge/references/notes.md"
    のつもりで "references/notes.md" とだけ渡す）誤りが疑われるため追加した
    ヒント。relative_path の先頭セグメントがどの skills ルートにも
    ディレクトリとして存在しない場合にのみヒントを返す。

    Args:
        relative_path: read_skill_file に渡された相対パス。

    Returns:
        スキル名プレフィックス漏れが疑われる場合のヒント文字列。
        該当しない場合は空文字列。
    """
    first_segment = relative_path.replace("\\", "/").split("/", 1)[0]
    if not first_segment:
        return ""
    for root in _state.current_skills_roots():
        if (root / first_segment).is_dir():
            return ""
    return (
        f"(The first segment '{first_segment}' may not be a skill folder name. "
        "relative_path of read_skill_file is always relative to the skills root "
        "and must start with the skill folder name itself. "
        "e.g. excel-knowledge/references/notes.md)"
    )

def _resolve_script_filename(skill_name: str, script_filename: str) -> Path:
    """スキルの scripts/ 配下からファイル名でスクリプトを探し、絶対パスを返す。

    get_tool_source / run_script が共有する解決ロジック。
    呼び出し側にディレクトリ構成（scripts/ 配下という規約）を書かせず、
    ファイル名のみで指定できるようにする。低パラメータモデルが「scripts/」
    という文字列と引数名を混同して壊れた値（例: "scripts=read_file.py"）を
    生成する誤動作を避けるための設計（ドキュメント側の引数名も script_filename
    にリネーム済み）。

    Args:
        skill_name: スクリプトを持つスキルのフォルダ名。
        script_filename: 探したいファイル名（例: "read_file.py"）。ディレクトリ
            区切りを含む値（旧形式の "scripts/read_file.py" 等）が渡されても
            os.path.basename() でファイル名部分のみを取り出すため動作する。

    Returns:
        解決済みの絶対パス（Path）。

    Raises:
        ValueError: skill_name に scripts/ ディレクトリが無い場合、
            該当ファイルが見つからない場合。
    """
    basename = os.path.basename(script_filename)
    if not basename:
        raise ValueError(f"Specify the script file name: {script_filename!r}")
    scripts_root = _safe_path(f"{skill_name}/scripts", op="exec")
    if not scripts_root.is_dir():
        raise ValueError(f"Skill '{skill_name}' has no scripts/ directory")
    matches = find_script_files(scripts_root, basename)
    if not matches:
        raise ValueError(f"Script not found: {basename} (skill={skill_name})")
    return matches[0]


def _is_guard_exempt_script(skill_name: object, script_filename: object) -> bool:
    """計画承認と [main_agent_tool_guard] を無条件で免除する run_script 呼び出しか。

    スクリプトの実体がユーザー別ドラフト置き場の中、または skills_dir 配下の
    skill-creator 本体の中にあるものが対象（src/skill_drafts.py の
    is_guard_exempt_script）。名前ではなく実体の場所で判定するため、
    同名の正式スキルやドラフトの偽装では免除されない。他ユーザーの
    ドラフトで実行が許されないものは解決自体が失敗するため False になる
    （実行時にも _safe_path(op="exec") が同じ理由で拒否する）。
    """
    if not isinstance(skill_name, str) or not isinstance(script_filename, str):
        return False
    try:
        script_path = _resolve_script_filename(skill_name, script_filename)
    except (ValueError, RuntimeError):
        return False
    return skill_drafts.is_guard_exempt_script(script_path, _state._LLM_CONFIG)
