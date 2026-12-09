"""別のインスタンスのメモリーの参照（テスト用のインスタンス向け。設定ダッシュボードの「メモリー」で設定する）。

テスト用のインスタンスで、別のインスタンス（本番等）の今のメモリーをそのまま使い、テストでの保存・更新は残さないための仕組み。

- 設定は ${common_data_dir}/memory_reference.json（{"instance": "<参照元のインスタンス名>"}）。設定ダッシュボードの
  「メモリー」で変え、本体は会話のたびにこのファイルを見るので再起動は要らない（次の会話・次の送信から効く）。
- 参照中は、スレッドごとにメモリーの写しを持つ。スレッドで最初にメモリーを使うとき（会話を開く・送信する）に、参照元の
  その時点の全メモリーの一覧を固定し（src/memory.py の create_snapshot。ファイルは写さないので数万件でも 1 秒かからない）、
  そのスレッドの保存・更新・削除は写し（${common_data_dir}/memory_sandbox/<スレッドID>/）にだけ入る。ほかのスレッド・
  参照元・自分の本来のメモリー（[paths] memory_dir）には一切出ない。新しいスレッドは参照元の今の状態から始まる。
- 写しはスレッドがある間は残す（あとから会話を開いて続けても、そのスレッドで保存したメモリーの続きから使える）。
  スレッドを削除したとき（一覧からの削除・保持期間による自動削除）に一緒に消す。
- 参照中はスレッドの保持期間を FORCED_RETENTION_DAYS（1 日）にする（[thread_store] retention_days より優先。
  effective_thread_retention_days）。テストのスレッドと写しを溜めないため。
- 参照元を変えた・参照をやめたときは、写しをすべて消す（別の参照元の写しで続けないため）。
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from . import memory
from .config import Config, load_config

logger = logging.getLogger(__name__)

SETTING_FILENAME = "memory_reference.json"
SANDBOX_DIRNAME = "memory_sandbox"
SANDBOX_META_FILENAME = "sandbox.json"
# 参照中のスレッドの保持期間（日）。
FORCED_RETENTION_DAYS = 1
_INSTANCE_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")

# この会話（スレッド）のメモリーのルート。app.py が送信・会話を開くときに bind_thread_root で設定し、メモリーのツール
# （src/tools/memory_tools.py）が使う。asyncio のタスク・ツールのスレッドへ引き継がれる（記録係の見直しも同じ写しへ書く）。
_CURRENT_ROOT: contextvars.ContextVar[Path | None] = contextvars.ContextVar("locohane_memory_root", default=None)

_LOCK = threading.Lock()
_THREAD_LOCKS: dict[str, threading.Lock] = {}
# 設定ファイルの読み込み結果（更新時刻が変わったときだけ読み直す）。キー: 設定ファイルのパス。
_SETTING_CACHE: dict[str, tuple[float | None, str]] = {}
# 参照元の memory_dir（参照元の config_overrides.json の更新時刻が変わったときだけ読み直す）。
_SOURCE_CACHE: dict[tuple[str, str], tuple[float | None, Path]] = {}


def setting_path(cfg: Config) -> Path:
    return Path(cfg.common_data_dir) / SETTING_FILENAME


def sandbox_base(cfg: Config) -> Path:
    return Path(cfg.common_data_dir) / SANDBOX_DIRNAME


def _instances_root(cfg: Config) -> Path:
    return Path(cfg.instance_dir).parent


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def read_setting(cfg: Config) -> str:
    """参照元のインスタンス名（参照していなければ ""）。"""
    if getattr(cfg, "common_data_dir", None) is None:
        return ""
    path = setting_path(cfg)
    stamp = _mtime(path)
    hit = _SETTING_CACHE.get(str(path))
    if hit is not None and hit[0] == stamp:
        return hit[1]
    name = ""
    if stamp is not None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            raw = data.get("instance") if isinstance(data, dict) else None
            name = raw.strip() if isinstance(raw, str) else ""
        except (OSError, ValueError):
            logger.warning("memory reference: could not read %s; not referring to another instance", path, exc_info=True)
    _SETTING_CACHE[str(path)] = (stamp, name)
    return name


def validate_source(cfg: Config, name: str) -> None:
    """参照元にできるインスタンスか。だめなら ValueError。"""
    if not _INSTANCE_NAME_RE.fullmatch(name):
        raise ValueError(f"not an instance name: {name!r}")
    if name == Path(cfg.instance_dir).name:
        raise ValueError("an instance cannot refer to its own memory")
    if not (_instances_root(cfg) / name / "instance.json").is_file():
        raise ValueError(f"instance {name!r} does not exist")


def write_setting(cfg: Config, name: str) -> None:
    """参照元を設定する（"" で参照をやめる）。参照元が変われば、今の写しはすべて消す。"""
    name = name.strip()
    if name:
        validate_source(cfg, name)
        source = source_memory_dir(cfg, name)
        if os.path.normcase(str(source.resolve())) == os.path.normcase(str(Path(cfg.memory_dir).resolve())):
            raise ValueError(f"instance {name!r} uses the same memory folder as this instance")
    previous = read_setting(cfg)
    path = setting_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    if name:
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(json.dumps({"instance": name, "set_at": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    else:
        path.unlink(missing_ok=True)
    _SETTING_CACHE.pop(str(path), None)
    if previous != name:
        remove_all_sandboxes(cfg)


def source_memory_dir(cfg: Config, name: str) -> Path:
    """参照元のインスタンスの memory_dir（参照元の config.ini＋config_overrides.json で決まるもの）。"""
    overrides = _instances_root(cfg) / name / "config_overrides.json"
    key = (str(_instances_root(cfg)), name)
    stamp = _mtime(overrides)
    hit = _SOURCE_CACHE.get(key)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    source = load_config(overrides_path=overrides, instance_name=name, register_memory_policy=False).memory_dir
    _SOURCE_CACHE[key] = (stamp, source)
    return source


def active_source(cfg: Config) -> tuple[str, Path] | None:
    """参照中なら (参照元のインスタンス名, 参照元の memory_dir)。参照していない・参照元が使えなければ None。"""
    name = read_setting(cfg)
    if not name:
        return None
    try:
        validate_source(cfg, name)
        return name, source_memory_dir(cfg, name)
    except Exception:  # noqa: BLE001 - 参照元の設定の誤りで会話を止めない（自分のメモリーで続ける）
        logger.warning("memory reference: cannot use the memory of instance %r; using this instance's own memory", name, exc_info=True)
        return None


def effective_thread_retention_days(cfg: Config) -> int:
    """スレッドの保持期間（日）。参照中は FORCED_RETENTION_DAYS、そうでなければ [thread_store] retention_days。"""
    if read_setting(cfg):
        return FORCED_RETENTION_DAYS
    return int(getattr(cfg, "thread_store_retention_days", 0))


def _safe_thread_dirname(thread_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(thread_id))[:128] or "_"


def sandbox_root(cfg: Config, thread_id: str) -> Path:
    return sandbox_base(cfg) / _safe_thread_dirname(thread_id)


def _thread_lock(key: str) -> threading.Lock:
    with _LOCK:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = _THREAD_LOCKS[key] = threading.Lock()
        return lock


def _read_meta(root: Path) -> dict[str, Any] | None:
    try:
        data = json.loads((root / SANDBOX_META_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def memory_root_for_thread(cfg: Config, thread_id: str | None) -> Path:
    """この会話（スレッド）で使うメモリーのルート。参照中ならスレッドの写し（無ければ作る）、そうでなければ memory_dir。"""
    source = active_source(cfg)
    if source is None or not thread_id:
        return Path(cfg.memory_dir)
    name, source_dir = source
    root = sandbox_root(cfg, thread_id)
    with _thread_lock(str(root)):
        meta = _read_meta(root)
        snapshot = memory.catalog_dir(root) / memory.SNAPSHOT_FILENAME
        if meta is None or meta.get("instance") != name or not snapshot.is_file():
            if root.exists():
                shutil.rmtree(root, ignore_errors=True)
                memory.forget_catalog(root)
            started = time.monotonic()
            root.mkdir(parents=True, exist_ok=True)
            # 参照元にまだメモリーが無ければ空の一覧を固定する。
            count = memory.create_snapshot(source_dir, root)
            meta = {
                "instance": name,
                "source": str(source_dir),
                "thread_id": str(thread_id),
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "memories": count,
            }
            (root / SANDBOX_META_FILENAME).write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
            logger.info(
                "memory reference: fixed %d memories of instance %s for thread %s (%.2f s)", count, name, thread_id, time.monotonic() - started
            )
        else:
            # 最後に使った時刻（写しの掃除の目安）。
            try:
                os.utime(root / SANDBOX_META_FILENAME)
            except OSError:
                pass
    # 公開範囲・ランクの規則は、このインスタンスのもの（設定ダッシュボードで変えたランクも効く）。
    memory.alias_policy(root, Path(cfg.memory_dir))
    return root


def bind_thread_root(root: Path | None) -> None:
    """この会話の処理（今の文脈と、そこから始めるタスク・ツール）のメモリーのルートを設定する。"""
    _CURRENT_ROOT.set(root)


def current_root() -> Path | None:
    """bind_thread_root で設定したルート（設定していなければ None）。"""
    return _CURRENT_ROOT.get()


def remove_sandboxes(cfg: Config, thread_ids: list[str]) -> int:
    """削除したスレッドの写しを消す。消した数を返す。"""
    removed = 0
    for thread_id in thread_ids:
        root = sandbox_root(cfg, thread_id)
        if root.exists():
            shutil.rmtree(root, ignore_errors=True)
            removed += 1
        memory.forget_catalog(root)
    return removed


def remove_all_sandboxes(cfg: Config) -> int:
    """すべての写しを消す（参照元を変えた・参照をやめたとき、設定ダッシュボードの「写しをすべて削除」）。"""
    base = sandbox_base(cfg)
    if not base.is_dir():
        return 0
    removed = 0
    for entry in base.iterdir():
        if entry.is_dir():
            shutil.rmtree(entry, ignore_errors=True)
            memory.forget_catalog(entry)
            removed += 1
    return removed


def cleanup_sandboxes(cfg: Config) -> int:
    """残った写しを片付ける。参照していなければすべて、参照中なら保持期間（+1 日）より長く使っていないものを消す。

    スレッドの削除で一緒に消すのが基本（remove_sandboxes）。これは、本体が止まっている間に消えたスレッドの分などの保険。
    """
    if not read_setting(cfg):
        return remove_all_sandboxes(cfg)
    base = sandbox_base(cfg)
    if not base.is_dir():
        return 0
    cutoff = time.time() - (FORCED_RETENTION_DAYS + 1) * 86400
    removed = 0
    for entry in base.iterdir():
        if not entry.is_dir():
            continue
        stamp = _mtime(entry / SANDBOX_META_FILENAME) or _mtime(entry) or 0.0
        if stamp < cutoff:
            shutil.rmtree(entry, ignore_errors=True)
            memory.forget_catalog(entry)
            removed += 1
    return removed


def protected_dirs(cfg: Config | None) -> list[Path]:
    """Read/Grep 等で読ませないフォルダ（写しの置き場と参照元のメモリー。他のユーザーの個人用メモリーを含むため）。"""
    if cfg is None or getattr(cfg, "common_data_dir", None) is None or getattr(cfg, "instance_dir", None) is None:
        return []
    dirs = [sandbox_base(cfg)]
    source = active_source(cfg)
    if source is not None:
        dirs.append(source[1])
    return [d.resolve() for d in dirs]


def reference_info(cfg: Config) -> dict[str, Any]:
    """設定ダッシュボードの「メモリー」に出す、参照の設定と写しの状況。"""
    name = read_setting(cfg) if getattr(cfg, "common_data_dir", None) is not None else ""
    info: dict[str, Any] = {
        "instance": name,
        "forced_retention_days": FORCED_RETENTION_DAYS,
        "thread_retention_days": int(getattr(cfg, "thread_store_retention_days", 0)),
        "sandboxes": 0,
    }
    if not name:
        return info
    try:
        validate_source(cfg, name)
        info["source"] = str(source_memory_dir(cfg, name))
    except Exception as exc:  # noqa: BLE001 - 画面に理由を出す
        info["error"] = str(exc)
    base = sandbox_base(cfg)
    if base.is_dir():
        info["sandboxes"] = sum(1 for e in base.iterdir() if e.is_dir())
    return info
