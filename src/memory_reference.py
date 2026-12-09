"""別のインスタンスのメモリーの参照（config.ini [memory] reference_instance）。

テスト用のインスタンスで、別のインスタンス（本番等）の今のメモリーをそのまま使い、テストでの保存・更新は残さないための仕組み。

- 参照するインスタンスの memory_dir は、写しの置き場 ${common_data_dir}/memory_reference になる（src/config.py の
  _apply_memory_reference。自分の本来の memory_dir には触れないので、参照をやめれば元のメモリーに戻る）。
- 本体の起動時（app.py）に sync_reference_snapshot が写しを消して、参照元の memory_dir を丸ごと写し直す。
  参照元のその時点のメモリー（索引・システムプロンプトに表示する印も含む）がそのまま使える。
- 会話中の保存・更新（create_memory・記録係の見直し・設定ダッシュボードの編集）は写しにだけ入り、次の起動で消える。
  参照元のメモリーは一切書き換えない。

写しの置き場には目印のファイル（REFERENCE_MARKER）を置き、参照元のインスタンス・写した時刻・件数を残す（設定ダッシュボードの
「メモリー」に出す）。消すのはこの置き場だけ（名前が MEMORY_REFERENCE_DIRNAME で、common_data_dir の直下のもの）。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any

from . import memory
from .config import MEMORY_REFERENCE_DIRNAME, Config

logger = logging.getLogger(__name__)

REFERENCE_MARKER = ".reference_source.json"


def _is_snapshot_dir(cfg: Config) -> bool:
    """memory_dir が写しの置き場（消してよい場所）か。"""
    expected = cfg.common_data_dir / MEMORY_REFERENCE_DIRNAME
    return os.path.normcase(str(cfg.memory_dir.resolve())) == os.path.normcase(str(expected.resolve()))


def sync_reference_snapshot(cfg: Config) -> dict[str, Any] | None:
    """参照元のメモリーを写しの置き場へ写し直す（参照していなければ何もしない）。写した内容の目印を返す。

    参照元の memory_dir が無い（まだメモリーが無い）ときは空の写しにする。写せなかったときは例外を出さずに
    警告を残す（メモリー以外は使えるよう、起動は止めない）。
    """
    source = cfg.memory_reference_source
    if not cfg.memory_reference_instance or source is None:
        return None
    dest = cfg.memory_dir
    if not _is_snapshot_dir(cfg):
        # 写しの置き場以外は消さない（設定の組み立てが変わっても、ほかのデータを消さないため）。
        logger.warning("memory reference: %s is not the copy folder, so it is not replaced", dest)
        return None
    started = time.monotonic()
    tmp = dest.with_name(f"{dest.name}.syncing")
    try:
        if tmp.exists():
            shutil.rmtree(tmp)
        if source.is_dir():
            # 書きかけ（.tmp）は写さない。参照元のファイルは読むだけ。
            shutil.copytree(source, tmp, ignore=shutil.ignore_patterns("*.tmp", ".tmp*", REFERENCE_MARKER))
        else:
            tmp.mkdir(parents=True)
        count = sum(1 for p in tmp.rglob("*.md") if p.name != "MEMORY.md")
        marker = {
            "instance": cfg.memory_reference_instance,
            "source": str(source),
            "copied_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "memories": count,
        }
        (tmp / REFERENCE_MARKER).write_text(json.dumps(marker, ensure_ascii=False, indent=2), encoding="utf-8")
        if dest.exists():
            shutil.rmtree(dest)
        os.replace(tmp, dest)
        memory.ensure_dirs(dest)
    except OSError:
        logger.warning("memory reference: could not copy the memory of instance %s from %s", cfg.memory_reference_instance, source, exc_info=True)
        shutil.rmtree(tmp, ignore_errors=True)
        dest.mkdir(parents=True, exist_ok=True)
        return None
    logger.info(
        "memory reference: copied %d memories of instance %s from %s (%.1f s); changes in this instance are discarded at the next start",
        count,
        cfg.memory_reference_instance,
        source,
        time.monotonic() - started,
    )
    return marker


def reference_info(cfg: Config) -> dict[str, Any] | None:
    """参照しているなら、参照元のインスタンス・参照元の置き場と、今の写しの目印（写した時刻・件数。まだ写していなければ無し）。"""
    if not getattr(cfg, "memory_reference_instance", ""):
        return None
    info: dict[str, Any] = {"instance": cfg.memory_reference_instance, "source": str(cfg.memory_reference_source or "")}
    try:
        marker = json.loads((cfg.memory_dir / REFERENCE_MARKER).read_text(encoding="utf-8"))
        if isinstance(marker, dict):
            info["copied_at"] = marker.get("copied_at")
            info["memories"] = marker.get("memories")
    except (OSError, ValueError):
        pass
    return info
