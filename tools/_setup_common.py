"""setup_locohane.py と make_offline_kit.py の共通部品。

依存パッケージを入れる前の Python でも動くよう、標準ライブラリだけを使う。
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MANIFEST = "SHA256SUMS.txt"
# onnxruntime（ナレッジ・写真からの3Dモデル）が使う Microsoft Visual C++ ランタイム。Windows に入っていない PC があり、
# 入れるには管理者権限が要るため、python.exe と同じフォルダに DLL を置く（Windows はそこを最初に探す）。
MSVC_WHEEL = "msvc_runtime-14.51.36231-cp312-cp312-win_amd64.whl"
MSVC_SHA256 = "89f70d1a37bb64164cdb09d02dd82d6b1400e1310be2995b4ed5a9f23efe2222"
MSVC_SPEC = "msvc-runtime==14.51.36231"
# 内蔵の埋め込みモデル（ナレッジ用）。後から中身が変わらないよう、コミットを固定する。
EMBEDDING_REVISION = "d0638e6c9b1f30388df3fd3187951b547c422883"


class SetupError(Exception):
    """利用者に理由を見せて止める失敗。"""


def _is_japanese() -> bool:
    try:
        return ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x11
    except (AttributeError, OSError):
        return True


JAPANESE = _is_japanese()


def t(ja: str, en: str) -> str:
    return ja if JAPANESE else en


def ask(question: str, default: str = "") -> str:
    """1 行で聞く。空の Enter は default。"""
    try:
        answer = input(f"{question}{f' [{default}]' if default else ''}: ").strip()
    except EOFError:
        raise SetupError(t("入力が終わったため中止しました。", "Canceled: no more input.")) from None
    return answer or default


def yes(question: str, default: bool) -> bool:
    while True:
        answer = ask(f"{question} {'[Y/n]' if default else '[y/N]'}").lower()
        if not answer:
            return default
        if answer in ("y", "yes", "n", "no"):
            return answer[0] == "y"
        print(t("y か n で答えてください。", "Answer y or n."))


def sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run(command: list[object], *, temp: Path, env: dict[str, str] | None = None, cwd: Path = PROJECT_ROOT) -> None:
    """子プロセスを動かし、失敗したら SetupError。一時ファイルは temp に作らせ、終わったら消す。"""
    temp.mkdir(parents=True, exist_ok=True)
    child = {**os.environ, "PYTHONUTF8": "1", "TEMP": str(temp), "TMP": str(temp), "PIP_DISABLE_PIP_VERSION_CHECK": "1", **(env or {})}
    # 別の Python の設定が混ざらないようにする。
    for name in ("PYTHONHOME", "VIRTUAL_ENV", *(() if env and "PYTHONPATH" in env else ("PYTHONPATH",))):
        child.pop(name, None)
    try:
        code = subprocess.run([str(c) for c in command], cwd=cwd, env=child).returncode
    except OSError as e:
        raise SetupError(f"{command[0]}: {e}") from e
    finally:
        shutil.rmtree(temp, ignore_errors=True)
    if code:
        raise SetupError(t(f"途中で失敗しました（終了コード {code}）。上に出ているエラーを確認してください。", f"Failed (exit code {code}). See the error above."))


def add_msvc_runtime(python_dir: Path, temp: Path) -> None:
    """python_dir（python.exe のあるフォルダ）へ Visual C++ ランタイムの DLL を置く。既にあれば何もしない。"""
    if (python_dir / "msvcp140.dll").is_file() and (python_dir / "msvcp140_1.dll").is_file():
        return
    work = temp / "msvc"
    try:
        run([python_dir / "python.exe", "-m", "pip", "download", "-q", "--no-deps", "--only-binary=:all:", "-d", work, MSVC_SPEC], temp=temp / "pip")
        wheel = work / MSVC_WHEEL
        if not wheel.is_file() or sha256(wheel) != MSVC_SHA256:
            raise SetupError(t("Visual C++ ランタイムの中身が想定と違います（SHA-256 が一致しません）。", "The Visual C++ runtime is not the expected file (SHA-256 does not match)."))
        with zipfile.ZipFile(wheel) as z:
            for name in z.namelist():
                base = name.rsplit("/", 1)[-1].lower()
                # Python に付いてくる vcruntime140 はそのまま使う。
                if base.startswith("msvcp140") and base.endswith(".dll") and not (python_dir / base).exists():
                    (python_dir / base).write_bytes(z.read(name))
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def write_manifest(root: Path) -> int:
    """root の全ファイルの SHA-256 を root/SHA256SUMS.txt に書く。"""
    files = sorted(p for p in root.rglob("*") if p.is_file() and p != root / MANIFEST)
    lines = [f"{sha256(p)}  {p.relative_to(root).as_posix()}\n" for p in files]
    (root / MANIFEST).write_text("".join(lines), encoding="utf-8")
    return len(files)


def broken_files(root: Path, folder: str = "") -> list[str]:
    """SHA256SUMS.txt と違う・無いファイル（folder を渡すとその下だけ）。"""
    broken = []
    for line in (root / MANIFEST).read_text(encoding="utf-8").splitlines():
        digest, _, name = line.partition("  ")
        path = root / name
        if name.startswith(folder) and not (path.is_file() and sha256(path) == digest):
            broken.append(name)
    return broken


def main_guard(main) -> int:
    """SetupError と Ctrl+C を、長いエラー表示にせず 1 行で終わらせる。"""
    try:
        return main() or 0
    except SetupError as e:
        print("\n" + t("中止: ", "Stopped: ") + str(e), file=sys.stderr)
    except KeyboardInterrupt:
        print("\n" + t("中止しました。もう一度実行すると続きから始まります。", "Canceled. Run it again to continue."), file=sys.stderr)
    return 1
