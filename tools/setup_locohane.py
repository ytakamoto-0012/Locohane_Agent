"""Locohane の初期セットアップ（setup.bat から起動する。黒い画面で質問に答える）。

- Python の環境・依存パッケージ・AI モデルを、このフォルダの中だけに用意する（Windows へのインストールはしない）。
- offline/ がある（make_offline_kit.bat で作った一式）ときは通信しない。無ければ、何を取得するかを見せて同意を得てから取得する。
- 続けて configure_locohane.py（用意した環境で動く）が、管理者のパスワードと LLM の接続先を聞いて保存する。
- 何度実行してもよい。済んでいるところは飛ばす。
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from _setup_common import EMBEDDING_REVISION, MANIFEST, PROJECT_ROOT, SetupError, add_msvc_runtime, broken_files, main_guard, run, sha256, t, yes
from _take_over import take_over

RUNTIME = PROJECT_ROOT / "runtime"
BASE_PYTHON = RUNTIME / "python" / "python.exe"
ENV = RUNTIME / "env"
ENV_PYTHON = ENV / "Scripts" / "python.exe"
DONE = ENV / "locohane_requirements.sha256"
OFFLINE = PROJECT_ROOT / "offline"
WHEELS = OFFLINE / "wheels"
TEMP = RUNTIME / "_temp"
PYTHON_ENV_BAT = PROJECT_ROOT / "python_env.bat"
OUR_PYTHON_DIR = r"%~dp0runtime\env"
# 依存パッケージの中でいちばん長いパスが、Windows の上限（260 文字）を超えないためのフォルダの長さ。
MAX_ROOT = 85


def python_env_dir() -> str:
    """python_env.bat に書かれている PYTHON_DIR（無ければ空）。"""
    if not PYTHON_ENV_BAT.is_file():
        return ""
    for line in PYTHON_ENV_BAT.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.lower().startswith("set python_dir="):
            return line.split("=", 1)[1].strip()
    return ""


def works(python: Path) -> bool:
    try:
        return subprocess.run([str(python), "-c", ""], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def write_python_env_bat() -> None:
    text = (PROJECT_ROOT / "python_env.bat.example").read_text(encoding="utf-8")
    lines = [f"set PYTHON_DIR={OUR_PYTHON_DIR}" if line.lower().startswith("set python_dir=") else line for line in text.splitlines()]
    PYTHON_ENV_BAT.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\r\n")


def check_kit() -> None:
    print(t("持ち込んだファイルが壊れていないか確かめています（1 分ほど）…", "Checking that the copied files are not broken (about a minute)..."))
    broken = broken_files(PROJECT_ROOT, "offline/") + broken_files(PROJECT_ROOT, "runtime/python/") + broken_files(PROJECT_ROOT, "models/")
    if broken:
        raise SetupError(
            t("コピーの途中で壊れたか、足りないファイルがあります。一式をコピーし直してください: ", "Some files are broken or missing. Copy the kit again: ")
            + ", ".join(broken[:5])
            + (" …" if len(broken) > 5 else "")
        )
    print("  OK")


def install_packages(offline: bool) -> None:
    requirements = PROJECT_ROOT / "requirements.txt"
    digest = sha256(requirements)
    # 仮想環境は作った場所の絶対パスを覚えている。フォルダを移した後は動かない（か、元の場所の Python を使う）ので作り直す。
    config = ENV / "pyvenv.cfg"
    here = config.is_file() and f"home = {BASE_PYTHON.parent}".lower() in config.read_text(encoding="utf-8").lower()
    if not (here and works(ENV_PYTHON)):
        print(t("Python の環境を作っています…", "Creating the Python environment..."))
        shutil.rmtree(ENV, ignore_errors=True)
        run([BASE_PYTHON, "-m", "venv", ENV], temp=TEMP)
    if DONE.is_file() and DONE.read_text(encoding="utf-8") == digest:
        print(t("依存パッケージは導入済みです。", "The packages are already installed."))
        return
    if not offline:
        print(
            t(
                "\n依存パッケージ（Locohane が使う部品のプログラム約 190 個）をダウンロードします。\n"
                "  入手元   : PyPI（https://pypi.org/ 。Python の公式の配布サイト）\n"
                "  大きさ   : 約 440MB\n"
                "  中身     : requirements.txt と THIRD_PARTY_LICENSES.md に、名前・用途・ライセンスがあります\n"
                "  置き場所 : ",
                "\nThe packages Locohane uses (about 190) will be downloaded.\n"
                "  From     : PyPI (https://pypi.org/, the official Python package site)\n"
                "  Size     : about 440MB\n"
                "  Details  : names, purposes and licenses are in requirements.txt and THIRD_PARTY_LICENSES.md\n"
                "  Saved to : ",
            )
            + str(ENV)
        )
        if not yes(t("ダウンロードしますか？", "Download them?"), True):
            raise SetupError(t("依存パッケージが無いと Locohane は動きません。", "Locohane does not run without the packages."))
    print(t("依存パッケージを入れています（数分かかります）…", "Installing the packages (this takes a few minutes)..."))
    source = ["--no-index", "--find-links", WHEELS] if offline else []
    run([ENV_PYTHON, "-m", "pip", "install", "-q", *source, "-r", requirements], temp=TEMP)
    DONE.write_text(digest, encoding="utf-8")


def get_models(python: Path, offline: bool) -> None:
    """無い AI モデルを、説明して同意を得てから取得する（通信しないときは、無いことだけを知らせる）。"""
    models = (
        (
            PROJECT_ROOT / "models" / "embedding" / "granite-embedding-97m-multilingual-r2" / "onnx" / "model.onnx",
            t(
                "ナレッジ（社内文書の意味検索）用の AI モデル\n"
                "  名前     : Granite Embedding 97M Multilingual R2（IBM 作、Apache 2.0）\n"
                "  何か     : 文章の意味を数値に変えて、似た文書を探せるようにするもの。CPU で動きます\n"
                "  入手元   : https://huggingface.co/ibm-granite/granite-embedding-97m-multilingual-r2\n"
                "  大きさ   : 約 415MB",
                "AI model for Knowledge (semantic search of documents)\n"
                "  Name     : Granite Embedding 97M Multilingual R2 (by IBM, Apache 2.0)\n"
                "  What     : turns text into numbers so that similar documents can be found. Runs on the CPU\n"
                "  From     : https://huggingface.co/ibm-granite/granite-embedding-97m-multilingual-r2\n"
                "  Size     : about 415 MB",
            ),
            ["tools/download_embedding_model.py", "--revision", EMBEDDING_REVISION],
        ),
        (
            PROJECT_ROOT / "models" / "vision" / "sam2.1-hiera-small" / "vision_encoder_fp16.onnx_data",
            t(
                "写真から 3D モデルを作る（3d-model-create）ための AI モデル 2 つ\n"
                "  名前     : Depth Anything 3 Base（ByteDance 作）と SAM 2.1 small（Meta 作）。どちらも Apache 2.0\n"
                "  何か     : 前者は写真から奥行きとカメラの位置を、後者は物の輪郭を求めるもの。CPU で動きます\n"
                "  入手元   : 開発元のものを第三者が変換した版です（中身は SHA-256 で固定しています）\n"
                "             https://huggingface.co/lachiewelsh/image-complex-da3 （個人の公開）\n"
                "             https://huggingface.co/onnx-community/sam2.1-hiera-small-ONNX\n"
                "  大きさ   : 約 310MB",
                "Two AI models for making 3D models from photos (3d-model-create)\n"
                "  Name     : Depth Anything 3 Base (by ByteDance) and SAM 2.1 small (by Meta), both Apache 2.0\n"
                "  What     : the first finds depth and camera positions, the second finds outlines. They run on the CPU\n"
                "  From     : versions converted by third parties (the contents are pinned by SHA-256)\n"
                "             https://huggingface.co/lachiewelsh/image-complex-da3 (published by an individual)\n"
                "             https://huggingface.co/onnx-community/sam2.1-hiera-small-ONNX\n"
                "  Size     : about 310 MB",
            ),
            ["tools/download_vision_models.py"],
        ),
    )
    for marker, description, command in models:
        if marker.is_file():
            continue
        print("\n" + description)
        if offline:
            print(t("  → 一式に入っていないので、この機能は使えません（後から models フォルダへコピーすれば使えます）。", "  -> Not in this kit, so this feature is not available (copy it into the models folder later to use it)."))
        elif yes(t("ダウンロードしますか？（後からでも setup.bat で入れられます）", "Download? (You can also do this later with setup.bat)"), False):
            run([python, *command], temp=TEMP)


def main() -> int:
    print(t("=== Locohane 初期セットアップ ===", "=== Locohane setup ==="))
    offline = WHEELS.is_dir()
    current = python_env_dir()
    take_over(PROJECT_ROOT)
    own = current and current != OUR_PYTHON_DIR and works(Path(current) / "Scripts" / "python.exe")
    if own:
        python = Path(current) / "Scripts" / "python.exe"
        print(t(f"python_env.bat に書かれている Python を使います: {current}", f"Using the Python in python_env.bat: {current}"))
    else:
        if len(str(PROJECT_ROOT)) > MAX_ROOT:
            raise SetupError(
                t(
                    f"フォルダの場所が長すぎます（{len(str(PROJECT_ROOT))} 文字。{MAX_ROOT} 文字まで）。C:\\Locohane のような短い場所へ移してください。",
                    f"The folder path is too long ({len(str(PROJECT_ROOT))} characters, the limit is {MAX_ROOT}). Move it to a short path such as C:\\Locohane.",
                )
            )
        if not BASE_PYTHON.is_file():
            raise SetupError(t("runtime\\python がありません。setup.bat から実行してください。", "runtime\\python is missing. Run setup.bat."))
        if offline and (PROJECT_ROOT / MANIFEST).is_file():
            check_kit()
        add_msvc_runtime(BASE_PYTHON.parent, TEMP)
        install_packages(offline)
        write_python_env_bat()
        python = ENV_PYTHON
    get_models(python, offline)
    return subprocess.run([str(python), str(PROJECT_ROOT / "tools" / "configure_locohane.py")], cwd=PROJECT_ROOT).returncode


if __name__ == "__main__":
    sys.exit(main_guard(main))
