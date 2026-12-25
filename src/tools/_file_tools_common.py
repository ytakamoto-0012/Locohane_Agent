"""read_tool/glob_tool/grep_tool/json_query が共有する、ローカルファイルシステム
読込・検索の純粋ヘルパー。

src/memory.py と同じ契約: src/ui・パスメモリー・作業ディレクトリ解決には
一切依存しない。呼び出し元（各ツールファイル）が解決済みの絶対パスを渡す
前提で、ツール本体側は ValueError を "エラー: ..." 形式の文字列へ変換する
薄いラッパーに徹する。
"""

from __future__ import annotations

import codecs
import difflib
import locale
import os
import re
import stat
from collections.abc import Iterator
from pathlib import Path

# 巨大ファイルの逐次読みで、1行がこれより長ければ残りを読み捨てる（改行の無い
# GB 級のファイルで1行をまるごとメモリへ載せないため）。
STREAM_MAX_LINE_CHARS = 10000
_STREAM_ENCODING_PROBE_BYTES = 1024 * 1024
# 文字コードの見本を探す範囲と、集める「ASCII 以外を含む塊」の数（detect_stream_encoding）。
_STREAM_ENCODING_MAX_SCAN_BYTES = 64 * 1024 * 1024
_STREAM_ENCODING_NON_ASCII_SAMPLES = 4
# 見本 1MB あたりに許す不正なバイト列の数（detect_stream_encoding）。
_STREAM_ENCODING_TOLERATED_ERRORS = 3


def _candidate_encodings() -> tuple[str, ...]:
    """read_text_with_fallback と同じ順序のエンコーディング候補。"""
    return tuple(dict.fromkeys(("utf-8", locale.getencoding(), "cp932")))


def bom_encoding(data: bytes) -> str | None:
    """UTF-16 の BOM で始まるデータの文字コード（メモ帳の「UTF-16」、PowerShell 5 の `>`、Excel の「Unicode テキスト」）。

    cp932 は UTF-16 の多くをエラー無しで読めて文字化けに気付けないため、他の候補より先に調べる。
    復号した本文の先頭には BOM（U+FEFF）が残る（書き戻しで BOM を保つため）。UTF-32 は対象外。
    """
    if data.startswith(codecs.BOM_UTF32_LE):
        return None
    if data.startswith(codecs.BOM_UTF16_LE):
        return "utf-16-le"
    if data.startswith(codecs.BOM_UTF16_BE):
        return "utf-16-be"
    return None


def text_encodings_for(data: bytes) -> tuple[str, ...]:
    """data を本文として読むときに順に試す文字コード。"""
    bom = bom_encoding(data)
    return (bom,) if bom else _candidate_encodings()


def format_size(size_bytes: int) -> str:
    """バイト数を "1.2 GB" のような短い表記にする（ツール結果の文言用）。"""
    size = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def normalize_glob(pattern: str) -> str:
    """glob を `/` 区切りにそろえ、`.` と空の区切り（`./a`・`a/./b`・`a//b`）を除く。

    pathlib の glob はこれらを読み飛ばすため、LLM が書きがちな `./*/ocr_md/*.md` でも一致した。
    相対パスの正規表現で比べるとき（glob_regex）に、同じ一致にそろえる。
    """
    parts = [p for p in pattern.replace("\\", "/").split("/") if p not in ("", ".")]
    return "/".join(parts)


def glob_regex(pattern: str) -> re.Pattern[str]:
    """`/` 区切りの glob（`**` は0個以上のフォルダ）を、基準フォルダからの相対パス（`/` 区切り）に当てる正規表現にする。

    `**/tests/*.py` は `tests/a.py` にも `pkg/tests/a.py` にも一致する。Windows では大文字小文字を区別しない
    （pathlib の glob と同じ判定）。pattern は normalize_glob 済みであること。
    """
    out: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:[^/]*/)*")
            i += 3
            continue
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        c = pattern[i]
        if c == "*":
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[" and pattern.find("]", i + 2) != -1:
            j = pattern.find("]", i + 2)
            inner = pattern[i + 1 : j].replace("\\", "\\\\")
            if inner.startswith("!"):
                inner = "^" + inner[1:]
            elif inner.startswith("["):  # glob_variants が作る `[[]`（ただの `[`）
                inner = "\\" + inner
            out.append("[" + inner + "]")
            i = j + 1
            continue
        else:
            out.append(re.escape(c))
        i += 1
    try:
        return re.compile("".join(out) + r"\Z", re.IGNORECASE if os.name == "nt" else 0)
    except re.error as e:  # `[z-a]` 等。re.error は ValueError ではなく、呼び出し側で捕まらない
        raise ValueError(f"Invalid glob pattern '{pattern}': {e}") from e


_BRACE_GROUP_RE = re.compile(r"\{([^{}]+)\}")


def expand_braces(pattern: str) -> list[str]:
    """globパターン中の `{a,b,c}` をシェル同様の選択展開として複数パターンへ展開する。

    `pathlib.Path.glob` はブレース展開を解釈せず `{`/`}` を単なるリテラル文字と
    扱うため、`*.{jpg,jpeg,png}` のようなLLMが書きがちなパターンが常に0件に
    なってしまう問題への対応(braceが無ければ元のパターンのみを1件で返す)。
    """
    match = _BRACE_GROUP_RE.search(pattern)
    if not match:
        return [pattern]
    prefix, options, rest = pattern[: match.start()], match.group(1).split(","), pattern[match.end() :]
    # 組み合わせた全体をもう一度展開する（_BRACE_GROUP_RE は一番内側の括弧に一致するので、入れ子の外側が残る）。
    return list(dict.fromkeys(x for opt in options for x in expand_braces(f"{prefix}{opt}{rest}")))


def glob_variants(pattern: str) -> list[str]:
    """pattern をブレース展開し、`[` を含むものには `[` をただの文字とみなしたパターンも足す。

    `report[1].pdf`（ブラウザーが重複したダウンロードに付ける名前）のような実在のファイル名をそのまま渡すと、
    `[1]` が「1 という1文字」と解釈されて一致せず、「ファイルが無い」と誤って結論させていた。
    """
    expanded = expand_braces(pattern)
    return list(dict.fromkeys([*expanded, *(p.replace("[", "[[]") for p in expanded)]))


def split_text_lines(text: str) -> list[str]:
    """改行を \\n にそろえた本文を行に分ける（\\r\\n・\\r・\\n だけを区切りとする）。

    Read の全体読み・逐次読み（iter_text_lines）・Glob の total_lines・Grep の行番号を
    同じ数え方にそろえるための共通実装。str.splitlines() はフォームフィード（\\x0c）や
    U+2028 等でも区切るため、逐次読みと行番号がずれ、Grep の行番号で offset を指定すると
    別の行を読んでいた。
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text:
        return []
    lines = text.split("\n")
    if text.endswith("\n"):
        lines.pop()
    return lines


def _decode_errors(encoding: str, data: bytes) -> int:
    """data を encoding でデコードしたときの不正なバイト列の数。

    途中から切り出した塊でも判定できるよう、先頭の数バイトずらしも試して最も少ない数を返す。
    """
    best: int | None = None
    for skip in range(4):
        text = codecs.getincrementaldecoder(encoding)(errors="replace").decode(data[skip:], final=False)
        errors = text.count("�")
        best = errors if best is None else min(best, errors)
        if best == 0:
            break
    return best or 0


def detect_stream_encoding(path: Path) -> str | None:
    """巨大ファイルを逐次読みするときのエンコーディングを、全体を読まずに決める。

    read_text_with_fallback と同じ候補・順序で、見本をほぼ正しくデコードできた最初の
    ものを返す。見本は先頭 1MB に加え、ASCII 以外を含む 1MB の塊を、合計
    _STREAM_ENCODING_MAX_SCAN_BYTES まで先頭から探して集める（先頭が ASCII だけの
    Shift-JIS の CSV やログを UTF-8 と誤認し、後半の日本語を置換文字にしていたため）。
    不正なバイトが見本 1MB あたり _STREAM_ENCODING_TOLERATED_ERRORS 個までなら許す
    （UTF-8 のログに壊れたバイトが1つ混ざっただけで、ファイル全体を読めなくしないため。
    別の文字コードの文書を UTF-8 として読むと、不正なバイトは桁違いに多く出る）。
    どれでも読めなければ None。
    """
    samples: list[bytes] = []
    non_ascii_found = 0
    scanned = 0
    with open(path, "rb") as f:
        while scanned < _STREAM_ENCODING_MAX_SCAN_BYTES:
            chunk = f.read(_STREAM_ENCODING_PROBE_BYTES)
            if not chunk:
                break
            scanned += len(chunk)
            if not samples:
                samples.append(chunk)
            elif not chunk.isascii():
                samples.append(chunk)
            if not chunk.isascii():
                non_ascii_found += 1
                if non_ascii_found >= _STREAM_ENCODING_NON_ASCII_SAMPLES:
                    break
    for encoding in text_encodings_for(samples[0] if samples else b""):
        try:
            codecs.lookup(encoding)
        except LookupError:
            continue
        sampled_mb = sum(len(sample) for sample in samples) / (1024 * 1024)
        tolerated = max(1, round(_STREAM_ENCODING_TOLERATED_ERRORS * sampled_mb))
        if sum(_decode_errors(encoding, sample) for sample in samples) <= tolerated:
            return encoding
    return None


def iter_text_lines(path: Path, encoding: str, max_line_chars: int = STREAM_MAX_LINE_CHARS) -> Iterator[str]:
    """テキストファイルを1行ずつ逐次読みする（改行は含めない）。

    改行の扱いは read_text_with_fallback と同じく \\r\\n・\\r・\\n を行区切りとする。
    先頭部分で決めたエンコーディングで後半が読めない場合に止まらないよう、
    デコードできないバイトは置換文字にする。max_line_chars を超える行は
    そこで切り、末尾に "…" を付けて残りを読み捨てる。
    """
    # 先頭の BOM は本文に含めない（1行目が `^...` に一致しなくなるため）
    if encoding == "utf-8":
        encoding = "utf-8-sig"
    elif encoding in ("utf-16-le", "utf-16-be"):
        encoding = "utf-16"
    with open(path, encoding=encoding, errors="replace", newline=None) as f:
        while True:
            line = f.readline(max_line_chars)
            if not line:
                return
            if line.endswith("\n"):
                yield line[:-1]
                continue
            # 行が長すぎて途中で切れた（またはファイル末尾で改行が無い）。
            rest = f.readline(max_line_chars)
            if not rest:
                yield line
                return
            if rest == "\n":  # ちょうど max_line_chars 文字の行（切っていない）
                yield line
                continue
            while rest and not rest.endswith("\n"):
                rest = f.readline(max_line_chars)
            yield line + "…"


_LINK_REPARSE_TAGS = frozenset(
    {getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C), getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)}
)


def is_link_dir(entry: os.DirEntry) -> bool:
    """ディレクトリのエントリがシンボリックリンクかジャンクションか。

    Python 3.11 の os.walk・pathlib の "**" はジャンクションを普通のフォルダとして
    たどるため、循環するジャンクションがあると延々と潜り続ける。再帰走査では
    これらに入らない。OneDrive のオンデマンドフォルダ等もリパースポイントだが、
    中身は実体のあるフォルダなので、タグで見分けてリンクだけを除く。
    """
    try:
        if entry.is_symlink():
            return True
        return getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", 0) in _LINK_REPARSE_TAGS
    except OSError:
        return True


def is_link_path(path: str) -> bool:
    """is_link_dir のパス版（os.walk のように DirEntry が無い走査で使う）。"""
    try:
        st = os.lstat(path)
    except OSError:
        return True
    return stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) in _LINK_REPARSE_TAGS


def read_text_with_fallback(path: Path) -> str:
    """UTF-8 で読めなければ OS の ANSI コードページ（日本語版 Windows なら cp932、英語版なら cp1252 等）、
    CP932（Shift-JIS系）の順にフォールバックして読む。どれでも読めなければ UnicodeDecodeError を送出する。

    ANSI コードページを CP932 より先に試すのは、cp1252 の文書（"Größe" 等）の多くが CP932 としても
    エラーなく読めてしまい、文字化けに気付けないため。逆に Shift-JIS の日本語は句読点・括弧の先頭
    バイト 0x81 が cp1252 に無いため、英語版 Windows でも多くは CP932 へ進んで正しく読める。
    UTF-16 の BOM があれば UTF-16 として読む（bom_encoding）。"""
    data = path.read_bytes()
    error: UnicodeDecodeError | None = None
    for encoding in text_encodings_for(data):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError as e:
            error = error or e
        except LookupError:
            continue
    else:
        raise error or UnicodeDecodeError("utf-8", data, 0, len(data), "undecodable")
    # 先頭の BOM は本文に含めない（JSON として読めない・1行目が `^...` に一致しない等の原因になる）
    text = text.removeprefix("\ufeff")
    # Path.read_text と同じく改行を \n にそろえる（universal newlines）。
    return text.replace("\r\n", "\n").replace("\r", "\n")


def looks_binary(path: Path) -> bool:
    """先頭1024バイトに NUL バイトが含まれるかでバイナリらしさを判定する。

    UTF-16 のテキストは英数字が NUL を含むため、BOM があるものは復号した文字の制御文字で判定する。
    """
    try:
        with open(path, "rb") as f:
            chunk = f.read(1024)
        encoding = bom_encoding(chunk)
        if encoding:
            text = chunk.decode(encoding, errors="replace")
            return any(c < " " and c not in "\t\n\r\f\v" for c in text)
        return b"\x00" in chunk
    except OSError:
        return False


def suggest_similar_dir(path: Path) -> str:
    """存在しないディレクトリパスに対し、実在する近い候補をヒント文字列として返す。

    ローカルLLMがパスを記憶から手打ちで組み立て直した際にスペルミス・余分な
    空白・区切り文字の欠落を起こし、同じ失敗を繰り返すケースへの対策。
    実在する最も近い祖先ディレクトリまで遡り、そこから先の欠けている
    ディレクトリ名に似たものが兄弟ディレクトリの中にないか探す。

    Args:
        path: 存在しなかったディレクトリパス（解決済みの絶対パスを渡すこと）。

    Returns:
        候補が見つかればエラーメッセージに追記できる短いヒント文字列
        （先頭に半角スペース付き）。見つからなければ空文字列。
    """
    target = path
    ancestor = target
    while not ancestor.exists() and ancestor != ancestor.parent:
        ancestor = ancestor.parent
    if not ancestor.is_dir() or ancestor == target:
        return ""

    remainder = target.relative_to(ancestor)
    if not remainder.parts:
        return ""
    missing_name = remainder.parts[0]

    try:
        siblings = [child.name for child in ancestor.iterdir() if child.is_dir()]
    except OSError:
        return ""

    close = difflib.get_close_matches(missing_name, siblings, n=1, cutoff=0.5)
    if not close:
        return ""

    suggested = ancestor / close[0]
    return (
        f" Did you mean {suggested}?"
        " Do not rebuild paths from memory or guesswork; copy the string in the previous tool result "
        " or the path_memory @N as is."
    )
