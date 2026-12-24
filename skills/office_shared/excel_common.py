"""excel系スキル（excel-edit/excel-read/excel-recalc/excel-render/excel-vba-edit/
excel-vba-read）が共有するヘルパー関数。

実体はこのファイルのみ（`office_shared/`配下、SKILL.mdを持たない非スキル
ディレクトリ）。各スキルのscripts/配下のスクリプトはsys.path経由でこの
ファイルを直接importする（1-B 相互import方式、詳細はOFFICE_SKILLS_README.md
参照）。

run_script からは直接実行されない。
"""

from __future__ import annotations

import hashlib
import uuid
import json
import locale
import os
import sys
import shutil
import time as time_module
import unicodedata
from datetime import date, datetime, time, timedelta
from pathlib import Path


def setup_utf8_stdio() -> None:
    """標準出力/標準エラーをUTF-8に固定する。

    Windows環境ではパイプ経由のPython子プロセスの既定エンコーディングが
    システムのANSIコードページ（例: cp932）になり、run_script側の
    encoding="utf-8" デコードと食い違って日本語が文字化けするため、
    各スクリプトの先頭で必ず呼ぶこと。
    """
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")


def read_text_with_fallback(path: Path) -> str:
    """UTF-8 で読めなければ OS の ANSI コードページ（日本語版 Windows なら cp932、英語版なら cp1252 等）、
    cp932 の順に読む（本体の src/tools/_file_tools_common.py と同じ順）。

    cp1252 の文書の多くは cp932 としてもエラーなく読めて文字化けに気付けないため、ANSI を先に試す。
    UTF-16 の BOM があれば UTF-16 として読む（cp932 でも多くがエラーなく読めてしまうため先に調べる）。
    先頭の BOM は本文に含めない（JSON として読めない・見出しと認識されない原因になる）。
    """
    data = path.read_bytes()
    encodings = ("utf-8-sig", locale.getencoding(), "cp932")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")) and not data.startswith(b"\xff\xfe\x00\x00"):
        encodings = ("utf-16",)
    error: UnicodeDecodeError | None = None
    for encoding in dict.fromkeys(encodings):
        try:
            return data.decode(encoding).replace("\r\n", "\n")
        except UnicodeDecodeError as e:
            error = error or e
        except LookupError:
            continue
    raise error or UnicodeDecodeError("utf-8", data, 0, len(data), "undecodable")


def backup_before_overwrite(path: Path) -> Path | None:
    """path が既に存在する場合、上書き直前に同じフォルダへタイムスタンプ付きで
    コピーしてバックアップを作成する。存在しなければ何もせず None を返す
    （新規作成時はバックアップ不要）。
    """
    if not path.exists():
        return None
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = path.with_name(f"{path.stem}.bak_{timestamp}{path.suffix}")
    suffix_n = 2
    while backup_path.exists():
        backup_path = path.with_name(f"{path.stem}.bak_{timestamp}_{suffix_n}{path.suffix}")
        suffix_n += 1
    shutil.copy2(path, backup_path)
    return backup_path


# パスワード付き（暗号化）の Office ファイルの判定に使う、OLE 複合ファイルの先頭4バイト。
_OLE_MAGIC = b"\xd0\xcf\x11\xe0"
_OOXML_SUFFIXES = frozenset({".xlsx", ".xlsm", ".docx", ".docm", ".pptx", ".pptm"})


def password_protected_error(path) -> str | None:
    """開くのにパスワードが要る Office ファイルなら、その旨のエラーメッセージ（そうでなければ None）。

    COM で起動した Office にパスワード付きのファイルを開かせると、非表示のままパスワード入力（ダミーの
    パスワードを渡しても「パスワードが違います」）のダイアログで止まり、run_script のタイムアウトまで
    固まる。xlsx/docx/pptx 等は通常 ZIP だが、パスワードで暗号化すると OLE 複合ファイルになるため、
    Office を起動する前に先頭のバイトで見分ける（.xls/.doc 等の旧形式は判定しない）。
    """
    p = Path(path)
    if p.suffix.lower() not in _OOXML_SUFFIXES:
        return None
    try:
        with p.open("rb") as f:
            head = f.read(4)
    except OSError:
        return None
    if head != _OLE_MAGIC:
        return None
    return (
        f"The file is password-protected (encrypted), so it cannot be opened automatically: {p}. "
        "Ask the user to remove the password (or save an unprotected copy) and try again."
    )


def _excel_locks_registry():
    """自セッション専用サンドボックス（`_tmp_<thread_id>/excel_locks/pids.json`）内の
    Excel COMプロセスPIDレジストリのパスと、それを操作するための`path_memory`
    モジュールを返す。

    以前はレジストリを対象ファイルと同じフォルダ（ユーザーの作業ディレクトリ、
    LLMが自由に読み書きできる場所）に置いていたが、以下2点の問題があった
    （2026-08-23 issue対応）:
    1. `release_excel_pid`がプロセスの実終了を確認せず無条件に呼ばれていたため、
       `Close()`/`Quit()`が実効を持たなくてもPID記録だけが消え、実在する
       オーファンプロセスを追跡できなくなっていた。
    2. 記録場所がLLMの自由な読み書き対象だったため、「追跡対象PIDのみを
       終了する」というガイダンスがプローズ（自然文）の注意書きに留まり、
       低パラメータモデルには確実に守らせられなかった（実際、SKILL.mdに
       同旨の注意があったにもかかわらず無差別`taskkill`が実行された）。

    `path_memory.exec_tmp_dir()`が使う既存の`_tmp_<thread_id>`サンドボックス
    （他セッションから読み取り不可・保持日数ベースで自動削除）を流用することで、
    「自セッションが記録した対象だけが操作対象になる」ことをコードレベルで
    保証する。

    Returns:
        `(registry_path, path_memory_module)`のタプル。`AGENT_SRC_DIR`未設定・
        `path_memory`のimport失敗時（run_script以外から直接実行された場合等）は
        `None`（フェイルオープン。既存の`record_excel_pid`と同じ方針）。
    """
    src_dir = os.environ.get("AGENT_SRC_DIR")
    if not src_dir:
        return None
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)
    try:
        import path_memory
    except ImportError:
        return None
    registry_path = path_memory.exec_tmp_dir("excel_locks") / "pids.json"
    return registry_path, path_memory


def _load_json_list(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    return data if isinstance(data, list) else []


def _save_json_list(path: Path, entries: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")


def is_process_running(pid: int) -> bool:
    """指定PIDのプロセスがまだ実行中かどうかを確認する（Windows専用）。

    `workbook.Close()`/`excel.Quit()`がCOM側で例外を出さないことと、実際の
    OSプロセスが終了していることは別物（2026-08-23
    issue: この確認をせず`release_excel_pid`を無条件に呼んでいたため、
    生き残っていたオーファンプロセスの記録だけが消えていた）。

    判定自体に失敗した場合（権限不足・対象PIDが既に別プロセスに再利用
    されている等）は、`record_excel_pid`のフェイルオープン方針とは逆に
    **安全側＝「生存している」扱い**でTrueを返す。誤って記録を消して
    追跡不能にしてしまうより、記録が残り続ける（次回`terminate_tracked_processes`
    実行時に再判定される）副作用の方が軽微なため。

    ただし OpenProcess が ERROR_INVALID_PARAMETER（87）で失敗するのは、その PID の
    プロセスが存在しない（終了済みで誰もハンドルを持っていない）ときなので False を返す。
    COM で起動した EXCEL.EXE は自プロセスがハンドルを持たないため、Quit() 後はこの経路になる
    （以前は True を返し、毎回 3 秒待った末に PID 記録が残り続けていた）。
    """
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        import win32api
        import win32con
        import win32process

        handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    except Exception as e:
        if getattr(e, "winerror", None) == 87:
            return False
        return True
    try:
        exit_code = win32process.GetExitCodeProcess(handle)
        return exit_code == win32con.STILL_ACTIVE
    except Exception:
        return True
    finally:
        try:
            win32api.CloseHandle(handle)
        except Exception:
            pass


# 自セッションが COM で起動しうる Office の実行ファイル名（小文字）。
_OFFICE_IMAGE_NAMES = frozenset({"excel.exe", "winword.exe", "powerpnt.exe"})


def process_identity(pid: int) -> dict | None:
    """PID のプロセスの実行ファイル名（小文字のファイル名）と起動時刻（FILETIME の整数）。

    記録した PID のプロセスが終わった後、同じ番号が別のプロセスに使い回されることがある。
    強制終了する前に、記録したときと同じプロセスかをこの2つで確かめる（terminate_tracked_processes）。
    取得できなければ None（Windows 以外・権限不足・終了済み等）。
    """
    if not isinstance(pid, int) or pid <= 0 or sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    process_query_limited_information = 0x1000
    handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        creation, exit_, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(
            handle, ctypes.byref(creation), ctypes.byref(exit_), ctypes.byref(kernel), ctypes.byref(user)
        ):
            return None
        return {
            "image": Path(buffer.value).name.lower(),
            "created": (creation.dwHighDateTime << 32) | creation.dwLowDateTime,
        }
    finally:
        kernel32.CloseHandle(handle)


def _is_same_tracked_process(entry: dict) -> bool:
    """記録した PID が、今も記録したときと同じ Office のプロセスか（使い回された別プロセスなら False）。

    起動時刻を記録している（新しい記録）なら実行ファイル名と起動時刻の両方を、記録していない
    （古い記録）なら実行ファイル名が Office であることだけを確かめる。今の状態を取得できなければ、
    別のプロセスを誤って終了させないよう False（終了させない）。
    """
    current = process_identity(entry.get("pid"))
    if current is None or current["image"] not in _OFFICE_IMAGE_NAMES:
        return False
    recorded_image = entry.get("image")
    if recorded_image and recorded_image != current["image"]:
        return False
    recorded_created = entry.get("created")
    return recorded_created is None or recorded_created == current["created"]


def wait_for_process_exit(pid: int, timeout_seconds: float = 3.0, poll_interval: float = 0.2) -> bool:
    """指定PIDが`timeout_seconds`以内に終了するのを待つ。終了を確認できればTrue。

    `excel.Quit()`はCOM側への終了要求の送出であり、実プロセスの終了までは
    一瞬のラグがありうるため、即座に`is_process_running`を1回呼ぶのではなく
    短時間ポーリングしてから最終判定する。
    """
    deadline = time_module.monotonic() + timeout_seconds
    while True:
        if not is_process_running(pid):
            return True
        if time_module.monotonic() >= deadline:
            return False
        time_module.sleep(poll_interval)


def powerpoint_in_use(app) -> bool:
    """利用者が使っている PowerPoint か（ウィンドウが見えている、またはプレゼンテーションが開いている）。

    PowerPoint は 1 つの PC で 1 プロセスしか動かず、DispatchEx でも利用者が開いている PowerPoint につながる。
    それを Quit すると、保存していないプレゼンテーションも確認なしで閉じて内容が失われる（実機で確認）。
    自分が起動した PowerPoint は、ウィンドウが見えず、何も開いていない。
    """
    try:
        return bool(app.Visible) or app.Presentations.Count > 0
    except Exception:
        return False


def record_excel_pid(target_path, excel) -> int | None:
    """COM経由で起動したExcel.ApplicationのPIDを取得し、自セッションの
    PIDレジストリ（`_tmp_<thread_id>/excel_locks/pids.json`）へ追記する。

    run_macroがハングしてrun_scriptの外部タイムアウト（既定300秒）で
    Pythonプロセスごと強制終了されると、finally節が実行されず
    EXCEL.EXEだけが対象ファイルを開いたまま残留する。その際に対象PIDを
    確実に特定して`terminate_tracked_processes`で後始末できるよう、
    Excel起動直後に記録しておく（正常終了時はプロセスの実終了を確認した
    上でrelease_excel_pidが取り除く）。
    Application.HwndはVisible=Falseでも有効なウィンドウハンドルを返すため、
    そこからGetWindowThreadProcessIdでPIDを引ける。取得に失敗した場合
    （pywin32未導入、Hwnd取得不可等）はNoneを返し、呼び出し側は記録を諦める
    （フェイルオープン。記録の失敗で本来の編集処理までブロックしないため）。
    レジストリへの記録自体ができない場合（AGENT_SRC_DIR未設定等）でも、
    取得できたPID自体は返す（呼び出し側のwait_for_process_exit等には使える）。
    """
    try:
        import win32process

        hwnd = excel.Hwnd
        if not hwnd:
            return None
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
    except Exception:
        return None
    resolved = _excel_locks_registry()
    if resolved is None:
        return pid
    registry_path, pm = resolved
    lock_path = registry_path.parent / f"{registry_path.name}.lock"
    with pm._locked(lock_path) as acquired:
        if not acquired:
            return pid
        # 同じ PID の古い記録（使い回される前の別プロセスのもの）は、今のプロセスの記録で置き換える。
        entries = [e for e in _load_json_list(registry_path) if e.get("pid") != pid]
        entry = {
            "pid": pid,
            "target_path": str(Path(target_path).resolve()),
            "recorded_at": datetime.now().isoformat(timespec="seconds"),
        }
        identity = process_identity(pid)
        if identity is not None:
            entry.update(identity)
        entries.append(entry)
        _save_json_list(registry_path, entries)
    return pid


def release_excel_pid(pid: int | None) -> None:
    """record_excel_pidで記録したPIDをレジストリから取り除く。

    呼び出し側（edit_vba.py等のfinally節）は、`wait_for_process_exit`等で
    プロセスの実終了を確認できた場合のみこれを呼ぶこと（2026-08-23
    issue対応。以前は無条件で呼んでいたため、`Quit()`が実効を持たなかった
    ケースでもPID記録だけが消え、以後追跡不能になっていた）。
    記録が残っていない（pidがNone、レジストリ自体が無い等）場合は何もしない。
    """
    if pid is None:
        return
    resolved = _excel_locks_registry()
    if resolved is None:
        return
    registry_path, pm = resolved
    lock_path = registry_path.parent / f"{registry_path.name}.lock"
    with pm._locked(lock_path) as acquired:
        if not acquired:
            return
        entries = _load_json_list(registry_path)
        remaining = [e for e in entries if e.get("pid") != pid]
        if remaining:
            _save_json_list(registry_path, remaining)
        elif registry_path.exists():
            registry_path.unlink()


def terminate_tracked_processes() -> list[dict]:
    """自セッションが起動したExcel COMプロセスのうち、まだ生存しているものを
    強制終了する。

    `run_macro`のハング等でrun_scriptの外部タイムアウトによりPythonプロセス
    ごと強制終了されると、`edit_vba.py`等のfinally節が実行されずEXCEL.EXEだけが
    対象ファイルを開いたまま残留することがある（issue/20260822_212800）。
    この関数は、自セッションの`_tmp_<thread_id>/excel_locks/pids.json`に
    記録されたPIDのみを対象に、生存確認の上で直接`TerminateProcess`する
    （`taskkill`のようなシェルコマンドやイメージ名フィルタは一切使わない。
    LLMがPID番号や終了条件を自分で組み立てる余地を無くすための設計。
    2026-08-23 issue対応）。他セッションのプロセスや、ユーザーが対話的に
    使っている無関係なExcelウィンドウは、そもそもこのレジストリに記録され
    得ないため対象になり得ない。

    Returns:
        `[{"pid": int, "target_path": str, "terminated": bool}, ...]`。
        既に終了済みだったエントリはレジストリから除去した上で
        `terminated: True`として含める。終了に失敗したPIDはレジストリに
        残し`terminated: False`で報告する。
    """
    resolved = _excel_locks_registry()
    if resolved is None:
        return []
    registry_path, pm = resolved
    lock_path = registry_path.parent / f"{registry_path.name}.lock"
    with pm._locked(lock_path) as acquired:
        if not acquired:
            return []
        entries = _load_json_list(registry_path)
        results: list[dict] = []
        remaining: list[dict] = []
        for entry in entries:
            pid = entry.get("pid")
            target_path = entry.get("target_path")
            if not is_process_running(pid):
                results.append({"pid": pid, "target_path": target_path, "terminated": True})
                continue
            if not _is_same_tracked_process(entry):
                # 記録したプロセスは終わり、同じ PID が別のプロセスに使い回されている（または確かめられない）。
                # 無関係なプロセスを終了させないよう、触らずに記録だけ外す。
                results.append({"pid": pid, "target_path": target_path, "terminated": False, "skipped": "pid reused by another process"})
                continue
            try:
                import win32api
                import win32con

                handle = win32api.OpenProcess(win32con.PROCESS_TERMINATE, False, pid)
                try:
                    win32api.TerminateProcess(handle, 1)
                finally:
                    win32api.CloseHandle(handle)
                wait_for_process_exit(pid, timeout_seconds=3.0)
                results.append({"pid": pid, "target_path": target_path, "terminated": True})
            except Exception:
                results.append({"pid": pid, "target_path": target_path, "terminated": False})
                remaining.append(entry)
        if remaining:
            _save_json_list(registry_path, remaining)
        elif registry_path.exists():
            registry_path.unlink()
    return results


def cell_to_json(value: object) -> object:
    """セル値をJSON化できる型へ変換する（日時系はISO8601文字列にする）。"""
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):  # [h]:mm 等の経過時間の書式のセル
        total = round(value.total_seconds())
        sign, total = ("-", -total) if total < 0 else ("", total)
        return f"{sign}{total // 3600}:{total % 3600 // 60:02d}:{total % 60:02d}"
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    text = getattr(value, "text", None)  # 配列数式（ArrayFormula）は数式の文字列にする
    return text if isinstance(text, str) else str(value)


def resolve_sheet_name(names: list[str], sheet_arg: str) -> str:
    """シート名の完全一致、次に0始まりインデックスとして解決する。"""
    if sheet_arg in names:
        return sheet_arg
    try:
        idx = int(sheet_arg)
    except ValueError:
        raise ValueError(f"Sheet not found: {sheet_arg} (existing sheets: {names})")
    if 0 <= idx < len(names):
        return names[idx]
    raise ValueError(f"Sheet index out of range: {sheet_arg} (number of sheets: {len(names)})")


def register_output_path(path, description: str | None = None) -> dict[str, str] | None:
    """生成/更新したファイルをパスメモリーへ登録し、{"@N": 絶対パス} を返す。

    run_script が子プロセスへ注入する AGENT_SRC_DIR 経由で src/path_memory.py
    を import する。AGENT_SRC_DIR未設定やimport失敗時はNone（run_script以外
    から直接実行された場合でもスクリプト自体は失敗させないためのフォールバック）。
    """
    src_dir = os.environ.get("AGENT_SRC_DIR")
    if not src_dir:
        return None
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)
    try:
        import path_memory
    except ImportError:
        return None
    thread_id, pm_dir, max_entries = path_memory.env_params()
    abs_path = str(Path(path).resolve())
    idx = path_memory.register(thread_id, abs_path, pm_dir, max_entries, description=description)
    if idx is None:
        return None
    return {f"@{idx}": abs_path}


def write_json_result(result: dict, category: str, source_path) -> dict:
    """result全体をJSONファイルへ書き出し、要約に足す {"result_path", "path_memory"} を返す。

    保存先は execute_python_code の中間生成物と同じ `_tmp_<thread_id>/<category>/`
    規約（pdf-tools の render_pdf_pages.py 参照）。基準は run_script の cwd
    ではなく常に default_workdir（AGENT_DEFAULT_WORKDIR）。cwd はユーザー指定
    work_dir になりうり、その場合は自動削除対象外のため、cwd基準だと消えずに
    溜まり続ける。
    """
    thread_id = os.environ.get("AGENT_EXEC_TMP_NAME") or os.environ.get("AGENT_THREAD_ID") or "_no_session"
    base_dir = Path(os.environ.get("AGENT_DEFAULT_WORKDIR") or "./data/temp").resolve()  # 返すパス・Office に渡すパスを絶対にする（MCP 経由では AGENT_DEFAULT_WORKDIR が無い）
    out_dir = base_dir / f"_tmp_{thread_id}" / category
    out_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(str(Path(source_path).resolve()).encode("utf-8")).hexdigest()[:8]
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    # Windows の datetime.now() は分解能が粗く（数ms〜15ms）、同じファイルを並列に読むと
    # マイクロ秒まで同じ名前になって後の結果が先の結果を上書きしていた（本番ログ 2026-11-03:
    # 同じブックの4シートを並列に読み、2シートの結果が同じ result_path になった）。乱数で区別する。
    out_path = out_dir / f"{digest}_{timestamp}_{uuid.uuid4().hex[:8]}.json"
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    info: dict = {"result_path": str(out_path)}
    pm = register_output_path(out_path, description=f"full JSON of the {category} read result")
    if pm:
        info["path_memory"] = pm
    return info


def write_text_result(text: str, category: str, source_path) -> dict:
    """読み取り結果の本文を読みやすいテキストで書き出し、要約に足す {"text_path", "text_path_memory"} を返す。

    result_path の JSON はインデント付きで1セルが数行になり、小さいブックでも千行を超えて、
    AI が Read を何回にも分けて読んでいた（本番ログ 2026-11-03）。中身を読むだけならこちらを使う。
    置き場所・命名は write_json_result と同じ規約。
    """
    thread_id = os.environ.get("AGENT_EXEC_TMP_NAME") or os.environ.get("AGENT_THREAD_ID") or "_no_session"
    base_dir = Path(os.environ.get("AGENT_DEFAULT_WORKDIR") or "./data/temp").resolve()  # 返すパス・Office に渡すパスを絶対にする（MCP 経由では AGENT_DEFAULT_WORKDIR が無い）
    out_dir = base_dir / f"_tmp_{thread_id}" / category
    out_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(str(Path(source_path).resolve()).encode("utf-8")).hexdigest()[:8]
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    out_path = out_dir / f"{digest}_{timestamp}_{uuid.uuid4().hex[:8]}.txt"
    out_path.write_text(text, encoding="utf-8")
    info: dict = {"text_path": str(out_path)}
    pm = register_output_path(out_path, description=f"text of the {category} read result (one line per row)")
    if pm:
        info["text_path_memory"] = pm
    return info


def summarize_result(result: dict, omit_keys: list[str]) -> dict:
    """result から omit_keys で指定したキーを除いた要約辞書を返す。

    除いたキーがlist型なら "<key>_count"、str型なら "<key>_length" を
    件数/文字数として残す（本文全体はファイル側にのみ残す）。
    """
    summary = dict(result)
    for key in omit_keys:
        if key not in summary:
            continue
        value = summary.pop(key)
        if isinstance(value, list):
            summary[f"{key}_count"] = len(value)
        elif isinstance(value, str):
            summary[f"{key}_length"] = len(value)
    return summary


def _display_width(value: object) -> float:
    """全角文字（東アジアのWide/Fullwidth/Ambiguous）を半角2文字分として数えた表示幅。

    日本語混じりの表で `len(str(value))` を使うと全角文字が半角と同じ1として
    数えられ、実際の見た目より大幅に狭い列幅になってしまうため。
    """
    if value is None:
        return 0.0
    width = 0.0
    for ch in str(value):
        width += 2.0 if unicodedata.east_asian_width(ch) in ("W", "F", "A") else 1.0
    return width


def exceeds_column_width(value: object, column_width: float | None) -> bool:
    """折り返しなしのセル文字列が列幅に収まらず、表示時に切れる恐れがあるか。

    excel-read の `--style` 時の warnings と excel-edit の保存後チェック・自動折り返しが
    同じ基準で判定するための共通実装。列幅未設定（None）と数式文字列は判定しない
    （数式は表示されるのが計算結果のため、数式文字列の長さでは判断できない）。
    """
    if column_width is None or value is None:
        return False
    text = str(value)
    if not text or text.startswith("="):
        return False
    return _display_width(text) > max(column_width + 2, 8)


_DEFAULT_COLUMN_WIDTH = 8.43


def column_width(ws, col) -> float | None:
    """列の幅（列アルファベットか1始まりの番号）。設定が無ければ None。

    `ws.column_dimensions[letter]` は、無い列の定義を幅13（customWidth 付き）で作って返す
    （openpyxl 3.1）。読むだけのつもりでも、保存すると触っていない列が既定の 8.43 から 13 に
    広がり、未設定の判定（None）も働かなかった。ここでは定義を作らずに読む。
    読み込んだブックの `<col min="1" max="3">` は先頭列の文字にだけ入るため、範囲でも探す。
    """
    from openpyxl.utils import column_index_from_string, get_column_letter

    idx = col if isinstance(col, int) else column_index_from_string(str(col).upper())
    dims = ws.column_dimensions
    dim = dims.get(get_column_letter(idx))
    if dim is None:
        dim = next((d for d in dims.values() if d.min and d.max and d.min <= idx <= d.max), None)
    if dim is None or not dim.width:
        return None
    return dim.width


def cell_column_width(ws, row: int, col: int, merged_range=None) -> float | None:
    """セルの表示に使える列幅。横方向に結合されたアンカーは結合範囲の列幅の合計を返す。

    列幅が1列も設定されていなければ None（`exceeds_column_width` が判定しない）を返す。
    結合の合計では未設定の列を Excel の既定幅として数える。
    """
    if merged_range is not None and merged_range.max_col > merged_range.min_col:
        widths = [column_width(ws, c) for c in range(merged_range.min_col, merged_range.max_col + 1)]
        if all(w is None for w in widths):
            return None
        return sum(w if w is not None else _DEFAULT_COLUMN_WIDTH for w in widths)
    return column_width(ws, col)


def existing_cells(ws) -> list:
    """シートに実在するセルを (行, 列) の順で返す（空のセルを作らない）。

    openpyxl の `ws.iter_rows()` は、範囲内でまだ無いセルも作って返す。離れたセル
    （例: A1 と CV50000）だけのシートを全体走査すると数百万個の空セルができ、保存が
    何十秒もかかり、空の `<c>` 要素でファイルも膨らむ（2セルのブックで 4.8KB → 136KB・50秒）。
    走査だけの処理（点検・保存前の仕上げ）は、こちらで実在するセルだけを回す。
    """
    return [ws._cells[key] for key in sorted(ws._cells)]


def existing_rows(ws) -> list[tuple[int, list]]:
    """実在するセルを行ごとにまとめた [(行番号, [セル, ...]), ...]（行・列の順。空のセルを作らない）。"""
    rows: dict[int, list] = {}
    for cell in existing_cells(ws):
        rows.setdefault(cell.row, []).append(cell)
    return sorted(rows.items())


def column_index(column: str) -> int:
    """列アルファベット（例"A"）または1始まりの列番号（数値文字列、例"3"）を列番号へ変換する。

    Excelの列番号はopenpyxl含め1始まりが一貫した規約のため（このスキル内の他のop、
    例えば`set_range`の`start_cell`も1始まりセル参照）、数値指定も1始まりとして扱う。
    0以下はopenpyxlのiter_rows等で列範囲指定が無視され意図しない全列走査になるため
    明示的にエラーにする。
    """
    from openpyxl.utils import column_index_from_string

    try:
        idx = column_index_from_string(str(column).upper())
    except ValueError:
        idx = int(column)
    if idx < 1:
        raise ValueError(f"Specify a column number of 1 or more (column letters also work): {column!r}")
    return idx


def parse_column_selection(columns_arg: str | None, total_columns: int) -> list[int] | None:
    """--columns引数（カンマ区切りの列アルファベット/1始まり列番号）を
    1始まり列番号の昇順・重複除去済みリストへ変換する。

    columns_arg が None なら None（呼び出し側は全列を対象にする）。
    空文字列・区切りのみはエラー（黙って全列扱いにすると指定ミスに気づけないため）。
    """
    if columns_arg is None:
        return None
    tokens = [t.strip() for t in columns_arg.split(",") if t.strip()]
    if not tokens:
        raise ValueError("--columns needs at least one valid column (a column letter or a 1-based column number)")
    indices: set[int] = set()
    for token in tokens:
        idx = column_index(token)
        if idx > total_columns:
            raise ValueError(f"Specified column out of range: {token!r} (number of columns in this sheet: {total_columns})")
        indices.add(idx)
    return sorted(indices)


def group_column_values(ws, column: str, max_row: int | None = None) -> list[dict]:
    """指定列を上から走査し、非null値ごとに連続する行範囲をグループ化する。

    結合セルの非アンカー行（値はNone）、およびグルーピング目的で値を空欄に
    している行は、直前に出現した非null値のグループに属するとみなす
    （excel-edit SKILL.mdの「同じ値が続く列はセルを結合する」規約と対称）。

    Returns:
        [{"value": ..., "start_row": N, "end_row": N, "row_count": N}, ...]
        （行番号は1始まり。列内に一度もnull以外の値が現れない先頭行は
        どのグループにも属さず結果に含まれない）
    """
    col_idx = column_index(column)
    limit = max_row if max_row is not None else (ws.max_row or 0)
    groups: list[dict] = []
    current: dict | None = None
    if limit >= 1:
        for row_idx, (cell,) in enumerate(
            ws.iter_rows(min_row=1, max_row=limit, min_col=col_idx, max_col=col_idx),
            start=1,
        ):
            value = cell_to_json(cell.value)
            if value is not None:
                if current is not None:
                    groups.append(current)
                current = {"value": value, "start_row": row_idx, "end_row": row_idx, "row_count": 1}
            elif current is not None:
                current["end_row"] = row_idx
                current["row_count"] += 1
    if current is not None:
        groups.append(current)
    return groups
