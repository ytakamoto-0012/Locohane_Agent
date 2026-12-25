"""provide_download ツール。"""

from __future__ import annotations

from langchain_core.tools import tool
from pathlib import Path
import json
import logging

from .. import skill_drafts
from . import _state
from ._path_memory_helpers import _resolve_path_memory_token
from ._workdir import _foreign_tmp_dir_error, _resolve_workdir

logger = logging.getLogger(__name__)


def download_access_error(path: Path) -> str | None:
    """path をチャットのダウンロード・画像として出してよいか。出せなければ "Error: ..." の文字列。

    他セッションの `_tmp_<…>` と、会話のユーザーが読めない他ユーザーのドラフト・メモリーは出さない。
    provide_download と、ツール結果の output_path(s) から添付を作る app.py の両方が使う（ツール結果の
    JSON はどのツールでも書けるため、app.py 側でも同じ判定をしないと provide_download の検査を迂回できた）。
    """
    return _foreign_tmp_dir_error(path) or skill_drafts.access_error(
        path, "read", _state._LLM_CONFIG, skill_drafts.current_draft_user()
    )


@tool
def provide_download(file_paths: list[str]) -> str:
    """Offer existing files in the chat as download buttons.

    Use it when you want the user to be able to download uploaded files, existing files found with
    Read/Glob etc., or files generated in earlier work again. Like Read, it does not restrict paths
    (any absolute path on the local file system can be specified, except other sessions'
    `_tmp_<created time>_<short ID>` folders, which cannot be offered). If several are specified,
    the download buttons are shown together in one message (for just one file, pass a list with one
    entry).

    Args:
        file_paths: A list of absolute paths of the files to offer for download
            (relative paths are resolved against the session's working directory; `@N` allowed).

    Returns:
        On success: a JSON string of the form {"output_paths": ["...", ...]}
            (download buttons are shown together in the chat automatically).
        If even one file is not found, it returns an "Error: ..." string
            (no partial success).
    """
    resolved: list[Path] = []
    if not file_paths:
        return "Error: file_paths is empty. Pass the paths of the files to offer."
    for file_path in file_paths:
        raw, token_error = _resolve_path_memory_token(file_path)
        if token_error:
            return f"Error: {token_error}"
        path = Path(raw)
        if not path.is_absolute():
            path = _resolve_workdir() / path
        path = path.resolve()
        tmp_error = download_access_error(path)
        if tmp_error:
            return tmp_error
        if not path.is_file():
            return f"Error: file not found: {file_path}"
        resolved.append(path)
    logger.info("provide_download: %s", resolved)
    return json.dumps({"output_paths": [str(p) for p in resolved]}, ensure_ascii=False)
