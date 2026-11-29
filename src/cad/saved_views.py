"""3D ビューアの「保存した設定」（視点とゼブラの光源・縞の設定に名前を付けたもの）の保存先。

ビューアの要素は会話の履歴に残らず、開いている間しか無いので、設定はビューアの外（サーバー側のユーザー別ファイル
`<[cad_viewer].views_dir>/<ユーザー>.json`）に置く。ブラウザ（CadViewerBar.tsx）は action_callback "cad_viewer_views"
（app.py → src/tools/cad_viewer.py の viewer_views）で一覧・保存・削除する。

中身（view）はブラウザが作る JSON で、サーバーは形を解釈しない（大きさと名前だけを確かめる）。位置・長さはブラウザが
保存したときのモデルの中心と半径（view.frame）とともに持ち、当てるときに今のモデルの中心と半径に直す
（frontend/src/components/cad/savedViews.ts）。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# 1 ユーザーが持てる設定の数・名前の長さ・1 件の大きさの上限（壊れた・悪意のある送信でファイルを膨らませない）。
MAX_VIEWS = 200
MAX_NAME_CHARS = 80
MAX_VIEW_BYTES = 64 * 1024

_LOCK = threading.Lock()


def _file(views_dir: Path, owner: str) -> Path:
    if not owner or owner in (".", "..") or any(c in owner for c in '\\/:*?"<>|'):
        raise ValueError(f"invalid user: {owner!r}")
    return views_dir / f"{owner}.json"


def _read(path: Path) -> list[dict[str, Any]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        # 手で壊した・書きかけのファイルでも一覧は出す（保存すると作り直す）。
        logger.warning("saved_views: could not read %s", path, exc_info=True)
        return []
    views = raw.get("views") if isinstance(raw, dict) else None
    return [v for v in views or [] if isinstance(v, dict) and isinstance(v.get("name"), str) and isinstance(v.get("view"), dict)]


def _write(path: Path, views: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.stem}_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "views": views}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _clean_name(name: Any) -> str:
    text = " ".join(str(name or "").split())
    if not text:
        raise ValueError("Enter a name for the settings.")
    if len(text) > MAX_NAME_CHARS:
        raise ValueError(f"The name is too long (up to {MAX_NAME_CHARS} characters).")
    return text


def list_views(views_dir: Path, owner: str) -> list[dict[str, Any]]:
    """owner の設定を、更新の新しい順に返す（[{name, model, updated, view}, ...]）。"""
    with _LOCK:
        views = _read(_file(views_dir, owner))
    # 続けて保存すると時刻が同じになりうるので、同じなら後に書いた（ファイルの後ろの）ものを新しいとみなす。
    order = sorted(enumerate(views), key=lambda iv: (float(iv[1].get("updated") or 0), iv[0]), reverse=True)
    return [v for _, v in order]


def save_view(views_dir: Path, owner: str, name: Any, view: Any, model: Any = "") -> list[dict[str, Any]]:
    """name で view を保存する（同じ名前があれば置き換える）。保存後の一覧を返す。

    Raises:
        ValueError: 名前が空・長すぎる、view が辞書でない・大きすぎる、数が上限に達した場合。
    """
    clean = _clean_name(name)
    if not isinstance(view, dict):
        raise ValueError("The settings are not in the expected form.")
    if len(json.dumps(view, ensure_ascii=False).encode("utf-8")) > MAX_VIEW_BYTES:
        raise ValueError("The settings are too large to save.")
    path = _file(views_dir, owner)
    with _LOCK:
        views = [v for v in _read(path) if v["name"] != clean]
        if len(views) >= MAX_VIEWS:
            raise ValueError(f"Up to {MAX_VIEWS} settings can be saved. Delete ones you no longer use.")
        views.append({"name": clean, "model": str(model or "")[:260], "updated": time.time(), "view": view})
        _write(path, views)
    return list_views(views_dir, owner)


def delete_view(views_dir: Path, owner: str, name: Any) -> list[dict[str, Any]]:
    """name の設定を消す（無ければ何もしない）。消した後の一覧を返す。"""
    clean = " ".join(str(name or "").split())
    path = _file(views_dir, owner)
    with _LOCK:
        views = _read(path)
        kept = [v for v in views if v["name"] != clean]
        if len(kept) != len(views):
            _write(path, kept)
    return list_views(views_dir, owner)
