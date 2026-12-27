"""インターネットにつながらない PC へ持ち込む一式を作る（make_offline_kit.bat から起動する）。

できるもの（dist/Locohane-<版>-offline/）:

    はじめにお読みください.txt / README.txt
    Locohane_Agent/        アプリ（APP_ITEMS にあるものだけ。.env・会話・設定などこの PC のデータは入らない）
      runtime/python/      Python 本体（公式の NuGet 版 + Visual C++ ランタイムの DLL）
      offline/wheels/      依存パッケージ
      offline/CONTENTS.md  中身の一覧（名前・版・ライセンス・入手元）
      models/              AI モデル（ナレッジ用・写真から3D用）
      SHA256SUMS.txt       全ファイルの SHA-256（setup.bat が、コピーで壊れていないか確かめる）

持ち込んだ先では setup.bat を実行する。通信は、このプログラムを動かす PC でだけ行う。
git・npm・bash は使わない（GitHub からダウンロードした ZIP を展開したフォルダで、そのまま動く）。
"""

from __future__ import annotations

import argparse
import shutil
import sys
import zipfile
from email.parser import Parser
from pathlib import Path

from _setup_common import EMBEDDING_REVISION, PROJECT_ROOT, SetupError, add_msvc_runtime, main_guard, run, t, write_manifest, yes

# 一式に入れるもの（直下の名前）。この PC のデータや秘密（.env・data/・python_env.bat・.mcp.json 等）が混ざらないよう、
# 除くものではなく入れるものを並べる。直下に新しいファイルを足したら、ここか NOT_PACKED のどちらかに足す（テストが確かめる）。
APP_ITEMS = (
    ".env.example", ".locohane", ".mcp.json.example", "CHANGELOG.md", "LICENSE", "README.en.md", "README.md", "README_DETAIL.en.md",
    "README_DETAIL.md", "SETUP_README.md", "THIRD_PARTY_LICENSES.md", "VERSION", "admin", "admin.bat", "agents", "app.bat", "app.py", "config.ini", "docs",
    "evals", "make_offline_kit.bat", "mcp_server", "mcp_server.bat", "public", "python_env.bat.example", "requirements.txt", "setup.bat",
    "skills", "src", "system_prompt", "tools",
)  # fmt: skip
# 開発にだけ使うもの。
NOT_PACKED = (".claude", ".gitattributes", ".gitignore", ".qwen", ".vscode", "CLAUDE.md", "QWEN.md", "frontend", "issue", "pytest.ini", "tests")
DIST = PROJECT_ROOT / "dist"
WORK = DIST / "_work"
# (フォルダ, 取得するプログラム, 引数, 質問で見せる名前, CONTENTS.md の行)
MODELS = (
    (
        "models/embedding/granite-embedding-97m-multilingual-r2",
        "tools/download_embedding_model.py",
        ["--revision", EMBEDDING_REVISION],
        t("3. ナレッジ用の AI モデル（約 415MB）", "3. AI model for Knowledge (about 415 MB)"),
        (f"| Granite Embedding 97M Multilingual R2 (IBM) | {EMBEDDING_REVISION[:12]} | Apache-2.0 | https://huggingface.co/ibm-granite/granite-embedding-97m-multilingual-r2 |",),
    ),
    (
        "models/vision",
        "tools/download_vision_models.py",
        [],
        t("4. 写真から 3D モデルを作る AI モデル（約 310MB）", "4. AI models for making 3D models from photos (about 310 MB)"),
        (
            "| Depth Anything 3 Base (ByteDance), ONNX | 86417310dfa2 | Apache-2.0 | https://huggingface.co/lachiewelsh/image-complex-da3 |",
            "| SAM 2.1 hiera small (Meta), ONNX | e0218acf80c8 | Apache-2.0 | https://huggingface.co/onnx-community/sam2.1-hiera-small-ONNX |",
        ),
    ),
)

PLAN_JA = """
=== オフライン用の一式を作ります ===

この PC で次のものをダウンロードし、1 つのフォルダにまとめます（手元にあるものは使い回します）。
3 と 4 の AI モデルは、入れるかどうかをこの後で選べます。

  1. 依存パッケージ（Locohane が使う部品のプログラム約 190 個、約 440MB）
       入手元: PyPI https://pypi.org/ （Python の公式の配布サイト）
  2. Microsoft Visual C++ ランタイムの DLL（約 2MB。AI モデルを動かす部品が使う、Microsoft 作の共通部品）
       入手元: PyPI の msvc-runtime（第三者がまとめたもの。中身は SHA-256 で固定）
  3. ナレッジ用の AI モデル Granite Embedding 97M（IBM 作、Apache 2.0、約 415MB）
       入手元: https://huggingface.co/ibm-granite/granite-embedding-97m-multilingual-r2
  4. 写真から 3D モデルを作る AI モデル（Apache 2.0、合計約 310MB。中身は SHA-256 で固定）
       Depth Anything 3 Base（ByteDance 作。個人が変換した版）: https://huggingface.co/lachiewelsh/image-complex-da3
       SAM 2.1 small（Meta 作。変換版）: https://huggingface.co/onnx-community/sam2.1-hiera-small-ONNX

推論サーバー（llama.cpp など）と LLM は入りません。持ち込む先で別に用意してください。
"""
PLAN_EN = """
=== Making the offline kit ===

The following is downloaded on this PC and put into one folder (files already here are reused).
You can choose next whether to include the AI models (3 and 4).

  1. Packages used by Locohane (about 190, about 440 MB)
       From: PyPI https://pypi.org/ (the official Python package site)
  2. Microsoft Visual C++ runtime DLLs (about 2 MB, needed to run the AI models)
       From: msvc-runtime on PyPI (packed by a third party, pinned by SHA-256)
  3. AI model for Knowledge: Granite Embedding 97M (by IBM, Apache 2.0, about 415 MB)
       From: https://huggingface.co/ibm-granite/granite-embedding-97m-multilingual-r2
  4. AI models for making 3D models from photos (Apache 2.0, about 310 MB, pinned by SHA-256)
       Depth Anything 3 Base (by ByteDance, converted by an individual): https://huggingface.co/lachiewelsh/image-complex-da3
       SAM 2.1 small (by Meta, converted): https://huggingface.co/onnx-community/sam2.1-hiera-small-ONNX

The LLM server (such as llama.cpp) and the LLM are not included. Prepare them separately on the other PC.
"""
README_JA = """Locohane {version} オフライン用の一式

■ 使い方（インターネットは不要。管理者権限も不要）
1. このフォルダを丸ごと、使う PC の短い場所（例: C:\\Locohane）へコピーします。
   USB メモリーやネットワーク上のフォルダに置いたままでは使えません。
2. ウイルス対策ソフトで、コピーしたフォルダをスキャンします。
3. Locohane_Agent の中の setup.bat をダブルクリックし、質問に答えます（数分かかります）。
4. 推論サーバー（llama.cpp など）を起動してから、admin.bat をダブルクリックします。

■ 前の版から入れ替えるとき
1. Locohane を終了し、今の Locohane_Agent フォルダの名前を変えて残しておきます（どんな名前でもかまいません）。
2. 新しい Locohane_Agent を同じ場所に置き、setup.bat を実行します。
   どのフォルダから引き継ぐかを聞くので、番号で選びます。パスワード・AI モデル・変えた設定を引き継げます。
   会話・設定・ナレッジは隣の Locohane_Agent-Settings にあり、そのまま引き継がれます（消さないでください）。

■ 必要なもの
64bit の Windows 10 / 11、空き容量 約 5GB。推論サーバーと LLM は、この一式に入っていません。

くわしい説明（入力すること・困ったとき）: Locohane_Agent\\SETUP_README.md
中身の一覧（名前・ライセンス・入手元）: Locohane_Agent\\offline\\CONTENTS.md
"""
README_EN = """Locohane {version} offline kit

* How to use (no Internet and no administrator rights needed)
1. Copy this whole folder to a short path on the PC (for example C:\\Locohane).
   It cannot be used from a USB drive or a network folder.
2. Scan the copied folder with your antivirus software.
3. Double-click setup.bat in Locohane_Agent and answer the questions (takes a few minutes).
4. Start the LLM server (such as llama.cpp), then double-click admin.bat.

* Replacing an older version
1. Close Locohane, then rename the current Locohane_Agent folder to keep it (any name will do).
2. Put the new Locohane_Agent in the same place and run setup.bat.
   It asks which folder to take over from. The password, the AI models and the settings you changed can be taken over.
   Conversations, settings and knowledge are in Locohane_Agent-Settings next to it and are kept (do not delete it).

* Requirements
64-bit Windows 10 / 11 and about 5 GB of free space. The LLM server and the LLM are not included.

List of contents (names, licenses, sources): Locohane_Agent\\offline\\CONTENTS.md
"""


def _skip(folder: str, names: list[str]) -> set[str]:
    """APP_ITEMS のフォルダの中で、一式に入れないもの。"""
    skipped = {n for n in names if n in ("__pycache__", ".env", "node_modules") or n.endswith((".pyc", ".part", ".log"))}
    # この PC での指示・接続先と、評価のケース・記録（開発用。実データを含むことがある）は入れない。
    where = Path(folder).relative_to(PROJECT_ROOT).as_posix()
    if where == ".locohane":
        skipped |= {n for n in names if not n.endswith(".example")}
    elif where == "evals":
        skipped |= {n for n in names if not n.endswith(".py")}
    return skipped


def pack_app(dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    missing = [n for n in APP_ITEMS if not (PROJECT_ROOT / n).exists()]
    if missing:
        raise SetupError(t("アプリのファイルが足りません。ZIP をすべて展開したフォルダで実行してください: ", "Some app files are missing. Run this in the folder where the whole ZIP was extracted: ") + ", ".join(missing))
    for name in APP_ITEMS:
        source = PROJECT_ROOT / name
        if source.is_dir():
            shutil.copytree(source, dest / name, ignore=_skip)
        else:
            shutil.copy2(source, dest / name)


def wheel_info(path: Path) -> tuple[str, str, str]:
    """wheel の (名前, 版, ライセンス)。"""
    with zipfile.ZipFile(path) as z:
        name = next(n for n in z.namelist() if n.endswith(".dist-info/METADATA") and n.count("/") == 1)
        meta = Parser().parsestr(z.read(name).decode("utf-8", "replace"), headersonly=True)
    classifiers = [c.rsplit(" :: ", 1)[-1] for c in meta.get_all("Classifier", []) if c.startswith("License ::")]
    first_line = next(iter((meta["License"] or "").strip().splitlines()), "")
    return meta["Name"], meta["Version"], (meta["License-Expression"] or ", ".join(classifiers) or first_line[:80] or "?").replace("|", "/")


def write_contents(app: Path, version: str, models: list[tuple]) -> None:
    rows = [wheel_info(p) for p in sorted((app / "offline" / "wheels").glob("*.whl"), key=lambda p: p.name.lower())]
    lines = [
        f"# Locohane {version} オフライン用の一式の中身 / Contents of the offline kit",
        "",
        "| 名前 / Name | 版 / Version | ライセンス / License | 入手元 / Source |",
        "|---|---|---|---|",
        "| Python | 3.12.10 | PSF-2.0 | https://www.nuget.org/packages/python/3.12.10 |",
        "| Microsoft Visual C++ Runtime (msvcp140*.dll) | 14.51 | Microsoft Visual C++ Redistributable | https://pypi.org/project/msvc-runtime/ |",
        *(row for model in models for row in model[4]),
        *(f"| {n} | {v} | {lic} | https://pypi.org/project/{n}/{v}/ |" for n, v, lic in rows),
        "",
    ]
    (app / "offline" / "CONTENTS.md").write_text("\n".join(lines), encoding="utf-8")


def choose_models() -> list[tuple]:
    """一式に入れる AI モデルを 1 つずつ選ぶ。"""
    print(t("AI モデルを選びます。前の版から更新するときは、前の版のモデルを引き継げるので入れなくてかまいません（n）。", "Choose the AI models. For an update you can leave them out (n), because the models of the older version can be taken over."))
    chosen = []
    for model in MODELS:
        here = t("。この PC にあるものを使います", "; the copy on this PC is used") if (PROJECT_ROOT / model[0]).is_dir() else ""
        if yes(f"  {model[3]}{here}\n  " + t("一式に入れますか？", "Include it?"), True):
            chosen.append(model)
    return chosen


def main() -> int:
    parser = argparse.ArgumentParser(description="Make the kit for a PC without the Internet.")
    parser.add_argument("--yes", action="store_true", help="Do not ask before downloading")
    parser.add_argument("--no-models", action="store_true", help="Leave out the AI models without asking")
    args = parser.parse_args()

    if sys.version_info[:2] != (3, 12):
        raise SetupError(t("make_offline_kit.bat から実行してください。", "Run make_offline_kit.bat."))
    version = (PROJECT_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    print(t(PLAN_JA, PLAN_EN))
    models = [] if args.no_models else list(MODELS) if args.yes else choose_models()
    if not args.yes and not yes(t("\nダウンロードして作りますか？", "\nDownload and make the kit?"), False):
        raise SetupError(t("何もダウンロードしていません。", "Nothing was downloaded."))

    kit = DIST / f"Locohane-{version}-offline"
    app = kit / "Locohane_Agent"
    # 途中で失敗しても、完成品に見えるフォルダを残さない。
    part = DIST / f"{kit.name}.part"
    shutil.rmtree(part, ignore_errors=True)
    app_part = part / app.name
    app_part.mkdir(parents=True)
    temp = WORK / "temp"
    builder = Path(sys.executable)

    print(t("[1/5] アプリをまとめています…", "[1/5] Packing the app..."))
    pack_app(app_part)

    print(t("[2/5] Python と Visual C++ ランタイム…", "[2/5] Python and the Visual C++ runtime..."))
    add_msvc_runtime(builder.parent, temp)
    shutil.copytree(builder.parent, app_part / "runtime" / "python", ignore=shutil.ignore_patterns("__pycache__"))

    print(t("[3/5] 依存パッケージ（数分かかります）…", "[3/5] Packages (this takes a few minutes)..."))
    wheels = app_part / "offline" / "wheels"
    run([builder, "-m", "pip", "wheel", "-q", "-r", app_part / "requirements.txt", "-w", wheels], temp=temp)
    # 持ち込んだ先と同じ条件（通信なし）で、足りないものが無いか確かめる。
    run([builder, "-m", "pip", "install", "-q", "--dry-run", "--ignore-installed", "--no-index", "--find-links", wheels, "-r", app_part / "requirements.txt"], temp=temp)

    print(t("[4/5] AI モデル…", "[4/5] AI models...") if models else t("[4/5] AI モデルは入れません", "[4/5] AI models are left out"))
    tools = WORK / "httpx"
    shutil.rmtree(tools, ignore_errors=True)
    if models:
        run([builder, "-m", "pip", "install", "-q", "--no-index", "--find-links", wheels, "--target", tools, "httpx"], temp=temp)
    for folder, script, options, *_ in models:
        if (PROJECT_ROOT / folder).is_dir():
            shutil.copytree(PROJECT_ROOT / folder, app_part / folder, ignore=shutil.ignore_patterns("*.part", "model_quint8*"))
        run([builder, app_part / script, "--dest", app_part / folder, *options], temp=temp, env={"PYTHONPATH": str(tools)}, cwd=app_part)
    shutil.rmtree(tools, ignore_errors=True)

    print(t("[5/5] 中身の一覧と検査用の値を書いています…", "[5/5] Writing the list of contents and checksums..."))
    for cache in list(app_part.rglob("__pycache__")):
        shutil.rmtree(cache, ignore_errors=True)
    write_contents(app_part, version, models)
    (part / "はじめにお読みください.txt").write_text(README_JA.format(version=version), encoding="utf-8-sig", newline="\r\n")
    (part / "README.txt").write_text(README_EN.format(version=version), encoding="utf-8-sig", newline="\r\n")
    write_manifest(app_part)

    if kit.exists():
        if (kit / "Locohane_Agent-Settings").exists():
            raise SetupError(t(f"{kit} は使用中の Locohane です。上書きしません。できた一式: {part}", f"{kit} is a Locohane in use and is not overwritten. The new kit: {part}"))
        shutil.rmtree(kit)
    part.rename(kit)
    size = sum(p.stat().st_size for p in kit.rglob("*") if p.is_file())
    print(t(f"\nできました（{size / 1e9:.1f}GB）: {kit}", f"\nDone ({size / 1e9:.1f} GB): {kit}"))
    print(
        t(
            "ウイルス対策ソフトでこのフォルダをスキャンしてから、丸ごと持ち込んでください。\n持ち込んだ先では、Locohane_Agent の中の setup.bat を実行します。",
            "Scan this folder with your antivirus software, then copy all of it to the other PC.\nThere, run setup.bat in Locohane_Agent.",
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main_guard(main))
