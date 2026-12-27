"""前の版の設定と AI モデルを、新しい版のフォルダへ引き継ぐ（setup_locohane.py が使う。標準ライブラリだけで動く）。

config.ini は版ごとに項目・説明・既定値が変わるため、丸ごとは写さない。利用者が変えた項目の値だけを、新しい config.ini の同じ項目へ書く。
「利用者が変えた項目」は、setup.bat が最初に控えておいた配布時の設定（runtime/defaults/<版>/）との違いで分かる。控えが無い版では、
版の違いによる差と区別できないので、違いを見せて利用者に選んでもらう。前の版のフォルダは変えない。
"""

from __future__ import annotations

import re
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from _setup_common import PROJECT_ROOT, ask, t, yes

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from admin import ini_catalog  # noqa: E402 - 標準ライブラリだけを使うモジュール

CONFIG = "config.ini"
TEXTS = ("public/settings/header.md", "public/settings/tab_title.md", "public/settings/welcome.md")
MODEL_FOLDERS = ("models/embedding", "models/vision")
REPORT = "runtime/take_over.txt"
DATA = "Locohane_Agent-Settings"
# 自動では引き継がないが、利用者が置いていることがあるもの。前の版だけにあれば知らせる。
OTHERS = (".locohane/settings.json", ".locohane/LOCOHANE.md", ".mcp.json", "certs", "skills/web-search/scripts/.env")
_SECRET_KEY = re.compile(r"(password|secret|api_key)$", re.IGNORECASE)
_SECRET_VALUE = re.compile(r"""(["']api_key["']\s*:\s*)(["']).*?\2""")


@dataclass(frozen=True)
class Change:
    """前の版と新しい版で違う設定 1 つ。"""

    name: str  # 表示と記録に使う名前（"[llm] main_url"、"public/settings/header.md"）
    old: str
    new: str
    key: tuple[str, str] | None = None  # config.ini の (セクション, キー)。ファイル全体なら None

    def show(self) -> str:
        old, new = self._line(self.old), self._line(self.new)
        # 長い値は、違いが始まるところの少し前から見せる。
        same = next((i for i, (a, b) in enumerate(zip(old, new)) if a != b), min(len(old), len(new)))
        start = max(0, same - 30) if max(len(old), len(new)) > 100 else 0
        return f"{self.name}\n      {t('前の版  ', 'older')}: {_cut(old, start)}\n      {t('新しい版', 'new  ')}: {_cut(new, start)}"

    def _line(self, value: str) -> str:
        if self.key and _SECRET_KEY.search(self.key[1]) and value:
            return t("（表示しません）", "(not shown)")
        return " ".join(_SECRET_VALUE.sub(r"\1\2***\2", value).split()) or t("（空）", "(empty)")


def _cut(text: str, start: int) -> str:
    return ("…" if start else "") + text[start : start + 100] + ("…" if len(text) > start + 100 else "")


def _text(path: Path) -> str:
    return path.read_bytes().decode("utf-8-sig", "replace").replace("\r\n", "\n") if path.is_file() else ""


def _version(root: Path) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", _text(root / "VERSION"))[:3])


def _defaults(root: Path) -> Path:
    """配布時の設定の控えを置くフォルダ（版ごと）。"""
    return root / "runtime" / "defaults" / (_text(root / "VERSION").strip() or "unknown")


def keep_defaults(root: Path) -> None:
    """配布時の設定を控える（最初の 1 回だけ。利用者が設定を変える前に呼ぶ）。"""
    dest = _defaults(root)
    if dest.is_dir():
        return
    part = dest.with_name(dest.name + ".part")
    shutil.rmtree(part, ignore_errors=True)
    for name in (CONFIG, *TEXTS):
        if (root / name).is_file():
            (part / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / name, part / name)
    part.rename(dest)


def _values(text: str) -> dict[tuple[str, str], str]:
    return {(k.section, k.key): k.default_value for k in ini_catalog.parse(text).keys}


def _same(a: str | None, b: str | None) -> bool:
    """空白と改行の違いを除いて同じか。"""
    return (a or "").split() == (b or "").split() and (a is None) == (b is None)


def compare(old: Path, new: Path) -> tuple[list[Change], list[str], bool]:
    """(引き継ぐ候補, 新しい版に無くなった項目, 控えと比べられたか)。"""
    base = _defaults(old)
    known = (base / CONFIG).is_file()
    before, after = _values(_text(old / CONFIG)), _values(_text(new / CONFIG))
    default = _values(_text(base / CONFIG)) if known else {}
    changes, gone = [], []
    for key, value in before.items():
        if known and _same(value, default.get(key)):
            continue  # 利用者は変えていない。新しい版の既定値を使う
        name = f"[{key[0]}] {key[1]}"
        if key not in after:
            gone.append(name)
        elif not _same(value, after[key]):
            changes.append(Change(name, value, after[key], key))
    for name in TEXTS:
        value = _text(old / name)
        if (old / name).is_file() and not _same(value, _text(new / name)) and not (known and _same(value, _text(base / name))):
            changes.append(Change(name, value, _text(new / name)))
    return changes, gone, known


def set_values(text: str, values: dict[tuple[str, str], str]) -> str:
    """config.ini の本文の、指定した項目の値だけを書き換える（説明・並び・ほかの値はそのまま）。改行は \\n。"""
    out: list[str] = []
    section = ""
    skipping = False  # 書き換えた項目の、元の値の続きの行を捨てている
    for line in text.split("\n"):
        if skipping and line.strip() and line[:1] in (" ", "\t"):
            continue
        skipping = False
        if match := ini_catalog._SECTION_RE.match(line):
            section = match.group(1)
        elif (match := ini_catalog._KEY_RE.match(line)) and (section, match.group(1)) in values:
            out.append(f"{match.group(1)} = {values[section, match.group(1)]}".rstrip())
            skipping = True
            continue
        out.append(line)
    return "\n".join(out)


def _apply(new: Path, changes: list[Change]) -> None:
    values = {c.key: c.old for c in changes if c.key}
    files = {new / c.name: c.old for c in changes if not c.key}
    if values:
        files[new / CONFIG] = set_values(_text(new / CONFIG), values)
    for path, text in files.items():
        crlf = path.is_file() and b"\r\n" in path.read_bytes()
        path.parent.mkdir(parents=True, exist_ok=True)
        # 書いている途中で止まっても、元のファイルを壊さない。
        temp = path.with_name(path.name + ".part")
        temp.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))
        temp.replace(path)


def _choose(changes: list[Change], known: bool) -> list[Change]:
    print(t(f"\n前の版で変えてあった設定（{len(changes)} 件）:", f"\nSettings changed in the older version ({len(changes)}):") if known
          else t(f"\n前の版と新しい版で違う設定（{len(changes)} 件）:", f"\nSettings that differ between the versions ({len(changes)}):"))  # fmt: skip
    for change in changes:
        print("  - " + change.show())
    if known:
        return changes if yes(t("新しい版に引き継ぎますか？", "Take them over?"), True) else []
    print(
        t(
            "\n自分で変えた設定と、版が新しくなって既定値が変わった設定が混ざっています（前の版に控えが無く、見分けられません）。\n"
            "  1: 1 つずつ選ぶ（おすすめ）\n  2: 全部、前の版の値にする\n  3: 引き継がない（新しい版の値を使う）",
            "\nThese include both your own changes and defaults that changed with the version (the older version kept no record to tell them apart).\n"
            "  1: choose one by one (recommended)\n  2: use the older value for all\n  3: take over none (use the new values)",
        )
    )
    while (answer := ask(t("番号", "Number"), "1")) not in ("1", "2", "3"):
        pass
    if answer != "1":
        return changes if answer == "2" else []
    return [c for c in changes if yes("  " + c.show() + "\n    " + t("前の版の値にしますか？", "Use the older value?"), False)]


def _only_in_old(old: Path, new: Path) -> list[str]:
    names = [n for n in OTHERS if (old / n).exists() and not (new / n).exists()]
    for folder in ("skills", "agents"):
        if (old / folder).is_dir():
            names += [f"{folder}/{p.name}" for p in sorted((old / folder).iterdir()) if p.name != "__pycache__" and not (new / folder / p.name).exists()]
    return names


def take_over_settings(old: Path, new: Path) -> None:
    """config.ini の変えた項目と、画面の文言（header.md・tab_title.md・welcome.md）を引き継ぎ、記録を残す。"""
    report = new / REPORT
    changes, gone, known = compare(old, new)
    taken = _choose(changes, known) if changes else []
    _apply(new, taken)
    lines = [t(f"前の版: {old}", f"Older version: {old}")]
    if changes:
        lines += ["", t("引き継いだ設定:", "Taken over:"), *("  " + c.show() for c in taken)]
        lines += ["", t("引き継がなかった設定（新しい版の値を使用）:", "Not taken over (the new values are used):"), *("  " + c.show() for c in changes if c not in taken)]
        print(t(f"設定を {len(taken)} 件引き継ぎました。", f"{len(taken)} settings were taken over."))
    # 前の版のフォルダの中を指す設定（証明書など）は、ファイルも移さないと動かない。
    missing = [f"{c.name} = {c.old}" for c in taken if c.key and "\n" not in c.old and re.search(r"[\\/]", c.old) and "://" not in c.old and (old / c.old.strip()).exists() and not (new / c.old.strip()).exists()]  # fmt: skip
    for title, names in (
        (t("新しい版で無くなった項目（引き継げません。CHANGELOG.md の「移行時の注意」を見てください）:", "Items that no longer exist (cannot be taken over; see CHANGELOG.md):"), gone),
        (t("設定が指しているファイルが、新しいフォルダにありません。前の版からコピーしてください:", "These settings point to files that are not in the new folder. Copy them from the older version:"), missing),
        (t("前の版だけにあるもの（自動では引き継ぎません。使っていれば手でコピーしてください）:", "Only in the older version (not taken over; copy them by hand if you use them):"), _only_in_old(old, new)),
    ):
        if names:
            block = [title, *(f"  - {n}" for n in names)]
            print("\n" + "\n".join(block))
            lines += ["", *block]
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(t(f"\n引き継ぎの記録: {report}", f"\nRecord: {report}"))


def _used(folder: Path) -> float:
    return max((folder / n).stat().st_mtime for n in (CONFIG, ".env") if (folder / n).is_file())


def _problem(folder: Path, root: Path) -> str:
    """folder から引き継げない理由（引き継げるなら空）。"""
    if not ((folder / "app.py").is_file() and (folder / CONFIG).is_file()):
        return t("Locohane のフォルダではありません（app.py と config.ini がありません）。", "This is not a Locohane folder (no app.py and config.ini).")
    if folder.resolve() == root.resolve():
        return t("これは新しいほうのフォルダです。前に使っていたフォルダを指定してください。", "This is the new folder. Choose the folder you used before.")
    if _version(folder) > _version(root):
        return t("このフォルダのほうが新しい版なので、引き継げません。", "That folder is a newer version, so it cannot be taken over.")
    return ""


def candidates(root: Path) -> list[Path]:
    """隣にある、同じか前の版のフォルダ（名前は問わない）。新しい版・最近使った順。"""
    found = [d for d in root.parent.iterdir() if d.is_dir() and not _problem(d, root)]
    return sorted(found, key=lambda d: (_version(d), _used(d)), reverse=True)


def ask_source(root: Path) -> Path | None:
    """どのフォルダから引き継ぐかを聞く。はじめて使う（引き継がない）なら None。"""
    found = candidates(root)
    print(t("\n前に使っていた Locohane から、パスワード・AI モデル・設定を引き継げます。", "\nThe password, AI models and settings can be taken over from the Locohane you used before."))
    for i, folder in enumerate(found, 1):
        used = datetime.fromtimestamp(_used(folder)).strftime("%Y-%m-%d")
        version = _text(folder / "VERSION").strip() or "?"
        print(t(f"  {i}: {folder.name}（版 {version}、設定の日付 {used}）", f"  {i}: {folder.name} (version {version}, settings dated {used})"))
    print(t("  0: 引き継がない（はじめて使う）", "  0: do not take over (first use)"))
    print(t("  ほかの場所にあるときは、そのフォルダをこの画面へドラッグするか、場所を入力してください。", "  If it is somewhere else, drag the folder onto this window or type its path."))
    while True:
        answer = ask(t("番号またはフォルダの場所", "Number or folder path"), "1" if found else "0").strip().strip('"')
        if answer == "0":
            return None
        if answer.isdecimal() and 1 <= int(answer) <= len(found):
            return found[int(answer) - 1]
        folder = Path(answer)
        if not folder.is_absolute():
            folder = root.parent / folder
        problem = _problem(folder, root)
        if not problem:
            return folder
        print("  " + problem)


def take_over(root: Path) -> None:
    """前に使っていたフォルダを聞き、パスワード（.env）・AI モデル・設定のうち、ここに無いものを引き継ぐ。聞くのは 1 回だけ。"""
    keep_defaults(root)
    report = root / REPORT
    if report.is_file():
        return
    old = ask_source(root)
    if old is None:
        report.write_text(t("引き継ぎなし\n", "Nothing was taken over\n"), encoding="utf-8")
        return
    pairs = [(old / n, root / n) for n in (".env", *MODEL_FOLDERS)]
    # 会話・設定・ナレッジは隣のフォルダにある。前の版が別の場所にあったときは、それも新しいフォルダの隣へ写す。
    pairs.append((old.parent / DATA, root.parent / DATA))
    pairs = [(source, dest) for source, dest in pairs if source.exists() and not dest.exists()]
    if pairs:
        print(t("\nコピーできるもの:", "\nCan be copied:"))
        for source, _ in pairs:
            print("  - " + (DATA + t("（会話・設定・ナレッジ）", " (conversations, settings, knowledge)") if source.name == DATA else source.relative_to(old).as_posix()))
        if yes(t("コピーして引き継ぎますか？（前のフォルダは変わりません。前の Locohane は終了しておいてください）", "Copy them? (the old folder is not changed; close the old Locohane first)"), True):
            for source, dest in pairs:
                dest.parent.mkdir(parents=True, exist_ok=True)
                # 途中で止まっても、そろっているように見えるものを残さない。
                part = dest.with_name(dest.name + ".part")
                if source.is_file():
                    shutil.copy2(source, part)
                else:
                    shutil.rmtree(part, ignore_errors=True)
                    shutil.copytree(source, part)
                part.rename(dest)
    take_over_settings(old, root)
